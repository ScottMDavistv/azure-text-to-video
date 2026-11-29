"""Owner-run settlement for one one-clip job. Not part of the worker job.

Captures Fal's request record (with FAL_REQUESTS_KEY, Requests READ only) and
billing events (with FAL_BILLING_KEY, the Billing preset) for the job's durable
request ID. Both keys are read-only, distinct, and read only here. It then settles exactly
once through one_clip_receipts.settle_one_clip, the single settlement path.
Pending evidence leaves billing pending. Every live gate still applies, including
worker readiness, which stays hard-blocked in this candidate.
"""
import json
import os
import sys
from datetime import datetime, timezone
from uuid import UUID

EXIT_OK, EXIT_HELD, EXIT_USAGE = 0, 78, 64


def captures_for(*, job_id, submission_table, session, billing_key, requests_key):
    from fal_billing_capture import capture
    from fal_capture_envelope import utc
    from fal_settlement_evidence import canonical_queries
    from provider_submission_ledger import read_intent

    def take():
        intent = read_intent(submission_table, job_id)
        request_url, billing_url = canonical_queries(intent.get('providerRequestId'), utc(intent.get('createdAt')))
        return (capture(kind='fal_request_record', base_url=request_url, items_key='items',
                        session=session, read_key=requests_key),
                capture(kind='fal_billing_events', base_url=billing_url, items_key='billing_events',
                        session=session, read_key=billing_key))
    return take


def settle(job_id, project_id, owner_id, *, enable_settlement, deps=None):
    from fal_one_clip import OneClipHeld
    from one_clip_billing_source import CapturedBillingSource
    from one_clip_receipts import settle_one_clip
    if enable_settlement is not True:
        return {'status': 'held', 'reason': 'settlement not enabled'}
    try:
        d = deps if deps is not None else production_deps()
        source = CapturedBillingSource(
            job_id=job_id, project_id=project_id, submission_table=d['submission_table'],
            finance_table=d['finance_table'],
            captures=captures_for(job_id=job_id, submission_table=d['submission_table'],
                                  session=d['session'], billing_key=d['billing_key'],
                                  requests_key=d['requests_key']),
            clock=d.get('clock') or (lambda: datetime.now(timezone.utc)))
        result = settle_one_clip(enabled=True, job_id=job_id, project_id=project_id, owner_id=owner_id,
                                 jobs_table=d['jobs_table'], finance_table=d['finance_table'],
                                 submission_table=d['submission_table'], authorize_job=d['authorize_job'],
                                 artifact_writer=d['artifact_writer'], source=source)
    except OneClipHeld:
        return {'status': 'held', 'reason': 'billing pending or held'}
    except Exception:
        return {'status': 'held', 'reason': 'unexpected failure'}
    return {'status': 'completed' if result.get('status') == 'completed' else 'held',
            'replayed': result.get('replayed') is True}


def production_deps():
    import requests
    from one_clip_pilot_cli import membership_authorizer
    from storage import PrivateOneClipWriter, get_blob_container_client, get_jobs_table_client
    key = os.getenv('FAL_BILLING_KEY', '').strip()
    requests_key = os.getenv('FAL_REQUESTS_KEY', '').strip()
    if not key or not requests_key or key == requests_key:
        raise RuntimeError('Two distinct Fal read keys required')
    session = requests.Session()
    session.trust_env = False
    jobs = get_jobs_table_client()
    return {'jobs_table': jobs, 'finance_table': jobs, 'submission_table': jobs, 'session': session,
            'billing_key': key, 'requests_key': requests_key, 'authorize_job': membership_authorizer(jobs),
            'artifact_writer': PrivateOneClipWriter(get_blob_container_client())}


def main(argv=None):
    from one_clip_pilot_cli import FixedParser
    parser = FixedParser(add_help=False)
    parser.add_argument('--job-id')
    parser.add_argument('--project-id')
    parser.add_argument('--owner-id')
    parser.add_argument('--enable-settlement', action='store_true')
    args = parser.parse_args(argv)
    try:
        ids = [v for v in (args.job_id, args.project_id, args.owner_id) if str(UUID(v)) == v]
        if len(ids) != 3:
            raise ValueError()
    except (TypeError, ValueError, AttributeError):
        print(json.dumps({'status': 'held', 'reason': 'job, project and owner IDs required'}))
        return EXIT_USAGE
    result = settle(*ids, enable_settlement=args.enable_settlement)
    print(json.dumps(result, sort_keys=True))
    return EXIT_OK if result['status'] == 'completed' else EXIT_HELD


if __name__ == '__main__':
    sys.exit(main())
