"""Entra access-token checks for the owner gateway.

The gateway validates the existing Studio API bearer token itself (signature,
tenant, issuer, audience, time, delegated scope, client and owner) before it
forwards anything. It never mints, stores, refreshes or logs a token.
"""

import http.client
import json
import ssl
import threading
import time

import jwt
from jwt import PyJWK

from . import pins
from .config import canonical_uuid


class TokenInvalid(Exception):
    """Missing, malformed, unverifiable or expired token: HTTP 401."""


class TokenForbidden(Exception):
    """Authentic token that is not allowed here: HTTP 403."""


class KeysUnavailable(Exception):
    """Signing keys could not be obtained: HTTP 503 (held)."""


def fetch_entra_jwks():
    """GET the pinned tenant's signing keys. No redirects, no proxy, bounded."""
    context = ssl.create_default_context()
    conn = http.client.HTTPSConnection(pins.JWKS_HOST, 443, timeout=10, context=context)
    try:
        conn.request("GET", pins.JWKS_PATH, headers={"Accept": "application/json",
                                                     "User-Agent": "vr43-owner-gateway"})
        response = conn.getresponse()
        if response.status != 200:
            raise KeysUnavailable("unexpected signing-key response")
        body = response.read(pins.MAX_JWKS_BYTES + 1)
        if len(body) > pins.MAX_JWKS_BYTES:
            raise KeysUnavailable("signing-key response too large")
        return json.loads(body)
    except KeysUnavailable:
        raise
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise KeysUnavailable("signing keys unavailable") from exc
    finally:
        conn.close()


class SigningKeys:
    """RS256 key cache keyed by kid, refreshed at most every few minutes."""

    def __init__(self, fetcher=fetch_entra_jwks, clock=time.monotonic):
        self._fetch = fetcher
        self._clock = clock
        self._keys = {}
        self._loaded_at = None
        self._attempted_at = None
        self._lock = threading.Lock()

    def _load(self):
        document = self._fetch()
        keys = document.get("keys") if isinstance(document, dict) else None
        if not isinstance(keys, list) or not 1 <= len(keys) <= 64:
            raise KeysUnavailable("malformed signing-key set")
        loaded = {}
        for entry in keys:
            if not isinstance(entry, dict) or entry.get("kty") != "RSA":
                continue
            if entry.get("use") not in (None, "sig"):
                continue
            kid = entry.get("kid")
            if type(kid) is not str or not 1 <= len(kid) <= 128:
                continue
            try:
                loaded[kid] = PyJWK(entry, algorithm="RS256").key
            except (jwt.PyJWTError, ValueError, TypeError, KeyError):
                continue
        if not loaded:
            raise KeysUnavailable("no usable signing keys")
        self._keys = loaded
        self._loaded_at = self._clock()

    def get(self, kid):
        with self._lock:
            now = self._clock()
            stale = self._loaded_at is None or now - self._loaded_at > pins.JWKS_TTL_SECONDS
            unknown = kid not in self._keys
            may_retry = self._attempted_at is None or now - self._attempted_at >= pins.JWKS_MIN_REFRESH_SECONDS
            if (stale or unknown) and may_retry:
                self._attempted_at = now
                try:
                    self._load()
                except KeysUnavailable:
                    if not self._keys or stale:
                        raise
            elif stale:
                # Never serve keys past their lifetime, and never refetch on every request.
                raise KeysUnavailable("signing keys stale; refresh rate-limited")
            key = self._keys.get(kid)
            if key is None:
                raise TokenInvalid("unknown signing key")
            return key


def bearer_from_header(value):
    """Extract a bearer token from a raw Authorization header value."""
    if not isinstance(value, str):
        raise TokenInvalid("bearer token required")
    scheme, sep, token = value.partition(" ")
    token = token.strip()
    if not sep or scheme.lower() != "bearer" or not token or " " in token:
        raise TokenInvalid("bearer token required")
    if len(token.encode()) > pins.MAX_TOKEN_BYTES:
        raise TokenInvalid("bearer token too large")
    return token


def verify_access_token(token, keys):
    """Return verified claims for a Studio-issued delegated API token.

    Raises TokenInvalid (401), TokenForbidden (403) or KeysUnavailable (503).
    """
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise TokenInvalid("malformed token") from exc
    kid = header.get("kid")
    if header.get("alg") != "RS256" or type(kid) is not str or not 1 <= len(kid) <= 128:
        raise TokenInvalid("unsupported signing header")
    key = keys.get(kid)
    try:
        claims = jwt.decode(
            token, key, algorithms=["RS256"], audience=pins.API_AUDIENCE,
            issuer=pins.ISSUER, leeway=pins.TOKEN_LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "nbf", "iss", "aud", "tid", "oid", "sub"],
                     "verify_signature": True, "verify_exp": True, "verify_nbf": True,
                     "verify_iat": True, "verify_aud": True, "verify_iss": True},
        )
    except jwt.PyJWTError as exc:
        raise TokenInvalid("invalid or expired token") from exc

    if claims.get("tid") != pins.TENANT_ID:
        raise TokenInvalid("wrong tenant")
    if claims.get("ver") != "2.0":
        raise TokenInvalid("v2 access token required")
    scopes = claims.get("scp")
    if not isinstance(scopes, str) or pins.REQUIRED_SCOPE not in scopes.split():
        raise TokenForbidden("delegated scope missing")
    if claims.get("azp") != pins.STUDIO_SPA_CLIENT_ID:
        raise TokenForbidden("token not issued to Studio")
    if canonical_uuid(claims.get("oid")) is None:
        raise TokenForbidden("object ID missing")
    return claims
