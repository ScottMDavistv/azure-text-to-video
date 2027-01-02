"""Dedicated 4.2.2 worker credential reads. Never import from Studio routes.

Configuration contains names, version IDs and managed identity client IDs only.
This module cannot prove what permissions a Fal key has; those are checked during
provisioning. Azure RBAC is the enforcement boundary between the two identities.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import os
import re
from uuid import UUID

from one_clip_diagnostics import checkpoint, vault_http_status


_RENDER = (
    ("fal-render", "STUDIO_FAL_RENDER_SECRET_VERSION"),
)
_SETTLEMENT = (
    ("fal-billing-read", "STUDIO_FAL_BILLING_SECRET_VERSION"),
    ("fal-requests-read", "STUDIO_FAL_REQUESTS_SECRET_VERSION"),
)
_COLLECTOR = (                  # R184 steps 3i/3i2 (D2, D4): the collector's own identity, read keys only
    ("fal-billing-read", "STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION"),
    ("fal-requests-read", "STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION"),
)
_ADOPTER = (                    # R184 v3 adopter: status/result reads only (models:requests:read)
    ("fal-adopter-read", "STUDIO_FAL_ADOPTER_SECRET_VERSION"),
)
_KEY_ENV = ("FAL_KEY", "FAL_API_KEY", "FAL_BILLING_KEY", "FAL_REQUESTS_KEY")
# R184 P11d (12-22): the pilot team's render key lives in its own secret ("team-fal-render"), because "fal-render" in the
# production vault holds the owner's personal key. The name is a setting; without it the historical "fal-render" is used.
_RENDER_NAME_ENV = "STUDIO_FAL_RENDER_SECRET_NAME"
_READ_SECRET_NAMES = {name for name, _ in _SETTLEMENT + _COLLECTOR + _ADOPTER}
# R184 (12-23): the pilot team's READ keys also get their own secrets ("team-fal-billing-read", "team-fal-requests-read"),
# because "fal-billing-read" / "fal-requests-read" hold the owner's personal keys as older versions. One name setting per
# secret; unset keeps the historical name, so every other workload is unchanged.
_NAME_ENV = {
    "STUDIO_FAL_BILLING_SECRET_VERSION": "STUDIO_FAL_BILLING_SECRET_NAME",
    "STUDIO_FAL_REQUESTS_SECRET_VERSION": "STUDIO_FAL_REQUESTS_SECRET_NAME",
    "STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION": "STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME",
    "STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION": "STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME",
}
_RENDER_DEFAULTS = {name for name, _ in _RENDER}


def _valid_name(name):
    return type(name) is str and re.fullmatch(r"[a-z][a-z0-9-]{0,62}[a-z0-9]", name) is not None and "--" not in name


def _render_secrets(env):
    name = env.get(_RENDER_NAME_ENV)
    if name is None:
        return _RENDER
    configured_reads = {env.get(var) for var in _NAME_ENV.values() if env.get(var) is not None}
    if not _valid_name(name) or name in _READ_SECRET_NAMES or name in configured_reads:
        raise ValueError("Approved render secret name is required")
    return ((name, _RENDER[0][1]),)


def _read_secrets(env, pairs):
    """The lane's read secrets with any name settings applied. Each name must be a valid vault secret name, distinct
    within the lane, and never a render-key secret (the historical one or the configured one)."""
    out = []
    for default, version_var in pairs:
        name = env.get(_NAME_ENV[version_var])
        if name is None:
            name = default
        elif not _valid_name(name):
            raise ValueError("Approved read secret name is required")
        out.append((name, version_var))
    names = [n for n, _ in out]
    render_names = _RENDER_DEFAULTS | ({env[_RENDER_NAME_ENV]} if env.get(_RENDER_NAME_ENV) is not None else set())
    if len(set(names)) != len(names) or set(names) & render_names:
        raise ValueError("Approved read secret name is required")
    return tuple(out)


# 5.5 (R212): the vault's own end date of each version that this process has read. Names and dates, never a value.
ENDS = {}


class VaultCredentialUnavailable(RuntimeError):
    """Fixed, redacted failure. Do not fall back to another credential."""


def _guid(value):
    return type(value) is str and str(UUID(value)) == value and UUID(value).int != 0


def _config(env, lane):
    if any(name in env for name in _KEY_ENV):
        raise ValueError("Pasted credentials are not allowed in this worker")
    name = env.get("STUDIO_FAL_VAULT_NAME", "")
    if (not re.fullmatch(r"[a-z][a-z0-9-]{1,22}[a-z0-9]", name)
            or "--" in name):
        raise ValueError("Approved Azure vault name is required")
    render = env.get("STUDIO_FAL_RENDER_CLIENT_ID")
    settle = env.get("STUDIO_FAL_SETTLEMENT_CLIENT_ID")
    if not _guid(render) or not _guid(settle) or render == settle:
        raise ValueError("Distinct dedicated managed identities are required")
    if lane == "collector":
        collector = env.get("STUDIO_FAL_COLLECTOR_CLIENT_ID")
        if not _guid(collector) or collector in (render, settle):
            raise ValueError("Distinct dedicated managed identities are required")
        client_id, secret_names = collector, _read_secrets(env, _COLLECTOR)
    elif lane == "adopter":
        adopter = env.get("STUDIO_FAL_ADOPTER_CLIENT_ID")
        others = (render, settle, env.get("STUDIO_FAL_COLLECTOR_CLIENT_ID"))
        if not _guid(adopter) or adopter in others:
            raise ValueError("Distinct dedicated managed identities are required")
        client_id, secret_names = adopter, _ADOPTER
    else:
        client_id, secret_names = ((render, _render_secrets(env)) if lane == "render"
                                   else (settle, _read_secrets(env, _SETTLEMENT)))
    if env.get("AZURE_CLIENT_ID") != client_id:
        raise ValueError("This worker must run as its dedicated identity")
    refs = tuple((secret_name, env.get(var, "")) for secret_name, var in secret_names)
    if not all(re.fullmatch(r"[0-9a-f]{32}", version) for _, version in refs):
        raise ValueError("Exact secret versions are required")
    return f"https://{name}.vault.azure.net", client_id, refs


@contextmanager
def _managed_client(url, client_id):
    # Imported only when the dedicated worker fetches a secret. No CLI, interactive
    # credential, DefaultAzureCredential chain or environment-key fallback.
    from azure.identity import ManagedIdentityCredential
    from azure.keyvault.secrets import SecretClient

    with ManagedIdentityCredential(client_id=client_id, retry_total=0,
                                   connection_timeout=5, read_timeout=5) as credential:
        with SecretClient(vault_url=url, credential=credential,
                          verify_challenge_resource=True, retry_total=0,
                          permit_redirects=False, logging_enable=False,
                          connection_timeout=5, read_timeout=5) as client:
            yield client


def _read_checked(lane, env, client_factory, clock, before_io=None):
    from azure.core.exceptions import HttpResponseError

    checkpoint('vault_config')
    url, client_id, refs = _config(env, lane)
    keys = []
    expirations = []
    checkpoint('vault_connect')
    with client_factory(url, client_id) as client:
        for name, version in refs:
            if before_io is not None:
                before_io()                    # R184 step 3i3: the caller's deadline, before each read
            checkpoint('vault_read')
            try:
                secret = client.get_secret(name, version, logging_enable=False)
            except HttpResponseError as exc:
                vault_http_status(exc.status_code)
                raise
            checkpoint('vault_version')
            props = secret.properties
            expires, starts = props.expires_on, props.not_before
            now = clock()
            if (secret.id != f"{url}/secrets/{name}/{version}"
                    or props.enabled is not True
                    or not isinstance(expires, datetime) or expires.utcoffset() is None
                    or expires <= now
                    or (starts is not None and (not isinstance(starts, datetime)
                                                or starts.utcoffset() is None or starts > now))):
                raise ValueError("Secret is not the pinned active version")
            checkpoint('vault_key_format')
            value = secret.value
            if (type(value) is not str or not 1 <= len(value) <= 512
                    or re.fullmatch(r"[!-9;-~]+:[!-9;-~]+", value) is None):
                raise ValueError("Invalid Fal credential format")
            keys.append(value)
            expirations.append(expires.astimezone(timezone.utc))
            ENDS[(name, version)] = expirations[-1].isoformat()
        checkpoint('vault_cleanup')
    if len({key.partition(":")[0] for key in keys}) != len(keys):
        raise ValueError("Settlement credentials must have different key IDs")
    return tuple(keys), min(expirations)


def _read(lane, *, env, client_factory, clock, before_io=None):
    try:
        return _read_checked(lane, os.environ if env is None else env, client_factory, clock, before_io)
    except Exception:
        # Raise outside the handler so raw provider/SDK exceptions aren't retained
        # as exception context. Do not return partial settlement credentials.
        pass
    raise VaultCredentialUnavailable("Worker credential unavailable")


def _utc_now():
    return datetime.now(timezone.utc)


def read_render_key(*, env=None, client_factory=_managed_client, clock=_utc_now):
    return _read("render", env=env, client_factory=client_factory, clock=clock)[0][0]


def read_settlement_keys(*, env=None, client_factory=_managed_client, clock=_utc_now):
    """Return (billing, requests), with neither value returned if either fails."""
    return _read("settlement", env=env, client_factory=client_factory, clock=clock)[0]


def read_collector_keys(*, env=None, client_factory=_managed_client, clock=_utc_now, before_io=None):
    """R184 steps 3i/3i2 (D2, D4): (billing-read, requests-read), pinned versions, the collector's
    own identity; neither is returned if either fails."""
    return _read("collector", env=env, client_factory=client_factory, clock=clock, before_io=before_io)[0]


def credential_expiration(role, *, env=None, client_factory=_managed_client, clock=_utc_now):
    """Dedicated worker probe; return only the earliest expiry, never a key."""
    if role not in ("render", "settlement"):
        raise VaultCredentialUnavailable("Worker credential unavailable")
    return _read(role, env=env, client_factory=client_factory, clock=clock)[1]


def read_adopter_key(*, env=None, client_factory=_managed_client, clock=_utc_now):
    """R184 v3: the adopter's own read-only key (models:requests:read), pinned version, own identity."""
    return _read("adopter", env=env, client_factory=client_factory, clock=clock)[0][0]
