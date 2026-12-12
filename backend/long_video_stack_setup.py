"""Private-host setup for one approved synthetic stack; never invoked as a job.

The setup host has a separately approved managed identity scoped to its exact
Dev table. It uses separately approved Dev-only identities with
interactive in-memory authorization. The established two-administrator enrollment is unchanged.
"""
import argparse
import json
import os
import re
import sys
from uuid import UUID, uuid4

import long_video_dev_identity as identity

_PRODUCTION = {("sttextvideo1794671698", "VideoJobs")}
_DIGEST = re.compile(r"[0-9a-f]{64}")


class SetupRefused(RuntimeError):
    """Fixed reason code only."""


def _need(ok, code):
    if not ok:
        raise SetupRefused(code)


def _uuid(value):
    try:
        return str(UUID(value)) == value and UUID(value).int != 0
    except (TypeError, ValueError):
        return False


def target(env):
    identity.operator_process(env)
    account, table, client = (env.get(key, "") for key in
                              ("AZURE_STORAGE_ACCOUNT", "AZURE_JOBS_TABLE", "AZURE_CLIENT_ID"))
    _need((account, table) not in _PRODUCTION, "production_target_refused")
    run = env.get("LV_RUN_ID", "")
    _need(re.fullmatch(r"[0-9a-f]{12}", run) is not None
          and account == f"stlv{run}" and table == f"LvJobsS{run}" and _uuid(client),
          "stack_target_invalid")
    group = env.get("LV_APPROVED_RG_ID", "")
    match = re.fullmatch(r"/subscriptions/([^/]+)/resourceGroups/([a-zA-Z0-9_.()-]+)", group)
    _need(match is not None and _uuid(match[1]) and match[1] == env.get("LV_APPROVED_DEV_SUBSCRIPTION"),
          "stack_target_invalid")
    expected = (f"{group}/providers/Microsoft.Storage/storageAccounts/{account}"
                f"/tableServices/default/tables/{table}")
    _need(env.get("LV_APPROVED_TABLE_ID", "").lower() == expected.lower(),
          "stack_target_invalid")
    _need(env.get("ENABLE_V50_LONG_VIDEO_SETUP") == "true", "setup_disabled")
    tenant = env.get("LV_APPROVED_DEV_TENANT")
    _need(_uuid(tenant) and
          env.get("PROJECT_OIDC_ISSUER") == f"https://login.microsoftonline.com/{tenant}/v2.0" and
          env.get("PROJECT_OIDC_JWKS_URL") == f"https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys" and
          _uuid(env.get("PROJECT_OIDC_AUDIENCE")), "oidc_configuration_missing")
    return account, table, client


def _digests(env):
    values = [v for v in env.get("LV_ADMIN_DIGESTS", "").split(",") if v]
    _need(len(values) >= 2 and len(set(values)) == len(values) and all(_DIGEST.fullmatch(v) for v in values),
          "admin_policy_invalid")
    return frozenset(values)


def provision_stack_limits(table, *, project_id, cents, seconds):
    """Create the three limit rows once (USD project and global cents, project seconds).

    Never overwrites: an existing row is read back and must already be consistent.
    """
    from azure.core.exceptions import ResourceNotFoundError
    from finance_controls import PARTITION, FinanceDenied, audit, commit, create, scope_key
    from paid_admission import duration_key
    _need(_uuid(project_id) and type(cents) is int and cents == 600
          and type(seconds) is int and seconds == 60, "limit_request_invalid")
    rows = [{"PartitionKey": PARTITION, "RowKey": key, "ceilingCents": cents, "reservedCents": 0,
             "spentCents": 0, "schemaVersion": 1, "currency": "USD"}
            for key in (scope_key(project_id), scope_key())]
    rows.append({"PartitionKey": PARTITION, "RowKey": duration_key(project_id), "ceilingSeconds": seconds,
                 "reservedSeconds": 0, "usedSeconds": 0})
    def read(row):
        try:
            return table.get_entity(partition_key=PARTITION, row_key=row["RowKey"])
        except ResourceNotFoundError:
            return None

    def exact(row, existing):
        counts = ("reservedCents", "spentCents") if "ceilingCents" in row else ("reservedSeconds", "usedSeconds")
        _need(all(existing.get(k) == v and type(existing[k]) is type(v) for k, v in row.items() if k not in counts)
              and all(type(existing.get(k)) is int and existing[k] >= 0 for k in counts)
              and sum(existing[k] for k in counts) <= (cents if "ceilingCents" in row else seconds),
              "existing_limit_inconsistent")

    states, missing = [], []
    for row in rows:
        existing = read(row)
        if existing is None:
            states.append("created")
            missing.append(row)
        else:
            exact(row, existing)
            states.append("existing")
    if missing:
        op = str(uuid4())
        try:
            commit(table, [*(create(row) for row in missing),
                           create(audit("long_video_stack_limits_provisioned", op_id=op, projectId=project_id,
                                        ceilingCents=cents, ceilingSeconds=seconds))], op_id=op)
        except FinanceDenied:
            pass  # Verify from read-back only; never retry an uncertain write.
        for row in rows:
            existing = read(row)
            _need(existing is not None, "limit_readback_missing")
            exact(row, existing)
    return states


def _execute(table, action, args, env, token_source):
    import restricted_onboarding as onboarding

    _need(action in ("enroll-propose", "enroll-approve", "enroll-execute", "limits"),
          "setup_action_invalid")
    _need(_uuid(args.enrollment), "enrollment_invalid")
    allowed = _digests(env)
    admin = token_source(env, "admin")
    if action == "limits":
        from long_video_hosted import owner_active
        from project_oidc import verify_project_token
        from project_models import validate_id

        administrator = onboarding.trusted_admin_identity(admin, allowed)
        owner = verify_project_token(token_source(env, "owner"), table).user_id
        expected_project = onboarding.project_id_for_enrollment(args.enrollment)
        _need(args.project == expected_project and _uuid(args.project) and owner_active(table, args.project, owner),
              "approved_project_owner_required")
        audit = table.get_entity(partition_key="project-onboarding-audit",
                                 row_key="first-owner-completed:" + args.enrollment)
        _need(audit.get("eventType") == "first_owner_onboarding_completed"
              and audit.get("projectId") == expected_project and audit.get("userId") == owner
              and _DIGEST.fullmatch(administrator) is not None and validate_id(owner) == owner,
              "approved_enrollment_required")
        return {"action": action, "project_id": expected_project, "owner_id": owner,
                "rows": provision_stack_limits(table, project_id=args.project, cents=args.cents, seconds=args.seconds),
                "ceiling_cents": 600, "ceiling_seconds": 60}
    if action == "enroll-approve":
        result = onboarding.approve_enrollment(
            table, enrollment_id=args.enrollment, approver_token=admin, allowed_admin_digests=allowed)
    else:
        owner_proof = token_source(env, "owner")
        if action == "enroll-propose":
            _need(bool(args.project_name) and len(args.project_name) <= 80, "project_name_invalid")
            result = onboarding.propose_enrollment(
                table, enrollment_id=args.enrollment, project_name=args.project_name,
                proposer_token=admin, target_token=owner_proof, allowed_admin_digests=allowed)
        else:
            result = onboarding.execute_enrollment(
                table, enrollment_id=args.enrollment, operator_token=admin,
                target_token=owner_proof, allowed_admin_digests=allowed)
    receipt = {"action": action}
    if result.get("status") in ("proposed", "approved", "onboarded"):
        receipt["status"] = result["status"]
    for k in ("enrollment_id", "project_id", "user_id"):
        if _uuid(result.get(k)):
            receipt[k] = result[k]
    return receipt


def run(action, args, *, env=None, table=None, token_source=identity.delegated_token):
    env = os.environ if env is None else env
    account, name, client = target(env)
    if table is not None:
        return _execute(table, action, args, env, token_source)
    if action in ("enroll-propose", "enroll-execute", "limits"):
        admin_oid, owner_oid = (env.get(f"LV_{role}_ENTRA_OBJECT_ID") for role in ("ADMIN", "OWNER"))
        _need(_uuid(admin_oid) and _uuid(owner_oid) and admin_oid != owner_oid
              and env.get("LV_ADMIN_SUBJECT_DIGEST") != env.get("LV_OWNER_SUBJECT_DIGEST"),
              "distinct_admin_owner_required")
    host = f"{account}.table.core.windows.net"
    identity.private_destination(host)
    from azure.identity import ManagedIdentityCredential
    from azure.data.tables import TableClient

    with ManagedIdentityCredential(client_id=client, retry_total=0) as credential:
        with TableClient(endpoint=f"https://{host}", table_name=name,
                         credential=credential, retry_total=0, connection_timeout=5,
                         read_timeout=10) as scoped:
            return _execute(scoped, action, args, env, token_source)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("action", nargs="?", default="check",
                        choices=("check", "enroll-propose", "enroll-approve", "enroll-execute", "limits"))
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--enrollment")
    parser.add_argument("--project-name")
    parser.add_argument("--project")
    parser.add_argument("--cents", type=int)
    parser.add_argument("--seconds", type=int)
    args = parser.parse_args(argv)
    try:
        target(os.environ)
        if args.check or args.action == "check":
            out = {"action": "check", "state": "configuration_ok"}
        else:
            out = run(args.action, args)
    except (SetupRefused, identity.LocalIdentityRefused) as error:
        out = {"action": args.action, "state": "refused", "reason": str(error)}
    except Exception:
        out = {"action": args.action, "state": "held", "reason": "setup_step_failed"}
    print(json.dumps(out, sort_keys=True), flush=True)
    return 0 if out.get("state") != "refused" and out.get("reason") is None else 3


if __name__ == "__main__":
    sys.exit(main())
