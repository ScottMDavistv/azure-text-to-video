"""Strict offline contract for a GET-only Azure delayed start acknowledgment."""
from dataclasses import dataclass
from datetime import timedelta
import re
from urllib.parse import urlsplit

from v43_restore_gate import RestoreHeld, _object

_HOST = "management.azure.com"
_VERSION = "api-version=2025-01-01"
_MAX_GETS = 6
_REGION = re.compile(r"[a-z][a-z0-9]{1,14}")


@dataclass(frozen=True, slots=True)
class DirectReply:
    status: int
    body: bytes
    headers: tuple[tuple[str, str], ...] = ()


def _headers(reply):
    if type(reply.headers) is not tuple or len(reply.headers) > 64:
        raise RestoreHeld("unexpected acknowledgment headers")
    result = {}
    for entry in reply.headers:
        if (type(entry) is not tuple or len(entry) != 2 or
            any(type(value) is not str for value in entry)):
            raise RestoreHeld("unexpected acknowledgment header")
        key, value = entry
        key = key.lower()
        if key not in ("location", "azure-asyncoperation", "retry-after"):
            continue
        if key in result or not 1 <= len(value) <= 4096 or not re.fullmatch(r"[!-~]+", value):
            raise RestoreHeld("ambiguous acknowledgment header")
        result[key] = value
    return result


def _operation(url, job_id, location):
    if not isinstance(url, str) or not 1 <= len(url) <= 4096 or not _REGION.fullmatch(location):
        raise RestoreHeld("missing exact Azure operation URL")
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.netloc != _HOST or parsed.query != _VERSION or
            parsed.fragment or any(c in url for c in ("\\", "%")) or
            not re.fullmatch(r"[!-~]+", url)):
        raise RestoreHeld("Azure operation URL outside trusted origin")
    sub=job_id.split("/")[2]
    scope=rf"/subscriptions/{re.escape(sub)}/providers/Microsoft\.App/locations/{re.escape(location)}"
    match = re.fullmatch(scope + r"/(containerappsjoboperationstatuses|containerappsjoboperationresults)/([A-Za-z0-9_:-]{1,128})",
                         parsed.path, re.IGNORECASE)
    if not match:
        raise RestoreHeld("Azure operation URL outside exact subscription or region")
    return match[1].lower(), match[2]


def resolve_delayed_start(reply, *, job_id, location, deadline, guard, parse_ack,
                          get_operation, wait, record_pending):
    """Follow only the first reply's job operation, using at most six read-only polls.

    get_operation is injected and must send one GET, no redirects or implicit
    retries. The selected shapes are tested fixtures, not observed live shapes.
    Unrecognized URLs, responses or headers hold, never start again.
    """
    if get_operation is None or wait is None:
        raise RestoreHeld("no approved read-only operation transport")
    first = _headers(reply)
    results_url = first.get("location")
    status_url = first.get("azure-asyncoperation")
    result_kind, result_id = _operation(results_url, job_id, location)
    if result_kind != "containerappsjoboperationresults":
        raise RestoreHeld("delayed start has no exact result endpoint")
    if status_url is not None:
        status_kind, status_id = _operation(status_url, job_id, location)
        if status_kind != "containerappsjoboperationstatuses" or status_id != result_id:
            raise RestoreHeld("status and result refer to different operations")
    record_pending(results_url, status_url)
    poll_url = status_url or results_url
    delay = first.get("retry-after", "1")

    for _ in range(_MAX_GETS):
        if not re.fullmatch(r"[0-9]{1,3}", delay):
            raise RestoreHeld("retry guidance is not a bounded delay")
        seconds = max(1, int(delay))
        if guard() + timedelta(seconds=seconds) >= deadline:
            raise RestoreHeld("delayed acknowledgment would exceed cutoff")
        wait(seconds)
        guard()
        current = get_operation(poll_url, deadline)
        guard()
        if (not isinstance(current, DirectReply) or type(current.body) is not bytes
                or len(current.body) > 4096 or current.status not in (200, 202)):
            raise RestoreHeld("operation did not return a bounded success response")
        headers = _headers(current)
        # Never accept a target change supplied by a later response.
        if ((headers.get("location", results_url) != results_url) or
                (headers.get("azure-asyncoperation", status_url) != status_url)):
            raise RestoreHeld("operation path changed after first acknowledgment")
        delay = headers.get("retry-after", "1")
        if current.status == 202 and not current.body:
            continue
        doc = _object(current.body)
        if current.status == 200 and set(doc) == {"name", "id"}:
            return parse_ack(doc)
        state = doc.get("status")
        if state in ("InProgress", "Running", "Accepted") and set(doc) == {"status"}:
            continue
        if (current.status == 200 and state == "Succeeded" and set(doc) == {"status"}
                and status_url is not None and poll_url == status_url):
            poll_url = results_url
            continue
        raise RestoreHeld("operation did not prove the exact execution")
    raise RestoreHeld("delayed acknowledgment exceeded the read-only poll limit")
