"""Dormant LV-08 accounting for original shots only.

Internal composition must independently authenticate both provider captures and
provide access to the authoritative terminal attempt journal in this partition.
Nothing here creates an attempt, calls Fal, grants rights, or settles a replacement.
After an uncertain write use read_settlement, never an automatic resend.
"""

from datetime import datetime, timedelta
import re
from uuid import uuid4

from azure.core.exceptions import AzureError, ResourceNotFoundError

from deadline_send import DeadlineSend
from finance_controls import (
    AmbiguousCommit, FinanceConflict, FinanceDenied, PARTITION, audit, commit,
    create, replace, scope_key,
)
from finance_recovery import provider_request_key, receipt_key
from long_video_attempt_proof import AttemptHeld, _same, prove_attempt
from long_video_billing import AttemptBinding, ChargeHeld, verify_shot
from long_video_cancel_proof import CancellationHeld, prove_cancellation
from long_video_plan import MAX_SHOTS_IN_REQUEST
from long_video_reservations import (
    AdmissionRejected, _counter, _id, _instant, _reservation_key,
    exact_reserved_snapshot, utc_now,
)
from paid_admission import available_cents, duration_key


class SettlementHeld(RuntimeError):
    """Fixed safe reason codes; no SDK error details, captures or prompts."""


_META = "long-video-shot-settlement-v1"
_BITSET = re.compile(r"[0-9a-f]{64}")
_COUNTERS = ("settledPositions", "verifiedCents", "billedSeconds")


def _need(condition, code):
    if not condition:
        raise SettlementHeld(code)


def _read(table, key, *, optional=False):
    try:
        row = table.get_entity(partition_key=PARTITION, row_key=key)
    except ResourceNotFoundError:
        if optional:
            return None
        raise SettlementHeld("settlement_record_missing") from None
    except AzureError:
        raise SettlementHeld("settlement_read_unavailable") from None
    etag = (getattr(row, "metadata", None) or {}).get("etag")
    _need(_same(row, {"PartitionKey": PARTITION, "RowKey": key})
          and type(etag) is str and bool(etag) and etag != "*", "settlement_record_unverified")
    return row


def _original(table, project, owner, quote_id, position):
    _need(type(position) is int and 1 <= position <= MAX_SHOTS_IN_REQUEST, "invalid_shot_position")
    try:
        q = exact_reserved_snapshot(table, project=project, owner=owner, quote_id=quote_id)
    except (AdmissionRejected, AzureError, FinanceDenied):
        raise SettlementHeld("reservation_unverified") from None
    _need(position <= len(q.shots), "invalid_shot_position")
    scope = {"projectId": q.project_id, "ownerId": q.owner_id, "quoteId": q.quote_id,
             "quoteDigest": q.quote_digest, "planDigest": q.plan_digest, "position": position}
    return q, scope, f"{q.quote_id}:{position}"


def _attempt(table, scope, suffix, parent):
    row = _read(table, "long-active-attempt:" + suffix)
    _need(row.get("state") in ("terminal", "settled"), "terminal_attempt_unverified")
    try:
        proof = prove_attempt(lambda key: _read(table, key), scope, parent, row)
    except (AttemptHeld, SettlementHeld):
        raise SettlementHeld("terminal_journal_unverified") from None
    return row, proof


def _progress(parent, q):
    vals = tuple(parent.get(k) for k in _COUNTERS)
    text, cents, seconds = vals
    _need(type(text) is str and _BITSET.fullmatch(text), "parent_settlement_invalid")
    applied = int(text, 16)
    _need(applied < 1 << len(q.shots), "parent_settlement_invalid")
    counted = [shot for index, shot in enumerate(q.shots) if applied & (1 << index)]
    _need(type(cents) is int and 0 <= cents <= sum(s.estimated_cents for s in counted)
          and type(seconds) is int and 0 <= seconds <= sum(s.duration_s for s in counted),
          "parent_settlement_invalid")
    return applied, cents, seconds


def _parent(table, q):
    hold = _read(table, _reservation_key(q.quote_id))
    _need(_same(hold, {"schemaVersion": 1, "kind": "long-video-parent-v1", "state": "reserved",
                       "currency": "USD", "quoteId": q.quote_id, "reservationId": q.quote_id,
                       "quoteDigest": q.quote_digest, "planDigest": q.plan_digest,
                       "projectId": q.project_id, "ownerId": q.owner_id, "shotCount": len(q.shots),
                       "reservedCents": q.estimated_cents, "reservedSeconds": q.total_seconds}),
          "reservation_unverified")
    return hold


def _cancel_view(table, q, hold, settled_bits):
    try:
        return prove_cancellation(lambda key: _read(table, key, optional=True), q, hold, settled_bits)
    except CancellationHeld:
        raise SettlementHeld("original_cancellation_unverified") from None


def _finance(table, q, hold, shot, *, actual_cents, released):
    prior, total_cents, total_seconds = _progress(hold, q)
    remaining = [s for i, s in enumerate(q.shots) if not ((prior | released) & (1 << i))]
    held_cents = sum(s.estimated_cents for s in remaining)
    held_seconds = sum(s.duration_s for s in remaining)
    updates = []
    try:
        for key in (scope_key(q.project_id), scope_key()):
            limit = _read(table, key)
            available_cents(limit)
            _need(limit["reservedCents"] >= held_cents, "shared_hold_inconsistent")
            updates.append(replace(limit, reservedCents=limit["reservedCents"] - shot.estimated_cents,
                                   spentCents=limit["spentCents"] + actual_cents))
        duration = _read(table, duration_key(q.project_id))
        used, reserved, ceiling = (_counter(duration.get(k))
                                   for k in ("usedSeconds", "reservedSeconds", "ceilingSeconds"))
        _need(reserved >= held_seconds and used + reserved <= ceiling, "shared_hold_inconsistent")
    except (AdmissionRejected, FinanceDenied):
        raise SettlementHeld("shared_hold_inconsistent") from None
    # Like the legacy settled-attempt policy, an attempted shot consumes
    # the authorized duration quota even with an explicit zero USD charge.
    # Provider billed seconds are tracked separately.
    updates.append(replace(duration, reservedSeconds=reserved - shot.duration_s,
                           usedSeconds=used + shot.duration_s))
    return (prior, total_cents, total_seconds), updates


def _shared_rows(fields):
    req = provider_request_key("fal", fields["providerRequestId"])
    rec = receipt_key("fal", fields["providerReceiptId"])
    common = {**fields, "PartitionKey": PARTITION, "provider": "fal", "jobId": fields["attemptId"]}
    return ({**common, "RowKey": req, "receiptKey": rec},
            {**common, "RowKey": rec, "receiptId": fields["providerReceiptId"]})


def _record(scope, attempt, charge, operation):
    return {**scope, "schemaVersion": 1, "kind": _META, "operationId": operation,
            "attemptId": charge.attempt_id, "providerRequestId": charge.request_id,
            "providerReceiptId": charge.receipt_id, "actualCents": charge.cents,
            "billedSeconds": charge.billed_seconds, "outcome": charge.terminal_state,
            "submittedIntentAt": attempt["submittedIntentAt"]}


def _verified_settlement(table, *, project, owner, quote_id, position):
    """Read exact jointly committed evidence. A miss never authorizes a send."""
    q, scope, suffix = _original(table, project, owner, quote_id, position)
    key = "long-settle-intent:" + suffix
    marker = _read(table, key, optional=True)
    _need(marker is not None and _same(marker, {**scope, "schemaVersion": 1, "kind": _META,
                                              "state": "settled"}), "settlement_unconfirmed")
    parent_hold = _parent(table, q)
    attempt, attempt_proof = _attempt(table, scope, suffix, parent_hold)
    names = ("operationId", "attemptId", "providerRequestId", "providerReceiptId",
             "actualCents", "billedSeconds", "outcome", "submittedIntentAt")
    fields = {**scope, "schemaVersion": 1, "kind": _META, **{k: marker.get(k) for k in names}}
    shot = q.shots[position - 1]
    cents, billed = fields["actualCents"], fields["billedSeconds"]
    try:
        _id(fields["operationId"])
        request, receipt = _shared_rows(fields)
    except (AdmissionRejected, FinanceDenied):
        raise SettlementHeld("settlement_unconfirmed") from None
    _need(type(cents) is int and (cents == shot.estimated_cents
          or cents == 0 and fields["outcome"] == "failed")
          and type(billed) is int and billed == (shot.duration_s if cents else 0)
          and _same(attempt, {**{k: fields[k] for k in names}, "state": "settled"}),
          "settlement_unconfirmed")
    parent_bits, parent_cents, parent_billed = _progress(parent_hold, q)
    cancelled = _cancel_view(table, q, parent_hold, parent_bits)
    _need(parent_bits & (1 << (position - 1)) and parent_cents >= cents and parent_billed >= billed,
          "settlement_unconfirmed")
    settlement_proof = [marker]
    for expected in (request, receipt):
        linked = _read(table, expected["RowKey"])
        _need(_same(linked, expected), "settlement_unconfirmed")
        settlement_proof.append(linked)
    audit_row = _read(table, "audit:" + fields["operationId"])
    _need(_same(audit_row, {"eventType": "long_video_shot_settled", "quoteId": q.quote_id,
                            "projectId": q.project_id, "position": position, "amountCents": cents}),
          "settlement_unconfirmed")
    public = {"state": "settled", "quote_id": q.quote_id, "position": position,
              "actual_cents": cents, "billed_seconds": billed,
              "all_original_shots_settled": parent_bits == (1 << len(q.shots)) - 1,
              "submission_authorized": False, "automatic_retry_allowed": False}
    return q, attempt, parent_hold, (*attempt_proof, *settlement_proof, audit_row), public, cancelled.phase


def read_settlement(table, *, project, owner, quote_id, position):
    """Read exact jointly committed evidence. A miss never authorizes a send."""
    return _verified_settlement(table, project=project, owner=owner, quote_id=quote_id, position=position)[4]


def settled_failed_attempt(table, *, project, owner, quote_id, position):
    """Return the verified failed attempt, parent, and proof entities with their ETags."""
    plan, attempt, parent_hold, proof, _, cancel_phase = _verified_settlement(
        table, project=project, owner=owner, quote_id=quote_id, position=position)
    _need(attempt["outcome"] == "failed", "original_attempt_did_not_fail")
    return plan, attempt, parent_hold, proof, cancel_phase


def settle_original(table, *, project, owner, quote_id, position, request_capture,
                    billing_capture, deadline, clock=utc_now):
    """Retry only one definite ETag rejection, rereading all proofs and limits."""
    args = dict(project=project, owner=owner, quote_id=quote_id, position=position,
                request_capture=request_capture, billing_capture=billing_capture, deadline=deadline, clock=clock)
    for retry in (False, True):
        try:
            return _settle(table, **args)
        except FinanceConflict:
            if retry:
                raise SettlementHeld("settlement_contention_held") from None


def _settle(table, *, project, owner, quote_id, position, request_capture, billing_capture, deadline, clock):
    q, scope, suffix = _original(table, project, owner, quote_id, position)
    key = "long-settle-intent:" + suffix
    existing = _read(table, key, optional=True)
    if existing is not None:
        # Includes attempted/unknown/failed sends. Can only verify a committed receipt.
        return read_settlement(table, project=project, owner=owner, quote_id=quote_id, position=position)
    hold = _parent(table, q)
    prior, _, _ = _progress(hold, q)
    cancelled = _cancel_view(table, q, hold, prior)
    bit = 1 << (position - 1)
    _need(not (cancelled.bits & bit), "released_shot_cannot_settle")
    attempt, attempt_proof = _attempt(table, scope, suffix, hold)
    _need(attempt["state"] == "terminal", "settlement_unconfirmed")
    now = clock()
    _need(isinstance(now, datetime) and now.utcoffset() == timedelta(0)
          and isinstance(deadline, datetime) and deadline.utcoffset() == timedelta(0)
          and timedelta(seconds=4) <= deadline - now <= timedelta(seconds=60),
          "settlement_window_invalid")
    binding = AttemptBinding(q.quote_id, q.quote_digest, q.project_id, q.owner_id, position,
                             attempt["attemptId"], attempt.get("providerRequestId"),
                             attempt["submittedIntentAt"], attempt["outcome"])
    try:
        charge = verify_shot(q, binding, request_capture, billing_capture, now=now)
        projected = verify_shot(q, binding, request_capture, billing_capture, now=deadline)
    except ChargeHeld:
        raise SettlementHeld("verified_charge_required") from None
    _need(projected == charge, "verified_charge_required")
    try:
        _need(_instant(hold.get("approvedAt")) <= _instant(attempt["submittedIntentAt"])
              <= _instant(attempt["terminalObservedAt"]) <= now,
              "terminal_attempt_unverified")
    except AdmissionRejected:
        raise SettlementHeld("terminal_attempt_unverified") from None
    shot = q.shots[position - 1]
    (bits, parent_cents, parent_billed), updates = _finance(
        table, q, hold, shot, actual_cents=charge.cents, released=cancelled.bits)
    _need(not bits & bit, "settlement_unconfirmed")
    operation = str(uuid4())
    fields = _record(scope, attempt, charge, operation)
    shared = _shared_rows(fields)
    _need(all(_read(table, row["RowKey"], optional=True) is None for row in shared),
          "provider_charge_already_claimed")
    # The unique settlement marker commits with the counters and proof rows.
    # A rejected batch (or a crash before the send) cannot strand a claim.
    marker = {**fields, "PartitionKey": PARTITION, "RowKey": key, "state": "settled"}
    parent_update = replace(hold, settledPositions=f"{bits | bit:064x}",
                            verifiedCents=parent_cents + charge.cents,
                            billedSeconds=parent_billed + charge.billed_seconds)
    try:
        commit(table, [*updates, parent_update, *(replace(row) for row in (*attempt_proof, *cancelled.rows)),
                       replace(attempt, state="settled", **{k: fields[k] for k in (
                           "operationId", "providerReceiptId", "actualCents", "billedSeconds")}),
                       create(marker), *(create(row) for row in shared),
                       create(audit("long_video_shot_settled", op_id=operation, quoteId=q.quote_id,
                                    projectId=q.project_id, position=position, amountCents=charge.cents))],
               op_id=operation, send_guard=DeadlineSend(deadline, clock=clock))
    except AmbiguousCommit:
        raise SettlementHeld("settlement_unconfirmed") from None
    except FinanceConflict:
        raise
    except FinanceDenied:
        # A concurrent creator may own the exact same operation. Read it, never
        # reconcile a different request or try a second write on a create collision.
        if _read(table, key, optional=True) is not None:
            return read_settlement(table, project=project, owner=owner, quote_id=quote_id, position=position)
        raise SettlementHeld("settlement_rejected_held") from None
    return read_settlement(table, project=project, owner=owner, quote_id=quote_id, position=position)
