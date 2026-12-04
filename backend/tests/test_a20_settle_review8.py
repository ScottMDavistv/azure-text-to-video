"""A20.5 settle review 8 regressions (ChatGPT verdict on 0f4b077 / 9b892be, four Mediums).

Through the PRODUCTION factory's client (owner_file_deps(), the exact Tables client 0025 uses; only its
innermost network hop rewritten to a loopback server that counts what it receives):
  M1  a name-resolution (DNS) stall that outlives the cutoff is never followed by a request: the caller
      reports not-sent, and when resolution finally returns the first-write gate refuses -- zero requests;
  M2  Ctrl-C right after the worker starts (before admission) fences the write: the caller unwinds with no
      'sending' phase and the worker, when it resumes, sends nothing;
  M3  a result that completed after the cutoff is never used, even if the worker already exited
      (settlement: uncertain if bytes may have left, otherwise not sent; A12: UNVERIFIED).
"""
import socket
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from test_a20_settle_review6 import (_Server, _SkewClock, _batch, _completion, _get_job,  # noqa: F401
                                     _production_table, completion_world)


class _SlowDNS:
    """Holds every getaddrinfo() call until released (models a stalled resolver)."""

    def __init__(self, monkeypatch):
        import urllib3.util.connection as uc
        self.release = threading.Event()
        self.calls = 0
        real = socket.getaddrinfo

        def slow(*a, **k):
            self.calls += 1
            self.release.wait(30)
            return real(*a, **k)
        monkeypatch.setattr(uc.socket, 'getaddrinfo', slow)


# --- M1: DNS stall ----------------------------------------------------------------------------------------
def test_production_completion_dns_stall_past_the_cutoff_sends_nothing(completion_world, monkeypatch):
    pf = completion_world
    server = _Server('stall')
    try:
        table, _ = _production_table(monkeypatch, server)
        monkeypatch.setattr(table, 'get_entity', lambda **kw: _get_job(table))
        dns = _SlowDNS(monkeypatch)
        phases = []
        start = time.monotonic()
        with pytest.raises(pf.FinalizationBlocked):       # not sent: no request byte left before the fence
            _completion(table, _SkewClock(), datetime.now(timezone.utc) + timedelta(seconds=2.5), phases)
        assert time.monotonic() - start < 2.5 + 0.3
        assert dns.calls == 1 and phases == ['not_sent']
        dns.release.set()                                 # resolution returns after the fence
        time.sleep(1.0)
        assert server.requests == []                      # round 8: the first PUT arrived here
    finally:
        server.close()


def test_production_ledger_batch_dns_stall_past_the_cutoff_sends_nothing(monkeypatch):
    from deadline_send import DeadlineSend
    from finance_controls import FinanceDenied
    server = _Server('stall')
    try:
        table, _ = _production_table(monkeypatch, server)
        dns = _SlowDNS(monkeypatch)
        phases = []
        guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=2.5), on_phase=phases.append)
        with pytest.raises(FinanceDenied):
            _batch(table, guard)
        assert guard.sent is True and guard.written is False and guard.fenced is True and phases == []
        dns.release.set()
        time.sleep(1.0)
        assert server.requests == []
    finally:
        server.close()


def test_production_ledger_batch_dns_slow_but_in_time_sends_once(monkeypatch):
    """The gate does not block a normal write: resolution returns with time left -> exactly one POST."""
    from deadline_send import DeadlineSend
    from finance_controls import AmbiguousCommit
    server = _Server('drop')
    try:
        table, _ = _production_table(monkeypatch, server)
        dns = _SlowDNS(monkeypatch)
        threading.Timer(0.5, dns.release.set).start()
        phases = []
        guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=20), on_phase=phases.append)
        with pytest.raises(AmbiguousCommit):              # the server drops the connection: lost ack
            _batch(table, guard)
        time.sleep(0.3)
        assert len(server.requests) == 1 and '$batch' in server.requests[0] and phases == ['sending']
    finally:
        server.close()


def test_production_write_too_close_to_the_cutoff_after_connect_is_refused(monkeypatch):
    """Resolution leaves the write under MIN_WRITE_SECONDS before the cutoff: refused at the first byte."""
    from deadline_send import DeadlineSend
    from finance_controls import FinanceDenied
    server = _Server('stall')
    try:
        table, _ = _production_table(monkeypatch, server)
        dns = _SlowDNS(monkeypatch)
        threading.Timer(1.8, dns.release.set).start()     # 2.5 s window: 0.7 s left at the first byte
        guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=2.5))
        with pytest.raises(FinanceDenied):
            _batch(table, guard)
        time.sleep(1.0)
        assert server.requests == [] and guard.written is False
    finally:
        server.close()


# --- M2: Ctrl-C during worker startup ------------------------------------------------------------------
def test_interrupt_after_worker_start_fences_before_admission(monkeypatch):
    import deadline_send as ds
    from deadline_send import DeadlineSend
    server = _Server('stall')
    try:
        table, _ = _production_table(monkeypatch, server)
        real_transmit = ds.DeadlineSend._transmit

        def paused(self, *a):
            time.sleep(1.0)                               # the worker is before admission when Ctrl-C lands
            return real_transmit(self, *a)
        monkeypatch.setattr(ds.DeadlineSend, '_transmit', paused)

        class InterruptingThread(threading.Thread):
            def start(self):
                super().start()
                raise KeyboardInterrupt                   # after start(), before the wait loop
        monkeypatch.setattr(ds.threading, 'Thread', InterruptingThread)
        phases = []
        guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=20), on_phase=phases.append)
        with pytest.raises(KeyboardInterrupt):
            _batch(table, guard)
        assert guard.fenced is True and guard.written is False and phases == []
        time.sleep(2.0)                                   # the worker resumes and is refused
        assert server.requests == [] and guard.sent is False
    finally:
        server.close()


def test_interrupted_settlement_receipt_derives_from_the_fenced_state():
    """settle_one_clip reports ledger from the phase the guard records under its lock: an interruption
    before the first request byte is not_written, and nothing can be written afterwards."""
    from deadline_send import DeadlineSend
    progress = {'ledger': 'not_written'}
    guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=20),
                         on_phase=lambda p: progress.__setitem__('ledger', p))
    guard.sent = True
    guard._gated = True
    assert guard._fence() is False and progress['ledger'] == 'not_written'
    from deadline_send import _Refused
    with pytest.raises(_Refused):
        guard.first_write()
    assert progress['ledger'] == 'not_written'


# --- M3: late results -------------------------------------------------------------------------------------
class _Mono:
    def __init__(self):
        self.offset = 0.0

    def __call__(self):
        return time.monotonic() + self.offset


def test_a_late_acknowledgement_is_never_used():
    from deadline_send import DeadlineSend, SentUncertain, emulate_dispatch
    mono = _Mono()
    guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=5), monotonic=mono)

    def write(**options):
        emulate_dispatch(options)                         # ungated fake: admission counts as written
        time.sleep(0.1)                                   # the caller is waiting in join()
        mono.offset += 10.0                               # the acknowledgement completes after the cutoff
        return {'etag': 'W/"2"'}                          # ... and the worker exits before the caller looks
    with pytest.raises(SentUncertain):
        guard.call(write)
    assert guard.fenced is True


def test_a_late_failure_before_any_byte_is_not_sent():
    from deadline_send import DeadlineSend, NotSent
    mono = _Mono()
    guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=5), monotonic=mono)

    def write(**options):
        mono.offset += 10.0
        raise ConnectionError('resolver gave up')
    with pytest.raises(NotSent):
        guard.call(write)
    assert guard.fenced is True and guard.written is False


def test_a12_late_pass_is_unverified():
    from one_clip_playback_check import bounded
    mono = _Mono()

    def check():
        mono.offset += 10.0                               # PASS completes after the read cutoff
        return {'result': 'PASS'}
    out = bounded(check, datetime.now(timezone.utc) + timedelta(seconds=5), monotonic=mono)
    assert out['result'] == 'UNVERIFIED'


def test_a12_in_time_pass_is_kept():
    from one_clip_playback_check import bounded
    out = bounded(lambda: {'result': 'PASS'}, datetime.now(timezone.utc) + timedelta(seconds=5))
    assert out == {'result': 'PASS'}


# --- the gate's own contract ----------------------------------------------------------------------------
def test_production_transport_is_gated_and_stays_gated_after_reopen():
    from deadline_send import GatedRequestsTransport, GuardTransport, _is_gated
    from azure.core.pipeline.transport import RequestsTransport
    gt = GuardTransport()
    assert _is_gated(gt._inner)
    gt._inner.open()
    assert _is_gated(gt._inner)
    for adapter in gt._inner.session.adapters.values():
        assert type(adapter).__name__ == 'GatedAdapter'
    gt._inner.close()
    with pytest.raises(ValueError):
        gt._inner.open()                                  # azure-core never reopens a closed transport
    assert not _is_gated(RequestsTransport())             # a plain transport is ungated (conservative)
    with pytest.raises(ValueError):
        GatedRequestsTransport(session=object())


def test_gate_refuses_a_second_connection_and_after_the_fence():
    from deadline_send import DeadlineSend, _Refused
    guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=20))
    guard.sent = True
    guard._gated = True
    guard.first_write()
    with pytest.raises(_Refused):
        guard.first_write()                               # one connection carries the write, ever
    other = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=20))
    other.sent = True
    other._gated = True
    assert other._fence() is False
    with pytest.raises(_Refused):
        other.first_write()


def test_ungated_inner_transport_is_conservative():
    """A custom inner transport cannot prove where its bytes leave: admission counts as written."""
    from deadline_send import DeadlineSend, emulate_dispatch
    guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=20))
    emulate_dispatch(guard.options())
    assert guard.written is True and guard._fence() is True


# --- round 9 pre-review (Medium): a proxy CONNECT tunnel must not spend the gate before TLS -------------
def test_proxy_tunnel_stalled_tls_past_the_cutoff_is_not_sent(monkeypatch):
    """HTTPS through an HTTP proxy (trust_env picks HTTPS_PROXY): the CONNECT line is connection setup. The
    proxy accepts the tunnel and then stalls the TLS handshake (the handshake times out inside the window,
    because the connect timeout is the time left minus the margin): nothing was marked written, so the
    outcome is not sent -- not "may have been written" -- and no phase was recorded. Before the fix the
    CONNECT line spent the gate, so any later stall or failure was uncertain and later bytes went ungated."""
    from azure.core.credentials import AccessToken
    from azure.data.tables import UpdateMode
    from deadline_send import DeadlineSend, NotSent, guarded_table_client
    seen = []
    srv = socket.socket()
    srv.bind(('127.0.0.1', 0))
    srv.listen(4)

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            data = b''
            c.settimeout(10)
            while b'\r\n\r\n' not in data:
                chunk = c.recv(65536)
                if not chunk:
                    break
                data += chunk
            seen.append(data.split(b'\r\n', 1)[0].decode('latin-1'))
            c.sendall(b'HTTP/1.1 200 Connection established\r\n\r\n')
            try:
                more = c.recv(65536)               # the TLS ClientHello: never answered (stall)
                if more:
                    seen.append('tls-bytes')
                time.sleep(6)
            except OSError:
                pass
            c.close()
    threading.Thread(target=serve, daemon=True).start()
    for name in ('NO_PROXY', 'no_proxy', 'ALL_PROXY', 'all_proxy'):
        monkeypatch.delenv(name, raising=False)
    for name in ('HTTPS_PROXY', 'https_proxy'):
        monkeypatch.setenv(name, 'http://127.0.0.1:%d' % srv.getsockname()[1])

    class Cred:
        def get_token(self, *a, **k):
            return AccessToken('t', int(time.time()) + 3600)
    try:
        tc = guarded_table_client(endpoint='https://acct.table.core.windows.net', table_name='VideoJobs',
                                  credential=Cred())
        phases = []
        guard = DeadlineSend(datetime.now(timezone.utc) + timedelta(seconds=2.5), on_phase=phases.append)
        with pytest.raises(NotSent):
            guard.call(lambda **o: tc.update_entity({'PartitionKey': 'p', 'RowKey': 'r'}, mode=UpdateMode.REPLACE, **o))
        assert guard.sent is True and guard.written is False and phases == []
        assert seen[:2] == ['CONNECT acct.table.core.windows.net:443 HTTP/1.1', 'tls-bytes']
        time.sleep(1.0)
    finally:
        srv.close()
