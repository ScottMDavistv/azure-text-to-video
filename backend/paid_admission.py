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

from duration_policy import (
    PROJECT_PAID_LIMIT_CENTS, DurationPolicyError, paid_requests_enabled, plan_request)
from finance_controls import (
    AmbiguousCommit, FinanceConflict, FinanceDenied, MAX_RESERVATION_ATTEMPTS,
    PARTITION, audit, check_id, commit, create, load, now, replace, scope_key)


class PaidAdmissionDenied(FinanceDenied):
    pass


# Release 4 (verdict M3): there is no authorized, audited admin operation that
# sets a project's paid-seconds cap yet, so paid admission is explicitly
# deferred and stays closed whatever the paid switches say. Tests that prove
# the reserve-before-dispatch path flip this in-process only; no deployed
# configuration can.
RELEASE4_ADMISSION_CLOSED = True

# Verdict H2: until every segment of a stitched job has its own durable fence,
# provider request ID and verified, deduplicated receipt, a paid reservation
# may cover exactly one segment.
MAX_PAID_SEGMENTS_PER_RESERVATION = 1


def _check_cents(value):
    if type(value) is not int or value < 0 or value > 2**31 - 1:
        raise PaidAdmissionDenied("Invalid budget ledger value")
    return value


def available_cents(limit, *, cap=None):
    """Validated spendable cents for one USD limit row (verdict M1).

    Every counter must be a non-negative integer and spent + reserved may not
    exceed the stored ceiling. ``cap`` bounds the effective ceiling: a project
    row that stores a higher ceiling than the approved D9 limit is still
    capped at that limit.
    """
    if limit.get("currency") != "USD":
        raise PaidAdmissionDenied("USD budget required")
    ceiling = _check_cents(limit.get("ceilingCents"))
    spent = _check_cents(limit.get("spentCents"))
    reserved = _check_cents(limit.get("reservedCents"))
    if spent + reserved > ceiling:
        raise PaidAdmissionDenied("Inconsistent budget ledger")
    if cap is not None:
        ceiling = min(ceiling, cap)
    return ceiling - spent - reserved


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
    require_single_segment(reservation)  # re-review R4-15: shape checked at close too
    if is_legacy_reservation(reservation):
        return []
    seconds = _check_seconds(reservation["reservedSeconds"])
    row = load(table, duration_key(reservation["projectId"]))
    ceiling = _check_seconds(row.get("ceilingSeconds"))
    reserved = _check_seconds(row.get("reservedSeconds"))
    used = _check_seconds(row.get("usedSeconds"))
    if reserved < seconds or used + reserved > ceiling:
        raise PaidAdmissionDenied("Inconsistent reserved duration")
    changes = {"reservedSeconds": reserved - seconds}
    if consumed:
        changes["usedSeconds"] = _check_seconds(used + seconds)
    return [replace(row, **changes)]


_DURATION_FIELDS = ("reservedSeconds", "segments", "profile")


def is_legacy_reservation(reservation):
    """True only for the R3 one-clip shape: NONE of the paid-duration fields.

    One predicate for every legacy check (ChatGPT a21-a23 round 1, M4): one-clip
    submission and settlement must agree, so a partial duration row (say
    profile or segments without reservedSeconds) is never legacy anywhere.
    """
    return not any(name in reservation for name in _DURATION_FIELDS)


def require_single_segment(reservation):
    """Refuse to settle anything but one verified segment (verdict H2, re-review R4-15).

    Two shapes are accepted:
    - legacy (R3 one-clip pilot): none of reservedSeconds/segments/profile;
    - paid-duration: all three present, one segment whose seconds equal the
      reserved seconds, within the profile's per-request maximum, and a
      segment length the profile allows.
    A partial or malformed duration row is refused rather than treated as legacy.
    """
    if is_legacy_reservation(reservation):
        return
    present = [name for name in _DURATION_FIELDS if name in reservation]
    if len(present) != len(_DURATION_FIELDS):
        raise PaidAdmissionDenied("Incomplete paid-duration reservation")
    segments, profile_id = reservation["segments"], reservation["profile"]
    if type(segments) is not str or not segments or "," in segments:
        raise PaidAdmissionDenied("Multi-segment settlement requires a receipt per segment")
    # Re-review 2, R4-15: short canonical ASCII digits only, checked BEFORE
    # int(), so Unicode digits ("²", "٣") get the typed refusal, not ValueError.
    if not (1 <= len(segments) <= 4 and segments.isascii() and segments.isdigit()
            and (segments == "0" or segments[0] != "0")):
        raise PaidAdmissionDenied("Malformed paid segment")
    from duration_policy import STUDIO_DURATIONS, WAN26_PROFILE, get_profile
    try:
        profile = get_profile(profile_id)
    except DurationPolicyError:
        raise PaidAdmissionDenied("Unknown paid profile") from None
    seconds = int(segments)
    if (not profile.paid or seconds != _check_seconds(reservation["reservedSeconds"])
            or not ((seconds in profile.allowed_segment_seconds
                     and seconds <= profile.per_request_max_seconds)
                    or (profile_id == WAN26_PROFILE and seconds in STUDIO_DURATIONS))):
        raise PaidAdmissionDenied("Paid segment does not match its reservation")


def admit_paid_request(table, project_id, job_id, profile_id, duration_s, *,
                       environ=None, sleep=time.sleep):
    """Reserve cents and seconds for one paid job, or refuse. Never calls a provider."""
    if RELEASE4_ADMISSION_CLOSED:
        raise PaidAdmissionDenied(
            "Paid admission is deferred in Release 4 (no admin seconds path)")
    if not paid_requests_enabled(environ):
        raise PaidAdmissionDenied("Paid requests are disabled")
    return _admit_reserved_request(table, project_id, job_id, profile_id, duration_s, sleep=sleep)


def admit_studio_one_clip(table, project_id, job_id, duration_s, estimated_cents):
    """Local 4.1 intake only. No provider client and no generic paid activation."""
    from studio_one_clip import require_scope
    from duration_policy import WAN26_PROFILE
    require_scope(project_id)
    return _admit_reserved_request(table, project_id, job_id, WAN26_PROFILE, duration_s,
                                   studio=True, confirmed_cents=estimated_cents)


def admit_hosted_studio_one_clip(table, project_id, job_id, job):
    """Separate exact hosted approval; never enables generic or legacy admission."""
    from hosted_studio_one_clip import approved_row
    from duration_policy import WAN26_PROFILE
    if (job.get("RowKey"), job.get("projectId")) != (job_id, project_id) or not approved_row(job, "api"):
        raise PaidAdmissionDenied("Exact hosted approval required")
    return _admit_reserved_request(table, project_id, job_id, WAN26_PROFILE,
                                   job["durationSeconds"], studio=True,
                                   confirmed_cents=job["estimatedCents"])


def _admit_reserved_request(table, project_id, job_id, profile_id, duration_s, *, sleep=time.sleep, studio=False, confirmed_cents=None):
    check_id(project_id)
    check_id(job_id)
    try:
        plan = plan_request(profile_id, duration_s, studio=studio)
    except DurationPolicyError as exc:
        raise PaidAdmissionDenied(str(exc)) from None
    if studio and (type(confirmed_cents) is not int or confirmed_cents != plan.estimated_cents):
        raise PaidAdmissionDenied("Confirmed estimate mismatch")
    if not plan.paid:
        raise PaidAdmissionDenied("Profile is not a paid profile")
    if plan.estimated_cents <= 0:
        raise PaidAdmissionDenied("Paid estimate must be positive")
    if len(plan.segments) > MAX_PAID_SEGMENTS_PER_RESERVATION:
        raise PaidAdmissionDenied(
            "Stitched paid jobs are disabled until per-segment settlement exists")

    for attempt in range(MAX_RESERVATION_ATTEMPTS):
        project = load(table, scope_key(project_id))
        global_limit = load(table, "global:fal")
        try:
            seconds = load(table, duration_key(project_id))
        except FinanceDenied:
            # No admin-provisioned duration limit means no paid duration at all.
            raise PaidAdmissionDenied("Project paid-duration limit not provisioned") from None
        for limit, cap in ((project, None if studio else PROJECT_PAID_LIMIT_CENTS), (global_limit, None)):
            if available_cents(limit, cap=cap) < plan.estimated_cents:
                raise PaidAdmissionDenied("Insufficient spending capacity")
        ceiling = _check_seconds(seconds.get("ceilingSeconds"))
        used = _check_seconds(seconds.get("usedSeconds"))
        reserved = _check_seconds(seconds.get("reservedSeconds"))
        if used + reserved > ceiling:
            raise PaidAdmissionDenied("Inconsistent duration ledger")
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
