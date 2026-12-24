"""The one fixed upstream: the 4.3 private API.

The host, port and scheme are constants. Redirects are never followed; any
3xx is treated as unexpected and held. Request headers are rebuilt from
scratch: only the caller's bearer token and a fixed Accept go upstream.
"""

import http.client
import socket
import ssl
import threading
from contextvars import ContextVar
import time

# Only the durable R184 handler sets this per-request context. Never forward arbitrary headers.
R184_TRACE = ContextVar("r184_gateway_trace", default=None)

from . import pins


class UpstreamUnavailable(Exception):
    """Could not get a response: HTTP 503 (held)."""


class UpstreamUnexpected(Exception):
    """A response arrived but is not one this gateway accepts: HTTP 502 (held)."""


_SINGLE_HEADERS = frozenset({"content-type", "content-length", "location",
                             "content-disposition", "transfer-encoding", "content-encoding"})


class UpstreamResponse:
    """Minimal view of an upstream response with a bounded body reader."""

    def __init__(self, status, headers, reader, closer, aborter=None):
        self.status = status
        self.headers = headers      # dict of lowercase name -> value
        self._reader = reader
        self._closer = closer
        self._aborter = aborter

    def abort(self):
        """Release 5.2.2 (ChatGPT ed2dfea M8): shut the socket down at once. Never
        blocks, so the event loop calls it directly instead of queueing it behind
        a read in the thread pool. close() still follows."""
        if self._aborter is not None:
            self._aborter()

    def read(self, size):
        try:
            return self._reader(size)
        except (OSError, http.client.HTTPException) as exc:
            trace = R184_TRACE.get()
            if trace is not None:
                trace["category"] = "body_timeout" if isinstance(exc, TimeoutError) else "body_failure"
            raise

    def close(self):
        self._closer()


def build_request_headers(bearer, accept):
    trace = R184_TRACE.get()
    return {
        **({"X-Video-Trace-Id": trace["request"]} if trace is not None else {}),
        "Host": pins.UPSTREAM_HOST,
        "Authorization": "Bearer " + bearer,
        "Accept": accept,
        "User-Agent": "vr43-owner-gateway",
        "Connection": "close",
    }


class _MeasuredHTTPSConnection(http.client.HTTPSConnection):
    """Measure the original connect call (DNS + TCP + TLS); no extra connection."""
    def connect(self):
        trace = R184_TRACE.get()
        if trace is None:
            return super().connect()
        start = time.monotonic()
        try:
            return super().connect()
        finally:
            trace["connection_ms"] = int((time.monotonic()-start)*1000)


class FixedUpstream:
    """Opens one HTTPS connection per request to the pinned API host."""

    def __init__(self, connection_factory=None):
        self._factory = connection_factory or self._default_connection

    @staticmethod
    def _default_connection():
        context = ssl.create_default_context()
        return _MeasuredHTTPSConnection(pins.UPSTREAM_HOST, pins.UPSTREAM_PORT,
                                           timeout=pins.UPSTREAM_TIMEOUT_SECONDS, context=context)

    def get(self, path_and_query, bearer, accept):
        return self.open_abortable(path_and_query, bearer, accept, None)

    def open_abortable(self, path_and_query, bearer, accept, handle):
        """get(), with an OpenHandle the event loop can abort while this thread is
        sending the request or waiting for the answer (ChatGPT ed2dfea M8). An
        abort during connect or the TLS handshake takes effect at the next check."""
        if not path_and_query.startswith("/projects/"):
            raise UpstreamUnavailable("refusing non-project path")
        conn = self._factory()
        if handle is not None:
            handle.attach(conn)
        trace = R184_TRACE.get()
        started = time.monotonic()
        try:
            conn.request("GET", path_and_query, headers=build_request_headers(bearer, accept))
            if trace is not None:
                trace["request_write_ms"] = int((time.monotonic()-started)*1000)
            if handle is not None:
                handle.check()
            # With "Connection: close" getresponse() detaches the socket from the
            # connection, so conn.close() alone would not unblock a stalled body
            # read. Keep the socket to shut it down on close (Release 5.2.2
            # pre-review of cd46453, Low 1).
            sock = getattr(conn, "sock", None)
            headers_started = time.monotonic()
            response = conn.getresponse()
            if trace is not None:
                trace.update(upstream_status=response.status, response_header_ms=int((time.monotonic()-headers_started)*1000))
        except UpstreamUnavailable:
            conn.close()
            raise
        except (OSError, http.client.HTTPException) as exc:
            if trace is not None:
                trace["category"] = "timeout" if isinstance(exc, TimeoutError) else "transport_failure"
            conn.close()
            raise UpstreamUnavailable("upstream unavailable") from exc

        def shutdown():
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        def close():
            shutdown()
            try:
                closer = getattr(response, "close", None)
                if closer is not None:
                    closer()
            finally:
                conn.close()

        headers = {}
        for name, value in response.getheaders():
            key = name.lower()
            if key in headers and key in _SINGLE_HEADERS:
                close()
                raise UpstreamUnexpected("repeated response header")
            headers[key] = value
        if handle is not None:
            try:
                handle.check()
            except UpstreamUnavailable:
                close()
                raise
        return UpstreamResponse(response.status, headers, response.read, close, shutdown)


class OpenHandle:
    """Lets the event loop abort an upstream open running in a worker thread.

    abort() never blocks: it marks the handle and shuts down the connection's
    socket if one exists, which makes a blocked send or receive (sending the
    request, waiting for the answer) fail at once. It cannot interrupt the TCP
    connect (no socket yet) or the TLS handshake (the socket is being wrapped):
    those stay bounded by pins.UPSTREAM_TIMEOUT_SECONDS. The gateway does not
    wait for them; it has already answered the client, and the worker thread
    sees the mark at its next check (after the request, after the answer) and
    closes everything (pre-review of 90773c4, L-d).
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._aborted = False
        self._conn = None

    def attach(self, conn):
        with self._lock:
            if self._aborted:
                conn.close()
                raise UpstreamUnavailable("aborted")
            self._conn = conn

    def check(self):
        with self._lock:
            if self._aborted:
                raise UpstreamUnavailable("aborted")

    def abort(self):
        with self._lock:
            self._aborted = True
            conn = self._conn
        sock = getattr(conn, "sock", None) if conn is not None else None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
