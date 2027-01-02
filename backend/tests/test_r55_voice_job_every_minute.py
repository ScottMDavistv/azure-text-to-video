"""Release 5.5 (R221, offline): the voice job looks every minute, one start at a time.

``wired``: the job with finishing_turn.py connected. The job's program belongs to another lane; until its four lines are
there, the fixture puts them in.
``azure``: Azure's side from its documents: a look every n seconds, the count of messages, and "at most one" that may fail.
"""
import json
import sys
import threading
from datetime import datetime, timedelta, timezone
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


def r(name, start, minutes=1.0):
    return {"name": name, "status": "Succeeded" if minutes is not None else "Running", "start": start.isoformat(), "end": (start + timedelta(minutes=minutes)).isoformat() if minutes is not None else None}


def look(at, runs, logged=None, **over):
    return {"job": "/the/job", "every": 60, "rest": "r" * 64, "size": dict(vs.SIZE), "back": {"sha256": "b" * 64, "approved": True, "open": False}, **over, "at": at.isoformat(), "seen": over.get("seen", at.isoformat()), "proven": over.get("proven", over.get("seen", at.isoformat())), "face": over.get("face", "f" * 64), "runs": runs, "logged": [x["name"] + "-abc12" for x in runs] if logged is None else logged}


DAY = datetime(2027, 1, 13, tzinfo=timezone.utc)
EARLY, END = r("early", DAY - timedelta(hours=1)), DAY + timedelta(days=1, minutes=1)


def test_one_run_at_a_time_known_whole_and_within_the_limit_is_ok(tmp_path, capsys):
    busy = [r(f"r{n:02d}", DAY + timedelta(minutes=15 * n), 14.9) for n in range(96)]
    got = vs.verdict([look(END, [EARLY, *busy])], END)
    assert got["verdict"] == "OK" and 510 < got["last24h"] < 519 and 510 < got["days"]["2027-01-13"] < 519 and "2027-01-12" not in got["days"] and got["days"]["2027-01-14"] is None
    (tmp_path / "look-1.json").write_text(json.dumps(look(END, [EARLY, *busy])))
    assert vs.main(["watch", str(tmp_path)], END) == 0 and json.loads(capsys.readouterr().out)["verdict"] == "OK"
    for name, doc, code in (("plan", live(), 0), ("check", live(), 2), ("back", live(), 2)):
        (tmp_path / "in.json").write_text(json.dumps(doc))
        assert vs.main([name, str(tmp_path / "in.json")]) == code and json.loads(capsys.readouterr().out)["ok"] is (code == 0)


@pytest.mark.parametrize("looks,why", [
    ([], "no look"), ([look(END, [])], "without any run"), ([look(END, [EARLY, EARLY])], "listed twice"), ([look(END, [EARLY, r("a", DAY, None)])], "no proven end"),
    ([look(END - timedelta(hours=2), [EARLY])], "last look"), ([look(END, [EARLY], ["early-abc12", "hidden-abc12"])], "in no list"), ([look(END, [r("a", DAY + timedelta(hours=3))])], "only since"),
    ([look(DAY, [EARLY]), look(END, [r("z", DAY + timedelta(hours=20))])], "only since"), ([{"at": "x"}], "")])
def test_what_is_not_known_is_hold_and_never_ok(looks, why):
    got = vs.verdict(looks, END)
    assert got["verdict"] == "HOLD" and got["last24h"] is None and why in " ".join(got["why"]), got


def test_files_that_are_missing_or_broken_are_hold(tmp_path, capsys):
    assert vs.main(["watch", str(tmp_path)], END) == 2
    (tmp_path / "look-1.json").write_text("{")
    assert vs.main(["watch", str(tmp_path)], END) == 2 and "OK" not in capsys.readouterr().out


def test_a_list_that_azure_cut_off_never_counts_as_a_whole_day():
    """101 runs in one day, and Azure's list holds the last hundred."""
    runs = [EARLY] + [r(f"r{n:03d}", DAY + timedelta(minutes=14 * n)) for n in range(101)]
    whole, cut = vs.verdict([look(END, runs)], END), vs.verdict([look(END, runs[-100:])], END)
    assert whole["verdict"] == "OK" and whole["days"]["2027-01-13"] > 0
    assert cut["days"]["2027-01-13"] is None                                                             # one is missing, and so is the day
    early = look(DAY + timedelta(hours=12), [x for x in runs if x["start"] < (DAY + timedelta(hours=12)).isoformat()])
    both = vs.verdict([early, look(END, runs[-100:])], END)
    assert {**both, "missed": []} == whole and len(both["missed"]) == 1                                      # two looks that hold on to each other show it whole
    gap = vs.verdict([look(DAY, runs[:1]), look(END, runs[-50:])], END)
    assert gap["verdict"] == "HOLD" and gap["days"].get("2027-01-13") is None                             # a gap stays a gap
    with pytest.raises(ValueError, match="changed between"):
        vs.joined([early, look(END, [{**x, "end": END.isoformat()} if x["name"] == "r010" else x for x in runs])])


def test_a_run_across_midnight_counts_on_each_day_with_its_own_part():
    one = [EARLY, r("a", DAY + timedelta(hours=23, minutes=50), 30)]
    first = vs.cost(one[1:], DAY, DAY + timedelta(days=1)), vs.cost(one[1:], DAY + timedelta(days=1), DAY + timedelta(days=2))
    assert first == (pytest.approx(600 * vs.second() / 10_000), pytest.approx(1200 * vs.second() / 10_000))


@pytest.mark.parametrize("gap", [False, True])
def test_too_dear_or_two_at_once_is_back_even_when_not_everything_is_known(gap):
    base = [] if gap else [EARLY]
    two = vs.verdict([look(END, [*base, r("a", DAY + timedelta(hours=1), 30), r("b", DAY + timedelta(hours=1, minutes=5))])], END)
    assert two["verdict"] == "BACK" and "a and b ran at the same time" in two["why"]
    both = vs.verdict([look(END, [*base, r("a", END - timedelta(minutes=3), None), r("b", END - timedelta(minutes=1), None)])], END)
    assert both["verdict"] == "BACK"
    dear = vs.verdict([look(END, [*base, r("long", DAY + timedelta(minutes=1), 24 * 60 - 2)])], END)
    assert dear["verdict"] in ("OK", "HOLD") and dear["verdict"] == ("HOLD" if gap else "OK")              # $5.18 is within the limit
    keep, vs.CEILING_CENTS = vs.CEILING_CENTS, 500
    try:
        assert vs.verdict([look(END, [*base, r("long", DAY + timedelta(minutes=1), 24 * 60 - 2)])], END)["verdict"] == "BACK"
    finally:
        vs.CEILING_CENTS = keep


def test_one_run_that_is_still_at_work_counts_in_cost_and_overlap():
    """Review V12, round 3, HIGH 1: one unfinished run was left out of both, and the answer was still OK."""
    busy = [r(f"r{n:02d}", DAY + timedelta(minutes=15 * n), 14.9) for n in range(95)]
    now = r("now", END - timedelta(minutes=10), None)
    got, without = vs.verdict([look(END, [EARLY, *busy, now])], END), vs.verdict([look(END, [EARLY, *busy])], END)
    assert got["verdict"] == "OK" and round(got["last24h"] - without["last24h"], 2) == round(600 * vs.second() / 10_000, 2)
    beside = vs.verdict([look(END, [EARLY, *busy, now, r("other", END - timedelta(minutes=8), 2)])], END)
    assert beside["verdict"] == "BACK" and "now and other ran at the same time" in beside["why"]


def test_the_part_of_a_run_at_work_can_be_what_goes_over_the_limit(monkeypatch):
    runs = [EARLY, r("long", DAY + timedelta(hours=1), 60), r("now", END - timedelta(minutes=14), None)]
    monkeypatch.setattr(vs, "CEILING_CENTS", 74 * 60 * vs.second() / 10_000 - 0.01)
    assert vs.verdict([look(END, runs)], END)["verdict"] == "BACK"
    monkeypatch.setattr(vs, "CEILING_CENTS", 74 * 60 * vs.second() / 10_000 + 0.01)
    assert vs.verdict([look(END, runs)], END)["verdict"] == "OK"


@pytest.mark.parametrize("change", [{"status": "Unknown"}, {"status": "Succeeded"}, {"status": None}])
def test_a_run_without_an_end_that_is_not_at_work_is_hold(change):
    got = vs.verdict([look(END, [EARLY, {**r("now", END - timedelta(minutes=3), None), **change}])], END)
    assert got["verdict"] == "HOLD" and "a run has no proven end" in got["why"] and got["last24h"] is None


def test_a_run_at_work_that_the_next_look_no_longer_shows_is_hold():
    before = END - timedelta(minutes=10)
    first, second = look(before, [EARLY, r("now", before - timedelta(minutes=1), None)]), look(END, [EARLY], logged=[])
    assert vs.verdict([first, second], END)["verdict"] == "HOLD"


@pytest.mark.parametrize("text", ["2027-01-13T05:00:00", "2027-01-13 05:00:00Z", "2027-01-13T05:00:00+01:00", "2027-01-13T05:00:00-07:00", "2027-01-13", "", None, 5])
def test_a_time_that_does_not_say_that_it_is_utc_is_hold(text):
    with pytest.raises(ValueError):
        vs._at(text)
    got = vs.verdict([look(END, [EARLY, {**r("a", DAY + timedelta(hours=5), 1), "start": text}])], END)
    assert got["verdict"] == "HOLD" and got["last24h"] is None


def test_azures_and_our_own_ways_to_write_utc_are_read():
    assert vs._at("2027-01-13T05:00:00+00:00") == vs._at("2027-01-13T05:00:00Z") == vs._at("2027-01-13T05:00:00.000Z") == datetime(2027, 1, 13, 5, tzinfo=timezone.utc)


# ------------------------------------------------------------------ review V12, round 3, HIGH 1: what a look stands on
@pytest.mark.parametrize("over,why", [
    ({"size": {**vs.SIZE, "cpu": 4}}, "the size that is counted with"), ({"size": {**vs.SIZE, "at_once": 2}}, "the size that is counted with"), ({"size": {**vs.SIZE, "limit": 1800}}, "the size that is counted with"),
    ({"every": 30}, "way back"), ({"back": {"sha256": "b", "approved": False, "open": False}}, "way back is not approved"), ({"back": {"sha256": "b", "approved": True, "open": True}}, "attempt is open")])
def test_a_look_at_another_job_or_without_a_way_back_is_hold(over, why):
    got = vs.verdict([look(END, [EARLY], **over)], END)
    assert got["verdict"] == "HOLD" and got["last24h"] is None and why in " ".join(got["why"]), got


def test_two_looks_are_about_the_same_unchanged_job():
    first, runs = END - timedelta(minutes=30), [EARLY]
    assert vs.verdict([look(first, runs, every=300, back={"approved": False}), look(END, runs)], END)["verdict"] == "OK"        # only its schedule changed
    for over, why in (({"rest": "x" * 64}, "the job was changed"), ({"job": "/another"}, "not about one job")):
        got = vs.verdict([look(first, runs, **over), look(END, runs)], END)
        assert got["verdict"] == "HOLD" and why in " ".join(got["why"])


def test_each_look_holds_on_to_the_one_right_before_it():
    """Not to any earlier one, and no run leaves the list while older ones are still in it."""
    a, b, c, d = (r(x, DAY + timedelta(hours=h)) for x, h in (("a", 1), ("b", 2), ("c", 3), ("d", 4)))
    at = [END - timedelta(minutes=m) for m in (50, 25, 0)]
    assert vs.verdict([look(at[0], [EARLY, a, b]), look(at[1], [b, c]), look(at[2], [c, d])], END)["verdict"] == "OK"
    loose = vs.verdict([look(at[0], [EARLY, a]), look(at[1], [c]), look(at[2], [a, d])], END)
    assert loose["verdict"] == "HOLD" and loose["last24h"] is None
    gone = vs.verdict([look(at[1], [EARLY, a, b, c]), look(at[2], [a, c, d])], END)
    assert gone["verdict"] == "HOLD" and "gone from the list" in " ".join(gone["why"])


START = {"id": "/THE/job", "face": "f" * 64}


def day(**over):
    """Looks of a whole day, newest first, at the job that still looks every five minutes."""
    return [look(END - timedelta(minutes=30 * n), [EARLY], **{"every": 300, **over}) for n in range(48)]


def test_a_missed_look_is_named_and_a_whole_day_is_needed_before_every_minute(tmp_path):
    every = day()
    assert vs.verdict(every, END)["missed"] == [] and vs.ready(every, END, START) == []
    hole = [x for n, x in enumerate(every) if n not in (10, 11)]
    got = vs.verdict(hole, END)
    assert got["verdict"] == "OK" and len(got["missed"]) == 1 and vs.ready(hole, END, START) == got["missed"]
    assert "only 5 looks" in vs.ready(every[:5], END, START)[0] and vs.ready([], END, START)
    assert vs.main(["late", str(tmp_path)], END) == 2
    (tmp_path / "look-1.json").write_text(json.dumps(every[1]))
    assert vs.main(["late", str(tmp_path)], END) == 0 and vs.main(["late", str(tmp_path)], END + timedelta(minutes=31)) == 2


def test_every_minute_cannot_be_sealed_without_the_watching(tmp_path, capsys):
    import seal_plan as sp
    root = Path(vs.__file__).resolve().parents[2]
    for name in ("v.json", "s.json"):
        (tmp_path / name).write_text("{}")
    args = [str(root / "deploy/r55/plans/4-voice-every-minute.json"), str(tmp_path / "v.json"), str(tmp_path / "out.json"), "--start", str(tmp_path / "s.json"), "--receipts", "r"]
    assert sp.main(args) == 2 and "only after a day of watching" in capsys.readouterr().out
    assert sp.main([*args, "--looks", str(tmp_path)]) == 2 and "not good enough yet" in capsys.readouterr().out


# ------------------------------------------------------------------ the fresh look at V12b, January 1, 2027
def test_1_the_looks_are_about_the_job_in_the_sealed_start_and_its_way_back_is_approved():
    assert vs.ready(day(), END, START) == []
    for start in ({**START, "id": "/another"}, {**START, "face": "e" * 64}, {}, None, {"id": "/the/job"}):
        assert "sealed start" in vs.ready(day(), END, start)[0], start
    for over in ({"back": {"approved": False, "open": False}}, {"back": {"approved": True, "open": True}}, {"back": {}}):
        looks = day()
        looks[0].update(over)
        assert vs.verdict(looks, END)["verdict"] == "OK" and vs.ready(looks, END, START), over              # also while it looks every 300 s
    assert "every 300 seconds" in vs.ready(day(every=60), END, START)[0]
    assert "one job" in vs.ready([*day()[:-1], {**day()[-1], "job": "/another"}], END, START)[0]


def test_1_a_whole_day_is_a_day_and_not_a_number_of_looks():
    short = [look(END - timedelta(minutes=n), [EARLY], every=300) for n in range(41)]
    assert "whole day" in " ".join(vs.ready(short, END, START))
    half = [look(END - timedelta(minutes=30 * n), [EARLY], every=300) for n in range(40)]                  # 19.5 hours
    assert "whole day" in " ".join(vs.ready(half, END, START))
    same = [look(END - timedelta(minutes=55 * n), [EARLY], every=300) for n in range(26)] * 2              # one look twice is one look
    assert "only 2" in vs.ready(same, END, START)[0]


def failed(name, start, **over):
    return {**r(name, start), "status": "Failed", "end": None, "over": True, **over}


def test_3_one_failed_run_without_an_end_is_no_reason_to_go_back():
    at = DAY + timedelta(hours=3)
    later = [r("b", at + timedelta(hours=1)), r("c", at + timedelta(hours=2))]
    got = vs.verdict([look(END, [EARLY, failed("a", at), *later])], END)
    assert got["verdict"] == "OK" and got["last24h"] == pytest.approx((900 + 120) * vs.second() / 10_000)       # counted with the most that it can have been
    unproven = vs.verdict([look(END, [EARLY, failed("a", at, over=False), *later])], END)
    assert unproven["verdict"] == "HOLD" and "a run has no proven end" in unproven["why"]
    soon = vs.verdict([look(END, [EARLY, failed("a", at), r("b", at + timedelta(minutes=2))])], END)
    assert soon["verdict"] == "HOLD" and "whether b ran beside it is not known" in " ".join(soon["why"])
    seen = [look(at + timedelta(minutes=1), [EARLY, failed("a", at, over=False)]), look(END, [EARLY, failed("a", at), r("b", at + timedelta(minutes=2))])]
    assert vs.verdict(seen, END)["verdict"] == "OK"                                                        # a list showed it failed before b began
    beside = vs.verdict([look(END, [EARLY, r("long", at - timedelta(minutes=5), 10), failed("a", at)])], END)
    assert beside["verdict"] == "BACK"                                                                    # it began while another one was there: that is proven


@pytest.mark.parametrize("second", [16, 5])
def test_3_a_failed_run_that_a_look_saw_at_work_beside_another_stays_a_reason_to_go_back(second):
    """One look shows both at work. Later the first one is shown as failed, without an end: what was seen stays seen."""
    at = DAY + timedelta(hours=3)
    b = at + timedelta(minutes=second)
    both = look(b + timedelta(minutes=1), [EARLY, r("a", at, None), r("b", b, None)])
    later = look(END, [EARLY, failed("a", at), r("b", b, 4)])
    assert vs.verdict([both], b + timedelta(minutes=2))["verdict"] == "BACK"
    got = vs.verdict([both, later], END)
    assert got["verdict"] == "BACK" and "a and b ran at the same time" in got["why"]


def test_6_a_look_from_the_future_hides_no_proven_fault():
    two = [EARLY, r("a", DAY + timedelta(hours=1), 30), r("b", DAY + timedelta(hours=1, minutes=5))]
    got = vs.verdict([look(END, two), look(END + timedelta(days=3), two)], END)
    assert got["verdict"] == "BACK" and "1 looks are dated in the future" in got["why"]
    assert vs.verdict([look(END, [EARLY]), look(END + timedelta(days=3), [EARLY])], END)["verdict"] == "HOLD"
    assert vs.verdict([look(END, [EARLY], seen=(END + timedelta(seconds=1)).isoformat())], END)["verdict"] == "HOLD"


def test_3_only_what_touches_the_last_day_is_judged():
    """Two at once, three days ago: BACK then, and nothing of it today."""
    old, two = DAY - timedelta(days=2), [r("a", DAY - timedelta(days=2, hours=1), 30), r("b", DAY - timedelta(days=2, minutes=50), 5)]
    then = [look(old, [r("first", old - timedelta(days=2)), *two])]
    assert vs.verdict(then, old)["verdict"] == "BACK"
    today = [look(END - timedelta(minutes=30 * n), [*two, EARLY]) for n in range(48)]
    assert vs.verdict([*then, *today], END)["verdict"] == "OK"
    assert vs.verdict([{"at": old.isoformat()}, {**then[0], "job": "/another"}, *today], END)["verdict"] == "OK"     # nor an old look that is broken or about something else


def test_4_a_second_run_that_began_while_the_list_was_read_counts():
    at, seen = END - timedelta(seconds=20), END
    a, b = r("a", at - timedelta(minutes=3), None), r("b", at + timedelta(seconds=5), None)
    assert vs.verdict([look(at, [EARLY, a, b], seen=seen.isoformat())], END)["verdict"] == "BACK"
    assert vs.verdict([look(at, [EARLY, a, {**b, "status": "Succeeded", "end": (at + timedelta(seconds=9)).isoformat()}], seen=seen.isoformat())], END)["verdict"] == "BACK"
    assert vs.verdict([look(at, [EARLY, a, r("b", END + timedelta(seconds=30), None)], seen=seen.isoformat())], END)["verdict"] == "BACK"      # Azure's clock is ahead of the PC's
    for wrong in (None, "x", (at - timedelta(seconds=1)).isoformat()):
        assert vs.verdict([look(at, [EARLY], seen=wrong)], END)["verdict"] == "HOLD"


@pytest.mark.parametrize("odd", [{"start": "yesterday"}, {"end": "2027-01-13T05:00:00"}, {"end": "2020-01-01T00:00:00Z"}, {"start": None}, {"name": None}])
def test_6_one_time_that_cannot_be_read_hides_no_proven_fault(odd):
    two = [r("a", DAY + timedelta(hours=1), 30), r("b", DAY + timedelta(hours=1, minutes=5))]
    wrong = {**r("c", DAY + timedelta(hours=5)), **odd}
    got = vs.verdict([look(END, [EARLY, *two, wrong], logged=[])], END)
    assert got["verdict"] == "BACK" and "a and b ran at the same time" in got["why"] and len(got["why"]) > 1 and got["last24h"] is None
    assert vs.verdict([look(END, [EARLY, two[0], wrong], logged=[])], END)["verdict"] == "HOLD"


def test_6_a_broken_file_hides_no_proven_fault_and_is_hold_only_for_its_day(tmp_path, capsys):
    two = [EARLY, r("a", DAY + timedelta(hours=1), 30), r("b", DAY + timedelta(hours=1, minutes=5))]
    name = lambda t: tmp_path / f"look-{t:%Y%m%dT%H%M%S}000Z.json"  # noqa: E731
    name(END).write_text(json.dumps(look(END, two)))
    name(END - timedelta(hours=2)).write_text("{")
    assert vs.main(["watch", str(tmp_path)], END) == 3
    name(END).write_text(json.dumps(look(END, [EARLY])))
    assert vs.main(["watch", str(tmp_path)], END) == 2
    name(END - timedelta(hours=2)).rename(name(END - timedelta(days=3)))
    name(END - timedelta(hours=25)).write_text(json.dumps(look(END - timedelta(hours=25), [EARLY])))
    assert vs.main(["watch", str(tmp_path)], END) == 0


def test_1_sealing_reads_the_start_of_the_voice_job(tmp_path, capsys, monkeypatch):
    import seal_plan as sp
    if "schedule.ready(schedule.read_looks(a.looks), datetime.now(timezone.utc))" in Path(sp.__file__).read_text():
        assert vs.ready(day(), END)                                   # seal_plan.py does not hand over the start yet: so it always refuses
        pytest.skip("waits for the line in seal_plan.py")
    root, asked = Path(vs.__file__).resolve().parents[2], []
    (tmp_path / "v.json").write_text("{}")
    (tmp_path / "s.json").write_text(json.dumps({"voice": START}))
    monkeypatch.setattr(vs, "ready", lambda looks, now, start: asked.append(start) or ["stopped here"])
    assert sp.main([str(root / "deploy/r55/plans/4-voice-every-minute.json"), str(tmp_path / "v.json"), str(tmp_path / "out.json"), "--start", str(tmp_path / "s.json"), "--receipts", "r", "--looks", str(tmp_path)]) == 2
    assert "stopped here" in capsys.readouterr().out and asked == [START]


@pytest.mark.parametrize("broken", [{"runs": None}, {"runs": ["x"]}, {"seen": None}, {"job": None}, {"logged": None}, {"size": 5}, {"back": None}])
def test_6_a_broken_look_in_between_hides_no_proven_fault(broken):
    one, two = failed("f", DAY + timedelta(hours=9)), [r("a", DAY + timedelta(hours=1), 30), r("b", DAY + timedelta(hours=1, minutes=5))]
    for over in (END - timedelta(hours=3), END):                                                          # one in between, and the newest itself
        looks = [look(t, [EARLY, *two, one]) for t in (END - timedelta(hours=3), END - timedelta(hours=1), END)]
        next(x for x in looks if x["at"] == over.isoformat()).update(broken)
        got = vs.verdict(looks, END)
        assert got["verdict"] == "BACK" and "a and b ran at the same time" in got["why"], (over, got)


def test_only_a_counted_run_of_this_job_answers_a_name_in_the_lasting_log():
    """WorkSpace, V12b round 5, HIGH 1: a look from before the chain, or at another job, says nothing about a run that the log names."""
    def judge(*older, run=()):
        return vs.verdict([*older, look(END, [EARLY, *run], logged=["hidden-x1"])], END)
    hidden = r("hidden", END - timedelta(hours=3))
    assert judge(run=[hidden])["verdict"] == "OK"
    for older in ([look(END - timedelta(days=5), [EARLY, hidden], logged=[])] + [look(END - timedelta(days=2), [EARLY], logged=[])], [look(END - timedelta(hours=1), [EARLY, hidden], logged=[], job="/another/job")], []):
        got = judge(*older)
        assert got["verdict"] == "HOLD" and (any("in the lasting log and in no list" in w for w in got["why"]) or older[-1:] and older[-1]["job"] != "/the/job"), got
    assert judge(run=[{**hidden, "start": "yesterday"}])["verdict"] == "HOLD"                      # listed, but nobody knows when it ran


@pytest.mark.parametrize("an_hour", [1, 3, 4, 10])
def test_a_busy_healthy_job_is_ok_although_azures_list_ends_after_a_hundred_runs(an_hour):
    """Four days of looks. The oldest judged look names runs in its log that only looks from before the chain have seen."""
    runs = [r(f"n{i:05d}", END - timedelta(hours=96) + timedelta(minutes=60 / an_hour) * i) for i in range(96 * an_hour)]
    runs = [x for x in runs if x["end"] <= END.isoformat()]
    looks = []
    for h in range(0, 193):
        at = END - timedelta(minutes=30 * (192 - h))
        there = [x for x in runs if x["end"] <= at.isoformat()][-100:]
        if there:
            looks.append(look(at, there, logged=[x["name"] + "-x1" for x in runs if (at - timedelta(hours=26)).isoformat() <= x["start"] <= at.isoformat() and x["end"] <= at.isoformat()]))
    got = vs.verdict(looks, END)
    assert got["verdict"] == "OK", got["why"]
    if an_hour == 10:                                                                    # the same older look no longer counts if the run reached into the judged day, or is about another job
        name = next(n for n in looks[-48]["logged"] if all(n[:-3] != x["name"] for y in looks[-49:] for x in y["runs"]))
        for y in looks:
            y["runs"] = [x for x in y["runs"] if x["name"] != name[:-3]]
        assert vs.verdict(looks, END)["verdict"] == "HOLD"


@pytest.mark.parametrize("shown,good", [(25, True), (23, False), (None, False)], ids=["over in a list before the judged day", "over only in a later list", "never shown as over"])
def test_a_failed_run_without_an_end_answers_the_log_only_if_a_list_proves_it_was_over_before_the_judged_day(shown, good):
    """WorkSpace, V12b round 6: its start and a time limit prove nothing about when it ended."""
    first = END - vs.DAY
    failed = {"name": "failed", "status": "Failed", "start": (first - timedelta(hours=3)).isoformat(), "end": None}
    looks = [look(END - timedelta(hours=27), [EARLY, {**failed, "status": "Running"}], logged=[])]
    if shown:
        looks.append(look(END - timedelta(hours=shown), [EARLY, {**failed, "over": True}] if shown == 25 else [EARLY], logged=[]))
        if shown == 23:                                                                    # an older look saw it fail, but not yet that it was over
            looks.insert(1, look(END - timedelta(hours=26), [EARLY, {**failed}], logged=[]))
    looks += [look(END - timedelta(hours=24, minutes=30), [EARLY], logged=[]), look(END - timedelta(minutes=5), [EARLY], logged=["failed-x1"]), look(END, [EARLY], logged=[])]
    got = vs.verdict(looks, END)
    assert any("in the lasting log and in no list" in w for w in got["why"]) is not good, got


def test_a_failed_run_that_was_seen_over_only_inside_the_judged_day_is_not_taken_as_over_before_it():
    """Its start and the limit of 900 seconds lie before the judged day, but the list that showed it as over was read inside that day."""
    first = END - vs.DAY
    ago = lambda m: (first - timedelta(minutes=m)).isoformat()  # noqa: E731
    failed = {"name": "failed", "status": "Failed", "start": ago(40), "end": None, "over": True}
    looks = [look(first - timedelta(minutes=2), [EARLY, failed], logged=[], seen=ago(-5)), look(first - timedelta(minutes=1), [EARLY], logged=[], seen=ago(-6)),
             look(END - timedelta(minutes=5), [EARLY], logged=["failed-x1"]), look(END, [EARLY], logged=[])]
    got = vs.verdict(looks, END)
    assert got["verdict"] == "HOLD" and any("in the lasting log and in no list" in w for w in got["why"]), got
    looks[0].update(seen=ago(1), proven=ago(1))                                            # the same list and its proof, before the judged day
    assert vs.verdict(looks, END)["verdict"] == "OK"


@pytest.mark.parametrize("proven,good", [(1, True), (0, True), (-1, False), (-5, False), (None, False), ("x", False), (2, False)])
def test_the_proof_that_a_failed_run_is_over_must_also_come_before_the_judged_day(proven, good):
    """WorkSpace, V12b round 7: the list was read before the day, but that no copy is left was proven only after it began."""
    first = END - vs.DAY
    ago = lambda m: (first - timedelta(minutes=m)).isoformat() if isinstance(m, int) else m  # noqa: E731
    failed = {"name": "failed", "status": "Failed", "start": ago(40), "end": None, "over": True}
    looks = [look(first - timedelta(minutes=3), [EARLY, failed], logged=[], seen=ago(1), proven=ago(proven)), look(first - timedelta(minutes=1), [EARLY], logged=[], seen=ago(0)),
             look(END - timedelta(minutes=5), [EARLY], logged=["failed-x1"]), look(END, [EARLY], logged=[])]
    got = vs.verdict(looks, END)
    assert got["verdict"] == ("OK" if good else "HOLD") and any("in the lasting log and in no list" in w for w in got["why"]) is not good, got
    del looks[0]["proven"]                                                                 # a look that does not say when its proof came
    assert vs.verdict(looks, END)["verdict"] == "HOLD"


@pytest.mark.parametrize("proven,later,good", [(1, None, True), (0, None, True), (-5, None, False), (None, None, False), (-5, 10, False), (-5, 5, False)])
def test_the_last_look_before_the_judged_day_needs_the_same_proof_as_an_older_one(proven, later, good):
    """A fresh reviewer, round 8: with looks 30 minutes apart, the look that crosses the border is the last one before it, and the limit answered for it."""
    first = END - vs.DAY
    ago = lambda m: (first - timedelta(minutes=m)).isoformat()  # noqa: E731
    failed = {"name": "failed", "status": "Failed", "start": ago(80), "end": None, "over": True}
    looks = [look(first - timedelta(minutes=3), [failed, EARLY], logged=[], seen=ago(1), proven=None if proven is None else ago(proven))]
    if proven is None:
        del looks[0]["proven"]
    if later:                                                                              # shown as over again, or still not over, inside the day
        looks.append(look(first + timedelta(hours=later), [failed if later == 10 else {**failed, "over": False}, EARLY], logged=[]))
    looks += [look(END - timedelta(minutes=5), [EARLY], logged=["failed-x1"]), look(END, [EARLY], logged=[])]
    got = vs.verdict(looks, END)
    assert got["verdict"] == ("OK" if good else "HOLD") and any("in the lasting log and in no list" in w for w in got["why"]) is not good, got


def test_a_look_inside_the_judged_day_that_still_shows_a_copy_ends_an_early_proof():
    first = END - vs.DAY
    failed = {"name": "failed", "status": "Failed", "start": (first - timedelta(minutes=80)).isoformat(), "end": None, "over": True}
    def judged(word):
        return vs.verdict([look(first - timedelta(minutes=30), [failed, EARLY], logged=[]), look(first + timedelta(hours=5), [{**failed, "over": word}, EARLY], logged=[]),
                           look(first + timedelta(hours=10), [failed, EARLY], logged=[]), look(END - timedelta(minutes=5), [EARLY], logged=["failed-x1"]), look(END, [EARLY], logged=[])], END)
    assert judged(True)["verdict"] == "OK" and judged(False)["verdict"] == "HOLD" and any("in the lasting log and in no list" in w for w in judged(False)["why"])


def test_an_early_proof_ends_when_a_later_look_contradicts_it():
    first = END - vs.DAY
    ago = lambda m: (first - timedelta(minutes=m)).isoformat()  # noqa: E731
    failed = {"name": "failed", "status": "Failed", "start": ago(300), "end": None, "over": True}
    looks = [look(first - timedelta(minutes=200), [failed, EARLY], logged=[]), look(first - timedelta(minutes=100), [{**failed, "status": "Running", "over": False}, EARLY], logged=[]),
             look(first - timedelta(minutes=4), [failed, EARLY], logged=[], seen=ago(3), proven=ago(-5)), look(first - timedelta(minutes=2), [EARLY], logged=[]),
             look(END - timedelta(minutes=5), [EARLY], logged=["failed-x1"]), look(END, [EARLY], logged=[])]
    got = vs.verdict(looks, END)
    assert got["verdict"] == "HOLD" and any("in the lasting log and in no list" in w for w in got["why"]), got
