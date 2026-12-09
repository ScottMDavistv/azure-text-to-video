"""R165: project saved ARM, redacted worker-log and ledger evidence into the
worker-startup/v2 reporter input. Offline only.

Reads one saved evidence bundle (JSON on stdin). Never queries Azure, Log Analytics,
the ledger or Fal, and never submits, starts or retries anything. Holds the whole
projection on missing, stale, foreign, ambiguous, contradictory, unsupported or
malformed evidence, echoing nothing from the input.

Approved scope (a separate operator-supplied manifest, not derived from the bundle)
  job              the Studio job UUID
  job_resource_id  the full ARM ID of the Container Apps job
  execution        the execution name; its full ID is <job_resource_id>/executions/<name>
  ledger_scope     the exact table endpoint of the durable submission ledger
  worker_image     the approved immutable registry/repository@sha256:digest reference
The bundle's approved block is an assertion only and must agree with the manifest.
This comparison does not authenticate the saved captures; their source still matters.

Mode and job (from the execution's own ARM template, never from labels)
  command must be ["python"] and the entry point one_clip_pilot_cli.py.
  render: --run --enable-paid-run --job-id J --project-id P --owner-id O, exactly,
          with STUDIO_HOSTED_FAL_WORKER=true and ENABLE_STUDIO_VAULT_RENDER=true.
  check:  --check --job-id J, exactly.
  Anything else holds (unsupported_execution_mode). STUDIO_HOSTED_FAL_JOB_ID, if
  present, must equal J, and J must equal the approved job.
  A check execution never accepts worker.ready or a submitted ledger row, whether
  or not a worker.check_completed event is present. A render execution never
  accepts worker.check_completed.

Binding (full resource IDs, never short names, source labels or timing)
  start response and execution GET: their `id` equals the approved execution ID.
  replica list: exactly one item, whose `id` is <execution ID>/replicas/<name> and
  whose name is <execution>-<hyphen-free suffix>; no nextLink.
  log records: `resource_id` (Log Analytics _ResourceId) equals the approved job ID
  and the trusted `replica` metadata equals the ARM replica. A record without
  trusted replica metadata cannot attribute a status event. An event's own
  execution/replica, if not null, must agree.
  ledger: the capture's `scope` equals the approved ledger scope and the row is for
  the approved job. Acceptance is passed on only when the row itself names the
  approved execution ID and replica; missing IDs are never filled from this read.

Status records
  Any log line that mentions a status event ("event" key or a worker.* event
  name) is a status record and must be exact JSON with no duplicate keys and only
  the allowlisted keys. Malformed ones hold. Unrelated lines are ignored. A status
  record on stdout holds.

Time
  Captures (execution, replicas, log query, ledger) must be no older than 5 min.
  The application layer is dated by the ready event (or the start event if
  not ready). Neither a fresh query nor a later log timestamp can extend its age. A ledger acceptance requires a ready event no
  older than 5 min at as_of, and ready <= submitted <= ledger observation.
  `history` reports what was seen for display only; it is not acceptance.

automatic_retry_allowed is always false.
"""
import json
import re
import sys
from datetime import datetime, timedelta
from uuid import UUID

INPUT_SCHEMA = "worker-startup-evidence/v2"
MANIFEST_SCHEMA = "worker-startup-approval/v1"
SCHEMA = "worker-startup-projection/v2"
MAX_AGE = timedelta(minutes=5)
LOG_SKEW = timedelta(seconds=2)
_MAX_BYTES = 262_144
_MAX_MANIFEST_BYTES = 4_096
_MAX_RECORDS = 500
_MAX_LINE = 4096
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
_SUFFIX = re.compile(r"[a-z0-9]{1,16}")
_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")
_JOB_ID = re.compile(r"/subscriptions/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
                     r"/resourceGroups/[A-Za-z0-9._()-]{1,90}/providers/Microsoft\.App/jobs/"
                     r"([a-z0-9][a-z0-9-]{0,30})", re.IGNORECASE)
_LEDGER = re.compile(r"https://[a-z0-9]{3,24}\.table\.core\.windows\.net/[A-Za-z][A-Za-z0-9]{2,62}")
_IMAGE = re.compile(r"[a-z0-9]+(?:[.-][a-z0-9]+)+/(?:[a-z0-9][a-z0-9._-]*/)*"
                    r"[a-z0-9][a-z0-9._-]*@sha256:[0-9a-f]{64}")
_SCOPE_KEYS = {"job", "job_resource_id", "execution", "ledger_scope"}
_EXECUTION_STATES = {"Running", "Processing", "Succeeded", "Failed", "Stopped", "Degraded", "Unknown"}
_CONTAINER_STATES = {"Waiting", "Running", "Terminated"}
_WAITING_REASONS = {"ContainerCreating", "PodInitializing", "ErrImagePull", "ImagePullBackOff",
                    "CrashLoopBackOff"}
STARTED, READY, CHECK_COMPLETED = "worker.started", "worker.ready", "worker.check_completed"
_EVENTS = (STARTED, READY, CHECK_COMPLETED)
_EVENT_KEYS = {"event", "execution", "job", "replica", "utc"}
_TIMELINE = "video.job.timeline.v1"
_TIMELINE_KEYS = {"event", "event_id", "service", "stage", "outcome", "reason", "job_id",
                  "request_id", "attempt_id", "provider_request_id", "utc", "elapsed_ms"}
_TIMELINE_HTTP_STAGES = ("intake", "confirm", "queue", "delivery", "settlement_request")
_TIMELINE_OUTCOMES = {
    **{stage: ("received", "accepted", "rejected", "unknown") for stage in _TIMELINE_HTTP_STAGES},
    "dispatch": ("requested", "accepted", "unknown"),
    "worker": ("started", "ready", "held", "failed"),
    "provider": ("requested", "accepted", "completed", "skipped", "unknown"),
    "artifact": ("verified",),
    "settlement": ("started", "settled", "held", "skipped", "unknown"),
    "job": ("completed", "held", "failed"),
}
_TIMELINE_REASONS = (None, "", "unauthorized", "validation", "state_conflict", "intake_paused",
                     "refused", "outcome_unconfirmed", "not_applicable", "worker_hold",
                     "worker_failed", "stream_incomplete", "already_claimed", "configuration")
_JSON_STRING_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"')
_ENTRY = "one_clip_pilot_cli.py"


class Held(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _keys(value, expected, code="malformed_evidence"):
    if type(value) is not dict or set(value) != set(expected):
        raise Held(code)


def _uuid(value):
    try:
        return type(value) is str and str(UUID(value)) == value and UUID(value).int != 0
    except ValueError:
        return False


def _name(value):
    return type(value) is str and _NAME.fullmatch(value) is not None


def _time(value):
    if type(value) is not str or not _TIME.fullmatch(value):
        raise Held("malformed_evidence")
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise Held("malformed_evidence") from None


def _fmt(value):
    return value.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class _Duplicate(Exception):
    pass


def _strict_pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise _Duplicate()
        out[key] = value
    return out


def _pairs(pairs):
    try:
        return _strict_pairs(pairs)
    except _Duplicate:
        raise Held("malformed_evidence") from None


def _same_id(a, b):
    return type(a) is str and type(b) is str and a.lower() == b.lower()


class _Window:
    def __init__(self, as_of, start):
        self.as_of, self.start = as_of, start

    def within(self, value):
        at = _time(value)
        if at > self.as_of:
            raise Held("evidence_after_report_time")
        if at < self.start:
            raise Held("evidence_predates_start")
        return at

    def observed(self, value):
        at = self.within(value)
        if self.as_of - at > MAX_AGE:
            raise Held("stale_evidence")
        return at

    def fresh(self, at):
        return self.as_of - at <= MAX_AGE


def _approved(manifest):
    if manifest is None:
        raise Held("missing_approval_manifest")
    _keys(manifest, _SCOPE_KEYS | {"schema", "worker_image"}, "invalid_approval_manifest")
    image = manifest["worker_image"]
    if (manifest["schema"] != MANIFEST_SCHEMA or type(image) is not str
            or len(image) > 512 or not _IMAGE.fullmatch(image)):
        raise Held("invalid_approval_manifest")
    job, job_rid, execution = manifest["job"], manifest["job_resource_id"], manifest["execution"]
    match = _JOB_ID.fullmatch(job_rid) if type(job_rid) is str else None
    if not _uuid(job) or match is None or not _name(execution):
        raise Held("malformed_evidence")
    job_name = match.group(1).lower()
    if not execution.startswith(job_name + "-") or len(execution) == len(job_name) + 1:
        raise Held("foreign_evidence")
    ledger = manifest["ledger_scope"]
    if type(ledger) is not str or not _LEDGER.fullmatch(ledger):
        raise Held("invalid_approval_manifest")
    return job, job_rid, execution, job_rid + "/executions/" + execution, ledger, image


def _assert_scope(scope, manifest):
    _keys(scope, _SCOPE_KEYS)
    if (not _same_id(scope["job_resource_id"], manifest["job_resource_id"])
            or any(scope[k] != manifest[k] for k in _SCOPE_KEYS - {"job_resource_id"})):
        raise Held("foreign_evidence")


def _start(bundle, execution, execution_rid):
    row = bundle["arm_start"]
    if row is None:
        raise Held("missing_start_evidence")
    _keys(row, {"source", "received_utc", "body"})
    if row["source"] != "arm_job_start_response":
        raise Held("unrecognized_source")
    body = row["body"]
    if type(body) is not dict or type(body.get("name")) is not str or type(body.get("id")) is not str:
        raise Held("malformed_evidence")
    if body["name"] != execution or not _same_id(body["id"], execution_rid):
        raise Held("foreign_evidence")
    return row["received_utc"]


def _env(env):
    if env is None:
        return {}
    if type(env) is not list:
        raise Held("malformed_evidence")
    out = {}
    for entry in env:
        if type(entry) is not dict or type(entry.get("name")) is not str:
            raise Held("malformed_evidence")
        if entry["name"] in out:
            raise Held("conflicting_configuration")
        out[entry["name"]] = entry.get("value")
    return out


def _mode(container, job):
    """Mode and effective job from the approved entry point, args and configuration."""
    if container.get("command") != ["python"]:
        raise Held("unsupported_execution_mode")
    args = container.get("args")
    if type(args) is not list or any(type(a) is not str for a in args) or not args or args[0] != _ENTRY:
        raise Held("unsupported_execution_mode")
    env = _env(container.get("env"))
    if len(args) == 9 and args[1:3] == ["--run", "--enable-paid-run"] and \
            args[3] == "--job-id" and args[5] == "--project-id" and args[7] == "--owner-id":
        mode, effective = "render", args[4]
        if not all(_uuid(args[i]) for i in (4, 6, 8)):
            raise Held("unsupported_execution_mode")
        if env.get("STUDIO_HOSTED_FAL_WORKER") != "true" or env.get("ENABLE_STUDIO_VAULT_RENDER") != "true":
            raise Held("conflicting_configuration")
    elif len(args) == 4 and args[1:3] == ["--check", "--job-id"] and _uuid(args[3]):
        mode, effective = "check", args[3]
    else:
        raise Held("unsupported_execution_mode")
    if "STUDIO_HOSTED_FAL_JOB_ID" in env and env["STUDIO_HOSTED_FAL_JOB_ID"] != effective:
        raise Held("conflicting_configuration")
    if effective != job:
        raise Held("foreign_evidence")
    return mode


def _execution(bundle, execution, execution_rid, job, image, window):
    row = bundle["arm_execution"]
    if row is None:
        raise Held("missing_execution_evidence")
    _keys(row, {"source", "observed_utc", "body"})
    if row["source"] != "arm_execution_get":
        raise Held("unrecognized_source")
    body = row["body"]
    if type(body) is not dict or type(body.get("properties")) is not dict:
        raise Held("malformed_evidence")
    if body.get("name") != execution or not _same_id(body.get("id"), execution_rid):
        raise Held("foreign_evidence")
    props = body["properties"]
    if props.get("status") not in _EXECUTION_STATES:
        raise Held("malformed_evidence")
    template = props.get("template")
    containers = template.get("containers") if type(template) is dict else None
    if type(containers) is not list or len(containers) != 1 or type(containers[0]) is not dict:
        raise Held("unsupported_execution_mode")
    mode = _mode(containers[0], job)
    if containers[0].get("image") != image:
        raise Held("worker_image_not_approved")
    window.observed(row["observed_utc"])
    return mode, {"source": "arm_execution_get", "execution": execution, "status": props["status"],
                  "observed_utc": row["observed_utc"]}


def _replicas(bundle, execution, execution_rid, window):
    row = bundle["arm_replicas"]
    if row is None:
        return None, None
    _keys(row, {"source", "observed_utc", "body"})
    if row["source"] != "arm_replica_list":
        raise Held("unrecognized_source")
    body = row["body"]
    if type(body) is not dict or type(body.get("value")) is not list:
        raise Held("malformed_evidence")
    if body.get("nextLink") is not None:
        raise Held("ambiguous_replica")
    window.observed(row["observed_utc"])
    items = []
    for item in body["value"]:
        if type(item) is not dict or type(item.get("properties")) is not dict:
            raise Held("malformed_evidence")
        name = item.get("name")
        if not _name(name) or not name.startswith(execution + "-") \
                or not _SUFFIX.fullmatch(name[len(execution) + 1:]) \
                or not _same_id(item.get("id"), execution_rid + "/replicas/" + name):
            raise Held("foreign_evidence")
        containers = item["properties"].get("containers")
        if type(containers) is not list or len(containers) != 1 or type(containers[0]) is not dict:
            raise Held("ambiguous_replica")
        state = containers[0].get("runningState")
        if state not in _CONTAINER_STATES:
            raise Held("malformed_evidence")
        detail = containers[0].get("runningStateDetails")
        if detail is not None and type(detail) is not str:
            raise Held("malformed_evidence")
        reason = None
        if state == "Waiting":
            # Azure's text is never passed on; anything unrecognized becomes a fixed token.
            reason = detail if detail in _WAITING_REASONS else "unrecognized"
        items.append({"name": name, "container_state": state, "reason": reason})
    if len(items) > 1:
        raise Held("ambiguous_replica")
    projected = {"source": "arm_replica_list", "execution": execution, "complete": True,
                 "observed_utc": row["observed_utc"], "items": items}
    return (items[0]["name"] if items else None), projected


def _has_escaped_status_marker(line):
    # The full record failed to decode. Inspect only complete string tokens,
    # with JSON's own escape rules, so unrelated malformed noise stays ignored.
    if r"\u" not in line:
        return False
    for match in _JSON_STRING_TOKEN.finditer(line):
        token = match.group()
        if r"\u" not in token:
            continue
        try:
            decoded = json.loads(token)
        except ValueError:
            continue
        if decoded == "event" or any(name in decoded for name in _EVENTS):
            return True
    return False


def _is_timeline_record(value):
    if type(value) is not dict or set(value) != _TIMELINE_KEYS or value["event"] != _TIMELINE:
        return False
    stage, service = value["stage"], value["service"]
    if type(stage) is not str or stage not in _TIMELINE_OUTCOMES:
        return False
    expected_services = (("gateway", "api") if stage in (*_TIMELINE_HTTP_STAGES, "dispatch")
                         else ("render", "settlement", "synthetic"))
    if service not in expected_services or value["outcome"] not in _TIMELINE_OUTCOMES[stage] \
            or value["reason"] not in _TIMELINE_REASONS:
        return False
    if (not _uuid(value["event_id"]) or (value["job_id"] is None and value["request_id"] is None)
            or any(value[k] is not None and not _uuid(value[k])
                   for k in ("job_id", "request_id", "attempt_id", "provider_request_id"))):
        return False
    if type(value["elapsed_ms"]) is not int or not 0 <= value["elapsed_ms"] <= 86_400_000:
        return False
    utc = value["utc"]
    if type(utc) is not str:
        return False
    # Raw R168 console uses +00:00; the Azure transform may normalize to Z.
    try:
        _time(utc[:-6] + "Z" if utc.endswith("+00:00") else utc)
    except Held:
        return False
    return True


def _status_record(line, *, allow_timeline=False):
    """None for unrelated lines; an exact event dict for status records; Held otherwise."""
    if type(line) is not str or len(line) > _MAX_LINE:
        raise Held("malformed_evidence")
    marked = '"event"' in line or any(name in line for name in _EVENTS)
    duplicate = False

    def event_pairs(pairs):
        nonlocal marked, duplicate
        decoded = {}
        for key, item in pairs:
            # JSON escapes are already decoded here. Retain duplicate information
            # even if the later spelling overwrites the earlier one.
            marked |= key == "event"
            duplicate |= key in decoded
            decoded[key] = item
        return decoded

    try:
        value = json.loads(line, object_pairs_hook=event_pairs)
    except (ValueError, RecursionError):
        if marked or _has_escaped_status_marker(line):
            raise Held("malformed_status_record") from None
        return None
    if not marked:
        return None
    if duplicate:
        raise Held("malformed_status_record")
    # Both protocols share stderr. A valid R168 record is unrelated to
    # startup evidence; it must never be projected as worker readiness.
    if allow_timeline and _is_timeline_record(value):
        return None
    if type(value) is not dict or set(value) != _EVENT_KEYS or value["event"] not in _EVENTS:
        raise Held("malformed_status_record")
    if not _uuid(value["job"]) or type(value["utc"]) is not str or not _TIME.fullmatch(value["utc"]):
        raise Held("malformed_status_record")
    for key in ("execution", "replica"):
        if value[key] is not None and not _name(value[key]):
            raise Held("malformed_status_record")
    return value


def _log(bundle, mode, execution, job, job_rid, replica, window, gaps):
    row = bundle["worker_log"]
    if row is None:
        return None, {}
    _keys(row, {"source", "queried_utc", "records"})
    if row["source"] != "log_analytics_console":
        raise Held("unrecognized_source")
    queried = window.observed(row["queried_utc"])
    records = row["records"]
    if type(records) is not list or len(records) > _MAX_RECORDS:
        raise Held("malformed_evidence")
    seen = {}
    for record in records:
        _keys(record, {"resource_id", "time_generated", "stream", "replica", "line"})
        event = _status_record(record["line"], allow_timeline=record["stream"] == "stderr")
        if event is None:
            continue
        if record["stream"] != "stderr":
            raise Held("status_record_on_stdout" if record["stream"] == "stdout"
                       else "unexpected_event_stream")
        if not _same_id(record["resource_id"], job_rid):
            raise Held("foreign_evidence")
        trusted = record["replica"]
        if trusted is None:
            raise Held("missing_replica_attribution")
        if not _name(trusted):
            raise Held("malformed_evidence")
        if replica is None:
            raise Held("missing_replica_evidence")
        if trusted != replica:
            raise Held("foreign_evidence")
        if event["job"] != job:
            raise Held("foreign_evidence")
        if event["execution"] is not None and event["execution"] != execution:
            raise Held("foreign_evidence")
        if event["replica"] is not None and event["replica"] != trusted:
            raise Held("contradictory_evidence")
        if event["execution"] is None:
            gaps.add("event_execution_identity_null")
        if event["replica"] is None:
            gaps.add("event_replica_identity_null")
        logged = window.within(record["time_generated"])
        at = window.within(event["utc"])
        if logged > queried or at > logged + LOG_SKEW or at > queried:
            raise Held("contradictory_evidence")
        if event["event"] in seen:
            raise Held("ambiguous_events")
        seen[event["event"]] = at
    if not seen:
        return None, {}
    if STARTED not in seen:
        raise Held("contradictory_evidence")
    if mode == "check" and READY in seen:
        raise Held("check_mode_render_evidence")
    if mode == "render" and CHECK_COMPLETED in seen:
        raise Held("contradictory_evidence")
    for later in (READY, CHECK_COMPLETED):
        if later in seen and seen[later] < seen[STARTED]:
            raise Held("contradictory_evidence")
    # A log timestamp is a chronology check, never a freshness source. A check's
    # completion is history only; it cannot turn into (or refresh) readiness.
    ready = seen.get(READY)
    observed = ready if ready is not None else seen[STARTED]
    application = {"source": "worker_redacted_log", "execution": execution, "job": job,
                   "replica": replica, "started_utc": _fmt(seen[STARTED]),
                   "ready_utc": _fmt(ready) if ready else None, "observed_utc": _fmt(observed)}
    return application, seen


def _ledger(bundle, mode, execution_rid, job, ledger_scope, replica, seen, window, gaps):
    row = bundle["ledger"]
    if row is None:
        return None
    _keys(row, {"source", "observed_utc", "scope", "row"})
    if row["source"] != "durable_ledger_readback":
        raise Held("unrecognized_source")
    if row["scope"] != ledger_scope:
        raise Held("foreign_evidence")
    observed = window.observed(row["observed_utc"])
    entry = row["row"]
    if entry is None:
        return None
    _keys(entry, {"job", "state", "request_id", "submitted_utc", "execution_resource_id", "replica"})
    if entry["job"] != job:
        raise Held("foreign_evidence")
    if entry["state"] != "submitted":
        gaps.add("ledger_not_submitted")
        return None
    if mode == "check":
        raise Held("check_mode_render_evidence")
    if not _uuid(entry["request_id"]):
        raise Held("malformed_evidence")
    submitted = window.within(entry["submitted_utc"])
    ready = seen.get(READY)
    if ready is None:
        raise Held("missing_ready_event")
    if not ready <= submitted <= observed:
        raise Held("contradictory_evidence")
    if not window.fresh(ready):
        raise Held("stale_ready_event")
    bound_execution, bound_replica = entry["execution_resource_id"], entry["replica"]
    if bound_execution is not None and not _same_id(bound_execution, execution_rid):
        raise Held("foreign_evidence")
    if bound_replica is not None and bound_replica != replica:
        raise Held("foreign_evidence")
    if bound_execution is None or bound_replica is None:
        # Never filled in from the current ARM or log read.
        gaps.add("ledger_row_not_bound_to_execution_replica")
        return None
    return {"source": "durable_ledger_readback", "execution": execution_rid.rsplit("/", 1)[1],
            "job": job, "replica": replica, "request_id": entry["request_id"],
            "accepted_utc": entry["submitted_utc"], "observed_utc": row["observed_utc"]}


def project(bundle, *, manifest=None):
    """Project saved evidence against a separate operator manifest. Raises Held."""
    _keys(bundle, {"schema", "as_of_utc", "approved", "arm_start", "arm_execution",
                   "arm_replicas", "worker_log", "ledger"})
    if bundle["schema"] != INPUT_SCHEMA:
        raise Held("unrecognized_source")
    job, job_rid, execution, execution_rid, ledger_scope, image = _approved(manifest)
    _assert_scope(bundle["approved"], manifest)
    as_of = _time(bundle["as_of_utc"])
    received = _start(bundle, execution, execution_rid)
    start = _time(received)
    if start > as_of:
        raise Held("evidence_after_report_time")
    window = _Window(as_of, start)
    gaps = set()
    mode, execution_status = _execution(bundle, execution, execution_rid, job, image, window)
    replica, replicas = _replicas(bundle, execution, execution_rid, window)
    application, seen = _log(bundle, mode, execution, job, job_rid, replica, window, gaps)
    provider = _ledger(bundle, mode, execution_rid, job, ledger_scope, replica, seen, window, gaps)
    report_input = {
        "execution": execution, "job": job, "as_of_utc": bundle["as_of_utc"],
        "azure_start": {"source": "arm_job_start_response", "execution": execution, "job": job,
                        "accepted_utc": received},
        "execution_status": execution_status,
        "replicas": replicas,
        "application": application,
        "provider": provider,
    }
    history = {name.split(".", 1)[1] + "_utc": _fmt(seen[name]) for name in _EVENTS if name in seen}
    return {"schema": SCHEMA, "status": "projected", "mode": mode, "report_input": report_input,
            "history": history, "gaps": sorted(gaps),
            "provider_submission": "unknown" if provider is None else "durable_row_bound",
            "automatic_retry_allowed": False}


def held(code):
    return {"schema": SCHEMA, "status": "held", "reason": code,
            "provider_submission": "unknown", "automatic_retry_allowed": False}


def _read_manifest(path):
    try:
        with open(path, "rb") as stream:
            raw = stream.read(_MAX_MANIFEST_BYTES + 1)
        if len(raw) > _MAX_MANIFEST_BYTES:
            raise Held("invalid_approval_manifest")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs)
    except (OSError, ValueError, RecursionError):
        raise Held("invalid_approval_manifest") from None
    if data is None:
        raise Held("invalid_approval_manifest")
    return data


def main(argv=None):
    """Usage: --manifest FILE [--report]; read the saved evidence bundle on stdin."""
    argv = sys.argv[1:] if argv is None else argv
    if (len(argv) not in (2, 3) or argv[0] != "--manifest"
            or not argv[1] or argv[1].startswith("-") or argv[2:] not in ([], ["--report"])):
        print(json.dumps(held("invalid_arguments"), sort_keys=True))
        return 64
    try:
        manifest = _read_manifest(argv[1])
        raw = sys.stdin.buffer.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise Held("evidence_too_large")
        result = project(json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs), manifest=manifest)
        if argv[2:] == ["--report"]:
            import v46_worker_startup_report as reporter
            try:
                result["report"] = reporter.startup_report(result["report_input"])
            except reporter.Held as error:
                raise Held(error.code) from None
        code = 0
    except Held as error:
        result, code = held(error.code), 78
    except (OSError, ValueError, TypeError, RecursionError, AttributeError, KeyError):
        result, code = held("malformed_evidence"), 78
    print(json.dumps(result, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
