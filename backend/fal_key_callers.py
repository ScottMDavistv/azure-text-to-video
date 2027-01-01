"""R206 (5.5-V11 HIGH 5): who may call the key service. Being inside the private network is not enough.

Each caller shows a token of its own managed identity, made for the key service alone: an app registration of its own, so that
this token opens nothing else, and the ledger's tokens open nothing here. The service checks the signature, the tenant, the
audience, the one role and the exact identity for each address. Nothing of a token is logged or returned."""
import json
import re
from uuid import UUID

ROLE = "Keys.Call"
PATHS = ("open", "save", "tidy")
MAX_TOKEN = 8192


class NotACaller(PermissionError):
    """Fixed: nobody learns from it which check failed."""


def _guid(value):
    try:
        return type(value) is str and str(UUID(value)) == value and UUID(value).int != 0
    except ValueError:
        return False


class Callers:
    """Every setting is required; half set means that the service does not start."""

    def __init__(self, *, tenant, audience, allowed, jwks=None):
        if not _guid(tenant) or not audience.startswith("api://") or not _guid(audience[6:]):
            raise RuntimeError("the key service's tenant and audience")
        if type(allowed) is not dict or set(allowed) != set(PATHS) or not all(
                type(v) is list and 1 <= len(v) <= 4 and all(_guid(x) for x in v) for v in allowed.values()):
            raise RuntimeError("the key service's callers")
        self.tenant, self.audience = tenant, audience[6:]
        self.allowed = {"/v1/" + name: frozenset(v) for name, v in allowed.items()}
        self.allowed["/v1/who"] = frozenset().union(*self.allowed.values())          # says only who is known here; does nothing
        if jwks is None:
            import jwt
            jwks = jwt.PyJWKClient(f"https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys", cache_keys=True, timeout=5)
        self.jwks = jwks

    def check(self, path, headers):
        """``headers``: every Authorization header of the request. Returns what this caller may ask for, or raises NotACaller."""
        import jwt
        try:
            if len(headers) != 1 or not re.fullmatch(r"Bearer [A-Za-z0-9_.-]+", headers[0]) or len(headers[0]) > MAX_TOKEN:
                raise ValueError
            token = headers[0][7:]
            if jwt.get_unverified_header(token).get("alg") != "RS256":
                raise ValueError
            claims = jwt.decode(token, self.jwks.get_signing_key_from_jwt(token).key, algorithms=["RS256"], audience=self.audience,
                                issuer=f"https://login.microsoftonline.com/{self.tenant}/v2.0", leeway=30,
                                options={"require": ["exp", "iat", "iss", "aud", "tid", "oid"]})
            if claims["tid"] != self.tenant or "scp" in claims or claims.get("roles") != [ROLE] or claims["oid"] not in self.allowed[path]:
                raise ValueError
            return sorted(n for n in PATHS if claims["oid"] in self.allowed["/v1/" + n])
        except Exception:                                    # its text can hold parts of a token
            raise NotACaller("not a caller") from None


def from_env(env):
    return Callers(tenant=env["FAL_KEY_SERVICE_TENANT"], audience=env["FAL_KEY_SERVICE_AUDIENCE"], allowed=json.loads(env["FAL_KEY_SERVICE_CALLERS"]))


def bearer(env, credential=None):
    """A caller's own header: the API's or the balance reader's managed identity, for the key service and nothing else."""
    audience = env.get("FAL_KEY_SERVICE_AUDIENCE", "")
    if not audience.startswith("api://") or not _guid(audience[6:]):
        raise RuntimeError("the key service's audience")
    if credential is None:
        from ledger_identity import managed_identity_credential
        credential = managed_identity_credential(env["AZURE_CLIENT_ID"], env)
    return "Bearer " + credential.get_token(audience + "/.default").token
