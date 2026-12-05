"""Release 3 BLOCKER7 owner CLI: the two USD pilot budget limits, $1.00 each.

Read-only check by default. With --execute-writes it creates, once, the limits the
one-clip intake reservation requires: ``global:fal`` and ``project:<id>``, each
100 cents, currency USD. The ceiling is a reviewed constant, not an argument.

Authority comes only from a signed Entra delegated access token of an active,
registered user whose issuer+subject digest is in the local finance policy file
(the same trusted-file rules as the onboarding CLI). Writes go through
``provision_limit_verified``, which never overwrites an existing limit.

Never put the token on argv, in an environment variable or in a file. Either type
it at the hidden prompt, or pipe it: ``az account get-access-token ... -o tsv |
python budget_limit_cli.py ... --token-stdin``. Output is fixed JSON lines with no
token, digest or user identifier. With --execute-writes only one run per host may
hold the provisioning lock, and PASS needs a fresh read of both limits after writing;
the owner must also not run any other budget writer while this runs.
"""
import argparse
import fcntl
import getpass
import json
import os
import re
import stat
import sys
import tempfile
import warnings
from pathlib import Path
from uuid import UUID

from finance_authorization import _admin_lookup, provision_limit_verified
from finance_controls import AmbiguousCommit, FinanceDenied, PARTITION
from project_store import get_project
from restricted_onboarding_cli import ACCOUNT, APP_ID, TABLE, TENANT, oidc_environment

PILOT_CEILING_CENTS = 100   # BLOCKER7 decision (Scott, 2026-11-28): $1.00 limits
CURRENCY = "USD"
MAX_TOKEN_CHARS = 16384
EXIT_OK, EXIT_BLOCKED, EXIT_HOLD = 0, 1, 2


class Blocked(RuntimeError):
    """Fixed, non-secret reason; printed as-is."""


def load_finance_policy(path):
    file_path = Path(path).expanduser()
    if file_path.is_symlink() or not file_path.is_file():
        raise Blocked("A regular, non-symlink finance policy file is required")
    if file_path.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise Blocked("Finance policy file must not be group/world-writable")
    try:
        with file_path.open("r", encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, ValueError):
        raise Blocked("Finance policy file is not valid JSON") from None
    digests = data.get("financeAdminDigests") if isinstance(data, dict) else None
    if (not isinstance(data, dict) or data.get("tenantId") != TENANT
            or data.get("apiClientId") != APP_ID or data.get("storageAccount") != ACCOUNT
            or data.get("tableName") != TABLE or not isinstance(digests, list) or not digests
            or any(not isinstance(d, str) or not re.fullmatch(r"[0-9a-f]{64}", d) for d in digests)):
        raise Blocked("Finance policy requires the exact tenant, API, storage, table "
                      "and at least one lowercase SHA-256 admin digest")
    return frozenset(digests)


def canonical_project(value):
    try:
        if str(UUID(value)) == value:
            return value
    except (ValueError, TypeError, AttributeError):
        pass
    raise Blocked("--project-id must be a canonical lowercase UUID")


def read_token(use_stdin, stdin, prompt):
    if use_stdin:
        if stdin.isatty():
            raise Blocked("--token-stdin needs piped input; omit it to use the hidden prompt")
        token = stdin.readline(MAX_TOKEN_CHARS + 2).strip()
    else:
        try:
            with warnings.catch_warnings():
                # getpass silently falls back to echoing input when it cannot control the terminal.
                warnings.simplefilter("error", getpass.GetPassWarning)
                token = prompt("Finance administrator API access token (hidden input): ").strip()
        except getpass.GetPassWarning:
            raise Blocked("Hidden input is unavailable on this terminal; pipe the token with --token-stdin") from None
    if not token or len(token) > MAX_TOKEN_CHARS or re.search(r"\s", token) or token.count(".") != 2:
        raise Blocked("Access token missing or not a JWT")
    return token


def limit_state(table, scope):
    """('absent'|'matching'|'conflict', non-secret fields)."""
    try:
        entity = table.get_entity(partition_key=PARTITION, row_key=scope)
    except Exception as exc:  # ResourceNotFoundError only means absent
        if type(exc).__name__ == "ResourceNotFoundError":
            return "absent", {}
        raise
    fields = {k: entity.get(k) for k in ("ceilingCents", "currency", "reservedCents", "spentCents")}
    matching = (fields["ceilingCents"] == PILOT_CEILING_CENTS and fields["currency"] == CURRENCY
                and isinstance(fields["reservedCents"], int) and isinstance(fields["spentCents"], int)
                and 0 <= fields["reservedCents"] and 0 <= fields["spentCents"]
                and fields["reservedCents"] + fields["spentCents"] <= PILOT_CEILING_CENTS)
    return ("matching" if matching else "conflict"), fields


def report(scope, state, fields):
    print(json.dumps({"scope": scope, "state": state, **fields}, sort_keys=True))


def run(args, *, token, table):
    for key, value in oidc_environment().items():
        os.environ[key] = value
    allowed = load_finance_policy(args.admin_policy)
    project_id = canonical_project(args.project_id)
    try:
        actor, is_active_admin = _admin_lookup(table, token, allowed)
    except FinanceDenied:
        raise Blocked("Token is not a verified, registered finance administrator") from None
    if is_active_admin(actor.user_id) is not True:
        raise Blocked("Verified administrator mapping is not active and unique")
    project = get_project(table, project_id)
    if project is None or project.status.value != "active":
        raise Blocked("Pilot project not found or not active")

    if getattr(args, "studio_limits", False):
        from project_models import ProjectRole
        from project_store import get_membership_role
        if (project.owner_id != actor.user_id
                or get_membership_role(table, project_id, actor.user_id) != ProjectRole.OWNER):
            raise Blocked("Verified preview project owner required")
        return configure_studio_limits(table, actor, project_id, args)

    if getattr(args, "studio_duration", False):
        return studio_duration_limit(table, actor, project_id, args.execute_writes)

    scopes = ("global:fal", "project:" + project_id)
    states = {scope: limit_state(table, scope) for scope in scopes}
    for scope in scopes:
        report(scope, *states[scope])
    if any(state == "conflict" for state, _ in states.values()):
        print("HOLD: an existing limit differs from the approved $1.00 USD limit; nothing written")
        return EXIT_HOLD
    if not args.execute_writes:
        print("CHECK ONLY: nothing written")
        return EXIT_OK

    for scope in scopes:
        if states[scope][0] != "absent":
            continue
        try:
            provision_limit_verified(table, scope=scope, ceiling_cents=PILOT_CEILING_CENTS,
                                     access_token=token, allowed_admin_digests=allowed,
                                     currency=CURRENCY)
        except AmbiguousCommit:
            pass  # decided by the read-back below
        except FinanceDenied:
            pass  # e.g. a concurrent create; decided by the read-back below
        state, fields = limit_state(table, scope)
        report(scope, "created" if state == "matching" else state, fields)
        if state != "matching":
            print("HOLD: %s not confirmed; rerun the check before anything else" % scope)
            return EXIT_HOLD
    # Fresh read of BOTH limits: earlier snapshots must not decide PASS.
    final = {scope: limit_state(table, scope) for scope in scopes}
    for scope in scopes:
        report(scope, "final-" + final[scope][0], final[scope][1])
    if any(state != "matching" for state, _ in final.values()):
        print("HOLD: a limit changed during provisioning; check before anything else")
        return EXIT_HOLD
    print("PASS: both $1.00 USD limits present")
    return EXIT_OK


def studio_duration_limit(table, actor, project_id, write):
    """Check the configured project allowance; create only the legacy default on first setup."""
    from azure.core.exceptions import ResourceNotFoundError
    from finance_controls import audit, commit, create
    from paid_admission import duration_key
    from studio_one_clip import require_scope, require_storage
    from uuid import uuid4
    try:
        require_scope(project_id)
        require_storage()
        if (os.getenv("STUDIO_ONE_CLIP_STORAGE_ACCOUNT"), os.getenv("STUDIO_ONE_CLIP_TABLE")) != (ACCOUNT, TABLE):
            raise ValueError()
    except ValueError:
        raise Blocked("Exact Studio scope and storage are required") from None
    key = duration_key(project_id)

    def read():
        try:
            row = table.get_entity(partition_key=PARTITION, row_key=key)
        except ResourceNotFoundError:
            return "absent"
        ceiling, reserved, used = (row.get(k) for k in ("ceilingSeconds", "reservedSeconds", "usedSeconds"))
        if (type(ceiling) is int and ceiling > 0 and type(reserved) is int
                and type(used) is int and min(reserved, used) >= 0 and reserved + used <= ceiling):
            return "matching"
        return "conflict"

    state = read()
    if write and state == "absent":
        op = str(uuid4())
        row = {"PartitionKey": PARTITION, "RowKey": key, "ceilingSeconds": 5,
               "reservedSeconds": 0, "usedSeconds": 0}
        try:
            commit(table, [create(row), create(audit("studio_duration_provisioned", op_id=op,
                                                       actorId=actor.user_id, projectId=project_id))], op_id=op)
        except FinanceDenied:
            pass  # never retry an uncertain write; decide by fresh read-back
        state = read()
    print(json.dumps({"studio_duration": state, "write_requested": write}, sort_keys=True))
    return EXIT_HOLD if state == "conflict" or (write and state != "matching") else EXIT_OK


def configure_studio_limits(table, actor, project_id, args):
    """Explicit owner/finance-admin operation for this local preview only.

    Unlike legacy provisioning, this replaces ceilings on existing rows only.
    Never releases, settles, or resets a reservation.
    """
    from finance_controls import audit, commit, create, load, replace
    from paid_admission import duration_key
    from studio_one_clip import require_scope, require_storage
    from uuid import uuid4
    try:
        require_scope(project_id, actor.user_id)
        require_storage()
        if (os.getenv("STUDIO_ONE_CLIP_STORAGE_ACCOUNT"), os.getenv("STUDIO_ONE_CLIP_TABLE")) != (ACCOUNT, TABLE):
            raise ValueError()
    except ValueError:
        raise Blocked("Exact Studio scope and storage are required") from None
    keys = ("global:fal", "project:" + project_id, duration_key(project_id))
    names = ("ceilingCents", "ceilingCents", "ceilingSeconds")
    counters = (("reservedCents", "spentCents"), ("reservedCents", "spentCents"),
                ("reservedSeconds", "usedSeconds"))
    requested = (None, args.studio_project_cents, args.studio_project_seconds)

    def valid(value):
        return type(value) is int and 0 <= value <= 2**31 - 1

    def read():
        rows = tuple(load(table, key) for key in keys)
        for i, (row, key, name, fields) in enumerate(zip(rows, keys, names, counters)):
            vals = tuple(row.get(k) for k in (name, *fields))
            tag = row.metadata.get("etag")
            if (row.get("RowKey") != key or row.get("PartitionKey") != PARTITION
                    or type(tag) is not str or not tag.strip() or tag.strip() == "*"
                    or (i < 2 and row.get("currency") != "USD")
                    or not all(valid(value) for value in vals)
                    or sum(vals[1:]) > vals[0]):
                raise Blocked("Existing Studio limit is inconsistent")
        return rows

    before = read()
    old = tuple(row[name] for row, name in zip(before, names))
    final = tuple(prior if new is None else new for prior, new in zip(old, requested))
    for row, fields, limit in zip(before, counters, final):
        if not valid(limit) or limit < sum(row[k] for k in fields):
            raise Blocked("Limit cannot undercut reserved or used capacity")
    print(json.dumps({"current": old, "proposed": final, "fields": ["global_cents", "project_cents", "project_seconds"]}))
    if not args.execute_writes:
        return EXIT_OK
    if args.studio_expect != ":".join(map(str, old)) or all(v is None for v in requested):
        raise Blocked("Exact current Studio limits and requested changes required")
    if old == final:
        print("PASS: already at requested limits; nothing written")
        return EXIT_OK
    op = str(uuid4())
    marker = audit("studio_owner_limits_changed", op_id=op, actorId=actor.user_id, projectId=project_id,
                   oldLimits=":".join(map(str, old)), newLimits=":".join(map(str, final)))
    # Update only the project rows in one ETag-conditional batch. The
    # existing global budget approval path remains unchanged.
    try:
        commit(table, [replace(row, **{name: limit}) for row, name, limit in zip(before[1:], names[1:], final[1:])]
               + [create(marker)], op_id=op)
    except FinanceDenied:
        # May have committed. Only the exact audit record and readback can prove it.
        pass
    try:
        observed = read()
        saved = load(table, marker["RowKey"])
        expected_rows = [{**dict(row), name: limit} for row, name, limit in zip(before, names, final)]
        if [dict(row) for row in observed] != expected_rows or any(saved.get(k) != v for k, v in marker.items()):
            raise ValueError()
    except Exception:
        print("HOLD: change not verified; check current limits before any retry")
        return EXIT_HOLD
    print("PASS: new limits and unchanged counters verified")
    return EXIT_OK


def single_writer_lock(path=None):
    """Exclusive, non-blocking lock so only one budget CLI run provisions at a time on this host."""
    path = path or os.path.join(tempfile.gettempdir(), "r3-budget-limit-cli.lock")
    handle = open(path, "a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise Blocked("Another budget CLI run holds the provisioning lock") from None
    return handle


def main(argv=None, *, prompt=None, stdin=None, table_factory=None, lock_path=None):
    parser = argparse.ArgumentParser(description="BLOCKER7 pilot budget limits; check by default")
    parser.add_argument("--admin-policy", required=True, help="Local trusted finance policy JSON")
    parser.add_argument("--project-id", required=True, help="Active pilot project UUID")
    parser.add_argument("--execute-writes", action="store_true",
                        help="Create missing limits (never overwrites)")
    parser.add_argument("--studio-duration", action="store_true",
                        help="Check or create only the local Studio five-second cap")
    parser.add_argument("--studio-limits", action="store_true",
                        help="Review limits or adjust the existing local Studio project limits")
    parser.add_argument("--studio-project-cents", type=int)
    parser.add_argument("--studio-project-seconds", type=int)
    parser.add_argument("--studio-expect", help="Current global_cents:project_cents:project_seconds")
    parser.add_argument("--token-stdin", action="store_true",
                        help="Read the access token from piped stdin instead of the prompt")
    args = parser.parse_args(argv)
    if ((args.studio_duration and args.studio_limits)
            or (not args.studio_limits and any(v is not None for v in (
                args.studio_project_cents,
                args.studio_project_seconds, args.studio_expect)))):
        parser.error("Studio limit options require --studio-limits")
    try:
        token = read_token(args.token_stdin, stdin or sys.stdin, prompt or getpass.getpass)
        if table_factory is None:
            from azure.data.tables import TableServiceClient
            from azure.identity import DefaultAzureCredential
            table = TableServiceClient(
                endpoint=f"https://{ACCOUNT}.table.core.windows.net",
                credential=DefaultAzureCredential(exclude_interactive_browser_credential=True),
            ).get_table_client(TABLE)
        else:
            table = table_factory()
        lock = single_writer_lock(lock_path) if args.execute_writes else None
        try:
            return run(args, token=token, table=table)
        finally:
            if lock:
                lock.close()
    except Blocked as exc:
        print("BLOCKED: %s; nothing written" % exc, file=sys.stderr)
        return EXIT_BLOCKED
    finally:
        token = None


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # fixed line; never echo tokens or raw service errors
        print(f"BLOCKED: {type(exc).__name__}; rerun the check", file=sys.stderr)
        sys.exit(EXIT_BLOCKED)
