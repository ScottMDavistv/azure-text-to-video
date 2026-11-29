"""Owner-run settlement for one one-clip job. Not part of the worker job.

Captures Fal's request record (with FAL_REQUESTS_KEY, Requests READ only) and
billing events (with FAL_BILLING_KEY, the Billing preset) for the job's durable
request ID. Both keys are read-only, distinct, and read only here. It then settles exactly
once through one_clip_receipts.settle_one_clip, the single settlement path.
Pending evidence leaves billing pending. Every live gate still applies, including
worker readiness, which stays hard-blocked in this candidate.

The two read-only keys are never stored. With --enable-settlement the tool asks for
them (hidden input), or reads exactly two lines from piped stdin with --keys-stdin. It
holds them only in this process for this one run and removes them on exit. It refuses
to run if either key, or the render key FAL_KEY, is already in the environment, so they
never live in a shell. They are never printed.
"""
import getpass
import json
import os
import re
import sys
import warnings
from datetime import datetime, timezone
from uuid import UUID

EXIT_OK, EXIT_HELD, EXIT_USAGE = 0, 78, 64
KEY_ENV = ('FAL_BILLING_KEY', 'FAL_REQUESTS_KEY')
MAX_KEY_CHARS = 512


class KeyEntryError(ValueError):
    """Fixed, non-secret reason."""


def read_keys(*, use_stdin=False, stdin=None, prompt=None):
    """(billing_key, requests_key) from a hidden prompt or two piped lines; never from env."""
    if any(os.environ.get(name) for name in KEY_ENV + ('FAL_KEY',)):
        raise KeyEntryError('Fal keys must not be set in the environment; this tool asks for the two read-only keys')
    if use_stdin:
        stdin = stdin or sys.stdin
        if stdin.isatty():
            raise KeyEntryError('--keys-stdin needs piped input')
        keys = [stdin.readline(MAX_KEY_CHARS + 2).strip() for _ in range(2)]
    else:
        prompt = prompt or getpass.getpass
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('error', getpass.GetPassWarning)
                keys = [prompt('Fal BILLING read key (vr-r3-billing-read), hidden: ').strip(),
                        prompt('Fal REQUESTS read key (vr-r3-requests-read), hidden: ').strip()]
        except getpass.GetPassWarning:
            raise KeyEntryError('hidden input is unavailable on this terminal; use --keys-stdin') from None
    for key in keys:
        if not key or len(key) > MAX_KEY_CHARS or re.search(r'\s', key) or not re.fullmatch(r'[^:]+:.+', key):
            raise KeyEntryError('each key must be one key_id:secret value')
    if keys[0] == keys[1]:
        raise KeyEntryError('the two read-only keys must differ')
    return keys[0], keys[1]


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
        if deps is None:
            return {'status': 'held', 'reason': 'read keys not supplied'}   # keys come only via main()
        d = deps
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


def production_deps(billing_key, requests_key):
    """Keys come from read_keys(); they are placed in THIS process's environment only so the
    unchanged settlement readiness gate can check them, and main() removes them on exit."""
    import requests
    from one_clip_pilot_cli import membership_authorizer
    from storage import PrivateOneClipWriter, get_blob_container_client, get_jobs_table_client
    key, requests_key = (billing_key or '').strip(), (requests_key or '').strip()
    if not key or not requests_key or key == requests_key:
        raise RuntimeError('Two distinct Fal read keys required')
    os.environ['FAL_BILLING_KEY'], os.environ['FAL_REQUESTS_KEY'] = key, requests_key
    session = requests.Session()
    session.trust_env = False
    jobs = get_jobs_table_client()
    return {'jobs_table': jobs, 'finance_table': jobs, 'submission_table': jobs, 'session': session,
            'billing_key': key, 'requests_key': requests_key, 'authorize_job': membership_authorizer(jobs),
            'artifact_writer': PrivateOneClipWriter(get_blob_container_client())}


def main(argv=None, *, stdin=None, prompt=None, deps_factory=None):
    from one_clip_pilot_cli import FixedParser
    parser = FixedParser(add_help=False)
    parser.add_argument('--job-id')
    parser.add_argument('--project-id')
    parser.add_argument('--owner-id')
    parser.add_argument('--enable-settlement', action='store_true')
    parser.add_argument('--keys-stdin', action='store_true')
    args = parser.parse_args(argv)
    try:
        ids = [v for v in (args.job_id, args.project_id, args.owner_id) if str(UUID(v)) == v]
        if len(ids) != 3:
            raise ValueError()
    except (TypeError, ValueError, AttributeError):
        print(json.dumps({'status': 'held', 'reason': 'job, project and owner IDs required'}))
        return EXIT_USAGE
    if args.enable_settlement is not True:
        result = settle(*ids, enable_settlement=False)
    else:
        try:
            billing, requests_key = read_keys(use_stdin=args.keys_stdin, stdin=stdin, prompt=prompt)
        except KeyEntryError as exc:
            print(json.dumps({'status': 'held', 'reason': str(exc)}))
            return EXIT_HELD
        try:
            result = settle(*ids, enable_settlement=True,
                            deps=deps_factory(billing, requests_key) if deps_factory else production_deps(billing, requests_key))
        finally:
            billing = requests_key = None
            for name in KEY_ENV:
                os.environ.pop(name, None)
    print(json.dumps(result, sort_keys=True))
    return EXIT_OK if result['status'] == 'completed' else EXIT_HELD


if __name__ == '__main__':
    sys.exit(main())
