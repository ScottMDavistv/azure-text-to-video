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
USERNAME = "starving-man-design"
T0 = datetime(2026, 12, 17, 18, 0, 0, tzinfo=timezone.utc)


class FakePlatform:
    """The four Fal Platform API reads the source uses, with switchable faults."""

    def __init__(self, *, balance="20.5", currency="USD", username=USERNAME, unit="second", unit_price="0.10",
                 total="1.5", billed=(), tagged=(), page_size=2):
        self.balance, self.currency, self.username = balance, currency, username
        self.unit, self.unit_price, self.total = unit, unit_price, total
        self.billed, self.tagged, self.page_size = list(billed), list(tagged), page_size
        self.calls, self.fault = [], {}

    def __call__(self, method, url, headers, body, timeout):
        u = urlsplit(url)
        path, q = u.path, dict(parse_qsl(u.query))
        self.calls.append((method, path, q, headers.get("Authorization"), body))
        assert url.startswith("https://api.fal.ai/v1/") and headers["Authorization"] == "Key " + KEY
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
            assert req["estimate_type"] == "unit_price" and method == "POST"
            return 200, ('{"estimate_type":"unit_price","total_cost":%s,"currency":"USD"}' % self.total).encode()
        if path == "/v1/models/billing-events":
            events = self.billed if q["source"] == "billed" else self.tagged
            start, end = q["start"], q["end"]
            sel = [e for e in events if start <= e["timestamp"] < end]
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


def source(fake, *, account=None, clock=None, budget=60, key=KEY):
    mono = clock or [0.0]
    reader = FalReader(fake, lambda: key, clock=lambda: mono[0], budget_seconds=budget)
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
        ("GET", "/v1/models/billing-events")}
    assert all(c[1] != "/v1/models/pricing/estimate" or b'"unit_quantity":15' in c[4] for c in fake.calls)
    assert KEY not in json.dumps(rows) and "secret" not in json.dumps(rows)
    assert all(KEY not in (c[4] or b"").decode() and KEY not in json.dumps(c[2]) for c in fake.calls)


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


def test_the_estimate_rounds_up_and_a_bad_price_leaves_the_shape_unpriced():
    obs = source(FakePlatform(total="1.0000000001")).rows(1, 2)[0]
    assert json.loads(obs["prices"])[base.SHAPE]["estimateNano"] == 1_000_000_001       # UP
    for fake in (FakePlatform(unit_price="-0.1"), FakePlatform(total="null"), FakePlatform(unit=None)):
        assert json.loads(source(fake).rows(1, 2)[0]["prices"]) == {}
    fake = FakePlatform()
    fake.fault["/v1/models/pricing/estimate"] = "500"
    obs = source(fake).rows(1, 2)[0]
    assert obs["ok"] is True and json.loads(obs["prices"]) == {}        # balance still counts; shape unpriced


@pytest.mark.parametrize("cost,expected", [("500000000", 500_000_000), ("5E+8", 500_000_000),
                                           ("500000000.5", "500000000.5"), (None, "unreadable")])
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
    reader = FalReader(slow, lambda: KEY, clock=lambda: mono[0], budget_seconds=60)
    rows = FalEvidenceSource(reader, account=account_fingerprint(USERNAME), environment=base.ENV,
                             shapes=base.SPEC, clock=lambda: T0).rows(1, 2)
    assert len(fake.calls) <= 3 and mono[0] <= 75                       # nothing started after the deadline
    assert by_kind(rows, "bill") == []


def test_an_invalid_or_unreadable_key_sends_nothing():
    fake = FakePlatform()
    for key in ("a:b", None):
        rows = source(fake, key=key).rows(1, 2)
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
    reader = FalReader(fake, lambda: KEY)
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
    src = FalEvidenceSource(FalReader(fake, lambda: KEY), account=base.ACCOUNT, environment=base.ENV,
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
           "STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION": "a" * 32}
    env.update(over)
    return {k: v for k, v in env.items() if v is not None}


def test_the_collector_reads_only_its_own_pinned_billing_secret_as_its_own_identity():
    import studio_vault_credentials as v
    url, client_id, refs = v._config(_vault_env(), "collector")
    assert client_id == "00000000-0000-0000-0000-000000000003" and refs == (("fal-billing-read", "a" * 32),)
    for over in ({"AZURE_CLIENT_ID": "00000000-0000-0000-0000-000000000002"},       # running as settlement
                 {"STUDIO_FAL_COLLECTOR_CLIENT_ID": "00000000-0000-0000-0000-000000000002"},   # shared identity
                 {"STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION": "latest"}, {"FAL_BILLING_KEY": "x"}):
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
    reader = FalReader(fail_third_page, lambda: KEY)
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
    reader = FalReader(lambda *a: (status, raw), lambda: KEY)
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
