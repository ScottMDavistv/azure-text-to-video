"""Owner-run settlement for one one-clip job. Not part of the worker job.

Captures Fal's request record (with FAL_REQUESTS_KEY, Requests READ only) and
billing events (with FAL_BILLING_KEY, the Billing preset) for the job's durable
request ID. Both keys are read-only, distinct, and read only here. It then settles exactly
once through one_clip_receipts.settle_one_clip, the single settlement path.
Pending evidence leaves billing pending. Every live gate still applies, including
worker readiness, which stays hard-blocked in this candidate.

The two read-only keys are never stored. With --enable-settlement the tool asks for
them (hidden input), or reads exactly two complete lines from piped stdin with
--keys-stdin. They are held in memory only and passed explicitly to the readiness gate
and the two captures; they are never placed in the environment, so no child process
(for example the Azure CLI credential) can inherit them. The tool refuses to run if
FAL_BILLING_KEY, FAL_REQUESTS_KEY or FAL_KEY is set at all, even empty. While its
dependencies run, stdout, stderr, logging and warnings are all discarded (including raw
writes to file descriptors 1 and 2), so the only output is one fixed JSON line: no
traceback, diagnostic, input or key text reaches the screen.
"""
import contextlib
import getpass
import io
import json
import logging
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


def _bounded_two_lines(stdin):
    """Exactly two complete lines ('\n'-terminated, optional '\r'), nothing after them."""
    limit = 2 * (MAX_KEY_CHARS + 2)
    data = stdin.read(limit + 1)
    if not isinstance(data, str) or len(data) > limit:
        raise KeyEntryError('piped input must be exactly two key lines')
    parts = data.split('\n')
    if len(parts) != 3 or parts[2] != '':
        raise KeyEntryError('piped input must be exactly two key lines')
    return [part[:-1] if part.endswith('\r') else part for part in parts[:2]]


def read_keys(*, use_stdin=False, stdin=None, prompt=None):
    """(billing_key, requests_key) from a hidden prompt or two piped lines; never from env."""
    if any(name in os.environ for name in KEY_ENV + ('FAL_KEY',)):
        raise KeyEntryError('Fal key variables must not be set in the environment, even empty; this tool asks for the two read-only keys')
    if use_stdin:
        stdin = stdin or sys.stdin
        if stdin.isatty():
            raise KeyEntryError('--keys-stdin needs piped input')
        keys = _bounded_two_lines(stdin)
    else:
        prompt = prompt or getpass.getpass
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('error', getpass.GetPassWarning)
                keys = [prompt('Fal BILLING read key (vr-r3-billing-read), hidden: '),
                        prompt('Fal REQUESTS read key (vr-r3-requests-read), hidden: ')]
        except getpass.GetPassWarning:
            raise KeyEntryError('hidden input is unavailable on this terminal; use --keys-stdin') from None
    for key in keys:
        if (not isinstance(key, str) or not key or len(key) > MAX_KEY_CHARS or re.search(r'\s', key)
                or not re.fullmatch(r'[^:]+:.+', key)):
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
                                 artifact_writer=d['artifact_writer'], source=source,
                                 read_keys=(d['billing_key'], d['requests_key']))
    except OneClipHeld:
        return {'status': 'held', 'reason': 'billing pending or held'}
    except Exception:
        return {'status': 'held', 'reason': 'unexpected failure'}
    return {'status': 'completed' if result.get('status') == 'completed' else 'held',
            'replayed': result.get('replayed') is True}


def production_deps(billing_key, requests_key):
    """Keys come from read_keys() and stay in memory: they go into the returned deps only,
    never into os.environ, so the storage credential's child processes cannot inherit them."""
    import requests
    from one_clip_pilot_cli import membership_authorizer
    from storage import PrivateOneClipWriter, get_blob_container_client, get_jobs_table_client
    if (not isinstance(billing_key, str) or not isinstance(requests_key, str) or not billing_key
            or not requests_key or billing_key != billing_key.strip() or requests_key != requests_key.strip()
            or billing_key == requests_key):
        raise RuntimeError('Two distinct Fal read keys required')
    session = requests.Session()
    session.trust_env = False
    jobs = get_jobs_table_client()
    return {'jobs_table': jobs, 'finance_table': jobs, 'submission_table': jobs, 'session': session,
            'billing_key': billing_key, 'requests_key': requests_key, 'authorize_job': membership_authorizer(jobs),
            'artifact_writer': PrivateOneClipWriter(get_blob_container_client())}


class _Discard(io.TextIOBase):
    def writable(self):
        return True

    def write(self, text):
        return len(text)


class ContainmentUnavailable(RuntimeError):
    """Output could not be fully redirected; nothing may run."""


@contextlib.contextmanager
def _quiet():
    """Nothing reaches stdout or stderr while dependencies run: Python-level writes,
    logging (including the Azure SDK's credential diagnostics), warnings, and raw writes
    to file descriptors 1 and 2 by native code or child processes all go to a sink.
    Fails closed: if the sink cannot be opened or either descriptor cannot be redirected,
    everything done so far is undone and ContainmentUnavailable is raised before the
    caller's block runs. The caller prints its one fixed line through a separate receipt
    descriptor, so a failed restoration cannot hide that line."""
    saved_streams = (sys.stdout, sys.stderr)
    saved_disable = logging.root.manager.disable
    saved_fds = []
    for stream in saved_streams:
        with contextlib.suppress(Exception):
            stream.flush()
    devnull = None

    def restore():
        for fd, copy in reversed(saved_fds):
            with contextlib.suppress(OSError):
                os.dup2(copy, fd)
            with contextlib.suppress(OSError):
                os.close(copy)
        saved_fds.clear()
        if devnull is not None:
            with contextlib.suppress(OSError):
                os.close(devnull)

    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        for fd in (1, 2):
            copy = os.dup(fd)
            saved_fds.append((fd, copy))
            os.dup2(devnull, fd)
    except OSError:
        restore()
        raise ContainmentUnavailable('output containment unavailable') from None
    sys.stdout = sys.stderr = _Discard()
    logging.disable(logging.CRITICAL)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            yield
    finally:
        logging.disable(saved_disable)
        sys.stdout, sys.stderr = saved_streams
        restore()


def _receipt_fd():
    """A private duplicate of the original stdout, taken before containment, for the one
    fixed result line. None if it cannot be made (then nothing may run)."""
    try:
        with contextlib.suppress(Exception):
            sys.stdout.flush()
        return os.dup(sys.stdout.fileno())
    except (OSError, AttributeError, ValueError, io.UnsupportedOperation):
        return None


def _emit(line, receipt):
    """Write the one result line: through the receipt descriptor when there is one (so it
    survives a failed restoration), else through sys.stdout."""
    if receipt is not None:
        try:
            os.write(receipt, (line + '\n').encode('utf-8'))
            return
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                os.close(receipt)
    print(line)


def _held(reason):
    print(json.dumps({'status': 'held', 'reason': reason}))
    return EXIT_HELD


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
        billing = requests_key = deps = None
        try:
            billing, requests_key = read_keys(use_stdin=args.keys_stdin, stdin=stdin, prompt=prompt)
        except KeyEntryError as exc:
            return _held(str(exc))                   # fixed reasons only; never the input
        except BaseException:                        # includes KeyboardInterrupt/EOF at the prompt
            return _held('key entry failed')
        failure = None
        receipt = _receipt_fd()
        if receipt is None:                          # no separate channel for the result: run nothing
            billing = requests_key = None
            return _held('output containment unavailable')
        try:
            with _quiet():                           # dependency diagnostics never reach the screen
                try:
                    deps = deps_factory(billing, requests_key) if deps_factory else production_deps(billing, requests_key)
                except BaseException:
                    failure = 'settlement setup failed'
                if failure is None:
                    try:
                        result = settle(*ids, enable_settlement=True, deps=deps)
                    except BaseException:
                        failure = 'unexpected failure'
        except ContainmentUnavailable:
            failure = 'output containment unavailable'    # nothing ran
        except BaseException:
            failure = failure or 'unexpected failure'
        finally:
            billing = requests_key = deps = None
        if failure is not None:
            _emit(json.dumps({'status': 'held', 'reason': failure}), receipt)
            return EXIT_HELD
        _emit(json.dumps(result, sort_keys=True), receipt)
        return EXIT_OK if result['status'] == 'completed' else EXIT_HELD
    print(json.dumps(result, sort_keys=True))
    return EXIT_OK if result['status'] == 'completed' else EXIT_HELD


if __name__ == '__main__':
    try:
        code = main()
    except SystemExit as exc:                        # argument errors: FixedParser already printed a fixed line
        code = exc.code if isinstance(exc.code, int) else EXIT_USAGE
    except BaseException:
        code = _held('unexpected failure')
    sys.exit(code)
