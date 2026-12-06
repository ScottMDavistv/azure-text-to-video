"""Sanitized readiness receipts. No code in this module opens Key Vault."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
import re

from azure.core import MatchConditions
from azure.core.exceptions import ResourceNotFoundError
from azure.data.tables import UpdateMode

from studio_one_clip import canonical

PARTITION = "studio-vault-readiness"
ROLES = ("render", "settlement")
MAX_AGE = timedelta(minutes=15)
VERSIONS = {
    "render": ("STUDIO_FAL_RENDER_SECRET_VERSION",),
    "settlement": ("STUDIO_FAL_BILLING_SECRET_VERSION", "STUDIO_FAL_REQUESTS_SECRET_VERSION"),
}


def config_hash(env, role):
    vault = env.get("STUDIO_FAL_VAULT_NAME", "")
    refs = [env.get(name, "") for name in VERSIONS[role]]
    if (not re.fullmatch(r"[a-z][a-z0-9-]{1,22}[a-z0-9]", vault) or "--" in vault
            or not all(re.fullmatch(r"[0-9a-f]{32}", v) for v in refs)):
        return None
    return sha256(":".join([vault, role, *refs]).encode("ascii")).hexdigest()


def _date(value):
    if type(value) is not str or not re.fullmatch(r"[0-9:T.+-]{20,35}", value):
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return stamp if stamp.utcoffset() == timedelta(0) and stamp.isoformat() == value else None


def _get(table, key):
    try:
        return table.get_entity(partition_key=PARTITION, row_key=key)
    except ResourceNotFoundError:
        return None


def publish(table, *, project, role, client_id, config, checked, expires):
    """Write metadata only. Reject an older probe rather than overwriting it."""
    if (not canonical(project) or not canonical(client_id) or role not in ROLES
            or type(config) is not str or not re.fullmatch(r"[0-9a-f]{64}", config)
            or checked.utcoffset() != timedelta(0)
            or (expires is not None and (expires.utcoffset() != timedelta(0) or expires <= checked))):
        raise ValueError("Invalid readiness evidence")
    key = f"{project}:{role}"
    row = {"PartitionKey": PARTITION, "RowKey": key, "projectId": project, "role": role,
           "clientId": client_id, "configHash": config, "checkedAt": checked.isoformat(),
           "expiresAt": "" if expires is None else expires.isoformat(),
           "state": "unavailable" if expires is None else "verified"}
    prior = _get(table, key)
    options = {"retry_total": 0, "permit_redirects": False}
    if prior is None:
        table.create_entity(entity=row, **options)
        return
    old = _date(prior.get("checkedAt"))
    etag = getattr(prior, "metadata", {}).get("etag")
    if (prior.get("RowKey") != key or prior.get("projectId") != project or prior.get("role") != role
            or old is None or checked <= old or type(etag) is not str or not etag or etag.strip() in ("", "*")):
        raise ValueError("Readiness evidence is stale or inconsistent")
    table.update_entity(entity=row, mode=UpdateMode.REPLACE, etag=etag,
                        match_condition=MatchConditions.IfNotModified, **options)


def read_public(table, project, *, env=None, now=None):
    env = os.environ if env is None else env
    now = datetime.now(timezone.utc) if now is None else now
    pins = tuple(env.get(f"STUDIO_FAL_{role.upper()}_CLIENT_ID") for role in ROLES)
    valid_pins = all(canonical(pin) for pin in pins) and pins[0] != pins[1]
    result = {}
    for role, pin in zip(ROLES, pins):
        status = {"state": "unverified", "checked_at": None, "expires_at": None}
        key = f"{project}:{role}"
        config = config_hash(env, role)
        prior = _get(table, key) if valid_pins and config else None
        if (prior is not None and prior.get("PartitionKey") == PARTITION and prior.get("RowKey") == key
                and prior.get("projectId") == project and prior.get("role") == role and prior.get("clientId") == pin
                and prior.get("configHash") == config):
            when = _date(prior.get("checkedAt"))
            if when is not None and now - MAX_AGE <= when <= now:
                expires = _date(prior.get("expiresAt"))
                if prior.get("state") == "verified" and expires is not None and expires > now:
                    status = {"state": "verified", "checked_at": when.isoformat(), "expires_at": expires.isoformat()}
                elif prior.get("state") == "unavailable" and prior.get("expiresAt") == "":
                    status = {"state": "unavailable", "checked_at": when.isoformat(), "expires_at": None}
        result[role] = status
    return result
