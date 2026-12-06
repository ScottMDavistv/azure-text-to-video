"""Readback adapter for an approved exact Container Apps Job execution.

Constructs only read commands. Inject the platform-trusted CLI and ARM GET
transport on the coordinator. This module never launches a job or auto-falls
back to latest, never installs tools, and never accepts operator log uploads.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re

from v43_private_envelope import _ENV_PUBLIC, decode_envelope
from v43_private_entrypoint import PROBE_COMMAND
from v43_private_collect import _MAX_EVIDENCE_AGE, _at, _index, _now
from v43_private_named import NamedReadback, _run_ids, named_log_args, verify_named_receipts
from v43_restore_gate import RestoreHeld, _object

_APP_VERSION = "2025-01-01"
_ID_VERSION = "2023-01-31"
_REGISTRY_VERSION = "2025-11-01"


def _time_from_arm(raw):
    if (not isinstance(raw, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,7})?(?:Z|\+00:00)", raw)):
        raise RestoreHeld("ARM execution time is not UTC")
    try:
        return datetime.fromisoformat(raw.removesuffix("Z") + ("+00:00" if raw.endswith("Z") else ""))
    except ValueError:
        raise RestoreHeld("invalid ARM execution time") from None


def replica_list_args(run):
    _run_ids(run)
    parts = run.job.job_id.split("/")
    if len(parts) != 9:
        raise RestoreHeld("exact job resource ID required")
    return ("containerapp", "job", "replica", "list", "--subscription", parts[2],
            "--resource-group", parts[4], "--name", parts[8],
            "--execution", run.execution, "--output", "json", "--only-show-errors")


def get_args(resource_id, api_version):
    """Trusted adapter passes only IDs assembled from approved runner pins."""
    if (type(resource_id) is not str or len(resource_id) > 1024 or
            not re.fullmatch(r"/subscriptions/[a-fA-F0-9-]{36}(?:/[a-zA-Z0-9_.()-]+)+", resource_id) or
            api_version not in {_APP_VERSION, _ID_VERSION, _REGISTRY_VERSION}):
        raise RestoreHeld("ARM target or API version outside read scope")
    return ("rest", "--method", "get", "--subscription", resource_id.split("/")[2],
            "--url", "https://management.azure.com" + resource_id + "?api-version=" + api_version,
            "--output", "json", "--only-show-errors")


def _properties(obj):
    if not isinstance(obj, dict) or not isinstance(obj.get("properties"), dict):
        raise RestoreHeld("ARM resource properties missing")
    return obj["properties"]


def _id(actual, expected):
    return type(actual) is str and actual.casefold() == expected.casefold()


def _require_id(obj, expected):
    if not isinstance(obj, dict) or not _id(obj.get("id"), expected):
        raise RestoreHeld("ARM returned a different resource")


def _container(template, job, tenant, api_principal, package_hash, plan_hash, wave_hash):
    if (not isinstance(template, dict) or template.get("initContainers") not in (None, []) or
            not isinstance(template.get("containers"), list) or len(template["containers"]) != 1):
        raise RestoreHeld("runner template is not a single exact container")
    container = template["containers"][0]
    if (not isinstance(container, dict) or container.get("name") != job.container or
            container.get("image") != job.image or container.get("command") != list(PROBE_COMMAND) or
            container.get("args") not in (None, []) or container.get("volumeMounts") not in (None, [])):
        raise RestoreHeld("runner image, entrypoint or mount drifted")
    env = container.get("env")
    if (not isinstance(env, list) or len(env) != len(_ENV_PUBLIC) or
            any(not isinstance(e, dict) or set(e) != {"name", "value"} or type(e["name"]) is not str for e in env)):
        raise RestoreHeld("runtime hash environment not pinned or unexpected runtime inputs")
    actual = {e["name"]: e["value"] for e in env}
    if set(actual) != _ENV_PUBLIC:
        raise RestoreHeld("runtime environment drifted")
    values, _, scheduled = decode_envelope(actual)
    if (values["V43_CAPTURE_PACKAGE_SHA256"] != package_hash or values["V43_PRIVATE_PLAN_SHA256"] != plan_hash or
            values["V43_WAVE_SCHEDULE_SHA256"] != wave_hash or values["V43_CAPTURE_JOB_ID"] != job.job_id or
            values["V43_CAPTURE_TENANT_ID"] != tenant or values["V43_API_PRINCIPAL_ID"] != api_principal or
            scheduled.count(job) != 1):
        raise RestoreHeld("actual launch envelope differed from its approved capture pins")



@dataclass(frozen=True, slots=True)
class StartAnchor:
    """Original durable response binding, captured by the approved launcher."""
    job_id: str
    execution_id: str
    plan_sha256: str
    schedule_sha256: str
    sent_at: datetime
    acknowledged_at: datetime


@dataclass(frozen=True, slots=True)
class RegistryStart:
    registry_id: str
    host: str
    mode: str
    arm_audience: bool
    plan_sha256: str
    schedule_sha256: str
    observed_at: datetime


def _registry_plan_policy(index):
    policies = {(row["host"], row["authorizationMode"])
                for k, row in index.items() if k[0] == "acr" and k[3] == "inside"}
    if len(policies) != 1:
        raise RestoreHeld("exact registry host and authorization mode are ambiguous")
    return next(iter(policies))


def _match_registry_start(start, *, registry_id, host, mode, plan_sha, schedule_sha, opened, now):
    if (not isinstance(start, RegistryStart) or start.registry_id != registry_id or
            (start.host, start.mode, start.arm_audience) != (host, mode, True) or
            start.arm_audience is not True or start.plan_sha256 != plan_sha or start.schedule_sha256 != schedule_sha or
            not isinstance(start.observed_at, datetime) or start.observed_at.utcoffset() != timedelta(0) or
            not opened < start.observed_at <= now):
        raise RestoreHeld("original registry authorization readback missing or mismatched")


def _execution_history(raw, job_id, checked_at):
    """Reject incomplete history; never discard older executions for fresh job IDs."""
    if (not isinstance(raw, dict) or raw.get("nextLink") not in ("", None) or
            type(raw.get("value")) is not list or len(raw["value"]) > 1000):
        raise RestoreHeld("execution history is incomplete or paginated")
    history = []
    seen = set()
    for item in raw["value"]:
        props = _properties(item)
        name = item.get("name")
        if (type(name) is not str or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,127}", name) or
                not name.startswith(job_id.rsplit("/", 1)[-1] + "-") or name in seen):
            raise RestoreHeld("execution history includes invalid or duplicate entries")
        seen.add(name)
        _require_id(item, job_id + "/executions/" + name)
        started = _time_from_arm(props.get("startTime"))
        ended = _time_from_arm(props["endTime"]) if props.get("endTime") is not None else None
        if (started > checked_at or
                (ended is not None and not started <= ended <= checked_at)):
            raise RestoreHeld("execution history is not temporally consistent")
        history.append((name, started, ended, props.get("status")))
    return history


def _exact_execution_census(raw, job_id, checked_at):
    history = _execution_history(raw, job_id, checked_at)
    if len(history) != 1:
        raise RestoreHeld("complete job history must contain exactly one execution")
    return history[0]


def _verify_job_definition(j, *, expected_tenant_id, api_principal_id, plan_sha256, schedule_sha256, json_call):
    """Shared authoritative readback of the exact staged job before or after start."""
    job = json_call(get_args(j.job_id, _APP_VERSION))
    _require_id(job, j.job_id)
    prop = _properties(job)
    identity = job.get("identity")
    attachments = identity.get("userAssignedIdentities") if isinstance(identity, dict) else None
    if (prop.get("provisioningState") != "Succeeded" or not _id(prop.get("environmentId"), j.environment_id) or
            not isinstance(attachments, dict) or len(attachments) != 1 or identity.get("type") != "UserAssigned"):
        raise RestoreHeld("runner job environment or identity attachment is not exact")
    k, attached = next(iter(attachments.items()))
    if (not _id(k, j.identity_resource_id) or not isinstance(attached, dict) or
            attached.get("principalId") != j.principal_id or attached.get("clientId") != j.client_id):
        raise RestoreHeld("actual attached identity did not match")
    config = prop.get("configuration")
    manual = config.get("manualTriggerConfig") if isinstance(config, dict) else None
    if (not isinstance(manual, dict) or config.get("triggerType") != "Manual" or
            type(config.get("replicaRetryLimit")) is not int or config["replicaRetryLimit"] != 0 or
            config.get("replicaTimeout") != j.replica_timeout_seconds or
            any(type(manual.get(field)) is not int or manual[field] != 1 for field in
                ("parallelism", "replicaCompletionCount"))):
        raise RestoreHeld("runner is not manual, one-replica, zero-retry, and bounded")
    _container(prop.get("template"), j, expected_tenant_id, api_principal_id, j.package_sha256, plan_sha256, schedule_sha256)

    env = json_call(get_args(j.environment_id, _APP_VERSION))
    _require_id(env, j.environment_id)
    env_prop = _properties(env)
    vnet = env_prop.get("vnetConfiguration")
    if (env_prop.get("provisioningState") != "Succeeded" or not isinstance(vnet, dict) or
            not _id(vnet.get("infrastructureSubnetId"), j.subnet_id)):
        raise RestoreHeld("actual environment subnet did not match")

    managed = json_call(get_args(j.identity_resource_id, _ID_VERSION))
    _require_id(managed, j.identity_resource_id)
    managed_prop = _properties(managed)
    if (managed_prop.get("tenantId") != expected_tenant_id or managed_prop.get("clientId") != j.client_id or
            managed_prop.get("principalId") != j.principal_id):
        raise RestoreHeld("managed identity resource readback did not match")



def make_named_reader(*, expected_tenant_id, api_principal_id, plan_sha256, schedule_sha256,
                      window_open_at, stop_at, read_original_start, call_json, call_text,
                      clock=lambda: datetime.now(timezone.utc)):
    """Return exact named reader, using only independently obtained ARM/CLI facts.

    No installation and no shell; call_json and call_text execute their argv
    with an approved, pinned Azure CLI/extension and the correct tenant. The
    process wrapper must bound time and disable dynamic extension installation.
    VNet isolation itself needs separately verified topology readback.
    read_original_start reads the immutable first direct start response from
    the approved launcher journal; it must never derive it from current history.
    """
    if (not isinstance(expected_tenant_id, str) or not re.fullmatch(r"[a-f0-9-]{36}", expected_tenant_id) or
            (not isinstance(api_principal_id, str) or not re.fullmatch(r"[a-f0-9-]{36}", api_principal_id)) or
            any(not isinstance(v, str) or not re.fullmatch(r"[a-f0-9]{64}", v) for v in (plan_sha256, schedule_sha256)) or
            not isinstance(stop_at, datetime) or stop_at.utcoffset() != timedelta(0) or
            not isinstance(window_open_at, datetime) or window_open_at.utcoffset() != timedelta(0) or
            window_open_at >= stop_at):
        raise RestoreHeld("invalid reader release pins")

    def guard():
        now = clock()
        if not isinstance(now, datetime) or now.utcoffset() != timedelta(0) or not window_open_at <= now < stop_at:
            raise RestoreHeld("ARM readback deadline reached")
        return now

    def json_call(args):
        guard()
        data = call_json(args, stop_at)
        guard()
        return data

    def read(run):
        _run_ids(run)
        j = run.job
        now = guard()
        original = read_original_start(j.job_id)
        exec_id = j.job_id + "/executions/" + run.execution
        if (not isinstance(original, StartAnchor) or not _id(original.job_id, j.job_id) or
                not _id(original.execution_id, exec_id) or original.plan_sha256 != plan_sha256 or
                original.schedule_sha256 != schedule_sha256 or
                any(not isinstance(t, datetime) or t.utcoffset() != timedelta(0)
                    for t in (original.sent_at, original.acknowledged_at)) or
                not window_open_at <= original.sent_at <= original.acknowledged_at <= now):
            raise RestoreHeld("execution is not the original approved start acknowledgment")
        census_args = get_args(j.job_id + "/executions", _APP_VERSION)
        first = _exact_execution_census(json_call(census_args), j.job_id, guard())
        if first[0] != run.execution or first[1] < original.sent_at:
            raise RestoreHeld("execution does not match the original window start")
        _verify_job_definition(j, expected_tenant_id=expected_tenant_id, api_principal_id=api_principal_id,
                               plan_sha256=plan_sha256, schedule_sha256=schedule_sha256, json_call=json_call)

        exe = json_call(get_args(exec_id, _APP_VERSION))
        _require_id(exe, exec_id)
        e = _properties(exe)
        if exe.get("name") != run.execution or e.get("status") != "Succeeded":
            raise RestoreHeld("exact execution has not succeeded")
        _container(e.get("template"), j, expected_tenant_id, api_principal_id, j.package_sha256, plan_sha256, schedule_sha256)
        started = _time_from_arm(e.get("startTime"))
        ended = _time_from_arm(e.get("endTime"))
        if (first != (run.execution, started, ended, "Succeeded") or
                ended < started or ended - started > timedelta(seconds=j.replica_timeout_seconds)):
            raise RestoreHeld("actual execution exceeded its bound")

        replicas = json_call(replica_list_args(run))
        if (type(replicas) is not list or len(replicas) != 1 or not isinstance(replicas[0], dict) or
                replicas[0].get("name") != run.replica):
            raise RestoreHeld("exact execution did not have its one named replica")
        # The definition requires exactly one successful replica, zero retries,
        # and the execution succeeded with exactly this replica. No newest fallback.
        guard()
        stdout = call_text(named_log_args(run), stop_at)
        guard()
        if _exact_execution_census(json_call(census_args), j.job_id, guard()) != first:
            raise RestoreHeld("named execution history changed during readback")
        return NamedReadback(j.job_id, j.environment_id, j.subnet_id, j.container,
                             j.image, j.package_sha256, j.identity_resource_id, j.client_id,
                             j.principal_id, run.execution, run.replica, True, True,
                             started, ended, stdout)
    return read


def make_registry_reader(*, registry_id, approved_host, stop_at, call_json,
                         clock=lambda: datetime.now(timezone.utc)):
    """Bound read-only ARM registry GET, by the coordinator, never a data identity."""
    if (type(registry_id) is not str or not re.fullmatch(
            r"/subscriptions/[a-f0-9-]{36}/resourcegroups/[a-z0-9_.()-]+/providers/"
            r"microsoft\.containerregistry/registries/[a-z0-9]{5,50}", registry_id.lower()) or
            type(approved_host) is not str or approved_host != registry_id.rsplit("/", 1)[-1].lower()+".azurecr.io"
            or not isinstance(stop_at, datetime) or stop_at.utcoffset() != timedelta(0)):
        raise RestoreHeld("registry authorization readback outside exact resource scope")
    def read(host):
        now = clock()
        if host != approved_host or not isinstance(now, datetime) or now.utcoffset() != timedelta(0) or now >= stop_at:
            raise RestoreHeld("registry authorization readback outside approved target or time")
        arm = call_json(get_args(registry_id, _REGISTRY_VERSION), stop_at)
        now = clock()
        if not isinstance(now, datetime) or now.utcoffset() != timedelta(0) or now >= stop_at:
            raise RestoreHeld("registry authorization read returned after cutoff")
        _require_id(arm, registry_id)
        p = _properties(arm)
        policies = p.get("policies")
        auth = policies.get("azureADAuthenticationAsArmPolicy") if isinstance(policies, dict) else None
        wire_role = p.get("roleAssignmentMode")
        mode = {"LegacyRegistryPermissions": "rbac", "AbacRepositoryPermissions": "rbac-abac"}.get(wire_role) if type(wire_role) is str else None
        if (p.get("provisioningState") != "Succeeded" or p.get("loginServer") != approved_host or
                mode is None or not isinstance(auth, dict) or auth.get("status") != "enabled"):
            raise RestoreHeld("registry role mode or ARM audience is unverified")
        return mode, True
    return read

def verify_named_batch(plan_raw, *, approved_plan_sha256, jobs, approved_schedule_sha256, runs,
                       api_principal_id, read_named, registry_id, read_registry_start, call_json,
                       clock=lambda: datetime.now(timezone.utc)):
    """Outer, coordinator-only gate before releasing the result of the whole batch."""
    index, opened, stop = _index(plan_raw, approved_plan_sha256, api_principal_id)
    host, mode = _registry_plan_policy(index)
    registry_readback = make_registry_reader(registry_id=registry_id, approved_host=host,
                                              stop_at=stop, call_json=call_json, clock=clock)
    initial = read_registry_start()
    _match_registry_start(initial, registry_id=registry_id, host=host, mode=mode,
                          plan_sha=approved_plan_sha256, schedule_sha=approved_schedule_sha256,
                          opened=opened, now=_now(clock))
    verified_runs = {}

    def read_and_record(run):
        observed = read_named(run)
        if (not isinstance(observed, NamedReadback) or not isinstance(observed.started_at, datetime) or
                observed.started_at.utcoffset() != timedelta(0) or observed.started_at < initial.observed_at):
            raise RestoreHeld("runner started before opening registry readback")
        verified_runs[run] = observed
        return observed

    def closing_registry(observed_host):
        policy = registry_readback(observed_host)
        if policy != (initial.mode, initial.arm_audience):
            raise RestoreHeld("registry authorization changed during the batch")
        return policy

    evidence, result = verify_named_receipts(
        plan_raw, approved_plan_sha256=approved_plan_sha256, jobs=jobs,
        approved_schedule_sha256=approved_schedule_sha256, runs=runs,
        api_principal_id=api_principal_id, read_named=read_and_record,
        read_registry_authorization=closing_registry, clock=clock)

    def guard():
        now = _now(clock)
        if not opened < now < stop:
            raise RestoreHeld("final batch verification passed the cutoff")
        return now

    for run in runs:
        guard()
        obs = verified_runs[run]
        job_id = run.job.job_id
        expected = (run.execution, obs.started_at, obs.finished_at, "Succeeded")
        reply = call_json(get_args(job_id + "/executions", _APP_VERSION), stop)
        if _exact_execution_census(reply, job_id, guard()) != expected:
            raise RestoreHeld("final batch execution history changed")

    oldest = min(_at(row["atUtc"]) for row in _object(evidence)["operations"])
    if guard() - oldest > _MAX_EVIDENCE_AGE:
        raise RestoreHeld("final batch evidence became stale")
    return evidence, result
