"""R165: reconstruct one worker's startup from redacted, correlated evidence.

The caller projects observations from trusted Azure, worker-log and ledger
receipts into the bounded shape below. This reporter does not query Azure or
Fal, grant access, dispatch, submit or retry anything.

Layers are reported separately because each proves something different:

  azure_start   ARM accepted the start request for this execution.
  execution     ARM execution status. Informational only: "Running" here does
                NOT mean the replica's container is running.
  replica       The execution's one exact replica and its container state
                (Waiting with a mapped reason, Running, or Terminated).
  application   The worker process in that replica logged startup/readiness.
  provider      A durable ledger read-back of Fal acceptance for the same job,
                execution and replica, after corroborated, fresh worker readiness.

Foreign, ambiguous, malformed or contradictory evidence holds the whole report
and echoes nothing. Stale or missing evidence stops progress at the last fresh
layer. Without durable provider evidence the submission outcome is "unknown",
and automatic retry is never allowed.
"""
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from uuid import UUID


SCHEMA = "worker-startup/v2"
MAX_EVIDENCE_AGE = timedelta(minutes=5)
_MAX_BYTES = 24_576
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")
_EXECUTION_STATES = {"Running", "Processing", "Succeeded", "Failed", "Stopped", "Degraded", "Unknown"}
_CONTAINER_STATES = {"Waiting", "Running", "Terminated"}
_WAITING = {
    "ContainerCreating": "container_creating",
    "PodInitializing": "container_initializing",
    "ErrImagePull": "image_pull_error",
    "ImagePullBackOff": "image_pull_backoff",
    "CrashLoopBackOff": "startup_retry_backoff",
}


class Held(ValueError):
    """Evidence cannot be trusted as a whole. The code is a fixed enum."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _keys(value, expected, code="malformed_evidence"):
    if type(value) is not dict or set(value) != expected:
        raise Held(code)


def _uuid(value):
    try:
        return type(value) is str and str(UUID(value)) == value and UUID(value).int != 0
    except ValueError:
        return False


def _time(value):
    if type(value) is not str or not _TIME.fullmatch(value):
        raise Held("malformed_evidence")
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise Held("malformed_evidence") from None


def _iso(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _pair_list(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Held("malformed_evidence")
        result[key] = value
    return result


class _Clock:
    def __init__(self, as_of, start):
        self.as_of, self.start, self.stale = as_of, start, []

    def observed(self, layer, value):
        """Parse an observation time; future or pre-start evidence is foreign."""
        at = _time(value)
        if at > self.as_of:
            raise Held("evidence_after_report_time")
        if self.start is not None and at < self.start:
            raise Held("evidence_predates_start")
        fresh = self.as_of - at <= MAX_EVIDENCE_AGE
        if not fresh:
            self.stale.append(layer)
        return at, fresh


def _scope(obj, execution, job=None):
    if obj["execution"] != execution or (job is not None and obj["job"] != job):
        raise Held("foreign_evidence")


def _azure_start(data, execution, job, as_of):
    start = data["azure_start"]
    if start is None:
        return None
    _keys(start, {"source", "execution", "job", "accepted_utc"})
    if start["source"] != "arm_job_start_response":
        raise Held("unrecognized_source")
    _scope(start, execution, job)
    accepted = _time(start["accepted_utc"])
    if accepted > as_of:
        raise Held("evidence_after_report_time")
    return accepted


def _execution(data, execution, clock):
    row = data["execution_status"]
    if row is None:
        return {"state": "not_observed"}
    _keys(row, {"source", "execution", "status", "observed_utc"})
    if row["source"] != "arm_execution_get":
        raise Held("unrecognized_source")
    _scope(row, execution)
    if row["status"] not in _EXECUTION_STATES:
        raise Held("malformed_evidence")
    at, fresh = clock.observed("execution", row["observed_utc"])
    return {"state": row["status"] if fresh else "stale", "observed_utc": _iso(at)}


def _replica(data, execution, clock):
    row = data["replicas"]
    if row is None:
        return None, {"state": "not_observed"}
    _keys(row, {"source", "execution", "complete", "observed_utc", "items"})
    if row["source"] != "arm_replica_list":
        raise Held("unrecognized_source")
    _scope(row, execution)
    at, fresh = clock.observed("replica", row["observed_utc"])
    items = row["items"]
    if row["complete"] is not True or type(items) is not list:
        raise Held("ambiguous_replica")
    if not items:
        return None, {"state": "not_observed" if fresh else "stale", "observed_utc": _iso(at)}
    if len(items) != 1:
        raise Held("ambiguous_replica")
    item = items[0]
    _keys(item, {"name", "container_state", "reason"})
    name, state, reason = item["name"], item["container_state"], item["reason"]
    if (type(name) is not str or not _NAME.fullmatch(name) or not name.startswith(execution + "-")
            or name == execution + "-"):
        raise Held("foreign_evidence")
    if state not in _CONTAINER_STATES:
        raise Held("malformed_evidence")
    if reason is not None and (type(reason) is not str or len(reason) > 96):
        raise Held("malformed_evidence")
    result = {"state": state.lower() if fresh else "stale", "observed_utc": _iso(at)}
    if state == "Waiting" and fresh:
        # Azure's reason text is never echoed; unknown reasons map to "unknown".
        result["reason"] = _WAITING.get(reason, "unknown")
    return name, result


def _application(data, execution, job, replica, clock):
    # Keep the validated event time separate from the public layer status.
    row = data["application"]
    if row is None:
        return None, {"state": "not_observed"}
    _keys(row, {"source", "execution", "job", "replica", "started_utc", "ready_utc", "observed_utc"})
    if row["source"] != "worker_redacted_log":
        raise Held("unrecognized_source")
    _scope(row, execution, job)
    if replica is None or row["replica"] != replica:
        raise Held("foreign_evidence")
    at, fresh = clock.observed("application", row["observed_utc"])
    started = None if row["started_utc"] is None else _time(row["started_utc"])
    ready = None if row["ready_utc"] is None else _time(row["ready_utc"])
    if started is None and ready is not None:
        raise Held("contradictory_evidence")
    for value in (started, ready):
        if value is not None and (value > at or value < clock.start):
            raise Held("contradictory_evidence")
    if started is not None and ready is not None and ready < started:
        raise Held("contradictory_evidence")
    # Capture freshness cannot refresh the event that supports the layer's
    # current state. A fresh ready may follow an older start.
    signal = ready if ready is not None else started
    if fresh and signal is not None and clock.as_of - signal > MAX_EVIDENCE_AGE:
        clock.stale.append("application")
        fresh = False
    if not fresh:
        return ready, {"state": "stale", "observed_utc": _iso(at)}
    state = "ready" if ready else "started" if started else "not_observed"
    result = {"state": state, "observed_utc": _iso(at)}
    if started:
        result["started_utc"] = _iso(started)
    if ready:
        result["ready_utc"] = _iso(ready)
    return ready, result


def _provider(data, execution, job, replica, ready, clock):
    row = data["provider"]
    if row is None:
        return {"state": "not_observed"}
    _keys(row, {"source", "execution", "job", "replica", "request_id", "accepted_utc", "observed_utc"})
    if row["source"] != "durable_ledger_readback":
        raise Held("unrecognized_source")
    _scope(row, execution, job)
    if replica is None or row["replica"] != replica:
        raise Held("foreign_evidence")
    if not _uuid(row["request_id"]):
        raise Held("malformed_evidence")
    at, fresh = clock.observed("provider", row["observed_utc"])
    accepted = _time(row["accepted_utc"])
    if accepted > at or accepted < clock.start or (ready is not None and accepted < ready):
        raise Held("contradictory_evidence")
    if not fresh:
        return {"state": "stale", "observed_utc": _iso(at)}
    if ready is None:
        raise Held("missing_prerequisite_evidence")
    if clock.as_of - ready > MAX_EVIDENCE_AGE:
        raise Held("stale_ready_event")
    return {"state": "durably_accepted", "observed_utc": _iso(at),
            "accepted_utc": _iso(accepted), "request_id": row["request_id"]}


def startup_report(data):
    """Return a layered report. Raises Held for untrustworthy evidence."""
    _keys(data, {"execution", "job", "as_of_utc", "azure_start", "execution_status",
                 "replicas", "application", "provider"})
    execution, job = data["execution"], data["job"]
    if type(execution) is not str or not _NAME.fullmatch(execution) or not _uuid(job):
        raise Held("malformed_evidence")
    as_of = _time(data["as_of_utc"])
    accepted = _azure_start(data, execution, job, as_of)
    clock = _Clock(as_of, accepted)
    later = (data["execution_status"], data["replicas"], data["application"], data["provider"])
    if accepted is None and any(value is not None for value in later):
        # Status evidence without proof Azure accepted this start cannot be
        # tied to the start we are reporting on.
        raise Held("missing_start_evidence")
    execution_layer = _execution(data, execution, clock)
    replica, replica_layer = _replica(data, execution, clock)
    if data["application"] is not None and replica is None:
        raise Held("missing_replica_evidence")
    ready, application = _application(data, execution, job, replica, clock)
    provider = _provider(data, execution, job, replica, ready, clock)

    status = "not_started" if accepted is None else "azure_accepted"
    if replica_layer["state"] == "waiting":
        status = "replica_waiting"
    elif replica_layer["state"] == "terminated":
        # The container has exited; application lines describe what happened
        # before, not a live worker.
        status = "replica_terminated"
    elif replica_layer["state"] == "running":
        status = {"started": "application_started",
                  "ready": "application_ready"}.get(application["state"], "replica_running")
    # A Waiting replica (for example CrashLoopBackOff after a start) is the
    # current state even if older application lines exist.

    submission = "durably_accepted" if provider["state"] == "durably_accepted" else "unknown"
    return {
        "schema": SCHEMA,
        "execution": execution,
        "job": job,
        "as_of_utc": _iso(as_of),
        "status": status,
        "layers": {
            "azure_start": ({"state": "accepted", "accepted_utc": _iso(accepted)}
                            if accepted else {"state": "not_observed"}),
            "execution": execution_layer,
            "replica": replica_layer,
            "application": application,
            "provider": provider,
        },
        "stale_layers": sorted(clock.stale),
        "provider_submission": submission,
        # This reporter never resubmits. A missing or stale provider read-back
        # after the worker may have run means the outcome is unknown.
        "automatic_retry_allowed": False,
    }


def held(code):
    return {"schema": SCHEMA, "status": "held", "reason": code,
            "provider_submission": "unknown", "automatic_retry_allowed": False}


def main():
    """Read only bounded projected JSON from stdin; never echo failed input."""
    try:
        raw = sys.stdin.buffer.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise Held("projection_too_large")
        result = startup_report(json.loads(raw.decode("utf-8"), object_pairs_hook=_pair_list))
        code = 0
    except Held as error:
        result, code = held(error.code), 78
    except (OSError, ValueError, TypeError, RecursionError):
        result, code = held("malformed_evidence"), 78
    print(json.dumps(result, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
