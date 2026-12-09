"""Coordinator start contract. No credentials, CLI, network transport, or live entry point."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from uuid import uuid4

from v43_private_arm_readback import (RegistryStart, StartAnchor, _APP_VERSION, _execution_history,
    _id, _match_registry_start, _registry_plan_policy, _time_from_arm, _verify_job_definition,
    get_args, make_registry_reader)
from v43_private_collect import _index
from v43_private_delayed_ack import DirectReply, resolve_delayed_start
from v43_private_named import JobPin, _PHASES, _schedule
from v43_restore_gate import RestoreHeld, _object

_ACK_KEYS = {"job_id", "execution_id", "plan_sha256", "schedule_sha256", "sent_at", "acknowledged_at"}
_HEX = re.compile(r"[0-9a-f]{64}")
_EXEC = re.compile(r"[a-z0-9][a-z0-9-]{0,127}")


@dataclass(frozen=True, slots=True)
class LaunchPermit:
    """Copy from the verified operator approval; never construct from runner logs."""
    plan_sha256: str
    schedule_sha256: str
    job_id: str
    tenant_id: str
    not_after: datetime
    journal_identity: tuple[int, int]
    registry_id: str
    region: str = "eastus"


@dataclass(frozen=True, slots=True)
class Preflight:
    """Trusted readback: exact job including template/identity, network, no prior run."""
    job: JobPin
    tenant_id: str
    observed_at: datetime


def _encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def _utc(value):
    return isinstance(value, datetime) and value.utcoffset() == timedelta(0)


def _execution(value, job_id, name=None):
    if not isinstance(value, str) or "/" not in value:
        raise RestoreHeld("start acknowledgment lacks the exact execution ID")
    leaf = value.rsplit("/", 1)[-1]
    if (not _EXEC.fullmatch(leaf) or not leaf.startswith(job_id.rsplit("/", 1)[-1] + "-") or
            not _id(value, job_id + "/executions/" + leaf) or (name is not None and leaf != name)):
        raise RestoreHeld("start response is not bound to the exact job execution")
    return job_id + "/executions/" + leaf


class LaunchJournal:
    """Use an owner-only (0700) directory on a durable local filesystem, not a share.

    The trusted coordinator pins the directory for the window. The job ID
    is the lock key, independent of any version of the plan/schedule.
    """

    def __init__(self, root: Path):
        if not root.is_absolute():
            raise RestoreHeld("launcher journal needs an absolute private directory")
        self.root = root
        self.identity = None
        fd = self._open()
        try:
            info = os.fstat(fd)
            self.identity = info.st_dev, info.st_ino
        finally:
            os.close(fd)

    def _open(self):
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        info = os.fstat(fd)
        if (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700 or
                (self.identity is not None and self.identity != (info.st_dev, info.st_ino))):
            os.close(fd)
            raise RestoreHeld("launcher journal must be owned by the coordinator and private")
        return fd

    @staticmethod
    def _key(job_id):
        return hashlib.sha256(job_id.casefold().encode("ascii")).hexdigest()

    @staticmethod
    def _write(dirfd, name, data):
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=dirfd)
        with os.fdopen(fd, "wb") as out:
            out.write(_encode(data))
            out.flush()
            os.fsync(out.fileno())

    @staticmethod
    def _read(dirfd, name):
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dirfd)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_size > 4096:
                raise RestoreHeld("launcher journal entry is unsafe")
            raw = stream.read(4097)
            if len(raw) > 4096:
                raise RestoreHeld("launcher journal entry is too large")
            return _object(raw)

    def claim(self, permit, sent_at):
        dirfd = self._open()
        try:
            self._write(dirfd, self._key(permit.job_id) + ".intent", {
                "job_id": permit.job_id, "plan_sha256": permit.plan_sha256,
                "schedule_sha256": permit.schedule_sha256, "sent_at": sent_at.isoformat(),
            })
            os.fsync(dirfd)
        except FileExistsError:
            raise RestoreHeld("a first start is already recorded; never resubmit") from None
        finally:
            os.close(dirfd)

    def record_registry_start(self, observed):
        dirfd = self._open()
        pending = "registry." + uuid4().hex + ".pending"
        try:
            self._write(dirfd, pending, {**asdict(observed), "observed_at": observed.observed_at.isoformat()})
            try:
                os.link(pending, "registry.start", src_dir_fd=dirfd, dst_dir_fd=dirfd, follow_symlinks=False)
            except FileExistsError:
                pass  # Never replace the first observed policy for the batch.
            os.unlink(pending, dir_fd=dirfd)
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
        return self.read_registry_start()

    def read_registry_start(self):
        dirfd = self._open()
        try:
            row = self._read(dirfd, "registry.start")
        except FileNotFoundError:
            return None
        finally:
            os.close(dirfd)
        if set(row) != {"registry_id", "host", "mode", "arm_audience", "plan_sha256", "schedule_sha256", "observed_at"}:
            raise RestoreHeld("invalid opening registry journal record")
        return RegistryStart(**{**row, "observed_at": _time_from_arm(row["observed_at"])})

    def record_operation(self, permit, results_url, status_url):
        dirfd = self._open()
        key = self._key(permit.job_id)
        try:
            intent = self._read(dirfd, key + ".intent")
            if (intent.get("job_id") != permit.job_id or intent.get("plan_sha256") != permit.plan_sha256 or
                    intent.get("schedule_sha256") != permit.schedule_sha256):
                raise RestoreHeld("delayed operation differs from the first intent")
            self._write(dirfd, key + ".operation", {**intent, "results_url":results_url, "status_url":status_url})
            os.fsync(dirfd)
        finally:
            os.close(dirfd)

    def acknowledge(self, anchor):
        dirfd = self._open()
        key = self._key(anchor.job_id)
        pending = key + "." + uuid4().hex + ".pending"
        try:
            data = {**asdict(anchor), "sent_at": anchor.sent_at.isoformat(),
                    "acknowledged_at": anchor.acknowledged_at.isoformat()}
            intent = self._read(dirfd, key + ".intent")
            if intent != {k: data[k] for k in _ACK_KEYS - {"execution_id", "acknowledged_at"}}:
                raise RestoreHeld("start acknowledgment conflicts with first intent")
            self._write(dirfd, pending, data)
            os.link(pending, key + ".ack", src_dir_fd=dirfd, dst_dir_fd=dirfd, follow_symlinks=False)
            os.fsync(dirfd)
            os.unlink(pending, dir_fd=dirfd)
            os.fsync(dirfd)
        finally:
            os.close(dirfd)

    def read_original_start(self, job_id):
        dirfd = self._open()
        key = self._key(job_id)
        try:
            row = self._read(dirfd, key + ".ack")
            intent = self._read(dirfd, key + ".intent")
        except FileNotFoundError:
            return None
        finally:
            os.close(dirfd)
        if (set(row) != _ACK_KEYS or not _id(row["job_id"], job_id) or
                any(type(row[k]) is not str or not _HEX.fullmatch(row[k])
                    for k in ("plan_sha256", "schedule_sha256")) or
                intent != {k: row[k] for k in _ACK_KEYS - {"execution_id", "acknowledged_at"}}):
            raise RestoreHeld("launcher journal acknowledgment not bound to intent")
        sent, ack = _time_from_arm(row["sent_at"]), _time_from_arm(row["acknowledged_at"])
        if ack < sent:
            raise RestoreHeld("launcher journal times out of order")
        return StartAnchor(row["job_id"], _execution(row["execution_id"], job_id),
                           row["plan_sha256"], row["schedule_sha256"], sent, ack)


def make_preflight_reader(*, tenant, api_principal_id, plan_sha256, schedule_sha256,
                          opened, read_account, prove_topology, call_json, clock):
    """Exact reusable prestart readback; injected read-only transports, no live binding."""
    def preflight(job, deadline):
        def now():
            when = clock()
            if not all(_utc(t) for t in (when, opened, deadline)) or not opened < when < deadline:
                raise RestoreHeld("preflight deadline reached")
            return when

        def json_call(command):
            now()
            result = call_json(command, deadline)
            now()
            return result

        sub = job.job_id.split("/")[2]
        now()
        account = read_account(sub, deadline)
        if not isinstance(account, dict) or not _id(account.get("id"), sub) or account.get("tenantId") != tenant:
            raise RestoreHeld("preflight Azure tenant or subscription drifted")
        _verify_job_definition(job, expected_tenant_id=tenant, api_principal_id=api_principal_id,
                               plan_sha256=plan_sha256, schedule_sha256=schedule_sha256, json_call=json_call)
        if prove_topology(job, deadline) is not True:
            raise RestoreHeld("independent source topology proof missing")
        executions = json_call(get_args(job.job_id + "/executions", _APP_VERSION))
        checked = now()
        if _execution_history(executions, job.job_id, checked):
            raise RestoreHeld("exact job already has an execution in its complete history")
        return Preflight(job, tenant, checked)

    return preflight


def launch_once(plan_raw, *, approved_plan_sha256, jobs, approved_schedule_sha256, job,
                api_principal_id, expected_tenant_id, permit, journal,
                read_preflight, verified_completed, call_registry_json, send_start, clock,
                get_operation=None, wait=None):
    """One dispatch through an injected client; this repository only supplies simulations.

    The caller supplies independently verified tenant/preflight/completion facts.
    The transport must enforce the deadline, no redirects/retries, and return
    the direct response only. A delayed response can only be polled using the
    first Azure operation URL; unknown responses hold without another POST.
    """
    index, opened, stop = _index(plan_raw, approved_plan_sha256, api_principal_id)
    pins = _schedule(jobs, index, approved_schedule_sha256)
    if (job not in pins or not isinstance(permit, LaunchPermit) or
            permit.plan_sha256 != approved_plan_sha256 or permit.schedule_sha256 != approved_schedule_sha256 or
            permit.job_id != job.job_id or permit.tenant_id != expected_tenant_id or permit.region != "eastus" or
            not isinstance(journal, LaunchJournal) or permit.journal_identity != journal.identity or
            not isinstance(expected_tenant_id, str) or
            not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", expected_tenant_id) or
            not _utc(permit.not_after) or not opened < permit.not_after <= stop):
        raise RestoreHeld("no exact, in-window start approval")
    until = permit.not_after

    def guard():
        t = clock()
        if not _utc(t) or not opened < t < until:
            raise RestoreHeld("start deadline reached")
        return t

    guard()
    for prior in pins:
        if _PHASES[prior.phase] < _PHASES[job.phase] and verified_completed(prior, until) is not True:
            raise RestoreHeld("earlier wave has not been independently verified")
    observed = read_preflight(job, until)
    checked_at = guard()
    if (not isinstance(observed, Preflight) or observed.job != job or
            observed.tenant_id != expected_tenant_id or not _utc(observed.observed_at) or
            not opened < observed.observed_at <= checked_at or checked_at - observed.observed_at > timedelta(seconds=30)):
        raise RestoreHeld("exact job preflight missing, stale, or changed")
    # Registry policy is tied to its exact ARM target, the same plan and the
    # non-replaceable record made before the first seed runner is started.
    host, mode = _registry_plan_policy(index)
    registry_id = permit.registry_id
    if (not isinstance(registry_id, str) or not registry_id.lower().startswith(
            f"/subscriptions/{job.job_id.split('/')[2].lower()}/")):
        raise RestoreHeld("registry subscription differs from the approved job")
    read_registry = make_registry_reader(registry_id=registry_id, approved_host=host,
                                          stop_at=until, call_json=call_registry_json, clock=clock)
    start = journal.read_registry_start()
    if start is None and job.phase == "seed":
        actual_mode, actual_audience = read_registry(host)
        if (actual_mode, actual_audience) != (mode, True):
            raise RestoreHeld("opening registry authorization does not match the approved plan")
        start = journal.record_registry_start(RegistryStart(registry_id, host, actual_mode, actual_audience,
                                           approved_plan_sha256, approved_schedule_sha256, guard()))
    sent_at = guard()
    _match_registry_start(start, registry_id=registry_id, host=host, mode=mode,
                          plan_sha=approved_plan_sha256, schedule_sha=approved_schedule_sha256,
                          opened=opened, now=sent_at)
    if sent_at - observed.observed_at > timedelta(seconds=30):
        raise RestoreHeld("exact job preflight became stale")
    try:
        journal.claim(permit, sent_at)
    except OSError:
        raise RestoreHeld("could not durably reserve the first start") from None
    # No override body. Never let the transport select the target or execution.
    url = "https://management.azure.com" + job.job_id + "/start?api-version=" + _APP_VERSION
    try:
        guard()
        response = send_start(url, {"Content-Type": "application/json"}, until)
        guard()

        def parse_ack(doc):
            if set(doc) != {"name", "id"} or type(doc["name"]) is not str:
                raise RestoreHeld("no exact execution acknowledgment")
            return _execution(doc["id"], job.job_id, name=doc["name"])

        if (not isinstance(response, DirectReply) or not isinstance(response.body, bytes)
                or len(response.body) > 4096):
            raise RestoreHeld("no bounded acknowledgment")
        if response.status == 200 and response.body:
            execution = parse_ack(_object(response.body))
        elif response.status == 202 and not response.body:
            execution = resolve_delayed_start(
                response, job_id=job.job_id, location=permit.region, deadline=until,
                guard=guard, parse_ack=parse_ack, get_operation=get_operation, wait=wait,
                record_pending=lambda result,status:journal.record_operation(permit,result,status))
        else:
            raise RestoreHeld("no exact original acknowledgment")
        acked_at = guard()
        if acked_at < sent_at:
            raise RestoreHeld("acknowledgment time drift")
        anchor = StartAnchor(job.job_id, execution, approved_plan_sha256, approved_schedule_sha256, sent_at, acked_at)
        journal.acknowledge(anchor)
        return anchor
    except Exception:
        raise RestoreHeld("first start uncertain or not recorded; do not resubmit") from None
