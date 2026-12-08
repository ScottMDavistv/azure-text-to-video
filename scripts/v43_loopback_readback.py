"""Read-only local restore probes. Never accepts remote origins or credentials.

Call only after the operator has established the local process identity and
closed configuration. Results augment process and drain evidence, not replace
it. No mutation endpoint is called, even for a negative test.
"""

from datetime import timezone
from http.client import HTTPConnection, HTTPException

from v43_restore_gate import (
    RestoreHeld, _LOCAL_LEGACY_REFUSAL, _LOCAL_PROJECT_REFUSAL, _object, _time,
)

# These are deliberately not real project/job IDs. For the legacy path, an
# invalid UUID also makes the route harmless if authentication is misconfigured.
_PROJECT = "/projects/00000000-0000-0000-0000-000000000001/jobs/00000000-0000-0000-0000-000000000002"
_LEGACY = "/jobs/v43-offline-readback-not-a-uuid"
_LIMIT = 4096


def _get(port, path, *, host):
    conn = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request("GET", path, headers={"Host": host, "Accept": "application/json",
                                            "Accept-Encoding": "identity", "Connection": "close"})
        res = conn.getresponse()
        if res.getheader("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise RestoreHeld("local probe did not return JSON")
        raw = res.read(_LIMIT + 1)
        if len(raw) > _LIMIT:
            raise RestoreHeld("local probe response exceeded limit")
        return res.status, _object(raw)
    except (OSError, HTTPException) as exc:
        raise RestoreHeld("local probe failed") from exc
    finally:
        conn.close()


def collect_closed_loopback(*, switched_at_utc, utc_now, get=_get):
    """Collect only the three fixed GETs; report success after all converge."""
    switched = _time(switched_at_utc)
    started = utc_now()
    if started.utcoffset() != timezone.utc.utcoffset(started) or started <= switched:
        raise RestoreHeld("local read-back did not start after the switch")
    health, h = get(8000, "/health", host="127.0.0.1:8000")
    if health != 200 or h != {"status": "healthy", "service": "textvideo-api"}:
        raise RestoreHeld("local 4.1 API health did not verify")
    project, p = get(5173, _PROJECT, host="localhost:5173")
    if project != 503 or p != {"detail": _LOCAL_PROJECT_REFUSAL}:
        raise RestoreHeld("Studio proxy did not show the closed project route")
    legacy, l = get(8000, _LEGACY, host="127.0.0.1:8000")
    if legacy != 503 or l != {"detail": _LOCAL_LEGACY_REFUSAL}:
        raise RestoreHeld("local legacy routes are not demonstrably closed")
    observed = utc_now()
    if observed.utcoffset() != timezone.utc.utcoffset(observed) or not started <= observed:
        raise RestoreHeld("local read-back clock drifted")
    return {"observedAtUtc": observed.isoformat().replace("+00:00", "Z"), "healthStatus": health,
            "projectReadStatus": project, "projectReadDetail": p["detail"],
            "legacyReadStatus": legacy, "legacyReadDetail": l["detail"]}
