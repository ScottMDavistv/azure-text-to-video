"""Direct, bounded HTTPS transport for the isolated v4.3 evidence source."""
from __future__ import annotations

from datetime import datetime, timezone
import http.client
import re
import socket
import ssl

from v43_private_collect import Connection, _route
from v43_private_wire import WireReply
from v43_restore_gate import RestoreHeld


def direct_https(stop_at, *, allow_hosts):
    """Return a single-request transport. No proxies, retries or auto-redirects.

    Host allowlist comes from a separately reviewed and hashed source envelope.
    The hosting runner also needs a hard execution deadline: getaddrinfo and
    some OS-level I/O may outlast a socket timeout. Never dispatch after cutoff.
    """
    hosts = frozenset(allow_hosts)
    if not hosts or any(type(h) is not str or not re.fullmatch(r"[a-z0-9]+[a-z0-9.-]+", h) for h in hosts):
        raise RestoreHeld("invalid runner hostname allowlist")
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2

    def remaining():
        wait = (stop_at - datetime.now(timezone.utc)).total_seconds()
        if wait <= 0:
            raise RestoreHeld("approved network deadline reached")
        return min(wait, 8.0)

    def request(host, method, path, headers, body, private_ip, deadline):
        if (deadline != stop_at or host not in hosts or method not in ("GET", "POST", "PUT") or
                not isinstance(path, str) or not 1 <= len(path) <= 8192 or not path.startswith("/") or
                path.startswith("//") or "#" in path or "\\" in path or
                any(not " " < c < "\x7f" for c in path) or
                (body is not None and (type(body) is not bytes or len(body) > 65_536)) or
                any(key.lower() in ("host", "connection", "transfer-encoding", "content-length",
                                    "proxy-authorization") for key in headers)):
            raise RestoreHeld("HTTP request outside the approved runner bounds")
        remaining()
        resolved = sorted({item[4][0] for item in socket.getaddrinfo(
            host, 443, socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP
        )})
        # Ambiguous DNS is a hold. Do not silently select an alternate route.
        if len(resolved) != 1:
            raise RestoreHeld("named A record missing or ambiguous")
        addr = resolved[0]
        _route(Connection(addr, addr), private_ip)
        connection = http.client.HTTPConnection(host, port=443, timeout=remaining())
        raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        try:
            raw.settimeout(remaining())
            raw.connect((addr, 443))
            raw.settimeout(remaining())
            with context.wrap_socket(raw, server_hostname=host) as tls:
                route = Connection(addr, tls.getpeername()[0])
                _route(route, private_ip)
                connection.sock = tls
                tls.settimeout(remaining())
                connection.request(method, path, body=body, headers={**headers, "Connection": "close"})
                tls.settimeout(remaining())
                with connection.getresponse() as reply:
                    status = reply.status
                    reply_headers = tuple(reply.getheaders())
                    cap = 16_777_216
                    contents = bytearray()
                    if reply.length is not None and reply.length > cap:
                        raise RestoreHeld("response exceeded the evidence limit")
                    while not reply.isclosed():
                        tls.settimeout(remaining())
                        chunk = reply.read1(min(65_536, cap + 1 - len(contents)))
                        if not chunk:
                            break
                        contents.extend(chunk)
                        if len(contents) > cap:
                            raise RestoreHeld("response exceeded the evidence limit")
                    remaining()
                    if reply.length not in (None, 0):
                        raise RestoreHeld("truncated service response")
                    return WireReply(route, status, reply_headers, bytes(contents))
        finally:
            connection.close()
            raw.close()

    return request
