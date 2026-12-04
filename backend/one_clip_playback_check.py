"""A12: owner playback check of the settled A10 pilot clip. READ-ONLY.

Runs only inside the A12 window (0026), on the read-only "R4 B7 pilot blob reader" grant, signed in as
the approved owner. It proves, from fresh reads of the live records:
  job         the finalized job row: completed / settled, the pinned blob name, sha256 and size;
  intent      the provider submission: submitted, bound to the pinned Fal request;
  settlement  the actual settlement receipt: reservation settled, same request, a receipt key, an
              actual charge in whole cents within the reserved amount;
  artifact    the private container reports no public access; the stored bytes download, hash to the
              pin and validate as the one clip (ffprobe), i.e. the owner can play it;
  anonymous   an unauthenticated GET of the same blob URL is refused (no bytes are read).
Every check reports pass / fail / unverified. The result is PASS only if all five pass; a check that
could not be completed is UNVERIFIED, never PASS. Nothing is written: the storage clients are wrapped
so that only the read calls listed below exist.
"""
import re
from datetime import datetime

from one_clip_collect import PILOT
from fal_settlement_evidence import PILOT_CENTS, PILOT_EVENT, PILOT_EVENT_SHA256

# A12 (0026 round, D99): the settlement 0025 made is pinned exactly. The receipt ID is the one the
# evaluator derives from the pinned Fal event (fal-billing-v1:<request>:<first 32 hex of its SHA-256>),
# and the charge is the event's 50 cents. A12 passes only for that settlement.
PILOT_RECEIPT_ID = 'fal-billing-v1:' + PILOT_EVENT['request_id'] + ':' + PILOT_EVENT_SHA256[:32]
# ChatGPT live-evidence review (Medium): A12 also binds the provider-request guard row and the single
# verified_receipt_settled audit row, and attributes the ledger write to the D99 run: the audit row, the
# reservation's settledAt and the receipt row are all stamped inside that run's window (evidence folder
# a20-settle-20261204-182321-b3aebfc5, started 18:23:21Z; its reader grant was closed 18:24:42Z).
PILOT_SETTLED_WINDOW = ('2026-12-04T18:23:21+00:00', '2026-12-04T18:24:42+00:00')
PILOT_SETTLEMENT = {'receipt_id': PILOT_RECEIPT_ID, 'cents': PILOT_CENTS, 'settled_window': PILOT_SETTLED_WINDOW}
from one_clip_collect_cli import OWNER_COLLECT_TARGET

# Review 7: a status alone proves nothing. Round 9 (L-21): only Azure's own denial answers for an
# unauthenticated read count, as exact (status, x-ms-error-code) pairs -- e.g. 409/ResourceNotFound does not.
DENIAL_PAIRS = frozenset({
    (404, 'ResourceNotFound'), (404, 'BlobNotFound'), (404, 'ContainerNotFound'),
    (409, 'PublicAccessNotPermitted'),
    (401, 'NoAuthenticationInformation'),
    (403, 'AuthenticationFailed'), (403, 'AuthorizationFailure'),
})
ANONYMOUS_DENIED = tuple(sorted({status for status, _ in DENIAL_PAIRS}))
DENIAL_CODES = frozenset(code for _, code in DENIAL_PAIRS)
PROOF_SCOPE = ('owner download, sha256 and one-clip media validation of the stored copy; '
               'not playback through the product')


class ReadOnlyViolation(RuntimeError):
    pass


class _ReadOnlyTable:
    def __init__(self, table):
        self._t = table

    def get_entity(self, partition_key, row_key, **kw):
        return self._t.get_entity(partition_key=partition_key, row_key=row_key, **kw)

    def query_entities(self, query_filter, **kw):      # a read; used only for the settlement audit row
        return self._t.query_entities(query_filter=query_filter, **kw)

    def __getattr__(self, name):
        raise ReadOnlyViolation('table call %s is not allowed in the playback check' % name)


class _ReadOnlyBlob:
    def __init__(self, blob):
        self._b = blob

    def download_blob(self, **kw):
        return self._b.download_blob(**kw)

    def __getattr__(self, name):
        raise ReadOnlyViolation('blob call %s is not allowed in the playback check' % name)


class _ReadOnlyContainer:
    def __init__(self, container):
        self._c = container

    def get_container_properties(self, **kw):
        return self._c.get_container_properties(**kw)

    def get_blob_client(self, name):
        return _ReadOnlyBlob(self._c.get_blob_client(name))

    def __getattr__(self, name):
        raise ReadOnlyViolation('container call %s is not allowed in the playback check' % name)


def _result(name, state, detail):
    return {'check': name, 'state': state, 'detail': detail}


def _anonymous_get(url, timeout=20):
    """Review 7: headers only. urllib3 directly (requests reads a redirect body even with redirects off):
    no redirects, no retries, no proxies, no credentials; the body is never read. Returns (status,
    x-ms-error-code)."""
    import urllib3
    http = urllib3.PoolManager(retries=False, timeout=urllib3.Timeout(connect=timeout, read=timeout))
    response = http.request('GET', url, redirect=False, preload_content=False, retries=False)
    try:
        return response.status, response.headers.get('x-ms-error-code')
    finally:
        response.close()                          # never read the body (drops the connection)


def check_playback(*, jobs_table, container, finance_table=None, submission_table=None, pin=None, anonymous_get=_anonymous_get,
                   account=None):
    from finance_controls import load
    from provider_submission_ledger import read_intent
    from storage import PrivateOneClipWriter
    if pin is None:
        pin = dict(PILOT, **PILOT_SETTLEMENT)
    else:
        pin = dict(pin)
    account = account or OWNER_COLLECT_TARGET['account']
    job_id = pin['job_id']
    blob_name = 'renders/%s.mp4' % job_id
    table = _ReadOnlyTable(jobs_table)
    finance = _ReadOnlyTable(finance_table or jobs_table)          # production: all three are VideoJobs
    submissions = _ReadOnlyTable(submission_table or jobs_table)
    checks = []

    def run(name, fn):
        try:
            state, detail = fn()
        except ReadOnlyViolation:
            raise
        except Exception as exc:                  # could not complete: unverified, never pass
            state, detail = 'unverified', 'read failed: %s' % type(exc).__name__
        checks.append(_result(name, state, detail))

    def job():
        row = table.get_entity(partition_key='video', row_key=job_id)
        bad = [k for k, want in (('status', 'completed'), ('billingStatus', 'settled'), ('blobName', blob_name),
                                 ('artifactSha256', pin['sha256']), ('artifactBytes', pin['bytes']),
                                 ('projectId', pin['project_id']), ('createdBy', pin['owner_id']))
               if row.get(k) != want]
        return ('fail', 'differs: ' + ', '.join(bad)) if bad else ('pass', 'completed, settled, pinned blob')

    def intent():
        row = read_intent(submissions, job_id)
        if row.get('state') != 'submitted' or row.get('providerRequestId') != pin['request_id']:
            return 'fail', 'intent is not submitted for the pinned request'
        return 'pass', 'submitted, request %s' % pin['request_id']

    def settlement():
        res = load(finance, 'reservation:' + job_id)
        cents, reserved = res.get('actualCents'), res.get('reservedCents')
        problems = []
        if res.get('state') != 'settled':
            problems.append('state')
        if res.get('providerRequestId') != pin['request_id']:
            problems.append('providerRequestId')
        if res.get('projectId') != pin['project_id']:
            problems.append('projectId')
        if res.get('currency') != 'USD':
            problems.append('currency')
        key = res.get('receiptKey')
        if not isinstance(key, str) or not key:
            problems.append('receiptKey')
        if type(cents) is not int or cents < 0:
            problems.append('actualCents')
        elif type(reserved) is not int or cents > reserved:
            problems.append('actualCents not within reservedCents')
        if 'cents' in pin and cents != pin['cents']:
            problems.append('actualCents is not the pinned %d' % pin['cents'])
        if problems:
            return 'fail', 'differs: ' + ', '.join(problems)
        # Review 7: the durable receipt row itself, bound to this job, request and amount.
        from finance_controls import FinanceDenied
        try:
            receipt = load(finance, key)
        except FinanceDenied:
            return 'fail', 'receipt row %s not found' % key
        bad = [k for k, want in (('jobId', job_id), ('providerRequestId', pin['request_id']),
                                 ('actualCents', cents), ('provider', 'fal')) if receipt.get(k) != want]
        # Round 9 (L-25): the row must be the canonical one -- its key derives from the stored provider
        # receipt ID exactly as settlement derives it (finance_recovery.receipt_key).
        from finance_recovery import receipt_key
        try:
            canonical = receipt_key('fal', receipt.get('receiptId'))
        except FinanceDenied:
            canonical = None
        if canonical is None or canonical != key or receipt.get('RowKey', key) != key:
            bad.append('receiptId (key does not derive from the stored provider receipt ID)')
        if 'receipt_id' in pin and receipt.get('receiptId') != pin['receipt_id']:
            bad.append('receiptId is not the pinned settlement receipt')
        if bad:
            return 'fail', 'receipt row differs: ' + ', '.join(bad)
        # The provider-request guard row: one per Fal request, pointing at this receipt and job.
        from finance_controls import PARTITION
        from finance_recovery import provider_request_key
        try:
            guard = load(finance, provider_request_key('fal', pin['request_id']))
        except FinanceDenied:
            return 'fail', 'provider-request guard row not found'
        gbad = [k for k, want in (('jobId', job_id), ('providerRequestId', pin['request_id']), ('receiptKey', key),
                                  ('provider', 'fal')) if guard.get(k) != want]
        if gbad:
            return 'fail', 'provider-request guard row differs: ' + ', '.join(gbad)
        # The audit row written in the same atomic batch: exactly one for this receipt.
        if not re.fullmatch(r'receipt:[0-9a-f]{64}', key):
            return 'fail', 'receiptKey is not canonical'
        audits = list(finance.query_entities(query_filter="PartitionKey eq '%s' and eventType eq 'verified_receipt_settled' "
                                                          "and receiptKey eq '%s'" % (PARTITION, key)))
        if len(audits) != 1:
            return 'fail', 'expected exactly one verified_receipt_settled audit row, found %d' % len(audits)
        audit = audits[0]
        if audit.get('jobId') != job_id or audit.get('amountCents') != cents or not str(audit.get('RowKey', '')).startswith('audit:'):
            return 'fail', 'audit row differs from the settlement'
        if 'settled_window' in pin:
            lo, hi = (datetime.fromisoformat(x) for x in pin['settled_window'])
            for name, stamp in (('audit createdAt', audit.get('createdAt')), ('reservation settledAt', res.get('settledAt')),
                                ('receipt createdAt', receipt.get('createdAt')), ('guard createdAt', guard.get('createdAt'))):
                try:
                    at = datetime.fromisoformat(stamp)
                except (TypeError, ValueError):
                    return 'fail', '%s unreadable' % name
                if at.tzinfo is None or not lo <= at <= hi:
                    return 'fail', '%s %s is outside the D99 run window' % (name, stamp)
        exact = ' (the pinned receipt %s)' % pin['receipt_id'] if 'receipt_id' in pin else ''
        exact += '; guard and audit rows bound' + (' inside the D99 window' if 'settled_window' in pin else '')
        return 'pass', 'settled at %d cents USD; receipt row %s bound to this job and request%s' % (cents, key, exact)

    def artifact():
        writer = PrivateOneClipWriter(_ReadOnlyContainer(container))
        name = writer.verify(job_id, {'sha256': pin['sha256'], 'bytes': pin['bytes']})
        return 'pass', 'private container; %s downloads, hashes to the pin and validates' % name

    def anonymous():
        url = 'https://%s.blob.core.windows.net/%s/%s' % (account, container_name(container), blob_name)
        status, code = anonymous_get(url)
        if 200 <= status < 400:
            return 'fail', 'anonymous GET returned HTTP %s' % status
        if (status, code) in DENIAL_PAIRS:
            return 'pass', 'anonymous GET refused (HTTP %d %s)' % (status, code)
        return 'unverified', 'anonymous GET answered HTTP %s %s: not a recognized denial' % (status, code)

    for name, fn in (('job', job), ('intent', intent), ('settlement', settlement),
                     ('artifact', artifact), ('anonymous', anonymous)):
        run(name, fn)
    states = {c['state'] for c in checks}
    # Review 7, Q3: say exactly what was proven.
    overall = 'PASS' if states == {'pass'} else ('FAIL' if 'fail' in states else 'UNVERIFIED')
    # Round 9 (L-25, Q3): the affirmative "proves" statement only when earned; "scope" on every result.
    out = {'result': overall, 'job_id': job_id, 'checks': checks, 'writes': 0, 'scope': PROOF_SCOPE}
    if overall == 'PASS':
        out['proves'] = PROOF_SCOPE
    return out


def container_name(container):
    name = getattr(container, 'container_name', None)
    if name != 'oneclip-pilot':
        raise ValueError('not the pilot container')
    return name


EXIT_PASS, EXIT_NOT_PASS, EXIT_USAGE = 0, 78, 64


def production_clients():
    """Owner-bound, read-only: the same owner- and tenant-bound Azure CLI credential and exact targets
    as collect and settle (account sttextvideo1794671698, table VideoJobs, container oneclip-pilot)."""
    from one_clip_collect import APPROVED_OWNER_OID
    from one_clip_collect_cli import owner_file_deps
    deps = owner_file_deps(APPROVED_OWNER_OID)
    return deps['jobs_table'], deps['artifact_writer'].container


READ_MARGIN_SECONDS = 120     # review 7: the read phase ends this long before the grant expires


def bounded(fn, until, now=None, monotonic=None):
    """Run fn on a daemon thread; wait no longer than `until` (aware UTC). A result that is not complete by
    the cutoff is never used (review 8): the worker records its completion on the monotonic clock, and a
    result (PASS, FAIL or error) that completed after the cutoff is UNVERIFIED, even if the worker has
    already exited by the time the caller looks."""
    import threading
    import time
    from datetime import datetime, timezone
    now = now or (lambda: datetime.now(timezone.utc))
    monotonic = monotonic or time.monotonic
    end = monotonic() + max(0.0, (until - now()).total_seconds())
    box = {}

    def work():
        try:
            box['value'] = fn()
        except BaseException as exc:
            box['error'] = exc
        finally:
            box['done'] = monotonic()
    worker = threading.Thread(target=work, name='a12-read-phase', daemon=True)
    worker.start()
    while worker.is_alive():
        wait = end - monotonic()
        if wait <= 0:
            break
        worker.join(min(wait, 0.25))
    if worker.is_alive() or box.get('done', end + 1) > end:
        return {'result': 'UNVERIFIED', 'reason': 'read phase did not finish before the window deadline'}
    if 'error' in box:
        raise box['error']
    return box['value']


def main(argv=None, *, clients_factory=None, anonymous_get=_anonymous_get, now=None):
    """--check-pilot --not-after YYYY-MM-DDTHH:MM:SSZ (the verified grant expiry). One JSON line on stdout.
    Exit 0 only for PASS; 78 for FAIL / UNVERIFIED / setup failure; 64 usage."""
    import json
    import re
    from datetime import datetime, timedelta, timezone
    from one_clip_settle_cli import ContainmentUnavailable, _emit, _quiet, _receipt_fd
    args = list(argv if argv is not None else __import__('sys').argv[1:])
    if (len(args) != 3 or args[0] != '--check-pilot' or args[1] != '--not-after'
            or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', args[2])):
        print(json.dumps({'result': 'UNVERIFIED', 'reason': 'usage: --check-pilot --not-after YYYY-MM-DDTHH:MM:SSZ'}))
        return EXIT_USAGE
    try:
        not_after = datetime.strptime(args[2], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
    except ValueError:
        print(json.dumps({'result': 'UNVERIFIED', 'reason': 'usage: --not-after is not a valid UTC time'}))
        return EXIT_USAGE
    now = now or (lambda: datetime.now(timezone.utc))
    until = not_after - timedelta(seconds=READ_MARGIN_SECONDS)
    if until <= now():
        print(json.dumps({'result': 'UNVERIFIED', 'reason': 'window deadline too close; nothing read'}))
        return EXIT_NOT_PASS
    receipt = _receipt_fd()
    if receipt is None:
        print(json.dumps({'result': 'UNVERIFIED', 'reason': 'output containment unavailable'}))
        return EXIT_NOT_PASS
    out = None
    try:
        with _quiet():                               # SDK diagnostics never reach the screen
            try:
                def run():
                    jobs, container = (clients_factory or production_clients)()
                    return check_playback(jobs_table=jobs, container=container, anonymous_get=anonymous_get)
                out = bounded(run, until, now)
            except ReadOnlyViolation:
                out = {'result': 'FAIL', 'reason': 'a write was attempted; refused'}
            except BaseException:
                out = {'result': 'UNVERIFIED', 'reason': 'playback check setup failed'}
    except ContainmentUnavailable:
        out = {'result': 'UNVERIFIED', 'reason': 'output containment unavailable'}
    _emit(json.dumps(out, sort_keys=True), receipt)
    return EXIT_PASS if out.get('result') == 'PASS' else EXIT_NOT_PASS


if __name__ == '__main__':
    raise SystemExit(main())
