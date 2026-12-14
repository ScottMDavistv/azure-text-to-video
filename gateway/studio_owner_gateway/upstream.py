"""The one fixed upstream: the 4.3 private API.

The host, port and scheme are constants. Redirects are never followed; any
3xx is treated as unexpected and held. Request headers are rebuilt from
scratch: only the caller's bearer token and a fixed Accept go upstream.
"""

import http.client
import socket
import ssl

from . import pins


class UpstreamUnavailable(Exception):
    """Could not get a response: HTTP 503 (held)."""


class UpstreamUnexpected(Exception):
    """A response arrived but is not one this gateway accepts: HTTP 502 (held)."""


_SINGLE_HEADERS = frozenset({"content-type", "content-length", "location",
                             "content-disposition", "transfer-encoding", "content-encoding"})


class UpstreamResponse:
    """Minimal view of an upstream response with a bounded body reader."""

    def __init__(self, status, headers, reader, closer):
        self.status = status
        self.headers = headers      # dict of lowercase name -> value
        self._reader = reader
        self._closer = closer

    def read(self, size):
        return self._reader(size)

    def close(self):
        self._closer()


def build_request_headers(bearer, accept):
    return {
        "Host": pins.UPSTREAM_HOST,
        "Authorization": "Bearer " + bearer,
        "Accept": accept,
        "User-Agent": "vr43-owner-gateway",
        "Connection": "close",
    }


class FixedUpstream:
    """Opens one HTTPS connection per request to the pinned API host."""

    def __init__(self, connection_factory=None):
        self._factory = connection_factory or self._default_connection

    @staticmethod
    def _default_connection():
        context = ssl.create_default_context()
        return http.client.HTTPSConnection(pins.UPSTREAM_HOST, pins.UPSTREAM_PORT,
                                           timeout=pins.UPSTREAM_TIMEOUT_SECONDS, context=context)

    def get(self, path_and_query, bearer, accept):
        if not path_and_query.startswith("/projects/"):
            raise UpstreamUnavailable("refusing non-project path")
        conn = self._factory()
        try:
            conn.request("GET", path_and_query, headers=build_request_headers(bearer, accept))
            # With "Connection: close" getresponse() detaches the socket from the
            # connection, so conn.close() alone would not unblock a stalled body
            # read. Keep the socket to shut it down on close (Release 5.2.2
            # pre-review of cd46453, Low 1).
            sock = getattr(conn, "sock", None)
            response = conn.getresponse()
        except (OSError, http.client.HTTPException) as exc:
            conn.close()
            raise UpstreamUnavailable("upstream unavailable") from exc

        def close():
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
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
        return UpstreamResponse(response.status, headers, response.read, close)
