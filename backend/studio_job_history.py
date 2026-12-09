"""Bounded recent-history reads over Azure Tables' RowKey-ordered storage."""

import json
import re
from datetime import datetime, timezone

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

# The SDK's continuation headers may include positions outside the owner's
# jobs. Never return them in cleartext. A scan can be restarted if a different
# replica serves the continuation or this process is replaced.
_SEAL = Fernet(Fernet.generate_key())
_CURSOR_TTL = 15 * 60
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{1,2048}")
RANK_RE = re.compile(r"(?:[0-9]{20}|n)-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
RECENT_WINDOW = 26


def normalise_time(value):
    try:
        if not isinstance(value, str) or len(value) > 40:
            return None
        instant = datetime.fromisoformat(value)
        if instant.utcoffset() is None:
            return None
        return instant.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    except (ValueError, OverflowError):
        return None


def rank(item):
    timestamp = item["created_at"]
    return (timestamp.translate(str.maketrans("", "", "-T:.Z")) if timestamp else "n") + "-" + item["job_id"]


def rank_key(value):
    # Undated legacy rows are last. UUID descending is a stable tie-break.
    return value[0] != "n", value


def valid_native_token(value):
    return (type(value) is dict and set(value) == {"PartitionKey", "RowKey"}
            and any(value.values())
            and all(part is None or (isinstance(part, str) and len(part) <= 512
                                     and part.isascii() and part.isprintable())
                    for part in value.values()))


def decode_cursor(value, scope):
    if value is None:
        return None
    if TOKEN_RE.fullmatch(value):
        try:
            decoded = _SEAL.decrypt(value + "=" * (-len(value) % 4), ttl=_CURSOR_TTL)
            stored_scope, continuation = json.loads(decoded)
            if stored_scope == scope and valid_native_token(continuation):
                return continuation
        except (InvalidToken, ValueError, TypeError):
            pass
    raise HTTPException(400, "Job history scan expired or invalid; refresh jobs")


def encode_cursor(continuation, scope):
    if not valid_native_token(continuation):
        raise HTTPException(503, "Job history continuation unavailable")
    value = _SEAL.encrypt(json.dumps([scope, continuation], separators=(",", ":")).encode()).decode().rstrip("=")
    if not TOKEN_RE.fullmatch(value):
        raise HTTPException(503, "Job history continuation unavailable")
    return value
