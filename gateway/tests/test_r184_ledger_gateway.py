"""R184 (protocol v3) owner approval through the durable gateway: ledger preview, owner-token approve,
ledger cancel. Uses the shipped DurableUpstream adapter with a fake connection."""
import json

import pytest

from studio_durable_gateway import app
from test_durable_owner_gateway import MODE, PROJECT, JOB, _Conn, _real, send_to_gateway

QUOTES = f"/projects/{PROJECT}/long-video/quotes"
PREVIEW = f"{QUOTES}/{JOB}/ledger-preview"
APPROVE = f"{QUOTES}/{JOB}/approve"
CANCEL = f"{QUOTES}/{JOB}/cancel"
ON = {**MODE, "STUDIO_ENABLE_LONG_VIDEO_QUOTES": "true", "STUDIO_ENABLE_R184_LEDGER": "true"}
QUOTES_ONLY = {**MODE, "STUDIO_ENABLE_LONG_VIDEO_QUOTES": "true"}
CUTOFF = "2026-12-20T04:00:00.123456+00:00"
OWNER_TOKEN = "eyJhbGciOiJSUzI1NiJ9" + "." + "eyJzY3AiOiJMZWRnZXIuT3duZXIifQ" + "." + "c2lnbmF0dXJlLWJ5dGVz"
CONFIRM = "c" * 64
QD = "a" * 64
PREVIEW_DOC = {
    "objects": ["approval:" + JOB, "shot-1", "shot-2"],
    "values": {"lane": "long-video", "project": PROJECT, "cutoff": CUTOFF, "maxChargeNano": "1500000000",
               "shots": [["shot-1", "d" * 64, "wan26-720p-15s", 15, {"allowed": {}}],
                         ["shot-2", "e" * 64, "wan26-720p-15s", 15, {"allowed": {}}]],
               "freshRender": [], "quoteDigest": QD, "endpoint": "wan/v2.6/text-to-video",
               "quoteExpiresAt": "2026-12-19T22:10:00+00:00"},
    "confirm": CONFIRM, "cutoff": CUTOFF}
APPROVE_BODY = {"quote_digest": QD, "confirm": CONFIRM, "cutoff": CUTOFF}


def _approve_headers(body, token=OWNER_TOKEN):
    raw = json.dumps(body).encode()
    h = [(b"content-length", str(len(raw)).encode()), (b"content-type", b"application/json")]
    if token is not None:
        h.append((b"x-ledger-owner-token", token.encode()))
    return h


def test_the_preview_is_relayed_bodyless_and_summarised_only_when_both_flags_are_on():
    for env in (MODE, QUOTES_ONLY):
        conn = _Conn(200, PREVIEW_DOC)
        g, _ = _real(conn, env)
        assert send_to_gateway(g, "POST", PREVIEW)[0] == 405 and not conn.calls
    conn = _Conn(200, PREVIEW_DOC)
    g, log = _real(conn, ON)
    status, doc = send_to_gateway(g, "POST", PREVIEW)
    assert status == 200 and len(conn.calls) == 1
    method, path, body, headers = conn.calls[0]
    assert (method, path, body) == ("POST", PREVIEW, b"") and "X-Ledger-Owner-Token" not in headers
    assert doc == {"quote_id": JOB, "project_id": PROJECT, "confirm": CONFIRM, "cutoff": CUTOFF, "quote_digest": QD,
                   "endpoint": "wan/v2.6/text-to-video", "quote_expires_at": "2026-12-19T22:10:00+00:00",
                   "max_charge_nano": "1500000000", "shot_count": 2, "shot_seconds": 30,
                   "shapes": {"wan26-720p-15s": 2}, "new_money_nano": None}
    assert "d" * 64 not in json.dumps(doc)                        # no shot digests or specs leave
    assert send_to_gateway(g, "POST", PREVIEW, {"x": 1})[0] in (413, 422)   # bodyless only


def test_the_preview_shows_only_the_amount_of_new_money():
    funding = {"balanceNano": "36000000000", "billedNano": "9000000000", "creditNano": "25000000000", "epoch": 3,
               "evidenceDigest": "e" * 64, "obsGen": 41, "postedNano": "17500000000"}
    g, _ = _real(_Conn(200, {**PREVIEW_DOC, "values": {**PREVIEW_DOC["values"], "funding": funding}}), ON)
    status, doc = send_to_gateway(g, "POST", PREVIEW)
    assert (status, doc["new_money_nano"]) == (200, "25000000000") and "e" * 64 not in json.dumps(doc)
    for bad in ("25", [], {}, {**funding, "creditNano": 25}, {**funding, "creditNano": "-1"}):
        g, _ = _real(_Conn(200, {**PREVIEW_DOC, "values": {**PREVIEW_DOC["values"], "funding": bad}}), ON)
        assert send_to_gateway(g, "POST", PREVIEW)[0] == 502


@pytest.mark.parametrize("bad", [
    {**PREVIEW_DOC, "extra": 1},
    {**PREVIEW_DOC, "confirm": "nothex"},
    {**PREVIEW_DOC, "cutoff": "2026-12-20T04:00:00Z"},
    {**PREVIEW_DOC, "objects": ["approval:" + PROJECT]},
    {**PREVIEW_DOC, "values": {**PREVIEW_DOC["values"], "project": JOB}},
    {**PREVIEW_DOC, "values": {**PREVIEW_DOC["values"], "cutoff": "2026-12-21T04:00:00+00:00"}},
    {**PREVIEW_DOC, "values": {**PREVIEW_DOC["values"], "maxChargeNano": "0"}},
    {**PREVIEW_DOC, "values": {**PREVIEW_DOC["values"], "lane": "one-clip"}},
    {**PREVIEW_DOC, "values": {**PREVIEW_DOC["values"], "shots": []}},
    [],
])
def test_an_unexpected_preview_answer_is_unconfirmed(bad):
    conn = _Conn(200, bad)
    g, _ = _real(conn, ON)
    status, detail = send_to_gateway(g, "POST", PREVIEW)
    assert status == 502 and "unconfirmed" in detail["detail"]


def test_the_owner_token_is_relayed_on_approve_only_with_the_confirmed_body():
    conn = _Conn(200, {"state": "approved", "approval_id": JOB})
    g, log = _real(conn, ON)
    status, doc = send_to_gateway(g, "POST", APPROVE, APPROVE_BODY, headers=_approve_headers(APPROVE_BODY))
    assert (status, doc) == (200, {"state": "approved", "approval_id": JOB, "project_id": PROJECT})
    method, path, body, headers = conn.calls[0]
    assert json.loads(body) == APPROVE_BODY and headers["X-Ledger-Owner-Token"] == OWNER_TOKEN
    assert OWNER_TOKEN not in str(log)                                   # never logged
    conn = _Conn(200, {"state": "approval_pending_confirmation", "approval_id": JOB})
    g, _ = _real(conn, ON)
    assert send_to_gateway(g, "POST", APPROVE, APPROVE_BODY, headers=_approve_headers(APPROVE_BODY))[1]["state"] \
        == "approval_pending_confirmation"


@pytest.mark.parametrize("body,token,expected", [
    (APPROVE_BODY, None, 422),                                            # no owner token
    (APPROVE_BODY, "not-a-jwt", 422),
    (APPROVE_BODY, "a.b.c", 422),                                         # too short to be a token
    ({"quote_digest": QD}, OWNER_TOKEN, 422),                             # legacy body in R184 mode
    ({**APPROVE_BODY, "extra": 1}, OWNER_TOKEN, 422),
    ({**APPROVE_BODY, "confirm": "x"}, OWNER_TOKEN, 422),
    ({**APPROVE_BODY, "cutoff": "tomorrow"}, OWNER_TOKEN, 422),
])
def test_a_bad_approve_is_refused_before_any_relay(body, token, expected):
    conn = _Conn(200, {"state": "approved", "approval_id": JOB})
    g, _ = _real(conn, ON)
    assert send_to_gateway(g, "POST", APPROVE, body, headers=_approve_headers(body, token))[0] == expected
    assert not conn.calls


def test_an_owner_token_anywhere_else_is_refused_and_legacy_mode_is_unchanged():
    conn = _Conn(200, {"state": "cancelled", "approval_id": JOB})
    g, _ = _real(conn, ON)
    h = [(b"content-length", b"0"), (b"x-ledger-owner-token", OWNER_TOKEN.encode())]
    assert send_to_gateway(g, "POST", CANCEL, headers=h)[0] == 400 and not conn.calls
    # quotes on, R184 off: the 5.2.2 approve still works and a token header is refused
    legacy = {"state": "reserved", "quote_id": JOB, "reservation_id": JOB, "quote_digest": QD,
              "project_id": PROJECT, "approved_at": "2026-12-12T20:55:00Z", "shot_count": 1,
              "reserved_seconds": 10, "reserved_cents": 100, "currency": "USD", "submission_authorized": False}
    conn = _Conn(200, legacy)
    g, _ = _real(conn, QUOTES_ONLY)
    assert send_to_gateway(g, "POST", APPROVE, {"quote_digest": QD}) == (200, legacy)
    conn = _Conn(200, legacy)
    g, _ = _real(conn, QUOTES_ONLY)
    assert send_to_gateway(g, "POST", APPROVE, {"quote_digest": QD},
                           headers=_approve_headers({"quote_digest": QD}))[0] == 400 and not conn.calls


def test_the_ledger_cancel_answer_is_checked_and_bound_to_the_quote():
    for state in sorted(app.R184_CANCEL_STATES):
        conn = _Conn(200, {"state": state, "approval_id": JOB})
        g, _ = _real(conn, ON)
        assert send_to_gateway(g, "POST", CANCEL) == (200, {"state": state, "approval_id": JOB, "project_id": PROJECT})
    for bad in ({"state": "cancelled", "approval_id": PROJECT}, {"state": "gone", "approval_id": JOB},
                {"state": "cancelled", "approval_id": JOB, "x": 1}):
        conn = _Conn(200, bad)
        g, _ = _real(conn, ON)
        assert send_to_gateway(g, "POST", CANCEL)[0] == 502


def test_the_adapter_refuses_a_token_on_any_other_route_or_a_malformed_one():
    u = app.DurableUpstream(connection_factory=lambda: _Conn(200, {}))
    with pytest.raises(Exception):
        u.mutate("POST", CANCEL, "opaque", b"", OWNER_TOKEN.encode())
    with pytest.raises(Exception):
        u.mutate("POST", APPROVE, "opaque", json.dumps(APPROVE_BODY).encode(), b"bad token")


# 12-21: fixed refusal codes pass through on long-video routes only; anything else stays generic.
@pytest.mark.parametrize("status,doc,expected", [
    (422, {"detail": {"code": "price_unavailable"}}, {"detail": app.REFUSED, "code": "price_unavailable"}),
    (422, {"detail": {"code": "account_missing"}}, {"detail": app.REFUSED, "code": "account_missing"}),
    (409, {"detail": {"code": "lane_fenced"}}, {"detail": app.REFUSED, "code": "lane_fenced"}),
    (422, {"detail": {"code": "some_new_code"}}, {"detail": app.REFUSED}),
    (422, {"detail": {"code": "price_unavailable", "secret": "x"}}, {"detail": app.REFUSED, "code": "price_unavailable"}),
    (422, {"detail": "price_unavailable"}, {"detail": app.REFUSED}),
    (422, {"detail": {"code": ["price_unavailable"]}}, {"detail": app.REFUSED}),
    (422, [], {"detail": app.REFUSED}),
])
def test_a_known_ledger_refusal_code_reaches_studio_and_nothing_else(status, doc, expected):
    conn = _Conn(status, doc)
    g, _ = _real(conn, ON)
    assert send_to_gateway(g, "POST", PREVIEW) == (status, expected)
    conn = _Conn(status, doc)
    g, _ = _real(conn, QUOTES_ONLY)
    assert send_to_gateway(g, "POST", f"/projects/{PROJECT}/long-video/quotes",
                           {"shared_brief": "", "shots": [{"prompt": "a", "duration_s": 5}], "concurrency": 1,
                            "model_id": "wan26-720p"}) == (status, expected)


def test_refusals_on_other_routes_stay_generic():
    from test_durable_owner_gateway import JOB
    conn = _Conn(422, {"detail": {"code": "price_unavailable"}})
    g, _ = _real(conn, ON)
    status, doc = send_to_gateway(g, "POST", f"/projects/{PROJECT}/jobs/{JOB}/queue")
    assert doc == {"detail": app.REFUSED}


def test_the_preview_accepts_the_writers_sorted_objects_and_requires_the_exact_set():
    # ChatGPT 12-21: shot IDs that sort before "approval:<quote>" (the writer returns sorted objects).
    shots = [["0aa-shot", "d" * 64, "wan26-720p-5s", 5, {"allowed": {}}],
             ["1bb-shot", "e" * 64, "wan26-720p-10s", 10, {"allowed": {}}]]
    doc = {**PREVIEW_DOC, "values": {**PREVIEW_DOC["values"], "shots": shots},
           "objects": sorted(["approval:" + JOB, "0aa-shot", "1bb-shot"])}
    assert doc["objects"][0] != "approval:" + JOB
    conn = _Conn(200, doc)
    g, _ = _real(conn, ON)
    status, out = send_to_gateway(g, "POST", PREVIEW)
    assert status == 200 and out["shot_count"] == 2 and out["shot_seconds"] == 15
    for objects in (["0aa-shot", "1bb-shot"], ["approval:" + JOB, "0aa-shot", "1bb-shot", "extra"],
                    ["approval:" + JOB, "0aa-shot", "0aa-shot"], ["approval:" + PROJECT, "0aa-shot", "1bb-shot"],
                    ["approval:" + JOB, "0aa-shot", 7]):
        conn = _Conn(200, {**doc, "objects": objects})
        g, _ = _real(conn, ON)
        assert send_to_gateway(g, "POST", PREVIEW)[0] == 502
    dup = {**doc, "values": {**doc["values"], "shots": [shots[0], shots[0]]},
           "objects": ["approval:" + JOB, "0aa-shot", "0aa-shot"]}
    conn = _Conn(200, dup)
    g, _ = _real(conn, ON)
    assert send_to_gateway(g, "POST", PREVIEW)[0] == 502
