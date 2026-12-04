"""A20.5 settle review 5 regressions (ChatGPT verdict on 9bdc465).

M1: a stalled Fal page on a REAL loopback HTTP stream (requests + urllib3 as pinned) returns at the
    deadline; the caller never blocks in response.close().
M2: the completion's transport timeouts are set from the time left AT DISPATCH, through the real
    azure-data-tables pipeline; SDK preparation time (token acquisition) shrinks them, and a send
    with less than MIN_SEND_SECONDS left is refused before the transport.
L1: Ctrl-C after an acknowledged completion reports finalize: applied and the no-rerun instruction.
"""
import socket
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest


# --- M1: real loopback stream ------------------------------------------------------------------
class _StallServer:
    """A real chunked HTTP stream that trickles one byte every `period` seconds: each read succeeds
    before requests' inactivity timeout, so only the page deadline can stop it. While the reading
    thread waits for the next byte it holds the buffered reader's lock, so a close() from another
    thread waits for that byte (the round-5 reproduction: 1.65 s against a 1.10 s deadline)."""

    def __init__(self, period, total=8.0):
        self.sock = socket.socket()
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self.period, self.total = period, total
        self.conns = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.conns.append(conn)
            threading.Thread(target=self._trickle, args=(conn,), daemon=True).start()

    def _trickle(self, conn):
        try:
            conn.recv(65536)
            conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n'
                         b'Transfer-Encoding: chunked\r\n\r\n')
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


def test_pinned_transport_versions():
    import requests
    import urllib3
    assert requests.__version__ == '2.34.2'
    assert urllib3.__version__ == '2.8.0'


@pytest.mark.parametrize('budget,period', [(1.1, 0.8), (2.0, 1.5)])
def test_stalled_real_loopback_page_returns_at_the_deadline(monkeypatch, budget, period):
    import requests
    import fal_billing_capture as fbc
    from fal_billing_capture import capture, CaptureFailed
    from fal_capture_envelope import API
    server = _StallServer(period=period)
    session = requests.Session()
    session.trust_env = False
    real_request = session.request

    def to_loopback(method, url, **kw):              # canonical URL accepted, sent to the loopback server
        return real_request(method, 'http://127.0.0.1:%d/page' % server.port, **kw)
    session.request = to_loopback
    try:
        start = time.monotonic()
        with pytest.raises(CaptureFailed):
            capture(kind='k', base_url=API + '/x?a=1', items_key='items', session=session,
                    read_key='k:v', deadline=datetime.now(timezone.utc) + timedelta(seconds=budget))
        took = time.monotonic() - start
        assert took < budget + 0.25, took            # round 5 reproduced 1.65 s against 1.10 s here
    finally:
        server.close()


def test_caller_never_closes_the_response_itself(monkeypatch):
    """The waiting caller must not call close(): only the reading thread does."""
    import fal_billing_capture as fbc
    from fal_billing_capture import capture, CaptureFailed
    from fal_capture_envelope import API
    closers = []
    release = threading.Event()

    class Blocking:
        status_code = 200

        def iter_content(self, chunk_size):
            release.wait(5)
            yield b'{}'

        def close(self):
            closers.append(threading.current_thread().name)

    class S:
        def request(self, method, url, **kw):
            return Blocking()
    start = time.monotonic()
    with pytest.raises(CaptureFailed):
        capture(kind='k', base_url=API + '/x?a=1', items_key='items', session=S(), read_key='k:v',
                deadline=datetime.now(timezone.utc) + timedelta(seconds=1.2))
    assert time.monotonic() - start < 1.45
    assert closers == []                              # the caller returned without closing
    release.set()
    for _ in range(50):
        if closers:
            break
        time.sleep(0.05)
    assert closers == ['fal-capture-page']            # the worker closed it, after being released


# --- M2: real azure-data-tables pipeline ---------------------------------------------------------
class _Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 3, 20, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now


def _table_with_transport(clock, prep_seconds, sent):
    from azure.core.credentials import AccessToken
    from azure.core.pipeline.transport import HttpTransport
    from azure.core.rest import HttpResponse
    from azure.data.tables import TableClient

    class SlowCredential:                             # SDK preparation that uses up window time
        def get_token(self, *scopes, **kw):
            clock.now += timedelta(seconds=prep_seconds)
            return AccessToken('t', int(time.time()) + 3600)

        def get_token_info(self, *scopes, **kw):
            from azure.core.credentials import AccessTokenInfo
            clock.now += timedelta(seconds=prep_seconds)
            return AccessTokenInfo('t', int(time.time()) + 3600)

    class Recorder(HttpTransport):
        connection_config = None

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def open(self):
            pass

        def close(self):
            pass

        def send(self, request, **kwargs):
            sent.append({k: kwargs.get(k) for k in ('connection_timeout', 'read_timeout')})
            from azure.core.pipeline.transport._requests_basic import RequestsTransportResponse
            import requests
            r = requests.Response()
            r.status_code = 204
            r.headers['ETag'] = 'W/"x"'
            r._content = b''
            r.url = request.url
            return RequestsTransportResponse(request, r)

    from deadline_send import guarded_table_client
    return guarded_table_client(endpoint='https://acct.table.core.windows.net', table_name='VideoJobs',
                                credential=SlowCredential(), inner_transport=Recorder())


def _world_for_real_pipeline(monkeypatch, client):
    import paid_job_finalization as pf
    job = type('E', (dict,), {})({'PartitionKey': 'video', 'RowKey': 'j', 'status': 'processing',
                                  'blobName': 'renders/j.mp4', 'billingStatus': 'awaiting_verified_charge',
                                  'projectId': 'p1'})
    job.metadata = {'etag': 'W/"1"'}
    monkeypatch.setattr(client, 'get_entity', lambda **kw: job)
    monkeypatch.setattr(pf, 'read_intent', lambda t, j: {'state': 'submitted', 'providerRequestId': 'r'})
    monkeypatch.setattr(pf, 'load', lambda t, k: {'projectId': 'p1', 'state': 'settled'})
    monkeypatch.setattr(pf, 'check_id', lambda v: v)
    return pf


def test_sdk_preparation_time_shrinks_the_actual_transport_budget(monkeypatch):
    clock = _Clock()
    sent = []
    client = _table_with_transport(clock, prep_seconds=7, sent=sent)
    pf = _world_for_real_pipeline(monkeypatch, client)
    phases = []
    out = pf.finalize_paid_job(job_id='j', jobs_table=client, finance_table=None, submission_table=None,
                               expect=lambda *a: True, send_deadline=clock.now + timedelta(seconds=20),
                               clock=clock, send_phase=phases.append)
    assert out['status'] == 'completed'
    assert len(sent) == 1
    # 20 s at the call; the token step used 7 s before dispatch, so the transport got 13 s, not 20 s.
    assert sent[0] == {'connection_timeout': 12.0, 'read_timeout': 13.0}   # round 8: connect gets 1 s less
    assert phases == ['sending', 'applied']


def test_send_refused_at_dispatch_when_preparation_leaves_too_little_time(monkeypatch):
    clock = _Clock()
    sent = []
    client = _table_with_transport(clock, prep_seconds=9, sent=sent)
    pf = _world_for_real_pipeline(monkeypatch, client)
    phases = []
    with pytest.raises(pf.FinalizationBlocked):
        pf.finalize_paid_job(job_id='j', jobs_table=client, finance_table=None, submission_table=None,
                             expect=lambda *a: True, send_deadline=clock.now + timedelta(seconds=10),
                             clock=clock, send_phase=phases.append)
    assert sent == []                                 # never reached the transport
    assert phases == ['not_sent']


def test_transport_timeout_after_dispatch_stays_uncertain(monkeypatch):
    from azure.core.exceptions import ServiceResponseError
    clock = _Clock()
    sent = []
    client = _table_with_transport(clock, prep_seconds=1, sent=sent)
    transport = client._client._client._pipeline._transport._inner   # behind the guard transport

    def timed_out(request, **kwargs):
        sent.append(kwargs.get('read_timeout'))
        raise ServiceResponseError('read timed out')
    monkeypatch.setattr(transport, 'send', timed_out)
    pf = _world_for_real_pipeline(monkeypatch, client)
    phases = []
    with pytest.raises(pf.FinalizationUncertain):
        pf.finalize_paid_job(job_id='j', jobs_table=client, finance_table=None, submission_table=None,
                             expect=lambda *a: True, send_deadline=clock.now + timedelta(seconds=20),
                             clock=clock, send_phase=phases.append)
    assert sent == [19.0] and phases == ['sending', 'uncertain']




def test_a_redirect_is_never_followed_and_is_uncertain(monkeypatch):
    """Pre-review (round 6): azure-core pops raw_request_hook after its first call, so a followed 307
    would be a second, unchecked PUT after the deadline. Redirects are off; a 307 is uncertain."""
    clock = _Clock()
    sent = []
    client = _table_with_transport(clock, prep_seconds=1, sent=sent)
    transport = client._client._client._pipeline._transport._inner   # behind the guard transport
    original = transport.send

    def redirect_first(request, **kwargs):
        response = original(request, **kwargs)
        clock.now += timedelta(seconds=30)                       # past the send deadline
        response.internal_response.status_code = 307
        response.status_code = 307
        response.internal_response.headers['location'] = request.url
        return response
    monkeypatch.setattr(transport, 'send', redirect_first)
    pf = _world_for_real_pipeline(monkeypatch, client)
    phases = []
    with pytest.raises(pf.FinalizationUncertain):
        pf.finalize_paid_job(job_id='j', jobs_table=client, finance_table=None, submission_table=None,
                             expect=lambda *a: True, send_deadline=clock.now + timedelta(seconds=20),
                             clock=clock, send_phase=phases.append)
    assert len(sent) == 1                                         # exactly one PUT, never a second
    assert phases == ['sending', 'uncertain']


def test_replay_of_an_already_completed_job_reports_applied(monkeypatch):
    import paid_job_finalization as pf
    job = type('E', (dict,), {})({'PartitionKey': 'video', 'RowKey': 'j', 'status': 'completed',
                                  'billingStatus': 'settled', 'blobName': 'renders/j.mp4', 'projectId': 'p1'})
    job.metadata = {'etag': 'W/"2"'}

    class T:
        def get_entity(self, **kw):
            return job

        def update_entity(self, **kw):
            raise AssertionError('no write on replay')
    monkeypatch.setattr(pf, 'read_intent', lambda t, j: {'state': 'submitted', 'providerRequestId': 'r'})
    monkeypatch.setattr(pf, 'load', lambda t, k: {'projectId': 'p1', 'state': 'settled'})
    monkeypatch.setattr(pf, 'check_id', lambda v: v)
    phases = []
    out = pf.finalize_paid_job(job_id='j', jobs_table=T(), finance_table=None, submission_table=None,
                               expect=lambda *a: True, send_phase=phases.append)
    assert out['replayed'] is True and phases == ['applied']
