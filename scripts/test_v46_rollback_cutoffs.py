"""Release 4.6: remaining offline rollback failure and cutoff checks for the
4.4 one-click restore coordinator. Fakes only; no Azure call or live test.
Accepted live rollback results are not repeated here."""
import unittest
from dataclasses import replace
from datetime import timedelta

from test_v44_hosted_restore import (FORWARD, PRIOR, QUIESCED, ROOT, FakeOperator, encoded)
from v44_hosted_restore import coordinate_restore

UNCERTAIN = "operator step uncertain; reconcile without replay"


class SlowClock:
    """Advances only at named operator calls, so a cutoff lands exactly between steps."""

    def __init__(self, fake, delays):
        self.fake, self.delays = fake, delays

    def wrap(self):
        for name, delay in self.delays.items():
            original = getattr(self.fake, name)

            def slowed(*args, _original=original, _delay=delay):
                result = _original(*args)
                self.fake.time += _delay
                return result
            setattr(self.fake, name, slowed)
        return self.fake


def run(fake, jump_at=None, jump=timedelta(0)):
    """jump_at: advance the clock by `jump` on that clock() call (1-based)."""
    calls = {"n": 0}

    def clock():
        calls["n"] += 1
        if calls["n"] == jump_at:
            fake.time += jump
        return fake.time
    return coordinate_restore(*encoded(), fake, clock=clock)


class RollbackCutoffs(unittest.TestCase):
    def assert_hold(self, report, fake, calls, reason, closed):
        self.assertEqual(report.status, "hold")
        self.assertEqual(report.reason, reason)
        self.assertEqual(report.closed_verified, closed)
        self.assertFalse(report.reopen_authorized)
        self.assertEqual(fake.calls, calls)

    def test_rb_01_before_not_before_makes_no_call(self):
        f = FakeOperator()
        f.time = ROOT - timedelta(minutes=30, milliseconds=1)
        self.assert_hold(run(f), f, [], "outside approved restore window", False)

    def test_rb_02_exact_window_edges(self):
        f = FakeOperator()
        f.time = ROOT - timedelta(minutes=30)  # == not_before: allowed
        self.assertEqual(run(f).status, "restored_closed")
        f = FakeOperator()
        f.time = ROOT + timedelta(minutes=30)  # == restore_until: refused before any call
        self.assert_hold(run(f), f, [], "outside approved restore window", False)

    def test_rb_03_slow_quiesce_decision_expires_without_write(self):
        f = FakeOperator()
        # clock calls: 1 start, 2 first observation, 3 quiesce decision
        self.assert_hold(run(f, 3, timedelta(seconds=61)), f, ["observe"], "quiesce observation expired", False)

    def test_rb_04_cutoff_between_fenced_read_and_restore_write_keeps_closed(self):
        f = FakeOperator()
        f.time = ROOT + timedelta(minutes=30) - timedelta(seconds=2)
        SlowClock(f, {"quiesce": timedelta(seconds=1), "observe": timedelta(seconds=0)}).wrap()
        # Second observe lands before the cutoff; the restore write would land after it.
        original = f.observe
        count = {"n": 0}

        def observe(*args):
            count["n"] += 1
            result = original(*args)
            if count["n"] == 2:
                f.time = ROOT + timedelta(minutes=30)
            return result
        f.observe = observe
        report = run(f)
        self.assert_hold(report, f, ["observe", "quiesce", "observe"], "restore observation expired", True)
        self.assertEqual(f.current, QUIESCED)

    def test_rb_05_stale_fenced_read_does_not_restore(self):
        f = FakeOperator()
        f.current = QUIESCED
        # clock calls: 1 start, 2 observation, 3 restore decision
        report = run(f, 3, timedelta(seconds=61))
        self.assert_hold(report, f, ["observe"], "restore observation expired", True)

    def test_rb_06_quiesce_lands_on_unexpected_route(self):
        f = FakeOperator()
        f.quiesce = lambda plan, attempt, token: (f.calls.append("quiesce"),
                                                  setattr(f, "current", replace(QUIESCED, projection_sha256="e" * 64)))
        self.assert_hold(run(f), f, ["observe", "quiesce", "observe"], "quiesce route differs from approved pins", False)

    def test_rb_07_lost_final_readback_is_unverified_and_never_retried(self):
        f = FakeOperator()
        original = f.observe

        def observe(*args):
            if f.current == PRIOR:
                f.calls.append("observe")
                raise RuntimeError("cli output with token=fixture-secret")
            return original(*args)
        f.observe = observe
        report = run(f)
        self.assert_hold(report, f, ["observe", "quiesce", "observe", "restore_closed", "observe"], UNCERTAIN, False)
        self.assertNotIn("fixture-secret", report.reason)

    def test_rb_08_adapter_returning_wrong_type_holds(self):
        f = FakeOperator()
        f.observe = lambda plan, attempt: (f.calls.append("observe"), {"route": "forward"})[1]
        self.assert_hold(run(f), f, ["observe"], "fresh scoped observation with exclusive writer required", False)

    def test_rb_09_unexpected_exception_type_after_restore_is_redacted(self):
        f = FakeOperator()

        def restore(plan, attempt, token):
            f.calls.append("restore_closed")
            f.current = PRIOR
            raise ValueError("partial response secret=fixture")
        f.restore_closed = restore
        report = run(f)
        self.assert_hold(report, f, ["observe", "quiesce", "observe", "restore_closed"], UNCERTAIN, False)
        self.assertNotIn("fixture", report.reason)

    def test_rb_10_forward_route_reappearing_after_restore_is_hold(self):
        f = FakeOperator()

        def restore(plan, attempt, token):
            f.calls.append("restore_closed")
            f.current = FORWARD  # another writer reopened the forward route
        f.restore_closed = restore
        self.assert_hold(run(f), f, ["observe", "quiesce", "observe", "restore_closed", "observe"],
                         "restored route differs from approved pins", False)


if __name__ == "__main__":
    unittest.main()
