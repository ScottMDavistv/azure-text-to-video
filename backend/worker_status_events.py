"""R165: fixed, redacted worker status events for the hosted render worker.

Off unless STUDIO_WORKER_STATUS_EVENTS is exactly "stderr". When on:

* Separation. Stdout and stderr must be different, identifiable sinks. If they are
  the same object (for example one terminal), or either cannot be identified,
  telemetry stays off. Stdout is never written here, so the worker's single final
  receipt line and its parser contract are unchanged.
* Controlled path. Only a separate Linux anonymous stderr pipe is supported.
  Events go through a fresh nonblocking descriptor for that pipe, opened before
  containment without changing descriptor 2's flags. Other sink types stay off.
  A blocked, failed or short write disarms telemetry; no application retry.
* Containment. An event is written only while descriptors 1 and 2 both point at the
  null device. This is verified before every write. If containment is not
  established or is lost, nothing is written and telemetry disarms. Leaving the
  protected scope disarms before containment is undone.

Every line has exactly these keys, nothing else:
  event      worker.started | worker.ready | worker.check_completed
  job        the canonical job UUID the worker was started for
  execution  null; attributable only from trusted ARM and log metadata
  replica    null; attributable only from trusted ARM and log metadata
  utc        the worker's UTC clock, YYYY-MM-DDTHH:MM:SS.ffffffZ

No prompt, key, environment dump, provider body or exception text is ever written.
Ambient environment identity is not sourced or echoed by the worker.
"""
import contextlib
import json
import os
import re
import stat
from contextvars import ContextVar
from datetime import datetime, timezone
from uuid import UUID

FLAG = "STUDIO_WORKER_STATUS_EVENTS"
FLAG_VALUE = "stderr"
STARTED = "worker.started"
READY = "worker.ready"
CHECK_COMPLETED = "worker.check_completed"
KEYS = ("event", "execution", "job", "replica", "utc")
_MODES = {"render": (STARTED, READY), "check": (STARTED, CHECK_COMPLETED)}
_ANONYMOUS_PIPE = re.compile(r"pipe:\[[0-9]+\]")
_ACTIVE = ContextVar("worker_status_events", default=None)


def enabled(env=None):
    return (os.environ if env is None else env).get(FLAG) == FLAG_VALUE


def _job(value):
    try:
        return value if type(value) is str and str(UUID(value)) == value and UUID(value).int else None
    except ValueError:
        return None


def identity(job_id):
    """Report only the job argument; ambient identity is not an attestation."""
    return {"job": _job(job_id), "execution": None, "replica": None}


def identity_gaps(ident):
    return sorted(name for name in ("job", "execution", "replica") if ident[name] is None)


def _utc(clock):
    return clock().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _object(st):
    return (st.st_dev, st.st_ino)


def _open_stderr():
    """Open a fresh nonblocking writer only for a verified anonymous pipe."""
    path = "/proc/self/fd/2"
    # Do not even reopen a regular file, terminal, device, socket or named pipe.
    if not _ANONYMOUS_PIPE.fullmatch(os.readlink(path)) or not stat.S_ISFIFO(os.fstat(2).st_mode):
        raise OSError("unsupported stderr sink")
    flags = os.O_WRONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    return os.open(path, flags)


def _separated(fd):
    """The new descriptor is still the stderr pipe and isn't stdout."""
    try:
        out, err, own = (os.fstat(n) for n in (1, 2, fd))
    except OSError:
        return False
    return (stat.S_ISFIFO(err.st_mode) and stat.S_ISFIFO(own.st_mode)
            and _object(own) == _object(err) != _object(out))


def _contained():
    """True only while both standard descriptors point at the null device."""
    try:
        sink = _object(os.stat(os.devnull))
        return _object(os.fstat(1)) == sink and _object(os.fstat(2)) == sink
    except OSError:
        return False


class StatusEvents:
    def __init__(self, fd, job_id, *, mode, clock=None):
        self._fd = fd
        self._events = _MODES[mode]
        self.identity = identity(job_id)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._armed = False
        self._spent = False
        self.sent = []

    def arm(self):
        """Call as the first step inside output containment. Emits worker.started."""
        if self._fd is None or self._spent or self.identity["job"] is None or not _contained():
            return False
        self._armed = True
        return self.emit(STARTED)

    def disarm(self):
        self._armed = False

    def _fail(self):
        self._armed = False
        self._spent = True
        return False

    def emit(self, event):
        if (not self._armed or event not in self._events or event in self.sent
                or (event != STARTED and STARTED not in self.sent)):
            return False
        if not _contained():
            return self._fail()
        line = dict(self.identity, event=event, utc=_utc(self._clock))
        data = (json.dumps({k: line[k] for k in KEYS}, sort_keys=True, separators=(",", ":"))
                + "\n").encode("ascii")
        try:
            written = os.write(self._fd, data)
        except OSError:          # includes BlockingIOError: never wait, never retry
            return self._fail()
        if written != len(data):
            return self._fail()
        self.sent.append(event)
        return True

    def close(self):
        self._armed = False
        fd, self._fd = self._fd, None
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)


def reserve(job_id, *, mode, env=None, clock=None):
    """Before containment: an inactive emitter, or None when off or not separable."""
    if not enabled(env):
        return None
    try:
        fd = _open_stderr()
    except OSError:
        return None
    if not _separated(fd):
        with contextlib.suppress(OSError):
            os.close(fd)
        return None
    return StatusEvents(fd, job_id, mode=mode, clock=clock)


@contextlib.contextmanager
def active(events):
    """Inside containment: arm (emitting worker.started) and expose `events` to
    mark_ready/mark_check_completed. Disarms before the protected scope is left."""
    if events is None:
        yield None
        return
    token = _ACTIVE.set(events)
    try:
        events.arm()
        yield events
    finally:
        events.disarm()
        _ACTIVE.reset(token)


def mark_ready():
    events = _ACTIVE.get()
    return events.emit(READY) if events is not None else False


def mark_check_completed():
    events = _ACTIVE.get()
    return events.emit(CHECK_COMPLETED) if events is not None else False


def close(events):
    if events is not None:
        events.close()
