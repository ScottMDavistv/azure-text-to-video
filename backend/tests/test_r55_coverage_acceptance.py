"""Release 5.5, R246: WorkSpace's five acceptance tests of January 1, 2027, one after the other."""
import json
import uuid
from datetime import timedelta

import pytest

import fal_capacity_ledger as L
import test_r184_capacity_ledger as base
from fal_capacity_ledger import LedgerRefused, coverage_digest
from test_r55_coverage import DAY, HOUR, another_run, issues, made, older_read, often, own, send, usable, w  # noqa: F401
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


# ================================================================== WorkSpace's answer to the plan, January 1, 2027
def last_run(w):
    a = w.acct()
    return f"ev:tick:d-{a['collectorEpoch']}-g{a['lastObsGeneration']}"


def disputed_end(w):
    """Fal showed the end of a request with 200, and then with 500."""
    w.minutes(2)
    w.clock.step(minutes=10)
    facts = made(w, 2)
    assert send(w, facts)["state"] == "complete"
    other = [facts[0], [*facts[1][:5], "500"]]
    w.clock.step(minutes=1)
    another_run(w)
    assert send(w, other)["problem"] == "conflict"
    return facts, other


def read(w, facts, **kw):
    w.clock.step(minutes=1)
    another_run(w)
    return send(w, facts, **kw)


def test_1b_a_read_that_repeats_one_side_settles_nothing(w):
    facts, other = disputed_end(w)
    for _ in range(3):
        assert read(w, other)["problem"] == "conflict" and len(issues(w)) == 1       # the new side again and again
    assert read(w, facts)["state"] == "complete" and len(issues(w)) == 1             # the old side once
    assert read(w, other)["problem"] == "conflict"
    assert read(w, facts)["state"] == "complete" and len(issues(w)) == 1             # once again: the doubt in between counts
    assert w.problem() is not None
    assert read(w, facts)["state"] == "complete" and not issues(w)


def test_1b_the_two_reads_are_of_two_finished_runs(w):
    facts, _ = disputed_end(w)
    assert read(w, facts)["state"] == "complete"
    for n in range(3):                                                    # the same run says it again
        w.clock.step(seconds=1)
        assert send(w, facts)["state"] == "complete" and len(issues(w)) == 1
    w.clock.step(minutes=1)
    another_run(w)
    tick = w.table.rows.pop((PK, last_run(w)))                            # a second run that never ended
    send(w, facts)
    assert len(issues(w)) == 1
    assert read(w, facts)["state"] == "complete"                          # its word does not count: this is the second one
    (row,) = issues(w, "resolved")
    runs = json.loads(row["runs"])
    assert len(runs) == 2 and all(w.ledger._ended(r) for r in runs) and tick["claim"] not in {r.split("-")[2] for r in runs}
    for r in runs:                                                        # both receipts stay, and name what was read
        (piece,) = [x for x in w.ledger._rows("covpiece:req:") if x["RowKey"].endswith(r)]
        assert piece["digest"] == coverage_digest(facts) and w.ledger._piece_good(w.acct(), piece)


@pytest.mark.parametrize("later", ["the other amount", "both", "the first amount"])
def test_1b_a_bill_with_two_amounts_stays_open_while_both_are_known(w, later):
    w.minutes(2)
    rid, at = own(w, w.fal.request(w.clock() + timedelta(seconds=5))), w.clock() + timedelta(seconds=20)
    w.fal.bill(rid, at, nano=7000)
    w.minutes(2)
    (bill,) = w.fal.bills.values()
    bill["nano"] = 9000
    w.minutes()
    (row,) = issues(w)
    (d,) = w.ledger._issue_facts(row)
    assert (d["expected"][4], d["observed"][4]) == ("7000", "9000") and len(w.facts("bill")) == 1 and usable(w) == (False, False)
    if later == "both":
        w.fal.bill(rid, at, nano=7000)
    elif later == "the first amount":
        bill["nano"] = 7000                                               # but the ledger has booked the other one meanwhile
    w.minutes(6)
    assert len(issues(w)) == 1 and w.problem() is not None and usable(w) == (False, False)
    assert {r["value"] for r in w.facts("bill")} == {"7000"}


def test_2b_an_unrelated_whole_read_does_not_close_a_gap(w):
    w.minutes(3)
    w.clock.step(hours=4)
    start_, now = L._fact_at(w.cov("req")["settledTo"]), w.clock()
    another_run(w)
    assert send(w, [], start=now - HOUR)["problem"] == "gap"
    assert read(w, [], feed="bill", start=L._fact_at(w.cov("bill")["settledTo"]))["state"] == "complete"        # another list
    assert read(w, [], start=now - timedelta(minutes=30), kind="check", end=now)["state"] == "complete"        # another time
    (hole,) = w.ledger._holes(w.acct(), "req")
    assert hole["problem"] == "gap" and L._fact_at(hole["since"]) == start_
    w.clock.step(minutes=1)
    another_run(w)
    w.table.rows.pop((PK, last_run(w)))
    assert send(w, [], start=start_)["state"] == "complete" and w.ledger._holes(w.acct(), "req")                 # its own time, but the run never ended
    assert read(w, [], start=start_)["state"] == "complete" and not w.ledger._holes(w.acct(), "req")


def with_new_model(w):
    first = next(iter(w.ledger.shapes.values()))
    w.ledger.shapes = w.fal.shapes = w.run.source.shapes = {**w.ledger.shapes, "new-5s": {**first, "endpoint": "new/model"}}


def test_3b_a_new_model_is_never_excused_because_nothing_was_billed(w):
    w.accept()
    w.minutes(3)
    w.days(95, every=24)
    w.minutes(3)
    w.caught_up()
    with_new_model(w)
    w.minutes(3)
    w.days(4)
    w.minutes(5)
    (aged,) = w.ledger._aged(w.acct())
    assert aged["why"] == "new_model" and json.loads(aged["models"]) == ["new/model"] and not w.facts("bill")
    assert w.problem() == "aged_out" and usable(w) == (False, False)


def test_3b_while_fal_still_shows_everything_a_new_model_needs_it_read_twice(w):
    w.minutes(3)
    w.days(10, every=24)
    w.minutes(3)
    w.caught_up()
    with_new_model(w)
    w.minutes()
    assert w.cov("req")["need"] == 2 and w.problem() == "not_read_again"
    w.caught_up()
    assert w.cov("req")["need"] == 0 and usable(w) == (True, True) and not w.ledger._aged(w.acct())


def test_start_one_whole_observation_is_not_enough(w):
    for n in range(5):
        own(w, w.fal.request(w.clock() + n * DAY + timedelta(seconds=10)))
    w.clock.step(days=6)
    for _ in range(60):
        if all((w.ledger._cov(w.acct(), f) or {}).get("history") == "read" for f in L.COVERAGE_FEEDS):
            break
        w.minutes()
    assert len(w.facts("req")) == 5 and w.problem() == "not_read_again" and usable(w) == (False, False)      # all of it was seen, once
    w.caught_up()
    w.minutes()
    assert usable(w) == (True, True)
    for feed in L.COVERAGE_FEEDS:                                         # every time in the lasting receipts of two different runs
        pieces = [r for r in w.ledger._rows(f"covpiece:{feed}:") if w.ledger._piece_good(w.acct(), r)]
        for day in range(5):
            at = L._fact_time(L._utc(w.acct()["baselineAt"]) + day * DAY + HOUR)
            assert len({r["run"] for r in pieces if r["since"] <= at < r["to"]}) >= 2


def pieces(w):
    return {r["RowKey"]: json.dumps(dict(r), sort_keys=True) for r in w.ledger._rows("covpiece:")}


def test_4b_no_later_read_changes_or_replaces_an_earlier_receipt(w):
    for n in range(4):
        own(w, w.fal.request(w.clock() + n * DAY + timedelta(seconds=10)))
    w.clock.step(days=5)
    w.caught_up()
    w.minutes()
    before = pieces(w)
    assert before and usable(w) == (True, True)
    rid = list(w.fal.requests)[0]
    w.fal.hidden.add(rid)                                                 # a later read of the same time holds less
    for _ in range(60):
        w.minutes()
        if issues(w):
            break
    after = pieces(w)
    assert issues(w) and before.items() <= after.items()
    refused = [json.loads(v) for k, v in after.items() if json.loads(v)["state"] == "refused"]
    assert refused and not any(w.ledger._piece_good(w.acct(), r) for r in refused)      # kept too, and proves nothing


@pytest.mark.parametrize("what", ["gone", "digest", "to", "run", "scope", "its run never ended"])
def test_4b_a_missing_or_changed_receipt_stops_resume(w, what):
    own(w, w.fal.request(w.clock() + timedelta(seconds=10)))
    w.clock.step(days=5)
    w.caught_up()
    w.minutes()
    assert usable(w) == (True, True)
    begin = L._fact_time(L._utc(w.acct()["baselineAt"]))
    first = [k for k in w.table.rows if k[1].startswith("covpiece:req:" + begin)]
    assert len(first) >= 2
    for k in first:
        row = w.table.rows[k]
        if what == "gone":
            del w.table.rows[k]
        elif what == "its run never ended":
            epoch, gen, _ = row["run"].split("-")
            w.table.rows.pop((PK, f"ev:tick:d-{epoch}-g{gen}"), None)
        else:
            row[what] = {"digest": "0" * 64, "to": w.clock().isoformat(), "run": w.cov("req")["run"], "scope": "0" * 64}[what]
    assert usable(w)[1] is False                                          # activation and Resume; nothing borrowed from another run


def test_4b_what_a_run_that_never_ended_covered_is_read_again(w):
    w.clock.step(days=6)
    w.minutes()
    was = {f: w.ledger._cov(w.acct(), f)["settledTo"] for f in L.COVERAGE_FEEDS}
    w.minutes()
    moved = [f for f in was if w.ledger._cov(w.acct(), f)["settledTo"] > was[f]]
    assert moved
    w.table.rows.pop((PK, last_run(w)))
    w.table.rows[(PK, "account")]["collectorClaim"] = str(int(w.acct()["collectorClaim"]) + 1)      # the next run begins
    assert {f: w.ledger._cov(w.acct(), f)["settledTo"] for f in was} == was


def test_4b_the_receipt_of_a_run_is_written_once(w):
    w.minutes(3)
    name = max(k[1] for k in w.table.rows if k[1].startswith("covgen:"))
    before, at = json.dumps(dict(w.row(name)), sort_keys=True), L._fact_at(name[len("covgen:"):])
    later = made(w, 1)
    assert later[0][0] < L._fact_time(at)
    assert send(w, later, end=at)["state"] == "complete"                  # the same run sends the list once more, with something else in it
    assert json.dumps(dict(w.row(name)), sort_keys=True) == before


def test_5b_an_id_of_unknown_origin_stays_open_also_when_fal_shows_the_id(w):
    at, rid = L._utc(w.acct()["baselineAt"]) + timedelta(seconds=5), own(w, str(uuid.uuid4()))
    older_read(w, bills=[rid])
    fact = lambda feed: (feed, [L._fact_time(at), feed + "-" + "a" * 40, rid, base.ENDPOINT, "5" if feed == "bill" else "", ""])       # noqa: E731
    assert w.ledger._history_lost(w.acct(), [fact("bill"), fact("tag")]) == ["unknown:" + rid]      # the same ID in both lists, and no row that says what it was
    w.table.create_entity({"PartitionKey": PK, "RowKey": "ev:bill:bill-" + "a" * 40, "request_id": rid, "endpoint_id": base.ENDPOINT, "cost_estimate_nano_usd": "5",
                           "accountFp": base.ACCOUNT, "env": base.ENV, "committedAt": w.clock().isoformat()})
    assert w.ledger._history_lost(w.acct(), [fact("bill")]) == []         # the exact bill is recorded and shown: that says it
    assert w.ledger._history_lost(w.acct(), [fact("tag")]) != []


def test_5b_a_request_without_a_bill_is_taken_over_as_just_that(w):
    at = L._utc(w.acct()["baselineAt"]) + timedelta(seconds=5)
    rid = own(w, w.fal.request(at, status=422))
    older_read(w, requests=[rid])
    w.clock.step(minutes=30)
    w.minutes(3)
    assert usable(w) == (True, True) and [r["rid"] for r in w.facts("req")] == [rid]
    assert not w.facts("bill") and not w.facts("tag") and not w.ledger._rows("ev:bill:") and w.acct()["postedNano"] == "0"


def test_the_facts_for_a_way_back(w):
    back = lambda: w.ledger.read_coverage(w.collector)["back"]       # noqa: E731
    w.run.mode = "both"
    rid = own(w, w.fal.request(w.clock() + timedelta(seconds=10)))
    w.fal.bill(rid, w.clock() + timedelta(seconds=20), tag="vr-x")
    w.minutes(8)
    w.table.create_entity({"PartitionKey": PK, "RowKey": "attempt:old:000:01", "state": "submitted", "item": "item:old:000", "tagToken": "vr-x", "requestId": rid, "sendingAt": w.clock().isoformat()})
    w.table.rows[(PK, "account")].update(admissionStopped=True, dispatchStopped=True)
    got = back()
    assert got["ok"] is True and set(got) == {"ok", "fits", "sameRequests", "sameBills", "booked", "tagsKnown", "nothingOpen", "explained", "idle", "open", "oldReadRun", "oldReadTo"}
    assert got["open"] == 0 and got["oldReadRun"].split("-")[0] == str(w.acct()["collectorEpoch"])
    w.table.rows[(PK, "account")]["dispatchStopped"] = False
    assert back()["idle"] is False and back()["ok"] is False
    w.table.rows[(PK, "account")]["dispatchStopped"] = True
    w.clock.step(minutes=11)                                              # the last whole read is too old
    assert back()["nothingOpen"] is False and back()["ok"] is False
    for n in range(201):
        w.table.create_entity({"PartitionKey": PK, "RowKey": "reqbind:" + str(uuid.uuid4()), "item": "item:old:000", "attempt": "attempt:old:000:01"})
    assert back() == {"ok": False, "fits": False, "open": 0}
