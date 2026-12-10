"""R168 gateway adapter. No caller header or unvalidated response is logged."""
from contextlib import suppress
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import os
import re
import stat
import time
from uuid import uuid4

from studio_owner_gateway.config import canonical_uuid

TRACE = ContextVar("gateway_job_timeline", default=None)
PIPE = re.compile(r"pipe:\[[0-9]+\]")
_FLAG = "STUDIO_JOB_TIMELINE"


def enabled(environ):
    return environ.get(_FLAG) == "stderr"


def _write(data):
    path = "/proc/self/fd/2"
    if not PIPE.fullmatch(os.readlink(path)):
        return
    old = os.fstat(2)
    if not stat.S_ISFIFO(old.st_mode):
        return
    fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        current = os.fstat(fd)
        if (current.st_dev, current.st_ino) == (old.st_dev, old.st_ino):
            os.write(fd, data)  # One short line; on backpressure never wait or retry.
    finally:
        os.close(fd)


def begin():
    return {"request": str(uuid4()), "start": time.monotonic(), "job": None}


def emit(context, stage, outcome, reason=None):
    with suppress(Exception):
        _write((json.dumps({
            "event": "video.job.timeline.v1", "event_id": str(uuid4()), "service": "gateway",
            "stage": stage, "outcome": outcome, "reason": reason,
            "job_id": canonical_uuid(context["job"]) if context["job"] else None,
            "request_id": context["request"], "attempt_id": None, "provider_request_id": None,
            "utc": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
            "elapsed_ms": int((time.monotonic() - context["start"]) * 1000),
        }, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii"))
