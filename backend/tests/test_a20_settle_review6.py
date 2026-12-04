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
    return TableClient(endpoint='http://127.0.0.1:%d/devstoreaccount1' % server.port, table_name='VideoJobs',
                       credential=AzureNamedKeyCredential('devstoreaccount1', KEY))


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
        release.wait(5)                                   # still preparing when the caller gives up
        options['raw_request_hook'](types.SimpleNamespace(context=types.SimpleNamespace(options={})))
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
    req = types.SimpleNamespace(context=types.SimpleNamespace(options={}))

    def twice(**options):
        options['raw_request_hook'](req)
        options['raw_request_hook'](req)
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
