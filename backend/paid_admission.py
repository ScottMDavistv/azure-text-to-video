"""Release 4 A23: reserve duration and money on the server before any paid call.

A single atomic Table transaction:
- updates the project and global USD limits (as finance_controls.reserve does);
- updates the project's paid-duration limit row;
- creates the per-job reservation and an audit row.

Each update is ETag-conditional, so concurrent admissions cannot overspend
either cents or seconds. A duplicate job ID cannot reserve twice (the
reservation row is create-only). An uncertain commit is never retried; the
caller must reconcile by job ID before doing anything else.

No provider client is imported or reachable from this module.
"""
import random
import time
from uuid import uuid4

from duration_policy import DurationPolicyError, paid_requests_enabled, plan_request
from finance_controls import (
    AmbiguousCommit, FinanceConflict, FinanceDenied, MAX_RESERVATION_ATTEMPTS,
    PARTITION, audit, check_id, commit, create, load, now, replace, scope_key)


class PaidAdmissionDenied(FinanceDenied):
    pass


def duration_key(project_id):
    return "duration:" + check_id(project_id)


def _check_seconds(value):
    if type(value) is not int or value < 0 or value > 2**31 - 1:
        raise PaidAdmissionDenied("Invalid duration ledger value")
    return value


def duration_close_actions(table, reservation, *, consumed):
    """Ledger actions that close a reservation's paid-duration hold.

    Returns [] for reservations without seconds (the R3 one-clip pilot and
    legacy rows). Otherwise releases the reserved seconds and, when the job was
    actually charged (settled), records them as used. The caller puts these
    actions in the same atomic batch that closes the reservation.
    """
    if "reservedSeconds" not in reservation:
        return []
    seconds = _check_seconds(reservation["reservedSeconds"])
    row = load(table, duration_key(reservation["projectId"]))
    reserved = _check_seconds(row.get("reservedSeconds"))
    used = _check_seconds(row.get("usedSeconds"))
    if reserved < seconds:
        raise PaidAdmissionDenied("Inconsistent reserved duration")
    changes = {"reservedSeconds": reserved - seconds}
    if consumed:
        changes["usedSeconds"] = _check_seconds(used + seconds)
    return [replace(row, **changes)]


def admit_paid_request(table, project_id, job_id, profile_id, duration_s, *,
                       environ=None, sleep=time.sleep):
    """Reserve cents and seconds for one paid job, or refuse. Never calls a provider."""
    if not paid_requests_enabled(environ):
        raise PaidAdmissionDenied("Paid requests are disabled")
    check_id(project_id)
    check_id(job_id)
    try:
        plan = plan_request(profile_id, duration_s)
    except DurationPolicyError as exc:
        raise PaidAdmissionDenied(str(exc)) from None
    if not plan.paid:
        raise PaidAdmissionDenied("Profile is not a paid profile")
    if plan.estimated_cents <= 0:
        raise PaidAdmissionDenied("Paid estimate must be positive")

    for attempt in range(MAX_RESERVATION_ATTEMPTS):
        project = load(table, scope_key(project_id))
        global_limit = load(table, "global:fal")
        try:
            seconds = load(table, duration_key(project_id))
        except FinanceDenied:
            # No admin-provisioned duration limit means no paid duration at all.
            raise PaidAdmissionDenied("Project paid-duration limit not provisioned") from None
        for limit in (project, global_limit):
            if limit.get("currency") != "USD":
                raise PaidAdmissionDenied("USD budget required")
            available = (limit["ceilingCents"] - limit["spentCents"]
                         - limit["reservedCents"])
            if available < plan.estimated_cents:
                raise PaidAdmissionDenied("Insufficient spending capacity")
        ceiling = _check_seconds(seconds.get("ceilingSeconds"))
        used = _check_seconds(seconds.get("usedSeconds"))
        reserved = _check_seconds(seconds.get("reservedSeconds"))
        if ceiling - used - reserved < plan.total_seconds:
            raise PaidAdmissionDenied("Insufficient paid-duration capacity")

        op_id = str(uuid4())
        reservation = {
            "PartitionKey": PARTITION,
            "RowKey": "reservation:" + job_id,
            "projectId": project_id,
            "reservedCents": plan.estimated_cents,
            "reservedSeconds": plan.total_seconds,
            "segments": ",".join(str(s) for s in plan.segments),
            "profile": plan.profile_id,
            "actualCents": 0,
            "state": "reserved",
            "currency": "USD",
            "createdAt": now(),
        }
        try:
            commit(table, [
                replace(project, reservedCents=project["reservedCents"] + plan.estimated_cents),
                replace(global_limit,
                        reservedCents=global_limit["reservedCents"] + plan.estimated_cents),
                replace(seconds, reservedSeconds=reserved + plan.total_seconds),
                create(reservation),
                create(audit("paid_admission_reserved", op_id=op_id,
                             projectId=project_id, jobId=job_id,
                             amountCents=plan.estimated_cents,
                             durationSeconds=plan.total_seconds)),
            ], op_id=op_id)
            return {"reservation": reservation, "plan": plan.to_dict()}
        except FinanceConflict:
            if attempt + 1 == MAX_RESERVATION_ATTEMPTS:
                raise PaidAdmissionDenied("Reservation contention exhausted; no commit")
            sleep(min(0.003 * (2 ** min(attempt, 5)), 0.08) * random.uniform(0.5, 1.5))
        except AmbiguousCommit:
            raise
    raise PaidAdmissionDenied("Reservation contention exhausted")
