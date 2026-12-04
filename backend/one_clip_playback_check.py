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
from one_clip_collect import PILOT
from one_clip_collect_cli import OWNER_COLLECT_TARGET

ANONYMOUS_DENIED = (401, 403, 404, 409)


class ReadOnlyViolation(RuntimeError):
    pass


class _ReadOnlyTable:
    def __init__(self, table):
        self._t = table

    def get_entity(self, partition_key, row_key, **kw):
        return self._t.get_entity(partition_key=partition_key, row_key=row_key, **kw)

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
    import requests
    session = requests.Session()
    session.trust_env = False                      # no proxy, netrc or ambient credentials
    response = session.get(url, timeout=timeout, allow_redirects=False, stream=True)
    try:
        return response.status_code
    finally:
        response.close()                          # never read the body


def check_playback(*, jobs_table, container, finance_table=None, submission_table=None, pin=None, anonymous_get=_anonymous_get,
                   account=None):
    from finance_controls import load
    from provider_submission_ledger import read_intent
    from storage import PrivateOneClipWriter
    pin = dict(PILOT if pin is None else pin)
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
                                 ('projectId', pin['project_id']))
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
        if not isinstance(res.get('receiptKey'), str) or not res.get('receiptKey'):
            problems.append('receiptKey')
        if type(cents) is not int or cents < 0:
            problems.append('actualCents')
        elif type(reserved) is not int or cents > reserved:
            problems.append('actualCents not within reservedCents')
        if problems:
            return 'fail', 'differs: ' + ', '.join(problems)
        return 'pass', 'settled at %d cents, receipt recorded' % cents

    def artifact():
        writer = PrivateOneClipWriter(_ReadOnlyContainer(container))
        name = writer.verify(job_id, {'sha256': pin['sha256'], 'bytes': pin['bytes']})
        return 'pass', 'private container; %s downloads, hashes to the pin and validates' % name

    def anonymous():
        url = 'https://%s.blob.core.windows.net/%s/%s' % (account, container_name(container), blob_name)
        status = anonymous_get(url)
        if status in ANONYMOUS_DENIED:
            return 'pass', 'anonymous GET refused (HTTP %d)' % status
        return 'fail', 'anonymous GET returned HTTP %s' % status

    for name, fn in (('job', job), ('intent', intent), ('settlement', settlement),
                     ('artifact', artifact), ('anonymous', anonymous)):
        run(name, fn)
    states = {c['state'] for c in checks}
    overall = 'PASS' if states == {'pass'} else ('FAIL' if 'fail' in states else 'UNVERIFIED')
    return {'result': overall, 'job_id': job_id, 'checks': checks, 'writes': 0}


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


def main(argv=None, *, clients_factory=None, anonymous_get=_anonymous_get):
    """One JSON line on stdout. Exit 0 only for PASS; 78 for FAIL / UNVERIFIED / setup failure."""
    import json
    from one_clip_settle_cli import ContainmentUnavailable, _emit, _quiet, _receipt_fd
    args = list(argv if argv is not None else __import__('sys').argv[1:])
    if args != ['--check-pilot']:
        print(json.dumps({'result': 'UNVERIFIED', 'reason': 'usage: --check-pilot'}))
        return EXIT_USAGE
    receipt = _receipt_fd()
    if receipt is None:
        print(json.dumps({'result': 'UNVERIFIED', 'reason': 'output containment unavailable'}))
        return EXIT_NOT_PASS
    out = None
    try:
        with _quiet():                               # SDK diagnostics never reach the screen
            try:
                jobs, container = (clients_factory or production_clients)()
                out = check_playback(jobs_table=jobs, container=container, anonymous_get=anonymous_get)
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
