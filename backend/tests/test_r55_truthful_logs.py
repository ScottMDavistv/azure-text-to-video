"""Release 5.5, R249 and R252: a log line says what really happened, and "Fal refused" is said only when Fal said so."""
import io
import json

import pytest

import fal_capacity_ledger as L
import ledger_jobs_main as jobs
import ledger_worker as lw
import r184_observability as diag
from ledger_client import CONTRACT, REFUSALS
from test_r184_ledger_client import svc  # noqa: F401
from test_r184_ledger_runners import MemState, ObsSource, _collector, _env
from test_r184_observability import events  # noqa: F401
from test_r53_acceptance import make, pytestmark, seen, start, until  # noqa: F401


def writer(events, name):
    return [e for e in events if e["event"] == "r184.writer_command" and e.get("command") == name and "stage" not in e]


def client(events, name):
    return [e for e in events if e["event"] == "r184.ledger_exchange" and e.get("command") == name]


def test_every_refusal_and_every_declined_send_has_a_reason_that_is_logged(events):
    for code in sorted(set().union(*REFUSALS.values()) | set(CONTRACT["markSendingAbortReasons"])):
        diag.emit("writer_command", reason=code)
        assert events.pop().get("reason") == code


def test_a_read_is_never_called_committed_and_an_approval_is_one_event(make, events):
    s = make(shots=1)
    s.collector()
    q = s.quote()
    hold = s.preview(q).json()
    assert client(events, "approve_preview") and {e["outcome"] for e in client(events, "approve_preview")} == {"read_ok"}
    assert not [e for e in events if e.get("category") == "read" and e.get("outcome") == "committed"]
    s.build(q, hold)
    (one,) = writer(events, "approve")
    assert one["outcome"] == "committed" and one["hold_nano"] == one["max_charge_nano"] == int(hold["values"]["maxChargeNano"])


def test_an_approval_answered_from_its_receipt_says_so(make, events):
    s = make(shots=1)
    s.collector()
    q = s.quote()
    hold = s.preview(q).json()
    calls = []
    wrap = lambda send: lambda m, url, h, b, t: (calls.append((url, h, b)), send(m, url, h, b, t))[1]       # noqa: E731
    s.faults[L.ROLE_API] = wrap
    s.build(q, hold)
    url, h, b = next(c for c in calls if c[0].endswith("/approve"))
    got = s.writer.post("/v1/commands/approve", content=b, headers={**h, "X-Ledger-Owner-Token": s.owner_token()})
    assert got.status_code == 200 and [e["outcome"] for e in writer(events, "approve")] == ["committed", "replayed"]


def test_evidence_that_is_refused_for_its_content_is_not_called_committed(make, events):
    s = make(shots=1)
    s.collector()
    c = s.client(L.ROLE_COLLECT)
    row = dict(kind="bill", key="x:r1", request_id="x", accountFp=s.w.ledger.account, env=s.w.ledger.env, endpoint_id="e", cost_estimate_nano_usd=1)
    args = {"epoch": s.w.epoch, "claim": s.w.claim}
    assert c.command("publish_evidence", {**args, "rows": [row]}).result["recorded"] == 1
    assert c.command("publish_evidence", {**args, "rows": [{**row, "cost_estimate_nano_usd": 2}]}).result["faults"]
    assert [e["outcome"] for e in writer(events, "publish_evidence")] == ["committed", "rejected"]
    assert writer(events, "publish_evidence")[1]["reason"] == "evidence_conflict"
    assert [e["outcome"] for e in client(events, "publish_evidence")] == ["committed", "rejected"]


def test_a_send_that_was_not_authorized_names_its_reason(make, events):
    s = make(shots=1)
    start(s)
    s.price = "0.11"
    real = s.w.ledger.create_intent

    def then_a_new_price(*a, **k):
        out = real(*a, **k)
        s.collector()
        return out
    s.w.ledger.create_intent = then_a_new_price
    s.price = "0.10"
    s.collector()
    s.price = "0.11"
    s.lane()
    (one,) = writer(events, "mark_sending")
    assert (one["outcome"], one["reason"], one["authorization_issued"]) == ("declined", "price_changed", False) and s.fal.posts == 0
    assert client(events, "mark_sending")[0]["outcome"] == "declined"


def test_a_lost_answer_names_the_command(make, events):
    s = make(shots=1)

    def broken(_send):
        def call(*_a):
            raise TimeoutError("https://secret.example/token")
        return call
    s.faults[L.ROLE_API] = broken
    s.client(L.ROLE_API).read("fence")
    first = client(events, "fence")[0]
    assert first["category"] == "timeout" and "secret" not in json.dumps(events)


def run(svc, events, state):
    out = io.StringIO()
    w = svc[0]
    code = jobs.collector_main(env=_env(w), connect=_collector(svc[1]), source=ObsSource(w), state=state, out=out)
    return code, json.loads(out.getvalue()), [e for e in events if e["event"] == "r184.collector_tick" and e.get("outcome") == "halted"]


def test_a_run_that_only_failed_to_give_back_its_claim_names_its_own_generation(svc, events):
    state = MemState()
    assert run(svc, events, state)[0] == 0
    done = jobs._Claim.release
    try:
        jobs._Claim.release = lambda self: "unconfirmed"
        code, report, (halted,) = run(svc, events, state)
    finally:
        jobs._Claim.release = done
    assert code == 2 and report["halted"] == "claim release unconfirmed"
    assert halted["stage"] == "claim_release" and halted["tick_committed"] is True and halted["generation"] == state.store["row"]["nextGen"] - 1


def test_the_api_starts_with_the_supported_lifecycle_and_one_event(make, events):
    from fastapi.testclient import TestClient
    s = make(shots=1)
    assert not s.main.app.router.on_startup
    with TestClient(s.main.app):
        pass
    assert [e["service"] for e in events if e["event"] == "r184.startup"] == ["api"]


# ------------------------------------------------------------------ R252
LOCKED = b'{"detail": "User is locked. Reason: private words"}'
NO_KEY = b'{"detail": "No user found for Key ID and Secret"}'


def test_the_worker_and_the_ledger_mean_the_same_statuses():
    assert lw.FAL_REFUSED == L.FAL_REFUSED and set(lw.FAL_REFUSAL_WORDS) <= lw.FAL_REFUSED


@pytest.mark.parametrize("status, body, said", [
    (403, LOCKED, True), (401, NO_KEY, True), (403, NO_KEY, False), (401, LOCKED, False), (402, LOCKED, True), (402, NO_KEY, False), (200, LOCKED, False),
    (403, b'{"detail": "Forbidden"}', False), (403, b'{"detail": [{"msg": "User is locked."}]}', False), (403, b"", False),
    (403, b"<html>403 Forbidden</html>", False), (403, b"[]", False), (403, b"{}", False), (403, b'{"detail": ""}', False),
    (403, b'{"detail": "User is locked.", "request_id": "r"}', False), (403, b'{"detail": "User is locked.", "detail": "User is locked."}', False),
    (403, b'{"error": "User is locked."}', False), (403, b'{"detail": "User is locked.' + b"x" * 4096 + b'"}', False)])
def test_only_fals_own_known_words_are_a_refusal(status, body, said):
    assert lw.fal_said_no(status, body) is said


def http(status, body, *head, length=None):
    return b"\r\n".join([b"HTTP/1.1 %d X" % status, *head, b"Content-Length: %d" % (len(body) if length is None else length), b"", body])


@pytest.mark.parametrize("answer, got", [
    (http(403, LOCKED), "status_403"), (http(401, NO_KEY), "status_401"),
    (b"HTTP/1.1 403 X\r\nTransfer-Encoding: chunked\r\n\r\n%x\r\n%s\r\n0\r\n\r\n" % (len(LOCKED), LOCKED), "status_403"),
    (b"HTTP/1.1 403 X\r\nTransfer-Encoding: chunked\r\n\r\n%x\r\n%s\r\n" % (len(LOCKED), LOCKED), "unproven_403"),     # its end never came
    (http(403, LOCKED, length=len(LOCKED) + 9), "unproven_403"), (http(403, b""), "unproven_403"),
    (http(403, LOCKED, b"X-Fal-Request-Id: 0123"), "unproven_403"),                                  # a request exists
    (http(403, LOCKED, b"Content-Type: application/json"), "status_403"), (http(403, b'{"detail": "Forbidden"}'), "unproven_403"),
    (http(402, LOCKED), "status_402"), (http(402, b'{"detail": "Payment required"}'), "unproven_402"), (http(403, LOCKED + b" " * 5000), "unproven_403"), (http(500, LOCKED), "status_500"),
    (http(429, LOCKED), "status_429")])
def test_the_real_sender_reads_a_refusal_from_a_real_socket(answer, got):
    import hashlib
    import socket
    import threading
    import time
    srv = socket.create_server(("127.0.0.1", 0))

    def serve():
        conn, _ = srv.accept()
        data = b""
        while not data.endswith(b"{}"):
            data += conn.recv(65536)
        conn.sendall(answer)
        conn.close()
    t = threading.Thread(target=serve, daemon=True)
    t.start()
    auth = lw.Authorization({"attempt": "attempt:a", "executionId": "e", "nonce": "n", "ttlSeconds": 20, "endpoint": "wan/v2.6/text-to-video",
                             "payloadDigest": hashlib.sha256(b"{}").hexdigest()}, started_at=time.monotonic(), tag="vr-op=" + "b" * 24, payload=b"{}")
    try:
        out = lw.send_once(auth, fal_key=lambda: "synthetic-key-not-real", post=lw.fal_post_transport(host="127.0.0.1", port=srv.getsockname()[1], tls=False))
    finally:
        t.join(5)
        srv.close()
    assert out == (lw.SEND_UNKNOWN, got)                              # whatever Fal said, the outcome stays unknown


@pytest.mark.parametrize("status, body, reason, log", [
    (403, LOCKED, "fal_refused", "fal_refused"), (401, NO_KEY, "fal_refused", "fal_refused"),
    (402, LOCKED, "fal_refused", "fal_refused"), (403, b'{"detail": "Forbidden"}', "send_unconfirmed", "send_unconfirmed"),
    (403, b"<html>proxy</html>", "send_unconfirmed", "send_unconfirmed"), (402, b"", "send_unconfirmed", "send_unconfirmed"),
    (403, b'{"detail": "User is locked.", "request_id": "r"}', "send_unconfirmed", "send_unconfirmed"),
    (429, LOCKED, "send_unconfirmed", "send_unconfirmed"), (500, LOCKED, "send_unconfirmed", "send_unconfirmed")])
def test_studio_says_refused_only_for_a_proven_refusal_and_nothing_is_sent_again(make, events, status, body, reason, log):
    s = make(shots=2)
    s.fal.refuse, s.fal.refusal_body = {2: status}, body
    q, _ = start(s)
    s.minutes(60)
    b = seen(s, q)
    assert (b["phase"], b["reason"], b["shot"], s.fal.posts) == ("rendering", reason, 2, 2) and b["held_nano"] != "0"
    shot = [e for e in events if e["event"] == "r184.worker_shot"]
    assert [e.get("reason") for e in shot] == [None, log] and "private words" not in json.dumps(events) + json.dumps(s.log)
    s.quiet(24)
    b = until(s, q, ("failed",), 15)                                  # proven never to have arrived: the hold is given back
    assert (b["phase"], s.fal.posts) == ("failed", 2) and (b["reason"] == "fal_refused") is (reason == "fal_refused")


@pytest.mark.parametrize("outcome, number", [("unproven_401", 401), ("status_500", 500), ("status_403", 403), ("transport", None)])
def test_the_log_keeps_the_number_fal_answered_with(monkeypatch, outcome, number):
    """Second look, 10. The ledger still gets only what is proven."""
    out = []
    monkeypatch.setattr(diag, "_write", out.append)
    diag.emit("worker_shot", outcome=lw.SEND_UNKNOWN, **lw._answered(outcome))
    assert json.loads(out[0]).get("status") == number
