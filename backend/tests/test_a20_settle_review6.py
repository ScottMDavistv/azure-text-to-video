"""A20.5 settle review 6 regressions (ChatGPT verdict on 399fe73 / 800ccdb).

Both settlement writes -- the ledger batch (submit_transaction) and the job completion (update_entity) --
go through deadline_send.DeadlineSend. Through the REAL azure-data-tables 12.7.0 pipeline and the REAL
requests transport, against a loopback HTTP server that counts what it receives, these tests measure:
  - elapsed time: the caller returns by the cutoff even when the server delivers its answer slowly
    (a trickled 204 kept the round-6 completion 0.75 s past its budget);
  - send count: zero sends once less than MIN_SEND_SECONDS remain (time used in SDK preparation counts),
    and exactly one send -- never a retry -- when the acknowledgement is lost.
"""
import socket
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

KEY = 'Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw=='


class _Server:
    """Counts requests. mode: 'trickle' (200 headers, then one body byte every `period` seconds),
    'drop' (read the request, then close without answering), 'stall' (never answer)."""

    def __init__(self, mode, period=0.5, total=8.0):
        self.mode, self.period, self.total = mode, period, total
        self.requests = []
        self.sock = socket.socket()
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.conns = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.conns.append(conn)
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn):
        try:
            conn.settimeout(10)
            data = conn.recv(65536)
            if not data:
                return
            self.requests.append(data.split(b'\r\n', 1)[0].decode('latin-1'))
            if self.mode == 'drop':
                conn.close()
                return
            if self.mode == 'stall':
                time.sleep(self.total)
                return
            conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n')
            end = time.monotonic() + self.total
            while time.monotonic() < end:
                conn.sendall(b'1\r\n \r\n')
                time.sleep(self.period)
        except OSError:
            pass

    def close(self):
        for c in self.conns:
            try:
                c.close()
            except OSError:
                pass
        self.sock.close()


def _client(server):
    from azure.core.credentials import AzureNamedKeyCredential
    from azure.data.tables import TableClient
    from deadline_send import guarded_table_client
    return guarded_table_client(endpoint='http://127.0.0.1:%d/devstoreaccount1' % server.port,
                                table_name='VideoJobs', credential=AzureNamedKeyCredential('devstoreaccount1', KEY))


class _SkewClock:
    """Real UTC time plus an offset that tests can advance (models SDK preparation time)."""

    def __init__(self):
        self.offset = timedelta(0)

    def __call__(self):
        return datetime.now(timezone.utc) + self.offset


def _completion(client, clock, deadline, phases):
    import paid_job_finalization as pf
    job = type('E', (dict,), {})({'PartitionKey': 'video', 'RowKey': 'j', 'status': 'processing',
                                  'blobName': 'renders/j.mp4', 'billingStatus': 'awaiting_verified_charge',
                                  'projectId': 'p1'})
    job.metadata = {'etag': 'W/"1"'}
    return pf.finalize_paid_job(job_id='j', jobs_table=client, finance_table=None, submission_table=None,
                                expect=lambda *a: True, send_deadline=deadline, clock=clock,
                                send_phase=phases.append)


@pytest.fixture
def completion_world(monkeypatch):
    import paid_job_finalization as pf
    monkeypatch.setattr(pf, 'read_intent', lambda t, j: {'state': 'submitted', 'providerRequestId': 'r'})
    monkeypatch.setattr(pf, 'load', lambda t, k: {'projectId': 'p1', 'state': 'settled'})
    monkeypatch.setattr(pf, 'check_id', lambda v: v)
    return pf


def _get_job(client):
    job = type('E', (dict,), {})({'PartitionKey': 'video', 'RowKey': 'j', 'status': 'processing',
                                  'blobName': 'renders/j.mp4', 'billingStatus': 'awaiting_verified_charge',
                                  'projectId': 'p1'})
    job.metadata = {'etag': 'W/"1"'}
    return job


# --- completion (update_entity) ------------------------------------------------------------------
def test_completion_slow_acknowledgement_ends_at_the_cutoff_uncertain(completion_world, monkeypatch):
    pf = completion_world
    server = _Server('trickle', period=0.5)
    try:
        client = _client(server)
        monkeypatch.setattr(client, 'get_entity', lambda **kw: _get_job(client))
        clock = _SkewClock()
        phases = []
        start = time.monotonic()
        with pytest.raises(pf.FinalizationUncertain):
            _completion(client, clock, datetime.now(timezone.utc) + timedelta(seconds=2.25), phases)
        took = time.monotonic() - start
        assert took < 2.25 + 0.3, took                    # round 6: 3.003 s against 2.25 s
        time.sleep(0.3)
        assert len(server.requests) == 1 and server.requests[0].startswith('PUT ')
        assert phases == ['sending', 'uncertain']
    finally:
        server.close()


def test_completion_zero_sends_when_preparation_leaves_too_little_time(completion_world, monkeypatch):
    pf = completion_world
    server = _Server('stall')
    try:
        client = _client(server)
        monkeypatch.setattr(client, 'get_entity', lambda **kw: _get_job(client))
        clock = _SkewClock()
        policies = client._client._client._pipeline._impl_policies
        # SDK preparation (signing) uses up window time before dispatch: the hook sees < 2 s left.
        from azure.data.tables._authentication import SharedKeyCredentialPolicy
        real = SharedKeyCredentialPolicy.on_request

        def slow_sign(self, request):
            clock.offset += timedelta(seconds=9)
            return real(self, request)
        monkeypatch.setattr(SharedKeyCredentialPolicy, 'on_request', slow_sign)
        phases = []
        with pytest.raises(pf.FinalizationBlocked):
            _completion(client, clock, datetime.now(timezone.utc) + timedelta(seconds=10), phases)
        time.sleep(0.3)
        assert server.requests == [] and phases == ['not_sent']
        assert policies                                   # the real pipeline was used
    finally:
        server.close()


def test_completion_lost_acknowledgement_is_one_send_uncertain(completion_world, monkeypatch):
    pf = completion_world
    server = _Server('drop')
    try:
        client = _client(server)
        monkeypatch.setattr(client, 'get_entity', lambda **kw: _get_job(client))
        phases = []
        with pytest.raises(pf.FinalizationUncertain):
            _completion(client, _SkewClock(), datetime.now(timezone.utc) + timedelta(seconds=20), phases)
        time.sleep(0.3)
        assert len(server.requests) == 1 and phases == ['sending', 'uncertain']
    finally:
        server.close()


# --- ledger batch (submit_transaction) -----------------------------------------------------------
def _batch(client, guard):
    from finance_controls import commit
    return commit(client, [('upsert', {'PartitionKey': 'finance', 'RowKey': 'x', 'v': 1})], op_id='op-1',
                  send_guard=guard)


def test_batch_slow_answer_ends_at_the_cutoff_ambiguous():
    from deadline_send import DeadlineSend
    from finance_controls import AmbiguousCommit
    server = _Server('trickle', period=0.5)
    try:
        client = _client(server)
        phases = []
        guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=2.25), on_phase=phases.append)
        start = time.monotonic()
        with pytest.raises(AmbiguousCommit):
            _batch(client, guard)
        assert time.monotonic() - start < 2.25 + 0.3
        time.sleep(0.3)
        assert len(server.requests) == 1 and server.requests[0].startswith('POST ') and '$batch' in server.requests[0]
        assert phases == ['sending']
    finally:
        server.close()


def test_batch_zero_sends_when_preparation_crosses_the_cutoff(monkeypatch):
    from deadline_send import DeadlineSend
    from finance_controls import FinanceDenied
    server = _Server('stall')
    try:
        client = _client(server)
        clock = _SkewClock()
        from azure.data.tables._authentication import SharedKeyCredentialPolicy
        real = SharedKeyCredentialPolicy.on_request

        def slow_sign(self, request):
            clock.offset += timedelta(seconds=9)
            return real(self, request)
        monkeypatch.setattr(SharedKeyCredentialPolicy, 'on_request', slow_sign)
        phases = []
        guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=10), clock=clock, on_phase=phases.append)
        with pytest.raises(FinanceDenied):
            _batch(client, guard)
        time.sleep(0.3)
        assert server.requests == [] and phases == [] and guard.sent is False
    finally:
        server.close()


def test_batch_lost_acknowledgement_is_one_send_ambiguous_never_retried():
    from deadline_send import DeadlineSend
    from finance_controls import AmbiguousCommit
    server = _Server('drop')
    try:
        client = _client(server)
        guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=20))
        with pytest.raises(AmbiguousCommit):
            _batch(client, guard)
        time.sleep(0.3)
        assert len(server.requests) == 1 and guard.sent is True and guard.dispatches == 1
    finally:
        server.close()


def test_batch_already_past_the_cutoff_sends_nothing():
    from deadline_send import DeadlineSend
    from finance_controls import FinanceDenied
    server = _Server('stall')
    try:
        client = _client(server)
        guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=1))
        with pytest.raises(FinanceDenied):
            _batch(client, guard)
        time.sleep(0.2)
        assert server.requests == []
    finally:
        server.close()


# --- the guard itself ----------------------------------------------------------------------------
def test_a_worker_fenced_at_the_deadline_can_never_dispatch_later():
    import types
    from deadline_send import DeadlineSend, NotSent
    release = threading.Event()
    dispatched = []
    guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=2.5))

    def slow_prepare(**options):
        from deadline_send import emulate_dispatch
        release.wait(5)                                   # still preparing when the caller gives up
        emulate_dispatch(dict(options))
        dispatched.append(1)
    start = time.monotonic()
    with pytest.raises(NotSent):
        guard.call(slow_prepare)
    assert time.monotonic() - start < 2.5 + 0.3
    release.set()
    time.sleep(0.3)
    assert dispatched == [] and guard.sent is False and guard.fenced is True


def test_a_second_dispatch_is_refused():
    import types
    from deadline_send import DeadlineSend
    guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=20))
    from deadline_send import emulate_dispatch

    def twice(**options):
        emulate_dispatch(dict(options))
        emulate_dispatch(dict(options))
    with pytest.raises(Exception) as info:
        guard.call(twice)
    assert getattr(info.value, 'dispatched', None) is True and guard.dispatches == 2


def test_a_worker_resuming_after_its_caller_gave_up_never_starts_the_get():
    """Settle review 6 (Low): abandonment and the deadline are rechecked immediately before the GET."""
    from fal_billing_capture import CaptureFailed, _read_page
    calls = []

    class S:
        def request(self, *a, **kw):
            calls.append(a)
            raise AssertionError('GET started')
    now = datetime.now(timezone.utc)
    with pytest.raises(CaptureFailed):
        _read_page(S(), 'https://x', 'k:v', 5, now + timedelta(seconds=30), lambda: now, {'abandoned': True})
    with pytest.raises(CaptureFailed):
        _read_page(S(), 'https://x', 'k:v', 5, now - timedelta(seconds=1), lambda: now, {})
    assert calls == []


# --- pre-review (round 7), M1: an auth-challenge resend is checked too ----------------------------
def test_auth_challenge_resend_after_the_cutoff_never_reaches_the_server():
    """BearerTokenChallengePolicy resends after a 401 challenge; azure-core pops raw_request_hook after
    its first call, so only DeadlineGuardPolicy (per-retry) sees that resend. A slow re-auth crosses the
    cutoff: the caller reports uncertain at the cutoff and NO second request ever arrives."""
    from azure.core.credentials import AccessToken
    from azure.core.pipeline.transport import RequestsTransport
    from azure.data.tables import TableClient, UpdateMode
    from deadline_send import DeadlineSend, SentUncertain, guarded_table_client
    reqs = []
    srv = socket.socket()
    srv.bind(('127.0.0.1', 0))
    srv.listen(5)
    port = srv.getsockname()[1]

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            data = b''
            c.settimeout(5)
            while b'\r\n\r\n' not in data:
                data += c.recv(65536)
            reqs.append(time.monotonic())
            if len(reqs) == 1:
                c.sendall(b'HTTP/1.1 401 Unauthorized\r\nWWW-Authenticate: Bearer authorization_uri='
                          b'"https://login.microsoftonline.com/othertenant", resource="https://storage.azure.com"'
                          b'\r\nContent-Length: 0\r\n\r\n')
            else:
                c.sendall(b'HTTP/1.1 204 No Content\r\nETag: W/"x"\r\nContent-Length: 0\r\n\r\n')
            c.close()
    threading.Thread(target=serve, daemon=True).start()

    class Cred:
        def get_token(self, *scopes, **kw):
            if kw.get('tenant_id'):
                time.sleep(3.0)                           # slow re-auth crosses the cutoff
            return AccessToken('t', int(time.time()) + 3600)

    class T(RequestsTransport):
        def send(self, request, **kw):
            request.url = request.url.replace('https://acct.table.core.windows.net', 'http://127.0.0.1:%d' % port)
            return super().send(request, **kw)
    try:
        tc = guarded_table_client(endpoint='https://acct.table.core.windows.net', table_name='VideoJobs',
                                  credential=Cred(), inner_transport=T())
        guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=2.6))
        start = time.monotonic()
        with pytest.raises(SentUncertain):
            guard.call(lambda **o: tc.update_entity({'PartitionKey': 'p', 'RowKey': 'r'}, mode=UpdateMode.REPLACE, **o))
        assert time.monotonic() - start < 2.6 + 0.3
        time.sleep(3.5)                                   # let the re-auth finish and the resend be attempted
        assert len(reqs) == 1                             # the resend was refused before the transport
        assert guard.dispatches == 2 and guard.fenced is True
    finally:
        srv.close()


def test_a_client_without_the_guard_policy_sends_nothing():
    from deadline_send import DeadlineSend, NotSent
    from azure.core.credentials import AzureNamedKeyCredential
    from azure.data.tables import TableClient, UpdateMode
    server = _Server('stall')
    try:
        bare = TableClient(endpoint='http://127.0.0.1:%d/devstoreaccount1' % server.port, table_name='VideoJobs',
                           credential=AzureNamedKeyCredential('devstoreaccount1', KEY))
        guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=20))
        with pytest.raises(NotSent):
            guard.call(lambda **o: bare.update_entity({'PartitionKey': 'p', 'RowKey': 'r'}, mode=UpdateMode.REPLACE, **o))
        time.sleep(0.2)
        assert server.requests == [] and guard.sent is False
    finally:
        server.close()




# --- round 8 (review 7): the PRODUCTION factory's client is the first acceptance gate -------------------
class _Rewrite:
    """Inner transport for the production client: rewrites the account URL to the loopback server."""

    def __init__(self, port):
        from deadline_send import GatedRequestsTransport
        self.real = GatedRequestsTransport()      # round 9: the production inner transport (first-write gate)
        self.gated_inner = self.real
        self.port = port

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def open(self):
        pass

    def close(self):
        pass

    def send(self, request, **kw):
        request.url = request.url.replace('https://sttextvideo1794671698.table.core.windows.net',
                                          'http://127.0.0.1:%d' % self.port)
        return self.real.send(request, **kw)


def _production_table(monkeypatch, server, slow_tenant_auth=0.0):
    """The exact Tables client owner_file_deps() returns (what 0025 uses), with only its innermost network
    transport pointed at the loopback server."""
    import one_clip_collect_cli as cc
    from azure.core.credentials import AccessToken
    from one_clip_collect import APPROVED_OWNER_OID

    class Cred:
        def get_token(self, *a, **k):
            if k.get('tenant_id') and slow_tenant_auth:
                time.sleep(slow_tenant_auth)
            return AccessToken('t', int(time.time()) + 3600)
    monkeypatch.setattr(cc, '_OwnerBoundCredential', lambda inner, oid: inner)
    deps = cc.owner_file_deps(APPROVED_OWNER_OID, environ={}, credential=Cred())
    table = deps['jobs_table']
    from deadline_send import GuardTransport, has_guard
    assert has_guard(table)                               # the returned client itself carries the guard
    pipeline = table._client._client._pipeline
    assert isinstance(pipeline._transport, GuardTransport)
    pipeline._transport._inner = _Rewrite(server.port)
    return table, deps


def test_production_client_completion_slow_ack_is_uncertain_at_the_cutoff(completion_world, monkeypatch):
    pf = completion_world
    server = _Server('trickle', period=0.5)
    try:
        table, _ = _production_table(monkeypatch, server)
        monkeypatch.setattr(table, 'get_entity', lambda **kw: _get_job(table))
        phases = []
        start = time.monotonic()
        with pytest.raises(pf.FinalizationUncertain):
            _completion(table, _SkewClock(), datetime.now(timezone.utc) + timedelta(seconds=2.25), phases)
        assert time.monotonic() - start < 2.25 + 0.3
        time.sleep(0.3)
        assert len(server.requests) == 1 and server.requests[0].startswith('PUT ')
    finally:
        server.close()


def test_production_client_ledger_batch_one_send_and_ambiguous_on_lost_ack(monkeypatch):
    from deadline_send import DeadlineSend
    from finance_controls import AmbiguousCommit
    server = _Server('drop')
    try:
        table, _ = _production_table(monkeypatch, server)
        guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=20))
        with pytest.raises(AmbiguousCommit):
            _batch(table, guard)
        time.sleep(0.3)
        assert len(server.requests) == 1 and '$batch' in server.requests[0] and guard.dispatches == 1
    finally:
        server.close()


def test_production_client_ledger_batch_zero_sends_when_signing_crosses_the_cutoff(monkeypatch):
    from deadline_send import DeadlineSend
    from finance_controls import FinanceDenied
    from azure.core.pipeline.policies import BearerTokenCredentialPolicy
    server = _Server('stall')
    try:
        table, _ = _production_table(monkeypatch, server)
        clock = _SkewClock()
        real = BearerTokenCredentialPolicy.on_request

        def slow_auth(self, request):
            clock.offset += timedelta(seconds=9)
            return real(self, request)
        monkeypatch.setattr(BearerTokenCredentialPolicy, 'on_request', slow_auth)
        guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=10), clock=clock)
        with pytest.raises(FinanceDenied):
            _batch(table, guard)
        time.sleep(0.2)
        assert server.requests == [] and guard.sent is False
    finally:
        server.close()


def test_production_client_auth_challenge_resend_never_reaches_the_server(monkeypatch):
    from azure.data.tables import UpdateMode
    from deadline_send import DeadlineSend, SentUncertain
    reqs = []
    srv = socket.socket()
    srv.bind(('127.0.0.1', 0))
    srv.listen(5)

    class P:
        port = srv.getsockname()[1]

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            data = b''
            c.settimeout(5)
            while b'\r\n\r\n' not in data:
                data += c.recv(65536)
            reqs.append(time.monotonic())
            c.sendall(b'HTTP/1.1 401 Unauthorized\r\nWWW-Authenticate: Bearer authorization_uri='
                      b'"https://login.microsoftonline.com/othertenant", resource="https://storage.azure.com"'
                      b'\r\nContent-Length: 0\r\n\r\n')
            c.close()
    threading.Thread(target=serve, daemon=True).start()
    try:
        table, _ = _production_table(monkeypatch, P, slow_tenant_auth=3.0)
        guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=2.6))
        with pytest.raises(SentUncertain):
            guard.call(lambda **o: table.update_entity({'PartitionKey': 'p', 'RowKey': 'r'}, mode=UpdateMode.REPLACE, **o))
        time.sleep(3.5)
        assert len(reqs) == 1 and guard.fenced is True
    finally:
        srv.close()


# --- round 8: admission is in the transport -------------------------------------------------------------
def test_a_transmission_paused_before_admission_never_sends_after_the_fence(monkeypatch):
    import deadline_send as ds
    from deadline_send import DeadlineSend, NotSent
    from azure.data.tables import UpdateMode
    server = _Server('stall')
    try:
        table = _client(server)
        real = ds.DeadlineSend._transmit

        def late(self, send, kwargs, *rest):
            time.sleep(3.0)                               # the worker is still before admission at the cutoff
            return real(self, send, kwargs, *rest)
        monkeypatch.setattr(ds.DeadlineSend, '_transmit', late)
        guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=2.5))
        start = time.monotonic()
        with pytest.raises(NotSent):
            guard.call(lambda **o: table.update_entity({'PartitionKey': 'p', 'RowKey': 'r'}, mode=UpdateMode.REPLACE, **o))
        assert time.monotonic() - start < 2.5 + 0.3
        time.sleep(1.5)                                   # the worker resumes, is refused at admission
        assert server.requests == [] and guard.sent is False and guard.fenced is True
    finally:
        server.close()


def test_a_transmission_admitted_but_not_yet_writing_at_the_fence_is_not_sent(monkeypatch):
    """Round 9 (review 8): admission is no longer the write boundary for the production transport. A write
    admitted but stalled before its first request byte at the cutoff is NOT SENT, and when it resumes the
    first-write gate refuses it (round 8 reported this case conservatively uncertain)."""
    from deadline_send import DeadlineSend, NotSent
    from azure.data.tables import UpdateMode
    server = _Server('stall')
    try:
        table = _client(server)
        inner = table._client._client._pipeline._transport._inner
        real = inner.send

        def slow_connect(request, **kw):
            time.sleep(3.0)                               # admitted, then slow before any byte leaves
            return real(request, **kw)
        monkeypatch.setattr(inner, 'send', slow_connect)
        guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=2.5))
        with pytest.raises(NotSent):
            guard.call(lambda **o: table.update_entity({'PartitionKey': 'p', 'RowKey': 'r'}, mode=UpdateMode.REPLACE, **o))
        assert guard.sent is True and guard.written is False and guard.fenced is True
        time.sleep(1.5)
        assert server.requests == []                      # the resumed write was refused at its first byte
    finally:
        server.close()


def test_a_client_without_the_guard_transport_sends_nothing():
    from azure.core.credentials import AzureNamedKeyCredential
    from azure.data.tables import TableClient, UpdateMode
    from deadline_send import DeadlineGuardPolicy, DeadlineSend, NotSent
    server = _Server('stall')
    try:
        policy_only = TableClient(endpoint='http://127.0.0.1:%d/devstoreaccount1' % server.port, table_name='VideoJobs',
                                  credential=AzureNamedKeyCredential('devstoreaccount1', KEY),
                                  per_retry_policies=[DeadlineGuardPolicy()])
        guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=20))
        with pytest.raises(NotSent):
            guard.call(lambda **o: policy_only.update_entity({'PartitionKey': 'p', 'RowKey': 'r'}, mode=UpdateMode.REPLACE, **o))
        time.sleep(0.2)
        assert server.requests == []
    finally:
        server.close()


# --- round 8: a 409/412 on the guarded batch is a definite rejection, with no extra read ----------------
class _StatusServer(_Server):
    def __init__(self, status):
        self.status = status
        super().__init__('custom')

    def _one(self, conn):
        try:
            conn.settimeout(10)
            data = conn.recv(65536)
            if not data:
                return
            self.requests.append(data.split(b'\r\n', 1)[0].decode('latin-1'))
            body = b'{"odata.error":{"code":"UpdateConditionNotSatisfied","message":{"value":"x"}}}'
            conn.sendall(b'HTTP/1.1 %d X\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n'
                         % (self.status, len(body)) + body)
            conn.close()
        except OSError:
            pass


@pytest.mark.parametrize('status', [409, 412])
def test_guarded_batch_conflict_is_a_rejection_without_an_audit_read(status):
    from deadline_send import DeadlineSend
    from finance_controls import FinanceConflict, FinanceDenied
    server = _StatusServer(status)
    try:
        table = _client(server)
        guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=2.25))
        start = time.monotonic()
        with pytest.raises(FinanceConflict if status == 412 else FinanceDenied):
            _batch(table, guard)
        assert time.monotonic() - start < 2.25
        time.sleep(0.2)
        assert len(server.requests) == 1 and server.requests[0].startswith('POST ')   # no audit GET
    finally:
        server.close()
