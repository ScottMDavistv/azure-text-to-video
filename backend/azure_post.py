"""One request to an Azure service: one try, a fixed longest time, no redirect, no proxy. Nothing is logged.

Release 5.5: taken unchanged out of finishing_services.py, because the API's content check needs it too."""
import http.client
import socket
import ssl
import time
from urllib.parse import urlsplit

SCOPE = "https://cognitiveservices.azure.com/.default"
CALL_SECONDS = 60                                             # the longest one call may take, answer included


class _Bound:
    """A socket whose every step has only the time that is left. Nothing runs beside it, so when the call returns or
    raises, its connection is closed and nothing of it goes on."""
    until = None

    def _left(self):
        if self.until is not None:
            left = self.until - time.monotonic()
            if left <= 0:
                raise TimeoutError
            self.settimeout(left)

    def recv_into(self, *a, **k):
        self._left()
        return super().recv_into(*a, **k)

    def send(self, *a, **k):
        self._left()
        return super().send(*a, **k)

    def sendall(self, *a, **k):
        self._left()
        return super().sendall(*a, **k)


class _Tls(_Bound, ssl.SSLSocket):
    pass


class _Plain(_Bound, socket.socket):
    """Only for a synthetic service on this computer."""


def _tls():
    import certifi
    context = ssl.create_default_context(cafile=certifi.where())
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.sslsocket_class = _Tls
    return context


def post_once(url, *, headers, body, limit, seconds=CALL_SECONDS, before=lambda: None):
    """(status, at most ``limit`` bytes), or an error after ``seconds`` in all, however slowly an answer arrives. No
    redirect, no proxy, no retry. ``body`` None reads. ``before``: raises to give up, asked when the connection is ready and
    nothing but the request itself is left to send."""
    until, at = time.monotonic() + seconds, urlsplit(url)
    secure = at.scheme == "https"
    if not secure and at.hostname != "127.0.0.1":
        raise ValueError("https only")
    sock = socket.create_connection((at.hostname, at.port or 443), timeout=min(10, seconds))
    try:
        if secure:
            sock.settimeout(max(0.001, until - time.monotonic()))
            sock = _tls().wrap_socket(sock, server_hostname=at.hostname)
        else:
            sock = _Plain(fileno=sock.detach())
        sock.until = until
        conn = (http.client.HTTPSConnection if secure else http.client.HTTPConnection)(at.hostname, at.port)
        conn.sock = sock
        before()
        conn.request("GET" if body is None else "POST", at.path + ("?" + at.query if at.query else ""), body=body, headers=headers)
        with conn.getresponse() as r:
            data = b""
            while len(data) <= limit and (part := r.read(min(64 * 1024, limit + 1 - len(data)))):
                data += part
            return r.status, data
    finally:
        sock.close()
