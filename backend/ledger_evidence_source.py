"""R184 step 3i: the collector's evidence source - Fal Platform API reads -> EVIDENCE_SCHEMA rows.

Read-only. It never submits a render, never spends, and never logs, prints or returns a key.
Design: claude/release-5.x-R184-step3i-collector-evidence-design-2026-12-17.md (Scott's decisions
D1 account fingerprint from the Fal username, D2 a dedicated collector identity reading only the
pinned ``fal-billing-read`` secret, D3 publish billing events from every endpoint).

One tick (``rows(epoch, next_generation)``):
  1. GET /v1/account/billing?expand=credits          -> username (D1 fingerprint) and balance
  2. GET /v1/models/pricing?endpoint_id=...           -> unit and unit price per approved shape
     POST /v1/models/pricing/estimate (unit_price)    -> the shot's estimate (rounded UP to nano)
  3. GET /v1/models/billing-events?source=billed      -> bill rows (2 h window; 30 days every 60 gens)
  4. GET /v1/models/billing-events?source=tagged-billed -> tag rows (same windows)
  5. the billed read of the last 61 minutes           -> one quiet row (baseline corroboration)

Rules:
- Exact canonical URLs; the next page only with the cursor the previous page returned; a missing
  or repeated cursor, an inconsistent terminal page, a page over 1 MiB, duplicate JSON keys, a
  non-200, a redirect or a late page fails THAT read. A failed read is never evidence: the obs row
  is published with ok=false (generations stay contiguous, freshness is not renewed); a failed
  billed or tagged read publishes nothing for its window; a failed quiet read is complete=false.
- One deadline for the whole tick (``budget_seconds``): no request starts after it and every
  request is bounded by what is left.
- D1: the fingerprint is recomputed from the username every tick. If it is not the pinned account,
  the tick publishes only an obs row with ok=false and the observed fingerprint - no bill, tag or
  quiet rows: a key for another account never produces usable evidence.
- Amounts come from JSON numbers parsed as Decimal (never float). The balance rounds DOWN to nano
  and the estimate rounds UP (both toward less capacity). A billing amount that is not an exact
  integer is passed through as a string, which the ledger quarantines as untrusted.
"""
import hashlib
import json
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from urllib.parse import urlencode

from fal_capacity_ledger import EVIDENCE_SCHEMA, spec_digest
from ledger_worker import valid_fal_key

API = "https://api.fal.ai/v1/"
NANO = Decimal(10) ** 9
MAX_PAGE_BYTES = 1024 * 1024
MAX_PAGES = 100
PAGE_LIMIT = 1000
RECENT_WINDOW = timedelta(hours=2)
SWEEP_WINDOW = timedelta(days=30)
SWEEP_EVERY_GENERATIONS = 60
QUIET_WINDOW = timedelta(minutes=61)
TAG_KEY = "vr-op"
BUDGET_SECONDS = 60
REQUEST_TIMEOUT_SECONDS = 15


class ReadFailed(Exception):
    """A Fal read that is not evidence. The message is a fixed label, never response content."""


def account_fingerprint(username):
    """D1: the pinned account fingerprint for a Fal username."""
    return "fal-" + hashlib.sha256(username.encode("utf-8")).hexdigest()[:24]


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _strict_json(raw):
    def pairs(items):
        out = {}
        for k, v in items:
            if k in out:
                raise ValueError("duplicate key")
            out[k] = v
        return out

    def constant(name):
        raise ValueError("non-finite number")
    return json.loads(raw, object_pairs_hook=pairs, parse_float=Decimal, parse_constant=constant)


def _number(v):
    """A JSON number (int or Decimal, never bool) or None."""
    if type(v) is bool or not isinstance(v, (int, Decimal)):
        return None
    d = Decimal(v)
    return d if d.is_finite() else None


def _canon_number(v):
    """Stable text for a JSON number (or the JSON value itself) inside a row identity."""
    d = _number(v)
    return format(d.normalize(), "f") if d is not None else json.dumps(v, sort_keys=True, default=str)


class FalReader:
    """GET/POST with one tick deadline. ``send(method, url, headers, body, timeout)`` returns
    (status, bytes) and must not follow redirects; ``read_key()`` returns the key (never stored
    beyond one tick, never logged)."""

    def __init__(self, send, read_key, *, clock=time.monotonic, budget_seconds=BUDGET_SECONDS):
        self.send, self.read_key, self.clock, self.budget = send, read_key, clock, budget_seconds
        self.deadline, self._key = None, None

    def begin(self):
        self.deadline = self.clock() + self.budget
        try:
            key = self.read_key()
        except Exception:
            raise ReadFailed("key unavailable") from None
        if not valid_fal_key(key):
            raise ReadFailed("key unavailable")
        self._key = key

    def end(self):
        self._key = None

    def _request(self, method, url, body=None):
        left = self.deadline - self.clock()
        if left <= 1:
            raise ReadFailed("tick budget exhausted")
        headers = {"Authorization": "Key " + self._key, "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            status, raw = self.send(method, url, headers, body, min(REQUEST_TIMEOUT_SECONDS, left))
        except Exception:
            raise ReadFailed("transport") from None
        if self.clock() > self.deadline:
            raise ReadFailed("finished after the tick deadline")
        if status != 200:
            raise ReadFailed("http %d" % (status if type(status) is int else 0))
        if type(raw) is not bytes or len(raw) > MAX_PAGE_BYTES:
            raise ReadFailed("page shape")
        try:
            doc = _strict_json(raw)
        except (ValueError, RecursionError):
            raise ReadFailed("page unreadable") from None
        if type(doc) is not dict:
            raise ReadFailed("page shape")
        return doc

    def get(self, path, params):
        return self._request("GET", API + path + ("?" + urlencode(params) if params else ""))

    def post(self, path, body):
        return self._request("POST", API + path, json.dumps(body, sort_keys=True, separators=(",", ":")).encode())

    def pages(self, path, params, items_key):
        """Every page until has_more=false, by the exact cursor chain. Returns the items."""
        base = API + path + "?" + urlencode(params)
        items, cursor, seen = [], None, set()
        for _ in range(MAX_PAGES):
            url = base if cursor is None else base + "&" + urlencode([("cursor", cursor)])
            page = self._request("GET", url)
            if set(page) != {items_key, "next_cursor", "has_more"} or type(page[items_key]) is not list:
                raise ReadFailed("page shape")
            items.extend(page[items_key])
            cursor = page["next_cursor"]
            if page["has_more"] is not True:
                if page["has_more"] is not False or cursor is not None:
                    raise ReadFailed("terminal page inconsistent")
                return items
            if type(cursor) is not str or not cursor or cursor in seen:
                raise ReadFailed("cursor missing or repeated")
            seen.add(cursor)
        raise ReadFailed("too many pages")


class FalEvidenceSource:
    """``shapes``: the writer's LEDGER_SHAPES ({shape: {endpoint, units, unit, ...}})."""

    def __init__(self, reader, *, account, environment, shapes, clock=lambda: datetime.now(timezone.utc)):
        self.reader, self.account, self.env, self.clock = reader, account, environment, clock
        self.shapes = shapes

    # ------------------------------------------------------------------ one tick
    def rows(self, epoch, next_generation):
        now = self.clock()
        out = []
        try:
            self.reader.begin()
        except ReadFailed:
            return [self._obs(epoch, next_generation, now, ok=False, fp=self.account)]
        try:
            try:
                billing = self.reader.get("account/billing", [("expand", "credits")])
                fp, balance_nano, currency = self._balance(billing)
            except ReadFailed:
                return [self._obs(epoch, next_generation, now, ok=False, fp=self.account)]
            if fp != self.account:                                   # D1: another account's key
                return [self._obs(epoch, next_generation, now, ok=False, fp=fp)]
            prices = self._prices()
            out.append(self._obs(epoch, next_generation, now, ok=currency == "USD" and balance_nano is not None,
                                 fp=fp, balance_nano=balance_nano, currency=currency, prices=prices))
            window = SWEEP_WINDOW if next_generation % SWEEP_EVERY_GENERATIONS == 1 else RECENT_WINDOW
            out += self._bills(now - window, now)
            out += self._tags(now - window, now)
            out.append(self._quiet(now))
            return out
        finally:
            self.reader.end()

    # ------------------------------------------------------------------ reads
    def _balance(self, doc):
        username, credits = doc.get("username"), doc.get("credits")
        if type(username) is not str or not username or type(credits) is not dict:
            raise ReadFailed("billing shape")
        amount, currency = _number(credits.get("current_balance")), credits.get("currency")
        if type(currency) is not str:
            raise ReadFailed("billing shape")
        if amount is None or amount < 0:
            return account_fingerprint(username), None, currency
        nano = int((amount * NANO).to_integral_value(rounding=ROUND_FLOOR))     # DOWN: less capacity
        return account_fingerprint(username), nano, currency

    def _prices(self):
        """{shape: {unit, unitPrice, specDigest, estimateNano}}. A shape whose reads fail is left
        out (the ledger then treats it as unpriced, never cheaper)."""
        out = {}
        for shape, spec in sorted(self.shapes.items()):
            try:
                doc = self.reader.get("models/pricing", [("endpoint_id", spec["endpoint"])])
                if set(doc) != {"prices", "next_cursor", "has_more"} or doc["has_more"] is not False:
                    continue
                rows = [p for p in doc["prices"] if type(p) is dict and p.get("endpoint_id") == spec["endpoint"]]
                if len(rows) != 1 or rows[0].get("currency") != "USD":
                    continue
                unit, price = rows[0].get("unit"), _number(rows[0].get("unit_price"))
                est = self.reader.post("models/pricing/estimate", {
                    "estimate_type": "unit_price",
                    "endpoints": {spec["endpoint"]: {"unit_quantity": int(spec["units"])}}})
                total = _number(est.get("total_cost"))
                if (type(unit) is not str or price is None or price < 0 or total is None or total < 0
                        or est.get("currency") != "USD" or est.get("estimate_type") != "unit_price"):
                    continue
                estimate = int((total * NANO).to_integral_value(rounding=ROUND_CEILING))   # UP
                out[shape] = {"unit": unit, "unitPrice": format(price.normalize(), "f"),
                              "specDigest": spec_digest(spec), "estimateNano": estimate}
            except (ReadFailed, KeyError, TypeError, ValueError, ArithmeticError):
                continue
        return out

    def _events(self, source, start, end):
        params = [("source", source), ("start", _iso(start)), ("end", _iso(end)), ("limit", str(PAGE_LIMIT))]
        return self.reader.pages("models/billing-events", params, "billing_events")

    def _bills(self, start, end):
        try:
            events = self._events("billed", start, end)
        except ReadFailed:
            return []                                                # never "complete" from a partial read
        rows, seen = [], set()
        for e in events:
            if type(e) is not dict or type(e.get("request_id")) is not str or type(e.get("endpoint_id")) is not str:
                continue
            ident = json.dumps([e.get("request_id"), e.get("endpoint_id"), e.get("timestamp")]
                               + [_canon_number(e.get(f)) for f in
                                  ("quantity", "unit", "unit_price", "percent_discount", "cost_estimate_nano_usd")],
                               separators=(",", ":"))
            key = "bill-" + hashlib.sha256(ident.encode()).hexdigest()[:40]
            if key in seen:
                continue
            seen.add(key)
            rows.append({"kind": "bill", "key": key, "request_id": e["request_id"], "accountFp": self.account,
                         "env": self.env, "endpoint_id": e["endpoint_id"],
                         "cost_estimate_nano_usd": self._amount(e.get("cost_estimate_nano_usd"))})
        return rows

    @staticmethod
    def _amount(v):
        d = _number(v)
        if d is not None and d == d.to_integral_value() and d >= 0:
            return int(d)
        return format(d.normalize(), "f") if d is not None else "unreadable"   # untrusted at the ledger

    def _tags(self, start, end):
        try:
            events = self._events("tagged-billed", start, end)
        except ReadFailed:
            return []
        rows, seen = [], set()
        for e in events:
            tags = e.get("tags") if type(e) is dict else None
            token = tags.get(TAG_KEY) if type(tags) is dict else None
            if type(token) is not str or not token or type(e.get("request_id")) is not str \
                    or type(e.get("endpoint_id")) is not str or type(e.get("timestamp")) is not str:
                continue
            key = f"{token}:{e['request_id']}"
            if key in seen:
                continue
            seen.add(key)
            rows.append({"kind": "tag", "key": key, "token": token, "request_id": e["request_id"],
                         "accountFp": self.account, "env": self.env, "endpoint_id": e["endpoint_id"],
                         "readComplete": True, "timestamp": e["timestamp"]})
        return rows

    def _quiet(self, now):
        start = now - QUIET_WINDOW
        try:
            events = self._events("billed", start, now)
            complete, count = True, len({e.get("request_id") for e in events if type(e) is dict})
        except ReadFailed:
            complete, count = False, 0
        return {"kind": "quiet", "key": f"q-{_iso(start)}-{_iso(now)}", "accountFp": self.account, "env": self.env,
                "complete": complete, "requestCount": count, "windowStart": _iso(start), "windowEnd": _iso(now)}

    # ------------------------------------------------------------------ obs
    def _obs(self, epoch, gen, now, *, ok, fp, balance_nano=None, currency="USD", prices=None):
        return {"kind": "obs", "key": f"e{int(epoch):010d}-g{int(gen):012d}", "gen": int(gen), "ok": bool(ok),
                "accountFp": fp, "env": self.env, "currency": currency if type(currency) is str else "",
                "balanceNano": str(balance_nano) if ok and balance_nano is not None else "0",
                "receivedAt": _iso(now), "prices": json.dumps(prices or {}, sort_keys=True)}


assert set(EVIDENCE_SCHEMA) == {"obs", "bill", "tag", "quiet"}             # the four kinds built here


def requests_send(session=None):
    """Production transport: requests, no redirects, no proxies from the environment, streamed and
    capped at MAX_PAGE_BYTES; the whole request is bounded by the timeout on a daemon thread."""
    import requests
    from ledger_worker_main import PreflightTimeout, _bounded
    s = session or requests.Session()
    s.trust_env = False

    def call(method, url, headers, body, timeout):
        def run():
            r = s.request(method, url, headers=headers, data=body, timeout=timeout, allow_redirects=False,
                          stream=True)
            try:
                buf = bytearray()
                for chunk in r.iter_content(chunk_size=16384):
                    buf.extend(chunk)
                    if len(buf) > MAX_PAGE_BYTES:
                        return r.status_code, bytes(buf)                  # refused by the size check
                return r.status_code, bytes(buf)
            finally:
                r.close()
        try:
            return _bounded(run, timeout)
        except PreflightTimeout:
            raise TimeoutError("fal read deadline") from None
    return call


def production_source(env):
    """The deployed collector's source: its own identity's pinned billing-read key (D2)."""
    from studio_vault_credentials import read_collector_key
    reader = FalReader(requests_send(), lambda: read_collector_key(env=env))
    return FalEvidenceSource(reader, account=env["LEDGER_ACCOUNT_FP"], environment=env["LEDGER_ENVIRONMENT"],
                             shapes=json.loads(env["LEDGER_SHAPES"]))
