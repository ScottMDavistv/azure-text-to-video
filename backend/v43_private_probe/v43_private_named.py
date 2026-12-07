"""Offline contract for joining exact named Azure runner receipts.

This module does not start an execution, read Azure logs, or make network calls.
The control-plane reader must wrap named Azure calls in trusted reviewed code,
never pass an operator-fed receipt or a generic logging stream as readback.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import hashlib
import re
from typing import Callable

from v43_private_collect import (
    _BOUND, _KEY, _MAX_EVIDENCE_AGE, _at, _capture_row, _dict_bytes, _index, _ip,
    _key, _now, _stamp, add_registry_authorization,
)
from v43_private_paths import REQUIRED, verify_private_paths, validate_table_error_evidence
from v43_restore_gate import RestoreHeld, _object

_MARKER = "V43_PRIVATE_RECEIPT "
_JOB = re.compile(r"/subscriptions/[0-9a-f-]{36}/resourcegroups/[a-z0-9_.()-]+/providers/microsoft\.app/jobs/[a-z0-9-]+")
_ENV = re.compile(r"/subscriptions/[0-9a-f-]{36}/resourcegroups/[a-z0-9_.()-]+/providers/microsoft\.app/managedenvironments/[a-z0-9-]+")
_IMAGE = re.compile(r"[a-z0-9][a-z0-9.-]+/[a-z0-9][a-z0-9/_.-]*@sha256:[a-f0-9]{64}")
_SHA = re.compile(r"[a-f0-9]{64}")
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,127}")
_GUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
_SEED = {("blob", "worker", "write"), ("table", "api", "write"),
         ("table", "worker", "write"), ("queue", "api", "send")}
_PHASES = {"seed": 0, "inside": 1, "wrong-identity": 2, "outside": 3}
_WORKLOADS = frozenset(("api", "worker"))


def _phase(key):
    if key[3] != "inside":
        return key[3]
    return "seed" if key[:3] in _SEED else "inside"


@dataclass(frozen=True, slots=True)
class JobPin:
    """Independent release pin. The execution ID is read only after a named start."""
    job_id: str
    environment_id: str
    subnet_id: str
    source_id: str
    container: str
    image: str
    package_sha256: str
    identity_resource_id: str
    client_id: str
    principal_id: str
    phase: str
    replica_timeout_seconds: int
    keys: tuple[tuple[str, str, str, str], ...]


@dataclass(frozen=True, slots=True)
class NamedRun:
    """From the explicit start acknowledgment (not the most recent execution)."""
    job: JobPin
    execution: str
    replica: str | None


@dataclass(frozen=True, slots=True)
class NamedReadback:
    """Observed ARM job/execution/replica, exact identity and exact named stdout.

    The wrapper must assemble this from independent Azure endpoints, not copy
    expected values into it. `package_sha256` is independently bound by the
    approved immutable image and the separately verified package hash at launch.
    """
    job_id: str
    environment_id: str
    subnet_id: str
    container: str
    image: str
    package_sha256: str
    identity_resource_id: str
    client_id: str
    principal_id: str
    execution: str
    replica: str
    execution_succeeded: bool
    replica_succeeded: bool
    started_at: datetime
    finished_at: datetime
    stdout: str


def _validate_pin(pin, index):
    if (not isinstance(pin, JobPin) or not all(isinstance(value, str) for value in (
        pin.job_id, pin.environment_id, pin.subnet_id, pin.source_id, pin.container,
        pin.image, pin.package_sha256, pin.identity_resource_id, pin.client_id,
        pin.principal_id, pin.phase
    )) or not _JOB.fullmatch(pin.job_id.lower()) or not _ENV.fullmatch(pin.environment_id.lower()) or
            not _NAME.fullmatch(pin.container) or not _SHA.fullmatch(pin.package_sha256) or
            not _IMAGE.fullmatch(pin.image) or not _GUID.fullmatch(pin.client_id) or
            not _GUID.fullmatch(pin.principal_id) or pin.phase not in _PHASES or
            type(pin.replica_timeout_seconds) is not int or not 10 <= pin.replica_timeout_seconds <= 110 or
            not re.fullmatch(r"/subscriptions/[0-9a-f-]{36}/resourcegroups/[a-z0-9_.()-]+/"
                             r"providers/microsoft\.network/virtualnetworks/[a-z0-9-]+/subnets/[a-z0-9-]+",
                             pin.subnet_id.lower()) or
            not re.fullmatch(r"/subscriptions/[0-9a-f-]{36}/resourcegroups/[a-z0-9_.()-]+/"
                             r"providers/microsoft\.managedidentity/userassignedidentities/[a-z0-9-]+",
                             pin.identity_resource_id.lower()) or
            type(pin.keys) is not tuple or not 1 <= len(pin.keys) <= 12 or
            any(type(k) is not tuple or len(k) != 4 or any(type(x) is not str for x in k) or
                k not in index or _phase(k) != pin.phase for k in pin.keys) or len(set(pin.keys)) != len(pin.keys)):
        raise RestoreHeld("invalid exact named runner pin")
    sub = pin.job_id.lower().split("/")[2]
    if any(p.lower().split("/")[2] != sub for p in (pin.environment_id, pin.subnet_id, pin.identity_resource_id)):
        raise RestoreHeld("runner scope crosses subscriptions")
    if any((index[k]["principalId"], index[k]["sourceId"]) != (pin.principal_id, pin.source_id) for k in pin.keys):
        raise RestoreHeld("runner principal or source does not own the assigned cases")


def schedule_sha256(jobs):
    return hashlib.sha256(_dict_bytes([asdict(j) for j in jobs])).hexdigest()


def _workload_images(index):
    # The already-approved plan pins which release manifests ACR must serve,
    # independently of the runner schedule and its log claims.
    images = {}
    for role in _WORKLOADS:
        row = index[("acr", role, "pull-pinned-image", "inside")]
        repo = row["fixtureId"]
        ref = f'{row["host"]}/{repo}@{row["imageDigest"]}'
        if not _IMAGE.fullmatch(ref) or not re.fullmatch(rf"v43/[a-z0-9]+/{role}", repo):
            raise RestoreHeld("approved plan lacks a valid release workload image")
        images[role] = ref
    return images


def _schedule(jobs, index, expected):
    if not isinstance(jobs, (list, tuple)) or not jobs or len(jobs) > len(REQUIRED):
        raise RestoreHeld("expected one approved runner schedule")
    for job in jobs:
        _validate_pin(job, index)
    if schedule_sha256(jobs) != expected:
        raise RestoreHeld("named runner schedule drifted")
    images = _workload_images(index)
    for job in jobs:
        execution_images = {images[k[1]] for k in job.keys if k[3] == "inside" and k[1] in images}
        if execution_images and execution_images != {job.image}:
            raise RestoreHeld("positive runner must use the exact approved workload image")
    all_keys = [k for j in jobs for k in j.keys]
    if len(all_keys) != len(REQUIRED) or set(all_keys) != REQUIRED:
        raise RestoreHeld("schedule does not assign every required case exactly once")
    if len({j.job_id.lower() for j in jobs}) != len(jobs):
        raise RestoreHeld("one manually started job definition per runner slot is required")
    by_source = {}
    for job in jobs:
        binding = job.environment_id.lower(), job.subnet_id.lower()
        prior = by_source.setdefault(job.source_id, binding)
        if prior != binding:
            raise RestoreHeld("one approved source must map to one network placement")
    inside = {by_source[j.source_id] for j in jobs if j.phase != "outside"}
    outside = {by_source[j.source_id] for j in jobs if j.phase == "outside"}
    if (not inside or not outside or {x[0] for x in inside} & {x[0] for x in outside} or
            {x[1].rsplit("/subnets/",1)[0] for x in inside} & {x[1].rsplit("/subnets/",1)[0] for x in outside}):
        raise RestoreHeld("outside source must be in a distinct environment and VNet")
    return tuple(jobs)


def validate_named_schedule(plan_raw, *, approved_plan_sha256, jobs, approved_schedule_sha256, api_principal_id):
    """Pure gate required before any launcher dispatch; no Azure calls."""
    index, _, _ = _index(plan_raw, approved_plan_sha256, api_principal_id)
    return _schedule(jobs, index, approved_schedule_sha256)


def _time_ok(value):
    return isinstance(value, datetime) and value.utcoffset() == timedelta(0)


def _run_ids(run, *, require_replica=True):
    if (not isinstance(run, NamedRun) or not isinstance(run.job, JobPin) or
            type(run.execution) is not str or not _NAME.fullmatch(run.execution) or
            not run.execution.startswith(run.job.job_id.rsplit("/", 1)[-1] + "-") or
            ((require_replica or run.replica is not None) and
             (type(run.replica) is not str or not _NAME.fullmatch(run.replica) or
              not run.replica.startswith(run.execution + "-")))):
        raise RestoreHeld("execution and replica do not bind to the pinned job")


def named_log_args(run):
    """Exact read-only CLI argv, no implicit/latest selectors or shell."""
    _run_ids(run)
    parts = run.job.job_id.split("/")
    if not _JOB.fullmatch(run.job.job_id.lower()) or not _NAME.fullmatch(run.job.container):
        raise RestoreHeld("invalid named Azure log target")
    return ("containerapp", "job", "logs", "show",
            "--subscription", parts[2], "--resource-group", parts[4],
            "--name", parts[-1], "--execution", run.execution, "--replica", run.replica,
            "--container", run.job.container, "--format", "text", "--tail", "30",
            "--only-show-errors")


def _record(run, plan_sha, schedule_sha, rows):
    return {"schema": "v43.private.named/1", "jobId": run.job.job_id,
            "environmentId": run.job.environment_id, "subnetId": run.job.subnet_id,
            "sourceId": run.job.source_id, "principalId": run.job.principal_id,
            "execution": run.execution, "container": run.job.container,
            "image": run.job.image, "packageSha256": run.job.package_sha256,
            "planSha256": plan_sha, "scheduleSha256": schedule_sha, "operations": rows}


def capture_named_receipt(
    plan_raw, *, approved_plan_sha256, jobs, approved_schedule_sha256, run,
    api_principal_id, observe, attest_local_execution, clock, on_probe_failure=None,
):
    """Inside the launched runner. Output only a bounded sanitized log line."""
    index, staged, stop = _index(plan_raw, approved_plan_sha256, api_principal_id)
    pins = _schedule(jobs, index, approved_schedule_sha256)
    _run_ids(run, require_replica=False)
    if run.job not in pins or attest_local_execution(run) is not True:
        raise RestoreHeld("local runtime has not been independently bound")
    previous = _now(clock)
    if not staged < previous < stop:
        raise RestoreHeld("named runner outside the approved window")
    rows = []
    for key in run.job.keys:
        try:
            row, previous = _capture_row(index, key, staged, stop, previous, observe, clock)
        except Exception as exc:
            if on_probe_failure is not None:
                on_probe_failure(key, exc)
            raise
        rows.append(row)
    receipt = _dict_bytes(_record(run, approved_plan_sha256, approved_schedule_sha256, rows))
    if len(receipt) > 24_000:
        raise RestoreHeld("runner receipt exceeds the log size limit")
    return _MARKER + receipt.decode("ascii")


def _extract(stdout):
    if not isinstance(stdout, str) or len(stdout) > 96_000:
        raise RestoreHeld("named stdout missing or over the evidence limit")
    receipts = []
    for line in stdout.splitlines():
        if _MARKER not in line:
            continue
        prefix, raw = line.split(_MARKER, 1)
        prefix = prefix.strip()
        if prefix.endswith("stdout F"):
            prefix = prefix.removesuffix("stdout F").strip()
        if prefix:
            # Console log time is not evidence time. It only validates framing.
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+(?:Z|\+00:00)", prefix):
                raise RestoreHeld("unrecognized named stdout framing")
        receipts.append(_object(raw.encode()))
    if len(receipts) != 1:
        raise RestoreHeld("expected one receipt in the exact log stream")
    return receipts[0]


def _sanitize(row, key, plan):
    """Do not persist any field the release checker does not need."""
    fields = set(_KEY) | set(_BOUND) | {"atUtc", "status", "bearerPrincipalVerified", "resolvedIp", "peerIp"}
    dep, _, _, route = key
    if dep == "vault":
        fields.add("requestedVersionId")
        if route == "inside":
            fields.add("versionId")
    if dep == "acr":
        fields.add("imageDigest")
        if route == "inside":
            fields.update({"dataEndpoints", "layerTransfer"})
    if route != "inside":
        fields.update({"code", "denialReasonCode"})
        if dep == "table" and "tableDenial" in row:
            fields.add("tableDenial")
            validate_table_error_evidence(row["tableDenial"], accepted_code=row.get("code", ""))
    if set(row) != fields or any(row[k] != plan[k] for k in _BOUND):
        raise RestoreHeld("receipt included unexpected fields or mismatched case provenance")
    for k in fields - {"bearerPrincipalVerified", "status", "armAudienceEnabled", "dataEndpoints", "layerTransfer", "tableDenial"}:
        if type(row[k]) is not str or not row[k].isascii() or len(row[k]) > 768 or any(not " " < c < "\x7f" for c in row[k]):
            raise RestoreHeld("invalid field in named evidence")
    for k in fields & {"bearerPrincipalVerified", "armAudienceEnabled"}:
        if row[k] is not True:
            raise RestoreHeld("missing verified identity or registry audience")
    if type(row["status"]) is not int or not 100 <= row["status"] <= 599:
        raise RestoreHeld("invalid HTTP status in named evidence")
    if fields & {"dataEndpoints"}:
        endpoints = row["dataEndpoints"]
        layer = row["layerTransfer"]
        if (type(endpoints) is not dict or set(endpoints) != set(plan["dataEndpoints"]) or
                type(layer) is not dict or set(layer) != {"host", "layerDigest", "bytesTransferred", "atUtc"} or
                type(layer["host"]) is not str or layer["host"] not in endpoints or
                layer["layerDigest"] != plan["sampleLayerDigest"] or
                type(layer["bytesTransferred"]) is not int or not 1 <= layer["bytesTransferred"] <= 16_777_216):
            raise RestoreHeld("ACR layer or data endpoint receipt is not pinned")
        for name, entry in endpoints.items():
            if (type(entry) is not dict or set(entry) != {"resolvedIp", "peerIp", "atUtc"} or
                    entry["resolvedIp"] != plan["dataEndpoints"][name] or entry["peerIp"] != entry["resolvedIp"]):
                raise RestoreHeld("ACR data proof did not use the pinned private route")
            _at(entry["atUtc"])
        _at(layer["atUtc"])
    if not (_ip(row["peerIp"]) and _ip(row["resolvedIp"])):
        raise RestoreHeld("invalid named DNS evidence")
    return row


def verify_named_receipts(
    plan_raw, *, approved_plan_sha256, jobs, approved_schedule_sha256, runs,
    api_principal_id, read_named: Callable[[NamedRun], NamedReadback], read_registry_authorization, clock,
):
    """Trusted coordinator reads and joins the exact named sources, never uploads artifacts."""
    index, staged, stop = _index(plan_raw, approved_plan_sha256, api_principal_id)
    pins = _schedule(jobs, index, approved_schedule_sha256)
    if not isinstance(runs, (tuple, list)) or len(runs) != len(pins):
        raise RestoreHeld("not every pinned runner has a named result")
    for run in runs:
        _run_ids(run)
    if len({r.job for r in runs}) != len(pins) or set(r.job for r in runs) != set(pins):
        raise RestoreHeld("duplicate, unexpected or missing named runner")
    rows = []
    ranges = {k: [] for k in _PHASES}
    for run in runs:
        if not staged < _now(clock) < stop:
            raise RestoreHeld("readback outside the approved window")
        try:
            observed = read_named(run)
        except Exception:
            raise RestoreHeld("named control-plane readback failed") from None
        j = run.job
        fields = ("job_id", "environment_id", "subnet_id", "container", "image",
                  "package_sha256", "identity_resource_id", "client_id", "principal_id")
        if (not isinstance(observed, NamedReadback) or
                any(getattr(j, f) != getattr(observed, f) for f in fields) or
                observed.execution != run.execution or observed.replica != run.replica or
                observed.execution_succeeded is not True or observed.replica_succeeded is not True or
                not _time_ok(observed.started_at) or not _time_ok(observed.finished_at) or
                not staged < observed.started_at <= observed.finished_at <= _now(clock) < stop or
                observed.finished_at - observed.started_at > timedelta(seconds=j.replica_timeout_seconds)):
            raise RestoreHeld("actual named execution metadata does not match its launch pins")
        record = _extract(observed.stdout)
        captured = record.get("operations")
        if (not isinstance(captured, list) or record != _record(
                run, approved_plan_sha256, approved_schedule_sha256, captured) or
                len(captured) != len(j.keys)):
            raise RestoreHeld("receipt is not bound to the exact runner, scope and schedule")
        for key, row in zip(j.keys, captured):
            if _key(row) != key:
                raise RestoreHeld("named runner returned the wrong case")
            row = _sanitize(row, key, index[key])
            t = _at(row["atUtc"])
            if not observed.started_at <= t <= observed.finished_at:
                raise RestoreHeld("operation outside its named execution time")
            rows.append(row)
        ranges[j.phase].append((observed.started_at, observed.finished_at))
    previous_end = staged
    for phase in sorted(_PHASES, key=_PHASES.get):
        if not ranges[phase] or min(t[0] for t in ranges[phase]) < previous_end:
            raise RestoreHeld("named runner waves overlapped or executed out of order")
        previous_end = max(t[1] for t in ranges[phase])
    add_registry_authorization(rows, index, read_registry_authorization)
    now = _now(clock)
    oldest = min(_at(row["atUtc"]) for row in rows)
    if now >= stop or now - oldest > _MAX_EVIDENCE_AGE:
        raise RestoreHeld("named matrix is stale or past cutoff")
    evidence = _dict_bytes({"planSha256": approved_plan_sha256, "observedAtUtc": _stamp(now),
                            "operations": sorted(rows, key=_key)})
    verified = verify_private_paths(plan_raw, evidence, now=now, api_principal_id=api_principal_id)
    return evidence, verified
