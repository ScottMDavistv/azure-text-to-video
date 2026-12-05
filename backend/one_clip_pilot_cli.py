"""Manual one-clip pilot entry point for a manually started Container Apps Job.

Default (and `--check`) makes no network call. `--run` processes exactly one named
job and exits; it never picks a job from a queue and never resubmits. After the
single POST it polls the same stored request with GET only, at most every
POLL_INTERVAL seconds until POLL_BUDGET seconds, then exits pending if unfinished.
Every live gate stays in force: both opt-in flags, the explicit --enable-paid-run
argument, and worker readiness, which remains hard-blocked in this candidate
(durable_cost_enforcement is False), so no real run can start.

The historical lane uses its existing FAL_KEY reference. The dedicated Studio
lane fetches its exact version into memory using its render identity.
Neither path logs or accepts the key as an argument.
"""
import argparse
from contextlib import contextmanager, nullcontext
import json
import os
import sys
from uuid import UUID

from project_access import membership_authorizer

EXIT_OK, EXIT_HELD, EXIT_USAGE = 0, 78, 64
POLL_INTERVAL, POLL_BUDGET = 10, 900
STATUSES = {'awaiting_private_validation', 'provider_pending', 'awaiting_verified_charge', 'completed'}


def canonical(value):
    if str(UUID(value)) != value:
        raise ValueError('noncanonical')
    return value


def check():
    from worker_readiness import one_clip_readiness
    status = one_clip_readiness('worker')
    return {'service': 'one-clip-pilot', 'ready_for_live_execution': status['ready_for_live_execution'],
            'readiness_checks': status['checks'],
            'one_clip_enabled': os.getenv('ENABLE_FAL_ONE_CLIP') == 'true',
            'paid_worker_enabled': os.getenv('ENABLE_PAID_FAL_WORKER') == 'true'}


def run(job_id, project_id, owner_id, *, enable_paid_run, deps=None,
        clock=None, sleep=None, interval=POLL_INTERVAL, budget=POLL_BUDGET):
    """One run for one job. deps/clock/sleep are injected by tests.

    Every pass re-runs the full admission checks. Only the first pass can POST;
    once the request ID is durable, later passes are GET-only by construction.
    """
    import time
    from budgeted_worker_service import process_one_clip_job
    from fal_one_clip import OneClipHeld
    if enable_paid_run is not True:
        return {'status': 'held', 'reason': 'paid run not enabled'}
    if os.getenv("ENABLE_LOCAL_STUDIO_ONE_CLIP") == "true":
        from studio_one_clip import approved_cents, approved_job, require_storage
        if not approved_job(job_id, project_id, owner_id):
            return {'status': 'held', 'reason': 'exact Studio job approval required'}
        try:
            approved_cents()
            require_storage()
        except ValueError:
            return {'status': 'held', 'reason': 'Studio storage is not configured'}
    clock, sleep = clock or time.monotonic, sleep or time.sleep
    if not (type(interval) in (int, float) and type(budget) in (int, float) and 0 < interval <= budget <= 900):
        return {'status': 'held', 'reason': 'invalid polling bounds'}
    try:
        vault = "ENABLE_STUDIO_VAULT_RENDER" in os.environ
        if vault and (os.getenv("ENABLE_STUDIO_VAULT_RENDER") != "true"
                      or os.getenv("ENABLE_LOCAL_STUDIO_ONE_CLIP") != "true"):
            return {'status': 'held', 'reason': 'dedicated Studio render scope required'}
        dependencies = (nullcontext(deps) if deps is not None else
                        vault_dependencies() if vault else nullcontext(production_deps()))
        with dependencies as d:
            deadline = clock() + budget
            while True:
                # Every pass, including the first, starts only inside the budget.
                if clock() > deadline:
                    return {'status': 'provider_pending'}
                result = process_one_clip_job(enabled=True, job_id=job_id, project_id=project_id,
                                              owner_id=owner_id, jobs_table=d['jobs_table'],
                                              finance_table=d['finance_table'],
                                              submission_table=d['submission_table'], client=d['client'],
                                              authorize_job=d['authorize_job'],
                                              artifact_writer=d['artifact_writer'],
                                              media_session=d.get('media_session'),
                                              remaining=lambda: deadline - clock())
                if result.get('status') != 'provider_pending':
                    break
                remaining = deadline - clock()
                if remaining < interval:
                    break
                sleep(min(interval, remaining))
                if clock() > deadline:  # sleep overran: no further status GET
                    break
    except OneClipHeld:
        return {'status': 'held', 'reason': 'reconcile existing evidence'}
    except Exception:
        return {'status': 'held', 'reason': 'unexpected failure'}
    status = result.get('status')
    return {'status': status if status in STATUSES else 'held'}


def production_deps():
    """Managed-identity storage clients and the fixed one-clip REST client."""
    from fal_provider import FalQueueClient, ONE_CLIP_MODEL
    from storage import PrivateOneClipWriter, get_blob_container_client, get_jobs_table_client
    from provider_credentials import get_provider_credential
    jobs = get_jobs_table_client()
    key = get_provider_credential('fal')
    if not key:
        raise RuntimeError('Fal credential unavailable')
    return {'jobs_table': jobs, 'finance_table': jobs, 'submission_table': jobs,
            'client': FalQueueClient(model_id=ONE_CLIP_MODEL, api_key=key, one_clip=True, timeout=30),
            'authorize_job': membership_authorizer(jobs),
            'artifact_writer': PrivateOneClipWriter(get_blob_container_client())}


@contextmanager
def vault_dependencies():
    import requests
    from azure.data.tables import TableClient
    from azure.identity import ManagedIdentityCredential
    from azure.storage.blob import BlobServiceClient
    from fal_provider import FalQueueClient, ONE_CLIP_MODEL
    from storage import JOBS_TABLE, STORAGE_ACCOUNT, PrivateOneClipWriter
    from studio_one_clip import require_storage
    from studio_vault_credentials import read_render_key
    from worker_readiness import one_clip_readiness, require_one_clip_readiness

    container = require_storage()
    checks = one_clip_readiness("worker")["checks"]
    if ("studio_vault_render_only" not in checks
            or any(ok is not True for name, ok in checks.items() if name != "fal_credential_present")):
        raise ValueError("Dedicated Studio render not ready")
    key = read_render_key()
    require_one_clip_readiness("worker", vault_key=key)
    # The credential reader validated this identity as the dedicated render identity.
    client_id = os.environ["AZURE_CLIENT_ID"]
    with ManagedIdentityCredential(client_id=client_id) as credential, requests.Session() as session:
        session.trust_env = False
        with TableClient(endpoint=f"https://{STORAGE_ACCOUNT}.table.core.windows.net",
                         table_name=JOBS_TABLE, credential=credential) as jobs:
            with BlobServiceClient(account_url=f"https://{STORAGE_ACCOUNT}.blob.core.windows.net",
                                   credential=credential, permit_redirects=False) as blobs:
                yield {'jobs_table': jobs, 'finance_table': jobs, 'submission_table': jobs,
                       'client': FalQueueClient(model_id=ONE_CLIP_MODEL, api_key=key, session=session, one_clip=True),
                       'authorize_job': membership_authorizer(jobs),
                       'artifact_writer': PrivateOneClipWriter(blobs.get_container_client(container))}


class FixedParser(argparse.ArgumentParser):
    """Argument errors print a fixed line; nothing the caller typed is echoed."""

    def error(self, message):
        print(json.dumps({'status': 'held', 'reason': 'invalid arguments'}))
        raise SystemExit(EXIT_USAGE)


def main(argv=None):
    parser = FixedParser(description='One-clip pilot (manual, single job)', add_help=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--run', action='store_true')
    parser.add_argument('--job-id')
    parser.add_argument('--project-id')
    parser.add_argument('--owner-id')
    parser.add_argument('--enable-paid-run', action='store_true')
    args = parser.parse_args(argv)
    if not args.run:          # default mode is --check
        print(json.dumps(check(), sort_keys=True))
        return EXIT_OK
    try:
        ids = [canonical(v) for v in (args.job_id, args.project_id, args.owner_id)]
    except (TypeError, ValueError, AttributeError):
        print(json.dumps({'status': 'held', 'reason': 'job, project and owner IDs required'}))
        return EXIT_USAGE
    if "ENABLE_STUDIO_VAULT_RENDER" in os.environ:
        from one_clip_output import _emit, _quiet, _receipt_fd
        receipt = _receipt_fd()
        if receipt is None:
            print('{"status":"held","reason":"output containment unavailable"}')
            return EXIT_HELD
        try:
            with _quiet():
                result = run(*ids, enable_paid_run=args.enable_paid_run)
        except Exception:
            result = {"status": "held", "reason": "unexpected failure"}
        _emit(json.dumps(result, sort_keys=True), receipt)
    else:
        result = run(*ids, enable_paid_run=args.enable_paid_run)
        print(json.dumps(result, sort_keys=True))
    return EXIT_OK if result['status'] != 'held' else EXIT_HELD


if __name__ == '__main__':
    sys.exit(main())
