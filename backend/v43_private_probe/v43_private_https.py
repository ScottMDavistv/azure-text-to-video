"""Direct, bounded HTTPS transport for the isolated v4.3 evidence source."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import http.client
from ipaddress import IPv4Address, IPv4Network
import re
import socket
import ssl

from v43_private_collect import Connection, _route
from v43_private_wire import WireReply
from v43_restore_gate import RestoreHeld


_RFC1918 = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def _resolve_ipv4(host):
    return sorted({item[4][0] for item in socket.getaddrinfo(
        host, 443, socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP
    )})


def dns_evidence(answers):
    """Only answer count and address class leave a focused lookup."""
    kinds = set()
    for answer in answers:
        addr = IPv4Address(answer)
        kinds.add("public" if addr.is_global and not addr.is_multicast
                  and not addr.is_reserved else
                  "private" if any(addr in network for network in _RFC1918) else "other")
    return {
        "answerCount": len(answers),
        "addressClass": "none" if not kinds else next(iter(kinds)) if len(kinds) == 1 else "mixed",
    }


class DnsResolutionHeld(RestoreHeld):
    def __init__(self, reason, answers):
        super().__init__(reason)
        self.dns_evidence = dns_evidence(answers)


def _all_public_vault(host, initial, resolve, send_one, verify):
    """Diagnostic-only: prove each member of a stable bounded public answer set."""
    if not 1 <= len(initial) <= 8 or dns_evidence(initial)["addressClass"] != "public":
        raise DnsResolutionHeld("Vault outside DNS set is not bounded and all-public", initial)
    for address in initial:
        if resolve(host) != initial:
            raise RestoreHeld("Vault outside DNS set changed")
        verify(send_one(address))
    if resolve(host) != initial:
        raise RestoreHeld("Vault outside DNS set changed")
    return len(initial)


def direct_https(stop_at, *, allow_hosts, dns_observer=None, vault_all_public=None):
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

    def remaining(limit=None):
        stop = min(limit, stop_at) if limit is not None else stop_at
        wait = (stop - datetime.now(timezone.utc)).total_seconds()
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
        resolved = _resolve_ipv4(host)
        if dns_observer is not None:
            dns_observer(dns_evidence(resolved))
        if vault_all_public is not None:
            pinned_host, pinned_path, verify = vault_all_public
            if host != pinned_host or path != pinned_path or method != "GET" or body is not None or private_ip is not None:
                raise RestoreHeld("request is not the approved outside Vault canary")
            limit = min(stop_at, datetime.now(timezone.utc) + timedelta(seconds=30))
            def resolve(name):
                remaining(limit)
                result = _resolve_ipv4(name)
                remaining(limit)
                return result
            last_reply = []
            def attempt(addr):
                out = send_one(addr, host, method, path, headers, body, private_ip, limit)
                last_reply[:] = [out]
                return out
            visited = _all_public_vault(host, resolved, resolve, attempt, verify)
            remaining(limit)
            return last_reply[0], visited
        # Ambiguous DNS is a hold. Do not silently select an alternate route.
        if len(resolved) != 1:
            raise DnsResolutionHeld("named A record missing or ambiguous", resolved)
        addr = resolved[0]
        try:
            _route(Connection(addr, addr), private_ip)
        except RestoreHeld as exc:
            raise DnsResolutionHeld(exc.args[0], resolved) from None
        return send_one(addr, host, method, path, headers, body, private_ip)

    def send_one(addr, host, method, path, headers, body, private_ip, limit=None):
        connection = http.client.HTTPConnection(host, port=443, timeout=remaining(limit))
        raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        try:
            raw.settimeout(remaining(limit))
            raw.connect((addr, 443))
            raw.settimeout(remaining(limit))
            with context.wrap_socket(raw, server_hostname=host) as tls:
                route = Connection(addr, tls.getpeername()[0])
                _route(route, private_ip)
                connection.sock = tls
                tls.settimeout(remaining(limit))
                connection.request(method, path, body=body, headers={**headers, "Connection": "close"})
                tls.settimeout(remaining(limit))
                with connection.getresponse() as reply:
                    status = reply.status
                    reply_headers = tuple(reply.getheaders())
                    cap = 16_777_216
                    contents = bytearray()
                    if reply.length is not None and reply.length > cap:
                        raise RestoreHeld("response exceeded the evidence limit")
                    while not reply.isclosed():
                        tls.settimeout(remaining(limit))
                        chunk = reply.read1(min(65_536, cap + 1 - len(contents)))
                        if not chunk:
                            break
                        contents.extend(chunk)
                        if len(contents) > cap:
                            raise RestoreHeld("response exceeded the evidence limit")
                    remaining(limit)
                    if reply.length not in (None, 0):
                        raise RestoreHeld("truncated service response")
                    return WireReply(route, status, reply_headers, bytes(contents))
        finally:
            connection.close()
            raw.close()

    return request
