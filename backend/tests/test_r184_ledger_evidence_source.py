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
        # 12-22: Fal requires models:requests:read for models/pricing, so prices use the requests key
        expected = RKEY if path in ("/v1/models/requests/by-endpoint", "/v1/models/pricing") else KEY
        used = headers["Authorization"]
        assert url.startswith("https://api.fal.ai/v1/")
        assert used == "Key " + expected or (path == "/v1/account/billing" and used == "Key " + RKEY)
        if path == "/v1/account/billing" and used == "Key " + RKEY:           # the requests key's own account
            if self.fault.get("requests_billing") == "403":
                return 403, b'{"error":{"type":"authorization_error","message":"x"}}'
            return 200, json.dumps({"username": getattr(self, "requests_username", self.username)}).encode()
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
            assert method == "POST" and q == {"expand": "account_pricing"} and req["items"]
            n = len(req["items"])
            doc = {"currency": "USD", "status": "complete", "confidence": "exact", "pricing": "account",
                   "cost_total": "__S__", "items": [{"index": i, "endpoint_id": item["endpoint_id"],
                                                    "status": "complete", "error": None, "cost_total": "__T__"}
                                                   for i, item in enumerate(req["items"])]}
            doc.update(self.estimate)
            raw = json.dumps(doc).replace('"__T__"', self.total)
            total = self.total if n == 1 or self.total in ("null",) else str(Decimal(self.total) * n)
            return 200, raw.replace('"__S__"', total).encode()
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
                                     "timestamp": ev("r1", 5)["timestamp"][:-1].ljust(29, "0") + "Z"}]
    quiet = rows[-1]
    assert quiet["complete"] is False and quiet["requestCount"] == 2    # a real account is never certified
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
    assert rc == 0 and report["recorded"] == 5                          # obs, bill, tag, quiet, tick
    acct = w.ledger.account_row()
    assert json.loads(acct["prices"])[base.SHAPE]["estimateNano"] == str(1_500_000_000)
    assert json.loads(acct["balanceHistory"])[-1][1] == str(20 * base.USD)
    w.clock.step(minutes=1)
    rc, report = _tick(w, client, src, state)                           # the same events again
    assert rc == 0 and report["recorded"] == 3                          # only the new obs, quiet and tick rows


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


def test_the_collector_reads_the_team_read_secrets_when_named():
    import studio_vault_credentials as v
    env = _vault_env(STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME="team-fal-billing-read",
                     STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME="team-fal-requests-read")
    assert v._config(env, "collector")[2] == (("team-fal-billing-read", "a" * 32), ("team-fal-requests-read", "c" * 32))
    for bad in ({"STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME": "fal-render"},
                {"STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME": "x", "STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME": "x"},
                {"STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME": "Team"}):
        with pytest.raises(ValueError):
            v._config(_vault_env(**bad), "collector")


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


def test_a_real_account_is_never_certified_quiet_by_the_collector(monkeypatch):
    """ChatGPT's 3i2 High ruling: even a fully empty, correctly bound read is corroboration only for
    a real account. The baseline needs the owner's freeze-and-drain step."""
    from fal_capacity_ledger import LedgerRefused
    w = _quiet_world(monkeypatch)
    row = _quiet_row(w, FakePlatform())
    assert row["complete"] is False and row["requestCount"] == 0
    w.publish(row)
    with pytest.raises(LedgerRefused, match="not_quiet"):
        w.quiet_start()


def test_only_a_synthetic_rehearsal_account_can_be_certified_quiet(monkeypatch):
    acct = "synthetic-rehearsal-1"
    monkeypatch.setattr(les, "account_fingerprint", lambda u: acct if u == USERNAME else "fal-x")
    src = FalEvidenceSource(FalReader(FakePlatform(), lambda: KEYS), account=acct, environment=base.ENV,
                            shapes=base.SPEC, clock=lambda: T0)
    quiet = by_kind(src.rows(1, 2), "quiet")[0]
    assert quiet["complete"] is True and quiet["requestCount"] == 0
    fake = FakePlatform(requests=[{"request_id": "rq", "endpoint_id": base.ENDPOINT,
                                   "started_at": les._iso(T0 - timedelta(minutes=5)),
                                   "sent_at": les._iso(T0 - timedelta(minutes=5)), "ended_at": None}])
    src = FalEvidenceSource(FalReader(fake, lambda: KEYS), account=acct, environment=base.ENV,
                            shapes=base.SPEC, clock=lambda: T0)
    assert by_kind(src.rows(1, 2), "quiet")[0]["requestCount"] == 1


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
    # v3 build re-review H1: the conflicting key is never chosen and never dropped: it is published
    # incomplete (readComplete=false), so it holds the fence but can never join an ID
    assert [(r["key"], r["readComplete"]) for r in by_kind(rows, "tag")] == [("c" * 24 + ":r1", False),
                                                                             ("d" * 24 + ":r2", True)]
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
    assert rc == 0 and report["source"]["unpriced"] == [base.SHAPE]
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


# ============================================================================ step 3i3 (review)
@pytest.mark.parametrize("how", ["other_account", "cannot_verify"])
def test_a_requests_key_not_bound_to_this_account_reads_nothing_and_certifies_nothing(how, monkeypatch):
    """ChatGPT's 3i2 High: a different-account requests key returned an empty list and the baseline
    was set. Now the requests key's own account is checked first; unverified means no list read."""
    acct = "synthetic-rehearsal-1"                                    # even where certification is allowed
    monkeypatch.setattr(les, "account_fingerprint", lambda u: acct if u == USERNAME else "fal-" + u)
    fake = FakePlatform()
    if how == "other_account":
        fake.requests_username = "someone-else"
    else:
        fake.fault["requests_billing"] = "403"
    src = FalEvidenceSource(FalReader(fake, lambda: KEYS), account=acct, environment=base.ENV,
                            shapes=base.SPEC, clock=lambda: T0)
    quiet = by_kind(src.rows(1, 2), "quiet")[0]
    assert quiet["complete"] is False and src.diagnostics["requests_key"] == "unverified"
    assert not any(p == "/v1/models/requests/by-endpoint" for _, p, *_ in fake.calls)


def test_equivalent_timestamp_spellings_are_one_bill_and_distinct_subseconds_are_two():
    a = {**ev("r1", 5), "timestamp": "2026-12-17T17:55:00.123456789Z"}
    b = {**a, "timestamp": "2026-12-17T17:55:00.123456789+00:00"}
    c = {**a, "timestamp": "2026-12-17T10:55:00.123456789-07:00"}
    d = {**a, "timestamp": "2026-12-17T17:55:00.123456788Z"}                   # 1 ns earlier: a revision
    rows = by_kind(source(FakePlatform(billed=[a, b, c, d])).rows(1, 2), "bill")
    assert len(rows) == 2


def test_a_tag_with_a_non_utc_offset_is_published_in_utc_and_accepted_by_the_writer(svc, monkeypatch):
    _fp_is_the_world_account(monkeypatch)
    w, client = svc
    now = w.clock()
    local = (now - timedelta(minutes=5)).astimezone(timezone(timedelta(hours=-7)))
    stamp = local.strftime("%Y-%m-%dT%H:%M:%S.123456789-07:00")
    tagged = [{**ev("rz", 5), "timestamp": stamp, "tags": {"vr-op": "e" * 24}, "_force": True}]
    fake = FakePlatform(balance="20", tagged=tagged)
    src = FalEvidenceSource(FalReader(fake, lambda: KEYS), account=base.ACCOUNT, environment=base.ENV,
                            shapes=base.SPEC, clock=w.clock)
    tag = by_kind(src.rows(1, 2), "tag")[0]
    assert tag["timestamp"].endswith("Z") and ".123456789" in tag["timestamp"]
    rc, report = _tick(w, client, src, MemState())
    assert rc == 0 and report["recorded"] >= 2                         # the tag row was accepted


def test_a_parse_that_finishes_after_the_deadline_is_not_evidence(monkeypatch):
    mono = [0.0]
    fake = FakePlatform(billed=[ev("r1", 5)])
    real_parse = les._strict_json
    calls = {"n": 0}

    def slow_parse(raw):
        calls["n"] += 1
        doc = real_parse(raw)
        if b"billing_events" in raw and calls["n"] >= 5:
            mono[0] += 120                                              # the final parse runs past the cutoff
        return doc
    monkeypatch.setattr(les, "_strict_json", slow_parse)
    src = FalEvidenceSource(FalReader(fake, lambda: KEYS, clock=lambda: mono[0], budget_seconds=60),
                            account=account_fingerprint(USERNAME), environment=base.ENV, shapes=base.SPEC,
                            clock=lambda: T0)
    rows = src.rows(1, 2)
    assert len(rows) == 1 and rows[0]["ok"] is False


def test_a_vault_read_past_the_deadline_never_starts_its_secret_reads():
    mono = [0.0]
    fake, secrets = FakePlatform(), []

    def keys(before_io=None):
        mono[0] += 100                                                  # the vault connection was slow
        before_io()                                                     # before the first secret read
        secrets.append(1)
        return KEYS
    src = FalEvidenceSource(FalReader(fake, keys, clock=lambda: mono[0], budget_seconds=60),
                            account=account_fingerprint(USERNAME), environment=base.ENV, shapes=base.SPEC,
                            clock=lambda: T0)
    rows = src.rows(1, 2)
    assert rows[0]["ok"] is False and secrets == [] and fake.calls == []


def test_the_vault_helper_checks_the_deadline_before_each_secret():
    import contextlib
    from datetime import datetime as _dt
    import studio_vault_credentials as v
    reads, checks = [], []

    class Client:
        def get_secret(self, name, version, logging_enable=False):
            reads.append(name)
            raise RuntimeError("stop")

    @contextlib.contextmanager
    def factory(url, cid):
        yield Client()

    def before_io():
        checks.append(1)
        if len(checks) == 1:
            raise TimeoutError("deadline")
    with pytest.raises(v.VaultCredentialUnavailable):
        v.read_collector_keys(env=_vault_env(), client_factory=factory, before_io=before_io)
    assert reads == [] and checks == [1]


def test_the_runner_discards_a_result_returned_after_its_cutoff(svc, monkeypatch):
    import time as _t
    import ledger_jobs_main
    w, client = svc
    real = _t.monotonic
    state = {"after": False}

    class Late(ledger_jobs_main.EvidenceSource):
        def rows(self, epoch, next_generation, deadline=None):
            state["after"] = True                                       # returns instantly, but "late"
            return []
    monkeypatch.setattr(ledger_jobs_main.time, "monotonic", lambda: real() + (10_000 if state["after"] else 0))
    rc, report = _tick(w, client, Late(), MemState())
    assert rc == 2 and report["halted"] == "evidence source timed out"


@pytest.mark.parametrize("breakage", ["empty_endpoint", "negative_units", "empty_billing", "no_identity_endpoint",
                                      "too_many_endpoints"])
def test_main_refuses_unusable_configuration_before_any_io(svc, monkeypatch, breakage):
    import ledger_jobs_main
    import azure.data.tables
    import studio_vault_credentials
    w, client = svc
    env = _full_collector_env(w)
    spec = dict(base.SPEC[base.SHAPE])
    shapes = {base.SHAPE: spec}
    if breakage == "empty_endpoint":
        spec["endpoint"] = ""
    elif breakage == "negative_units":
        spec["units"] = -15
    elif breakage == "empty_billing":
        spec["billing"] = {}
    elif breakage == "too_many_endpoints":
        shapes = {f"s{i}": {**spec, "endpoint": f"fal-ai/model-{i}"} for i in range(51)}
    env["LEDGER_SHAPES"] = json.dumps(shapes)
    if breakage == "no_identity_endpoint":
        env.pop("IDENTITY_ENDPOINT")
    for k in list(__import__("os").environ):
        if k.startswith(("LEDGER_", "STUDIO_FAL_", "IDENTITY_", "AZURE_")):
            monkeypatch.delenv(k)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    touched = []
    monkeypatch.setattr(azure.data.tables, "TableServiceClient", lambda *a, **k: touched.append("table"))
    monkeypatch.setattr(studio_vault_credentials, "_managed_client", lambda *a, **k: touched.append("vault"))
    assert ledger_jobs_main.main(["collector"]) == 5
    assert touched == []


@pytest.mark.parametrize("total,expected", [("1E-30", 1), ("0.000000000000000000000000000001", 1)])
def test_a_tiny_estimate_rounds_up_to_one_nano(total, expected):
    obs = source(FakePlatform(total=total)).rows(1, 2)[0]
    assert json.loads(obs["prices"])[base.SHAPE]["estimateNano"] == expected


@pytest.mark.parametrize("value", ["1E-31", "1E+19", "1e5000", "-1e5000", "1" + "0" * 19, "9.99E+18", "1000000000000000000.5"])
def test_numbers_outside_the_exponent_and_magnitude_bounds_are_refused(value):
    obs = source(FakePlatform(total=value)).rows(1, 2)[0]
    assert json.loads(obs["prices"]) == {base.SHAPE: les.INVALID_PRICE}
    rows = by_kind(source(FakePlatform(billed=[ev("r1", 5, cost=value)])).rows(1, 2), "bill")
    assert rows[0]["cost_estimate_nano_usd"] == "untrusted:unreadable"
    assert all(len(json.dumps(r)) < 600 for r in rows)                   # bounded canonical text


def test_the_reader_refuses_a_response_whose_parse_ends_after_the_deadline(monkeypatch):
    mono = [0.0]
    real_parse = les._strict_json

    def slow_parse(raw):
        doc = real_parse(raw)
        mono[0] += 120
        return doc
    monkeypatch.setattr(les, "_strict_json", slow_parse)
    reader = FalReader(FakePlatform(), lambda: KEYS, clock=lambda: mono[0], budget_seconds=60)
    reader.begin()
    with pytest.raises(ReadFailed, match="after the tick deadline"):
        reader.get("account/billing", [("expand", "credits")])


def test_validation_itself_refuses_missing_platform_identity_settings(svc):
    import ledger_jobs_main
    w, client = svc
    for name in ("IDENTITY_ENDPOINT", "IDENTITY_HEADER"):
        env = _full_collector_env(w)
        env.pop(name)
        with pytest.raises(ValueError):
            ledger_jobs_main.validate_collector_settings(env)


# ============================================================================ step 3i4 (review)
def test_a_delayed_http_worker_never_opens_the_request_after_the_cutoff():
    """ChatGPT's 3i3 Medium: the worker thread started late (tick time 61, deadline 60) and still
    called the session. Now the worker re-checks the absolute cutoff first: zero session calls."""
    s = FakeSession()
    send = les.requests_send(s)                                         # the caller had time left (timeout 5);
    with pytest.raises(TimeoutError):                                   # the worker thread only runs at t=61
        send("GET", les.API + "account/billing", {}, None, 5, deadline=60.0, clock=lambda: 61.0)
    assert s.kw is None                                                 # the session was never called


def test_the_worker_timeout_is_what_is_left_of_the_tick_when_it_opens():
    s = FakeSession()
    send = les.requests_send(s)
    send("GET", les.API + "x", {}, None, 15, deadline=100.0, clock=lambda: 97.5)
    assert s.kw["timeout"] == 2.5


def test_the_reader_hands_its_absolute_deadline_to_the_transport():
    seen = {}

    def send(method, url, headers, body, timeout, deadline=None, clock=None):
        seen.update(deadline=deadline, clock=clock)
        return 200, b'{"username":"u","credits":{"current_balance":1,"currency":"USD"}}'
    mono = lambda: 10.0                                                 # noqa: E731
    reader = FalReader(send, lambda: KEYS, clock=mono, budget_seconds=60)
    reader.begin(deadline=50.0)
    reader.get("account/billing", [("expand", "credits")])
    assert seen == {"deadline": 50.0, "clock": mono}


@pytest.mark.parametrize("stamp", ["2026-12-17T17:00:00+00:60", "2026-12-17T17:00:00+24:00",
                                   "9999-12-31T23:30:00-01:00", "0001-01-01T00:30:00+01:00"])
def test_malformed_or_overflowing_timestamps_fail_their_window(stamp):
    assert les._ts(stamp) is None
    bad = {**ev("r9", 7), "timestamp": stamp, "_force": True}
    rows = source(FakePlatform(billed=[ev("r1", 5), bad])).rows(1, 2)
    assert by_kind(rows, "bill") == []


# ================================================================== 12-22: Fal Platform API rate limit
# Live 12-22: Fal answered 429 "Rate limit exceeded" after about 10 Platform API calls a minute, which
# broke the every-minute collector (about 19 calls a freeze tick). One read per feed per tick now.
FREEZE_CTX = {"freezeId": "f1", "freezeAt": les._iso(T0 - timedelta(minutes=30)), "epoch": 1, "scopeKey": "scope",
              "teamCreatedAt": les._iso(T0 - timedelta(days=4)), "baselineAt": None}


def _paths(fake):
    return [(m, p, (h or "")[-6:], q.get("source", "")) for m, p, q, h, b in fake.calls]


def test_a_freeze_tick_makes_six_fal_calls_and_reads_no_prices():
    rid = "00000000-0000-4000-8000-000000000001"
    fake = FakePlatform(billed=[ev(rid, 5)], tagged=[ev(rid, 5, tags={"vr-op": "a" * 24})],
                        requests=[{"request_id": rid, "endpoint_id": base.ENDPOINT, "started_at": les._iso(T0),
                                   "sent_at": les._iso(T0), "ended_at": None}])
    fake.keys = []
    src = source(fake)
    src.context = dict(FREEZE_CTX)
    rows = src.rows(1, 5)
    calls = _paths(fake)
    assert len(calls) == 6 and len(calls) == len(set(calls))             # no identical read twice
    assert not [c for c in calls if "pricing" in c[1]]                    # nothing can be sent in a freeze
    assert src.diagnostics["falCalls"] == len(calls)
    obs = by_kind(rows, "obs")[0]
    assert json.loads(obs["prices"])[base.SHAPE] == les.INVALID_PRICE
    assert [c[1] for c in calls].count("/v1/models/billing-events") == 2   # billed + tagged, once each
    assert [c[1] for c in calls].count("/v1/models/requests/by-endpoint") == 1
    corr = {r["scanType"]: r for r in by_kind(rows, "corr")}
    assert corr["exposure"]["count"] == 1 and corr["observation"]["count"] == 1


def test_the_shared_billing_read_is_cut_to_each_window_by_timestamp():
    fake = FakePlatform(billed=[ev("r1", 5), ev("r2", 90)])
    rows = source(fake).rows(1, 2)                                         # gen 2: the 2-hour window
    assert [c[1] for c in fake.calls].count("/v1/models/billing-events") == 2
    assert sorted(b["request_id"] for b in by_kind(rows, "bill")) == ["r1", "r2"]
    assert by_kind(rows, "quiet")[0]["requestCount"] == 1                 # r2 is outside the 61-min window


def test_observation_does_not_count_a_request_that_ended_before_the_freeze():
    old, live = "00000000-0000-4000-8000-00000000000a", "00000000-0000-4000-8000-00000000000b"
    t = lambda m: les._iso(T0 - timedelta(minutes=m))
    fake = FakePlatform(requests=[
        {"request_id": old, "endpoint_id": base.ENDPOINT, "started_at": t(600), "sent_at": t(600),
         "ended_at": t(590), "status_code": 200},
        {"request_id": live, "endpoint_id": base.ENDPOINT, "started_at": t(40), "sent_at": t(40),
         "ended_at": t(20), "status_code": 200}])
    src = source(fake)
    src.context = dict(FREEZE_CTX)
    corr = {r["scanType"]: r for r in by_kind(src.rows(1, 5), "corr")}
    assert corr["exposure"]["count"] == 2                                  # since the team was created
    assert corr["observation"]["count"] == 1                               # ended 20 min ago, after freezeAt
    assert [c[1] for c in fake.calls].count("/v1/models/requests/by-endpoint") == 1


def test_reconciliation_reads_its_own_exact_window():
    fake = FakePlatform()
    src = source(fake)
    src.context = {**FREEZE_CTX, "freezeId": None, "freezeAt": None, "baselineAt": les._iso(T0 - timedelta(hours=1))}
    by_kind(src.rows(1, 6), "recon")
    starts = sorted(c[2]["start"] for c in fake.calls if c[1] == "/v1/models/requests/by-endpoint")
    assert les._iso(T0 - timedelta(hours=1)) in starts and len(starts) == 2


def test_a_failed_read_is_not_repeated_in_the_same_tick():
    fake = FakePlatform()
    fake.fault["requests_billing"] = "403"
    src = source(fake)
    src.context = dict(FREEZE_CTX)
    rows = src.rows(1, 5)
    req_acct = [c for c in _paths(fake) if c[1] == "/v1/account/billing" and c[2] == RKEY[-6:]]
    assert len(req_acct) == 1
    assert {r["readStatus"] for r in by_kind(rows, "corr")} == {"unread"}


def test_prices_use_the_requests_key_and_one_estimate_for_every_shape_of_an_endpoint():
    shapes = {"s5": {**base.SPEC[base.SHAPE], "units": 5, "billing": {"duration": "5", "resolution": "720p"}},
              "s15": base.SPEC[base.SHAPE]}
    fake = FakePlatform(total="0.5")
    reader = FalReader(fake, lambda: KEYS, clock=lambda: 0.0, budget_seconds=60)
    src = FalEvidenceSource(reader, account=account_fingerprint(USERNAME), environment=base.ENV, shapes=shapes,
                            clock=lambda: T0)
    prices = json.loads(by_kind(src.rows(1, 2), "obs")[0]["prices"])
    assert [c[1] for c in fake.calls].count("/v1/models/pricing") == 1
    est = [json.loads(c[4]) for c in fake.calls if c[1] == "/v1/models/pricing/estimate"]
    assert len(est) == 1 and [i["input"]["duration"] for i in est[0]["items"]] == ["15", "5"]
    assert prices["s5"]["estimateNano"] == prices["s15"]["estimateNano"] == 500_000_000
    assert prices["s5"]["specDigest"] == spec_digest(shapes["s5"])


def test_an_estimate_whose_items_do_not_add_up_prices_nothing():
    fake = FakePlatform(estimate={"cost_total": 9})
    obs = by_kind(source(fake).rows(1, 2), "obs")[0]
    assert json.loads(obs["prices"])[base.SHAPE] == les.INVALID_PRICE


def test_a_429_is_retried_once_after_a_wait_and_a_second_429_fails_the_read():
    mono = [0.0]
    fake = FakePlatform()
    seen = {"n": 0}
    real = fake.__call__

    def limited(method, url, headers, body, timeout):
        if "/account/billing" in url and "expand=credits" in url and seen["n"] < fake.limit:
            seen["n"] += 1
            return 429, b'{"error":{"type":"rate_limited","message":"Rate limit exceeded"}}'
        return real(method, url, headers, body, timeout)
    waits = []
    for limit, ok in ((1, True), (2, False)):
        fake.limit, seen["n"], waits[:] = limit, 0, []
        reader = FalReader(limited, lambda: KEYS, clock=lambda: mono[0], budget_seconds=60,
                           sleep=lambda s: (waits.append(s), mono.__setitem__(0, mono[0] + s)))
        src = FalEvidenceSource(reader, account=account_fingerprint(USERNAME), environment=base.ENV,
                                shapes=base.SPEC, clock=lambda: T0)
        obs = by_kind(src.rows(1, 2), "obs")[0]
        assert waits == [les.RATE_LIMIT_WAIT] and obs["ok"] is ok


def _two_shape_source(fake):
    shapes = {"s5": {**base.SPEC[base.SHAPE], "units": 5, "billing": {"duration": "5", "resolution": "720p"}},
              "s15": base.SPEC[base.SHAPE]}
    reader = FalReader(fake, lambda: KEYS, clock=lambda: 0.0, budget_seconds=60)
    return FalEvidenceSource(reader, account=account_fingerprint(USERNAME), environment=base.ENV, shapes=shapes,
                             clock=lambda: T0)


def test_p11h_h1_estimate_items_are_bound_by_their_required_index():
    item = lambda i, t: {"index": i, "endpoint_id": base.ENDPOINT, "status": "complete", "error": None, "cost_total": t}
    # sent order is s15 (index 0) then s5 (index 1); Fal answers in reverse order -> still mapped by index
    fake = FakePlatform(estimate={"cost_total": 2, "items": [item(1, 0.5), item(0, 1.5)]})
    prices = json.loads(by_kind(_two_shape_source(fake).rows(1, 2), "obs")[0]["prices"])
    assert prices["s15"]["estimateNano"] == 1_500_000_000 and prices["s5"]["estimateNano"] == 500_000_000
    bad = [[{k: v for k, v in item(0, 1.5).items() if k != "index"}, item(1, 0.5)],     # index missing
           [item(0, 1.5), item(0, 0.5)],                                                  # index repeated
           [item(0, 1.5), item(2, 0.5)],                                                  # index out of range
           [item(0, 1.5), {**item(1, 0.5), "index": True}]]                               # not an int
    for items in bad:
        fake = FakePlatform(estimate={"cost_total": 2, "items": items})
        prices = json.loads(by_kind(_two_shape_source(fake).rows(1, 2), "obs")[0]["prices"])
        assert prices["s15"] == prices["s5"] == les.INVALID_PRICE


def test_p11h_h2_prices_need_the_requests_key_bound_to_this_account():
    for setup in ("403", "other"):
        fake = FakePlatform()
        if setup == "403":
            fake.fault["requests_billing"] = "403"
        else:
            fake.requests_username = "someone-else"
        obs = by_kind(source(fake).rows(1, 2), "obs")[0]
        assert json.loads(obs["prices"])[base.SHAPE] == les.INVALID_PRICE
        assert not [c for c in fake.calls if "pricing" in c[1]]


# ================================================================== 12-22 P11p: list price when Fal has no estimate
def _ns_item(i):
    return {"index": i, "endpoint_id": base.ENDPOINT, "status": "unavailable", "cost_total": None,
            "error": {"type": "not_supported", "message": "The endpoint does not support request estimates yet."}}


def test_p11p_not_supported_estimate_uses_list_price_times_units_rounded_up():
    # the live answer (P11p, 01:59Z): price list 0.1 "seconds"; every estimate item not_supported
    fake = FakePlatform(unit="seconds", estimate={"status": "partial", "confidence": "unavailable", "cost_total": None,
                                                  "items": [_ns_item(0)]})
    src = source(fake)
    obs = by_kind(src.rows(1, 2), "obs")[0]
    price = json.loads(obs["prices"])[base.SHAPE]
    assert price == {"unit": "second", "unitPrice": "0.1", "specDigest": spec_digest(base.SPEC[base.SHAPE]),
                     "estimateNano": 1_500_000_000}                                   # 0.1 x 15 s
    assert valid_price(price, base.SPEC[base.SHAPE]) == ("0.1", 1_500_000_000)
    assert src.diagnostics["listPriced"] == [base.SHAPE]


def test_p11p_list_price_needs_the_spec_unit_and_only_not_supported_falls_back():
    ns = {"status": "partial", "confidence": "unavailable", "cost_total": None, "items": [_ns_item(0)]}
    bad_item = {**_ns_item(0), "error": {"type": "validation_error", "message": "x"}}
    cases = [FakePlatform(unit="requests", estimate=ns),                                # wrong unit
             FakePlatform(estimate={**ns, "items": [bad_item]}),                         # another error type
             FakePlatform(estimate={**ns, "items": [{**_ns_item(0), "cost_total": 1}]}),  # not_supported with a price
             FakePlatform(estimate={**ns, "currency": "EUR"}),
             FakePlatform(estimate={**ns, "pricing": "public"})]
    for fake in cases:
        obs = by_kind(source(fake).rows(1, 2), "obs")[0]
        assert json.loads(obs["prices"])[base.SHAPE] == les.INVALID_PRICE
    fake = FakePlatform(unit="seconds")
    fake.fault["/v1/models/pricing/estimate"] = "500"                                  # no answer: no fallback
    assert json.loads(by_kind(source(fake).rows(1, 2), "obs")[0]["prices"])[base.SHAPE] == les.INVALID_PRICE


def test_p11i_h1_mixed_contradictory_or_approximate_answers_price_nothing():
    complete = {"index": 1, "endpoint_id": base.ENDPOINT, "status": "complete", "error": None, "cost_total": 0.55}
    ns = {"status": "partial", "confidence": "unavailable", "cost_total": None}
    no_cost = {k: v for k, v in _ns_item(0).items() if k != "cost_total"}
    cases = [{**ns, "items": [_ns_item(0), complete]},                                     # mixed answer
             {**ns, "items": [no_cost, {**_ns_item(1)}]},                                   # cost_total omitted
             {"status": "complete", "confidence": "exact", "cost_total": None, "items": [_ns_item(0), _ns_item(1)]},
             {"status": "partial", "confidence": "approximate", "cost_total": None, "items": [_ns_item(0), _ns_item(1)]},
             {"status": "partial", "confidence": "unavailable", "cost_total": 1.23, "items": [_ns_item(0), _ns_item(1)]},
             {"status": "partial", "confidence": "unavailable", "items": [_ns_item(0), _ns_item(1)]}]
    for est in cases:
        prices = json.loads(by_kind(_two_shape_source(FakePlatform(unit="seconds", estimate=est)).rows(1, 2),
                                    "obs")[0]["prices"])
        assert prices["s15"] == prices["s5"] == les.INVALID_PRICE, est
    ok = {**ns, "items": [_ns_item(0), _ns_item(1)]}                                       # the live shape still works
    prices = json.loads(by_kind(_two_shape_source(FakePlatform(unit="seconds", estimate=ok)).rows(1, 2), "obs")[0]["prices"])
    assert prices["s15"]["estimateNano"] == 1_500_000_000 and prices["s5"]["estimateNano"] == 500_000_000
