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


class FinalizationBlocked(RuntimeError):
    pass


class FinalizationUncertain(RuntimeError):
    """The bound completion write may or may not have been applied (lost acknowledgement)."""


def finalize_paid_job(*, job_id, jobs_table, finance_table, submission_table, expect=None):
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
    # A20.5 (settle review 3): a bound (expect) completion is sent exactly once: no SDK retry can
    # re-send it after the window check above. A lost acknowledgement is reported as uncertain.
    once = {"retry_total": 0} if expect is not None else {}
    try:
        jobs_table.update_entity(
            entity=updated, mode=UpdateMode.REPLACE, etag=etag,
            match_condition=MatchConditions.IfNotModified, **once,
        )
    except HttpResponseError as exc:
        raise FinalizationBlocked("Concurrent completion; reread before retry") from exc
    except Exception as exc:
        if expect is not None:
            raise FinalizationUncertain("Completion sent; acknowledgement lost; reconcile read-only") from exc
        raise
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
