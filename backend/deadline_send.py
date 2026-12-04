"""A20.5 (settle reviews 6-7): ONE deadline mechanism for both settlement writes -- the ledger batch
(submit_transaction) and the job completion (update_entity).

DeadlineSend.call(fn) runs one Azure SDK write, on a client built by guarded_table_client(), so that:
  - ADMISSION HAPPENS IN THE TRANSPORT (review 7): GuardTransport.send() -- the last step before network
    I/O -- takes the guard's I/O lock, and under the state lock refuses if the caller has fenced, if this
    write was already admitted once (one transmission, ever), or if fewer than MIN_SEND_SECONDS remain;
    only then marks the write sent and sends while still holding the I/O lock. The connection timeout is
    the time left minus CONNECT_MARGIN_SECONDS, so a connection is never set up close to the cutoff.
  - every pass toward the transport carries the guard: DeadlineGuardPolicy (per-retry: after auth,
    redirect and retry) moves it from the call's options into the request context and hands it to the
    transport on every pass, including a BearerTokenChallengePolicy resend after a 401 (azure-core's
    raw_request_hook runs on the first pass only). No SDK retries, no redirects.
  - fail closed: raw_request_hook verifies the policy ran AND the client's transport is GuardTransport;
    a client without both sends nothing.
  - ONE total deadline for the caller across connection, write and acknowledgement: the SDK call runs on
    a worker thread; the caller waits on a monotonic clock until the cutoff. At the cutoff it fences: if
    the I/O lock is free, the fence is taken before any later admission (a late worker can never send);
    if a transmission holds the I/O lock, bytes may already have left, so the result is uncertain.
Outcomes (on_phase reports 'sending' at admission, inside the state lock):
  NotSent         definitely not sent (refused, fenced first, or failed before admission);
  SentUncertain   the deadline passed after a possible send -- the worker's late outcome is never used;
  any other exception after admission is re-raised with .dispatched = True for the caller to classify.
Residual (stated): an admitted send needs at least MIN_SEND_SECONDS left and connects within the time left
minus CONNECT_MARGIN_SECONDS; its first byte could follow the cutoff only if the sending thread stalls for
more than that margin between connecting and writing. Such a send is reported uncertain, never applied.
"""
import threading
import time
from datetime import datetime, timezone

from azure.core.pipeline.policies import SansIOHTTPPolicy
from azure.core.pipeline.transport import HttpTransport

MIN_SEND_SECONDS = 2.0
CONNECT_MARGIN_SECONDS = 1.0


class NotSent(RuntimeError):
    """The write was not sent (refused at admission, fenced at the deadline, or failed before admission)."""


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
        self._lock = threading.Lock()             # state
        self._io = threading.Lock()               # held for the whole admitted transmission
        self.sent = False
        self.fenced = False
        self.dispatches = 0

    def remaining(self):
        if self.deadline is None:
            return float('inf')                   # no approved window: single send, SDK timeouts
        return (self.deadline - self.clock()).total_seconds()

    def _admit(self, kwargs):
        """Under the state lock: the one admission decision. Sets the transport timeouts in kwargs."""
        with self._lock:
            self.dispatches += 1
            if self.fenced:
                raise _Refused('deadline passed; this write is fenced')
            if self.sent:
                raise _Refused('second transmission refused')
            left = self.remaining()
            if left < MIN_SEND_SECONDS:
                raise _Refused('not enough time left to send')
            if self.deadline is not None:
                kwargs['connection_timeout'] = min(30.0, left - CONNECT_MARGIN_SECONDS)
                kwargs['read_timeout'] = min(30.0, left)
            self.sent = True
            self.on_phase('sending')              # inside the lock: never "sent" without the phase

    def _transmit(self, send, kwargs):
        """Called by GuardTransport: admission and transmission under the I/O lock."""
        if not self._io.acquire(blocking=False):
            with self._lock:
                self.dispatches += 1
            raise _Refused('another transmission or the fence holds this write')
        try:
            self._admit(kwargs)
            return send(kwargs)
        finally:
            self._io.release()

    def _policy_ran(self, request):
        context = getattr(request, 'context', None)
        if context is None or context.get('deadline_guard') is not self:
            raise _Refused('deadline guard policy is not installed on this client')
        if not isinstance(getattr(context, 'transport', None), GuardTransport):
            raise _Refused('this client does not use the deadline guard transport')

    def options(self):
        return {'retry_total': 0, 'permit_redirects': False, 'deadline_guard': self,
                'raw_request_hook': self._policy_ran}

    def _fence(self):
        """At the cutoff (or on interruption): True if a transmission may be in progress or done."""
        got = self._io.acquire(blocking=False)
        try:
            with self._lock:
                self.fenced = True
                return self.sent or not got
        finally:
            if got:
                self._io.release()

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
                if end is None:
                    worker.join(0.25)
                    continue
                wait = end - self.monotonic()
                if wait <= 0:
                    break
                worker.join(min(wait, 0.25))      # short slices keep Ctrl-C responsive
        except BaseException:
            self._fence()
            raise                                 # the caller reports the tracked phase ('sending' if sent)
        if worker.is_alive():                     # only with a deadline
            if self._fence():
                raise SentUncertain('deadline passed after a possible send')
            raise NotSent('deadline passed before admission; fenced')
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
    resend. On the first pass it takes the DeadlineSend from the call's options and keeps it in the request
    context; on EVERY pass it hands the guard to the transport (GuardTransport) for admission."""

    def on_request(self, request):
        guard = request.context.options.pop('deadline_guard', None)
        if guard is not None:
            request.context['deadline_guard'] = guard
        else:
            guard = request.context.get('deadline_guard')
        if guard is not None:
            request.context.options['deadline_guard'] = guard


class GuardTransport(HttpTransport):
    """Wraps the real transport. A request that carries a DeadlineSend is admitted here, immediately before
    network I/O, and sent while the guard's I/O lock is held. Other requests pass through unchanged."""

    def __init__(self, inner=None):
        if inner is None:
            from azure.core.pipeline.transport import RequestsTransport
            inner = RequestsTransport()
        self._inner = inner

    def __enter__(self):
        self._inner.__enter__()
        return self

    def __exit__(self, *args):
        self._inner.__exit__(*args)

    def open(self):
        self._inner.open()

    def close(self):
        self._inner.close()

    def send(self, request, **kwargs):
        guard = kwargs.pop('deadline_guard', None)
        if guard is None:
            return self._inner.send(request, **kwargs)
        return guard._transmit(lambda kw: self._inner.send(request, **kw), kwargs)


def guarded_table_client(*, endpoint, table_name, credential, inner_transport=None):
    """The exact TableClient settlement writes use (review 7, High: TableServiceClient.get_table_client()
    rebuilds the pipeline and drops per-retry policies, so the client is built directly)."""
    from azure.data.tables import TableClient
    return TableClient(endpoint=endpoint, table_name=table_name, credential=credential,
                       transport=GuardTransport(inner_transport), per_retry_policies=[DeadlineGuardPolicy()])


def has_guard(table_client):
    """True only if this exact client's pipeline carries the guard policy and the guard transport."""
    pipeline = table_client._client._client._pipeline
    policies = [getattr(p, '_policy', p) for p in pipeline._impl_policies]
    return (any(isinstance(p, DeadlineGuardPolicy) for p in policies)
            and isinstance(pipeline._transport, GuardTransport))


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
        self.transport = GuardTransport.__new__(GuardTransport)


def emulate_dispatch(options):
    """For test fakes only: what the real pipeline does on one pass -- DeadlineGuardPolicy, the
    raw_request_hook check, then GuardTransport admission (no network)."""
    import types
    request = types.SimpleNamespace(context=_Context(options))
    DeadlineGuardPolicy().on_request(request)
    hook = options.pop('raw_request_hook', None)
    if hook is not None:
        hook(request)
    guard = options.pop('deadline_guard', None)
    if guard is not None:
        guard._transmit(lambda kw: None, options)
    return request
