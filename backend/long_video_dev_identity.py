"""Operator-local identity for the isolated synthetic acceptance client.

Only native, independently signed-in Azure CLI profiles are supported. Never
accept a bearer from arguments, environment variables, files or job secrets.
The native CLI owns its normal sign-in cache; this module never copies it.
"""
from contextlib import contextmanager
from hashlib import sha256
from ipaddress import ip_address, ip_network
import os
from pathlib import Path
import re
import socket

from project_oidc import oidc_config, verify_entra_access_claims

_DIGEST = re.compile(r"[0-9a-f]{64}")
_NETWORKS = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


class LocalIdentityRefused(RuntimeError):
    """Fixed reason only; do not retain raw credential errors."""


def operator_process(env):
    if (env.get("LV_OPERATOR_DEV_ONLY") != "true"
            or any(k.startswith("CONTAINER_APP_") for k in env)):
        raise LocalIdentityRefused("dev_operator_required")
    if any(k in env for k in ("LV_OWNER_TOKEN", "LV_ADMIN_TOKEN", "AZURE_ACCESS_TOKEN")):
        raise LocalIdentityRefused("external_token_input_refused")


def private_destination(host):
    """Refuse public/mixed DNS before acquiring credentials or sending an HTTP call."""
    try:
        addresses = {ip_address(x[4][0]) for x in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
        if addresses and all(any(a in net for net in _NETWORKS) for a in addresses):
            return
    except (OSError, ValueError):
        pass
    raise LocalIdentityRefused("private_destination_unverified")


def profile_path(raw):
    try:
        candidate = Path(raw)
        if candidate.is_absolute():
            path = candidate.resolve(strict=True)
            if path.is_dir() and path != (Path.home() / ".azure").resolve():
                return path
    except (OSError, ValueError):
        pass
    raise LocalIdentityRefused("isolated_cli_profile_required")


@contextmanager
def _use_profile(path):
    previous = os.environ.get("AZURE_CONFIG_DIR")
    os.environ["AZURE_CONFIG_DIR"] = str(path)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("AZURE_CONFIG_DIR", None)
        else:
            os.environ["AZURE_CONFIG_DIR"] = previous


def delegated_token(env, role):
    """Return one verified delegated token in memory, for the exact approved test subject.

    CLI context is scoped synchronously in this single-process operator tool.
    Production identities are not permitted in the isolated CLI profiles.
    """
    operator_process(env)
    role = role.upper()
    if role not in ("OWNER", "ADMIN", "NONOWNER"):
        raise LocalIdentityRefused("dev_role_required")
    expected = env.get(f"LV_{role}_SUBJECT_DIGEST", "")
    if not _DIGEST.fullmatch(expected):
        raise LocalIdentityRefused("dev_subject_required")
    try:
        from azure.identity import AzureCliCredential

        path = profile_path(env.get(f"LV_{role}_CLI_PROFILE", ""))
        issuer, audience, _ = oidc_config()
        tenant = issuer.split("/")[3]
        # AzureCliCredential turns /.default into the CLI resource identifier.
        # An explicit scope suffix here would instead arrive as part of --resource.
        # The verifier below still requires the delegated access_as_user claim.
        scope = f"api://{audience.removeprefix('api://')}/.default"
        with _use_profile(path):
            token = AzureCliCredential(tenant_id=tenant, process_timeout=15).get_token(scope).token
        identity = verify_entra_access_claims(token)
        actual = sha256((identity["issuer"] + "|" + identity["subject"]).encode()).hexdigest()
        if actual != expected:
            raise LocalIdentityRefused("wrong_dev_subject")
        return token
    except LocalIdentityRefused:
        raise
    except Exception:
        raise LocalIdentityRefused("dev_delegated_identity_unavailable") from None
