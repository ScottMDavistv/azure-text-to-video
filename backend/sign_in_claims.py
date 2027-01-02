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

MAX_AGE = timedelta(minutes=5)          # from the sign-in to the server's check
START_LIFETIME = timedelta(minutes=10)  # from opening the action to the server's check
CLOCK_SKEW = timedelta(seconds=5)       # between Microsoft's clock and ours; auth_time has whole seconds
SECOND_FACTOR = "mfa"
PASSKEY = "fido"                        # a passkey or a security key: Microsoft asks for it anew at every sign-in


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


def check_fresh_sign_in(claims, *, owner_object_id, started_at, now=None, passkey=False):
    """``claims`` must come from a token whose signature, issuer, audience and client were already verified.
    ``started_at`` is when the SERVER opened this action; None, always written out, means that it keeps no such record
    and only the age counts. ``passkey``: only a sign-in with a passkey or a security key counts, and it must be reported
    beside the second factor. After a password, ``mfa`` can stand there from an earlier sign-in (live test of R208, Jan 1, 2027;
    WorkSpace: required for every change of a Fal key). Returns a FreshSignIn or raises NotFresh."""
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
    if passkey and PASSKEY not in amr:
        raise NotFresh("passkey_missing")
    return FreshSignIn(oid, signed_in, sha256(f"fresh-sign-in|{tid}|{oid}|{raw}".encode()).hexdigest())
