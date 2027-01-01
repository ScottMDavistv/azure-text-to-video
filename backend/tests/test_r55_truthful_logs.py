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
FAL = b'{"detail": "User is locked. Reason: private words"}'


def test_the_worker_and_the_ledger_mean_the_same_statuses():
    assert lw.FAL_REFUSED == L.FAL_REFUSED


@pytest.mark.parametrize("body, said", [
    (FAL, True), (b'{"detail": [{"msg": "x"}]}', True), (b"", False), (b"<html>403 Forbidden</html>", False), (b"[]", False), (b"{}", False),
    (b'{"detail": ""}', False), (b'{"detail": "x", "request_id": "r"}', False), (b'{"detail": "a", "detail": "b"}', False), (b'{"error": "x"}', False)])
def test_only_fals_own_error_document_is_a_refusal(body, said):
    assert lw.fal_said_no(body) is said


@pytest.mark.parametrize("status, body, reason, log", [
    (402, FAL, "fal_refused", "fal_refused"), (403, FAL, "fal_refused", "fal_refused"), (401, FAL, "fal_refused", "fal_refused"),
    (403, b"<html>proxy</html>", "send_unconfirmed", "send_unconfirmed"), (402, b"", "send_unconfirmed", "send_unconfirmed"),
    (403, b'{"detail": "x", "request_id": "r"}', "send_unconfirmed", "send_unconfirmed"),
    (429, FAL, "send_unconfirmed", "send_unconfirmed"), (500, FAL, "send_unconfirmed", "send_unconfirmed")])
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
