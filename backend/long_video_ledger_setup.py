"""Release 5.2.2 C2: create the pilot's long-video limits once, without a token.

Launch (worker image, its own managed identity, a separately approved run):

    python long_video_ledger_setup.py --check   # configuration only, no storage
    python long_video_ledger_setup.py --run     # create missing limits once

Writes only the separate long-video ledger (V52_LONG_VIDEO_LEDGER_TABLE), never
the jobs table, which it reads to confirm that the bound owner owns the bound,
active project. It creates three limit rows for that one project, with reviewed
constants that are not arguments: the project and global:fal ceilings
(PILOT_CEILING_CENTS, USD) and the project duration ceiling
(PILOT_CEILING_SECONDS). An existing row is never overwritten: it must already
match exactly, or the run holds. Missing rows are created in one atomic batch
with an audit row, then everything is read back. An uncertain write is never
retried; the read-back decides.

Authority: there is no token and no admin lookup. The run is authorized by the
owner's approval of this exact execution (image digest, identity, settings),
and the identity can write only the ledger table. Output is one fixed JSON line.
"""

import argparse
import json
import os
import re
import sys
from uuid import UUID, uuid4

ENABLE_FLAG = "ENABLE_V52_LONG_VIDEO_LEDGER_SETUP"
LEDGER_TABLE_ENV = "V52_LONG_VIDEO_LEDGER_TABLE"  # kept for callers; validated in long_video_storage_names
PILOT_CEILING_CENTS = 1200     # 8 x 15 s at 10 cents per second (Wan 2.6 720p); Scott, 2026-12-14
PILOT_CEILING_SECONDS = 120
ROLE = "ledger-setup"
_ACCOUNT = re.compile(r"[a-z0-9]{3,24}")
_EXECUTION = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
# Nothing that could render, settle, publish or hold a provider key may be set here.
_REFUSED_FLAGS = ("ENABLE_V50_LONG_VIDEO_WORKER", "ENABLE_V50_LONG_VIDEO_SETTLEMENT",
                  "ENABLE_V50_LONG_VIDEO_ASSEMBLY", "ENABLE_V50_LONG_VIDEO_EXPORT",
                  "ENABLE_V50_LONG_VIDEO_PAID_SUBMIT", "STUDIO_HOSTED_FAL_ENABLED",
                  "STUDIO_HOSTED_FAL_WORKER", "STUDIO_HOSTED_FAL_SETTLEMENT", "ENABLE_PAID_FAL_WORKER")
_REFUSED_PRESENT = ("V50_LONG_VIDEO_PROVIDER", "V50_LONG_VIDEO_ROLE", "FAL_KEY", "FAL_API_KEY",
                    "FAL_BILLING_KEY", "FAL_REQUESTS_KEY", "STUDIO_FAL_VAULT_NAME",
                    "STUDIO_FAL_RENDER_SECRET_VERSION", "STUDIO_FAL_BILLING_SECRET_VERSION",
                    "STUDIO_FAL_REQUESTS_SECRET_VERSION")


class SetupHeld(RuntimeError):
    """Fixed reason code only."""


def _need(ok, code):
    if not ok:
        raise SetupHeld(code)


def _uuid(value):
    try:
        return type(value) is str and UUID(value).int != 0 and str(UUID(value)) == value
    except ValueError:
        return False


def setup_config(env=None):
    """Validate everything before any storage is opened. Default configuration refuses."""
    from long_video_hosted import LEGACY_LANE_FLAGS
    from long_video_storage_names import REQUIRE_SPLIT_ENV, StorageNamesInvalid, table_names
    env = os.environ if env is None else env
    _need(env.get(ENABLE_FLAG) == "true", "ledger_setup_disabled")
    # ChatGPT ed6f317 Low: the hosted roles' legacy one-clip list is refused too.
    _need(all(env.get(k) in (None, "", "false") for k in (*_REFUSED_FLAGS, *LEGACY_LANE_FLAGS))
          and not any(k in env for k in _REFUSED_PRESENT), "ledger_setup_isolation_refused")
    # ChatGPT ed6f317 Medium 2: the same validator as the API and the jobs. All
    # three tables (jobs, ledger, sources) must be named, valid and pairwise
    # distinct case-insensitively, and the pilot split requirement must be on,
    # all before any storage is opened.
    _need(env.get(REQUIRE_SPLIT_ENV) == "true", "storage_configuration_invalid")
    try:
        jobs, ledger, _sources = table_names(env, need_sources=True, need_split=True)
    except StorageNamesInvalid:
        raise SetupHeld("storage_configuration_invalid") from None
    account = env.get("AZURE_STORAGE_ACCOUNT", "")
    _need(_ACCOUNT.fullmatch(account) and _uuid(env.get("AZURE_CLIENT_ID", "")),
          "storage_configuration_invalid")
    project, owner = env.get("V50_LONG_VIDEO_PROJECT_ID", ""), env.get("V50_LONG_VIDEO_OWNER_ID", "")
    _need(_uuid(project) and _uuid(owner), "binding_invalid")
    execution = env.get("CONTAINER_APP_JOB_EXECUTION_NAME", "")
    return {"account": account, "jobs": jobs, "ledger": ledger, "client_id": env["AZURE_CLIENT_ID"],
            "project_id": project, "owner_id": owner,
            "execution": execution if _EXECUTION.fullmatch(execution) else None}


def _rows(project_id):
    from finance_controls import PARTITION, scope_key
    from paid_admission import duration_key
    rows = [{"PartitionKey": PARTITION, "RowKey": key, "ceilingCents": PILOT_CEILING_CENTS, "reservedCents": 0,
             "spentCents": 0, "schemaVersion": 1, "currency": "USD"}
            for key in (scope_key(project_id), scope_key())]
    rows.append({"PartitionKey": PARTITION, "RowKey": duration_key(project_id),
                 "ceilingSeconds": PILOT_CEILING_SECONDS, "reservedSeconds": 0, "usedSeconds": 0})
    return rows


def _exact(row, existing):
    """An existing row must carry exactly the reviewed ceiling and fixed fields;
    its counters may have moved but must stay within the ceiling."""
    cents = "ceilingCents" in row
    counts = ("reservedCents", "spentCents") if cents else ("reservedSeconds", "usedSeconds")
    ceiling = PILOT_CEILING_CENTS if cents else PILOT_CEILING_SECONDS
    _need(all(existing.get(k) == v and type(existing[k]) is type(v) for k, v in row.items() if k not in counts)
          and all(type(existing.get(k)) is int and existing[k] >= 0 for k in counts)
          and sum(existing[k] for k in counts) <= ceiling, "existing_limit_inconsistent")


def provision(ledger, owners, cfg):
    """Create the missing pilot limits once. Returns {"project": ..., "global": ..., "duration": ...}."""
    from azure.core.exceptions import ResourceNotFoundError
    from finance_controls import PARTITION, FinanceDenied, audit, commit, create
    from long_video_hosted import owner_active

    project, owner = cfg["project_id"], cfg["owner_id"]
    _need(owner_active(owners, project, owner), "owner_required")
    rows = _rows(project)
    names = ("project", "global", "duration")

    def read(row):
        try:
            return ledger.get_entity(partition_key=PARTITION, row_key=row["RowKey"])
        except ResourceNotFoundError:
            return None

    states, missing = {}, []
    for name, row in zip(names, rows):
        existing = read(row)
        if existing is None:
            states[name] = "created"
            missing.append(row)
        else:
            _exact(row, existing)
            states[name] = "existing"
    if missing:
        op = str(uuid4())
        fields = {"projectId": project, "ownerId": owner, "ceilingCents": PILOT_CEILING_CENTS,
                  "ceilingSeconds": PILOT_CEILING_SECONDS, "createdRows": ",".join(
                      n for n, r in zip(names, rows) if r in missing)}
        if cfg["execution"]:
            fields["executionName"] = cfg["execution"]
        try:
            commit(ledger, [*(create(row) for row in missing),
                            create(audit(AUDIT_EVENT, op_id=op, **fields))], op_id=op)
        except FinanceDenied:
            pass  # Decided by the read-backs below; an uncertain write is never retried.
        # ChatGPT ed6f317 Medium 3: matching limit rows do not prove that THIS
        # run's batch committed (a concurrent run may have won). Only this
        # operation's own audit row, naming this execution, does.
        mine = _own_receipt(ledger, op, fields)
        for row in rows:
            existing = read(row)
            _need(existing is not None, "limit_readback_missing")
            _exact(row, existing)
        if not mine:
            states = {name: "existing" for name in states}
        else:
            states = {**states, "operation": op}
    return states


AUDIT_EVENT = "long_video_pilot_limits_provisioned"


def _own_receipt(ledger, op, fields):
    """True if this operation's audit row exists and matches; False if it does not exist.

    Any other read outcome, or a row that differs, holds: the result is unknown.
    """
    from azure.core.exceptions import ResourceNotFoundError
    from finance_controls import PARTITION
    try:
        row = ledger.get_entity(partition_key=PARTITION, row_key="audit:" + op)
    except ResourceNotFoundError:
        return False
    except Exception:
        raise SetupHeld("setup_outcome_unverified") from None
    _need(row.get("eventType") == AUDIT_EVENT
          and all(row.get(k) == v for k, v in fields.items()), "setup_receipt_mismatch")
    return True


def _open(cfg):
    from contextlib import ExitStack
    from azure.identity import ManagedIdentityCredential
    from deadline_send import guarded_table_client
    endpoint = f"https://{cfg['account']}.table.core.windows.net"
    stack = ExitStack()
    credential = stack.enter_context(ManagedIdentityCredential(client_id=cfg["client_id"]))
    owners = stack.enter_context(guarded_table_client(endpoint=endpoint, table_name=cfg["jobs"],
                                                      credential=credential))
    ledger = stack.enter_context(guarded_table_client(endpoint=endpoint, table_name=cfg["ledger"],
                                                      credential=credential))
    return stack, ledger, owners


def main(argv=None, *, env=None, open_tables=None, say=None):
    say = say or (lambda line: print(json.dumps(line, sort_keys=True), flush=True))
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--run", action="store_true")
    args = parser.parse_args(argv)
    base = {"role": ROLE, "ceiling_cents": PILOT_CEILING_CENTS, "ceiling_seconds": PILOT_CEILING_SECONDS}
    try:
        cfg = setup_config(env)
    except SetupHeld as error:
        say({**base, "state": "refused", "reason": str(error)})
        return 2
    if args.check:
        say({**base, "state": "configuration_ok"})
        return 0
    if cfg["execution"] is None:
        # The audit row must name the approved job execution.
        say({**base, "state": "refused", "reason": "execution_name_required"})
        return 2
    try:
        stack, ledger, owners = (open_tables or _open)(cfg)
        with stack:
            states = provision(ledger, owners, cfg)
    except SetupHeld as error:
        say({**base, "state": "held", "reason": str(error)})
        return 2
    except Exception:
        # Fixed code only: SDK messages may carry hosts or paths.
        say({**base, "state": "held", "reason": "ledger_setup_unavailable"})
        return 2
    operation = states.pop("operation", None)
    created = operation is not None and any(v == "created" for v in states.values())
    line = {**base, "state": "provisioned" if created else "already_provisioned", "limits": states}
    if created:
        line["operation"] = operation
        line["execution"] = cfg["execution"]
    say(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
