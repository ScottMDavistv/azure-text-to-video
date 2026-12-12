"""Original-shot cancellation: fences future claims and releases only unattempted holds."""

from datetime import datetime, timedelta
from uuid import uuid4

from deadline_send import DeadlineSend
from finance_controls import (
    PARTITION, AmbiguousCommit, FinanceConflict, FinanceDenied, audit, commit, create, replace, scope_key,
)
from long_video_attempt_proof import AttemptHeld, _key, _same, prove_attempt
from long_video_cancel_proof import (
    CancellationHeld, cancel_audit_fields, cancellation_scope, cancel_totals, prove_cancellation,
)
from long_video_reservations import AdmissionRejected, _counter, _instant, utc_now
from long_video_settlement import SettlementHeld, _original, _parent, _progress, _read
from paid_admission import available_cents, duration_key


def _guard(ok, code):
    if not ok:
        raise CancellationHeld(code)


def _authorize(check, project, owner, quote_id):
    try:
        allowed = check(project, owner, quote_id) is True
    except Exception:
        allowed = False
    _guard(allowed, "original_cancel_denied")


def _window(deadline, clock):
    now = clock()
    _guard(isinstance(now, datetime) and now.utcoffset() == timedelta(0)
           and isinstance(deadline, datetime) and deadline.utcoffset() == timedelta(0)
           and timedelta(seconds=4) <= deadline - now <= timedelta(seconds=60),
           "original_cancel_window_closed")
    return now


def _context(table, project, owner, quote_id):
    try:
        plan, scope, _ = _original(table, project, owner, quote_id, 1)
        parent = _parent(table, plan)
        settled, _, _ = _progress(parent, plan)
        state = prove_cancellation(lambda key: _read(table, key, optional=True), plan, parent, settled)
    except SettlementHeld:
        raise CancellationHeld("original_cancel_parent_unverified") from None
    _guard(plan.concurrency == 1, "original_cancel_sequential_plan_required")
    scope.pop("position")
    return plan, scope, parent, settled, state


def _send(table, actions, deadline, clock):
    try:
        commit(table, actions, send_guard=DeadlineSend(deadline, clock=clock))
    except FinanceConflict:
        raise
    except FinanceDenied:
        raise CancellationHeld("original_cancel_write_unconfirmed") from None


def _status(state):
    return {"state": {"open": "not_cancelled", "requested": "cancellation_requested",
                      "released": "cancelled"}[state.phase],
            "released_cents": state.cents, "released_seconds": state.seconds,
            "released_shots": state.bits.bit_count() if state.phase == "released" else None,
            "running_attempts_stopped": False, "submission_authorized": False,
            "automatic_retry_allowed": False}


def read_cancellation(table, *, project, owner, quote_id, may_read):
    _authorize(may_read, project, owner, quote_id)
    state = _context(table, project, owner, quote_id)[4]
    _authorize(may_read, project, owner, quote_id)
    return _status(state)


def _unattempted(table, plan, scope, parent, settled, deadline, clock):
    bits = 0
    try:
        for i in range(len(plan.shots)):
            _window(deadline, clock)
            source = {**scope, "position": i + 1}
            row = _read(table, _key(source), optional=True)
            done = bool(settled & (1 << i))
            if row is None:
                _guard(not done, "original_cancel_inventory_unverified")
                bits |= 1 << i
            else:
                # Even an intent with no response prevents this position from
                # being released. Never search provider history to infer absence.
                prove_attempt(lambda key: _read(table, key), source, parent, row)
                _guard(done == (row["state"] == "settled"), "original_cancel_inventory_unverified")
    except (SettlementHeld, AttemptHeld):
        raise CancellationHeld("original_cancel_inventory_unverified") from None
    return bits


def _refund(table, plan, settled, released):
    existing = cancel_totals(plan, ((1 << len(plan.shots)) - 1) ^ settled)
    release = cancel_totals(plan, released)
    actions = []
    try:
        for key in (scope_key(plan.project_id), scope_key()):
            row = _read(table, key)
            available_cents(row)
            _guard(row["reservedCents"] >= existing["releasedCents"], "original_cancel_funds_unverified")
            actions.append(replace(row, reservedCents=row["reservedCents"] - release["releasedCents"]))
        row = _read(table, duration_key(plan.project_id))
        used, reserved, ceiling = (_counter(row.get(k)) for k in (
            "usedSeconds", "reservedSeconds", "ceilingSeconds"))
        _guard(reserved >= existing["releasedSeconds"] and used + reserved <= ceiling,
               "original_cancel_funds_unverified")
        actions.append(replace(row, reservedSeconds=reserved - release["releasedSeconds"]))
    except (SettlementHeld, AdmissionRejected, FinanceDenied):
        raise CancellationHeld("original_cancel_funds_unverified") from None
    return actions, release


def cancel_original(table, *, project, owner, quote_id, deadline, may_cancel, clock=utc_now):
    """Allow a fresh, bounded scan after a definite conflict. Never retry an unknown write."""
    args = dict(project=project, owner=owner, quote_id=quote_id, deadline=deadline,
                may_cancel=may_cancel, clock=clock)
    for retry in (False, True):
        try:
            return _cancel(table, **args)
        except FinanceConflict:
            if retry:
                raise CancellationHeld("original_cancel_contention") from None


def _cancel(table, *, project, owner, quote_id, deadline, may_cancel, clock):
    _authorize(may_cancel, project, owner, quote_id)
    plan, scope, parent, settled, state = _context(table, project, owner, quote_id)
    if state.phase != "open":
        # Old two-phase records cannot be interpreted as failed writes after a
        # lost acknowledgment. No released funds are reported for a pending fence.
        _authorize(may_cancel, project, owner, quote_id)
        return _status(state)
    # 5.0.1: once the final publication is fenced (every original settled), a
    # cancel can release nothing and must not race the final commit. Refuse
    # explicitly. The fence and this cancel both condition on the parent ETag.
    _guard(_publication_intent(table, plan) is None, "original_cancel_publication_committed")
    n = _window(deadline, clock)
    try:
        _guard(_instant(parent["approvedAt"]) <= n, "original_cancel_parent_unverified")
    except (AdmissionRejected, KeyError):
        raise CancellationHeld("original_cancel_parent_unverified") from None
    operation = str(uuid4())
    # Every operation that can add a claim or change settled slots updates
    # this same parent ETag. Reading inventory first is safe: a claim that
    # lands before the release invalidates the batch, and later claims see the
    # cancellation or fail the parent ETag. Inventory rows need not fit a batch.
    released = _unattempted(table, plan, scope, parent, settled, deadline, clock)
    finance, totals = _refund(table, plan, settled, released)
    raw = f"{released:064x}"
    fields = {**cancellation_scope(plan, operation, n.isoformat()), "state": "released",
              "releasedPositions": raw, **totals}
    audit_data = cancel_audit_fields(fields)
    event = audit_data.pop("eventType")
    _authorize(may_cancel, project, owner, quote_id)
    _window(deadline, clock)
    _send(table, [*finance, replace(parent, cancelState="released", cancelOperationId=operation,
                                    cancelRequestedAt=n.isoformat(), releasedPositions=raw),
                  create(fields), create(audit(event, op_id=operation, **audit_data))], deadline, clock)
    seen = _context(table, project, owner, quote_id)[4]
    _guard(seen.phase == "released" and set(seen.rows[0]) == set(fields)
           and _same(seen.rows[0], fields), "original_cancel_write_unconfirmed")
    return _status(seen)


# --------------------------------------------------------------------------
# 5.0.1: coordinate the final private publication with cancellation
# --------------------------------------------------------------------------

_PUBLISH_KIND = "long-video-publication-intent-v1"


def _intent_key(quote_id):
    return "long-publish-intent:" + quote_id


def _publication_intent(table, plan):
    try:
        row = _read(table, _intent_key(plan.quote_id), optional=True)
    except SettlementHeld:
        raise CancellationHeld("publication_intent_unverified") from None
    if row is not None:
        _guard(_same(row, _intent_row(plan)), "publication_intent_unverified")
    return row


def _intent_row(plan):
    return {"PartitionKey": PARTITION, "RowKey": _intent_key(plan.quote_id), "schemaVersion": 1,
            "kind": _PUBLISH_KIND, "projectId": plan.project_id, "ownerId": plan.owner_id,
            "quoteId": plan.quote_id, "quoteDigest": plan.quote_digest, "planDigest": plan.plan_digest}


def fence_publication(table, *, project, owner, quote_id, deadline, may_publish, clock=utc_now):
    """Durable one-way intent to publish, committed against the parent ETag.

    Requires every original settled and no cancellation. A cancellation that
    commits first makes this batch fail; one that arrives later is refused with
    original_cancel_publication_committed. An unknown write is read back only.
    """
    _authorize(may_publish, project, owner, quote_id)
    plan, _, parent, settled, state = _context(table, project, owner, quote_id)
    _guard(state.phase == "open", "publication_plan_cancelled")
    _guard(settled == (1 << len(plan.shots)) - 1, "publication_plan_unsettled")
    if _publication_intent(table, plan) is not None:
        return {"state": "publication_fenced", "submission_authorized": False}
    _window(deadline, clock)
    _authorize(may_publish, project, owner, quote_id)
    try:
        commit(table, [replace(parent), create(_intent_row(plan))], send_guard=DeadlineSend(deadline, clock=clock))
    except FinanceConflict:
        raise CancellationHeld("publication_fence_contention") from None
    except AmbiguousCommit:
        pass  # Read back the exact row; absence is not proof the write failed.
    except FinanceDenied:
        raise CancellationHeld("publication_fence_rejected") from None
    plan, _, _, _, state = _context(table, project, owner, quote_id)
    _guard(_publication_intent(table, plan) is not None, "publication_fence_unconfirmed")
    return {"state": "publication_fenced", "submission_authorized": False}
