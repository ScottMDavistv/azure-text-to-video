"""Digest-bound hosted restore coordinator; no Azure client or credentials.

Only a separately reviewed adapter may supply observations and mutations.
The coordinator contains no operation for reopening intake or starting jobs.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import hmac
import json
import re
from typing import Callable, Protocol
from urllib.parse import urlsplit
from uuid import UUID, uuid4


class RestoreHeld(ValueError):
    """Safe reason suitable for a redacted operator report."""


_SHA = re.compile(r"[0-9a-f]{64}", re.ASCII)
_ID_PREFIX = (r"/subscriptions/[0-9a-f-]{36}/resourceGroups/[A-Za-z0-9_.()-]{1,90}"
              r"/providers/Microsoft\.App/")
_APPS = re.compile(_ID_PREFIX + r"containerApps/[a-z0-9][a-z0-9-]{0,62}", re.ASCII)
_JOBS = re.compile(_ID_PREFIX + r"jobs/[a-z0-9][a-z0-9-]{0,62}", re.ASCII)
_IMAGE = re.compile(r"[a-z0-9][a-z0-9./_-]*@sha256:[0-9a-f]{64}", re.ASCII)
_REV = re.compile(r"[a-z0-9][a-z0-9-]{0,125}", re.ASCII)
_ORIGIN_HOST = re.compile(r"[a-z0-9]+(?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9]+(?:[a-z0-9-]*[a-z0-9])?)+", re.ASCII)
_TERMINAL = frozenset({"succeeded", "failed", "cancelled"})
_MAX_AGE = timedelta(seconds=60)


@dataclass(frozen=True)
class AppPin:
    resource_id: str
    revision: str
    image: str


@dataclass(frozen=True)
class RoutePin:
    origin: str
    gateway: AppPin
    api: AppPin
    # SHA of the full approved, non-secret routing/configuration projection.
    projection_sha256: str


@dataclass(frozen=True)
class Plan:
    sha256: str
    forward: RoutePin
    quiesced: RoutePin
    restored: RoutePin
    worker_ids: tuple[str, ...]
    project_id: str
    not_before: datetime
    restore_until: datetime


@dataclass(frozen=True)
class Execution:
    execution_id: str
    state: str


@dataclass(frozen=True)
class Worker:
    resource_id: str
    manual: bool
    inventory_complete: bool
    starts_fenced: bool
    executions: tuple[Execution, ...]


@dataclass(frozen=True)
class ProjectJob:
    job_id: str
    state: str
    # True only with durable proof that the pending job cannot be dispatched
    # or submitted again and can be investigated read-only.
    reconciliation_only: bool = False


@dataclass(frozen=True)
class Snapshot:
    plan_sha256: str
    attempt_id: str
    observed_at: datetime
    route: RoutePin
    # Non-secret opaque validator for the guarded mutation. The adapter must
    # enforce it against current state rather than just echo it in receipts.
    version_token: str
    lease_held: bool
    api_internal: bool
    paid_closed: bool
    synthetic_closed: bool
    writers_complete: bool
    workers: tuple[Worker, ...]
    jobs_complete: bool
    project_id: str
    jobs: tuple[ProjectJob, ...]
    health_status: int
    refusal_status: int | None
    refusal_code: str | None


class Operator(Protocol):
    """Reviewed adapter with exclusive operational coordination during a run.

    Both writes must compare the observed version and exact approved targets
    before any change. A partial change must never open intake. Capture must
    include all reachable writers, active revisions and paginated job and
    execution inventories; it cannot merely echo the plan. No method is
    authorized to delete resources, start jobs, or interact with a provider.
    """

    def observe(self, plan: Plan, attempt_id: str) -> Snapshot: ...
    def quiesce(self, plan: Plan, attempt_id: str, expected_version: str) -> None: ...
    def restore_closed(self, plan: Plan, attempt_id: str, expected_version: str) -> None: ...


@dataclass(frozen=True)
class Result:
    status: str
    reason: str
    plan_sha256: str
    attempt_id: str
    # True means both intake fences were observed, not that a lost write
    # response proves anything. Always false on an unverified final state.
    closed_verified: bool
    reopen_authorized: bool = False


def _closed_values(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise RestoreHeld("duplicate plan field")
        out[k] = v
    return out


def _reject_constant(_):
    raise RestoreHeld("invalid numeric plan value")


def _fields(value, names):
    if type(value) is not dict or set(value) != set(names.split()):
        raise RestoreHeld("unexpected plan fields")
    return value


def _matches(pattern, value):
    return type(value) is str and pattern.fullmatch(value) is not None


def _resource_scope(value):
    parts = value.split("/")
    try:
        if str(UUID(parts[2])) != parts[2] or parts[4] in {".", ".."}:
            raise ValueError
    except (IndexError, ValueError):
        raise RestoreHeld("invalid resource scope") from None
    return parts[2], parts[4].lower()


def _uuid(value):
    try:
        return type(value) is str and str(UUID(value)) == value
    except ValueError:
        return False


def _timestamp(value):
    if type(value) is not str or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value):
        raise RestoreHeld("invalid plan timestamp")
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise RestoreHeld("invalid plan timestamp") from None


def _utc(value):
    if type(value) is not datetime or value.utcoffset() != timedelta(0):
        raise RestoreHeld("UTC observation time required")
    return value


def _app(value):
    obj = _fields(value, "resource_id revision image")
    if (not _matches(_APPS, obj["resource_id"]) or not _matches(_REV, obj["revision"])
            or not obj["revision"].startswith(obj["resource_id"].rsplit("/", 1)[-1] + "--")
            or not _matches(_IMAGE, obj["image"])):
        raise RestoreHeld("invalid application pin")
    _resource_scope(obj["resource_id"])
    return AppPin(**obj)


def _route(value):
    obj = _fields(value, "origin gateway api projection_sha256")
    origin = obj["origin"]
    if type(origin) is not str or not origin.isascii() or len(origin) > 260:
        raise RestoreHeld("invalid Studio origin")
    try:
        host = urlsplit(origin).hostname
    except ValueError:
        raise RestoreHeld("invalid Studio origin") from None
    gateway, api = _app(obj["gateway"]), _app(obj["api"])
    if (not _matches(_ORIGIN_HOST, host) or origin != f"https://{host}"
            or not host.startswith(gateway.resource_id.rsplit("/", 1)[-1] + ".")
            or gateway.resource_id.lower() == api.resource_id.lower()
            or not _matches(_SHA, obj["projection_sha256"])):
        raise RestoreHeld("invalid route pin")
    return RoutePin(origin, gateway, api, obj["projection_sha256"])


def read_plan(raw: bytes, approved_sha256: str) -> Plan:
    """The digest must be obtained from the owner's separate approval record."""
    if type(raw) is not bytes or not 0 < len(raw) <= 32768 or not _matches(_SHA, approved_sha256):
        raise RestoreHeld("invalid approved plan")
    digest = hashlib.sha256(raw).hexdigest()
    if not hmac.compare_digest(digest, approved_sha256):
        raise RestoreHeld("plan does not match separate approval")
    try:
        parsed = json.loads(raw.decode("utf-8"), object_pairs_hook=_closed_values,
                            parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        if isinstance(exc, RestoreHeld):
            raise
        raise RestoreHeld("invalid plan payload") from None
    obj = _fields(parsed, "version forward quiesced restored worker_ids project_id not_before restore_until")
    if type(obj["version"]) is not int or obj["version"] != 1 or not _uuid(obj["project_id"]):
        raise RestoreHeld("invalid plan version or project")
    forward, quiesced, restored = (_route(obj[k]) for k in ("forward", "quiesced", "restored"))
    if (forward.origin != quiesced.origin
            or (forward.gateway.resource_id, forward.gateway.image) !=
               (quiesced.gateway.resource_id, quiesced.gateway.image)
            or (forward.api.resource_id, forward.api.image) !=
               (quiesced.api.resource_id, quiesced.api.image)
            or quiesced == forward or restored == forward or restored == quiesced):
        raise RestoreHeld("route does not describe a distinct fenced rollback")
    workers = obj["worker_ids"]
    if (type(workers) is not list or not 1 <= len(workers) <= 32
            or not all(_matches(_JOBS, v) for v in workers)
            or len({v.lower() for v in workers}) != len(workers)):
        raise RestoreHeld("invalid or incomplete worker pins")
    ids = list(workers) + [a.resource_id for route in (forward, quiesced, restored)
                           for a in (route.gateway, route.api)]
    if len({_resource_scope(v)[0] for v in ids}) != 1:
        raise RestoreHeld("restore cannot cross subscriptions")
    start, end = (_timestamp(obj[k]) for k in ("not_before", "restore_until"))
    if not timedelta() < end - start <= timedelta(hours=8):
        raise RestoreHeld("invalid approved restore window")
    return Plan(digest, forward, quiesced, restored, tuple(workers), obj["project_id"], start, end)


def _adapter(operation, *args):
    try:
        return operation(*args)
    except Exception:
        # Adapter exceptions can contain CLI output, IDs or provider details.
        raise RestoreHeld("operator step uncertain; reconcile without replay") from None


def _observe(operator, plan, attempt_id, earliest, clock):
    observed = _adapter(operator.observe, plan, attempt_id)
    now = _utc(clock())
    if (type(observed) is not Snapshot or observed.plan_sha256 != plan.sha256
            or observed.attempt_id != attempt_id or observed.project_id != plan.project_id
            or type(observed.route) is not RoutePin
            or type(observed.version_token) is not str or not observed.version_token.strip()
            or observed.lease_held is not True or observed.api_internal is not True
            or not earliest <= _utc(observed.observed_at) <= now
            or now - observed.observed_at > _MAX_AGE):
        raise RestoreHeld("fresh scoped observation with exclusive writer required")
    return observed


def _closed(observed):
    if (observed.paid_closed is not True or observed.synthetic_closed is not True
            or type(observed.health_status) is not int or observed.health_status != 200
            or type(observed.refusal_status) is not int or observed.refusal_status != 503
            or observed.refusal_code != "studio_intake_paused"):
        raise RestoreHeld("healthy route and definite closed-intake refusal not proven")


def _drained(observed, plan):
    rows = observed.workers
    if (observed.writers_complete is not True or type(rows) is not tuple
            or not all(type(v) is Worker for v in rows)
            or len(rows) != len(plan.worker_ids)
            or {v.resource_id for v in rows} != set(plan.worker_ids)):
        raise RestoreHeld("writer inventory missing or drifted")
    for row in rows:
        prefix = row.resource_id + "/executions/"
        if (row.manual is not True or row.inventory_complete is not True or row.starts_fenced is not True
                or type(row.executions) is not tuple
                or any(type(e) is not Execution or type(e.execution_id) is not str
                       or not e.execution_id.startswith(prefix)
                       or not _matches(_REV, e.execution_id.removeprefix(prefix))
                       or type(e.state) is not str or e.state not in _TERMINAL
                       for e in row.executions)
                or len({e.execution_id for e in row.executions}) != len(row.executions)):
            raise RestoreHeld("a writer can start automatically or its executions are unresolved")
    jobs = observed.jobs
    if (observed.jobs_complete is not True or type(jobs) is not tuple
            or any(type(j) is not ProjectJob or not _uuid(j.job_id)
                   or type(j.reconciliation_only) is not bool or type(j.state) is not str
                   or (j.state not in {"draft", "completed", "failed", "cancelled"}
                       and not (j.state == "pending_reconciliation" and j.reconciliation_only))
                   for j in jobs)
            or len({j.job_id for j in jobs}) != len(jobs)):
        raise RestoreHeld("project jobs are unaccounted for or could be replayed")
    return (frozenset((r.resource_id, frozenset(r.executions)) for r in rows), frozenset(jobs))


def coordinate_restore(raw: bytes, approved_sha256: str, operator: Operator, *,
                       clock: Callable[[], datetime]) -> Result:
    """Run the closed rollback once. Any ambiguity stops without retry or reopen."""
    # Reject invalid approval before even calling the adapter.
    plan = read_plan(raw, approved_sha256)
    attempt = str(uuid4())
    closed = False
    try:
        started = _utc(clock())
        if not plan.not_before <= started < plan.restore_until:
            raise RestoreHeld("outside approved restore window")
        first = _observe(operator, plan, attempt, started, clock)
        if first.route == plan.restored:
            _closed(first)
            closed = True
            _drained(first, plan)
            return Result("restored_closed", "already restored and verified", plan.sha256, attempt, True)
        if first.route == plan.forward:
            written = _utc(clock())
            if (not first.observed_at <= written < plan.restore_until
                    or written - first.observed_at > _MAX_AGE):
                raise RestoreHeld("quiesce observation expired")
            _adapter(operator.quiesce, plan, attempt, first.version_token)
            fenced = _observe(operator, plan, attempt, written, clock)
        elif first.route == plan.quiesced:
            fenced = first
        else:
            raise RestoreHeld("current route differs from approved pins")
        if fenced.route != plan.quiesced:
            raise RestoreHeld("quiesce route differs from approved pins")
        _closed(fenced)
        closed = True
        drain = _drained(fenced, plan)
        written = _utc(clock())
        if (not fenced.observed_at <= written < plan.restore_until
                or written - fenced.observed_at > _MAX_AGE):
            raise RestoreHeld("restore observation expired")
        # A lost or partial restore response cannot certify the final fence.
        closed = False
        _adapter(operator.restore_closed, plan, attempt, fenced.version_token)
        final = _observe(operator, plan, attempt, written, clock)
        if final.route != plan.restored:
            raise RestoreHeld("restored route differs from approved pins")
        _closed(final)
        closed = True
        if _drained(final, plan) != drain:
            raise RestoreHeld("jobs or executions changed during restore")
        return Result("restored_closed", "exact route restored and verified", plan.sha256, attempt, True)
    except RestoreHeld as exc:
        return Result("hold", str(exc), plan.sha256, attempt, closed)
    except Exception:
        return Result("hold", "operator step uncertain; reconcile without replay", plan.sha256, attempt, closed)
