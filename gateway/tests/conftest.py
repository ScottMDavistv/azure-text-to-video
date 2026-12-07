"""Offline harness: every test runs with outbound networking disabled.

Any attempt to resolve a name or open a socket to a non-loopback address is
recorded and fails the test. Real Azure, Entra, registry and Fal endpoints are
therefore unreachable by construction, not just unused.
"""

import socket
import ssl
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ATTEMPTS = []


class NetworkBlocked(AssertionError):
    pass


def _blocked(kind):
    def refuse(*args, **kwargs):
        ATTEMPTS.append((kind, repr(args)[:200]))
        raise NetworkBlocked(f"network call attempted in offline test: {kind}")
    return refuse


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    ATTEMPTS.clear()
    monkeypatch.setattr(socket, "getaddrinfo", _blocked("getaddrinfo"))
    monkeypatch.setattr(socket, "gethostbyname", _blocked("gethostbyname"))
    monkeypatch.setattr(socket, "create_connection", _blocked("create_connection"))
    monkeypatch.setattr(socket.socket, "connect", _blocked("socket.connect"))
    monkeypatch.setattr(socket.socket, "connect_ex", _blocked("socket.connect_ex"))
    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", _blocked("ssl.wrap_socket"))
    yield ATTEMPTS
    assert ATTEMPTS == [], f"network attempted: {ATTEMPTS}"
