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
- ``connect`` refuses to return a client unless /healthz reports protocol 1 and the exact inventory
  digest; a program then does no ledger work at all.
"""
import os
import re
import threading
import time
from urllib.parse import urlparse
from uuid import UUID

from ledger_client import LedgerClient

PASTED_KEY_ENV = ("FAL_KEY", "FAL_API_KEY", "FAL_BILLING_KEY", "FAL_REQUESTS_KEY")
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
    __slots__ = ("writer_url", "audience", "account", "environment", "inventory_digest", "client_id")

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
        self.writer_url, self.audience, self.account = url.rstrip("/"), audience, account
        self.environment, self.inventory_digest, self.client_id = environment, digest, client_id


def managed_identity_credential(client_id):
    """The production credential: this program's own managed identity, nothing else."""
    from azure.identity import ManagedIdentityCredential
    return ManagedIdentityCredential(client_id=client_id, retry_total=0,
                                     connection_timeout=TOKEN_TIMEOUT_SECONDS,
                                     read_timeout=TOKEN_TIMEOUT_SECONDS)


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


def connect(env=None, *, credential=None, transport=None):
    """A ready LedgerClient for this program, or LedgerConfigError. Never returns a client whose
    writer did not report protocol 1 and the expected inventory digest."""
    settings = LedgerSettings(env)
    tokens = TokenSource(credential or managed_identity_credential(settings.client_id), settings.audience)
    client = LedgerClient(settings.writer_url, account=settings.account, environment=settings.environment,
                          token=tokens, transport=transport, inventory_digest=settings.inventory_digest)
    if not client.check_health():
        raise LedgerConfigError("the ledger writer is not the expected protocol and inventory")
    return client
