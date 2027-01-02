"""R184 step 2: the ledger writer service, the only writer of the capacity ledger.

Design v6 §6 (single ledger writer), over the frozen step-1 contract in
fal_capacity_ledger.py. An internal-ingress HTTP app with one route per typed command:

    POST /v1/commands/<name>   JSON body of named arguments
    POST /v1/read/<kind>       safe read-only views (account, approval, item, attempt)
    GET  /healthz

Authentication (§6.3), checked here before the ledger's own role and binding checks:
- Every call carries an Entra **app-only** access token (Authorization: Bearer) for this
  service's audience. Exactly one Ledger.* app role; the caller's object ID must be on the
  pinned allowlist for that role; delegated tokens (scp) are refused on this header.
- Owner commands also carry the signed-in Admin's **delegated** token (X-Ledger-Owner-Token,
  scope Ledger.Owner, from the pinned Studio client) and the confirm hash Studio computed from
  what the Admin saw (X-Ledger-Confirm). The ledger checks the oid allowlist, age, single use
  (uti) and the hash.

Response rules:
- Every response is ``Cache-Control: no-store``. A send authorization nonce appears only in
  the direct response of the committing markSending; replays return state only.
- LedgerRefused -> 422 {"code"}; LedgerConflict -> 409 {"code": "concurrent_update",
  "retry": true}; LedgerAmbiguous -> 503 {"code": "outcome_unknown"} (retry only with the
  same commandId where the command defines one; a lost markSending reply is abandoned, never
  re-sent); identity -> 401; permission -> 403; malformed request -> 400 or 413.
- No token, nonce, payload or prompt is ever logged or echoed in an error.

Step-2a review fixes (step 2b):
- High: every /v1 request names its target ledger in X-Ledger-Account and X-Ledger-Environment;
  both must equal this writer's pinned account fingerprint and environment before any ledger
  access, and the owner confirm hash binds both (fal_capacity_ledger.confirm_hash).
- Reads: the role is checked before any lookup; dispatch callers see only their own lane, and
  an attempt only with the writer-issued execution ID it was created under. A row the caller may
  not see answers exactly like a missing row.
- Blocking storage and key work runs off the event loop; Stop, pause and cancel have their own
  worker slots so a saturated pool of ordinary requests cannot starve them.
- An ASGI boundary enforces the body limit while streaming, sets no-store on every response
  (including framework 404/405 and 500), and replaces any unexpected error with a fixed body.
  Nested arguments are validated exactly; duplicate JSON keys are refused.
"""

import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
import re
import weakref
from uuid import UUID

import anyio
import anyio.to_thread
from azure.core.exceptions import AzureError
import jwt
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

import threading
import time

import r184_observability as diag

from ledger_inventory import INVENTORY_KEYS, SYNTHETIC_PREFIX, validate_inventory  # noqa: F401  (moved, unchanged)

from fal_capacity_ledger import (
    ABORTED, CREATED, SENDING, LANES, MAX_EVIDENCE_ROWS, _utc, MAX_SHOTS, ROLE_API, ROLE_COLLECT, ROLE_DISPATCH, ROLE_SETTLE, ROLE_ADOPT_LONG, SHA256_RE, Caller, Ledger,
    LedgerAmbiguous, LedgerConflict, LedgerRefused, OwnerToken, _capacity_view,
)

MAX_BODY = 256 * 1024
MAX_TOKEN = 8192
MAX_STR = 200
MAX_NANO = 2 ** 63 - 1
MAX_AMOUNTS = 1000
PROTOCOL_VERSION = 3                     # R184 unified protocol v3 contract (rev 4)
STOP_COMMANDS = frozenset({"stop"})
CONTROL_COMMANDS = frozenset({"pause_admission", "cancel"})
STOP_SLOTS, CONTROL_SLOTS, GENERAL_SLOTS = 2, 4, 16
LATCH_CONFLICT_RETRIES = 5               # stop / pause latch: retried in the writer on an ETag conflict
OWNER_SCOPE = "Ledger.Owner"
ALL_ROLES = (ROLE_API, ROLE_SETTLE, ROLE_COLLECT, ROLE_ADOPT_LONG) + tuple(ROLE_DISPATCH.values())
DISPATCH_ROLES = tuple(ROLE_DISPATCH.values())
_HEX64 = re.compile(r"[0-9a-f]{64}")


class IdentityError(Exception):
    """HTTP 401."""


class PermissionDenied(Exception):
    """HTTP 403."""


class BadRequest(Exception):
    """HTTP 400."""


class KeysUnavailable(Exception):
    """HTTP 503: the signing keys could not be fetched; nothing is decided or written."""


class WrongLedger(Exception):
    """HTTP 421: the request names another account or environment; nothing is read or written."""


KEY_LOCK_WAIT_SECONDS = 3


class _TimedLock:
    """A lock whose ``with`` gives up after a bound and fails closed (KeyDependencyError)."""

    def __init__(self, wait):
        self._lock, self.wait = threading.Lock(), wait

    def __enter__(self):
        from project_signing_keys import KeyDependencyError
        if not self._lock.acquire(timeout=self.wait):
            raise KeyDependencyError("Signing key refresh busy")
        return self

    def __exit__(self, *exc):
        self._lock.release()
        return False


def writer_key_cache(loader=None, clock=None):
    """Step-2b M1: the repo's SigningKeyCache, with two changes for the writer:
    - an unexpired cached key is served WITHOUT taking the refresh lock, so a stalled refresh
      for another key id never delays Stop;
    - a caller that does need a refresh waits for the lock at most KEY_LOCK_WAIT_SECONDS, then
      fails closed (503 identity_unavailable). Unknown or expired keys are never accepted."""
    import time
    from project_signing_keys import SigningKeyCache, fetch_keys

    class WriterKeyCache(SigningKeyCache):
        def get(self, url, kid):
            keys, expires, current, failed = self.keys, self.expires, self.url, self.failed
            if current == url and not failed and self.clock() < expires and kid in keys:
                return keys[kid]
            return SigningKeyCache.get(self, url, kid)

    cache = WriterKeyCache(loader=loader or fetch_keys, clock=clock or time.monotonic)
    cache.lock = _TimedLock(KEY_LOCK_WAIT_SECONDS)
    return cache


class CachedJwks:
    """Adapter from the repo's hardened SigningKeyCache (project_signing_keys) to the
    get_signing_key_from_jwt interface. A key-fetch failure is 503, never 401 or a pass."""

    def __init__(self, url, cache=None):
        self.url, self.cache = url, cache or writer_key_cache()

    def get_signing_key_from_jwt(self, token):
        from project_signing_keys import KeyDependencyError
        kid = jwt.get_unverified_header(token).get("kid")
        try:
            return type("K", (), {"key": self.cache.get(self.url, kid)})()
        except KeyDependencyError as exc:
            raise KeysUnavailable() from exc


# ----------------------------------------------------------------------------- configuration
def _guid(v):
    return isinstance(v, str) and str(UUID(v)) == v


def _api_uri(v):
    return isinstance(v, str) and v.startswith("api://") and _guid(v[6:])


class WriterConfig:
    """Pinned identity configuration. Every value is required; nothing defaults open.

    Step-2b H1 / step-2c: every Fal account and environment has its own writer with its own token
    audience, identity and table, all taken from one validated deployment inventory. This writer
    is the inventory entry for its (account, environment), and its audience must be that entry's.

    Step-2c High: Entra v2 access tokens carry the API's application (client) ID GUID as ``aud``.
    ``audience`` is the resource URI clients request tokens for (api://<app id>); the JWT
    audience validated is ``token_audience``, the bare GUID."""

    def __init__(self, *, tenant, audience, role_oids, owner_oids, studio_client_id,
                 account, environment, inventory, more_roles=()):
        if not _guid(tenant):
            raise ValueError("tenant must be a canonical UUID")
        if not _api_uri(audience):
            raise ValueError("audience must be api://<application id>")
        self.roles = ALL_ROLES + tuple(more_roles)               # 5.5 (R206): the key service's, only with its switch
        if set(role_oids) - set(self.roles):
            raise ValueError("unknown role in role_oids")
        self.tenant, self.audience, self.token_audience = tenant, audience, audience[6:]
        self.issuer = f"https://login.microsoftonline.com/{tenant}/v2.0"
        self.jwks_url = f"https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys"
        self.role_oids = {r: frozenset(str(UUID(o)) for o in oids) for r, oids in role_oids.items()}
        self.owner_oids = frozenset(str(UUID(o)) for o in owner_oids)
        self.studio_client_id = str(UUID(studio_client_id))
        if not (isinstance(account, str) and account and isinstance(environment, str) and environment):
            raise ValueError("account and environment are required")
        self.inventory_digest = validate_inventory(inventory)
        mine = [e for e in inventory if (e["account"], e["environment"]) == (account, environment)]
        if len(mine) != 1 or mine[0]["audience"] != audience:
            raise ValueError("this writer's audience is not the one pinned to its account")
        self.account, self.environment, self.entry = account, environment, dict(mine[0])

    @classmethod
    def from_env(cls, more_roles=()):
        return cls(more_roles=more_roles, tenant=os.environ["LEDGER_TENANT_ID"], audience=os.environ["LEDGER_AUDIENCE"],
                   role_oids=json.loads(os.environ["LEDGER_ROLE_OIDS"]),
                   owner_oids=json.loads(os.environ["LEDGER_OWNER_OIDS"]),
                   studio_client_id=os.environ["LEDGER_STUDIO_CLIENT_ID"],
                   account=os.environ["LEDGER_ACCOUNT_FP"], environment=os.environ["LEDGER_ENVIRONMENT"],
                   inventory=json.loads(os.environ["LEDGER_INVENTORY"]))


# ----------------------------------------------------------------------------- tokens
def _decode(token, cfg, jwks_client):
    if not isinstance(token, str) or not 1 <= len(token) <= MAX_TOKEN:
        raise IdentityError("token")
    try:
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise jwt.InvalidTokenError("header")
        key = jwks_client.get_signing_key_from_jwt(token).key
        claims = jwt.decode(token, key, algorithms=["RS256"], issuer=cfg.issuer, audience=cfg.token_audience,
                            options={"require": ["exp", "iat", "iss", "aud", "tid", "oid"]}, leeway=30)
    except (jwt.PyJWTError, ValueError, TypeError, AttributeError) as exc:
        raise IdentityError("token") from exc
    if claims.get("tid") != cfg.tenant:
        raise IdentityError("tenant")
    try:
        oid = str(UUID(str(claims.get("oid"))))
    except ValueError as exc:
        raise IdentityError("oid") from exc
    return claims, oid


def app_caller(token, cfg, jwks_client):
    """An app-only token with exactly one Ledger role and a pinned object ID for that role."""
    claims, oid = _decode(token, cfg, jwks_client)
    if "scp" in claims:
        raise PermissionDenied("delegated token on the app header")
    roles = claims.get("roles")
    if not isinstance(roles, list) or len(roles) != 1 or roles[0] not in cfg.roles:
        raise PermissionDenied("exactly one ledger role required")
    role = roles[0]
    if oid not in cfg.role_oids.get(role, frozenset()):
        raise PermissionDenied("caller not pinned for role")
    return Caller(oid, role)


def owner_token(token, confirm, cfg, jwks_client):
    """The Admin's delegated token for this audience, from the pinned Studio client."""
    claims, oid = _decode(token, cfg, jwks_client)
    scopes = claims.get("scp")
    if not isinstance(scopes, str) or OWNER_SCOPE not in scopes.split():
        raise PermissionDenied("owner scope required")
    if claims.get("azp") != cfg.studio_client_id or "roles" in claims:
        raise PermissionDenied("owner token from an unexpected client")
    uti = claims.get("uti")
    if not isinstance(uti, str) or not 8 <= len(uti) <= 64:
        raise IdentityError("uti")
    if not isinstance(confirm, str) or not _HEX64.fullmatch(confirm):
        raise BadRequest("confirm hash required")
    return OwnerToken(uti, oid, datetime.fromtimestamp(int(claims["iat"]), timezone.utc), confirm)


# ----------------------------------------------------------------------------- command table
def _b64(value):
    if not isinstance(value, str) or len(value) > 200_000:
        raise BadRequest("payload_b64")
    try:
        return base64.b64decode(value, validate=True)
    except ValueError as exc:
        raise BadRequest("payload_b64") from exc


def _str(v):
    return type(v) is str and 1 <= len(v) <= MAX_STR


def _nano(v):
    return type(v) is int and 0 <= v <= MAX_NANO


def _shots(v):
    """5.4: every shot names its endpoint, or none does (then the plan has one endpoint)."""
    keys = {"logicalShotId", "digest", "shape"}
    return (type(v) is list and 1 <= len(v) <= MAX_SHOTS
            and all(type(s) is dict and set(s) in (keys, keys | {"endpoint"}) and set(s) == set(v[0])
                    and all(_str(x) for x in s.values()) for s in v))


def _fresh(v):
    return type(v) is list and len(v) <= MAX_SHOTS and all(_str(x) for x in v)


def _amounts(v):
    return type(v) is dict and len(v) <= MAX_AMOUNTS and all(_str(k) and _nano(x) for k, x in v.items())


def _rows(v):
    # the ledger validates every row against EVIDENCE_SCHEMA; here only the envelope
    return type(v) is list and 1 <= len(v) <= MAX_EVIDENCE_ROWS and all(type(r) is dict for r in v)


def _facts(v):
    return type(v) is list and len(v) <= 90 and all(type(f) is list for f in v)      # the ledger checks each one


def _bool(v):
    return type(v) is bool


def _lane(v):
    return v in LANES


def _sha(v):
    return type(v) is str and SHA256_RE.fullmatch(v) is not None


def _obj(v):
    return type(v) is dict


def _int(v):
    return type(v) is int and 0 <= v <= MAX_NANO


def _payload(v):
    return type(v) is str and 1 <= len(v) <= 200_000


S, N, B = _str, _nano, _bool
# name -> (roles, owner, required args, optional args, needs execution id); every value a validator
OP = {"operation_id": S}
COMMANDS = {
    # API (owner commands need the Admin token and confirm hash; v3: an operation_id receipt)
    "stop": ((ROLE_API,), False, {}, {}, False),
    "pause_admission": ((ROLE_API,), False, {}, {}, False),
    "cancel": ((ROLE_API,), False, {"approval_id": S}, {}, False),
    "resume": ((ROLE_API,), True, {}, {**OP, "challenge_id": S}, False),
    "record_cutover": ((ROLE_API,), True,
                       {"legacy_exposure_nano": N, "inventory_digest": S, "inventory_complete": B}, OP, False),
    "quiet_period_start": ((ROLE_API,), True, {}, {**OP, "freeze_id": S}, False),
    "resolve_bill_anomaly": ((ROLE_API,), True, {"row_key": S, "amount_nano": N}, OP, False),
    "resolve_conflict": ((ROLE_API,), True, {"item_key": S}, OP, False),
    "approve": ((ROLE_API,), True, {"approval_id": S, "lane": _lane, "project": S, "cutoff": S, "shots": _shots},
                {"fresh_render": _fresh, "quote_digest": _sha, "endpoint": S, "quote_expires_at": S, **OP}, False),
    "reconcile_job": ((ROLE_API,), True, {"approval_id": S, "amounts": _amounts}, OP, False),
    "record_pilot_scope": ((ROLE_API,), True, {**OP, "scope": _obj}, {}, False),
    "freeze_for_baseline": ((ROLE_API,), True, dict(OP), {}, False),
    "cancel_freeze": ((ROLE_API,), True, {**OP, "freeze_id": S}, {}, False),
    "activation_challenge": ((ROLE_API,), True, {**OP, "purpose": S}, {}, False),
    "record_activation": ((ROLE_API,), True, {**OP, "challenge_id": S}, {"replaces": S}, False),
    "accept_key_policy": ((ROLE_API,), True, dict(OP), {}, False),
    "record_render_policy": ((ROLE_API,), True, {**OP, "approved_render": _obj}, {}, False),
    "revoke_activation": ((ROLE_API,), True, {**OP, "activation_id": S}, {}, False),
    # dispatch (lane workers)
    "acquire_lane_lock": (DISPATCH_ROLES, False, {"lane": _lane}, {}, False),
    "release_lane": (DISPATCH_ROLES, False, {"lane": _lane}, {}, True),
    "create_intent": (DISPATCH_ROLES, False, {"item_key": S}, {}, True),
    "mark_sending": (DISPATCH_ROLES, False, {"attempt_key": S, "command_id": S, "payload_b64": _payload},
                     {"key_id_fp": _sha, "vault_version": S, "deployment": _obj}, True),
    "abandon_attempt": (DISPATCH_ROLES, False, {"attempt_key": S}, {}, True),
    "burn_authorization": (DISPATCH_ROLES, False, {"attempt_key": S}, {}, True),
    "record_send_result": (DISPATCH_ROLES, False, {"attempt_key": S, "request_id": S},
                           {"status_url": S, "response_url": S}, True),
    "record_unknown": (DISPATCH_ROLES, False, {"attempt_key": S}, {"fal_status": _int}, True),
    "abort_stale_unsent": (DISPATCH_ROLES, False, {"attempt_key": S}, {}, True),
    "attest_render": ((ROLE_DISPATCH["long-video"],), False,
                      {"challenge_id": S, "nonce": S, "key_id_fp": _sha, "vault_version": S, "deployment": _obj},
                      {}, False),
    # settlement
    "expire_sending": ((ROLE_SETTLE,), False, {"attempt_key": S}, {}, False),
    "release_credited_holds": ((ROLE_SETTLE,), False, {"request_id": S}, {}, False),
    "pending_release_work": ((ROLE_SETTLE,), False, {}, {}, False),
    "pending_expiry_work": ((ROLE_SETTLE,), False, {}, {}, False),
    "sweep": ((ROLE_SETTLE,), False, {"item_key": S}, {}, False),
    "record_provider_terminal": ((ROLE_SETTLE,), False,
                                 {"attempt_key": S, "request_id": S, "status": S, "evidence_key": S}, {}, False),
    "finalize_item": ((ROLE_SETTLE,), False, {"item_key": S}, {}, False),
    "pending_terminal_work": ((ROLE_SETTLE,), False, {}, {}, False),
    "release_fence": ((ROLE_SETTLE,), False, {}, {}, False),
    # collector
    "collector_claim_status": ((ROLE_COLLECT,), False, {}, {}, False),
    "collector_claim": ((ROLE_COLLECT,), False, {"expected": N}, {}, False),
    "collector_start": ((ROLE_COLLECT,), False, {"claim": N}, {}, False),
    "publish_evidence": ((ROLE_COLLECT,), False, {"epoch": N, "rows": _rows, "claim": N}, {}, False),
    "record_coverage": ((ROLE_COLLECT,), False, {"epoch": N, "claim": N, "gen": _int, "read": _obj, "facts": _facts}, {}, False),  # 5.5
    "attest_key_policy": ((ROLE_COLLECT,), False,
                          {"challenge_id": S, "nonce": S, "found": B, "key_list_digest": _sha, "obs_gen": _int},
                          {"team_fp": S, "key_id_fp": _sha, "effective": _obj, "key_ends": _obj}, False),
    # adopter (long video): its only write
    "record_archive": ((ROLE_ADOPT_LONG,), False,
                       {"bind_id": _sha, "blob_key": S, "blob_etag": S, "size_bytes": _int, "sha256": _sha}, {}, False),
    # 5.3: the final receipt; automatic closing and recovery
    "record_final": ((ROLE_ADOPT_LONG,), False,
                     {"approval_id": S, "blob_key": S, "blob_etag": S, "size_bytes": _int, "sha256": _sha}, {}, False),
    "start_final_try": ((ROLE_ADOPT_LONG,), False, {"approval_id": S}, {}, False),
    "open_build": ((ROLE_API,), False, {"approval_id": S, "project": S, "owner_ref": _sha, "quote_digest": _sha,
                                        "quote_expires_at": S}, {}, False),
    "prepare_build": ((ROLE_API,), False, {"approval_id": S, "project": S, "owner_ref": _sha, "quote_digest": _sha,
                                           "quote_expires_at": S}, {"max_charge_nano": S}, False),
    "decline_build": ((ROLE_API, ROLE_SETTLE), False, {"approval_id": S}, {}, False),
    "pending_recovery_work": ((ROLE_SETTLE,), False, {}, {}, False),
    "close_stalled": ((ROLE_SETTLE,), False, {"approval_id": S}, {}, False),
    "adopt_proven_request": ((ROLE_SETTLE,), False, {"attempt_key": S}, {}, False),
    "settle_never_arrived": ((ROLE_SETTLE,), False, {"attempt_key": S}, {}, False),
}


def _args(name, body):
    roles, owner, required, optional, needs_exec = COMMANDS[name]
    if type(body) is not dict:
        raise BadRequest("body must be an object")
    allowed = set(required) | set(optional) | ({"execution_id"} if needs_exec else set())
    if set(body) - allowed or set(required) - set(body):
        raise BadRequest("arguments")
    for k, valid in {**required, **optional}.items():
        if k in body and not valid(body[k]):
            raise BadRequest("arguments")
    if needs_exec and not (type(body.get("execution_id")) is str and 1 <= len(body["execution_id"]) <= 64):
        raise BadRequest("execution_id")
    out = {k: v for k, v in body.items() if k != "execution_id"}
    if name == "mark_sending":
        out["payload"] = _b64(out.pop("payload_b64"))
    if name in ("record_archive", "record_final"):
        out["sha256_hex"] = out.pop("sha256")
    return out, body.get("execution_id")


def _parse(raw):
    """Strict JSON: an object at the top, no duplicate keys anywhere."""
    def no_dups(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise BadRequest("duplicate key")
            obj[k] = v
        return obj
    try:
        body = json.loads(raw, object_pairs_hook=no_dups) if raw else {}
    except (ValueError, RecursionError) as exc:
        raise BadRequest("json") from exc
    if type(body) is not dict:
        raise BadRequest("body must be an object")
    return body


# ----------------------------------------------------------------------------- ASGI boundary
def _fixed(status, code):
    body = json.dumps({"code": code}).encode()
    return ({"type": "http.response.start", "status": status,
             "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                         (b"cache-control", b"no-store")]},
            {"type": "http.response.body", "body": body})


class _Refuse(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code


class Boundary:
    """Outermost ASGI layer: streaming body limit, no-store on every response, and a fixed,
    non-echoing body for any error the routes did not map."""

    def __init__(self, app, max_body=MAX_BODY):
        self.app, self.max_body = app, max_body
        self._started = time.monotonic()
        self._started_at = datetime.now(timezone.utc).isoformat()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            async def observe(message):
                if message["type"] == "lifespan.startup.complete":
                    diag.startup("writer", self._started, self._started_at)
                await send(message)
            return await self.app(scope, receive, observe)
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = False

        async def send_no_store(msg):
            nonlocal started
            if msg["type"] == "http.response.start":
                started = True
                headers = [(k, v) for k, v in msg.get("headers", []) if k.lower() != b"cache-control"]
                msg = {**msg, "headers": headers + [(b"cache-control", b"no-store")]}
            await send(msg)

        async def refuse(status, code):
            for msg in _fixed(status, code):
                await send(msg)

        try:
            body = await self._read(scope, receive)
        except _Refuse as r:
            return await refuse(r.status, r.code)
        except Exception:                        # step-2b L1: request acquisition is inside too
            return await refuse(400, "bad_request")
        if body is None:
            return
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        try:
            await self.app(scope, replay, send_no_store)
        except Exception:
            if not started:
                await refuse(500, "internal")

    async def _read(self, scope, receive):
        lengths = {v for k, v in scope.get("headers", []) if k.lower() == b"content-length"}
        if len(lengths) > 1:
            raise _Refuse(400, "bad_request")            # conflicting Content-Length values
        for v in lengths:
            if not (1 <= len(v) <= 10 and v.isdigit()):  # bounded before any int conversion
                raise _Refuse(413 if v.isdigit() else 400, "too_large" if v.isdigit() else "bad_request")
            if int(v) > self.max_body:
                raise _Refuse(413, "too_large")
        chunks, size = [], 0
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return None
            chunk = msg.get("body", b"")
            size += len(chunk)
            if size > self.max_body:
                raise _Refuse(413, "too_large")
            chunks.append(chunk)
            if not msg.get("more_body"):
                return b"".join(chunks)


# ----------------------------------------------------------------------------- app
def create_app(ledger: Ledger, cfg: WriterConfig, jwks_client, *, key_versions=False):
    if (ledger.account, ledger.env) != (cfg.account, cfg.environment):
        raise ValueError("the ledger and the identity config name different accounts")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    limiters = weakref.WeakKeyDictionary()   # per event loop: {"control"|"general": CapacityLimiter}

    def limiter(kind):
        import asyncio
        per_loop = limiters.setdefault(asyncio.get_running_loop(), {})
        if kind not in per_loop:
            per_loop[kind] = anyio.CapacityLimiter(
                {"stop": STOP_SLOTS, "control": CONTROL_SLOTS}.get(kind, GENERAL_SLOTS))
        return per_loop[kind]

    def reply(status, body):
        return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})

    @app.exception_handler(Exception)
    async def internal(request, exc):           # never echo the exception
        return reply(500, {"code": "internal"})

    def bearer(request):
        h = request.headers.get("authorization", "")
        if not h.startswith("Bearer "):
            raise IdentityError("missing")
        return h[7:]

    def same(a, b):
        return isinstance(a, str) and hmac.compare_digest(a.encode(), b.encode())

    def this_ledger(request):
        """Step-2a High: the request must name exactly this writer's account and environment."""
        if not (same(request.headers.get("x-ledger-account"), ledger.account)
                and same(request.headers.get("x-ledger-environment"), ledger.env)):
            raise WrongLedger()

    def guarded(fn):
        try:
            return fn()
        except KeysUnavailable:
            return reply(503, {"code": "identity_unavailable"})
        except IdentityError:
            return reply(401, {"code": "unauthenticated"})
        except PermissionDenied:
            return reply(403, {"code": "forbidden"})
        except WrongLedger:
            return reply(421, {"code": "wrong_ledger"})
        except BadRequest:
            return reply(400, {"code": "bad_request"})
        except LedgerConflict:
            return reply(409, {"code": "concurrent_update", "retry": True})
        except LedgerRefused as exc:
            return reply(422, {"code": exc.code})
        except LedgerAmbiguous:
            return reply(503, {"code": "outcome_unknown"})
        except AzureError:                      # a read failed before any write was attempted
            return reply(503, {"code": "storage_unavailable"})

    async def off_loop(kind, fn):
        return await anyio.to_thread.run_sync(lambda: guarded(fn), limiter=limiter(kind))

    @app.get("/healthz")
    def healthz():
        return reply(200, {"ok": True, "protocol": PROTOCOL_VERSION, "inventory": cfg.inventory_digest})

    if key_versions:                            # the three approved jobs (LEDGER_KEY_JOBS). 5.5 (R206 to R212); off: these names are unknown, as before
        import sys
        from ledger_key_writer import attach
        attach(app, ledger, cfg, jwks_client, jobs=key_versions, svc=sys.modules[__name__], bearer=bearer, this_ledger=this_ledger,
               off_loop=off_loop, reply=reply)

    @app.post("/v1/commands/{name}")
    async def command(name: str, request: Request):
        if name not in COMMANDS or (name == "record_coverage" and ledger.coverage is None):      # off: as a 5.4.4 writer
            return reply(404, {"code": "unknown_command"})
        raw = await request.body()

        def run():
            roles, owner, *_ = COMMANDS[name]
            caller = app_caller(bearer(request), cfg, jwks_client)
            if caller.role not in roles:
                raise PermissionDenied("role")
            this_ledger(request)
            args, execution_id = _args(name, _parse(raw))
            if owner and ledger.pilot and "operation_id" not in args:
                raise BadRequest("arguments")            # v3 §7: every owner command has a receipt
            caller.execution_id = execution_id
            call = getattr(ledger, name)
            challenge_context, replay_context = diag.CHALLENGE.set(args.get("challenge_id")), diag.REPLAYED.set(False)
            fields = {"command": name, "approval_id": args.get("approval_id"), "attempt_id": args.get("attempt_key"),
                      "item_id": args.get("item_key")}
            try:
                if owner:
                    token = owner_token(request.headers.get("x-ledger-owner-token"),
                                        request.headers.get("x-ledger-confirm"), cfg, jwks_client)
                    result = call(caller, token, **args)
                elif name in ("stop", "pause_admission"):
                    result = _latch(call, caller)
                else:
                    result = call(caller, **args)
            except LedgerConflict:
                diag.emit("writer_command", outcome="no_write", reason="concurrent_update", retryable=True, **fields)
                raise
            except LedgerRefused as exc:
                diag.emit("writer_command", outcome="no_write", reason=exc.code, **fields)
                raise
            except LedgerAmbiguous:
                diag.emit("writer_command", outcome="unknown", reason="outcome_unknown", **fields)
                raise
            except AzureError:
                diag.emit("writer_command", outcome="unavailable", reason="storage_unavailable", **fields)
                raise
            else:
                outcome = "replayed" if diag.REPLAYED.get() else "committed"        # R249: what was saved, in one word
                if type(result) is dict:
                    if name == "approve" and type(result.get("maxChargeNano")) is int:
                        fields["max_charge_nano"] = fields["hold_nano"] = result["maxChargeNano"]
                    if name == "publish_evidence" and result.get("faults"):
                        outcome, fields["reason"] = "rejected", "evidence_conflict"     # none of the batch; both stops are set
                    if name == "mark_sending":
                        fields["authorization_issued"] = "authorization" in result
                        fields["reason"] = result.get("reason")
                        outcome = "committed" if "authorization" in result else "declined" if result.get("reason") else "replayed"
                    if name == "create_intent":
                        fields["attempt_id"] = result.get("attempt")
                diag.emit("writer_command", outcome=outcome, **fields)
                return reply(200, {"result": result})
            finally:
                diag.CHALLENGE.reset(challenge_context)
                diag.REPLAYED.reset(replay_context)
        kind = "stop" if name in STOP_COMMANDS else "control" if name in CONTROL_COMMANDS else "general"
        trace = diag.TRACE.set(diag.request_id(request.scope.get("headers", [])))
        started = time.monotonic()
        try:
            response = await off_loop(kind, run)
            refusal_code = None
            if response.status_code >= 400 and len(response.body) <= 1024:
                # Writer's own fixed error document; emit filters code to the contract.
                try:
                    refusal_code = json.loads(response.body).get("code")
                except (ValueError, TypeError, AttributeError):
                    pass
            diag.emit("writer_command", command=name, stage="http_response", status=response.status_code,
                      reason=refusal_code, elapsed_ms=int((time.monotonic()-started)*1000))
            return response
        finally:
            diag.TRACE.reset(trace)

    @app.post("/v1/read/{kind}")
    async def read(kind: str, request: Request):
        if kind not in READ_ROLES or (kind == "coverage" and ledger.coverage is None):
            return reply(404, {"code": "unknown_read"})
        raw = await request.body()

        def run():
            caller = app_caller(bearer(request), cfg, jwks_client)
            if caller.role not in READ_ROLES[kind]:          # before any lookup: no existence oracle
                raise PermissionDenied("role")
            this_ledger(request)
            body = _parse(raw)
            dispatch = caller.role in DISPATCH_ROLES
            if kind == "recovery":
                return reply(200, {"result": _recovery(ledger, caller, body, dispatch)})
            if kind == "pending_items":
                return reply(200, {"result": _pending_items(ledger, caller, body)})
            if kind == "account":
                if not body:                             # unchanged: running jobs check this exact shape
                    return reply(200, {"result": _capacity_view(ledger)})
                if set(body) != {"view", "project", "viewer"} or body["view"] != "summary" \
                        or not _str(body["project"]) or not _str(body["viewer"]):
                    raise BadRequest("read")
                if caller.role != ROLE_API:
                    raise PermissionDenied("role")
                return reply(200, {"result": ledger.account_summary(caller, project=body["project"], viewer=body["viewer"])})
            if kind in V3_READS:
                return reply(200, {"result": V3_READS[kind](ledger, caller, body)})
            allowed = {"key", "execution_id"} if (kind == "attempt" and dispatch) else {"key"}
            if set(body) != allowed or not _str(body["key"]):
                raise BadRequest("read")
            if "execution_id" in body and not (type(body["execution_id"]) is str
                                               and 1 <= len(body["execution_id"]) <= 64):
                raise BadRequest("read")
            prefix = {"anomaly": "billanomaly"}.get(kind, kind) + ":"
            key = body["key"] if body["key"].startswith(prefix) else prefix + body["key"]
            row = ledger._get(key)
            if row is None or (dispatch and not _visible(kind, row, caller, body.get("execution_id"))):
                raise LedgerRefused("not_found")          # hidden answers exactly like missing
            if caller.role == ROLE_ADOPT_LONG and row.get("lane") != "long-video":
                raise LedgerRefused("not_found")
            out = {k: v for k, v in row.items() if k in SAFE_FIELDS[kind]}
            if kind == "attempt":
                out["bindStatus"] = ledger.bind_status(row)
                out["providerTerminal"] = row.get("providerTerminal") or None
            return reply(200, {"result": out})
        trace = diag.TRACE.set(diag.request_id(request.scope.get("headers", [])))
        started = time.monotonic()
        try:
            response = await off_loop("general", run)
            diag.emit("writer_command", command=kind, stage="read_response", status=response.status_code,
                      outcome="read_ok" if response.status_code == 200 else "refused" if response.status_code < 500 else "unavailable",
                      elapsed_ms=int((time.monotonic()-started)*1000))
            return response
        finally:
            diag.TRACE.reset(trace)

    return Boundary(app)


def _recovery(ledger, caller, body, dispatch):
    """Step-2b M2: the worker recovery view for one item. It names the item's active attempt and
    the one recovery command the caller may use; it never returns a nonce, command ID, tag token
    or another execution's ID. A dispatch caller must name its execution and its lane's item."""
    allowed = {"item_key", "execution_id"} if dispatch else {"item_key"}
    if set(body) != allowed or not _str(body["item_key"]):
        raise BadRequest("read")
    execution_id = body.get("execution_id")
    if dispatch and not (type(execution_id) is str and 1 <= len(execution_id) <= 64):
        raise BadRequest("read")
    key = body["item_key"] if body["item_key"].startswith("item:") else "item:" + body["item_key"]
    item = ledger._get(key)
    if item is None or (dispatch and ROLE_DISPATCH.get(item.get("lane")) != caller.role):
        raise LedgerRefused("not_found")
    out = {"item": key, "itemState": item["state"], "sent": item.get("sent") is True,
           "attempts": int(item.get("attempts", 0)), "activeAttempt": item.get("activeAttempt") or None,
           "attemptState": None, "ownExecution": False, "holdsLane": False, "action": "none",
           "advisory": True}
    if not out["activeAttempt"]:
        return out
    att = ledger._get(out["activeAttempt"])
    if att is None:
        raise LedgerRefused("not_found")
    lane = ledger._get("lane:" + item["lane"]) or {}
    own = (dispatch and att.get("callerOid") == caller.oid
           and hmac.compare_digest(str(att.get("executionId", "")).encode(), str(execution_id).encode()))
    holds_lane = bool(dispatch and lane.get("holderOid") == caller.oid
                      and hmac.compare_digest(str(lane.get("executionId", "")).encode(), str(execution_id).encode())
                      and bool(lane.get("expiresAt")) and _utc(lane["expiresAt"]) > ledger.clock())
    same_epoch = int(att.get("laneEpoch", -1)) == int(lane.get("epoch", -2))
    out["attemptState"], out["ownExecution"], out["holdsLane"] = att["state"], bool(own), holds_lane
    # Step-2c Medium: advice matches what the writer will accept now (the ledger's _own_attempt
    # and _lane_held rules). It is advisory; the command's own reply is the only receipt.
    if att["state"] in (CREATED, SENDING) and own and holds_lane and same_epoch:
        out["action"] = "abandon_attempt"            # created -> aborted_unsent; sending -> burned
    elif att["state"] == CREATED and own:
        out["action"] = "reacquire_lane"             # own lease ended, provably unsent: a new
                                                     # execution recovers with abort_stale_unsent
    # step-2d review: a SENDING attempt whose lease ended blocks the lane (lane_inflight) until
    # Settle's expire_sending moves it to unknown; its hold stays. Never reacquire, never resend.
    elif att["state"] == CREATED:
        stale = int(att.get("laneEpoch", 0)) < int(lane.get("epoch", 0))
        out["action"] = "abort_stale_unsent" if (holds_lane and stale) else "wait"
    elif att["state"] == SENDING:
        out["action"] = "settlement"                 # expire_sending (Settle) once the lease ends
    elif att["state"] == ABORTED:
        out["action"] = "none"                       # a new create_intent may follow
    else:
        out["action"] = "settlement"                 # submitted / unknown / burned: never resend
    return out


def _pending_items(ledger, caller, body):
    """Step 3j: the lane's admitted, unsent work list. Only the lane's own Dispatch role; the lane
    is checked against the caller's role before any lookup (no cross-lane oracle)."""
    if not ({"lane"} <= set(body) <= {"lane", "after"}) or not _str(body["lane"]):
        raise BadRequest("read")
    if body["lane"] not in LANES or ROLE_DISPATCH.get(body["lane"]) != caller.role:
        raise PermissionDenied("role")
    after = body.get("after")
    if "after" in body and not (_str(after) and after.startswith("item:") and len(after) <= 128):
        raise BadRequest("read")
    return ledger.pending_items(caller, lane=body["lane"], after=after)


def _latch(call, caller):
    """Stop and pause only ever set a latch, so an ETag conflict (another command committed
    first) is retried here rather than handed back to the client as 409."""
    for attempt in range(LATCH_CONFLICT_RETRIES):
        try:
            return call(caller)
        except LedgerConflict:
            if attempt == LATCH_CONFLICT_RETRIES - 1:
                raise


def _visible(kind, row, caller, execution_id):
    """A dispatch caller sees only its own lane; an attempt only under its own execution."""
    if ROLE_DISPATCH.get(row.get("lane")) != caller.role:
        return False
    if kind == "attempt":
        return (row.get("callerOid") == caller.oid and isinstance(execution_id, str)
                and hmac.compare_digest(str(row.get("executionId", "")).encode(), execution_id.encode()))
    return True


def _exact(body, keys):
    if type(body) is not dict or set(body) != set(keys):
        raise BadRequest("read")
    return body


def _approve_preview(ledger, caller, body):
    allowed = {"approval_id", "lane", "project", "cutoff", "shots", "fresh_render", "quote_digest", "endpoint",
               "quote_expires_at"}
    required = {"approval_id", "lane", "project", "cutoff", "shots"}
    if type(body) is not dict or not required <= set(body) <= allowed:
        raise BadRequest("read")
    checks = {"approval_id": S, "lane": _lane, "project": S, "cutoff": S, "shots": _shots, "fresh_render": _fresh,
              "quote_digest": _sha, "endpoint": S, "quote_expires_at": S}
    if not all(checks[k](v) for k, v in body.items()):
        raise BadRequest("read")
    return ledger.approve_preview(caller, **body)


OWNER_PREVIEW = ("record_cutover", "record_pilot_scope", "freeze_for_baseline", "cancel_freeze",
                 "quiet_period_start", "activation_challenge", "record_activation", "resume",
                 "record_render_policy", "revoke_activation", "accept_key_policy")


def _owner_preview(ledger, caller, body):
    """12-22: {command, args}; args are exactly that owner command's own arguments without
    operation_id, validated by the same table as the command itself."""
    b = _exact(body, {"command", "args"})
    name, args = b["command"], b["args"]
    if name not in OWNER_PREVIEW or type(args) is not dict:
        raise BadRequest("read")
    _roles, _owner, required, optional, _exe = COMMANDS[name]
    required = {k: v for k, v in required.items() if k != "operation_id"}
    optional = {k: v for k, v in optional.items() if k != "operation_id"}
    if not (set(required) <= set(args) <= set(required) | set(optional)):
        raise BadRequest("read")
    if not all({**required, **optional}[k](v) for k, v in args.items()):
        raise BadRequest("read")
    return ledger.owner_preview(caller, command=name, args=args)


def _keyed(fn, field):
    def read(ledger, caller, body):
        b = _exact(body, {field})
        if not _str(b[field]):
            raise BadRequest("read")
        return fn(ledger)(caller, **{field: b[field]})
    return read


def _empty(fn):
    def read(ledger, caller, body):
        _exact(body, set())
        return fn(ledger)(caller)
    return read


V3_READS = {
    "approve_preview": _approve_preview,
    "owner_preview": _owner_preview,
    "bind": _keyed(lambda l: l.read_bind, "item_key"),
    "archive": _keyed(lambda l: l.read_archive, "item_key"),
    "op": _keyed(lambda l: l.read_op, "operation_id"),
    "challenge": _keyed(lambda l: l.read_challenge, "challenge_id"),
    "fence": _empty(lambda l: l.read_fence),
    "activation": _empty(lambda l: l.read_activation),
    "freeze": _empty(lambda l: l.read_freeze),
    # 5.3
    "final": _keyed(lambda l: l.read_final, "approval_id"),
    "pending_finals": _empty(lambda l: l.read_pending_finals),
    "builds": _keyed(lambda l: l.read_builds, "project"),
    "build": _keyed(lambda l: l.read_build, "approval_id"),
    "open_challenge": _empty(lambda l: l.read_open_challenge),
    "tag_floor": _empty(lambda l: l.read_tag_floor),
    "coverage": _empty(lambda l: l.read_coverage),                     # 5.5
    "key_policy": _empty(lambda l: l.read_key_policy),                 # 5.4
}

READ_ROLES = {
    "approve_preview": (ROLE_API,),
    "owner_preview": (ROLE_API,),
    "bind": (ROLE_ADOPT_LONG, ROLE_SETTLE, ROLE_API),
    "archive": (ROLE_ADOPT_LONG, ROLE_SETTLE, ROLE_API),
    "op": (ROLE_API,),
    "challenge": (ROLE_COLLECT, ROLE_DISPATCH["long-video"], ROLE_API),
    "fence": (ROLE_API, ROLE_SETTLE, ROLE_DISPATCH["long-video"], ROLE_ADOPT_LONG),
    "activation": (ROLE_API, ROLE_DISPATCH["long-video"], ROLE_SETTLE),
    "freeze": (ROLE_COLLECT, ROLE_API),
    "final": (ROLE_ADOPT_LONG, ROLE_API),
    "pending_finals": (ROLE_ADOPT_LONG,),
    "builds": (ROLE_API,),
    "tag_floor": (ROLE_COLLECT,),
    "coverage": (ROLE_COLLECT, ROLE_API),
    "key_policy": (ROLE_API,),
    "build": (ROLE_API,),
    "open_challenge": (ROLE_COLLECT, ROLE_DISPATCH["long-video"], ROLE_API),
    "pending_items": DISPATCH_ROLES,
    "anomaly": (ROLE_API, ROLE_SETTLE),
    "recovery": (ROLE_API, ROLE_SETTLE) + DISPATCH_ROLES,
    "account": (ROLE_API, ROLE_SETTLE),
    "approval": (ROLE_API, ROLE_SETTLE, ROLE_ADOPT_LONG) + DISPATCH_ROLES,
    "item": (ROLE_API, ROLE_SETTLE) + DISPATCH_ROLES,
    "attempt": (ROLE_API, ROLE_SETTLE) + DISPATCH_ROLES,
}
SAFE_FIELDS = {
    "approval": {"RowKey", "lane", "project", "cutoff", "state", "maxChargeNano", "quoteDigest", "endpoint",
                 "endpoints"},
    "item": {"RowKey", "approval", "lane", "logicalShotId", "shape", "endpoint", "state", "sent",
             "maxChargeNano", "holdNano", "appliedDebitNano", "requests", "rejectedRequests", "conflict",
             "conflictVersion", "resolvedVersion"},
    "anomaly": {"RowKey", "resolved", "amountNano"},
    "attempt": {"RowKey", "item", "lane", "state", "createdAt", "sendingAt", "requestId", "reason"},
}
