"""v5.2.4: a finished plan closes promptly (live 12-27: a 2.5 hour render waited 2.5 more hours to close).
1. Every collector tick reads tags back over a whole plan, not only the hourly sweep.
2. The settlement job keeps asking while a collector run is under way, and only for a closed plan.
The writer's release rules are unchanged. Offline."""
from datetime import timedelta

import pytest

import ledger_evidence_source as les
import ledger_jobs_main
import ledger_settlement
from fal_capacity_ledger import LedgerRefused
from ledger_client import COMMITTED, Outcome
from ledger_studio import APPROVAL_WINDOW
from test_r184_ledger_evidence_source import FakePlatform, source
import test_r184_ledger_evidence_source as tes
from test_r184_protocol_v3 import V3World
from test_r184_v3_runtime import Direct, _settle

HELD = "fence_not_releasable"


class Clock:
    def __init__(self, on_sleep=None):
        self.t, self.on_sleep = 0.0, on_sleep

    def sleep(self, s):
        self.t += s
        if self.on_sleep:
            self.on_sleep(self.t)

    def __call__(self):
        return self.t


def _finished(w, hours):
    """A two-shot plan whose second shot is sent ``hours`` after the first."""
    w.approve("a1", w.shots(2))
    worker = w.worker()
    w.complete_shot(worker, "item:a1:000")
    w.clock.step(minutes=int(hours * 60))
    w.observe(w.current_balance())
    worker = w.worker(oid="lane-oid")
    w.complete_shot(worker, "item:a1:001")
    assert w.row("approval:a1")["state"] == "complete"


def _real_window(w, gen):
    """The tag window a real collector tick of generation ``gen`` would publish now."""
    t0, tes.T0 = tes.T0, w.clock()
    try:
        src = source(FakePlatform())
        src.context = {"freezeId": None, "freezeAt": None, "epoch": None, "scopeKey": None,
                       "teamCreatedAt": les._iso(w.clock() - timedelta(days=1)), "baselineAt": None}
        tick = src.rows(1, gen)[-1]
    finally:
        tes.T0 = t0
    assert tick["kind"] == "tick" and tick["tagWindowEnd"] == les._iso(w.clock())
    return w.clock() - timedelta(seconds=(les._utc(tick["tagWindowEnd"]) - les._utc(tick["tagWindowStart"])).total_seconds())


# ================================================================== 1. the look-back
def test_the_look_back_covers_every_plan_the_studio_can_approve():
    assert les.PLAN_WINDOW >= APPROVAL_WINDOW + timedelta(hours=2)
    assert les.PLAN_WINDOW < les.SWEEP_WINDOW


@pytest.mark.parametrize("gen, window", [(2, les.PLAN_WINDOW), (60, les.PLAN_WINDOW), (61, les.SWEEP_WINDOW)])
def test_ticks_read_the_plan_window_and_the_hourly_sweep_stays(gen, window):
    w = V3World()
    assert w.clock() - _real_window(w, gen) == window


def test_an_ordinary_tick_closes_a_plan_that_took_longer_than_two_hours():
    w = V3World()
    _finished(w, 2.6)
    w.collector_tick(window_start=w.clock() - timedelta(hours=2))              # the old look-back: refused, as live
    with pytest.raises(LedgerRefused) as e:
        w.ledger.release_fence(w.settle)
    assert str(e.value) == HELD
    w.collector_tick(window_start=_real_window(w, 7))
    assert w.ledger.release_fence(w.settle) == {"released": True}


def test_the_wider_read_still_asks_fal_only_once_per_feed():
    fake = FakePlatform()
    source(fake).rows(1, 2)
    feeds = [q["source"] for _, p, q, *_ in fake.calls if p == "/v1/models/billing-events"]
    assert sorted(feeds) == ["billed", "tagged-billed"]


# ================================================================== 2. the retry
def _tick(call, closed, clock):
    return ledger_settlement.v3_tick(call, plan_closed=closed, sleep=clock.sleep, clock=clock)


def test_it_keeps_asking_while_a_collector_run_is_under_way():
    w = V3World()
    _finished(w, 0.2)
    w.collector_tick()
    w.ledger.collector_claim(w.collector, expected=w.claim)                    # a new run has claimed, no tick yet
    done = []

    def finish(t):
        if t >= 12 and not done:
            done.append(w.collector_tick())
    clock = Clock(finish)
    client = Direct(w, w.settle)
    assert _tick(_settle(w), lambda: ledger_jobs_main._plan_closed(client), clock)["fence"] == {"released": True}
    assert 12 <= clock.t <= 16 and w.ledger.read_fence(w.settle) is None


def test_it_gives_up_in_time_and_changes_nothing():
    w = V3World()
    _finished(w, 0.2)
    before, clock = len(w.table.rows), Clock()
    assert _tick(_settle(w), lambda: True, clock)["fence"] == HELD
    assert clock.t <= ledger_settlement.RELEASE_WAIT_SECONDS and len(w.table.rows) == before
    assert w.ledger.read_fence(w.settle)["approvalId"] == "a1"


def test_a_plan_that_is_still_rendering_is_asked_once_without_waiting():
    w = V3World()
    w.approve("a1", w.shots(2))
    w.complete_shot(w.worker(), "item:a1:000")
    w.collector_tick()
    clock, client = Clock(), Direct(w, w.settle)
    assert ledger_jobs_main._plan_closed(client) is False
    assert _tick(_settle(w), lambda: ledger_jobs_main._plan_closed(client), clock)["fence"] == HELD
    assert clock.t == 0


@pytest.mark.parametrize("answers, result, asked", [
    ([(409, "concurrent_update"), (200, None)], {"released": True}, 2),        # a ledger clash is asked again
    ([(503, "outcome_unknown")], "outcome_unknown", 1),                        # unknown: left to the next run
    ([(422, "not_authorized")], "not_authorized", 1),                          # any other refusal is final
    ([(422, HELD), (503, "storage_unavailable")], "storage_unavailable", 2)])
def test_only_a_held_fence_or_a_clash_is_asked_again(answers, result, asked):
    seen = []

    def call(name, body):
        if name == "pending_terminal_work":
            return 200, {"result": {"terminal": [], "finalize": []}}
        if name == "pending_recovery_work":                                    # 5.3: nothing to recover
            return 200, {"result": {"decline": [], "adopt": [], "absent": [], "close": [], "sweep": []}}
        assert name == "release_fence"
        status, code = answers[len(seen)]
        seen.append(name)
        return (200, {"result": {"released": True}}) if status == 200 else (status, {"code": code})
    assert _tick(call, lambda: True, Clock())["fence"] == result and len(seen) == asked


@pytest.mark.parametrize("fence, approval, closed", [
    (Outcome(COMMITTED, result=None), None, False), (Outcome("unknown"), None, False),
    (Outcome(COMMITTED, result={"approvalId": "a1"}), Outcome("refused", code="not_found"), False),
    (Outcome(COMMITTED, result={"approvalId": "a1"}), Outcome(COMMITTED, result={"state": "active"}), False),
    (Outcome(COMMITTED, result={"approvalId": "a1"}), Outcome(COMMITTED, result={"state": "complete"}), True),
    (Outcome(COMMITTED, result={"approvalId": "a1"}), Outcome(COMMITTED, result={"state": "cancelled"}), True)])
def test_the_job_waits_only_when_the_ledger_says_the_plan_is_closed(fence, approval, closed):
    class Client:
        def read(self, kind, body=None):
            assert kind == "fence" or body == {"key": "approval:a1"}
            return fence if kind == "fence" else approval
    assert ledger_jobs_main._plan_closed(Client()) is closed


def test_the_wait_fits_the_jobs_own_time_limit():
    assert ledger_settlement.RELEASE_WAIT_SECONDS + 60 < 300                   # live replicaTimeout of the settlement job
