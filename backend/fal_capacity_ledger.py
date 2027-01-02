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

from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING
from hashlib import sha256
import hmac
import re
import json
import secrets
import uuid

from azure.core import MatchConditions
from azure.core.exceptions import AzureError, HttpResponseError, ResourceNotFoundError
from azure.data.tables import UpdateMode

NANO_PER_USD = 10**9
DEFAULT_RESERVE_NANO = 2 * NANO_PER_USD
BALANCE_FRESH = timedelta(minutes=10)
# 5.3.1: how long a new charge is taken off again, because Fal's balance may not show it yet. Fal promises no limit.
# Scott accepted the risk of a later one on 2026-12-29, over holding every charge until the balance is seen to drop.
BALANCE_LAG = timedelta(minutes=10)
FAL_REFUSED = frozenset({401, 402, 403})     # Fal did not take the request: locked or empty account, or the key
PRICE_FRESH_INTENT = timedelta(minutes=10)
PRICE_FRESH_SEND = timedelta(minutes=2)
COMMIT_MARGIN = timedelta(seconds=10)            # 5.5 (R248), with cards: an approval's own write may take this long
SEND_MARGIN = timedelta(seconds=5)               # and a send right ends at least this long before its price basis does
QUIET_FINAL_READING = timedelta(minutes=2)
AUTH_TTL_SECONDS = 20
LANE_LEASE = timedelta(minutes=10)
# 12-22: Entra ID back-dates an access token's iat by about 5 minutes (clock-skew allowance; the first live
# owner confirmation was refused as stale for that reason). 10 minutes from iat = about 5 minutes from issue.
# Replay stays impossible: every owner token is single use (uti) and bound to its confirmation hash.
OWNER_TOKEN_MAX_AGE = timedelta(minutes=10)
COMMIT_CLOCK_SKEW = timedelta(seconds=5)         # 5.5 (R248): how far the storage's clock may be behind the writer's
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
ROLE_ADOPT_LONG = "Ledger.AdoptLong"          # v3: the long-video adopter (reads + record_archive only)
EVIDENCE_KINDS = ("obs", "bill", "tag", "quiet", "reqterm", "corr", "recon", "keys", "tick")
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
    # v3 / B1: one row of Fal's documented request list (models/requests/by-endpoint) for a request
    # that has ended: request ID, endpoint, ended_at (non-empty) and the numeric status_code. Fal's
    # feed carries no tag and no status words; a tag-to-ID join comes only from "tag" evidence.
    "reqterm": {"request_id": str, "accountFp": str, "env": str, "endpoint_id": str, "ended_at": str,
                "status_code": int, "readComplete": bool},
    # v3 §10.1: freeze-scoped corroboration (exposure since team creation; observation since freeze)
    "corr": {"scopeKey": str, "freezeId": str, "epoch": int, "gen": int, "scanType": str, "readStatus": str,
             "count": int, "windowStart": str, "windowEnd": str, "accountFp": str, "env": str},
    # v3 §§10.2-10.5 / B3: post-baseline reconciliation, one row per fully read generation
    # The collector lists the request IDs it read (request list and billed events, both JSON arrays);
    # the WRITER decides which are unmatched (not bound to a ledger item), never the collector.
    "recon": {"epoch": int, "gen": int, "windowStart": str, "windowEnd": str, "readStatus": str,
              "requestIds": str, "billedIds": str, "accountFp": str, "env": str},
    # v3 build H4: the team's key list as Fal reports it, during a freeze (fingerprints only)
    "keys": {"freezeId": str, "epoch": int, "gen": int, "teamFp": str, "keys": str, "readStatus": str,
             "accountFp": str, "env": str},
    # re-review 4 (general H1 close): the last row of a collector tick. It can commit only if every
    # earlier batch of that tick committed (the collector halts on any refused or faulted batch).
    "tick": {"epoch": int, "gen": int, "tagsRead": bool, "tagWindowStart": str, "tagWindowEnd": str,
             "accountFp": str, "env": str},
}
# Step-1h M4 / step-1i H1: worst case per published row is one evidence create, one item update,
# one request-binding create and one provisional-hold row create or update (4 ops), plus the account update
# and one audit row: 4 x 20 + 2 = 82,
# inside the 100-operation entity-group limit. The collector publishes at most 20 rows per batch;
# a refused batch changes nothing, and the collector retries it in smaller chunks in order
# without ever skipping past it (evidence keys are create-only, so a retry is idempotent).
MAX_EVIDENCE_ROWS = 20
# 5.5 (R246): lasting coverage. Fal answers for at most 90 days, so what it said is kept here: one create-only row for
# each request, bill and tagged bill, and for each of the three lists how far it is covered without a gap.
COVERAGE_FEEDS = ("bill", "req", "tag")
COVERAGE_NOT_READ = ("failed", "unusable", "dense")      # a read that brought no facts: no answer, one that cannot be used, one that is too large
COVERAGE_PART = {"bill": 84, "req": 42, "tag": 84}       # facts in one part; a request may also write its end: 2 x 42 rows
COVERAGE_MAX_PARTS = 400
COVERAGE_WINDOW = 200                        # facts in one piece of history; more: a smaller piece
COVERAGE_AGAIN = {"bill": 160, "req": 80, "tag": 160}      # known facts in a piece that is read again: less than one page of Fal's
COVERAGE_STEP_FIRST, COVERAGE_STEP_MIN, COVERAGE_STEP_MAX = 86400, 60, 8 * 86400        # seconds of history in one piece
COVERAGE_OVERLAP = timedelta(hours=2)        # a list is settled only so long after its time: until then it is read again
COVERAGE_LIVE = timedelta(hours=3)           # behind by more than this: history is read in pieces
COVERAGE_ASKABLE = timedelta(days=89)        # older than this Fal cannot be asked again
COVERAGE_AGAIN_UNTIL = timedelta(days=89, hours=22)     # a round begins at 89 days; what failed there is asked for again until here: Fal answers for 90
COVERAGE_LAST_ASKED = COVERAGE_AGAIN_UNTIL + timedelta(minutes=45)      # the rest of a gap whose beginning is out of reach still has time to be read
COVERAGE_SWEEP_MAX_AGE = timedelta(days=3)   # every piece Fal can still show was read again within this time
COVERAGE_LIST_LAG = timedelta(minutes=10)    # a request just sent may not be in Fal's list yet
COVERAGE_MOVED = ("coveredTo", "settledTo", "sweepTo", "sweptAt", "sweptTo", "roundAt", "history", "models", "need", "needRun", "round", "roundFrom", "start")      # goes back if its run did not end
COVERAGE_ISSUE_ROWS = 5                      # rows for one part of a read: some 4,000 facts, more than any read can hold
COVERAGE_SEND_SPREAD = timedelta(minutes=10)  # how far Fal's time of a request may be from the moment we sent it
COVERAGE_ISSUE_TEXTS = 10                    # texts of 30,000 characters in one row of disputed facts: some 800 facts
COVERAGE_SHOWN = 300                         # disputed facts one read in parts can settle; the next one settles more
COVERAGE_UNDER_WAY = timedelta(seconds=90)   # longer than one run may take: a read in parts older than this did not finish
COVERAGE_OLD_LIST = 200                      # IDs up to which one run can still read the old list of every ID as well
COVERAGE_HISTORY_EVERY = timedelta(minutes=5)    # how often the comparison with the older record is tried until it is whole
FACT_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{9}Z")
MAX_BILL_NANO = 1000 * NANO_PER_USD   # a single request's billing row above this is untrusted
MAX_EVIDENCE_STR = 4096
# 5.4.1: three fields grow with use and have their own room; every other field keeps the bound above. A collector
# run travels in one batch, so one text over its bound refused the run's balance, bills and tick as well.
# Request IDs: 40 characters each, 800 of them (before: 102). Prices: about 170 a shape, some 90 shapes (before: 23);
# the account row keeps each price with more fields, so this bound is lower. Azure Tables holds 32,768 characters in
# one text. This is room, not a cure: the collector still reads every ID since the baseline on every run.
MAX_EVIDENCE_STR_BY_FIELD = {"recon": {"requestIds": 32_000, "billedIds": 32_000}, "obs": {"prices": 16_000}}
# The account row's own price list is built from many runs, so the bound of one run does not bound it.
MAX_ACCOUNT_PRICES = 32_000
MAX_PRICE_TEXT = 40             # characters of one stored unit price; a longer text is not a price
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



# ----------------------------------------------------------------------------- v3 wire helpers
SHA256_RE = re.compile(r"[0-9a-f]{64}")
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
SEGMENT_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
ATTEST_EVIDENCE_MAX_AGE = timedelta(minutes=10)   # R184.ATT-WINDOW: time to Preview and Confirm after attesting
ATTEST_EVIDENCE_MAX_GENS = 15                       # at the 1-minute collector cadence, with slack
ACTIVATION_MARGIN = timedelta(hours=1)
APPROVAL_CLOSED = ("complete", "cancelled", "reconciled")
# 5.3 -----------------------------------------------------------------------------------------------
FINAL_DISCOVERY = timedelta(days=14)                 # a closed plan without a final receipt is retried this long
FINAL_PAGE = 10
FINAL_BACKOFF = (timedelta(minutes=4), timedelta(minutes=14), timedelta(hours=1), timedelta(hours=6), timedelta(hours=24))
BUILDS_PAGE = 50
UNARCHIVED_GRACE = timedelta(hours=2)                # after the cutoff, a paid clip nobody could archive ends the plan
ETAG_RE = re.compile(r'"[!#-~]{1,100}"')
# Owner decision D1 (2026-12-28): a lost send may be settled as never received, but only on the provider's own
# complete records covering at least this long after it, from two complete reads at least an hour apart.
ABSENCE_WINDOW = timedelta(hours=24)
ABSENCE_READ_GAP = timedelta(hours=1)
ABSENCE_READ_MAX_AGE = timedelta(minutes=10)


def endpoint_parts(endpoint):
    """``<owner>/<app>[/<path...>]`` with strict segments, else None (contract §8)."""
    if type(endpoint) is not str:
        return None
    parts = endpoint.split("/")
    if len(parts) < 2 or not all(SEGMENT_RE.fullmatch(p) for p in parts):
        return None
    return parts


def canonical_locators(endpoint, request_id):
    """The writer-built status and response URLs (contract §8): the app base without sub-path."""
    parts = endpoint_parts(endpoint)
    if parts is None or type(request_id) is not str or not UUID_RE.fullmatch(request_id):
        return None
    base = f"https://queue.fal.run/{parts[0]}/{parts[1]}/requests/{request_id}"
    return base + "/status", base


def archive_path(project, approval_id, position, bind_id):
    """The one blob path an archive receipt may name (contract §9.2)."""
    return f"long-videos/{project}/{approval_id}/shots/{position:03d}/{bind_id}.mp4"


def final_path(project, approval_id):
    """5.3: the one private Blob path of an approval's finished video."""
    return f"long-videos/{project}/{approval_id}/final.mp4"


def item_index(item_key):
    return int(item_key.rsplit(":", 1)[1])


def _canon_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def request_digest(command, args):
    """§7: sha256 of the canonical {command, args} without the operation ID."""
    return sha256(_canon_json({"command": command, "args": args}).encode()).hexdigest()


# v3 / B4: every owner command's exact confirmation inputs. ``_owner`` refuses to run with any other
# key set, and the published contract's ``ownerConfirm`` must equal this table (contract test).
# ``v2Values`` is the pre-v3 set, used only by a ledger built without the pilot rules.
OWNER_CONFIRM = {
    "approve": {"values": sorted(["cutoff", "endpoint", "freshRender", "lane", "maxChargeNano", "project",
                                  "quoteDigest", "quoteExpiresAt", "shots"]),
                # 5.5 (R248): only from a writer that has price cards; the same inputs and the prices behind them
                "cardValues": sorted(["cutoff", "endpoint", "freshRender", "lane", "maxChargeNano", "prices", "project",
                                      "quoteDigest", "quoteExpiresAt", "shots"]),
                "v2Values": sorted(["cutoff", "freshRender", "lane", "maxChargeNano", "project", "shots"])},
    "quietPeriodStart": {"values": ["balanceNano", "freezeId"], "v2Values": ["balanceNano"]},
    "reconcileJob": {"values": ["amounts"]},
    "recordCutover": {"values": ["complete", "inventory", "legacyExposureNano"]},
    "resolveBillAnomaly": {"values": ["amountNano", "requestId", "row"]},
    "resolveConflict": {"values": ["anomalies", "conflictVersion", "rejectedRequests", "requests"]},
    "resume": {"values": ["activationId", "challengeId", "evidenceDigest", "stopVersion"],
               "v2Values": ["stopVersion"]},
    "recordPilotScope": {"values": ["scope"]},
    "recordRenderPolicy": {"values": ["approvedRender", "currentPolicyDigest", "stopVersion"]},
    "freezeForBaseline": {"values": ["cutoverDigest", "scopeKey"]},
    "cancelFreeze": {"values": ["freezeId"]},
    "activationChallenge": {"values": ["activationId", "baselineId", "purpose", "stopVersion"]},
    "recordActivation": {"values": ["approvedPolicyDigest", "balanceNano", "evidenceDigest", "obsGen", "policyDigest",
                                    "renderDigest", "replaces"]},
    "acceptKeyPolicy": {"values": ["approvedRender", "currentPolicyDigest", "rollback", "statement"]},
    "revokeActivation": {"values": ["activationId", "stopVersion"]},
}

from r184_observability import REPLAYED, emit as _diag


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


def _fact_time(t):
    """The fixed-width text of a time, as it stands in a fact's key: its order is the order of time."""
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "000Z"


def _fact_at(text):
    return datetime.fromisoformat(text[:26] + "+00:00")


def fact_digest(fact):
    return sha256(json.dumps(fact, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


def _lines_digest(lines):
    return sha256("\n".join(lines).encode()).hexdigest()


def coverage_digest(facts):
    """The identity of one complete list: every fact, whole, in order."""
    return _lines_digest([f[0] + ":" + f[1] + " " + fact_digest(f) for f in facts])


def coverage_scope(endpoints):
    """What was asked: these three lists, and requests of these models."""
    return sha256(json.dumps([list(COVERAGE_FEEDS), sorted(endpoints)]).encode()).hexdigest()


def _n(value):
    v = int(value)
    if v < 0:
        raise ValueError("negative amount")
    return v


def shot_bound_nano(units, unit_price, estimate_nano):
    """Design §3.2 / P5: the larger of list price x units and the account estimate, rounded up."""
    listed = (Decimal(str(units)) * Decimal(str(unit_price)) * NANO_PER_USD).to_integral_value(ROUND_CEILING)
    return max(int(listed), int(estimate_nano))


# 12-26: the only Fal models an owner may ever approve for a render key. Reference-to-video is here so the
# same key can serve it later; it has no ledger shape yet, so nothing can be sent to it.
# every (endpoint, seconds) that release 5.3.1 can read, settle and list
SHAPES_BEFORE_54 = frozenset((e, s) for e in ("wan/v2.6/text-to-video", "alibaba/happy-wan/text-to-video") for s in (5, 10, 15))
RENDER_POLICY_ENDPOINTS = frozenset({"wan/v2.6/text-to-video", "alibaba/happy-wan/text-to-video",
                                     "alibaba/happy-wan/reference-to-video"})

FIELD_TYPES = ("string", "integer", "number", "boolean")
# 5.4: the only list a Fal body may hold. Exactly the addresses this system's gateway serves images at, so no
# other address, video or audio can be sent as a reference.
REFERENCE_URLS = "reference_urls"
REFERENCE_ENDPOINT = "alibaba/happy-wan/reference-to-video"
REFERENCE_FIELDS = frozenset(["aspect_ratio", "audio", "duration", "enable_safety_checker", "prompt", "reference_image_urls", "resolution"])
MAX_REFERENCE_URLS = 4
REFERENCE_ORIGIN = re.compile(r"https://[a-z0-9.-]{3,200}")
REFERENCE_PATH = re.compile(r"/fal-reference/[A-Za-z0-9_-]{112}")

# 5.4 (owner decision 12-29): what the owner accepts once for each approved key policy, because Fal reports
# neither a key's model limits nor its address limits. The words are part of the confirmation.
KEY_POLICY_STATEMENT = ("Fal does not report which models or addresses a key is limited to, so this system cannot check it. "
                        "If a render key with wider limits leaked, it could be used outside this ledger, up to the Fal "
                        "balance. I accept this risk for the approved policy shown here.")
# 5.4 rollback barrier: the same confirmation, before anything a release before 5.4 cannot read may be written.
ROLLBACK_STATEMENT = "From now on this system can only go back to a 5.4 fallback version, never to an earlier release."
BILLING_UNITS = ("second", "video", "image")


def _field_rule(rule):
    """An allowed-field rule: a type name, or {"type": "integer"|"number", "min": n, "max": n}.
    Returns (type, min, max) or None if malformed. Numbers always get a finite range."""
    if isinstance(rule, str):
        if rule not in FIELD_TYPES:
            return None
        return (rule, -MAX_INTEGER, MAX_INTEGER) if rule in ("integer", "number") else (rule, None, None)
    if isinstance(rule, dict) and rule.get("type") == REFERENCE_URLS:
        lo, hi, origin = rule.get("min"), rule.get("max"), rule.get("origin")
        return (REFERENCE_URLS, lo, hi) if (set(rule) == {"type", "min", "max", "origin"} and type(lo) is int and type(hi) is int
                                            and 1 <= lo <= hi <= MAX_REFERENCE_URLS and type(origin) is str
                                            and REFERENCE_ORIGIN.fullmatch(origin)) else None
    if not isinstance(rule, dict) or set(rule) != {"type", "min", "max"} or rule["type"] not in ("integer", "number"):
        return None
    lo, hi = rule["min"], rule["max"]
    if type(lo) is not int or type(hi) is not int or not -MAX_INTEGER <= lo <= hi <= MAX_INTEGER:
        return None
    return rule["type"], lo, hi


def _billing_rule(value, rule):
    """A billing value is an exact string, or (12-26, HappyWan: Fal's ``duration`` is a number) an exact
    integer inside its field's own integer range. Never a boolean, float or null."""
    if type(value) is str:
        return rule == "string"
    if type(value) is not int or rule is None:
        return False
    parsed = _field_rule(rule)
    return parsed is not None and parsed[0] == "integer" and parsed[1] <= value <= parsed[2]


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
    # 5.4: only this endpoint takes reference pictures, with exactly these fields; every other one takes none
    named = {k for k, v in allowed.items() if k.startswith("reference_") or (isinstance(v, dict) and v.get("type") == REFERENCE_URLS)}
    if named != ({"reference_image_urls"} if endpoint == REFERENCE_ENDPOINT else set()) or (
            endpoint == REFERENCE_ENDPOINT and (set(allowed) != REFERENCE_FIELDS or _field_rule(allowed["reference_image_urls"])[0] != REFERENCE_URLS)):
        return None
    if not (isinstance(billing, dict) and billing
            and all(type(k) is str and _billing_rule(v, allowed.get(k)) for k, v in billing.items())):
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
    if kind == REFERENCE_URLS:
        return (type(value) is list and lo <= len(value) <= hi
                and all(type(u) is str and u.startswith(rule["origin"]) and REFERENCE_PATH.fullmatch(u[len(rule["origin"]):])
                        for u in value) and len(set(value)) == len(value))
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


# 5.5 (R248): price cards. Fal's price list names one rate per endpoint and no resolution, so a dearer 720p could go
# unseen. With cards configured, a shape is priced only by BOTH a fresh exact estimate from Fal and a valid card for the
# same model, resolution, aspect ratio and unit. Without cards (None) every rule and answer is that of 5.4.4.
CARD_FIELDS = frozenset({"endpoint", "resolution", "aspectRatio", "unit", "usdPerUnit", "source", "checkedAt", "expiresAt"})
CARD_MAX_AGE = timedelta(days=30)
CARD_USD = re.compile(r"(0|[1-9][0-9]?)(\.[0-9]{1,9})?")


def price_cards(text):
    """LEDGER_PRICE_CARDS -> {(endpoint, resolution, aspect ratio, unit): card with its digest}, or ValueError. An expired
    card is kept: it simply prices nothing. A card may be renewed beside the one before it, so that a video being made keeps
    its own: the newest is found by those four, the older one by its digest as well. Two of the same time, more than two of
    one kind, or a malformed one stop the program at its start; so does a text that Studio's gateway would not show (a line break,
    a non-breaking space): no price with such a card could ever be confirmed."""
    cards = json.loads(text)
    if type(cards) is not list or not 1 <= len(cards) <= 50:
        raise ValueError("price cards")
    out = {}
    for c in cards:
        if type(c) is not dict or set(c) != CARD_FIELDS or not all(type(v) is str and 0 < len(v) <= 200 and v.isprintable() for v in c.values()) \
                or c["unit"] not in BILLING_UNITS or not CARD_USD.fullmatch(c["usdPerUnit"]) or not Decimal(c["usdPerUnit"]) > 0:
            raise ValueError("price card")
        checked, expires = _utc(c["checkedAt"]), _utc(c["expiresAt"])
        if not checked < expires <= checked + CARD_MAX_AGE:
            raise ValueError("price card dates")
        key = (c["endpoint"], c["resolution"], c["aspectRatio"], c["unit"])
        card, other = {**c, "digest": sha256(_canon_json(c).encode()).hexdigest()}, out.get(key)
        if other is not None:
            if checked == _utc(other["checkedAt"]) or any(len(k) > 4 and k[:4] == key for k in out):
                raise ValueError("price card doubled")
            older, card = sorted((other, card), key=lambda x: _utc(x["checkedAt"]))
            out[key + (older["digest"],)] = older
        out[key] = card
    return out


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
                 reserve_nano=DEFAULT_RESERVE_NANO, owner_oids=(), tag_secret=b"", pilot_rules=True,
                 cards=None, coverage=None, residual_accepted=None):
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
        # v3 pilot rules for the long-video lane (contract §§4, 8-12): the fence, the shot chain,
        # activation binding, bind/archive receipts, owner operation receipts. On by default and
        # always on in the writer service; only v2-era unit tests construct a ledger without them.
        self.pilot = pilot_rules is True
        if coverage not in (None, "record", "enforce"):
            raise ValueError("coverage")
        self.coverage = coverage             # 5.5 (R246): None: as 5.4.4; "record": kept; "enforce": also decides
        if residual_accepted is not None and not (type(residual_accepted) is str and SHA256_RE.fullmatch(residual_accepted)):
            raise ValueError("coverage residual")
        self.residual_accepted = residual_accepted      # ADMIN's decision about bills later than Fal can show: for exactly these terms
        self.read_keys_end = None          # 5.5 (R212): with key versions on, the end dates of the keys in use
        self.cards = cards                   # 5.5 (R248): ``price_cards``, or None: no card is asked for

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
        # The service selects the RowKey range [prefix, next prefix). Without it every call read the whole
        # partition, which grows with every collector tick. The local check still decides.
        return self._between(prefix, prefix[:-1] + chr(ord(prefix[-1]) + 1))

    def _between(self, first, end):
        """The rows from ``first`` up to, not with, ``end``. Both the service and this check select them."""
        flt = (f"PartitionKey eq '{self.pk}' and RowKey ge '{first.replace(chr(39), chr(39) * 2)}' "
               f"and RowKey lt '{end.replace(chr(39), chr(39) * 2)}'")
        return [r for r in self.t.query_entities(query_filter=flt) if first <= r["RowKey"] < end]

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
        """P7: Ledger.Api caller plus the Admin's fresh, single-use token with a matching hash.
        v3 / B4: the confirmation inputs are exactly the registered keys (OWNER_CONFIRM), so the
        published contract and the code can never drift apart."""
        spec = OWNER_CONFIRM.get(command)
        if spec is None or sorted(values) not in (
                spec["values"], spec.get("v2Values"), spec.get("cardValues") if self.cards is not None else None):
            raise AssertionError("unregistered owner confirmation: " + str(command))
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
        """What a new hold may use: the money Fal shows now, less everything that may still have to come out of it.

        - ``_shown``: Fal's own balance, from the collector's readings of its billing API;
        - ``exposureNano``: what open work may still cost, at its approved maximum;
        - ``unmatchedNano`` (step-1i H1): published charges not yet matched to a shot;
        - ``_recent``: charges so new that the balance may not show them yet;
        - the reserve.

        5.3.1 (Scott, 2026-12-29): the baseline and the posted total are history and limit nothing, so money added
        at Fal counts once it is read twice, and credit that is gone stops counting as soon as that is read."""
        return self._shown(acct) - _n(acct["exposureNano"]) - _n(acct.get("unmatchedNano", "0")) \
            - self._recent(acct) - self.reserve

    @staticmethod
    def _readings(cur):
        """(the accepted balance readings in use, oldest first: [(time, nano)], whether they span two moments).
        They are the newest of the current collector epoch and every one back to, and with, the last made at an
        earlier time, at most BALANCE_FRESH before it."""
        epoch = int(cur.get("collectorEpoch", 0))
        got = [(h[0], _n(h[1])) for h in json.loads(cur.get("balanceHistory", "[]")) if int(h[2]) == epoch]
        if not got:
            return [], False
        newest = _utc(got[-1][0])
        got = [h for h in got if abs(newest - _utc(h[0])) <= BALANCE_FRESH]
        old = [i for i, h in enumerate(got) if _utc(h[0]) < newest]
        return got[old[-1]:] if old else got, bool(old)

    def _shown(self, cur):
        """The lower of Fal's last two balance readings: a drop counts at once, a rise once it is read twice.
        A single reading (a new collector epoch, or after a long gap) raises nothing: until the second it counts for
        no more than the lowest balance Fal has shown since the baseline. Without any reading there is nothing.
        Two readings guard against one wrong answer; they do not prove that Fal's own figure is up to date."""
        got, twice = self._readings(cur)
        return min([b for _, b in got] + ([] if twice else [_n(cur["providerLowNano"])])) if got else 0

    def _recent(self, cur):
        """Every charge recorded after, or less than BALANCE_LAG before, the older reading in use. Fal publishes no
        promise that a charge is in the balance at once, so until then it is taken off again. That can count a
        charge twice for a few minutes; it counts too little only if Fal shows a charge later than that. One still in ``unmatchedNano`` is already taken off there.
        Rows from before 5.3 carry no time and are old."""
        got, _ = self._readings(cur)
        if not got:
            return 0
        since = min(_utc(t) for t, _ in got) - BALANCE_LAG
        held = {r["sourceBill"] for r in self._rows("prov:") if _n(r["amountNano"]) > 0}
        return sum(bill_amount(r) or 0 for r in self._evidence("bill")
                   if r.get("accountFp") == self.account and r.get("env") == self.env
                   and r["RowKey"] not in held and r.get("committedAt") and _utc(r["committedAt"]) > since)

    def account_summary(self, caller, *, project, viewer):
        """Api read (``/v1/read/account``, view ``summary``): the money and the state behind the next Build,
        from ONE account snapshot and the same ``_capacity`` that ``approve`` uses.
        It writes nothing. Advisory: every approval decides again in its own transaction. No request ID, key,
        prompt or raw row leaves; the registered quote is shown only to its own project. The money belongs to
        the whole Fal team, so it is shown only if ``viewer``, the signed-in person the API verified, is one of
        this ledger's configured owners. Owning a project is not enough."""
        self._role(caller, ROLE_API)
        if viewer not in self.owner_oids:
            raise LedgerRefused("owner_required")
        for _ in range(3):
            acct = self._begin()
            out = self._summary(acct, project)
            if self._begin().metadata["etag"] == acct.metadata["etag"]:
                return out                                   # nothing was committed while it was put together
        raise LedgerConflict()

    def _summary(self, acct, project):
        cur, _ = self._state(acct)
        got, capacity = self._readings(cur)[0], self._capacity(cur)
        bills = [bill_amount(r) for r in self._evidence("bill") if r.get("accountFp") == self.account and r.get("env") == self.env]
        out = {
            "asOf": _iso(self.clock()), "evidence": "unavailable" if not got else "fresh" if self._balance_fresh(cur) else "stale",
            "balanceNano": str(got[-1][1]) if got else None, "observedAt": got[-1][0] if got else None,
            "countedNano": str(self._shown(cur)), "heldNano": cur["exposureNano"], "unmatchedNano": cur.get("unmatchedNano", "0"),
            "recentNano": str(self._recent(cur)), "reserveNano": str(self.reserve), "capacityNano": str(capacity),
            "quoteId": None, "quoteMaxNano": None, "quoteShortNano": None,
            "baselineNano": cur["baselineNano"], "lowestNano": cur["providerLowNano"], "postedNano": cur["postedNano"],
            "billedNano": str(sum(bills)) if None not in bills else None,
            "baselineSet": cur.get("baselineSet") is True, "ready": self._ready(cur),
            "planOpen": self._fence(acct) is not None, "admissionStopped": cur.get("admissionStopped") is True,
            "dispatchStopped": cur.get("dispatchStopped") is True, "collectorEpoch": int(cur.get("collectorEpoch", 0)),
            "collectorGeneration": int(cur.get("lastObsGeneration", 0)), "openConflicts": len(self._open_conflicts()),
            "openBillAnomalies": len([r for r in self._rows("billanomaly:") if r.get("resolved") is not True])}
        build = self._get("build:" + acct["pendingBuild"]) if acct.get("pendingBuild") else None
        if build is not None and build["project"] == project and build.get("maxChargeNano"):
            needed = _n(build["maxChargeNano"])
            out.update(quoteId=build["RowKey"][len("build:"):], quoteMaxNano=str(needed),
                       quoteShortNano=str(max(needed - capacity, 0)))
        return out

    def _fold(self, acct, staged=()):
        """P6/P13: fold every unapplied observation of the ledger's collector epoch in generation
        order. Returns account changes. Observation rows are immutable, create-only evidence."""
        epoch = int(acct.get("collectorEpoch", 0))
        if epoch <= 0:
            return {}
        last = int(acct.get("lastObsGeneration", 0))
        # 5.4.3: only what is not folded yet. One row is added every minute and none is ever removed, so reading them all
        # made every publish, approval, send and look at the money slower each day, until the collector gave up waiting.
        # Both numbers in the key have a fixed width, so its order is their order.
        mine = f"e{epoch:010d}-g"
        rows = self._between(f"ev:obs:{mine}{last + 1:012d}", f"ev:obs:{mine[:-1]}h") + \
            [r for r in staged if r["kind"] == "obs" and r["key"].startswith(mine)]
        rows.sort(key=lambda r: int(r["key"].split("-g")[1]))
        changes = {}
        low = _n(acct["providerLowNano"])
        # 5.4.1: a shape this writer no longer has is never priced (``_price``), so its old entry is not carried on
        prices = {k: v for k, v in json.loads(acct.get("prices", "{}")).items() if k in self.shapes}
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
                if ok is None or len(ok[0]) > MAX_PRICE_TEXT or type(p.get("specDigest")) is not str \
                        or not SHA256_RE.fullmatch(p["specDigest"]):
                    prices.pop(shape, None)  # an invalid price makes the shape unpriced, never cheaper
                    continue
                prices[shape] = {"unit": p["unit"], "unitPrice": ok[0], "estimateNano": str(ok[1]),
                                 "receivedAt": _iso(received), "epoch": epoch, "specDigest": p.get("specDigest")}
                if self.cards is not None and p.get("exact") is True:
                    prices[shape]["exact"] = True             # Fal's own complete estimate, not its list price
            hist = (hist + [[_iso(received), str(balance), epoch]])[-HISTORY:]
        if last != int(acct.get("lastObsGeneration", 0)):
            text = json.dumps(prices, sort_keys=True)          # ASCII only: one character is one UTF-16 unit
            if len(text) > MAX_ACCOUNT_PRICES:
                text = "{}"           # 5.4.1: no shape is priced, so nothing new is sent; the balance still counts
            changes.update(lastObsGeneration=last, providerLowNano=str(low),
                           prices=text, balanceHistory=json.dumps(hist))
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

    def _price(self, cur, shape, max_age, spec=None, card=None):
        """A fresh price for ``shape`` observed under the current epoch AND the bound spec. ``card``: the digest of the
        price card an item was approved with (R248). Such work needs its card until it is closed, so without cards it has
        no price: switching cards off never turns it into work that asks for none."""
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
        if self.cards is None:
            if card:
                return None
            # R248: a shape stopped by a bill above its maximum stays stopped also when the cards are taken away
            return None if shape in json.loads(cur.get("stoppedShapes", "{}")) else p
        return p if self._card_for(cur, shape, p, card) is not None else None      # with ``card``: that one by itself, no other

    def _basis_ends(self, cur, shape, max_age, card=None):
        """R248: when the card or Fal's estimate behind this shape's price runs out, whichever is first."""
        card, p = self._card(shape, card), json.loads(cur.get("prices", "{}")).get(shape)
        if card is None or p is None:
            return self.clock()
        return min(_utc(card["expiresAt"]), _utc(p["receivedAt"]) + max_age)

    def _card(self, shape, digest=None):
        """This shape's newest valid card, or exactly the one with ``digest`` while it is valid, or None."""
        spec = self.shapes.get(shape)
        b = spec["billing"] if spec is not None else {}
        key, now = (spec and spec["endpoint"], b.get("resolution"), b.get("aspect_ratio"), spec and spec["unit"]), self.clock()
        mine = [c for k, c in (self.cards or {}).items() if k[:4] == key and digest in (None, c["digest"])
                and _utc(c["checkedAt"]) <= now < _utc(c["expiresAt"])]
        return max(mine, key=lambda c: _utc(c["checkedAt"]), default=None)

    def _card_total(self, card, shape):
        return shot_bound_nano(self.shapes[shape]["units"], card["usdPerUnit"], 0)

    def _card_for(self, cur, shape, p, digest=None):
        """R248: the card that, together with Fal's exact estimate, prices this shape now. None, and so no approval and
        no send, without an exact estimate, without a valid card, when either of Fal's figures is above the card, or after
        a bill above the approved maximum (until a newer card covers what was billed)."""
        card = self._card(shape, digest)
        if card is None or p.get("exact") is not True or Decimal(p["unitPrice"]) > Decimal(card["usdPerUnit"]) \
                or int(p["estimateNano"]) > self._card_total(card, shape):
            return None
        stop = json.loads(cur.get("stoppedShapes", "{}")).get(shape)
        if stop is not None and (_utc(card["checkedAt"]) <= _utc(stop["at"]) or self._card_total(card, shape) < _n(stop["billedNano"])):
            return None
        return card

    def _ready(self, cur):
        return self._balance_fresh(cur) and cur.get("baselineSet") is True \
            and (self.coverage != "enforce" or self._coverage_problem(cur) is None)

    # ------------------------------------------------------------------ owner setup terms (12-22)
    OWNER_PREVIEW_COMMANDS = ("record_cutover", "record_pilot_scope", "freeze_for_baseline", "cancel_freeze",
                              "quiet_period_start", "activation_challenge", "record_activation", "resume",
                              "record_render_policy", "revoke_activation", "accept_key_policy")

    def _owner_terms(self, acct, command, args):
        """The ONE place each owner setup command's confirmation inputs are built: (confirm key,
        object IDs, values). The command and ``owner_preview`` both call it, so what Studio shows
        the owner is exactly what the command checks (as approve / approve_preview)."""
        if command == "record_cutover":
            return "recordCutover", ["cutover"], {
                "legacyExposureNano": str(args["legacy_exposure_nano"]), "inventory": args["inventory_digest"],
                "complete": args["inventory_complete"]}
        if command == "record_pilot_scope":
            return "recordPilotScope", ["scope"], {"scope": args["scope"]}
        if command == "record_render_policy":
            scope = self._scope()
            return "recordRenderPolicy", ["scope"], {
                "approvedRender": args["approved_render"], "stopVersion": int(acct.get("stopVersion", 0)),
                "currentPolicyDigest": request_digest("render_policy", scope["approvedRender"]) if scope else ""}
        if command == "accept_key_policy":
            scope = self._scope()
            return "acceptKeyPolicy", ["scope"], {
                "approvedRender": scope["approvedRender"] if scope else None,
                "currentPolicyDigest": self._policy_digest(scope), "statement": KEY_POLICY_STATEMENT,
                "rollback": ROLLBACK_STATEMENT}
        if command == "revoke_activation":
            return "revokeActivation", ["activation:" + str(args["activation_id"])], {
                "activationId": args["activation_id"], "stopVersion": int(acct.get("stopVersion", 0))}
        if command == "freeze_for_baseline":
            cutover = self._get("cutover")
            return "freezeForBaseline", ["account"], {
                "scopeKey": "scope",
                "cutoverDigest": request_digest("cutover", dict(cutover or {})) if cutover is not None else ""}
        if command == "cancel_freeze":
            return "cancelFreeze", ["freeze:" + str(args["freeze_id"])], {"freezeId": args["freeze_id"]}
        if command == "quiet_period_start" and self.pilot:
            fr = self._get("freeze:" + str(args.get("freeze_id")))
            return "quietPeriodStart", ["account"], {"balanceNano": (fr or {}).get("balanceNano") or None,
                                                     "freezeId": args.get("freeze_id")}
        if command == "activation_challenge":
            act = self._activation(acct)
            return "activationChallenge", ["account"], {
                "purpose": args["purpose"], "baselineId": acct.get("baselineAt") or "",
                "activationId": (act or {}).get("RowKey", ""), "stopVersion": int(acct.get("stopVersion", 0))}
        if command == "record_activation":
            cid = args["challenge_id"]
            snap = self.challenge_snapshot(acct, cid) if self._get(f"att:{cid}:policy") else {}
            return "recordActivation", ["challenge:" + str(cid)], {
                **{k: snap.get(k) for k in ("renderDigest", "policyDigest", "obsGen", "balanceNano",
                                            "evidenceDigest")},
                "approvedPolicyDigest": self._policy_digest(self._scope()), "replaces": args.get("replaces")}
        if command == "resume":
            values = {"stopVersion": int(acct.get("stopVersion", 0))}
            if self.pilot:
                cid = args.get("challenge_id")
                act = self._activation(acct)
                snap = self.challenge_snapshot(acct, cid) if (
                    type(cid) is str and self._get(f"att:{cid}:policy")) else {}
                values.update(activationId=(act or {}).get("RowKey", ""), challengeId=cid,
                              evidenceDigest=snap.get("evidenceDigest"))
            return "resume", ["account"], values
        raise LedgerRefused("invalid_request")

    def owner_preview(self, caller, *, command, args):
        """12-22 read (Api): exactly what an owner setup command will ask the owner to confirm, built
        by the same ``_owner_terms`` the command uses. Never commits."""
        self._role(caller, ROLE_API)
        if command not in self.OWNER_PREVIEW_COMMANDS or not isinstance(args, dict):
            raise LedgerRefused("invalid_request")
        acct = self._begin()
        try:
            key, objects, values = self._owner_terms(acct, command, args)
        except (KeyError, TypeError):
            raise LedgerRefused("invalid_request")
        out = {"command": command, "objects": sorted(objects), "values": values,
               "confirm": confirm_hash(key, self.account, self.env, objects, values)}
        if command == "record_activation":
            # ChatGPT P11 H1: show the owner WHICH team and key the jobs attested. Display only.
            r = self._get(f"att:{args['challenge_id']}:render")
            p = self._get(f"att:{args['challenge_id']}:policy")
            rp, pp = (json.loads(r["payload"]) if r else {}), (json.loads(p["payload"]) if p else {})
            out["attested"] = {"teamFp": pp.get("teamFp"), "keyIdFp": rp.get("keyIdFp")}
        return out

    def ensure_account(self):
        """12-22: create the account row once (create-only). An existing row is never touched.
        Returns "created" or "exists"; a lost create is decided by reading back."""
        if self._get("account") is not None:
            return "exists"
        try:
            self.init_account()
        except Exception:                                 # a conflict or a lost reply: the read decides
            if self._get("account") is None:
                raise
            return "exists"
        return "created"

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
        broken = []
        if acct.get("freezeId"):
            fr = self._get("freeze:" + acct["freezeId"])
            if fr is not None and not fr.get("broken"):
                broken = [self._upd(fr, broken="epoch_rollover")]      # §10.1: no epoch rollover
        self._finish(acct, broken + [self._audit("collectorStart", caller, epoch=epoch, claim=int(claim))],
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
        ambiguous = {}                                   # tag token -> request ID with conflicting rows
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
                         if (type(r[f]) is str and len(r[f]) > MAX_EVIDENCE_STR_BY_FIELD.get(kind, {}).get(f, MAX_EVIDENCE_STR))
                         or (type(r[f]) is int and t is int and not 0 <= r[f] <= MAX_INT32)]
            if oversize and kind != "bill":
                raise LedgerRefused("evidence_invalid")   # step-1j M3: storable bounds
            if kind == "obs" and (r["gen"] <= 0 or key != f"e{int(epoch):010d}-g{r['gen']:012d}"):
                raise LedgerRefused("evidence_invalid")   # step-1h H3: one canonical key per generation
            if kind == "corr" and (r["scanType"] not in ("exposure", "observation") or r["epoch"] != int(epoch)
                                   or key != f"c-{r['freezeId']}-{r['scanType']}-g{r['gen']}"):
                raise LedgerRefused("evidence_invalid")
            if kind == "reqterm" and (not UUID_RE.fullmatch(r["request_id"]) or key != "t-" + r["request_id"]):
                raise LedgerRefused("evidence_invalid")            # one canonical row per request
            if kind == "recon" and (r["epoch"] != int(epoch) or key != f"r-{r['epoch']}-g{r['gen']}"):
                raise LedgerRefused("evidence_invalid")
            if kind == "keys" and (r["epoch"] != int(epoch) or key != f"k-{r['freezeId']}-g{r['gen']}"):
                raise LedgerRefused("evidence_invalid")
            if kind == "tick" and (r["epoch"] != int(epoch) or key != f"d-{r['epoch']}-g{r['gen']}"):
                raise LedgerRefused("evidence_invalid")
            if kind in ("corr", "recon", "keys") and r["readStatus"] not in ("read", "unread", "key_unverified"):
                raise LedgerRefused("evidence_invalid")
            canon = self._canon(kind, r)
            if kind == "tag" and r["readComplete"] is not True:
                ambiguous.setdefault(r["token"], r["request_id"])   # re-review 4: kept even if the batch is refused
            if (kind, key) in incoming:
                # step-1i H2: a repeated key within this batch: coalesce exact copies, fault conflicts
                if incoming[(kind, key)] != canon:
                    faults.append(f"ev:{kind}:{key}")
                    if kind == "tag":
                        ambiguous[r["token"]] = r["request_id"]
                continue
            incoming[(kind, key)] = canon
            keys.add((kind, key))
            row = {**r, "RowKey": f"ev:{kind}:{key}", "epoch": int(epoch), "canon": canon}
            if kind == "tick":
                row["committedAt"] = _iso(self.clock())     # when the writer had every row of that tick
                row["claim"] = str(int(claim))              # the collector run (writer-issued claim) it ended
            if kind == "bill":
                row["committedAt"] = _iso(self.clock())     # 5.3: from here every complete read must show it
                # step-1j/1k M3: a storage-safe representation. An oversized field is replaced by a
                # short digest and makes the row's amount untrusted, so one bad row never refuses
                # the valid rows published with it.
                for f in oversize:
                    row[f] = "oversize:" + sha256(str(r[f]).encode("utf-8", "surrogatepass")).hexdigest()[:24]
                cost = r["cost_estimate_nano_usd"]
                trusted = type(cost) is int and 0 <= cost <= MAX_BILL_NANO and not oversize
                row["cost_estimate_nano_usd"] = str(cost) if trusted else UNTRUSTED
            if kind in ("obs", "recon", "tick") and self._key_stamp is not None:
                row |= self._key_stamp(caller, claim)       # 5.5 (R211): the keys that this very run has loaded
            existing = self._get(row["RowKey"])
            if existing is not None:
                if existing.get("canon") != canon:
                    faults.append(row["RowKey"])   # conflicting content for recorded evidence
                    if kind == "tag":
                        ambiguous[r["token"]] = r["request_id"]
                continue                           # an exact replay (any epoch for bill/tag/quiet)
            staged.append(row)
        if faults:
            # Step-1h High 3: conflicting evidence is a fault that blocks admission and dispatch.
            # Re-review 3/4 H1: every conflicting tag row, and every valid incomplete tag row in this
            # refused batch, leaves a durable fence blocker on its attempt tag, written with Stop in
            # this same transaction. Blockers are never binding or terminal evidence.
            marks = [self._new("tagamb:" + tok, requestId=rid, at=_iso(self.clock()))
                     for tok, rid in sorted(ambiguous.items()) if self._get("tagamb:" + tok) is None]
            self._finish(acct, marks + [self._audit("evidenceConflict", caller, rows=sorted(faults))],
                         admissionStopped=True, dispatchStopped=True, safetyEvent=True, obsGap=True, **fence)
            return {"recorded": 0, "faults": sorted(faults)}
        if not staged:
            return {"recorded": 0, "faults": []}
        working = dict(acct)
        working.update(self._fold(acct, staged))
        ops = [self._new(r["RowKey"], **{k: v for k, v in r.items() if k != "RowKey"}) for r in staged]
        ops += self._freeze_accumulate(acct, staged, int(epoch))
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
    def record_cutover(self, caller, token, *, legacy_exposure_nano, inventory_digest, inventory_complete,
                       operation_id=None):
        """§7.2 steps 1-4, recorded once: the owner's verified inventory digest and the total
        legacy exposure to carry (non-terminal, terminal-unbilled and unknown-ID legacy work)."""
        acct = self._begin()
        args = dict(legacy_exposure_nano=legacy_exposure_nano, inventory_digest=inventory_digest,
                    inventory_complete=inventory_complete)
        if (r := self._op_replay(operation_id, "record_cutover", args)) is not None:
            return r["result"]
        key, objects, values = self._owner_terms(acct, "record_cutover", args)
        uti = self._owner(caller, token, key, objects, values)
        if inventory_complete is not True:
            raise LedgerRefused("legacy_exposure_unknown")  # unknown legacy exposure blocks the baseline
        if self._get("cutover") is not None:
            raise LedgerRefused("cutover_recorded")
        self._finish(acct, uti + [self._new("cutover", legacyExposureNano=str(_n(legacy_exposure_nano)),
                                            inventory=inventory_digest, at=_iso(self.clock())),
                                  self._audit("recordCutover", caller, **values)]
                     + self._op_new(operation_id, "record_cutover", args, None))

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

    def quiet_period_start(self, caller, token, *, operation_id=None, freeze_id=None):
        """P9: the pilot's one baseline. Requires the recorded cutover, collector quiet evidence
        for the whole account, and a corroborated balance. Legacy exposure is carried as a hold.
        v3 (pilot rules): the freeze-and-drain baseline of contract §10.1 instead."""
        if self.pilot:
            return self._baseline_v3(caller, token, operation_id=operation_id, freeze_id=freeze_id)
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

    def resume(self, caller, token, *, operation_id=None, challenge_id=None):
        acct = self._begin()
        args = dict(challenge_id=challenge_id)
        if (r := self._op_replay(operation_id, "resume", args)) is not None:
            return r["result"]
        uti = self._owner(caller, token, *self._owner_terms(acct, "resume", args))
        self._key_fence(acct)
        if self._open_conflicts():
            raise LedgerRefused("conflict_unresolved")
        if [r for r in self._rows("billanomaly:") if r.get("resolved") is not True]:
            raise LedgerRefused("bill_anomaly_unresolved")

        ops = uti + [self._audit("resume", caller, uti=token.uti)]
        if self.pilot:
            ops += self._resume_reverify(acct, challenge_id)       # §10.3 (contract v3)
        self._finish(acct, ops + self._op_new(operation_id, "resume", args, None),
                     admissionStopped=False, dispatchStopped=False)

    bind_sends = False                                   # 5.5 (R211): ledger_key_writer.attach

    _key_sending = None                        # 5.5 (R211): as below; which loaded key a send uses
    _key_stamp = None                          # 5.5 (R211): set only while the writer knows key versions

    def _key_may_return(self, acct, act):
        """5.5 (R211): only ``ledger_key_versions`` can say yes: a key change alone ended this activation, and it came to nothing."""
        return False

    def _key_fence(self, acct):
        """5.5 (R211): a change of a Fal key that is not finished holds every Resume. ``ledger_key_versions`` writes the field in
        the same commits as the change itself; without such a change there is none, and nothing differs."""
        fence = acct.get("keyFence") or ""
        if fence.startswith("activate:"):                # the new render key must be the activated one, and no other
            act = self._activation(acct)
            if act is not None and act.get("state") == "active" and f"{act['vaultVersion']}:{act['keyIdFp']}" == fence[9:]:
                return
        if fence:
            from ledger_key_names import RESUME_HELD             # this refusal belongs to the keys' own part of the protocol
            raise LedgerRefused(RESUME_HELD)

    def resolve_bill_anomaly(self, caller, token, *, row_key, amount_nano, operation_id=None):
        """Step-1j H2: the owner accounts for an untrusted billing row that matches no known shot by
        entering the charge the Fal dashboard shows for that request. It becomes a durable
        provisional debit (never released); the anomaly is marked resolved."""
        acct = self._begin()
        args = dict(row_key=row_key, amount_nano=amount_nano)
        if (r := self._op_replay(operation_id, "resolve_bill_anomaly", args)) is not None:
            return r["result"]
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
        ops += self._op_new(operation_id, "resolve_bill_anomaly", args, None)
        self._finish(acct, ops, unmatchedNano=str(_n(acct.get("unmatchedNano", "0")) + amount_nano))

    def resolve_conflict(self, caller, token, *, item_key, operation_id=None):
        """P12: the owner accounts for a conflict once the item is closed (its full obligation,
        one maximum per distinct request, is posted)."""
        acct = self._begin()
        args = dict(item_key=item_key)
        if (r := self._op_replay(operation_id, "resolve_conflict", args)) is not None:
            return r["result"]
        item = self._must(item_key, "item_missing")
        version = int(item.get("conflictVersion", 0))
        uti = self._owner(caller, token, "resolveConflict", [item_key],
                          {"conflictVersion": version, "requests": json.loads(item.get("requests", "[]")),
                           "rejectedRequests": json.loads(item.get("rejectedRequests", "[]")),
                           "anomalies": json.loads(item.get("anomalies", "[]"))})
        if item.get("conflict") is not True or item["state"] not in CLOSED:
            raise LedgerRefused("conflict_not_closable")
        self._finish(acct, uti + [self._upd(item, resolvedVersion=version),
                                  self._audit("resolveConflict", caller, item=item_key, uti=token.uti)]
                     + self._op_new(operation_id, "resolve_conflict", args, None))

    # ------------------------------------------------------------------ approve = admit (§3.1)
    def _approve_terms(self, cur, *, approval_id, lane, project, cutoff, shots, fresh_render, quote_digest,
                       endpoint, quote_expires_at=None):
        """The exact confirmation inputs of an approval (shared by ``approve`` and the read-only
        ``approve_preview``, so what Studio shows is what the owner confirms)."""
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
        if self.pilot and lane == "one-clip":
            raise LedgerRefused("lane_disabled")         # B6 / v3 build H5: enforced by the writer
        pilot = self._pilot_long(lane)
        if pilot:
            # v3 §5.2: the immutable quote and the endpoint each shot of it is sent to. 5.4: a plan names
            # either one endpoint for all its shots (every plan before 5.4) or one for each shot, never both.
            # Whichever it is, it must be the endpoint of that shot's own price shape.
            per_shot = endpoint is None
            # whatever the form of the request: a shape a release before 5.4 does not know needs the marker
            if per_shot or any((self.shapes[s["shape"]]["endpoint"], self.shapes[s["shape"]]["units"]) not in SHAPES_BEFORE_54 for s in shots):
                self._need_format(cur)
            named = [s.get("endpoint") if per_shot else endpoint for s in shots]
            if not (type(quote_digest) is str and SHA256_RE.fullmatch(quote_digest)
                    and all(("endpoint" in s) == per_shot for s in shots)
                    and all(type(e) is str and endpoint_parts(e) is not None
                            and self.shapes[s["shape"]]["endpoint"] == e for s, e in zip(shots, named))):
                raise LedgerRefused("invalid_request")
            # 12-19 image-prep review H1: the stored quote's own expiry, separate from the send
            # cutoff. Bound into the owner confirmation; no new approval at or after it, so slow
            # staging can never turn an expired quote into an active approval.
            try:
                quote_expiry = _utc(quote_expires_at)
            except Exception:
                raise LedgerRefused("invalid_request") from None
            if quote_expiry > cutoff_at:
                raise LedgerRefused("invalid_request")
            if quote_expiry <= self.clock():
                raise LedgerRefused("quote_expired")
            # 12-26: only a model the ACTIVE render key was activated for; checked before any hold
            act = self._activation(self.account_row())
            if act is not None and act.get("state") == "active":
                if not set(named) <= set(self._activated_endpoints(act)):
                    raise LedgerRefused("activation_mismatch")
        elif quote_digest is not None or endpoint is not None or any("endpoint" in s for s in shots):
            raise LedgerRefused("invalid_request")
        picks = {shape: self._pick(cur, shape) for shape in sorted({s["shape"] for s in shots})}
        if None in picks.values():
            raise LedgerRefused("price_unavailable")
        bounds = [picks[s["shape"]]["bound"] for s in shots]
        if any(type(b) is not int or b <= 0 for b in bounds):
            raise LedgerRefused("price_invalid")  # step-1f High: never a zero or negative hold
        total = sum(bounds)
        values = {"lane": lane, "project": project, "cutoff": cutoff, "maxChargeNano": str(total),
                  "shots": [[s["logicalShotId"], s["digest"], s["shape"], self.shapes[s["shape"]]["units"],
                             self._spec(s["shape"])] + ([s["endpoint"]] if "endpoint" in s else [])
                            for s in shots], "freshRender": sorted(fresh_render)}
        if pilot:
            values.update(quoteDigest=quote_digest, endpoint=sorted(set(named)) if per_shot else endpoint,
                          quoteExpiresAt=quote_expires_at)
            if self.cards is not None:       # R248: what the maximum rests on is confirmed with it
                values["prices"] = {shape: self._price_basis(shape, pick) for shape, pick in picks.items()}
        objects = ["approval:" + approval_id] + [s["logicalShotId"] for s in shots]
        return bounds, total, values, objects, picks

    def _pick(self, cur, shape):
        """R248: the one selection an approval's price rests on, made once: Fal's price, the card, and from both the most one
        shot may cost (list price, Fal's estimate and, with cards, the card, whichever is largest) and when it runs out. The
        confirmation, the shot, its maximum and the approval's witness all take it from here; nobody looks for a card again."""
        p = self._price(cur, shape, PRICE_FRESH_INTENT)
        if p is None:
            return None
        bound = shot_bound_nano(self.shapes[shape]["units"], p["unitPrice"], p["estimateNano"])
        if self.cards is None:
            return {"price": p, "card": None, "bound": bound, "ends": None}
        card = self._card_for(cur, shape, p)
        if card is None:                     # it ran out between two lines
            return None
        return {"price": p, "card": card, "bound": max(bound, self._card_total(card, shape)),
                "ends": min(_utc(card["expiresAt"]), _utc(p["receivedAt"]) + PRICE_FRESH_INTENT)}

    def _still_picked(self, cur, shape, pick):
        """Whether the same selection would be made right now. Another card, or the same one no longer valid: no."""
        now = self._pick(cur, shape)
        return now is not None and now["card"] is not None and (now["card"]["digest"], now["price"], now["bound"]) == (pick["card"]["digest"], pick["price"], pick["bound"])

    def _price_basis(self, shape, pick):
        """What ADMIN reads before confirming: model, resolution, length, the card, Fal's estimate and one shot's maximum."""
        p, card, bound = pick["price"], pick["card"], pick["bound"]
        return {"endpoint": card["endpoint"], "resolution": card["resolution"], "unit": card["unit"],
                "units": self.shapes[shape]["units"], "shotMaxNano": str(bound), "card": card["digest"], "cardUsdPerUnit": card["usdPerUnit"], "cardSource": card["source"], "cardCheckedAt": card["checkedAt"],
                "cardExpiresAt": card["expiresAt"], "unitPrice": p["unitPrice"], "estimateNano": p["estimateNano"]}

    def approve_preview(self, caller, *, approval_id, lane, project, cutoff, shots, fresh_render=(),
                        quote_digest=None, endpoint=None, quote_expires_at=None):
        """v3 read (Api): exactly what ``approve`` will ask the owner to confirm. Never commits."""
        self._role(caller, ROLE_API)
        cur, _ = self._state(self._begin())
        _, _, values, objects, _ = self._approve_terms(
            cur, approval_id=approval_id, lane=lane, project=project, cutoff=cutoff, shots=shots,
            fresh_render=fresh_render, quote_digest=quote_digest, endpoint=endpoint,
            quote_expires_at=quote_expires_at)
        return {"objects": sorted(objects), "values": values,
                "confirm": confirm_hash("approve", self.account, self.env, objects, values)}

    def approve(self, caller, token, *, approval_id, lane, project, cutoff, shots, fresh_render=(),
                quote_digest=None, endpoint=None, operation_id=None, quote_expires_at=None):
        """``shots``: [{logicalShotId, digest, shape, units}]. Owner command. Creates the approval,
        one item per shot and its hold, if capacity covers the total maximum. v3 (long video, pilot
        rules): binds the quote digest and endpoint, needs a current activation, and takes the
        account-level long-video fence (G3, G4)."""
        acct = self._begin()
        args = dict(approval_id=approval_id, lane=lane, project=project, cutoff=cutoff, shots=shots,
                    fresh_render=sorted(fresh_render), quote_digest=quote_digest, endpoint=endpoint,
                    quote_expires_at=quote_expires_at)
        replay = self._op_replay(operation_id, "approve", args)
        if replay is not None:
            return replay["result"]
        cur, folded = self._state(acct)
        bounds, total, values, objects, picks = self._approve_terms(
            cur, approval_id=approval_id, lane=lane, project=project, cutoff=cutoff, shots=shots,
            fresh_render=fresh_render, quote_digest=quote_digest, endpoint=endpoint,
            quote_expires_at=quote_expires_at)
        uti = self._owner(caller, token, "approve", objects, values)
        if not self._ready(cur):
            raise LedgerRefused("not_ready")
        if cur.get("admissionStopped") is True:
            raise LedgerRefused("admission_stopped")
        pilot = self._pilot_long(lane)
        if pilot:
            self._g2_g3(acct)
            if self._fence(acct) is not None:
                raise LedgerRefused("lane_fenced")       # G4: survives cancel until drained (§9.1)
        if self._get("approval:" + approval_id) is not None:
            raise LedgerRefused("approval_exists")
        if acct.get("pendingBuild") not in (None, "", approval_id):
            raise LedgerRefused("build_unconfirmed")         # 5.3: another Build's fate is not decided yet
        if pilot:                                            # 5.3: only the exact quote registered before Build
            build = self._get("build:" + approval_id)
            if build is None or build["state"] != "unconfirmed":
                raise LedgerRefused("build_not_prepared")
            if (build["project"], build["quoteDigest"], build["quoteExpiresAt"]) != (project, quote_digest, quote_expires_at):
                raise LedgerRefused("operation_conflict")
            if self.cards is not None and build.get("maxChargeNano") != str(total):
                raise LedgerRefused("confirm_mismatch")      # R248: not the maximum that Studio checked against its own limit and showed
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
        extra = {}
        if pilot:
            extra = dict(quoteDigest=quote_digest, **({"endpoint": endpoint} if endpoint is not None else
                                                      {"endpoints": json.dumps(sorted({s["endpoint"] for s in shots}))}))
        ops = uti + [self._new("approval:" + approval_id, lane=lane, project=project, cutoff=cutoff,
                               state="active", maxChargeNano=str(total), ownerOid=token.oid,
                               approvedAt=_iso(self.clock()), **extra)]
        ops += [self._new(f"gen:{sid}:{g}", approval=approval_id) for sid, g in gens.items() if g > 0]
        for i, (s, bound) in enumerate(zip(shots, bounds)):
            p, picked = picks[s["shape"]]["price"], picks[s["shape"]]["card"]
            ops.append(self._new(
                f"item:{approval_id}:{i:03d}", approval=approval_id, lane=lane, logicalShotId=s["logicalShotId"],
                digest=s["digest"], shape=s["shape"], endpoint=self.shapes[s["shape"]]["endpoint"],
                units=str(self.shapes[s["shape"]]["units"]), specDigest=self._spec(s["shape"]),
                unit=p["unit"], unitPrice=p["unitPrice"], maxChargeNano=str(bound), holdNano=str(bound),
                appliedDebitNano="0", state=ADMITTED, sent=False, attempts=0, activeAttempt="",
                requests="[]", conflict=False, renderGen=gens[s["logicalShotId"]],
                **({} if picked is None else {          # R248: what this approval's price rested on
                    "priceCard": picked["digest"], "estimateNano": p["estimateNano"], "estimateAt": p["receivedAt"]})))
        ops.append(self._audit("approve", caller, approval=approval_id, total=total, uti=token.uti))
        result = {"approvalId": approval_id, "maxChargeNano": total}
        ops += self._op_new(operation_id, "approve", args, result)
        changes = dict(folded, exposureNano=str(_n(cur["exposureNano"]) + total), **self._build_decided(acct, approval_id))
        if pilot:
            changes["lvFence"] = json.dumps({"approvalId": approval_id, "since": _iso(self.clock())})
        # 12-19 image-prep re-review H1: the reads above can be slow. Recheck both deadlines after the
        # last read, immediately before the one batch is submitted (exact replay already returned).
        now = self.clock()
        if _utc(cutoff) <= now:
            raise LedgerRefused("cutoff_passed")
        if pilot and _utc(quote_expires_at) <= now:
            raise LedgerRefused("quote_expired")
        if self.cards is not None:           # R248: and everything the price rests on outlasts the write itself
            changes["priceCardsUsed"] = True
            if pilot and _utc(quote_expires_at) <= now + COMMIT_MARGIN:
                raise LedgerRefused("quote_expired")
            if not all(pick["card"] is not None and self._still_picked(cur, shape, pick) for shape, pick in picks.items()):
                raise LedgerRefused("price_unavailable")     # what was confirmed is not what holds now: nothing is held
            ends = min(pick["ends"] for pick in picks.values())
            if ends <= now + COMMIT_MARGIN:
                raise LedgerRefused("price_unavailable")
            # The margin makes a late write rare; this row makes it harmless. It is written in the same transaction and never
            # again, so the storage's own time of it is when the approval really happened (``_committed_in_time``).
            ops.append(self._new("basis:" + approval_id, decidedAt=_iso(now), validUntil=_iso(min(ends, _utc(quote_expires_at)) if pilot else ends),
                                 selection=json.dumps({shape: [pick["card"]["digest"], str(pick["bound"])] for shape, pick in picks.items()}, sort_keys=True)))
        self._finish(acct, ops, **changes)
        return result                                    # R249: the writer service logs the one event of an approval

    def _committed_in_time(self, item):
        """R248: whether the approval of this shot was durably written while its price, card and quote were still valid, by the
        storage's own clock (not before the writer decided it, and before the first moment at which one of them ended), and for exactly this shot's card and maximum. A late approval is never sent: its hold stays, as for
        any open plan, until ADMIN stops it or its cutoff ends it. Whatever is missing or malformed counts as late, and the log
        says which of the two it was."""
        if not item.get("priceCard"):
            return True
        row, why = self._get("basis:" + item["approval"]), "approval_time_unknown"
        at = row.metadata.get("timestamp") if row is not None else None
        try:
            if isinstance(at, datetime) and at.tzinfo is not None and at.utcoffset() is not None \
                    and json.loads(row["selection"]).get(item["shape"]) == [item["priceCard"], item["maxChargeNano"]]:
                if _utc(row["decidedAt"]) - COMMIT_CLOCK_SKEW <= at < _utc(row["validUntil"]):
                    return True
                if at >= _utc(row["validUntil"]):
                    why = "approval_stored_late"             # a time from before the decision is not the time of this approval: unknown
        except (ValueError, TypeError, KeyError, AttributeError):
            pass
        _diag("writer_command", command="approve", stage="commit_time", outcome="held", reason=why, approval_id=item["approval"])
        return False

    def cancel(self, caller, *, approval_id):
        """Safety-increasing; serialized with every send through the account ETag. v3: on a missing
        approval it leaves a cancelled tombstone, so a late approve gets approval_exists; a
        tombstone never takes the long-video fence (§11)."""
        self._role(caller, ROLE_API)
        acct = self._begin()
        row = self._get("approval:" + approval_id)
        if row is None:
            if not self.pilot:
                raise LedgerRefused("approval_missing")
            if not (type(approval_id) is str and 0 < len(approval_id) <= 200):
                raise LedgerRefused("invalid_request")
            self._finish(acct, [self._new("approval:" + approval_id, state="cancelled", tombstone=True, lane="",
                                          project="", cutoff="", maxChargeNano="0"),
                                self._audit("cancel", caller, approval=approval_id, tombstone=True)],
                         **self._build_decided(acct, approval_id))
            return
        if row.get("state") != "active":
            return                                       # idempotent; a closed approval stays closed
        self._finish(acct, [self._upd(row, state="cancelled", closedAt=_iso(self.clock())),
                            self._audit("cancel", caller, approval=approval_id)])

    # ------------------------------------------------------------------ 5.3: a Build, from before its approval
    def prepare_build(self, caller, *, max_charge_nano=None, **quote):
        """Written, and acknowledged, before Build is offered at all: only this exact quote may be built. So a
        Build request that is delayed before it arrives is already on the server's record. At most one quote is
        registered: preparing another closes this owner's earlier one for good, under the same account ETag, unless
        its Build was sent (then that is decided first). It approves and holds nothing.

        ``max_charge_nano``: the maximum shown for it, kept only so that ``account_summary`` can say whether it fits."""
        if max_charge_nano is not None and not (type(max_charge_nano) is str and re.fullmatch(r"[1-9][0-9]{0,17}", max_charge_nano)):
            raise LedgerRefused("invalid_request")
        return self._register(caller, False, shown=max_charge_nano or "", **quote)

    def open_build(self, caller, **quote):
        """The registered Build was sent; written before its approval is asked for. A lost answer is then on the
        server's record, not only in one browser. It approves and holds nothing. While one is undecided no other
        plan can be prepared, opened or approved."""
        return self._register(caller, True, **quote)

    def _register(self, caller, sent, *, approval_id, project, owner_ref, quote_digest, quote_expires_at, shown=""):
        self._role(caller, ROLE_API)
        acct = self._begin()
        fields = dict(project=project, ownerRef=owner_ref, quoteDigest=quote_digest, quoteExpiresAt=quote_expires_at)
        if not (all(type(v) is str and 0 < len(v) <= 200 for v in (approval_id, *fields.values()))
                and SHA256_RE.fullmatch(quote_digest) and SHA256_RE.fullmatch(owner_ref)):
            raise LedgerRefused("invalid_request")
        try:
            expires = _utc(quote_expires_at)
        except ValueError:
            raise LedgerRefused("invalid_request") from None
        prior = self._get("build:" + approval_id)
        if prior is not None and any(prior.get(k) != v for k, v in fields.items()):
            raise LedgerRefused("operation_conflict")
        if self._get("approval:" + approval_id) is not None:
            raise LedgerRefused("approval_exists")
        if sent and prior is None:
            raise LedgerRefused("build_not_prepared")
        now, ops = self.clock(), []
        if acct.get("pendingBuild") not in (None, "", approval_id):
            other = acct["pendingBuild"]
            row = self._get("build:" + other)
            if sent or row["state"] != "prepared" or (row["project"], row["ownerRef"]) != (project, owner_ref) \
                    or self._get("approval:" + other) is not None:
                raise LedgerRefused("build_unconfirmed")
            ops = self._decline_ops(caller, other, row)
        if expires <= now:
            raise LedgerRefused("quote_expired")
        if prior is not None and (prior["state"] == "unconfirmed" or (not sent and prior.get("maxChargeNano", "") == shown)):
            return {"state": prior["state"]}
        if prior is None:
            ops += [self._new("build:" + approval_id, state="prepared", openedAt=_iso(now), sentAt="",
                              maxChargeNano=shown, **fields),
                    self._audit("prepareBuild", caller, approval=approval_id)]
        elif not sent:                                       # registered before the maximum was kept, or shown again
            ops += [self._upd(prior, maxChargeNano=shown), self._audit("prepareBuild", caller, approval=approval_id)]
        else:
            ops += [self._upd(prior, state="unconfirmed", sentAt=_iso(now)),
                    self._audit("openBuild", caller, approval=approval_id)]
        self._finish(acct, ops, pendingBuild=approval_id)
        return {"state": "unconfirmed" if sent else "prepared"}

    def decline_build(self, caller, *, approval_id):
        """The one way a Build becomes "not approved". Under the account ETag that every approval also needs,
        either the approval is already there (``approved``) or a tombstone takes its place for good: a delayed
        approve then loses the ETag race or finds ``approval_exists``. Time alone never decides it. The
        settlement job may do this only once the quote has expired."""
        self._role(caller, ROLE_API, ROLE_SETTLE)
        acct = self._begin()
        if not (type(approval_id) is str and 0 < len(approval_id) <= 200):
            raise LedgerRefused("invalid_request")
        build, row = self._get("build:" + approval_id), self._get("approval:" + approval_id)
        if row is not None:
            return {"state": "not_approved" if row.get("closeReason") == "not_approved" else
                    "stopped" if row.get("tombstone") is True else "approved"}
        if caller.role == ROLE_SETTLE and (build is None or _utc(build["quoteExpiresAt"]) > self.clock()):
            raise LedgerRefused("quote_not_expired")
        self._finish(acct, self._decline_ops(caller, approval_id, build), **self._build_decided(acct, approval_id))
        return {"state": "not_approved"}

    def _decline_ops(self, caller, approval_id, build):
        ops = [self._new("approval:" + approval_id, state="cancelled", tombstone=True, lane="", project="", cutoff="",
                         maxChargeNano="0", closeReason="not_approved"),
               self._audit("declineBuild", caller, approval=approval_id)]
        if build is not None:
            ops.append(self._upd(build, state="not_approved", decidedAt=_iso(self.clock())))
        return ops

    @staticmethod
    def _build_decided(acct, approval_id):
        return {"pendingBuild": ""} if acct.get("pendingBuild") == approval_id else {}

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
        if self.pilot and item["lane"] == "one-clip":
            raise LedgerRefused("lane_disabled")
        approval = self._must("approval:" + item["approval"], "approval_missing")
        cur, folded = self._state(acct)
        if cur.get("admissionStopped") is True or cur.get("dispatchStopped") is True:
            raise LedgerRefused("stopped")
        if item["state"] != ADMITTED or approval["state"] != "active" or item.get("sent") is True:
            raise LedgerRefused("item_not_admitted")
        if not self._committed_in_time(item):
            raise LedgerRefused("item_not_admitted")             # a word every older client knows
        if _utc(approval["cutoff"]) <= self.clock():
            raise LedgerRefused("cutoff_passed")
        if item.get("activeAttempt"):
            if self._must(item["activeAttempt"], "attempt_missing")["state"] != ABORTED:
                raise LedgerRefused("attempt_open")
        if self._get(self._shot_guard(item)) is not None:
            raise LedgerRefused("shot_already_sent")
        if not self._ready(cur) or self._capacity(cur) < 0:
            raise LedgerRefused("insufficient_capacity")
        if self._price(cur, item["shape"], PRICE_FRESH_INTENT, card=item.get("priceCard")) is None:
            raise LedgerRefused("price_unavailable")
        if self._pilot_long(item["lane"]):
            self._g2_g3(acct)                                        # G2, G3
            if (self._fence(acct) or {}).get("approvalId") != item["approval"]:
                raise LedgerRefused("lane_fenced")                   # G7: the approval must own the fence
            self._predecessor(item)                                  # G5 (raises)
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
        if spec["endpoint"] == REFERENCE_ENDPOINT and (set(body) != set(spec["allowed"]) or body["enable_safety_checker"] is not True):
            return "payload_unknown_field"               # 5.4: every field of this endpoint is mandatory, and Fal's check stays on
        if any(not _typed(v, spec["allowed"][k]) for k, v in body.items()):
            return "payload_field_type"
        if any(type(body.get(k)) is not type(v) or body.get(k) != v for k, v in spec["billing"].items()):
            return "billing_mismatch"
        return None

    def mark_sending(self, caller, *, attempt_key, command_id, payload, key_id_fp=None, vault_version=None,
                     deployment=None):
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
        pilot = self._pilot_long(item["lane"])
        if self.pilot and item["lane"] == "one-clip":
            raise LedgerRefused("lane_disabled")         # an attempt created before the pilot: no nonce
        if pilot:
            # §10.3: every send re-binds the credential it will use to the current activation (422,
            # nothing issued; the worker abandons the attempt and never POSTs)
            self._g2_g3(acct, key_id_fp=key_id_fp, vault_version=vault_version, deployment=deployment, bind=True)
        cur, folded = self._state(acct)
        price = self._price(cur, item["shape"], PRICE_FRESH_SEND, spec=item.get("specDigest"), card=item.get("priceCard"))
        reason = None
        if cur.get("dispatchStopped") is True:
            reason = "dispatch_stopped"
        elif pilot and (self._fence(acct) or {}).get("approvalId") != item["approval"]:
            reason = "fence_not_owned"                                # G7
        elif approval["state"] != "active" or item["state"] != ADMITTED or item.get("activeAttempt") != attempt_key \
                or not self._committed_in_time(item):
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
        elif price is None:                  # with a card of its own: another one that is good now only says that the terms changed
            reason = "price_changed" if self.cards is not None and item.get("priceCard") and self._price(cur, item["shape"], PRICE_FRESH_SEND, spec=item.get("specDigest")) is not None else "price_stale"
        elif (price["unit"] != item["unit"] or price["unitPrice"] != item["unitPrice"]
              # Fal's own figures against the approved maximum, as ever
              or shot_bound_nano(self.shapes[item["shape"]]["units"], price["unitPrice"], price["estimateNano"]) > _n(item["maxChargeNano"])):
            reason = "price_changed"
        elif self._capacity(cur) < 0:
            reason = "insufficient_capacity"
        if reason is None and self.cards is not None and self._price(cur, item["shape"], PRICE_FRESH_SEND, spec=item.get("specDigest"), card=item.get("priceCard")) is None:
            reason = "price_stale"                   # its card stopped qualifying while the rest was being read
        if reason is None and self.cards is not None:
            # R248: after the last read, right before the write. The worker counts its AUTH_TTL_SECONDS from before this
            # command, so a right that would outlast the card, the estimate or the approval is not given at all. (Its
            # length stays fixed: every client checks it.)
            ends = self.clock() + timedelta(seconds=AUTH_TTL_SECONDS) + SEND_MARGIN
            if _utc(approval["cutoff"]) < ends:
                reason = "cutoff_passed"
            elif self._basis_ends(cur, item["shape"], PRICE_FRESH_SEND, item.get("priceCard")) < ends:
                reason = "price_stale"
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
            self._upd(att, state=SENDING, sendingAt=_iso(self.clock()),
                      **({"activationId": acct["activationId"], "vaultVersion": vault_version, "keyIdFp": key_id_fp, **(self._key_sending(caller, vault_version, key_id_fp) if self._key_sending else {})} if pilot and self.bind_sends else {})),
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

    def record_send_result(self, caller, *, attempt_key, request_id, status_url=None, response_url=None):
        """Records the provider's request ID for the attempt's committed authorization (even if the
        approval was cancelled after it: dispatch is never reopened). v3 long video: in the same
        transaction, a bind receipt (§8) when the ID binds uniquely to this item; its locators are
        kept only if both equal the writer-built canonical URLs byte for byte."""
        acct = self._begin()
        att, lane = self._own_attempt(caller, attempt_key)
        if att["state"] != SENDING:
            raise LedgerRefused("attempt_not_sending")
        item = self._must(att["item"], "item_missing")
        ops = self._leave_sending(acct, att, lane, caller, "recordSendResult", state=SUBMITTED, requestId=request_id)
        ops, changes = self._bind_requests(acct, item, att, [request_id], ops)
        if self._pilot_long(item["lane"]):
            ops += self._bind_receipt(item, att, request_id, status_url, response_url, ops)
        self._finish(acct, ops, **changes)

    def record_unknown(self, caller, *, attempt_key, fal_status=None):
        """``fal_status``: the HTTP status Fal answered with, if it answered. It explains, and proves nothing: the
        hold stays and the shot is never sent again until Fal's records decide, as after a lost answer."""
        if fal_status is not None and not (type(fal_status) is int and 100 <= fal_status <= 599):
            raise LedgerRefused("invalid_request")
        acct = self._begin()
        att, lane = self._own_attempt(caller, attempt_key)
        if att["state"] != SENDING:
            raise LedgerRefused("attempt_not_sending")
        item = self._must(att["item"], "item_missing")
        ops = self._leave_sending(acct, att, lane, caller, "recordUnknown", state=UNKNOWN,
                                  reason="fal_refused" if fal_status in FAL_REFUSED else "no_response", falStatus=fal_status or 0)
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
        if over_new and (self.cards is not None or item.get("priceCard") or acct.get("priceCardsUsed") is True):
            # R248: this shape costs more than was approved, whenever that was; only a newer card lifts that. Before cards
            # were ever used, the two stops of 5.4.4 are all there is.
            shapes = json.loads(acct.get("stoppedShapes", "{}"))
            billed = max(d for d in debits.values() if d > mx)
            shapes[item["shape"]] = {"at": _iso(self.clock()), "item": item["RowKey"], "maxChargeNano": str(mx),
                                     "billedNano": str(max(billed, _n(shapes.get(item["shape"], {}).get("billedNano", "0"))))}
            acct_changes["stoppedShapes"] = json.dumps(shapes, sort_keys=True)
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

    # ------------------------------------------------------------------ v3: scope, freeze, baseline (§§10.1, 13)
    # 12-22 (Scott): Fal's BILLING preset also carries "models:list" (lists models; no write, no submit).
    # It is read-only, so it is the one non-":read" permission accepted; everything else must end in ":read".
    READ_ONLY_PERMISSION = re.compile(r"[a-z0-9_.-]+(:[a-z0-9_.-]+)*:read|models:list")

    def _scope(self):
        """The immutable pilot scope, with the current render policy (``record_render_policy``) in place
        of its original ``approvedRender``. Everything else in the scope can never change."""
        row = self._get("scope")
        if row is None:
            return None
        scope = json.loads(row["scope"])
        policy = self._get("renderpolicy")
        if policy is not None:
            scope["approvedRender"] = json.loads(policy["approvedRender"])
        return scope

    def record_render_policy(self, caller, token, *, operation_id, approved_render):
        """12-26 (HappyWan): the owner approves which Fal endpoints and permissions the NEXT render key
        may have. Only while nothing can send: both stops set, no plan, no open attempt, no unfinished
        shot, and no active activation. It activates nothing: a new key must still be attested and
        activated against exactly this policy. Only the list of models can change:
        permissions, egress IPs and key lifetime stay as recorded in the scope."""
        acct = self._begin()
        args = dict(approved_render=approved_render)
        if (r := self._op_replay(operation_id, "record_render_policy", args)) is not None:
            return r["result"]
        uti = self._owner(caller, token, *self._owner_terms(acct, "record_render_policy", args))
        scope = self._scope()
        if scope is None:
            raise LedgerRefused("scope_missing")
        if acct.get("baselineSet") is not True:
            raise LedgerRefused("not_ready")
        if acct.get("freezeId"):
            raise LedgerRefused("freeze_active")
        if not self._idle(acct):
            raise LedgerRefused("not_idle")
        act = self._activation(acct)
        if act is not None and act.get("state") != "revoked":
            raise LedgerRefused("activation_exists")
        now = scope["approvedRender"]
        if (not self._scope_valid({**scope, "approvedRender": approved_render})
                or approved_render["egressIps"] != now["egressIps"]
                or approved_render["maxLifetimeDays"] != now["maxLifetimeDays"]
                or approved_render["permissions"] != now["permissions"]
                or not set(approved_render["endpoints"]) <= RENDER_POLICY_ENDPOINTS
                or approved_render == now):
            raise LedgerRefused("scope_record_invalid")
        old, value = self._get("renderpolicy"), _canon_json(approved_render)
        version = int(old["version"]) + 1 if old is not None else 1
        digest = request_digest("render_policy", approved_render)
        result = {"policyDigest": digest}
        row = (self._new("renderpolicy", approvedRender=value, version=version) if old is None
               else self._upd(old, approvedRender=value, version=version))
        self._finish(acct, uti + [row, self._new(f"renderpolicyhist:{version:04d}", approvedRender=value,
                                                 previous=_canon_json(now), at=_iso(self.clock())),
                                  self._audit("recordRenderPolicy", caller, version=version, digest=digest,
                                              uti=token.uti)]
                     + self._op_new(operation_id, "record_render_policy", args, result), challengeId="")
        return result

    def record_pilot_scope(self, caller, token, *, operation_id, scope):
        """§13: immutable. Exactly three read keys (billing, requests, adopter), read-only only."""
        acct = self._begin()
        args = dict(scope=scope)
        if (r := self._op_replay(operation_id, "record_pilot_scope", args)) is not None:
            return r["result"]
        uti = self._owner(caller, token, *self._owner_terms(acct, "record_pilot_scope", args))
        if self._get("scope") is not None:
            raise LedgerRefused("scope_exists")
        if not self._scope_valid(scope):
            raise LedgerRefused("scope_record_invalid")
        result = {"scopeKey": "scope"}
        self._finish(acct, uti + [self._new("scope", scope=_canon_json(scope), at=_iso(self.clock())),
                                  self._audit("recordPilotScope", caller, uti=token.uti)]
                     + self._op_new(operation_id, "record_pilot_scope", args, result))
        return result

    def _scope_valid(self, sc):
        try:
            if set(sc) != {"teamFp", "teamCreatedAt", "environment", "fundedNano", "paymentRefDigest", "coverage",
                           "members", "readKeys", "keyCount", "keyListDigest", "approvedRender"}:
                return False
            if sc["teamFp"] != self.account or sc["environment"] != self.env:
                return False
            _utc(sc["teamCreatedAt"])
            if not (type(sc["fundedNano"]) is str and sc["fundedNano"].isdigit() and int(sc["fundedNano"]) > 0):
                return False
            if not (SHA256_RE.fullmatch(sc["paymentRefDigest"]) and SHA256_RE.fullmatch(sc["keyListDigest"])):
                return False
            if sc["coverage"] != "app_only" or sc["members"] != ["owner"]:
                return False
            keys = sc["readKeys"]
            if sc["keyCount"] != 3 or len(keys) != 3:                  # a fourth key is refused
                return False
            if sorted(k["role"] for k in keys) != ["adopter", "billing", "requests"]:
                return False
            if len({k["keyIdFp"] for k in keys}) != 3 or not all(SHA256_RE.fullmatch(k["keyIdFp"]) for k in keys):
                return False
            for k in keys:
                perms = k["effectivePermissions"]
                if set(k) != {"keyIdFp", "role", "effectivePermissions"} or perms != sorted(set(perms)) or not perms:
                    return False
                if not all(type(x) is str and self.READ_ONLY_PERMISSION.fullmatch(x) for x in perms):
                    return False                                       # any write or submit permission
                if k["role"] in ("requests", "adopter") and "models:requests:read" not in perms:
                    return False
            ar = sc["approvedRender"]
            if set(ar) != {"endpoints", "egressIps", "permissions", "maxLifetimeDays"}:
                return False
            if not ar["endpoints"] or not all(endpoint_parts(e) for e in ar["endpoints"]):
                return False
            if ar["endpoints"] != sorted(ar["endpoints"]) or ar["egressIps"] != sorted(ar["egressIps"]) \
                    or ar["permissions"] != sorted(ar["permissions"]) or not ar["egressIps"] or not ar["permissions"]:
                return False
            if ar["maxLifetimeDays"] != 30:
                return False
            return True
        except (KeyError, TypeError, ValueError, AttributeError):
            return False

    def freeze_for_baseline(self, caller, token, *, operation_id):
        acct = self._begin()
        args = {}
        if (r := self._op_replay(operation_id, "freeze_for_baseline", args)) is not None:
            return r["result"]
        cutover = self._get("cutover")
        uti = self._owner(caller, token, *self._owner_terms(acct, "freeze_for_baseline", args))
        if acct.get("freezeId"):
            raise LedgerRefused("freeze_active")
        if self._get("scope") is None:
            raise LedgerRefused("scope_missing")
        if cutover is None:
            raise LedgerRefused("cutover_missing")
        if acct.get("baselineSet") is True or self._rows("item:") or _n(acct.get("exposureNano", "0")) != 0:
            raise LedgerRefused("work_open")
        fid = uuid.uuid4().hex
        result = {"freezeId": fid}
        self._finish(acct, uti + [self._new("freeze:" + fid, state="active", freezeAt=_iso(self.clock()),
                                            epoch=int(acct.get("collectorEpoch", 0)), scopeKey="scope",
                                            cutoverAt=cutover["at"], firstGen=0, firstAt="", lastGen=0, lastAt="",
                                            balanceNano="", broken=""),
                                  self._audit("freezeForBaseline", caller, freeze=fid, uti=token.uti)]
                     + self._op_new(operation_id, "freeze_for_baseline", args, result),
                     freezeId=fid, admissionStopped=True, dispatchStopped=True)
        return result

    def cancel_freeze(self, caller, token, *, operation_id, freeze_id):
        acct = self._begin()
        args = dict(freeze_id=freeze_id)
        if (r := self._op_replay(operation_id, "cancel_freeze", args)) is not None:
            return r["result"]
        uti = self._owner(caller, token, *self._owner_terms(acct, "cancel_freeze", args))
        if not acct.get("freezeId"):
            raise LedgerRefused("freeze_missing")
        if freeze_id != acct["freezeId"]:
            raise LedgerRefused("freeze_stale")
        fr = self._must("freeze:" + freeze_id, "freeze_missing")
        self._finish(acct, uti + [self._upd(fr, state="cancelled"),
                                  self._audit("cancelFreeze", caller, freeze=freeze_id, uti=token.uti)]
                     + self._op_new(operation_id, "cancel_freeze", args, None), freezeId="")

    def _freeze_accumulate(self, acct, staged, epoch):
        """§10.1: fold each newly published observation into the active freeze. Breaks permanently on
        a failed poll, a generation gap, more than 2 min between readings, a balance change, another
        epoch, or a reading from the future."""
        fid = acct.get("freezeId")
        if not fid:
            return []
        fr = self._get("freeze:" + fid)
        if fr is None or fr.get("broken") or fr.get("state") != "active":
            return []
        f = dict(fr)
        freeze_at = _utc(f["freezeAt"])
        # v3 build re-review H4: a verified key list for this freeze showing any key outside the
        # scope's three read keys (or with other permissions) breaks the freeze for good; a later
        # clean list cannot rescue it.
        scope = self._scope()
        want = {k["keyIdFp"]: k["effectivePermissions"] for k in (scope or {}).get("readKeys", [])}
        for r in staged:
            if r["kind"] == "keys" and r.get("freezeId") == fid and r.get("readStatus") == "read":
                try:
                    have = {k["keyIdFp"]: k["permissions"] for k in json.loads(r["keys"])}
                except (ValueError, TypeError, KeyError):
                    have = None
                if have is None or any(want.get(fp) != perms for fp, perms in have.items()):
                    f["broken"] = "keys_extra"
                    return [self._upd(fr, broken="keys_extra")]
        for r in sorted((r for r in staged if r["kind"] == "obs"), key=lambda r: r["gen"]):
            gen = int(r["gen"])
            received = _utc(r["receivedAt"]) if r.get("receivedAt") else None
            if received is not None and received < freeze_at and not f["firstGen"]:
                continue                                         # a reading from before the freeze
            reason = None
            if epoch != int(f["epoch"]):
                reason = "epoch_rollover"
            elif r.get("ok") is not True or r.get("accountFp") != self.account or r.get("env") != self.env \
                    or not (isinstance(r.get("balanceNano"), str) and r["balanceNano"].isdigit()):
                reason = "obs_failed"
            elif received is None or received - self.clock() > FUTURE_SKEW:
                reason = "future_evidence"
            elif f["firstGen"] and gen != int(f["lastGen"]) + 1:
                reason = "generation_gap"
            elif f["firstGen"] and received - _utc(f["lastAt"]) > timedelta(minutes=2):
                reason = "reading_gap"
            elif f["firstGen"] and r["balanceNano"] != f["balanceNano"]:
                reason = "balance_changed"
            if reason is not None:
                f["broken"] = reason
                break
            if not f["firstGen"]:
                f.update(firstGen=gen, firstAt=_iso(received), balanceNano=r["balanceNano"])
            f.update(lastGen=gen, lastAt=_iso(received))
        changed = {k: f[k] for k in ("firstGen", "firstAt", "lastGen", "lastAt", "balanceNano", "broken")
                   if f[k] != fr.get(k)}
        return [self._upd(fr, **changed)] if changed else []

    def _baseline_v3(self, caller, token, *, operation_id, freeze_id):
        acct = self._begin()
        args = dict(freeze_id=freeze_id)
        if (r := self._op_replay(operation_id, "quiet_period_start", args)) is not None:
            return r["result"]
        fr = self._get("freeze:" + str(freeze_id))
        uti = self._owner(caller, token, *self._owner_terms(acct, "quiet_period_start", args))
        if acct.get("baselineSet") is True:
            raise LedgerRefused("baseline_already_set")
        if not acct.get("freezeId"):
            raise LedgerRefused("freeze_missing")
        if freeze_id != acct["freezeId"] or fr is None or fr.get("state") != "active":
            raise LedgerRefused("freeze_stale")
        if fr.get("broken"):
            raise LedgerRefused("freeze_broken")
        scope = self._scope()
        cutover = self._get("cutover")
        if scope is None or fr["scopeKey"] != "scope":
            raise LedgerRefused("scope_changed")
        if cutover is None or cutover["at"] != fr["cutoverAt"]:
            raise LedgerRefused("cutover_changed")
        if acct.get("admissionStopped") is not True or acct.get("dispatchStopped") is not True \
                or self._rows("item:") or _n(acct.get("exposureNano", "0")) != 0:
            raise LedgerRefused("work_open")
        now = self.clock()
        if not fr["firstGen"]:
            raise LedgerRefused("observation_incomplete")
        first, last, freeze_at = _utc(fr["firstAt"]), _utc(fr["lastAt"]), _utc(fr["freezeAt"])
        if not (last - first >= QUIET_WINDOW and first - freeze_at <= timedelta(minutes=2)
                and timedelta(0) <= now - last <= timedelta(minutes=2)):
            raise LedgerRefused("observation_incomplete")
        if fr["balanceNano"] != scope["fundedNano"]:
            raise LedgerRefused("funding_mismatch")
        gen, epoch = int(fr["lastGen"]), int(fr["epoch"])
        for scan, start in (("exposure", _utc(scope["teamCreatedAt"])), ("observation", freeze_at)):
            row = self._get(f"ev:corr:c-{freeze_id}-{scan}-g{gen}")
            if (row is None or row.get("readStatus") != "read" or int(row.get("count", -1)) != 0
                    or int(row.get("epoch", -1)) != epoch or row.get("accountFp") != self.account
                    or row.get("env") != self.env or _utc(row["windowStart"]) > start
                    or _utc(row["windowEnd"]) != last):
                raise LedgerRefused("corroboration_missing")
        self._keys_verified(scope, freeze_id, gen, epoch)
        b = int(fr["balanceNano"])
        legacy = _n(cutover["legacyExposureNano"])
        result = None
        self._finish(acct, uti + [self._upd(fr, state="committed"),
                                  self._audit("quietPeriodStart", caller, freeze=freeze_id, balanceNano=b,
                                              uti=token.uti)]
                     + self._op_new(operation_id, "quiet_period_start", args, result),
                     baselineNano=str(b), postedNano="0", providerLowNano=str(b), exposureNano=str(legacy),
                     legacyHoldNano=str(legacy), baselineSet=True, baselineAt=_iso(now), freezeId="")
        return result

    def _keys_verified(self, scope, freeze_id, gen, epoch):
        """v3 build H4: at baseline, Fal's own key list for this team (published by the collector at
        the freeze's last generation) must hold exactly the scope's three read keys, each with exactly
        the read-only permissions the scope records. A fourth key of any kind refuses the baseline."""
        row = self._get(f"ev:keys:k-{freeze_id}-g{gen}")
        if (row is None or row.get("readStatus") != "read" or int(row.get("epoch", -1)) != epoch
                or row.get("teamFp") != self.account or row.get("accountFp") != self.account
                or row.get("env") != self.env):
            raise LedgerRefused("keys_unverified")
        try:
            listing = json.loads(row["keys"])
            have = {k["keyIdFp"]: k["permissions"] for k in listing}
        except (ValueError, TypeError, KeyError):
            raise LedgerRefused("keys_unverified") from None
        want = {k["keyIdFp"]: k["effectivePermissions"] for k in scope["readKeys"]}
        if len(listing) != len(have) or have != want:
            raise LedgerRefused("keys_mismatch")

    # ------------------------------------------------------------------ v3: activation (§§10.2-10.5)
    def _recon_evidence(self, acct, obs_gen, *, first):
        """B3 + ATT-WINDOW: retain every original admission predicate; log only
        fixed diagnostic names and counts, never row contents or request IDs."""
        last = int(acct.get("lastObsGeneration", 0))
        epoch = int(acct.get("collectorEpoch", 0))
        raw_claim = acct.get("collectorClaim")
        claim_number = int(raw_claim) if type(raw_claim) is str and raw_claim.isdecimal() and len(raw_claim) <= 19 else None
        scope_fields = {"account_fp": self.account, "environment": self.env, "claim": claim_number}

        def refused(predicate, *, retryable=False, **fields):
            _diag("activation_evidence", predicate=predicate, generation=obs_gen,
                  latest_generation=last, epoch=epoch, outcome="refused", retryable=retryable, **scope_fields, **fields)
            raise LedgerRefused("evidence_incomplete")

        if type(obs_gen) is not int or obs_gen <= 0 or obs_gen > last:
            refused("attested_generation_invalid")
        if last - obs_gen > ATTEST_EVIDENCE_MAX_GENS:
            refused("attested_generation_gap")
        attested = self._recon_gen(acct, obs_gen, first=first, max_age=ATTEST_EVIDENCE_MAX_AGE)
        for g in range(obs_gen + 1, last + 1):
            o = self._recon_gen(acct, g, first=first, max_age=ATTEST_EVIDENCE_MAX_AGE)
            if first and o.get("balanceNano") != attested.get("balanceNano"):
                refused("intervening_balance_changed")
        t = self._get(f"ev:tick:d-{epoch}-g{last}")
        if t is None:
            refused("latest_tick_missing", retryable=True)
        if t.get("claim") != str(acct.get("collectorClaim", "0")):
            refused("latest_tick_not_current_claim", retryable=True)
        if t.get("tagsRead") is not True:
            refused("latest_tick_tags_unread", retryable=True)
        if t.get("accountFp") != self.account or t.get("env") != self.env:
            refused("latest_tick_scope_mismatch")
        if not t.get("committedAt"):
            refused("latest_tick_uncommitted", retryable=True)
        if self.coverage == "enforce":                     # R246: from the lasting record, not from one list of every ID
            problem = self._coverage_problem(acct)
            if problem is not None:
                refused("coverage_" + problem, retryable=problem != "residual_undecided")
            if first and any(self._rows(f"seen:{feed}:") for feed in COVERAGE_FEEDS):
                refused("historical_activity_before_activation")
            if self._history_lost(acct):                   # as ever: all that the ledger knew before, compared again right now
                refused("coverage_history_missing")
            if not self._pieces_whole(acct):
                refused("coverage_receipts_incomplete")
            if self._unbound(acct):
                refused("historical_activity_unbound")
        seen = set()
        for r in self._rows("ev:recon:") if self.coverage != "enforce" else ():
            if r.get("windowStart") != acct.get("baselineAt") or r.get("accountFp") != self.account:
                continue
            try:
                ids = json.loads(r["requestIds"]) + json.loads(r["billedIds"])
            except (ValueError, TypeError, KeyError):
                refused("historical_reconciliation_malformed")
            if not all(type(x) is str and UUID_RE.fullmatch(x) for x in ids):
                refused("historical_reconciliation_malformed")
            seen.update(ids)
        if first and seen:
            refused("historical_activity_before_activation", requests=len(seen))
        if any((self._get("reqbind:" + x) or {}).get("item") is None for x in seen):
            refused("historical_activity_unbound")
        latest = self._recon_gen(acct, last, first=first, max_age=timedelta(minutes=2))
        _diag("activation_evidence", predicate="all_checks", generation=obs_gen, latest_generation=last,
              epoch=epoch, outcome="valid", tick_committed=True, tags_read=True, **scope_fields)
        return latest

    def _recon_gen(self, acct, obs_gen, *, first, max_age):
        """One generation's B3 rules. Per-predicate telemetry is advisory only."""
        epoch = int(acct.get("collectorEpoch", 0))
        now = self.clock()
        limit_ms = int(max_age.total_seconds() * 1000)
        obs = self._get(f"ev:obs:e{epoch:010d}-g{obs_gen:012d}")
        rec = self._recon_row(acct, obs, epoch, obs_gen)
        facts = {"epoch": epoch, "generation": obs_gen, "limit_ms": limit_ms, "account_fp": self.account, "environment": self.env}

        def refused(predicate, *, retryable=False):
            _diag("activation_evidence", predicate=predicate, outcome="refused", retryable=retryable, **facts)
            raise LedgerRefused("evidence_incomplete")

        if obs is None:
            refused("observation_missing", retryable=True)
        if rec is None:
            refused("reconciliation_missing", retryable=True)
        if obs.get("ok") is not True:
            refused("observation_not_ok")
        if obs.get("accountFp") != self.account:
            refused("observation_scope_mismatch")
        received = _utc(obs["receivedAt"])
        age = now - received
        facts.update(age_ms=int(age.total_seconds()*1000), remaining_ms=int((max_age-age).total_seconds()*1000),
                     observation_at=received.isoformat(), observation_ok=True)
        if not (timedelta(0) <= age <= max_age):
            refused("observation_age")
        try:
            req_ids, bill_ids = json.loads(rec["requestIds"]), json.loads(rec["billedIds"])
        except (ValueError, TypeError, KeyError):
            refused("reconciliation_malformed")
        if not (isinstance(req_ids, list) and isinstance(bill_ids, list)
                and all(type(x) is str and UUID_RE.fullmatch(x) for x in req_ids + bill_ids)):
            refused("reconciliation_malformed")
        unmatched = [x for x in set(req_ids) | set(bill_ids)
                     if (self._get("reqbind:" + x) or {}).get("item") is None]
        facts.update(requests=len(set(req_ids)), bills=len(set(bill_ids)),
                     unmatched_requests=len(set(unmatched) & set(req_ids)), unmatched_bills=len(set(unmatched) & set(bill_ids)),
                     read_status=rec.get("readStatus") if rec.get("readStatus") in ("read", "unread", "key_unverified") else "invalid")
        if rec.get("readStatus") != "read":
            refused("reconciliation_unread")
        if rec.get("accountFp") != self.account or rec.get("env") != self.env:
            refused("reconciliation_scope_mismatch")
        if rec.get("windowStart") != acct.get("baselineAt"):
            refused("reconciliation_baseline_mismatch")
        window_end = _utc(rec["windowEnd"])
        facts["window_age_ms"] = int((now-window_end).total_seconds()*1000)
        if window_end > received:
            refused("reconciliation_window_after_observation")
        if now - window_end > max_age:
            refused("reconciliation_window_age")
        if unmatched:
            refused("reconciliation_unmatched")
        if _n(acct.get("unmatchedNano", "0")) != 0:
            refused("unmatched_amount")
        conflicts = self._open_conflicts()
        if conflicts:
            facts["conflicts"] = len(conflicts)
            refused("open_conflicts")
        anomalies = [r for r in self._rows("billanomaly:") if r.get("resolved") is not True]
        if anomalies:
            facts["anomalies"] = len(anomalies)
            refused("open_bill_anomalies")
        if first and (req_ids or bill_ids):
            refused("first_activation_activity")
        if first and obs.get("balanceNano") != acct.get("baselineNano"):
            refused("first_activation_balance_changed")
        if first and self._rows("item:"):
            refused("first_activation_items_present")
        if max_age == timedelta(minutes=2):
            _diag("activation_evidence", predicate="latest_reconciliation_valid", outcome="valid", **facts,
                  conflicts=0, anomalies=0)
        return obs

    # ------------------------------------------------------------------ 5.5: lasting coverage (R246)
    def record_coverage(self, caller, *, epoch, claim, gen, read, facts):
        """Collector: one part of one complete read of one of Fal's lists. ``read``: {feed, kind, start, end, part, parts,
        digest, scope}; ``digest`` is ``coverage_digest`` of every fact of the list, ``scope`` names the models it asked for.
        ``facts``, strictly sorted by time and ID, inside [start, end):
          req  [sent_at, request ID, request ID, endpoint, ended_at or "", status code or ""]
          bill [timestamp, the bill's evidence key, request ID, endpoint, amount text, ""]
          tag  [timestamp, the event's key, request ID, endpoint, tag token or "", ""]
        Facts are kept as they come. What is covered moves only with the last part, and only if the whole list arrived, every
        fact known from that time is in it unchanged, every bill and tag is in the ledger, and it joins what was covered before.
        ``kind``: "recent" goes on from what is covered; "sweep" reads an old piece again, for what came late; "check" reads
        the place of a contradiction again; "dense" says that a piece holds too much for one run, so the next one is smaller;
        "failed" that it is proven that nothing came; "unusable" that something came or may have, and could not be read or sent whole. All three leave
        their exact list and time as an open row at once.
        A contradiction is a row of its own (``covissue:``) from the moment it is seen. It keeps each disputed fact: what had to
        be there and what was shown. Each one is settled only when two complete reads of two finished runs, each with its own claim
        and with no doubt about it in between, show exactly that fact as it had to be and the other version is nowhere. A read that stopped halfway, a hole or a missing bill
        is a row too (``covhole:``), until its own time was read whole. While anything is open nothing new is approved, sent,
        resumed or given back."""
        self._role(caller, ROLE_COLLECT)
        acct = self._begin()
        fence = self._claim_fence(acct, claim)
        if int(epoch) != int(acct.get("collectorEpoch", 0)) or int(epoch) <= 0:
            raise LedgerRefused("epoch_stale")
        feed, kind, start, end, part, parts, keys = self._coverage_args(acct, gen, read, facts)
        if kind in COVERAGE_NOT_READ:
            return self._coverage_failed(acct, feed, kind, start, end, epoch, gen, claim, read["scope"], fence)
        now, lo, hi = self.clock(), _fact_time(start), _fact_time(end)
        read_id = self._hash(int(epoch), int(gen), int(claim), feed, kind, lo, hi, parts, read["digest"], read["scope"])
        part_digest = self._hash(facts)
        cr = self._get("covread:" + feed)
        mine = cr is not None and cr["readId"] == read_id
        if mine and int(cr["done"]) >= part:
            if json.loads(cr["digests"])[part - 1] != part_digest:
                raise LedgerRefused("evidence_conflict")
            return json.loads(cr["result"])                          # a repeated part: answered again, nothing written
        if part != (int(cr["done"]) + 1 if mine else 1):
            raise LedgerRefused("evidence_incomplete")               # a part is missing or out of order
        cov = self._cov(acct, feed)
        covered = cov["coveredTo"] if cov is not None else ""
        problem, wrong, shown = cr["problem"] if mine else "", [], json.loads(cr["shown"]) if mine else []
        disputes = [{**d, "once": str(d["n"]) in at} for r in self._issue_rows(acct, "open", feed)
                    for at in [{n for n, x in self._sights(acct, r).items() if x}] for d in self._issue_facts(acct, r)]
        known = {r["RowKey"]: r for r in self._between(f"seen:{feed}:{keys[0][:30]}", f"seen:{feed}:{keys[-1][:30]}~")} if keys else {}
        ends = {r["RowKey"]: r for r in self._between(f"seenend:{keys[0]}", f"seenend:{keys[-1]}~")} if keys and feed == "req" else {}
        ops, fresh, stamp, me, mine_keys = [], [], _iso(now), f"{int(epoch)}-{int(gen)}-{int(claim)}", set(keys)
        doubts = {(d["expected"][0], d["expected"][2]): d for d in disputes} if feed != "req" else {}
        twins = {(k[len(f"seen:{feed}:"):][:30], r["rid"]): r for k, r in known.items() if k[len(f"seen:{feed}:"):] not in mine_keys} if feed != "req" else {}
        for key, fact in zip(keys, facts):
            at, _id, rid, endpoint, a, b = fact
            body = {"rid": rid, "endpoint": endpoint, "value": a if feed != "req" else ""}
            row, end_row, differs = known.get(f"seen:{feed}:{key}"), ends.get("seenend:" + key), None
            if row is not None:
                if any(row[k] != v for k, v in body.items()):
                    differs = ("recorded_differs", [at, _id, row["rid"], row["endpoint"], row["value"], ""])
            else:
                why, ours = self._not_in_ledger(feed, fact)
                twin = twins.get((at, rid))
                doubt = doubts.get((at, rid))
                if doubt is not None and doubt["key"] != key:         # another version of a disputed bill: it has another key
                    wrong.append({**{k: doubt[k] for k in ("key", "why", "expected")}, "observed": fact})
                    continue
                if twin is not None:                                 # the same bill with another amount or tag has another key: the one before is gone
                    was = twin["RowKey"][len(f"seen:{feed}:"):]
                    wrong.append({"key": was, "why": "recorded_differs", "expected": [was[:30], was[31:], twin["rid"], twin["endpoint"], twin["value"], ""], "observed": fact})
                    continue
                if why == "conflict":
                    differs = ("ledger_differs", ours)
                elif why:
                    problem = problem or why                         # its money or its tag is not in the ledger yet
                    continue
            if differs is None and feed == "req" and end_row is not None and (end_row["endedAt"], end_row["status"]) != (a, b):
                differs = ("ended_differs", [at, _id, rid, endpoint, end_row["endedAt"], end_row["status"]])      # also: ended before, and open now
            if differs is not None:
                wrong.append({"key": key, "why": differs[0], "expected": differs[1], "observed": fact})
                continue
            if row is None:
                ops.append(self._new(f"seen:{feed}:{key}", **body, at=stamp, gen=int(gen), epoch=int(epoch), claim=str(int(claim)),
                                     late=bool(covered) and at < covered))
                fresh.append(key)
            if feed == "req" and end_row is None and a:
                ops.append(self._new("seenend:" + key, endedAt=a, status=b, at=stamp))
            shown += [[d["id"], fact_digest(fact)] for d in disputes if self._settles(d, key, fact)]      # this exact dispute, and the exact fact that speaks for it
        digests = (json.loads(cr["digests"]) if mine else []) + [part_digest]
        oldest = min([*fresh, cr["oldestNew"]] if mine and cr["oldestNew"] else fresh, default="")
        out, every, whole = {"state": "partial", "problem": None}, None, part == parts
        if wrong:
            problem = "conflict"
        lines = [k + " " + fact_digest(f) for k, f in zip(keys, facts)]
        if part == parts:
            lines = [x for r in self._rows(f"covpart:{feed}:") if r["readId"] == read_id for x in json.loads(r["lines"])] + lines
            every = [x.split(" ")[0] for x in lines]
            if any(x >= y for x, y in zip(every, every[1:])) or _lines_digest(lines) != read["digest"]:
                raise LedgerRefused("evidence_invalid")              # not the list that was announced, fact by fact
            named = {d["key"] for d in wrong}
            missing = [d for d in self._coverage_missing(acct, feed, start, end, set(every)) if d["key"] not in named]
            if problem != "conflict":
                problem = "contradicted" if missing else problem or self._coverage_joins(acct, cov, feed, kind, start, now, read["scope"])
            wrong += missing
            out = {"state": "refused" if problem else "complete", "problem": problem or None}
        elif keys:
            ops.append(self._put(f"covpart:{feed}:{part:04d}", readId=read_id, lines=json.dumps(lines)))
        version = lambda d: (d["key"], fact_digest(d["observed"]) if d["observed"] else "")      # noqa: E731
        already = {version(d) for d in disputes}                     # another answer about a disputed fact is kept as well
        new = sorted((d for d in wrong if version(d) not in already), key=lambda d: (d["why"] == "missing", d["key"]))
        if new:
            ops += self._coverage_issue(acct, feed, problem, new, epoch, gen, claim, read_id, part)
        doubted = bool({d["key"] for d in wrong} & {d["key"] for d in disputes if d["once"]})      # a disputed fact was not as it had to be: what was shown before this counts no more
        if whole:
            ops += self._coverage_moves(acct, cov, feed, kind, lo, hi, lines, facts, oldest, problem, me, bool(wrong), read["scope"], shown, read_id, doubted, parts, 100 - len(ops))
        else:
            if part == 1:                                            # until its last part this read is not whole, whatever happens to it
                ops.append(self._hole(acct, feed, "unfinished", lo, hi, epoch, gen, claim, read_id))
            if problem and problem != "conflict" and not (mine and cr["problem"]):      # and what is wrong in it stays, should the rest never come
                ops.append(self._hole(acct, feed, problem, lo, hi, epoch, gen, claim, read_id))
        if doubted and not whole:
            ops.append(self._put("cov:" + feed, **{**self._cov_fields(acct, cov), "doubt": me}))
        ops.append(self._put("covread:" + feed, readId=read_id, done=part, digests=json.dumps(digests), problem=problem,
                             oldestNew=oldest, shown=json.dumps(shown[:COVERAGE_SHOWN]), startedAt=cr["startedAt"] if mine else _iso(now), claim=str(int(claim)), result=json.dumps(out)))
        self._finish(acct, ops, **fence)
        return out

    def _coverage_args(self, acct, gen, read, facts):
        bad = LedgerRefused("evidence_invalid")
        if acct.get("baselineSet") is not True or int(acct.get("lastObsGeneration", 0)) != int(gen) \
                or set(read) != {"feed", "kind", "start", "end", "part", "parts", "digest", "scope"}:
            raise bad
        feed, kind, part, parts = read["feed"], read["kind"], read["part"], read["parts"]
        if feed not in COVERAGE_FEEDS or kind not in ("recent", "sweep", "check", *COVERAGE_NOT_READ) or type(part) is not int or type(parts) is not int \
                or not 1 <= part <= parts <= COVERAGE_MAX_PARTS or any(type(read[k]) is not str or not SHA256_RE.fullmatch(read[k]) for k in ("digest", "scope")):
            raise bad
        try:
            start, end = _utc(read["start"]), _utc(read["end"])
        except Exception:
            raise bad from None
        now = self.clock()
        if not _utc(acct["baselineAt"]) <= start < end <= now + FUTURE_SKEW or kind not in COVERAGE_NOT_READ and now - start > COVERAGE_AGAIN_UNTIL + timedelta(hours=1) \
                or len(facts) > COVERAGE_PART[feed] or (not facts and parts != 1) or (kind in COVERAGE_NOT_READ and (facts or parts != 1)):
            raise bad
        keys = []
        for f in facts:
            if type(f) is not list or len(f) != 6 or not all(type(x) is str and len(x) <= 200 for x in f) or not FACT_TIME.fullmatch(f[0]) \
                    or not UUID_RE.fullmatch(f[2]) or not f[3] or not _fact_time(start) <= f[0] < _fact_time(end) or not self._fact_form(feed, f):
                raise bad
            keys.append(f[0] + ":" + f[1])
        if any(a >= b for a, b in zip(keys, keys[1:])):
            raise bad
        return feed, kind, start, end, part, parts, keys

    @staticmethod
    def _fact_form(feed, f):
        """Each list has its own exact form."""
        if feed == "req":
            return f[1] == f[2] and (f[4:] == ["", ""] or bool(FACT_TIME.fullmatch(f[4])) and f[4] >= f[0] and bool(re.fullmatch(r"([1-5][0-9]{2})?", f[5])))
        if not re.fullmatch(feed + r"-[0-9a-f]{40}", f[1]) or f[5]:
            return False
        return bool(re.fullmatch(r"0|[1-9][0-9]{0,30}|untrusted:.+", f[4])) if feed == "bill" else not f[4] or not re.search(r"[\s\x00-\x1f]", f[4])

    def _not_in_ledger(self, feed, fact):
        """(why, what the ledger has) for a bill or a tag: '' with exactly the same content, 'conflict', or what is missing."""
        at, key, rid, endpoint, value, _ = fact
        if feed == "bill":
            ev = self._get("ev:bill:" + key)
            if ev is None:
                return "bill_not_recorded", None
            cost = ev["cost_estimate_nano_usd"]
            same = cost == value or cost == UNTRUSTED and (value.startswith("untrusted:") or int(value) > MAX_BILL_NANO)
        elif feed == "tag" and value:
            ev = self._get(f"ev:tag:{value}:{rid}")
            if ev is None:
                return "tag_not_recorded", None
            same, cost = True, value
        else:
            return "", None
        if same and (ev["request_id"], ev["endpoint_id"], ev["accountFp"], ev["env"]) == (rid, endpoint, self.account, self.env):
            return "", None
        return "conflict", [at, key, str(ev["request_id"]), str(ev["endpoint_id"]), str(cost), ""]

    def _settles(self, dispute, key, fact):
        """Whether this fact, which already agrees with the record and the ledger, is the one that had to be there. Not while the
        ledger itself holds the other version: then its money or its tag is booked, and Fal's list alone cannot settle that."""
        want, other = dispute["expected"], dispute["observed"]
        if other and fact[1] != fact[2] and other[1] != want[1] \
                and self._get("ev:bill:" + other[1] if other[1].startswith("bill-") else f"ev:tag:{other[4]}:{other[2]}") is not None:
            return False
        if dispute["why"] == "our_request_missing":                  # we know our own send's ID and model; Fal's time may differ a little
            return fact[2:4] == want[2:4]
        if key != dispute["key"] or fact[:4] != want[:4]:
            return False
        if fact[1] == fact[2]:                                       # a request that was open may have ended meanwhile; an end never changes
            return want[4] == "" or fact[4:] == want[4:]
        return fact[4:] == want[4:] or want[4] == UNTRUSTED          # an amount nobody can use was compared with the ledger's own bill already

    def _put(self, row_key, **fields):
        """Create or replace one of the collector's working rows, under its ETag."""
        row = self._get(row_key)
        if row is None:
            return self._new(row_key, **fields)
        return ("update", {"PartitionKey": self.pk, "RowKey": row_key, **fields},
                {"mode": UpdateMode.REPLACE, "etag": row.metadata["etag"], "match_condition": MatchConditions.IfNotModified})

    def _ended(self, run):
        """Whether this run ("epoch-generation-claim", and maybe its read) ended: its last row carries the same claim."""
        epoch, gen, claim = run.split("-")[:3]
        tick = self._get(f"ev:tick:d-{epoch}-g{gen}")
        return tick is not None and tick.get("claim") == claim and bool(tick.get("committedAt"))

    def _cov(self, acct, feed):
        """How far a list is covered. What a run moved counts only if that run ended; until the next claim it is under way."""
        row = self._get("cov:" + feed)
        if row is None or row["baselineAt"] != acct.get("baselineAt"):
            return None
        if row["run"] and row["run"].split("-")[2] != str(acct.get("collectorClaim", "0")) and not self._ended(row["run"]):
            return {**row, **json.loads(row["prior"])}
        return row

    def _askable_from(self, acct, now):
        return _fact_time(max(_utc(acct["baselineAt"]), now - COVERAGE_ASKABLE))

    def _again_from(self, acct, now):
        """From where an open gap or dispute is still asked for. It lies nearly a day before the place where a round begins: that place
        moves on with every minute, so without this a piece that failed right there could never be read again. What becomes of a gap
        that is not read by then: ``_out_of_reach``."""
        return _fact_time(max(_utc(acct["baselineAt"]), now - COVERAGE_LAST_ASKED))

    def _out_of_reach(self, acct, feed, me, now):
        """WorkSpace's rule of January 1, 2027: a failed piece that Fal cannot be asked about any more blocks for good if it was not read
        whole twice before. If it was, by two rounds with lasting receipts and no claim in both, it stays on record as a part of the
        residual (``covaged:``, ``residual``) together with those receipts, and blocks until ADMIN accepts exactly that:
        ``_residual_terms`` names it. Only reads that are proven to have brought nothing. An answer that could not be used, a part of one
        (``unfinished`` too), what nobody knows, or a doubt about a fact has a row of its own and never becomes a residual."""
        cut, last = _fact_time(now - COVERAGE_AGAIN_UNTIL), _fact_time(now - COVERAGE_LAST_ASKED)
        for r in self._holes(acct, feed, me):
            if r["problem"] == "read_failed" and r["since"] < last and r["closedBy"] != me:
                end = min(cut, r["to"])
                names = self._read_twice(acct, feed, r["since"], end)
                if names and len(json.dumps(names)) <= 30_000:
                    return [*self._aged_out(acct, feed, r["since"], end, "read_twice_not_again", hole=r["RowKey"], receipts=json.dumps(names), proof=self._twice_proof(acct, names)),
                            self._upd(r, closedBy=me, before=r["since"], beforeTo=r["to"], **({"since": end, "readId": ""} if end < r["to"] else {"state": "resolved", "resolvedAt": _iso(now)}))]
        return []

    def _read_twice(self, acct, feed, lo, hi):
        """The receipts of two different rounds that each read all of [lo, hi), or []. They are unchanged, of runs that ended, and made only
        when the time they prove was settled: two looks at the last few minutes say nothing about a bill that comes half an hour later."""
        rounds = {}
        for r in self._between(f"covpiece:{feed}:r", f"covpiece:{feed}:s"):       # by round, and in the order of their time
            if r["to"] > lo and r["since"] < hi and _utc(r["at"]) - _fact_at(min(hi, r["to"])) >= COVERAGE_OVERLAP and self._piece_good(acct, r) \
                    and (feed != "req" or set(self._coverage_models()) <= set(json.loads(r["models"]))):
                at, claims, names = rounds.get(r["RowKey"].split(":")[2], (lo, frozenset(), ()))
                if r["since"] <= at < r["to"]:
                    rounds[r["RowKey"].split(":")[2]] = (r["to"], claims | {r["run"].split("-")[2]}, (*names, r["RowKey"]))
        whole = [(claims, names) for at, claims, names in rounds.values() if at >= hi]
        return next(([*a[1], *b[1]] for i, a in enumerate(whole) for b in whole[i + 1:] if not a[0] & b[0]), [])

    def _twice_proof(self, acct, names):
        """One digest of these receipts as they are now; '' if one is gone or changed."""
        pieces = [self._get(x) for x in names]
        return self._hash("coverage_residual_proof", [[r["RowKey"], r["receipt"]] for r in pieces]) if pieces and all(r is not None and self._piece_intact(acct, r) for r in pieces) else ""

    def _coverage_missing(self, acct, feed, start, end, every):
        """What was shown before, or what we know we made, and is not in this complete list: each with what had to be there."""
        lo, hi, out = _fact_time(start), _fact_time(end), []
        for r in self._between(f"seen:{feed}:{lo}", f"seen:{feed}:{hi}"):
            key = r["RowKey"][len(f"seen:{feed}:"):]
            if key not in every:
                end_row = self._get("seenend:" + key) if feed == "req" else None
                out.append({"key": key, "why": "missing", "observed": None, "expected":
                            [key[:30], key[31:], r["rid"], r["endpoint"], *([end_row["endedAt"], end_row["status"]] if end_row is not None else [r["value"], ""])]})
        fence = self._fence(acct)
        if feed == "req" and fence is not None:
            shown = {k.rsplit(":", 1)[1] for k in every} | {d["expected"][2] for d in out}
            for a in self._rows(f"attempt:{fence['approvalId']}:"):
                if a.get("requestId") and a.get("sendingAt") and start <= _utc(a["sendingAt"]) < end - COVERAGE_LIST_LAG and a["requestId"] not in shown:
                    at = _fact_time(_utc(a["sendingAt"]))
                    out.append({"key": at + ":" + a["requestId"], "why": "our_request_missing", "observed": None,
                                "expected": [at, a["requestId"], a["requestId"], (self._get(a.get("item") or "") or {}).get("endpoint", ""), "", ""]})
        return out

    def _coverage_joins(self, acct, cov, feed, kind, start, now, scope):
        """Why a whole and consistent list does not move the coverage, or ''."""
        if scope != coverage_scope(self._coverage_models()) or cov is not None and not set(json.loads(cov["models"])) <= set(self._coverage_models()):
            return "scope_changed"
        baseline = _fact_time(_utc(acct["baselineAt"]))
        if kind == "recent":                 # what Fal cannot show any more is kept apart and stops everything; the record goes on after it
            return "gap" if _fact_time(start) > max(cov["settledTo"] if cov is not None else baseline, self._askable_from(acct, now)) else ""
        if kind == "sweep" and (cov is None or _fact_time(start) > max(cov["sweepTo"], self._askable_from(acct, now))):
            return "gap"
        return ""

    def _coverage_models(self):
        """The models whose requests are read: what a list of requests can show at all."""
        return sorted({s["endpoint"] for s in self.shapes.values()})

    def _coverage_issue(self, acct, feed, problem, disputes, epoch, gen, claim, read_id, part):
        """The lasting rows of what one part of a read showed differently, each fact whole, as many rows as it takes. What does not even
        fit into ``COVERAGE_ISSUE_ROWS`` leaves a row that says how many and which (their digest), and that no read can ever close."""
        ops = []
        for i in range(COVERAGE_ISSUE_ROWS):
            if disputes:
                more, disputes = self._issue_row(acct, feed, problem, disputes, epoch, gen, claim, read_id, f"{part:04d}" + (f"-{i}" if i else ""))
                ops += more
        if disputes:
            ops.append(self._issue_head(acct, f"{feed}:{int(epoch):010d}-{int(gen):012d}-{read_id[:12]}-{part:04d}-rest", problem, disputes, epoch, gen, claim, read_id,
                                        self._hash(disputes), unrecorded=True))
        return ops

    def _issue_row(self, acct, feed, problem, disputes, epoch, gen, claim, read_id, part):
        fields, n, rest = {}, 0, [_canon_json(d) for d in disputes]
        while rest and n < COVERAGE_ISSUE_TEXTS:
            size, take = 2, 0
            while take < len(rest) and size + len(rest[take]) + 1 <= 30_000:
                size, take = size + len(rest[take]) + 1, take + 1
            fields[f"d{n}"], rest, n = "[" + ",".join(rest[:take]) + "]", rest[take:], n + 1
        kept, more = disputes[:len(disputes) - len(rest)], disputes[len(disputes) - len(rest):]
        name = f"{feed}:{int(epoch):010d}-{int(gen):012d}-{read_id[:12]}-{part}"       # the facts in a row of their own: every check reads the small one
        return [self._new("covfact:" + name, **fields), self._issue_head(acct, name, problem, kept, epoch, gen, claim, read_id, self._hash(fields))], more

    def _issue_head(self, acct, name, problem, disputes, epoch, gen, claim, read_id, digest, unrecorded=False):
        return self._new("covissue:" + name, factsDigest=digest, state="open", baselineAt=acct["baselineAt"], unrecorded=unrecorded,
                         problem=problem, count=len(disputes), left=len(disputes), loKey=min(d["key"] for d in disputes), hiKey=max(d["key"] for d in disputes),
                         facts=json.dumps([d["key"] for d in disputes[:20]]), at=_iso(self.clock()), epoch=int(epoch), gen=int(gen), claim=str(int(claim)),
                         readId=read_id, accountFp=self.account, env=self.env, runs="[]", sights="{}", closedBy="", final=False, resolvedAt="")

    def _issue_facts(self, acct, row, left=True):
        """The disputed facts of one row, each with its number ``n`` and its ``id``: this row, number, and everything that was expected and
        shown. ``left``: only those that two lasting receipts have not settled."""
        every = self._kept_facts(row) or []                          # unknown: nobody can settle it, and ``_settled`` keeps the row open
        name, sights = row["RowKey"][len("covissue:"):], self._sights(acct, row, every) if left and every else {}
        return [{**d, "n": n, "id": self._hash(name, n, d)[:32]} for n, d in enumerate(every) if len(sights.get(str(n), ())) < 2]

    def _kept_facts(self, row):
        """Every disputed fact of this row exactly as it was written down, or None: then nobody can say any more which facts these were.
        Never to be mixed up with an empty list of what is left."""
        kept = self._get("covfact:" + row["RowKey"][len("covissue:"):])
        if row["unrecorded"] or kept is None:
            return None
        fields = {k: v for k, v in kept.items() if k not in ("PartitionKey", "RowKey")}
        if self._hash(fields) != row["factsDigest"]:
            return None
        every = [d for n in range(COVERAGE_ISSUE_TEXTS) for d in json.loads(fields.get(f"d{n}") or "[]")]
        return every if every and len(every) == int(row["count"]) else None

    def _sights(self, acct, row, every=None):
        """{fact number: the receipts that settle it}: each an unchanged lasting receipt of a whole read of its own time, by a finished
        run with its own claim, made after the last doubt, and with a row (``covsight:``) that names this dispute and the exact fact shown."""
        names = json.loads(row["runs"])
        if not names:
            return {}
        every = self._issue_facts(acct, row, left=False) if every is None else every
        if not every:
            return {}                                                # its facts are gone or changed: nothing can speak for them any more
        cov, name = self._get("cov:" + row["RowKey"].split(":")[1]), row["RowKey"][len("covissue:"):]
        since = tuple(map(int, cov["doubt"].split("-")[:2])) if cov is not None and cov["doubt"] else (0, 0)
        good = {}
        for i, piece in enumerate(names):
            r, seen = self._get(piece), self._get(f"covsight:{name}:{self._hash(piece)[:32]}")
            if r is not None and seen is not None and seen["piece"] == piece and seen["receipt"] == r["receipt"] and self._piece_good(acct, r) \
                    and tuple(map(int, r["run"].split("-")[:2])) > since:
                good[i] = (r, {k: v for n in range(COVERAGE_ISSUE_TEXTS) for k, v in json.loads(seen.get(f"s{n}") or "{}").items()})
        out = {}
        for n, at in json.loads(row["sights"]).items():
            d, found = every[int(n)], {}
            for i in at:
                if i in good and good[i][0]["since"] <= d["key"] < good[i][0]["to"] and good[i][1].get(n, "").startswith(self._hash(name, int(n), {k: d[k] for k in ("key", "why", "expected", "observed")})[:32]):
                    found[good[i][0]["run"].split("-")[2]] = names[i]        # one for each claim
            out[n] = list(found.values())
        return out

    def _settled(self, acct, row):
        """Whether a resolved row still is: its closing run ended and every one of its receipts is there, unchanged."""
        if row["final"]:                                             # looked at once in full; from then on: nothing of the proof is gone or changed
            pieces = [self._get(x) for x in json.loads(row["runs"])]
            return bool(row.get("proof")) and all(r is not None and self._piece_intact(acct, r) for r in pieces) and row["proof"] == self._proof(row, pieces)
        return self._ended(row["closedBy"]) and self._kept_facts(row) is not None and self._issue_facts(acct, row) == []

    def _proof(self, row, pieces=None):
        """One digest over everything a settled dispute rests on: its facts, every row that says what was shown, and the receipts
        of those reads. Stored at the one full look and compared at every check after it."""
        name = row["RowKey"][len("covissue:"):]
        kept, sights = self._get("covfact:" + name), self._rows(f"covsight:{name}:")
        pieces = [self._get(x) for x in json.loads(row["runs"])] if pieces is None else pieces
        if kept is None or not sights or None in pieces:
            return ""
        return self._hash("coverage_proof", dict(kept), sorted((dict(r) for r in sights), key=lambda r: r["RowKey"]), [dict(r) for r in pieces], row["sights"], row["factsDigest"], int(row["count"]))

    def _issue_rows(self, acct, state, feed=None):
        """Rows of this state; a resolved one is open until the run that closed it ended, and again if a part of its proof is gone."""
        rows = [r for r in self._rows(f"covissue:{feed}:" if feed else "covissue:") if r["baselineAt"] == acct.get("baselineAt")]
        return [r for r in rows if (r["state"] if r["state"] != "resolved" or self._settled(acct, r) else "open") == state]

    def _hole(self, acct, feed, problem, lo, hi, epoch, gen, claim, read_id):
        """One open row for each list and reason: the time that is not proven whole. It only grows until that time was read. A closed
        one stays as it is and the next gets a row of its own, unless it was a read in parts that the same run began and ended well: then nothing had failed."""
        me, name = f"{int(epoch)}-{int(gen)}-{int(claim)}", f"covhole:{feed}:{problem}:"
        rows = [r for r in (self._hole_now(x, me) for x in self._rows(name)) if r["baselineAt"] == acct["baselineAt"]]
        row = next((r for r in rows if r["state"] == "open" or r["closedBy"] == me or problem == "unfinished" and r["openedBy"] == r["closedBy"]), None)
        was, mine = row is not None and row["state"] == "open", row is not None and row["closedBy"] == me      # mine: back with the rest, should this run not end
        again = was or mine
        return self._put(row["RowKey"] if row is not None else name + me, state="open", baselineAt=acct["baselineAt"], problem=problem,
                         since=min(lo, row["since"]) if was else lo, to=max(hi, row["to"]) if was else hi, at=row["at"] if again else _iso(self.clock()),
                         times=int(row["times"]) + 1 if row is not None else 1, readId=read_id if not was or row["readId"] == read_id else "",
                         epoch=int(epoch), gen=int(gen), claim=str(int(claim)), openedBy=row["openedBy"] if again else me,
                         closedBy=me if mine else "", before=row["before"] if mine else "", beforeTo=row["beforeTo"] if mine else "", final=False, resolvedAt="")

    def _hole_now(self, row, me=None):
        """The row as it counts: what a run closed of it is open again if that run did not end. For that run itself it is closed."""
        if row["closedBy"] and not row["final"] and row["closedBy"] != me and not self._ended(row["closedBy"]):
            row.update(state="open", since=min(row["since"], row["before"]), to=max(row["to"], row["beforeTo"]))
        return row

    def _holes(self, acct, feed=None, me=None):
        return [r for r in [self._hole_now(x, me) for x in self._rows(f"covhole:{feed}:" if feed else "covhole:")] if r["state"] == "open" and r["baselineAt"] == acct.get("baselineAt")]

    def _under_way(self, acct, hole):
        """A read in parts that this minute's run is still sending: not finished, and not failed either."""
        cr = self._get("covread:" + hole["RowKey"].split(":")[1])
        return hole["problem"] == "unfinished" and cr is not None and cr["readId"] == hole["readId"] and cr["claim"] == str(acct.get("collectorClaim", "0")) \
            and json.loads(cr["result"])["state"] == "partial" and self.clock() - _utc(cr["startedAt"]) <= COVERAGE_UNDER_WAY

    def _held(self, acct):
        """Every open row, with the digest that names exactly this state of it: what a recovery is about, and its receipt."""
        rows = self._issue_rows(acct, "open") + self._holes(acct) + self._aged(acct)
        history = self._get("covhistory")
        if history is not None and history["state"] == "missing" and history["baselineAt"] == acct.get("baselineAt"):
            rows.append(history)
        return [(r, self._hash({k: v for k, v in r.items() if not (r["RowKey"] == "covhistory" and k == "at")})) for r in rows]

    def _coverage_failed(self, acct, feed, kind, start, end, epoch, gen, claim, scope, fence):
        """A read that was wanted and did not become a whole list: its list and time are open from now on, whatever else this run
        read well, until a whole read of exactly that time. ``dense``: too much for one run, so the next piece is half as long."""
        read_id, ops = self._hash(int(epoch), int(gen), int(claim), feed, kind, _fact_time(start), _fact_time(end), scope), []
        if kind == "dense":
            base = self._cov_fields(acct, self._cov(acct, feed))
            ops.append(self._put("cov:" + feed, **{**base, "step": max(COVERAGE_STEP_MIN, min(int((end - start).total_seconds()), int(base["step"])) // 2)}))
        problem = "read_failed" if kind == "failed" else "answer_not_usable"
        ops.append(self._hole(acct, feed, problem, _fact_time(start), _fact_time(end), epoch, gen, claim, read_id))
        self._finish(acct, ops, **fence)
        return {"state": "narrowed" if kind == "dense" else "refused", "problem": None if kind == "dense" else problem}

    def _cov_fields(self, acct, cov):
        baseline = _fact_time(_utc(acct["baselineAt"]))
        return {k: v for k, v in cov.items() if k not in ("PartitionKey", "RowKey")} if cov is not None else {
            "baselineAt": acct["baselineAt"], "coveredTo": "", "settledTo": baseline, "boundTo": baseline, "newestAt": "", "sweepTo": "", "roundAt": "",
            "sweptAt": "", "cleanSince": "", "problem": "", "problemAt": "", "step": COVERAGE_STEP_FIRST, "history": "open", "probe": "", "checkMost": 1000,
            "need": 1, "needRun": "", "sweptTo": "", "round": 1, "roundFrom": baseline, "start": "[]", "doubt": "", "run": "", "prior": "{}",
            "models": json.dumps(self._coverage_models())}

    def _coverage_moves(self, acct, cov, feed, kind, lo, hi, lines, just_now, oldest, problem, me, issue, scope, shown, read_id, doubted, parts, room):
        now, ops, every, (epoch, gen, claim) = self.clock(), [], [x.split(" ")[0] for x in lines], me.split("-")
        base, askable = self._cov_fields(acct, cov), self._askable_from(acct, now)
        out, full = {"state": "refused" if problem else "complete", "problem": problem or None}, 0       # full: the round this read is a piece of
        if base["run"] != me:                                        # from where to go on if this run does not end
            base.update(run=me, prior=json.dumps({k: base[k] for k in COVERAGE_MOVED}))
        if doubted:
            base["doubt"] = me
        if oldest:                                                   # a new fact, late or not, has to be bound as well
            base["boundTo"] = min(base["boundTo"], oldest[:30])
        if kind == "check":
            base["probe"] = hi                                       # the next one looks at the facts after these, then from the first again
            k = len({d["key"] for r in self._issue_rows(acct, "open", feed) for d in self._issue_facts(acct, r) if lo <= d["key"] < hi})
            base["checkMost"] = max(1, k // 2) if problem else max(2, 2 * k)      # a refused read settles nothing: each dispute has to be read apart from the others
        proven, settle = dict(shown), []
        for r in self._issue_rows(acct, "open", feed) if proven and not problem else ():
            found = {str(d["n"]): d["id"] + proven[d["id"]] for d in self._issue_facts(acct, r) if d["id"] in proven}
            if found:
                settle.append((r, found))
        if problem:
            base.update(problem=problem, problemAt=_iso(now), **({"cleanSince": _fact_time(now)} if issue else {}))
            if not issue:                                            # no fact to name: the time itself is not proven whole
                since = {"recent": base["settledTo"], "sweep": max(base["sweepTo"], askable)}.get(kind, lo) if problem == "gap" else lo
                ops.append(self._hole(acct, feed, problem, min(since, lo), lo if problem == "gap" else hi, epoch, gen, claim, read_id))
            return ops + [self._put("cov:" + feed, **base)] + self._piece(acct, feed, kind, lo, hi, lines, parts, out, me, scope, read_id, "refused")
        for r in [r for r in self._holes(acct, feed, me) if lo <= r["since"] < hi]:
            ops.append(self._upd(r, closedBy=me, before=min(r["since"], r["before"] or r["since"]) if r["closedBy"] == me else r["since"],
                                 beforeTo=max(r["to"], r["beforeTo"]) if r["closedBy"] == me else r["to"], **({"state": "resolved", "resolvedAt": _iso(now)} if r["to"] <= hi else {"since": hi, "readId": ""})))
            base["cleanSince"] = _fact_time(now)
        if len(just_now) <= 30:                                      # room in this transaction: a row whose closing run ended needs no second look any more
            for name in json.loads(base["start"]):
                row = self._get(name)
                if row is not None and not row["seal"] and len(ops) < 8:
                    found = self._round_pieces(acct, feed, name)
                    if found is not None:
                        names = {r["RowKey"] for r in found}
                        ops.append(self._upd(row, seal=self._hash([r["receipt"] for r in found]), skip=json.dumps([r["RowKey"] for r in self._rows(f"covpiece:{feed}:r{int(row['n']):06d}:") if r["RowKey"] not in names])))
            closed = [r for p in ("covhole:", "covissue:") for r in self._rows(f"{p}{feed}:") if r["state"] == "resolved" and not r["final"]
                      and r["RowKey"] not in {o[1]["RowKey"] for o in ops} | {x["RowKey"] for x, _ in settle}
                      and (self._ended(r["closedBy"]) if p == "covhole:" else self._settled(acct, r))]
            if not ops:
                ops += self._out_of_reach(acct, feed, me, now)       # in a transaction that closes nothing else
            ops += [self._upd(r, final=True, **({"proof": self._proof(r)} if r["RowKey"].startswith("covissue:") else {})) for r in closed[:2]]
        if kind == "recent" and base["settledTo"] < askable:         # Fal cannot be asked about this time again, and it was never read
            ops += self._aged_out(acct, feed, base["settledTo"], askable, "never_read")
            base["settledTo"] = askable
        new_models = sorted(set(self._coverage_models()) - set(json.loads(base["models"])))
        if new_models:                       # a new model: the list of requests has to be read for it too; the lists of bills hold every model
            base["models"] = json.dumps(self._coverage_models())
            if feed == "req":
                ops += self._aged_out(acct, feed, _fact_time(_utc(acct["baselineAt"])), askable, "new_model", models=json.dumps(new_models))
                base.update(sweptAt="", sweepTo=askable, roundAt="", need=2, needRun=me, start="[]", roundFrom=askable)
        used = _fact_at(hi) - _fact_at(lo)
        history = kind == "sweep" or kind == "recent" and now - _fact_at(hi) > BALANCE_FRESH      # an ordinary read says nothing about old pieces
        if history and len(every) <= COVERAGE_WINDOW // 4 and used >= timedelta(seconds=int(base["step"])):
            base["step"] = min(COVERAGE_STEP_MAX, int(base["step"]) * 2)
        if kind == "recent":
            settled = max(_fact_time(_utc(acct["baselineAt"])), min(hi, _fact_time(now - COVERAGE_OVERLAP)))
            base.update(coveredTo=max(base["coveredTo"], hi), settledTo=max(base["settledTo"], settled), problem="", problemAt="",
                        newestAt=max(base["newestAt"], every[-1][:30] if every else ""))
            base["boundTo"] = self._bound_to(feed, base["boundTo"], hi, every)
            if base["history"] == "open":
                full = int(base["round"])                            # the first time through: as old as its first piece
                base["roundAt"] = base["roundAt"] or _iso(now)
                if now - _fact_at(hi) <= BALANCE_FRESH:              # once whole; the start needs all of it a second time, by other runs
                    base.update(history="read", need=int(base["need"]) + 1)
                    ops += self._round(acct, feed, base, hi, _iso(now), askable, me)
            elif int(base["need"]) and base["needRun"] != me and lo <= askable:      # this one read holds all of it
                full, base["roundFrom"] = int(base["round"]), lo
                ops += self._round(acct, feed, base, hi, _iso(now), askable, me)
            ops += self._coverage_mark(acct, feed, lo, hi, lines, just_now, epoch, gen, claim, scope, read_id)
        elif kind == "sweep":
            if base["sweepTo"] < askable and (not base["sweptAt"] or now - _utc(base["sweptAt"]) > COVERAGE_SWEEP_MAX_AGE):
                ops += self._aged_out(acct, feed, base["sweepTo"] or askable, askable, "not_read_again")
            full = int(base["round"])
            base.update(sweepTo=hi, roundAt=base["roundAt"] or _iso(now))     # a round is as old as its first piece
            if _fact_at(hi) >= _fact_at(base["settledTo"]) - COVERAGE_OVERLAP:      # the rest was in the last ordinary reads
                base["sweptTo"] = hi
                ops += self._round(acct, feed, base, hi, base["roundAt"], askable, me)
        if full or settle or kind != "recent" or now - _fact_at(hi) > BALANCE_FRESH:
            piece = self._piece(acct, feed, kind, lo, hi, lines, parts, out, me, scope, read_id, f"r{full:06d}" if full else "doubt")
            for r, found in settle[:max(1, min(4, (room - len(ops) - 5) // 2))]:      # the others with the next read
                ops += self._settle(acct, r, found, piece[0][1], me, now)
                base["cleanSince"] = _fact_time(now)                 # a proof for a lost send needs two reads made after this
            ops += piece
        return ops + [self._put("cov:" + feed, **base)]

    def _settle(self, acct, row, found, piece, me, now):
        """One receipt speaks for these disputes of one row: {number: dispute ID and digest of the fact shown}."""
        name, rest, fields = row["RowKey"][len("covissue:"):], sorted(found.items(), key=lambda x: int(x[0])), {}
        for n in range(0, len(rest), 250):
            fields[f"s{n // 250}"] = _canon_json(dict(rest[n:n + 250]))
        sights = {n: [x for x in at if self._get(x)["run"] != me][-2:] for n, at in self._sights(acct, row).items()}
        for n in found:
            sights[n] = [*sights.get(n, []), piece["RowKey"]][-2:]
        sights = {n: at for n, at in sights.items() if at}
        runs, left = sorted({x for at in sights.values() for x in at}), int(row["count"]) - sum(len(at) == 2 for at in sights.values())
        return [self._new(f"covsight:{name}:{self._hash(piece['RowKey'])[:32]}", piece=piece["RowKey"], receipt=piece["receipt"], at=_iso(now), **fields),
                self._upd(row, runs=json.dumps(runs), sights=_canon_json({n: [runs.index(x) for x in at] for n, at in sights.items()}), left=left, final=False,
                          **(dict(state="resolved", closedBy=me, resolvedAt=_iso(now)) if left == 0 else dict(state="open", closedBy="", resolvedAt="")))]

    def _round(self, acct, feed, base, to, begun, askable, me):
        """One more time all of it was read; its own row names the round. After a start or a new model ``start`` keeps the two
        rounds that the record rests on, and it counts only when nothing more is needed."""
        name, need = f"covround:{feed}:{int(base['round']):06d}:{me}", max(0, int(base["need"]) - 1)
        if int(base["need"]):
            base["start"] = json.dumps([*json.loads(base["start"]), name][-2:])
        row = self._new(name, n=int(base["round"]), since=base["roundFrom"], to=to, run=me, baselineAt=acct["baselineAt"], at=_iso(self.clock()), seal="", skip="[]")
        base.update(need=need, needRun=me, sweptAt="" if need else begun, sweepTo=askable, roundAt="", round=int(base["round"]) + 1, roundFrom=askable)
        return [row]

    def _piece(self, acct, feed, kind, lo, hi, lines, parts, out, me, scope, read_id, tag):
        """The lasting receipt of one complete read: created once, never changed. The facts are in their own rows; this binds them.
        ``tag``: the round it is a piece of, or "doubt", or "refused"."""
        name = f"covpiece:{feed}:{tag}:{lo}:{me}-{read_id[:16]}"
        body = {"feed": feed, "kind": kind, "since": lo, "to": hi, "count": len(lines), "digest": _lines_digest(lines), "parts": parts, "state": out["state"],
                "problem": out["problem"] or "", "run": me, "readId": read_id, "scope": scope, "models": json.dumps(self._coverage_models()),
                "baselineAt": acct["baselineAt"], "accountFp": self.account, "env": self.env, "at": _iso(self.clock())}
        return [self._new(name, **body, receipt=self._hash(name, body))]

    def _piece_intact(self, acct, row):
        """Whether a receipt is whole and unchanged, of this account and baseline, and of a read that was accepted."""
        body = {k: v for k, v in row.items() if k not in ("PartitionKey", "RowKey", "receipt")}
        return self._hash(row["RowKey"], body) == row["receipt"] and row["state"] == "complete" and row["baselineAt"] == acct.get("baselineAt") \
            and (row["accountFp"], row["env"]) == (self.account, self.env)

    def _piece_good(self, acct, row):
        """An intact receipt whose run ended."""
        return self._piece_intact(acct, row) and self._ended(row["run"])

    def _round_pieces(self, acct, feed, name, again=False):
        """The receipts of one round, if they join by themselves from the baseline to its end and name every model of today (a list of
        bills has no models); else None. Once every run in it has ended the round is sealed: then a look needs only its own receipts."""
        row = self._get(name)
        if row is None or row["baselineAt"] != acct.get("baselineAt"):
            return None
        skip, at, out = json.loads(row["skip"]), _fact_time(_utc(acct["baselineAt"])), []
        for r in self._rows(f"covpiece:{feed}:r{int(row['n']):06d}:"):       # in the order of their time
            if r["RowKey"] in skip or not self._piece_intact(acct, r) or (again or not row["seal"]) and not self._ended(r["run"]) \
                    or feed == "req" and not set(self._coverage_models()) <= set(json.loads(r["models"])):
                continue
            out.append(r)
            if r["since"] <= at < r["to"]:
                at = r["to"]
        return out if at >= row["to"] and (not row["seal"] or row["seal"] == self._hash([r["receipt"] for r in out])) else None

    def _start_proven(self, acct, feed, cov, again=False):
        """Whether this list was read whole twice: two rounds, each with its own unbroken chain of receipts, no claim in both."""
        names = json.loads(cov["start"])
        rounds = [self._round_pieces(acct, feed, name, again) for name in names]
        if len(rounds) != 2 or None in rounds:
            return False
        one, two = [{r["run"].split("-")[2] for r in x} for x in rounds]
        return not one & two

    def _pieces_whole(self, acct):
        """For activation and Resume: both rounds of the start, every run in them looked up again, and then all lasting
        receipts joined from the baseline to the end of the last one, for each list."""
        for feed in COVERAGE_FEEDS:
            cov, at = self._cov(acct, feed), _fact_time(_utc(acct["baselineAt"]))
            if not self._start_proven(acct, feed, cov, again=True):
                return False
            for r in sorted((r for r in self._rows(f"covpiece:{feed}:") if r["state"] == "complete"), key=lambda r: r["since"]) if cov["sweptTo"] else ():
                if r["since"] <= at < r["to"] and self._piece_good(acct, r):
                    at = r["to"]
            if at < cov["sweptTo"]:
                return False
        return True

    def _aged_out(self, acct, feed, since, to, why, **more):
        """Fal can no longer be asked about this time: kept on record, never assumed to be empty.
          never_read      open, and no read closes it: Fal cannot prove anything about it any more
          new_model       the time before a model was added: open. That nothing was billed does not show that nothing was asked for
          read_twice_not_again   a last read of it failed, and two rounds had read it whole: part of the residual that ADMIN has to accept
          not_read_again  it was read whole once, only not a last time: the late bill that ADMIN's accepted risk is about"""
        key = f"covaged:{feed}:{why}:{since}:{to}" + (":" + self._hash(more["models"])[:16] if "models" in more else "")      # each time and each model has its own row
        if since >= to or self._get(key) is not None:
            return []
        return [self._new(key, state={"not_read_again": "read_before", "read_twice_not_again": "residual"}.get(why, "open"), baselineAt=acct["baselineAt"],
                          problem="aged_out", since=since, to=to, why=why, at=_iso(self.clock()), **more)]

    def _aged(self, acct):
        """Open for good; also a residual whose two reads are not both on record any more, whatever ADMIN accepted before."""
        return [r for r in self._rows("covaged:") if r["baselineAt"] == acct.get("baselineAt") and (r["state"] == "open" or r["state"] == "residual" and not self._twice_whole(acct, r))]

    def _twice_whole(self, acct, row):
        return bool(row.get("proof")) and row["proof"] == self._twice_proof(acct, json.loads(row["receipts"]))

    def _coverage_mark(self, acct, feed, lo, hi, lines, just_now, epoch, gen, claim, scope, read_id):
        """The receipt of one run that read a list up to its own time: bound to that run's observation, claim and scope, and to
        every field of every fact in it."""
        obs = self._get(f"ev:obs:e{int(epoch):010d}-g{int(gen):012d}")
        if obs is None or obs.get("ok") is not True or _fact_time(_utc(obs["receivedAt"])) != hi:
            return []
        row = self._get("covgen:" + hi)
        mine = {"epoch": int(epoch), "gen": int(gen), "claim": str(int(claim)), "scope": scope, "baselineAt": acct["baselineAt"], "accountFp": self.account, "env": self.env}
        if row is not None and any(row[k] != v for k, v in mine.items()):
            return []                                                # another run's receipt stays as it is
        feeds = json.loads(row["feeds"]) if row is not None else {}
        if feed in feeds:
            return []
        feeds[feed] = {"from": lo, "count": len(lines), "digest": _lines_digest(lines), "readId": read_id}
        ops = [self._put("covgen:" + hi, **mine, feeds=json.dumps(feeds, sort_keys=True))]
        history = self._get("covhistory")
        old = self._get(f"ev:recon:r-{epoch}-g{gen}")                # the old list of this same run, while it is still read too
        if set(feeds) == set(COVERAGE_FEEDS) and (history is None or history["baselineAt"] != acct["baselineAt"] or old is not None and old.get("readStatus") == "read"
                                                  or history["state"] == "missing" and self.clock() - _utc(history["at"]) >= COVERAGE_HISTORY_EVERY):
            lost = self._history_lost(acct, [(feed, f) for f in just_now])                # once: all that the ledger knew before is in the new record
            row = dict(state="missing" if lost else "complete", baselineAt=acct["baselineAt"], problem="history_missing" if lost else "",
                       count=len(lost), digest=self._hash(lost), facts=json.dumps(lost[:20]))
            ops.append(self._put("covhistory", **row, at=_iso(self.clock())))
        if self.residual_accepted and self.residual_accepted == self._residual_terms(acct) and self._get("covresidual:" + self.residual_accepted) is None:
            ops.append(self._new("covresidual:" + self.residual_accepted, at=_iso(self.clock()), baselineAt=acct["baselineAt"], days=COVERAGE_ASKABLE.days))
        return ops

    def _recorded_by(self, row, baseline, kind=""):
        """Whether the ledger had this row before its baseline. The writer puts its own time only on bills and runs. A tag and an ended
        request (``kind``) are only ever created, never changed: for them the storage's own time of the row counts, strictly before the
        baseline, if the row still has exactly the content it was written with. Azure changes that time with every later write."""
        if row.get("committedAt"):
            return _utc(row["committedAt"]) <= baseline
        at = (getattr(row, "metadata", None) or {}).get("timestamp")
        return bool(kind) and row["RowKey"] == f"ev:{kind}:{row.get('key')}" and row.get("canon") == self._canon(kind, row) \
            and isinstance(at, datetime) and at.utcoffset() is not None and at + COMMIT_CLOCK_SKEW < baseline

    def _history_lost(self, acct, just_now=()):
        """R246: every fact the ledger already had since the baseline that the lasting record does not hold exactly so. Fal's first
        answer is not assumed to be whole, and a list of IDs is not enough: each source is compared with its own list.
          ev:bill      every recorded bill, whoever made it: the same bill in the list of bills, with request, model and amount
          ev:tag       every tagged bill: in the tagged list, with request, model, tag and time
          ev:reqterm   every request that ended: in the list of requests, with model and the same end
          attempt      every request we sent, and reqbind, every one bound to a shot: in the list of requests, and as what we sent:
                       the same shot and attempt in both of our rows, its time, its model in every list and, where it was billed,
                       its tag. A second request of one attempt always holds (``second:``): both stay on record, and no read clears it, only
                       ADMIN's own resolution of what it cost
          ev:recon     every ID an older whole read showed: a request in the list of requests; a billed ID in the list its own
                       recorded row came from. If the ledger has none, nothing says what it was: the ID alone settles nothing
        A row may be older than the baseline. It counts as older only if it was recorded before it, by the writer's own time
        or the storage's (``_recorded_by``); a time that Fal gave it is no proof of that. That a later read does not show it is the disagreement itself and excuses nothing."""
        baseline, facts = _utc(acct["baselineAt"]), {f: {} for f in COVERAGE_FEEDS}
        ends = {r["RowKey"][len("seenend:"):]: (r["endedAt"], r["status"]) for r in self._rows("seenend:")}
        for feed in COVERAGE_FEEDS:
            for r in self._rows(f"seen:{feed}:"):
                key = r["RowKey"][len(f"seen:{feed}:"):]
                facts[feed][key] = [key[:30], key[31:], r["rid"], r["endpoint"], *(ends.get(key, ("", "")) if feed == "req" else (r["value"], ""))]
        for feed, f in just_now:                                     # written by this very command
            facts[feed][f[0] + ":" + f[1]] = f
        bills, requests = {f[1]: f for f in facts["bill"].values()}, {f[2]: f for f in facts["req"].values()}
        tags, ids = {(f[4], f[2], f[3], _fact_at(f[0])) for f in facts["tag"].values()}, {feed: {f[2] for f in facts[feed].values()} for feed in facts}
        mine = lambda r: r.get("accountFp") == self.account and r.get("env") == self.env       # noqa: E731
        lost, recons = set(), []
        for r in self._rows("ev:recon:"):
            if r.get("windowStart") == acct["baselineAt"] and mine(r) and r.get("readStatus") == "read":
                try:
                    recons.append((_utc(r["windowEnd"]), set(json.loads(r["requestIds"])), set(json.loads(r["billedIds"]))))
                except (ValueError, TypeError, KeyError):
                    lost.add("unreadable:" + r["RowKey"])
        older = lambda r, kind="": self._recorded_by(r, baseline, kind)      # noqa: E731
        recorded = set()
        for r in filter(mine, self._evidence("bill")):
            f, cost = bills.get(r["RowKey"][len("ev:bill:"):]), r["cost_estimate_nano_usd"]
            recorded.add(r["request_id"])
            if f is None and older(r):
                continue
            if f is None or f[2:4] != [r["request_id"], r["endpoint_id"]] or not (f[4] == cost or cost == UNTRUSTED):
                lost.add("bill:" + r["request_id"] + ":" + r["RowKey"][len("ev:bill:"):])
        tagged = set()
        for r in filter(mine, self._evidence("tag")):
            tagged.add(r["request_id"])
            if older(r, "tag") and r["request_id"] not in ids["tag"]:
                continue
            if (r["token"], r["request_id"], r["endpoint_id"], _utc(r["timestamp"])) not in tags:
                lost.add("tag:" + r["request_id"] + ":" + r["token"])
        for r in filter(mine, self._evidence("reqterm")):
            f = requests.get(r["request_id"])
            if f is None and older(r, "reqterm"):
                continue
            if f is None or f[3] != r["endpoint_id"] or not f[4] or _fact_at(f[4]) != _utc(r["ended_at"]) or f[5] != str(r["status_code"]):
                lost.add("ended:" + r["request_id"])
        for _, shown, billed in recons:
            lost |= {"req:" + x for x in shown - ids["req"]}
            lost |= {"bill:" + x for x in billed & recorded - ids["bill"]} | {"tag:" + x for x in billed & tagged - ids["tag"]}
            lost |= {"unknown:" + x for x in billed - recorded - tagged}
        latest = self.clock() - COVERAGE_LIST_LAG
        attempts = {a["RowKey"]: a for a in self._rows("attempt:") if a.get("sendingAt") and baseline <= _utc(a["sendingAt"]) < latest}
        binds = {b["RowKey"][len("reqbind:"):]: b for b in self._rows("reqbind:")}
        sends = {a["requestId"]: a for a in attempts.values() if a.get("requestId")}
        sends.update({rid: attempts[b["attempt"]] for rid, b in binds.items() if b.get("attempt") in attempts})
        each = Counter(a["RowKey"] for a in sends.values())
        models = {}                                                  # request -> every model that any of the three lists names for it
        for f in (f for feed in facts.values() for f in feed.values()):
            models.setdefault(f[2], set()).add(f[3])
        for rid, a in sends.items():
            if a.get("requestId") not in (None, "", rid) or not a.get("requestId") and each[a["RowKey"]] > 1:
                lost.add("second:" + rid)
            f, b, item = requests.get(rid), binds.get(rid), self._get(a.get("item") or "")
            if f is None:
                lost.add("req:" + rid)
            elif b is None or item is None or (b.get("item"), b.get("attempt")) != (a["item"], a["RowKey"]) \
                    or models[rid] != {item.get("endpoint")} or not -COVERAGE_SEND_SPREAD <= _fact_at(f[0]) - _utc(a["sendingAt"]) <= COVERAGE_SEND_SPREAD \
                    or any(x[0] and x[1] == rid and x[0] != a.get("tagToken") for x in tags):
                lost.add("send:" + rid)                              # Fal knows this ID, but as something else than what we sent
        return sorted(lost)

    def _explained(self, feed, row, items):
        """Whether this fact belongs to one of our shots: the request is bound to it, for the same model, and a tag is that shot's own."""
        bind = self._get("reqbind:" + row["rid"])
        if bind is None or not bind.get("item"):
            return False
        item = items[bind["item"]] if bind["item"] in items else items.setdefault(bind["item"], self._get(bind["item"]))
        if item is None or item.get("endpoint") != row["endpoint"]:
            return False
        return feed != "tag" or not row["value"] or (self._get(bind.get("attempt") or "") or {}).get("tagToken") == row["value"]

    def _bound_to(self, feed, since, end, every):
        """Up to where every fact belongs to one of the ledger's shots: the time of the first that does not, or ``end``."""
        rows, items = {r["RowKey"][len(f"seen:{feed}:"):]: r for r in self._between(f"seen:{feed}:{since}", f"seen:{feed}:{end}")}, {}
        for key in sorted(rows.keys() | {k for k in every if since <= k}):
            if key not in rows or not self._explained(feed, rows[key], items):       # one written by this command: the next read looks
                return key[:30]
        return end

    def _unbound(self, acct):
        """Whether any fact since the baseline belongs to none of the ledger's shots."""
        items = {}
        for feed in COVERAGE_FEEDS:
            cov = self._cov(acct, feed)
            if cov is None or not all(self._explained(feed, r, items) for r in self._between(f"seen:{feed}:{cov['boundTo']}", f"seen:{feed}:~")):
                return True
        return False

    def _residual_terms(self, acct):
        """What ADMIN accepts when he accepts that Fal cannot be asked about older bills: this account, baseline and limit, and each piece
        whose last read failed, with the receipts of its two earlier reads (``_out_of_reach``). Another such piece, or a receipt that is
        gone or changed, is another value: what was accepted before does not cover it."""
        pieces = sorted(r["RowKey"] + " " + (r["proof"] if self._twice_whole(acct, r) else "not whole") for r in self._rows("covaged:") if r["state"] == "residual" and r["baselineAt"] == acct.get("baselineAt"))
        return self._hash("coverage_residual", self.account, self.env, acct.get("baselineAt"), COVERAGE_ASKABLE.days, *pieces)

    def _coverage_problem(self, acct):
        """None while all three lists are covered from the baseline to now without a gap or a doubt; else one fixed word."""
        now = self.clock()
        for r in self._issue_rows(acct, "open"):
            return r["problem"]                                      # at once, and until exactly these facts were shown again
        for r in self._holes(acct):
            if not self._under_way(acct, r):
                return r["problem"]
        if self._aged(acct):
            return "aged_out"
        for feed in COVERAGE_FEEDS:
            cov = self._cov(acct, feed)
            if cov is None or not cov["coveredTo"]:
                return (cov["problem"] if cov is not None else "") or "missing"
            if json.loads(cov["models"]) != self._coverage_models():
                return "scope_changed"
            if now - _fact_at(cov["coveredTo"]) > BALANCE_FRESH:
                return cov["problem"] or "stale"
            if not cov["sweptAt"] or now - _utc(cov["sweptAt"]) > COVERAGE_SWEEP_MAX_AGE:
                return "not_read_again"
            if not self._start_proven(acct, feed, cov):
                return "start_unproven"                              # a receipt of one of the two rounds is missing or changed
        history = self._get("covhistory")
        if history is None or history["baselineAt"] != acct.get("baselineAt"):
            return "missing"
        if history["state"] == "missing":
            return "history_missing"
        if now - _utc(acct["baselineAt"]) > COVERAGE_ASKABLE and self.residual_accepted != self._residual_terms(acct):
            return "residual_undecided"
        return None if self._last_mark(acct) is not None else "last_read_incomplete"

    def _last_mark(self, acct):
        """The receipt of the last run that ended, if that run read all three lists; else None. Only the newest run may still be
        going on, and only as long as one can take; any other one without its end died, and what it did not read is not known."""
        epoch, last = int(acct.get("collectorEpoch", 0)), int(acct.get("lastObsGeneration", 0))
        obs = self._get(f"ev:obs:e{epoch:010d}-g{last:012d}") if last > 0 else None
        if obs is None:
            return None
        if self._get(f"ev:tick:d-{epoch}-g{last}") is None:
            if last < 2 or self.clock() - _utc(obs["receivedAt"]) > COVERAGE_UNDER_WAY or self._get(f"ev:tick:d-{epoch}-g{last - 1}") is None:
                return None
            last, obs = last - 1, self._get(f"ev:obs:e{epoch:010d}-g{last - 1:012d}")
        return self._receipt(acct, obs, epoch, last)

    def _receipt(self, acct, obs, epoch, gen):
        """The whole receipt of one run, or None. It has to carry the claim that ended that run."""
        row = self._get("covgen:" + _fact_time(_utc(obs["receivedAt"]))) if obs is not None else None
        mine = {"epoch": epoch, "gen": gen, "baselineAt": acct.get("baselineAt"), "accountFp": self.account, "env": self.env, "scope": coverage_scope(self._coverage_models())}
        tick = self._get(f"ev:tick:d-{epoch}-g{gen}")
        if row is None or any(row[k] != v for k, v in mine.items()) or set(json.loads(row["feeds"])) != set(COVERAGE_FEEDS) or tick is not None and tick.get("claim") != row["claim"]:
            return None
        return row

    def _receipt_digest(self, row):
        """The identity of one receipt: its run, claim, account, baseline, models and window, every fact of the three lists, and
        the finished tick of the same claim. None while that run has not ended."""
        tick = self._get(f"ev:tick:d-{row['epoch']}-g{row['gen']}")
        if tick is None or tick.get("claim") != row["claim"] or not tick.get("committedAt"):
            return None
        return self._hash("coverage_receipt", dict(row), self._canon("tick", tick), tick["claim"], tick["committedAt"])

    def read_coverage(self, caller):
        """Collector, Api: how far each list is covered, and the next reads that are wanted. ``from`` reaches back to what is
        settled (a list is settled two hours after its time), the first send of the plan that is being built, and the newest
        fact known, so that an empty answer can never pass for a good one. ``to`` null: up to now. ``next``: pieces to read on
        their own, the most urgent first: the place of a contradiction, then history not read yet, oldest first, then history to
        be read again. Each is small enough for one run; ``dense`` makes the next one smaller. ``terms``: requests of an open
        plan whose end the ledger does not have. ``oldList``: whether the old list of every ID can still be read beside it: only so
        long is there a way back to it. ``held``: the open rows, each with the digest of its present state. ``back``: what the rollout has to find true right before
        it may go back to a 5.4.4 writer; ``ok`` only if all of it is."""
        self._role(caller, ROLE_COLLECT, ROLE_API)
        acct, now = self._begin(), self.clock()
        if acct.get("baselineSet") is not True:
            return None
        baseline, askable, feeds, urgent, behind, again = _fact_time(_utc(acct["baselineAt"])), self._askable_from(acct, now), {}, [], [], []
        fence, attempts, again_from = self._fence(acct), [], self._again_from(acct, now)
        if fence:
            attempts = [a for a in self._rows(f"attempt:{fence['approvalId']}:") if a.get("sendingAt")]
        floor = [_fact_time(min(_utc(a["sendingAt"]) for a in attempts) - timedelta(minutes=5))] if attempts else []
        for feed in COVERAGE_FEEDS:
            cov = self._cov(acct, feed)
            c = self._cov_fields(acct, cov)
            step = timedelta(seconds=int(c["step"]))
            since = max(askable, min([c["settledTo"], *([c["newestAt"]] if c["newestAt"] else [])]))
            live = now - _fact_at(c["settledTo"]) <= COVERAGE_LIVE
            if live:
                since = max(askable, min([since, *floor]))
            feeds[feed] = {"coveredTo": c["coveredTo"] or None, "from": since, "to": None if live else _fact_time(min(_fact_at(max(c["settledTo"], askable)) + step, now - COVERAGE_LIVE / 2)),
                           "problem": (c["problem"] or None) if cov is not None else "missing", "sweptAt": c["sweptAt"] or None}
            waiting = [d for r in self._issue_rows(acct, "open", feed) for d in self._issue_facts(acct, r) if d["key"] >= again_from and not (live and d["key"] >= since and not c["problem"])]
            waiting = sorted(waiting, key=lambda d: (d["key"] < c["probe"], d["key"]))[:int(c["checkMost"])]       # on from where the last look ended
            if waiting:
                first = _fact_at(waiting[0]["key"][:30])
                last = max((d for d in waiting if d["key"] >= waiting[0]["key"] and _fact_at(d["key"][:30]) < first + step), key=lambda d: d["key"])
                lo, hi = first, _fact_at(last["key"][:30]) + timedelta(microseconds=1)
                if any(d["why"] == "our_request_missing" for d in waiting):
                    lo, hi = max(_fact_at(again_from), lo - timedelta(minutes=1)), min(now, hi + COVERAGE_LIST_LAG)
                urgent.append({"feed": feed, "kind": "check", "from": _fact_time(lo), "to": self._fitting(feed, _fact_time(lo), _fact_time(hi))})
            else:
                for r in [r for r in self._holes(acct, feed) if again_from <= r["since"] < since][:1]:          # a later one is in what is read next anyway
                    urgent.append({"feed": feed, "kind": "check", "from": r["since"], "to": self._fitting(feed, r["since"], _fact_time(min(_fact_at(r["to"]), _fact_at(r["since"]) + step)))})
            if not live:
                behind.append({"feed": feed, "kind": "recent", "from": since, "to": feeds[feed]["to"]})
            elif c["history"] == "read":
                lo = max(c["sweepTo"], askable)
                hi = min(_fact_time(_fact_at(lo) + step), c["settledTo"])
                if lo < hi:
                    again.append((c["sweptAt"], {"feed": feed, "kind": "sweep", "from": lo, "to": self._fitting(feed, lo, hi)}))       # the list whose last round is oldest
        tags = self._evidence("tag") if attempts else []
        terms = {a["requestId"] for a in attempts if a.get("requestId")} | {x for a in attempts for x in self._tag_linked(a, tags)}
        terms = [x for x in sorted(terms) if self._get("ev:reqterm:t-" + x) is None]
        return {"baselineAt": acct["baselineAt"], "feeds": feeds, "problem": self._coverage_problem(acct), "residual": self._residual_terms(acct),
                "next": urgent + sorted(behind, key=lambda x: x["from"]) + [x for _, x in sorted(again, key=lambda x: x[0])],
                "terms": terms[:50], "oldList": len(self._rows("reqbind:")) <= COVERAGE_OLD_LIST, "back": self._way_back(acct),
                "held": [{"row": r["RowKey"], "digest": digest, "problem": r["problem"], "count": int(r.get("count", 0))} for r, digest in self._held(acct)[:20]]}

    def _fitting(self, feed, lo, hi):
        """How much of [lo, hi) fits into one read, by the facts already known from there. A piece that turned out too large would be
        an open gap, and a busy day that was read before must not stop new work each time it is read again."""
        rows = self._between(f"seen:{feed}:{lo}", f"seen:{feed}:{hi}")
        if len(rows) > COVERAGE_AGAIN[feed]:
            end = _fact_time(_fact_at(rows[COVERAGE_AGAIN[feed]]["RowKey"][len(f"seen:{feed}:"):][:30]))
            return end if end > lo else hi
        return hi

    def _way_back(self, acct):
        """Facts, not a permission: whether the record of 5.4.4 holds everything this one holds, and nothing is open."""
        if len(self._rows("reqbind:")) > COVERAGE_OLD_LIST:
            return {"ok": False, "fits": False, "open": len(self._held(acct))}
        seen, last = {f: self._rows(f"seen:{f}:") for f in COVERAGE_FEEDS}, None
        ids = {f: {r["rid"] for r in seen[f]} for f in seen}
        for gen in range(int(acct.get("lastObsGeneration", 0)), max(0, int(acct.get("lastObsGeneration", 0)) - 10), -1):
            row = self._get(f"ev:recon:r-{int(acct.get('collectorEpoch', 0))}-g{gen}")
            if row is not None and row.get("readStatus") == "read" and row.get("windowStart") == acct["baselineAt"]:
                last = row
                break
        known = lambda feed, r: self._not_in_ledger(feed, [r["RowKey"][len(f"seen:{feed}:"):][:30], r["RowKey"][len(f"seen:{feed}:"):][31:], r["rid"], r["endpoint"], r["value"], ""])[0] == ""      # noqa: E731
        facts = {"fits": max(len(x) for x in ids.values()) <= COVERAGE_OLD_LIST,
                 "sameRequests": last is not None and set(json.loads(last["requestIds"])) == ids["req"],
                 "sameBills": last is not None and set(json.loads(last["billedIds"])) == ids["bill"] | ids["tag"],
                 "booked": all(known(f, r) for f in ("bill", "tag") for r in seen[f]),
                 "tagsKnown": all(r["value"] for r in seen["tag"]),          # 5.4.4 has no row for a bill of the tagged list without our tag
                 "nothingOpen": not self._held(acct) and self._coverage_problem(acct) is None, "explained": not self._unbound(acct), "idle": self._idle(acct)}
        return {"ok": all(facts.values()), **facts, "open": len(self._held(acct)),
                "oldReadRun": f"{last['epoch']}-{last['gen']}" if last is not None else None, "oldReadTo": last["windowEnd"] if last is not None else None}

    def _recon_row(self, acct, obs, epoch, obs_gen):
        """The reconciliation of one generation. With coverage in force it is the mark that all three lists were covered to
        that run's own time, in the form the checks already use; what was seen is checked from the lasting facts."""
        if self.coverage != "enforce":
            return self._get(f"ev:recon:r-{epoch}-g{obs_gen}")
        row = self._receipt(acct, obs, epoch, obs_gen)
        return None if row is None else {"epoch": epoch, "gen": obs_gen, "windowStart": row["baselineAt"], "windowEnd": obs["receivedAt"], "readStatus": "read",
                                         "requestIds": "[]", "billedIds": "[]", "accountFp": row["accountFp"], "env": row["env"]}

    def _two_covered_reads(self, acct, sent, now, floor):
        """``_two_agreeing_reads`` from the lasting record. Every covered read was already proven to hold each fact known from
        its time, so here: nothing unexplained, no contradiction since, and two finished runs at least an hour apart that both
        read all three lists back to before the send, each with something in it that had to be there. The identities of the two
        receipts, or None."""
        if self._coverage_problem(acct) is not None or self._unbound(acct):
            return None
        clean = max(self._cov(acct, feed)["cleanSince"] for feed in COVERAGE_FEEDS)
        mine = {"baselineAt": acct["baselineAt"], "accountFp": self.account, "env": self.env, "scope": coverage_scope(self._coverage_models())}
        rows = [r for r in self._between("covgen:" + max(_fact_time(sent), clean) + "~", "covgen:~") if all(r[k] == v for k, v in mine.items())]

        def good(r):
            feeds = json.loads(r["feeds"])
            if set(feeds) != set(COVERAGE_FEEDS) or any(feeds[f]["from"] > _fact_time(floor) for f in feeds) or not (feeds["req"]["count"] and feeds["bill"]["count"]):
                return False
            return self._receipt_digest(r) is not None and self._read_finished({"epoch": r["epoch"], "gen": r["gen"], "windowEnd": _iso(_fact_at(r["RowKey"][len("covgen:"):]))}, floor)
        if not rows or not good(rows[-1]):
            return None
        latest, end = rows[-1], _fact_at(rows[-1]["RowKey"][len("covgen:"):])
        if (latest["epoch"], latest["gen"]) != (int(acct.get("collectorEpoch", 0)), int(acct.get("lastObsGeneration", 0))) \
                or latest["claim"] != str(acct.get("collectorClaim", "0")) or end < sent + ABSENCE_WINDOW \
                or end > now + FUTURE_SKEW or now - end > ABSENCE_READ_MAX_AGE:
            return None
        for r in reversed(rows[:-1]):
            if sent + ABSENCE_READ_GAP <= _fact_at(r["RowKey"][len("covgen:"):]) <= end - ABSENCE_READ_GAP and r["claim"] != latest["claim"] and good(r):
                return [self._receipt_digest(r), self._receipt_digest(latest)]       # kept with the proof
        return None

    def _idle(self, acct):
        if self._fence(acct) is not None or acct.get("admissionStopped") is not True \
                or acct.get("dispatchStopped") is not True:
            return False
        if any(a.get("state") == "active" for a in self._rows("approval:")):
            return False
        if any(a["state"] in (CREATED, SENDING) for a in self._rows("attempt:")):
            return False
        for it in self._rows("item:"):
            # 5.5 (R210): with key versions on, a shot that Fal ended without a clip is over as well. Nothing of it is under way:
            # its attempt and its plan are closed above. Without this, one failed shot would hold every key change for good
            if it.get("sent") is True and it["state"] not in (CLOSED if getattr(self, "bind_sends", False) else (FINAL,)):
                return False
        return True

    def activation_challenge(self, caller, token, *, operation_id, purpose):
        acct = self._begin()
        args = dict(purpose=purpose)
        if (r := self._op_replay(operation_id, "activation_challenge", args)) is not None:
            return r["result"]
        act = self._activation(acct)
        uti = self._owner(caller, token, *self._owner_terms(acct, "activation_challenge", args))
        if purpose not in ("activate", "reverify", "replace"):
            raise LedgerRefused("invalid_request")
        if acct.get("baselineSet") is not True or acct.get("freezeId"):
            raise LedgerRefused("not_ready")
        if purpose == "activate" and act is not None:
            raise LedgerRefused("activation_exists")
        if purpose == "reverify" and (act is None or act.get("state") != "active"):
            raise LedgerRefused("activation_missing")
        if purpose == "replace" and (act is None or act.get("state") != "revoked" or not self._idle(acct)):
            raise LedgerRefused("not_idle")
        cid = uuid.uuid4().hex
        nonce = secrets.token_hex(16)
        result = {"challengeId": cid, "nonce": nonce,
                  "expiresAt": _iso(self.clock() + timedelta(minutes=15))}
        ops = uti + [self._new("challenge:" + cid, purpose=purpose, nonce=nonce, state="open",
                               baselineId=acct.get("baselineAt") or "", activationId=(act or {}).get("RowKey", ""),
                               stopVersion=int(acct.get("stopVersion", 0)), expiresAt=result["expiresAt"],
                               epoch=int(acct.get("collectorEpoch", 0))),
                     self._audit("activationChallenge", caller, challenge=cid, purpose=purpose, uti=token.uti)]
        prior = self._get("challenge:" + (acct.get("challengeId") or "")) if acct.get("challengeId") else None
        if prior is not None and prior.get("state") == "open":
            ops.append(self._upd(prior, state="superseded"))
        self._finish(acct, ops + self._op_new(operation_id, "activation_challenge", args, result), challengeId=cid)
        return result

    def _open_challenge(self, acct, challenge_id, nonce=None):
        ch = self._get("challenge:" + challenge_id) if type(challenge_id) is str and challenge_id else None
        if ch is None or ch.get("state") != "open" or acct.get("challengeId") != challenge_id:
            _diag("activation_check", challenge_id=challenge_id, predicate="challenge_missing_or_superseded", outcome="refused", retryable=False)
            raise LedgerRefused("challenge_stale")
        remaining = _utc(ch["expiresAt"]) - self.clock()
        if remaining <= timedelta(0) or (nonce is not None and ch["nonce"] != nonce):
            _diag("activation_check", challenge_id=challenge_id, predicate="challenge_stale",
                  remaining_ms=int(remaining.total_seconds()*1000), outcome="refused", retryable=False)
            raise LedgerRefused("challenge_stale")
        _diag("activation_check", challenge_id=challenge_id, predicate="challenge_open",
              remaining_ms=int(remaining.total_seconds()*1000), outcome="valid")
        if ch["purpose"] == "reverify" and int(ch["stopVersion"]) != int(acct.get("stopVersion", 0)):
            _diag("activation_check", challenge_id=challenge_id, predicate="stop_version_changed", outcome="refused", retryable=False)
            raise LedgerRefused("challenge_stale")      # a Stop invalidates a re-verification
        if int(ch.get("epoch", -1)) != int(acct.get("collectorEpoch", 0)):
            _diag("activation_check", challenge_id=challenge_id, predicate="collector_epoch_changed", outcome="refused", retryable=False)
            raise LedgerRefused("challenge_stale")      # v3 build H3: an epoch roll voids the challenge
        return ch

    def _attest(self, caller, role, challenge_id, nonce, which, payload):
        self._role(caller, role)
        acct = self._begin()
        self._open_challenge(acct, challenge_id, nonce)
        key = f"att:{challenge_id}:{which}"
        digest = request_digest(which, payload)
        prior = self._get(key)
        if prior is not None:
            if prior["digest"] == digest and prior["callerOid"] == caller.oid:
                return None
            raise LedgerRefused("attestation_exists")
        self._finish(acct, [self._new(key, digest=digest, payload=_canon_json(payload), callerOid=caller.oid,
                                      at=_iso(self.clock())),
                            self._audit("attest", caller, challenge=challenge_id, which=which)])
        return None

    def attest_render(self, caller, *, challenge_id, nonce, key_id_fp, vault_version, deployment):
        if not (type(key_id_fp) is str and SHA256_RE.fullmatch(key_id_fp) and type(vault_version) is str
                and vault_version and isinstance(deployment, dict)
                and set(deployment) == {"imageDigest", "revision", "clientId"}):
            raise LedgerRefused("invalid_request")
        return self._attest(caller, ROLE_DISPATCH["long-video"], challenge_id, nonce, "render",
                            {"keyIdFp": key_id_fp, "vaultVersion": vault_version, "deployment": deployment})

    def _read_keys_end(self, scope, pp):
        """5.4: when the first of the team's read keys ends, as Fal said at the last key check; "" if not known.
        For a warning only: nothing is ever decided on it."""
        ends = pp.get("keyEnds") or {}
        named = [ends.get(k["keyIdFp"]) for k in (scope or {}).get("readKeys", [])]
        try:
            return min(named, key=datetime.fromisoformat) if named and all(type(x) is str for x in named) else ""
        except (ValueError, TypeError):
            return ""

    def attest_key_policy(self, caller, *, challenge_id, nonce, found, key_list_digest, obs_gen, team_fp=None,
                          key_id_fp=None, effective=None, key_ends=None):
        if type(found) is not bool or not (type(key_list_digest) is str and SHA256_RE.fullmatch(key_list_digest)):
            raise LedgerRefused("invalid_request")
        epoch, obs_d, rec_d = self._evidence_identity(self.account_row(), obs_gen)
        return self._attest(caller, ROLE_COLLECT, challenge_id, nonce, "policy",
                            {"found": found, "teamFp": team_fp, "keyIdFp": key_id_fp, "effective": effective,
                             "keyListDigest": key_list_digest, "obsGen": obs_gen, "epoch": epoch,
                             "obsDigest": obs_d, "reconDigest": rec_d, **({"keyEnds": key_ends} if key_ends else {})})

    def _evidence_identity(self, acct, obs_gen):
        """v3 build H3: (collector epoch, content digest of that generation's observation row,
        content digest of its reconciliation row). Bound into the policy attestation, hence into the
        evidence digest the owner confirms; rechecked at activation and Resume."""
        epoch = int(acct.get("collectorEpoch", 0))
        if type(obs_gen) is not int or obs_gen <= 0:
            raise LedgerRefused("evidence_incomplete")
        obs = self._get(f"ev:obs:e{epoch:010d}-g{obs_gen:012d}")
        rec = self._recon_row(acct, obs, epoch, obs_gen)
        if obs is None or rec is None:
            raise LedgerRefused("evidence_incomplete")
        if self.coverage == "enforce":                   # R246: what the three lists really held, fact by fact, and that run's own end
            digest = self._receipt_digest(self._receipt(acct, obs, epoch, obs_gen))
            if digest is None:
                raise LedgerRefused("evidence_incomplete")
            return epoch, self._canon("obs", obs), digest
        return epoch, self._canon("obs", obs), self._canon("recon", rec)

    def _same_evidence(self, acct, pp):
        if self._evidence_identity(acct, pp["obsGen"]) != (pp.get("epoch"), pp.get("obsDigest"), pp.get("reconDigest")):
            _diag("activation_check", predicate="attested_evidence_digest_changed", generation=pp["obsGen"], outcome="refused", retryable=False)
            raise LedgerRefused("evidence_changed")

    def _attestations(self, challenge_id):
        r, p = self._get(f"att:{challenge_id}:render"), self._get(f"att:{challenge_id}:policy")
        if r is None or p is None:
            raise LedgerRefused("activation_invalid")
        return r, json.loads(r["payload"]), p, json.loads(p["payload"])

    FAL_POLICY_FIELDS = {"mode", "permissions", "expiresAt"}

    @staticmethod
    def _policy_digest(scope):
        return request_digest("render_policy", scope["approvedRender"]) if scope else ""

    @staticmethod
    def _need_format(acct):
        """5.4 rollback barrier. ``format54At`` is written once and for good by the owner's first
        ``accept_key_policy``, before anything a release before 5.4 cannot read. Without it every such write is
        refused: here a per-shot approval and an activation; in the API every quote and picture (``read_key_policy``)."""
        if not acct.get("format54At"):
            raise LedgerRefused("format_not_enabled")

    def _activated_endpoints(self, act):
        """The Fal endpoints an activation covers. Since 5.4 it is bound to the approved policy, which must still
        be the one in force. An activation from before 5.4 keeps the limits its owner recorded with it."""
        if not act.get("approvedPolicyDigest"):
            return (json.loads(act.get("dashboard") or "null") or {}).get("endpoints") or []
        scope = self._scope()
        if self._policy_digest(scope) != act["approvedPolicyDigest"]:
            raise LedgerRefused("activation_mismatch")
        return scope["approvedRender"]["endpoints"]

    def accept_key_policy(self, caller, token, *, operation_id):
        """5.4: the owner's one-time acceptance that a key's model and address limits are not checked, for exactly
        the approved policy in force. A changed policy needs a new one. It activates nothing."""
        acct = self._begin()
        if (r := self._op_replay(operation_id, "accept_key_policy", {})) is not None:
            return r["result"]
        uti = self._owner(caller, token, *self._owner_terms(acct, "accept_key_policy", {}))
        scope = self._scope()
        if scope is None:
            raise LedgerRefused("scope_missing")
        digest = self._policy_digest(scope)
        if self._get("keyrisk:" + digest) is not None:
            raise LedgerRefused("policy_already_accepted")
        result = {"policyDigest": digest}
        self._finish(acct, uti + [self._new("keyrisk:" + digest, statement=KEY_POLICY_STATEMENT,
                                            approvedRender=_canon_json(scope["approvedRender"]),
                                            ownerOid=token.oid, at=_iso(self.clock())),
                                  self._audit("acceptKeyPolicy", caller, digest=digest, uti=token.uti)]
                     + self._op_new(operation_id, "accept_key_policy", {}, result),
                     **({} if acct.get("format54At") else {"format54At": _iso(self.clock())}))
        return result

    def _policy_ok(self, rp, pp, scope):
        """What Fal itself reports, via the collector's attestation: the key is in this team and is the one in
        the vault, Custom mode, exactly the approved permissions, expiry in range. Fal does not report a key's
        model or address limits (ticket #95576); since 5.4 the owner accepts that once for each approved policy
        (``accept_key_policy``) in place of a screenshot for every key."""
        if pp["found"] is not True or pp["teamFp"] != self.account or pp["keyIdFp"] != rp["keyIdFp"]:
            return "key_not_in_team"
        eff, ar = pp["effective"], scope["approvedRender"]
        if not isinstance(eff, dict) or set(eff) != self.FAL_POLICY_FIELDS or eff["mode"] != "custom":
            return "policy_shape"
        if eff["permissions"] != ar["permissions"]:
            return "policy_mismatch"
        exp = _utc(eff["expiresAt"])
        if exp - ACTIVATION_MARGIN <= self.clock() or exp > self.clock() + timedelta(days=ar["maxLifetimeDays"]):
            return "expiry"
        return None

    def challenge_snapshot(self, acct, challenge_id):
        r, rp, p, pp = self._attestations(challenge_id)
        obs = self._get(f"ev:obs:e{int(acct.get('collectorEpoch', 0)):010d}-g{int(pp['obsGen'] or 0):012d}")
        return {"renderDigest": r["digest"], "policyDigest": p["digest"], "obsGen": pp["obsGen"],
                "balanceNano": (obs or {}).get("balanceNano"),
                "evidenceDigest": request_digest("evidence", {"render": r["digest"], "policy": p["digest"],
                                                              "obsGen": pp["obsGen"], "epoch": pp.get("epoch"),
                                                              "obsDigest": pp.get("obsDigest"),
                                                              "reconDigest": pp.get("reconDigest")})}

    def record_activation(self, caller, token, *, operation_id, challenge_id, replaces=None):
        acct = self._begin()
        args = dict(challenge_id=challenge_id, replaces=replaces)
        if (r := self._op_replay(operation_id, "record_activation", args)) is not None:
            return r["result"]
        uti = self._owner(caller, token, *self._owner_terms(acct, "record_activation", args))
        ch = self._open_challenge(acct, challenge_id)
        _, rp, _, pp = self._attestations(challenge_id)
        current = self._activation(acct)
        if ch["purpose"] == "activate":
            if current is not None or replaces is not None:
                raise LedgerRefused("activation_exists")
            first = True
        elif ch["purpose"] == "replace":
            if current is None or current.get("state") != "revoked" or replaces != current["RowKey"]:
                raise LedgerRefused("activation_invalid")
            if not self._idle(acct):
                raise LedgerRefused("not_idle")
            if rp["keyIdFp"] == current["keyIdFp"] and not (rp["vaultVersion"] == current["vaultVersion"] and self._key_may_return(acct, current)):
                raise LedgerRefused("activation_invalid")
            first = False
        else:
            raise LedgerRefused("challenge_stale")
        if ch["baselineId"] != acct.get("baselineAt"):
            raise LedgerRefused("challenge_stale")
        scope = self._scope()
        self._need_format(acct)
        policy = self._policy_digest(scope)
        if self._get("keyrisk:" + policy) is None:
            raise LedgerRefused("policy_not_accepted")
        bad = self._policy_ok(rp, pp, scope)
        if bad is not None:
            _diag("activation_check", challenge_id=challenge_id, predicate=bad, outcome="refused", retryable=False)
            raise LedgerRefused("activation_invalid")
        self._same_evidence(acct, pp)
        self._recon_evidence(acct, pp["obsGen"], first=first)
        aid = "activation:" + uuid.uuid4().hex
        result = {"activationId": aid}
        ops = uti + [self._new(aid, state="active", keyIdFp=rp["keyIdFp"], vaultVersion=rp["vaultVersion"],
                               deployment=_canon_json(rp["deployment"]), effective=_canon_json(pp["effective"]),
                               approvedPolicyDigest=policy,
                               expiresAt=pp["effective"]["expiresAt"], baselineId=acct.get("baselineAt"),
                               replaces=replaces or ""),
                     self._upd(ch, state="used"),
                     self._audit("recordActivation", caller, activation=aid, uti=token.uti)]
        self._finish(acct, ops + self._op_new(operation_id, "record_activation", args, result),
                     activationId=aid[len("activation:"):], challengeId="", readKeysEndAt=self._read_keys_end(scope, pp))
        return result

    def revoke_activation(self, caller, token, *, operation_id, activation_id):
        acct = self._begin()
        args = dict(activation_id=activation_id)
        if (r := self._op_replay(operation_id, "revoke_activation", args)) is not None:
            return r["result"]
        uti = self._owner(caller, token, *self._owner_terms(acct, "revoke_activation", args))
        act = self._activation(acct)
        if act is None or act["RowKey"] != "activation:" + str(activation_id) or act.get("state") != "active":
            raise LedgerRefused("activation_missing")
        if acct.get("admissionStopped") is not True or acct.get("dispatchStopped") is not True:
            raise LedgerRefused("not_stopped")
        if any(a["state"] in (CREATED, SENDING) for a in self._rows("attempt:")):
            raise LedgerRefused("attempt_open")
        self._finish(acct, uti + [self._upd(act, state="revoked"),
                                  self._audit("revokeActivation", caller, activation=activation_id, uti=token.uti)]
                     + self._op_new(operation_id, "revoke_activation", args, None))

    def _resume_reverify(self, acct, challenge_id):
        """§10.3: Resume needs a single-use re-verification bound to the activation and Stop version."""
        act = self._activation(acct)
        if act is None:
            raise LedgerRefused("activation_missing")
        if act.get("state") != "active":
            raise LedgerRefused("activation_revoked")
        if _utc(act["expiresAt"]) - ACTIVATION_MARGIN <= self.clock():
            raise LedgerRefused("activation_expired")
        ch = self._open_challenge(acct, challenge_id)
        if ch["purpose"] != "reverify" or ch["activationId"] != act["RowKey"]:
            raise LedgerRefused("challenge_stale")
        _, rp, _, pp = self._attestations(challenge_id)
        if (rp["keyIdFp"] != act["keyIdFp"] or rp["vaultVersion"] != act["vaultVersion"]
                or _canon_json(rp["deployment"]) != act["deployment"] or pp["found"] is not True
                or pp["keyIdFp"] != act["keyIdFp"] or _canon_json(pp["effective"]) != act["effective"]):
            raise LedgerRefused("activation_mismatch")
        self._activated_endpoints(act)                   # 5.4: the policy it was made for is still in force
        self._same_evidence(acct, pp)
        self._recon_evidence(acct, pp["obsGen"], first=False)
        if self._capacity(self._state(acct)[0]) < self.reserve:
            raise LedgerRefused("insufficient_capacity")
        return [self._upd(ch, state="used")]

    def read_challenge(self, caller, *, challenge_id):
        self._role(caller, ROLE_COLLECT, ROLE_DISPATCH["long-video"], ROLE_API)
        acct = self._begin()
        ch = self._get("challenge:" + challenge_id) if type(challenge_id) is str and challenge_id else None
        if ch is None:
            raise LedgerRefused("not_found")
        out = {"purpose": ch["purpose"], "state": ch["state"], "expiresAt": ch["expiresAt"]}
        if caller.role != ROLE_API:
            out["nonce"] = ch["nonce"]
        r, p = self._get(f"att:{challenge_id}:render"), self._get(f"att:{challenge_id}:policy")
        if r is not None:
            out["renderDigest"] = r["digest"]
            out["keyIdFp"] = json.loads(r["payload"])["keyIdFp"]
        if p is not None:
            out["policyDigest"] = p["digest"]
        if caller.role == ROLE_API and r is not None and p is not None:
            out["snapshot"] = self.challenge_snapshot(acct, challenge_id)
        return out

    def read_activation(self, caller):
        self._role(caller, ROLE_API, ROLE_DISPATCH["long-video"], ROLE_SETTLE)
        act = self._activation(self._begin())
        if act is None:
            return None
        return {"activationId": act["RowKey"], "state": act["state"], "keyIdFp": act["keyIdFp"],
                "vaultVersion": act["vaultVersion"], "deployment": json.loads(act["deployment"]),
                "effective": json.loads(act["effective"]),
                "dashboard": json.loads(act.get("dashboard") or "null"),
                "approvedPolicyDigest": act.get("approvedPolicyDigest") or None, "expiresAt": act["expiresAt"],
                "baselineId": act["baselineId"]}

    def read_key_policy(self, caller):
        """5.4, Api: the approved key policy in force, when the owner accepted its unchecked part (None: not yet),
        and when the first record only 5.4 can read was written (after it, no rollback to an earlier release)."""
        self._role(caller, ROLE_API)
        acct, scope = self._begin(), self._scope()
        row = self._get("keyrisk:" + self._policy_digest(scope)) if scope else None
        return {"approvedRender": scope["approvedRender"] if scope else None,
                "policyDigest": self._policy_digest(scope) or None, "acceptedAt": row["at"] if row else None,
                "format54At": acct.get("format54At") or None,
                "readKeysEndAt": (self.read_keys_end() if self.read_keys_end else acct.get("readKeysEndAt")) or None}

    def read_freeze(self, caller):
        self._role(caller, ROLE_COLLECT, ROLE_API)
        acct = self._begin()
        # The collector's window context: an active freeze (corroboration scans from team creation
        # and from the freeze) or, after the baseline, the reconciliation window start.
        scope = self._scope()
        fr = self._get("freeze:" + acct["freezeId"]) if acct.get("freezeId") else None
        if fr is None and acct.get("baselineSet") is not True:
            return None
        return {"freezeId": acct["freezeId"] if fr is not None else None,
                "freezeAt": fr["freezeAt"] if fr is not None else None,
                "epoch": int(fr["epoch"]) if fr is not None else None,
                "scopeKey": fr["scopeKey"] if fr is not None else None,
                "teamCreatedAt": scope["teamCreatedAt"] if scope is not None else None,
                "baselineAt": acct.get("baselineAt") if acct.get("baselineSet") is True else None}

    # ------------------------------------------------------------------ v3: shared gates and receipts
    def _pilot_long(self, lane):
        return self.pilot and lane == "long-video"

    @staticmethod
    def _fence(acct):
        raw = acct.get("lvFence") or ""
        return json.loads(raw) if raw else None

    def _activation(self, acct):
        aid = acct.get("activationId") or ""
        return self._get("activation:" + aid) if aid else None

    def _g2_g3(self, acct, *, key_id_fp=None, vault_version=None, deployment=None, bind=False):
        """G2 (no freeze active) and G3 (baseline plus a current, unrevoked, unexpired activation).
        With a credential binding (``mark_sending``), all three must equal the activation."""
        if acct.get("freezeId"):
            raise LedgerRefused("freeze_active")
        if acct.get("baselineSet") is not True:
            raise LedgerRefused("not_ready")
        act = self._activation(acct)
        if act is None:
            raise LedgerRefused("activation_missing")
        if act.get("state") != "active":
            raise LedgerRefused("activation_revoked")
        if _utc(act["expiresAt"]) - ACTIVATION_MARGIN <= self.clock():
            raise LedgerRefused("activation_expired")
        self._activated_endpoints(act)                   # 5.4: approval and every send, against the policy in force
        if bind or key_id_fp is not None or vault_version is not None or deployment is not None:
            if (key_id_fp != act["keyIdFp"] or vault_version != act["vaultVersion"]
                    or _canon_json(deployment) != act["deployment"]):
                raise LedgerRefused("activation_mismatch")
        return act

    def _op_replay(self, operation_id, command, args):
        """§7 receipts: the same operation and payload returns the stored result (no change); the
        same operation with another payload is refused. None when the operation is new."""
        if operation_id is None:
            return None
        if type(operation_id) is not str or not 0 < len(operation_id) <= 200:
            raise LedgerRefused("invalid_request")
        row = self._get("op:" + operation_id)
        if row is None:
            return None
        if row["requestDigest"] != request_digest(command, args):
            raise LedgerRefused("operation_conflict")
        REPLAYED.set(True)
        return {"result": json.loads(row["result"])}

    def _op_new(self, operation_id, command, args, result):
        if operation_id is None:
            return []
        return [self._new("op:" + operation_id, command=command, requestDigest=request_digest(command, args),
                          result=_canon_json(result), committedAt=_iso(self.clock()))]

    def read_op(self, caller, *, operation_id):
        self._role(caller, ROLE_API)
        row = self._get("op:" + operation_id) if type(operation_id) is str and operation_id else None
        if row is None:
            raise LedgerRefused("not_found")
        return {"requestDigest": row["requestDigest"], "result": json.loads(row["result"]),
                "committedAt": row["committedAt"]}

    # ------------------------------------------------------------------ v3: shot chain (G5) and bind (§8)
    def _attempts_of(self, item_key):
        return [a for a in self._rows("attempt:") if a.get("item") == item_key]

    def _predecessor(self, item):
        """G5: item n > 0 may start only after item n-1 is final AND archived."""
        idx = item_index(item["RowKey"])
        if idx == 0:
            return None
        prev = self._get(f"item:{item['approval']}:{idx - 1:03d}")
        failed = (prev is None or prev["state"] in (UNRESOLVED, RELEASED)
                  or (lambda b: b is not None and not b.get("statusUrl"))(self._get("bind:" + prev["RowKey"]))
                  or any(a["state"] in (UNKNOWN, BURNED) for a in self._attempts_of(prev["RowKey"])))
        if failed:
            raise LedgerRefused("predecessor_failed")          # the chain stops (owner cancel or reconcile)
        if prev["state"] != FINAL or self._get("archive:" + prev["RowKey"]) is None:
            raise LedgerRefused("predecessor_open")
        return None

    def _bind_receipt(self, item, att, request_id, status_url, response_url, ops):
        """§8: a create-only bind receipt when this request ID binds uniquely to this item."""
        key = item["RowKey"]
        bound = self._get("reqbind:" + request_id)
        bound_here = (bound is not None and bound.get("item") == key) or any(
            op[0] == "create" and op[1]["RowKey"] == "reqbind:" + request_id and op[1].get("item") == key
            for op in ops)
        latest = dict(item)
        for op in ops:
            if op[0] == "update" and op[1].get("RowKey") == key:
                latest = op[1]
        if not bound_here or latest.get("conflict") is True or json.loads(latest.get("requests", "[]")) != [request_id]:
            return []                                         # recorded, not bound (bindStatus: rejected)
        if self._get("bind:" + key) is not None:
            return []
        canon = canonical_locators(item["endpoint"], request_id)
        ok = canon is not None and status_url == canon[0] and response_url == canon[1]
        bind_id = sha256(f"{key}|{att['RowKey']}|{request_id}".encode()).hexdigest()
        approval = self._must("approval:" + item["approval"], "approval_missing")
        return [self._new("bind:" + key, bindId=bind_id, approvalId=item["approval"], item=key,
                          payloadDigest=item["digest"], attemptId=att["RowKey"], requestId=request_id,
                          endpoint=item["endpoint"], statusUrl=canon[0] if ok else "",
                          responseUrl=canon[1] if ok else "", acceptedAt=_iso(self.clock()),
                          project=approval.get("project", "")),
                self._new("bindid:" + bind_id, item=key)]

    def bind_status(self, att):
        """§6: none | rejected | bound_no_locator | adoptable, for an attempt row."""
        if att.get("state") != SUBMITTED or not att.get("requestId"):
            return "none"
        bind = self._get("bind:" + att["item"])
        if bind is None or bind.get("attemptId") != att["RowKey"]:
            return "rejected"
        return "adoptable" if bind.get("statusUrl") else "bound_no_locator"

    def read_bind(self, caller, *, item_key):
        self._role(caller, ROLE_ADOPT_LONG, ROLE_SETTLE, ROLE_API)
        row = self._get("bind:" + item_key) if type(item_key) is str else None
        if row is None or (caller.role == ROLE_ADOPT_LONG and not item_key.startswith("item:")):
            raise LedgerRefused("not_found")
        out = {k: row[k] for k in ("bindId", "approvalId", "item", "payloadDigest", "attemptId", "requestId",
                                   "endpoint", "acceptedAt")}
        out["statusUrl"] = row["statusUrl"] or None
        out["responseUrl"] = row["responseUrl"] or None
        return out

    # ------------------------------------------------------------------ v3: archive receipt (§9.2)
    def _complete_ops(self, approval_id, *, final_now=None, archived_now=None):
        """Approval -> complete once every item is final and archived (whichever comes second)."""
        approval = self._get("approval:" + approval_id)
        if approval is None or approval.get("state") != "active":
            return []
        for it in self._rows(f"item:{approval_id}:"):
            final = it["state"] == FINAL or it["RowKey"] == final_now
            archived = it["RowKey"] == archived_now or self._get("archive:" + it["RowKey"]) is not None
            if not (final and archived):
                return []
        return [self._upd(approval, state="complete", closedAt=_iso(self.clock()))]

    def record_archive(self, caller, *, bind_id, blob_key, blob_etag, size_bytes, sha256_hex, key_use=None):
        """``key_use`` (5.5, R211; only from ``ledger_key_versions``): the loaded key that fetched the clip. AdoptLong's only write. No money, dispatch or approval rights."""
        self._role(caller, ROLE_ADOPT_LONG)
        acct = self._begin()
        if not (type(bind_id) is str and SHA256_RE.fullmatch(bind_id)):
            raise LedgerRefused("invalid_request")
        if not (type(size_bytes) is int and 0 < size_bytes <= 2**40 and type(sha256_hex) is str
                and SHA256_RE.fullmatch(sha256_hex) and type(blob_etag) is str and 0 < len(blob_etag) <= 200
                and type(blob_key) is str):
            raise LedgerRefused("invalid_request")
        idx = self._get("bindid:" + bind_id)
        bind = self._get("bind:" + idx["item"]) if idx is not None else None
        if bind is None or bind.get("bindId") != bind_id:
            raise LedgerRefused("bind_missing")
        if not bind.get("statusUrl"):
            raise LedgerRefused("bind_not_adoptable")
        key = bind["item"]
        if blob_key != archive_path(bind["project"], bind["approvalId"], item_index(key) + 1, bind_id):
            raise LedgerRefused("archive_path_invalid")
        payload = {"bindId": bind_id, "blobKey": blob_key, "blobEtag": blob_etag, "sizeBytes": size_bytes,
                   "sha256": sha256_hex}
        prior = self._get("archive:" + key)
        if prior is not None:
            if all(prior.get(k) == v for k, v in payload.items()):
                return {"archived": True}
            raise LedgerRefused("archive_exists")
        ops = [self._new("archive:" + key, item=key, committedAt=_iso(self.clock()), **payload, **(key_use or {})),
               self._audit("recordArchive", caller, item=key)]
        ops += self._complete_ops(bind["approvalId"], archived_now=key)
        self._finish(acct, ops)
        return {"archived": True}

    def read_archive(self, caller, *, item_key):
        self._role(caller, ROLE_ADOPT_LONG, ROLE_SETTLE, ROLE_API)
        row = self._get("archive:" + item_key) if type(item_key) is str else None
        if row is None:
            raise LedgerRefused("not_found")
        return {k: row[k] for k in ("item", "bindId", "blobKey", "blobEtag", "sizeBytes", "sha256", "committedAt")}

    # ------------------------------------------------------------------ 5.3: the final receipt
    def record_final(self, caller, *, approval_id, blob_key, blob_etag, size_bytes, sha256_hex):
        """The adopter's assembly receipt for a finished video, write-once, outside the video container.
        Only for a complete long-video plan whose every shot has an archive receipt, only at the plan's
        own path. It moves no money and opens no send."""
        self._role(caller, ROLE_ADOPT_LONG)
        acct = self._begin()
        if not (type(approval_id) is str and 0 < len(approval_id) <= 200 and type(blob_key) is str
                and type(size_bytes) is int and 0 < size_bytes <= 2**40 and type(sha256_hex) is str
                and SHA256_RE.fullmatch(sha256_hex) and type(blob_etag) is str and ETAG_RE.fullmatch(blob_etag)):
            raise LedgerRefused("invalid_request")
        approval = self._must("approval:" + approval_id, "approval_missing")
        if approval.get("lane") != "long-video" or approval.get("state") != "complete":
            raise LedgerRefused("approval_not_complete")
        if blob_key != final_path(approval["project"], approval_id):
            raise LedgerRefused("final_path_invalid")
        items = self._rows(f"item:{approval_id}:")
        if not items or any(it["state"] != FINAL or self._get("archive:" + it["RowKey"]) is None for it in items):
            raise LedgerRefused("approval_not_complete")
        payload = {"blobKey": blob_key, "blobEtag": blob_etag, "sizeBytes": size_bytes, "sha256": sha256_hex}
        prior = self._get("final:" + approval_id)
        if prior is not None:
            if all(prior.get(k) == v for k, v in payload.items()):
                return {"recorded": True}
            raise LedgerRefused("final_exists")
        self._finish(acct, [self._new("final:" + approval_id, approvalId=approval_id, project=approval["project"],
                                      committedAt=_iso(self.clock()), **payload),
                            self._audit("recordFinal", caller, approval=approval_id)])
        return {"recorded": True}

    def read_final(self, caller, *, approval_id):
        self._role(caller, ROLE_ADOPT_LONG, ROLE_API)
        row = self._get("final:" + approval_id) if type(approval_id) is str and approval_id else None
        if row is None:
            raise LedgerRefused("not_found")
        return {k: row[k] for k in ("approvalId", "project", "blobKey", "blobEtag", "sizeBytes", "sha256", "committedAt")}

    def read_pending_finals(self, caller):
        """Complete long-video plans closed in the last FINAL_DISCOVERY without a final receipt that are due
        for a try: the adopter's restart-safe work list, whether or not the plan still holds the fence.
        Fewest tries first, then newest, so plans that keep failing can never hide one that has not been
        tried (``start_final_try`` records each try and when the next one is due)."""
        self._role(caller, ROLE_ADOPT_LONG)
        floor, out = self.clock() - FINAL_DISCOVERY, []
        for a in self._rows("approval:"):
            if a.get("lane") != "long-video" or a.get("state") != "complete" or not a.get("closedAt"):
                continue
            aid = a["RowKey"][len("approval:"):]
            tried = self._get("finaltry:" + aid) or {}
            if _utc(a["closedAt"]) >= floor and self._get("final:" + aid) is None \
                    and (not tried or _utc(tried["nextAt"]) <= self.clock()):
                out.append((int(tried.get("tries", 0)), -_utc(a["closedAt"]).timestamp(), aid))
        return {"approvals": [aid for _, _, aid in sorted(out)[:FINAL_PAGE]]}

    def start_final_try(self, caller, *, approval_id):
        """Recorded BEFORE a video is joined, so a run that is killed half-way also counts as a try and the
        next run starts with another plan. Refused while the plan is not due."""
        self._role(caller, ROLE_ADOPT_LONG)
        acct = self._begin()
        approval = self._must("approval:" + approval_id, "approval_missing")
        if approval.get("lane") != "long-video" or approval.get("state") != "complete":
            raise LedgerRefused("approval_not_complete")
        if self._get("final:" + approval_id) is not None:
            raise LedgerRefused("final_exists")
        row, now = self._get("finaltry:" + approval_id), self.clock()
        if row is not None and _utc(row["nextAt"]) > now:
            raise LedgerRefused("not_due")
        tries = int(row["tries"]) + 1 if row is not None else 1
        fields = dict(tries=tries, nextAt=_iso(now + FINAL_BACKOFF[min(tries, len(FINAL_BACKOFF)) - 1]))
        self._finish(acct, [self._new("finaltry:" + approval_id, **fields) if row is None else self._upd(row, **fields),
                            self._audit("startFinalTry", caller, approval=approval_id, tries=tries)])
        return {"tries": tries}

    # ------------------------------------------------------------------ 5.3: automatic closing and recovery
    def _stall_reason(self, approval_id, approval):
        """Why an active plan can never send another shot or complete, or None. Never while an attempt is
        open, never while an unknown send can still be proven, never for a conflict (the owner resolves it)."""
        items = self._rows(f"item:{approval_id}:")
        attempts = self._rows(f"attempt:{approval_id}:")
        if any(a["state"] in (CREATED, SENDING, UNKNOWN) and not a.get("absenceProvenAt") for a in attempts) or \
                any(it.get("conflict") is True for it in items):
            return None
        if any(a.get("absenceProvenAt") for a in attempts):
            return "fal_refused" if any(a.get("falStatus") in FAL_REFUSED for a in attempts) else "send_lost"
        if any(it["state"] == UNRESOLVED for it in items):
            return "shot_failed"
        if any(it["state"] == PAUSED_PRICE for it in items):
            return "price_changed"
        if any(a["state"] == BURNED for a in attempts):
            return "send_lost"
        for it in items:
            bind = self._get("bind:" + it["RowKey"])
            if bind is not None and not bind.get("statusUrl"):
                return "clip_unavailable"                    # G5 refuses the next shot for the same reason
        now, cutoff = self.clock(), _utc(approval["cutoff"])
        if cutoff <= now and any(it["state"] == ADMITTED and it.get("sent") is not True for it in items):
            return "cutoff_passed"
        if cutoff + UNARCHIVED_GRACE <= now and items and all(it["state"] == FINAL for it in items) and \
                any(self._get("archive:" + it["RowKey"]) is None for it in items):
            return "clip_unavailable"
        return None

    def close_stalled(self, caller, *, approval_id):
        """Settle: close a plan that cannot go on to new sends (state ``cancelled``, with the reason). It is
        exactly a cancel decided from the ledger's own rows: it releases nothing by itself, and the fence
        still waits for every sent shot (``release_fence``)."""
        self._role(caller, ROLE_SETTLE)
        acct = self._begin()
        approval = self._must("approval:" + approval_id, "approval_missing")
        if approval.get("lane") != "long-video" or approval.get("state") != "active":
            raise LedgerRefused("not_stalled")
        reason = self._stall_reason(approval_id, approval)
        if reason is None:
            raise LedgerRefused("not_stalled")
        self._finish(acct, [self._upd(approval, state="cancelled", closedAt=_iso(self.clock()), closeReason=reason),
                            self._audit("closeStalled", caller, approval=approval_id, reason=reason)])
        return {"reason": reason}

    def adopt_proven_request(self, caller, *, attempt_key):
        """Settle: a send whose reply was lost, later proven by the provider's own records. The attempt must
        be ``unknown`` with a provider-terminal record, and tagged billing must join exactly that one request
        to its private tag, with no ambiguity. Then the attempt gets the ID and canonical locators it would
        have had. Nothing is sent, and no hold changes except by the ordinary settlement rule."""
        self._role(caller, ROLE_SETTLE)
        acct = self._begin()
        att = self._must(attempt_key, "attempt_missing")
        item = self._must(att["item"], "item_missing")
        rid = self._provable(att, item)
        if rid is None:
            raise LedgerRefused("not_recoverable")
        canon = canonical_locators(item["endpoint"], rid)
        ops = [self._upd(att, state=SUBMITTED, requestId=rid, reason="reply_lost_proven"),
               self._audit("adoptProvenRequest", caller, attempt=attempt_key, request=rid)]
        ops, changes = self._bind_requests(acct, item, att, [rid], ops)
        ops += self._bind_receipt(item, att, rid, canon[0], canon[1], ops)
        self._finish(acct, ops, **changes)
        return {"requestId": rid}

    def _provable(self, att, item):
        """The one request ID proven for an unknown long-video send, or None."""
        if att["state"] != UNKNOWN or att.get("requestId") or not att.get("providerTerminal") \
                or not att.get("sendingAt") or att.get("lane") != "long-video" or item.get("conflict") is True \
                or item["state"] != ADMITTED or self._get("bind:" + item["RowKey"]) is not None \
                or self._get("tagamb:" + att["tagToken"]) is not None:
            return None
        rid = json.loads(att["providerTerminal"])["requestId"]
        bound = self._get("reqbind:" + rid)
        if self._tagged_ids(att, item) != [rid] or self._tag_linked(att, self._evidence("tag")) != {rid} \
                or (bound is not None and bound.get("item") != item["RowKey"]) \
                or not set(json.loads(item.get("requests") or "[]")) <= {rid} \
                or canonical_locators(item["endpoint"], rid) is None:
            return None
        return rid

    def _never_arrived(self, acct, att, item):
        """D1: True only when the provider's complete records prove this lost send never became a request.
        Every condition is rechecked inside ``settle_never_arrived``'s transaction; any doubt is False.

        - the attempt has no request ID, terminal record, bind, tag link or tag ambiguity;
        - the account has no unmatched money, open conflict or open bill anomaly;
        - the latest collector run, to at least ABSENCE_WINDOW after the send, and an earlier run at least
          ABSENCE_READ_GAP before it are two complete reads that agree (``_two_agreeing_reads``)."""
        if att["state"] not in (UNKNOWN, BURNED) or att.get("lane") != "long-video" or not att.get("sendingAt") \
                or att.get("requestId") or att.get("providerTerminal") or att.get("absenceProvenAt") \
                or item.get("sent") is not True or item["state"] not in (ADMITTED, UNRESOLVED) \
                or item.get("conflict") is True or json.loads(item.get("requests") or "[]") \
                or json.loads(item.get("rejectedRequests") or "[]") or self._get("bind:" + item["RowKey"]) is not None:
            return False
        sent, now = _utc(att["sendingAt"]), self.clock()
        if now < sent + ABSENCE_WINDOW:
            return False
        if self._get("tagamb:" + att["tagToken"]) is not None or self._tag_linked(att, self._evidence("tag")) \
                or _n(acct.get("unmatchedNano", "0")) != 0 or self._open_conflicts() \
                or any(b.get("resolved") is not True for b in self._rows("billanomaly:")):
            return False
        return self._two_agreeing_reads(acct, sent, now, item["RowKey"])

    def _two_agreeing_reads(self, acct, sent, now, item_key):
        """Two complete, independent reads that agree with each other and with everything already known.

        A read is one collector generation. It is COMPLETE when that run finished (its tick row, with its own
        writer-issued claim), its balance was accepted, and it read the tagged feed back to before the send and
        the whole request list and both billing feeds since a baseline before the send. The lists only ever
        grow, so a complete read must also contain every ID any earlier read showed, every request the ledger
        had sent and every bill it had recorded by then. A read that lacks one CONTRADICTS the record: it
        proves nothing, and neither does any read before it. Two empty lists agree about nothing."""
        baseline, floor = acct.get("baselineAt"), sent - timedelta(minutes=1)
        if not baseline or _utc(baseline) > floor:
            return False
        if self.coverage == "enforce":
            return self._two_covered_reads(acct, sent, now, floor) is not None
        rows = [r for r in self._rows("ev:recon:") if r.get("accountFp") == self.account and r.get("env") == self.env
                and r.get("windowStart") == baseline and r.get("readStatus") == "read"]
        rows.sort(key=lambda r: (_utc(r["windowEnd"]), int(r["epoch"]), int(r["gen"])))
        sends = {b["RowKey"][len("reqbind:"):]: _utc((self._get(b.get("attempt") or "") or {}).get("sendingAt") or baseline)
                 for b in self._rows("reqbind:")}
        sends = {rid: at for rid, at in sends.items() if at >= _utc(baseline)}
        bills = {r["request_id"]: r.get("committedAt") for r in self._evidence("bill")
                 if r.get("accountFp") == self.account and r.get("env") == self.env and r["request_id"] in sends}
        shown_requests, shown_bills, good = set(), set(), []
        for r in rows:
            try:
                requests, billed = set(json.loads(r["requestIds"])), set(json.loads(r["billedIds"]))
            except (ValueError, TypeError, KeyError):
                return False
            if not all(type(x) is str and UUID_RE.fullmatch(x) for x in requests | billed):
                return False
            end = _utc(r["windowEnd"])
            known = {rid for rid, at in sends.items() if at <= end}
            known_bills = {rid for rid, at in bills.items() if at is None or _utc(at) <= end}
            agrees = shown_requests | known <= requests and shown_bills | known_bills <= billed
            shown_requests |= requests
            shown_bills |= billed
            if end <= sent:
                continue
            for rid in requests | billed:                  # a request nobody can explain may be this very send
                owner = (self._get("reqbind:" + rid) or {}).get("item")
                if owner is None or owner == item_key:
                    return False
            if not agrees:
                good = []
            elif requests and billed and self._read_finished(r, floor):
                good.append(r)
        if not good:
            return False
        latest, end = good[-1], _utc(good[-1]["windowEnd"])
        epoch, gen = int(acct.get("collectorEpoch", 0)), int(acct.get("lastObsGeneration", 0))
        tick = self._get(f"ev:tick:d-{epoch}-g{gen}")
        if (int(latest["epoch"]), int(latest["gen"])) != (epoch, gen) \
                or tick["claim"] != str(acct.get("collectorClaim", "0")) \
                or end < sent + ABSENCE_WINDOW or end > now + FUTURE_SKEW or now - end > ABSENCE_READ_MAX_AGE:
            return False
        return any(sent + ABSENCE_READ_GAP <= _utc(r["windowEnd"]) <= end - ABSENCE_READ_GAP
                   and self._get(f"ev:tick:d-{r['epoch']}-g{r['gen']}")["claim"] != tick["claim"] for r in good[:-1])

    def _read_finished(self, recon, floor):
        """That generation's own balance observation and tick row prove the run read everything and ended."""
        epoch, gen, end = int(recon["epoch"]), int(recon["gen"]), _utc(recon["windowEnd"])
        obs, tick = self._get(f"ev:obs:e{epoch:010d}-g{gen:012d}"), self._get(f"ev:tick:d-{epoch}-g{gen}")
        return (obs is not None and obs.get("ok") is True and obs.get("accountFp") == self.account
                and tick is not None and bool(tick.get("claim")) and tick.get("tagsRead") is True
                and tick.get("accountFp") == self.account and tick.get("env") == self.env
                and bool(tick.get("committedAt")) and _utc(tick["tagWindowStart"]) <= floor
                and _utc(tick["tagWindowEnd"]) >= end)

    def read_tag_floor(self, caller):
        """5.3: how far back the collector must read tags while a long-video plan still holds the fence: just
        before its first send. A plan open longer than the ordinary look-back can then still be proven
        drained, or a lost send proven absent, by any run and not only by the hourly sweep."""
        self._role(caller, ROLE_COLLECT)
        fence = self._fence(self._begin())
        if fence is None:
            return None
        sends = [_utc(a["sendingAt"]) for a in self._rows(f"attempt:{fence['approvalId']}:") if a.get("sendingAt")]
        return {"from": _iso(min(sends) - timedelta(minutes=5))} if sends else None

    def settle_never_arrived(self, caller, *, attempt_key):
        """Settle (D1): close one lost send the provider's records prove was never received. Its hold is
        released and nothing is posted; the shot is closed as failed and is NEVER sent again. The attempt
        stays a sent attempt, so if a tagged request or bill appears later, the closed-item rule posts the
        full maximum and sets both Stops. After an owner reconciliation the posted amount is kept."""
        self._role(caller, ROLE_SETTLE)
        acct = self._begin()
        att = self._must(attempt_key, "attempt_missing")
        item = self._must(att["item"], "item_missing")
        if not self._never_arrived(acct, att, item):
            raise LedgerRefused("absence_not_proven")
        hold = _n(item["holdNano"])
        proof = {}
        if self.coverage == "enforce":                               # R246: the two receipts that were the proof stay with the shot
            sent = _utc(att["sendingAt"])
            reads = self._two_covered_reads(acct, sent, self.clock(), sent - timedelta(minutes=1))
            if reads is None:
                raise LedgerRefused("absence_not_proven")
            proof["absenceReads"] = json.dumps(reads)
        ops = [self._upd(att, absenceProvenAt=_iso(self.clock()), reason="never_arrived",
                         absenceGen=int(acct["lastObsGeneration"]), **proof),
               self._audit("settleNeverArrived", caller, attempt=attempt_key, released=hold,
                           epoch=int(acct["collectorEpoch"]), gen=int(acct["lastObsGeneration"]))]
        if item["state"] == ADMITTED:
            ops.append(self._upd(item, state=UNRESOLVED, holdNano="0"))
        self._finish(acct, ops, exposureNano=str(_n(acct["exposureNano"]) - hold))
        return {"releasedNano": hold}

    def pending_recovery_work(self, caller):
        """Settle, read-only, from durable rows alone: proven lost replies to adopt, sends proven never
        received, stalled plans to close, and shots of closed plans whose unsent hold ``sweep`` releases."""
        self._role(caller, ROLE_SETTLE)
        acct = self._begin()
        adopt, absent, close, swept = [], [], [], []
        for att in self._rows("attempt:"):
            if att["state"] in (UNKNOWN, BURNED):
                item = self._get(att["item"])
                if item is not None and self._never_arrived(acct, att, item):
                    absent.append(att["RowKey"])
            if att["state"] == UNKNOWN and att.get("providerTerminal"):
                item = self._get(att["item"])
                if item is not None and self._provable(att, item) is not None:
                    adopt.append(att["RowKey"])
        closed = set()
        for a in self._rows("approval:"):
            if a.get("lane") != "long-video":
                continue
            aid = a["RowKey"][len("approval:"):]
            if a.get("state") == "cancelled":
                closed.add(aid)
            elif a.get("state") == "active" and self._stall_reason(aid, a) is not None:
                close.append(aid)
        busy = {a["item"] for a in self._rows("attempt:") if a["state"] != ABORTED}
        for it in self._rows("item:"):
            if it.get("approval") in closed and it["state"] in (ADMITTED, PAUSED_PRICE) \
                    and it.get("sent") is not True and it["RowKey"] not in busy:
                swept.append(it["RowKey"])
        pending = self._get("build:" + acct["pendingBuild"]) if acct.get("pendingBuild") else None
        decline = [acct["pendingBuild"]] if pending is not None and _utc(pending["quoteExpiresAt"]) <= self.clock() else []
        return {"decline": decline, "adopt": sorted(adopt), "absent": sorted(absent), "close": sorted(close), "sweep": sorted(swept)}

    # ------------------------------------------------------------------ 5.3: the owner's build status
    def read_builds(self, caller, *, project):
        """Every long-video plan of one project, newest first. The API proves the project owner first."""
        self._role(caller, ROLE_API)
        rows = [a for a in self._rows("approval:")
                if a.get("lane") == "long-video" and a.get("project") == project and a.get("quoteDigest")]
        rows.sort(key=lambda a: (a.get("approvedAt") or a.get("cutoff") or "", a["RowKey"]), reverse=True)
        opened = []
        for b in self._rows("build:"):
            aid, row = b["RowKey"][len("build:"):], self._get("approval:" + b["RowKey"][len("build:"):])
            if b.get("project") != project or (row is not None and row.get("closeReason") != "not_approved"):
                continue
            if row is not None and not b["sentAt"]:
                continue                                 # only a price that was looked at; Build never arrived
            opened.append({"approvalId": aid, "openedAt": b["sentAt"] or b["openedAt"], "decided": row is not None,
                           "sent": bool(b["sentAt"])})
        opened.sort(key=lambda b: (b["openedAt"], b["approvalId"]), reverse=True)
        pending = self._begin().get("pendingBuild")
        return {"unconfirmed": bool(pending) and self._get("build:" + pending)["state"] == "unconfirmed", "opened": opened[:FINAL_PAGE],
                "builds": [{"approvalId": a["RowKey"][len("approval:"):], "state": a["state"],
                            "approvedAt": a.get("approvedAt") or None, "closedAt": a.get("closedAt") or None,
                            "closeReason": a.get("closeReason") or None, "maxChargeNano": a["maxChargeNano"],
                            "final": self._get("final:" + a["RowKey"][len("approval:"):]) is not None}
                           for a in rows[:BUILDS_PAGE]]}

    def read_build(self, caller, *, approval_id):
        """One plan's progress, holds and charges, from one read. Advisory: no field is a receipt."""
        self._role(caller, ROLE_API)
        acct = self._begin()
        a = self._get("approval:" + approval_id) if type(approval_id) is str and approval_id else None
        if a is None or (a.get("lane") != "long-video" and a.get("tombstone") is not True):
            raise LedgerRefused("not_found")
        cur, _ = self._state(acct)
        attempts = {x["RowKey"]: x for x in self._rows(f"attempt:{approval_id}:")}
        shots, posted, held, billed = [], 0, 0, 0
        for it in sorted(self._rows(f"item:{approval_id}:"), key=lambda x: x["RowKey"]):
            att = attempts.get(it.get("activeAttempt") or "")
            terminal = json.loads((att or {}).get("providerTerminal") or "null")
            posted, held = posted + _n(it["appliedDebitNano"]), held + _n(it["holdNano"])
            # what Fal's bills say. A closed shot is booked (posted) at its full maximum, which is never less
            bill = sum(int(v) for v in json.loads(it.get("debits") or "{}").values())
            billed += bill
            shots.append({"position": item_index(it["RowKey"]) + 1, "state": it["state"], "sent": it.get("sent") is True,
                          "attempt": att["state"] if att is not None else None,
                          "reason": (att or {}).get("reason") or None,
                          "sentAt": (att or {}).get("sendingAt") or None,
                          "terminal": int(terminal["statusCode"]) if terminal else None,
                          "archived": self._get("archive:" + it["RowKey"]) is not None,
                          "conflict": it.get("conflict") is True,
                          "holdNano": it["holdNano"], "postedNano": it["appliedDebitNano"], "billedNano": str(bill)})
        final, act = self._get("final:" + approval_id), self._activation(acct)
        return {"approvalId": approval_id, "project": a.get("project") or None, "quoteDigest": a.get("quoteDigest") or None,
                "state": a["state"], "tombstone": a.get("tombstone") is True, "closeReason": a.get("closeReason") or None,
                "approvedAt": a.get("approvedAt") or None, "closedAt": a.get("closedAt") or None,
                "cutoff": a.get("cutoff") or None, "maxChargeNano": a["maxChargeNano"], "postedNano": str(posted),
                "holdNano": str(held), "billedNano": str(billed), "shots": shots, "finalAt": final["committedAt"] if final is not None else None,
                "fenced": (self._fence(acct) or {}).get("approvalId") == approval_id,
                "stopped": cur.get("admissionStopped") is True or cur.get("dispatchStopped") is True,
                "evidenceFresh": self._ready(cur),
                "activationValid": bool(act is not None and act.get("state") == "active"
                                        and _utc(act["expiresAt"]) - ACTIVATION_MARGIN > self.clock()),
                "asOf": _iso(self.clock())}

    def read_open_challenge(self, caller):
        """The one activation check still open for attestation, or None. The lane and the collector find it
        here, so nobody carries its ID by hand. It grants nothing: attesting still needs the check's own
        rules, and the owner still confirms the activation or Resume."""
        self._role(caller, ROLE_COLLECT, ROLE_DISPATCH["long-video"], ROLE_API)
        acct = self._begin()
        cid = acct.get("challengeId") or ""
        ch = self._get("challenge:" + cid) if cid else None
        if ch is None or ch.get("state") != "open" or _utc(ch["expiresAt"]) <= self.clock() \
                or (ch["purpose"] == "reverify" and int(ch["stopVersion"]) != int(acct.get("stopVersion", 0))) \
                or int(ch.get("epoch", -1)) != int(acct.get("collectorEpoch", 0)):
            return None
        return {"challengeId": cid, "purpose": ch["purpose"], "expiresAt": ch["expiresAt"],
                "renderAttested": self._get(f"att:{cid}:render") is not None,
                "policyAttested": self._get(f"att:{cid}:policy") is not None}

    # ------------------------------------------------------------------ v3: provider-terminal (B1), finality, fence release
    def record_provider_terminal(self, caller, *, attempt_key, request_id, status, evidence_key):
        """B1: Fal's documented request list proves a sent attempt ended. The evidence row must be
        for this account, environment and approved endpoint, have a non-empty ended_at and a numeric
        status_code. The request ID must be the attempt's uniquely bound ID, or (for an attempt
        whose ID was never learned) the one ID joined to its tag by tagged-billing evidence.
        Missing, conflicting or ambiguous evidence changes nothing: the fence holds."""
        self._role(caller, ROLE_SETTLE)
        acct = self._begin()
        att = self._must(attempt_key, "attempt_missing")
        if att["state"] not in (SUBMITTED, UNKNOWN, BURNED):
            raise LedgerRefused("evidence_missing")
        item = self._must(att["item"], "item_missing")
        ev = self._get("ev:reqterm:" + evidence_key) if type(evidence_key) is str else None
        if (ev is None or ev.get("request_id") != request_id or ev.get("endpoint_id") != item["endpoint"]
                or ev.get("accountFp") != self.account or ev.get("env") != self.env
                or ev.get("readComplete") is not True or not ev.get("ended_at")
                or type(ev.get("status_code")) is not int):
            raise LedgerRefused("evidence_missing")
        ended = _utc(ev["ended_at"]) if isinstance(ev.get("ended_at"), str) else None
        if ended is None or not att.get("sendingAt") or ended < _utc(att["sendingAt"]) - FUTURE_SKEW \
                or ended > self.clock() + FUTURE_SKEW:
            raise LedgerRefused("evidence_missing")      # v3 build H1: it must end after this send
        ok = 200 <= ev["status_code"] < 300
        if status != ("COMPLETED" if ok else "FAILED"):
            raise LedgerRefused("evidence_conflict")
        bound = self._get("reqbind:" + request_id)
        if att.get("requestId"):
            if att["requestId"] != request_id or bound is None or bound.get("item") != item["RowKey"]:
                raise LedgerRefused("evidence_conflict")
        else:
            if self._tagged_ids(att, item) != [request_id] or (bound is not None and bound.get("item") != item["RowKey"]):
                raise LedgerRefused("evidence_conflict")
        value = _canon_json({"requestId": request_id, "statusCode": ev["status_code"], "endedAt": ev["ended_at"],
                             "evidenceKey": evidence_key})
        if att.get("providerTerminal"):
            if att["providerTerminal"] == value:
                return None
            raise LedgerRefused("evidence_conflict")
        self._finish(acct, [self._upd(att, providerTerminal=value, providerTerminalAt=_iso(self.clock())),
                            self._audit("recordProviderTerminal", caller, attempt=attempt_key, request=request_id)])
        return None

    def pending_terminal_work(self, caller):
        """v3 settlement discovery, read-only: every sent attempt without provider-terminal evidence
        for which the collector has published a matching request-list row (bound ID, or the one ID
        its tag joins to), and every item ready to finalize. Restart-safe: durable rows only."""
        self._role(caller, ROLE_SETTLE)
        terminal, finalize = [], []
        for att in self._rows("attempt:"):
            if att["state"] not in (SUBMITTED, UNKNOWN, BURNED) or att.get("providerTerminal"):
                continue
            item = self._get(att["item"])
            if item is None:
                continue
            if att.get("requestId"):
                rid = att["requestId"]
            else:
                ids = self._tagged_ids(att, item) if att.get("sendingAt") else []
                if len(ids) != 1:
                    continue                                        # absent or ambiguous: the fence holds
                rid = ids[0]
            ev = self._get("ev:reqterm:t-" + rid)
            if ev is not None and ev.get("ended_at") and type(ev.get("status_code")) is int:
                terminal.append({"attemptKey": att["RowKey"], "requestId": rid, "evidenceKey": "t-" + rid,
                                 "status": "COMPLETED" if 200 <= ev["status_code"] < 300 else "FAILED"})
        for item in self._rows("item:"):
            att = self._get(item.get("activeAttempt") or "")
            if (item["state"] == ADMITTED and item.get("sent") is True and att is not None
                    and att["state"] == SUBMITTED and att.get("providerTerminal")):
                finalize.append(item["RowKey"])
        return {"terminal": terminal, "finalize": sorted(finalize)}

    def finalize_item(self, caller, *, item_key):
        """Settle: a sent item whose one bound request is provider-terminal becomes final (success,
        with billing evidence) or unresolved (failure). Closing posts the item's obligation."""
        self._role(caller, ROLE_SETTLE)
        acct = self._begin()
        item = self._must(item_key, "item_missing")
        if item["state"] != ADMITTED or item.get("sent") is not True or item.get("conflict") is True:
            raise LedgerRefused("not_finalizable")
        att = self._get(item.get("activeAttempt") or "")
        if att is None or att["state"] != SUBMITTED:
            raise LedgerRefused("not_finalizable")
        pt = json.loads(att.get("providerTerminal") or "null")
        if pt is None:
            raise LedgerRefused("evidence_missing")
        if json.loads(item.get("requests", "[]")) != [pt["requestId"]]:
            raise LedgerRefused("not_finalizable")
        success = 200 <= int(pt["statusCode"]) < 300
        if success:
            debits, _ = self._debits(item)
            if debits.get(pt["requestId"], 0) <= 0:
                raise LedgerRefused("billing_missing")
        state = FINAL if success else UNRESOLVED
        ops, changes = self._settle_item(acct, item, [], {"state": state}, close=True)
        if success:
            ops += self._complete_ops(item["approval"], final_now=item_key)
        ops.append(self._audit("finalizeItem", caller, item=item_key, state=state))
        self._finish(acct, ops, **changes)
        return {"state": state}

    def release_fence(self, caller):
        """§9.1 (rev 3): only when the fencing approval is closed to new sends AND every earlier
        authorization is drained (no created/sending attempt; every sent attempt provider-terminal).
        There is no override."""
        self._role(caller, ROLE_SETTLE)
        acct = self._begin()
        fence = self._fence(acct)
        if fence is None:
            return {"released": False}
        approval = self._must("approval:" + fence["approvalId"], "approval_missing")
        if approval.get("state") not in APPROVAL_CLOSED:
            raise LedgerRefused("fence_not_releasable")
        attempts = [a for a in self._rows("attempt:") if a.get("approval") == fence["approvalId"]]
        for att in attempts:
            if att["state"] in (CREATED, SENDING):
                raise LedgerRefused("fence_not_releasable")
            if att["state"] in SENT_STATES and not att.get("providerTerminal") and not att.get("absenceProvenAt"):
                raise LedgerRefused("fence_not_releasable")
        if not self._drained(fence["approvalId"], attempts):
            raise LedgerRefused("fence_not_releasable")
        if not self._clean_tick_after(approval, attempts):
            raise LedgerRefused("fence_not_releasable")
        self._finish(acct, [self._audit("releaseFence", caller, approval=fence["approvalId"])], lvFence="")
        return {"released": True}

    def _drained(self, approval_id, attempts):
        """v3 build H1: rechecked inside the release transaction. Every request ID the ledger links
        to this approval's items - recorded on the item, bound in ``reqbind``, or joined to a sent
        attempt's tag by tagged billing - must be the one ID a provider-terminal record proves for
        that item. Any conflict, ambiguity or unproven ID holds the fence."""
        tags = self._evidence("tag")
        proven = {}
        for a in attempts:
            if a.get("providerTerminal"):
                proven.setdefault(a["item"], set()).add(json.loads(a["providerTerminal"])["requestId"])
        binds = self._rows("reqbind:")
        for item in self._rows("item:"):
            if item.get("approval") != approval_id:
                continue
            if item.get("conflict") is True:
                return False
            if any(self._get("tagamb:" + a["tagToken"]) is not None
                   for a in attempts if a["item"] == item["RowKey"] and a.get("tagToken")):
                return False                              # re-review 3 H1: a recorded tag ambiguity holds
            linked = set(json.loads(item.get("requests") or "[]"))
            linked |= {b["RowKey"][len("reqbind:"):] for b in binds if b.get("item") == item["RowKey"]}
            for a in attempts:
                if a["item"] == item["RowKey"] and a["state"] in SENT_STATES and a.get("sendingAt"):
                    linked |= self._tag_linked(a, tags)
            have = proven.get(item["RowKey"], set())
            if len(have) > 1 or not linked <= have:
                return False
        return True

    def _clean_tick_after(self, approval, attempts):
        """Re-review 4/5, the general close for H1: whatever the collector saw must have reached the
        writer before the fence opens. Release needs the tick row of the LATEST collector run: the
        active writer-issued claim, the current epoch and the latest observation generation (each
        run takes a new claim before anything else, so a newer run that has not finished, failed or
        was rejected holds the fence). That tick must have read the tagged feed successfully, over a
        window that starts before the approval's first send and ENDS (the actual read time) after
        the approval closed and after every provider-terminal record; it must also have committed
        after both. A refused or faulted batch halts the collector before its tick row."""
        if not approval.get("closedAt"):
            return False
        acct = self.account_row()
        epoch, gen = int(acct.get("collectorEpoch", 0)), int(acct.get("lastObsGeneration", 0))
        t = self._get(f"ev:tick:d-{epoch}-g{gen}")
        if (t is None or t.get("claim") != str(acct.get("collectorClaim", "0")) or t.get("tagsRead") is not True
                or t.get("accountFp") != self.account or t.get("env") != self.env or not t.get("committedAt")):
            return False
        after = max(_utc(m) for m in [approval["closedAt"]] + [a.get("providerTerminalAt") for a in attempts] if m)
        end, committed = _utc(t["tagWindowEnd"]), _utc(t["committedAt"])
        if not (end > after and committed > after and end <= committed + FUTURE_SKEW):
            return False
        sends = [_utc(a["sendingAt"]) for a in attempts if a.get("sendingAt")]
        return not sends or _utc(t["tagWindowStart"]) <= min(sends) - timedelta(minutes=1)

    def read_fence(self, caller):
        # the adopter reads it to find the one active long-video approval (no other use)
        self._role(caller, ROLE_API, ROLE_SETTLE, ROLE_DISPATCH["long-video"], ROLE_ADOPT_LONG)
        fence = self._fence(self._begin())
        if fence is None:
            return None
        outstanding = sorted({a["item"] for a in self._rows("attempt:")
                              if a.get("approval") == fence["approvalId"]
                              and (a["state"] in (CREATED, SENDING)
                                   or (a["state"] in SENT_STATES and not a.get("providerTerminal")
                                       and not a.get("absenceProvenAt")))})
        return {"approvalId": fence["approvalId"], "since": fence["since"], "outstanding": outstanding}

    def _tag_linked(self, att, rows):
        """Every request ID any tag row (complete or not, any endpoint) ties to this attempt's token on
        or after its send: for holding the fence only, never for proving or joining an ID."""
        floor = _utc(att["sendingAt"]) - timedelta(minutes=1)
        # re-review 2 H1: an incomplete (ambiguous) row blocks whatever timestamp it carries; the
        # timestamp of a disagreeing row is itself ambiguous and must not decide
        return {r["request_id"] for r in rows
                if r.get("token") == att.get("tagToken") and r.get("accountFp") == self.account
                and r.get("env") == self.env
                and (r.get("readComplete") is not True or _utc(r["timestamp"]) >= floor)}

    def _tagged_ids(self, att, item, rows=None):
        floor = _utc(att["sendingAt"]) - timedelta(minutes=1)
        rows = self._evidence("tag") if rows is None else rows
        return [r["request_id"] for r in rows
                if r.get("token") == att["tagToken"] and r.get("accountFp") == self.account
                and r.get("env") == self.env and r.get("endpoint_id") == item["endpoint"]
                and r.get("readComplete") is True and _utc(r["timestamp"]) >= floor]

    def reconcile_job(self, caller, token, *, approval_id, amounts, operation_id=None):
        """P10: owner closes a finished job. Every sent item posts its full obligation; dashboard
        ``amounts`` ({request_id: nano}) are recorded for the audit only. Idempotent per job."""
        acct = self._begin()
        args = dict(approval_id=approval_id, amounts={k: str(v) for k, v in sorted(amounts.items())})
        if (r := self._op_replay(operation_id, "reconcile_job", args)) is not None:
            return r["result"]
        approval = self._must("approval:" + approval_id, "approval_missing")
        values = {"amounts": {k: str(v) for k, v in sorted(amounts.items())}}
        uti = self._owner(caller, token, "reconcileJob", ["approval:" + approval_id], values)
        if approval["state"] == "reconciled":
            return {"state": "reconciled"}
        items = sorted((r for r in self._rows("item:") if r["approval"] == approval_id), key=lambda r: r["RowKey"])
        attempts = [a for a in self._rows("attempt:") if a["approval"] == approval_id]
        if [a for a in attempts if a["state"] in (CREATED, SENDING)]:
            raise LedgerRefused("job_still_running")
        ops = uti + [self._upd(approval, state="reconciled", closedAt=_iso(self.clock()))]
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
        account_changes = {k: working[k] for k in ("postedNano", "exposureNano", "stoppedShapes") if working.get(k) != acct.get(k)}
        if working.get("safetyEvent") is True:
            account_changes.update(admissionStopped=True, dispatchStopped=True, safetyEvent=True)
        result = {"postedNano": int(working["postedNano"]), "exposureNano": int(working["exposureNano"])}
        ops += self._op_new(operation_id, "reconcile_job", args, result)
        self._finish(acct, ops, **account_changes)
        return result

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
