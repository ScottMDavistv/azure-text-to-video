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
from fal_capacity_ledger import LedgerRefused, coverage_digest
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

    def caught_up(self):
        """Minutes until every old piece was read again after a long time; at most two rounds of 23 pieces of three lists."""
        for n in range(150):
            if self.problem() != "not_read_again":
                return n
            self.minutes()
        raise AssertionError("the old pieces were not read again in time")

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
    """Old pieces are read again every third run here, not every tenth: the same rule, fewer simulated minutes."""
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
    got = w.minutes()
    assert got["coverage"] == {f"{f}:recent": "complete" for f in ("bill", "req", "tag")}
    assert len(w.facts("req")) == len(w.facts("bill")) == n and w.problem() is None
    w.minutes(2)
    assert usable(w) == (True, True)


def test_five_thousand_ids_and_the_cost_stays_flat(w):
    history(w, 5000, w.clock() + timedelta(seconds=10))
    w.clock.step(hours=45)
    w.minutes()
    w.days(1)
    w.minutes(3)
    assert len(w.facts("req")) == 5000 and w.problem() is None and usable(w) == (True, True)
    w.fal.calls.clear()
    w.minutes()
    lists = [c for c in w.fal.calls if "start" in c[1]]
    assert len(lists) <= 6 and len(w.fal.calls) <= 10                  # as with no history at all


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
    w.ledger.residual_accepted = True
    at = w.acct()["baselineAt"]
    history(w, 30, w.clock() + timedelta(seconds=10))
    w.clock.step(hours=1)
    w.minutes()
    w.days(days)
    w.minutes(3)
    w.caught_up()
    assert w.problem() is None and usable(w) == (True, True)
    assert w.acct()["baselineAt"] == at and len(w.facts("req")) == 30


def test_past_89_days_the_remaining_risk_is_admins_decision(w):
    w.minutes()
    w.days(90)
    w.minutes(2)
    w.caught_up()
    assert w.problem() == "residual_undecided" and usable(w) == (False, False)
    w.ledger.residual_accepted = True
    assert w.problem() is None and usable(w) == (True, True)


@pytest.mark.parametrize("pause, whole", [(7, True), (31, True), (88, True), (91, False)])
def test_a_pause_is_closed_while_fal_still_answers_and_never_assumed_after(w, pause, whole):
    w.ledger.residual_accepted = True
    w.minutes(2)
    w.clock.step(days=pause)
    rid = own(w, w.fal.request(w.clock() - DAY * pause / 2))
    assert w.problem() is not None                                    # nothing is taken for granted meanwhile
    got = w.minutes(3)
    if whole:
        w.caught_up()
        assert w.problem() is None and [r["rid"] for r in w.facts("req")] == [rid]
    else:
        assert got["coverage"]["req:recent"] == "gap" and w.problem() == "gap" and usable(w) == (False, False)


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
    w.days(19)
    assert not w.facts("bill")
    w.days(2)
    for _ in range(1500):
        if w.facts("bill"):
            break
        w.minutes()
    (fact,) = w.facts("bill")
    assert fact["late"] is True and fact["value"] == "7000"
    assert any(r["request_id"] == rid for r in w.ledger._evidence("bill"))      # and the ledger was told of the money


def test_a_request_that_stays_open_is_read_until_it_ends(w):
    rid = own(w, w.fal.request(w.clock() + timedelta(seconds=10), minutes=None))
    w.minutes(2)
    w.days(3)
    opened = w.cov("req")["open"]
    assert opened and w.ledger.read_coverage(w.collector)["feeds"]["req"]["from"] <= opened
    assert not list(w.ledger._rows("seenend:"))
    w.fal.requests[rid].update(end=w.clock(), status_code=500)
    w.minutes(2)
    (end,) = w.ledger._rows("seenend:")
    assert end["status"] == "500" and w.cov("req")["open"] == ""


def test_something_shown_before_and_missing_now_is_a_contradiction_until_it_is_back(w):
    rid = own(w, w.fal.request(w.clock() + timedelta(seconds=10)))
    w.minutes(3)
    w.fal.hidden.add(rid)
    got = w.minutes(12)
    assert got["coverage"]["req:recent"] == "contradicted" and w.problem() == "contradicted" and usable(w)[0] is False
    w.fal.hidden.clear()
    w.minutes(2)
    assert w.problem() is None and w.cov("req")["cleanSince"]


def test_an_empty_answer_never_passes_for_a_good_one(w):
    """The newest fact is always asked for again, so a list that wrongly comes back empty is noticed however long ago it was."""
    rid = own(w, w.fal.request(w.clock() + timedelta(seconds=10)))
    w.minutes(3)
    w.days(30)
    w.fal.hidden.add(rid)
    assert w.minutes()["coverage"]["req:recent"] == "contradicted"


# ------------------------------------------------------------------ the writer's own rules, part by part
def send(w, facts, *, start=None, end=None, part=1, parts=1, digest=None, feed="req", kind="recent", gen=None, **over):
    read = {"feed": feed, "kind": kind, "start": (start or L._utc(w.acct()["baselineAt"])).isoformat(), "end": (end or w.clock()).isoformat(),
            "part": part, "parts": parts, "digest": digest or coverage_digest([f[0] + ":" + f[1] for f in facts]), **over}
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
    chunks = [facts[:45], facts[45:90], facts[90:]]
    digest = coverage_digest([f[0] + ":" + f[1] for f in facts])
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
    dict(feed="x"), dict(kind="x"), dict(part=0), dict(part=2), dict(parts=0), dict(parts=401), dict(digest="0" * 64), dict(digest="x"), dict(extra=1), dict(gen=1)])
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
    assert send(w, [], start=w.clock() - 8 * HOUR if w.clock() - 8 * HOUR > L._utc(w.acct()["baselineAt"]) else None)["state"] == "complete"


def test_a_bill_the_ledger_does_not_have_moves_nothing(w):
    w.minutes()
    w.clock.step(minutes=5)
    rid = str(uuid.uuid4())
    fact = [[L._fact_time(w.clock() - timedelta(minutes=1)), "bill-" + "a" * 40, rid, base.ENDPOINT, "5", ""]]
    assert send(w, fact, feed="bill") == {"state": "refused", "problem": "bill_not_recorded"} and not w.facts("bill")


def test_only_the_collector_may_record_and_an_old_run_cannot(w):
    w.minutes()
    with pytest.raises(LedgerRefused, match="role_denied"):
        w.ledger.record_coverage(w.api, epoch=1, claim=1, gen=1, read={}, facts=[])
    with pytest.raises(LedgerRefused, match="claim_superseded"):
        acct = w.acct()
        w.ledger.record_coverage(w.collector, epoch=int(acct["collectorEpoch"]), claim=int(acct["collectorClaim"]) - 1, gen=1, read={}, facts=[])


# ------------------------------------------------------------------ old and new programs together, and switched off
def evidence(w):
    """Every row the collector of 5.4.4 writes, without the writer's clock marks."""
    return {k[1] for k in w.table.rows if k[1].startswith("ev:")}


def test_switched_off_the_writer_knows_nothing_of_it(monkeypatch):
    w = CoverWorld(monkeypatch, coverage=None, mode="both")
    got = w.minutes(3)
    assert "coverage" not in got and not [k for k in w.table.rows if k[1].startswith(("cov", "seen"))]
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
    w.minutes(2)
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
