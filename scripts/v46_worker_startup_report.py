"""R165: reconstruct one worker's startup using redacted, correlated evidence.

The caller projects observations from trusted Azure and provider receipts.
This reporter does not query Azure/Fal, grant access, or dispatch a job.
"""
import json
import re
import sys
from datetime import datetime, timezone
from uuid import UUID


_MAX_BYTES = 24_576
_PHASES = ("azure_accepted", "container_waiting", "worker_started",
           "worker_ready", "provider_accepted")
_AZURE_NAME = r"[a-z0-9][a-z0-9-]{0,62}"
_TIME = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z"
_WAITING = {
    "ContainerCreating": "container_creating",
    "PodInitializing": "container_initializing",
    "ErrImagePull": "image_pull_error",
    "ImagePullBackOff": "image_pull_backoff",
    "CrashLoopBackOff": "startup_retry_backoff",
}


def _keys(value, expected):
    if type(value) is not dict or set(value) != expected:
        raise ValueError("unexpected evidence shape")


def _name(value):
    return type(value) is str and re.fullmatch(_AZURE_NAME, value) is not None


def _uuid(value):
    return type(value) is str and str(UUID(value)) == value and UUID(value).int != 0


def _time(value):
    if type(value) is not str or not re.fullmatch(_TIME, value):
        raise ValueError("invalid timestamp")
    return datetime.fromisoformat(value[:-1] + "+00:00")


def _pair_list(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def startup_report(data):
    """Return monotonic observed milestones; omit unobserved phases."""
    _keys(data, {"execution", "job", "events"})
    execution, job, events = data["execution"], data["job"], data["events"]
    if not _name(execution) or not _uuid(job):
        raise ValueError("invalid scope")
    if type(events) is not list or not 1 <= len(events) <= len(_PHASES):
        raise ValueError("invalid events")
    entries = []
    previous_rank = -1
    previous_time = None
    replica = None
    for event in events:
        if type(event) is not dict or event.get("phase") not in _PHASES:
            raise ValueError("unrecognized phase")
        phase = event["phase"]
        keys = {"phase", "execution", "job", "at_utc"}
        if phase in {"container_waiting", "worker_started", "worker_ready"}:
            keys.add("replica")
        if phase == "container_waiting":
            keys.add("azure_reason")
        if phase == "provider_accepted":
            keys.update({"replica", "request_id", "evidence_kind"})
        _keys(event, keys)
        if event["execution"] != execution or event["job"] != job:
            raise ValueError("evidence scope mismatch")
        rank, at = _PHASES.index(phase), _time(event["at_utc"])
        if rank <= previous_rank or (previous_time is not None and at < previous_time):
            raise ValueError("nonmonotonic evidence")
        observed = {v["phase"] for v in entries}
        if (not entries and phase != "azure_accepted"
                or phase == "worker_ready" and "worker_started" not in observed
                or phase == "provider_accepted" and "worker_ready" not in observed):
            raise ValueError("missing prerequisite evidence")
        if "replica" in event:
            if not _name(event["replica"]) or replica not in (None, event["replica"]):
                raise ValueError("replica mismatch")
            replica = event["replica"]
        item = {"phase": phase, "at_utc": at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")}
        if phase == "container_waiting":
            reason = event["azure_reason"]
            if reason is not None and (type(reason) is not str or len(reason) > 96):
                raise ValueError("invalid Azure reason")
            item["reason"] = _WAITING.get(reason, "unknown")
        if phase == "provider_accepted":
            if event["evidence_kind"] != "bound_provider_request_readback" or not _uuid(event["request_id"]):
                raise ValueError("missing bound provider evidence")
            item["request_id"] = event["request_id"]
        entries.append(item)
        previous_rank, previous_time = rank, at
    return {"schema": "worker-startup/v1", "status": entries[-1]["phase"],
            "execution": execution, "job": job, "milestones": entries}


def main():
    """Read only bounded projected JSON from stdin; never echo failed input."""
    try:
        raw = sys.stdin.buffer.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError("projection too large")
        result = startup_report(json.loads(raw.decode("utf-8"), object_pairs_hook=_pair_list))
        code = 0
    except (OSError, ValueError, TypeError, RecursionError):
        result = {"schema": "worker-startup/v1", "status": "held",
                  "reason": "startup evidence missing, malformed, or mismatched"}
        code = 78
    print(json.dumps(result, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
