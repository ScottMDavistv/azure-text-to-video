"""R184 P11 (12-22): the owner's ledger setup relays (preview, command with the owner token, stop,
status) through the durable gateway with the shipped DurableUpstream adapter."""
import json

import pytest

from studio_durable_gateway import app
from test_durable_owner_gateway import MODE, PROJECT, JOB, _Conn, _real, send_to_gateway, gateway, response, \
    RecordingUpstream

ROOT = f"/projects/{PROJECT}/ledger/setup"
ON = {**MODE, "STUDIO_ENABLE_LONG_VIDEO_QUOTES": "true", "STUDIO_ENABLE_R184_LEDGER": "true",
      "STUDIO_ENABLE_R184_SETUP": "true"}
LEDGER_ONLY = {**ON, "STUDIO_ENABLE_R184_SETUP": "false"}
OWNER_TOKEN = "eyJhbGciOiJSUzI1NiJ9" + "." + "eyJzY3AiOiJMZWRnZXIuT3duZXIifQ" + "." + "c2lnbmF0dXJlLWJ5dGVz"
CONFIRM = "c" * 64
PREVIEW = {"command": "freeze_for_baseline", "objects": ["account"],
           "values": {"cutoverDigest": "d" * 64, "scopeKey": "scope"}, "confirm": CONFIRM}
STATUS = {"account": {"baselineSet": False, "ready": False, "admissionStopped": True, "dispatchStopped": True,
                      "stopVersion": 2, "collectorEpoch": 1, "openBillAnomalies": 0, "openConflicts": 0,
                      "capacityNano": "0", "reserveNano": "2000000000", "exposureNano": "0", "postedNano": "0",
                      "unmatchedNano": "0"},
          "cutover": {"inventoryDigest": "inv", "legacyExposureNano": "0"},
          "freeze": {"freezeId": "f" * 32, "freezeAt": "2026-12-22T15:00:00+00:00", "teamCreatedAt": "x",
                     "baselineAt": None},
          "activation": None,
          "check": {"challengeId": "c" * 32, "purpose": "reverify", "expiresAt": "2026-12-28T15:00:00+00:00",
                    "renderAttested": True, "policyAttested": False},
          "policy": {"digest": "a" * 64, "acceptedAt": None, "endpoints": ["alibaba/happy-wan/text-to-video"],
                     "egressIps": ["203.0.113.7"], "permissions": ["models:requests:submit"], "maxLifetimeDays": 30}}


def headers(body, token=OWNER_TOKEN):
    raw = json.dumps(body).encode()
    h = [(b"content-length", str(len(raw)).encode()), (b"content-type", b"application/json")]
    if token is not None:
        h.append((b"x-ledger-owner-token", token.encode()))
    return h


def test_setup_routes_exist_only_with_the_setup_flag():
    for env in (MODE, LEDGER_ONLY):
        conn = _Conn(200, PREVIEW)
        g, _ = _real(conn, env)
        assert send_to_gateway(g, "POST", ROOT + "/freeze-for-baseline/preview", {"args": {}})[0] == 405
        assert send_to_gateway(g, "GET", ROOT)[0] in (404, 405) and not conn.calls
        stopped = {"state": "stopped"}                              # 5.4.2: the emergency Stop depends on no switch, only on the sign-in
        conn = _Conn(200, stopped)
        assert send_to_gateway(_real(conn, env)[0], "POST", ROOT + "/stop") == (200, stopped) and len(conn.calls) == 1
        assert send_to_gateway(_real(conn, env)[0], "POST", ROOT + "/stop", token=False)[0] == 401 and len(conn.calls) == 1


def test_preview_is_relayed_without_the_owner_token_and_checked():
    conn = _Conn(200, PREVIEW)
    g, _ = _real(conn, ON)
    assert send_to_gateway(g, "POST", ROOT + "/freeze-for-baseline/preview", {"args": {}}) == (200, PREVIEW)
    method, path, body, hdrs = conn.calls[0]
    assert (method, path, json.loads(body)) == ("POST", ROOT + "/freeze-for-baseline/preview", {"args": {}})
    assert "X-Ledger-Owner-Token" not in hdrs
    for bad in ({**PREVIEW, "command": "resume"}, {**PREVIEW, "extra": 1}, {**PREVIEW, "confirm": "x"},
                {**PREVIEW, "objects": []}, {**PREVIEW, "values": {"v": "x" * 9000}}, []):
        conn = _Conn(200, bad)
        g, _ = _real(conn, ON)
        assert send_to_gateway(g, "POST", ROOT + "/freeze-for-baseline/preview", {"args": {}})[0] == 502


def test_the_command_needs_the_owner_token_and_relays_it_with_the_confirm_body():
    ok = {"state": "committed", "command": "freeze_for_baseline", "result": {"freezeId": "f" * 32}}
    conn = _Conn(200, ok)
    g, log = _real(conn, ON)
    body = {"args": {}, "confirm": CONFIRM, "attempt": "a1" * 16}
    assert send_to_gateway(g, "POST", ROOT + "/freeze-for-baseline", body, headers=headers(body)) == (200, ok)
    _, _, sent, hdrs = conn.calls[0]
    assert json.loads(sent) == body and hdrs["X-Ledger-Owner-Token"] == OWNER_TOKEN
    assert OWNER_TOKEN not in str(log)
    for b, tok in ((body, None), (body, "not-a-jwt"), ({"args": {}}, OWNER_TOKEN),
                   ({"args": {}, "confirm": "short", "attempt": "a1" * 16}, OWNER_TOKEN), ({"args": [], "confirm": CONFIRM, "attempt": "a1" * 16}, OWNER_TOKEN), ({"args": {}, "confirm": CONFIRM}, OWNER_TOKEN), ({"args": {}, "confirm": CONFIRM, "attempt": "Z" * 32}, OWNER_TOKEN)):
        conn = _Conn(200, ok)
        g, _ = _real(conn, ON)
        assert send_to_gateway(g, "POST", ROOT + "/freeze-for-baseline", b, headers=headers(b, tok))[0] == 422
        assert not conn.calls


@pytest.mark.parametrize("bad", [
    {"state": "committed", "command": "freeze_for_baseline", "result": {"nonce": "secret"}},
    {"state": "committed", "command": "resume", "result": None},
    {"state": "done", "command": "freeze_for_baseline", "result": None},
    {"state": "committed", "command": "freeze_for_baseline", "result": {"freezeId": 7}},
    {"state": "committed", "command": "freeze_for_baseline", "result": None, "x": 1},
])
def test_an_unexpected_command_answer_is_unconfirmed_and_a_nonce_never_reaches_studio(bad):
    conn = _Conn(200, bad)
    g, _ = _real(conn, ON)
    body = {"args": {}, "confirm": CONFIRM, "attempt": "a1" * 16}
    status, doc = send_to_gateway(g, "POST", ROOT + "/freeze-for-baseline", body, headers=headers(body))
    assert status == 502 and "secret" not in json.dumps(doc)


def test_owner_token_on_preview_or_stop_is_refused_and_stop_is_bodyless():
    conn = _Conn(200, {"state": "stopped"})
    g, _ = _real(conn, ON)
    h = [(b"content-length", b"0"), (b"x-ledger-owner-token", OWNER_TOKEN.encode())]
    assert send_to_gateway(g, "POST", ROOT + "/stop", headers=h)[0] == 400
    assert send_to_gateway(g, "POST", ROOT + "/freeze-for-baseline/preview", {"args": {}},
                           headers=headers({"args": {}}))[0] == 400
    assert not conn.calls
    assert send_to_gateway(g, "POST", ROOT + "/stop") == (200, {"state": "stopped"})
    assert conn.calls[0][2] == b""


def test_setup_refusal_codes_pass_and_unknown_steps_do_not_route():
    conn = _Conn(422, {"detail": {"code": "observation_incomplete"}})
    g, _ = _real(conn, ON)
    body = {"args": {"freeze_id": "f" * 32}, "confirm": CONFIRM, "attempt": "a1" * 16}
    assert send_to_gateway(g, "POST", ROOT + "/quiet-period-start", body, headers=headers(body)) == \
        (422, {"detail": app.REFUSED, "code": "observation_incomplete"})
    conn = _Conn(200, {})
    g, _ = _real(conn, ON)
    assert send_to_gateway(g, "POST", ROOT + "/approve/preview", {"args": {}})[0] == 405
    assert send_to_gateway(g, "POST", f"/projects/{JOB}/ledger/setup/resume/preview", {"args": {}})[0] in (403, 405)
    assert not conn.calls


def test_status_is_read_through_with_only_fixed_fields():
    up = RecordingUpstream(response(200, STATUS))
    g, _ = gateway(up, ON)
    assert send_to_gateway(g, "GET", ROOT) == (200, STATUS)
    g, _ = gateway(RecordingUpstream(response(200, {**STATUS, "check": None})), ON)
    assert send_to_gateway(g, "GET", ROOT)[1]["check"] is None
    g, _ = gateway(RecordingUpstream(response(200, {k: v for k, v in STATUS.items() if k != "check"})), ON)
    assert send_to_gateway(g, "GET", ROOT)[1]["check"] is None          # an API older than 5.3
    g, _ = gateway(RecordingUpstream(response(200, {k: v for k, v in STATUS.items() if k != "policy"})), ON)
    assert send_to_gateway(g, "GET", ROOT)[1]["policy"] is None         # an API older than 5.4
    for bad in ({**STATUS, "extra": 1}, {**STATUS, "account": {**STATUS["account"], "secret": "x"}},
                {**STATUS, "account": {**STATUS["account"], "baselineSet": "no"}},
                {**STATUS, "freeze": {**STATUS["freeze"], "nonce": "x"}}, [],
                {**STATUS, "check": {**STATUS["check"], "nonce": "x"}}, {**STATUS, "check": {}},
                {**STATUS, "check": {**STATUS["check"], "purpose": "other"}},
                {**STATUS, "check": {**STATUS["check"], "policyAttested": 1}},
                {**STATUS, "policy": {**STATUS["policy"], "key": "x"}}, {**STATUS, "policy": {**STATUS["policy"], "digest": "x"}},
                {**STATUS, "policy": {**STATUS["policy"], "endpoints": []}}, {**STATUS, "policy": {**STATUS["policy"], "maxLifetimeDays": "30"}},
                {k: v for k, v in STATUS.items() if k != "freeze"}):
        g, _ = gateway(RecordingUpstream(response(200, bad)), ON)
        assert send_to_gateway(g, "GET", ROOT)[0] == 502


def test_the_adapter_accepts_the_owner_token_on_lv_setup_only():
    u = app.DurableUpstream(connection_factory=lambda: _Conn(200, {}))
    with pytest.raises(Exception):
        u.mutate("POST", ROOT + "/stop", "opaque", b"", OWNER_TOKEN.encode())
    with pytest.raises(Exception):
        u.mutate("POST", ROOT + "/freeze-for-baseline/preview", "opaque", b'{"args":{}}', OWNER_TOKEN.encode())


def test_the_activation_preview_carries_only_the_attested_team_and_key():
    """ChatGPT P11 H1: the owner sees which team and key the jobs attested next to what they entered."""
    good = {"command": "record_activation", "objects": ["challenge:" + "a" * 32],
            "values": {"dashboard": {"teamFp": "fal-" + "1" * 24, "keyIdFp": "2" * 64}}, "confirm": CONFIRM,
            "attested": {"teamFp": "fal-" + "1" * 24, "keyIdFp": "2" * 64}}
    conn = _Conn(200, good)
    g, _ = _real(conn, ON)
    assert send_to_gateway(g, "POST", ROOT + "/record-activation/preview", {"args": {}}) == (200, good)
    for bad in ({k: v for k, v in good.items() if k != "attested"},
                {**good, "attested": {"teamFp": "t", "keyIdFp": "k", "nonce": "n"}},
                {**good, "attested": {"teamFp": 1, "keyIdFp": "k"}}):
        conn = _Conn(200, bad)
        g, _ = _real(conn, ON)
        assert send_to_gateway(g, "POST", ROOT + "/record-activation/preview", {"args": {}})[0] == 502
    conn = _Conn(200, {**PREVIEW, "attested": {"teamFp": "t", "keyIdFp": "k"}})    # only on the activation
    g, _ = _real(conn, ON)
    assert send_to_gateway(g, "POST", ROOT + "/freeze-for-baseline/preview", {"args": {}})[0] == 502


def test_r184_gateway_correlates_upstream_and_never_logs_token(monkeypatch):
    from uuid import uuid4
    from studio_durable_gateway import timeline
    captured = []
    monkeypatch.setattr(timeline, '_write', lambda line: captured.append(json.loads(line)))
    trace = str(uuid4())
    conn = _Conn(200, PREVIEW)
    g, _ = _real(conn, ON)
    response = send_to_gateway(g, "POST", ROOT + "/freeze-for-baseline/preview", {"args": {}},
                               headers=headers({"args": {}}, token=None) + [(b'x-video-trace-id', trace.encode())])
    assert response == (200, PREVIEW)
    assert conn.calls[0][3]['X-Video-Trace-Id'] == trace
    event = captured[-1]
    assert event['event'] == 'r184.gateway_request' and event['correlation_id'] == trace
    assert event['upstream_status'] == 200 and event['status'] == 200
    assert 'Authorization' not in json.dumps(event) and OWNER_TOKEN not in json.dumps(event)
