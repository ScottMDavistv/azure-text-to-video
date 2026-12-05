"""Manual one-clip pilot entry point for a manually started Container Apps Job.

Default (and `--check`) makes no network call. `--run` processes exactly one named
job and exits; it never picks a job from a queue and never resubmits. After the
single POST it polls the same stored request with GET only, at most every
POLL_INTERVAL seconds until POLL_BUDGET seconds, then exits pending if unfinished.
Every live gate stays in force: both opt-in flags, the explicit --enable-paid-run
argument, and worker readiness, which remains hard-blocked in this candidate
(durable_cost_enforcement is False), so no real run can start.

The Fal key arrives only as FAL_KEY from a Key Vault secret reference on the job;
it is never logged, echoed or accepted as an argument. Output is one fixed line.
"""
import argparse
import json
import os
import sys
from uuid import UUID

EXIT_OK, EXIT_HELD, EXIT_USAGE = 0, 78, 64
POLL_INTERVAL, POLL_BUDGET = 10, 900
STATUSES = {'awaiting_private_validation', 'provider_pending', 'awaiting_verified_charge', 'completed'}


def canonical(value):
    if str(UUID(value)) != value:
        raise ValueError('noncanonical')
    return value


def membership_authorizer(project_table):
    """Current creator membership read from backend tables, never from input.

    The job row and the creator's membership exist only if the job was created
    through the authenticated project API; this check does not replace that.
    """
    from project_access import Action, PERMISSIONS
    from project_models import ProjectRole
    from project_store import get_membership_role, get_project

    def authorize(job_id, project_id, owner_id):
        project = get_project(project_table, project_id)
        if project is None or project.status.value != 'active':
            return False
        role = get_membership_role(project_table, project_id, owner_id)
        # The paid pilot is owner-only at intake; the worker re-checks the same role.
        return role == ProjectRole.OWNER and Action.REQUEST_BUDGET in PERMISSIONS.get(role, set())
    return authorize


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
        d = deps if deps is not None else production_deps()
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
    result = run(*ids, enable_paid_run=args.enable_paid_run)
    print(json.dumps(result, sort_keys=True))
    return EXIT_OK if result['status'] != 'held' else EXIT_HELD


if __name__ == '__main__':
    sys.exit(main())
