"""A20.5 (settle review 6): ONE deadline mechanism for both settlement writes -- the ledger batch
(submit_transaction) and the job completion (update_entity).

DeadlineSend.call(fn) runs one Azure SDK write so that:
  - it is sent at most once: no SDK retries (retry_total=0), no redirects (permit_redirects=False), and a
    one-shot check at EVERY pass toward the transport: DeadlineGuardPolicy, installed on the client as a
    per-retry policy (after auth, redirect and retry; immediately before the transport). azure-core's
    raw_request_hook runs only on the first pass (it is popped), so an auth-challenge resend by
    BearerTokenChallengePolicy would bypass it; the policy sees that resend too and refuses it. The
    raw_request_hook only verifies that the policy ran: a client without the policy sends nothing;
  - nothing is sent at or after the cutoff: the hook refuses unless at least MIN_SEND_SECONDS remain, and
    refuses for good once the caller has given up (fenced under a lock, so a late worker can never send);
  - the caller's wait is ONE total deadline across connection, write and acknowledgement: the SDK call
    runs on a worker thread and the caller waits on a monotonic clock until the cutoff, no longer. The
    transport's connection and read timeouts are also set to the time left at dispatch.
Outcomes, reported through on_phase: 'sending' at dispatch, then the caller classifies:
  NotSent         raised before any dispatch (refused, fenced, or failed before the hook) -- definitely
                  not sent;
  SentUncertain   the deadline passed after a possible send -- the worker's late outcome is never used;
  any other exception after dispatch is re-raised with .dispatched = True for the caller to classify.
"""
import threading
import time
from datetime import datetime, timezone

from azure.core.pipeline.policies import SansIOHTTPPolicy

MIN_SEND_SECONDS = 2.0


class NotSent(RuntimeError):
    """The write was not sent (refused at dispatch, fenced at the deadline, or failed before dispatch)."""


class SentUncertain(RuntimeError):
    """The write may have been sent; its outcome is unknown. Reconcile read-only; never resend."""


class _Refused(RuntimeError):
    pass


class DeadlineSend:
    def __init__(self, deadline, *, clock=None, on_phase=None, monotonic=None):
        if deadline is not None and deadline.tzinfo is None:
            raise ValueError('the deadline must be an aware UTC datetime (or None: no cutoff)')
        self.deadline = deadline
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.monotonic = monotonic or time.monotonic
        self.on_phase = on_phase if callable(on_phase) else (lambda phase: None)
        self._lock = threading.Lock()
        self.sent = False
        self.fenced = False
        self.dispatches = 0

    def remaining(self):
        if self.deadline is None:
            return float('inf')                   # no approved window: single send, SDK timeouts
        return (self.deadline - self.clock()).total_seconds()

    def _hook(self, request):
        """The check at each pass toward the transport (called by DeadlineGuardPolicy)."""
        with self._lock:
            self.dispatches += 1
            if self.fenced:
                raise _Refused('deadline passed; this write is fenced')
            if self.sent:
                raise _Refused('second dispatch refused')
            left = self.remaining()
            if left < MIN_SEND_SECONDS:
                raise _Refused('not enough time left to send')
            if self.deadline is not None:
                options = getattr(getattr(request, 'context', None), 'options', None)
                if not isinstance(options, dict):
                    raise _Refused('transport options unavailable')
                budget = min(30.0, left)
                options['connection_timeout'] = budget
                options['read_timeout'] = budget
            self.sent = True
            self.on_phase('sending')              # inside the lock: never "sent" without the phase

    def _policy_ran(self, request):
        context = getattr(request, 'context', None)
        if context is None or context.get('deadline_guard') is not self:
            raise _Refused('deadline guard policy is not installed on this client')

    def options(self):
        return {'retry_total': 0, 'permit_redirects': False, 'deadline_guard': self,
                'raw_request_hook': self._policy_ran}

    def call(self, fn):
        """fn(**options) performs the one SDK write. Returns its result, or raises NotSent /
        SentUncertain / the SDK's exception (with .dispatched set)."""
        left = self.remaining()
        if left < MIN_SEND_SECONDS:
            raise NotSent('not enough time left to send')
        end = None if self.deadline is None else self.monotonic() + left
        result = {}

        def work():
            try:
                result['value'] = fn(**self.options())
            except BaseException as exc:          # surfaced to the caller below
                result['error'] = exc
        worker = threading.Thread(target=work, name='deadline-send', daemon=True)
        worker.start()
        try:
            while worker.is_alive():
                if self.deadline is None:
                    worker.join(0.25)
                    continue
                wait = end - self.monotonic()
                if wait <= 0:
                    break
                worker.join(min(wait, 0.25))      # short slices keep Ctrl-C responsive
        except BaseException:
            with self._lock:
                self.fenced = True
            raise                                 # the caller reports the tracked phase ('sending' if sent)
        if worker.is_alive():                     # only with a deadline
            with self._lock:
                self.fenced = True
                sent = self.sent
            if sent:
                raise SentUncertain('deadline passed after a possible send')
            raise NotSent('deadline passed before dispatch; fenced')
        error = result.get('error')
        if error is None:
            return result.get('value')
        refused = _find(error, _Refused)
        if refused is not None and not self.sent:
            raise NotSent(str(refused)) from None
        try:
            error.dispatched = self.sent
        except Exception:
            pass
        raise error


class DeadlineGuardPolicy(SansIOHTTPPolicy):
    """azure-core per-retry policy: runs on every pass toward the transport, including an auth-challenge
    resend. On the first pass it takes the DeadlineSend from the call's options (so it never reaches the
    transport) and keeps it in the request context; on every pass it calls the guard's one-shot check."""
    def on_request(self, request):
        guard = request.context.options.pop('deadline_guard', None)
        if guard is not None:
            request.context['deadline_guard'] = guard
        else:
            guard = request.context.get('deadline_guard')
        if guard is not None:
            guard._hook(request)


def guard_policies():
    """per_retry_policies for clients that may carry a DeadlineSend write."""
    return [DeadlineGuardPolicy()]


def _find(exc, kind):
    seen = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, kind):
            return exc
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return None


class _Context(dict):
    def __init__(self, options):
        super().__init__()
        self.options = options


def emulate_dispatch(options):
    """For test fakes only: what the real pipeline does at one pass toward the transport --
    DeadlineGuardPolicy, then CustomHookPolicy's raw_request_hook. Returns the request stand-in."""
    import types
    request = types.SimpleNamespace(context=_Context(options))
    DeadlineGuardPolicy().on_request(request)
    hook = options.pop('raw_request_hook', None)
    if hook is not None:
        hook(request)
    return request
