"""Release 5.4 through the durable gateway: picture uploads, lengths, sound and pictures in quotes, one endpoint for each
shot in the ledger preview, the key policy step, the address Fal reads a picture from, and waking the API."""
import asyncio
import base64
import copy
import hmac
import json

import pytest

from studio_durable_gateway import app
from test_durable_owner_gateway import JOB, PROJECT, _Conn, _real, send_to_gateway
from test_r184_ledger_gateway import ON, PREVIEW, PREVIEW_DOC, QUOTES_ONLY

IMAGES = f"/projects/{PROJECT}/long-video/images"
PIC, STORED = b"\x89PNG fixture", {"image": "a" * 64, "size_bytes": 900, "width": 320, "height": 180}
T2V, R2V = "alibaba/happy-wan/text-to-video", "alibaba/happy-wan/reference-to-video"
KEY = "5a" * 32                                       # synthetic


def made(n=0, ends=4_000_000_000, key=KEY):
    """An address as the API makes it (``reference_images._make``)."""
    head = bytes([n % 256, n // 256]) + b"\x01\xbf\xbe" * 10 + ends.to_bytes(4, "big") + b"\x01" * 32
    mac = hmac.new(bytes.fromhex(key), b"vr-reference-v1" + head, "sha256").digest()[:16]
    return "/fal-reference/" + base64.urlsafe_b64encode(head + mac).decode()


GRANT = made()
ON = {**ON, "STUDIO_REFERENCE_KEY": KEY}


def upload(g, raw=PIC, kind=b"image/png", length=None, path=IMAGES, extra=()):
    h = [(b"content-length", str(len(raw) if length is None else length).encode()), (b"content-type", kind), *extra]
    return send_to_gateway(g, "POST", path, raw_body=raw, headers=h)


def test_a_picture_is_relayed_whole_with_its_type_and_only_its_name_comes_back():
    conn = _Conn(201, STORED)
    g, log = _real(conn, ON)
    assert upload(g) == (201, STORED)
    [(method, path, body, headers)] = conn.calls
    assert (method, path, bytes(body), headers["Content-Type"]) == ("POST", IMAGES, PIC, "image/png")
    assert log[-1]["route"] == "lv-image"
    for bad in ({**STORED, "blob": "x"}, {**STORED, "image": "x"}, {**STORED, "width": 0}):
        g, _ = _real(_Conn(201, bad), ON)
        assert upload(g)[0] == 502


def test_a_wrong_picture_request_never_reaches_the_api():
    conn = _Conn(201, STORED)
    g, _ = _real(conn, ON)
    assert upload(g, kind=b"image/svg+xml")[0] == 422 and upload(g, kind=b"application/json")[0] == 422
    assert upload(g, b"")[0] == 422 and upload(g, length=99)[0] == 422
    assert upload(g, length=10 * 1024 * 1024 + 1)[0] == 413
    assert upload(g, extra=[(b"x-ledger-owner-token", b"x")])[0] == 400
    assert upload(g, path=IMAGES.replace(PROJECT, JOB))[0] == 403
    g, _ = _real(conn, QUOTES_ONLY)
    assert upload(g)[0] == 405 and not conn.calls
    g, _ = _real(_Conn(422, {"detail": {"code": "image_too_small"}}), ON)
    assert upload(g) == (422, {"detail": app.REFUSED, "code": "image_too_small"})


def mint(shots, model="happywan-720p", **kw):
    return {"model_id": model, "shared_brief": "", "concurrency": 1, "shots": shots, **kw}


SHOT = {"prompt": "a", "duration_s": 3}


def test_the_quote_request_takes_the_models_own_lengths_sound_and_picture_names_only():
    ok = lambda d, ledger=True: app._payload_ok("lv-mint", d, hosted=True, ledger=ledger)          # noqa: E731
    for d in range(0, 17):
        assert ok(mint([{**SHOT, "duration_s": d}])) is (2 <= d <= 10)
        assert ok(mint([{**SHOT, "duration_s": d}], "wan26-720p")) is (d in (5, 10))
    assert ok(mint([{**SHOT, "images": ["a" * 64, "b" * 64]}], sound="scene"))
    assert not ok(mint([{**SHOT, "images": ["a" * 64]}]), ledger=False)
    for bad in ([], ["a" * 64] * 2, ["https://x/a.png"], [f"{i:064x}" for i in range(5)], "a" * 64, None):
        assert not ok(mint([{**SHOT, "images": bad}])), bad
    assert not ok(mint([SHOT], sound="music")) and not ok(mint([{"prompt": "a", "duration_s": 5}], "wan26-720p", sound="all"))
    assert not ok(mint([{"prompt": "a", "duration_s": 5, "images": ["a" * 64]}], "wan26-720p"))
    assert not ok(mint([{**SHOT, "references": []}])) and not ok(mint([{**SHOT, "duration_s": 3.0}]))


def test_the_quote_answer_must_repeat_the_sound_and_the_number_of_pictures():
    spec = app._mutation("POST", f"/projects/{PROJECT}/long-video/quotes", long_video=True, ledger=True)
    sent = mint([SHOT, {**SHOT, "images": ["a" * 64]}], sound="scene")
    doc = {"state": "quoted", "submission_authorized": False, "project_id": PROJECT, "quote_id": JOB, "quote_digest": "d" * 64,
           "profile": "happywan-720p", "model_id": "happywan-720p", "endpoint_id": T2V, "resolution": "720p", "currency": "USD",
           "pricing_version": "v", "expires_at": "x", "shot_count": 2, "duration_s": 6, "concurrency": 1, "estimated_cents": 60,
           "quote_ceiling_cents": 60, "sound": "scene",
           "shots": [{"position": i, "duration_s": 3, "estimated_cents": 30, "reference_images": i - 1} for i in (1, 2)]}
    assert app._long_video_receipt(spec, {**doc, "prompt": "secret"}, sent, ledger=True) == doc
    for change in ({"sound": "all"}, {"sound": None}):
        with pytest.raises(ValueError):
            app._long_video_receipt(spec, {**doc, **change}, sent, ledger=True)
    for n in (0, 2, True, None):
        bad = copy.deepcopy(doc)
        bad["shots"][1]["reference_images"] = n
        with pytest.raises(ValueError):
            app._long_video_receipt(spec, bad, sent, ledger=True)


def preview_doc(endpoint, *per_shot):
    doc = copy.deepcopy(PREVIEW_DOC)
    doc["values"]["endpoint"] = endpoint
    for row, one in zip(doc["values"]["shots"], per_shot):
        if one is not None:
            row.append(one)
    return doc


def test_the_ledger_preview_names_every_endpoint_and_any_disagreement_is_refused():
    g, _ = _real(_Conn(200, preview_doc(sorted([T2V, R2V]), T2V, R2V)), ON)
    status, doc = send_to_gateway(g, "POST", PREVIEW)
    assert status == 200 and doc["endpoints"] == sorted([T2V, R2V])
    for bad in (preview_doc([T2V], T2V, R2V), preview_doc([R2V, T2V][::-1], T2V, R2V), preview_doc(T2V, T2V, T2V), preview_doc([T2V], T2V),
                preview_doc([T2V]), preview_doc(["other/model"], "other/model", "other/model"), preview_doc("other/model"), preview_doc(None)):
        g, _ = _real(_Conn(200, bad), ON)
        assert send_to_gateway(g, "POST", PREVIEW)[0] == 502


def test_the_policy_step_is_routed_like_the_other_setup_steps():
    path = f"/projects/{PROJECT}/ledger/setup/accept-key-policy"
    assert app._mutation("POST", path, long_video=True, ledger=True, setup=True) == app.Mutation("lv-setup", PROJECT, "accept-key-policy", 200)
    assert {"policy_not_accepted", "policy_already_accepted", "activation_mismatch"} <= app.LV_REASON_CODES


# ------------------------------------------------------------------ the address Fal reads
class Image:
    """The API's answer to one picture request."""

    def __init__(self, status=200, body=b"jpeg-bytes", **headers):
        self.status, self.body, self.calls = status, body, []
        self.headers = {"content-type": "image/jpeg", "content-length": str(len(body)), **headers}

    def request(self, method, path, body=None, headers=None):
        self.calls.append((method, path, body, headers))

    def getresponse(self):
        return self

    def getheaders(self):
        return list(self.headers.items())

    def read(self, n=-1):
        return self.body[:n] if n >= 0 else self.body

    def close(self):
        pass


def fetch(conn, path=GRANT, method="GET", env=ON, **kw):
    g, log = _real(conn, env)
    sent = []

    async def recv():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(m):
        sent.append(m)
    asyncio.run(g({"type": "http", "method": method, "path": path, "raw_path": path.encode(), "query_string": kw.get("query", b""),
                   "headers": kw.get("headers", [])}, recv, send))
    return sent[0]["status"], b"".join(m.get("body", b"") for m in sent[1:]), log


def test_a_picture_goes_out_without_a_sign_in_and_its_address_only_in_a_header():
    conn = Image()
    status, body, log = fetch(conn)
    assert (status, body) == (200, b"jpeg-bytes")
    [(method, path, sent, headers)] = conn.calls
    assert (method, path, sent) == ("GET", "/fal-reference", None) and headers["X-Reference-Grant"] == GRANT.rpartition("/")[2]
    assert "Authorization" not in headers
    assert log == [{**log[0], "route": "fal-reference", "status": 200, "decision": "forwarded"}] and GRANT[15:60] not in json.dumps(log)


@pytest.mark.parametrize("conn", [Image(404), Image(302, location="https://x"), Image(500), Image(body=b"x", **{"content-length": "2"}),
                                  Image(**{"content-type": "text/html"}), Image(**{"content-length": str(13 * 1024 * 1024)}), Image(206)])
def test_anything_but_a_whole_picture_is_the_same_404(conn):
    status, body, log = fetch(conn)
    assert (status, json.loads(body)) == (404, {"detail": "Not found."}) and GRANT[15:60] not in json.dumps(log)


@pytest.mark.parametrize("kw", [{"path": GRANT + "a"}, {"path": GRANT[:-1]}, {"path": GRANT + "/"}, {"query": b"x=1"}, {"method": "POST"},
                                {"headers": [(b"content-length", b"1")]}, {"env": QUOTES_ONLY}])
def test_a_wrong_address_or_request_never_reaches_the_api(kw):
    conn = Image()
    status, body, log = fetch(conn, **kw)
    assert status in (400, 404) and not conn.calls and GRANT[15:60] not in json.dumps(log)


@pytest.mark.parametrize("path", [made(key="5b" * 32), made(ends=1), GRANT[:-3] + "AAA", made(ends=1)[:70] + GRANT[70:]])
def test_a_made_up_or_expired_address_never_reaches_the_api(path):
    conn = Image()
    assert fetch(conn, path=path)[0] == 404 and not conn.calls


def test_without_the_signing_key_no_address_is_served():
    for raw in (None, "", "x", "5A" * 32, "5a" * 31):
        gate = app.ReferenceGate(raw)
        assert gate.enter(GRANT.rpartition("/")[2]) == "reference-refused"


def test_a_real_address_is_limited_each_by_itself_all_together_and_at_once():
    now = [1000.0]
    gate = app.ReferenceGate(KEY, clock=lambda: now[0])
    use = lambda n=0: (gate.enter(made(n).rpartition("/")[2]), gate._running)    # noqa: E731
    assert [use(i)[0] for i in range(app.REFERENCE_AT_ONCE + 1)] == [None] * app.REFERENCE_AT_ONCE + ["reference-limited"]
    for _ in range(app.REFERENCE_AT_ONCE):
        gate.leave()

    def went(n):
        why = gate.enter(made(n).rpartition("/")[2])
        if why is None:
            gate.leave()
        return why is None
    assert sum(went(0) for _ in range(100)) == app.REFERENCE_PER_GRANT - 1       # one use above
    assert sum(went(100 + i) for i in range(400)) == app.REFERENCE_PER_MINUTE - app.REFERENCE_AT_ONCE - app.REFERENCE_PER_GRANT + 1
    now[0] += 60
    assert went(700) and not went(0)                                             # a minute later: others go on, the used-up one never does


def test_a_limited_or_failed_read_always_gives_its_place_back():
    g, log = _real(Image(500), ON)
    for _ in range(app.REFERENCE_AT_ONCE + 2):
        assert send_to_gateway(g, "GET", GRANT)[0] == 404
    assert g._references._running == 0 and {x["decision"] for x in log} == {"upstream-denied"}


# ------------------------------------------------------------------ waking the API
def _open(g, *paths, cookie=None, headers=()):
    """Opens pages; returns the headers of each answer."""
    out = []

    async def recv():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def run():
        for path in paths:
            async def send(m):
                if m["type"] == "http.response.start":
                    out.append((m["status"], m["headers"]))
            h = [*headers, *([(b"cookie", cookie)] if cookie else [])]
            await g({"type": "http", "method": "GET", "path": path, "raw_path": path.encode(), "query_string": b"", "headers": h}, recv, send)
        if g._waking is not None:
            await g._waking
    asyncio.run(run())
    return out


def _waking():
    woken = []
    g, _ = _real(_Conn(200, {}), ON)
    g.upstream = type("U", (), {"wake": lambda self: woken.append(1)})()
    return g, woken


def _mark(g):
    return g._seen.header()[1].split(b";")[0]


def test_the_owners_browser_wakes_the_api_at_most_every_five_minutes_and_24_times_a_day():
    g, woken = _waking()
    mark = b"theme=dark; " + _mark(g)
    _open(g, "/healthz", "/assets/x.js", cookie=mark)
    assert not woken
    _open(g, "/", "/", "/index.html", cookie=mark)
    assert len(woken) == 1

    def later(seconds):
        g._wakes = type(g._wakes)(t - seconds for t in g._wakes)
    for _ in range(40):
        later(app.WAKE_EVERY_S)
        _open(g, "/", cookie=mark)
    assert len(woken) == app.WAKES_PER_DAY
    later(86400)
    _open(g, "/", cookie=mark)
    assert len(woken) == app.WAKES_PER_DAY + 1


def test_nobody_else_wakes_it_however_often_the_gateway_restarts():
    real = _mark(_waking()[0])
    name, _, value = real.partition(b"=")
    for bad in (None, b"x=1", name + b"=", name + b"=" + b"A" * 48, real[:-1] + (b"A" if real[-1:] != b"A" else b"B") * 1, b"x" + real, name + b"=" + value + b"A"):
        for _ in range(5):                                                       # a new process each time: no memory to rely on
            g, woken = _waking()
            _open(g, "/", "/index.html", cookie=bad)
            assert not woken, bad
    g, woken = _waking()
    g._seen._wall = lambda: 4_000_000_000                                        # the mark ended
    _open(g, "/", cookie=real)
    g2, _ = _real(_Conn(200, {}), {k: v for k, v in ON.items() if k != "STUDIO_REFERENCE_KEY"})
    assert not woken and g2._seen.left([(b"cookie", real)]) == 0


def test_only_an_answer_to_the_signed_in_owner_sets_the_mark_and_it_opens_nothing():
    from test_durable_owner_gateway import make_token
    from test_r53_build_status_gateway import BUILDS, LIST
    signed_in = [(b"authorization", ("Bearer " + make_token()).encode())]
    conn = _Conn(200, LIST)
    g, _ = _real(conn, ON)
    marks = lambda answer: [v for k, v in answer[1] if k == b"set-cookie"]       # noqa: E731
    for headers, cookie in (((), None), ([(b"authorization", b"Bearer x")], None), ((), _mark(g))):
        [got] = _open(g, BUILDS, headers=headers, cookie=cookie)
        assert got[0] == 401 and not marks(got)
    assert not conn.calls
    [got] = _open(g, BUILDS, headers=signed_in)
    [mark] = marks(got)
    assert got[0] == 200 and mark.endswith(b"; Path=/; Max-Age=2592000; Secure; HttpOnly; SameSite=Lax")
    assert g._seen.left([(b"cookie", mark.split(b";")[0])]) > 29 * 86400
    [again] = _open(g, BUILDS, headers=signed_in, cookie=mark.split(b";")[0])
    assert again[0] == 200 and not marks(again)                                  # not on every answer


def test_the_wake_is_one_health_read_with_no_credential_and_no_failure():
    conn = Image(body=b"{}")
    app.DurableUpstream(connection_factory=lambda: conn).wake()
    assert conn.calls == [("GET", "/health", None, conn.calls[0][3])] and "Authorization" not in conn.calls[0][3]

    class Down(Image):
        def getresponse(self):
            raise OSError("asleep")
    app.DurableUpstream(connection_factory=Down).wake()
