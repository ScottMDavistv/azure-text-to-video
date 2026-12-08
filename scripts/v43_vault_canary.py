"""Read one A18 test secret version with the dedicated probe identity.

Only call this in the approved private probe run. It does not prove the
network path itself; correlate the receipt with the observed private peer.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from uuid import UUID


class VaultCanaryHeld(ValueError):
    pass


def _uuid(value):
    try:
        parsed = UUID(value)
        return parsed.int != 0 and str(parsed) == value
    except (ValueError, TypeError, AttributeError):
        return False


def _read(vault_url, client_id, name, version):
    from azure.identity import ManagedIdentityCredential
    from azure.keyvault.secrets import SecretClient
    with ManagedIdentityCredential(client_id=client_id, retry_total=0) as credential, \
            SecretClient(vault_url=vault_url, credential=credential, retry_total=0, redirect_max=0,
                         logging_enable=False, connection_timeout=5, read_timeout=5) as client:
        value = client.get_secret(name, version=version, logging_enable=False)
        return value.id, value.properties.enabled, value.properties.expires_on


def verify_canary(*, run_id, vault_name, version, expected_client_id, active_client_id,
                  api_client_id, worker_client_id, now, read=_read):
    if (not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{12}", run_id, re.ASCII) or
            not isinstance(vault_name, str) or not re.fullmatch(r"[a-z][a-z0-9-]{1,22}[a-z0-9]", vault_name, re.ASCII) or
            "--" in vault_name or not isinstance(version, str) or not re.fullmatch(r"[0-9a-f]{32}", version, re.ASCII)):
        raise VaultCanaryHeld("test canary name or version is not pinned")
    identities = (expected_client_id, api_client_id, worker_client_id)
    if (not all(_uuid(i) for i in identities) or len(set(identities)) != 3 or
            active_client_id != expected_client_id):
        raise VaultCanaryHeld("dedicated Vault probe identity is not verified")
    if now.utcoffset() != timezone.utc.utcoffset(now):
        raise VaultCanaryHeld("UTC time is required")
    host = f"https://{vault_name}.vault.azure.net"
    name = f"a18-proof-{run_id}"
    expected = f"{host}/secrets/{name}/{version}"
    try:
        identity, enabled, expires = read(host, expected_client_id, name, version)
    except Exception:
        raise VaultCanaryHeld("test canary read did not verify") from None
    if (identity != expected or enabled is not True or not isinstance(expires, datetime) or
            expires.utcoffset() is None or expires <= now):
        raise VaultCanaryHeld("canary read does not match the active unexpired version")
    return {"status": "pinned_canary_read", "version": version, "secretId": expected}
