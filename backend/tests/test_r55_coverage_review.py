"""Release 5.5, R246, review V13 round 2: a doubt is a fact of its own, at once and until that very fact was shown again."""
import json
import uuid
from datetime import timedelta

import pytest

import fal_capacity_ledger as L
import test_r184_capacity_ledger as base
from fal_capacity_ledger import LedgerRefused, coverage_digest
from test_r55_coverage import DAY, HOUR, another_run, ended, issues, made, older_read, often, own, send, usable, w  # noqa: F401

PK = f"fal:{base.ACCOUNT}"


def disputes(w, row, left=True):
    return [{k: v for k, v in d.items() if k not in ("n", "id")} for d in w.ledger._issue_facts(w.acct(), row, left)]


def bill_fact(w, at, rid, nano="5", key="a"):
    return [L._fact_time(at), "bill-" + key * 40, rid, base.ENDPOINT, nano, ""]


def ledger_bill(w, rid, *, nano="5", key="a", endpoint=base.ENDPOINT, **over):
    """A bill the ledger recorded, whoever made it."""
    w.table.create_entity({"PartitionKey": PK, "RowKey": "ev:bill:bill-" + key * 40, "request_id": rid, "endpoint_id": endpoint, "cost_estimate_nano_usd": nano,
                           "accountFp": base.ACCOUNT, "env": base.ENV, "committedAt": w.clock().isoformat(), **over})


# ------------------------------------------------------------------ HIGH 1: each disputed fact is kept whole and settled by itself
def disputed_bill(w):
    """Fal shows a bill with another amount than the one in the ledger; the lasting record never held it."""
    w.minutes()
    rid, at = own(w, str(uuid.uuid4())), w.clock() + timedelta(seconds=20)
    ledger_bill(w, rid, nano="7000")
    w.clock.step(minutes=1)
    assert send(w, [bill_fact(w, at, rid, "8000")], feed="bill")["problem"] == "conflict"
    return rid, at


def test_a_disputed_fact_that_then_disappears_stays_open(w):
    """The old rule asked only for a good read of the same time. Without the fact nothing was missing, so the doubt was gone."""
    rid, at = disputed_bill(w)
    (row,) = issues(w)
    assert disputes(w, row) == [{"key": L._fact_time(at) + ":bill-" + "a" * 40, "why": "ledger_differs", "expected": bill_fact(w, at, rid, "7000"), "observed": bill_fact(w, at, rid, "8000")}]
    for _ in range(3):
        w.clock.step(minutes=1)
        assert send(w, [], feed="bill")["state"] == "complete"           # a whole list of the same time, without the bill
        assert len(issues(w)) == 1 and w.problem() == "conflict" and usable(w) == (False, False)
    for _ in range(2):
        assert len(issues(w)) == 1
        w.clock.step(minutes=1)
        another_run(w)
        assert send(w, [bill_fact(w, at, rid, "7000")], feed="bill")["state"] == "complete"
    (done,) = issues(w, "resolved")
    assert not issues(w) and sorted(json.loads(done["sights"])["0"]) == [0, 1] and len({w.ledger._get(r)["run"].split("-")[2] for r in json.loads(done["runs"])}) == 2 and disputes(w, done, left=False)[0]["observed"][4] == "8000"      # what it was about stays on record


def test_each_fact_of_one_contradiction_is_settled_by_itself(w):
    w.minutes()
    w.clock.step(minutes=10)
    facts = made(w, 30)
    assert send(w, facts)["state"] == "complete"
    w.clock.step(minutes=1)
    assert send(w, facts[:5])["problem"] == "contradicted"
    (row,) = issues(w)
    assert [d["expected"] for d in disputes(w, row)] == facts[5:]        # all 25, each whole: not 20 IDs
    w.clock.step(minutes=1)
    for _ in range(2):
        another_run(w)
        assert send(w, facts[:-1])["problem"] == "contradicted" and issues(w)[0]["left"] == 25      # refused for the last one: proves nothing about the others
        w.clock.step(minutes=1)
    for _ in range(2):                                               # the place of the others, read whole by itself
        another_run(w)
        assert send(w, facts[:-1], kind="check", end=L._fact_at(facts[-1][0]))["state"] == "complete"
        w.clock.step(minutes=1)
    (row,) = issues(w)
    assert row["left"] == 1 and [d["expected"] for d in disputes(w, row)] == facts[-1:] and w.problem() == "contradicted"
    for _ in range(2):
        assert issues(w)
        w.clock.step(minutes=1)
        another_run(w)
        assert send(w, facts)["state"] == "complete"
    assert not issues(w)


def test_the_same_key_with_another_end_settles_nothing(w):
    w.minutes()
    w.clock.step(minutes=5)
    facts = made(w, 2)
    send(w, facts)
    w.clock.step(minutes=1)
    assert send(w, facts[:1])["problem"] == "contradicted"
    other = [facts[0], [*facts[1][:5], "500"]]
    w.clock.step(minutes=1)
    assert send(w, other)["problem"] == "conflict" and all(d["expected"] == facts[1] for r in issues(w) for d in disputes(w, r)) and len(issues(w)) == 2
    for _ in range(2):
        assert issues(w)
        w.clock.step(minutes=1)
        another_run(w)
        assert send(w, facts)["state"] == "complete"
    assert not issues(w)


def test_more_missing_facts_than_one_row_holds_are_all_waited_for(w, monkeypatch):
    monkeypatch.setattr(L, "COVERAGE_ISSUE_TEXTS", 1)
    w.minutes()
    w.clock.step(minutes=30)
    facts, size = made(w, 210), 42
    def all_of(part, upto=None):                                         # noqa: E306
        w.clock.step(minutes=1)
        n = (len(part) + size - 1) // size
        return [send(w, part[i * size:(i + 1) * size], part=i + 1, parts=n, digest=coverage_digest(part), end=w.clock()) for i in range(n)][-1]
    assert all_of(facts)["state"] == "complete"
    w.clock.step(minutes=1)
    assert send(w, [])["problem"] == "contradicted"
    rows = issues(w)
    assert len(rows) > 1 and [f for r in sorted(rows, key=lambda r: r["loKey"]) for f in (d["expected"] for d in disputes(w, r))] == facts and not w.ledger._holes(w.acct(), "req")
    assert all_of(facts[:rows[0]["count"]])["problem"] == "contradicted" and w.problem() == "contradicted"
    another_run(w)
    assert all_of(facts)["state"] == "complete" and issues(w)
    for _ in range(3):
        another_run(w)
        assert all_of(facts)["state"] == "complete"
    assert not issues(w) and sum(len(json.loads(r["sights"])) for r in issues(w, "resolved")) == 210      # each one with its own two proofs


# ------------------------------------------------------------------ HIGH 2: anything known to be incomplete stops at once
@pytest.mark.parametrize("feed", ["req", "bill", "tag"])
def test_one_list_that_could_not_be_read_stops_at_once_and_not_after_ten_minutes(w, feed):
    w.minutes(3)
    assert usable(w) == (True, True)
    w.fal.broken.add(feed)
    w.minutes()
    assert w.problem() == "read_failed" and usable(w) == (False, False)
    w.fal.broken.clear()
    w.minutes()
    assert usable(w) == (True, True)


def test_a_read_that_stopped_halfway_is_open_until_its_own_time_was_read(w):
    w.minutes()
    w.clock.step(minutes=10)
    facts = made(w, 50)
    go = lambda n: send(w, facts[(n - 1) * 42:n * 42], part=n, parts=2, digest=coverage_digest(facts), end=w.clock())       # noqa: E731
    assert go(1)["state"] == "partial"
    (hole,) = w.ledger._holes(w.acct())
    assert hole["problem"] == "unfinished" and w.ledger._under_way(w.acct(), hole)      # the run is still sending
    at = w.clock()
    w.clock.step(seconds=91)
    assert w.problem() == "unfinished"
    assert send(w, [], start=at, end=w.clock())["problem"] == "gap" and w.problem() in ("unfinished", "gap")      # a later time says nothing about it
    assert {h["problem"] for h in w.ledger._holes(w.acct())} == {"unfinished", "gap"}
    w.clock.step(seconds=1)
    assert send(w, facts[:42], part=1, parts=2, digest=coverage_digest(facts))["state"] == "partial"
    assert send(w, facts[42:], part=2, parts=2, digest=coverage_digest(facts))["state"] == "complete" and not w.ledger._holes(w.acct())


@pytest.mark.parametrize("feed, problem", [("bill", "bill_not_recorded"), ("tag", "tag_not_recorded")])
def test_money_or_a_tag_the_ledger_lacks_stops_at_once_and_only_its_own_time_clears_it(w, feed, problem):
    w.minutes()
    w.clock.step(minutes=5)
    at, rid, start = w.clock() - timedelta(minutes=4), own(w, str(uuid.uuid4())), L._fact_at(w.cov(feed)["settledTo"])
    fact = [L._fact_time(at), f"{feed}-" + "a" * 40, rid, base.ENDPOINT, "5" if feed == "bill" else "vr-x", ""]
    assert send(w, [fact], feed=feed)["problem"] == problem and w.problem() == problem and usable(w) == (False, False)
    if feed == "bill":
        ledger_bill(w, rid)
    else:
        w.table.create_entity({"PartitionKey": PK, "RowKey": "ev:tag:vr-x:" + rid, "request_id": rid, "endpoint_id": base.ENDPOINT, "token": "vr-x", "timestamp": at.isoformat(),
                               "accountFp": base.ACCOUNT, "env": base.ENV})
    w.clock.step(minutes=1)
    assert send(w, [], feed=feed, start=w.clock() - timedelta(minutes=1), kind="check")["state"] == "complete" and w.problem() == problem
    assert send(w, [fact], feed=feed, start=start)["state"] == "complete" and not w.ledger._holes(w.acct())


def test_another_set_of_models_stops_at_once(w):
    w.minutes(3)
    w.clock.step(seconds=30)
    assert w.problem() is None
    send(w, [], scope=L.coverage_scope(["another/model"]))
    assert w.problem() == "scope_changed"
    w.minutes()
    assert w.problem() is None


# ------------------------------------------------------------------ HIGH 3: time that was never read and is too old now
def test_time_that_was_never_read_stops_for_good_whatever_else_was_accepted(w):
    w.accept()                                                           # the risk of late bills: not this
    w.minutes(3)
    w.clock.step(days=95)
    w.minutes(3)
    assert w.problem() == "aged_out"
    w.days(4)
    w.minutes(3)
    aged = [r for r in w.ledger._rows("covaged:") if r["state"] == "open"]
    assert {r["why"] for r in aged} == {"never_read"} and len(aged) == 3 and w.problem() == "aged_out" and usable(w) == (False, False)
    assert all(ended(w.minutes())[f"{f}:recent"] == "complete" for f in L.COVERAGE_FEEDS)      # the record itself goes on after it


# ------------------------------------------------------------------ HIGH 4: what was approved names every fact
def test_the_identity_of_the_evidence_names_every_fact_and_that_runs_end(w):
    rid = own(w, w.fal.request(w.clock() + timedelta(seconds=10)))
    w.fal.bill(rid, w.clock() + timedelta(seconds=20))
    w.minutes(3)
    acct = w.acct()
    gen, mark = int(acct["lastObsGeneration"]), max(k[1] for k in w.table.rows if k[1].startswith("covgen:"))
    was = w.ledger._evidence_identity(acct, gen)
    assert w.ledger._evidence_identity(acct, gen) == was
    row, feeds = w.table.rows[(PK, mark)], json.loads(w.table.rows[(PK, mark)]["feeds"])
    assert set(feeds) == set(L.COVERAGE_FEEDS) and all(set(f) == {"from", "count", "digest", "readId"} and f["count"] == 1 for f in feeds.values())
    for feed in feeds:                                                   # one other fact, the same number of facts
        row["feeds"] = json.dumps({**feeds, feed: {**feeds[feed], "digest": "0" * 64}}, sort_keys=True)
        assert w.ledger._evidence_identity(acct, gen)[2] != was[2]
    row["feeds"] = json.dumps(feeds, sort_keys=True)
    assert w.ledger._evidence_identity(acct, gen) == was
    for field, value in [("claim", "1"), ("scope", "0" * 64), ("baselineAt", w.clock().isoformat()), ("accountFp", "x")]:
        kept, row[field] = row[field], value
        with pytest.raises(LedgerRefused, match="evidence_incomplete"):
            w.ledger._evidence_identity(acct, gen)
        row[field] = kept
    tick = w.table.rows.pop((PK, f"ev:tick:d-{acct['collectorEpoch']}-g{gen}"))
    with pytest.raises(LedgerRefused, match="evidence_incomplete"):      # a run that did not end proves nothing
        w.ledger._evidence_identity(acct, gen)
    w.table.rows[(PK, tick["RowKey"])] = {**tick, "committedAt": (w.clock() + timedelta(seconds=1)).isoformat()}
    assert w.ledger._evidence_identity(acct, gen) != was


# ------------------------------------------------------------------ HIGH 5: every source of the older record, each with its own list
def first_read(w):
    w.clock.step(minutes=30)
    w.minutes(2)
    return json.loads(w.row("covhistory")["facts"])


@pytest.mark.parametrize("fal", ["nothing", "only in the tagged list", "another amount", "another model"])
def test_a_recorded_bill_of_somebody_else_has_to_be_in_the_list_of_bills_exactly(w, fal):
    """Not one of our sends, and without our tag: the old comparison did not look at it."""
    rid, at = str(uuid.uuid4()), L._utc(w.acct()["baselineAt"]) + timedelta(seconds=5)
    w.fal.bill(rid, at, nano=7000)
    key = w.run.source._bill_key({}, rid, base.ENDPOINT, L._fact_time(at))[len("bill-"):] if fal in ("another amount", "another model") else "b" * 40
    w.table.create_entity({"PartitionKey": PK, "RowKey": "ev:bill:bill-" + key, "request_id": rid, "endpoint_id": base.ENDPOINT, "cost_estimate_nano_usd": "7000",
                           "accountFp": base.ACCOUNT, "env": base.ENV, "committedAt": (at + timedelta(minutes=1)).isoformat()})
    if fal == "nothing":
        w.fal.bills.clear()
    facts = {f: [L._fact_time(at), f"{f}-" + key, rid, base.ENDPOINT, "7000" if f == "bill" else "", ""] for f in ("bill", "tag")}
    just = {"nothing": [], "only in the tagged list": [("tag", facts["tag"])], "another amount": [("bill", [*facts["bill"][:4], "1", ""])],
            "another model": [("bill", [*facts["bill"][:3], "x/y", "7000", ""])]}[fal]
    assert w.ledger._history_lost(w.acct(), just) == [f"bill:{rid}:bill-{key}"]
    assert w.ledger._history_lost(w.acct(), [("bill", facts["bill"])]) == []


def test_such_a_bill_that_fal_does_not_show_blocks_until_it_does(w):
    rid = str(uuid.uuid4())
    ledger_bill(w, rid, committedAt=(w.clock() + timedelta(seconds=30)).isoformat())
    assert first_read(w) == [f"bill:{rid}:bill-" + "a" * 40]
    assert w.problem() == "history_missing" and usable(w) == (False, False)
    w.minutes(12)
    assert w.problem() == "history_missing" and w.row("covhistory")["digest"]


def test_an_older_bill_is_told_apart_only_by_proof(w):
    rid = str(uuid.uuid4())
    before = (L._utc(w.acct()["baselineAt"]) - HOUR).isoformat()
    ledger_bill(w, rid, committedAt=before)                              # recorded before the baseline: of an older time
    assert first_read(w) == []
    ledger_bill(w, rid, key="c", committedAt="")                         # no time, and no whole read since the baseline that lacks it
    assert w.ledger._history_lost(w.acct()) == [f"bill:{rid}:bill-" + "c" * 40]


@pytest.mark.parametrize("change", [None, {"status_code": 500}, {"endpoint_id": "x/y"}])
def test_a_recorded_end_has_to_be_the_same_end(w, change):
    w.minutes()
    at, rid = L._utc(w.acct()["baselineAt"]) + timedelta(seconds=5), str(uuid.uuid4())
    w.table.create_entity({"PartitionKey": PK, "RowKey": "ev:reqterm:t-" + rid, "request_id": rid, "endpoint_id": base.ENDPOINT, "ended_at": (at + timedelta(minutes=2)).isoformat(),
                           "status_code": 200, "accountFp": base.ACCOUNT, "env": base.ENV, "committedAt": (at + timedelta(minutes=3)).isoformat(), **(change or {})})
    fact = [L._fact_time(at), rid, rid, base.ENDPOINT, L._fact_time(at + timedelta(minutes=2)), "200"]
    assert w.ledger._history_lost(w.acct(), [("req", fact)]) == ([] if change is None else ["ended:" + rid])
    assert w.ledger._history_lost(w.acct()) == ["ended:" + rid]


def test_a_recorded_tag_has_to_be_in_the_tagged_list_and_not_in_the_other(w):
    at = L._utc(w.acct()["baselineAt"]) + timedelta(seconds=5)
    rid = own(w, w.fal.request(at))
    w.fal.bill(rid, at, tag="vr-other")
    w.table.create_entity({"PartitionKey": PK, "RowKey": "ev:tag:vr-mine:" + rid, "request_id": rid, "endpoint_id": base.ENDPOINT, "token": "vr-mine", "timestamp": at.isoformat(),
                           "accountFp": base.ACCOUNT, "env": base.ENV})
    assert "tag:" + rid + ":vr-mine" in first_read(w)


def test_a_billed_id_of_an_older_read_has_to_be_in_the_list_it_came_from(w):
    rid, at = str(uuid.uuid4()), L._utc(w.acct()["baselineAt"]) + timedelta(seconds=5)
    ledger_bill(w, rid, committedAt=(at + timedelta(seconds=1)).isoformat())
    older_read(w, bills=[rid])
    tagged = ("tag", [L._fact_time(at), "tag-" + "a" * 40, rid, base.ENDPOINT, "", ""])
    assert set(w.ledger._history_lost(w.acct(), [tagged])) == {"bill:" + rid, f"bill:{rid}:bill-" + "a" * 40}


def test_no_command_goes_over_the_limit_of_one_transaction(w, monkeypatch):
    sizes, finish = [], w.ledger._finish
    monkeypatch.setattr(w.ledger, "_finish", lambda acct, ops, **kw: (sizes.append(len(ops)), finish(acct, ops, **kw))[1])
    w.minutes()
    w.clock.step(minutes=5)
    send(w, [], start=w.clock() - timedelta(minutes=1))                  # a gap, and an unfinished read, are open
    facts = made(w, 42)
    send(w, facts[:10], part=1, parts=2, digest="0" * 64)
    send(w, facts[:10], scope=L.coverage_scope(["x/y"]))
    w.clock.step(minutes=1)
    assert len(w.ledger._holes(w.acct())) == 3
    assert send(w, facts)["state"] == "complete" and not w.ledger._holes(w.acct()) and max(sizes) <= 98
