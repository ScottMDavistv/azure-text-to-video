"""Admin-readable Studio reconciliation state, without provider calls or writes."""

from datetime import datetime, timedelta, timezone
import re

from azure.core.exceptions import ResourceNotFoundError

from finance_controls import PARTITION as FINANCE, load
from finance_recovery import provider_request_key, receipt_key
from studio_one_clip import canonical, has_recorded_artifact, studio_reservation, submitted_intent
from studio_settlement_records import (
    LEDGER_STATES, MANUAL_OUTCOME_PARTITION, MANUAL_PARTITION, MANUAL_REQUEST_PARTITION,
    OUTCOME_PARTITION, PARTITION,
)


MANUAL_REQUEST_TTL = timedelta(hours=1)


def _maybe(table, partition, key):
    try:
        return table.get_entity(partition_key=partition, row_key=key)
    except ResourceNotFoundError:
        return None


def _timestamp(value):
    if type(value) is not str or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?\+00:00", value, re.ASCII):
        return None
    try:
        return datetime.fromisoformat(value).astimezone(timezone.utc)
    except ValueError:
        return None


def _now():
    return datetime.now(timezone.utc)


def _attempt(table, scope, partition, outcome_partition):
    claim = _maybe(table, partition, scope["RowKey"])
    outcome = _maybe(table, outcome_partition, scope["RowKey"])
    if claim is not None and (
        any(claim.get(k) != v for k, v in scope.items()) or claim.get("state") != "claimed"
        or claim.get("PartitionKey") != partition or _timestamp(claim.get("claimedAt")) is None
        or type(claim.get("attemptId")) is not str or not re.fullmatch(r"[0-9a-f]{32}", claim["attemptId"])
        or type(claim.get("artifactBytes")) is not int
    ):
        raise ValueError("Unbound settlement claim")
    if outcome is not None and (
        claim is None or any(outcome.get(k) != v for k, v in scope.items())
        or outcome.get("PartitionKey") != outcome_partition
        or outcome.get("attemptId") != claim["attemptId"] or outcome.get("claimedAt") != claim["claimedAt"]
        or type(outcome.get("artifactBytes")) is not int
        or outcome.get("state") not in ("settled", "admin_review") or outcome.get("ledger") not in LEDGER_STATES
        or (outcome["state"] == "settled" and outcome["ledger"] != "committed")
        or _timestamp(outcome.get("checkedAt")) is None
        or _timestamp(outcome["checkedAt"]) < _timestamp(claim["claimedAt"])
    ):
        raise ValueError("Unbound settlement outcome")
    return claim, outcome


def _inspect(table, job):
    if not has_recorded_artifact(job):
        return None, None
    job_id, project_id, owner_id = (job.get(k) for k in ("RowKey", "projectId", "createdBy"))
    rid = submitted_intent(table, job).get("providerRequestId")
    if not all(canonical(v) for v in (job_id, project_id, owner_id, rid)):
        raise ValueError("Unbound reconciliation evidence")
    scope = {"RowKey": job_id, "projectId": project_id, "ownerId": owner_id,
             "providerRequestId": rid, "artifactSha256": job["artifactSha256"], "artifactBytes": job["artifactBytes"]}
    claim, outcome = _attempt(table, scope, PARTITION, OUTCOME_PARTITION)
    reservation = load(table, "reservation:" + job_id)
    if not studio_reservation(reservation, job) or reservation.get("RowKey") != "reservation:" + job_id:
        raise ValueError("Unbound reservation")
    receipt_present = False
    guard_key = provider_request_key("fal", rid)
    guard = _maybe(table, FINANCE, guard_key)
    if reservation.get("state") == "settled":
        key = reservation.get("receiptKey")
        if type(key) is not str or not re.fullmatch(r"receipt:[0-9a-f]{64}", key):
            raise ValueError("Unbound settlement receipt")
        receipt = _maybe(table, FINANCE, key)
        actual = reservation.get("actualCents")
        receipt_present = (
            receipt is not None and guard is not None and reservation.get("providerRequestId") == rid
            and type(actual) is int and 0 <= actual <= reservation["reservedCents"]
            and receipt.get("RowKey") == key and guard.get("RowKey") == guard_key
            and all(row.get("provider") == "fal" and row.get("jobId") == job_id
                    and row.get("providerRequestId") == rid for row in (receipt, guard))
            and guard.get("receiptKey") == key and receipt_key("fal", receipt.get("receiptId")) == key
            and type(receipt.get("actualCents")) is int and receipt["actualCents"] == actual
        )
    recorded = _timestamp(job.get("artifactVerifiedAt"))
    if receipt_present:
        ledger = "committed"
    elif (reservation.get("state") != "reserved" or "receiptKey" in reservation or guard is not None
          or (outcome and outcome.get("ledger") != "not_written") or (claim and not outcome)):
        ledger = "uncertain"
    else:
        ledger = "not_written"
    basis = None
    if (ledger == "not_written" and outcome is not None and outcome["state"] == "admin_review"
            and job.get("status") == "processing" and job.get("billingStatus") == "awaiting_verified_charge"
            and reservation.get("submissionFence") == job_id):
        basis = {**scope, "autoAttemptId": claim["attemptId"]}
    return ({
        "job_id": job_id, "request_id": rid, "artifact_verified_at": recorded.isoformat() if recorded else None,
        "reserved_cents": reservation["reservedCents"], "ledger": ledger,
        "billing_check": ("finished" if outcome is not None else "in_progress_or_uncertain" if claim is not None else "not_started"),
        "actual_cents": reservation["actualCents"] if receipt_present else None,
    }, basis)


def _manual_request(table, job_id, basis, now=None):
    row = _maybe(table, MANUAL_REQUEST_PARTITION, job_id)
    if row is None:
        return None
    when = _timestamp(row.get("requestedAt"))
    if (row.get("PartitionKey") != MANUAL_REQUEST_PARTITION
            or when is None or row.get("state") != "requested"
            or type(row.get("artifactBytes")) is not int
            or not canonical(row.get("actorId"))
            or (basis is not None and any(row.get(k) != v for k, v in basis.items()))):
        raise ValueError("Unbound Admin settlement request")
    if now is not None and not now - MANUAL_REQUEST_TTL <= when <= now:
        raise ValueError("Admin settlement request window expired")
    return row


def snapshot(table, job, *, admin_enabled=False):
    result, basis = _inspect(table, job)
    if result is None:
        return None
    jid = result["job_id"]
    scope = {
        "RowKey": jid, "projectId": job["projectId"], "ownerId": job["createdBy"],
        "providerRequestId": result["request_id"], "artifactSha256": job["artifactSha256"],
        "artifactBytes": job["artifactBytes"],
    }
    manual = _manual_request(table, jid, scope)
    if manual is not None:
        auto, auto_outcome = _attempt(table, scope, PARTITION, OUTCOME_PARTITION)
        if (auto is None or auto_outcome is None or auto_outcome.get("ledger") != "not_written"
                or manual.get("autoAttemptId") != auto["attemptId"]
                or manual.get("actorId") != job["createdBy"]
                or _timestamp(manual["requestedAt"]) < _timestamp(auto_outcome["checkedAt"])):
            raise ValueError("Admin request does not match a safe automatic attempt")
    claim, outcome = _attempt(table, scope, MANUAL_PARTITION, MANUAL_OUTCOME_PARTITION)
    if claim is not None and (manual is None or _timestamp(claim["claimedAt"]) < _timestamp(manual["requestedAt"])):
        raise ValueError("Manual claim does not follow its request")
    if (claim or outcome) and manual is None:
        raise ValueError("Missing Admin settlement request")
    if result["ledger"] != "committed" and (claim is not None and
            (outcome is None or outcome["ledger"] != "not_written")):
        result["ledger"] = "uncertain"
    if outcome is not None:
        result["admin_check"] = "finished"
    elif claim is not None:
        result["admin_check"] = "in_progress_or_uncertain"
    elif manual is not None:
        expired = _timestamp(manual["requestedAt"]) < _now() - MANUAL_REQUEST_TTL
        result["admin_check"] = "expired" if expired else "queued"
    else:
        result["admin_check"] = "not_requested"
    result["can_verify_and_settle"] = admin_enabled is True and basis is not None and manual is None
    return result


def request_manual(table, job, actor_id, request_id):
    _, basis = _inspect(table, job)
    if (basis is None or not canonical(actor_id) or basis["providerRequestId"] != request_id
            or _manual_request(table, basis["RowKey"], basis) is not None
            or any(_attempt(table, basis, MANUAL_PARTITION, MANUAL_OUTCOME_PARTITION))):
        raise ValueError("Admin settlement request not available")
    table.create_entity(entity={
        **basis, "PartitionKey": MANUAL_REQUEST_PARTITION, "actorId": actor_id,
        "requestedAt": _now().isoformat(), "state": "requested",
    }, retry_total=0, permit_redirects=False)


def manual_authorized(table, job, now, authorize_actor):
    _, basis = _inspect(table, job)
    if basis is None:
        return False
    request = _manual_request(table, basis["RowKey"], basis, now)
    if request is None or authorize_actor(request["actorId"]) is not True:
        return False
    auto_outcome = _maybe(table, OUTCOME_PARTITION, basis["RowKey"])
    return (auto_outcome is not None and auto_outcome.get("attemptId") == basis["autoAttemptId"]
            and auto_outcome.get("ledger") == "not_written"
            and _timestamp(auto_outcome.get("checkedAt")) is not None
            and _timestamp(request["requestedAt"]) >= _timestamp(auto_outcome["checkedAt"]))
