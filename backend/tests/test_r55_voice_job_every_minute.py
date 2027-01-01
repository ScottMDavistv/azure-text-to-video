"""Release 5.5 (R221, offline): the voice job looks every minute, one start at a time.

``wired``: the job with finishing_turn.py connected. The job's program belongs to another lane; until its four lines are
there, the fixture puts them in.
``azure``: Azure's side from its documents: a look every n seconds, the count of messages, and "at most one" that may fail.
"""
import json
import sys
import threading
from datetime import timedelta
from pathlib import Path

import pytest
from azure.core.exceptions import HttpResponseError, ServiceResponseError

import film_versions as fv
import finishing_job_main as job
import finishing_turn as ft
from test_r54_part2 import Clock, Table, vid
from test_r54_part3 import make, run, studio  # noqa: F401
from test_r544_voice_job import words, waits  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools" / "rollout"))
import voice_job_schedule as vs  # noqa: E402

ON = {ft.SETTING: "1"}


def turn(table, clock, n):
    return ft.Turn(table, clock=clock, number=f"start-{n}")


@pytest.fixture
def shop():
    return Table(), Clock()


# ------------------------------------------------------------------ the turn
def test_only_one_of_many_starts_at_once_gets_the_turn(shop):
    table, clock = shop
    for _ in range(20):
        go, won = threading.Barrier(8), []

        def start(n, go=go, won=won):
            t = turn(table, clock, n)
            go.wait()
            if t.take():
                won.append(t)
        threads = [threading.Thread(target=start, args=(n,)) for n in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert len(won) == 1
        won[0].give_back()


def test_a_killed_start_keeps_its_turn_until_it_cannot_work_any_more(shop):
    table, clock = shop
    assert turn(table, clock, 1).take()
    clock.go(seconds=fv.RUN_SECONDS + 1)                              # Azure has ended it
    assert not turn(table, clock, 2).take()
    clock.go(seconds=120)
    assert turn(table, clock, 2).take()
    turn(table, clock, 1).give_back()                                 # the old one cannot give away what is no longer its own
    assert not turn(table, clock, 3).take()
    assert ft.LASTS > timedelta(seconds=job.WORK_SECONDS + job.LAST_SECONDS) and ft.LASTS > timedelta(seconds=fv.RUN_SECONDS)


def test_a_lost_answer_is_read_again_and_no_answer_does_nothing(shop):
    table, clock = shop
    table.lose_ack_after = lambda ops: True
    assert turn(table, clock, 1).take() and not turn(table, clock, 2).take()
    clock.go(hours=1)
    table.drop_before = lambda ops: True                              # never arrived: the row still names the other one
    with pytest.raises(ft.TurnUnknown):
        turn(table, clock, 3).take()
    table.get_entity = lambda **_: (_ for _ in ()).throw(ServiceResponseError("synthetic"))
    with pytest.raises(ft.TurnUnknown):
        turn(table, clock, 4).take()


@pytest.mark.parametrize("doc", ["[]", "{}", '{"number": "x", "ends": "soon"}', '{"number": "x", "ends": 5}', "no"])
def test_a_row_that_says_nothing_clear_is_nobodys_turn(shop, doc):
    table, clock = shop
    table.create_entity({"PartitionKey": ft.PARTITION, "RowKey": ft.ROW, "doc": doc})
    with pytest.raises(ft.TurnUnknown):
        turn(table, clock, 1).take()


def test_a_refused_write_is_no_turn(shop):
    table, clock = shop

    def refused(ops, **_):
        err = HttpResponseError(message="no right")
        err.status_code = 403
        raise err
    table.submit_transaction = refused
    with pytest.raises(ft.TurnUnknown):
        turn(table, clock, 1).take()


def test_off_reads_and_writes_nothing_and_an_odd_value_is_refused():
    for env in ({}, {ft.SETTING: ""}):
        assert ft.one_at_a_time(env, None, None, lambda: 7) == 7     # no table at all
    for odd in ("0", "true", " 1", "on"):
        with pytest.raises(ValueError):
            ft.on({ft.SETTING: odd})


def test_a_start_that_broke_is_not_followed_by_another_for_five_minutes(shop):
    table, clock = shop
    worked, said = [], []

    def breaks():
        worked.append(clock())
        raise RuntimeError("synthetic")
    for _ in range(60):                                               # an hour of looks
        try:
            ft.one_at_a_time(ON, table, said.append, breaks, clock=clock)
        except RuntimeError:
            pass
        clock.go(seconds=60)
    assert len(worked) == 12 and len(said) == 48                      # as often as with a look every five minutes


def test_a_start_that_ends_with_a_fault_rests_like_one_that_broke(shop):
    """The job raises nothing for a failed message: it ends with a code other than 0."""
    table, clock = shop
    worked = []
    for n in range(60):
        code = ft.one_at_a_time(ON, table, lambda doc: None, lambda: worked.append(n) or 2, clock=clock)
        assert code == (2 if worked[-1] == n else 0)
        clock.go(seconds=60)
    assert len(worked) == 12
    worked.clear()
    for n in range(10):                                               # and one that ends well never rests
        ft.one_at_a_time(ON, table, lambda doc: None, lambda: worked.append(n) or 0, clock=clock)
        clock.go(seconds=60)
    assert len(worked) >= 9


# ------------------------------------------------------------------ in the job
@pytest.fixture
def wired(monkeypatch, studio):  # noqa: F811
    real, guard = job.every_message, ft.one_at_a_time
    monkeypatch.setattr(ft, "one_at_a_time", lambda *a: guard(*a, clock=studio.s.clock))
    if not hasattr(job, "turn"):                                      # until the job's own program has its four lines
        monkeypatch.setattr(job, "every_message", lambda queue, store, limits, say, **kw: ft.one_at_a_time(
            studio.env, store.t, say, lambda: real(queue, store, limits, say, **kw)))
    studio.env[ft.SETTING] = "1"
    return studio


def rows_of_versions(st):
    return {k: v for k, v in st.table.rows.items() if k[0] == fv.PARTITION}


def test_a_second_start_touches_no_message_no_version_and_no_money(wired, waits, monkeypatch):  # noqa: F811
    st = wired
    words(st, 1)
    words(st, 2)
    st.s.clock.t += timedelta(seconds=1)
    real, second = job.make, []

    def making(*a, **k):
        if not second:
            second.append(None)
            lines, before, queue = st.__dict__.get("lines"), rows_of_versions(st), [dict(r) for r in st.queue.rows]
            second[0] = run(st)
            assert rows_of_versions(st) == before and st.queue.rows == queue
            st.lines = lines
        return real(*a, **k)
    monkeypatch.setattr(job, "make", making)
    assert run(st)[0] == 0
    code, line = second[0]
    assert code == 0 and line["another_start"] == "works" and "version" not in line
    assert [fv.Store(st.table).get(vid(n))["state"] for n in (1, 2)] == ["ready"] * 2 and st.queue.rows == []
    assert [fv.Store(st.table).get(vid(n))["runs"] for n in (1, 2)] == [1, 1]
    assert run(st)[1]["idle"]                                         # the turn was given back at once


def test_off_is_the_job_of_before(wired, waits):  # noqa: F811
    st = wired
    st.env[ft.SETTING] = ""
    words(st, 1)
    st.s.clock.t += timedelta(seconds=1)
    assert run(st)[0] == 0 and all(k[0] == fv.PARTITION for k in st.table.rows)


def test_the_turn_is_in_no_count_of_versions(wired):
    st = wired
    store = fv.Store(st.table)
    before = store.anything_installed(), store.listed(st.env["STUDIO_FINISHING_PROJECT"], "x")
    assert run(st)[1]["idle"] and (ft.PARTITION, ft.ROW) in st.table.rows
    assert (store.anything_installed(), store.listed(st.env["STUDIO_FINISHING_PROJECT"], "x")) == before


# ------------------------------------------------------------------ with Azure's looks
def azure(st, minutes, *, every, visible_only, each_minute=lambda m: None):
    """The starts that Azure makes. A run takes no time here, so at most one runs."""
    starts = []
    for second in range(0, minutes * 60, 60):
        if second % every == 0:
            seen = [r for r in st.queue.rows if r["at"] <= st.s.clock()] if visible_only else st.queue.rows
            if seen:
                starts.append((second // 60, run(st)))
        st.s.clock.t += timedelta(seconds=1)
        each_minute(second // 60)                                     # right after a look: the longest wait there is
        st.s.clock.t += timedelta(seconds=59)
    return starts


def test_an_empty_queue_starts_nothing_and_work_waits_a_minute_at_most(wired, waits):  # noqa: F811
    st = wired
    starts = azure(st, 30, every=60, visible_only=True, each_minute=lambda m: words(st, m + 1) if m in (3, 4, 17) else None)
    assert [m for m, _ in starts] == [4, 5, 18]
    assert all(fv.Store(st.table).get(vid(n))["state"] == "ready" for n in (4, 5, 18))


@pytest.mark.parametrize("visible_only,most", [(True, 13), (False, 60)])
def test_messages_that_wait_after_a_stop_do_not_start_the_job_every_minute(wired, waits, visible_only, most):  # noqa: F811
    """An hour after Stop. Azure's usual count, hidden ones too, would start it every minute: so the rule must say so."""
    st = wired
    words(st, 1)
    fv.Store(st.table).stop(st.env["STUDIO_FINISHING_PROJECT"])
    st.s.clock.t += timedelta(seconds=1)
    starts = azure(st, 60, every=60, visible_only=visible_only)
    assert (len(starts) <= most) if visible_only else len(starts) == most
    v = fv.Store(st.table).get(vid(1))
    assert (v["state"], v["runs"]) == ("approved", 0) and len(st.queue.rows) == 1       # kept, and nothing was paid
    fv.Store(st.table).start(st.env["STUDIO_FINISHING_PROJECT"])
    azure(st, 7, every=60, visible_only=visible_only)
    assert fv.Store(st.table).get(vid(1))["state"] == "ready"


def test_a_repeated_message_makes_and_pays_one_result(wired, waits):  # noqa: F811
    st = wired
    words(st, 1)
    for _ in range(3):
        st.queue.send_message(vid(1), time_to_live=-1)
    st.s.clock.t += timedelta(seconds=1)
    starts = azure(st, 20, every=60, visible_only=True)
    v = fv.Store(st.table).get(vid(1))
    assert (v["state"], v["runs"]) == ("ready", 1) and st.queue.rows == [] and len(starts) <= 2     # the fourth copy waits five minutes


def test_no_work_without_a_reservation(wired, waits):  # noqa: F811
    """A message for an unknown version, one for an unapproved one, and one that is no ID at all."""
    st = wired
    store = fv.Store(st.table)
    for content in (vid(77), "not an ID"):
        st.queue.send_message(content, time_to_live=-1)
    st.s.clock.t += timedelta(seconds=1)
    azure(st, 5, every=60, visible_only=True)
    assert st.queue.rows == [] and store.state(st.env["STUDIO_FINISHING_PROJECT"])["spent"] == 0


# ------------------------------------------------------------------ Azure's settings of the job
def live(**over):
    scale = {"minExecutions": 0, "maxExecutions": 1, "pollingInterval": 300,
             "rules": [{"name": "waiting", "type": "azure-queue", "identity": "/subscriptions/x/id", "metadata": {"accountName": "synthetic", "queueName": "q", "queueLength": "1"}}]}
    doc = {"properties": {"configuration": {"triggerType": "Event", "replicaRetryLimit": 0, "replicaTimeout": 900, "eventTriggerConfig": {"parallelism": 1, "replicaCompletionCount": 1, "scale": scale}},
                          "template": {"containers": [{"resources": {"cpu": 2.0, "memory": "4Gi"}, "env": [{"name": "A", "value": "b"}, {"name": ft.SETTING, "value": "1"}]}]}}}
    for path, value in over.items():
        *way, last = [int(p) if p.isdigit() else p for p in path.split("__")]
        where = doc["properties"]
        for p in way:
            where = where[p]
        where[last] = value
    return doc


def merged(job_doc, change):
    out = json.loads(json.dumps(job_doc))
    out["properties"]["configuration"]["eventTriggerConfig"] = change["properties"]["configuration"]["eventTriggerConfig"]
    return out


@pytest.mark.parametrize("counted", [False, True])
def test_the_change_is_the_look_and_the_count_and_the_way_back_is_exact(counted):
    """``counted``: the job already counts visible messages only, as the live one does."""
    before = live()
    meta = before["properties"]["configuration"]["eventTriggerConfig"]["scale"]["rules"][0]["metadata"]
    if counted:
        meta["queueLengthStrategy"] = "visibleonly"
    change, bad = vs.plan(before)
    assert bad == [] and list(change["properties"]) == ["configuration"] and list(change["properties"]["configuration"]) == ["eventTriggerConfig"]
    after = merged(before, change)
    assert vs.problems(after, 60) == []
    scale = after["properties"]["configuration"]["eventTriggerConfig"]["scale"]
    assert scale["pollingInterval"] == 60 and scale["rules"][0]["metadata"] == {"accountName": "synthetic", "queueName": "q", "queueLength": "1", "queueLengthStrategy": "visibleonly"}
    home, bad = vs.back(after)
    meta["queueLengthStrategy"] = "visibleonly"                       # right at every speed, so the way back leaves it
    assert bad == [] and merged(after, home) == before


EVENT = "configuration__eventTriggerConfig__"


@pytest.mark.parametrize("over", [
    {"configuration__triggerType": "Schedule"}, {"configuration__replicaRetryLimit": 1}, {"configuration__replicaTimeout": 901}, {"configuration__replicaTimeout": None},
    {EVENT + "parallelism": 2}, {EVENT + "replicaCompletionCount": 2}, {EVENT + "scale__maxExecutions": 2}, {EVENT + "scale__maxExecutions": True},
    {EVENT + "scale__minExecutions": 1}, {EVENT + "scale__pollingInterval": 60}, {EVENT + "scale__rules": []}, {EVENT + "scale__rules__0__type": "azure-servicebus"},
    {EVENT + "scale__rules__0__metadata": {"queueLength": "5"}}, {"template__containers__0__env": []}, {"template__containers__0__env": [{"name": ft.SETTING, "value": "0"}]},
    {"template__containers__0__resources": {"cpu": 4, "memory": "8Gi"}}, {"template__containers": []}, {"template": None}])
def test_a_job_that_is_not_one_at_a_time_keeps_its_five_minutes(over):
    change, bad = vs.plan(live(**over))
    assert change is None and bad


def test_the_ceiling_is_the_one_that_was_allowed(monkeypatch):
    assert vs.CEILING_CENTS == 1100 and round(vs.cents_a_day(300)) == 622 and round(vs.cents_a_day()) == 1037 < vs.CEILING_CENTS
    monkeypatch.setattr(vs, "CPU", 4)
    assert "a likely fault costs more than ADMIN allowed" in vs.problems(live(), 60)
    assert vs.SWITCH == ft.SETTING and vs.RUN_SECONDS == fv.RUN_SECONDS


def test_real_runs_are_compared_and_one_without_an_end_proves_nothing(tmp_path, capsys, monkeypatch):
    def r(name, a, b):
        return {"name": name, "start": f"2027-01-13T10:{a:02d}:00+00:00", "end": b and f"2027-01-13T10:{b:02d}:00Z"}
    assert vs.overlaps([r("b", 5, 9), r("a", 0, 5)]) == []
    assert vs.overlaps([r("a", 0, 30), r("b", 5, 6), r("c", 20, 21)]) == [("a", "b"), ("a", "c")]
    for odd in ([r("a", 0, None)], [r("a", 5, 1)], [r("a", 0, 1), r("a", 2, 3)], [{"name": "a"}]):
        with pytest.raises(ValueError):
            vs.overlaps(odd)
    busy = [{"name": f"r{n}", "start": f"2027-01-13T{n // 4:02d}:{n % 4 * 15:02d}:00Z", "end": f"2027-01-13T{n // 4:02d}:{n % 4 * 15 + 14:02d}:59Z"} for n in range(96)]
    assert vs.overlaps(busy) == [] and 517 < vs.dear(busy)["2027-01-13"] < 519                       # a whole day without a pause
    early = {"name": "early", "start": "2027-01-12T23:00:00Z", "end": "2027-01-12T23:01:00Z"}
    whole = [{"at": "2027-01-14T00:00:30Z", "runs": [early, *busy]}]
    (tmp_path / "busy.json").write_text(json.dumps(whole))
    assert vs.main(["apart", str(tmp_path / "busy.json")]) == 0
    with monkeypatch.context() as m:
        m.setattr(vs, "CEILING_CENTS", 500)
        capsys.readouterr()
        assert vs.main(["apart", str(tmp_path / "busy.json")]) == 2 and "cost 5.1" in capsys.readouterr().out
    at = "2027-01-15T00:00:00Z"
    for name, doc, code in (("apart", [{"at": at, "runs": [r("a", 0, 30), r("b", 5, 6)]}], 2), ("apart", [{"at": at, "runs": [r("a", 0, None)]}], 2), ("apart", [r("a", 0, 30)], 2), ("apart", [{"at": at, "runs": []}], 2), ("plan", live(), 0), ("check", live(), 2), ("back", live(), 2)):
        path = tmp_path / "in.json"
        path.write_text(json.dumps(doc))
        assert vs.main([name, str(path)]) == code and json.loads(capsys.readouterr().out)["ok"] is (code == 0)


def test_a_list_that_azure_cut_off_never_counts_as_a_whole_day():
    """Review V14, number 4: 101 runs in one day, and Azure's list holds the last hundred."""
    runs = [{"name": "before", "start": "2027-01-12T23:50:00Z", "end": "2027-01-12T23:51:00Z"}]
    runs += [{"name": f"r{n:03d}", "start": f"2027-01-13T{n * 14 // 60:02d}:{n * 14 % 60:02d}:00Z", "end": f"2027-01-13T{n * 14 // 60:02d}:{n * 14 % 60 + 1:02d}:00Z" if n * 14 % 60 < 59 else f"2027-01-13T{n * 14 // 60:02d}:59:30Z"} for n in range(101)]
    end = "2027-01-14T00:01:00Z"
    assert vs.days([{"at": end, "runs": runs}])["2027-01-13"] > 0                                           # all of it: a day
    cut = [{"at": end, "runs": runs[-100:]}]
    assert vs.days(cut)["2027-01-13"] is None                                                              # one is missing, and so is the day
    noon = {"at": "2027-01-13T12:00:00Z", "runs": [r for r in runs if r["start"] < "2027-01-13T12:00:00Z"]}
    assert vs.days([noon, *cut]) == {**vs.days([{"at": end, "runs": runs}])}                                 # two reads that hold on to each other show it whole
    early = {**noon, "runs": runs[:1]}
    assert vs.days([early, {"at": end, "runs": runs[-50:]}])["2027-01-13"] is None                           # a gap between two reads stays a gap
    with pytest.raises(ValueError, match="changed between"):
        vs.days([noon, {"at": end, "runs": [{**r, "end": "2027-01-13T23:59:59Z"} if r["name"] == "r010" else r for r in runs]}])


def test_a_run_still_at_work_leaves_its_day_open():
    runs = [{"name": "a", "start": "2027-01-12T23:00:00Z", "end": "2027-01-12T23:01:00Z"}, {"name": "b", "start": "2027-01-13T23:58:00Z", "end": None}]
    assert vs.days([{"at": "2027-01-14T00:02:00Z", "runs": runs}])["2027-01-13"] is None
    with pytest.raises(ValueError, match="no proven time"):
        vs.days([{"at": "2027-01-14T09:00:00Z", "runs": runs}])
