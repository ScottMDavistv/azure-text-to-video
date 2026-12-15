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
    monkeypatch.setattr(app.DurableOwnerGateway, "_forward_watched", refuse)
    g, log = gateway(RecordingUpstream(video(b"y" * 1000)), ON)
    sent, _ = drive(g, f"/projects/{PROJECT}/jobs/{JOB}/video")
    assert log[-1]["decision"] == "forwarded"
    assert g._video_stream_policy(type("R", (), {"name": "job-video"})()) is None
    assert g._video_stream_policy(app.EXPORT_ROUTE) == app.LONG_VIDEO_STREAM_DEADLINE_S


# ---- Pre-review of cd46453: Lows 1-3 ----------------------------------------

def _run_with(g, recv, capture):
    scope = {"type": "http", "method": "GET", "path": EXPORT, "raw_path": EXPORT.encode(), "query_string": b"",
             "headers": [(b"authorization", ("Bearer " + make_token()).encode()), (b"content-length", b"0")]}
    problems = []

    async def main():
        asyncio.get_running_loop().set_exception_handler(lambda _loop, context: problems.append(context))
        try:
            await g(scope, recv, capture)
        except ConnectionAbortedError:
            pass
        await asyncio.sleep(0.3)
        mine = asyncio.current_task()
        return [t for t in asyncio.all_tasks() if t is not mine and not t.done()]

    started = time.monotonic()
    leftovers = asyncio.run(main())
    import gc
    gc.collect()
    return leftovers, problems, time.monotonic() - started


async def _request_then_wait_forever():
    yield {"type": "http.request", "body": b"", "more_body": False}
    await asyncio.Event().wait()


def _receiver(gen):
    async def recv():
        return await gen.__anext__()
    return recv


def test_a_client_that_stops_reading_is_cut_at_the_deadline(monkeypatch):
    monkeypatch.setattr(app, "LONG_VIDEO_STREAM_DEADLINE_S", 0.3)
    response = SlowResponse(10 * CHUNK)
    g, log = gateway(RecordingUpstream(response), ON)
    sent = []

    async def stalled_send(event):
        sent.append(event)
        if event["type"] == "http.response.body":
            await asyncio.Event().wait()        # zero receive window: never drains

    leftovers, problems, elapsed = _run_with(g, _receiver(_request_then_wait_forever()), stalled_send)
    assert elapsed < 2.0 and log[-1]["decision"] == "stream-deadline" and response.closed.is_set()
    assert leftovers == [] and problems == []


def test_a_disconnect_during_a_stalled_send_is_noticed():
    response = SlowResponse(10 * CHUNK)
    g, log = gateway(RecordingUpstream(response), ON)

    async def recv_then_disconnect():
        yield {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.sleep(0.2)
        yield {"type": "http.disconnect"}

    async def stalled_send(event):
        if event["type"] == "http.response.body":
            await asyncio.Event().wait()

    leftovers, problems, elapsed = _run_with(g, _receiver(recv_then_disconnect()), stalled_send)
    assert elapsed < 2.0 and log[-1]["decision"] == "client-disconnected" and response.closed.is_set()
    assert leftovers == [] and problems == []


def test_a_failing_receive_channel_stops_the_stream_without_stray_errors():
    response = SlowResponse(20 * CHUNK, delay=0.05)
    g, log = gateway(RecordingUpstream(response), ON)
    calls = {"n": 0}

    async def recv():
        calls["n"] += 1
        if calls["n"] == 1:
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.sleep(0.1)
        raise RuntimeError("fixture receive channel broke")

    async def capture(_event):
        pass

    leftovers, problems, _ = _run_with(g, recv, capture)
    assert log[-1]["decision"] == "client-disconnected" and response.bytes_read < 20 * CHUNK
    assert leftovers == [] and problems == []


def test_a_finished_stream_leaves_no_running_tasks():
    g, log = gateway(RecordingUpstream(SlowResponse(2 * CHUNK)), ON)

    async def capture(_event):
        pass

    leftovers, problems, _ = _run_with(g, _receiver(_request_then_wait_forever()), capture)
    assert log[-1]["decision"] == "forwarded" and leftovers == [] and problems == []


def test_closing_a_real_upstream_unblocks_a_stalled_body_read():
    """Against a real socket: close() must end a read blocked on a stalled body."""
    import http.client
    import socket
    from studio_owner_gateway.upstream import FixedUpstream

    # A connected pair needs no connect() (the offline harness refuses every one).
    client_side, server_side = socket.socketpair()

    def serve():
        server_side.recv(65536)
        server_side.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp4\r\nContent-Length: 1000000\r\n"
                            b"Connection: close\r\n\r\n" + b"v" * 10)   # then stall

    threading.Thread(target=serve, daemon=True).start()

    def connection():
        conn = http.client.HTTPConnection("upstream.invalid", timeout=20)
        conn.sock = client_side
        return conn

    upstream = FixedUpstream(connection)
    response = upstream.get(f"/projects/{PROJECT}/long-video/quotes/{JOB}/export", "fixture", "video/mp4")
    assert response.read(10) == b"v" * 10
    finished = threading.Event()

    def blocked_read():
        try:
            response.read(1000)
        except Exception:
            pass
        finished.set()

    threading.Thread(target=blocked_read, daemon=True).start()
    time.sleep(0.2)
    assert not finished.is_set()
    response.close()
    assert finished.wait(2.0), "close() did not unblock the stalled upstream read"
    server_side.close()


# ---- ChatGPT re-review of ed2dfea, M8: the open is watched; cleanup never queues --

def _socket_upstream(answer=None):
    """A real FixedUpstream over a socket pair (no connect). The fake API reads the
    request, then sends `answer` (bytes) or nothing, and records when it sees EOF."""
    import http.client
    import socket
    from studio_owner_gateway.upstream import FixedUpstream

    client_side, server_side = socket.socketpair()
    seen_eof = threading.Event()

    def serve():
        server_side.recv(65536)
        if answer:
            server_side.sendall(answer)
        server_side.settimeout(10)
        try:
            while server_side.recv(65536):
                pass
        except OSError:
            pass
        seen_eof.set()

    threading.Thread(target=serve, daemon=True).start()

    def connection():
        conn = http.client.HTTPConnection("upstream.invalid", timeout=20)
        conn.sock = client_side
        return conn

    return FixedUpstream(connection), seen_eof, server_side


def drive_with_pool(g, *, workers=None, disconnect_after_s=None):
    """drive(), optionally with a tiny default thread pool for the event loop."""
    from concurrent.futures import ThreadPoolExecutor
    scope = {"type": "http", "method": "GET", "path": EXPORT, "raw_path": EXPORT.encode(), "query_string": b"",
             "headers": [(b"authorization", ("Bearer " + make_token()).encode()), (b"content-length", b"0")]}
    sent = []

    async def main():
        if workers:
            asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=workers))
        first = True

        async def recv():
            nonlocal first
            if first:
                first = False
                return {"type": "http.request", "body": b"", "more_body": False}
            if disconnect_after_s is None:
                await asyncio.Event().wait()
            await asyncio.sleep(disconnect_after_s)
            return {"type": "http.disconnect"}

        async def capture(event):
            sent.append(event)

        began = time.monotonic()
        try:
            await g(scope, recv, capture)
        except ConnectionAbortedError:
            sent.append({"type": "aborted"})
        handler_s.append(time.monotonic() - began)

    handler_s = []
    started = time.monotonic()
    asyncio.run(main())   # also waits for the pool's threads, so this bounds them too
    drive_with_pool.handler_s = handler_s[0]
    return sent, time.monotonic() - started


def test_a_disconnect_while_the_export_is_still_opening_aborts_the_open():
    upstream, seen_eof, server = _socket_upstream(answer=None)    # the API never answers
    g, log = gateway(upstream, ON)
    sent, elapsed = drive_with_pool(g, disconnect_after_s=0.2)
    assert elapsed < 2.0 and sent == []
    assert (log[-1]["decision"], log[-1]["status"]) == ("client-disconnected", 499)
    assert seen_eof.wait(2.0), "the abandoned open kept its upstream connection"
    server.close()


def test_the_deadline_covers_the_open(monkeypatch):
    monkeypatch.setattr(app, "LONG_VIDEO_STREAM_DEADLINE_S", 0.3)
    upstream, seen_eof, server = _socket_upstream(answer=None)
    g, log = gateway(upstream, ON)
    sent, elapsed = drive_with_pool(g)
    assert elapsed < 2.5
    assert (log[-1]["decision"], log[-1]["status"]) == ("stream-deadline", 503)
    assert sent[0]["type"] == "http.response.start" and sent[0]["status"] == 503
    assert seen_eof.wait(2.0)
    server.close()


class LateUpstream:
    """An open that ignores aborts and answers late; the answer must still be closed."""

    def __init__(self, response, delay):
        self.response, self.delay = response, delay

    def open_abortable(self, path, bearer, accept, handle):
        time.sleep(self.delay)
        return self.response


def test_a_late_answer_to_an_abandoned_open_is_closed():
    response = SlowResponse(4 * CHUNK)
    g, log = gateway(LateUpstream(response, 0.6), ON)
    sent, _ = drive_with_pool(g, disconnect_after_s=0.1)
    assert drive_with_pool.handler_s < 0.5 and sent == [] and log[-1]["decision"] == "client-disconnected"
    assert response.closed.wait(2.0) and response.bytes_read == 0


def test_cleanup_does_not_queue_behind_a_blocked_read_in_a_full_pool():
    """ChatGPT's fixture: the only pool thread is blocked reading a stalled body.
    The shutdown runs on the event loop, so the read ends and the request closes."""
    head = (b"HTTP/1.1 200 OK\r\nContent-Type: video/mp4\r\nContent-Length: 1000000\r\n"
            b"Connection: close\r\n\r\n" + b"v" * 10)
    upstream, seen_eof, server = _socket_upstream(answer=head)
    g, log = gateway(upstream, ON)
    sent, elapsed = drive_with_pool(g, workers=1, disconnect_after_s=0.4)
    assert elapsed < 3.0 and sent[-1] == {"type": "aborted"}
    assert log[-1]["decision"] == "client-disconnected"
    assert seen_eof.wait(2.0)
    server.close()


def test_a_client_stalled_before_the_headers_is_cut_at_the_deadline(monkeypatch):
    monkeypatch.setattr(app, "LONG_VIDEO_STREAM_DEADLINE_S", 0.3)
    response = SlowResponse(2 * CHUNK)
    g, log = gateway(RecordingUpstream(response), ON)

    async def stalled_start(event):
        if event["type"] == "http.response.start":
            await asyncio.Event().wait()

    leftovers, problems, elapsed = _run_with(g, _receiver(_request_then_wait_forever()), stalled_start)
    assert elapsed < 2.0 and log[-1]["decision"] == "stream-deadline" and response.closed.is_set()
    assert response.bytes_read == 0 and leftovers == [] and problems == []


# ---- Pre-review of 90773c4: L-c (cancel while opening) and L-e (one start only) --

def test_cancelling_the_request_while_the_export_opens_still_closes_the_late_answer():
    response = SlowResponse(4 * CHUNK)
    g, log = gateway(LateUpstream(response, 0.4), ON)
    scope = {"type": "http", "method": "GET", "path": EXPORT, "raw_path": EXPORT.encode(), "query_string": b"",
             "headers": [(b"authorization", ("Bearer " + make_token()).encode()), (b"content-length", b"0")]}

    async def main():
        async def recv():
            await asyncio.Event().wait()

        async def capture(_event):
            pass

        task = asyncio.ensure_future(g(scope, recv, capture))
        await asyncio.sleep(0.1)
        task.cancel()                                  # gateway shutting down mid-open
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert response.closed.wait(2.0) and response.bytes_read == 0


def test_a_deadline_during_an_error_answer_sends_no_second_start(monkeypatch):
    monkeypatch.setattr(app, "LONG_VIDEO_STREAM_DEADLINE_S", 0.3)
    denied = SlowResponse(10)
    denied.status = 404
    g, log = gateway(RecordingUpstream(denied), ON)
    starts = []

    async def stalled_body(event):
        if event["type"] == "http.response.start":
            starts.append(event["status"])
        else:
            await asyncio.Event().wait()                # the error body never drains

    leftovers, problems, elapsed = _run_with(g, _receiver(_request_then_wait_forever()), stalled_body)
    assert elapsed < 2.0 and starts == [404]
    assert (log[-1]["status"], log[-1]["decision"]) == (404, "stream-deadline")
    assert leftovers == [] and problems == []


# ---- ChatGPT 1bd1ff2, Low: cancellation leaves no stray task or exception -----

class FailingLateUpstream:
    """An open that fails after a delay, once its request has been abandoned."""

    def __init__(self, delay):
        self.delay = delay

    def open_abortable(self, path, bearer, accept, handle):
        time.sleep(self.delay)
        from studio_owner_gateway.upstream import UpstreamUnavailable
        raise UpstreamUnavailable("fixture: the API went away")


def _cancel_mid_request(g, after_s, send=None, settle_s=0.8):
    scope = {"type": "http", "method": "GET", "path": EXPORT, "raw_path": EXPORT.encode(), "query_string": b"",
             "headers": [(b"authorization", ("Bearer " + make_token()).encode()), (b"content-length", b"0")]}
    problems = []

    async def main():
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _loop, context: problems.append(context))

        async def recv():
            await asyncio.Event().wait()

        async def capture(_event):
            pass

        task = asyncio.ensure_future(g(scope, recv, send or capture))
        await asyncio.sleep(after_s)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(settle_s)                # let the abandoned work finish
        import gc
        gc.collect()
        await asyncio.sleep(0)
        mine = asyncio.current_task()
        return [t for t in asyncio.all_tasks() if t is not mine and not t.done()]

    leftovers = asyncio.run(main())
    import gc
    gc.collect()
    return leftovers, problems


def test_cancelling_while_opening_collects_the_open_s_later_failure():
    g, _log = gateway(FailingLateUpstream(0.3), ON)
    leftovers, problems = _cancel_mid_request(g, 0.1)
    assert leftovers == [] and problems == []


def test_cancelling_during_a_stalled_denial_send_leaves_no_send_running():
    denied = SlowResponse(10)
    denied.status = 404
    g, _log = gateway(RecordingUpstream(denied), ON)
    sends = []

    async def stalled(event):
        sends.append(event["type"])
        if event["type"] == "http.response.body":
            await asyncio.Event().wait()

    leftovers, problems = _cancel_mid_request(g, 0.2, send=stalled, settle_s=0.2)
    assert "http.response.start" in sends
    assert leftovers == [] and problems == []
