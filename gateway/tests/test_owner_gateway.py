"""Offline fixtures for the 4.3 owner-only Studio gateway.

Synthetic identities only. The owner object ID below is a fixture value, not
any real person's Entra object ID.
"""

import asyncio
import base64
import http.client
import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from studio_owner_gateway import app as gw_app
from studio_owner_gateway import pins, routes, tokens, upstream
from studio_owner_gateway.app import OwnerGateway
from studio_owner_gateway.config import load_owner_binding

OWNER = "1111aaaa-1111-4111-8111-11111111abcd"          # synthetic owner oid
OTHER = "22222222-2222-4222-8222-222222222222"          # synthetic signed-in non-owner
PROJECT = "3333cccc-3333-4333-8333-33333333cdef"        # synthetic bound project
OTHER_PROJECT = "44444444-4444-4444-8444-444444444444"
JOB = "55555555-5555-4555-8555-555555555555"
EXPIRES = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 86400))
ENV = {"STUDIO_OWNER_ENTRA_OBJECT_ID": OWNER, "STUDIO_OWNER_PROJECT_ID": PROJECT,
       "STUDIO_ENTRY_EXPIRES_UTC": EXPIRES}
SECRET_PROMPT = "a synthetic prompt that must never be logged"


def _keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = key.public_key().public_numbers()

    def b64(n):
        raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    return key, {"kty": "RSA", "use": "sig", "kid": "fixture-kid", "n": b64(numbers.n), "e": b64(numbers.e)}


SIGNING_KEY, JWK = _keypair()
ROGUE_KEY, _ = _keypair()


def make_token(key=None, kid="fixture-kid", alg="RS256", **overrides):
    now = int(time.time())
    claims = {"iss": pins.ISSUER, "aud": pins.API_AUDIENCE, "tid": pins.TENANT_ID,
              "oid": OWNER, "sub": "synthetic-subject", "scp": "access_as_user",
              "azp": pins.STUDIO_SPA_CLIENT_ID, "ver": "2.0",
              "iat": now - 60, "nbf": now - 60, "exp": now + 3600}
    for name, value in overrides.items():
        if value is None:
            claims.pop(name, None)
        else:
            claims[name] = value
    if alg == "HS256":
        return jwt.encode(claims, "shared-secret-fixture-padded-to-32-bytes!", algorithm="HS256", headers={"kid": kid})
    return jwt.encode(claims, key or SIGNING_KEY, algorithm="RS256", headers={"kid": kid})


class FakeResponse:
    def __init__(self, status=200, headers=None, body=b""):
        self.status = status
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self._body = body
        self.closed = False

    def read(self, size):
        chunk, self._body = self._body[:size], self._body[size:]
        return chunk

    def close(self):
        self.closed = True


class FakeUpstream:
    def __init__(self, response=None, error=None):
        self.calls = []
        self.response = response
        self.error = error

    def get(self, target, bearer, accept):
        self.calls.append({"target": target, "bearer": bearer, "accept": accept})
        if self.error:
            raise self.error
        return self.response


def json_ok(payload):
    body = json.dumps(payload).encode()
    return FakeResponse(200, {"Content-Type": "application/json", "Content-Length": str(len(body))}, body)


def build(env=ENV, upstream_obj=None, keys=None, static_root="", logs=None):
    log = logs if logs is not None else []
    gateway = OwnerGateway(environ=dict(env), static_root=static_root,
                           keys=keys or tokens.SigningKeys(fetcher=lambda: {"keys": [JWK]}),
                           upstream=upstream_obj or FakeUpstream(json_ok({"jobs": [], "next_after": None})),
                           logger=log.append)
    return gateway, log


def call(gateway, method, path, *, token=None, query=b"", headers=(), raw_path=None):
    hdrs = [(b"host", b"studio.test")]
    if token is not None:
        hdrs.append((b"authorization", b"Bearer " + token.encode()))
    hdrs.extend(headers)
    scope = {"type": "http", "method": method, "path": path,
             "raw_path": raw_path if raw_path is not None else path.encode(),
             "query_string": query, "headers": hdrs}
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(gateway(scope, receive, send))
    start = sent[0]
    body = b"".join(m.get("body", b"") for m in sent[1:])
    return start["status"], dict(start["headers"]), body


# ---------------------------------------------------------------- identity

def test_signed_out_read_is_denied_without_forwarding():
    up = FakeUpstream(json_ok({}))
    gateway, _ = build(upstream_obj=up)
    status, headers, _ = call(gateway, "GET", f"/projects/{PROJECT}/jobs")
    assert status == 401 and headers[b"www-authenticate"] == b"Bearer"
    assert up.calls == []


@pytest.mark.parametrize("value", [b"", b"Basic abc", b"Bearer", b"Bearer  ", b"bearer a b"])
def test_malformed_authorization_is_denied(value):
    up = FakeUpstream(json_ok({}))
    gateway, _ = build(upstream_obj=up)
    status, _, _ = call(gateway, "GET", f"/projects/{PROJECT}/jobs", headers=[(b"authorization", value)])
    assert status == 401 and up.calls == []


def test_valid_non_owner_is_denied_without_forwarding():
    up = FakeUpstream(json_ok({}))
    gateway, log = build(upstream_obj=up)
    for path in ("/projects/studio-projects", f"/projects/{PROJECT}/jobs", f"/projects/{PROJECT}/jobs/{JOB}"):
        status, _, _ = call(gateway, "GET", path, token=make_token(oid=OTHER))
        assert status == 403
    assert up.calls == [] and {r["decision"] for r in log} == {"not-owner"}


@pytest.mark.parametrize("case,token_kwargs,expected", [
    ("expired", {"exp": int(time.time()) - 3600, "iat": int(time.time()) - 7200, "nbf": int(time.time()) - 7200}, 401),
    ("not yet valid", {"nbf": int(time.time()) + 3600}, 401),
    ("wrong signature", {"key": ROGUE_KEY}, 401),
    ("unknown kid", {"kid": "other-kid"}, 401),
    ("symmetric alg", {"alg": "HS256"}, 401),
    ("wrong audience", {"aud": "api://a5a09b74-aead-455f-9de7-9b844c8a8465-x"}, 401),
    ("api uri audience", {"aud": "api://" + pins.API_AUDIENCE}, 401),
    ("wrong issuer", {"iss": "https://login.microsoftonline.com/common/v2.0"}, 401),
    ("v1 issuer", {"iss": f"https://sts.windows.net/{pins.TENANT_ID}/"}, 401),
    ("wrong tenant claim", {"tid": "99999999-9999-4999-8999-999999999999"}, 401),
    ("v1 token", {"ver": "1.0"}, 401),
    ("missing exp", {"exp": None}, 401),
    ("missing oid", {"oid": None}, 401),
    ("missing scope", {"scp": None}, 403),
    ("wrong scope", {"scp": "access_as_user_admin User.Read"}, 403),
    ("app-only token", {"scp": None, "roles": ["access_as_user"]}, 403),
    ("other client (Azure CLI)", {"azp": "04b07795-8ddb-461a-bbee-02f9e1bf7b46"}, 403),
    ("malformed oid", {"oid": "not-a-uuid"}, 403),
])
def test_invalid_or_expired_tokens_are_denied(case, token_kwargs, expected):
    up = FakeUpstream(json_ok({}))
    gateway, _ = build(upstream_obj=up)
    status, _, _ = call(gateway, "GET", f"/projects/{PROJECT}/jobs", token=make_token(**token_kwargs))
    assert status == expected, case
    assert up.calls == []


def test_unsigned_and_garbage_tokens_are_denied():
    up = FakeUpstream(json_ok({}))
    gateway, _ = build(upstream_obj=up)
    unsigned = jwt.encode({"oid": OWNER}, None, algorithm="none")
    for token in (unsigned, "not.a.jwt", "x" * 9000):
        status, _, _ = call(gateway, "GET", f"/projects/{PROJECT}/jobs", token=token)
        assert status == 401
    assert up.calls == []


def test_signing_keys_unavailable_is_held():
    def broken():
        raise tokens.KeysUnavailable("down")
    up = FakeUpstream(json_ok({}))
    gateway, log = build(upstream_obj=up, keys=tokens.SigningKeys(fetcher=broken))
    status, _, _ = call(gateway, "GET", f"/projects/{PROJECT}/jobs", token=make_token())
    assert status == 503 and up.calls == [] and log[-1]["decision"] == "keys-unavailable"


# ---------------------------------------------------------------- binding

@pytest.mark.parametrize("env", [
    {},
    {"STUDIO_OWNER_PROJECT_ID": PROJECT},
    {"STUDIO_OWNER_ENTRA_OBJECT_ID": OWNER},
    {"STUDIO_OWNER_ENTRA_OBJECT_ID": OWNER.upper(), "STUDIO_OWNER_PROJECT_ID": PROJECT},
    {"STUDIO_OWNER_ENTRA_OBJECT_ID": "{" + OWNER + "}", "STUDIO_OWNER_PROJECT_ID": PROJECT},
    {"STUDIO_OWNER_ENTRA_OBJECT_ID": "00000000-0000-0000-0000-000000000000", "STUDIO_OWNER_PROJECT_ID": PROJECT},
    {"STUDIO_OWNER_ENTRA_OBJECT_ID": OWNER, "STUDIO_OWNER_PROJECT_ID": "*"},
    {"STUDIO_OWNER_ENTRA_OBJECT_ID": OWNER, "STUDIO_OWNER_PROJECT_ID": PROJECT},
    {**ENV, "STUDIO_ENTRY_EXPIRES_UTC": ""},
    {**ENV, "STUDIO_ENTRY_EXPIRES_UTC": "2026-12-08 01:00:00"},
    {**ENV, "STUDIO_ENTRY_EXPIRES_UTC": "2026-12-08T01:00:00+00:00"},
    {**ENV, "STUDIO_ENTRY_EXPIRES_UTC": "2026-13-40T01:00:00Z"},
])
def test_missing_or_malformed_owner_binding_fails_closed(env):
    assert load_owner_binding(env) is None
    up = FakeUpstream(json_ok({}))
    gateway, log = build(env=env, upstream_obj=up)
    for path in ("/projects/studio-projects", f"/projects/{PROJECT}/jobs"):
        status, _, _ = call(gateway, "GET", path, token=make_token())
        assert status == 503
    assert up.calls == [] and {r["decision"] for r in log} == {"binding-missing"}


def test_shell_is_served_without_binding_or_session(tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><div id=root></div>")
    (tmp_path / "assets" / "index-abc.js").write_text("console.log(1)")
    (tmp_path / ".env").write_text("SECRET=1")
    gateway, _ = build(env={}, static_root=str(tmp_path))
    status, headers, body = call(gateway, "GET", "/")
    assert status == 200 and b"root" in body
    assert b"frame-ancestors 'none'" in headers[b"content-security-policy"]
    assert b"connect-src 'self' https://login.microsoftonline.com" in headers[b"content-security-policy"]
    assert call(gateway, "GET", "/assets/index-abc.js")[0] == 200
    for missing in ("/.env", "/assets/../.env", "/projects", "/admin/jobs", "/nope"):
        assert call(gateway, "GET", missing)[0] in (400, 404, 503)
    assert call(gateway, "POST", "/")[0] == 405


# ---------------------------------------------------------------- owner reads

def test_owner_read_is_forwarded_with_only_the_bearer(no_network):
    payload = {"jobs": [{"job_id": JOB, "status": "completed", "created_at": "2026-12-01T00:00:00Z"}],
               "next_after": None}
    up = FakeUpstream(json_ok(payload))
    gateway, log = build(upstream_obj=up)
    token = make_token()
    status, headers, body = call(gateway, "GET", f"/projects/{PROJECT}/jobs", token=token,
                                 headers=[(b"cookie", b"session=should-not-forward"),
                                          (b"x-forwarded-host", b"evil.example")])
    assert status == 200 and json.loads(body) == payload
    assert headers[b"cache-control"] == b"private, no-store"
    assert up.calls == [{"target": f"/projects/{PROJECT}/jobs", "bearer": token, "accept": "application/json"}]
    assert log[-1] == {"method": "GET", "route": "job-list", "status": 200, "decision": "forwarded",
                       "ms": log[-1]["ms"]}


def test_all_allowlisted_owner_reads_forward_to_the_same_path():
    for path, query in [("/projects/studio-projects", b""),
                        (f"/projects/{PROJECT}/jobs", b"after=" + JOB.encode()),
                        (f"/projects/{PROJECT}/jobs/{JOB}", b""),
                        (f"/projects/{PROJECT}/jobs/{JOB}/video/metadata", b""),
                        (f"/projects/{PROJECT}/vocabulary", b"")]:
        payload = {"projects": []} if path.endswith("studio-projects") else {"ok": True}
        up = FakeUpstream(json_ok(payload))
        gateway, _ = build(upstream_obj=up)
        status, _, _ = call(gateway, "GET", path, token=make_token(), query=query)
        assert status == 200, path
        expected = path + ("?" + query.decode() if query else "")
        assert [c["target"] for c in up.calls] == [expected]


def test_owner_without_project_membership_gets_the_apis_denial():
    for upstream_status in (403, 404):
        upstream_body = json.dumps({"detail": "internal reason " + SECRET_PROMPT}).encode()
        up = FakeUpstream(FakeResponse(upstream_status, {"Content-Type": "application/json"}, upstream_body))
        gateway, log = build(upstream_obj=up)
        status, _, body = call(gateway, "GET", f"/projects/{PROJECT}/jobs/{JOB}", token=make_token())
        assert status == upstream_status and len(up.calls) == 1
        assert SECRET_PROMPT.encode() not in body and b"internal reason" not in body
        assert log[-1]["decision"] == "upstream-denied"


def test_owner_reading_an_unbound_project_is_denied_before_forwarding():
    up = FakeUpstream(json_ok({}))
    gateway, log = build(upstream_obj=up)
    for path in (f"/projects/{OTHER_PROJECT}/jobs", f"/projects/{OTHER_PROJECT}/jobs/{JOB}/video"):
        status, _, _ = call(gateway, "GET", path, token=make_token())
        assert status == 403
    assert up.calls == [] and {r["decision"] for r in log} == {"project-not-bound"}


def test_owner_video_streams_with_exact_length():
    data = b"\x00\x00\x00\x18ftypmp42" + b"v" * 200_000
    up = FakeUpstream(FakeResponse(200, {"Content-Type": "video/mp4", "Content-Length": str(len(data)),
                                         "Content-Disposition": f'inline; filename="{JOB}.mp4"'}, data))
    gateway, _ = build(upstream_obj=up)
    status, headers, body = call(gateway, "GET", f"/projects/{PROJECT}/jobs/{JOB}/video", token=make_token())
    assert status == 200 and body == data and headers[b"content-length"] == str(len(data)).encode()
    assert up.calls[0]["accept"] == "video/mp4"


def test_truncated_or_overlong_video_is_not_completed():
    for declared, actual in ((1000, 999), (1000, 1001)):
        up = FakeUpstream(FakeResponse(200, {"Content-Type": "video/mp4", "Content-Length": str(declared)},
                                       b"v" * actual))
        gateway, log = build(upstream_obj=up)
        with pytest.raises(ConnectionAbortedError):
            call(gateway, "GET", f"/projects/{PROJECT}/jobs/{JOB}/video", token=make_token())


# ---------------------------------------------------------------- writes and admin

WRITE_ROUTES = [
    ("POST", f"/projects/{PROJECT}/jobs"),
    ("PUT", f"/projects/{PROJECT}/jobs/{JOB}/draft"),
    ("POST", f"/projects/{PROJECT}/jobs/{JOB}/confirm"),
    ("POST", f"/projects/{PROJECT}/jobs/{JOB}/queue"),
    ("POST", f"/projects/{PROJECT}/estimates"),
    ("POST", f"/projects/{PROJECT}/one-clip-jobs"),
    ("POST", f"/projects/{PROJECT}/holds/{JOB}/cancel"),
    ("POST", f"/projects/{PROJECT}/studio-admin/jobs/{JOB}/settlement"),
    ("DELETE", f"/projects/{PROJECT}/jobs/{JOB}"),
    ("PATCH", f"/projects/{PROJECT}/jobs/{JOB}"),
    ("HEAD", f"/projects/{PROJECT}/jobs"),
    ("OPTIONS", f"/projects/{PROJECT}/jobs"),
]


@pytest.mark.parametrize("method,path", WRITE_ROUTES)
def test_every_job_write_is_refused_before_forwarding(method, path):
    env = {**ENV, "GATEWAY_ALLOW_WRITES": "true", "ENABLE_JOB_WRITES": "true", "STUDIO_WRITES": "on"}
    up = FakeUpstream(json_ok({}))
    gateway, log = build(env=env, upstream_obj=up)
    for token in (make_token(), make_token(oid=OTHER), None):
        status, headers, _ = call(gateway, method, path, token=token)
        assert status == 405 and headers[b"allow"] == b"GET"
    assert up.calls == [] and {r["decision"] for r in log} == {"write-refused"}


def test_no_write_switch_exists_in_the_gateway_source():
    import pathlib
    source = "".join(p.read_text() for p in pathlib.Path(gw_app.__file__).parent.glob("*.py"))
    assert routes.READ_METHODS == frozenset({"GET"})
    for name in ("ALLOW_WRITE", "ENABLE_WRITE", "WRITE_ENABLE", "WRITES_ENABLED", "READ_ONLY"):
        assert name not in source.upper()
    # The only environment reads are the owner binding and the static root.
    import re
    reads = set(re.findall(r'environ\.get\("([A-Z_]+)"', source)) | set(re.findall(r'_VAR = "([A-Z_]+)"', source))
    assert reads == {"STUDIO_OWNER_ENTRA_OBJECT_ID", "STUDIO_OWNER_PROJECT_ID", "STUDIO_ENTRY_EXPIRES_UTC",
                     "STUDIO_STATIC_ROOT"}


@pytest.mark.parametrize("path", [
    f"/projects/{PROJECT}/studio-admin/access",
    f"/projects/{PROJECT}/studio-admin/jobs",
    f"/projects/{PROJECT}/studio-admin/jobs/{JOB}",
    f"/projects/{PROJECT}/studio-admin/jobs/{JOB}/settlement",
    f"/projects/{PROJECT}/studio-admin/jobs/{JOB}/media/download",
    f"/projects/{PROJECT}/holds",
    f"/projects/{PROJECT}",
    "/projects/",
    f"/projects/{PROJECT}/jobs/{JOB}/video/extra",
    f"/projects/{PROJECT.upper()}/jobs",
])
def test_admin_and_unlisted_routes_are_refused(path):
    up = FakeUpstream(json_ok({}))
    gateway, _ = build(upstream_obj=up)
    status, _, _ = call(gateway, "GET", path, token=make_token())
    assert status in (400, 404)
    assert up.calls == []


@pytest.mark.parametrize("path,raw,query", [
    (f"/projects/{PROJECT}/jobs", f"/projects/{PROJECT}%2Fjobs".encode(), b""),
    (f"/projects/{PROJECT}/../{OTHER_PROJECT}/jobs", None, b""),
    (f"/projects//{PROJECT}/jobs", None, b""),
    (f"/projects/{PROJECT}/jobs", None, b"after=" + JOB.encode() + b"&x=1"),
    (f"/projects/{PROJECT}/jobs", None, b"after=..%2F"),
    (f"/projects/{PROJECT}/jobs/{JOB}", None, b"after=" + JOB.encode()),
    ("/projects/studio-projects", None, b"redirect=https://evil.example"),
])
def test_path_and_query_tricks_are_refused(path, raw, query):
    up = FakeUpstream(json_ok({}))
    gateway, _ = build(upstream_obj=up)
    status, _, _ = call(gateway, "GET", path, token=make_token(), raw_path=raw, query=query)
    assert status == 400 and up.calls == []


def test_get_with_a_body_is_refused():
    up = FakeUpstream(json_ok({}))
    gateway, _ = build(upstream_obj=up)
    for header in ((b"content-length", b"5"), (b"transfer-encoding", b"chunked")):
        status, _, _ = call(gateway, "GET", f"/projects/{PROJECT}/jobs", token=make_token(), headers=[header])
        assert status == 400
    duplicate = [(b"authorization", b"Bearer " + make_token(oid=OTHER).encode())]
    assert call(gateway, "GET", f"/projects/{PROJECT}/jobs", token=make_token(), headers=duplicate)[0] == 400
    assert up.calls == []


# ---------------------------------------------------------------- upstream held

@pytest.mark.parametrize("response,expected", [
    (FakeResponse(302, {"Location": "https://evil.example/"}), 502),
    (FakeResponse(307, {"Location": "/projects/x"}), 502),
    (FakeResponse(500, {"Content-Type": "application/json"}, b"{}"), 502),
    (FakeResponse(201, {"Content-Type": "application/json"}, b"{}"), 502),
    (FakeResponse(200, {"Content-Type": "text/html"}, b"<html>"), 502),
    (FakeResponse(200, {"Content-Type": "application/json", "Location": "https://x"}, b"{}"), 502),
    (FakeResponse(200, {"Content-Type": "application/json"}, b"not json"), 502),
    (FakeResponse(200, {"Content-Type": "application/json", "Content-Length": "99"}, b"{}"), 502),
    (FakeResponse(200, {"Content-Type": "application/json", "Content-Encoding": "gzip"}, b"{}"), 502),
    (FakeResponse(200, {"Content-Type": "application/json"}, b"[" + b"1," * 600_000 + b"1]"), 502),
    (FakeResponse(503, {"Content-Type": "application/json"}, b"{}"), 503),
])
def test_unexpected_upstream_answers_are_held(response, expected):
    up = FakeUpstream(response)
    gateway, log = build(upstream_obj=up)
    status, _, body = call(gateway, "GET", f"/projects/{PROJECT}/jobs", token=make_token())
    assert status == expected and len(up.calls) == 1 and response.closed
    assert b"evil" not in body


@pytest.mark.parametrize("headers", [
    {"Content-Type": "application/octet-stream", "Content-Length": "10"},
    {"Content-Type": "video/mp4"},
    {"Content-Type": "video/mp4", "Content-Length": str(pins.MAX_VIDEO_BYTES + 1)},
    {"Content-Type": "video/mp4", "Content-Length": "10", "Content-Disposition": 'attachment; filename="x.exe"'},
])
def test_unexpected_video_answers_are_held(headers):
    up = FakeUpstream(FakeResponse(200, headers, b"v" * 10))
    gateway, _ = build(upstream_obj=up)
    status, _, _ = call(gateway, "GET", f"/projects/{PROJECT}/jobs/{JOB}/video", token=make_token())
    assert status == 502


def test_unavailable_upstream_is_held():
    for error, expected in ((upstream.UpstreamUnavailable("down"), 503),
                            (upstream.UpstreamUnexpected("dup"), 502)):
        up = FakeUpstream(error=error)
        gateway, log = build(upstream_obj=up)
        status, _, body = call(gateway, "GET", f"/projects/{PROJECT}/jobs", token=make_token())
        assert status == expected and up.calls and log[-1]["status"] == expected
        if expected == 503:
            assert b"nothing was changed" in body


# ---------------------------------------------------------------- fixed upstream client

class RecordingConnection:
    instances = []

    def __init__(self, response_status=200, headers=(("Content-Type", "application/json"),)):
        self.requests = []
        self.response_status = response_status
        self.response_headers = list(headers)
        self.closed = False
        RecordingConnection.instances.append(self)

    def request(self, method, url, headers):
        self.requests.append((method, url, dict(headers)))

    def getresponse(self):
        conn = self

        class R:
            status = conn.response_status

            def getheaders(self):
                return conn.response_headers

            def read(self, size):
                return b"{}"
        return R()

    def close(self):
        self.closed = True


def test_fixed_upstream_sends_exactly_one_get_with_rebuilt_headers():
    conn = RecordingConnection(302, [("Location", "https://evil.example/")])
    client = upstream.FixedUpstream(connection_factory=lambda: conn)
    response = client.get(f"/projects/{PROJECT}/jobs", "tok", "application/json")
    assert response.status == 302           # returned, never followed
    assert conn.requests == [("GET", f"/projects/{PROJECT}/jobs",
                              {"Host": pins.UPSTREAM_HOST, "Authorization": "Bearer tok",
                               "Accept": "application/json", "User-Agent": "vr43-owner-gateway",
                               "Connection": "close"})]
    with pytest.raises(upstream.UpstreamUnavailable):
        client.get("https://evil.example/projects/x", "tok", "application/json")
    dup = RecordingConnection(200, [("Content-Length", "2"), ("Content-Length", "3")])
    with pytest.raises(upstream.UpstreamUnexpected):
        upstream.FixedUpstream(connection_factory=lambda: dup).get("/projects/x", "t", "application/json")
    assert dup.closed


def test_default_upstream_connection_is_pinned_and_unconnected():
    conn = upstream.FixedUpstream._default_connection()
    assert isinstance(conn, http.client.HTTPSConnection)
    assert (conn.host, conn.port) == (pins.UPSTREAM_HOST, 443)
    assert conn.sock is None and conn._tunnel_host is None   # never connected, no proxy tunnel
    assert pins.UPSTREAM_ORIGIN == "https://ca-textvideo-api-v44-pilot.internal.livelystone-efc4330f.eastus.azurecontainerapps.io"


def test_jwks_fetch_is_pinned_and_refuses_redirects(monkeypatch):
    RecordingConnection.instances.clear()
    seen = {}

    def factory(host, port, timeout, context):
        seen.update(host=host, port=port)
        return RecordingConnection(301, [("Location", "https://evil.example/keys")])
    monkeypatch.setattr(tokens.http.client, "HTTPSConnection", factory)
    with pytest.raises(tokens.KeysUnavailable):
        tokens.fetch_entra_jwks()
    assert seen == {"host": "login.microsoftonline.com", "port": 443}
    assert RecordingConnection.instances[0].requests[0][1] == f"/{pins.TENANT_ID}/discovery/v2.0/keys"


def test_signing_key_refresh_is_rate_limited():
    calls = []
    clock = [1000.0]

    def fetch():
        calls.append(1)
        return {"keys": [JWK]}
    keys = tokens.SigningKeys(fetcher=fetch, clock=lambda: clock[0])
    keys.get("fixture-kid")
    for _ in range(5):
        with pytest.raises(tokens.TokenInvalid):
            keys.get("unknown")
    assert len(calls) == 1
    clock[0] += pins.JWKS_MIN_REFRESH_SECONDS
    with pytest.raises(tokens.TokenInvalid):
        keys.get("unknown")
    assert len(calls) == 2


# ---------------------------------------------------------------- logs

def test_logs_carry_no_token_cookie_query_prompt_or_body(capsys):
    body = json.dumps({"job_id": JOB, "status": "completed", "prompt": SECRET_PROMPT,
                       "created_at": "2026-12-01T00:00:00Z"}).encode()
    up = FakeUpstream(FakeResponse(200, {"Content-Type": "application/json"}, body))
    gateway = OwnerGateway(environ=dict(ENV), static_root="",
                           keys=tokens.SigningKeys(fetcher=lambda: {"keys": [JWK]}), upstream=up)
    token = make_token()
    call(gateway, "GET", f"/projects/{PROJECT}/jobs/{JOB}", token=token,
         headers=[(b"cookie", b"c=cookie-value")])
    call(gateway, "GET", f"/projects/{PROJECT}/jobs", token=token, query=b"after=" + JOB.encode())
    call(gateway, "POST", f"/projects/{PROJECT}/jobs", token=token)
    call(gateway, "GET", f"/projects/{PROJECT}/jobs", token=make_token(oid=OTHER))
    out = capsys.readouterr().out
    lines = [json.loads(line) for line in out.splitlines()]
    assert len(lines) == 4 and all(set(r) == {"method", "route", "status", "decision", "ms"} for r in lines)
    for secret in (token, token.split(".")[1], "cookie-value", SECRET_PROMPT, JOB, PROJECT, OWNER, OTHER, "after"):
        assert secret not in out


# ---------------------------------------------------------------- review round 1 (pre-review findings)

def test_project_list_shows_only_the_bound_project():
    listing = {"projects": [{"id": OTHER_PROJECT, "name": "other secret name"},
                            {"id": PROJECT, "name": "Bound"}]}
    up = FakeUpstream(json_ok(listing))
    gateway, _ = build(upstream_obj=up)
    status, _, body = call(gateway, "GET", "/projects/studio-projects", token=make_token())
    assert status == 200 and json.loads(body) == {"projects": [{"id": PROJECT, "name": "Bound"}]}
    assert b"other secret name" not in body and OTHER_PROJECT.encode() not in body
    for bad in ({"projects": "x"}, {"projects": [1]}, [], {"items": []}):
        gateway, _ = build(upstream_obj=FakeUpstream(json_ok(bad)))
        assert call(gateway, "GET", "/projects/studio-projects", token=make_token())[0] == 502


def test_stale_keys_are_not_served_and_refetch_stays_rate_limited():
    calls, clock, up_state = [], [1000.0], {"ok": True}

    def fetch():
        calls.append(1)
        if not up_state["ok"]:
            raise tokens.KeysUnavailable("down")
        return {"keys": [JWK]}
    keys = tokens.SigningKeys(fetcher=fetch, clock=lambda: clock[0])
    keys.get("fixture-kid")
    up_state["ok"] = False
    clock[0] += pins.JWKS_TTL_SECONDS + 1
    for _ in range(5):
        with pytest.raises(tokens.KeysUnavailable):
            keys.get("fixture-kid")
    assert len(calls) == 2
    up_state["ok"] = True
    clock[0] += pins.JWKS_MIN_REFRESH_SECONDS
    assert keys.get("fixture-kid") is not None and len(calls) == 3


def test_jwks_entries_are_filtered_and_bounded(monkeypatch):
    enc_only = {**JWK, "use": "enc"}
    with pytest.raises(tokens.KeysUnavailable):
        tokens.SigningKeys(fetcher=lambda: {"keys": [enc_only]}).get("fixture-kid")

    class Big(RecordingConnection):
        def getresponse(self):
            class R:
                status = 200

                def getheaders(self):
                    return []

                def read(self, size):
                    return b" " * size
            return R()
    monkeypatch.setattr(tokens.http.client, "HTTPSConnection", lambda *a, **k: Big())
    with pytest.raises(tokens.KeysUnavailable):
        tokens.fetch_entra_jwks()


@pytest.mark.parametrize("response", [
    FakeResponse(200, {"Content-Type": "application/json", "Content-Length": "²"}, b"{}"),
    FakeResponse(200, {"Content-Type": "application/json", "Transfer-Encoding": "chunked"}, b"{}"),
    FakeResponse(200, {"Content-Type": "text/plain"}, b"{}"),
])
def test_odd_json_framing_is_held_not_crashed(response):
    gateway, log = build(upstream_obj=FakeUpstream(response))
    assert call(gateway, "GET", f"/projects/{PROJECT}/jobs", token=make_token())[0] == 502
    assert log[-1]["decision"] == "upstream-unexpected"


def test_incomplete_upstream_read_is_held():
    class Broken(FakeResponse):
        def read(self, size):
            raise http.client.IncompleteRead(b"")
    gateway, log = build(upstream_obj=FakeUpstream(Broken(200, {"Content-Type": "application/json"})))
    assert call(gateway, "GET", f"/projects/{PROJECT}/jobs", token=make_token())[0] == 503
    up = FakeUpstream(FakeResponse(200, {"Content-Type": "video/mp4", "Content-Length": "¹"}, b"v"))
    gateway, _ = build(upstream_obj=up)
    assert call(gateway, "GET", f"/projects/{PROJECT}/jobs/{JOB}/video", token=make_token())[0] == 502


def test_static_loader_skips_dotfiles_and_links(tmp_path):
    (tmp_path / "index.html").write_text("<html>")
    (tmp_path / ".hidden.js").write_text("x")
    secret = tmp_path.parent / "outside-secret.txt"
    secret.write_text("secret")
    (tmp_path / "link.txt").symlink_to(secret)
    files = gw_app.load_static(str(tmp_path))
    assert set(files) == {"/", "/index.html"}


def test_security_headers_and_query_bound():
    gateway, _ = build()
    status, headers, _ = call(gateway, "GET", f"/projects/{PROJECT}/jobs", token=make_token())
    assert headers[b"strict-transport-security"] == b"max-age=86400"
    assert headers[b"x-content-type-options"] == b"nosniff" and headers[b"x-frame-options"] == b"DENY"
    up = FakeUpstream(json_ok({}))
    gateway, _ = build(upstream_obj=up)
    assert call(gateway, "GET", f"/projects/{PROJECT}/jobs", token=make_token(), query=b"a" * 129)[0] == 400
    assert up.calls == []


def test_nil_project_binding_fails_closed():
    assert load_owner_binding({**ENV, "STUDIO_OWNER_PROJECT_ID": "00000000-0000-0000-0000-000000000000"}) is None


# ---------------------------------------------------------------- window end

def test_window_end_closes_every_protected_read_without_forwarding(tmp_path):
    (tmp_path / "index.html").write_text("<html>")
    end = "2026-12-08T03:00:00Z"
    end_epoch = 1796698800.0
    clock = [end_epoch - 1]
    up = FakeUpstream(json_ok({"projects": []}))
    log = []
    gateway = OwnerGateway(environ={**ENV, "STUDIO_ENTRY_EXPIRES_UTC": end}, static_root=str(tmp_path),
                           keys=tokens.SigningKeys(fetcher=lambda: {"keys": [JWK]}), upstream=up,
                           logger=log.append, clock=lambda: clock[0])
    # make_token uses real time; the gateway clock is only used for the window end
    assert call(gateway, "GET", "/projects/studio-projects", token=make_token())[0] == 200
    clock[0] = end_epoch
    for path in ("/projects/studio-projects", f"/projects/{PROJECT}/jobs", f"/projects/{PROJECT}/jobs/{JOB}/video"):
        status, _, body = call(gateway, "GET", path, token=make_token())
        assert status == 503 and b"has closed" in body
    assert call(gateway, "GET", "/projects/studio-projects")[0] == 503      # before any token check
    assert call(gateway, "POST", f"/projects/{PROJECT}/jobs")[0] == 405      # writes stay refused
    assert call(gateway, "GET", "/")[0] == 200                               # shell only
    assert len(up.calls) == 1 and log[-4]["decision"] == "entry-expired"
