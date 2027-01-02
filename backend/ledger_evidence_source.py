"""R184 steps 3i-3i2: the collector's evidence source - Fal Platform API reads -> EVIDENCE_SCHEMA rows.

Read-only. It never submits a render, never spends, and never logs, prints or returns a key.
Design: claude/release-5.x-R184-step3i-collector-evidence-design-2026-12-17.md. Scott's decisions:
D1 the account fingerprint comes from the Fal username; D2 a dedicated collector identity with
pinned read keys only; D3 billing events from every endpoint are published; D4 (3i2) the quiet
claim needs BOTH a fully validated, empty billed feed AND an empty request list (Requests-READ key).

One tick (``rows(epoch, next_generation, deadline=...)``):
  1. GET  account/billing?expand=credits               -> username (D1) and balance
  2. GET  models/pricing?endpoint_id=...               -> unit and unit price per approved shape
     POST models/pricing/estimate?expand=account_pricing  (items: the approved shot's inputs)
                                                       -> exact, complete account-price estimate
  3. GET  models/billing-events?source=billed          -> bill rows (2 h; 30 d every 60 generations)
  4. GET  models/billing-events?source=tagged-billed   -> tag rows (same windows)
  5. quiet: the billed read of the last 61 min AND GET models/requests/by-endpoint for every
     approved endpoint over the last 24 h (Requests-READ key): quiet only if no request started,
     ended or was billed in the window and none is still unfinished.

Rules (step 3i2 review):
- Every event is validated - identity, types, timestamp inside the requested window - BEFORE any
  row of that window is emitted. One invalid event fails the whole window read: nothing from it is
  published, and a quiet read becomes complete=false. A bill with an invalid AMOUNT but a valid
  identity is kept, with the amount passed as an untrusted string (the ledger quarantines it).
- Exact duplicates collapse. Two tag events with the same key and different content are a
  conflict: no tag row for that key, and the conflict is surfaced in ``diagnostics``.
- A shape whose pricing or estimate is unavailable or invalid gets an explicit INVALID price entry,
  so the ledger removes any earlier price (it never keeps an old one eligible).
- One absolute monotonic deadline, passed in by the runner: the key read, every request and every
  result acceptance check it; nothing starts after it.
- Amounts: bounded inputs; scaling to nano is exact (no intermediate rounding); the balance rounds
  DOWN and the estimate rounds UP.
"""
import contextlib
import copy
import hashlib
import json
import re
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, localcontext
from urllib.parse import urlencode

from fal_capacity_ledger import COVERAGE_PART, COVERAGE_WINDOW, MAX_EVIDENCE_STR_BY_FIELD, coverage_scope, spec_digest, valid_price
from ledger_inventory import SYNTHETIC_PREFIX
from ledger_worker import valid_fal_key

API = "https://api.fal.ai/v1/"
MAX_PAGE_BYTES = 1024 * 1024
MAX_PAGES = 100
PAGE_LIMIT = 1000
REQUESTS_PAGE_LIMIT = 100
RECENT_WINDOW = timedelta(hours=2)
# v5.2.4: every tick reads bills and tags back far enough to cover a whole plan. The writer closes a finished
# plan only on a tick whose tag window starts before the plan's first send; a 2-hour window made any longer
# plan wait for the hourly sweep (live 12-27). Sends end 6 hours after approval (ledger_studio.APPROVAL_WINDOW);
# 2 hours are left for the last render, its billing and the close.
PLAN_WINDOW = timedelta(hours=8)
SWEEP_WINDOW = timedelta(days=30)
SWEEP_EVERY_GENERATIONS = 60
QUIET_WINDOW = timedelta(minutes=61)
FEED_MAX_RANGE = timedelta(days=89)
HISTORY_MAX_RANGE = timedelta(days=89, hours=23)      # one piece of history: a gap at the 89 day edge is asked for again while Fal still answers
RATE_LIMIT_WAIT = 6                          # seconds before the single retry of a Fal 429          # Fal caps a billing-events / requests date range at 90 days
UNFINISHED_LOOKBACK = timedelta(hours=24)
TAG_KEY = "vr-op"
COVERAGE_SWEEP_EVERY = 5                     # runs between two old pieces that are read again (R246)
CALLS_A_RUN = 9                              # Fal answers about ten calls a minute; history is read with what a run has left of these
LIVE_PAGES = 3                               # with R246: pages of the shared request list, and of an ordinary read by itself
HISTORY_EVERY = 3                            # "both": every third run reads history in place of the old list, until there is none left
RECON_PAGES = 2                              # with R246: the old list of every ID holds no more than this anyway
BUDGET_SECONDS = 60
REQUEST_TIMEOUT_SECONDS = 15
MAX_DIGITS = 30                       # a number with more significant digits is not accepted
MAX_USD = Decimal(10) ** 9            # a balance or estimate above this is not usable
ESTIMATE_PROMPT = "capacity estimate"
INVALID_PRICE = {"unit": None, "unavailable": True}
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?(Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)")


class ReadFailed(Exception):
    """A Fal read that is not evidence. The message is a fixed label, never response content."""


class NoAnswer(ReadFailed):
    """Proven: nothing of the list came. It was never asked for, the transport itself says that it ran out of time while connecting, or
    Fal itself answered with an error. Every other ``ReadFailed`` is an answer that this reader cannot use, a part of one, one that came
    too late, or not known: also a refused connection."""


class TooMuch(ReadFailed):
    """The list holds more pages or facts than this read may take (R246)."""


def account_fingerprint(username):
    """D1: the pinned account fingerprint for a Fal username."""
    return "fal-" + hashlib.sha256(username.encode("utf-8")).hexdigest()[:24]


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _unit(unit):
    """Fal's price list says "seconds"; the shapes say "second". Only a plain English plural of the
    same unit is folded; anything else is returned unchanged (and then fails the spec's unit check)."""
    if type(unit) is str and unit.endswith("s") and unit[:-1] in ("second", "minute", "image", "video", "request"):
        return unit[:-1]
    return unit


def _ts(text):
    """A Fal timestamp -> (aware UTC datetime, canonical UTC text) or None (step 3i3 Medium). The
    canonical text keeps all 9 subsecond digits and always ends in Z, so equivalent spellings
    (Z, +00:00, other offsets) are one identity and every emitted timestamp is UTC for the ledger."""
    if type(text) is not str or not TIMESTAMP.fullmatch(text):
        return None
    m = re.fullmatch(r"(.{19})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})", text)
    head, frac, zone = m.group(1), m.group(2) or "", m.group(3)
    try:                                      # step 3i4 Low: an overflow at a date boundary is invalid too
        whole = datetime.fromisoformat(head + ("+00:00" if zone == "Z" else zone)).astimezone(timezone.utc)
        nanos = int(frac.ljust(9, "0")) if frac else 0
        exact = whole + timedelta(microseconds=nanos // 1000)
    except (ValueError, OverflowError):
        return None
    return exact, whole.strftime("%Y-%m-%dT%H:%M:%S") + ".%09dZ" % nanos


def _utc(text):
    got = _ts(text)
    return got[0] if got else None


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


MIN_EXPONENT, MAX_EXPONENT = -30, 18     # step 3i3 Low: bounded exponents, bounded canonical text
MAX_MAGNITUDE = Decimal(10) ** 18        # nano-USD amounts and USD values alike stay below this


def _number(v):
    """A bounded JSON number (int or Decimal, never bool) as an exact Decimal, or None: at most
    MAX_DIGITS significant digits, exponent in [MIN_EXPONENT, MAX_EXPONENT], |value| <= 10^18 -
    every check exact (copy_abs and comparisons never round)."""
    if type(v) is bool or not isinstance(v, (int, Decimal)):
        return None
    if type(v) is int:
        if abs(v) > 10 ** 18:
            return None
        v = Decimal(v)
    if not v.is_finite():
        return None
    sign, digits, exp = v.as_tuple()
    if len(digits) > MAX_DIGITS or not MIN_EXPONENT <= exp <= MAX_EXPONENT:
        return None
    if v.copy_abs() > MAX_MAGNITUDE:
        return None
    return v


USD_TEXT = re.compile(r"(0|[1-9][0-9]{0,8})\.[0-9]{9}")


def _usd(v):
    """An estimate amount. Fal's live answer (P13f, 12-26 18:26Z) writes these as text with exactly nine
    decimals ("0.500000000"); a JSON number stays valid. Any other text is None, never a guess."""
    if type(v) is str:
        return _number(Decimal(v)) if USD_TEXT.fullmatch(v) else None
    return _number(v)


def _nano(usd, rounding):
    """USD -> integer nano-USD, exact: scaleb is exact under a context wide enough for any bounded
    input (<= 30 digits, exponent >= -30), then ONE rounding to an integer."""
    with localcontext() as ctx:
        ctx.prec = MAX_DIGITS + 60
        ctx.Emin, ctx.Emax = -999, 999
        return int(usd.scaleb(9).to_integral_value(rounding=rounding))


def _canon(d):
    """Exact canonical text of a bounded Decimal: at most ~50 characters, no context rounding."""
    with localcontext() as ctx:
        ctx.prec = MAX_DIGITS + 60
        n = d.normalize()
    return format(n, "f") if n else "0"


class FalReader:
    """GET/POST under one absolute monotonic deadline. ``send(method, url, headers, body, timeout)``
    returns (status, bytes) and never follows redirects; ``read_keys()`` returns (billing-read,
    requests-read). Keys live only for one tick and only in the Authorization header."""

    def __init__(self, send, read_keys, *, clock=time.monotonic, budget_seconds=BUDGET_SECONDS, sleep=time.sleep):
        self.send, self.read_keys, self.clock, self.budget = send, read_keys, clock, budget_seconds
        self.sleep = sleep
        self.deadline, self._keys = None, None
        # 12-22 (live: Fal answers 429 "Rate limit exceeded" after about 10 calls a minute): within one tick
        # an identical GET (same URL, same key) is answered from this tick's memo instead of a second call.
        self._memo, self.calls = {}, 0
        import inspect
        try:
            self._send_takes_deadline = "deadline" in inspect.signature(send).parameters
        except (TypeError, ValueError):
            self._send_takes_deadline = False

    def begin(self, deadline=None):
        own = self.clock() + self.budget
        self.deadline = own if deadline is None else min(own, deadline)
        if self.clock() >= self.deadline:
            raise NoAnswer("tick budget exhausted")
        try:
            import inspect
            takes = "before_io" in inspect.signature(self.read_keys).parameters
            keys = self.read_keys(before_io=self._vault_check) if takes else self.read_keys()
        except Exception:
            raise NoAnswer("key unavailable") from None
        if self.clock() >= self.deadline:                 # a slow vault read does not extend the tick
            raise NoAnswer("tick budget exhausted")
        if type(keys) is not tuple or len(keys) != 2 or not all(valid_fal_key(k) for k in keys):
            raise NoAnswer("key unavailable")
        self._keys = {"billing": keys[0], "requests": keys[1]}
        self._memo, self.calls, self.diagnostics_429 = {}, 0, 0

    def end(self):
        self._keys = None
        self._memo = {}

    def _request(self, method, url, body=None, key="billing"):
        memo_key = (url, key) if method == "GET" else None
        if memo_key is not None and memo_key in self._memo:
            ok, value = self._memo[memo_key]
            if not ok:
                raise value                                          # a failed read is not re-spent this tick
            return copy.deepcopy(value)                              # an independent copy, same answer
        try:
            try:
                doc = self._request_once(method, url, body, key)
            except ReadFailed as exc:
                # 12-22 probe: Fal's limit is per account (both keys), a burst of about 10, and one call
                # every 10 s was never refused. A 429 is retried ONCE after RATE_LIMIT_WAIT if the tick has
                # time; every read is read-only, so a retry cannot change anything at Fal.
                if str(exc) != "http 429" or self.deadline - self.clock() <= RATE_LIMIT_WAIT + 2:
                    raise
                self.diagnostics_429 = getattr(self, "diagnostics_429", 0) + 1
                self.sleep(RATE_LIMIT_WAIT)
                doc = self._request_once(method, url, body, key)
        except ReadFailed as exc:
            if memo_key is not None:
                self._memo[memo_key] = (False, type(exc)(str(exc)))
            raise
        if memo_key is not None:
            self._memo[memo_key] = (True, copy.deepcopy(doc))
        return doc

    def _request_once(self, method, url, body=None, key="billing"):
        left = self.deadline - self.clock()
        if left <= 1:
            raise NoAnswer("tick budget exhausted")
        self.calls += 1
        headers = {"Authorization": "Key " + self._keys[key], "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            if self._send_takes_deadline:            # step 3i4: the absolute cutoff reaches the worker
                status, raw = self.send(method, url, headers, body, min(REQUEST_TIMEOUT_SECONDS, left),
                                        deadline=self.deadline, clock=self.clock)
            else:
                status, raw = self.send(method, url, headers, body, min(REQUEST_TIMEOUT_SECONDS, left))
        except Exception as exc:                 # only what was never connected is known to have brought nothing
            raise (NoAnswer if getattr(exc, "never_connected", False) else ReadFailed)("transport") from None
        refused = type(status) is int and 400 <= status <= 599       # Fal's own word that there is no list in it
        if self.clock() > self.deadline:
            raise (NoAnswer if refused else ReadFailed)("finished after the tick deadline")
        if status != 200:
            raise (NoAnswer if refused else ReadFailed)("http %d" % (status if type(status) is int else 0))
        if type(raw) is not bytes or len(raw) > MAX_PAGE_BYTES:
            raise ReadFailed("page shape")
        try:
            doc = _strict_json(raw)
        except (ValueError, RecursionError):
            raise ReadFailed("page unreadable") from None
        if type(doc) is not dict:
            raise ReadFailed("page shape")
        if self.clock() > self.deadline:                      # step 3i3: parsing counts too
            raise ReadFailed("finished after the tick deadline")
        return doc

    def past_deadline(self):
        return self.deadline is None or self.clock() > self.deadline

    def _vault_check(self):
        if self.clock() >= self.deadline:
            raise NoAnswer("tick budget exhausted")

    def get(self, path, params, key="billing"):
        return self._request("GET", API + path + ("?" + urlencode(params) if params else ""), key=key)

    def post(self, path, params, body):
        return self._request("POST", API + path + ("?" + urlencode(params) if params else ""),
                             json.dumps(body, sort_keys=True, separators=(",", ":")).encode())

    def pages(self, path, params, items_key, key="billing", limit=MAX_PAGES):
        """Every page until has_more=false, by the exact cursor chain. Returns the items. More than ``limit`` pages: TooMuch. Once
        one page came, a later one that does not come is a part of an answer, never no answer."""
        base = API + path + "?" + urlencode(params)
        items, cursor, seen = [], None, set()
        for _ in range(limit):
            url = base if cursor is None else base + "&" + urlencode([("cursor", cursor)])
            try:
                page = self._request("GET", url, key=key)
            except NoAnswer as exc:
                raise (ReadFailed if cursor is not None else NoAnswer)(str(exc)) from None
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
        raise TooMuch("too many pages")


def _event(e, start, end):
    """A validated billing event's identity, or ReadFailed. Its amount is checked separately."""
    if type(e) is not dict:
        raise ReadFailed("event shape")
    rid, endpoint, got = e.get("request_id"), e.get("endpoint_id"), _ts(e.get("timestamp"))
    if type(rid) is not str or not REQUEST_ID.fullmatch(rid) or type(endpoint) is not str or not endpoint \
            or len(endpoint) > 200 or got is None:
        raise ReadFailed("event identity")
    ts, canonical = got
    if not start <= ts < end:
        raise ReadFailed("event outside the requested window")
    for f in ("quantity", "unit_price", "percent_discount"):
        if e.get(f) is not None and _number(e.get(f)) is None:
            raise ReadFailed("event fields")
    if e.get("unit") is not None and type(e.get("unit")) is not str:
        raise ReadFailed("event fields")
    return rid, endpoint, canonical                       # one UTC spelling for identity and output


# WorkSpace 12-26 (P13 H1): models whose price depends on the resolution. Fal's price list answers with ONE
# rate per endpoint and does not say which resolution it is for, so that rate alone never prices a shape.
# Published list prices per second (fal.ai model page, 2026-12-26). Every price recorded for a listed shape is
# at least its own list price, whatever the list or the estimate says (launch discount included): the hold is
# then never below the undiscounted cost, and a lower bill releases the rest.
_HAPPYWAN_LIST = {"480p": Decimal("0.05"), "720p": Decimal("0.10"), "1080p": Decimal("0.20")}
REFERENCE_ENDPOINT = "alibaba/happy-wan/reference-to-video"       # 5.4: the same price a second; images are free
TIERED_LIST = {"alibaba/happy-wan/text-to-video": _HAPPYWAN_LIST, REFERENCE_ENDPOINT: _HAPPYWAN_LIST}
TIERED_DISCOUNTS = (Decimal(1), Decimal("0.5"))           # the list itself, or the published 50% launch offer


def _tier_price(spec):
    """None for a single-price model; else (this shape's own list price, every rate Fal may answer with)."""
    tiers = TIERED_LIST.get(spec["endpoint"])
    if tiers is None:
        return None
    own = tiers.get(spec["billing"].get("resolution"))
    if own is None or spec["unit"] != "second":
        raise ReadFailed("no list price for this resolution")
    return own, frozenset(t * d for t in tiers.values() for d in TIERED_DISCOUNTS)


def _wanted(want):
    """The name of one piece of history that the writer asks for (R246)."""
    return want["feed"], want["kind"], want["from"], want["to"]


BILLING_FEED = {"billed": "bill", "tagged-billed": "tag"}          # Fal's two billing lists, by the name that the record gives them


class FalEvidenceSource:
    """``shapes``: the writer's LEDGER_SHAPES ({shape: {endpoint, units, unit, billing, ...}})."""

    def __init__(self, reader, *, account, environment, shapes, clock=lambda: datetime.now(timezone.utc),
                 say_exact=False):
        self.say_exact = say_exact   # 5.5 (R248): say which prices are Fal's own exact estimate
        self.reader, self.account, self.env, self.clock = reader, account, environment, clock
        self.shapes = shapes
        self.diagnostics = {}
        self.context = None          # protocol v3: the writer's ``freeze`` read, set by the runner per tick
        self.coverage = None         # 5.5 (R246): the writer's ``coverage`` read, set by the runner per tick; None: off
        self.coverage_only = False   # the writer decides by it: the list of every ID since the baseline is not read any more
        self.coverage_reads = []     # what this tick read for it: [(feed, kind, start, end, facts)]
        self.coverage_tried = []     # every list and time this tick began to read for it, whatever became of it: [(feed, start, end)]
        self._coverage_wanted = {}   # what the runner noted before the first call and this tick has not begun to read by name: {name: (feed, start, end)}
        self._coverage_ended = False     # the tick came to its own end, and said what became of each of them
        self._coverage_asked = False     # the first of Fal's three lists was asked for
        self._coverage_closed = False    # the runner has asked what is open; from then on this tick begins no list any more
        self._coverage_came = []         # Fal's lists of this tick, whoever asked for them, of which something came or may have come: [[feed, start, end, how]]
        self.tag_floor = None        # 5.3: the writer's ``tag_floor`` read, set by the runner per tick

    # ------------------------------------------------------------------ one tick
    def rows(self, epoch, next_generation, deadline=None):
        now = self.clock()
        self.diagnostics, self.coverage_reads, self.coverage_tried, self._coverage_ended, self._coverage_came = {}, [], [], False, []
        self._plan_tick(now, next_generation)
        try:
            self.reader.begin(deadline)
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
            out = [self._obs(epoch, next_generation, now, ok=currency == "USD" and balance_nano is not None,
                             fp=fp, balance_nano=balance_nano, currency=currency, prices=prices)]
            window = self._tag_window(now, next_generation)
            self._coverage_begins("bill", now)                       # the shared lists hold the times that the writer wants, so they are attempts too
            out += self._bills(min([now - window] + self._coverage_from("bill", now)), now)
            self._coverage_begins("tag", now)
            out += self._tags(now - window, now)
            self._coverage_begins("req", now)
            out.append(self._quiet(now))
            if self.context is not None:
                out += self._v3_rows(epoch, next_generation, now)
                out += self._coverage(now, next_generation)
                # the tick's last row: commits only if every earlier batch of this tick committed
                out.append({"kind": "tick", "key": f"d-{int(epoch)}-g{int(next_generation)}", "epoch": int(epoch),
                            "gen": int(next_generation),
                            "tagsRead": "tagged-billed" not in self.diagnostics.get("unread", []),
                            "tagWindowStart": _iso(now - window), "tagWindowEnd": _iso(now),
                            "accountFp": self.account, "env": self.env})
            self._coverage_end()
            self.diagnostics["falCalls"] = getattr(self.reader, "calls", None)
            self.diagnostics["fal429Retries"] = getattr(self.reader, "diagnostics_429", 0)
            if self.reader.past_deadline():                  # step 3i3: final acceptance check
                self.diagnostics["late"] = True
                # nothing of this run counts, and what it wanted to read is open: the writer is told each list and time
                self.coverage_reads = [(feed, kind, start, end, []) for feed, kind, start, end in self.coverage_open(cut_off=True) if start < end]
                return [self._obs(epoch, next_generation, now, ok=False, fp=self.account)]
            return out
        finally:
            self.reader.end()

    # ------------------------------------------------------------------ 12-22: one read per feed per tick
    def _tag_window(self, now, generation):
        """The look-back for bills and tags. 5.3: never shorter than the plan that still holds the fence, so
        any tick (not only the hourly sweep) can prove it drained; never longer than the sweep."""
        # R246: the rounds through the history read all of it again already, in pieces that Fal's limit allows
        window = SWEEP_WINDOW if generation % SWEEP_EVERY_GENERATIONS == 1 and not (self.coverage and self.coverage_only) else PLAN_WINDOW
        floor = _utc(self.tag_floor) if self.tag_floor else None
        return min(max(window, now - floor), SWEEP_WINDOW) if floor is not None else window

    def _plan_tick(self, now, generation):
        """Fal rate-limits its Platform API (live 12-22: 429 after about 10 calls a minute). Every window this
        tick needs from a feed is served by ONE read of that feed from the earliest start any of them needs:
        billing events are then cut to each window by their own timestamp (exactly what Fal's start/end
        does); request lists are shared only where a wider list can only add IDs (exposure, observation,
        reqterm, quiet - each still applies its own rules), never for post-baseline reconciliation."""
        self._tick_now, self._feeds = now, {}
        ctx = self.context or {}
        window = self._tag_window(now, generation)
        bill = [now - window, now - QUIET_WINDOW]
        req = [now - RECENT_WINDOW, now - UNFINISHED_LOOKBACK]
        for k, field in (("freezeId", "teamCreatedAt"), ("freezeId", "freezeAt"), ("baselineAt", "baselineAt")):
            if field == "baselineAt" and self.coverage and (self.coverage_only or self._history_run(generation)):
                continue                     # R246: nothing reads back to the baseline any more, however old it gets
            if ctx.get(k) and _utc(ctx.get(field)) is not None:
                bill.append(_utc(ctx[field]))
                if field != "baselineAt":
                    req.append(_utc(ctx[field]))
        bill += self._coverage_from("bill", now) + self._coverage_from("tag", now)
        req += self._coverage_from("req", now)
        floor = now - FEED_MAX_RANGE
        self._bill_start = max(min(bill), floor)
        self._req_start = max(min(req), floor)

    def _feed(self, name, fetch):
        """One read per feed per tick; a failure is remembered so it is not retried (and not re-spent)."""
        if name not in self._feeds:
            try:
                self._feeds[name] = (True, fetch())
            except ReadFailed as exc:
                self._feeds[name] = (False, exc)
        ok, value = self._feeds[name]
        if not ok:
            raise value
        return value

    def _coverage_from(self, feed, now):
        """[where the writer wants this list read from, up to now], or [] while coverage is off or the list is still behind."""
        want = ((self.coverage or {}).get("feeds") or {}).get(feed)
        return [max(_utc(want["from"]), now - FEED_MAX_RANGE)] if want and want["to"] is None else []

    def _coverage(self, now, generation):
        """R246: the three lists as facts. First up to now, from this run's own reads. Then, each on its own and only with the
        calls this run has left at Fal: the place of a contradiction, history not read yet, and now and then an old piece
        again. A list that cannot be read whole is left out, so its coverage does not move; a piece that holds too much is
        reported, and the next one is smaller. Returns the evidence rows that belong to those pieces; the writer wants each
        bill and each tag in the ledger first."""
        if not self.coverage:
            return []
        rows = []
        for feed in COVERAGE_PART:
            for start in self._coverage_from(feed, now):
                facts = self._read_facts(feed, "recent", start, now, LIVE_PAGES, name=(feed, "recent"))
                if feed == "req" and facts is not None:              # the ends the ledger still waits for, however old
                    rows += self._ends(start, now, set(self.coverage.get("terms") or ()))
        if not self.coverage_only and not self._history_run(generation):
            return rows                                              # "both": this run's calls go to the old list
        again = self._again(generation)
        alone = True
        for want in self.coverage.get("next") or []:
            left = CALLS_A_RUN - getattr(self.reader, "calls", 0)
            if self.reader.past_deadline():
                break                                                # this run is late: nothing more is asked for
            if want["kind"] == "sweep" and not again or left < 1 and not alone:
                continue
            alone = False                                            # one piece in any case, or a busy minute would stop the history for good
            feed, start, end = want["feed"], max(_utc(want["from"]), now - HISTORY_MAX_RANGE), _utc(want["to"])
            if self._read_facts(feed, want["kind"], start, end, 2 if feed == "req" and left >= 2 else 1, name=_wanted(want)) is not None and feed != "req":
                rows += self._bills(start, end) if feed == "bill" else self._tags(start, end)      # the same answer, read once
        return rows

    def coverage_open(self, cut_off=False):
        """What nobody will take from this tick: [(feed, kind, start, end)]. Only what is proven to have brought nothing is noted as
        ``failed``. What Fal did answer, usable or not, and what was still going on and nobody knows, is ``unusable``.
        Until the tick came to its own end, every time that the runner noted before the first call is in here, also one that no read has named yet: a
        list that several questions share may have brought a part of it. Only before the first list was asked for it is known that nothing came.
        ``cut_off``: nothing of this tick counts, although it may have come to its end, also just now. Then every time of the first note stays,
        unless its own outcome is known."""
        if cut_off:
            self._coverage_ended = False
        self._coverage_closed = True                                 # first: a tick that still goes on either is seen here, or sees this
        if not self._coverage_asked and not self.coverage_tried:
            return []
        left = [] if self._coverage_ended and not cut_off else [(feed, "unusable", start, end) for feed, start, end in list(self._coverage_wanted.values())]      # first: its names move to ``coverage_tried``
        known = {(feed, start, end): kind for feed, kind, start, end, _ in list(self.coverage_reads)
                 if kind == "dense" or kind == "failed" and not self._coverage_held(feed, start, end)}
        return left + [(x[0], known.get(x, "unusable"), x[1], x[2]) for x in list(self.coverage_tried)]

    def _coverage_begins(self, feed, now):
        self._coverage_asked = True
        if self.coverage and self._coverage_closed:
            raise ReadFailed("this tick is over")
        for start in self._coverage_from(feed, now):
            self._coverage_try(feed, start, now, (feed, "recent"))

    def _coverage_try(self, feed, start, end, name):
        if (feed, start, end) not in self.coverage_tried:
            self.coverage_tried.append((feed, start, end))
        self._coverage_wanted.pop(name, None)                        # only now: at no moment is it in neither of them

    def _coverage_end(self):
        """The tick's own end. Told to the writer as not usable: a time that this tick began and nobody judged, and one that no read has named
        although a list that holds it came only in part, or says something about it that cannot be used. Any other time that no read has named is
        not reported; the writer still wants it. That is so too when a list was too long: then only its first pages came."""
        if not self.coverage:
            return
        for name, (feed, start, end) in list(self._coverage_wanted.items()):
            if start < end and (self._coverage_held(feed, start, end, ("asked", "part")) or not self._coverage_shared_good(feed, start, end)):
                self._coverage_try(feed, start, end, name)
        # a list that came later in this tick can hold some of a time of which an earlier read brought nothing
        self.coverage_reads = [(x[0], "unusable", *x[2:]) if x[1] == "failed" and self._coverage_held(x[0], x[2], x[3]) else x for x in self.coverage_reads]
        said = {(feed, start, end) for feed, _, start, end, _ in self.coverage_reads}
        self.coverage_reads += [(feed, "unusable", start, end, []) for feed, start, end in self.coverage_tried if (feed, start, end) not in said]
        self._coverage_ended = True

    def _coverage_held(self, feed, start, end, how=("asked", "part", "long", "whole")):
        """Whether a list of this tick holds some of this time, and something of it came or may have come. Then this time can never be
        called ``failed``, whatever became of that list, in whatever order the reads came, and however the run ended."""
        return any(f == feed and a < end and start < b and h in how for f, a, b, h in list(self._coverage_came))

    def _coverage_shared_good(self, feed, start, end):
        """What a shared list that came whole says about this time can be used, or there is no such list. Nothing is asked for here."""
        ok, items = self._feeds.get({"bill": "events:billed", "tag": "events:tagged-billed", "req": "requests"}[feed], (False, None))
        if not ok:
            return True
        if feed == "req":
            if end <= self._req_start:                               # this list does not hold that time
                return True
            sent = [(_ts(r.get("sent_at")) if type(r) is dict else None, r) for r in items]
            items = [r for at, r in sent if at is None or start <= at[0] < end]      # its own rows, and those that do not say when
        try:
            self._as_facts(feed, self._request_rows(items) if feed == "req" else [(e, ident) for e, ident, ts in items if start <= ts < end], start, end)
            return True
        except (ReadFailed, KeyError, TypeError, ValueError):
            return False

    @contextlib.contextmanager
    def _coverage_list(self, feed, start, end):
        """Around every call for one of the three lists. The entry is made before the call, and goes only if it is proven that nothing came.
        Assumed, because Fal does not say it: its list of requests is cut by the time at which a request was sent, as the facts are here. If it
        were cut by another time, a list could bring a request that was sent before the list begins."""
        entry = [feed, start, end, "asked"]
        self._coverage_came.append(entry)
        if self.coverage and self._coverage_closed:                  # the runner has given this tick up: it asks for no list any more
            raise ReadFailed("this tick is over")
        try:
            yield
            entry[3] = "whole"
        except NoAnswer:
            self._coverage_came = [x for x in self._coverage_came if x is not entry]
            raise
        except TooMuch:
            entry[3] = "long"
            raise
        except ReadFailed:
            entry[3] = "part"
            raise

    def coverage_plan(self, generation):
        """Every list and time that a run of this generation may read for the writer, from the writer's answer alone. The runner
        notes it before the first call: whatever then happens to the run, the next one can say what was not read. What became of it is
        not known then, so it is noted as ``unusable``: a run that dies can never turn an answer into no answer."""
        self.coverage_reads, self.coverage_tried, self._coverage_wanted, self._coverage_ended = [], [], {}, False
        self._coverage_asked, self._coverage_closed, self._coverage_came = False, False, []
        if not self.coverage:
            return []
        now = self.clock()
        for feed in COVERAGE_PART:
            for start in self._coverage_from(feed, now):
                self._coverage_wanted[(feed, "recent")] = (feed, start, now)
        if self.coverage_only or self._history_run(generation):
            for w in self.coverage.get("next") or []:
                if w["kind"] != "sweep" or self._again(generation):
                    self._coverage_wanted[_wanted(w)] = (w["feed"], _utc(w["from"]), _utc(w["to"]))
        return [(feed, "unusable", start, end) for feed, start, end in self._coverage_wanted.values()]

    def _again(self, generation):
        """Whether this run also reads old pieces again: every few runs, or every run once that is overdue."""
        return generation % COVERAGE_SWEEP_EVERY == 2 or self.coverage.get("problem") == "not_read_again"

    def _history_waits(self):
        return any(w["kind"] != "sweep" for w in self.coverage.get("next") or []) or self.coverage.get("problem") == "not_read_again"

    def _history_run(self, generation):
        """While the old list of every ID is still read too ("both"), a run has no calls for both of them. Once there are more IDs
        than a run can list, the old list is not read any more: it could not be read whole at Fal's speed."""
        return generation % COVERAGE_SWEEP_EVERY == 2 or self._history_waits() and generation % HISTORY_EVERY == 0 or self.coverage.get("oldList") is not True

    def _read_facts(self, feed, kind, start, end, limit, name=None):
        """One read for the writer, or None. ``dense``: more than one run can carry. ``failed``: proven that nothing came."""
        self._coverage_try(feed, start, end, name)
        try:
            try:
                facts = self._facts(feed, start, end, limit=limit, alone=kind != "recent" or end != self._tick_now)
            except TooMuch:
                if kind != "recent" or end != self._tick_now:
                    raise
                facts = self._facts(feed, start, end, limit=limit, alone=True)      # the shared list reaches back further than this needs
            if (kind != "recent" or end != self._tick_now) and len(facts) > COVERAGE_WINDOW:
                raise TooMuch("facts")
            self.coverage_reads.append((feed, kind, start, end, facts))
            return facts
        except TooMuch:
            if kind != "recent" or end != self._tick_now:
                self.coverage_reads.append((feed, "dense", start, end, []))
            else:
                self.coverage_reads.append((feed, "unusable", start, end, []))
            self.diagnostics.setdefault("uncovered", []).append(f"{feed}:dense")
        except (ReadFailed, KeyError, TypeError, ValueError) as exc:          # the writer keeps it: this list and this time are open
            if not isinstance(exc, NoAnswer):
                self._coverage_came.append([feed, start, end, "part"])      # it may have come whole, but it cannot be used
            self.coverage_reads.append((feed, "failed" if isinstance(exc, NoAnswer) and not self._coverage_held(feed, start, end) else "unusable", start, end, []))
            self.diagnostics.setdefault("uncovered", []).append(f"{feed}:{kind}")
        return None

    def _ends(self, start, now, wanted):
        """``reqterm`` rows of these requests, from the list just read."""
        try:
            items = self._request_items(start, now) if wanted else ()
        except ReadFailed:
            return []                                                # the shared list was too long; the next run asks again
        return [dict(kind="reqterm", key="t-" + r["request_id"], request_id=r["request_id"], endpoint_id=r["endpoint_id"], ended_at=r["ended_at"],
                     status_code=r["status_code"], readComplete=True, accountFp=self.account, env=self.env)
                for r in items if r["request_id"] in wanted
                and r.get("ended_at") is not None and type(r.get("status_code")) is int and _utc(r["ended_at"]) < now - RECENT_WINDOW]

    def coverage_scope(self):
        return coverage_scope({s["endpoint"] for s in self.shapes.values()})

    def _facts(self, feed, start, end, *, limit, alone):
        """One of Fal's lists as sorted facts inside [start, end), in the writer's form (``record_coverage``)."""
        return self._as_facts(feed, self._request_items(start, end, exact=alone, limit=limit) if feed == "req" else
                              self._events("billed" if feed == "bill" else "tagged-billed", start, end, limit=limit), start, end)

    def _as_facts(self, feed, items, start, end):
        facts = {}
        if feed == "req":
            for r in items:
                sent, ended, status = _ts(r.get("sent_at")), r.get("ended_at"), r.get("status_code")
                if sent is None or (ended is not None and _ts(ended) is None):
                    raise ReadFailed("request times")
                if start <= sent[0] < end:
                    fact = [sent[1], r["request_id"], r["request_id"], r["endpoint_id"], _ts(ended)[1] if ended is not None else "",
                            str(status) if type(status) is int and ended is not None else ""]
                    if facts.setdefault(r["request_id"], fact) != fact:
                        raise ReadFailed("request listed twice")
            return sorted(facts.values())
        for e, (rid, endpoint, ts) in items:
            if not UUID.fullmatch(rid):
                raise ReadFailed("billed identity")
            if feed == "bill":
                key, value = self._bill_key(e, rid, endpoint, ts), str(self._amount(e.get("cost_estimate_nano_usd")))[:200]
            else:
                tags = e.get("tags")                     # a bill in this list without our tag is a fact too
                if tags is not None and (type(tags) is not dict or not all(type(x) is str for kv in tags.items() for x in kv)):
                    raise ReadFailed("tags shape")
                value = (tags or {}).get(TAG_KEY) or ""
                key = "tag-" + hashlib.sha256(json.dumps([rid, endpoint, ts, value]).encode()).hexdigest()[:40]
            facts[key] = [ts, key, rid, endpoint, value, ""]
        return sorted(facts.values())

    def _shared(self, start, end, first):
        return getattr(self, "_tick_now", None) is not None and end == self._tick_now and first is not None \
            and first <= start

    # ------------------------------------------------------------------ balance and prices
    def _balance(self, doc):
        username, credits = doc.get("username"), doc.get("credits")
        if type(username) is not str or not username or type(credits) is not dict:
            raise ReadFailed("billing shape")
        amount, currency = _number(credits.get("current_balance")), credits.get("currency")
        if type(currency) is not str:
            raise ReadFailed("billing shape")
        if amount is None or amount < 0 or amount > MAX_USD:
            return account_fingerprint(username), None, currency
        return account_fingerprint(username), _nano(amount, ROUND_FLOOR), currency      # DOWN

    def _prices(self):
        """{shape: price} for EVERY approved shape: a valid price, or INVALID_PRICE so that the
        ledger removes any earlier price for that shape (step 3i2 Medium).
        12-22 (Fal rate limit): one price read per endpoint (requests key: Fal requires
        models:requests:read for models/pricing) and ONE estimate call for all of that endpoint's shapes.
        While a baseline freeze is open nothing can be sent, so prices are not read (all INVALID_PRICE)."""
        out = {}
        ctx = self.context or {}
        if ctx.get("freezeId") and not ctx.get("baselineAt"):
            self.diagnostics["pricing"] = "not read during the baseline freeze"
            return {shape: dict(INVALID_PRICE) for shape in sorted(self.shapes)}
        if self.coverage and self.coverage_only and self.coverage.get("problem") and self._history_waits():
            self.diagnostics["pricing"] = "not read while the history is incomplete"      # R246: nothing can be approved or sent; its calls go to the history
            return {shape: dict(INVALID_PRICE) for shape in sorted(self.shapes)}
        try:                                         # P11h H2: the requests key must be this account's key
            bound = self._requests_key_bound()
        except (ReadFailed, KeyError, TypeError, ValueError):
            bound = False
        if not bound:
            self.diagnostics.setdefault("unpriced", []).extend(sorted(self.shapes))
            return {shape: dict(INVALID_PRICE) for shape in sorted(self.shapes)}
        groups = {}
        for shape, spec in sorted(self.shapes.items()):
            groups.setdefault(spec.get("endpoint") if isinstance(spec, dict) else None, []).append((shape, spec))
        for endpoint, members in sorted(groups.items(), key=lambda kv: str(kv[0])):
            priced, listed = {}, []                  # reported only once the whole endpoint is priced
            try:
                unit, price = self._unit_price(endpoint)
                if any(_unit(unit) != spec["unit"] for _, spec in members):          # WorkSpace P13 H3: on every path
                    raise ReadFailed("price unit does not match the shape")
                totals = self._estimates(endpoint, [spec for _, spec in members])
                for (shape, spec), total in zip(members, totals):
                    exact = total is not None
                    tier, rate = _tier_price(spec), price
                    if total is None:
                        # 12-22 (Scott, P11p): Fal answers "The endpoint does not support request estimates
                        # yet" (error type not_supported) for wan/v2.6. Only then: Fal's own list price x the
                        # shape's billed units, rounded UP. The unit is the spec's billing unit (checked above).
                        if type(spec.get("units")) is not int or spec["units"] <= 0:
                            raise ReadFailed("list-price units")
                        if tier is not None and price not in tier[1]:
                            raise ReadFailed("the list rate is not one of the model's published prices")
                        total = price * spec["units"]
                        if total < 0 or total > MAX_USD:
                            raise ReadFailed("list-price total out of range")
                        listed.append(shape)
                    if tier is not None:             # never below this resolution's own undiscounted list price
                        rate, total = max(price, tier[0]), max(total, tier[0] * spec["units"], price * spec["units"])
                    row = {"unit": _unit(unit), "unitPrice": _canon(rate), "specDigest": spec_digest(spec),
                           "estimateNano": _nano(total, ROUND_CEILING)}                       # UP
                    if exact and self.say_exact:
                        row["exact"] = True          # every amount stays as it is, with its floor
                    if row["specDigest"] is None or valid_price(row, spec) is None:           # the ledger's own rule
                        raise ReadFailed("the ledger would not accept this price")
                    priced[shape] = row
                out.update(priced)
                if listed:
                    self.diagnostics.setdefault("listPriced", []).extend(listed)
                self.diagnostics.setdefault("prices", {}).update(
                    {k: [v["unit"], v["unitPrice"], v["estimateNano"], v["specDigest"]] for k, v in priced.items()})
            except (ReadFailed, KeyError, TypeError, ValueError, ArithmeticError, AttributeError):
                for shape, _ in members:
                    out[shape] = dict(INVALID_PRICE)
                    self.diagnostics.setdefault("unpriced", []).append(shape)
        return out

    def _unit_price(self, endpoint):
        if type(endpoint) is not str or not endpoint:
            raise ReadFailed("pricing endpoint")
        doc = self.reader.get("models/pricing", [("endpoint_id", endpoint)], key="requests")
        if set(doc) != {"prices", "next_cursor", "has_more"} or doc["has_more"] is not False \
                or doc["next_cursor"] is not None or type(doc["prices"]) is not list:
            raise ReadFailed("pricing envelope")
        rows = [p for p in doc["prices"] if type(p) is dict and p.get("endpoint_id") == endpoint]
        if len(rows) != 1 or rows[0].get("currency") != "USD" or type(rows[0].get("unit")) is not str:
            raise ReadFailed("pricing row")
        price = _number(rows[0].get("unit_price"))
        if price is None or price < 0:
            raise ReadFailed("pricing row")
        return rows[0]["unit"], price

    def _estimates(self, endpoint, specs):
        """One estimate call for every shape of the endpoint, answers bound by their REQUIRED index
        (P11h H1: every index 0..n-1 exactly once). Per shape: the exact account-priced total, or None
        when Fal says THIS item is not_supported (the caller then uses the list price). Any other
        answer (an error, a partial or approximate price, a non-USD or non-account call) prices nothing.
        When every item is complete, the call total must be their exact sum. Amounts before discounts
        (cost_subtotal) come with every item and the envelope or with none; then the envelope's must be
        their exact sum too (WorkSpace P13 H1), and they are what is returned. A not_supported answer names no
        amount at all: cost_subtotal is absent everywhere, or an explicit null everywhere (release H1)."""
        # 5.4: this endpoint needs an image. An estimate makes nothing, so it names a public example, never a real one.
        extra = {"reference_image_urls": ["https://example.com/reference.png"]} if endpoint == REFERENCE_ENDPOINT else {}
        sent = [{"endpoint_id": endpoint, "input": {**spec["billing"], "prompt": ESTIMATE_PROMPT, **extra}} for spec in specs]
        est = self.reader.post("models/pricing/estimate", [("expand", "account_pricing")], {"items": sent})
        items = est.get("items")
        if (est.get("currency") != "USD" or est.get("pricing") != "account" or type(items) is not list
                or len(items) != len(sent) or est.get("status") not in ("complete", "partial", "unavailable")):
            raise ReadFailed("estimate envelope")
        by_index, full = {}, {}
        with_sub = "cost_subtotal" in est
        for item in items:
            idx = item.get("index") if type(item) is dict else None
            if (type(item) is not dict or type(idx) is not int or type(idx) is bool or not 0 <= idx < len(sent)
                    or idx in by_index or item.get("endpoint_id") != endpoint):
                raise ReadFailed("estimate item")
            err = item.get("error")
            if item.get("status") == "complete" and err is None:
                t = _usd(item.get("cost_total"))
                if t is None or t < 0 or t > MAX_USD:
                    raise ReadFailed("estimate item")
                by_index[idx], full[idx] = t, t
                if ("cost_subtotal" in item) != with_sub:
                    raise ReadFailed("estimate subtotals are partly missing")
                if with_sub:                                 # before discounts: what the price becomes when an offer ends
                    full[idx] = _usd(item["cost_subtotal"])
                    if full[idx] is None or not t <= full[idx] <= MAX_USD:
                        raise ReadFailed("estimate item")
            elif (item.get("status") == "unavailable" and type(err) is dict and err.get("type") == "not_supported"
                    and "cost_total" in item and item["cost_total"] is None              # explicit null (P11i H1)
                    and ("cost_subtotal" in item) == with_sub and item.get("cost_subtotal") is None):   # release H1
                by_index[idx], full[idx] = None, None
            else:
                raise ReadFailed("estimate item")
        totals = [by_index[i] for i in range(len(sent))]
        if all(t is not None for t in totals):
            total = _usd(est.get("cost_total"))
            if (est.get("status") != "complete" or est.get("confidence") != "exact" or total is None
                    or sum(totals) != total):
                raise ReadFailed("estimate total")
            if with_sub and _usd(est["cost_subtotal"]) != sum(full.values()):
                raise ReadFailed("estimate subtotal")
        elif all(t is None for t in totals):
            # P11i H1: the list-price fallback only for a consistent "no estimates for this endpoint" answer:
            # every item not_supported, envelope partial/unavailable, confidence unavailable, explicit null total.
            if (est.get("status") not in ("partial", "unavailable") or est.get("confidence") != "unavailable"
                    or "cost_total" not in est or est["cost_total"] is not None
                    or est.get("cost_subtotal") is not None):                # release H1: no amount anywhere, before or after discounts
                raise ReadFailed("estimate envelope")
        else:
            raise ReadFailed("mixed estimate answer")       # P11i H1: never mix Fal estimates with list prices
        return [full[i] for i in range(len(sent))]          # the undiscounted amounts: the hold never relies on an offer

    # ------------------------------------------------------------------ billing events
    def _events(self, source, start, end, limit=MAX_PAGES):
        first = getattr(self, "_bill_start", None)
        if self._shared(start, end, first):
            def fetch():
                params = [("source", source), ("start", _iso(first)), ("end", _iso(end)), ("limit", str(PAGE_LIMIT))]
                with self._coverage_list(BILLING_FEED[source], first, end):
                    events = self.reader.pages("models/billing-events", params, "billing_events")
                    return [(e, _event(e, first, end), _ts(e.get("timestamp"))[0]) for e in events]
            return [(e, ident) for e, ident, ts in self._feed("events:" + source, fetch) if start <= ts < end]
        params = [("source", source), ("start", _iso(start)), ("end", _iso(end)), ("limit", str(PAGE_LIMIT))]
        with self._coverage_list(BILLING_FEED[source], start, end):
            events = self.reader.pages("models/billing-events", params, "billing_events", limit=limit)
            return [(e, _event(e, start, end)) for e in events]      # all validated before any use

    def _bills(self, start, end):
        try:
            events = self._events("billed", start, end)
        except ReadFailed:
            self.diagnostics.setdefault("unread", []).append("billed")
            return []                                                # nothing from a failed window
        rows, seen = [], set()
        for e, (rid, endpoint, ts) in events:
            key = self._bill_key(e, rid, endpoint, ts)
            if key in seen:
                continue                                              # an exact copy
            seen.add(key)
            rows.append({"kind": "bill", "key": key, "request_id": rid, "accountFp": self.account, "env": self.env,
                         "endpoint_id": endpoint, "cost_estimate_nano_usd": self._amount(e.get("cost_estimate_nano_usd"))})
        return rows

    def _bill_key(self, e, rid, endpoint, ts):
        ident = json.dumps([rid, endpoint, ts] + [self._canon_field(e.get(f)) for f in
                           ("quantity", "unit", "unit_price", "percent_discount", "cost_estimate_nano_usd")],
                           separators=(",", ":"))
        return "bill-" + hashlib.sha256(ident.encode()).hexdigest()[:40]

    @staticmethod
    def _canon_field(v):
        d = _number(v)
        if d is not None:
            return _canon(d)
        return json.dumps(v, sort_keys=True, default=lambda x: "unrepresentable")

    @staticmethod
    def _amount(v):
        """An exact non-negative integer passes as an int; anything else as an UNTRUSTED string."""
        d = _number(v)
        if d is not None and d >= 0 and d == d.to_integral_value():
            return int(d)
        return "untrusted:" + (_canon(d) if d is not None else "unreadable")

    def _tags(self, start, end):
        try:
            events = self._events("tagged-billed", start, end)
        except ReadFailed:
            self.diagnostics.setdefault("unread", []).append("tagged-billed")
            return []
        found, conflicts = {}, set()
        for e, (rid, endpoint, ts) in events:
            tags = e.get("tags")
            if tags is None:
                continue
            if type(tags) is not dict or not all(type(k) is str and type(v) is str for k, v in tags.items()):
                self.diagnostics.setdefault("unread", []).append("tagged-billed")
                return []                                            # a malformed tags object fails the window
            token = tags.get(TAG_KEY)
            if not token:
                continue
            key = f"{token}:{rid}"
            row = {"kind": "tag", "key": key, "token": token, "request_id": rid, "accountFp": self.account,
                   "env": self.env, "endpoint_id": endpoint, "readComplete": True, "timestamp": ts}
            if key in found and found[key] != row:
                conflicts.add(key)                                   # never choose by arrival order
            found.setdefault(key, row)
        if conflicts:
            self.diagnostics["tag_conflicts"] = sorted(conflicts)
        # v3 build re-review H1: an ambiguous tag is never chosen AND never dropped. It is published
        # with readComplete=false, so the writer links the ID to the attempt (the fence holds until
        # that ID is proven) but never uses it as a tag-to-ID join.
        return [dict(r, readComplete=False) if k in conflicts else r for k, r in found.items()]

    # ------------------------------------------------------------------ quiet (D4)
    def _requests_key_bound(self):
        """Step 3i3 High: the requests key must read THIS account (its own username, D1 rule)."""
        try:
            doc = self.reader.get("account/billing", [], key="requests")
        except ReadFailed:
            return False
        username = doc.get("username")
        return type(username) is str and bool(username) and account_fingerprint(username) == self.account

    def _quiet(self, now):
        """Step 3i3 High (ChatGPT ruling): for a REAL account the collector never certifies quiet -
        its row is always complete=false. Fal's request list covers only named endpoints and gives
        no finality bound for pending or unbilled work, so an empty read is not proof. The one-time
        baseline needs the owner's verified freeze-and-drain step instead. The D4 reads still run
        as corroboration and are reported in diagnostics. Only a synthetic (rehearsal) account can
        be certified, and only from complete, bound reads."""
        start = now - QUIET_WINDOW
        found, complete = 0, False
        try:
            billed = {rid for _, (rid, _, _) in self._events("billed", start, now)}
            if not self._requests_key_bound():
                self.diagnostics["requests_key"] = "unverified"
                raise ReadFailed("requests key not bound to this account")
            started = self._requests(now - UNFINISHED_LOOKBACK, now, start)
            found = len(billed | started)
            complete = self.account.startswith(SYNTHETIC_PREFIX)
            self.diagnostics["quiet_corroboration"] = {"requests": found, "certified": complete}
        except (ReadFailed, KeyError, TypeError):
            self.diagnostics.setdefault("unread", []).append("quiet")
        return {"kind": "quiet", "key": f"q-{_iso(start)}-{_iso(now)}", "accountFp": self.account, "env": self.env,
                "complete": complete, "requestCount": found, "windowStart": _iso(start), "windowEnd": _iso(now)}

    def _request_list(self, start, now, exact=False, limit=MAX_PAGES):
        """The approved endpoints' request list. Shared per tick from the earliest start any check needs
        (a wider list only adds IDs; each caller keeps its own rules); ``exact`` reads exactly [start, now)."""
        endpoints = sorted({s["endpoint"] for s in self.shapes.values()})
        first = getattr(self, "_req_start", None)
        _req_want = start
        if not exact and self._shared(start, now, first):
            start, name = first, "requests"
        else:
            name = None

        def fetch():
            params = [("start", _iso(start)), ("end", _iso(now)), ("limit", str(REQUESTS_PAGE_LIMIT))] + \
                     [("endpoint_id", ep) for ep in endpoints]
            most = min(limit, LIVE_PAGES) if name and self.coverage else limit
            with self._coverage_list("req", start, now):
                return self.reader.pages("models/requests/by-endpoint", params, "items", key="requests", limit=most)
        if not name:
            return fetch()
        # Fal does not document which timestamp its start/end filter uses. From the wider shared list keep
        # every item that ANY such filter could have returned for [want, now): unfinished, or started, sent
        # or ended at or after ``want``. A superset of the narrow read: it can only add IDs (which blocks),
        # never drop one. An item without readable timestamps is kept so the caller's checks still reject it.
        kept = []
        for item in copy.deepcopy(self._feed(name, fetch)):
            if not isinstance(item, dict) or item.get("ended_at") is None:
                kept.append(item)
                continue
            stamps = [_ts(item.get(f)) for f in ("started_at", "sent_at", "ended_at")]
            if any(t is None for t in stamps) or any(t[0] >= _req_want for t in stamps):
                kept.append(item)
        return kept

    def _requests(self, lookback_start, now, window_start):
        """Request IDs that count against quiet: any request on an approved endpoint that is still
        unfinished (no ended_at), or that started, was sent or ended inside the quiet window."""
        endpoints = sorted({s["endpoint"] for s in self.shapes.values()})
        items = self._request_list(lookback_start, now)
        out = set()
        for r in items:
            if type(r) is not dict:
                raise ReadFailed("request shape")
            rid, ep = r.get("request_id"), r.get("endpoint_id")
            started, sent, ended = _utc(r.get("started_at")), _utc(r.get("sent_at")), r.get("ended_at")
            if type(rid) is not str or not REQUEST_ID.fullmatch(rid) or ep not in endpoints \
                    or started is None or sent is None:
                raise ReadFailed("request identity")
            if ended is not None and _utc(ended) is None:
                raise ReadFailed("request identity")
            ended_at = _utc(ended) if ended is not None else None
            if ended_at is None or max(started, sent, ended_at) >= window_start:
                out.add(rid)
        return out

    # ------------------------------------------------------------------ protocol v3 (B1, B3, §10.1)
    def _request_items(self, start, now, exact=False, limit=MAX_PAGES):
        """Every request on an approved endpoint in [start, now], fully read (a short or failed page
        raises ReadFailed), each with a valid identity. The requests key must be bound to this account.
        12-22: shared per tick (a wider list can only add IDs) unless ``exact`` (reconciliation)."""
        if not self._requests_key_bound():
            raise NoAnswer("requests key not bound to this account")
        items = self._request_list(start, now, exact=exact, limit=limit)
        return self._request_rows(items)

    def _request_rows(self, items):
        endpoints, out = sorted({s["endpoint"] for s in self.shapes.values()}), []
        for r in items:
            if type(r) is not dict or type(r.get("request_id")) is not str or not UUID.fullmatch(r["request_id"]) \
                    or r.get("endpoint_id") not in endpoints:
                raise ReadFailed("request identity")
            ended = r.get("ended_at")
            if ended is not None and _utc(ended) is None:
                raise ReadFailed("request identity")
            out.append(r)
        return out

    def _billed_ids(self, start, now):
        """v3 build H2: the union of BOTH billing feeds (default billed and tagged-billed), every page
        of each, in the window. Any failed or malformed page of either feed raises ReadFailed, so the
        corr/recon row is published as unread, never as read with a partial count."""
        ids = []
        for source in ("billed", "tagged-billed"):
            for _, (rid, _, _) in self._events(source, start, now):
                if type(rid) is not str or not UUID.fullmatch(rid):
                    raise ReadFailed("billed identity")
                ids.append(rid)
        return ids

    def _v3_rows(self, epoch, gen, now):
        """reqterm rows (terminal request records, B1), freeze corroboration (corr) and post-baseline
        reconciliation (recon, B3). The collector reports what it read; the writer decides. A failed
        read publishes a corr/recon row marked unread (never a count of 0) and no reqterm rows."""
        ctx, rows = self.context, []
        base = dict(accountFp=self.account, env=self.env)
        try:
            for r in self._request_items(now - RECENT_WINDOW, now):
                if r.get("ended_at") is not None and type(r.get("status_code")) is int:
                    rows.append(dict(kind="reqterm", key="t-" + r["request_id"], request_id=r["request_id"],
                                     endpoint_id=r["endpoint_id"], ended_at=r["ended_at"],
                                     status_code=r["status_code"], readComplete=True, **base))
        except (ReadFailed, KeyError, TypeError):
            self.diagnostics.setdefault("unread", []).append("reqterm")
            rows = []
        if ctx.get("freezeId"):
            rows.append(self._keys_row(ctx, epoch, gen, now))      # v3 build H4: the verified key inventory
            for scan, start in (("exposure", ctx["teamCreatedAt"]), ("observation", ctx["freezeAt"])):
                status, count = "read", 0
                try:
                    begin = _utc(start)
                    ids = {r["request_id"] for r in self._request_items(begin, now)} | set(self._billed_ids(begin, now))
                    count = len(ids)
                except (ReadFailed, KeyError, TypeError):
                    status = "unread"
                rows.append(dict(kind="corr", key=f"c-{ctx['freezeId']}-{scan}-g{gen}", scopeKey=ctx["scopeKey"],
                                 freezeId=ctx["freezeId"], epoch=int(epoch), gen=int(gen), scanType=scan,
                                 readStatus=status, count=count, windowStart=start, windowEnd=_iso(now), **base))
        if ctx.get("baselineAt") and not (self.coverage and self.coverage_only):
            status, req_ids, bill_ids = "read", [], []
            try:
                if self.coverage and self._history_run(gen):
                    raise ReadFailed("this run's calls go to the history")
                begin = _utc(ctx["baselineAt"])
                req_ids = sorted({r["request_id"] for r in self._request_items(begin, now, exact=True, limit=RECON_PAGES if self.coverage else MAX_PAGES)})
                bill_ids = sorted(set(self._billed_ids(begin, now)))
                if self.coverage and max(len(json.dumps(x)) for x in (req_ids, bill_ids)) > MAX_EVIDENCE_STR_BY_FIELD["recon"]["requestIds"]:
                    raise ReadFailed("more IDs than one row holds")
            except (ReadFailed, KeyError, TypeError):
                status, req_ids, bill_ids = "unread", [], []
            rows.append(dict(kind="recon", key=f"r-{int(epoch)}-g{int(gen)}", epoch=int(epoch), gen=int(gen),
                             windowStart=ctx["baselineAt"], windowEnd=_iso(now), readStatus=status,
                             requestIds=json.dumps(req_ids), billedIds=json.dumps(bill_ids), **base))
        return rows

    def _keys_row(self, ctx, epoch, gen, now):
        """v3 build H4: the team's key list as Fal reports it (``GET /v1/keys``, billing key), for the
        writer to compare with the scope's three read keys at baseline. Fingerprints only."""
        import hashlib
        status, listing, team = "read", [], ""
        try:
            doc = self.reader.get("account/billing", [("expand", "credits")])
            username = doc.get("username") if isinstance(doc, dict) else None
            if type(username) is not str or not username:
                raise ReadFailed("account identity")
            team = account_fingerprint(username)
            for k in self.reader.pages("keys", [("limit", "50")], "keys"):
                perms = k.get("permissions") if isinstance(k, dict) else None
                if not (isinstance(k, dict) and type(k.get("key_id")) is str and k["key_id"]
                        and k.get("mode") in ("legacy", "preset", "custom")
                        and (perms is None or (type(perms) is list and all(type(p) is str for p in perms)))):
                    raise ReadFailed("key shape")
                listing.append({"keyIdFp": hashlib.sha256(k["key_id"].encode()).hexdigest(), "mode": k["mode"],
                                "permissions": sorted(perms) if perms is not None else None})
        except (ReadFailed, KeyError, TypeError):
            status, listing, team = "unread", [], ""
        listing.sort(key=lambda e: e["keyIdFp"])
        return dict(kind="keys", key=f"k-{ctx['freezeId']}-g{int(gen)}", freezeId=ctx["freezeId"], epoch=int(epoch),
                    gen=int(gen), teamFp=team, keys=json.dumps(listing, sort_keys=True), readStatus=status,
                    accountFp=self.account, env=self.env)

    # ------------------------------------------------------------------ obs
    def _obs(self, epoch, gen, now, *, ok, fp, balance_nano=None, currency="USD", prices=None):
        return {"kind": "obs", "key": f"e{int(epoch):010d}-g{int(gen):012d}", "gen": int(gen), "ok": bool(ok),
                "accountFp": fp, "env": self.env, "currency": currency if type(currency) is str else "",
                "balanceNano": str(balance_nano) if ok and balance_nano is not None else "0",
                "receivedAt": _iso(now), "prices": json.dumps(prices or {}, sort_keys=True)}


def requests_send(session=None):
    """Production transport: requests, no redirects, no proxies from the environment, streamed and
    capped at MAX_PAGE_BYTES; the whole request is bounded by the timeout on a daemon thread."""
    import requests
    from ledger_worker_main import PreflightTimeout, _bounded
    s = session or requests.Session()
    s.trust_env = False

    def call(method, url, headers, body, timeout, deadline=None, clock=time.monotonic):
        def run():
            # step 3i4 Medium: the worker re-checks the ABSOLUTE cutoff immediately before opening the
            # request and derives its timeout from what is left then; a delayed worker never starts.
            if deadline is not None:
                left = deadline - clock()
                if left <= 0:
                    late = TimeoutError("fal read deadline")
                    late.never_connected = True
                    raise late
                req_timeout = min(timeout, left)
            else:
                req_timeout = timeout
            try:
                r = s.request(method, url, headers=headers, data=body, timeout=req_timeout, allow_redirects=False,
                              stream=True)
            except requests.exceptions.ConnectTimeout as exc:
                exc.never_connected = True                               # R246: nothing was sent, so nothing can have come
                raise
            try:
                buf = bytearray()
                for chunk in r.iter_content(chunk_size=16384):
                    buf.extend(chunk)
                    if len(buf) > MAX_PAGE_BYTES:
                        return r.status_code, bytes(buf)                  # refused by the size check
                    if deadline is not None and clock() > deadline:
                        raise TimeoutError("fal read deadline")
                return r.status_code, bytes(buf)
            finally:
                r.close()
        try:
            return _bounded(run, timeout, cap=None)
        except PreflightTimeout:
            raise TimeoutError("fal read deadline") from None
    return call


def production_source(env):
    """The deployed collector's source: its own identity's pinned read keys (D2, D4)."""
    from studio_vault_credentials import read_collector_keys
    reader = FalReader(requests_send(),
                       lambda before_io=None: tuple(read_collector_keys(env=env, before_io=before_io)))
    return FalEvidenceSource(reader, account=env["LEDGER_ACCOUNT_FP"], environment=env["LEDGER_ENVIRONMENT"],
                             shapes=json.loads(env["LEDGER_SHAPES"]), say_exact=env.get("LEDGER_PRICE_EXACT") == "1")


# ============================================================================ v3 §10.3: key-policy attestation
# Fal's documented key object (GET /v1/keys): key_id, alias, created_at, mode, expires_at,
# description, scope (deprecated), preset, permissions. Fal confirmed (ticket #95576, 12-18) that no
# Platform API returns a key's model limits or IP allowlist; the dashboard is the only source. Rev 5
# split check (owner decision): the collector attests mode, permissions and expiry from Fal; the owner
# attests the dashboard's model limits and IP allowlist inside the confirmed activation.
KEYS_PAGE_LIMIT = 50


def key_policy_attestation(reader, *, account, key_id_fp):
    """Read the team's key list with the billing key and report what Fal says about the render key.
    Returns the attest_key_policy arguments (without challenge, nonce and obs_gen). Raises ReadFailed."""
    import hashlib
    doc = reader.get("account/billing", [])
    username = doc.get("username") if isinstance(doc, dict) else None
    if type(username) is not str or not username:
        raise ReadFailed("account identity")
    team_fp = account_fingerprint(username)
    keys = reader.pages("keys", [("limit", str(KEYS_PAGE_LIMIT))], "keys")
    listing, found = [], None
    for k in keys:
        if type(k) is not dict or type(k.get("key_id")) is not str or not k["key_id"] \
                or k.get("mode") not in ("legacy", "preset", "custom"):
            raise ReadFailed("key shape")
        fp = hashlib.sha256(k["key_id"].encode()).hexdigest()
        perms = k.get("permissions")
        if perms is not None and not (type(perms) is list and all(type(p) is str for p in perms)):
            raise ReadFailed("key shape")
        listing.append({"keyIdFp": fp, "mode": k["mode"], "permissions": sorted(perms or []),
                        "expiresAt": k.get("expires_at")})
        if fp == key_id_fp:
            found = k
    listing.sort(key=lambda e: e["keyIdFp"])
    digest = hashlib.sha256(json.dumps(listing, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    effective = None                       # rev 5: only what Fal reports; models and IPs come from the owner
    if found is not None and type(found.get("expires_at")) is str and type(found.get("permissions")) is list:
        effective = {"mode": found["mode"], "permissions": sorted(found["permissions"]),
                     "expiresAt": found["expires_at"]}
    ends = {e["keyIdFp"]: e["expiresAt"] for e in listing if type(e["expiresAt"]) is str and e["keyIdFp"] != key_id_fp}
    return {"key_ends": ends or None, "found": found is not None, "key_list_digest": digest, "team_fp": team_fp,
            "key_id_fp": key_id_fp if found is not None else None, "effective": effective}
