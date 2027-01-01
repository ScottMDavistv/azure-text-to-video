"""Release 5.5, R246: whole builds while the lasting record decides, with the real collector (r55_cover) and a simulated Fal."""
import json
from datetime import timedelta

import pytest

from fal_capacity_ledger import LedgerRefused
from r55_cover import Collector, Platform
from test_r53_acceptance import make, pytestmark, seen, settled, start, until  # noqa: F401


class FilmPlatform(Platform):
    """Fal's lists for the requests that the simulated Fal of the builds (r53_synthetic) really took."""

    def __init__(self, s):
        super().__init__(s.clock, lambda: s.balance_nano, s.shapes)
        self.s, self.billed = s, set()

    def sync(self):
        fal = self.s.fal
        for rid, r in fal.requests.items():
            self.requests[rid] = dict(request_id=rid, endpoint_id=r["endpoint"], sent=r["at"], end=r["at"] + timedelta(seconds=fal.seconds), status_code=200 if fal.ok(rid) else 500)
            if rid not in self.billed and fal.ended(rid) and fal.cost(rid):
                self.billed.add(rid)
                self.s.balance_nano -= fal.cost(rid)
                self.bill(rid, fal.ended(rid), nano=fal.cost(rid), tag=r["tag"])


def covered(make, monkeypatch, coverage="enforce", mode="only", **kw):
    s = make(**kw)
    s.w.ledger.coverage = coverage
    s.platform = FilmPlatform(s)
    s.run = Collector(s.platform, s.client, s.clock, monkeypatch, mode=mode)

    def collector(**_):
        s.w.clock.step(seconds=1)
        s.platform.sync()
        s.last = s.run()
    s.collector = collector
    s.minutes(3)
    return s


def problem(s):
    return s.w.ledger._coverage_problem(s.w.acct())


@pytest.mark.parametrize("coverage, mode", [("enforce", "only"), ("enforce", "both"), ("record", "both"), (None, None)])
def test_a_video_is_built_paid_and_closed(make, monkeypatch, coverage, mode):
    s = covered(make, monkeypatch, coverage, mode)
    q, _ = start(s)
    assert until(s, q, ("ready", "failed", "stopped"), 240)["phase"] == "ready"
    settled(s, q)
    assert s.fal.posts == 2 and s.money() == (2 * 500_000_000, 0)
    if coverage:
        facts = {f: {r["rid"] for r in s.w.ledger._rows(f"seen:{f}:")} for f in ("req", "bill", "tag")}
        assert facts == {f: set(s.fal.requests) for f in facts}
    else:
        assert not [k for k in s.w.table.rows if k[1].startswith(("seen", "cov"))]


def test_a_gap_stops_new_work_and_says_so_and_it_goes_on_by_itself(make, monkeypatch):
    s = covered(make, monkeypatch)
    s.platform.broken.add("req")
    s.minutes(15)
    got = s.builds().json()["readiness"]
    assert problem(s) == "read_failed" and got["state"] == "waiting" and "waiting_for_ledger_data" in got["reasons"]
    q = s.quote()
    hold = s.preview(q).json()
    refused = s.build(q, hold)
    assert refused.status_code == 422 and s.fal.posts == 0 and s.money() == (0, 0)
    s.platform.broken.clear()
    s.minutes(2)
    assert s.builds().json()["readiness"]["state"] in ("ready", "waiting") and problem(s) is None
    q, _ = start(s)
    assert until(s, q, ("ready", "failed"), 240)["phase"] == "ready"


def test_an_open_build_waits_through_a_gap_and_sends_nothing_twice(make, monkeypatch):
    s = covered(make, monkeypatch)
    q, _ = start(s)
    s.platform.broken.update(("req", "bill", "tag"))
    s.minutes(40)
    before = s.fal.posts
    s.platform.broken.clear()
    assert until(s, q, ("ready", "failed"), 240)["phase"] == "ready" and before <= 1 and s.fal.posts == 2


def lost(make, monkeypatch, **kw):
    s = covered(make, monkeypatch, shots=3, **kw)
    s.fal.never_arrive = {2}
    q, _ = start(s)
    s.minutes(60)
    b = seen(s, q)
    assert (b["phase"], b["reason"], s.fal.posts) == ("rendering", "send_unconfirmed", 2) and b["held_nano"] != "0"
    return s, q


@pytest.mark.parametrize("coverage, mode", [("enforce", "only"), (None, None)])
def test_a_lost_send_is_given_back_only_after_the_proof_and_never_sent_again(make, monkeypatch, coverage, mode):
    s, q = lost(make, monkeypatch, coverage=coverage, mode=mode)
    s.quiet(20)
    s.minutes(5)
    assert seen(s, q)["held_nano"] != "0"                              # not before a whole day
    s.quiet(4)
    assert until(s, q, ("failed",), 30)["phase"] == "failed" and s.fal.posts == 2
    assert settled(s, q)["shots"][1]["state"] == "never_received"
    (kept,) = [json.loads(r["absenceReads"]) if "absenceReads" in r else None for r in s.w.table.rows.values() if r.get("absenceProvenAt")]
    assert kept is None if coverage is None else len(set(kept)) == 2 and all(len(x) == 64 for x in kept)      # the two receipts stay with the shot


@pytest.mark.parametrize("doubt", ["an unexplained request", "the lists failed all day", "a contradiction at the end"])
def test_any_doubt_keeps_the_hold(make, monkeypatch, doubt):
    s, q = lost(make, monkeypatch)
    if doubt == "an unexplained request":
        s.platform.request(s.clock())
    elif doubt == "the lists failed all day":
        s.platform.broken.add("tag")
    s.quiet(24)
    if doubt == "a contradiction at the end":
        s.platform.hidden.add(next(iter(s.fal.requests)))
    else:
        s.platform.broken.clear()
    s.minutes(10)
    assert seen(s, q)["held_nano"] != "0" and seen(s, q)["phase"] == "rendering" and s.fal.posts == 2


@pytest.mark.parametrize("how", ["gone for one run", "changed for one run"])
def test_a_contradiction_between_two_good_reads_needs_two_new_ones(make, monkeypatch, how):
    """Review V13, HIGH 5: what was proven before a contradiction counts no more, also when it is cleared at once."""
    s, q = lost(make, monkeypatch)
    s.quiet(23)
    assert seen(s, q)["held_nano"] != "0"
    first = next(iter(s.fal.requests))
    if how == "gone for one run":
        s.platform.hidden.add(first)
        s.collector()
    else:
        ok = s.fal.ok
        s.fal.ok = lambda rid: rid != first and ok(rid)
        s.platform.sync()
        s.run()
        s.fal.ok = ok
    s.platform.hidden.clear()
    assert problem(s) in ("contradicted", "conflict")
    s.collector()
    s.collector()
    assert problem(s) is None
    s.minutes(50)                                                     # a whole day since the send, and good reads on both sides of it
    assert seen(s, q)["held_nano"] != "0" and s.fal.posts == 2
    s.quiet(2)
    assert until(s, q, ("failed",), 30)["phase"] == "failed" and s.fal.posts == 2


def test_a_lost_answer_is_found_in_the_lists_and_the_shot_is_used(make, monkeypatch):
    s = covered(make, monkeypatch)
    s.fal.lose_reply = {1}
    q, _ = start(s)
    assert until(s, q, ("ready", "failed"), 400)["phase"] == "ready" and s.fal.posts == 2


def test_resume_needs_the_lists_whole_and_every_request_explained(make, monkeypatch):
    s = covered(make, monkeypatch)
    q, _ = start(s)
    until(s, q, ("ready",), 240)
    settled(s, q)
    led, a = s.w.ledger, s.w.acct

    def check():
        acct = a()
        return led._recon_evidence(acct, int(acct["lastObsGeneration"]), first=False)
    check()
    s.platform.request(s.clock())
    s.minutes(2)
    with pytest.raises(LedgerRefused, match="evidence_incomplete"):
        check()
