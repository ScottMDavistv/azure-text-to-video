"""Release 5.5, R246: what Fal said about requests and bills is kept here without a gap, past Fal's own 90 days."""
import json
import uuid
from datetime import timedelta

import pytest

import fal_capacity_ledger as L
import ledger_evidence_source as les
import test_r184_capacity_ledger as base
import test_r184_ledger_writer_service as ws
import test_r184_protocol_v3 as v3
from fal_capacity_ledger import LedgerRefused, coverage_digest, coverage_scope, fact_digest
from r55_cover import Collector, Platform
from test_r184_ledger_client import asgi_transport

HOUR, DAY = timedelta(hours=1), timedelta(days=1)


class CoverWorld(v3.V3World):
    """The ledger of the v3 tests with coverage, and one minute collector runs from a simulated Fal."""

    def __init__(self, patch, coverage="enforce", mode="only", **kw):
        super().__init__(activate=False, **kw)
        self.ledger.coverage = coverage
        self.fal = Platform(self.clock, lambda: int(self.balance * base.USD) if self.balance < 10**6 else self.balance, self.ledger.shapes)
        from fastapi.testclient import TestClient
        from ledger_client import LedgerClient
        from unittest.mock import MagicMock
        import jwt.api_jwt
        from datetime import datetime
        outer = self

        class Time(datetime):
            @classmethod
            def now(cls, tz=None):
                return outer.clock().astimezone(tz) if tz else outer.clock().replace(tzinfo=None)
        patch.setattr(jwt.api_jwt, "datetime", Time)
        jwks = MagicMock()
        jwks.get_signing_key_from_jwt.return_value = MagicMock(key=ws.KEY.public_key())
        cfg = ws.WC(tenant=ws.TENANT, audience=ws.AUDIENCE, studio_client_id=ws.STUDIO, owner_oids=[ws.OWNER_OID],
                    role_oids={L.ROLE_COLLECT: [ws.COLLECT_OID], L.ROLE_API: [ws.API_OID]})
        self.writer = TestClient(ws.create_app(self.ledger, cfg, jwks), headers=ws.ledger_hdr(self))

        def client(role):
            return LedgerClient("http://writer", account=self.ledger.account, environment=self.ledger.env,
                                token=lambda: ws.hdr(role, iat=int(self.clock().timestamp()))["Authorization"][7:], transport=asgi_transport(self.writer))
        self.client = client
        self.run = Collector(self.fal, client, self.clock, patch, mode=mode)

    def minutes(self, n=1, **kw):
        for _ in range(n):
            self.clock.step(minutes=1)
            out = self.run(**kw)
        return out

    def days(self, n, every=6):
        """Time passes with a run every ``every`` hours (each reaches back into what is covered); then one a minute."""
        for _ in range(int(n * 24 / every)):
            self.clock.step(hours=every)
            self.run()

    def caught_up(self, most=150, until=(None,)):
        """Runs, one a minute, until the record is whole."""
        for n in range(most):
            if self.problem() in until:
                return n
            self.minutes()
        raise AssertionError("not whole in time: %s" % self.problem())

    def accept(self):
        """ADMIN accepts what Fal can no longer show, for exactly these terms."""
        self.ledger.residual_accepted = self.ledger.read_coverage(self.collector)["residual"]

    def problem(self):
        return self.ledger._coverage_problem(self.acct())

    def cov(self, feed):
        return self.row("cov:" + feed)

    def facts(self, feed):
        return [r for r in self.ledger._rows(f"seen:{feed}:")]


@pytest.fixture
def w(monkeypatch):
    return CoverWorld(monkeypatch)


@pytest.fixture
def often(monkeypatch):
    """Old pieces are read again every third run here, not every fifth: the same rule, fewer simulated minutes."""
    monkeypatch.setattr(les, "COVERAGE_SWEEP_EVERY", 3)


def own(w, rid):
    """This request belongs to a shot of the ledger, whose money is already accounted for."""
    if (f"fal:{base.ACCOUNT}", "item:old:000") not in w.table.rows:
        w.table.create_entity({"PartitionKey": f"fal:{base.ACCOUNT}", "RowKey": "item:old:000", "state": "final", "sent": False, "endpoint": base.ENDPOINT,
                               "approval": "old", "lane": "long-video", "conflict": False, "requests": "[]", "holdNano": "0", "appliedDebitNano": "0"})
    w.table.create_entity({"PartitionKey": f"fal:{base.ACCOUNT}", "RowKey": "reqbind:" + rid, "item": "item:old:000", "attempt": "attempt:old:000:01"})
    return rid


def history(w, n, start, step=timedelta(seconds=30), bills=True):
    out = []
    for i in range(n):
        rid = own(w, w.fal.request(start + i * step))
        if bills:
            w.fal.bill(rid, start + i * step + timedelta(minutes=2), nano=1000)
        out.append(rid)
    return out


def ended(got):
    return {f"{f}:{k}": how for f, k, how in got["coverage"]["reads"]}


def usable(w):
    """Would a Resume be let through by the evidence, and would the ledger take new work?"""
    acct = w.acct()
    cur, _ = w.ledger._state(acct)
    try:
        w.ledger._recon_evidence(acct, int(acct["lastObsGeneration"]), first=False)
        return w.ledger._ready(cur), True
    except LedgerRefused:
        return w.ledger._ready(cur), False


@pytest.mark.parametrize("n", [0, 1, 89, 90, 91, 102, 103, 500])
def test_any_number_of_ids_is_kept_and_nothing_stops(w, n):
    history(w, n, w.clock() + timedelta(seconds=10))
    w.clock.step(hours=5)
    w.caught_up(40)
    got = w.minutes()
    assert got["coverage"]["complete"] is True and {k: v for k, v in ended(got).items() if "recent" in k} == {f"{f}:recent": "complete" for f in ("bill", "req", "tag")}
    assert len(w.facts("req")) == len(w.facts("bill")) == len(w.facts("tag")) == n and w.problem() is None
    w.minutes(2)
    assert usable(w) == (True, True)


def test_what_no_shot_explains_blocks_resume_but_not_forever(w):
    rid = w.fal.request(w.clock() + timedelta(seconds=10))
    w.minutes(3)
    assert usable(w) == (True, False)
    own(w, rid)
    w.minutes(2)
    assert usable(w) == (True, True)


@pytest.mark.parametrize("days", [88, 89, 90, 91, 200, 400])
def test_a_baseline_of_any_age_is_still_proven(w, days):
    """Fal no longer answers for the first weeks; our own record does. The baseline is never set again."""
    w.accept()
    at = w.acct()["baselineAt"]
    history(w, 30, w.clock() + timedelta(seconds=10))
    w.clock.step(hours=1)
    w.minutes()
    w.days(days, every=24)
    w.minutes(3)
    w.caught_up()
    assert w.problem() is None and usable(w) == (True, True)
    assert w.acct()["baselineAt"] == at and len(w.facts("req")) == 30


def test_past_89_days_the_remaining_risk_is_admins_decision(w):
    w.minutes()
    w.days(90, every=24)
    w.minutes(2)
    w.caught_up(until=("residual_undecided",))
    assert w.problem() == "residual_undecided" and usable(w) == (False, False)
    w.accept()
    assert w.problem() is None and usable(w) == (True, True)


@pytest.mark.parametrize("pause, whole", [(7, True), (31, True), (88, True), (91, False)])
def test_a_pause_is_closed_while_fal_still_answers_and_never_assumed_after(w, pause, whole):
    w.accept()
    w.minutes(2)
    w.clock.step(days=pause)
    rid = own(w, w.fal.request(w.clock() - DAY * pause / 2))
    assert w.problem() is not None                                    # nothing is taken for granted meanwhile
    got = w.minutes(3)
    if whole:
        w.caught_up()
        assert w.problem() is None and [r["rid"] for r in w.facts("req")] == [rid]
    else:
        assert ended(got)["req:history"] == "complete" and w.problem() == "aged_out" and usable(w) == (False, False)
        aged = {r["RowKey"].split(":")[1]: r for r in w.ledger._rows("covaged:")}
        assert set(aged) == set(L.COVERAGE_FEEDS) and all(r["why"] == "never_read" and r["since"] < r["to"] for r in aged.values())      # on record


@pytest.mark.parametrize("feed", ["req", "bill", "tag"])
def test_a_list_that_cannot_be_read_stops_its_coverage_only(w, feed):
    w.minutes(2)
    before = {f: w.cov(f)["coveredTo"] for f in L.COVERAGE_FEEDS}
    w.fal.broken.add(feed)
    w.minutes(3)
    assert w.cov(feed)["coveredTo"] == before[feed]
    w.minutes(9)
    assert w.problem() == "stale" and usable(w)[0] is False
    w.fal.broken.clear()
    w.minutes(2)
    assert w.problem() is None and usable(w) == (True, True)


def test_a_late_bill_is_found_by_reading_old_pieces_again(w, often):
    rid = own(w, w.fal.request(w.clock() + timedelta(seconds=10)))
    w.minutes(3)
    w.fal.bill(rid, w.clock(), nano=7000, seen_from=w.clock() + 20 * DAY)      # dated today, shown three weeks later
    w.days(19, every=24)
    assert not w.facts("bill")
    w.days(2)
    for _ in range(1500):
        if w.facts("bill"):
            break
        w.minutes()
    (fact,) = w.facts("bill")
    assert fact["late"] is True and fact["value"] == "7000"
    assert any(r["request_id"] == rid for r in w.ledger._evidence("bill"))      # and the ledger was told of the money


def test_a_request_that_ends_late_gets_its_end(w, often):
    rid = own(w, w.fal.request(w.clock() + timedelta(seconds=10), minutes=None))
    w.minutes(2)
    w.days(3)
    assert not list(w.ledger._rows("seenend:"))
    w.fal.requests[rid].update(end=w.clock(), status_code=500)
    for _ in range(60):
        if list(w.ledger._rows("seenend:")):
            break
        w.minutes()
    (end,) = w.ledger._rows("seenend:")
    w.caught_up()
    assert end["status"] == "500"


def issues(w, state="open"):
    return w.ledger._issue_rows(w.acct(), state)


def another_run(w):
    """The next run of the collector as far as its facts by hand are concerned: its own claim, balance and end."""
    acct = w.table.rows[(f"fal:{base.ACCOUNT}", "account")]
    epoch, gen, claim = int(acct["collectorEpoch"]), int(acct["lastObsGeneration"]), int(acct["collectorClaim"])
    obs, tick = [max((r for (_, k), r in w.table.rows.items() if k.startswith(x)), key=lambda r: int(r["gen"])) for x in ("ev:obs:", "ev:tick:")]
    acct.update(collectorClaim=str(claim + 1), lastObsGeneration=type(acct["lastObsGeneration"])(gen + 1))
    w.table.create_entity({**obs, "RowKey": f"ev:obs:e{epoch:010d}-g{gen + 1:012d}", "gen": gen + 1, "receivedAt": w.clock().isoformat()})
    w.table.create_entity({**tick, "RowKey": f"ev:tick:d-{epoch}-g{gen + 1}", "gen": gen + 1, "claim": str(claim + 1)})


def test_something_shown_before_and_missing_now_stops_everything_at_once_until_it_is_back(w):
    rid = own(w, w.fal.request(w.clock() + timedelta(seconds=10)))
    w.minutes(3)
    w.fal.hidden.add(rid)
    got = w.minutes()                                                 # the very next run, not ten minutes later
    assert ended(got)["req:recent"] == "contradicted" and w.problem() == "contradicted" and usable(w) == (False, False)
    (row,) = issues(w)
    assert row["problem"] == "contradicted" and rid in row["facts"] and row["count"] == 1
    w.fal.hidden.clear()
    w.minutes()
    assert len(issues(w)) == 1 and w.problem() == "contradicted"       # shown again once: not enough
    w.minutes(2)
    (done,) = issues(w, "resolved")
    assert w.problem() is None and not issues(w) and done["resolvedAt"] > done["at"] and w.cov("req")["cleanSince"]


def test_an_empty_answer_never_passes_for_a_good_one(w):
    """The newest fact is always asked for again, so a list that wrongly comes back empty is noticed however long ago it was."""
    rid = own(w, w.fal.request(w.clock() + timedelta(seconds=10)))
    w.minutes(3)
    w.days(30, every=24)
    w.fal.hidden.add(rid)
    assert ended(w.minutes())["req:recent"] == "contradicted"


# ------------------------------------------------------------------ review V13, HIGH 1: a contradiction lasts until its own place was read again
def old_and_new(w):
    """An old request and a new one; the old one is far outside what an ordinary run reads."""
    old = own(w, w.fal.request(w.clock() + timedelta(seconds=10)))
    w.minutes(3)
    w.days(20, every=24)
    new = own(w, w.fal.request(w.clock() - HOUR))
    w.minutes(3)
    w.caught_up()
    return old, new


@pytest.mark.parametrize("how", ["gone", "changed"])
def test_a_good_ordinary_read_does_not_clear_an_old_contradiction(w, often, how):
    old, _ = old_and_new(w)
    was = dict(w.fal.requests[old])
    if how == "gone":
        w.fal.hidden.add(old)
    else:
        w.fal.requests[old].update(status_code=500)                   # same key, another end
    for _ in range(200):
        if issues(w):
            break
        w.minutes()
    (row,) = issues(w)
    assert row["problem"] == ("contradicted" if how == "gone" else "conflict") and usable(w) == (False, False)
    for _ in range(5):
        got = ended(w.minutes())
        assert got["req:recent"] == "complete" and got["req:check"] != "complete" and usable(w) == (False, False)
    assert w.problem() == row["problem"] and len(issues(w)) == 1
    w.fal.hidden.clear()
    w.fal.requests[old] = was
    assert ended(w.minutes())["req:check"] == "complete" and issues(w)
    assert ended(w.minutes())["req:check"] == "complete" and not issues(w)
    w.minutes()
    assert usable(w) == (True, True)


def test_a_contradiction_found_in_the_first_part_lasts_even_if_the_run_dies(parts):
    w, go, chunks = parts
    go(1), go(2), go(3)
    w.clock.step(minutes=1)
    bad = [list(f) for f in chunks[0]]
    bad[3][5] = "500"
    send(w, bad, part=1, parts=3, digest="0" * 64, end=w.clock())      # the other two parts never come
    assert w.problem() == "conflict" and [r["count"] for r in issues(w)] == [1]


# ------------------------------------------------------------------ HIGH 2: nothing the ledger knew is forgotten
def older_read(w, requests=(), bills=(), **over):
    a = w.acct()
    row = dict(kind="recon", key=f"r-{a['collectorEpoch']}-g999", epoch=int(a["collectorEpoch"]), gen=999, windowStart=a["baselineAt"], windowEnd=w.clock().isoformat(), readStatus="read",
               requestIds=json.dumps(list(requests)), billedIds=json.dumps(list(bills)), accountFp=base.ACCOUNT, env=base.ENV)
    w.table.create_entity({"PartitionKey": f"fal:{base.ACCOUNT}", "RowKey": "ev:recon:" + row["key"], **row, **over})


@pytest.mark.parametrize("what", ["request", "bill", "a send of ours"])
def test_a_fact_of_an_older_read_that_the_first_read_lacks_blocks(monkeypatch, what):
    w = CoverWorld(monkeypatch)
    rid, at = str(uuid.uuid4()), w.acct()["baselineAt"]
    if what == "a send of ours":
        w.table.create_entity({"PartitionKey": f"fal:{base.ACCOUNT}", "RowKey": "attempt:old:000:01", "state": "submitted", "item": "item:old:000",
                               "sendingAt": (w.clock() + timedelta(seconds=1)).isoformat(), "requestId": rid, "tagToken": "t"})
    else:
        older_read(w, **{what + "s": [rid]})
    w.clock.step(minutes=30)
    w.minutes(2)
    row = w.row("covhistory")
    assert row["state"] == "missing" and rid in row["facts"] and w.problem() == "history_missing" and usable(w) == (False, False)
    w.minutes(7)
    assert w.problem() == "history_missing"                            # asking again does not make it go away
    own(w, rid)
    w.fal.request(L._utc(at) + timedelta(seconds=1), rid=rid)          # Fal shows it after all
    w.fal.bill(rid, L._utc(at) + timedelta(seconds=2))
    w.minutes(7)
    assert w.problem() is None and w.acct()["baselineAt"] == at


def test_resume_compares_with_the_older_reads_once_more(w):
    w.minutes(3)
    assert usable(w) == (True, True)
    older_read(w, requests=[str(uuid.uuid4())])
    assert w.row("covhistory")["state"] == "complete" and usable(w) == (True, False)


# ------------------------------------------------------------------ HIGH 3: the tagged list
def test_a_tagged_bill_without_our_tag_is_kept_and_has_to_be_explained(w):
    rid = str(uuid.uuid4())
    w.fal.bill(rid, w.clock() + timedelta(seconds=10))
    w.minutes(3)
    (fact,) = w.facts("tag")
    assert (fact["rid"], fact["value"]) == (rid, "") and usable(w) == (True, False)


def test_a_tag_of_another_shot_explains_nothing(w):
    rid = own(w, w.fal.request(w.clock() + timedelta(seconds=10)))
    w.fal.bill(rid, w.clock() + timedelta(seconds=20), tag="vr-foreign")
    w.minutes(3)
    assert [r["value"] for r in w.facts("tag")] == ["vr-foreign"] and usable(w) == (True, False)
    w.table.create_entity({"PartitionKey": f"fal:{base.ACCOUNT}", "RowKey": "attempt:old:000:01", "state": "submitted", "item": "item:old:000", "tagToken": "vr-foreign", "requestId": rid,
                           "sendingAt": (w.clock() - timedelta(minutes=3)).isoformat()})
    w.minutes(2)
    assert usable(w) == (True, True)


def test_a_request_bound_to_a_shot_of_another_model_explains_nothing(w):
    rid = own(w, w.fal.request(w.clock() + timedelta(seconds=10)))
    w.table.rows[(f"fal:{base.ACCOUNT}", "item:old:000")]["endpoint"] = "another/model"
    w.minutes(3)
    assert rid and usable(w) == (True, False)


def test_a_tag_that_shows_up_weeks_late_reaches_the_ledgers_own_evidence(w, often):
    rid = own(w, w.fal.request(w.clock() + timedelta(seconds=10)))
    w.minutes(3)
    w.fal.bill(rid, w.clock(), nano=7000, tag="vr-late", seen_from=w.clock() + 35 * DAY)
    w.days(36, every=24)
    for _ in range(300):
        if w.facts("tag"):
            break
        w.minutes()
    assert [r["value"] for r in w.facts("tag")] == ["vr-late"] and [r["token"] for r in w.ledger._evidence("tag")] == ["vr-late"]


# ------------------------------------------------------------------ the writer's own rules, part by part
def send(w, facts, *, start=None, end=None, part=1, parts=1, digest=None, feed="req", kind="recent", gen=None, **over):
    read = {"feed": feed, "kind": kind, "start": (start or L._utc(w.acct()["baselineAt"])).isoformat(), "end": (end or w.clock()).isoformat(),
            "part": part, "parts": parts, "digest": digest or coverage_digest(facts),
            "scope": coverage_scope(w.ledger._coverage_models()), **over}
    acct = w.acct()
    return w.ledger.record_coverage(w.collector, epoch=int(acct["collectorEpoch"]), claim=int(acct["collectorClaim"]),
                                    gen=int(acct["lastObsGeneration"]) if gen is None else gen, read=read, facts=facts)


def made(w, n):
    at = L._utc(w.acct()["baselineAt"])
    return [[L._fact_time(at + timedelta(seconds=i + 1)), r, r, base.ENDPOINT, L._fact_time(at + timedelta(seconds=i + 2)), "200"] for i, r in enumerate(sorted(str(uuid.uuid4()) for _ in range(n)))]


@pytest.fixture
def parts(w):
    w.minutes()                                                       # an ordinary run; then parts by hand on top of it
    w.clock.step(minutes=10)
    facts = made(w, 100)
    chunks = [facts[:42], facts[42:84], facts[84:]]
    digest = coverage_digest(facts)
    return w, lambda n, c=None, **kw: send(w, chunks[n - 1] if c is None else c, part=n, parts=3, digest=digest, end=w.clock(), **kw), chunks


def test_nothing_moves_before_the_last_part(parts):
    w, go, _ = parts
    before = dict(w.cov("req"))
    assert go(1) == go(2) == {"state": "partial", "problem": None} and dict(w.cov("req")) == before
    assert go(3) == {"state": "complete", "problem": None} and w.cov("req")["coveredTo"] > before["coveredTo"]


def test_a_repeated_part_is_answered_and_writes_nothing(parts):
    w, go, _ = parts
    go(1)
    seq = w.acct()["seq"]
    assert go(1) == {"state": "partial", "problem": None} and w.acct()["seq"] == seq
    go(2), go(3)
    seq = w.acct()["seq"]
    assert go(3)["state"] == "complete" and go(2)["state"] == "complete" and w.acct()["seq"] == seq


@pytest.mark.parametrize("order", [(2,), (1, 3), (1, 2, 1, 3, 3)])
def test_a_missing_or_reordered_part_proves_nothing(parts, order):
    w, go, chunks = parts
    before = w.cov("req")["coveredTo"]
    if order == (1, 2, 1, 3, 3):
        assert [go(n)["state"] for n in order] == ["partial"] * 3 + ["complete"] * 2
        return
    with pytest.raises(LedgerRefused, match="evidence_incomplete"):
        for n in order:
            go(n)
    assert w.cov("req")["coveredTo"] == before


def test_a_part_with_other_content_is_a_conflict(parts):
    w, go, chunks = parts
    go(1)
    with pytest.raises(LedgerRefused, match="evidence_conflict"):
        go(1, chunks[0][:-1])
    go(2)
    with pytest.raises(LedgerRefused, match="evidence_invalid"):      # not the list that was announced
        go(3, chunks[2][:-1])


def test_a_run_that_died_between_two_parts_leaves_no_progress_and_the_next_starts_over(parts):
    w, go, _ = parts
    go(1), go(2)
    before = w.cov("req")["coveredTo"]
    for f in made(w, 0) + [[r["RowKey"][len("seen:req:"):][:30], r["rid"]] for r in w.facts("req")]:
        w.fal.request(L._fact_at(f[0]), rid=f[1], minutes=1 / 60)
    for rid in [r["rid"] for r in w.facts("req")]:
        own(w, rid)
    w.minutes()
    assert w.cov("req")["coveredTo"] > before


@pytest.mark.parametrize("bad", [
    dict(feed="x"), dict(kind="x"), dict(part=0), dict(part=2), dict(parts=0), dict(parts=401), dict(digest="0" * 64), dict(digest="x"), dict(extra=1), dict(gen=1), dict(scope="x")])
def test_a_malformed_read_is_refused(w, bad):
    w.minutes(2)
    w.clock.step(minutes=1)
    with pytest.raises(LedgerRefused):
        send(w, made(w, 2), **bad)


@pytest.mark.parametrize("change", [
    lambda f: f.append(f[0]), lambda f: f.reverse(), lambda f: f[0].append("x"), lambda f: f[0].__setitem__(0, "2026-12-20"), lambda f: f[0].__setitem__(1, "x"),
    lambda f: f[0].__setitem__(0, "2026-01-01T00:00:00.000000000Z"), lambda f: f[0].__setitem__(4, None), lambda f: f.extend(f * 50)])
def test_malformed_facts_are_refused(w, change):
    w.minutes()
    w.clock.step(minutes=1)
    facts = made(w, 2)
    change(facts)
    with pytest.raises(LedgerRefused, match="evidence_invalid"):
        send(w, facts)


def test_a_read_from_too_late_a_start_is_a_gap(w):
    w.minutes()
    w.clock.step(hours=5)
    assert send(w, [], start=w.clock() - HOUR) == {"state": "refused", "problem": "gap"}
    assert send(w, [], start=L._fact_at(w.cov("req")["settledTo"]))["state"] == "complete"


def test_a_bill_the_ledger_does_not_have_moves_nothing(w):
    w.minutes()
    w.clock.step(minutes=5)
    rid = str(uuid.uuid4())
    fact = [[L._fact_time(w.clock() - timedelta(minutes=1)), "bill-" + "a" * 40, rid, base.ENDPOINT, "5", ""]]
    assert send(w, fact, feed="bill") == {"state": "refused", "problem": "bill_not_recorded"} and not w.facts("bill")


# ------------------------------------------------------------------ HIGH 4: the whole fact counts
def test_the_announced_list_binds_every_field_and_not_only_time_and_id(parts):
    w, go, chunks = parts
    before = w.cov("req")["coveredTo"]
    go(1), go(2)
    changed = [list(f) for f in chunks[2]]
    changed[0][5] = "500"                                             # the same keys, another end
    assert fact_digest(changed[0]) != fact_digest(chunks[2][0])
    with pytest.raises(LedgerRefused, match="evidence_invalid"):
        go(3, changed)
    assert w.cov("req")["coveredTo"] == before


def test_an_ended_request_that_is_open_again_is_a_contradiction(w):
    w.minutes()
    w.clock.step(minutes=5)
    facts = made(w, 3)
    assert send(w, facts)["state"] == "complete"
    w.clock.step(minutes=1)
    before = w.cov("req")["coveredTo"]
    facts[1][4:] = ["", ""]
    assert send(w, facts) == {"state": "refused", "problem": "conflict"} and w.cov("req")["coveredTo"] == before and w.problem() == "conflict"


@pytest.mark.parametrize("change", [{2: str(uuid.uuid4())}, {3: "another/model"}, {4: "8000"}, {4: "untrusted:x"}])
def test_a_bill_that_differs_from_the_one_in_the_ledger_is_a_contradiction(w, change):
    rid = own(w, w.fal.request(w.clock() + timedelta(seconds=5)))
    at = w.clock() + timedelta(seconds=10)
    w.fal.bill(rid, at, nano=7000)
    w.fal.broken.add("tag")
    w.minutes()
    (fact,) = w.facts("bill")
    key = fact["RowKey"].rsplit(":", 1)[1]
    del w.table.rows[(f"fal:{base.ACCOUNT}", fact["RowKey"])]         # as if it were read for the first time
    sent = [L._fact_time(at), key, rid, base.ENDPOINT if fact["endpoint"] == base.ENDPOINT else fact["endpoint"], "7000", ""]
    for n, v in change.items():
        sent[n] = v
    w.clock.step(minutes=1)
    assert send(w, [sent], feed="bill") == {"state": "refused", "problem": "conflict"} and not w.facts("bill") and w.problem() == "conflict"


@pytest.mark.parametrize("feed, fact", [
    ("req", ["", "200"]), ("req", ["2020-01-01T00:00:00.000000000Z", "200"]), ("req", ["x", "200"]), ("req", ["2027-06-01T00:00:00.000000000Z", "ok"]),
    ("bill", ["", ""]), ("bill", ["-1", ""]), ("bill", ["1.5", ""]), ("bill", ["5", "x"]), ("tag", ["a b", ""]), ("tag", ["a", "x"])])
def test_each_list_has_its_own_strict_form(w, feed, fact):
    w.minutes()
    w.clock.step(minutes=5)
    rid = str(uuid.uuid4())
    at = L._fact_time(w.clock() - timedelta(minutes=1))
    with pytest.raises(LedgerRefused, match="evidence_invalid"):
        send(w, [[at, rid if feed == "req" else feed + "-" + "a" * 40, rid, base.ENDPOINT, *fact]], feed=feed)


# ------------------------------------------------------------------ MEDIUM 1: the scope, and what ADMIN accepted
def test_another_set_of_models_is_not_taken(w):
    w.minutes()
    w.clock.step(minutes=1)
    assert send(w, [], scope=coverage_scope(["another/model"])) == {"state": "refused", "problem": "scope_changed"}


def test_a_new_model_needs_the_whole_history_read_again(w):
    w.minutes(3)
    first = next(iter(w.ledger.shapes.values()))
    shapes = {**w.ledger.shapes, "new-5s": {**first, "endpoint": "new/model"}}
    w.ledger.shapes = w.fal.shapes = w.run.source.shapes = shapes
    assert w.problem() == "scope_changed" and usable(w) == (False, False)
    w.minutes()
    assert w.problem() in ("not_read_again", "scope_changed")
    w.clock.step(hours=3)
    w.caught_up()
    assert json.loads(w.cov("req")["models"]) == sorted({s["endpoint"] for s in shapes.values()})


def test_a_model_taken_away_is_never_silently_dropped(w):
    w.minutes(3)
    models = json.loads(w.cov("req")["models"])
    w.table.rows[(f"fal:{base.ACCOUNT}", "cov:req")]["models"] = json.dumps(sorted([*models, "old/model"]))
    w.minutes(2)
    assert w.problem() == "scope_changed"


@pytest.mark.parametrize("value", ["accepted", "", "0" * 63])
def test_the_accepted_risk_names_exact_terms(w, value):
    with pytest.raises(ValueError):
        L.Ledger(None, account="a", environment="e", clock=None, shapes={}, coverage="enforce", residual_accepted=value)
    terms = w.ledger.read_coverage(w.collector)["residual"]
    w.minutes()
    w.table.rows[(f"fal:{base.ACCOUNT}", "account")]["baselineAt"] = (w.clock() - DAY).isoformat()
    assert w.ledger.read_coverage(w.collector)["residual"] != terms    # another baseline: another decision


def test_what_was_accepted_is_on_record(w):
    w.accept()
    w.minutes(2)
    assert w.row("covresidual:" + w.ledger.residual_accepted)["days"] == 89


# ------------------------------------------------------------------ MEDIUM 2: a good run is not yet a complete record
def test_the_report_says_apart_whether_the_record_is_complete(w):
    w.minutes(2)
    assert w.minutes()["coverage"]["complete"] is True
    w.fal.broken.add("tag")
    got = w.minutes()                                                 # exit code 0 and a good balance, as asserted by the helper
    assert got["coverage"]["complete"] is False and got["coverage"]["problem"] == "last_read_incomplete"
    w.fal.broken.clear()
    w.ledger.coverage = None                                          # a writer that does not know it
    assert w.minutes()["coverage"] == {"reads": [], "complete": False, "problem": "unconfirmed"}


def test_only_the_collector_may_record_and_an_old_run_cannot(w):
    w.minutes()
    with pytest.raises(LedgerRefused, match="role_denied"):
        w.ledger.record_coverage(w.api, epoch=1, claim=1, gen=1, read={}, facts=[])
    with pytest.raises(LedgerRefused, match="claim_superseded"):
        acct = w.acct()
        w.ledger.record_coverage(w.collector, epoch=int(acct["collectorEpoch"]), claim=int(acct["collectorClaim"]) - 1, gen=1, read={}, facts=[])


def test_an_ordinary_read_over_quiet_days_does_not_enlarge_the_pieces_of_history(w):
    """Found by the round through 5,000 IDs: enlarged after every halving, a dense old piece was never read."""
    own(w, w.fal.request(w.clock() + timedelta(seconds=10)))
    w.minutes(3)
    w.days(5, every=24)
    w.minutes(2)
    step = w.cov("req")["step"]
    w.clock.step(minutes=1)
    end = w.clock() - 3 * DAY
    assert send(w, [], start=end - DAY, end=end, kind="dense") == {"state": "narrowed", "problem": None}
    less = w.cov("req")["step"]
    assert less < step
    for _ in range(3):                                                # each reaches back five days to the newest request
        w.clock.step(minutes=1)
        assert send(w, [[r["RowKey"][len("seen:req:"):][:30], r["rid"], r["rid"], r["endpoint"], e["endedAt"], e["status"]]
                        for r, e in zip(w.facts("req"), w.ledger._rows("seenend:"))])["state"] == "complete"
    assert w.cov("req")["step"] == less


# ------------------------------------------------------------------ old and new programs together, and switched off
def evidence(w):
    """Every row the collector of 5.4.4 writes, without the writer's clock marks."""
    return {k[1] for k in w.table.rows if k[1].startswith("ev:")}


def test_switched_off_the_writer_knows_nothing_of_it(monkeypatch):
    w = CoverWorld(monkeypatch, coverage=None, mode="both")
    got = w.minutes(3)
    assert got["coverage"]["complete"] is False and not [k for k in w.table.rows if k[1].startswith(("cov", "seen"))]
    h = ws.hdr(L.ROLE_COLLECT, iat=int(w.clock().timestamp()))
    for path in ("commands/record_coverage", "read/coverage"):
        r = w.writer.post("/v1/" + path, headers=h, json={})
        assert r.status_code == 404 and r.json() == {"code": "unknown_command" if "commands" in path else "unknown_read"}


@pytest.mark.parametrize("coverage, mode", [(None, None), ("record", None), ("record", "both"), (None, "both"), ("enforce", "both")])
def test_the_rows_of_5_4_4_are_written_exactly_as_before(monkeypatch, coverage, mode):
    w = CoverWorld(monkeypatch, coverage=coverage, mode=mode)
    history(w, 3, w.clock() + timedelta(seconds=10))
    w.minutes(8)
    assert w.row(f"ev:recon:r-{w.acct()['collectorEpoch']}-g{w.acct()['lastObsGeneration']}")["readStatus"] == "read"
    if coverage != "enforce":
        assert usable(w) == (True, True)
    kinds = {k.split(":")[1] for k in evidence(w)}
    assert {"obs", "bill", "quiet", "recon", "tick"} <= kinds


def test_recording_only_never_decides(monkeypatch):
    w = CoverWorld(monkeypatch, coverage="record", mode="both")
    w.minutes(2)
    w.fal.broken.add("req")
    acct = w.acct()
    assert w.ledger._ready(w.ledger._state(acct)[0]) is True


def test_both_records_agree_about_every_id(monkeypatch):
    w = CoverWorld(monkeypatch, coverage="record", mode="both")
    history(w, 40, w.clock() + timedelta(seconds=10))
    w.clock.step(hours=1)
    for _ in range(20):                                               # every fifth run reads an old piece in place of the old list
        w.minutes()
        a = w.acct()
        if w.problem() is None and w.row(f"ev:recon:r-{a['collectorEpoch']}-g{a['lastObsGeneration']}")["readStatus"] == "read":
            break
    a = w.acct()
    recon = w.row(f"ev:recon:r-{a['collectorEpoch']}-g{a['lastObsGeneration']}")
    assert set(json.loads(recon["requestIds"])) == {r["rid"] for r in w.facts("req")} and set(json.loads(recon["billedIds"])) == {r["rid"] for r in w.facts("bill")}


def test_the_read_passes_the_published_shape(w):
    w.minutes(2)
    got = w.client(L.ROLE_API).read("coverage")
    assert got.kind == "committed" and got.result["problem"] is None and set(got.result["feeds"]) == set(L.COVERAGE_FEEDS)


@pytest.mark.parametrize("value", ["", "on", "1", "ONLY"])
def test_a_wrong_value_of_the_switch_is_refused_and_never_off(value):
    import io
    import ledger_jobs_main as jobs
    out = io.StringIO()
    assert jobs.collector_main(env={"LEDGER_COVERAGE": value}, source=object(), state=object(), out=out) == 5 and "LEDGER_COVERAGE" in out.getvalue()
    with pytest.raises(ValueError):
        L.Ledger(None, account="a", environment="e", clock=None, shapes={}, coverage=value)
