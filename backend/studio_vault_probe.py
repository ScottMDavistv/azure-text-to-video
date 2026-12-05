"""Opt-in Vault check in a dedicated worker; writes metadata only, no Fal call."""

from datetime import datetime, timezone
import json
import os
import sys

from studio_one_clip import allowed, canonical, require_storage
from studio_runtime_readiness import config_hash, publish, ROLES
from studio_vault_credentials import VaultCredentialUnavailable, credential_expiration
from worker_readiness import paid_off_violations


def record(role, *, clock=None):
    from azure.data.tables import TableClient
    from azure.identity import ManagedIdentityCredential
    from storage import JOBS_TABLE, STORAGE_ACCOUNT

    if (role not in ROLES or os.getenv("ENABLE_STUDIO_VAULT_READINESS") != "true"
            or paid_off_violations()):
        return "held"
    project = os.getenv("STUDIO_ONE_CLIP_PROJECT_ID")
    client_id = os.getenv(f"STUDIO_FAL_{role.upper()}_CLIENT_ID")
    render, settlement = (os.getenv(f"STUDIO_FAL_{purpose.upper()}_CLIENT_ID") for purpose in ROLES)
    config = config_hash(os.environ, role)
    if (not allowed(project) or not canonical(render) or not canonical(settlement) or render == settlement
            or os.getenv("AZURE_CLIENT_ID") != client_id or config is None):
        return "held"
    require_storage()
    checked = (clock or (lambda: datetime.now(timezone.utc)))()
    try:
        expiry = credential_expiration(role)
    except VaultCredentialUnavailable:
        expiry = None
    with ManagedIdentityCredential(client_id=client_id) as credential:
        with TableClient(endpoint=f"https://{STORAGE_ACCOUNT}.table.core.windows.net",
                         table_name=JOBS_TABLE, credential=credential, retry_total=0,
                         permit_redirects=False) as table:
            publish(table, project=project, role=role, client_id=client_id, config=config,
                    checked=checked, expires=expiry)
    return "verified" if expiry is not None else "unavailable"


def main(argv=None):
    from one_clip_settle_cli import _emit, _quiet, _receipt_fd

    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print('{"status":"inspection_only"}')
        return 0
    if len(argv) != 2 or argv[0] != "--record-readiness" or argv[1] not in ROLES:
        print('{"status":"held"}')
        return 78
    receipt = _receipt_fd()
    if receipt is None:
        print('{"status":"held"}')
        return 78
    try:
        with _quiet():
            status = record(argv[1])
    except Exception:
        status = "held"
    _emit(json.dumps({"status": status}), receipt)
    return 0 if status == "verified" else 78


if __name__ == "__main__":
    raise SystemExit(main())
