"""Manual one-clip pilot entry point for a manually started Container Apps Job.

Default `--check` makes no network call. `--run` processes exactly one named job
once and exits; it never loops, never picks a job from a queue, never retries.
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
    from project_store import get_membership_role, get_project

    def authorize(job_id, project_id, owner_id):
        project = get_project(project_table, project_id)
        if project is None or project.status.value != 'active':
            return False
        role = get_membership_role(project_table, project_id, owner_id)
        return role is not None and Action.CREATE_JOB in PERMISSIONS.get(role, set())
    return authorize


def check():
    from worker_readiness import worker_readiness
    status = worker_readiness()
    return {'service': 'one-clip-pilot', 'ready_for_live_execution': status['ready_for_live_execution'],
            'one_clip_enabled': os.getenv('ENABLE_FAL_ONE_CLIP') == 'true',
            'paid_worker_enabled': os.getenv('ENABLE_PAID_FAL_WORKER') == 'true'}


def run(job_id, project_id, owner_id, *, enable_paid_run, deps=None):
    """One invocation for one job. deps is injected by tests; production builds its own."""
    from budgeted_worker_service import process_one_clip_job
    from fal_one_clip import OneClipHeld
    if enable_paid_run is not True:
        return {'status': 'held', 'reason': 'paid run not enabled'}
    try:
        d = deps if deps is not None else production_deps()
        result = process_one_clip_job(enabled=True, job_id=job_id, project_id=project_id, owner_id=owner_id,
                                      jobs_table=d['jobs_table'], finance_table=d['finance_table'],
                                      submission_table=d['submission_table'], client=d['client'],
                                      authorize_job=d['authorize_job'], artifact_writer=d['artifact_writer'],
                                      media_session=d.get('media_session'))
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


def main(argv=None):
    parser = argparse.ArgumentParser(description='One-clip pilot (manual, single job)')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--run', action='store_true')
    parser.add_argument('--job-id')
    parser.add_argument('--project-id')
    parser.add_argument('--owner-id')
    parser.add_argument('--enable-paid-run', action='store_true')
    args = parser.parse_args(argv)
    if args.check:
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
