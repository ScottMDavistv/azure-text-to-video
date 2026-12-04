"""Post-provider settlement and finalization, without a second FAL POST.

The authoritative charge must already have been verified and settled.
An ETag transition avoids clobbering a concurrent cancellation/recovery.
"""

from datetime import datetime, timezone
from azure.core import MatchConditions
from azure.core.exceptions import HttpResponseError
from azure.data.tables import UpdateMode

from finance_controls import check_id, load
from provider_submission_ledger import read_intent


from deadline_send import MIN_SEND_SECONDS  # noqa: E402,F401  (A20.5: shared with the ledger batch)


class FinalizationBlocked(RuntimeError):
    pass


class FinalizationUncertain(RuntimeError):
    """The bound completion write may or may not have been applied (lost acknowledgement)."""


def finalize_paid_job(*, job_id, jobs_table, finance_table, submission_table, expect=None,
                      send_deadline=None, clock=None, send_phase=None):
    """Idempotent completion only after both provider and financial evidence.

    A20.5 (settle review 2, High): an optional caller expectation is checked on the EXACT
    job row (and the intent and reservation read here) that this call completes or replays;
    the update is written against that row's ETag."""
    check_id(job_id)
    job = jobs_table.get_entity(partition_key="video", row_key=job_id)

    def expected():
        if expect is None:
            return
        try:
            ok = expect(job, read_intent(submission_table, job_id), load(finance_table, "reservation:" + job_id))
        except Exception as exc:
            raise FinalizationBlocked("Finalization binding rejected") from exc
        if ok is not True:
            raise FinalizationBlocked("Finalization binding rejected")

    if job.get("status") == "completed":
        if job.get("billingStatus") == "settled" and job.get("blobName"):
            expected()
            if callable(send_phase):            # already applied earlier; nothing sent now
                send_phase("applied")
            return {"job_id": job_id, "status": "completed", "replayed": True}
        raise FinalizationBlocked("Inconsistent completed job")
    if job.get("status") != "processing" or not job.get("blobName"):
        raise FinalizationBlocked("Video artifact has not been durably recorded")
    if job.get("billingStatus") != "awaiting_verified_charge":
        raise FinalizationBlocked("Job is not waiting for verified billing")
    project_id = check_id(job.get("projectId"))
    intent = read_intent(submission_table, job_id)
    if intent.get("state") != "submitted" or not intent.get("providerRequestId"):
        raise FinalizationBlocked("Provider submission is unresolved")
    reservation = load(finance_table, "reservation:" + job_id)
    if reservation.get("projectId") != project_id or reservation.get("state") != "settled":
        raise FinalizationBlocked("Verified financial settlement required")
    etag = getattr(job, "metadata", {}).get("etag")
    if not etag:
        raise FinalizationBlocked("Job ETag required")
    expected()                              # same row, immediately before the ETag-bound write
    updated = {
        **dict(job),
        "status": "completed",
        "billingStatus": "settled",
        "completedAt": datetime.now(timezone.utc).isoformat(),
    }
    if expect is None:
        try:
            jobs_table.update_entity(
                entity=updated, mode=UpdateMode.REPLACE, etag=etag,
                match_condition=MatchConditions.IfNotModified,
            )
        except HttpResponseError as exc:
            raise FinalizationBlocked("Concurrent completion; reread before retry") from exc
        return {"job_id": job_id, "status": "completed", "replayed": False}
    # A20.5 (settle reviews 3-6): the bound completion is sent at most once, inside the approved window,
    # through the same deadline mechanism as the ledger batch (deadline_send.DeadlineSend): no retries,
    # no redirects, a one-shot dispatch hook that refuses with under MIN_SEND_SECONDS left, and ONE total
    # deadline for the caller across connection, write and acknowledgement. After dispatch only a definite
    # rejection (412) is "not applied"; any other status, error, timeout or interruption is UNCERTAIN.
    from deadline_send import DeadlineSend, NotSent, SentUncertain
    mark = send_phase if callable(send_phase) else (lambda p: None)
    guard = DeadlineSend(send_deadline, clock=clock, on_phase=mark)

    def send(**options):
        return jobs_table.update_entity(
            entity=updated, mode=UpdateMode.REPLACE, etag=etag,
            match_condition=MatchConditions.IfNotModified, **options,
        )
    try:
        guard.call(send)
    except NotSent as exc:
        mark("not_sent")
        raise FinalizationBlocked("Completion not sent") from exc
    except SentUncertain as exc:
        mark("uncertain")
        raise FinalizationUncertain("Completion sent; outcome unknown at the deadline; reconcile read-only") from exc
    except HttpResponseError as exc:
        if guard.written and getattr(exc, "status_code", None) == 412:
            mark("rejected")
            raise FinalizationBlocked("Concurrent completion; reread before retry") from exc
        if not guard.written:
            mark("not_sent")
            raise FinalizationBlocked("Completion not sent") from exc
        mark("uncertain")
        raise FinalizationUncertain("Completion sent; outcome ambiguous; reconcile read-only") from exc
    except BaseException as exc:
        if guard.written:
            mark("uncertain")
            if isinstance(exc, Exception):
                raise FinalizationUncertain("Completion sent; acknowledgement lost; reconcile read-only") from exc
            raise                                   # interruption: the caller reports the tracked phase
        mark("not_sent")
        if isinstance(exc, Exception):
            raise FinalizationBlocked("Completion not sent") from exc
        raise
    mark("applied")
    return {"job_id": job_id, "status": "completed", "replayed": False}


def classify_paid_job_recovery(job, submission_intent=None, reservation=None):
    """Read-only crash diagnosis; never automatically submit or settle."""
    if job.get("status") == "completed":
        return "completed"
    if job.get("status") != "processing":
        return "not_claimed"
    if job.get("blobName") and reservation and reservation.get("state") == "settled":
        return "ready_to_finalize"
    if submission_intent is None:
        return "submission_intent_unverified"
    if submission_intent.get("state") == "submitting":
        return "manual_review_ambiguous_provider_submission"
    if submission_intent.get("state") == "submitted":
        if job.get("blobName"):
            return "awaiting_verified_billing"
        if submission_intent.get("statusUrl") and submission_intent.get("responseUrl"):
            return "resume_existing_poll_only"
    return "manual_review_missing_evidence"


def reconcile_billing_and_finalize(*, job_id, jobs_table, finance_table,
                                   submission_table, actual_cents,
                                   provider_receipt, verify_provider_receipt):
    """Crash-tolerant bridge: settle once, then finalize without FAL POST.

    If settlement succeeds but the job ETag update fails, callers may
    retry this method: the already-settled reservation is not charged
    again and finalization performs a conditional job update.
    """
    from fal_billing_reconciliation import reconcile_verified_fal_charge
    reservation = load(finance_table, "reservation:" + check_id(job_id))
    if reservation.get("state") == "reserved":
        reconcile_verified_fal_charge(
            finance_table, submission_table, job_id,
            actual_cents=actual_cents, provider_receipt=provider_receipt,
            verify_provider_receipt=verify_provider_receipt,
        )
    elif reservation.get("state") != "settled":
        raise FinalizationBlocked("No reconciled financial settlement")
    elif reservation.get("actualCents") != actual_cents:
        raise FinalizationBlocked("Conflicting provider charge after settlement")
    return finalize_paid_job(
        job_id=job_id, jobs_table=jobs_table, finance_table=finance_table,
        submission_table=submission_table,
    )
