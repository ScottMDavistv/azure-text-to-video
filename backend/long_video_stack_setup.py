"""Release 5.0.1 stack-scoped owner and limit setup (worker image only).

Runs as the one-off job `job-lv-setup-<runId>` inside the test stack's private
environment, with its own identity: Table Data Contributor on THIS stack's
mode-specific jobs table and nothing else. It refuses the production 4.6
account and table by name and shape, so setup can never land in production.

Actions (one per start; tokens come from job secrets, never argv or output):

    --check
    enroll-propose   --enrollment E --project-name N   (admin A token + owner token)
    enroll-approve   --enrollment E                     (admin B token)
    enroll-execute   --enrollment E                     (operator token + owner token)
    limits           --project P --cents C --seconds S  (create-only; never overwrites)

Enrollment reuses the existing administrator-approved two-person flow
(restricted_onboarding.py) unchanged. Output is one JSON line with fixed keys.
"""

import argparse
import json
import os
import re
import sys
from uuid import UUID, uuid4

_STACK_ACCOUNT = re.compile(r"stlv[0-9a-f]{12}")
_STACK_TABLE = re.compile(r"LvJobs[SF][0-9a-f]{12}")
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
    account, table, client = env.get("AZURE_STORAGE_ACCOUNT", ""), env.get("AZURE_JOBS_TABLE", ""), env.get("AZURE_CLIENT_ID", "")
    _need((account, table) not in _PRODUCTION, "production_target_refused")
    _need(bool(_STACK_ACCOUNT.fullmatch(account) and _STACK_TABLE.fullmatch(table))
          and account[4:] == table[7:] and _uuid(client), "stack_target_invalid")
    _need(env.get("ENABLE_V50_LONG_VIDEO_SETUP") == "true", "setup_disabled")
    for key in ("PROJECT_OIDC_ISSUER", "PROJECT_OIDC_JWKS_URL", "PROJECT_OIDC_AUDIENCE"):
        _need(bool(env.get(key)), "oidc_configuration_missing")
    return account, table, client


def _digests(env):
    values = [v for v in env.get("LV_ADMIN_DIGESTS", "").split(",") if v]
    _need(len(values) >= 2 and len(set(values)) == len(values) and all(_DIGEST.fullmatch(v) for v in values),
          "admin_policy_invalid")
    return frozenset(values)


def _token(env, name):
    value = env.get(name, "")
    _need(20 <= len(value) <= 8192 and " " not in value, "token_missing")
    return value


def provision_stack_limits(table, *, project_id, cents, seconds):
    """Create the three limit rows once (USD project and global cents, project seconds).

    Never overwrites: an existing row is read back and must already be consistent.
    """
    from azure.core.exceptions import ResourceNotFoundError
    from finance_controls import PARTITION, FinanceDenied, audit, commit, create, scope_key
    from paid_admission import duration_key
    _need(_uuid(project_id) and type(cents) is int and 0 < cents <= 100_000
          and type(seconds) is int and 0 < seconds <= 86_400, "limit_request_invalid")
    rows = [{"PartitionKey": PARTITION, "RowKey": key, "ceilingCents": cents, "reservedCents": 0,
             "spentCents": 0, "schemaVersion": 1, "currency": "USD"}
            for key in (scope_key(project_id), scope_key())]
    rows.append({"PartitionKey": PARTITION, "RowKey": duration_key(project_id), "ceilingSeconds": seconds,
                 "reservedSeconds": 0, "usedSeconds": 0})
    states = []
    for row in rows:
        try:
            existing = table.get_entity(partition_key=PARTITION, row_key=row["RowKey"])
        except ResourceNotFoundError:
            existing = None
        if existing is None:
            op = str(uuid4())
            try:
                commit(table, [create(row), create(audit("long_video_stack_limit_provisioned", op_id=op,
                                                         scope=row["RowKey"]))], op_id=op)
            except FinanceDenied:
                pass  # Decide from the read-back below; never retry an uncertain write.
            existing = table.get_entity(partition_key=PARTITION, row_key=row["RowKey"])
            _need(all(existing.get(k) == v for k, v in row.items()), "limit_readback_mismatch")
            states.append("created")
        else:
            ceiling = existing.get("ceilingCents", existing.get("ceilingSeconds"))
            used = sum(existing.get(k, 0) for k in ("reservedCents", "spentCents", "reservedSeconds", "usedSeconds"))
            _need(type(ceiling) is int and 0 <= used <= ceiling, "existing_limit_inconsistent")
            states.append("existing")
    return states


def run(action, args, *, env=None, table=None):
    import restricted_onboarding as onboarding
    env = os.environ if env is None else env
    account, table_name, client = target(env)
    if table is None:
        from azure.identity import ManagedIdentityCredential
        from azure.data.tables import TableClient
        table = TableClient(endpoint=f"https://{account}.table.core.windows.net", table_name=table_name,
                            credential=ManagedIdentityCredential(client_id=client), retry_total=0)
    if action == "limits":
        return {"action": action, "rows": provision_stack_limits(
            table, project_id=args.project, cents=args.cents, seconds=args.seconds)}
    _need(_uuid(args.enrollment), "enrollment_invalid")
    allowed = _digests(env)
    if action == "enroll-propose":
        _need(bool(args.project_name) and len(args.project_name) <= 80, "project_name_invalid")
        result = onboarding.propose_enrollment(
            table, enrollment_id=args.enrollment, project_name=args.project_name,
            proposer_token=_token(env, "LV_ADMIN_TOKEN"), target_token=_token(env, "LV_OWNER_TOKEN"),
            allowed_admin_digests=allowed)
    elif action == "enroll-approve":
        result = onboarding.approve_enrollment(
            table, enrollment_id=args.enrollment, approver_token=_token(env, "LV_ADMIN_TOKEN"),
            allowed_admin_digests=allowed)
    else:
        result = onboarding.execute_enrollment(
            table, enrollment_id=args.enrollment, operator_token=_token(env, "LV_ADMIN_TOKEN"),
            target_token=_token(env, "LV_OWNER_TOKEN"), allowed_admin_digests=allowed)
    keep = ("state", "enrollmentId", "projectId", "status")
    return {"action": action, **({k: result[k] for k in keep if k in result} if isinstance(result, dict) else {})}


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
    except SetupRefused as error:
        out = {"action": args.action, "state": "refused", "reason": str(error)}
    except Exception:
        out = {"action": args.action, "state": "held", "reason": "setup_step_failed"}
    print(json.dumps(out, sort_keys=True), flush=True)
    return 0 if out.get("state") != "refused" and out.get("reason") is None else 3


if __name__ == "__main__":
    sys.exit(main())
