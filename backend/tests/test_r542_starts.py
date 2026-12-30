"""Release 5.4.2: every start of the finishing job is counted before it happens (WorkSpace's HIGH of Dec 30).

What must hold on any day, whatever a start does or fails to do: runs paid from the daily limit plus every start that
nothing paid for, each at the full longest time, stay within the daily limit. No approved work or message is lost."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import film_version_routes as fvr
import film_versions as fv
from test_r54_part2 import (ENV, P1, PROJECT, Clock, Table, approved, begun, budget, gave, reason, make, studio, vid)      # noqa: F401  (fixtures)

# the values of the live update: $3.00 a day, $1.10 of it held back, $0.054 for the longest start (900 s, 2 vCPU, 4 GiB)
LIVE = {**ENV, "STUDIO_FINISHING_DAILY_MICRO": "3000000", "STUDIO_FINISHING_HELD_BACK_MICRO": "1100000", "STUDIO_FINISHING_RUN_MICRO": "54000",
        "STUDIO_FINISHING_PREVIEW_MICRO": "1000000"}
NOON = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def live():
    clock, table = Clock(NOON), Table()
    table.clock = clock
    return fv.Store(table, clock=clock), fv.Limits(LIVE), clock, table


def unpaid(store):
    return store._starts()[0]["unpaid"]


def test_the_longest_start_costs_what_the_settings_say():
    micro = fv.RUN_SECONDS * (2 * 24 + 4 * 3)                                     # millionths of a dollar for a vCPU second and a GiB second
    assert micro == 54_000 == fv.Limits(LIVE).run and fv.Limits(LIVE).held_back // micro == 20
    assert 20 * micro + (fv.Limits(LIVE).daily - fv.Limits(LIVE).held_back) <= fv.Limits(LIVE).daily


def test_starts_that_never_reach_our_code_end_at_the_held_back_part(live):
    """Nothing ever comes back from them: no table write, no message read, no run. A whole day of asking again."""
    store, limits, clock, _ = live
    asked = 0
    for _ in range(24 * 60 - 12 * 60):                                            # every minute until midnight UTC
        asked += store.count_start(limits)
        clock.go(minutes=1)
        if clock().date() != NOON.date():
            break
    assert asked == 20 and asked * limits.run <= limits.held_back


def test_paid_and_unpaid_starts_together_stay_within_the_daily_limit(live):
    """Runs until the money is used, mixed with starts that pay for nothing, in every order."""
    store, limits, clock, _ = live
    starts = n = 0
    while n < 400:
        n += 1
        starts += store.count_start(limits)                                       # one that hangs or fails before anything
        if not store.count_start(limits):
            break
        starts += 1
        try:
            approved(store, limits, n)
        except fv.VersionRefused as no:
            assert str(no) == "daily_limit_reached"
            break
        _, mine = store.claim(vid(n), limits)
        assert store.finish(mine, "ready", receipt=gave(n), used=1)
        clock.go(seconds=30)
    assert clock().date() == NOON.date() and starts > 20
    assert budget(store)["spent"] + unpaid(store) * limits.run <= limits.daily
    assert starts * limits.run <= limits.daily                                    # even if every start took its longest time


def test_a_run_takes_its_own_start_off_the_count_in_the_same_write(live):
    store, limits, _, table = live
    assert store.count_start(limits) and store.count_start(limits) and unpaid(store) == 2
    approved(store, limits)
    seen = []
    real = table.submit_transaction
    table.submit_transaction = lambda ops, **kw: (seen.append(sorted(o[1]["RowKey"].partition(":")[0] for o in ops)), real(ops, **kw))[1]
    assert store.claim(vid(1), limits)[0] == "work" and unpaid(store) == 1
    assert seen == [["budget", "run", "starts", "version"]]


def test_a_message_that_pays_for_no_run_leaves_its_start_counted(live):
    store, limits, clock, _ = live
    begun(store, limits)
    store.count_start(limits)
    assert store.claim(vid(1), limits)[0] == "later" and unpaid(store) == 1
    clock.go(minutes=20)
    assert store.claim(vid(1), limits)[0] == "drop" and store.claim(vid(9), limits)[0] == "drop" and unpaid(store) == 1


def test_a_start_from_yesterday_never_takes_one_of_today_off(live):
    store, limits, clock, _ = live
    clock.at = datetime(2026, 12, 30, 23, 50, tzinfo=timezone.utc)
    approved(store, limits)
    assert store.count_start(limits)
    clock.go(minutes=15)
    assert unpaid(store) == 0 and store.count_start(limits) and unpaid(store) == 1      # another one, today
    assert store.claim(vid(1), limits)[0] == "work" and unpaid(store) == 1
    clock.go(hours=2)
    approved(store, limits, 2)
    assert store.claim(vid(2), limits)[0] == "work" and unpaid(store) == 0


def test_two_requests_at_once_never_share_a_count(live):
    store, limits, _, table = live
    for _ in range(19):
        assert store.count_start(limits)
    other = []
    table.during = lambda: other.append(fv.Store(table, clock=store.clock).count_start(limits))
    assert (store.count_start(limits), other) == (False, [True]) and unpaid(store) == 20


def test_approved_work_waits_at_the_limit_and_goes_on_the_next_day(live):
    store, limits, clock, table = live
    approved(store, limits)
    while store.count_start(limits):
        pass
    before = json.loads(table.rows[(fv.PARTITION, "version:" + vid(1))]["doc"])
    assert not store.can_start(limits) and not store.count_start(limits, again=True)
    clock.go(hours=13)
    assert json.loads(table.rows[(fv.PARTITION, "version:" + vid(1))]["doc"]) == before and store.waiting([store.get(vid(1))])
    assert store.count_start(limits, again=True) and store.claim(vid(1), limits)[0] == "work"


def test_starting_again_waits_longer_each_time(live):
    store, limits, clock, _ = live
    assert store.count_start(limits)
    waits = []
    for _ in range(6):
        n = 0
        while not store.count_start(limits, again=True):
            clock.go(minutes=1)
            n += 1
        waits.append(n)
    assert waits == [2, 4, 8, 15, 30, 30]


def test_too_small_a_held_back_part_turns_the_feature_off():
    assert reason(fv.Limits, {**LIVE, "STUDIO_FINISHING_HELD_BACK_MICRO": "53999"}) == "versions_off"


# ------------------------------------------------------------------ through the API
def test_one_approval_asks_once_after_the_message_and_the_approval(studio):      # noqa: F811
    st = studio
    st.made()
    assert len(st.started) == 1 and unpaid(fv.Store(st.table)) == 1
    assert st.run()[1]["state"] == "ready" and unpaid(fv.Store(st.table)) == 0
    assert st.get("film-versions").status_code == 200 and len(st.started) == 1    # nothing waits: nothing is started


def test_nothing_is_started_when_the_count_cannot_be_written(studio, monkeypatch):      # noqa: F811
    st = studio

    def down(*_, **__):
        raise fv.VersionUncertain("versions_unavailable")
    with monkeypatch.context() as m:
        m.setattr(fv.Store, "count_start", down)
        assert st.made()["state"] == "approved" and st.started == []
        assert st.get("film-versions").status_code == 200 and st.started == []
    st.s.clock.go(minutes=5) if hasattr(st.s.clock, "go") else None
    assert st.get("film-versions/" + vid(1)).json()["state"] == "approved" and len(st.started) == 1      # a later read starts it
    assert st.run()[1]["state"] == "ready"


def test_at_the_limit_nothing_new_is_approved_and_the_reason_is_said(studio):      # noqa: F811
    st = studio
    store, limits = fv.Store(st.table), fv.Limits(st.env)
    doc = st.ask(st.upload().json()["image"])
    seen = st.preview(doc).json()
    while store.count_start(limits):
        pass
    got = st.approve(doc, seen)
    assert got.status_code == 422 and "daily_limit_reached" in got.text and st.started == [] and st.queue.rows == []
    assert budget(store, PROJECT)["reserved"] == 0


def test_a_refused_or_lost_answer_of_azure_stays_counted_and_never_undoes_the_approval(studio, monkeypatch):      # noqa: F811
    st = studio
    monkeypatch.setattr(fvr, "_request_start", lambda: False)
    assert st.made()["state"] == "approved" and unpaid(fv.Store(st.table)) == 1


def test_the_request_to_azure_is_exact_and_sent_once(monkeypatch):
    import ledger_identity
    import requests
    sent = []

    class Session:
        trust_env = True

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def post(self, url, **kw):
            assert self.trust_env is False
            sent.append((url, kw))
            if answer == "lost":
                raise requests.ConnectionError("no")
            return SimpleNamespace(status_code=answer)
    monkeypatch.setattr(requests, "Session", Session)
    monkeypatch.setattr(ledger_identity, "managed_identity_credential", lambda *_: SimpleNamespace(get_token=lambda scope: SimpleNamespace(token=scope)))
    monkeypatch.setenv("AZURE_CLIENT_ID", "x")
    job = "/subscriptions/00000000-0000-0000-0000-000000000001/resourceGroups/g/providers/Microsoft.App/jobs/finishing"
    monkeypatch.setenv("STUDIO_FINISHING_JOB", job)
    for answer, want in ((200, True), (202, True), (403, False), (500, False), ("lost", False)):
        sent.clear()
        assert fvr._request_start() is want and len(sent) == 1
        url, kw = sent[0]
        assert url == f"https://management.azure.com{job}/start?api-version=2024-03-01"
        assert kw == {"headers": {"Authorization": "Bearer https://management.azure.com/.default"}, "timeout": (3, 10), "allow_redirects": False}


@pytest.mark.parametrize("bad", ["", "/subscriptions/x", "https://management.azure.com/subscriptions/00000000-0000-0000-0000-000000000001/resourceGroups/g/providers/Microsoft.App/jobs/j",
                                 "/subscriptions/00000000-0000-0000-0000-000000000001/resourceGroups/g/providers/Microsoft.App/jobs/j/start?x="])
def test_only_a_job_address_is_accepted(studio, monkeypatch, bad):      # noqa: F811
    monkeypatch.setenv("STUDIO_FINISHING_JOB", bad)
    assert studio.get("film-versions").status_code == 404
