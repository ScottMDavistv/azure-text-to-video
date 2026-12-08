"""Authoritative-source checks for historical Stage 3 execution evidence (offline).

Each historical field is accepted only from the source that can actually say it:

  execution facts      status, startTime, endTime, container image/name
                       -> ARM execution GET (immutable after the run)
  one-start            exactly one execution in the job's complete history
                       -> ARM execution list (no nextLink), plus the pinned
                          pre-start "zero executions" check and the journal
  replica              exactly one named replica
                       -> ARM replica list for that execution
  job-definition facts environment, identity attachment, principal/client,
                       manual/one-replica/zero-retry trigger
                       -> NOT returned by an execution GET. Accepted only as
                          the pinned pre-start and post-execution definition
                          checks performed by retained, hash-chained runner
                          code whose checking functions are identical to the
                          reviewed reader, bracketed by an Activity Log showing
                          no job write or delete from the opening registry read
                          to the plan cutoff. Never from schedule values and
                          never from a current job definition.
  registry closeout    authorization mode / ARM audience at batch end
                       -> the original closing registry read only. An
                          Activity Log is reported as supplementary context
                          and never substitutes for it.

Sanitizers reduce raw Azure JSON to these fields only, so raw responses (env
values, secrets references, headers) never need to be stored.
"""
from __future__ import annotations

import ast
import hashlib
import json
import re

from v43_restore_gate import RestoreHeld, _unique

_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,7})?(?:Z|\+00:00)")
_SHA = re.compile(r"[0-9a-f]{64}")
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,127}")
JOB_WRITE_OPERATIONS = frozenset({"microsoft.app/jobs/write", "microsoft.app/jobs/delete"})
REGISTRY_CONFIG_OPERATIONS = frozenset({"microsoft.containerregistry/registries/write",
                                        "microsoft.containerregistry/registries/delete"})
# Functions whose results the historical binding relies on. The retained live
# reader must define them byte-for-byte (by AST) as the reviewed reader does.
ATTESTING_FUNCTIONS = ("_verify_job_definition", "make_named_reader", "_exact_execution_census",
                       "_execution_history", "_container", "verify_named_batch")


def _load(raw, limit=256 * 1024):
    if type(raw) is not bytes or len(raw) > limit:
        raise RestoreHeld("invalid source record size")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise RestoreHeld("invalid source record") from None


def _time(value, what):
    if type(value) is not str or not _TIME.fullmatch(value):
        raise RestoreHeld(f"{what} is not an exact UTC time")
    return value


# ---------- sanitizers: raw Azure JSON in, minimal record out ----------

def sanitize_execution_get(obj):
    """`GET .../jobs/{job}/executions/{name}` (Microsoft.App). Environment and identity are not in it."""
    if type(obj) is not dict:
        raise RestoreHeld("execution GET is not an object")
    p = obj.get("properties")
    t = p.get("template") if isinstance(p, dict) else None
    containers = t.get("containers") if isinstance(t, dict) else None
    if (type(obj.get("id")) is not str or type(obj.get("name")) is not str or type(containers) is not list or
            any(type(c) is not dict or type(c.get("name")) is not str or type(c.get("image")) is not str
                for c in containers)):
        raise RestoreHeld("execution GET lacks id, name or container template")
    return {"source": "arm-execution-get", "id": obj["id"], "name": obj["name"],
            "status": p.get("status"), "startTime": p.get("startTime"), "endTime": p.get("endTime"),
            "containers": [{"name": c["name"], "image": c["image"]} for c in containers],
            "initContainerCount": len(t.get("initContainers") or [])}


def sanitize_execution_list(obj, *, job_id):
    """`GET .../jobs/{job}/executions` page. A nextLink means the history is incomplete."""
    if type(obj) is not dict or type(obj.get("value")) is not list:
        raise RestoreHeld("execution list is not an ARM collection")
    rows = []
    for e in obj["value"]:
        p = e.get("properties") if type(e) is dict else None
        if type(e) is not dict or type(e.get("name")) is not str or not isinstance(p, dict):
            raise RestoreHeld("execution list entry is malformed")
        rows.append({"name": e["name"], "status": p.get("status")})
    return {"source": "arm-execution-list", "jobId": job_id, "complete": not obj.get("nextLink"),
            "executions": rows}


def sanitize_replica_list(obj, *, execution_id):
    """`az containerapp job replica list` (a list) or an ARM collection ({"value": [...]})."""
    items = obj.get("value") if type(obj) is dict else obj
    if type(items) is not list or any(type(r) is not dict or type(r.get("name")) is not str for r in items):
        raise RestoreHeld("replica list is malformed")
    return {"source": "arm-replica-list", "executionId": execution_id, "replicas": [r["name"] for r in items]}


def sanitize_activity_log(events, *, resource_id, from_utc, to_utc):
    """`az monitor activity-log list --resource-id ...` output, reduced to operation, time and status."""
    if type(events) is not list:
        raise RestoreHeld("activity log is not a list")
    out = []
    for e in events:
        op = e.get("operationName") if type(e) is dict else None
        st = e.get("status") if type(e) is dict else None
        op = op.get("value") if type(op) is dict else op
        st = st.get("value") if type(st) is dict else st
        if type(op) is not str or type(e.get("eventTimestamp")) is not str or type(e.get("resourceId")) is not str:
            raise RestoreHeld("activity log entry is malformed")
        out.append({"operationName": op, "eventTimestamp": e["eventTimestamp"], "status": st,
                    "resourceId": e["resourceId"]})
    return {"source": "activity-log", "resourceId": resource_id, "fromUtc": _time(from_utc, "log start"),
            "toUtc": _time(to_utc, "log end"), "events": out}


# ---------- checks on sanitized records ----------

def check_execution_get(raw, *, job, name, utc):
    row = _load(raw)
    if set(row) != {"source", "id", "name", "status", "startTime", "endTime", "containers", "initContainerCount"} \
            or row["source"] != "arm-execution-get":
        raise RestoreHeld("execution record is not a sanitized ARM execution GET")
    if row["id"].lower() != (job.job_id + "/executions/" + name).lower() or row["name"] != name:
        raise RestoreHeld("execution GET is for a different execution")
    if row["status"] != "Succeeded":
        raise RestoreHeld("historical execution did not succeed")
    if row["containers"] != [{"name": job.container, "image": job.image}] or row["initContainerCount"] != 0:
        raise RestoreHeld("historical execution template differs from its approved image or container")
    return utc(_time(row["startTime"], "execution start")), utc(_time(row["endTime"], "execution end"))


def check_execution_list(raw, *, job, name):
    row = _load(raw)
    if set(row) != {"source", "jobId", "complete", "executions"} or row["source"] != "arm-execution-list" or \
            row["jobId"].lower() != job.job_id.lower():
        raise RestoreHeld("execution list is not a sanitized ARM list for this job")
    if row["complete"] is not True:
        raise RestoreHeld("execution history is paginated or incomplete")
    if row["executions"] != [{"name": name, "status": "Succeeded"}]:
        raise RestoreHeld("job history does not contain exactly the one approved execution")


def check_replica_list(raw, *, job, name):
    row = _load(raw)
    if set(row) != {"source", "executionId", "replicas"} or row["source"] != "arm-replica-list" or \
            row["executionId"].lower() != (job.job_id + "/executions/" + name).lower():
        raise RestoreHeld("replica list is not a sanitized ARM list for this execution")
    reps = row["replicas"]
    if len(reps) != 1 or not _NAME.fullmatch(reps[0]) or not reps[0].startswith(name + "-"):
        raise RestoreHeld("historical execution did not have exactly one named replica")
    return reps[0]


def check_activity_window(raw, *, resource_id, cover_from, cover_to, forbidden, utc):
    """Return events in the window; raise if a forbidden operation is in it or the log does not cover it."""
    row = _load(raw)
    if set(row) != {"source", "resourceId", "fromUtc", "toUtc", "events"} or row["source"] != "activity-log" or \
            row["resourceId"].lower() != resource_id.lower():
        raise RestoreHeld("activity log is not a sanitized record for this resource")
    if not utc(row["fromUtc"]) <= cover_from or not cover_to <= utc(row["toUtc"]):
        raise RestoreHeld("activity log does not cover the required window")
    inside = []
    for e in row["events"]:
        if not e["resourceId"].lower().startswith(resource_id.lower()):
            raise RestoreHeld("activity log contains another resource")
        at = utc(_time(e["eventTimestamp"], "activity event"))
        if cover_from <= at <= cover_to:
            if e["operationName"].lower() in forbidden and e["status"] not in ("Failed",):
                raise RestoreHeld(f"control-plane change {e['operationName']} during the protected window")
            inside.append(e)
    return inside


def _functions(source):
    tree = ast.parse(source)
    return {n.name: ast.dump(n, include_attributes=False) for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name in ATTESTING_FUNCTIONS}


def check_runner_chain(code, *, wrapper_sha256, reviewed_reader_source):
    """Retained live runner code: hash chain from the owner wrapper down to the reader.

    The wrapper hash is the approved root. Each script must pin the next by an
    exact literal. The retained reader's attesting functions must equal the
    reviewed reader's. Returns the reader SHA-256.
    """
    need = {"stage3-34-owner-wrapper.py", "stage3-34-stage-and-run.py", "stage3-34-run-once.py",
            "v43_private_arm_readback.py"}
    if type(code) is not dict or set(code) != need or any(type(v) is not bytes for v in code.values()):
        raise RestoreHeld("retained runner code is incomplete")
    sha = {k: hashlib.sha256(v).hexdigest() for k, v in code.items()}
    if sha["stage3-34-owner-wrapper.py"] != wrapper_sha256:
        raise RestoreHeld("owner wrapper is not the approved root")
    links = (("stage3-34-owner-wrapper.py", "stage3-34-stage-and-run.py"),
             ("stage3-34-stage-and-run.py", "stage3-34-run-once.py"),
             ("stage3-34-run-once.py", "v43_private_arm_readback.py"))
    for parent, child in links:
        if (b"'" + sha[child].encode() + b"'") not in code[parent]:
            raise RestoreHeld(f"{parent} does not pin the retained {child}")
    retained = _functions(code["v43_private_arm_readback.py"].decode("utf-8"))
    reviewed = _functions(reviewed_reader_source)
    if set(reviewed) != set(ATTESTING_FUNCTIONS) or retained != reviewed:
        raise RestoreHeld("retained live reader differs from the reviewed reader; independent review required")
    return sha["v43_private_arm_readback.py"]


def check_staged_verified(raw, *, batch, jobs):
    row = _load(raw)
    if set(row) != {"batch", "jobs", "executions", "stopUtc"} or row["batch"] != batch or row["executions"] != 0:
        raise RestoreHeld("pre-start staging verification is not for this batch")
    got = {j.get("id", "").lower(): j for j in row["jobs"] if type(j) is dict}
    if set(got) != {j.job_id.lower() for j in jobs} or len(got) != len(row["jobs"]):
        raise RestoreHeld("pre-start staging verification does not cover exactly the pinned jobs")
    for j in jobs:
        s = got[j.job_id.lower()]
        if set(s) != {"id", "image", "tokenBacked", "executions"} or s["image"] != j.image or \
                s["executions"] != 0 or type(s["tokenBacked"]) is not bool:
            raise RestoreHeld("pre-start staging verification differs from the pinned job")
