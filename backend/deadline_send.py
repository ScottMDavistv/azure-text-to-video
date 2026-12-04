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
Round 9 (review 8):
  - THE FIRST-WRITE GATE. The production transport (GatedRequestsTransport) sends through urllib3 connections
    whose send() -- the one path every request byte takes -- re-checks the guard AFTER name resolution and
    connection setup and immediately before the first request byte: under the state lock it refuses if the
    caller has fenced, if another connection already carried this write, or if fewer than MIN_WRITE_SECONDS
    remain on the monotonic deadline; otherwise it marks the write `written` (on_phase('sending')) and writes.
    A DNS or connect stall therefore can never be followed by a write after the fence or the cutoff.
  - `written` (bytes may have left) is what decides uncertain; `sent` only means admitted (one admission,
    ever). A transport without the gate (test fakes, a custom inner transport) is treated conservatively:
    admission counts as written.
  - fence on EVERY exceptional exit, from worker start through result collection (Ctrl-C included); the
    fence is taken under the state lock, so after it `written` is final and no later write can start.
  - late results are rejected: the worker records its completion on the monotonic clock; a result (value or
    error) that completed after the cutoff is never used -- uncertain if written, otherwise not sent.
"""
import threading
import time
from datetime import datetime, timezone

from azure.core.pipeline.policies import SansIOHTTPPolicy
from azure.core.pipeline.transport import HttpTransport

MIN_SEND_SECONDS = 2.0
CONNECT_MARGIN_SECONDS = 1.0
MIN_WRITE_SECONDS = 1.0       # round 9: time that must remain at the first request byte

_ACTIVE = threading.local()   # the guard whose admitted transmission runs on this thread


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
        self.sent = False                         # admitted (at most once)
        self.written = False                      # request bytes may have left (decides uncertain)
        self.fenced = False
        self.dispatches = 0
        self._gated = False
        self._end = None                          # monotonic cutoff, set by call()

    def remaining(self):
        if self.deadline is None:
            return float('inf')                   # no approved window: single send, SDK timeouts
        return (self.deadline - self.clock()).total_seconds()

    def _admit(self, kwargs, gated=False):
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
            self._gated = gated
            if not gated:                         # no first-write gate: admission is the write boundary
                self.written = True
                self.on_phase('sending')          # inside the lock: never "written" without the phase

    def _left_monotonic(self):
        return float('inf') if self._end is None else self._end - self.monotonic()

    def first_write(self):
        """Called by a gated connection immediately before its first request byte (after DNS, TCP and TLS).
        Raises _Refused unless the write may start now; otherwise marks it written under the state lock."""
        with self._lock:
            if self.fenced:
                raise _Refused('fenced before the first request byte; nothing written')
            if self.written:
                raise _Refused('a second connection for this write refused')
            if not self.sent:
                raise _Refused('write gate reached without admission')
            if min(self.remaining(), self._left_monotonic()) < MIN_WRITE_SECONDS:
                raise _Refused('not enough time left to write; nothing written')
            self.written = True
            self.on_phase('sending')

    def _transmit(self, send, kwargs, gated=False):
        """Called by GuardTransport: admission and transmission under the I/O lock. With a gated transport
        the connection's first-write gate finds this guard through a thread-local."""
        if not self._io.acquire(blocking=False):
            with self._lock:
                self.dispatches += 1
            raise _Refused('another transmission holds this write')
        try:
            self._admit(kwargs, gated)
            previous = getattr(_ACTIVE, 'guard', None)
            _ACTIVE.guard = self if gated else None
            try:
                return send(kwargs)
            finally:
                _ACTIVE.guard = previous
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
        """At the cutoff, on a late result, or on any interruption: after this no admission and no first
        write can start. Returns True if request bytes may have left (decided under the state lock)."""
        with self._lock:
            self.fenced = True
            return self.written

    def call(self, fn):
        """fn(**options) performs the one SDK write. Returns its result, or raises NotSent /
        SentUncertain / the SDK's exception (with .dispatched = whether bytes may have left)."""
        left = self.remaining()
        if left < MIN_SEND_SECONDS:
            raise NotSent('not enough time left to send')
        end = None if self.deadline is None else self.monotonic() + left
        self._end = end
        result = {}

        def work():
            try:
                result['value'] = fn(**self.options())
            except BaseException as exc:          # surfaced to the caller below
                result['error'] = exc
            finally:
                result['done'] = self.monotonic()
        late = False
        try:
            worker = threading.Thread(target=work, name='deadline-send', daemon=True)
            worker.start()
            while worker.is_alive():
                if end is None:
                    worker.join(0.25)
                    continue
                wait = end - self.monotonic()
                if wait <= 0:
                    break
                worker.join(min(wait, 0.25))      # short slices keep Ctrl-C responsive
            late = worker.is_alive() or (end is not None and result.get('done', end + 1) > end)
            if late:
                if self._fence():
                    raise SentUncertain('deadline passed after a possible send; a late result is never used')
                raise NotSent('deadline passed before any request byte; fenced')
        except (NotSent, SentUncertain):
            raise
        except BaseException:
            self._fence()                         # any interruption: fence first, then report the tracked phase
            raise
        error = result.get('error')
        if error is None:
            return result.get('value')
        refused = _find(error, _Refused)
        if refused is not None and not self.written:
            raise NotSent(str(refused)) from None
        if not self.written:
            raise NotSent('failed before any request byte: %s' % type(error).__name__) from error
        try:
            error.dispatched = True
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
        self._inner = GatedRequestsTransport() if inner is None else inner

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
        return guard._transmit(lambda kw: self._inner.send(request, **kw), kwargs, _is_gated(self._inner))


# --- round 9 (review 8): the first-write gate in the production transport ---------------------------------
class _GateMixin:
    """urllib3 connection: every request byte goes through send(). The first send() of an admitted guarded
    transmission connects (name resolution, TCP, any proxy CONNECT tunnel and TLS -- no request bytes) and
    then asks the guard whether the first request byte may go out. Later send() calls of the same request on
    the same connection pass. While connect() runs, send() is connection setup (the proxy CONNECT line goes
    to the proxy, not to the service) and is passed through ungated, so the gate is never spent before the
    TLS handshake (round 9 pre-review)."""
    _gate_guard = None
    _connecting = False

    def connect(self):
        self._connecting = True
        try:
            return super().connect()
        finally:
            self._connecting = False

    def send(self, data):
        guard = getattr(_ACTIVE, 'guard', None)
        if guard is not None and not self._connecting and self._gate_guard is not guard:
            if getattr(self, 'sock', None) is None:
                self.connect()
            guard.first_write()
            self._gate_guard = guard
        return super().send(data)


def _gated_pool_classes():
    from urllib3.connection import HTTPConnection, HTTPSConnection
    from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool

    class GatedHTTPConnection(_GateMixin, HTTPConnection):
        pass

    class GatedHTTPSConnection(_GateMixin, HTTPSConnection):
        pass

    class GatedHTTPConnectionPool(HTTPConnectionPool):
        ConnectionCls = GatedHTTPConnection

    class GatedHTTPSConnectionPool(HTTPSConnectionPool):
        ConnectionCls = GatedHTTPSConnection
    return {'http': GatedHTTPConnectionPool, 'https': GatedHTTPSConnectionPool}


_POOLS = None


def _pools():
    global _POOLS
    if _POOLS is None:
        _POOLS = _gated_pool_classes()
    return _POOLS


def _gated_adapter_class():
    from requests.adapters import HTTPAdapter

    class GatedAdapter(HTTPAdapter):
        """Every pool this adapter hands out (direct or through an HTTP(S) proxy) uses gated connections;
        anything else (a SOCKS proxy, a replaced pool manager) is refused before any network I/O."""

        def init_poolmanager(self, *a, **k):
            super().init_poolmanager(*a, **k)
            self.poolmanager.pool_classes_by_scheme = dict(_pools())

        def proxy_manager_for(self, proxy, **kw):
            manager = super().proxy_manager_for(proxy, **kw)
            manager.pool_classes_by_scheme = dict(_pools())
            return manager

        def get_connection_with_tls_context(self, *a, **k):
            pool = super().get_connection_with_tls_context(*a, **k)
            if getattr(_ACTIVE, 'guard', None) is not None and not issubclass(pool.ConnectionCls, _GateMixin):
                raise _Refused('connection pool without the first-write gate')
            return pool
    return GatedAdapter


def _make_gated_transport_class():
    from azure.core.pipeline.transport import RequestsTransport
    from urllib3 import Retry
    adapter_cls = _gated_adapter_class()

    class GatedRequestsTransport(RequestsTransport):
        """azure-core's RequestsTransport, but every session it creates (also after close()/open()) mounts
        only the gated adapter, with retries and redirects disabled exactly as azure-core does. A caller-
        supplied session is not accepted (it could carry ungated adapters)."""

        def __init__(self, **kwargs):
            if 'session' in kwargs:
                raise ValueError('GatedRequestsTransport builds its own session')
            super().__init__(**kwargs)

        def _init_session(self, session):
            session.trust_env = self._use_env_settings
            adapter = adapter_cls(max_retries=Retry(total=False, redirect=False, raise_on_status=False))
            for scheme in self._protocols:
                session.mount(scheme, adapter)

        def gated(self):
            if self.session is None:
                return True                       # open() will build a gated session
            adapters = getattr(self.session, 'adapters', {})
            return bool(adapters) and all(isinstance(a, adapter_cls) for a in adapters.values())
    return GatedRequestsTransport


class _LazyTransportClass:
    cls = None


def GatedRequestsTransport(**kwargs):  # noqa: N802 (a factory that reads like the class)
    if _LazyTransportClass.cls is None:
        _LazyTransportClass.cls = _make_gated_transport_class()
    return _LazyTransportClass.cls(**kwargs)


def _is_gated(inner):
    """True only for a GatedRequestsTransport whose session mounts only gated adapters, or a wrapper that
    names one as `gated_inner` (test rewrites). Anything else is treated as ungated (conservative)."""
    cls = _LazyTransportClass.cls
    if cls is not None and isinstance(inner, cls):
        return inner.gated()
    nested = getattr(inner, 'gated_inner', None)
    return nested is not None and nested is not inner and _is_gated(nested)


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
