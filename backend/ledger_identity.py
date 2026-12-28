"""R184 step 3h: how a deployed program reaches its ledger writer.

One program = one writer = one managed identity. This module turns the program's environment into
a ready, health-checked LedgerClient and nothing else:

- The writer is named by its origin (LEDGER_WRITER_URL, https, no path), its account and
  environment (LEDGER_ACCOUNT_FP, LEDGER_ENVIRONMENT), its token resource (LEDGER_WRITER_AUDIENCE,
  api://<app id>) and the deployment inventory digest it must report (LEDGER_INVENTORY_DIGEST).
- Tokens come ONLY from ManagedIdentityCredential(client_id=AZURE_CLIENT_ID) for
  "<audience>/.default": no DefaultAzureCredential chain, no CLI, no environment secrets, no
  retries, bounded timeouts. A token is reused until 5 minutes before it expires.
- Any pasted provider key in the environment refuses startup (keys live in Key Vault).
- A token failure is the client's preflight outcome (unavailable / token_unavailable): nothing is
  sent to the writer.
- ``connect`` refuses to return a client unless /healthz is strict JSON (no duplicate keys, exactly
  ok/protocol/inventory) with ``ok`` true, ``protocol`` the integer PROTOCOL_VERSION (3) and the exact inventory
  digest; a program then does no ledger work at all.

Step 3h2 (review Medium):
- The deployment inventory itself (LEDGER_INVENTORY_JSON; not a secret) must hash to
  LEDGER_INVENTORY_DIGEST and hold exactly one entry for this account and environment whose
  audience is LEDGER_WRITER_AUDIENCE; the program's own identity must not be the writer's.
  The writer's origin and this caller's client ID are not in the inventory: the step-4 deployment
  gate binds them (protocol section 6).
- The managed-identity backend is enforced: the Container Apps endpoint (IDENTITY_ENDPOINT and
  IDENTITY_HEADER on loopback, no Service Fabric thumbprint) and never workload identity; the SDK's
  chosen backend is checked after construction.
"""
import json
import os
import re
import threading
import time
from urllib.parse import urlparse
from uuid import UUID

from ledger_client import LedgerClient, _strict_loads
from ledger_inventory import entry_for, validate_inventory

PASTED_KEY_ENV = ("FAL_KEY", "FAL_API_KEY", "FAL_BILLING_KEY", "FAL_REQUESTS_KEY")
WORKLOAD_IDENTITY_ENV = ("AZURE_FEDERATED_TOKEN_FILE", "AZURE_CLIENT_SECRET", "AZURE_CLIENT_CERTIFICATE_PATH",
                         "AZURE_USERNAME", "AZURE_PASSWORD", "IDENTITY_SERVER_THUMBPRINT", "IMDS_ENDPOINT")
# 12-19 P7 finding: Azure Container Apps itself also sets the legacy alias MSI_ENDPOINT (+ MSI_SECRET),
# pointing at the SAME loopback endpoint as IDENTITY_ENDPOINT. Accepted only in exactly that form.
LEGACY_MSI_ENV = ("MSI_ENDPOINT", "MSI_SECRET")
LOOPBACK_HOSTS = ("localhost", "127.0.0.1")
MAX_INVENTORY_BYTES = 64 * 1024
TOKEN_REFRESH_MARGIN_SECONDS = 300
TOKEN_TIMEOUT_SECONDS = 5


class LedgerConfigError(ValueError):
    """The program's ledger settings are missing or inconsistent; it must not start."""


def _guid(value):
    try:
        return type(value) is str and str(UUID(value)) == value and UUID(value).int != 0
    except ValueError:
        return False


class LedgerSettings:
    __slots__ = ("writer_url", "audience", "account", "environment", "inventory_digest", "client_id", "entry")

    def __init__(self, env=None):
        env = os.environ if env is None else env
        if any(name in env for name in PASTED_KEY_ENV):
            raise LedgerConfigError("pasted provider credentials are not allowed")
        url = env.get("LEDGER_WRITER_URL", "")
        u = urlparse(url)
        if u.scheme != "https" or not u.hostname or u.path not in ("", "/") or u.query or u.fragment \
                or u.username or u.password:
            raise LedgerConfigError("LEDGER_WRITER_URL must be the writer's https origin")
        audience = env.get("LEDGER_WRITER_AUDIENCE", "")
        if not (audience.startswith("api://") and _guid(audience[6:])):
            raise LedgerConfigError("LEDGER_WRITER_AUDIENCE must be api://<application id>")
        account, environment = env.get("LEDGER_ACCOUNT_FP", ""), env.get("LEDGER_ENVIRONMENT", "")
        if not (account and environment and len(account) <= 200 and len(environment) <= 200):
            raise LedgerConfigError("LEDGER_ACCOUNT_FP and LEDGER_ENVIRONMENT are required")
        digest = env.get("LEDGER_INVENTORY_DIGEST", "")
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise LedgerConfigError("LEDGER_INVENTORY_DIGEST must be the 64-hex inventory digest")
        client_id = env.get("AZURE_CLIENT_ID", "")
        if not _guid(client_id):
            raise LedgerConfigError("AZURE_CLIENT_ID must be this program's managed identity")
        raw = env.get("LEDGER_INVENTORY_JSON", "")
        inventory = _strict_loads(raw) if 0 < len(raw) <= MAX_INVENTORY_BYTES else None
        try:
            computed = validate_inventory(inventory)
        except (ValueError, TypeError, KeyError, AttributeError):
            raise LedgerConfigError("LEDGER_INVENTORY_JSON must be the deployment inventory") from None
        if computed != digest:
            raise LedgerConfigError("LEDGER_INVENTORY_JSON does not hash to LEDGER_INVENTORY_DIGEST")
        entry = entry_for(inventory, account, environment)
        if entry is None or entry["audience"] != audience:
            raise LedgerConfigError("the inventory entry for this account and environment is not this writer's audience")
        if entry["identity"] == client_id:
            raise LedgerConfigError("a caller must not use the writer's own identity")
        self.entry = entry
        self.writer_url, self.audience, self.account = url.rstrip("/"), audience, account
        self.environment, self.inventory_digest, self.client_id = environment, digest, client_id


def require_managed_identity_backend(env=None):
    """Step-3h2 Medium: only the hosting platform's managed-identity endpoint, never a workload
    identity, secret, certificate or user credential that an environment variable could select."""
    env = os.environ if env is None else env
    present = [name for name in WORKLOAD_IDENTITY_ENV if env.get(name)]
    if present:
        raise LedgerConfigError("credential settings other than the managed identity are not allowed")
    endpoint = urlparse(env.get("IDENTITY_ENDPOINT", ""))
    if not env.get("IDENTITY_HEADER") or endpoint.scheme != "http" or endpoint.hostname not in LOOPBACK_HOSTS:
        raise LedgerConfigError("the managed identity endpoint is not available")
    # The platform's legacy alias: allowed only as the identical loopback endpoint (never alone,
    # never elsewhere). Anything else is a credential setting other than the managed identity.
    if any(name in env for name in LEGACY_MSI_ENV):
        if env.get("MSI_ENDPOINT") != env["IDENTITY_ENDPOINT"] or not env.get("MSI_SECRET"):
            raise LedgerConfigError("credential settings other than the managed identity are not allowed")


def managed_identity_credential(client_id, env=None):
    """The production credential: this program's own managed identity, nothing else. The SDK
    reads os.environ itself, so the check runs on the process environment as well as ``env``."""
    from azure.identity import ManagedIdentityCredential
    require_managed_identity_backend(env)
    if env is not None:
        require_managed_identity_backend(os.environ)
    cred = ManagedIdentityCredential(client_id=client_id, retry_total=0,
                                     connection_timeout=TOKEN_TIMEOUT_SECONDS,
                                     read_timeout=TOKEN_TIMEOUT_SECONDS,
                                     _exclude_workload_identity_credential=True)
    backend = type(getattr(cred, "_credential", None)).__name__
    if backend != "AppServiceCredential":            # Container Apps: IDENTITY_ENDPOINT + IDENTITY_HEADER
        raise LedgerConfigError("the managed identity backend is not the platform endpoint")
    return cred


class TokenSource:
    """A callable returning a valid access token for the writer, reused until near expiry. Any
    failure raises; LedgerClient turns that into a preflight 'token_unavailable' outcome."""

    def __init__(self, credential, audience, *, clock=time.time):
        self.credential, self.scope, self.clock = credential, audience + "/.default", clock
        self._token, self._expires = None, 0
        self._lock = threading.Lock()

    def __call__(self):
        with self._lock:
            if self._token is None or self.clock() >= self._expires - TOKEN_REFRESH_MARGIN_SECONDS:
                t = self.credential.get_token(self.scope)
                if type(t.token) is not str or not t.token or type(t.expires_on) is not int:
                    raise RuntimeError("token")
                if t.expires_on - TOKEN_REFRESH_MARGIN_SECONDS <= self.clock():
                    raise RuntimeError("token expires too soon")
                self._token, self._expires = t.token, t.expires_on
            return self._token


CONNECT_WAITS_SECONDS = (1, 2, 4, 8, 15, 20)      # 5.3: a writer that is starting up; /healthz only, never a command


def connect(env=None, *, credential=None, transport=None, sleep=None, waits=CONNECT_WAITS_SECONDS):
    """A ready LedgerClient for this program, or LedgerConfigError. Never returns a client whose
    writer did not report the client's PROTOCOL_VERSION and the expected inventory digest."""
    settings = LedgerSettings(env)
    tokens = TokenSource(credential or managed_identity_credential(settings.client_id, env), settings.audience)
    client = LedgerClient(settings.writer_url, account=settings.account, environment=settings.environment,
                          token=tokens, transport=transport, inventory_digest=settings.inventory_digest)
    healthy = client.check_health()
    for wait in waits:
        if healthy or not client.starting:
            break
        (sleep or time.sleep)(wait)
        healthy = client.check_health()
    if not healthy:
        raise LedgerConfigError("the ledger writer is not the expected protocol and inventory")
    return client
