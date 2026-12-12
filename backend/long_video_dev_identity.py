"""Operator-local, in-process delegated sign-in for isolated Dev acceptance.

Never use a cached CLI or 4.6 Studio session, broker or external bearer.
Use a separately approved native Entra client and a clean browser session.
"""
import argparse
import json
from hashlib import sha256
from ipaddress import ip_address, ip_network
import os
import re
import socket
from uuid import UUID

from project_oidc import REQUIRED_SCOPE, oidc_config, verify_entra_access_claims

_DIGEST = re.compile(r"[0-9a-f]{64}")
_NETWORKS = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


class LocalIdentityRefused(RuntimeError):
    """Fixed reason only; do not retain raw credential errors."""


def operator_process(env):
    if (env.get("LV_OPERATOR_DEV_ONLY") != "true"
            or any(k.startswith("CONTAINER_APP_") for k in env)):
        raise LocalIdentityRefused("dev_operator_required")
    if any(k in env for k in ("LV_OWNER_TOKEN", "LV_ADMIN_TOKEN", "AZURE_ACCESS_TOKEN", "AZURE_REFRESH_TOKEN")):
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


_ROLES = ("OWNER", "ADMIN", "NONOWNER")


def _canonical_id(value):
    try:
        parsed = UUID(value)
        return bool(parsed.int) and str(parsed) == value
    except (AttributeError, ValueError, TypeError):
        return False


def _acquire(env, role, *, require_subject):
    operator_process(env)
    role = role.upper()
    if role not in _ROLES:
        raise LocalIdentityRefused("dev_role_required")
    expected = env.get(f"LV_{role}_SUBJECT_DIGEST", "")
    if (require_subject or expected) and not _DIGEST.fullmatch(expected):
        raise LocalIdentityRefused("dev_subject_required")
    oid = env.get(f"LV_{role}_ENTRA_OBJECT_ID", "")
    client = env.get("LV_APPROVED_NATIVE_CLIENT_ID", "")
    approved_tenant = env.get("LV_APPROVED_DEV_TENANT", "")
    if not all(map(_canonical_id, (oid, client, approved_tenant))):
        raise LocalIdentityRefused("approved_dev_identity_required")
    try:
        from msal import PublicClientApplication, TokenCache

        issuer, audience, _ = oidc_config()
        tenant = issuer.split("/")[3]
        if tenant != approved_tenant:
            raise LocalIdentityRefused("wrong_dev_tenant")
        # No profile, persisted cache, broker, CLI subprocess, or refresh-token
        # request. Explicit interactive auth avoids silent reuse of Studio sign-in.
        native = PublicClientApplication(
            client, authority=f"https://login.microsoftonline.com/{tenant}",
            token_cache=TokenCache(), http_cache={}, enable_broker_on_windows=False,
            enable_broker_on_mac=False, enable_broker_on_linux=False, enable_broker_on_wsl=False,
            enable_pii_log=False, exclude_scopes=["offline_access"],
        )
        scope = f"api://{audience.removeprefix('api://')}/{REQUIRED_SCOPE}"
        # For local auth MSAL opens the authorization-code / PKCE loopback flow.
        result = native.acquire_token_interactive(scopes=[scope], prompt="login")
        if not isinstance(result, dict) or "error" in result or "refresh_token" in result:
            raise LocalIdentityRefused("dev_delegated_identity_unavailable")
        token = result.get("access_token")
        signed = verify_entra_access_claims(token, expected_client_id=client)
        if signed["object_id"] != oid:
            raise LocalIdentityRefused("wrong_dev_object")
        actual = sha256((signed["issuer"] + "|" + signed["subject"]).encode()).hexdigest()
        if expected and actual != expected:
            raise LocalIdentityRefused("wrong_dev_subject")
        return token, actual
    except LocalIdentityRefused:
        raise
    except Exception:
        raise LocalIdentityRefused("dev_delegated_identity_unavailable") from None


def delegated_token(env, role):
    """One verified delegated bearer, only for the exact approved test user."""
    return _acquire(env, role, require_subject=True)[0]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Verify an approved Dev identity and print only its subject digest.")
    parser.add_argument("role", choices=[role.lower() for role in _ROLES])
    args = parser.parse_args(argv)
    try:
        digest = _acquire(os.environ, args.role, require_subject=False)[1]
        print(json.dumps({"role": args.role, "subject_digest": digest}, sort_keys=True))
        return 0
    except LocalIdentityRefused as error:
        print(json.dumps({"state": "held", "reason": str(error)}, sort_keys=True))
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
