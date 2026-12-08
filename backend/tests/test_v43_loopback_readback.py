from datetime import datetime, timezone
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from v43_loopback_readback import collect_closed_loopback, _get
from v43_restore_gate import RestoreHeld

NOW = datetime(2026, 12, 6, 15, 0, 30, tzinfo=timezone.utc)
SWITCH = "2026-12-06T15:00:00Z"
RESPONSES = [
    (200, {"status": "healthy", "service": "textvideo-api"}),
    (503, {"detail": "Authenticated video jobs are disabled"}),
    (503, {"detail": "Job API authentication is not configured"}),
]


def test_capture_uses_legacy_probe_direct_and_studio_route_through_proxy():
    calls = []

    def get(port, path, *, host):
        calls.append((port, path, host))
        return RESPONSES[len(calls) - 1]

    result = collect_closed_loopback(switched_at_utc=SWITCH, utc_now=lambda: NOW, get=get)
    assert [c[0] for c in calls] == [8000, 5173, 8000]
    assert calls[1][1].startswith("/projects/")
    assert calls[1][2] == "localhost:5173"
    assert result["legacyReadStatus"] == result["projectReadStatus"] == 503


@pytest.mark.parametrize("index,response", [
    (0, (200, {"status": "healthy", "service": "other"})),
    (1, (503, {"detail": "Project storage unavailable"})),
    (1, (401, {"detail": "Bearer token required"})),
    (2, (422, {"detail": "Validation error"})),
    (2, (307, {"detail": "Job API authentication is not configured"})),
])
def test_capture_holds_on_wrong_route_or_merely_unsuccessful_response(index, response):
    values = RESPONSES.copy()
    values[index] = response
    pending = iter(values)
    with pytest.raises(RestoreHeld):
        collect_closed_loopback(switched_at_utc=SWITCH, utc_now=lambda: NOW,
                                get=lambda *a, **k: next(pending))


def test_capture_rejects_switch_at_or_after_probe_before_any_get():
    with pytest.raises(RestoreHeld):
        collect_closed_loopback(switched_at_utc="2026-12-06T15:00:30Z", utc_now=lambda: NOW,
                                get=lambda *a, **k: pytest.fail("read before switch"))


def test_http_adapter_only_gets_literal_loopback_and_never_follows_redirect(monkeypatch):
    import v43_loopback_readback as mod
    from unittest.mock import MagicMock

    ctor = MagicMock()
    monkeypatch.setattr(mod, "HTTPConnection", ctor)
    conn = ctor.return_value
    res = conn.getresponse.return_value
    res.status = 307
    res.getheader.return_value = "application/json"
    res.read.return_value = b'{"detail":"redirect"}'
    assert _get(8000, "/health", host="127.0.0.1:8000")[0] == 307
    ctor.assert_called_once_with("127.0.0.1", 8000, timeout=3)
    assert conn.request.call_args.args == ("GET", "/health")
    assert "Authorization" not in conn.request.call_args.kwargs["headers"]
    conn.close.assert_called_once()
