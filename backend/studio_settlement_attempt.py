"""Create-only gate for one automatic Studio settlement attempt.

Only the dedicated settlement runtime may call this. The caller's check must
revalidate the artifact and authorization and use the guarded receipt verifier.
An outstanding claim is never a reason to run the check a second time.
"""

from datetime import datetime, timezone
from secrets import token_hex

from azure.core.exceptions import ResourceExistsError

from studio_one_clip import LANE, canonical, has_recorded_artifact, submitted_intent
from studio_settlement_records import LEDGER_STATES, MANUAL_OUTCOME_PARTITION, MANUAL_PARTITION, OUTCOME_PARTITION, PARTITION


def _now():
    return datetime.now(timezone.utc)


def run_once(*, enabled=False, table, job, verify_artifact, check, clock=_now, manual=False):
    """Run a trusted check at most once; create and read back the claim first.

    verify_artifact and check are wired only by the settlement service, not from
    HTTP request inputs. check receives the job/request/artifact binding, never
    an arbitrary provider URL. Return fixed statuses, not provider output.
    """
    if enabled is not True or type(manual) is not bool:
        return "disabled"
    partition, outcome_partition = ((MANUAL_PARTITION, MANUAL_OUTCOME_PARTITION) if manual
                                    else (PARTITION, OUTCOME_PARTITION))
    try:
        job_id, project_id, owner_id = (job.get(k) for k in ("RowKey", "projectId", "createdBy"))
        if (not all(canonical(v) for v in (job_id, project_id, owner_id))
                or job.get("PartitionKey") != "video"
                or job.get("status") != "processing"
                or job.get("billingStatus") != "awaiting_verified_charge"
                or job.get("dispatchQueueType") != LANE
                or job.get("oneClipCurrency") != "USD"
                or not has_recorded_artifact(job)):
            return "not_ready"
        request_id = submitted_intent(table, job).get("providerRequestId")
        if not canonical(request_id):
            return "not_ready"
        pin = {"request_id": request_id, "sha256": job["artifactSha256"], "bytes": job["artifactBytes"]}
        if verify_artifact(job_id, project_id, owner_id, pin.copy()) is not True:
            return "not_ready"
        now = clock()
        if now.utcoffset() is None:
            return "not_ready"
        claim = {
            "PartitionKey": partition, "RowKey": job_id, "projectId": project_id,
            "ownerId": owner_id, "providerRequestId": request_id,
            "artifactSha256": pin["sha256"], "artifactBytes": pin["bytes"],
            "attemptId": token_hex(16), "claimedAt": now.astimezone(timezone.utc).isoformat(),
            "state": "claimed",
        }
    except Exception:
        return "not_ready"
    try:
        table.create_entity(entity=claim, retry_total=0, permit_redirects=False)
    except ResourceExistsError:
        return "already_claimed"
    except Exception:
        # A lost create acknowledgment could have left a durable claim. Do not
        # read it back and proceed: ownership must be affirmative, not inferred.
        return "claim_unconfirmed"
    try:
        seen = table.get_entity(partition, job_id, retry_total=0, permit_redirects=False)
        if dict(seen) != claim or type(seen.get("artifactBytes")) is not int:
            return "claim_unconfirmed"
    except Exception:
        return "claim_unconfirmed"
    ledger = "uncertain"
    status = "admin_review"
    try:
        result = check(job_id, project_id, owner_id, pin)
        if type(result) is dict and result.get("status") == "completed":
            ledger, status = "committed", "settled"
        elif type(result) is dict and result.get("status") == "held":
            phase = result.get("ledger")
            if type(phase) is str and phase in LEDGER_STATES:
                ledger = phase
    except Exception:
        pass
    try:
        completed = clock()
        if completed.utcoffset() is None or completed < now:
            return "outcome_unconfirmed"
        table.create_entity(entity={
            **claim, "PartitionKey": outcome_partition, "state": status,
            "ledger": ledger, "checkedAt": completed.astimezone(timezone.utc).isoformat(),
        }, retry_total=0, permit_redirects=False)
    except Exception:
        return "outcome_unconfirmed"
    # Never release the claim or touch the reservation. Check the durable ledger
    # and job state before deciding whether a manual action is safe.
    return status
