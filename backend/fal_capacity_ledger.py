"""R184: capacity-admitted Fal spend ledger. Pure state machine; never calls Fal.

Spec: claude/release-5.x-R184-always-on-rendering-design-v6-2026-12-16.md. The v6
pilot rules (P9-P14) override the v5 rules (P1-P8), which override the v4 body.
Only the ledger writer service calls this module. Each public method is one typed
command and one entity-group transaction in the account partition ``fal:<account>``.

Serialization (step 1 code review, High 1 and Medium 5): every command reads the
account row FIRST and its batch always updates that row under its ETag (``seq``).
Any two commands that overlap therefore conflict (HTTP 412 -> LedgerConflict, reread
and retry), so every decision a command takes from query reads (items, attempts,
lanes, guards) is protected by the account ETag, not only the rows it writes.

Pilot money rules enforced here:
- P1/P10 debits post by delta; no automatic release; every sent item's obligation is
  the sum over its request IDs of max(approved maximum, observed debit), with one
  implicit request when no ID is known; reconciliation posts that obligation.
- P4/P12 an over-maximum, post-closure or multi-request result latches both stops and
  a persistent conflict; resume is refused until the owner resolves each conflict.
- P6/P13 observations fold in generation order; a gap is unready; a new collector
  epoch invalidates the old balance and prices until fresh same-epoch evidence.
- P7 owner commands carry a fresh single-use token id (uti) and a confirm hash.
- P9 one baseline for the pilot, from collector quiet evidence and a recorded cutover
  that carries legacy exposure; no top-up ever adds capacity.
- P11 a permanent guard per (logical shot, render generation), created by the
  authorizing markSending; one in-flight send per lane (lane slot).

Proofs that need the HTTP writer, the collector or the outbound worker (token
signature checks, the 20 s client TTL, outbound headers and bytes) are step 2-3 tests.
All money is integer nano-USD stored as decimal strings (Azure Tables Int32 limit).
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING
from hashlib import sha256
import hmac
import json
import secrets
import uuid

from azure.core import MatchConditions
from azure.core.exceptions import AzureError, HttpResponseError, ResourceNotFoundError
from azure.data.tables import UpdateMode

NANO_PER_USD = 10**9
DEFAULT_RESERVE_NANO = 2 * NANO_PER_USD
BALANCE_FRESH = timedelta(minutes=10)
PRICE_FRESH_INTENT = timedelta(minutes=10)
PRICE_FRESH_SEND = timedelta(minutes=2)
QUIET_FINAL_READING = timedelta(minutes=2)
AUTH_TTL_SECONDS = 20
LANE_LEASE = timedelta(minutes=10)
OWNER_TOKEN_MAX_AGE = timedelta(minutes=5)
FUTURE_SKEW = timedelta(seconds=60)
QUIET_WINDOW = timedelta(minutes=60)
QUIET_READ_GAP = timedelta(minutes=5)
HISTORY = 30
MAX_SHOTS = 40
PENDING_PAGE = 100                      # step 3j: pending_items page size (dispatch work list)
MAX_UNIT_PRICE = Decimal("10")            # USD per billing unit: above this a price is implausible
MAX_ESTIMATE_NANO = 100 * NANO_PER_USD    # per shot
MAX_BALANCE_NANO = 1_000_000 * NANO_PER_USD
MAX_INTEGER = 2**53
LANES = ("one-clip", "long-video")

ROLE_API = "Ledger.Api"
ROLE_DISPATCH = {"one-clip": "Ledger.DispatchOneClip", "long-video": "Ledger.DispatchLong"}
ROLE_SETTLE = "Ledger.Settle"
ROLE_COLLECT = "Ledger.Collect"
EVIDENCE_KINDS = ("obs", "bill", "tag", "quiet")
# Step-1i M3: the exact field set of each evidence kind (besides "kind" and "key"); ``object``
# means any JSON value (billing amounts are validated later and quarantined as anomalies).
EVIDENCE_SCHEMA = {
    "obs": {"gen": int, "ok": bool, "accountFp": str, "env": str, "currency": str, "balanceNano": str,
            "receivedAt": str, "prices": str},
    "bill": {"request_id": str, "accountFp": str, "env": str, "endpoint_id": str,
             "cost_estimate_nano_usd": object},
    "tag": {"token": str, "request_id": str, "accountFp": str, "env": str, "endpoint_id": str,
            "readComplete": bool, "timestamp": str},
    "quiet": {"accountFp": str, "env": str, "complete": bool, "requestCount": int, "windowStart": str,
              "windowEnd": str},
}
# Step-1h M4 / step-1i H1: worst case per published row is one evidence create, one item update,
# one request-binding create and one provisional-hold row create or update (4 ops), plus the account update
# and one audit row: 4 x 20 + 2 = 82,
# inside the 100-operation entity-group limit. The collector publishes at most 20 rows per batch;
# a refused batch changes nothing, and the collector retries it in smaller chunks in order
# without ever skipping past it (evidence keys are create-only, so a retry is idempotent).
MAX_EVIDENCE_ROWS = 20
MAX_BILL_NANO = 1000 * NANO_PER_USD   # a single request's billing row above this is untrusted
MAX_EVIDENCE_STR = 4096
MAX_INT32 = 2**31 - 1
UNTRUSTED = "untrusted"


def bill_amount(row):
    """Step-1j: the trusted nano-USD amount of a stored billing row, or None if untrusted. Amounts
    are stored as decimal strings (Azure Tables cannot store an int above Int32)."""
    v = row.get("cost_estimate_nano_usd")
    if isinstance(v, str) and v.isdigit() and len(v) <= 15:
        n = int(v)
        return n if n <= MAX_BILL_NANO else None
    return None

# Attempt states (design §4.1)
CREATED, SENDING, SUBMITTED, UNKNOWN, BURNED, ABORTED = (
    "created", "sending", "submitted", "unknown", "burned", "aborted_unsent")
SENT_STATES = (SENDING, SUBMITTED, UNKNOWN, BURNED)
# Item states
ADMITTED, PAUSED_PRICE, RELEASED, FINAL, UNRESOLVED = (
    "admitted", "paused_price", "released", "final", "unresolved")
CLOSED = (FINAL, UNRESOLVED)


class LedgerRefused(Exception):
    """A fixed, safe reason code. Nothing was written."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class LedgerConflict(LedgerRefused):
    """A concurrent command won (HTTP 412/409). Nothing was written; reread and retry."""

    def __init__(self):
        super().__init__("concurrent_update")


class LedgerAmbiguous(Exception):
    """The batch may or may not have committed. Resolve with the same commandId."""


def _utc(value):
    t = datetime.fromisoformat(value)
    if t.utcoffset() != timedelta(0):
        raise ValueError("not UTC")
    return t


def _iso(t):
    return t.astimezone(timezone.utc).isoformat()


def _n(value):
    v = int(value)
    if v < 0:
        raise ValueError("negative amount")
    return v


def shot_bound_nano(units, unit_price, estimate_nano):
    """Design §3.2 / P5: the larger of list price x units and the account estimate, rounded up."""
    listed = (Decimal(str(units)) * Decimal(str(unit_price)) * NANO_PER_USD).to_integral_value(ROUND_CEILING)
    return max(int(listed), int(estimate_nano))


FIELD_TYPES = ("string", "integer", "number", "boolean")
BILLING_UNITS = ("second", "video", "image")


def _field_rule(rule):
    """An allowed-field rule: a type name, or {"type": "integer"|"number", "min": n, "max": n}.
    Returns (type, min, max) or None if malformed. Numbers always get a finite range."""
    if isinstance(rule, str):
        if rule not in FIELD_TYPES:
            return None
        return (rule, -MAX_INTEGER, MAX_INTEGER) if rule in ("integer", "number") else (rule, None, None)
    if not isinstance(rule, dict) or set(rule) != {"type", "min", "max"} or rule["type"] not in ("integer", "number"):
        return None
    lo, hi = rule["min"], rule["max"]
    if type(lo) is not int or type(hi) is not int or not -MAX_INTEGER <= lo <= hi <= MAX_INTEGER:
        return None
    return rule["type"], lo, hi


def spec_digest(spec):
    """The immutable identity of a billing spec (step-1d H1, step-1e Low 3, step-1f High). None if
    malformed; never raises on malformed configuration."""
    try:
        endpoint, units, unit = spec["endpoint"], spec["units"], spec["unit"]
        billing, allowed = spec["billing"], spec["allowed"]
    except (KeyError, TypeError):
        return None
    if not (isinstance(endpoint, str) and endpoint and type(units) is int and units > 0 and unit in BILLING_UNITS):
        return None
    if not (isinstance(allowed, dict) and allowed
            and all(type(k) is str and k and _field_rule(v) is not None for k, v in allowed.items())):
        return None
    if not (isinstance(billing, dict) and billing
            and all(type(k) is str and type(v) is str and allowed.get(k) == "string" for k, v in billing.items())):
        return None
    body = {"endpoint": endpoint, "units": units, "unit": unit, "billing": billing, "allowed": allowed}
    return sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _no_constant(name):
    raise ValueError("non-JSON number " + name)


def _exact_decimal(text):
    """Step-1f M3 / step-1g Low: JSON fractions and exponents are kept as exact Decimals, so bounds
    are checked on the exact value (no rounding to 1.0 or -0.0, no overflow to infinity)."""
    if len(text) > 40:
        raise ValueError("number too long")
    value = Decimal(text)
    if not value.is_finite():
        raise ValueError("non-finite number")
    return value


def _bounded_int(text):
    if len(text.lstrip("-")) > 16:
        raise ValueError("integer too large")
    return int(text)


def _strict_json(payload):
    """Parse exact request bytes: UTF-8, a JSON object, no duplicate keys, no NaN/Infinity and no
    overflowing numbers at any depth (step-1e M2, step-1f M3)."""
    def pairs(items):
        out = {}
        for k, v in items:
            if k in out:
                raise ValueError("duplicate key")
            out[k] = v
        return out
    body = json.loads(bytes(payload).decode("utf-8"), object_pairs_hook=pairs, parse_constant=_no_constant,
                      parse_float=_exact_decimal, parse_int=_bounded_int)
    if not isinstance(body, dict):
        raise ValueError("not an object")
    return body


def _typed(value, rule):
    kind, lo, hi = _field_rule(rule)
    if kind == "string":
        return type(value) is str
    if kind == "boolean":
        return type(value) is bool
    if kind == "integer" and type(value) is not int:
        return False
    if kind == "number" and type(value) not in (int, Decimal):
        return False
    return lo <= value <= hi


def valid_price(p, spec):
    """Step-1f High: a price observation is usable only if its unit is the spec's billing unit and
    both amounts are finite, non-negative and bounded. Returns (unit_price_str, estimate) or None."""
    try:
        if p.get("unit") != spec["unit"]:
            return None
        price = Decimal(str(p["unitPrice"]))
        estimate = p["estimateNano"]
        if not price.is_finite() or price < 0 or price > MAX_UNIT_PRICE:
            return None
        if type(estimate) is not int or not 0 <= estimate <= MAX_ESTIMATE_NANO:
            return None
        return str(price), estimate
    except (KeyError, TypeError, ArithmeticError, ValueError, AttributeError):
        return None


def confirm_hash(command, account, environment, object_ids, values):
    """P7: what the Admin saw. Studio and the writer both compute it. Step-2a High: the hash
    binds the exact Fal account fingerprint as well as the environment, so one owner token and
    confirmation can never be accepted by a writer for a different account."""
    body = json.dumps({"a": account, "c": command, "e": environment, "o": sorted(object_ids), "v": values},
                      sort_keys=True, separators=(",", ":"))
    return sha256(body.encode()).hexdigest()


class Caller:
    """An authenticated caller, as the writer service verified it (design §6.3)."""

    def __init__(self, oid, role, execution_id=None):
        self.oid, self.role, self.execution_id = oid, role, execution_id


class OwnerToken:
    """The Admin's single-use delegated token, already signature-checked by the service."""

    def __init__(self, uti, oid, issued_at, confirm):
        self.uti, self.oid, self.issued_at, self.confirm = uti, oid, issued_at, confirm


class Ledger:
    def __init__(self, table, *, account, environment, clock, shapes,
                 reserve_nano=DEFAULT_RESERVE_NANO, owner_oids=(), tag_secret=b""):
        """``shapes``: server-owned billing specs (step-1c M4, step-1d H1),
        {shape: {"endpoint": str, "units": int, "billing": {key: exact str value},
                 "allowed": [every permitted payload key]}}.
        Endpoint and billed units come from the spec. Approval, price observations and the
        authorizing markSending are all bound to the spec's immutable digest; a missing,
        malformed or changed spec refuses. Payloads may carry only ``allowed`` keys."""
        self.t = table
        self.account, self.env = account, environment
        self.pk = "fal:" + account
        self.clock = clock
        self.shapes = dict(shapes)
        bad = sorted(str(k) for k, v in self.shapes.items() if spec_digest(v) is None)
        if bad:
            raise ValueError("malformed billing spec: " + ", ".join(bad))
        self.reserve = reserve_nano
        self.owner_oids = frozenset(owner_oids)
        self.tag_secret = tag_secret

    # ------------------------------------------------------------------ storage
    def _get(self, key):
        try:
            return self.t.get_entity(partition_key=self.pk, row_key=key)
        except ResourceNotFoundError:
            return None

    def _must(self, key, code):
        row = self._get(key)
        if row is None:
            raise LedgerRefused(code)
        return row

    def _rows(self, prefix):
        return [r for r in self.t.query_entities(query_filter=f"PartitionKey eq '{self.pk}'")
                if r["RowKey"].startswith(prefix)]

    def _evidence(self, kind, staged=()):
        """Effective evidence of ``kind``: rows the ledger itself recorded (``ev:<kind>:<key>``), plus,
        ONLY inside publish_evidence, the rows that same command is committing (passed explicitly;
        step-1h High 1: no shared instance state, so no other command can see uncommitted rows)."""
        return list(self._rows(f"ev:{kind}:")) + [r for r in staged if r["kind"] == kind]

    @staticmethod
    def _upd(row, **changes):
        entity = {k: v for k, v in row.items()}
        entity.update(changes)
        return ("update", entity, {"mode": UpdateMode.REPLACE, "etag": row.metadata["etag"],
                                   "match_condition": MatchConditions.IfNotModified})

    def _new(self, row_key, /, **fields):
        return ("create", {"PartitionKey": self.pk, "RowKey": row_key, **fields})

    def _audit(self, command, caller, **fields):
        return self._new("audit:" + uuid.uuid4().hex, command=command, callerOid=caller.oid,
                         at=_iso(self.clock()), detail=json.dumps(fields, sort_keys=True, default=str))

    def _begin(self):
        """Every command starts here: the account row whose ETag serializes all commands."""
        return self._must("account", "account_missing")

    def _finish(self, acct, ops, **account_changes):
        """Commit ``ops`` plus the account update (seq + 1) under the account ETag."""
        account_changes = dict(account_changes)
        event = account_changes.pop("safetyEvent", False) is True
        sets = [f for f in ("admissionStopped", "dispatchStopped") if account_changes.get(f) is True]
        if sets and (event or any(acct.get(f) is not True for f in sets)):
            # step-1d M2 / step-1e M1: every Stop, pause or NEW safety event is a new stop version,
            # even while already stopped; a Resume confirmation covers only the version the owner saw.
            account_changes["stopVersion"] = int(acct.get("stopVersion", 0)) + 1
        ops = [self._upd(acct, seq=int(acct.get("seq", 0)) + 1, **account_changes)] + list(ops)
        if len(ops) > 100:
            raise LedgerRefused("batch_too_large")
        try:
            self.t.submit_transaction(ops, retry_total=0)
        except HttpResponseError as exc:
            if getattr(exc, "status_code", None) in (409, 412):
                raise LedgerConflict() from exc
            raise LedgerAmbiguous("ledger write outcome unknown") from exc
        except AzureError as exc:
            raise LedgerAmbiguous("ledger write outcome unknown") from exc

    # ------------------------------------------------------------------ authorization helpers
    def _role(self, caller, *roles):
        if caller.role not in roles:
            raise LedgerRefused("role_denied")

    def _owner(self, caller, token, command, object_ids, values):
        """P7: Ledger.Api caller plus the Admin's fresh, single-use token with a matching hash."""
        self._role(caller, ROLE_API)
        if token is None or token.oid not in self.owner_oids:
            raise LedgerRefused("owner_required")
        age = self.clock() - token.issued_at
        if age > OWNER_TOKEN_MAX_AGE or age < -FUTURE_SKEW:
            raise LedgerRefused("owner_token_stale")
        if not hmac.compare_digest(token.confirm, confirm_hash(command, self.account, self.env, object_ids, values)):
            raise LedgerRefused("confirm_mismatch")
        if self._get("uti:" + token.uti) is not None:
            raise LedgerRefused("owner_token_used")
        return [self._new("uti:" + token.uti, oid=token.oid, command=command, at=_iso(self.clock()))]

    @staticmethod
    def _hash(*parts):
        return sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()

    # ------------------------------------------------------------------ capacity and observations
    def account_row(self):
        return self._begin()

    def _capacity(self, acct):
        """Step-1i H1: published charges not yet matched to a shot (``unmatchedNano``) count against
        capacity as a provisional debit until a binding moves them into the item."""
        baseline, posted = _n(acct["baselineNano"]), _n(acct["postedNano"])
        ceiling = min(baseline - posted, _n(acct["providerLowNano"]))
        return ceiling - _n(acct["exposureNano"]) - _n(acct.get("unmatchedNano", "0")) - self.reserve

    def _fold(self, acct, staged=()):
        """P6/P13: fold every unapplied observation of the ledger's collector epoch in generation
        order. Returns account changes. Observation rows are immutable, create-only evidence."""
        epoch = int(acct.get("collectorEpoch", 0))
        if epoch <= 0:
            return {}
        last = int(acct.get("lastObsGeneration", 0))
        rows = [r for r in self._evidence("obs", staged) if r["key"].startswith(f"e{epoch:010d}-g")]
        rows.sort(key=lambda r: int(r["key"].split("-g")[1]))
        changes = {}
        low = _n(acct["providerLowNano"])
        prices = json.loads(acct.get("prices", "{}"))
        hist = json.loads(acct.get("balanceHistory", "[]"))
        now = self.clock()
        for r in rows:
            gen = int(r["key"].split("-g")[1])
            if gen <= last:
                continue
            if gen != last + 1:
                changes["obsGap"] = True
            last = gen
            if r.get("ok") is not True or r.get("accountFp") != self.account or r.get("env") != self.env \
                    or r.get("currency") != "USD":
                continue  # a failed or foreign poll never renews freshness
            received = _utc(r["receivedAt"])
            if received - now > FUTURE_SKEW:
                continue
            raw = r.get("balanceNano")
            try:
                balance = int(raw) if isinstance(raw, str) and raw.isdigit() else None
            except ValueError:
                balance = None
            if balance is None or balance > MAX_BALANCE_NANO:
                continue  # a malformed balance never counts and never renews freshness
            if acct.get("baselineSet") is True:
                low = min(low, balance)
            changes["lastObsReceivedAt"] = _iso(received)
            changes["lastObsEpoch"] = epoch
            try:
                observed = json.loads(r.get("prices", "{}"))
            except (ValueError, TypeError):
                observed = None
            if not isinstance(observed, dict):
                prices = {}       # step-1g M3: an invalid envelope unprices every shape until a valid poll
                observed = {}
            for shape, p in observed.items():
                spec = self.shapes.get(shape)
                ok = valid_price(p, spec) if isinstance(p, dict) and spec is not None else None
                if ok is None:
                    prices.pop(shape, None)  # an invalid price makes the shape unpriced, never cheaper
                    continue
                prices[shape] = {"unit": p["unit"], "unitPrice": ok[0], "estimateNano": str(ok[1]),
                                 "receivedAt": _iso(received), "epoch": epoch, "specDigest": p.get("specDigest")}
            hist = (hist + [[_iso(received), str(balance), epoch]])[-HISTORY:]
        if last != int(acct.get("lastObsGeneration", 0)):
            changes.update(lastObsGeneration=last, providerLowNano=str(low),
                           prices=json.dumps(prices, sort_keys=True), balanceHistory=json.dumps(hist))
        return changes

    def _state(self, acct):
        """The account as this command sees it: stored row plus folded observations."""
        changes = self._fold(acct)
        cur = dict(acct)
        cur.update(changes)
        return cur, changes

    def _balance_fresh(self, cur):
        if cur.get("obsGap") is True or not cur.get("lastObsReceivedAt"):
            return False
        if int(cur.get("lastObsEpoch", 0)) != int(cur.get("collectorEpoch", 0)):
            return False
        return self.clock() - _utc(cur["lastObsReceivedAt"]) <= BALANCE_FRESH

    def _spec(self, shape):
        spec = self.shapes.get(shape)
        return spec_digest(spec) if spec is not None else None

    def _price(self, cur, shape, max_age, spec=None):
        """A fresh price for ``shape`` observed under the current epoch AND the bound spec."""
        p = json.loads(cur.get("prices", "{}")).get(shape)
        if p is None or int(p.get("epoch", 0)) != int(cur.get("collectorEpoch", 0)):
            return None
        want = spec if spec is not None else self._spec(shape)
        if want is None or p.get("specDigest") != want:
            return None
        current = self.shapes.get(shape)
        if current is None or valid_price({**p, "estimateNano": int(p["estimateNano"])}, current) is None:
            return None
        if self.clock() - _utc(p["receivedAt"]) > max_age:
            return None
        return p

    def _ready(self, cur):
        return self._balance_fresh(cur) and cur.get("baselineSet") is True

    def init_account(self):
        self.t.submit_transaction([self._new(
            "account", seq=0, baselineNano="0", postedNano="0", exposureNano="0", providerLowNano="0",
            legacyHoldNano="0", unmatchedNano="0", baselineSet=False, collectorEpoch=0, lastObsGeneration=0, lastObsEpoch=0,
            lastObsReceivedAt="", obsGap=False, prices="{}", balanceHistory="[]",
            admissionStopped=False, dispatchStopped=False)], retry_total=0)

    def collector_claim_status(self, caller):
        """Step 3h6: the active collector claim (0 if none was ever issued). Read-only."""
        self._role(caller, ROLE_COLLECT)
        return {"claim": int(self._begin().get("collectorClaim", "0"))}

    def collector_claim(self, caller, *, expected):
        """Steps 3h5-3h6 (protocol v2): the writer-issued collector claim, as a compare-and-increment.
        It issues expected + 1 ONLY if the active claim still equals ``expected`` (the value the
        caller read before its final state-row ownership check); otherwise claim_changed and
        nothing changes. This commit IS the takeover: from here only the new claim may roll or
        publish. A replaced run's request still in transit carries an older ``expected`` and is
        refused once a newer claim has been issued."""
        self._role(caller, ROLE_COLLECT)
        if type(expected) is not int or expected < 0:
            raise LedgerRefused("invalid_request")
        acct = self._begin()
        if int(acct.get("collectorClaim", "0")) != expected:
            raise LedgerRefused("claim_changed")
        claim = expected + 1
        # a decimal string: the counter can exceed Int32, all an Azure Tables int column holds
        self._finish(acct, [self._audit("collectorClaim", caller, claim=claim)], collectorClaim=str(claim))
        return {"claim": claim}

    def _claim_fence(self, acct, claim):
        """Roll and publish require the ACTIVE writer-issued claim, exactly (step 3h5)."""
        if type(claim) is not int or claim <= 0:
            raise LedgerRefused("invalid_request")
        if claim != int(acct.get("collectorClaim", "0")):
            raise LedgerRefused("claim_superseded")
        return {}

    def collector_start(self, caller, *, claim):
        """§2.5 / step-1g M2: a collector (Collect role) starts a new epoch. The ledger itself holds
        the epoch; the old balance, prices and history become ineligible; providerLow is kept as a
        floor. A collector of an older epoch can no longer publish. Step 3h5: only the active
        writer-issued claim may roll the epoch, checked in this transaction."""
        self._role(caller, ROLE_COLLECT)
        acct = self._begin()
        fence = self._claim_fence(acct, claim)
        epoch = int(acct.get("collectorEpoch", 0)) + 1
        self._finish(acct, [self._audit("collectorStart", caller, epoch=epoch, claim=int(claim))],
                     collectorEpoch=epoch, lastObsGeneration=0, lastObsEpoch=0, obsGap=False,
                     lastObsReceivedAt="", prices="{}", balanceHistory="[]", **fence)
        return {"epoch": epoch}

    def publish_evidence(self, caller, *, epoch, rows, claim):
        """Step-1g High and M2: the ONLY way evidence enters the ledger. In one account transaction
        the writer records the rows (create-only ``ev:<kind>:<key>``) and applies their effects:
        observations are folded; billing rows post by delta; tagged request IDs are adopted;
        latches and stop versions advance. Evidence is effective exactly when this commits, so
        every approval, Resume and send is serialized against it by the account ETag.

        ``rows``: [{"kind": "obs"|"bill"|"tag"|"quiet", "key": str, ...fields}]."""
        self._role(caller, ROLE_COLLECT)
        acct = self._begin()
        fence = self._claim_fence(acct, claim)       # step 3h5: the active claim, before the epoch check
        if int(epoch) != int(acct.get("collectorEpoch", 0)) or int(epoch) <= 0:
            raise LedgerRefused("epoch_stale")
        if not 1 <= len(rows) <= MAX_EVIDENCE_ROWS:
            raise LedgerRefused("evidence_batch_size")
        staged, keys, faults, incoming = [], set(), [], {}
        for r in rows:
            if not isinstance(r, dict):
                raise LedgerRefused("evidence_invalid")
            kind, key = r.get("kind"), r.get("key")
            if kind not in EVIDENCE_KINDS or not isinstance(key, str) or not key or len(key) > 200:
                raise LedgerRefused("evidence_invalid")
            schema = EVIDENCE_SCHEMA[kind]
            if set(r) != set(schema) | {"kind", "key"} or any(
                    t is not object and type(r[f]) is not t for f, t in schema.items()):
                raise LedgerRefused("evidence_invalid")   # step-1i M3: exact field set and types
            oversize = [f for f, t in schema.items()
                         if (type(r[f]) is str and len(r[f]) > MAX_EVIDENCE_STR)
                         or (type(r[f]) is int and t is int and not 0 <= r[f] <= MAX_INT32)]
            if oversize and kind != "bill":
                raise LedgerRefused("evidence_invalid")   # step-1j M3: storable bounds
            if kind == "obs" and (r["gen"] <= 0 or key != f"e{int(epoch):010d}-g{r['gen']:012d}"):
                raise LedgerRefused("evidence_invalid")   # step-1h H3: one canonical key per generation
            canon = self._canon(kind, r)
            if (kind, key) in incoming:
                # step-1i H2: a repeated key within this batch: coalesce exact copies, fault conflicts
                if incoming[(kind, key)] != canon:
                    faults.append(f"ev:{kind}:{key}")
                continue
            incoming[(kind, key)] = canon
            keys.add((kind, key))
            row = {**r, "RowKey": f"ev:{kind}:{key}", "epoch": int(epoch), "canon": canon}
            if kind == "bill":
                # step-1j/1k M3: a storage-safe representation. An oversized field is replaced by a
                # short digest and makes the row's amount untrusted, so one bad row never refuses
                # the valid rows published with it.
                for f in oversize:
                    row[f] = "oversize:" + sha256(str(r[f]).encode("utf-8", "surrogatepass")).hexdigest()[:24]
                cost = r["cost_estimate_nano_usd"]
                trusted = type(cost) is int and 0 <= cost <= MAX_BILL_NANO and not oversize
                row["cost_estimate_nano_usd"] = str(cost) if trusted else UNTRUSTED
            existing = self._get(row["RowKey"])
            if existing is not None:
                if existing.get("canon") != canon:
                    faults.append(row["RowKey"])   # conflicting content for recorded evidence
                continue                           # an exact replay (any epoch for bill/tag/quiet)
            staged.append(row)
        if faults:
            # Step-1h High 3: conflicting evidence is a fault that blocks admission and dispatch.
            self._finish(acct, [self._audit("evidenceConflict", caller, rows=sorted(faults))],
                         admissionStopped=True, dispatchStopped=True, safetyEvent=True, obsGap=True, **fence)
            return {"recorded": 0, "faults": sorted(faults)}
        if not staged:
            return {"recorded": 0, "faults": []}
        working = dict(acct)
        working.update(self._fold(acct, staged))
        ops = [self._new(r["RowKey"], **{k: v for k, v in r.items() if k != "RowKey"}) for r in staged]
        tags = self._evidence("tag", staged)
        batch_binds = {}
        for item in self._affected_items(staged):
            attempt_ids = {}
            for att in self._rows("attempt:"):
                if att["item"] == item["RowKey"] and att["state"] in SENT_STATES and att.get("sendingAt"):
                    attempt_ids[att["RowKey"]] = (att, self._tagged_ids(att, item, tags))
            seen = set(json.loads(item.get("requests", "[]"))) | set(json.loads(item.get("rejectedRequests", "[]")))
            new = [(att, rid) for att, ids in attempt_ids.values() for rid in ids if rid not in seen]
            if new:
                ops, changes = self._bind_requests(working, item, new[0][0], [rid for _, rid in new], ops,
                                                   staged=staged, batch_binds=batch_binds)
            else:
                ops, changes = self._settle_item(working, item, ops, {}, staged=staged)
            event = working.get("safetyEvent") is True or changes.pop("safetyEvent", False) is True
            working.update(changes)
            if event:
                working["safetyEvent"] = True
        # Step-1k H1/H2: every account-matching billing row is accounted for exactly once, by row,
        # whatever order it arrives in relative to its tag:
        #   untrusted amount           -> a bill anomaly (both stops; owner must account for it);
        #   credited to a bound item   -> counted in that item's debit (valid row, approved endpoint);
        #   anything else              -> a provisional hold for THIS row (prov:<row key>).
        prov_total = 0
        for r in staged:
            if r["kind"] != "bill" or r.get("accountFp") != self.account or r.get("env") != self.env:
                continue
            if bill_amount(r) is None:
                ops.append(self._new("billanomaly:" + r["key"], request_id=r["request_id"], resolved=False))
                working["safetyEvent"] = True
                continue
            if self._credited(r, batch_binds):
                continue
            ops.append(self._new("prov:" + r["key"], requestId=r["request_id"], sourceBill=r["RowKey"],
                                 amountNano=str(bill_amount(r))))
            prov_total += bill_amount(r)
        if prov_total:
            working["unmatchedNano"] = str(_n(working.get("unmatchedNano", "0")) + prov_total)
        ops.append(self._audit("publishEvidence", caller, epoch=int(epoch),
                               rows=sorted(f"{k}:{v}" for k, v in keys)))
        event = working.pop("safetyEvent", False) is True
        account_changes = {k: v for k, v in working.items()
                           if k not in ("PartitionKey", "RowKey") and acct.get(k) != v}
        if event:  # a new safety event advances the stop version even if already stopped
            account_changes.update(admissionStopped=True, dispatchStopped=True, safetyEvent=True)
        account_changes.update(fence)
        self._finish(acct, ops, **account_changes)
        return {"recorded": len(staged), "faults": []}

    def _credited(self, bill, batch_binds=None):
        """True if a trusted billing row is counted in the debit of the item that owns its request
        (bound before or within this batch) because it carries that item's approved endpoint."""
        rid = bill["request_id"]
        owner = (batch_binds or {}).get(rid)
        if owner is None:
            bound = self._get("reqbind:" + rid)
            owner = bound["item"] if bound is not None else None
        if owner is None:
            return False
        item = self._get(owner)
        return item is not None and bill.get("endpoint_id") == item["endpoint"] and bill_amount(bill) is not None

    @staticmethod
    def _canon(kind, row):
        """Step-1i M3/M4: the content identity of an evidence row: its schema fields only, with exact
        values and types. The writer-added epoch is excluded for stable provider rows (bill, tag,
        quiet), so a restarted collector replaying the same row is idempotent; an observation's
        epoch is part of its key."""
        try:
            body = json.dumps({f: [type(row.get(f)).__name__, row.get(f)] for f in EVIDENCE_SCHEMA[kind]},
                              sort_keys=True, default=str)
        except (RecursionError, ValueError, TypeError):
            # step-1k M: unrepresentable content still gets a bounded identity (and is untrusted)
            body = "unrepresentable:" + repr(sorted(EVIDENCE_SCHEMA[kind]))
        return sha256(body.encode("utf-8", "surrogatepass")).hexdigest()   # fixed 64 characters

    def _affected_items(self, staged):
        """Sent items whose billing or tag evidence is in this batch."""
        bills = {r["request_id"] for r in staged if r["kind"] == "bill"}
        tokens = {r["token"] for r in staged if r["kind"] == "tag"}
        if not bills and not tokens:
            return []
        out = {}
        for item in self._rows("item:"):
            if item.get("sent") is not True:
                continue
            if bills & set(json.loads(item.get("requests", "[]"))):
                out[item["RowKey"]] = item
        if tokens:
            for att in self._rows("attempt:"):
                if att.get("tagToken") in tokens and att["state"] in SENT_STATES:
                    item = self._get(att["item"])
                    if item is not None:
                        out[item["RowKey"]] = item
        return [out[k] for k in sorted(out)]

    # ------------------------------------------------------------------ owner: cutover and baseline (P9)
    def record_cutover(self, caller, token, *, legacy_exposure_nano, inventory_digest, inventory_complete):
        """§7.2 steps 1-4, recorded once: the owner's verified inventory digest and the total
        legacy exposure to carry (non-terminal, terminal-unbilled and unknown-ID legacy work)."""
        acct = self._begin()
        values = {"legacyExposureNano": str(legacy_exposure_nano), "inventory": inventory_digest,
                  "complete": inventory_complete}
        uti = self._owner(caller, token, "recordCutover", ["cutover"], values)
        if inventory_complete is not True:
            raise LedgerRefused("legacy_exposure_unknown")  # unknown legacy exposure blocks the baseline
        if self._get("cutover") is not None:
            raise LedgerRefused("cutover_recorded")
        self._finish(acct, uti + [self._new("cutover", legacyExposureNano=str(_n(legacy_exposure_nano)),
                                            inventory=inventory_digest, at=_iso(self.clock())),
                                  self._audit("recordCutover", caller, **values)])

    def _quiet_pair(self, cur, since=None):
        """Step-1 review Medium 7: a fresh final reading and an earlier same-epoch reading at least
        5 min before it, with every reading in between equal."""
        epoch = int(cur.get("collectorEpoch", 0))
        hist = [h for h in json.loads(cur.get("balanceHistory", "[]")) if int(h[2]) == epoch]
        if not hist or self.clock() - _utc(hist[-1][0]) > QUIET_FINAL_READING:
            return None
        t2, b2 = _utc(hist[-1][0]), hist[-1][1]
        for t, b, _ in reversed(hist[:-1]):
            if since is not None and _utc(t) < since:
                return None
            if b != b2:
                return None
            if t2 - _utc(t) >= QUIET_READ_GAP:
                return b2
        return None

    def _quiet_evidence(self, since):
        rows = [r for r in self._evidence("quiet")
                if r.get("accountFp") == self.account and r.get("env") == self.env]
        if not rows:
            return None
        q = max(rows, key=lambda r: r["windowEnd"])
        end, start = _utc(q["windowEnd"]), _utc(q["windowStart"])
        now = self.clock()
        if not (q.get("complete") is True and int(q.get("requestCount", -1)) == 0
                and end - start >= QUIET_WINDOW and end <= now and start >= since
                and now - end <= timedelta(minutes=5)):
            return None
        return q

    def quiet_period_start(self, caller, token):
        """P9: the pilot's one baseline. Requires the recorded cutover, collector quiet evidence
        for the whole account, and a corroborated balance. Legacy exposure is carried as a hold."""
        acct = self._begin()
        cur, folded = self._state(acct)
        cutover = self._get("cutover")
        since = _utc(cutover["at"]) if cutover is not None else None
        balance = self._quiet_pair(cur, since) if since is not None else None
        uti = self._owner(caller, token, "quietPeriodStart", ["account"], {"balanceNano": balance})
        if cur.get("baselineSet") is True:
            raise LedgerRefused("baseline_already_set")
        if cutover is None:
            raise LedgerRefused("cutover_missing")
        if _n(cur["exposureNano"]) != 0 or self._rows("item:"):
            raise LedgerRefused("work_open")
        if balance is None or not self._balance_fresh(cur):
            raise LedgerRefused("balance_not_corroborated")
        q = self._quiet_evidence(since)
        if q is None:
            raise LedgerRefused("not_quiet")
        b, legacy = _n(balance), _n(cutover["legacyExposureNano"])
        self._finish(acct, uti + [self._audit("quietPeriodStart", caller, balanceNano=b, legacyNano=legacy,
                                              quietWindowEnd=q["windowEnd"], uti=token.uti)],
                     **{**folded, "baselineNano": str(b), "postedNano": "0", "providerLowNano": str(b),
                        "exposureNano": str(legacy), "legacyHoldNano": str(legacy), "baselineSet": True})

    # ------------------------------------------------------------------ stop / resume (P4, P12)
    def stop(self, caller):
        """The owner's Stop rendering control: always latches dispatch (step-1c review Low 5)."""
        self._role(caller, ROLE_API)
        acct = self._begin()
        self._finish(acct, [self._audit("stop", caller)], admissionStopped=True, dispatchStopped=True,
                     safetyEvent=True)

    def pause_admission(self, caller):
        """An admission-only pause: no new approvals or intents; prepared sends may still go."""
        self._role(caller, ROLE_API)
        acct = self._begin()
        self._finish(acct, [self._audit("pauseAdmission", caller)], admissionStopped=True, safetyEvent=True)

    def _open_conflicts(self):
        return [r for r in self._rows("item:") if r.get("conflict") is True
                and int(r.get("resolvedVersion", -1)) != int(r.get("conflictVersion", 0))]

    def resume(self, caller, token):
        acct = self._begin()
        uti = self._owner(caller, token, "resume", ["account"], {"stopVersion": int(acct.get("stopVersion", 0))})
        if self._open_conflicts():
            raise LedgerRefused("conflict_unresolved")
        if [r for r in self._rows("billanomaly:") if r.get("resolved") is not True]:
            raise LedgerRefused("bill_anomaly_unresolved")

        self._finish(acct, uti + [self._audit("resume", caller, uti=token.uti)],
                     admissionStopped=False, dispatchStopped=False)

    def resolve_bill_anomaly(self, caller, token, *, row_key, amount_nano):
        """Step-1j H2: the owner accounts for an untrusted billing row that matches no known shot by
        entering the charge the Fal dashboard shows for that request. It becomes a durable
        provisional debit (never released); the anomaly is marked resolved."""
        acct = self._begin()
        row = self._must("billanomaly:" + row_key, "anomaly_missing")
        values = {"row": row_key, "requestId": row["request_id"], "amountNano": str(amount_nano)}
        uti = self._owner(caller, token, "resolveBillAnomaly", ["billanomaly:" + row_key], values)
        if row.get("resolved") is True:
            raise LedgerRefused("anomaly_resolved")
        if type(amount_nano) is not int or not 0 <= amount_nano <= MAX_BILL_NANO:
            raise LedgerRefused("invalid_amount")
        ops = uti + [self._upd(row, resolved=True, amountNano=str(amount_nano)),
                     self._new("manualhold:" + row_key, requestId=row["request_id"], amountNano=str(amount_nano)),
                     self._audit("resolveBillAnomaly", caller, **values, uti=token.uti)]
        self._finish(acct, ops, unmatchedNano=str(_n(acct.get("unmatchedNano", "0")) + amount_nano))

    def resolve_conflict(self, caller, token, *, item_key):
        """P12: the owner accounts for a conflict once the item is closed (its full obligation,
        one maximum per distinct request, is posted)."""
        acct = self._begin()
        item = self._must(item_key, "item_missing")
        version = int(item.get("conflictVersion", 0))
        uti = self._owner(caller, token, "resolveConflict", [item_key],
                          {"conflictVersion": version, "requests": json.loads(item.get("requests", "[]")),
                           "rejectedRequests": json.loads(item.get("rejectedRequests", "[]")),
                           "anomalies": json.loads(item.get("anomalies", "[]"))})
        if item.get("conflict") is not True or item["state"] not in CLOSED:
            raise LedgerRefused("conflict_not_closable")
        self._finish(acct, uti + [self._upd(item, resolvedVersion=version),
                                  self._audit("resolveConflict", caller, item=item_key, uti=token.uti)])

    # ------------------------------------------------------------------ approve = admit (§3.1)
    def approve(self, caller, token, *, approval_id, lane, project, cutoff, shots, fresh_render=()):
        """``shots``: [{logicalShotId, digest, shape, units}]. Owner command. Creates the approval,
        one item per shot and its hold, if capacity covers the total maximum."""
        acct = self._begin()
        if lane not in LANES or not 1 <= len(shots) <= MAX_SHOTS:
            raise LedgerRefused("invalid_request")
        try:
            cutoff_at = _utc(cutoff)
        except Exception:
            raise LedgerRefused("invalid_request") from None
        if cutoff_at <= self.clock():                   # step 3j: an approval can never commit after
            raise LedgerRefused("cutoff_passed")        # its cutoff, so payload cleanup is safe then
        if any(s["shape"] not in self.shapes or "units" in s or self._spec(s["shape"]) is None for s in shots):
            raise LedgerRefused("shape_not_allowed")
        cur, folded = self._state(acct)
        bounds = []
        for s in shots:
            p = self._price(cur, s["shape"], PRICE_FRESH_INTENT)
            if p is None:
                raise LedgerRefused("price_unavailable")
            bounds.append(shot_bound_nano(self.shapes[s["shape"]]["units"], p["unitPrice"], p["estimateNano"]))
        if any(type(b) is not int or b <= 0 for b in bounds):
            raise LedgerRefused("price_invalid")  # step-1f High: never a zero or negative hold
        total = sum(bounds)
        values = {"lane": lane, "project": project, "cutoff": cutoff, "maxChargeNano": str(total),
                  "shots": [[s["logicalShotId"], s["digest"], s["shape"], self.shapes[s["shape"]]["units"],
                             self._spec(s["shape"])] for s in shots], "freshRender": sorted(fresh_render)}
        uti = self._owner(caller, token, "approve",
                          ["approval:" + approval_id] + [s["logicalShotId"] for s in shots], values)
        if not self._ready(cur):
            raise LedgerRefused("not_ready")
        if cur.get("admissionStopped") is True:
            raise LedgerRefused("admission_stopped")
        if self._get("approval:" + approval_id) is not None:
            raise LedgerRefused("approval_exists")
        if total > self._capacity(cur):
            raise LedgerRefused("insufficient_capacity")
        gens = {}
        for s in shots:
            sid = s["logicalShotId"]
            if sid in fresh_render:
                taken = [int(r["RowKey"].rsplit(":", 1)[1]) for r in self._rows("gen:" + sid + ":")]
                gens[sid] = max(taken, default=0) + 1
            else:
                gens[sid] = 0
        prices = json.loads(cur["prices"])
        ops = uti + [self._new("approval:" + approval_id, lane=lane, project=project, cutoff=cutoff,
                               state="active", maxChargeNano=str(total), ownerOid=token.oid)]
        ops += [self._new(f"gen:{sid}:{g}", approval=approval_id) for sid, g in gens.items() if g > 0]
        for i, (s, bound) in enumerate(zip(shots, bounds)):
            p = prices[s["shape"]]
            ops.append(self._new(
                f"item:{approval_id}:{i:03d}", approval=approval_id, lane=lane, logicalShotId=s["logicalShotId"],
                digest=s["digest"], shape=s["shape"], endpoint=self.shapes[s["shape"]]["endpoint"],
                units=str(self.shapes[s["shape"]]["units"]), specDigest=self._spec(s["shape"]),
                unit=p["unit"], unitPrice=p["unitPrice"], maxChargeNano=str(bound), holdNano=str(bound),
                appliedDebitNano="0", state=ADMITTED, sent=False, attempts=0, activeAttempt="",
                requests="[]", conflict=False, renderGen=gens[s["logicalShotId"]]))
        ops.append(self._audit("approve", caller, approval=approval_id, total=total, uti=token.uti))
        self._finish(acct, ops, **folded, exposureNano=str(_n(cur["exposureNano"]) + total))
        return {"approvalId": approval_id, "maxChargeNano": total}

    def cancel(self, caller, *, approval_id):
        """Safety-increasing; serialized with every send through the account ETag."""
        self._role(caller, ROLE_API)
        acct = self._begin()
        row = self._must("approval:" + approval_id, "approval_missing")
        self._finish(acct, [self._upd(row, state="cancelled"), self._audit("cancel", caller, approval=approval_id)])

    # ------------------------------------------------------------------ lanes (§4)
    def acquire_lane_lock(self, caller, *, lane):
        self._role(caller, ROLE_DISPATCH.get(lane, "-"))
        acct = self._begin()
        now = self.clock()
        row = self._get("lane:" + lane)
        execution = uuid.uuid4().hex
        fields = dict(executionId=execution, holderOid=caller.oid, expiresAt=_iso(now + LANE_LEASE))
        if row is None:
            self._finish(acct, [self._new("lane:" + lane, epoch=1, inflight="", **fields)])
            return {"executionId": execution, "epoch": 1}
        if row.get("executionId") and _utc(row["expiresAt"]) > now:
            raise LedgerRefused("lane_busy")
        if row.get("inflight"):
            raise LedgerRefused("lane_inflight")
        epoch = int(row["epoch"]) + 1
        self._finish(acct, [self._upd(row, epoch=epoch, **fields)])
        return {"executionId": execution, "epoch": epoch}

    def _lane_held(self, caller, lane):
        """The caller's own live lane lease (role, identity, execution, unexpired)."""
        self._role(caller, ROLE_DISPATCH.get(lane, "-"))
        row = self._must("lane:" + lane, "lane_not_held")
        if (row.get("executionId") != caller.execution_id or row.get("holderOid") != caller.oid
                or _utc(row["expiresAt"]) <= self.clock()):
            raise LedgerRefused("lane_not_held")
        return row

    def release_lane(self, caller, *, lane):
        acct = self._begin()
        row = self._lane_held(caller, lane)
        if row.get("inflight"):
            raise LedgerRefused("lane_inflight")
        self._finish(acct, [self._upd(row, executionId="", holderOid="")])

    def _own_attempt(self, caller, attempt_key):
        """The attempt, its item and lane, checked as the ORIGINAL execution's (step-1 review M5)."""
        att = self._must(attempt_key, "attempt_missing")
        lane = self._lane_held(caller, att["lane"])
        if att["callerOid"] != caller.oid or att["executionId"] != caller.execution_id \
                or int(att["laneEpoch"]) != int(lane["epoch"]):
            raise LedgerRefused("attempt_owner_mismatch")
        return att, lane

    # ------------------------------------------------------------------ attempts and authorization (§4)
    def _shot_guard(self, item):
        return f"shotsent:{item['logicalShotId']}:{int(item.get('renderGen', 0))}"

    def create_intent(self, caller, *, item_key):
        acct = self._begin()
        item = self._must(item_key, "item_missing")
        lane = self._lane_held(caller, item["lane"])
        approval = self._must("approval:" + item["approval"], "approval_missing")
        cur, folded = self._state(acct)
        if cur.get("admissionStopped") is True or cur.get("dispatchStopped") is True:
            raise LedgerRefused("stopped")
        if item["state"] != ADMITTED or approval["state"] != "active" or item.get("sent") is True:
            raise LedgerRefused("item_not_admitted")
        if _utc(approval["cutoff"]) <= self.clock():
            raise LedgerRefused("cutoff_passed")
        if item.get("activeAttempt"):
            if self._must(item["activeAttempt"], "attempt_missing")["state"] != ABORTED:
                raise LedgerRefused("attempt_open")
        if self._get(self._shot_guard(item)) is not None:
            raise LedgerRefused("shot_already_sent")
        if not self._ready(cur) or self._capacity(cur) < 0:
            raise LedgerRefused("insufficient_capacity")
        if self._price(cur, item["shape"], PRICE_FRESH_INTENT) is None:
            raise LedgerRefused("price_unavailable")
        n = int(item["attempts"]) + 1
        key = f"attempt:{item_key[5:]}:{n:02d}"
        send_command = uuid.uuid4().hex
        token = hmac.new(self.tag_secret, key.encode(), sha256).hexdigest()[:24]
        self._finish(acct, [
            self._upd(item, attempts=n, activeAttempt=key),
            self._new(key, item=item_key, approval=item["approval"], lane=item["lane"],
                      logicalShotId=item["logicalShotId"], state=CREATED, callerOid=caller.oid,
                      executionId=caller.execution_id, laneEpoch=int(lane["epoch"]), sendCommandId=send_command,
                      createdAt=_iso(self.clock()), sendingAt="", tagToken=token, requestId=""),
            self._audit("createIntent", caller, attempt=key)], **folded)
        return {"attempt": key, "sendCommandId": send_command, "tag": "vr-op=" + token}

    def _billing_ok(self, item, payload):
        """Step-1c M4 / step-1d H1: the current spec must be the approved one, and the exact bytes
        must be a strict JSON object with only allowed keys and every billing value exact."""
        spec = self.shapes.get(item["shape"])
        if spec is None or spec_digest(spec) is None or spec_digest(spec) != item.get("specDigest") \
                or spec["endpoint"] != item["endpoint"]:
            return "spec_changed"
        try:
            body = _strict_json(payload)
        except (ValueError, UnicodeDecodeError, TypeError):
            return "payload_malformed"
        if not set(body) <= set(spec["allowed"]):
            return "payload_unknown_field"
        if any(not _typed(v, spec["allowed"][k]) for k, v in body.items()):
            return "payload_field_type"
        if any(body.get(k) != v for k, v in spec["billing"].items()):
            return "billing_mismatch"
        return None

    def mark_sending(self, caller, *, attempt_key, command_id, payload):
        """``payload``: the exact request bytes the worker will POST (it sends these bytes)."""
        if not isinstance(payload, (bytes, bytearray)):
            raise LedgerRefused("payload_bytes_required")
        payload_digest = sha256(payload).hexdigest()
        """§4.2: the last check. The single-use authorization is returned only to the committing
        call. A replay returns state only, and only to the same identity AND execution."""
        acct = self._begin()
        h = self._hash("markSending", attempt_key, payload_digest)
        prior = self._get("cmd:" + command_id)
        if prior is not None:
            if prior["callerOid"] != caller.oid or prior["executionId"] != (caller.execution_id or "") \
                    or prior["attempt"] != attempt_key:
                raise LedgerRefused("command_owner_mismatch")
            if prior["payloadHash"] not in (h, "abandoned"):
                raise LedgerRefused("command_payload_mismatch")
            return json.loads(prior["result"])
        att, lane = self._own_attempt(caller, attempt_key)
        if command_id != att["sendCommandId"]:
            raise LedgerRefused("command_not_issued")
        if att["state"] != CREATED:
            raise LedgerRefused("attempt_not_created")
        item = self._must(att["item"], "item_missing")
        approval = self._must("approval:" + item["approval"], "approval_missing")
        cur, folded = self._state(acct)
        price = self._price(cur, item["shape"], PRICE_FRESH_SEND, spec=item.get("specDigest"))
        reason = None
        if cur.get("dispatchStopped") is True:
            reason = "dispatch_stopped"
        elif approval["state"] != "active" or item["state"] != ADMITTED or item.get("activeAttempt") != attempt_key:
            reason = "approval_inactive"
        elif _utc(approval["cutoff"]) <= self.clock():
            reason = "cutoff_passed"
        elif lane.get("inflight"):
            reason = "lane_inflight"

        elif self._get(self._shot_guard(item)) is not None:
            reason = "shot_already_sent"
        elif not hmac.compare_digest(payload_digest, item["digest"]):
            reason = "payload_mismatch"
        elif (bad := self._billing_ok(item, payload)) is not None:
            reason = bad
        elif not self._ready(cur):
            reason = "not_ready"
        elif price is None:
            reason = "price_stale"
        elif (price["unit"] != item["unit"] or price["unitPrice"] != item["unitPrice"]
              or shot_bound_nano(item["units"], price["unitPrice"], price["estimateNano"])
              > _n(item["maxChargeNano"])):
            reason = "price_changed"
        elif self._capacity(cur) < 0:
            reason = "insufficient_capacity"
        cmd_fields = dict(callerOid=caller.oid, executionId=caller.execution_id, attempt=attempt_key,
                          payloadHash=h, command="markSending")
        if reason is not None:
            result = {"state": ABORTED, "reason": reason}
            ops = [self._upd(att, state=ABORTED, reason=reason),
                   self._new("cmd:" + command_id, result=json.dumps(result), **cmd_fields),
                   self._audit("markSending", caller, attempt=attempt_key, refused=reason)]
            if reason == "price_changed":
                ops.append(self._upd(item, state=PAUSED_PRICE))
            self._finish(acct, ops, **folded)
            return result
        nonce = secrets.token_hex(16)
        stored = {"state": SENDING, "authorizationIssued": True}
        self._finish(acct, [
            self._upd(att, state=SENDING, sendingAt=_iso(self.clock())),
            self._upd(item, sent=True),
            self._upd(lane, inflight=attempt_key),
            self._new(self._shot_guard(item), attempt=attempt_key, approval=item["approval"]),
            self._new("cmd:" + command_id, result=json.dumps(stored), **cmd_fields),
            self._audit("markSending", caller, attempt=attempt_key)], **folded)
        return {**stored, "authorization": {"attempt": attempt_key, "executionId": caller.execution_id,
                                            "nonce": nonce, "ttlSeconds": AUTH_TTL_SECONDS,
                                            "endpoint": item["endpoint"], "payloadDigest": payload_digest}}

    def _leave_sending(self, acct, att, lane, caller, command, **att_changes):
        """sending -> submitted | unknown | burned, freeing the lane slot in the same batch."""
        ops = [self._upd(att, **att_changes), self._audit(command, caller, attempt=att["RowKey"])]
        if lane is not None and lane.get("inflight") == att["RowKey"]:
            ops.append(self._upd(lane, inflight=""))
        return ops

    def abandon_attempt(self, caller, *, attempt_key):
        """§4.3: a lost markSending reply. Only the original execution, only its issued command.
        Tombstone first; if the original committed, the attempt is burned, never unsent."""
        acct = self._begin()
        att, lane = self._own_attempt(caller, attempt_key)
        command_id = att["sendCommandId"]
        if att["state"] == CREATED and self._get("cmd:" + command_id) is None:
            self._finish(acct, [
                self._new("cmd:" + command_id, callerOid=caller.oid, executionId=caller.execution_id,
                          attempt=attempt_key, payloadHash="abandoned", command="markSending",
                          result=json.dumps({"state": ABORTED, "reason": "abandoned"})),
                self._upd(att, state=ABORTED, reason="abandoned"),
                self._audit("abandonAttempt", caller, attempt=attempt_key)])
            return {"state": ABORTED}
        if att["state"] == SENDING:
            self._finish(acct, self._leave_sending(acct, att, lane, caller, "abandonAttempt",
                                                   state=BURNED, reason="reply_lost"))
            return {"state": BURNED}
        return {"state": att["state"]}

    def burn_authorization(self, caller, *, attempt_key):
        acct = self._begin()
        att, lane = self._own_attempt(caller, attempt_key)
        if att["state"] != SENDING:
            raise LedgerRefused("attempt_not_sending")
        self._finish(acct, self._leave_sending(acct, att, lane, caller, "burnAuthorization",
                                               state=BURNED, reason="authorization_unused"))

    def record_send_result(self, caller, *, attempt_key, request_id):
        acct = self._begin()
        att, lane = self._own_attempt(caller, attempt_key)
        if att["state"] != SENDING:
            raise LedgerRefused("attempt_not_sending")
        item = self._must(att["item"], "item_missing")
        ops = self._leave_sending(acct, att, lane, caller, "recordSendResult", state=SUBMITTED, requestId=request_id)
        ops, changes = self._bind_requests(acct, item, att, [request_id], ops)
        self._finish(acct, ops, **changes)

    def record_unknown(self, caller, *, attempt_key):
        acct = self._begin()
        att, lane = self._own_attempt(caller, attempt_key)
        if att["state"] != SENDING:
            raise LedgerRefused("attempt_not_sending")
        item = self._must(att["item"], "item_missing")
        ops = self._leave_sending(acct, att, lane, caller, "recordUnknown", state=UNKNOWN, reason="no_response")
        ops, changes = self._settle_item(acct, item, ops, {})
        self._finish(acct, ops, **changes)

    def abort_stale_unsent(self, caller, *, attempt_key):
        """Recovery rule: a different execution of the lane, after the original's lease ended,
        may abort a ``created`` attempt (provably unsent: nothing POSTs outside ``sending``)."""
        acct = self._begin()
        att = self._must(attempt_key, "attempt_missing")
        lane = self._lane_held(caller, att["lane"])
        if att["state"] != CREATED:
            raise LedgerRefused("attempt_not_created")
        if att["executionId"] == caller.execution_id:
            raise LedgerRefused("own_attempt")
        if int(att["laneEpoch"]) >= int(lane["epoch"]):
            raise LedgerRefused("original_lease_current")
        self._finish(acct, [self._new("cmd:" + att["sendCommandId"], callerOid=caller.oid,
                                      executionId=caller.execution_id, attempt=attempt_key,
                                      payloadHash="abandoned", command="markSending",
                                      result=json.dumps({"state": ABORTED, "reason": "stale"})),
                            self._upd(att, state=ABORTED, reason="stale"),
                            self._audit("abortStaleUnsent", caller, attempt=attempt_key)])

    def expire_sending(self, caller, *, attempt_key):
        """Settle role recovery: a worker lost in ``sending``; once its lane lease ended -> unknown."""
        self._role(caller, ROLE_SETTLE)
        acct = self._begin()
        att = self._must(attempt_key, "attempt_missing")
        lane = self._must("lane:" + att["lane"], "lane_missing")
        if att["state"] != SENDING:
            raise LedgerRefused("attempt_not_sending")
        if lane.get("executionId") == att["executionId"] and _utc(lane["expiresAt"]) > self.clock():
            raise LedgerRefused("lane_still_held")
        item = self._must(att["item"], "item_missing")
        ops = self._leave_sending(acct, att, lane, caller, "expireSending", state=UNKNOWN, reason="worker_lost")
        ops, changes = self._settle_item(acct, item, ops, {})
        self._finish(acct, ops, **changes)

    # ------------------------------------------------------------------ settlement (P1, P10, P12)
    def _debits(self, item, staged=()):
        """P1 / step-1c review H2: per request ID, the union of valid billing rows (approved
        endpoint, account, environment, integer cost >= 0), never below the largest value already
        recorded for that request. Invalid rows (negative, malformed, wrong endpoint) never count;
        they are returned as anomalies and quarantined as a conflict."""
        stored = json.loads(item.get("debits", "{}"))
        out, anomalies = {}, []
        rows = [r for r in self._evidence("bill", staged)
                if r.get("accountFp") == self.account and r.get("env") == self.env]
        for rid in json.loads(item.get("requests", "[]")):
            seen = {}
            for r in rows:
                if r.get("request_id") != rid:
                    continue
                cost = bill_amount(r)
                if r.get("endpoint_id") != item["endpoint"] or cost is None:
                    anomalies.append(r["key"])
                    continue
                seen[r["key"]] = cost
            out[rid] = max(sum(seen.values()), int(stored.get(rid, 0)))
        return out, sorted(set(anomalies))

    def _obligation(self, item, debits):
        """P10/P12: one full maximum per distinct request (or one implicit request) at least."""
        if item.get("sent") is not True:
            return _n(item["maxChargeNano"]) if item["state"] in (ADMITTED, PAUSED_PRICE) else 0
        mx = _n(item["maxChargeNano"])
        reqs = json.loads(item.get("requests", "[]"))
        if not reqs:
            return mx
        return sum(max(mx, debits.get(r, 0)) for r in reqs)

    def _settle_item(self, acct, item, ops, item_changes, *, close=False, staged=()):
        """Recompute one item's posted debit and hold; return (ops, account changes).

        Open item: posted = sum of observed debits (by delta); hold = obligation - posted.
        Closed (or closing) item: posted = max(posted, obligation); hold = 0.
        Latch both stops on an over-maximum debit, or on any increase after closure."""
        merged = dict(item)
        merged.update(item_changes)
        debits, anomalies = self._debits(merged, staged)
        known_anomalies = json.loads(item.get("anomalies", "[]"))
        if set(anomalies) - set(known_anomalies):
            item_changes = dict(item_changes, anomalies=json.dumps(sorted(set(anomalies) | set(known_anomalies))),
                                conflict=True,
                                conflictVersion=int(merged.get("conflictVersion", 0)) + 1)
            merged.update(item_changes)
        obligation = self._obligation(merged, debits)
        applied, hold = _n(item["appliedDebitNano"]), _n(item["holdNano"])
        closed = merged["state"] in CLOSED
        was_closed = item["state"] in CLOSED
        mx = _n(item["maxChargeNano"])
        if closed or close:
            new_applied, new_hold = max(applied, obligation), 0
        else:
            new_applied = max(applied, sum(debits.values()))
            new_hold = max(obligation - new_applied, 0)
        # Step-1e M1: latch only on NEW evidence, so a repeated read of a historical charge never
        # re-stops a resumed account, and every new event advances the stop version even while
        # already stopped. Closing a job normally is not an event.
        stored = json.loads(item.get("debits", "{}"))
        over_new = any(d > mx and d > int(stored.get(r, 0)) for r, d in debits.items())
        closed_increase = was_closed and new_applied > applied
        conflict_new = int(merged.get("conflictVersion", 0)) != int(item.get("conflictVersion", 0))
        latch = over_new or closed_increase or conflict_new
        acct_changes = {}
        acct_changes["postedNano"] = str(_n(acct["postedNano"]) + new_applied - applied)
        acct_changes["exposureNano"] = str(_n(acct["exposureNano"]) - hold + new_hold)
        if latch:
            acct_changes.update(admissionStopped=True, dispatchStopped=True, safetyEvent=True)
        merged_changes = dict(item_changes, appliedDebitNano=str(new_applied), holdNano=str(new_hold),
                              debits=json.dumps(debits, sort_keys=True))
        ops = list(ops) + [self._upd(item, **merged_changes)]
        return ops, acct_changes

    def _bind_requests(self, acct, item, att, request_ids, ops, *, staged=(), batch_binds=None):
        """Bind each new request ID to this item (create-only). A request already bound to a
        different item, or more than one ID per item, is a conflict (P12), never swallowed. Any
        new evidence on a conflicted item bumps ``conflictVersion``, so an earlier owner
        resolution no longer covers it (step-1c review H1)."""
        known = json.loads(item.get("requests", "[]"))
        rejected = json.loads(item.get("rejectedRequests", "[]"))
        new = [r for r in sorted(set(request_ids)) if r not in known and r not in rejected]
        conflict = item.get("conflict") is True
        changed = False
        batch_binds = {} if batch_binds is None else batch_binds
        for rid in new:
            bound = self._get("reqbind:" + rid)
            owner = bound["item"] if bound is not None else batch_binds.get(rid)
            if owner is not None and owner != item["RowKey"]:
                # bound to another item, already or earlier in this same batch (step-1h High 2)
                conflict, changed = True, True
                rejected.append(rid)
                continue
            if owner is None:
                ops = list(ops) + [self._new("reqbind:" + rid, item=item["RowKey"], attempt=att["RowKey"])]
                batch_binds[rid] = item["RowKey"]
            known.append(rid)
            changed = True
        if len(known) > 1:
            conflict = True
        changes = {"requests": json.dumps(sorted(known)), "rejectedRequests": json.dumps(sorted(rejected)),
                   "conflict": conflict}
        if conflict and changed:
            changes["conflictVersion"] = int(item.get("conflictVersion", 0)) + 1
        if len(known) == 1 and not item.get("requestId"):
            changes["requestId"] = known[0]
        ops, acct_changes = self._settle_item(acct, item, ops, changes, staged=staged)
        return ops, acct_changes

    MAX_RELEASE_ROWS = 90

    def release_credited_holds(self, caller, *, request_id):
        """Step-1l M: binding a request keeps its provisional holds (conservative: a credited row is
        then counted twice until released). This bounded, idempotent command releases, by exact
        source row, only ordinary holds whose billing row is now credited to the request's bound
        item. Manual (owner-entered) holds live in another namespace and are never released here.
        Returns how many remain, so settlement repeats it until zero (safe after a lost reply)."""
        self._role(caller, ROLE_SETTLE)
        acct = self._begin()
        bound = self._get("reqbind:" + request_id)
        if bound is None:
            return {"released": 0, "remaining": 0}
        item = self._must(bound["item"], "item_missing")
        candidates = []
        for prov in self._rows("prov:"):
            if prov.get("requestId") != request_id or _n(prov["amountNano"]) <= 0:
                continue
            bill = self._get(prov.get("sourceBill", ""))
            if (bill is not None and bill.get("request_id") == request_id
                    and prov["RowKey"] == "prov:" + bill["key"]
                    and bill.get("endpoint_id") == item["endpoint"] and bill_amount(bill) is not None
                    and bill.get("accountFp") == self.account and bill.get("env") == self.env):
                candidates.append(prov)
        chunk = sorted(candidates, key=lambda r: r["RowKey"])[:self.MAX_RELEASE_ROWS]
        if not chunk:
            return {"released": 0, "remaining": 0}
        released = sum(_n(p["amountNano"]) for p in chunk)
        ops = [self._upd(p, amountNano="0", creditedTo=item["RowKey"]) for p in chunk]
        ops.append(self._audit("releaseCreditedHolds", caller, request=request_id, rows=len(chunk)))
        self._finish(acct, ops, unmatchedNano=str(_n(acct.get("unmatchedNano", "0")) - released))
        return {"released": released, "remaining": len(candidates) - len(chunk)}

    def pending_release_work(self, caller):
        """Step-1m review: the restart-safe sweep. Read-only. Every request ID that is bound to an item
        and still has an ordinary provisional hold whose exact source bill is credited to that item,
        found from durable ledger rows alone (no in-memory work list), including requests bound by
        record_send_result. Settlement calls it on every start and every tick, then runs
        release_credited_holds for each ID until ``remaining`` is 0. An empty result means no
        eligible releases; disputed and manual holds are never in it and stay held."""
        self._role(caller, ROLE_SETTLE)
        out = set()
        for prov in self._rows("prov:"):
            rid = prov.get("requestId")
            if _n(prov["amountNano"]) <= 0 or rid in out:
                continue
            bound = self._get("reqbind:" + rid)
            bill = self._get(prov.get("sourceBill", ""))
            item = self._get(bound["item"]) if bound is not None else None
            if (item is not None and bill is not None and bill.get("request_id") == rid
                    and prov["RowKey"] == "prov:" + bill["key"] and bill.get("endpoint_id") == item["endpoint"]
                    and bill_amount(bill) is not None):
                out.add(rid)
        return sorted(out)

    def pending_expiry_work(self, caller):
        """Step-2e review: the restart-safe discovery of abandoned sends. Read-only. Every attempt
        still in ``sending`` whose sender no longer holds a live lease on its lane (the lane's
        execution differs, or the lease has ended): exactly the attempts ``expire_sending`` will
        accept. Settlement calls it on every start and tick and expires each one, so a worker that
        disappears mid-send never leaves its lane blocked (lane_inflight) or its outcome open."""
        self._role(caller, ROLE_SETTLE)
        now, out = self.clock(), []
        for att in self._rows("attempt:"):
            if att.get("state") != SENDING:
                continue
            lane = self._get("lane:" + att["lane"]) or {}
            if not (lane.get("executionId") == att["executionId"] and lane.get("expiresAt")
                    and _utc(lane["expiresAt"]) > now):
                out.append(att["RowKey"])
        return sorted(out)

    def pending_items(self, caller, *, lane, after=None, limit=PENDING_PAGE):
        """Step 3j: the lane worker's work list, from durable ledger rows alone. Read-only.

        Items of ``lane`` that are admitted, never sent, and whose approval is still active, in
        RowKey order, strictly after ``after``, at most ``limit``. ``next`` is the last key returned
        when more remain, else None. Only the lane's own Dispatch role may ask. The payload table is
        then looked up by key only, so stale payload rows can never hide work (step-3h3 gate)."""
        if lane not in LANES or ROLE_DISPATCH.get(lane) != caller.role:
            raise LedgerRefused("role_denied")
        if not (type(limit) is int and 1 <= limit <= PENDING_PAGE):
            raise LedgerRefused("invalid_request")
        if after is not None and not (type(after) is str and after.startswith("item:")):
            raise LedgerRefused("invalid_request")
        active = {a["RowKey"][len("approval:"):] for a in self._rows("approval:") if a.get("state") == "active"}
        keys = sorted(r["RowKey"] for r in self._rows("item:")
                      if r.get("lane") == lane and r.get("state") == ADMITTED and r.get("sent") is not True
                      and r.get("approval") in active and (after is None or r["RowKey"] > after))
        page = keys[:limit]
        return {"items": page, "next": page[-1] if len(keys) > limit else None}

    def _tagged_ids(self, att, item, rows=None):
        floor = _utc(att["sendingAt"]) - timedelta(minutes=1)
        rows = self._evidence("tag") if rows is None else rows
        return [r["request_id"] for r in rows
                if r.get("token") == att["tagToken"] and r.get("accountFp") == self.account
                and r.get("env") == self.env and r.get("endpoint_id") == item["endpoint"]
                and r.get("readComplete") is True and _utc(r["timestamp"]) >= floor]

    def reconcile_job(self, caller, token, *, approval_id, amounts):
        """P10: owner closes a finished job. Every sent item posts its full obligation; dashboard
        ``amounts`` ({request_id: nano}) are recorded for the audit only. Idempotent per job."""
        acct = self._begin()
        approval = self._must("approval:" + approval_id, "approval_missing")
        values = {"amounts": {k: str(v) for k, v in sorted(amounts.items())}}
        uti = self._owner(caller, token, "reconcileJob", ["approval:" + approval_id], values)
        if approval["state"] == "reconciled":
            return {"state": "reconciled"}
        items = sorted((r for r in self._rows("item:") if r["approval"] == approval_id), key=lambda r: r["RowKey"])
        attempts = [a for a in self._rows("attempt:") if a["approval"] == approval_id]
        if [a for a in attempts if a["state"] in (CREATED, SENDING)]:
            raise LedgerRefused("job_still_running")
        ops = uti + [self._upd(approval, state="reconciled")]
        working = dict(acct)
        for item in items:
            if item["state"] in CLOSED + (RELEASED,):
                continue
            if item.get("sent") is not True:
                hold = _n(item["holdNano"])
                ops.append(self._upd(item, state=RELEASED, holdNano="0"))
                working["exposureNano"] = str(_n(working["exposureNano"]) - hold)
                continue
            state = FINAL if json.loads(item.get("requests", "[]")) and item.get("conflict") is not True \
                else UNRESOLVED
            ops, changes = self._settle_item(working, item, ops, {"state": state}, close=True)
            working.update(changes)
        ops.append(self._audit("reconcileJob", caller, approval=approval_id, uti=token.uti, amounts=values))
        account_changes = {k: working[k] for k in ("postedNano", "exposureNano") if working[k] != acct[k]}
        if working.get("safetyEvent") is True:
            account_changes.update(admissionStopped=True, dispatchStopped=True, safetyEvent=True)
        self._finish(acct, ops, **account_changes)
        return {"postedNano": int(working["postedNano"]), "exposureNano": int(working["exposureNano"])}

    # ------------------------------------------------------------------ sweep (§7.1)
    def sweep(self, caller, *, item_key):
        self._role(caller, ROLE_SETTLE)
        acct = self._begin()
        item = self._must(item_key, "item_missing")
        approval = self._must("approval:" + item["approval"], "approval_missing")
        if item["state"] not in (ADMITTED, PAUSED_PRICE) or item.get("sent") is True:
            raise LedgerRefused("not_sweepable")
        if any(a["state"] != ABORTED for a in self._rows("attempt:") if a["item"] == item_key):
            raise LedgerRefused("not_sweepable")
        if approval["state"] != "cancelled" and _utc(approval["cutoff"]) > self.clock():
            raise LedgerRefused("not_sweepable")
        hold = _n(item["holdNano"])
        self._finish(acct, [self._upd(item, state=RELEASED, holdNano="0"),
                            self._audit("sweep", caller, item=item_key, released=hold)],
                     exposureNano=str(_n(acct["exposureNano"]) - hold))
        return {"releasedNano": hold}


def _capacity_view(ledger):
    """Read-only account summary for the writer service's /v1/read/account (no command, no write)."""
    acct = ledger.account_row()
    cur, _ = ledger._state(acct)
    return {
        "capacityNano": str(ledger._capacity(cur)), "baselineSet": cur.get("baselineSet") is True,
        "ready": ledger._ready(cur), "postedNano": cur["postedNano"], "exposureNano": cur["exposureNano"],
        "unmatchedNano": cur.get("unmatchedNano", "0"), "reserveNano": str(ledger.reserve),
        "admissionStopped": cur.get("admissionStopped") is True,
        "dispatchStopped": cur.get("dispatchStopped") is True,
        "stopVersion": int(cur.get("stopVersion", 0)), "collectorEpoch": int(cur.get("collectorEpoch", 0)),
        # step-2d review: narrow receipt fields for owner commands' read-back
        "cutover": ({"inventoryDigest": cutover.get("inventory"), "legacyExposureNano": cutover.get("legacyExposureNano")}
                    if (cutover := ledger._get("cutover")) is not None else None),
        "openBillAnomalies": len([r for r in ledger._rows("billanomaly:") if r.get("resolved") is not True]),
        "openConflicts": len(ledger._open_conflicts()),
    }
