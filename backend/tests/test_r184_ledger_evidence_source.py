"""R184 step 3i: the collector's evidence source. Offline: Fal is a recorded fake platform API; the
writer is the real ASGI app over the in-memory ledger. No Azure, no Entra, no Fal."""
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import parse_qsl, urlsplit

import pytest

import test_r184_capacity_ledger as base
from test_r184_ledger_runners import MemState, _tick                           # noqa: F401
from test_r184_ledger_writer_service import svc                                # noqa: F401  (fixture)
from fal_capacity_ledger import EVIDENCE_SCHEMA, spec_digest, valid_price
import ledger_evidence_source as les
from ledger_evidence_source import FalEvidenceSource, FalReader, ReadFailed, account_fingerprint

KEY = "kid-123:secret-abcdefgh"
RKEY = "kid-456:secret-requests1"
KEYS = (KEY, RKEY)
USERNAME = "starving-man-design"
T0 = datetime(2026, 12, 17, 18, 0, 0, tzinfo=timezone.utc)


class FakePlatform:
    """The four Fal Platform API reads the source uses, with switchable faults."""

    def __init__(self, *, balance="20.5", currency="USD", username=USERNAME, unit="second", unit_price="0.10",
                 total="1.5", billed=(), tagged=(), requests=(), page_size=2, estimate=None):
        self.balance, self.currency, self.username = balance, currency, username
        self.unit, self.unit_price, self.total = unit, unit_price, total
        self.billed, self.tagged, self.page_size = list(billed), list(tagged), page_size
        self.requests, self.estimate = list(requests), estimate or {}
        self.calls, self.fault = [], {}

    def __call__(self, method, url, headers, body, timeout):
        u = urlsplit(url)
        path, q = u.path, dict(parse_qsl(u.query))
        self.calls.append((method, path, q, headers.get("Authorization"), body))
        expected = RKEY if path == "/v1/models/requests/by-endpoint" else KEY
        assert url.startswith("https://api.fal.ai/v1/") and headers["Authorization"] == "Key " + expected
        fault = self.fault.get(path)
        if fault == "500":
            return 500, b'{"error":{"type":"server_error","message":"x"}}'
        if fault == "raise":
            raise ConnectionError("reset")
        if path == "/v1/account/billing":
            assert q == {"expand": "credits"}
            return 200, ('{"username":%s,"credits":{"current_balance":%s,"currency":%s}}'
                         % (json.dumps(self.username), self.balance, json.dumps(self.currency))).encode()
        if path == "/v1/models/pricing":
            return 200, ('{"prices":[{"endpoint_id":%s,"unit_price":%s,"unit":%s,"currency":"USD"}],'
                         '"next_cursor":null,"has_more":false}'
                         % (json.dumps(q["endpoint_id"]), self.unit_price, json.dumps(self.unit))).encode()
        if path == "/v1/models/pricing/estimate":
            req = json.loads(body)
            assert method == "POST" and q == {"expand": "account_pricing"} and len(req["items"]) == 1
            item = req["items"][0]
            doc = {"currency": "USD", "status": "complete", "confidence": "exact", "pricing": "account",
                   "cost_total": "__T__", "items": [{"index": 0, "endpoint_id": item["endpoint_id"],
                                                    "status": "complete", "error": None, "cost_total": "__T__"}]}
            doc.update(self.estimate)
            return 200, json.dumps(doc).replace('"__T__"', self.total).encode()
        if path == "/v1/models/requests/by-endpoint":
            if self.fault.get("requests") == "500":
                return 500, b"{}"
            page = int(q.get("cursor", "0"))
            chunk = self.requests[page * self.page_size:(page + 1) * self.page_size]
            more = (page + 1) * self.page_size < len(self.requests)
            return 200, json.dumps({"items": chunk, "next_cursor": str(page + 1) if more else None,
                                    "has_more": more}).encode()
        if path == "/v1/models/billing-events":
            events = self.billed if q["source"] == "billed" else self.tagged
            start, end = q["start"], q["end"]
            sel = [e for e in events if type(e) is not dict or e.get("timestamp") is None
                   or type(e.get("timestamp")) is not str or start <= e["timestamp"] < end
                   or getattr(self, "billed_raw", False) or e.get("_force")]
            page = int(q.get("cursor", "0"))
            chunk = sel[page * self.page_size:(page + 1) * self.page_size]
            more = (page + 1) * self.page_size < len(sel)
            doc = {"billing_events": chunk, "next_cursor": str(page + 1) if more else None, "has_more": more}
            if fault == "repeat_cursor" and more:
                doc["next_cursor"] = "0" if page else "1"
                if page:
                    doc["next_cursor"] = "1"
            if fault == "missing_cursor" and more:
                doc["next_cursor"] = None
            if fault == "terminal_with_cursor" and not more:
                doc["next_cursor"] = "9"
            if fault == "extra_key":
                doc["total"] = 3
            raw = _numbers(doc)
            if fault == "dup_key":
                raw = raw.replace(b'"has_more"', b'"has_more": false, "has_more"', 1)
            if fault == "oversized":
                raw = raw + b" " * (les.MAX_PAGE_BYTES + 1)
            return 200, raw
        return 404, b"{}"


def _numbers(doc):
    """JSON with Decimal values written as JSON numbers (exactly), as Fal sends them."""
    import re
    text = json.dumps(doc, default=lambda d: "__NUM__%s__" % d)
    return re.sub(r'"__NUM__(.*?)__"', r"\1", text).encode()


def ev(rid, minutes_ago, cost="500000000", endpoint=base.ENDPOINT, tags=None):
    e = {"request_id": rid, "endpoint_id": endpoint, "timestamp": les._iso(T0 - timedelta(minutes=minutes_ago)),
         "quantity": 15, "output_units": 15, "unit": "seconds", "unit_price": Decimal("0.1"), "percent_discount": 0,
         "cost_subtotal": Decimal("1.5"), "cost_discount": 0, "cost_total": Decimal("1.5"),
         "cost_estimate_nano_usd": Decimal(cost) if cost is not None else None}
    if tags is not None:
        e["tags"] = tags
    return e


def source(fake, *, account=None, clock=None, budget=60, keys=KEYS):
    mono = clock or [0.0]
    reader = FalReader(fake, lambda: keys, clock=lambda: mono[0], budget_seconds=budget)
    return FalEvidenceSource(reader, account=account or account_fingerprint(USERNAME), environment=base.ENV,
                             shapes=base.SPEC, clock=lambda: T0)


def by_kind(rows, kind):
    return [r for r in rows if r["kind"] == kind]


def schema_ok(r):
    s = EVIDENCE_SCHEMA[r["kind"]]
    return set(r) == set(s) | {"kind", "key"} and all(t is object or type(r[f]) is t for f, t in s.items())


# ============================================================================ rows
def test_a_tick_produces_exactly_typed_rows_of_all_four_kinds():
    fake = FakePlatform(billed=[ev("r1", 5), ev("r2", 30)],
                        tagged=[ev("r1", 5, tags={"vr-op": "a" * 24}), ev("r3", 6, tags={"other": "x"})])
    rows = source(fake).rows(3, 7)
    assert [r["kind"] for r in rows] == ["obs", "bill", "bill", "tag", "quiet"]
    assert all(schema_ok(r) for r in rows)
    obs = rows[0]
    assert obs["key"] == "e0000000003-g000000000007" and obs["gen"] == 7 and obs["ok"] is True
    assert obs["accountFp"] == account_fingerprint(USERNAME) and obs["balanceNano"] == str(20_500_000_000)
    price = json.loads(obs["prices"])[base.SHAPE]
    assert price == {"unit": "second", "unitPrice": "0.1", "specDigest": spec_digest(base.SPEC[base.SHAPE]),
                     "estimateNano": 1_500_000_000}
    assert valid_price(price, base.SPEC[base.SHAPE]) == ("0.1", 1_500_000_000)    # the ledger's own check
    assert [b["request_id"] for b in by_kind(rows, "bill")] == ["r1", "r2"]
    assert by_kind(rows, "bill")[0]["cost_estimate_nano_usd"] == 500_000_000
    assert by_kind(rows, "tag") == [{"kind": "tag", "key": "a" * 24 + ":r1", "token": "a" * 24, "request_id": "r1",
                                     "accountFp": account_fingerprint(USERNAME), "env": base.ENV,
                                     "endpoint_id": base.ENDPOINT, "readComplete": True,
                                     "timestamp": ev("r1", 5)["timestamp"]}]
    quiet = rows[-1]
    assert quiet["complete"] is True and quiet["requestCount"] == 2
    assert quiet["windowEnd"] == les._iso(T0) and quiet["windowStart"] == les._iso(T0 - timedelta(minutes=61))


def test_every_request_is_a_read_and_the_key_appears_only_in_the_authorization_header():
    fake = FakePlatform(billed=[ev("r1", 5)])
    rows = source(fake).rows(1, 2)
    assert {(m, p) for m, p, *_ in fake.calls} <= {
        ("GET", "/v1/account/billing"), ("GET", "/v1/models/pricing"), ("POST", "/v1/models/pricing/estimate"),
        ("GET", "/v1/models/billing-events"), ("GET", "/v1/models/requests/by-endpoint")}
    est = [json.loads(c[4]) for c in fake.calls if c[1] == "/v1/models/pricing/estimate"]
    assert est == [{"items": [{"endpoint_id": base.ENDPOINT,
                               "input": {**base.SPEC[base.SHAPE]["billing"], "prompt": les.ESTIMATE_PROMPT}}]}]
    assert KEY not in json.dumps(rows) and RKEY not in json.dumps(rows) and "secret" not in json.dumps(rows)
    assert all(k not in (c[4] or b"").decode() and k not in json.dumps(c[2]) for c in fake.calls for k in KEYS)


def test_d1_another_accounts_key_produces_no_usable_evidence():
    fake = FakePlatform(username="someone-else", billed=[ev("r1", 5)])
    rows = source(fake).rows(1, 2)
    assert len(rows) == 1 and rows[0]["kind"] == "obs" and rows[0]["ok"] is False
    assert rows[0]["accountFp"] == account_fingerprint("someone-else") != account_fingerprint(USERNAME)
    assert not any(p == "/v1/models/billing-events" for _, p, *_ in fake.calls)


@pytest.mark.parametrize("fault", ["500", "raise"])
def test_a_failed_balance_read_is_an_ok_false_obs_and_nothing_else(fault):
    fake = FakePlatform(billed=[ev("r1", 5)])
    fake.fault["/v1/account/billing"] = fault
    rows = source(fake).rows(1, 4)
    assert rows == [source(fake)._obs(1, 4, T0, ok=False, fp=account_fingerprint(USERNAME))]
    assert rows[0]["gen"] == 4                                          # generations stay contiguous


@pytest.mark.parametrize("fault", ["500", "raise", "repeat_cursor", "missing_cursor", "terminal_with_cursor",
                                   "extra_key", "dup_key", "oversized"])
def test_a_failed_billing_read_publishes_nothing_for_its_window(fault):
    fake = FakePlatform(billed=[ev(f"r{i}", 5 + i) for i in range(5)], page_size=2)
    fake.fault["/v1/models/billing-events"] = fault
    rows = source(fake).rows(1, 2)
    assert by_kind(rows, "bill") == [] and by_kind(rows, "tag") == []
    assert by_kind(rows, "quiet")[0]["complete"] is False and by_kind(rows, "obs")[0]["ok"] is True


def test_pages_follow_the_exact_cursor_chain():
    fake = FakePlatform(billed=[ev(f"r{i}", 5 + i) for i in range(5)], page_size=2)
    rows = source(fake).rows(1, 2)
    assert sorted(b["request_id"] for b in by_kind(rows, "bill")) == [f"r{i}" for i in range(5)]
    reads = [q for _, p, q, *_ in fake.calls if p == "/v1/models/billing-events" and q["source"] == "billed"]
    assert [q.get("cursor") for q in reads[:3]] == [None, "1", "2"]


@pytest.mark.parametrize("balance,currency,ok,nano", [
    ("0", "USD", True, "0"), ("0.0000000019", "USD", True, "1"),          # rounds DOWN to nano
    ("123456.789", "USD", True, "123456789000000"), ("20", "EUR", False, "0"), ("-1", "USD", False, "0"),
    ("true", "USD", False, "0"), ('"20"', "USD", False, "0")])
def test_balance_conversion_is_exact_and_rounds_toward_less_capacity(balance, currency, ok, nano):
    obs = source(FakePlatform(balance=balance, currency=currency)).rows(1, 2)[0]
    assert (obs["ok"], obs["balanceNano"]) == (ok, nano)


def test_the_estimate_rounds_up_and_a_bad_price_is_an_explicit_invalid_price():
    obs = source(FakePlatform(total="1.0000000001")).rows(1, 2)[0]
    assert json.loads(obs["prices"])[base.SHAPE]["estimateNano"] == 1_000_000_001       # UP
    invalid = {base.SHAPE: les.INVALID_PRICE}
    for fake in (FakePlatform(unit_price="-0.1"), FakePlatform(total="null"), FakePlatform(unit=None),
                 FakePlatform(estimate={"confidence": "approximate"}), FakePlatform(estimate={"status": "partial"}),
                 FakePlatform(estimate={"pricing": "public"}), FakePlatform(estimate={"currency": "EUR"}),
                 FakePlatform(estimate={"items": []})):
        assert json.loads(source(fake).rows(1, 2)[0]["prices"]) == invalid
    fake = FakePlatform()
    fake.fault["/v1/models/pricing/estimate"] = "500"
    obs = source(fake).rows(1, 2)[0]
    assert obs["ok"] is True and json.loads(obs["prices"]) == invalid   # balance still counts; shape invalid


@pytest.mark.parametrize("cost,expected", [("500000000", 500_000_000), ("5E+8", 500_000_000),
                                           ("500000000.5", "untrusted:500000000.5"), (None, "untrusted:unreadable"),
                                           ("-5", "untrusted:-5")])
def test_billing_amounts_pass_through_exactly_or_as_untrusted(cost, expected):
    rows = source(FakePlatform(billed=[ev("r1", 5, cost=cost)])).rows(1, 2)
    assert by_kind(rows, "bill")[0]["cost_estimate_nano_usd"] == expected


def test_a_revised_billing_event_is_a_new_row_and_an_identical_one_is_not():
    a, b = ev("r1", 5), ev("r1", 5, cost="600000000")
    rows = source(FakePlatform(billed=[a, dict(a), b])).rows(1, 2)
    assert len(by_kind(rows, "bill")) == 2


def test_the_30_day_sweep_runs_every_60_generations():
    fake = FakePlatform(billed=[ev("old", 60 * 24 * 10)])
    assert by_kind(source(fake).rows(1, 2), "bill") == []                # 2-hour window
    assert [b["request_id"] for b in by_kind(source(fake).rows(1, 61), "bill")] == ["old"]


def test_the_tick_deadline_bounds_every_read():
    mono = [0.0]
    fake = FakePlatform(billed=[ev("r1", 5)])
    real = fake.__call__

    def slow(method, url, headers, body, timeout):
        mono[0] += 25                                                   # each read takes 25 s
        assert timeout <= les.REQUEST_TIMEOUT_SECONDS
        return real(method, url, headers, body, timeout)
    reader = FalReader(slow, lambda: KEYS, clock=lambda: mono[0], budget_seconds=60)
    rows = FalEvidenceSource(reader, account=account_fingerprint(USERNAME), environment=base.ENV,
                             shapes=base.SPEC, clock=lambda: T0).rows(1, 2)
    assert len(fake.calls) <= 3 and mono[0] <= 75                       # nothing started after the deadline
    assert by_kind(rows, "bill") == []


def test_an_invalid_or_unreadable_key_sends_nothing():
    fake = FakePlatform()
    for keys in (("a:b", RKEY), (KEY, None), (KEY,), KEY):
        rows = source(fake, keys=keys).rows(1, 2)
        assert rows[0]["ok"] is False and fake.calls == []

    def boom():
        raise RuntimeError("vault")
    reader = FalReader(fake, boom)
    rows = FalEvidenceSource(reader, account="x", environment=base.ENV, shapes=base.SPEC, clock=lambda: T0).rows(1, 2)
    assert rows[0]["ok"] is False and fake.calls == []


# ============================================================================ end to end
def _fp_is_the_world_account(monkeypatch):
    monkeypatch.setattr(les, "account_fingerprint",
                        lambda u: base.ACCOUNT if u == USERNAME else "fal-" + "0" * 24)


def test_the_collector_publishes_this_source_through_the_real_writer(svc, monkeypatch):
    _fp_is_the_world_account(monkeypatch)
    w, client = svc
    now = w.clock()
    fake = FakePlatform(balance="20", billed=[ev("rx", 5)], tagged=[ev("rx", 5, tags={"vr-op": "b" * 24})])
    reader = FalReader(fake, lambda: KEYS)
    src = FalEvidenceSource(reader, account=base.ACCOUNT, environment=base.ENV, shapes=base.SPEC, clock=w.clock)
    state = MemState()
    rc, report = _tick(w, client, src, state)
    assert rc == 0 and report["recorded"] == 4                          # obs, bill, tag, quiet
    acct = w.ledger.account_row()
    assert json.loads(acct["prices"])[base.SHAPE]["estimateNano"] == str(1_500_000_000)
    assert json.loads(acct["balanceHistory"])[-1][1] == str(20 * base.USD)
    w.clock.step(minutes=1)
    rc, report = _tick(w, client, src, state)                           # the same events again
    assert rc == 0 and report["recorded"] == 2                          # only the new obs and quiet rows


def test_another_accounts_key_never_reaches_the_ledger_as_usable_evidence(svc, monkeypatch):
    _fp_is_the_world_account(monkeypatch)
    w, client = svc
    now = w.clock()
    fake = FakePlatform(username="intruder", billed=[ev("ry", 5)])
    src = FalEvidenceSource(FalReader(fake, lambda: KEYS), account=base.ACCOUNT, environment=base.ENV,
                            shapes=base.SPEC, clock=lambda: now)
    before = w.ledger.account_row()
    rc, report = _tick(w, client, src, MemState())
    after = w.ledger.account_row()
    assert rc == 0 and report["rows"] == 1 and report["epoch_rolled"] == "first_run"   # one ok=false obs only
    assert after["lastObsReceivedAt"] == "" and after["balanceHistory"] == "[]"          # nothing renewed
    assert after["prices"] == "{}" and int(after["lastObsGeneration"]) == 1              # gen kept contiguous
    assert int(after.get("unmatchedNano", "0")) == int(before.get("unmatchedNano", "0"))   # no bill posted


# ============================================================================ the collector's key (D2)
def _vault_env(**over):
    env = {"STUDIO_FAL_VAULT_NAME": "kv-textvideo-test", "STUDIO_FAL_RENDER_CLIENT_ID": "00000000-0000-0000-0000-000000000001",
           "STUDIO_FAL_SETTLEMENT_CLIENT_ID": "00000000-0000-0000-0000-000000000002",
           "STUDIO_FAL_COLLECTOR_CLIENT_ID": "00000000-0000-0000-0000-000000000003",
           "AZURE_CLIENT_ID": "00000000-0000-0000-0000-000000000003",
           "STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION": "a" * 32,
           "STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION": "c" * 32}
    env.update(over)
    return {k: v for k, v in env.items() if v is not None}


def test_the_collector_reads_only_its_own_pinned_read_secrets_as_its_own_identity():
    import studio_vault_credentials as v
    url, client_id, refs = v._config(_vault_env(), "collector")
    assert client_id == "00000000-0000-0000-0000-000000000003"
    assert refs == (("fal-billing-read", "a" * 32), ("fal-requests-read", "c" * 32))     # D2 + D4, never fal-render
    for over in ({"AZURE_CLIENT_ID": "00000000-0000-0000-0000-000000000002"},       # running as settlement
                 {"STUDIO_FAL_COLLECTOR_CLIENT_ID": "00000000-0000-0000-0000-000000000002"},   # shared identity
                 {"STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION": "latest"},
                 {"STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION": None}, {"FAL_BILLING_KEY": "x"}):
        with pytest.raises(ValueError):
            v._config(_vault_env(**over), "collector")
    assert v._config(_vault_env(AZURE_CLIENT_ID="00000000-0000-0000-0000-000000000001",
                                STUDIO_FAL_RENDER_SECRET_VERSION="b" * 32), "render")[1] == \
        "00000000-0000-0000-0000-000000000001"                                       # render lane unchanged


def test_a_repeated_cursor_stops_the_read_at_once():
    fake = FakePlatform(billed=[ev(f"r{i}", 5 + i) for i in range(5)], page_size=2)
    fake.fault["/v1/models/billing-events"] = "repeat_cursor"
    source(fake).rows(1, 2)
    billed = [q for _, p, q, *_ in fake.calls if p == "/v1/models/billing-events" and q["source"] == "billed"
              and q["start"] == les._iso(T0 - les.RECENT_WINDOW)]
    assert [q.get("cursor") for q in billed] == [None, "1"]              # the repeat is never followed


def test_a_read_that_fails_midway_returns_nothing_from_its_earlier_pages():
    fake = FakePlatform(billed=[ev(f"r{i}", 5 + i) for i in range(5)], page_size=2)
    real = fake.__call__
    n = {"pages": 0}

    def fail_third_page(method, url, headers, body, timeout):
        if "billing-events" in url and "source=billed" in url:
            n["pages"] += 1
            if n["pages"] == 3:
                return 503, b"{}"
        return real(method, url, headers, body, timeout)
    reader = FalReader(fail_third_page, lambda: KEYS)
    rows = FalEvidenceSource(reader, account=account_fingerprint(USERNAME), environment=base.ENV,
                             shapes=base.SPEC, clock=lambda: T0).rows(1, 2)
    assert by_kind(rows, "bill") == []                                  # pages 1-2 were read, none published


# ============================================================================ production transport and wiring
class FakeSession:
    def __init__(self, status=200, chunks=(b"{}",), delay=0):
        self.status, self.chunks, self.delay, self.kw, self.closed, self.trust_env = status, chunks, delay, None, 0, True

    def request(self, method, url, **kw):
        import time as _t
        self.kw = dict(kw, method=method, url=url)
        _t.sleep(self.delay)
        sess = self

        class R:
            status_code = sess.status

            def iter_content(self, chunk_size):
                yield from sess.chunks

            def close(self):
                sess.closed += 1
        return R()


def test_the_production_transport_never_follows_redirects_or_environment_proxies():
    s = FakeSession(status=302)
    send = les.requests_send(s)
    assert send("GET", les.API + "account/billing", {"Authorization": "Key x"}, None, 5) == (302, b"{}")
    assert s.kw["allow_redirects"] is False and s.kw["stream"] is True and s.trust_env is False and s.closed == 1


def test_the_production_transport_caps_the_body_and_the_reader_refuses_it():
    s = FakeSession(chunks=[b"x" * 600_000] * 3)
    status, raw = les.requests_send(s)("GET", les.API + "x", {}, None, 5)
    assert status == 200 and len(raw) > les.MAX_PAGE_BYTES and len(raw) <= les.MAX_PAGE_BYTES + 600_000
    reader = FalReader(lambda *a: (status, raw), lambda: KEYS)
    reader.begin()
    with pytest.raises(ReadFailed, match="page shape"):
        reader.get("account/billing", [])


def test_a_hung_request_is_abandoned_at_its_timeout():
    import time as _t
    t0 = _t.monotonic()
    with pytest.raises(TimeoutError):
        les.requests_send(FakeSession(delay=3))("GET", les.API + "x", {}, None, 0.3)
    assert _t.monotonic() - t0 < 2


def test_the_deployed_collector_without_its_configuration_reads_nothing():
    import io
    import ledger_jobs_main
    cfg = ledger_jobs_main._production_collector({})
    assert cfg == {"source": None, "state": None}
    out = io.StringIO()
    assert ledger_jobs_main.collector_main(env={}, out=out, **cfg) == 5


# ============================================================================ step 3i2 (review)
def _quiet_world(monkeypatch):
    """A ledger ready for its one baseline: recorded cutover, then 70 min of equal balance readings."""
    from datetime import datetime as _dt
    monkeypatch.setattr(les, "account_fingerprint",
                        lambda u: base.ACCOUNT if u == USERNAME else "fal-" + "0" * 24)
    w = base._bare_world()
    w.poll(20, minutes=10)
    w.cutover()
    w.poll(20, minutes=70)
    return w


def _quiet_row(w, fake):
    src = FalEvidenceSource(FalReader(fake, lambda: KEYS), account=base.ACCOUNT, environment=base.ENV,
                            shapes=base.SPEC, clock=w.clock)
    return by_kind(src.rows(w.epoch, 10_000), "quiet")[0]


def test_a_truly_quiet_account_can_set_the_baseline(monkeypatch):
    w = _quiet_world(monkeypatch)
    row = _quiet_row(w, FakePlatform())
    assert row["complete"] is True and row["requestCount"] == 0
    w.publish(row)
    w.quiet_start()
    assert w.ledger.account_row()["baselineSet"] is True


@pytest.mark.parametrize("case", ["null_event", "event_without_timestamp", "event_outside_window",
                                  "billed_empty_but_finished_unbilled", "still_running", "requests_unreadable",
                                  "malformed_request"])
def test_the_baseline_is_refused_unless_quiet_is_proven(monkeypatch, case):
    """ChatGPT's 3i High: billing_events [null] became complete/0 and set the baseline. Now any
    malformed input is complete=false, and an empty billed feed is not enough (D4)."""
    from fal_capacity_ledger import LedgerRefused
    w = _quiet_world(monkeypatch)
    now = w.clock()
    iso = lambda dt: les._iso(dt)                                       # noqa: E731
    fake = FakePlatform()
    if case == "null_event":
        fake.billed = [None]
        fake.billed_raw = True
    elif case == "event_without_timestamp":
        fake.billed = [{**ev("r1", 0), "timestamp": None}]
    elif case == "event_outside_window":
        fake.billed = [{**ev("r1", 0), "timestamp": iso(now + timedelta(hours=1)), "_force": True}]
    elif case == "billed_empty_but_finished_unbilled":
        fake.requests = [{"request_id": "rq1", "endpoint_id": base.ENDPOINT, "started_at": iso(now - timedelta(minutes=20)),
                          "sent_at": iso(now - timedelta(minutes=20)), "ended_at": iso(now - timedelta(minutes=10)),
                          "status_code": 200, "duration": 600}]
    elif case == "still_running":
        fake.requests = [{"request_id": "rq2", "endpoint_id": base.ENDPOINT, "started_at": iso(now - timedelta(hours=10)),
                          "sent_at": iso(now - timedelta(hours=10)), "ended_at": None, "status_code": None,
                          "duration": None}]
    elif case == "requests_unreadable":
        fake.fault["requests"] = "500"
    elif case == "malformed_request":
        fake.requests = [{"request_id": "rq3", "endpoint_id": base.ENDPOINT}]
    row = _quiet_row(w, fake)
    assert row["complete"] is False or row["requestCount"] > 0
    w.publish(row)
    with pytest.raises(LedgerRefused, match="not_quiet"):
        w.quiet_start()


def test_any_invalid_event_fails_its_whole_window_and_bad_amounts_stay_untrusted():
    good = [ev("r1", 5), ev("r2", 6)]
    for bad in ({**ev("r3", 7), "request_id": None}, {**ev("r3", 7), "timestamp": "yesterday", "_force": True},
                {**ev("r3", 7), "timestamp": les._iso(T0 + timedelta(minutes=1)), "_force": True},   # after the window
                {**ev("r3", 7), "quantity": "15"}, "not-an-event"):
        rows = source(FakePlatform(billed=good + [bad])).rows(1, 2)
        assert by_kind(rows, "bill") == []
    rows = source(FakePlatform(billed=good + [ev("r3", 7, cost="12.5")])).rows(1, 2)
    assert [b["cost_estimate_nano_usd"] for b in by_kind(rows, "bill")][-1] == "untrusted:12.5"


def test_conflicting_tags_are_surfaced_never_chosen_by_arrival_order():
    t = {"vr-op": "c" * 24}
    a, b = ev("r1", 5, tags=t), {**ev("r1", 9, tags=t), "endpoint_id": "fal-ai/other"}
    src = source(FakePlatform(tagged=[a, dict(a), b, ev("r2", 5, tags={"vr-op": "d" * 24})]))
    rows = src.rows(1, 2)
    assert [r["key"] for r in by_kind(rows, "tag")] == ["d" * 24 + ":r2"]      # the conflicting key is withheld
    assert src.diagnostics["tag_conflicts"] == ["c" * 24 + ":r1"]
    assert len(by_kind(source(FakePlatform(tagged=[a, dict(a)])).rows(1, 2), "tag")) == 1   # exact copies collapse


def test_a_pricing_page_that_is_not_a_proper_terminal_page_is_an_invalid_price():
    fake = FakePlatform()
    real = fake.__call__

    def cursor(method, url, headers, body, timeout):
        status, raw = real(method, url, headers, body, timeout)
        if "/models/pricing?" in url:
            raw = raw.replace(b'"next_cursor":null', b'"next_cursor":"x"')
        return status, raw
    rows = FalEvidenceSource(FalReader(cursor, lambda: KEYS), account=account_fingerprint(USERNAME),
                             environment=base.ENV, shapes=base.SPEC, clock=lambda: T0).rows(1, 2)
    assert json.loads(rows[0]["prices"]) == {base.SHAPE: les.INVALID_PRICE}


def test_a_failed_price_removes_the_ledgers_earlier_price(svc, monkeypatch):
    """ChatGPT's 3i Medium, against an already-priced ledger: after an estimate 500 the old price
    must no longer be eligible."""
    _fp_is_the_world_account(monkeypatch)
    w, client = svc
    fake = FakePlatform(balance="20")
    src = FalEvidenceSource(FalReader(fake, lambda: KEYS), account=base.ACCOUNT, environment=base.ENV,
                            shapes=base.SPEC, clock=w.clock)
    state = MemState()
    assert _tick(w, client, src, state)[0] == 0
    assert base.SHAPE in json.loads(w.ledger.account_row()["prices"])
    fake.fault["/v1/models/pricing/estimate"] = "500"
    w.clock.step(minutes=1)
    rc, report = _tick(w, client, src, state)
    assert rc == 0 and report["source"] == {"unpriced": [base.SHAPE]}
    assert base.SHAPE not in json.loads(w.ledger.account_row()["prices"])
    cur, _ = w.ledger._state(w.ledger.account_row())
    assert w.ledger._price(cur, base.SHAPE, timedelta(minutes=2)) is None   # not eligible at the send check


@pytest.mark.parametrize("balance,nano", [("1.00000000099999999999999999999", "1000000000"),     # 30 digits
                                          ("0.999999999999999999999999999999", "999999999")])
def test_scaling_to_nano_has_no_intermediate_rounding(balance, nano):
    assert source(FakePlatform(balance=balance)).rows(1, 2)[0]["balanceNano"] == nano


def test_distinct_high_precision_revisions_are_distinct_rows():
    a = ev("r1", 5, cost="500000000.0000000000000000001")
    b = ev("r1", 5, cost="500000000.0000000000000000002")
    rows = by_kind(source(FakePlatform(billed=[a, b])).rows(1, 2), "bill")
    assert len({r["key"] for r in rows}) == 2


def test_out_of_bound_numbers_are_not_amounts():
    obs = source(FakePlatform(balance="1" + "0" * 40)).rows(1, 2)[0]
    assert obs["ok"] is False
    rows = by_kind(source(FakePlatform(billed=[ev("r1", 5, cost="1" + "0" * 40)])).rows(1, 2), "bill")
    assert rows[0]["cost_estimate_nano_usd"] == "untrusted:unreadable"


def test_one_deadline_from_the_runner_bounds_the_source_and_nothing_starts_after_it(svc, monkeypatch):
    """ChatGPT's 3i Medium: the runner gave up and released the claim while the abandoned source
    started another provider read. Now the runner's absolute deadline is the source's."""
    import time as _t
    import ledger_jobs_main
    _fp_is_the_world_account(monkeypatch)
    w, client = svc
    monkeypatch.setattr(ledger_jobs_main, "CLAIM_SECONDS", ledger_jobs_main.CLAIM_MARGIN_SECONDS + 3)
    fake = FakePlatform(balance="20", billed=[ev("r1", 5)])
    starts, real = [], fake.__call__

    def slow(method, url, headers, body, timeout):
        starts.append(_t.monotonic())
        _t.sleep(0.8)
        return real(method, url, headers, body, timeout)
    src = FalEvidenceSource(FalReader(slow, lambda: KEYS, budget_seconds=600), account=base.ACCOUNT,
                            environment=base.ENV, shapes=base.SPEC, clock=w.clock)
    t0 = _t.monotonic()
    rc, report = _tick(w, client, src, MemState())
    returned = _t.monotonic()
    _t.sleep(2.5)                                                       # let any abandoned work continue
    assert returned - t0 < 4.5
    assert all(s < t0 + 3.2 for s in starts)                            # no read started after the deadline
    assert len(starts) == len([s for s in starts if s <= returned])     # none after the runner moved on


def _full_collector_env(w):
    from test_r184_ledger_runners import _env
    env = _env(w)
    env.update(_vault_env())
    env.update({"LEDGER_COLLECTOR_STORAGE_ACCOUNT": "stcollector", "LEDGER_COLLECTOR_STATE_TABLE": "LvCollector",
                "LEDGER_SHAPES": json.dumps(base.SPEC),
                "IDENTITY_ENDPOINT": "http://localhost:42356/msi/token", "IDENTITY_HEADER": "h"})
    env.pop("LEDGER_LANE", None)
    return env


def test_every_collector_setting_is_checked_before_any_io(svc, monkeypatch):
    import ledger_jobs_main
    w, client = svc
    env = _full_collector_env(w)
    for k in ("IDENTITY_ENDPOINT", "IDENTITY_HEADER"):
        monkeypatch.setenv(k, env[k])
    assert ledger_jobs_main.validate_collector_settings(env) == base.SPEC
    required = ledger_jobs_main.COLLECTOR_SETTINGS + (
        "LEDGER_WRITER_URL", "LEDGER_WRITER_AUDIENCE", "LEDGER_INVENTORY_DIGEST", "LEDGER_INVENTORY_JSON",
        "STUDIO_FAL_VAULT_NAME", "STUDIO_FAL_COLLECTOR_CLIENT_ID", "STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION",
        "STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION", "STUDIO_FAL_RENDER_CLIENT_ID", "STUDIO_FAL_SETTLEMENT_CLIENT_ID")
    import azure.data.tables
    import studio_vault_credentials
    touched = []
    monkeypatch.setattr(azure.data.tables, "TableServiceClient", lambda *a, **k: touched.append("table"))
    monkeypatch.setattr(studio_vault_credentials, "_managed_client", lambda *a, **k: touched.append("vault"))
    for name in required:
        broken = {k: v for k, v in env.items() if k != name}
        cfg = ledger_jobs_main._production_collector(broken)
        assert cfg == {"source": None, "state": None}, name
        out = __import__("io").StringIO()
        assert ledger_jobs_main.collector_main(env=broken, out=out, **cfg) == 5
    assert touched == []                                                # no state, vault or Fal access
