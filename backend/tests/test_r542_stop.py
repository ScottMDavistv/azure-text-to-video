"""Release 5.4.2: the owner's "Stop the services" and "Start the services" for voice-overs, translations, logos and looks."""
import pytest
from azure.core.exceptions import ServiceRequestError

import film_version_routes as fvr
import film_versions as fv
import finishing_job_main as fj
from test_r54_part2 import OTHER_H, OWNER_H, approved, begun, gave, make, reason, studio, vid, world      # noqa: F401  (fixtures)


# ------------------------------------------------------------------ the table's rules
def test_nothing_is_approved_or_run_after_a_stop_and_all_of_it_goes_on_after_start(world):      # noqa: F811
    store, limits, clock, _ = world
    approved(store, limits, 1)
    begun(store, limits, 2)
    store.switch(stop=True)
    at = store.switch_state()["stoppedAt"]
    clock.go(minutes=1)
    store.switch(stop=True)
    assert store.stopped() and store.switch_state()["stoppedAt"] == at                              # the first time is kept
    money = store.money(limits)
    assert reason(store.approve, vid(2), limits) == "services_stopped" and store.get(vid(2))["state"] == "intent"
    assert reason(begun, store, limits, 3) == "services_stopped" and store.get(vid(3)) is None
    assert store.claim(vid(1), limits) == ("drop", None) and store.get(vid(1))["state"] == "approved" and store.money(limits) == money
    store.switch(stop=False)
    store.switch(stop=False)
    assert not store.stopped() and store.approve(vid(2), limits)["state"] == "approved"
    assert store.claim(vid(1), limits)[0] == "work"


def test_a_stop_between_the_read_and_the_write_wins(world):      # noqa: F811
    store, limits, _, table = world
    begun(store, limits, 1)
    table.during = lambda: fv.Store(table, clock=store.clock).switch(stop=True)
    assert reason(store.approve, vid(1), limits) == "services_stopped" and store.money(limits)["reserved_micro"] == 0
    store.switch(stop=False)
    store.approve(vid(1), limits)
    table.during = lambda: fv.Store(table, clock=store.clock).switch(stop=True)
    assert store.claim(vid(1), limits) == ("drop", None) and store.money(limits)["spent_micro"] == 0 and store.get(vid(1))["runs"] == 0


def test_a_stop_survives_midnight(world):      # noqa: F811
    store, limits, clock, _ = world
    approved(store, limits)
    store.switch(stop=True)
    clock.go(days=2)
    assert store.stopped() and store.claim(vid(1), limits)[0] == "drop"


def test_the_runs_of_a_day_are_counted_and_start_again_at_midnight(world):      # noqa: F811
    store, limits, clock, _ = world
    for n in (1, 2):
        approved(store, limits, n)
        _, mine = store.claim(vid(n), limits)
        assert store.finish(mine, "ready", receipt=gave(n), used=1)
    assert store.switch_state()["runs"] == 2
    clock.go(days=1)
    assert store.switch_state()["runs"] == 0


# ------------------------------------------------------------------ through the API and the job
def press(st, what, headers=OWNER_H):
    return st.s.api.post(st.url("film-services/" + what), headers=headers)


def test_stop_empties_the_queue_and_start_sends_every_approved_one_again(studio):      # noqa: F811
    st = studio
    st.made()
    got = press(st, "stop")
    st.checked("lv-services-stop", got, {})
    doc = got.json()
    assert got.status_code == 200 and st.queue.rows == [] and (doc["stopped"], doc["running"], doc["waiting"], doc["messages"], doc["failed"]) == (True, 0, 1, 0, [])
    assert st.run()[1]["idle"] is True
    st.checked("lv-services", st.get("film-services"))
    got = press(st, "start")
    st.checked("lv-services-start", got, {})
    assert got.json()["stopped"] is False and [r["content"] for r in st.queue.rows] == [vid(1)]
    press(st, "start")                                                                              # pressed twice: one message too many
    assert st.run()[1]["state"] == "ready" and st.run()[1]["state"] == "final" and st.queue.rows == []
    assert st.get("film-services").json()["runs_today"] == 1


def test_a_stop_holds_even_when_the_queue_cannot_be_emptied(studio):      # noqa: F811
    st = studio
    st.made()
    st.queue.down = True
    got = press(st, "stop")
    assert got.status_code == 200 and got.json()["stopped"] is True and got.json()["messages"] is None
    st.queue.down = False
    assert st.run()[1]["state"] == "final" and st.get(f"film-versions/{vid(1)}").json()["state"] == "approved" and st.queue.rows == []
    st.queue.down = True
    assert press(st, "start").status_code == 503                                                    # said, and safe to press again
    st.queue.down = False
    assert press(st, "start").status_code == 200 and st.run()[1]["state"] == "ready"


def test_nothing_new_is_approved_while_stopped(studio):      # noqa: F811
    st = studio
    doc = st.ask(st.upload().json()["image"])
    seen = st.preview(doc).json()
    press(st, "stop")
    got = st.approve(doc, seen)
    assert got.status_code == 409 and "services_stopped" in got.text and st.queue.rows == [] and [k for k in st.table.rows if k[1].startswith("version:")] == []


def test_a_stop_ends_a_run_before_it_stores_anything(studio, monkeypatch):      # noqa: F811
    st = studio
    st.made()
    real, before = fj.fm.make_film, len(st.outputs.objects)

    def slow(*a, **kw):
        made = real(*a, **kw)
        assert press(st, "stop").json()["running"] == 1
        return made
    monkeypatch.setattr(fj.fm, "make_film", slow)
    got = st.run()[1]
    assert got["reason"] == "services_stopped" and len(st.outputs.objects) == before
    doc = st.get("film-services").json()
    assert (doc["running"], doc["running_until"], doc["waiting"]) == (0, None, 1)
    monkeypatch.setattr(fj.fm, "make_film", real)
    press(st, "start")
    assert st.run()[1]["state"] == "ready"


def test_the_stop_is_looked_at_before_every_paid_call():
    calls, stopped = [], [False]

    class Paid:
        limit = 3

        def speak(self, *a, **kw):
            calls.append((a, kw))
            return b"x"

    def check():
        if stopped[0]:
            raise fj.TryAgain("services_stopped")
    s = fj._Until(Paid(), check)
    assert s.speak("a", voice="b") == b"x" and s.limit == 3
    stopped[0] = True
    with pytest.raises(fj.TryAgain, match="services_stopped"):
        s.speak("c")
    assert calls == [(("a",), {"voice": "b"})]


def test_only_the_owner_may_press_or_read(studio):      # noqa: F811
    st = studio
    assert {press(st, "stop", OTHER_H).status_code, press(st, "start", OTHER_H).status_code, st.get("film-services", headers=OTHER_H).status_code} <= {403, 404}
    assert not fv.Store(st.table).stopped() and press(st, "pause").status_code in (404, 405)


def test_start_needs_the_scope_and_stop_does_not(studio, monkeypatch):      # noqa: F811
    st = studio
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "all")
    assert press(st, "stop").status_code == 200 and press(st, "start").status_code == 503 and fv.Store(st.table).stopped()


def test_an_unreadable_table_is_never_said_to_be_stopped(studio, monkeypatch):      # noqa: F811
    st = studio

    def down():
        raise ServiceRequestError("synthetic")
    monkeypatch.setattr(fvr, "_versions_table", down)
    assert press(st, "stop").status_code == 503
