"""R184 step 3: the one client for the ledger writer, enforcing protocol v3 (PROTOCOL_VERSION).

LEDGER_WRITER_PROTOCOL.md and ledger_writer_protocol.json are the contract. This module turns
every HTTP exchange into exactly one Outcome, and nothing else in the workers, the collector or the
settlement job looks at raw HTTP:

  committed    a 200 whose body is exactly {"result": <value>} AND whose value has the command's exact
               shape and wire types. Only this is a receipt.
  refused      a 4xx in the contract with exactly {"code": <str>}: nothing committed by this request.
  retry        409 concurrent_update, or 503 storage_unavailable: nothing committed; send again.
  unavailable  503 identity_unavailable: nothing decided; try later.
  unknown      everything else on a mutation: a transport error or timeout, a 500, 503
               outcome_unknown, a gateway 502/504, an HTML page, a 200 with any other body or a
               result of the wrong shape (step-2f Low). Resolved only by the command's read-back.

Arguments are checked against the contract before anything is sent; a request that does not fit
is never sent. No retries, no redirects and no proxy environment in the transport: the caller
decides every retry from the Outcome.
"""
import json
import os
import re
import time
from uuid import uuid4
import r184_observability as diag
from ledger_key_names import with_keys
from urllib.parse import urlparse

PROTOCOL_VERSION = 3
_CONTRACT_PATH = os.path.join(os.path.dirname(__file__), "ledger_writer_protocol.json")
CONTRACT = with_keys(json.load(open(_CONTRACT_PATH)))      # 5.5: the writer knows the added names only with its switch
COMMANDS = CONTRACT["commands"]
LIMITS = CONTRACT["limits"]
LANES = ("one-clip", "long-video")
REFUSALS = {int(k): frozenset(v) for k, v in CONTRACT["refusals"].items()}
MAX_RESPONSE_BYTES = 1024 * 1024
TOO_LARGE = object()
REQUEST_TIMEOUT_SECONDS = 10.0

COMMITTED, REFUSED, RETRY, UNAVAILABLE, UNKNOWN = "committed", "refused", "retry", "unavailable", "unknown"


class Outcome:
    __slots__ = ("kind", "code", "result", "status")

    def __init__(self, kind, *, code=None, result=None, status=None):
        self.kind, self.code, self.result, self.status = kind, code, result, status

    def __repr__(self):                       # never prints a result (it may hold a nonce)
        return f"Outcome({self.kind}, code={self.code!r}, status={self.status})"

    @property
    def committed(self):
        return self.kind == COMMITTED


class _Duplicate(ValueError):
    pass


def _strict_loads(raw):
    """JSON with duplicate keys refused anywhere; None for anything unparseable."""
    def pairs(items):
        out = {}
        for k, v in items:
            if k in out:
                raise _Duplicate(k)
            out[k] = v
        return out
    try:
        return json.loads(raw, object_pairs_hook=pairs)
    except (ValueError, TypeError, RecursionError):
        return None


def _total(validator):
    """Validators are total over any decoded JSON: a wrong type is False, never an exception."""
    def check(value):
        try:
            return validator(value) is True
        except Exception:
            return False
    return check


class ContractError(ValueError):
    """The request does not fit the protocol contract; it was not sent."""


# ----------------------------------------------------------------------------- argument checks
def _str(v):
    return type(v) is str and 1 <= len(v) <= LIMITS["maxStr"]


def _nano(v):
    return type(v) is int and 0 <= v <= LIMITS["maxNano"]


ARG_TYPES = {
    "str": _str, "nano": _nano, "bool": lambda v: type(v) is bool, "lane": lambda v: v in LANES,
    "shots": lambda v: (type(v) is list and 1 <= len(v) <= LIMITS["maxShots"] and all(
        type(s) is dict and set(s) - {"endpoint"} == {"logicalShotId", "digest", "shape"} and set(s) == set(v[0])
        and all(_str(x) for x in s.values()) for s in v)),
    "fresh_render": lambda v: type(v) is list and len(v) <= LIMITS["maxShots"] and all(_str(x) for x in v),
    "amounts": lambda v: (type(v) is dict and len(v) <= LIMITS["maxAmounts"]
                          and all(_str(k) and _nano(x) for k, x in v.items())),
    "evidence_rows": lambda v: (type(v) is list and 1 <= len(v) <= LIMITS["maxEvidenceRows"]
                                and all(type(r) is dict for r in v)),
    "coverage_facts": lambda v: type(v) is list and len(v) <= 90 and all(type(f) is list for f in v),
    "payload_b64": lambda v: type(v) is str and 1 <= len(v) <= 200_000,
    "sha256": lambda v: type(v) is str and re.fullmatch(r"[0-9a-f]{64}", v) is not None,
    "object": lambda v: type(v) is dict,
    "int": lambda v: type(v) is int and 0 <= v <= LIMITS["maxNano"],
}


def check_args(name, args, execution_id):
    spec = COMMANDS.get(name)
    if spec is None:
        raise ContractError("unknown command")
    if type(args) is not dict or set(spec["required"]) - set(args) or \
            set(args) - set(spec["required"]) - set(spec["optional"]):
        raise ContractError("arguments")
    for k, v in args.items():
        if not ARG_TYPES[{**spec["required"], **spec["optional"]}[k]](v):
            raise ContractError("arguments")
    if spec["executionId"] != (execution_id is not None):
        raise ContractError("execution_id")
    if execution_id is not None and not (type(execution_id) is str and 1 <= len(execution_id) <= 64):
        raise ContractError("execution_id")


# ----------------------------------------------------------------------------- result shapes
def _int(v):
    return type(v) is int


def _wire_int(v):
    """A non-negative integer within the wire range (step 3h7)."""
    return type(v) is int and 0 <= v <= LIMITS["maxNano"]


def _keys(d, required, optional=()):
    return type(d) is dict and set(required) <= set(d) <= set(required) | set(optional)


def _null(r):
    return r is None


def _list_of_str(r):
    return type(r) is list and all(type(x) is str and x for x in r)


ATTEMPT_STATES = {"created", "sending", "submitted", "unknown", "burned", "aborted_unsent"}


def _authorization(a):
    return (_keys(a, ["attempt", "executionId", "nonce", "ttlSeconds", "endpoint", "payloadDigest"])
            and all(_str(a[k]) for k in ("attempt", "executionId", "nonce", "endpoint"))
            and type(a["ttlSeconds"]) is int and a["ttlSeconds"] == LIMITS["authTtlSeconds"]
            and type(a["payloadDigest"]) is str and re.fullmatch(r"[0-9a-f]{64}", a["payloadDigest"]) is not None)


def _mark_sending(r):
    if not type(r) is dict or r.get("state") not in ATTEMPT_STATES:
        return False
    if "authorization" in r:
        return (_keys(r, ["state", "authorizationIssued", "authorization"]) and r["state"] == "sending"
                and r["authorizationIssued"] is True and _authorization(r["authorization"]))
    if r["state"] == "aborted_unsent":
        return _keys(r, ["state", "reason"]) and _str(r["reason"]) and (
            r["reason"] in CONTRACT["markSendingAbortReasons"] or r["reason"] == "abandoned"
            or r["reason"] == "stale")
    return _keys(r, ["state", "authorizationIssued"]) and r["authorizationIssued"] is True   # state-only replay


# Step 3h7: receipts that must match the request, not only the result shape. A mismatch is an
# unknown outcome (the caller halts; it never refreshes its expectation from it).
RECEIPT_BINDINGS = {
    "collector_claim": lambda args, r: r["claim"] == args["expected"] + 1,
}

RESULT_SHAPES = {
    "stop": _null, "pause_admission": _null, "cancel": _null, "resume": _null, "record_cutover": _null,
    "quiet_period_start": _null, "resolve_bill_anomaly": _null, "resolve_conflict": _null,
    "release_lane": _null, "burn_authorization": _null, "record_send_result": _null, "record_unknown": _null,
    "abort_stale_unsent": _null, "expire_sending": _null,
    "approve": lambda r: _keys(r, ["approvalId", "maxChargeNano"]) and _str(r["approvalId"]) and _nano(r["maxChargeNano"]),
    "reconcile_job": lambda r: ((_keys(r, ["postedNano", "exposureNano"]) and _int(r["postedNano"]) and _int(r["exposureNano"]))
                                or r == {"state": "reconciled"}),
    "acquire_lane_lock": lambda r: _keys(r, ["executionId", "epoch"]) and _str(r["executionId"]) and _int(r["epoch"]),
    "create_intent": lambda r: (_keys(r, ["attempt", "sendCommandId", "tag"]) and _str(r["attempt"])
                                and _str(r["sendCommandId"]) and type(r["tag"]) is str
                                and re.fullmatch(r"vr-op=[0-9a-f]{24}", r["tag"]) is not None),
    "mark_sending": _mark_sending,
    "abandon_attempt": lambda r: _keys(r, ["state"]) and r["state"] in ATTEMPT_STATES,
    "release_credited_holds": lambda r: (_keys(r, ["released", "remaining"]) and _int(r["released"])
                                         and _int(r["remaining"]) and r["released"] >= 0 and r["remaining"] >= 0),
    "pending_release_work": _list_of_str,
    "pending_expiry_work": _list_of_str,
    "sweep": lambda r: _keys(r, ["releasedNano"]) and _int(r["releasedNano"]),
    "collector_claim": lambda r: _keys(r, ["claim"]) and _wire_int(r["claim"]) and r["claim"] > 0,
    "collector_claim_status": lambda r: _keys(r, ["claim"]) and _wire_int(r["claim"]),
    "collector_start": lambda r: _keys(r, ["epoch"]) and _int(r["epoch"]),
    "publish_evidence": lambda r: (_keys(r, ["recorded", "faults"]) and _int(r["recorded"]) and r["recorded"] >= 0
                                   and _list_of_str(r["faults"]) and (not r["faults"] or r["recorded"] == 0)),
}

import ledger_wire_schema as wire_schema   # noqa: E402  (B4: typed v3 shapes from the contract)

for _name in set(CONTRACT["resultTypes"]) | set(CONTRACT["nullResults"]):
    if _name not in RESULT_SHAPES:
        RESULT_SHAPES[_name] = (lambda n: (lambda r: wire_schema.result_ok(n, r)))(_name)

_WIRE = {"str": str, "bool": bool, "int": int, "dict": dict}


def _read_shape(kind, r, expected_key=None):
    fields = CONTRACT["reads"][kind]["fields"]
    if type(r) is not dict or not set(r) <= set(fields):
        return False
    if not set(CONTRACT.get("readRequired", {}).get(kind, ())) <= set(r):
        return False
    if kind in ("account", "recovery") and set(r) != set(fields):
        return False
    for field, wire in CONTRACT["wireTypes"].get(kind, {}).items():
        if field in r and not (r[field] is None and field == "cutover") and type(r[field]) is not _WIRE[wire]:
            return False
    if kind == "recovery" and (type(r["action"]) is not str or r["action"] not in CONTRACT["recoveryActions"]):
        return False
    if kind == "attempt" and (type(r["state"]) is not str or r["state"] not in ATTEMPT_STATES
                              or not wire_schema.attempt_v3_ok(r)):
        return False
    for key in ("RowKey", "state", "lane", "item"):
        if key in r and type(r[key]) is not str:
            return False
    # step-3b Medium: nested wire values, so a read-back can be used as evidence
    for field, value in r.items():
        if field in SIGNED_NANO_FIELDS:
            if not _signed_decimal(value):                      # capacity can be a real deficit
                return False
        elif field.endswith("Nano") and not _decimal(value):    # money amounts are never negative
            return False
    for field in ("requests", "rejectedRequests"):
        if field in r and decoded_ids(r[field]) is None:
            return False
    for field in ("conflictVersion", "resolvedVersion", "attempts", "stopVersion", "collectorEpoch",
                  "openBillAnomalies", "openConflicts"):
        if field in r and not (type(r[field]) is int and r[field] >= 0):
            return False
    if kind == "account" and r["cutover"] is not None:
        c = r["cutover"]
        if not (type(c) is dict and set(c) == {"inventoryDigest", "legacyExposureNano"}
                and type(c["inventoryDigest"]) is str and _decimal(c["legacyExposureNano"])):
            return False
    if expected_key is not None and r.get("RowKey", r.get("item")) != expected_key:
        return False                                           # the row returned is the one requested
    return True


def pending_page_ok(r, after=None):
    """Step 3j: a pending_items page is only usable if it is exactly {items, next}; items are distinct
    item keys in strictly increasing order, all after the cursor asked for, at most one page; and
    next is None or the last item (so a cursor can never skip or repeat work)."""
    if type(r) is not dict or set(r) != {"items", "next"}:
        return False
    items, nxt = r["items"], r["next"]
    if type(items) is not list or len(items) > CONTRACT["limits"]["pendingPage"]:
        return False
    if not all(type(k) is str and k.startswith("item:") and 5 < len(k) <= 128 for k in items):
        return False
    if any(a >= b for a, b in zip(items, items[1:])):
        return False
    if after is not None and items and items[0] <= after:
        return False
    if nxt is not None and not (items and nxt == items[-1]):
        return False
    return True


def _decimal(v):
    return type(v) is str and re.fullmatch(r"0|[1-9][0-9]{0,19}", v) is not None


SIGNED_NANO_FIELDS = frozenset({"capacityNano"})              # balance - exposure - reserve


def _signed_decimal(v):
    """Canonical signed decimal: 0, or an optional '-' then a non-zero leading digit."""
    return type(v) is str and re.fullmatch(r"0|-?[1-9][0-9]{0,19}", v) is not None


def decoded_ids(v):
    """A JSON-encoded array of request-ID strings, decoded strictly; None if it is anything else."""
    if type(v) is not str:
        return None
    ids = _strict_loads(v)
    if type(ids) is not list or not all(type(x) is str and x for x in ids):
        return None
    return ids


READ_PREFIX = {"approval": "approval:", "item": "item:", "attempt": "attempt:", "anomaly": "billanomaly:"}


def _expected_key(kind, body):
    key = body.get("item_key") if kind == "recovery" else body.get("key")
    if type(key) is not str:
        return None
    prefix = "item:" if kind == "recovery" else READ_PREFIX.get(kind)
    if prefix is None:
        return None
    return key if key.startswith(prefix) else prefix + key


# ----------------------------------------------------------------------------- transport
def requests_transport(session=None):
    """The production transport: requests, no retries, no redirects, no proxy environment."""
    import requests
    from requests.adapters import HTTPAdapter
    s = session or requests.Session()
    s.trust_env = False
    adapter = HTTPAdapter(max_retries=0)
    s.mount("http://", adapter)
    s.mount("https://", adapter)

    def send(method, url, headers, body, timeout):
        r = s.request(method, url, headers=headers, data=body, timeout=timeout, allow_redirects=False,
                      stream=True)
        try:
            out = bytearray()
            for chunk in r.iter_content(16384):          # the cap is enforced while reading
                out.extend(chunk)
                if len(out) > MAX_RESPONSE_BYTES:
                    return r.status_code, TOO_LARGE
            return r.status_code, bytes(out)
        finally:
            r.close()
    return send


class LedgerClient:
    """One writer, one account, one environment, one caller identity.

    ``token`` is a callable returning a fresh app-only access token for the writer's resource
    (api://<writer app id>). It never sees a Fal key. ``owner`` headers, when needed, are supplied
    per call by the Studio path that holds the Admin's delegated token."""

    def __init__(self, base_url, *, account, environment, token, transport=None, inventory_digest=None):
        u = urlparse(base_url)
        if u.scheme not in ("http", "https") or not u.hostname or u.path not in ("", "/") or u.query:
            raise ValueError("base_url must be the writer's origin")
        self.base = base_url.rstrip("/")
        self.account, self.environment, self.token = account, environment, token
        self.transport = transport or requests_transport()
        self.inventory_digest = inventory_digest

    # .......................................................................... raw exchange
    def _exchange(self, path, payload, extra=None):
        name = path.rsplit("/", 1)[-1]                    # one of our own fixed names, for the log
        body = json.dumps(payload, separators=(",", ":")).encode()
        if len(body) > LIMITS["maxBodyBytes"]:
            raise ContractError("request body over the writer's limit")
        try:
            bearer = self.token()
            if type(bearer) is not str or not bearer:
                raise ValueError("token")
        except Exception:
            return "no_token", None                       # preflight: nothing was sent
        headers = {"Authorization": "Bearer " + bearer, "Content-Type": "application/json",
                   "X-Ledger-Account": self.account, "X-Ledger-Environment": self.environment,
                   **(extra or {})}
        trace = diag.TRACE.get()
        if trace is not None:
            headers["X-Video-Trace-Id"] = trace
        try:
            status, raw = self.transport("POST", self.base + path, headers, body, REQUEST_TIMEOUT_SECONDS)
        except Exception as exc:
            # Only classify the transport failure, not its exception message or URL.
            diag.emit("ledger_exchange", service="client", command=name, category="timeout" if type(exc).__name__ in
                      {"Timeout", "TimeoutError", "ReadTimeout", "ConnectTimeout"} else "transport_failure")
            return None, None
        if raw is TOO_LARGE or not isinstance(raw, (bytes, bytearray)) or len(raw) > MAX_RESPONSE_BYTES:
            return status, None
        return status, _strict_loads(raw)

    @staticmethod
    def _classify(status, parsed, valid_result, mutation):
        if status == "no_token":
            return Outcome(UNAVAILABLE, code="token_unavailable")     # preflight: nothing sent
        valid_result = _total(valid_result)
        if status == 200:
            if type(parsed) is dict and set(parsed) == {"result"} and valid_result(parsed["result"]):
                return Outcome(COMMITTED, result=parsed["result"], status=200)
            return Outcome(UNKNOWN if mutation else RETRY, code="malformed_success", status=200)
        code = parsed.get("code") if type(parsed) is dict else None
        exact = type(code) is str and set(parsed) == {"code"}
        if (status == 409 and type(parsed) is dict and set(parsed) == {"code", "retry"}
                and parsed["code"] == "concurrent_update" and parsed["retry"] is True):    # a real Boolean
            return Outcome(RETRY, code=code, status=409)
        if exact and status in REFUSALS and code in REFUSALS[status]:
            return Outcome(REFUSED, code=code, status=status)
        if exact and status == 503 and code == "storage_unavailable":
            return Outcome(RETRY, code=code, status=503)
        if exact and status == 503 and code == "identity_unavailable":
            return Outcome(UNAVAILABLE, code=code, status=503)
        return Outcome(UNKNOWN if mutation else RETRY, code=code if exact else None, status=status)

    # .......................................................................... public
    def command(self, name, args=None, *, execution_id=None, owner_headers=None):
        return self._observe_exchange(name, lambda: self._command(name, args, execution_id=execution_id,
                                     owner_headers=owner_headers), mutation=True)

    def _observe_exchange(self, name, call, *, mutation):
        token = diag.TRACE.set(diag.TRACE.get() or str(uuid4()))
        started = time.monotonic()
        try:
            o = call()
            # Unknown external codes are not trustworthy diagnostic labels.
            allowed = set().union(*REFUSALS.values(), {"concurrent_update", "storage_unavailable", "identity_unavailable",
                              "outcome_unknown", "token_unavailable", "malformed_success", "receipt_mismatch"})
            diag.emit("ledger_exchange", service="client", command=name, category="mutation" if mutation else "read",
                      outcome=self._log_word(name, o, mutation), status=o.status, reason=o.code if type(o.code) is str and o.code in allowed else None,
                      elapsed_ms=int((time.monotonic()-started)*1000))
            return o
        finally:
            diag.TRACE.reset(token)

    @staticmethod
    def _log_word(name, o, mutation):
        """R249: "committed" in a log means that something was saved as asked; a read or a declined request is neither."""
        if o.kind != COMMITTED:
            return o.kind
        if not mutation:
            return "read_ok"
        r = o.result if type(o.result) is dict else {}
        if name == "publish_evidence" and r.get("faults"):
            return "rejected"
        if name == "mark_sending" and "authorization" not in r:
            return "declined" if r.get("reason") else "replayed"
        return COMMITTED

    def _command(self, name, args=None, *, execution_id=None, owner_headers=None):
        args = dict(args or {})
        check_args(name, args, execution_id)
        if COMMANDS[name]["owner"] != (owner_headers is not None):
            raise ContractError("owner headers")
        if owner_headers is not None and set(owner_headers) != {"X-Ledger-Owner-Token", "X-Ledger-Confirm"}:
            raise ContractError("owner headers")
        payload = {**args, **({"execution_id": execution_id} if execution_id is not None else {})}
        status, parsed = self._exchange("/v1/commands/" + name, payload, owner_headers)
        o = self._classify(status, parsed, RESULT_SHAPES[name], mutation=True)
        bind = RECEIPT_BINDINGS.get(name)
        if o.kind == COMMITTED and bind is not None and not bind(args, o.result):
            # step-3h7 Medium: a well-formed 200 that does not prove what was asked is not a receipt
            return Outcome(UNKNOWN, code="receipt_mismatch", status=200)
        return o

    def read(self, kind, body=None):
        return self._observe_exchange(kind, lambda: self._read(kind, body), mutation=False)

    def _read(self, kind, body=None):
        if kind not in CONTRACT["reads"]:
            raise ContractError("unknown read")
        body = dict(body or {})
        expected = _expected_key(kind, body)
        status, parsed = self._exchange("/v1/read/" + kind, body)
        if kind == "pending_items":
            return self._classify(status, parsed, lambda r: pending_page_ok(r, body.get("after")), mutation=False)
        if kind == "account" and body.get("view") == "summary":
            return self._classify(status, parsed, lambda r: wire_schema.shape_ok(CONTRACT["accountSummary"], r), mutation=False)
        if kind in CONTRACT["readTypes"]:
            return self._classify(status, parsed, lambda r: wire_schema.read_ok(kind, r), mutation=False)
        return self._classify(status, parsed, lambda r: _read_shape(kind, r, expected), mutation=False)

    def check_health(self):
        """Refuse to run against another protocol or another inventory. Step-3h2 Medium: strict,
        duplicate-free JSON with exactly ok/protocol/inventory, ok true, protocol the integer PROTOCOL_VERSION.
        5.3: ``starting`` says why it was False: True only for no answer or a gateway's 502/503/504 (a
        writer that is starting up), never for an answer from the wrong writer."""
        self.starting = False
        try:
            status, raw = self.transport("GET", self.base + "/healthz", {}, None, REQUEST_TIMEOUT_SECONDS)
        except Exception:
            self.starting = True
            return False
        self.starting = status in (502, 503, 504)
        if status != 200 or type(raw) is not bytes or len(raw) > 4096:
            return False
        h = _strict_loads(raw)
        return (type(h) is dict and set(h) == {"ok", "protocol", "inventory"} and h["ok"] is True
                and type(h["protocol"]) is int and h["protocol"] == PROTOCOL_VERSION
                and type(h["inventory"]) is str
                and (self.inventory_digest is None or h["inventory"] == self.inventory_digest))

    def settlement_call(self):
        """Adapter for ledger_settlement: only a validated 200 reaches it as 200 (step-2f Low)."""
        def call(name, body):
            o = self.command(name, body)
            if o.kind == COMMITTED:
                return 200, {"result": o.result}
            if o.kind == RETRY:
                return (409, {"code": "concurrent_update", "retry": True}) if o.status == 409 \
                    else (503, {"code": "storage_unavailable"})
            if o.kind == REFUSED:
                return o.status, {"code": o.code}
            if o.kind == UNAVAILABLE:
                return 503, {"code": "identity_unavailable"}
            return 503, {"code": "outcome_unknown"}
        return call
