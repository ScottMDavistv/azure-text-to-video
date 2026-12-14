"""Offline durable Studio contract tests. All requests use synthetic identities."""
import ast
import asyncio
import json
from pathlib import Path

import pytest

from studio_owner_gateway import pins, tokens
from studio_owner_gateway.app import OwnerGateway
from studio_owner_gateway.upstream import UpstreamUnavailable, UpstreamUnexpected
from studio_durable_gateway import app
from test_owner_gateway import (
    OWNER, OTHER, PROJECT, JOB, FakeResponse, make_token, JWK,
)

MODE = {app.MODE_KEY: app.SYNTHETIC,
        "STUDIO_OWNER_ENTRA_OBJECT_ID": OWNER, "STUDIO_OWNER_PROJECT_ID": PROJECT}
ROOT = f"/projects/{PROJECT}/jobs"
OP = "00000000-0000-4000-8000-000000000111"
CREATE = {"operation_id": OP, "prompt": "Fixture"}
REVISE = {"profile": "synthetic-300s", "duration_s": 300, "prompt": "Fixture", "expected_draft_version": 1}
CONFIRM = {"profile": "synthetic-300s", "duration_s": 300, "estimated_cents": 0,
           "draft_version": 1, "prompt_sha256": "a" * 64}
ORIGIN = (b"origin", pins.STUDIO_ORIGIN.encode())
STEP = [
    ("POST", ROOT, CREATE, 201, "draft"),
    ("PUT", f"{ROOT}/{JOB}/draft", REVISE, 200, "draft"),
    ("POST", f"{ROOT}/{JOB}/confirm", CONFIRM, 200, "created"),
    ("POST", f"{ROOT}/{JOB}/queue", None, 200, "queued"),
]


class RecordingUpstream:
    def __init__(self, response, error=False):
        self.response = response
        self.error = error
        self.requests = []

    def mutate(self, method, path, bearer, body):
        self.requests.append((method, path, bearer, body))
        if self.error:
            raise UpstreamUnavailable("must not escape")
        return self.response

    def get(self, path, bearer, accept):
        self.requests.append(("GET", path, bearer, accept))
        return self.response


def response(status, document, headers=None):
    data = json.dumps(document).encode()
    return FakeResponse(status, {"content-type": "application/json", "content-length": str(len(data)),
                                 **(headers or {})}, data)


def job(status, **kwargs):
    return {"job_id": JOB, "status": status, "prompt": "Fixture", "created_at": "2026-12-08T00:00:00Z",
            "profile": "synthetic-300s", "duration_s": 300, "estimated_cents": 0,
            "prompt_sha256": "a" * 64, "draft_version": 1, **kwargs}


def send_to_gateway(gateway, method, path, document=None, *, token=True, headers=None,
                    query=b"", raw_path=None, raw_body=None, events=None, origin=ORIGIN):
    raw = (json.dumps(document).encode() if document is not None else b"") if raw_body is None else raw_body
    h = []
    if token:
        h.append((b"authorization", ("Bearer " + (make_token() if token is True else token)).encode()))
    if origin:
        h.append(origin)
    if headers is None:
        h.append((b"content-length", str(len(raw)).encode()))
        if document is not None or raw_body is not None:
            h.append((b"content-type", b"application/json"))
    else:
        h.extend(headers)
    scope = {"type": "http", "method": method, "path": path,
             "raw_path": path.encode() if raw_path is None else raw_path,
             "query_string": query, "headers": h}
    queue = iter([{"type": "http.request", "body": raw, "more_body": False}] if events is None else events)
    sent = []

    async def recv():
        return next(queue)

    async def capture(event):
        sent.append(event)

    asyncio.run(gateway(scope, recv, capture))
    first = next(x for x in sent if x["type"] == "http.response.start")
    body = b"".join(x.get("body", b"") for x in sent if x["type"] == "http.response.body")
    return first["status"], json.loads(body)


def gateway(upstream, env=MODE):
    log = []
    return app.DurableOwnerGateway(environ=env, keys=tokens.SigningKeys(fetcher=lambda: {"keys": [JWK]}), upstream=upstream, logger=log.append), log


@pytest.mark.parametrize("method,path,body,status,expected", STEP)
def test_exact_owner_synthetic_actions_forward_once(method, path, body, status, expected):
    original = {"job_id": JOB, "status": "queued", "dispatched": True} if body is None else job(expected)
    r = response(status, {**original, "unrecognized": "never surfaced"})
    up = RecordingUpstream(r)
    gw, log = gateway(up)
    got_status, result = send_to_gateway(gw, method, path, body)
    assert (got_status, result) == (status, original)
    assert len(up.requests) == 1 and up.requests[0][:2] == (method, path)
    assert up.requests[0][3] == (json.dumps(body).encode() if body is not None else b"")
    text = str(log)
    assert r.closed and log[0]["decision"] == "mutation-confirmed"
    assert "Fixture" not in text and up.requests[0][2] not in text and JOB not in text


@pytest.mark.parametrize("env", [
    {}, {**MODE, app.MODE_KEY: "owner-reads"}, {**MODE, app.MODE_KEY: "OWNER-SYNTHETIC"},
    {**MODE, "STUDIO_ENTRY_EXPIRES_UTC": "2026-12-08T00:00:00Z"},
    {**MODE, "STUDIO_OWNER_ENTRA_OBJECT_ID": "00000000-0000-0000-0000-000000000000"},
])
def test_other_modes_and_incomplete_bindings_refuse_all_writes(env):
    up = RecordingUpstream(response(201, job("draft")))
    gw, _ = gateway(up, env)
    assert send_to_gateway(gw, "POST", ROOT, CREATE)[0] == 405
    assert not up.requests


def test_old_factory_still_ignores_durable_switch():
    up = RecordingUpstream(response(201, job("draft")))
    gw = OwnerGateway(environ=MODE, keys=tokens.SigningKeys(fetcher=lambda: {"keys": [JWK]}), upstream=up, logger=lambda x: None)
    assert send_to_gateway(gw, "POST", ROOT, CREATE)[0] == 405
    assert not up.requests


@pytest.mark.parametrize("mode", ["owner-reads", "owner-synthetic"])
def test_durable_mode_retains_existing_protected_reads_and_project_filter(mode):
    winner = {"id": PROJECT, "name": "allowed fixture"}
    up = RecordingUpstream(response(200, {"projects": [{"id": OTHER}, winner]}))
    gw, _ = gateway(up, {**MODE, app.MODE_KEY: mode})
    assert send_to_gateway(gw, "GET", "/projects/studio-projects") == (200, {"projects": [winner]})
    assert len(up.requests) == 1


@pytest.mark.parametrize("token,status", [
    (None, 401), ("malformed", 401), (make_token(oid=OTHER), 403),
    (make_token(azp=OTHER), 403), (make_token(scp="other"), 403),
])
def test_mutations_require_studio_owner_token(token,status):
    up = RecordingUpstream(None)
    gw, _ = gateway(up)
    assert send_to_gateway(gw, "POST", ROOT, CREATE, token=token)[0] == status
    assert not up.requests


@pytest.mark.parametrize("method,path,keyword,status", [
    ("POST", f"/projects/{OTHER}/jobs", {}, 403),
    ("POST", f"/projects/{PROJECT}/studio-admin/jobs/{JOB}/settlement", {}, 405),
    ("POST", f"/projects/{PROJECT}/estimates", {}, 405),
    ("DELETE", f"{ROOT}/{JOB}", {}, 405),
    ("PATCH", f"{ROOT}/{JOB}/draft", {}, 405),
    ("POST", f"{ROOT}/{JOB}/video", {}, 405),
    ("POST", ROOT, {"raw_path": f"{ROOT[:-1]}%73".encode()}, 400),
    ("POST", ROOT, {"query": b"anything=yes"}, 400),
    ("POST", ROOT, {"origin": (b"origin", b"https://other.example")}, 403),
    ("POST", ROOT, {"origin": None}, 403),
    ("POST", ROOT, {"headers": [ORIGIN, (b"content-type", b"application/json")]}, 403),
    ("POST", ROOT, {"headers": [(b"sec-fetch-site", b"cross-site")]}, 403),
    ("POST", ROOT, {"headers": [(b"transfer-encoding", b"chunked")]}, 403),
    ("POST", ROOT, {"headers": [(b"content-length", b"999999")]}, 413),
    ("POST", ROOT, {"headers": [(b"content-length", b"2"), (b"content-type", b"application/json")]}, 422),
])
def test_mismatched_route_origin_or_headers_are_refused(method,path,keyword,status):
    up = RecordingUpstream(None)
    gw, _ = gateway(up)
    assert send_to_gateway(gw, method, path, CREATE, **keyword)[0] == status
    assert not up.requests


@pytest.mark.parametrize("method,path,doc,raw", [
    ("POST", ROOT, {**CREATE, "profile": "wan26-single-5s-720p-v1"}, None),
    ("POST", ROOT, {**CREATE, "confirm_duplicate": True}, None),
    ("POST", ROOT, {"prompt": "No replay key"}, None),
    ("POST", ROOT, None, b'{"prompt":"one","prompt":"two","operation_id":"not-sent"}'),
    ("POST", ROOT, None, b'{"prompt":NaN}'),
    ("POST", ROOT, None, b'[]'),
    ("POST", f"{ROOT}/{JOB}/confirm", {**CONFIRM, "estimated_cents": 1}, None),
    ("POST", f"{ROOT}/{JOB}/confirm", {**CONFIRM, "estimated_cents": False}, None),
    ("PUT", f"{ROOT}/{JOB}/draft", {**REVISE, "duration_s": 5}, None),
    ("PUT", f"{ROOT}/{JOB}/draft", {**REVISE, "expected_draft_version": 0}, None),
    ("POST", f"{ROOT}/{JOB}/queue", {"extra": True}, None),
])
def test_bad_or_paid_payload_never_reaches_upstream(method,path,doc,raw):
    up = RecordingUpstream(None)
    gw, _ = gateway(up)
    assert send_to_gateway(gw, method, path, doc, raw_body=raw)[0] in {413, 422}
    assert not up.requests


def test_body_free_queue_cannot_hide_streamed_bytes():
    up = RecordingUpstream(None)
    gw, _ = gateway(up)
    assert send_to_gateway(gw, "POST", f"{ROOT}/{JOB}/queue", headers=[],
                           events=[{"type": "http.request", "body": b"false"}])[0] == 422
    assert not up.requests


def test_body_event_bound_and_disconnect():
    event = {"type": "http.request", "body": b"", "more_body": True}
    for events in ([event] * app.MAX_CHUNKS, [{"type": "http.disconnect"}]):
        up = RecordingUpstream(None)
        gw, _ = gateway(up)
        assert send_to_gateway(gw, "POST", ROOT, CREATE, events=events)[0] == 422
        assert not up.requests


@pytest.mark.parametrize("r,error", [
    (None, True), (response(307, {}, {"location": "https://elsewhere.example"}), False),
    (response(503, {"detail": "never surface"}), False),
    (response(201, job("draft", estimated_cents=1)), False),
    (response(201, job("draft"), {"content-length": "1"}), False),
])
def test_ambiguous_mutations_never_retry_or_report_nothing_written(r, error):
    up = RecordingUpstream(r, error)
    gw, l = gateway(up)
    status, detail = send_to_gateway(gw, "POST", ROOT, CREATE)
    assert status == 502 and "outcome unconfirmed" in detail["detail"]
    assert l[-1]["decision"] == "mutation-outcome-unconfirmed" and len(up.requests) == 1
    assert r is None or r.closed


def test_wrong_job_id_in_queue_response_is_held():
    up = RecordingUpstream(response(200, {"job_id": OTHER, "status": "queued"}))
    gw, _ = gateway(up)
    assert send_to_gateway(gw, "POST", f"{ROOT}/{JOB}/queue")[0] == 502
    assert len(up.requests) == 1


def test_valid_conflict_discloses_only_safe_fields():
    detail = {"code": "duplicate_recent_prompt", "job_id": JOB, "seconds_ago": 7, "window_seconds": 60}
    up = RecordingUpstream(response(409, {"detail": {**detail, "sensitive": "do not send"}}))
    gw, _ = gateway(up)
    assert send_to_gateway(gw, "POST", ROOT, CREATE) == (409, {"detail": detail})


def test_pinned_mutation_transport_does_not_forward_browser_headers():
    class Incoming:
        status = 201

        def getheaders(self):
            return [("Content-Type", "application/json")]

        def read(self, size):
            return b"{}"

    class Connection:
        def __init__(self):
            self.calls = []
            self.closed = False

        def request(self, method, path, *, body, headers):
            self.calls.append((method, path, body, headers))

        def getresponse(self):
            return Incoming()

        def close(self):
            self.closed = True

    conn = Connection()
    u = app.DurableUpstream(connection_factory=lambda: conn)
    payload = json.dumps(CREATE).encode()
    r = u.mutate("POST", ROOT, "opaque", payload)
    assert r.status == 201 and len(conn.calls) == 1
    method, path, body, headers = conn.calls[0]
    assert (method, path, body) == ("POST", ROOT, payload)
    assert headers == {"Host": pins.UPSTREAM_HOST, "Authorization": "Bearer opaque",
                       "Accept": "application/json", "User-Agent": "vr43-owner-gateway",
                       "Connection": "close", "Content-Length": str(len(body)),
                       "Content-Type": "application/json"}
    r.close()
    assert conn.closed


def test_templates_default_to_closed_and_bind_durable_mode_explicitly():
    repo = Path(__file__).resolve().parents[2]
    api = (repo / "infra/a18-api.bicep").read_text()
    ingress = (repo / "infra/v43-studio-durable-owner-gateway.bicep").read_text()
    assert "param privateOwnerGateway bool = false" in api
    assert "param intakePaused bool = true" in api
    assert "var gatewayOnly = privateOwnerGateway && !publishOwnerRoute && empty(ownerIngressIp)" in api
    assert "var ingressAllowed = publishOwnerRoute && ownerIpOk && !privateOwnerGateway" in api
    assert "var effectiveIntakePaused = intakePaused || !(gatewayOnly || ingressAllowed)" in api
    assert "external: ingressAllowed" in api
    assert "{ name: 'ENABLE_PAID_FAL_WORKER', value: 'false' }" in api
    assert "param syntheticSubmission bool = false" in ingress
    assert "syntheticSubmission ? 'owner-synthetic' : 'owner-reads'" in ingress
    assert "lifecycle: 'None'" in ingress
    assert "roleAssignments" not in ingress and "STUDIO_ENTRY_EXPIRES_UTC" not in ingress


# M1: the API's intake fence is a definite no-write; nothing else is.
PAUSED_HEADERS = {"content-type": "application/json", "content-length": "42", "cache-control": "no-store"}
PAUSED_BYTES = b'{"detail":{"code":"studio_intake_paused"}}'


class BrokenRead(FakeResponse):
    def read(self, size):
        raise OSError("connection lost mid-body")


def test_intake_paused_constant_matches_the_api_fence_exactly():
    repo = Path(__file__).resolve().parents[2]
    module = ast.parse((repo / "backend/api_access.py").read_text())
    middleware = next(node for node in module.body
                      if isinstance(node, ast.ClassDef) and node.name == "JobApiAuthMiddleware")
    dispatch = next(node for node in middleware.body
                    if isinstance(node, ast.AsyncFunctionDef) and node.name == "dispatch")
    responses = []
    for node in ast.walk(dispatch):
        if not isinstance(node, ast.Return) or not isinstance(node.value, ast.Call):
            continue
        called = node.value
        if not isinstance(called.func, ast.Name) or called.func.id != "JSONResponse":
            continue
        fields = {key.arg: key.value for key in called.keywords}
        if "content" in fields and ast.literal_eval(fields["content"]) == json.loads(PAUSED_BYTES):
            responses.append({key: ast.literal_eval(fields[key])
                              for key in ("status_code", "content", "headers")})
    assert responses == [{"status_code": 503, "content": json.loads(PAUSED_BYTES),
                          "headers": {"Cache-Control": "no-store"}}]
    assert app.INTAKE_PAUSED_BODY == PAUSED_BYTES and len(PAUSED_BYTES) == 42
    assert json.loads(PAUSED_BYTES) == app.INTAKE_PAUSED


@pytest.mark.parametrize("method,path,body,status,expected", STEP)
def test_exact_intake_paused_answer_is_a_definite_no_write(method, path, body, status, expected):
    r = FakeResponse(503, PAUSED_HEADERS, PAUSED_BYTES)
    up = RecordingUpstream(r)
    gw, log = gateway(up)
    assert send_to_gateway(gw, method, path, body) == (503, {"detail": {"code": "studio_intake_paused"}})
    assert len(up.requests) == 1 and r.closed
    assert log[-1]["decision"] == "intake-paused" and log[-1]["status"] == 503


@pytest.mark.parametrize("r", [
    FakeResponse(503, {"content-type": "application/json", "content-length": "2", "cache-control": "no-store"}, b"{}"),
    FakeResponse(503, {}, b""),
    FakeResponse(503, {**PAUSED_HEADERS, "content-length": "45"},
                 b'{"detail": {"code": "studio_intake_paused"}}'),
    FakeResponse(503, {**PAUSED_HEADERS, "content-length": "53"},
                 b'{"detail":{"code":"studio_intake_paused","x":1}}12345'),
    FakeResponse(503, {**PAUSED_HEADERS, "content-length": "40"},
                 b'{"detail":{"code":"studio_intake_pause"}}'),
    FakeResponse(503, {**PAUSED_HEADERS, "content-type": "application/json; charset=utf-8"}, PAUSED_BYTES),
    FakeResponse(503, {**PAUSED_HEADERS, "content-type": "text/plain"}, PAUSED_BYTES),
    FakeResponse(503, {k: v for k, v in PAUSED_HEADERS.items() if k != "cache-control"}, PAUSED_BYTES),
    FakeResponse(503, {k: v for k, v in PAUSED_HEADERS.items() if k != "content-length"}, PAUSED_BYTES),
    FakeResponse(503, {**PAUSED_HEADERS, "content-encoding": "gzip"}, PAUSED_BYTES),
    FakeResponse(503, {**PAUSED_HEADERS, "transfer-encoding": "chunked"}, PAUSED_BYTES),
    FakeResponse(503, PAUSED_HEADERS, PAUSED_BYTES[:20]),
    FakeResponse(503, PAUSED_HEADERS, PAUSED_BYTES + b" "),
    FakeResponse(500, PAUSED_HEADERS, PAUSED_BYTES),
    FakeResponse(502, PAUSED_HEADERS, PAUSED_BYTES),
    BrokenRead(503, PAUSED_HEADERS, PAUSED_BYTES),
    None,
], ids=["generic-json", "empty", "spaced-json", "extra-key", "other-code", "charset", "wrong-type",
        "no-cache-control", "no-length", "encoded", "chunked", "truncated", "trailing-byte",
        "status-500", "status-502", "lost-mid-body", "lost-response"])
def test_lookalike_or_lost_intake_answer_stays_uncertain(r):
    up = RecordingUpstream(r, error=r is None)
    gw, log = gateway(up)
    status, detail = send_to_gateway(gw, "POST", ROOT, CREATE)
    assert status == 502 and "outcome unconfirmed" in detail["detail"]
    assert log[-1]["decision"] == "mutation-outcome-unconfirmed" and len(up.requests) == 1
    assert r is None or r.closed

def test_51_quote_gateway_requires_exact_owner_origin_flag_and_receipt():
    url = f"/projects/{PROJECT}/long-video/quotes"
    a, b = "wan26-720p", "wan27-720p-fixture"
    payload = {"model_id": a, "shots": [{"prompt": "synthetic fixture", "duration_s": 10}]}
    mint = {"submission_authorized": False, "state": "quoted", "project_id": PROJECT,
            "quote_id": JOB, "quote_digest": "a" * 64, "profile": a, "model_id": a,
            "endpoint_id": app.MODEL_QUOTES[a], "resolution": "720p", "currency": "USD",
            "pricing_version": "fixture", "expires_at": "2026-12-12T21:00:00Z", "shot_count": 1,
            "duration_s": 10, "concurrency": 1, "estimated_cents": 100, "quote_ceiling_cents": 100,
            "shots": [{"position": 1, "duration_s": 10, "estimated_cents": 100}],
            "private_field": "must never leave"}
    off = RecordingUpstream(response(201, mint))
    g, _ = gateway(off)
    assert send_to_gateway(g, "POST", url, payload)[0] == 405 and not off.requests
    env = {**MODE, "STUDIO_ENABLE_LONG_VIDEO_QUOTES": "true"}
    up = RecordingUpstream(response(201, mint))
    g, _ = gateway(up, env)
    assert send_to_gateway(g, "POST", url, payload, origin=(b"origin", b"https://false.example"))[0] == 403
    assert send_to_gateway(g, "POST", url, payload, token=False)[0] == 401
    assert not up.requests
    status, doc = send_to_gateway(g, "POST", url, payload)
    assert status == 201 and doc["quote_digest"] == mint["quote_digest"] and "private_field" not in doc
    assert len(up.requests) == 1
    up.response = response(201, {**mint, "endpoint_id": app.MODEL_QUOTES[b]})
    assert send_to_gateway(g, "POST", url, payload)[0] == 502 and len(up.requests) == 2
    approval = {"state": "reserved", "quote_id": JOB, "reservation_id": JOB,
                "quote_digest": "a" * 64, "project_id": PROJECT, "approved_at": "2026-12-12T20:55:00Z",
                "shot_count": 1, "reserved_seconds": 10, "reserved_cents": 100, "currency": "USD",
                "submission_authorized": False}
    up.response = response(200, approval)
    path = f"{url}/{JOB}/approve"
    assert send_to_gateway(g, "POST", path, {"quote_digest": "a" * 64}) == (200, approval)
    assert send_to_gateway(g, "POST", path, {"quote_digest": "b" * 64})[0] == 502
    assert len(up.requests) == 4
    h, _ = gateway(up, {**env, app.MODE_KEY: app.HOSTED_PAID, app.HOSTED_OWNER_KEY: OWNER})
    assert send_to_gateway(h, "POST", url, {**payload, "model_id": b})[0] == 422
    assert len(up.requests) == 4


# Exactly long_video_cancel._status for the requested phase: amounts are null.
CANCEL_OK = {"project_id": PROJECT, "quote_id": JOB,
             "state": "cancellation_requested", "released_cents": None, "released_seconds": None,
             "released_shots": None, "running_attempts_stopped": False, "submission_authorized": False,
             "automatic_retry_allowed": False}


def test_521_owner_cancel_is_relayed_as_the_live_stop():
    # Release 5.2.1 (ChatGPT Medium 1): Studio can reach the durable stop.
    path = f"/projects/{PROJECT}/long-video/quotes/{JOB}/cancel"
    # The stop does not depend on the quote flag (review Low): relayed either way.
    off = RecordingUpstream(response(200, CANCEL_OK))
    g, _ = gateway(off)
    assert send_to_gateway(g, "POST", path)[0] == 200 and len(off.requests) == 1
    assert send_to_gateway(g, "POST", f"/projects/{PROJECT}/long-video/quotes")[0] == 405  # mint stays off
    env = {**MODE, "STUDIO_ENABLE_LONG_VIDEO_QUOTES": "true"}
    up = RecordingUpstream(response(200, {**CANCEL_OK, "private_field": "x"}))
    g, log = gateway(up, env)
    assert send_to_gateway(g, "POST", path, origin=(b"origin", b"https://false.example"))[0] == 403
    assert send_to_gateway(g, "POST", path, token=False)[0] == 401
    assert send_to_gateway(g, "POST", path, {})[0] == 413          # no body allowed
    assert send_to_gateway(g, "POST", path, headers=[(b"content-length", b"0"),
                                                     (b"content-type", b"application/json")])[0] == 422
    assert send_to_gateway(g, "POST", path, raw_body=b"x", headers=[(b"content-length", b"1")])[0] == 413
    assert send_to_gateway(g, "PUT", path)[0] == 405
    other = f"/projects/{JOB}/long-video/quotes/{JOB}/cancel"
    assert send_to_gateway(g, "POST", other)[0] == 403              # another project
    assert not up.requests
    status, doc = send_to_gateway(g, "POST", path)
    assert status == 200 and doc == CANCEL_OK
    assert log[-1]["decision"] == "mutation-confirmed" and len(up.requests) == 1
    done = {**CANCEL_OK, "state": "cancelled", "released_cents": 300, "released_seconds": 30, "released_shots": 3}
    up.response = response(200, done)
    assert send_to_gateway(g, "POST", path) == (200, done)
    h, _ = gateway(RecordingUpstream(response(200, CANCEL_OK)),
                   {**env, app.MODE_KEY: app.HOSTED_PAID, app.HOSTED_OWNER_KEY: OWNER})
    assert send_to_gateway(h, "POST", path)[0] == 200


@pytest.mark.parametrize("bad", [
    {**CANCEL_OK, "state": "open"},
    {**CANCEL_OK, "submission_authorized": True},
    {**CANCEL_OK, "running_attempts_stopped": True},
    {**CANCEL_OK, "automatic_retry_allowed": True},
    {**CANCEL_OK, "released_cents": 300},                       # requested but already counted
    {**CANCEL_OK, "released_shots": 2},
    {**CANCEL_OK, "state": "cancelled"},                         # released without amounts
    {**CANCEL_OK, "state": "cancelled", "released_cents": -1, "released_seconds": 0, "released_shots": 0},
    {**CANCEL_OK, "state": "cancelled", "released_cents": True, "released_seconds": 0, "released_shots": 0},
    {**CANCEL_OK, "state": "cancelled", "released_cents": 0, "released_seconds": "0", "released_shots": 0},
    {k: v for k, v in CANCEL_OK.items() if k != "released_cents"},
    {**CANCEL_OK, "state": "not_cancelled"},
    {**CANCEL_OK, "quote_id": PROJECT},                         # API bound a different quote
    {**CANCEL_OK, "project_id": JOB},
    {k: v for k, v in CANCEL_OK.items() if k != "quote_id"},
    {**CANCEL_OK, "state": ["cancelled"]},                       # unhashable state: no crash
    {**CANCEL_OK, "state": 1},
    {k: v for k, v in {**CANCEL_OK, "state": "cancelled", "released_cents": 0, "released_seconds": 0}.items()
     if k != "released_shots"},                                 # released with a missing count
])
def test_521_unexpected_cancel_answer_stays_unconfirmed(bad):
    path = f"/projects/{PROJECT}/long-video/quotes/{JOB}/cancel"
    up = RecordingUpstream(response(200, bad))
    g, log = gateway(up, {**MODE, "STUDIO_ENABLE_LONG_VIDEO_QUOTES": "true"})
    status, detail = send_to_gateway(g, "POST", path)
    assert status == 502 and "outcome unconfirmed" in detail["detail"]
    assert log[-1]["decision"] == "mutation-outcome-unconfirmed"



class _Conn:
    """Only the connection is fake: the shipped DurableUpstream adapter runs."""

    def __init__(self, status, document):
        self.data = json.dumps(document).encode()
        self.status = status
        self.calls = []
        self.closed = False

    def request(self, method, path, *, body=None, headers):
        self.calls.append((method, path, body, headers))

    def getresponse(self):
        conn = self

        class Incoming:
            status = conn.status

            def getheaders(self):
                return [("Content-Type", "application/json"), ("Content-Length", str(len(conn.data)))]

            def read(self, size=-1):
                return conn.data
        return Incoming()

    def close(self):
        self.closed = True


def _real(conn, env):
    return gateway(app.DurableUpstream(connection_factory=lambda: conn), env)


def test_521_real_adapter_relays_exactly_one_bodyless_cancel():
    # ChatGPT 5.2.1 High: tests must use the shipped adapter, not a stand-in.
    path = f"/projects/{PROJECT}/long-video/quotes/{JOB}/cancel"
    conn = _Conn(200, CANCEL_OK)
    g, log = _real(conn, MODE)
    assert send_to_gateway(g, "POST", path) == (200, CANCEL_OK)
    assert len(conn.calls) == 1 and conn.closed
    method, sent_path, body, headers = conn.calls[0]
    assert (method, sent_path, body) == ("POST", path, b"")
    assert headers["Content-Length"] == "0" and "Content-Type" not in headers
    assert log[-1]["decision"] == "mutation-confirmed"
    # Unexpected answers through the real adapter stay unconfirmed, never a crash.
    for bad in ({**CANCEL_OK, "quote_id": PROJECT}, {**CANCEL_OK, "state": ["x"]}, []):
        conn = _Conn(200, bad)
        g, log = _real(conn, MODE)
        status, detail = send_to_gateway(g, "POST", path)
        assert status == 502 and "outcome unconfirmed" in detail["detail"] and len(conn.calls) == 1


def test_521_real_adapter_relays_long_video_mint_and_approve():
    # The same adapter defect blocked mint and approve (found while fixing the
    # High): with the quote flag on, each is sent once, with its JSON body.
    url = f"/projects/{PROJECT}/long-video/quotes"
    a = "wan26-720p"
    payload = {"model_id": a, "shots": [{"prompt": "synthetic fixture", "duration_s": 10}]}
    mint = {"submission_authorized": False, "state": "quoted", "project_id": PROJECT,
            "quote_id": JOB, "quote_digest": "a" * 64, "profile": a, "model_id": a,
            "endpoint_id": app.MODEL_QUOTES[a], "resolution": "720p", "currency": "USD",
            "pricing_version": "fixture", "expires_at": "2026-12-12T21:00:00Z", "shot_count": 1,
            "duration_s": 10, "concurrency": 1, "estimated_cents": 100, "quote_ceiling_cents": 100,
            "shots": [{"position": 1, "duration_s": 10, "estimated_cents": 100}]}
    env = {**MODE, "STUDIO_ENABLE_LONG_VIDEO_QUOTES": "true"}
    conn = _Conn(201, mint)
    g, _ = _real(conn, env)
    status, doc = send_to_gateway(g, "POST", url, payload)
    assert status == 201 and doc["quote_id"] == JOB and len(conn.calls) == 1
    assert json.loads(conn.calls[0][2]) == payload and conn.calls[0][3]["Content-Type"] == "application/json"
    approval = {"state": "reserved", "quote_id": JOB, "reservation_id": JOB, "quote_digest": "a" * 64,
                "project_id": PROJECT, "approved_at": "2026-12-12T20:55:00Z", "shot_count": 1,
                "reserved_seconds": 10, "reserved_cents": 100, "currency": "USD", "submission_authorized": False}
    conn = _Conn(200, approval)
    g, _ = _real(conn, env)
    assert send_to_gateway(g, "POST", f"{url}/{JOB}/approve", {"quote_digest": "a" * 64}) == (200, approval)
    assert len(conn.calls) == 1


def test_521_real_adapter_refuses_a_cancel_body_or_other_shapes():
    u = app.DurableUpstream(connection_factory=lambda: pytest.fail("no connection may open"))
    path = f"/projects/{PROJECT}/long-video/quotes/{JOB}/cancel"
    for method, p, body in (("POST", path, b"{}"), ("PUT", path, b""), ("POST", path + "/", b""),
                            ("POST", f"/projects/{PROJECT}/long-video/quotes", b""),
                            ("POST", f"/projects/{PROJECT}/long-video/quote", b"{}")):
        with pytest.raises((UpstreamUnavailable, UpstreamUnexpected)):
            u.mutate(method, p, "opaque", body)


STATUS = {**CANCEL_OK, "state": "not_cancelled"}


@pytest.mark.parametrize("doc", [STATUS, CANCEL_OK,
                                 {**CANCEL_OK, "state": "cancelled", "released_cents": 300,
                                  "released_seconds": 30, "released_shots": 3}])
def test_521_owner_can_read_stop_status_without_writing(doc):
    # ChatGPT 5.2.1 Medium: resolve an uncertain stop with a read, not a retry.
    path = f"/projects/{PROJECT}/long-video/quotes/{JOB}/cancel"
    up = RecordingUpstream(response(200, {**doc, "extra": "never surfaced"}))
    g, log = gateway(up, MODE)   # independent of the quote flag
    assert send_to_gateway(g, "GET", path) == (200, doc)
    assert up.requests == [("GET", path, up.requests[0][2], up.requests[0][3])]
    assert log[-1]["decision"] == "forwarded"


@pytest.mark.parametrize("doc", [
    {**STATUS, "quote_id": PROJECT}, {**STATUS, "project_id": JOB}, {**STATUS, "state": "open"},
    {**STATUS, "released_cents": 0}, {**STATUS, "submission_authorized": True}, [], {**STATUS, "state": None},
])
def test_521_unexpected_stop_status_is_unavailable(doc):
    path = f"/projects/{PROJECT}/long-video/quotes/{JOB}/cancel"
    g, log = gateway(RecordingUpstream(response(200, doc)), MODE)
    assert send_to_gateway(g, "GET", path)[0] == 502
    assert log[-1]["decision"] == "upstream-unexpected"


def test_521_stop_status_is_owner_and_project_bound():
    path = f"/projects/{JOB}/long-video/quotes/{JOB}/cancel"     # not the bound project
    up = RecordingUpstream(response(200, STATUS))
    g, _ = gateway(up, MODE)
    assert send_to_gateway(g, "GET", path)[0] in {403, 404}
    assert send_to_gateway(g, "GET", f"/projects/{PROJECT}/long-video/quotes/{JOB}/cancel", token=False)[0] == 401
    assert not up.requests


def test_521_adapter_and_handler_share_one_body_cap():
    # ChatGPT 5.2.1 v3 Low: the adapter alone must refuse what the handler refuses.
    u = app.DurableUpstream(connection_factory=lambda: pytest.fail("no connection may open"))
    approve = f"/projects/{PROJECT}/long-video/quotes/{JOB}/approve"
    with pytest.raises((UpstreamUnavailable, UpstreamUnexpected)):
        u.mutate("POST", approve, "opaque", b"x" * (app.BODY_LIMITS["lv-approve"] + 1))
    mint = f"/projects/{PROJECT}/long-video/quotes"
    with pytest.raises((UpstreamUnavailable, UpstreamUnexpected)):
        u.mutate("POST", mint, "opaque", b"x" * (app.BODY_LIMITS["lv-mint"] + 1))
    with pytest.raises((UpstreamUnavailable, UpstreamUnexpected)):
        u.mutate("POST", ROOT, "opaque", b"x" * (app.MAX_INPUT + 1))
