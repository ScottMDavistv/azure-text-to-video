"""Dormant, internal original-attempt journal. No provider calls or send authority.

The hosting adapter is responsible for authorizing actors and independently
attesting observations. A typed observation is not by itself a provider
receipt. This module exposes no HTTP, queue, credential or render entry point.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid4

from deadline_send import DeadlineSend
from finance_controls import FinanceConflict, FinanceDenied, PARTITION, commit, create, replace, scope_key
from long_video_attempt_proof import (
    AttemptHeld, _KIND, _binding, _id_ok, _key, _need, _request, _same, _transition, _utc, prove_attempt,
)
from long_video_reservations import AdmissionRejected, _counter, utc_now, valid_digest
from long_video_settlement import SettlementHeld, _cancel_view, _original, _parent, _progress, _read
from paid_admission import available_cents, duration_key


@dataclass(frozen=True, slots=True)
class ServerObservation:
    project_id: str
    owner_id: str
    quote_id: str
    quote_digest: str
    position: int
    attempt_id: str
    request_id: str
    observed_at: str
    outcome: str  # accepted, completed, failed


_FRESHNESS = timedelta(minutes=5)


def _allowed(check, *args, reason):
    try:
        permitted = check(*args) is True
    except Exception:
        permitted = False
    _need(permitted, reason)


def _now(clock):
    value = clock()
    _need(isinstance(value, datetime) and value.utcoffset() == timedelta(0), "attempt_time_unverified")
    return value


def _window(deadline, clock):
    n = _now(clock)
    _need(isinstance(deadline, datetime) and deadline.utcoffset() == timedelta(0)
          and timedelta(seconds=3) <= deadline - n <= timedelta(seconds=60),
          "attempt_window_closed")
    return n


def _context(table, project, owner, quote_id, position):
    try:
        plan, scope, _ = _original(table, project, owner, quote_id, position)
        parent = _parent(table, plan)
        bits, _, _ = _progress(parent, plan)
        cancelled = _cancel_view(table, plan, parent, bits)
    except SettlementHeld:
        raise AttemptHeld("attempt_parent_unverified") from None
    _need(plan.concurrency == 1, "attempt_sequential_plan_required")
    return plan, scope, parent, bits, cancelled


def _take(table, key, *, optional=False):
    try:
        return _read(table, key, optional=optional)
    except SettlementHeld:
        raise AttemptHeld("attempt_journal_unverified") from None


def _get(table, scope, parent, *, optional=False):
    row = _take(table, _key(scope), optional=optional)
    if row is not None:
        prove_attempt(lambda key: _take(table, key), scope, parent, row)
    return row


def _status(row):
    return {"state": "intent_unconfirmed" if row["state"] == "intent" else row["state"],
            "position": row["position"], "attempt_id": row["attemptId"],
            "outcome": row.get("outcome"), "submission_authorized": False,
            "automatic_retry_allowed": False}


def _commit(table, actions, deadline, clock, *, retry_conflict=False):
    try:
        commit(table, actions, send_guard=DeadlineSend(deadline, clock=clock))
    except FinanceConflict:
        if retry_conflict:
            raise
        raise AttemptHeld("attempt_write_unconfirmed") from None
    except FinanceDenied:
        raise AttemptHeld("attempt_write_unconfirmed") from None


def _limits(table, plan, bits):
    remaining = [shot for i, shot in enumerate(plan.shots) if not bits & (1 << i)]
    rows = [_take(table, scope_key(plan.project_id)), _take(table, scope_key()),
            _take(table, duration_key(plan.project_id))]
    cents, seconds = (sum(getattr(shot, field) for shot in remaining)
                      for field in ("estimated_cents", "duration_s"))
    try:
        for row in rows[:2]:
            available_cents(row)
            _need(row["reservedCents"] >= cents, "attempt_hold_unverified")
        used, reserved, ceiling = (_counter(rows[2].get(field)) for field in (
            "usedSeconds", "reservedSeconds", "ceilingSeconds"))
        _need(reserved >= seconds and used + reserved <= ceiling, "attempt_hold_unverified")
    except (AdmissionRejected, FinanceDenied):
        raise AttemptHeld("attempt_hold_unverified") from None
    return [replace(row) for row in rows]  # exact ETags; no financial change


def read_original(table, *, project, owner, quote_id, position, may_read):
    """Status only. An intent with no proven acceptance is permanently unknown here."""
    args = (project, owner, quote_id, position)
    _allowed(may_read, *args, reason="attempt_read_denied")
    _, scope, parent, _, cancelled = _context(table, *args)
    _need(not (cancelled.bits & (1 << (position - 1))), "attempt_slot_released")
    row = _get(table, scope, parent)
    _allowed(may_read, *args, reason="attempt_read_denied")
    return _status(row)


def claim_original(table, *, project, owner, quote_id, position, deadline, may_claim, clock=utc_now):
    """Create one slot in sequence; do not execute a provider request."""
    args = (project, owner, quote_id, position)
    _allowed(may_claim, *args, reason="attempt_claim_denied")
    n = _window(deadline, clock)
    plan, scope, parent, bits, cancelled = _context(table, *args)
    _need(cancelled.phase == "open", "attempt_parent_cancelled")
    _need(_utc(parent.get("approvedAt")) <= n, "attempt_time_unverified")
    _need(not (bits & (1 << (position - 1))) and _get(table, scope, parent, optional=True) is None,
          "attempt_slot_already_claimed")
    actions = [replace(parent), *_limits(table, plan, bits)]
    if position > 1:
        prior = _get(table, {**scope, "position": position - 1}, parent, optional=True)
        _need(prior is not None and prior.get("state") in ("terminal", "settled")
              and prior.get("outcome") == "completed"
              and _utc(prior["terminalObservedAt"]) <= n, "attempt_wait_for_previous")
        actions.append(replace(prior))
    row = {**scope, "PartitionKey": PARTITION, "RowKey": _key(scope), "kind": _KIND,
           "schemaVersion": 1, "attemptId": str(uuid4()), "submittedIntentAt": n.isoformat(),
           "state": "intent"}
    _allowed(may_claim, *args, reason="attempt_claim_denied")
    _commit(table, [*actions, create(row)], deadline, clock)
    seen = _get(table, scope, parent)
    _need(set(seen) == set(row) and _same(seen, row), "attempt_write_unconfirmed")
    return _status(seen)


def record_observation(table, observation, *, deadline, may_record, attest, clock=utc_now):
    """Retry a definite ETag rejection once; an uncertain send is read-back only."""
    args = dict(deadline=deadline, may_record=may_record, attest=attest, clock=clock)
    for retry in (False, True):
        try:
            return _record_observation(table, observation, **args)
        except FinanceConflict:
            if retry:
                raise AttemptHeld("attempt_observation_contention") from None


def _record_observation(table, observation, *, deadline, may_record, attest, clock):
    """Write one exact observation from a separately trusted server adapter.

    This function deliberately cannot submit. Existing accepted and terminal
    observations are immutable; repeated exact observations only re-read.
    """
    _need(type(observation) is ServerObservation and _request(observation.request_id)
          and _id_ok(observation.attempt_id) and valid_digest(observation.quote_digest)
          and type(observation.outcome) is str and observation.outcome in ("accepted", "completed", "failed"),
          "attempt_observation_unverified")
    o = observation
    args = (o.project_id, o.owner_id, o.quote_id, o.position)
    _allowed(may_record, *args, reason="attempt_record_denied")
    n = _now(clock)
    _, scope, parent, _, cancelled = _context(table, *args)
    _need(not (cancelled.bits & (1 << (o.position - 1))), "attempt_slot_released")
    row = _get(table, scope, parent)
    at = _utc(o.observed_at)
    _need(row["attemptId"] == o.attempt_id and row["quoteDigest"] == o.quote_digest
          and _utc(row["submittedIntentAt"]) <= at <= n, "attempt_observation_unverified")
    _allowed(attest, o, reason="attempt_observation_untrusted")

    if o.outcome == "accepted":
        changes = {"providerRequestId": o.request_id, "acceptedObservedAt": o.observed_at}
        if row["state"] != "intent":
            _need(_same(row, changes), "attempt_observation_conflict")
            _allowed(may_record, *args, reason="attempt_record_denied")
            return _status(row)
        updated = {**changes, "state": "accepted"}
        binding = _binding(scope, o.attempt_id, o.request_id, o.observed_at)
        # Create, never upsert. Ambiguous or already owned IDs do not authorize a second write.
        actions = [replace(row, **updated), create(binding)]
    else:
        _need(row["state"] in ("accepted", "terminal", "settled") and
              row["providerRequestId"] == o.request_id and
              _utc(row["acceptedObservedAt"]) <= at, "attempt_acceptance_required")
        changes = {"terminalObservedAt": o.observed_at, "outcome": o.outcome}
        if row["state"] != "accepted":
            _need(_same(row, changes), "attempt_observation_conflict")
            _allowed(may_record, *args, reason="attempt_record_denied")
            return _status(row)
        updated = {**changes, "state": "terminal"}
        actions = [replace(row, **updated)]

    _window(deadline, clock)
    _need(at >= deadline - _FRESHNESS, "attempt_observation_stale")
    pin = _transition(scope, o.attempt_id, o.request_id, o.observed_at, o.outcome, state="recorded")
    # Any pre-existing legacy, non-recorded latch stays held. New transitions
    # commit their marker, state and (for acceptance) unique request binding together.
    _need(_take(table, pin["RowKey"], optional=True) is None, "attempt_write_unconfirmed")
    _allowed(may_record, *args, reason="attempt_record_denied")
    _commit(table, [*actions, create(pin)], deadline, clock, retry_conflict=True)
    seen = _get(table, scope, parent)
    _need(_same(seen, {**updated, "attemptId": o.attempt_id,
                       "providerRequestId": o.request_id}), "attempt_write_unconfirmed")
    return _status(seen)
