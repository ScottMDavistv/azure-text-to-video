"""Release 5.2.2 C3: the owner's long-video download through the durable gateway (offline)."""
import asyncio

import pytest

from studio_owner_gateway import pins
from studio_durable_gateway import app
from test_durable_owner_gateway import MODE, RecordingUpstream, gateway
from test_owner_gateway import JOB, OTHER, PROJECT, FakeResponse, make_token

EXPORT = f"/projects/{PROJECT}/long-video/quotes/{JOB}/export"
ON = {**MODE, "STUDIO_ENABLE_LONG_VIDEO_EXPORT": "true"}


def video(body, **headers):
    base = {"content-type": "video/mp4", "content-length": str(len(body)),
            "content-disposition": f'inline; filename="{JOB}.mp4"', "accept-ranges": "bytes", "etag": '"e1"'}
    return FakeResponse(200, {**base, **headers}, body)


def get(g, path=EXPORT, *, token=True, method="GET", query=b"", extra=()):
    headers = [(b"authorization", ("Bearer " + (make_token() if token is True else token)).encode())] if token else []
    headers += [(b"content-length", b"0"), *extra]
    scope = {"type": "http", "method": method, "path": path, "raw_path": path.encode(),
             "query_string": query, "headers": headers}
    sent = []

    async def recv():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def capture(event):
        sent.append(event)

    try:
        asyncio.run(g(scope, recv, capture))
    except ConnectionAbortedError:
        sent.append({"type": "aborted"})
    start = next(x for x in sent if x["type"] == "http.response.start")
    body = b"".join(x.get("body", b"") for x in sent if x["type"] == "http.response.body")
    return start["status"], dict(start["headers"]), body, sent


def test_export_relay_is_off_by_default():
    up = RecordingUpstream(video(b"x" * 10))
    g, log = gateway(up, MODE)
    assert get(g)[0] == 404 and not up.requests and log[-1]["decision"] == "route-refused"


def test_owner_download_streams_the_exact_published_bytes_once():
    body = bytes(range(256)) * 300
    up = RecordingUpstream(video(body))
    g, log = gateway(up, ON)
    status, headers, got, _ = get(g)
    assert (status, got) == (200, body)
    assert headers[b"content-type"] == b"video/mp4" and headers[b"cache-control"] == b"private, no-store"
    assert headers[b"content-length"] == str(len(body)).encode()
    assert headers[b"accept-ranges"] == b"none"          # Whole file only through Studio.
    assert headers[b"content-disposition"] == f'inline; filename="{JOB}.mp4"'.encode()
    assert len(up.requests) == 1
    method, path, bearer, accept = up.requests[0]
    assert (method, path, accept) == ("GET", EXPORT, "video/mp4") and bearer
    assert log[-1]["route"] == "lv-export" and log[-1]["decision"] == "forwarded"


@pytest.mark.parametrize("kwargs,status", [
    ({"token": False}, 401),
    ({"token": "not-a-jwt"}, 401),
    ({"path": f"/projects/{JOB}/long-video/quotes/{JOB}/export"}, 403),      # not the bound project
    ({"method": "POST"}, 405),
    ({"method": "DELETE"}, 405),
    ({"query": b"download=1"}, 400),
    ({"path": f"/projects/{PROJECT}/long-video/quotes/{JOB}/export/"}, 404),
    ({"path": f"/projects/{PROJECT}/long-video/quotes/not-a-uuid/export"}, 404),
])
def test_refused_requests_never_reach_the_api(kwargs, status):
    up = RecordingUpstream(video(b"x" * 10))
    g, _ = gateway(up, ON)
    assert get(g, **kwargs)[0] == status and not up.requests


def test_a_non_owner_token_is_refused_before_the_api():
    up = RecordingUpstream(video(b"x" * 10))
    g, _ = gateway(up, ON)
    assert get(g, token=make_token(oid=OTHER))[0] == 403 and not up.requests


@pytest.mark.parametrize("status", [401, 403, 404, 409])
def test_api_refusals_pass_through_without_media(status):
    up = RecordingUpstream(FakeResponse(status, {"content-type": "application/json", "content-length": "2"}, b"{}"))
    g, _ = gateway(up, ON)
    code, headers, body, _ = get(g)
    assert code == status and headers[b"content-type"].startswith(b"application/json") and b"mp4" not in body


@pytest.mark.parametrize("make", [
    lambda: video(b"x" * 10, **{"content-type": "application/octet-stream"}),
    lambda: video(b"x" * 10, **{"content-length": "0"}),
    lambda: video(b"x" * 10, **{"content-length": str(app.LONG_VIDEO_MAX_BYTES + 1)}),
    lambda: video(b"x" * 10, **{"content-disposition": 'attachment; filename="../x.mp4"'}),
    lambda: video(b"x" * 10, **{"transfer-encoding": "chunked"}),
    lambda: video(b"x" * 10, **{"content-encoding": "gzip"}),
    lambda: FakeResponse(206, {"content-type": "video/mp4", "content-length": "10"}, b"x" * 10),
])
def test_unexpected_api_answers_are_held(make):
    g, log = gateway(RecordingUpstream(make()), ON)
    assert get(g)[0] == 502 and log[-1]["decision"] == "upstream-unexpected"


def test_a_short_body_breaks_the_download_instead_of_completing_it():
    response = video(b"x" * 10, **{"content-length": "20"})
    g, _ = gateway(RecordingUpstream(response), ON)
    status, _, _, sent = get(g)
    assert status == 200 and sent[-1] == {"type": "aborted"}
    assert not any(x.get("more_body") is False for x in sent if x["type"] == "http.response.body")


def test_long_video_limit_is_larger_but_one_clip_keeps_its_own():
    assert app.LONG_VIDEO_MAX_BYTES == 512 * 1024 * 1024 > pins.MAX_VIDEO_BYTES
    one_clip = f"/projects/{PROJECT}/jobs/{JOB}/video"
    too_big = str(pins.MAX_VIDEO_BYTES + 1)
    g, _ = gateway(RecordingUpstream(video(b"x" * 10, **{"content-length": too_big})), ON)
    assert get(g, one_clip)[0] == 502
    g, _ = gateway(RecordingUpstream(video(b"x" * 10, **{"content-length": too_big})), ON)
    status, _, _, sent = get(g)
    assert status == 200 and sent[-1] == {"type": "aborted"}     # Accepted size; short body still breaks.
