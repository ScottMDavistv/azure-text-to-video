"""Release 5.2.2: the long-video export stops on disconnect and within a deadline
(ChatGPT review of ed6f317, Medium 4). One-clip delivery is unchanged."""
import asyncio
import threading
import time

import pytest

from studio_durable_gateway import app
from studio_owner_gateway import app as owner_app
from test_durable_owner_gateway import RecordingUpstream, gateway
from test_owner_gateway import JOB, PROJECT, make_token
from test_r522_export_relay import EXPORT, ON, video

CHUNK = owner_app.CHUNK


class SlowResponse:
    """A video answer whose reads take `delay` seconds each and are counted."""

    def __init__(self, size, delay=0.0):
        self.status = 200
        self.headers = {"content-type": "video/mp4", "content-length": str(size),
                        "content-disposition": f'inline; filename="{JOB}.mp4"'}
        self.remaining, self.delay = size, delay
        self.bytes_read = self.reads = 0
        self.closed = threading.Event()

    def read(self, size):
        self.reads += 1
        deadline = time.monotonic() + self.delay
        while time.monotonic() < deadline and not self.closed.is_set():
            time.sleep(0.005)
        n = min(size, self.remaining)
        self.remaining -= n
        self.bytes_read += n
        return b"v" * n

    def close(self):
        self.closed.set()


def drive(g, path=EXPORT, *, disconnect_after_body=None, disconnect_after_s=None):
    """Run one GET; the client disconnects after N body chunks or after a delay."""
    scope = {"type": "http", "method": "GET", "path": path, "raw_path": path.encode(), "query_string": b"",
             "headers": [(b"authorization", ("Bearer " + make_token()).encode()), (b"content-length", b"0")]}
    sent = []

    async def main():
        hang_up = asyncio.Event()
        first = True

        async def recv():
            nonlocal first
            if first:
                first = False
                return {"type": "http.request", "body": b"", "more_body": False}
            if disconnect_after_s is not None:
                await asyncio.sleep(disconnect_after_s)
            else:
                await hang_up.wait()
            return {"type": "http.disconnect"}

        async def capture(event):
            sent.append(event)
            bodies = [x for x in sent if x["type"] == "http.response.body" and x.get("body")]
            if disconnect_after_body is not None and len(bodies) >= disconnect_after_body:
                hang_up.set()

        try:
            await g(scope, recv, capture)
        except ConnectionAbortedError:
            sent.append({"type": "aborted"})

    started = time.monotonic()
    asyncio.run(main())
    return sent, time.monotonic() - started


def test_disconnect_stops_reading_the_upstream_and_is_not_logged_as_forwarded():
    response = SlowResponse(20 * CHUNK, delay=0.05)
    g, log = gateway(RecordingUpstream(response), ON)
    sent, _ = drive(g, disconnect_after_body=1)
    assert sent[-1] == {"type": "aborted"}
    assert response.bytes_read <= 2 * CHUNK < 20 * CHUNK
    assert response.closed.is_set()
    assert (log[-1]["route"], log[-1]["decision"]) == ("lv-export", "client-disconnected")
    assert not any(x.get("more_body") is False for x in sent if x["type"] == "http.response.body")


def test_disconnect_during_a_blocked_upstream_read_is_noticed_promptly():
    response = SlowResponse(4 * CHUNK, delay=5.0)
    g, log = gateway(RecordingUpstream(response), ON)
    sent, elapsed = drive(g, disconnect_after_s=0.2)
    assert elapsed < 2.0 and sent[-1] == {"type": "aborted"}
    assert log[-1]["decision"] == "client-disconnected" and response.closed.is_set()


def test_a_stream_past_its_total_deadline_is_cut(monkeypatch):
    monkeypatch.setattr(app, "LONG_VIDEO_STREAM_DEADLINE_S", 0.3)
    response = SlowResponse(50 * CHUNK, delay=0.1)
    g, log = gateway(RecordingUpstream(response), ON)
    sent, elapsed = drive(g)
    assert elapsed < 2.0 and sent[-1] == {"type": "aborted"}
    assert log[-1]["decision"] == "stream-deadline" and response.bytes_read < 50 * CHUNK


def test_a_short_upstream_body_is_logged_as_a_length_mismatch():
    g, log = gateway(RecordingUpstream(video(b"x" * 10, **{"content-length": "20"})), ON)
    sent, _ = drive(g)
    assert sent[-1] == {"type": "aborted"} and log[-1]["decision"] == "length-mismatch"


def test_a_complete_download_is_still_forwarded_whole():
    response = SlowResponse(3 * CHUNK + 17)
    g, log = gateway(RecordingUpstream(response), ON)
    sent, _ = drive(g)
    body = b"".join(x.get("body", b"") for x in sent if x["type"] == "http.response.body")
    assert len(body) == 3 * CHUNK + 17 and sent[-1] == {"type": "http.response.body", "body": b"", "more_body": False}
    assert log[-1]["decision"] == "forwarded"


def test_one_clip_delivery_keeps_its_unwatched_stream(monkeypatch):
    def refuse(*_a, **_k):
        pytest.fail("one-clip used the watched long-video stream")
    monkeypatch.setattr(app.DurableOwnerGateway, "_forward_video_watched", refuse)
    g, log = gateway(RecordingUpstream(video(b"y" * 1000)), ON)
    sent, _ = drive(g, f"/projects/{PROJECT}/jobs/{JOB}/video")
    assert log[-1]["decision"] == "forwarded"
    assert g._video_stream_policy(type("R", (), {"name": "job-video"})()) is None
    assert g._video_stream_policy(app.EXPORT_ROUTE) == app.LONG_VIDEO_STREAM_DEADLINE_S
