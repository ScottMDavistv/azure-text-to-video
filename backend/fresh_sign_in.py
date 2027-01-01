"""R208 (used by R259 too): is this access token from a sign-in the owner has just made, with a second factor?

The time a token was ISSUED (``iat``) proves nothing: Studio can get a new token from Microsoft at any moment without
a question to anybody. Three facts are needed, all from the signed token and all decided by the server:

- ``auth_time``: when the person last signed in. At most MAX_AGE old, and, where the server keeps a record of when it
  opened this one action (``started_at``, never from the browser), after that.
- ``amr`` contains ``mfa``: Microsoft says a second factor was used.
- ``sign_in_id``: a digest of the account and the time of the sign-in. The caller saves it create-only together with
  the action, so that one sign-in allows one action, however many tokens are made from it.

Both claims are optional in Microsoft's v2 tokens: the app registration of the API that receives the token must ask for
them. A missing, odd or unreadable claim always refuses; nothing falls back to ``iat``. Whether our tenant reports them,
and whether Microsoft really asks for the second factor again, is not provable offline: claude/v5.5-R208-live-proof.md.

No switch is read here: nothing in 5.4.4 calls this module. The parts that use it have their own switches.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import hmac
from uuid import UUID

import jwt

MAX_AGE = timedelta(minutes=5)          # from the sign-in to the server's check
START_LIFETIME = timedelta(minutes=10)  # from opening the action to the server's check
CLOCK_SKEW = timedelta(seconds=5)       # between Microsoft's clock and ours; auth_time has whole seconds
SECOND_FACTOR = "mfa"
STUDIO_CLIENT = "6d5e9e96-8be6-445c-9176-3b67d020612c"  # Studio's public client ID, as the gateway pins it


class NotFresh(PermissionError):
    """The sign-in does not allow this action. ``code`` is fixed text without any content of the token."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class FreshSignIn:
    object_id: str
    signed_in_at: datetime
    sign_in_id: str


def _id(value):
    try:
        return value if type(value) is str and str(UUID(value)) == value and UUID(value).int else None
    except ValueError:
        return None


def _aware(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise TypeError("a time with its zone is required")
    return value.astimezone(timezone.utc)


def check_fresh_sign_in(claims, *, owner_object_id, started_at, now=None):
    """``claims`` must come from a token whose signature, issuer, audience and client were already verified.
    ``started_at`` is when the SERVER opened this action; None, always written out, means that it keeps no such record
    and only the age counts. Returns a FreshSignIn or raises NotFresh."""
    now = _aware(now or datetime.now(timezone.utc))
    started_at = None if started_at is None else _aware(started_at)
    if not isinstance(claims, dict):
        raise NotFresh("sign_in_unreadable")
    oid, tid = _id(claims.get("oid")), _id(claims.get("tid"))
    if oid is None or tid is None or _id(owner_object_id) is None or not hmac.compare_digest(oid, owner_object_id):
        raise NotFresh("sign_in_wrong_account")
    if started_at is not None and not started_at - CLOCK_SKEW <= now <= started_at + START_LIFETIME:
        raise NotFresh("sign_in_start_expired")
    raw = claims.get("auth_time")
    if raw is None:
        raise NotFresh("sign_in_time_missing")
    if type(raw) is not int or not 0 < raw < 2 ** 33:
        raise NotFresh("sign_in_time_unreadable")
    signed_in = datetime.fromtimestamp(raw, timezone.utc)
    if signed_in > now + CLOCK_SKEW:
        raise NotFresh("sign_in_time_unreadable")
    if started_at is not None and signed_in < started_at.replace(microsecond=0) - CLOCK_SKEW:
        raise NotFresh("sign_in_not_new")
    if now - signed_in > MAX_AGE:
        raise NotFresh("sign_in_too_old")
    amr = claims.get("amr")
    if amr is None:
        raise NotFresh("second_factor_not_reported")
    if type(amr) is not list or not all(type(m) is str for m in amr):
        raise NotFresh("second_factor_unreadable")
    if SECOND_FACTOR not in amr:
        raise NotFresh("second_factor_missing")
    return FreshSignIn(oid, signed_in, sha256(f"fresh-sign-in|{tid}|{oid}|{raw}".encode()).hexdigest())


def verify_fresh_sign_in(token, *, owner_object_id, started_at, client_id=STUDIO_CLIENT, now=None,
                         jwks_client_factory=None):
    """For the API's own audience: the whole check of a project token first (signature, issuer, tenant, audience, scope,
    Studio as the client), then the sign-in itself. Raises the errors of project_oidc, or NotFresh."""
    from project_oidc import verify_entra_access_claims
    if _id(client_id) is None:
        raise NotFresh("sign_in_not_configured")
    verify_entra_access_claims(token, jwks_client_factory=jwks_client_factory, expected_client_id=client_id)
    # The same string was verified in the line above; this only reads the claims that function does not return.
    claims = jwt.decode(token, options={"verify_signature": False})
    return check_fresh_sign_in(claims, owner_object_id=owner_object_id, started_at=started_at, now=now)


def proven_sign_in(project_id, headers, *, started_at=None, now=None, jwks_client_factory=None):
    """(the project owner's user ID in the API, the FreshSignIn) for the request's own bearer token, or NotFresh.
    Studio sends the token of the new sign-in as the ordinary ``Authorization`` header, so the gateway needs no new
    header. To allow one action for one sign-in, save ``sign_in_id`` create-only with the action."""
    from fastapi import HTTPException
    import long_video_routes as lv
    values = headers.getlist("authorization") if hasattr(headers, "getlist") else [headers.get("authorization")]
    if len(values) != 1 or type(values[0]) is not str or not values[0].startswith("Bearer "):
        raise NotFresh("sign_in_unreadable")
    seen = []
    try:
        with lv._ledger_tables() as (owners, _):
            user = lv._owner(str(project_id), values[0], table=owners, seen=seen)
        fresh = verify_fresh_sign_in(values[0][7:].strip(), owner_object_id=seen[0].entra_object_id, started_at=started_at,
                                     now=now, jwks_client_factory=jwks_client_factory)
    except NotFresh:
        raise
    except HTTPException as refused:
        code = {401: "sign_in_unreadable", 403: "sign_in_wrong_account"}.get(refused.status_code, "sign_in_unclear")
        raise NotFresh(code) from None
    except Exception:                       # keys away, storage away, a token that changed its mind: never a yes
        raise NotFresh("sign_in_unclear") from None
    return user, fresh


def proven(project_id, headers):
    """The shape agreed with the 5.5 working chat (R259): the owner's user ID, or NotFresh."""
    return proven_sign_in(project_id, headers)[0]
