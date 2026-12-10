"""R168: bounded, opt-in status for the hosted job path.

Telemetry is not a receipt or an authority to perform a write. Workers use
the same separated non-blocking stderr/containment guarantees as R165.
"""
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import os
import re
import time
from uuid import UUID, uuid4

import worker_status_events as console

FLAG = "STUDIO_JOB_TIMELINE"
HEADER = b"x-video-trace-id"
SCHEMA = "video.job.timeline.v1"
_ACTIVE = ContextVar("video_job_timeline", default=None)
INGRESS = frozenset({"intake", "confirm", "queue", "delivery", "settlement_request"})
OUTCOMES = {
    "intake": {"received", "accepted", "rejected", "unknown"},
    "confirm": {"received", "accepted", "rejected", "unknown"},
    "queue": {"received", "accepted", "rejected", "unknown"},
    "delivery": {"received", "accepted", "rejected", "unknown"},
    "settlement_request": {"received", "accepted", "rejected", "unknown"},
    "dispatch": {"requested", "accepted", "unknown"},
    "worker": {"started", "ready", "held", "failed"},
    "provider": {"requested", "accepted", "completed", "skipped", "unknown"},
    "artifact": {"verified"},
    "settlement": {"started", "settled", "held", "skipped", "unknown"},
    "job": {"completed", "held", "failed"},
}
REASONS = frozenset({
    "unauthorized", "validation", "state_conflict", "intake_paused",
    "refused", "outcome_unconfirmed", "not_applicable", "worker_hold",
    "worker_failed", "stream_incomplete", "already_claimed", "configuration",
})
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_PROJECT_JOB = re.compile(rf"/projects/{_UUID}/(?:one-clip-jobs|jobs)(?P<suffix>[^?]{{0,100}})\Z")
_JOB_ROUTE = re.compile(rf"/(?P<job>{_UUID})(?P<operation>/confirm|/queue|/video|/video/metadata|/draft)\Z")
_ADMIN_SETTLE = re.compile(rf"/projects/{_UUID}/studio-admin/jobs/(?P<job>{_UUID})/settlement\Z")
# Release 5.0.1: the long-video quote, approval and export routes, correlated by quote ID.
_LONG_VIDEO = re.compile(rf"/projects/{_UUID}/long-video/quotes(?:/(?P<job>{_UUID})(?P<operation>/approve|/export))?\Z")


def enabled():
    return os.getenv(FLAG) == "stderr"


def canonical(value):
    try:
        if type(value) is str and str(UUID(value)) == value and UUID(value).int:
            return value
    except ValueError:
        pass
    return None


def _status(status, finished):
    if 200 <= status < 300:
        return ("accepted", None) if finished else ("unknown", "stream_incomplete")
    if status in (401, 403):
        return "rejected", "unauthorized"
    if status in (400, 413, 422):
        return "rejected", "validation"
    if status == 409:
        return "rejected", "state_conflict"
    if 400 <= status < 500:
        return "rejected", "refused"
    return "unknown", "outcome_unconfirmed"


class _Trace:
    def __init__(self, service, sink, *, request_id=None, job_id=None, attempt_id=None):
        self.service, self.sink = service, sink
        self.request_id, self.job_id = request_id, canonical(job_id)
        self.attempt_id = attempt_id
        self.started = time.monotonic()
        self.reason = None
        self.seen = set()

    def emit(self, stage, outcome, *, reason=None, provider_request_id=None):
        # All inputs are selected fields, never a payload, URL, or exception.
        if (type(stage) is not str or stage not in OUTCOMES or type(outcome) is not str
                or outcome not in OUTCOMES[stage] or (reason is not None and reason not in REASONS)):
            return
        key = (stage, outcome)
        if key in self.seen or (self.job_id is None and self.request_id is None):
            return
        self.seen.add(key)
        event = {
            "event": SCHEMA, "event_id": str(uuid4()), "service": self.service,
            "stage": stage, "outcome": outcome, "reason": reason, "job_id": self.job_id,
            "request_id": self.request_id, "attempt_id": self.attempt_id,
            "provider_request_id": canonical(provider_request_id),
            "utc": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
            "elapsed_ms": int((time.monotonic() - self.started) * 1000),
        }
        self.sink((json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii"))


class _Pipe:
    def __init__(self, *, contained):
        self.fd = None
        self.contained = contained
        try:
            fd = console._open_stderr()
        except OSError:
            return
        if console._separated(fd):
            self.fd = fd
        else:
            with suppress(OSError):
                os.close(fd)

    def __call__(self, data):
        if self.fd is None:
            return
        if self.contained and not console._contained():
            self.close()
            return
        try:
            if os.write(self.fd, data) == len(data):
                return
        except OSError:
            pass
        self.close()

    def close(self):
        fd, self.fd = self.fd, None
        if fd is not None:
            with suppress(OSError):
                os.close(fd)


def mark(stage, outcome, *, reason=None, provider_request_id=None):
    trace = _ACTIVE.get()
    if trace is not None:
        with suppress(Exception):
            trace.emit(stage, outcome, reason=reason, provider_request_id=provider_request_id)


def bind_job(job_id):
    trace = _ACTIVE.get()
    jid = canonical(job_id)
    if trace is not None and jid and trace.job_id in (None, jid):
        trace.job_id = jid


def intake_closed():
    trace = _ACTIVE.get()
    if trace is not None:
        trace.reason = "intake_paused"


@contextmanager
def worker_channel(*, contained=True):
    sink = _Pipe(contained=contained) if enabled() else None
    try:
        yield sink
    finally:
        if sink is not None:
            sink.close()


@contextmanager
def worker_attempt(sink, service, job_id):
    if sink is None or canonical(job_id) is None:
        yield
        return
    token = _ACTIVE.set(_Trace(service, sink, job_id=job_id, attempt_id=str(uuid4())))
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def _route(method, path):
    match = _PROJECT_JOB.fullmatch(path)
    if match:
        suffix = match["suffix"]
        if method == "POST" and not suffix:
            return "intake", None
        detail = _JOB_ROUTE.fullmatch(suffix)
        if detail:
            stage = {
                ("POST", "/confirm"): "confirm", ("PUT", "/draft"): "intake",
                ("POST", "/queue"): "queue", ("GET", "/video"): "delivery",
            }.get((method, detail["operation"]))
            if stage:
                return stage, detail["job"]
    match = _ADMIN_SETTLE.fullmatch(path)
    if match and method == "POST":
        return "settlement_request", match["job"]
    match = _LONG_VIDEO.fullmatch(path)
    if match:
        stage = {("POST", None): "intake", ("POST", "/approve"): "confirm",
                 ("GET", "/export"): "delivery"}.get((method, match["operation"]))
        if stage:
            return stage, match["job"]
    return None


class JobTimelineMiddleware:
    """Observe only known Studio routes, without touching headers or payloads."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        route = (_route(scope.get("method"), scope.get("path", ""))
                 if scope["type"] == "http" and enabled() else None)
        if route is None:
            return await self.app(scope, receive, send)
        stage, candidate = route
        ids = [v.decode("ascii", "ignore") for k, v in scope.get("headers", [])
               if k == HEADER and len(v) == 36]
        request_id = canonical(ids[0]) if len(ids) == 1 else None
        sink = _Pipe(contained=False)
        trace = _Trace("api", sink, request_id=request_id or str(uuid4()))
        token = _ACTIVE.set(trace)
        status, finished = 500, False

        async def observe(message):
            nonlocal status, finished
            await send(message)
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body" and not message.get("more_body", False):
                finished = True

        try:
            mark(stage, "received")
            await self.app(scope, receive, observe)
        finally:
            outcome, reason = _status(status, finished)
            if trace.reason == "intake_paused" and status == 503:
                outcome = "rejected"
            # The URL alone is never evidence of ownership. Bind on successful
            # owner routes or through an explicit authorized storage transition.
            if 200 <= status < 300:
                bind_job(candidate)
            mark(stage, outcome, reason=trace.reason or reason)
            _ACTIVE.reset(token)
            sink.close()
