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


KEY_PROMPT_SECONDS = 300      # A20.5: the hidden prompts give up after 5 minutes (window time is finite)


@contextlib.contextmanager
def _prompt_time_limit(seconds):
    """Bounds key entry. Where SIGALRM is unavailable (or in a non-main thread) no limit is set;
    the window deadline is still re-checked before every Fal read and ledger mutation."""
    import signal
    import threading
    if not hasattr(signal, 'SIGALRM') or threading.current_thread() is not threading.main_thread():
        yield
        return

    def expired(signum, frame):
        raise KeyEntryError('key entry timed out')
    previous = signal.signal(signal.SIGALRM, expired)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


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


def captures_for(*, job_id, submission_table, session, billing_key, requests_key, pinned_request_id=None,
                 read_deadline=None):
    from fal_billing_capture import capture
    from fal_capture_envelope import utc
    from fal_settlement_evidence import canonical_queries
    from provider_submission_ledger import read_intent

    def take():
        intent = read_intent(submission_table, job_id)
        rid = intent.get('providerRequestId')
        if pinned_request_id is not None and rid != pinned_request_id:
            raise ValueError('intent is not bound to the pinned request')   # A20.5: no query for another request
        request_url, billing_url = canonical_queries(rid, utc(intent.get('createdAt')))
        return (capture(kind='fal_request_record', base_url=request_url, items_key='items',
                        session=session, read_key=requests_key, deadline=read_deadline),
                capture(kind='fal_billing_events', base_url=billing_url, items_key='billing_events',
                        session=session, read_key=billing_key, deadline=read_deadline))
    return take


class PinMismatch(Exception):
    """A20.5: the live job, intent or stored bytes differ from the pinned A10 pilot."""


def pilot_pin_check(job_id, project_id, owner_id, d, pilot):
    """A20.5 (ChatGPT collect-window review, Medium): before any ledger write, prove the
    live job row, the submission intent and the STORED BYTES are exactly the pinned A10
    pilot, in the oneclip-pilot container. Read-only. Any difference raises PinMismatch."""
    from fal_one_clip import authorized_job
    from provider_submission_ledger import read_intent
    if (job_id, project_id, owner_id) != (pilot['job_id'], pilot['project_id'], pilot['owner_id']):
        raise PinMismatch('not the pinned pilot job')
    writer = d['artifact_writer']
    if d.get('studio') is True:
        from studio_one_clip import approved_job, matches_job, require_storage
        if not approved_job(job_id, project_id, owner_id):
            raise PinMismatch('Studio scope not approved')
        container_name = require_storage()
    else:
        container_name = 'oneclip-pilot'
    if getattr(getattr(writer, 'container', None), 'container_name', None) != container_name:
        raise PinMismatch('Settlement container mismatch')
    job = authorized_job(d['jobs_table'], job_id, project_id, owner_id, d['authorize_job'])
    blob = 'renders/%s.mp4' % job_id
    if ((d.get('studio') is True and not matches_job(job))
            or job.get('artifactSha256') != pilot['sha256'] or job.get('artifactBytes') != pilot['bytes']
            or job.get('blobName') != blob):
        raise PinMismatch('job row does not carry the pinned artifact')
    state = (job.get('status'), job.get('billingStatus'))
    if state not in {('processing', 'awaiting_verified_charge'), ('completed', 'settled')}:
        raise PinMismatch('job is not awaiting settlement (or already settled)')
    intent = read_intent(d['submission_table'], job_id)
    if intent.get('providerRequestId') != pilot['request_id']:
        raise PinMismatch('intent is not bound to the pinned Fal request')
    if writer.verify(job_id, {'sha256': pilot['sha256'], 'bytes': pilot['bytes']},
                     **({'duration_s': job['durationSeconds']} if d.get('studio') is True and 'durationSeconds' in intent else {})) != blob:
        raise PinMismatch('stored bytes are not the pinned artifact')


def _read_deadline(not_after):
    """Fal reads must finish with the write margin still left in the window."""
    if not_after is None:
        return None
    from datetime import timedelta
    from one_clip_receipts import WINDOW_MARGIN_SECONDS
    return not_after - timedelta(seconds=WINDOW_MARGIN_SECONDS)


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
        if d.get('not_after') is not None:           # A20.5: the approved read window, checked first
            from one_clip_receipts import require_window
            try:
                require_window(d['not_after'], d.get('clock'))
            except OneClipHeld:
                return {'status': 'held', 'reason': 'approved window ending'}
        if d.get('pilot') is not None:               # production always pins (production_deps)
            try:
                pilot_pin_check(job_id, project_id, owner_id, d, d['pilot'])
            except PinMismatch:
                return {'status': 'held', 'reason': 'pilot pin mismatch'}
            except Exception:
                return {'status': 'held', 'reason': 'pilot pin check failed'}
        source = CapturedBillingSource(
            job_id=job_id, project_id=project_id, submission_table=d['submission_table'],
            finance_table=d['finance_table'],
            captures=captures_for(job_id=job_id, submission_table=d['submission_table'],
                                  session=d['session'], billing_key=d['billing_key'],
                                  requests_key=d['requests_key'],
                                  pinned_request_id=(d.get('pilot') or {}).get('request_id'),
                                  read_deadline=_read_deadline(d.get('not_after'))),
            clock=d.get('clock') or (lambda: datetime.now(timezone.utc)),
            # Round 11: the pinned A10 pilot settles only Fal's exact observed billing event.
            pinned_event=d.get('pinned_event') is True,
            require_success=d.get('studio') is True)
        result = settle_one_clip(enabled=True, job_id=job_id, project_id=project_id, owner_id=owner_id,
                                 jobs_table=d['jobs_table'], finance_table=d['finance_table'],
                                 submission_table=d['submission_table'], authorize_job=d['authorize_job'],
                                 artifact_writer=d['artifact_writer'], source=source,
                                 read_keys=(d['billing_key'], d['requests_key']),
                                 pin=d.get('pilot'), not_after=d.get('not_after'), clock=d.get('clock'))
    except OneClipHeld as exc:
        ledger = getattr(exc, 'ledger', 'not_written')
        if ledger not in ('not_written', 'committed', 'uncertain'):
            ledger = 'uncertain'
        reason = {'not_written': 'billing pending or held; this run did not write the ledger batch',
                  'committed': 'ledger settled; completion was rejected (not applied); reconcile read-only; never repeat the approved settlement command; any recovery write is a separate decision',
                  'uncertain': 'ledger outcome uncertain; reconcile read-only, never re-run settlement'}[ledger]
        out = {'status': 'held', 'reason': reason, 'ledger': ledger}
        detail = getattr(exc, 'detail', None)
        if isinstance(detail, str) and detail:
            out['detail'] = detail[:200]                 # round 10: which check held (fixed text only)
        finalize = getattr(exc, 'finalize', 'not_sent')
        if ledger == 'committed' and finalize == 'not_sent':
            # pre-review (round 7), L2: distinct from a 412 rejection -- the completion was never sent.
            out['reason'] = ('ledger settled; completion was not sent (held before the write); reconcile read-only; '
                             'never repeat the approved settlement command; any recovery write is a separate decision')
        if finalize == 'uncertain':
            out['finalize'] = 'uncertain'
            out['reason'] = 'ledger settled; completion may have been applied; reconcile read-only, never re-run settlement'
        elif finalize == 'applied' and ledger == 'committed':
            # A20.5 (settle review 5, Low): the completion write was acknowledged before the
            # interruption; say so, and keep the no-rerun instruction.
            out['finalize'] = 'applied'
            out['reason'] = 'ledger settled; completion applied (acknowledged); the run did not finish normally; never re-run settlement; confirm read-only'
        if getattr(exc, 'interrupted', False):
            out['interrupted'] = True
        return out
    except Exception:
        return {'status': 'held', 'reason': 'unexpected failure', 'ledger': 'uncertain'}
    return {'status': 'completed' if result.get('status') == 'completed' else 'held',
            'replayed': result.get('replayed') is True}


def production_deps(billing_key, requests_key):
    """Keys come from read_keys() and stay in memory: they go into the returned deps only,
    never into os.environ, so the storage credential's child processes cannot inherit them.

    A20.5 (ChatGPT collect-window review, Medium): storage is the owner-collected target
    only, through the same owner- and tenant-bound Azure CLI credential as collect:
    account sttextvideo1794671698, table VideoJobs, container oneclip-pilot. Environment
    overrides pointing anywhere else are refused (never the 'videos' default). The A10
    pilot pins are always enforced before any ledger write."""
    import requests
    from one_clip_collect import APPROVED_OWNER_OID, PILOT
    from one_clip_collect_cli import owner_file_deps
    if (not isinstance(billing_key, str) or not isinstance(requests_key, str) or not billing_key
            or not requests_key or billing_key != billing_key.strip() or requests_key != requests_key.strip()
            or billing_key == requests_key):
        raise RuntimeError('Two distinct Fal read keys required')
    deps = owner_file_deps(APPROVED_OWNER_OID)
    session = requests.Session()
    session.trust_env = False
    deps.update({'session': session, 'billing_key': billing_key, 'requests_key': requests_key,
                 'pilot': dict(PILOT),
                 # Round 11: the live A10 re-run settles only Fal's exact observed billing event.
                 'pinned_event': True})
    return deps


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
    parser.add_argument('--studio', action='store_true')
    parser.add_argument('--request-id')
    parser.add_argument('--artifact-sha256')
    parser.add_argument('--artifact-bytes', type=int)
    parser.add_argument('--not-after')                 # A20.5: the reader window's deadline (UTC, ...Z)
    args = parser.parse_args(argv)
    not_after = None
    if args.not_after is not None:
        try:
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', args.not_after):
                raise ValueError()
            not_after = datetime.strptime(args.not_after, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
        except ValueError:
            print(json.dumps({'status': 'held', 'reason': 'window deadline must be YYYY-MM-DDTHH:MM:SSZ'}))
            return EXIT_USAGE
    try:
        ids = [v for v in (args.job_id, args.project_id, args.owner_id) if str(UUID(v)) == v]
        if len(ids) != 3:
            raise ValueError()
    except (TypeError, ValueError, AttributeError):
        print(json.dumps({'status': 'held', 'reason': 'job, project and owner IDs required'}))
        return EXIT_USAGE
    pin = None
    if args.studio:
        from fal_settlement_evidence import REQUEST_ID
        from one_clip_media import MAX_BYTES
        from studio_one_clip import approved_job
        if (not_after is None or not approved_job(*ids) or not REQUEST_ID.fullmatch(args.request_id or '')
                or not re.fullmatch(r'[0-9a-f]{64}', args.artifact_sha256 or '')
                or args.artifact_bytes is None or not 0 < args.artifact_bytes <= MAX_BYTES):
            return _held('Studio settlement requires the approved job, request, artifact and deadline')
        pin = dict(zip(('job_id', 'project_id', 'owner_id'), ids))
        pin.update(request_id=args.request_id, sha256=args.artifact_sha256, bytes=args.artifact_bytes)
    elif any(v is not None for v in (args.request_id, args.artifact_sha256, args.artifact_bytes)):
        return _held('Studio evidence arguments require --studio')
    if args.enable_settlement is not True:
        result = settle(*ids, enable_settlement=False)
    else:
        billing = requests_key = deps = None
        if not_after is not None:                    # no key prompt at all if the window is already ending
            from one_clip_receipts import require_window
            from fal_one_clip import OneClipHeld
            try:
                require_window(not_after, None)
            except OneClipHeld:
                return _held('approved window ending')
        try:
            with _prompt_time_limit(KEY_PROMPT_SECONDS):
                billing, requests_key = read_keys(use_stdin=args.keys_stdin, stdin=stdin, prompt=prompt)
        except KeyEntryError as exc:
            return _held(str(exc))                   # fixed reasons only; never the input
        except BaseException:                        # includes KeyboardInterrupt/EOF at the prompt
            return _held('key entry failed')
        failure = None
        result = None
        late_interrupt = False
        receipt = _receipt_fd()
        if receipt is None:                          # no separate channel for the result: run nothing
            billing = requests_key = None
            return _held('output containment unavailable')
        try:
            with _quiet():                           # dependency diagnostics never reach the screen
                try:
                    if deps_factory:
                        deps = deps_factory(billing, requests_key)
                    elif args.studio:
                        from studio_one_clip import settlement_dependencies
                        deps = settlement_dependencies(billing, requests_key, ids, pin)
                    else:
                        deps = production_deps(billing, requests_key)
                    if not_after is not None:
                        deps['not_after'] = not_after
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
            if result is None:
                failure = failure or 'unexpected failure'
            else:
                late_interrupt = True       # A20.5 (settle review 6, Low): keep the known result
        finally:
            billing = requests_key = deps = None
        if failure == 'unexpected failure':
            # pre-review (round 7), L3: a failure after settle() may have run gives no ledger certainty.
            _emit(json.dumps({'status': 'held', 'ledger': 'uncertain',
                              'reason': 'unexpected failure; ledger outcome unknown; reconcile read-only, '
                                        'never re-run settlement'}, sort_keys=True), receipt)
            return EXIT_HELD
        if failure is not None:
            _emit(json.dumps({'status': 'held', 'reason': failure}), receipt)
            return EXIT_HELD
        if late_interrupt:
            result = dict(result, interrupted=True)
            if result.get('status') == 'completed':
                result.update(finalize='applied', reason='settled and completed (acknowledged); interrupted while '
                              'reporting; never re-run settlement; confirm read-only')
            _emit(json.dumps(result, sort_keys=True), receipt)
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
