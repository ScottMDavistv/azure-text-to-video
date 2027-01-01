"""Release 5.5, R246: WorkSpace's five acceptance tests of January 1, 2027, one after the other."""
import json
import uuid
from datetime import timedelta

import pytest

import fal_capacity_ledger as L
import test_r184_capacity_ledger as base
from fal_capacity_ledger import LedgerRefused, coverage_digest
from test_r55_coverage import DAY, CoverWorld, issues, made, older_read, often, own, send, usable, w  # noqa: F401
from test_r55_coverage_builds import covered, problem
from test_r53_acceptance import make, seen, settled, start, until  # noqa: F401

PK = f"fal:{base.ACCOUNT}"


def restart(w):
    """The writer starts anew on the same table, and the next run opens a new epoch."""
    old = w.ledger
    new = L.Ledger(w.table, account=old.account, environment=old.env, clock=old.clock, shapes=old.shapes, owner_oids=list(old.owner_oids), tag_secret=old.tag_secret,
                   coverage=old.coverage, residual_accepted=old.residual_accepted)
    old.__dict__.update(new.__dict__)                                     # the service holds this object; nothing of its memory is left
    before = int(w.acct()["collectorEpoch"])
    w.run.state.__init__()                                                # a collector that lost its own state
    w.minutes()
    assert int(w.acct()["collectorEpoch"]) > before


def fact_of(w, feed, rid):
    (r,) = [r for r in w.facts(feed) if r["rid"] == rid]
    return r["RowKey"][len(f"seen:{feed}:"):]


# ------------------------------------------------------------------ 1. unresolved facts
def test_1_a_dispute_outlives_time_and_epochs_and_only_its_own_proof_closes_it(w, often):
    one, two = [own(w, w.fal.request(w.clock() + timedelta(seconds=n))) for n in (10, 20)]
    w.minutes(3)
    w.fal.hidden.add(one)
    w.minutes()
    w.fal.hidden.add(two)
    w.minutes()
    assert len(issues(w)) == 2 and usable(w) == (False, False)
    w.days(3)
    restart(w)
    w.minutes(3)
    restart(w)
    assert len(issues(w)) == 2 and w.problem() == "contradicted" and usable(w) == (False, False)
    w.fal.hidden.discard(one)                                             # Fal shows exactly this one again
    for _ in range(12):
        w.minutes()
    (still,) = issues(w)
    (done,) = issues(w, "resolved")
    assert [d["key"] for d in w.ledger._issue_facts(still)] == [fact_of(w, "req", two)] and [d["key"] for d in w.ledger._issue_facts(done, left=False)] == [fact_of(w, "req", one)]
    assert usable(w) == (False, False)
    w.fal.hidden.clear()
    w.caught_up(20)
    w.minutes()
    assert not issues(w) and len(issues(w, "resolved")) == 2 and usable(w) == (True, True)


# ------------------------------------------------------------------ 2. incomplete or disagreeing coverage
def test_2_new_evidence_of_a_gap_holds_new_spending_and_settlement_goes_on(make, monkeypatch):      # noqa: F811
    s = covered(make, monkeypatch)
    first, _ = start(s)
    assert until(s, first, ("ready", "failed"), 240)["phase"] == "ready"
    assert problem(s) is None
    gone = next(iter(s.fal.requests))
    q = s.quote()
    hold = s.preview(q).json()
    s.platform.hidden.add(gone)
    s.collector()                                                         # the very next run; the last good one is a minute old
    assert problem(s) == "contradicted"
    posts = s.fal.posts
    assert s.build(q, hold).status_code == 422 and s.fal.posts == posts
    settled(s, first)                                                     # what was paid is booked and closed
    s.platform.hidden.clear()
    s.minutes(3)
    assert problem(s) is None
    q, _ = start(s)
    assert until(s, q, ("ready", "failed"), 240)["phase"] == "ready" and s.fal.posts == posts + 2


def test_2_a_shot_under_way_is_collected_and_booked_while_new_sends_are_held(make, monkeypatch):      # noqa: F811
    s = covered(make, monkeypatch)
    q, _ = start(s)
    for _ in range(30):
        if s.fal.posts == 1:
            break
        s.minutes(1)
    s.platform.broken.add("req")
    s.minutes(20)
    assert problem(s) is not None and s.fal.posts == 1                    # the second shot is not sent
    assert s.money()[0] == s.fal.cost(next(iter(s.fal.requests))) > 0                                    # the first one is paid for and booked
    s.platform.broken.clear()
    assert until(s, q, ("ready", "failed"), 240)["phase"] == "ready" and s.fal.posts == 2


# ------------------------------------------------------------------ 3. a gap that gets too old
def test_3_a_gap_past_fals_limit_blocks_through_polls_restarts_and_epochs(w):
    w.accept()
    w.minutes(3)
    w.clock.step(hours=5)
    assert send(w, [], start=w.clock() - timedelta(hours=1))["problem"] == "gap"      # the gap is known from here on
    w.clock.step(days=92)
    w.minutes(3)
    for _ in range(2):
        restart(w)
        w.days(2)
        w.minutes(5)
        assert w.problem() in ("gap", "aged_out") and usable(w) == (False, False)
    (hole,) = w.ledger._holes(w.acct(), "req")
    aged = w.ledger._aged(w.acct())
    assert hole["problem"] == "gap" and {r["why"] for r in aged} == {"never_read"} and {r["RowKey"].split(":")[1] for r in aged} == set(L.COVERAGE_FEEDS)
    assert all(w.cov(f)["problem"] == "" and w.clock() - L._fact_at(w.cov(f)["coveredTo"]) < timedelta(minutes=2) for f in L.COVERAGE_FEEDS)      # healthy, and still blocked
    assert {h["row"] for h in w.ledger.read_coverage(w.collector)["held"]} == {hole["RowKey"], *(r["RowKey"] for r in aged)}


# ------------------------------------------------------------------ 4. exact evidence
def test_4_incomplete_mismatched_or_stale_evidence_never_makes_it_ready(w):
    rid = own(w, w.fal.request(w.clock() + timedelta(seconds=10)))
    w.fal.bill(rid, w.clock() + timedelta(seconds=20))
    w.minutes(3)
    w.clock.step(minutes=2)
    assert usable(w) == (True, True)
    facts, before = made(w, 50), w.cov("req")["coveredTo"]
    for bad in (dict(digest="0" * 64), dict(gen=1), dict(part=2, parts=2)):                  # not the announced list, another run, a page alone
        with pytest.raises(LedgerRefused):
            send(w, facts[:10], **bad)
    acct = w.acct()
    with pytest.raises(LedgerRefused, match="claim_superseded"):
        w.ledger.record_coverage(w.collector, epoch=int(acct["collectorEpoch"]), claim=int(acct["collectorClaim"]) - 1, gen=int(acct["lastObsGeneration"]), read={}, facts=[])
    assert w.cov("req")["coveredTo"] == before
    gen, name = int(acct["lastObsGeneration"]), max(k[1] for k in w.table.rows if k[1].startswith("covgen:"))
    row = w.table.rows[(PK, name)]
    for field, value in [("claim", "1"), ("scope", "0" * 64), ("accountFp", "other"), ("epoch", 99), ("gen", gen - 1), ("feeds", json.dumps({"req": {}}))]:
        kept, row[field] = row[field], value                              # borrowed from another run, or not whole
        try:
            w.ledger._recon_evidence(w.acct(), gen, first=False)
            pytest.fail("taken: " + field)
        except LedgerRefused:
            pass
        row[field] = kept
    w.ledger._recon_evidence(w.acct(), gen, first=False)
    w.clock.step(minutes=11)                                              # stale
    assert usable(w) == (False, False)


def test_4_a_completed_record_sent_again_changes_nothing(w):
    w.minutes()
    w.clock.step(minutes=10)
    facts, end = made(w, 50), w.clock()
    go = lambda n: send(w, facts[(n - 1) * 42:n * 42], part=n, parts=2, digest=coverage_digest(facts), end=end)       # noqa: E731
    go(1), go(2)
    rows = json.dumps({k[1]: v for k, v in w.table.rows.items()}, default=str, sort_keys=True)
    assert go(1)["state"] == go(2)["state"] == "complete"
    assert json.dumps({k[1]: v for k, v in w.table.rows.items()}, default=str, sort_keys=True) == rows


def test_4_one_whole_read_is_no_proof_and_two_independent_ones_are(w):
    """The rule for a lost send: the whole window, two finished runs of two claims, at least an hour apart."""
    w.minutes(2)
    sent = w.clock() + timedelta(seconds=10)
    w.fal.bill(own(w, w.fal.request(sent)), sent + timedelta(seconds=10))
    floor = sent - timedelta(minutes=1)
    w.table.create_entity({"PartitionKey": PK, "RowKey": "attempt:plan:000:01", "state": "unknown", "item": "item:old:000", "tagToken": "vr-lost", "sendingAt": sent.isoformat()})
    monkey = w.ledger._fence
    w.ledger._fence = lambda acct: {"approvalId": "plan", "outstanding": [], "since": sent.isoformat()}      # an open plan: every run reads back to its first send
    w.ledger.read_coverage(w.collector)
    proof = lambda: w.ledger._two_covered_reads(w.acct(), sent, w.clock(), floor)       # noqa: E731
    w.clock.step(hours=24, minutes=5)
    w.minutes(2)
    w.caught_up()
    assert proof() is None                                                # seen whole, but only within the last minutes
    w.clock.step(hours=1, minutes=5)
    w.minutes(2)
    pair = proof()
    assert pair and len(set(pair)) == 2
    for name in [k[1] for k in w.table.rows if k[1].startswith("covgen:")][:-1]:
        w.table.rows[(PK, name)]["claim"] = w.acct()["collectorClaim"]    # the same claim twice is not independent
    assert proof() is None
    w.ledger._fence = monkey


# ------------------------------------------------------------------ 5. the older record
def test_5_the_older_record_is_taken_over_fact_by_fact(w):
    start_, acct = L._utc(w.acct()["baselineAt"]), w.acct()
    rids = {name: str(uuid.uuid4()) for name in ("tagged", "untagged", "late", "twice")}
    for n, (name, rid) in enumerate(rids.items()):
        own(w, w.fal.request(start_ + timedelta(seconds=n + 1), rid=rid))
    shown = [("tagged", 7000, "vr-old"), ("untagged", 300, None), ("late", 50, None), ("twice", 11, None), ("twice", 13, None)]
    for n, (name, nano, tag) in enumerate(shown):
        w.fal.bill(rids[name], start_ + timedelta(seconds=30 + n), nano=nano, tag=tag)
    w.clock.step(minutes=3)
    w.ledger.coverage, w.run.mode = None, None                            # 5.4.4's own record first
    w.minutes(3)
    old = {r["RowKey"][len("ev:bill:"):]: (r["request_id"], r["endpoint_id"], r["cost_estimate_nano_usd"]) for r in w.ledger._rows("ev:bill:")}
    money = {k: w.acct()[k] for k in ("baselineNano", "postedNano", "exposureNano")}
    assert len(old) == 5
    w.table.create_entity({"PartitionKey": PK, "RowKey": "attempt:old:000:01", "state": "submitted", "item": "item:old:000", "tagToken": "vr-old", "requestId": rids["tagged"],
                           "sendingAt": (start_ + timedelta(seconds=1)).isoformat()})
    w.ledger.coverage, w.run.mode = "enforce", "only"
    w.minutes(3)
    w.caught_up()
    new = {r["RowKey"].rsplit(":", 1)[1]: (r["rid"], r["endpoint"], r["value"]) for r in w.facts("bill")}
    assert new == old and sum(int(v[2]) for v in new.values()) == 7374 and len(w.facts("req")) == 4      # every identity and the exact total, none twice
    assert w.row("covhistory")["state"] == "complete" and usable(w)[0] is True
    assert w.acct()["baselineAt"] == acct["baselineAt"] and {k: w.acct()[k] for k in money} == money
    w.minutes(3)
    assert len(w.facts("bill")) == 5


@pytest.mark.parametrize("how", ["missing", "another amount"])
def test_5_a_missing_or_different_older_bill_holds_for_good(w, how):
    at, rid = L._utc(w.acct()["baselineAt"]) + timedelta(seconds=5), own(w, str(uuid.uuid4()))
    w.fal.request(at, rid=rid)
    w.fal.bill(rid, at, nano=7000)
    w.clock.step(minutes=2)
    w.ledger.coverage, w.run.mode = None, None
    w.minutes(2)
    (bill,) = w.fal.bills.values()
    if how == "missing":
        w.fal.bills.clear()
    else:
        bill["nano"] = 9000
    w.ledger.coverage, w.run.mode = "enforce", "only"
    w.minutes(2, ok=False)
    assert w.problem() is not None and usable(w) == (False, False)
    restart_days = w.clock()
    for _ in range(3):
        w.clock.step(hours=6)
        w.minutes(2, ok=False)
    assert w.clock() > restart_days and w.problem() is not None and usable(w) == (False, False)
    assert "7000" in [r["cost_estimate_nano_usd"] for r in w.ledger._rows("ev:bill:")]      # the older fact is not overwritten
