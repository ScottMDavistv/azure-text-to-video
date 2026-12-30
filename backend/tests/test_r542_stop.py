"""Release 5.4.2: the owner's "Stop the services" and "Start the services", and the one project that may have versions.

WorkSpace's HIGHs on 543a0a7: no interleaving of Stop, Start and an approval loses approved work; a run looks before every
paid call; only the one project's owner; what 5.4.0 counted stays; and Stop works with broken settings."""
import json
from uuid import uuid4

import pytest
from azure.core.exceptions import ServiceRequestError

import film_version_routes as fvr
import film_versions as fv
import finishing_job_main as fj
import finishing_services as fs
from test_r54_part2 import OTHER_H, OWNER_H, P1, PROJECT, approved, begun, gave, make, reason, studio, vid, world      # noqa: F401  (fixtures)


def stop(store):
    n = store.stop(P1)
    assert store.emptied(P1, n)
    return n


# ------------------------------------------------------------------ the table's rules
def test_nothing_is_approved_or_run_after_a_stop_and_all_of_it_goes_on_after_start(world):      # noqa: F811
    store, limits, clock, _ = world
    approved(store, limits, 1)
    begun(store, limits, 2)
    n, at = stop(store), store.state(P1)["stoppedAt"]
    clock.go(minutes=1)
    assert stop(store) == n + 1 and store.state(P1)["stoppedAt"] == at                              # every press counts; the first time is kept
    money = store.money(P1, limits)
    assert reason(store.approve, vid(2), limits) == "services_stopped" and store.get(vid(2))["state"] == "intent"
    assert reason(begun, store, limits, 3) == "services_stopped" and store.get(vid(3)) is None
    assert store.claim(vid(1), limits) == ("later", 300) and store.get(vid(1))["state"] == "approved" and store.money(P1, limits) == money
    store.start(P1, n + 1)
    store.start(P1, n + 1)
    assert store.approve(vid(2), limits, stops=n + 1)["state"] == "approved" and store.claim(vid(1), limits)[0] == "work"


def test_start_waits_for_the_emptying_of_the_last_stop(world):      # noqa: F811
    store, *_ = world
    first = store.stop(P1)
    assert reason(store.start, P1, first) == "stop_not_finished"
    second = store.stop(P1)
    assert not store.emptied(P1, first) and reason(store.start, P1, first) == "stop_not_finished"      # the first press cannot speak for the second
    assert store.emptied(P1, second) and reason(store.start, P1, first) == "stop_not_finished"
    store.start(P1, second)
    assert store.state(P1)["stoppedAt"] is None and not store.state(P1)["stops"] == 0


def test_a_stop_between_the_read_and_the_write_wins(world):      # noqa: F811
    store, limits, _, table = world
    begun(store, limits, 1)
    table.during = lambda: fv.Store(table, clock=store.clock).stop(P1)
    assert reason(store.approve, vid(1), limits) == "services_stopped" and store.money(P1, limits)["reserved_micro"] == 0
    n = stop(store)
    store.start(P1, n)
    store.approve(vid(1), limits, stops=n)
    table.during = lambda: fv.Store(table, clock=store.clock).stop(P1)
    assert store.claim(vid(1), limits) == ("later", 300) and store.money(P1, limits)["spent_micro"] == 0 and store.get(vid(1))["runs"] == 0


def test_an_approval_whose_message_was_sent_before_a_stop_is_never_committed_after_start(world):      # noqa: F811
    store, limits, *_ = world
    begun(store, limits, 1)
    before = store.state(P1)["stops"]                                                               # its message is sent here, and the Stop empties the queue
    store.start(P1, stop(store))
    assert reason(store.approve, vid(1), limits, stops=before) == "services_stopped" and store.get(vid(1))["state"] == "intent"
    assert store.approve(vid(1), limits, stops=store.state(P1)["stops"])["state"] == "approved"     # sent again, with a new message


def test_a_run_from_before_a_stop_is_not_revived_by_a_quick_start(world):      # noqa: F811
    store, limits, *_ = world
    approved(store, limits)
    _, mine = store.claim(vid(1), limits)
    assert not store.stopped_for(mine)
    store.start(P1, stop(store))
    assert store.stopped_for(mine)
    store.give_back(mine, "services_stopped")
    _, new = store.claim(vid(1), limits)
    assert new["runs"] == 2 and not store.stopped_for(new)


def test_a_result_that_was_whole_before_the_stop_is_kept(world):      # noqa: F811
    store, limits, *_ = world
    approved(store, limits)
    _, mine = store.claim(vid(1), limits)
    stop(store)
    assert store.finish(mine, "ready", receipt=gave(), used=1) and store.get(vid(1))["state"] == "ready"


def test_a_stop_survives_midnight_and_the_runs_of_a_day_do_not(world):      # noqa: F811
    store, limits, clock, _ = world
    approved(store, limits)
    _, mine = store.claim(vid(1), limits)
    store.finish(mine, "ready", receipt=gave(), used=1)
    n = stop(store)
    assert store.state(P1)["runs"] == 1
    clock.go(days=2)
    b = store.state(P1)
    assert (b["runs"], b["stops"], b["emptied"]) == (0, n, True) and b["stoppedAt"]


def test_lost_work_is_found_again_and_only_after_a_while(world):      # noqa: F811
    store, limits, clock, _ = world
    approved(store, limits, 1)
    approved(store, limits, 2)
    _, mine = store.claim(vid(2), limits)
    assert store.wake(P1) == []
    clock.go(minutes=21)
    assert store.wake(P1) == [vid(1)] or sorted(store.wake(P1)) == [vid(1), vid(2)]
    assert vid(1) not in store.wake(P1)                                                             # noted: not again at once
    clock.go(minutes=60)
    stop(store)
    assert store.wake(P1) == []


def test_only_the_one_project_may_have_versions(world):      # noqa: F811
    store, limits, *_ = world
    other = str(uuid4())
    assert reason(begun, store, limits, 1, project=other) == "versions_off"
    begun(store, limits, 1)
    limits.project = other
    assert reason(store.approve, vid(1), limits) == "versions_off"
    limits.project = P1
    store.approve(vid(1), limits)
    limits.project = other
    assert store.claim(vid(1), limits) == ("held", None)
    limits.project = None
    assert store.claim(vid(1), limits) == ("held", None) and reason(begun, store, limits, 2) == "versions_off"


def test_what_the_release_before_counted_stays(world):      # noqa: F811
    store, limits, _, table = world
    old = {"project": P1, "day": store.clock().date().isoformat(), "spent": 5, "reserved": 0, "previewSpent": 0, "previewReserved": 0, "stored": 1234}
    table.rows.clear()
    store._commit(("budget:" + P1, old, None), (f"upload:{P1}:a", {"project": P1, "size": 1234, "at": store.clock().isoformat()}, None))
    store.count_upload(P1, "a", 1234, limits)                                                       # the same picture again
    store.count_upload(P1, "b", 6, limits)
    assert store.money(P1, limits)["stored_bytes"] == 1240 and store.money(P1, limits)["spent_micro"] == 5
    n = stop(store)
    assert store.state(P1)["stored"] == 1240 and n == 1


# ------------------------------------------------------------------ through the API and the job
def press(st, what, headers=OWNER_H, project=None):
    url = st.url("film-services/" + what)
    return st.s.api.post(url.replace(PROJECT, project) if project else url, headers=headers)


def test_stop_empties_the_queue_and_start_sends_every_approved_one_again(studio):      # noqa: F811
    st = studio
    st.made()
    got = press(st, "stop")
    st.checked("lv-services-stop", got, {})
    doc = got.json()
    assert got.status_code == 200 and st.queue.rows == [] and [doc[k] for k in ("stopped", "emptied", "running", "waiting", "messages", "failed")] == [True, True, 0, 1, 0, []]
    assert st.run()[1]["idle"] is True
    st.checked("lv-services", st.get("film-services"))
    got = press(st, "start")
    st.checked("lv-services-start", got, {})
    assert got.json()["stopped"] is False and [r["content"] for r in st.queue.rows] == [vid(1)]
    press(st, "start")                                                                              # pressed twice: nothing more to do
    assert st.run()[1]["state"] == "ready" and st.queue.rows == []
    assert st.get("film-services").json()["runs_today"] == 1


def test_a_stop_holds_when_the_queue_cannot_be_emptied_and_says_so(studio):      # noqa: F811
    st = studio
    st.made()
    st.queue.down = True
    got = press(st, "stop")
    st.checked("lv-services-stop", got, {})
    assert [got.json()[k] for k in ("stopped", "emptied", "messages")] == [True, False, None]
    st.queue.down = False
    assert st.run()[1]["state"] == "waiting" and len(st.queue.rows) == 1                            # a message that was left does nothing and is kept
    assert press(st, "start").json()["detail"]["code"] == "stop_not_finished"
    assert press(st, "stop").json()["emptied"] is True
    st.queue.down = True
    assert press(st, "start").status_code == 503 and st.get("film-services").json()["stopped"] is True      # no message, so not open
    st.queue.down = False
    assert press(st, "start").status_code == 200 and st.run()[1]["state"] == "ready"


def test_a_run_that_was_working_at_the_stop_has_a_message_after_start(studio, monkeypatch):      # noqa: F811
    st = studio
    st.made()
    real, before = fj.fm.make_film, len(st.outputs.objects)

    def slow(*a, **kw):                                                                             # Stop and Start both while it works
        made = real(*a, **kw)
        assert press(st, "stop").json()["running"] == 1 and st.queue.rows == []
        assert press(st, "start").status_code == 200 and len(st.queue.rows) == 1
        return made
    monkeypatch.setattr(fj.fm, "make_film", slow)
    monkeypatch.setattr(type(st.queue), "update_message", lambda *a, **k: None)                    # its own message is gone
    got = st.run()[1]
    assert got["reason"] == "services_stopped" and len(st.outputs.objects) == before                # nothing was stored by the stopped run
    monkeypatch.setattr(fj.fm, "make_film", real)
    assert st.run()[1]["state"] == "ready"


def test_the_first_stop_that_hangs_never_empties_what_a_later_start_sent(studio, monkeypatch):      # noqa: F811
    st = studio
    st.made()
    real, once = fv.Store.stop, []

    def hang(self, project):
        number = real(self, project)
        if not once:                                                                                # this one goes on only after a second Stop and a Start
            once.append(1)
            assert press(st, "stop").json()["emptied"] is True and press(st, "start").status_code == 200
        return number
    monkeypatch.setattr(fv.Store, "stop", hang)
    press(st, "stop")
    assert [r["content"] for r in st.queue.rows] == [vid(1)] and st.get("film-services").json()["stopped"] is False
    assert st.run()[1]["state"] == "ready"


def test_nothing_new_is_approved_while_stopped_and_the_same_request_works_after_start(studio):      # noqa: F811
    st = studio
    doc = st.ask(st.upload().json()["image"])
    seen = st.preview(doc).json()
    press(st, "stop")
    got = st.approve(doc, seen)
    assert got.status_code == 409 and "services_stopped" in got.text and st.queue.rows == []
    press(st, "start")
    assert st.approve(doc, seen).json()["state"] == "approved" and st.run()[1]["state"] == "ready"


def test_a_lost_message_is_sent_again_when_studio_reads(studio):      # noqa: F811
    st = studio
    st.made()
    st.queue.rows.clear()
    assert st.get("film-versions").status_code == 200 and st.queue.rows == []
    st.s.clock.t += fv.WAKE_AFTER
    st.get("film-versions")
    st.get("film-versions")
    assert [r["content"] for r in st.queue.rows] == [vid(1)]


class _Azure:
    """Counts what is really paid: every request that carries text."""

    def __init__(self, during=None):
        self.paid, self.during = 0, during or {}

    def __call__(self, url, *, headers, body, limit):
        self.paid += 1
        hook = self.during.pop(self.paid, None)
        if hook:
            hook()
        return 200, json.dumps([{"translations": [{"text": "x"}]} for _ in json.loads(body)]).encode()


def test_the_stop_is_looked_at_before_every_request_not_only_every_method(monkeypatch):
    stopped = [False]

    def check():
        if stopped[0]:
            raise fj.TryAgain("services_stopped")
    azure = _Azure({1: lambda: stopped.__setitem__(0, True)})                                       # Stop while the first of several requests is on its way
    monkeypatch.setattr(fs, "settings", lambda env: env)
    monkeypatch.setattr(fs.Services, "_prove", lambda *a: None)
    env = {"STUDIO_TRANSLATOR_RESOURCE": "r", "STUDIO_TRANSLATOR_HOST": "https://x", "STUDIO_TRANSLATOR_SKU": "S1/eastus"}
    s = fs.Services(env, lambda scope: "t", fs.Meter(before=check, translate=10**6), post=azure)
    with pytest.raises(fj.TryAgain, match="services_stopped"):
        s.translate(["a" * 900] * (3 * fs.TEXTS_AT_ONCE), "en", "fr")
    assert azure.paid == 1
    # and after the slow steps before a request: the token and the proof of the account
    stopped[0] = False
    azure = _Azure()
    s = fs.Services(env, lambda scope: stopped.__setitem__(0, True) or "t", fs.Meter(before=check, translate=10**6), post=azure)
    with pytest.raises(fj.TryAgain):
        s.translate(["a"], "en", "fr")
    assert azure.paid == 0


def test_only_the_owner_of_the_one_project_may_press_or_read(studio, monkeypatch):      # noqa: F811
    st = studio
    assert {press(st, "stop", OTHER_H).status_code, press(st, "start", OTHER_H).status_code, st.get("film-services", headers=OTHER_H).status_code} == {403}
    assert fv.Store(st.table).state(PROJECT)["stops"] == 0 and press(st, "pause").status_code in (404, 405)
    monkeypatch.setenv("STUDIO_FINISHING_PROJECT", str(uuid4()))                                    # the owner of any other project
    assert press(st, "stop").json() == st.get("film-services").json() == {"installed": False}
    assert press(st, "start").status_code == 404 and st.get("film-versions").status_code == 404
    assert fv.Store(st.table).state(PROJECT)["stops"] == 0


@pytest.mark.parametrize("name,value", [("STUDIO_FINISHING_DAILY_MICRO", "x"), ("STUDIO_FINISHING_PRICES_READ", ""), ("STUDIO_VERSIONS_CONTAINER", ""), ("STUDIO_FINISHING_PROJECT", "broken")])
def test_stop_works_with_a_broken_setting_while_a_job_is_active(studio, monkeypatch, name, value):      # noqa: F811
    st = studio
    st.made()
    fv.Store(st.table).claim(vid(1), fv.Limits(st.env))
    monkeypatch.setenv(name, value)
    got = press(st, "stop")
    st.checked("lv-services-stop", got, {})
    assert [got.json()[k] for k in ("stopped", "emptied", "running", "money")] == [True, True, 1, None] and st.queue.rows == []
    st.checked("lv-services", st.get("film-services"))
    assert press(st, "start").status_code == 404 and st.get("film-services").json()["stopped"] is True


def test_not_installed_is_said_only_when_no_part_of_it_is_there(studio, monkeypatch):      # noqa: F811
    st = studio
    for name in ("STUDIO_FINISHING_PROJECT", "STUDIO_FINISHING_QUEUE", "STUDIO_VERSIONS_CONTAINER"):
        assert press(st, "stop").status_code == 200
        monkeypatch.delenv(name)
    got = press(st, "stop")
    st.checked("lv-services-stop", got, {})
    assert got.json() == {"installed": False} and press(st, "stop", OTHER_H).status_code == 403


def test_start_needs_the_scope_and_stop_does_not(studio, monkeypatch):      # noqa: F811
    st = studio
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "all")
    assert press(st, "stop").status_code == 200 and press(st, "start").status_code == 503 and fv.Store(st.table).state(PROJECT)["stoppedAt"]


def test_an_unreadable_table_is_never_said_to_be_stopped(studio, monkeypatch):      # noqa: F811
    def down():
        raise ServiceRequestError("synthetic")
    monkeypatch.setattr(fvr, "_versions_table", down)
    assert press(studio, "stop").status_code == 503
