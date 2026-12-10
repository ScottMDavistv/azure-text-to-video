"""Dedicated, default-off Studio settlement worker. Never submits renders."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
import time

from azure.core.exceptions import ResourceNotFoundError
from fal_one_clip import authorized_job
from one_clip_receipts import require_window
from one_clip_settle_cli import settle
from studio_one_clip import approved_job, canonical, require_storage, submitted_intent
from studio_settlement_attempt import run_once
from studio_settlement_records import MANUAL_PARTITION, PARTITION
from studio_settlement_status import manual_authorized
from studio_vault_credentials import read_settlement_keys
from worker_readiness import paid_off_violations
import hosted_studio_one_clip as hosted


def _now():
    return datetime.now(timezone.utc)


@contextmanager
def _production_clients():
    import requests
    from azure.identity import ManagedIdentityCredential
    from azure.storage.blob import BlobServiceClient
    from deadline_send import guarded_table_client
    from project_access import membership_authorizer
    from storage import JOBS_TABLE, STORAGE_ACCOUNT, PrivateOneClipWriter

    client_id = os.environ["STUDIO_FAL_SETTLEMENT_CLIENT_ID"]
    other_id = os.environ["STUDIO_FAL_RENDER_CLIENT_ID"]
    if (not canonical(client_id) or not canonical(other_id) or client_id == other_id
            or os.getenv("AZURE_CLIENT_ID") != client_id):
        raise ValueError("Dedicated settlement identity required")
    container = require_storage()
    with ManagedIdentityCredential(client_id=client_id) as credential, requests.Session() as session:
        session.trust_env = False
        with guarded_table_client(endpoint=f"https://{STORAGE_ACCOUNT}.table.core.windows.net",
                                  table_name=JOBS_TABLE, credential=credential) as table:
            with BlobServiceClient(account_url=f"https://{STORAGE_ACCOUNT}.blob.core.windows.net",
                                   credential=credential, retry_total=0,
                                   permit_redirects=False) as blobs:
                writer = PrivateOneClipWriter(blobs.get_container_client(container))
                authorize = membership_authorizer(table)
                yield table, writer, session, authorize


import job_timeline as timeline


def _execute(job_id, project_id, owner_id, not_after, *, manual=False, clients=_production_clients,
            key_reader=read_settlement_keys, settle_job=settle, clock=_now):
    if type(manual) is not bool:
        return "disabled"
    switch = "ENABLE_STUDIO_ADMIN_SETTLEMENT" if manual else "ENABLE_STUDIO_AUTO_SETTLEMENT"
    if (os.getenv(switch) != "true"
            or os.getenv("ENABLE_ONE_CLIP_SETTLEMENT") != "true" or paid_off_violations()
            or not all(canonical(v) for v in (job_id, project_id, owner_id))
            or not approved_job(job_id, project_id, owner_id)):
        return "disabled"
    try:
        now = clock()
        if (not isinstance(not_after, datetime) or not_after.utcoffset() != timedelta(0)
                or not_after > now + timedelta(hours=1) or not hosted.settlement_cutoff_matches(not_after)):
            return "not_ready"
        require_window(not_after, clock)
        container = require_storage()
        with clients() as (table, writer, session, member):
            def authorize(jid, pid, oid):
                return ((jid, pid, oid) == (job_id, project_id, owner_id)
                        and approved_job(jid, pid, oid) and member(jid, pid, oid) is True)

            job = authorized_job(table, job_id, project_id, owner_id, authorize)
            if not hosted.subprocess_row_allowed(job, "settlement"):
                return "not_ready"
            try:
                table.get_entity(MANUAL_PARTITION if manual else PARTITION, job_id)
            except ResourceNotFoundError:
                pass
            else:
                # Create-only still arbitrates concurrent workers that see absence.
                return "already_claimed"

            def verify(jid, pid, oid, pin):
                require_window(not_after, clock)
                fresh = authorized_job(table, jid, pid, oid, authorize)
                if not hosted.subprocess_row_allowed(fresh, "settlement"):
                    return False
                intent = submitted_intent(table, fresh)
                return (writer.container.container_name == container
                        and (not manual or manual_authorized(table, fresh, clock(), lambda actor: actor == oid))
                        and fresh["status"] == "processing"
                        and fresh["billingStatus"] == "awaiting_verified_charge"
                        and fresh["artifactSha256"] == pin["sha256"]
                        and type(fresh["artifactBytes"]) is int and fresh["artifactBytes"] == pin["bytes"]
                        and intent["providerRequestId"] == pin["request_id"]
                        and writer.verify(jid, pin, duration_s=fresh["durationSeconds"]) == fresh["blobName"])

            def check(jid, pid, oid, pin):
                try:
                    if not verify(jid, pid, oid, pin):
                        return {"status": "held", "ledger": "not_written"}
                    require_window(not_after, clock)
                    billing, requests_key = key_reader()
                    require_window(not_after, clock)
                except Exception:
                    return {"status": "held", "ledger": "not_written"}
                return settle_job(jid, pid, oid, enable_settlement=True, deps={
                    "jobs_table": table, "finance_table": table, "submission_table": table,
                    "authorize_job": authorize, "artifact_writer": writer, "session": session,
                    "billing_key": billing, "requests_key": requests_key, "studio": True,
                    "pilot": {"job_id": jid, "project_id": pid, "owner_id": oid, **pin},
                    "not_after": not_after, "clock": clock,
                })

            return run_once(enabled=True, table=table, job=job, verify_artifact=verify, check=check, clock=clock,
                            manual=manual)
    except Exception:
        return "not_ready"


def execute(job_id, project_id, owner_id, not_after, *, manual=False, clients=_production_clients,
            key_reader=read_settlement_keys, settle_job=settle, clock=_now):
    with timeline.worker_attempt(_SETTLEMENT_CHANNEL.get(), "settlement", job_id):
        timeline.mark("settlement", "started")
        result = _execute(job_id, project_id, owner_id, not_after, manual=manual, clients=clients,
                          key_reader=key_reader, settle_job=settle_job, clock=clock)
        if result == "settled":
            timeline.mark("settlement", "settled")
            timeline.mark("job", "completed")
        elif result in {"outcome_unconfirmed", "claim_unconfirmed"}:
            timeline.mark("settlement", "unknown", reason="outcome_unconfirmed")
        else:
            reason = "already_claimed" if result == "already_claimed" else "worker_hold"
            timeline.mark("settlement", "held", reason=reason)
        return result


from contextvars import ContextVar
_SETTLEMENT_CHANNEL = ContextVar("settlement_timeline_channel", default=None)


def scan_approved(not_after, *, run=execute):
    """Single scheduled tick, restricted to the configured approved Studio job."""
    ids = tuple(os.getenv(key) for key in (
        "STUDIO_ONE_CLIP_APPROVED_JOB_ID", "STUDIO_ONE_CLIP_PROJECT_ID", "STUDIO_ONE_CLIP_OWNER_ID"))
    if not all(canonical(value) for value in ids):
        return "not_ready"
    auto = run(*ids, not_after)
    # Admin work only follows a previous attempt. execute() rechecks the exact
    # request and definitive no-write evidence before taking the separate claim.
    if auto not in ("already_claimed", "disabled"):
        return auto
    manual = run(*ids, not_after, manual=True)
    return auto if manual in ("not_ready", "disabled") else manual


def watch_approved(not_after, *, scan=scan_approved, clock=_now, sleep=time.sleep):
    """Poll the one approved job in a separately approved, bounded worker window."""
    if (os.getenv("ENABLE_STUDIO_AUTO_SETTLEMENT") != "true"
            or os.getenv("ENABLE_ONE_CLIP_SETTLEMENT") != "true" or paid_off_violations()
            or not isinstance(not_after, datetime) or not_after.utcoffset() != timedelta(0)
            or not_after > clock() + timedelta(hours=1)):
        return "disabled"
    # Keep the watcher bounded even if its wall clock stops or moves backward.
    for tick in range(120):
        try:
            require_window(not_after, clock)
        except Exception:
            return "window_closed"
        result = scan(not_after)
        if result in ("settled", "outcome_unconfirmed", "claim_unconfirmed", "disabled"):
            return result
        if tick < 119:
            sleep(30)
    return "window_closed"


def main(argv=None):
    try:
        parser = argparse.ArgumentParser(exit_on_error=False, add_help=False)
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--run-once", action="store_true")
        mode.add_argument("--admin-request", action="store_true")
        mode.add_argument("--scan-approved", action="store_true")
        mode.add_argument("--watch-approved", action="store_true")
        for opt in ("job-id", "project-id", "owner-id", "not-after"):
            parser.add_argument("--" + opt)
        args, extra = parser.parse_known_args(argv)
        ids = (args.job_id, args.project_id, args.owner_id)
        approved = args.scan_approved or args.watch_approved
        run = args.run_once or args.admin_request or approved
        if (extra or (approved and (any(ids) or not args.not_after))
                or ((args.run_once or args.admin_request) and not all((*ids, args.not_after)))
                or (not run and any((*ids, args.not_after)))):
            return _report("not_ready")
        if not run:
            return _report("inspection_only")
        cutoff = datetime.fromisoformat(args.not_after)
        # Existing reviewed console containment boundary; never emit Azure/Fal
        # library diagnostics even on an exception or pipe error.
        from one_clip_output import _emit, _quiet, _receipt_fd
        receipt = _receipt_fd()
        if receipt is None:
            return _report("not_ready")
        try:
            with timeline.worker_channel() as channel, _quiet():
                token = _SETTLEMENT_CHANNEL.set(channel)
                try:
                    if args.watch_approved:
                        status = watch_approved(cutoff)
                    elif args.scan_approved:
                        status = scan_approved(cutoff)
                    else:
                        status = execute(*ids, cutoff, manual=args.admin_request)
                finally:
                    _SETTLEMENT_CHANNEL.reset(token)
        except Exception:
            status = "not_ready"
        _emit(json.dumps({"status": status}), receipt)
        return _exit(status)
    except Exception:
        status = "not_ready"
    return _report(status)


def _report(status):
    print(json.dumps({"status": status}))
    return _exit(status)


def _exit(status):
    return 0 if status in ("settled", "inspection_only", "already_claimed") else 78


if __name__ == "__main__":
    raise SystemExit(main())
