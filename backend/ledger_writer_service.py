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
"""

import base64
from datetime import datetime, timezone
import json
import os
import re
from uuid import UUID

import jwt
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from fal_capacity_ledger import (
    ROLE_API, ROLE_COLLECT, ROLE_DISPATCH, ROLE_SETTLE, Caller, Ledger, LedgerAmbiguous, LedgerConflict,
    LedgerRefused, OwnerToken, _capacity_view,
)

MAX_BODY = 256 * 1024
MAX_TOKEN = 8192
OWNER_SCOPE = "Ledger.Owner"
ALL_ROLES = (ROLE_API, ROLE_SETTLE, ROLE_COLLECT) + tuple(ROLE_DISPATCH.values())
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


class CachedJwks:
    """Adapter from the repo's hardened SigningKeyCache (project_signing_keys) to the
    get_signing_key_from_jwt interface. A key-fetch failure is 503, never 401 or a pass."""

    def __init__(self, url, cache=None):
        from project_signing_keys import CACHE
        self.url, self.cache = url, cache or CACHE

    def get_signing_key_from_jwt(self, token):
        from project_signing_keys import KeyDependencyError
        kid = jwt.get_unverified_header(token).get("kid")
        try:
            return type("K", (), {"key": self.cache.get(self.url, kid)})()
        except KeyDependencyError as exc:
            raise KeysUnavailable() from exc


# ----------------------------------------------------------------------------- configuration
class WriterConfig:
    """Pinned identity configuration. Every value is required; nothing defaults open."""

    def __init__(self, *, tenant, audience, role_oids, owner_oids, studio_client_id):
        if str(UUID(tenant)) != tenant:
            raise ValueError("tenant must be a canonical UUID")
        if not (isinstance(audience, str) and audience.startswith("api://")
                and str(UUID(audience[6:])) == audience[6:]):
            raise ValueError("audience must be api://<application id>")
        if set(role_oids) - set(ALL_ROLES):
            raise ValueError("unknown role in role_oids")
        self.tenant, self.audience = tenant, audience
        self.issuer = f"https://login.microsoftonline.com/{tenant}/v2.0"
        self.jwks_url = f"https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys"
        self.role_oids = {r: frozenset(str(UUID(o)) for o in oids) for r, oids in role_oids.items()}
        self.owner_oids = frozenset(str(UUID(o)) for o in owner_oids)
        self.studio_client_id = str(UUID(studio_client_id))

    @classmethod
    def from_env(cls):
        return cls(tenant=os.environ["LEDGER_TENANT_ID"], audience=os.environ["LEDGER_AUDIENCE"],
                   role_oids=json.loads(os.environ["LEDGER_ROLE_OIDS"]),
                   owner_oids=json.loads(os.environ["LEDGER_OWNER_OIDS"]),
                   studio_client_id=os.environ["LEDGER_STUDIO_CLIENT_ID"])


# ----------------------------------------------------------------------------- tokens
def _decode(token, cfg, jwks_client):
    if not isinstance(token, str) or not 1 <= len(token) <= MAX_TOKEN:
        raise IdentityError("token")
    try:
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise jwt.InvalidTokenError("header")
        key = jwks_client.get_signing_key_from_jwt(token).key
        claims = jwt.decode(token, key, algorithms=["RS256"], issuer=cfg.issuer, audience=cfg.audience,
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
    if not isinstance(roles, list) or len(roles) != 1 or roles[0] not in ALL_ROLES:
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


S, I, B, L, D = str, int, bool, list, dict
# name -> (roles, owner, required args, optional args, needs execution id)
COMMANDS = {
    # API (owner commands need the Admin token and confirm hash)
    "stop": ((ROLE_API,), False, {}, {}, False),
    "pause_admission": ((ROLE_API,), False, {}, {}, False),
    "cancel": ((ROLE_API,), False, {"approval_id": S}, {}, False),
    "resume": ((ROLE_API,), True, {}, {}, False),
    "record_cutover": ((ROLE_API,), True,
                       {"legacy_exposure_nano": I, "inventory_digest": S, "inventory_complete": B}, {}, False),
    "quiet_period_start": ((ROLE_API,), True, {}, {}, False),
    "resolve_bill_anomaly": ((ROLE_API,), True, {"row_key": S, "amount_nano": I}, {}, False),
    "resolve_conflict": ((ROLE_API,), True, {"item_key": S}, {}, False),
    "approve": ((ROLE_API,), True, {"approval_id": S, "lane": S, "project": S, "cutoff": S, "shots": L},
                {"fresh_render": L}, False),
    "reconcile_job": ((ROLE_API,), True, {"approval_id": S, "amounts": D}, {}, False),
    # dispatch (lane workers)
    "acquire_lane_lock": (DISPATCH_ROLES, False, {"lane": S}, {}, False),
    "release_lane": (DISPATCH_ROLES, False, {"lane": S}, {}, True),
    "create_intent": (DISPATCH_ROLES, False, {"item_key": S}, {}, True),
    "mark_sending": (DISPATCH_ROLES, False, {"attempt_key": S, "command_id": S, "payload_b64": S}, {}, True),
    "abandon_attempt": (DISPATCH_ROLES, False, {"attempt_key": S}, {}, True),
    "burn_authorization": (DISPATCH_ROLES, False, {"attempt_key": S}, {}, True),
    "record_send_result": (DISPATCH_ROLES, False, {"attempt_key": S, "request_id": S}, {}, True),
    "record_unknown": (DISPATCH_ROLES, False, {"attempt_key": S}, {}, True),
    "abort_stale_unsent": (DISPATCH_ROLES, False, {"attempt_key": S}, {}, True),
    # settlement
    "expire_sending": ((ROLE_SETTLE,), False, {"attempt_key": S}, {}, False),
    "release_credited_holds": ((ROLE_SETTLE,), False, {"request_id": S}, {}, False),
    "pending_release_work": ((ROLE_SETTLE,), False, {}, {}, False),
    "sweep": ((ROLE_SETTLE,), False, {"item_key": S}, {}, False),
    # collector
    "collector_start": ((ROLE_COLLECT,), False, {}, {}, False),
    "publish_evidence": ((ROLE_COLLECT,), False, {"epoch": I, "rows": L}, {}, False),
}


def _args(name, body):
    roles, owner, required, optional, needs_exec = COMMANDS[name]
    if not isinstance(body, dict):
        raise BadRequest("body must be an object")
    allowed = set(required) | set(optional) | ({"execution_id"} if needs_exec else set())
    if set(body) - allowed or set(required) - set(body):
        raise BadRequest("arguments")
    for k, t in {**required, **optional}.items():
        if k in body and type(body[k]) is not t:
            raise BadRequest("arguments")
    if needs_exec and not (isinstance(body.get("execution_id"), str) and 1 <= len(body["execution_id"]) <= 64):
        raise BadRequest("execution_id")
    out = {k: v for k, v in body.items() if k != "execution_id"}
    if name == "mark_sending":
        out["payload"] = _b64(out.pop("payload_b64"))
    return out, body.get("execution_id")


# ----------------------------------------------------------------------------- app
def create_app(ledger: Ledger, cfg: WriterConfig, jwks_client):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def reply(status, body):
        return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})

    async def body_json(request):
        raw = await request.body()
        if len(raw) > MAX_BODY:
            return None, reply(413, {"code": "too_large"})
        try:
            return (json.loads(raw) if raw else {}), None
        except ValueError:
            return None, reply(400, {"code": "bad_json"})

    def bearer(request):
        h = request.headers.get("authorization", "")
        if not h.startswith("Bearer "):
            raise IdentityError("missing")
        return h[7:]

    def guarded(fn):
        try:
            return fn()
        except KeysUnavailable:
            return reply(503, {"code": "identity_unavailable"})
        except IdentityError:
            return reply(401, {"code": "unauthenticated"})
        except PermissionDenied:
            return reply(403, {"code": "forbidden"})
        except BadRequest:
            return reply(400, {"code": "bad_request"})
        except LedgerConflict:
            return reply(409, {"code": "concurrent_update", "retry": True})
        except LedgerRefused as exc:
            return reply(422, {"code": exc.code})
        except LedgerAmbiguous:
            return reply(503, {"code": "outcome_unknown"})

    @app.get("/healthz")
    def healthz():
        return reply(200, {"ok": True})

    @app.post("/v1/commands/{name}")
    async def command(name: str, request: Request):
        if name not in COMMANDS:
            return reply(404, {"code": "unknown_command"})
        body, err = await body_json(request)
        if err is not None:
            return err

        def run():
            roles, owner, *_ = COMMANDS[name]
            caller = app_caller(bearer(request), cfg, jwks_client)
            if caller.role not in roles:
                raise PermissionDenied("role")
            args, execution_id = _args(name, body)
            caller.execution_id = execution_id
            call = getattr(ledger, name)
            if owner:
                token = owner_token(request.headers.get("x-ledger-owner-token"),
                                    request.headers.get("x-ledger-confirm"), cfg, jwks_client)
                result = call(caller, token, **args)
            else:
                result = call(caller, **args)
            return reply(200, {"result": result})
        return guarded(run)

    @app.post("/v1/read/{kind}")
    async def read(kind: str, request: Request):
        body, err = await body_json(request)
        if err is not None:
            return err

        def run():
            caller = app_caller(bearer(request), cfg, jwks_client)
            if kind == "account":
                if caller.role not in (ROLE_API, ROLE_SETTLE):
                    raise PermissionDenied("role")
                return reply(200, {"result": _capacity_view(ledger)})
            if kind not in ("approval", "item", "attempt") or not isinstance(body.get("key"), str):
                raise BadRequest("read")
            row = ledger._get(f"{kind}:{body['key']}" if not body["key"].startswith(kind + ":") else body["key"])
            if row is None:
                raise LedgerRefused("not_found")
            if kind == "attempt" and caller.role in DISPATCH_ROLES and row.get("callerOid") != caller.oid:
                raise PermissionDenied("not your attempt")
            if caller.role == ROLE_COLLECT:
                raise PermissionDenied("role")
            safe = {k: v for k, v in row.items() if k in SAFE_FIELDS[kind]}
            return reply(200, {"result": safe})
        return guarded(run)

    return app


SAFE_FIELDS = {
    "approval": {"RowKey", "lane", "project", "cutoff", "state", "maxChargeNano"},
    "item": {"RowKey", "approval", "lane", "logicalShotId", "shape", "endpoint", "state", "sent",
             "maxChargeNano", "holdNano", "appliedDebitNano", "requests", "conflict", "conflictVersion"},
    "attempt": {"RowKey", "item", "lane", "state", "createdAt", "sendingAt", "requestId", "reason"},
}
