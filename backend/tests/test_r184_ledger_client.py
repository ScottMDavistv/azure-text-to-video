"""R184 step 3a: the protocol-v1 client, the worker's single send, the collector and settlement
wiring. Offline: the writer is the real ASGI app over the in-memory ledger; Fal is a recording
fake. No Azure, no Entra, no Fal."""

import hashlib
import json

import pytest

import test_r184_capacity_ledger as base
from test_r184_ledger_writer_service import approve, hdr, svc  # noqa: F401  (svc is a fixture)
from fal_capacity_ledger import ROLE_COLLECT, ROLE_DISPATCH, ROLE_SETTLE
import ledger_client as lc
from ledger_client import ContractError, LedgerClient
import ledger_collector
import ledger_worker
from ledger_worker import NOT_SENT, SEND_UNKNOWN, SENT, run_shot, send_once

LONG = ROLE_DISPATCH["long-video"]
FAL_KEY = "fal-test-key-not-real"


def asgi_transport(client, corrupt=None):
    """Send through the real writer app (TestClient); ``corrupt`` may rewrite (path, status, body)."""
    def send(method, url, headers, body, timeout):
        path = url.split("://", 1)[1].split("/", 1)[1]
        r = client.request(method, "/" + path, headers=headers, content=body)
        status, raw = r.status_code, r.content
        if corrupt is not None:
            status, raw = corrupt("/" + path, status, raw)
        return status, raw
    return send


def make_client(w, client, role, corrupt=None):
    return LedgerClient("http://writer", account=w.ledger.account, environment=w.ledger.env,
                        token=lambda: hdr(role)["Authorization"][7:],
                        transport=asgi_transport(client, corrupt))


class FakeFal:
    def __init__(self, response=(200, b'{"request_id":"req-fal-0001","status_url":"x"}'), raise_exc=None):
        self.calls, self.response, self.raise_exc = [], response, raise_exc

    def __call__(self, url, headers, body, deadline):
        self.calls.append({"url": url, "headers": dict(headers), "body": body, "deadline": deadline})
        if self.raise_exc is not None:
            raise self.raise_exc
        return (*self.response, url[len("https://queue.fal.run"):])


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def _ready(w, client):
    approve(w, client)
    worker = make_client(w, client, LONG)
    lane = worker.command("acquire_lane_lock", {"lane": "long-video"})
    assert lane.committed
    return worker, lane.result["executionId"]


# ============================================================================ classification
def _fixed(status, body):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return lambda method, url, headers, b, timeout: (status, raw)


CASES = [
    (200, {"result": None}, "stop", lc.COMMITTED),
    (200, {"result": None, "extra": 1}, "stop", lc.UNKNOWN),                     # extra top-level key
    (200, {"result": {"approvalId": "a1"}}, "approve", lc.UNKNOWN),               # result missing a key
    (200, {"result": {"approvalId": "a1", "maxChargeNano": "5"}}, "approve", lc.UNKNOWN),   # wrong wire type
    (200, b"<html>ok</html>", "stop", lc.UNKNOWN),                                # non-JSON 200
    (200, {"result": {"released": 1, "remaining": 0, "x": 2}}, "release_credited_holds", lc.UNKNOWN),
    (502, b"<html>Bad Gateway</html>", "stop", lc.UNKNOWN),
    (504, {"code": "gateway_timeout"}, "stop", lc.UNKNOWN),
    (500, {"code": "internal"}, "stop", lc.UNKNOWN),
    (503, {"code": "outcome_unknown"}, "stop", lc.UNKNOWN),
    (503, {"code": "storage_unavailable"}, "stop", lc.RETRY),
    (503, {"code": "identity_unavailable"}, "stop", lc.UNAVAILABLE),
    (503, {"code": "something_else"}, "stop", lc.UNKNOWN),
    (409, {"code": "concurrent_update", "retry": True}, "stop", lc.RETRY),
    (409, {"code": "concurrent_update"}, "stop", lc.UNKNOWN),                     # not the exact body
    (422, {"code": "approval_exists"}, "stop", lc.REFUSED),
    (422, {"code": "approval_exists", "detail": "x"}, "stop", lc.UNKNOWN),        # not the exact body
    (418, {"code": "teapot"}, "stop", lc.UNKNOWN),
]


@pytest.mark.parametrize("status,body,name,kind", CASES)
def test_every_response_maps_to_exactly_one_outcome(status, body, name, kind):
    c = LedgerClient("http://writer", account="a", environment="prod", token=lambda: "t",
                     transport=_fixed(status, body))
    args = {"approval_id": "a1", "lane": "long-video", "project": "p", "cutoff": "c",
            "shots": [{"logicalShotId": "s", "digest": "d", "shape": "x"}]} if name == "approve" else \
        {"request_id": "r"} if name == "release_credited_holds" else {}
    owner = {"X-Ledger-Owner-Token": "o", "X-Ledger-Confirm": "c"} if name == "approve" else None
    assert c.command(name, args, owner_headers=owner).kind == kind


def test_transport_errors_are_unknown_for_mutations_and_retry_for_reads():
    def boom(*a):
        raise TimeoutError("socket")
    c = LedgerClient("http://writer", account="a", environment="prod", token=lambda: "t", transport=boom)
    assert c.command("stop").kind == lc.UNKNOWN
    assert c.read("account").kind == lc.RETRY
    c2 = LedgerClient("http://writer", account="a", environment="prod", token=lambda: "t",
                      transport=_fixed(502, b"bad gateway"))
    assert c2.read("account").kind == lc.RETRY


def test_requests_that_do_not_fit_the_contract_are_never_sent():
    sent = []
    c = LedgerClient("http://writer", account="a", environment="prod", token=lambda: "t",
                     transport=lambda *a: sent.append(a) or (200, b'{"result":null}'))
    for name, args, ex in (("stop", {"x": 1}, None), ("cancel", {}, None), ("cancel", {"approval_id": ""}, None),
                           ("create_intent", {"item_key": "i"}, None),                    # execution id missing
                           ("stop", {}, "ex"),                                            # execution id not allowed
                           ("publish_evidence", {"epoch": 1, "rows": [{}] * 21}, None),   # over 20 rows
                           ("nope", {}, None)):
        with pytest.raises(ContractError):
            c.command(name, args, execution_id=ex)
    with pytest.raises(ContractError):
        c.command("resume")                                     # owner command without owner headers
    assert sent == []


def test_health_check_pins_protocol_and_inventory(svc):
    w, client = svc
    digest = client.get("/healthz").json()["inventory"]
    ok = LedgerClient("http://writer", account="a", environment="p", token=lambda: "t",
                      transport=asgi_transport(client), inventory_digest=digest)
    bad = LedgerClient("http://writer", account="a", environment="p", token=lambda: "t",
                       transport=asgi_transport(client), inventory_digest="0" * 64)
    assert ok.check_health() is True and bad.check_health() is False


# ============================================================================ the single send
def test_one_shot_sends_the_exact_bytes_once_to_the_authorized_endpoint(svc):
    w, client = svc
    worker, ex = _ready(w, client)
    fal, payload = FakeFal(), base.P(0)
    r = run_shot(worker, item_key="item:a1:000", execution_id=ex, payload=payload,
                 fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert r.outcome == SENT and r.request_id == "req-fal-0001" and r.recorded == "committed" and r.bound == "bound"
    assert len(fal.calls) == 1
    call = fal.calls[0]
    assert call["url"] == "https://queue.fal.run/" + base.ENDPOINT
    assert call["body"] == payload                                           # the exact bytes
    att = [a for a in w.ledger._rows("attempt:")][-1]
    assert call["headers"]["X-Fal-No-Retry"] == "1"
    assert call["headers"]["X-Fal-Tags"] == "vr-op=" + att["tagToken"]
    assert call["headers"]["Authorization"] == "Key " + FAL_KEY
    assert att["state"] == "submitted" and att["requestId"] == "req-fal-0001"
    assert "req-fal-0001" in json.loads(w.ledger._get("item:a1:000")["requests"])
    assert FAL_KEY not in repr(r)


def test_an_expired_authorization_is_never_sent_and_is_burned(svc):
    w, client = svc
    worker, ex = _ready(w, client)
    clock, fal = Clock(), FakeFal()

    class SlowClient:                     # mark_sending's reply arrives after most of the TTL
        def __getattr__(self, name):
            return getattr(worker, name)

        def command(self, name, args=None, **kw):
            o = worker.command(name, args, **kw)
            if name == "mark_sending":
                clock.t += lc.LIMITS["authTtlSeconds"] - 1.5       # < MIN_SEND_SECONDS left
            return o
    r = run_shot(SlowClient(), item_key="item:a1:000", execution_id=ex, payload=base.P(0),
                 fal_key=lambda: FAL_KEY, post=fal, clock=clock)
    assert r.outcome == NOT_SENT and r.detail == "authorization expired" and fal.calls == []
    assert [a for a in w.ledger._rows("attempt:")][-1]["state"] == "burned"


@pytest.mark.parametrize("fal", [
    FakeFal(raise_exc=TimeoutError("read timeout")),
    FakeFal(response=(500, b'{"detail":"x"}')),
    FakeFal(response=(504, b"<html>")),
    FakeFal(response=(200, b'{"status":"IN_QUEUE"}')),                 # no request_id
    FakeFal(response=(200, b'{"request_id":"../../x"}')),              # malformed id
    FakeFal(response=(302, b"")),                                     # a redirect is never followed
])
def test_anything_but_a_clean_request_id_is_unknown_never_resent(svc, fal):
    w, client = svc
    worker, ex = _ready(w, client)
    r = run_shot(worker, item_key="item:a1:000", execution_id=ex, payload=base.P(0),
                 fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert r.outcome == SEND_UNKNOWN and r.recorded == "committed" and len(fal.calls) == 1
    att = [a for a in w.ledger._rows("attempt:")][-1]
    assert att["state"] == "unknown"
    r2 = worker.command("create_intent", {"item_key": "item:a1:000"}, execution_id=ex)
    assert r2.kind == lc.REFUSED                                        # never a second send


def test_a_provably_unstarted_request_is_not_sent_and_burned(svc):
    w, client = svc
    worker, ex = _ready(w, client)
    fal = FakeFal(raise_exc=ledger_worker.NotStarted("dns"))
    r = run_shot(worker, item_key="item:a1:000", execution_id=ex, payload=base.P(0),
                 fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert r.outcome == NOT_SENT and [a for a in w.ledger._rows("attempt:")][-1]["state"] == "burned"


def test_an_authorization_is_single_use_and_bound_to_its_bytes():
    payload = b'{"prompt":"x"}'
    auth = {"attempt": "attempt:a", "executionId": "e", "nonce": "n", "ttlSeconds": 20,
            "endpoint": "wan/v2.6/text-to-video", "payloadDigest": hashlib.sha256(payload).hexdigest()}
    tag = "vr-op=" + "a" * 24
    a = ledger_worker.Authorization(auth, started_at=1000.0, tag=tag, payload=payload)
    fal = FakeFal()
    assert send_once(a, fal_key=lambda: FAL_KEY, post=fal, clock=Clock(1001.0))[0] == SENT
    assert send_once(a, fal_key=lambda: FAL_KEY, post=fal, clock=Clock(1001.0)) == (NOT_SENT, "authorization already used")
    assert len(fal.calls) == 1
    other = ledger_worker.Authorization(auth, started_at=1000.0, tag=tag, payload=payload + b" ")
    assert send_once(other, fal_key=lambda: FAL_KEY, post=fal, clock=Clock(1001.0)) == \
        (NOT_SENT, "payload is not the authorized bytes")
    for bad in ("wan/../../admin", "wan/./v2.6/text-to-video", "wan//x", "wan/x/", "./wan/x", "wan/..."):
        evil = ledger_worker.Authorization({**auth, "endpoint": bad}, started_at=1000.0, tag=tag, payload=payload)
        assert send_once(evil, fal_key=lambda: FAL_KEY, post=fal, clock=Clock(1001.0)) == (NOT_SENT, "endpoint"), bad
    assert len(fal.calls) == 1


def test_an_unknown_mark_sending_is_never_retried_and_never_sent(svc):
    """The mark_sending commit's reply is lost: no retry, no POST, recovery abandons (burns)."""
    w, client = svc
    worker, ex = _ready(w, client)
    w.table.lose_ack_after = lambda ops: any(op[1]["RowKey"].startswith("cmd:") for op in ops)
    fal = FakeFal()
    r = run_shot(worker, item_key="item:a1:000", execution_id=ex, payload=base.P(0),
                 fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    w.table.lose_ack_after = None
    assert r.outcome == "abandoned" and r.detail == "burned" and fal.calls == []
    assert [row for row in w.ledger._rows("cmd:")]                     # mark_sending had committed
    assert [a for a in w.ledger._rows("attempt:")][-1]["state"] == "burned"


def test_a_malformed_mark_sending_200_is_never_sent(svc):
    """Step-2f Low: a 200 whose body does not have the exact shape is unknown, never a receipt."""
    w, client = svc
    approve(w, client)

    def corrupt(path, status, raw):
        if path.endswith("/mark_sending") and status == 200:
            body = json.loads(raw)
            body["result"]["authorization"]["ttlSeconds"] = 3600             # a wrong TTL
            return 200, json.dumps(body).encode()
        return status, raw
    worker = make_client(w, client, LONG, corrupt=corrupt)
    ex = worker.command("acquire_lane_lock", {"lane": "long-video"}).result["executionId"]
    fal = FakeFal()
    r = run_shot(worker, item_key="item:a1:000", execution_id=ex, payload=base.P(0),
                 fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert r.outcome == "abandoned" and fal.calls == []
    assert [a for a in w.ledger._rows("attempt:")][-1]["state"] == "burned"   # abandoned while sending


def test_a_lost_report_reply_is_confirmed_by_read_back(svc):
    w, client = svc
    worker, ex = _ready(w, client)
    lost = {"n": 0}

    def corrupt(path, status, raw):
        if path.endswith("/record_send_result") and lost["n"] == 0:
            lost["n"] += 1
            return 504, b"<html>gateway timeout</html>"                        # the commit happened
        return status, raw
    worker = make_client(w, client, LONG, corrupt=corrupt)
    r = run_shot(worker, item_key="item:a1:000", execution_id=ex, payload=base.P(0),
                 fal_key=lambda: FAL_KEY, post=FakeFal(), clock=Clock())
    assert r.outcome == SENT and r.recorded == "confirmed" and r.bound == "bound"


# ============================================================================ collector
def _rows(w, n, start=0):
    out = []
    for i in range(start, start + n):
        out.append(base._bill_row(f"req-C{i}", f"req-C{i}:1", 1000))
    return out


def test_collector_publishes_in_batches_of_twenty_in_order(svc):
    w, client = svc
    calls = []

    def corrupt(path, status, raw):
        calls.append(path)
        return status, raw
    col = make_client(w, client, ROLE_COLLECT, corrupt=corrupt)
    epoch = ledger_collector.start(col)
    rows = _rows(w, 45)
    assert ledger_collector.publish(col, epoch, rows) == 45
    assert calls.count("/v1/commands/publish_evidence") == 3
    assert ledger_collector.publish(col, epoch, rows) == 0                  # exact replay: nothing new


def test_collector_halts_at_a_faulted_batch_and_never_advances(svc):
    w, client = svc
    col = make_client(w, client, ROLE_COLLECT)
    epoch = ledger_collector.start(col)
    first = _rows(w, 20)
    assert ledger_collector.publish(col, epoch, first) == 20
    conflicting = [{**first[0], "cost_estimate_nano_usd": 2000}] + _rows(w, 19, start=100)
    later = _rows(w, 20, start=200)
    sent = []

    def corrupt(path, status, raw):
        sent.append(path)
        return status, raw
    col2 = make_client(w, client, ROLE_COLLECT, corrupt=corrupt)
    with pytest.raises(ledger_collector.CollectorHalt) as e:
        ledger_collector.publish(col2, epoch, conflicting + later)
    assert e.value.batch_index == 0 and e.value.faults
    assert len(sent) == 1                                                   # the later batch never sent
    assert w.ledger._get("ev:bill:req-C200:1") is None and w.ledger._get("ev:bill:req-C100:1") is None


def test_collector_resends_the_same_batch_after_an_unknown_outcome(svc):
    w, client = svc
    seen = {"n": 0}

    def corrupt(path, status, raw):
        if path.endswith("/publish_evidence") and seen["n"] == 0:
            seen["n"] += 1
            return 502, b"bad gateway"                                      # committed, reply lost
        return status, raw
    col = make_client(w, client, ROLE_COLLECT, corrupt=corrupt)
    epoch = ledger_collector.start(col)
    assert ledger_collector.publish(col, epoch, _rows(w, 5)) == 0           # replay recorded nothing new
    assert all(w.ledger._get(f"ev:bill:req-C{i}:1") is not None for i in range(5))


# ============================================================================ settlement wiring
def test_settlement_through_the_client_treats_a_malformed_200_as_unknown(svc):
    """Step-2f Low: a malformed 200 from release_credited_holds is retried, never counted."""
    from ledger_settlement import settlement_tick
    w, client = svc
    w.ledger.owner_oids = frozenset(set(w.ledger.owner_oids) | {base.OWNER})
    att = base._unknown_shot(w)
    w.ledger.publish_evidence(w.collector, epoch=w.epoch, rows=[base._bill_row("req-M", "req-M:1", int(0.3 * base.USD))])
    w.ledger.publish_evidence(w.collector, epoch=w.epoch, rows=[base._tag_row(w, att, "req-M")])
    bad = {"n": 0}

    def corrupt(path, status, raw):
        if path.endswith("/release_credited_holds") and status == 200 and bad["n"] == 0:
            bad["n"] += 1
            return 200, b'{"result":{"released":"300000000","remaining":0}}'  # string: wrong wire type
        return status, raw
    settle = make_client(w, client, ROLE_SETTLE, corrupt=corrupt)
    report = settlement_tick(settle.settlement_call())
    rel = report["releases"]["req-M"]
    assert rel["replyLost"] is True and rel["complete"] is True             # the malformed reply was not a receipt
    assert int(w.acct()["unmatchedNano"]) == 0


# ============================================================================ step-3a review fixes (step 3b)
import socket as _socket          # noqa: E402
import threading as _threading    # noqa: E402
import time as _time              # noqa: E402


def test_a_slow_key_lookup_cannot_carry_the_post_past_the_deadline(svc):
    """Step-3a High: the deadline is re-checked AFTER the Fal key lookup (here it takes 21 s of a
    20 s authorization): no POST, the authorization is burned."""
    w, client = svc
    worker, ex = _ready(w, client)
    clock, fal = Clock(), FakeFal()

    def slow_key():
        clock.t += 21
        return FAL_KEY
    r = run_shot(worker, item_key="item:a1:000", execution_id=ex, payload=base.P(0),
                 fal_key=slow_key, post=fal, clock=clock)
    assert r.outcome == NOT_SENT and r.detail == "authorization expired" and fal.calls == []
    assert [a for a in w.ledger._rows("attempt:")][-1]["state"] == "burned"


class Receiver:
    """A local TCP receiver standing in for the Fal queue (plain HTTP on 127.0.0.1)."""

    def __init__(self, mode):
        self.mode, self.got = mode, b""
        self.srv = _socket.socket()
        self.srv.setsockopt(_socket.SOL_SOCKET, _socket.SO_RCVBUF, 4096)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.stop = _threading.Event()
        self.t = _threading.Thread(target=self.run, daemon=True)
        self.t.start()

    def run(self):
        conn, _ = self.srv.accept()
        conn.setsockopt(_socket.SOL_SOCKET, _socket.SO_RCVBUF, 4096)
        if self.mode == "stall":
            self.stop.wait(10)                                  # never reads: the client's writes stall
            conn.close()
            return
        data = b""
        while b"\r\n\r\n" not in data:
            data += conn.recv(65536)
        head, body = data.split(b"\r\n\r\n", 1)
        length = int([ln for ln in head.split(b"\r\n") if ln.lower().startswith(b"content-length")][0].split(b":")[1])
        while len(body) < length:
            body += conn.recv(65536)
        self.got = head + b"\r\n\r\n" + body
        resp = b'{"request_id":"req-local-0001"}'
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n%s"
                     % (len(resp), resp))
        conn.close()

    def close(self):
        self.stop.set()
        self.srv.close()


def _auth(payload, seconds_left, endpoint="wan/v2.6/text-to-video"):
    auth = {"attempt": "attempt:a", "executionId": "e", "nonce": "n", "ttlSeconds": 20, "endpoint": endpoint,
            "payloadDigest": hashlib.sha256(payload).hexdigest()}
    return ledger_worker.Authorization(auth, started_at=_time.monotonic() - (20 - seconds_left),
                                       tag="vr-op=" + "b" * 24, payload=payload)


def test_production_transport_sends_the_exact_request_to_a_local_receiver():
    rx = Receiver("ok")
    try:
        payload = b'{"prompt":"a lighthouse at dusk"}'
        post = ledger_worker.fal_post_transport(host="127.0.0.1", port=rx.port, tls=False)
        out = send_once(_auth(payload, 10), fal_key=lambda: FAL_KEY, post=post)
        rx.t.join(5)
    finally:
        rx.close()
    assert out == (SENT, "req-local-0001")
    head, body = rx.got.split(b"\r\n\r\n", 1)
    lines = head.split(b"\r\n")
    assert lines[0] == b"POST /wan/v2.6/text-to-video HTTP/1.1"                 # the exact path
    hdrs = {ln.split(b":", 1)[0].lower(): ln.split(b":", 1)[1].strip() for ln in lines[1:]}
    assert hdrs[b"host"] == b"queue.fal.run" and hdrs[b"x-fal-no-retry"] == b"1"
    assert hdrs[b"x-fal-tags"] == b"vr-op=" + b"b" * 24 and body == payload        # the exact bytes


def test_production_transport_enforces_the_deadline_through_the_last_body_byte():
    """A receiver that never reads: the body write stalls, and the transport stops at the absolute
    deadline (not after a fresh per-call timeout). Bytes may have left: unknown, never re-sent."""
    rx = Receiver("stall")
    try:
        payload = b'{"p":"' + b"x" * (32 * 1024 * 1024) + b'"}'
        post = ledger_worker.fal_post_transport(host="127.0.0.1", port=rx.port, tls=False)
        a = _auth(payload, 2.6)
        t0 = _time.monotonic()
        out = send_once(a, fal_key=lambda: FAL_KEY, post=post)
        elapsed = _time.monotonic() - t0
    finally:
        rx.close()
    assert out == (SEND_UNKNOWN, "transport")
    assert elapsed < 2.6 + 0.5 and _time.monotonic() >= a.deadline - 0.05


def test_production_transport_classifies_a_stalled_or_late_connect_as_not_sent(monkeypatch):
    payload = b'{"p":1}'
    real = _socket.create_connection

    def stalled(address, timeout=None, **kw):
        _time.sleep(min(timeout, 3))
        raise _socket.timeout("connect stalled")
    monkeypatch.setattr(_socket, "create_connection", stalled)
    post = ledger_worker.fal_post_transport(host="127.0.0.1", port=9, tls=False)
    out = send_once(_auth(payload, 2.3), fal_key=lambda: FAL_KEY, post=post)
    assert out[0] == NOT_SENT and out[1].startswith("not_started")

    rx = Receiver("ok")                                         # connects, but only after the deadline

    def late(address, timeout=None, **kw):
        _time.sleep(timeout + 0.1)
        return real(address, timeout=5)
    monkeypatch.setattr(_socket, "create_connection", late)
    try:
        post = ledger_worker.fal_post_transport(host="127.0.0.1", port=rx.port, tls=False)
        out = send_once(_auth(payload, 2.2), fal_key=lambda: FAL_KEY, post=post)
    finally:
        rx.close()
    assert out[0] == NOT_SENT and rx.got == b""                 # not one request byte was written


def test_a_lost_create_intent_reply_is_recovered_and_never_sent(svc):
    """Step-3a Medium: the intent committed but its reply was lost: the worker follows recovery
    (abandon the unsent attempt), reports it, and a later run sends exactly once."""
    w, client = svc
    worker, ex = _ready(w, client)
    w.table.lose_ack_after = lambda ops: any(op[1]["RowKey"].startswith("attempt:") and op[0] == "create"
                                             for op in ops)
    fal = FakeFal()
    r = run_shot(worker, item_key="item:a1:000", execution_id=ex, payload=base.P(0),
                 fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    w.table.lose_ack_after = None
    assert r.outcome == "abandoned" and r.detail == "aborted_unsent" and fal.calls == []
    r2 = run_shot(worker, item_key="item:a1:000", execution_id=ex, payload=base.P(0),
                  fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert r2.outcome == SENT and len(fal.calls) == 1


def test_an_open_attempt_from_an_earlier_run_goes_to_recovery(svc):
    w, client = svc
    worker, ex = _ready(w, client)
    worker.command("create_intent", {"item_key": "item:a1:000"}, execution_id=ex)   # a crashed run's intent
    fal = FakeFal()
    r = run_shot(worker, item_key="item:a1:000", execution_id=ex, payload=base.P(0),
                 fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert r.outcome == "abandoned" and fal.calls == []


def test_a_binding_conflict_is_reported_and_never_resent(svc):
    """Step-3a Medium: provider accepted, ledger recorded, item NOT bound (the id is already bound
    to another item): reported as rejected; no second send."""
    w, client = svc
    approve(w, client, n=2)
    worker = make_client(w, client, LONG)
    ex = worker.command("acquire_lane_lock", {"lane": "long-video"}).result["executionId"]
    fal = FakeFal(response=(200, b'{"request_id":"req-dup-0001"}'))
    first = run_shot(worker, item_key="item:a1:000", execution_id=ex, payload=base.P(0),
                     fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    second = run_shot(worker, item_key="item:a1:001", execution_id=ex, payload=base.P(1),
                      fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert first.bound == "bound"
    assert second.outcome == SENT and second.recorded == "committed" and second.bound == "rejected"
    assert len(fal.calls) == 2                                       # one per shot, never a re-send


# ---------------------------------------------------------------------------- client strictness
@pytest.mark.parametrize("raw,kind", [
    (b'{"result":null,"result":null}', lc.UNKNOWN),                   # duplicate keys
    (b'{"result":' + b'"' + b"x" * (1024 * 1024 + 10) + b'"}', lc.UNKNOWN),   # oversize
    (b'{"code":"made_up_code"}', lc.UNKNOWN),                          # 422 with an unknown code
])
def test_strict_parsing_and_refusal_codes(raw, kind):
    status = 422 if b"made_up" in raw else 200
    c = LedgerClient("http://writer", account="a", environment="prod", token=lambda: "t",
                     transport=lambda *a: (status, raw))
    assert c.command("stop").kind == kind


def test_reads_require_documented_fields_and_validators_never_raise():
    def reply(body):
        return LedgerClient("http://writer", account="a", environment="prod", token=lambda: "t",
                            transport=lambda *a: (200, json.dumps({"result": body}).encode()))
    assert reply({}).read("attempt", {"key": "k", "execution_id": "e"}).kind == lc.RETRY      # empty attempt
    good = {"RowKey": "attempt:a", "item": "item:a", "lane": "long-video", "state": "sending",
            "createdAt": "t"}
    assert reply(good).read("attempt", {"key": "k"}).kind == lc.COMMITTED
    for missing in ("createdAt", "item", "lane"):                                    # incomplete named row
        partial = {k: v for k, v in good.items() if k != missing}
        assert reply(partial).read("attempt", {"key": "k"}).kind == lc.RETRY, missing
    assert reply({**good, "state": {"x": 1}}).read("attempt", {"key": "k"}).kind == lc.RETRY  # unhashable enum
    rec = {f: None for f in lc.CONTRACT["reads"]["recovery"]["fields"]}
    assert reply({**rec, "action": ["none"]}).read("recovery", {"item_key": "i"}).kind == lc.RETRY
    c = LedgerClient("http://writer", account="a", environment="prod", token=lambda: "t",
                     transport=lambda *a: (200, b'{"result":{"state":["x"],"authorizationIssued":true}}'))
    assert c.command("mark_sending", {"attempt_key": "a", "command_id": "c", "payload_b64": "e30="},
                     execution_id="e").kind == lc.UNKNOWN


def test_token_failure_is_an_explicit_preflight_outcome():
    sent = []

    def broken():
        raise RuntimeError("IMDS unavailable")
    c = LedgerClient("http://writer", account="a", environment="prod", token=broken,
                     transport=lambda *a: sent.append(a) or (200, b'{"result":null}'))
    o = c.command("stop")
    assert o.kind == lc.UNAVAILABLE and o.code == "token_unavailable" and sent == []


def test_refusal_codes_in_the_contract_match_the_ledger_source():
    import ast
    import inspect
    import fal_capacity_ledger as L
    codes = {"not_found"}
    for n in ast.walk(ast.parse(inspect.getsource(L))):
        if isinstance(n, ast.Call):
            if getattr(n.func, "id", None) == "LedgerRefused" and n.args and isinstance(n.args[0], ast.Constant):
                codes.add(n.args[0].value)
            if isinstance(n.func, ast.Attribute) and n.func.attr == "_must" and len(n.args) == 2:
                codes.add(n.args[1].value)
    assert set(lc.CONTRACT["refusals"]["422"]) == codes


# ---------------------------------------------------------------------------- collector bytes
def test_collector_splits_by_bytes_in_order_and_halts_on_an_unfittable_row():
    rows = [{"k": i, "pad": "x" * 60_000} for i in range(10)]
    split = ledger_collector.batches(rows, epoch=1)
    assert [r["k"] for b in split for r in b] == list(range(10))               # order kept
    assert all(ledger_collector._wire_bytes(1, b) <= ledger_collector.MAX_BATCH_BYTES for b in split)
    assert len(split) > 1 and all(len(b) <= 20 for b in split)
    sent = []
    c = LedgerClient("http://writer", account="a", environment="prod", token=lambda: "t",
                     transport=lambda *a: sent.append(a) or (200, b'{"result":{"recorded":1,"faults":[]}}'))
    with pytest.raises(ledger_collector.CollectorHalt) as e:
        ledger_collector.publish(c, 1, [{"k": 0}, {"k": 1, "pad": "x" * 300_000}])
    assert e.value.code == "row_too_large" and sent == []                     # nothing sent at all
