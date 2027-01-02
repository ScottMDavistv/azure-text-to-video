"""Release 5.5, R246 (review V13, HIGH 6): the history is caught up at Fal's real speed.

Fal answers ten calls in any minute and refuses the next with 429; each call and each write takes time; a run has its real
budget and claim. 500 and 5,000 IDs are read for the first time, after an outage and in ordinary running."""
from bisect import bisect_left
from datetime import timedelta

import pytest

import fal_capacity_ledger as L
import ledger_jobs_main as jobs
from r55_cover import Collector
from test_r55_coverage import DAY, HOUR, CoverWorld, history, usable

A_MINUTE, FAL_SECONDS, WRITE_SECONDS = 10, 0.6, 0.25


class RealTime(CoverWorld):
    def __init__(self, patch, **kw):
        super().__init__(patch, **kw)
        outer, plain = self, self.client

        def client(role):
            c = plain(role)
            send = c.transport

            def slow(*a, **k):
                outer.clock.step(seconds=WRITE_SECONDS)
                return send(*a, **k)
            c.transport = slow
            return c
        self.run = Collector(self.fal, client, self.clock, patch, mode=self.run.mode, real_time=True)
        self.fal.a_minute, self.fal.latency = A_MINUTE, FAL_SECONDS
        self.seconds, self.reports, self.most_calls = [], [], 0

        class Time:
            monotonic = staticmethod(lambda: outer.clock().timestamp())
            time = staticmethod(lambda: outer.clock().timestamp())
        patch.setattr(jobs, "time", Time)
        rows, pk, index = self.table.rows, self.ledger.pk, [0, []]

        def between(first, end):
            """As Azure answers a range of keys; the plain stand-in reads every row for it, far too slowly for 20,000."""
            if index[0] != len(rows):
                index[:] = [len(rows), sorted(k for p, k in rows if p == pk)]
            keys = index[1]
            return [r for r in (self.ledger._get(k) for k in keys[bisect_left(keys, first):bisect_left(keys, end)]) if r is not None]
        self.ledger._between = between

    def minute(self):
        """The schedule starts a run every minute; one that is still running makes the next start wait."""
        begun = self.clock()
        self.fal.calls.clear()
        report = self.run()                                           # every run ends well: exit code 0
        self.seconds.append((self.clock() - begun).total_seconds())
        self.most_calls = max(self.most_calls, len(self.fal.calls))
        self.reports.append(report)
        while begun <= self.clock():
            begun += timedelta(minutes=1)
        self.clock.t = begun
        return report

    def until_whole(self, most):
        for n in range(most):
            if self.problem() is None and n:
                return n
            self.minute()
        raise AssertionError(f"not whole after {most} minutes: {self.problem()}")

    def facts_held(self):
        return [len(self.facts(f)) for f in L.COVERAGE_FEEDS]


def spread(w, n, days):
    """Half of it evenly over the whole time, half in one busy stretch of 30 seconds each."""
    begin = w.clock()
    history(w, n // 2, begin + HOUR, step=days * DAY / (n // 2 + 1) * 0.97)
    history(w, n - n // 2, begin + days * DAY / 3)
    w.clock.step(days=days)


def good(w):
    """Nothing was given up for it: no claim ran out, each run's balance was good, and Fal refused a call
    in less than every tenth run; that call is asked once more in the same run."""
    assert max(w.seconds) < jobs.CLAIM_SECONDS - jobs.CLAIM_MARGIN_SECONDS
    assert w.ledger._balance_fresh(w.acct()) and w.fal.refused < len(w.seconds) / 10
    assert not list(w.ledger._rows("covaged:"))                       # nothing got too old before it was read


@pytest.mark.parametrize("coverage, mode, most", [("enforce", "only", 180), ("record", "both", 600)])
@pytest.mark.parametrize("n", [500, 5000])
def test_the_first_read_of_an_old_history(monkeypatch, n, coverage, mode, most):
    """The baseline is 88 days old: the oldest facts have one day left at Fal. All of it is read twice before the start."""
    w = RealTime(monkeypatch, coverage=coverage, mode=mode)
    spread(w, n, 88)
    first = w.minute()
    assert first["coverage"]["complete"] is False                     # a good run, and not a complete record
    runs = w.until_whole(most)
    good(w)
    assert w.facts_held() == [n, n, n] and w.problem() is None
    print(f"first read {n} {mode}: {runs} runs, longest {max(w.seconds):.0f} s, refused by Fal {w.fal.refused}")


@pytest.mark.parametrize("n", [500, 5000])
def test_an_outage_is_caught_up_and_then_it_runs_on(monkeypatch, n):
    w = RealTime(monkeypatch)
    history(w, 20, w.clock() + timedelta(seconds=10))
    w.clock.step(hours=1)
    w.until_whole(20)
    spread(w, n, 30)                                                  # no run for 30 days
    assert w.problem() is not None and usable(w)[0] is False
    runs = w.until_whole(150)
    good(w)
    assert w.facts_held() == [n + 20] * 3 and usable(w) == (True, True)
    w.fal.refused, w.most_calls = 0, 0
    for _ in range(30):                                               # ordinary running: whole in every single run
        assert w.minute()["coverage"]["complete"] is True
    assert w.fal.refused == 0 and w.most_calls <= A_MINUTE
    print(f"outage {n}: {runs} runs, longest {max(w.seconds):.0f} s")


def test_a_round_through_5000_ids_ends_long_before_it_is_due(monkeypatch):
    w = RealTime(monkeypatch)
    spread(w, 5000, 80)
    w.until_whole(240)
    at = {f: w.cov(f)["sweptAt"] for f in L.COVERAGE_FEEDS}
    for n in range(2400):
        w.minute()
        assert w.problem() is None
        if all(w.cov(f)["sweptAt"] > at[f] for f in at):
            break
    else:
        raise AssertionError("the round did not end")
    assert timedelta(minutes=n) < L.COVERAGE_SWEEP_MAX_AGE / 2        # a whole day and a half in hand
    assert not list(w.ledger._rows("covaged:")) and w.fal.refused <= n // 100      # a refused call is asked once more, in the same run
    print(f"one round: {n} minutes")


def test_a_run_that_dies_loses_one_piece_only(monkeypatch):
    w = RealTime(monkeypatch)
    spread(w, 500, 60)
    done = []
    for n in range(160):
        where = lambda: {f: (w.ledger._cov(w.acct(), f) or {}).get("settledTo", "") for f in L.COVERAGE_FEEDS}      # noqa: E731
        before = where()
        if n % 3 == 1:
            w.fal.broken.update(L.COVERAGE_FEEDS)                     # every third run reads nothing
        w.minute()
        w.fal.broken.clear()
        after = where()
        assert all(after[f] >= before[f] for f in before)
        done.append(after)
        if w.problem() is None:
            break
    assert w.problem() is None and w.facts_held() == [500] * 3
    print("dying runs:", n)


def test_a_piece_too_dense_for_one_run_is_made_smaller_until_it_fits(monkeypatch):
    w = RealTime(monkeypatch)
    history(w, 1500, w.clock() + HOUR, step=timedelta(seconds=3))     # 20 a minute, for 75 minutes
    w.clock.step(days=3)
    w.minute()
    assert w.cov("req")["step"] < L.COVERAGE_STEP_FIRST and not w.cov("req")["coveredTo"]
    print("dense:", w.until_whole(150), "runs")
    assert w.facts_held() == [1500] * 3
