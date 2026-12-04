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


MIN_SEND_SECONDS = 2.0   # A20.5 (settle review 5): no completion is sent with less time than this


class FinalizationBlocked(RuntimeError):
    pass


class FinalizationUncertain(RuntimeError):
    """The bound completion write may or may not have been applied (lost acknowledgement)."""


class FinalizationLateDispatch(RuntimeError):
    """Raised by the dispatch hook: the completion was NOT sent (window ended)."""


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
    # A20.5 (settle reviews 3-4): the bound completion is sent at most once, inside the approved window.
    # - no SDK retries (retry_total=0);
    # - the deadline is carried to the transport: a pipeline hook runs at the moment of dispatch and
    #   refuses a late send (definitely not sent) and sets connection and read timeouts to the time left at
    #   that moment (review 5);
    # - no redirects (permit_redirects=False): azure-core pops the hook after its first call, so a followed
    #   307/308 would be a second, unchecked send. A redirect response is a sent-and-unacknowledged
    #   outcome (uncertain), never followed (review 5 pre-review).
    # - after dispatch, only a definite rejection (412 precondition) counts as "not applied"; any other
    #   HTTP status (e.g. 500 OperationTimedOut), transport error, timeout or interruption is UNCERTAIN.
    clock = clock or (lambda: datetime.now(timezone.utc))
    phase = {"sent": False}
    mark = send_phase if callable(send_phase) else (lambda p: None)

    def at_dispatch(request):
        if phase["sent"]:                       # defensive: never a second dispatch of this write
            raise FinalizationLateDispatch("Completion already dispatched once")
        # A20.5 (settle review 5, Medium): the remaining time is computed HERE, at dispatch, and
        # written onto this request's transport options. azure-core runs this hook (CustomHookPolicy)
        # after the auth and retry policies and immediately before the transport, which sends with
        # request.context.options; so time spent in SDK preparation (token, signing) shrinks the
        # actual connection and read timeouts. Under MIN_SEND_SECONDS left: refused, not sent.
        if send_deadline is not None:
            remaining = (send_deadline - clock()).total_seconds()
            if remaining < MIN_SEND_SECONDS:
                raise FinalizationLateDispatch("Completion not sent: the approved window has ended")
            options = getattr(getattr(request, "context", None), "options", None)
            if not isinstance(options, dict):
                raise FinalizationLateDispatch("Completion not sent: transport options unavailable")
            budget = min(30.0, remaining)
            options["connection_timeout"] = budget
            options["read_timeout"] = budget
        phase["sent"] = True
        mark("sending")
    options = {"retry_total": 0, "permit_redirects": False, "raw_request_hook": at_dispatch}
    if send_deadline is not None:
        remaining = (send_deadline - clock()).total_seconds()
        if remaining < MIN_SEND_SECONDS:
            raise FinalizationBlocked("Completion not sent: the approved window has ended")
    try:
        jobs_table.update_entity(
            entity=updated, mode=UpdateMode.REPLACE, etag=etag,
            match_condition=MatchConditions.IfNotModified, **options,
        )
    except FinalizationLateDispatch as exc:
        mark("not_sent")
        raise FinalizationBlocked(str(exc)) from exc
    except HttpResponseError as exc:
        if phase["sent"] and getattr(exc, "status_code", None) == 412:
            mark("rejected")
            raise FinalizationBlocked("Concurrent completion; reread before retry") from exc
        if not phase["sent"]:
            mark("not_sent")
            raise FinalizationBlocked("Completion not sent") from exc
        mark("uncertain")
        raise FinalizationUncertain("Completion sent; outcome ambiguous; reconcile read-only") from exc
    except BaseException as exc:
        if phase["sent"]:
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
