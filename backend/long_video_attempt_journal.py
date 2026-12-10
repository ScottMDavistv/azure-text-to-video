"""Dormant, internal original-attempt journal. No provider calls or send authority.

The hosting adapter is responsible for authorizing actors and independently
attesting observations. A typed observation is not by itself a provider
receipt. This module exposes no HTTP, queue, credential or render entry point.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from uuid import uuid4

from deadline_send import DeadlineSend
from fal_settlement_evidence import REQUEST_ID
from finance_controls import FinanceDenied, PARTITION, commit, create, replace, scope_key
from long_video_reservations import AdmissionRejected, _counter, _id, _instant, utc_now, valid_digest
from long_video_settlement import SettlementHeld, _original, _parent, _progress, _read, _same
from paid_admission import available_cents, duration_key


class AttemptHeld(RuntimeError):
    """A fixed reason code; never includes provider, storage or prompt text."""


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


_KIND = "long-video-original-attempt-v1"
_BINDING = "long-video-original-request-v1"
_OBSERVATION = "long-video-original-observation-v1"
_RECEIPT_FIELDS = {"providerRequestId", "acceptedObservedAt"}
_TERMINAL_FIELDS = {"outcome", "terminalObservedAt"}
_SETTLED_FIELDS = {"operationId", "providerReceiptId", "actualCents", "billedSeconds"}
_FRESHNESS = timedelta(minutes=5)


def _need(ok, code):
    if not ok:
        raise AttemptHeld(code)


def _allowed(check, *args, reason):
    try:
        permitted = check(*args) is True
    except Exception:
        permitted = False
    _need(permitted, reason)


def _utc(value):
    try:
        return _instant(value)
    except AdmissionRejected:
        raise AttemptHeld("attempt_time_unverified") from None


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
    except SettlementHeld:
        raise AttemptHeld("attempt_parent_unverified") from None
    _need(plan.concurrency == 1, "attempt_sequential_plan_required")
    return plan, scope, parent, bits


def _take(table, key, *, optional=False):
    try:
        return _read(table, key, optional=optional)
    except SettlementHeld:
        raise AttemptHeld("attempt_journal_unverified") from None


def _request(value):
    return type(value) is str and REQUEST_ID.fullmatch(value) is not None


def _id_ok(value):
    try:
        _id(value)
        return True
    except AdmissionRejected:
        return False


def _key(scope):
    return f'long-active-attempt:{scope["quoteId"]}:{scope["position"]}'


def _binding(scope, attempt, request, accepted):
    key = "long-original-request:" + sha256(request.lower().encode("ascii")).hexdigest()
    return {**scope, "PartitionKey": PARTITION, "RowKey": key, "schemaVersion": 1,
            "kind": _BINDING, "attemptId": attempt, "providerRequestId": request,
            "acceptedObservedAt": accepted}


def _transition(scope, attempt, request, observed_at, outcome, *, state):
    phase = "acceptance" if outcome == "accepted" else "terminal"
    key = f'long-original-observation:{scope["quoteId"]}:{scope["position"]}:{phase}'
    return {**scope, "PartitionKey": PARTITION, "RowKey": key, "schemaVersion": 1,
            "kind": _OBSERVATION, "attemptId": attempt, "providerRequestId": request,
            "observedAt": observed_at, "outcome": outcome, "state": state}


def _prove_transition(table, scope, row, seen_at, outcome):
    expected = _transition(scope, row["attemptId"], row["providerRequestId"],
                           seen_at, outcome, state="recorded")
    row = _take(table, expected["RowKey"])
    _need(set(row) == set(expected) and _same(row, expected), "attempt_observation_unverified")


def _validate(table, scope, parent, row):
    fixed = {**scope, "PartitionKey": PARTITION, "RowKey": _key(scope), "kind": _KIND,
             "schemaVersion": 1}
    _need(_same(row, fixed) and _id_ok(row.get("attemptId")), "attempt_journal_unverified")
    recorded = _utc(row.get("submittedIntentAt"))
    _need(_utc(parent.get("approvedAt")) <= recorded, "attempt_time_unverified")
    base = set(fixed) | {"attemptId", "submittedIntentAt", "state"}
    state = row.get("state")
    if state == "intent":
        _need(set(row) == base, "attempt_journal_unverified")
        return row
    _need(state in ("accepted", "terminal", "settled") and _request(row.get("providerRequestId")),
          "attempt_journal_unverified")
    accepted = _utc(row.get("acceptedObservedAt"))
    _need(recorded <= accepted, "attempt_time_unverified")
    binding = _binding(scope, row["attemptId"], row["providerRequestId"], row["acceptedObservedAt"])
    proof = _take(table, binding["RowKey"])
    _need(set(proof) == set(binding) and _same(proof, binding), "attempt_request_unverified")
    _prove_transition(table, scope, row, row["acceptedObservedAt"], "accepted")
    keys = base | _RECEIPT_FIELDS
    if state in ("terminal", "settled"):
        _need(row.get("outcome") in ("completed", "failed") and
              accepted <= _utc(row.get("terminalObservedAt")), "attempt_terminal_unverified")
        _prove_transition(table, scope, row, row["terminalObservedAt"], row["outcome"])
        keys |= _TERMINAL_FIELDS
    if state == "settled":
        keys |= _SETTLED_FIELDS
    _need(set(row) == keys, "attempt_journal_unverified")
    return row


def _get(table, scope, parent, *, optional=False):
    row = _take(table, _key(scope), optional=optional)
    return _validate(table, scope, parent, row) if row is not None else None


def _status(row):
    return {"state": "intent_unconfirmed" if row["state"] == "intent" else row["state"],
            "position": row["position"], "attempt_id": row["attemptId"],
            "outcome": row.get("outcome"), "submission_authorized": False,
            "automatic_retry_allowed": False}


def _commit(table, actions, deadline, clock):
    try:
        commit(table, actions, send_guard=DeadlineSend(deadline, clock=clock))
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
    _, scope, parent, _ = _context(table, *args)
    row = _get(table, scope, parent)
    _allowed(may_read, *args, reason="attempt_read_denied")
    return _status(row)


def claim_original(table, *, project, owner, quote_id, position, deadline, may_claim, clock=utc_now):
    """Create one slot in sequence; do not execute a provider request."""
    args = (project, owner, quote_id, position)
    _allowed(may_claim, *args, reason="attempt_claim_denied")
    n = _window(deadline, clock)
    plan, scope, parent, bits = _context(table, *args)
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
    _, scope, parent, _ = _context(table, *args)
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
    pin = _transition(scope, o.attempt_id, o.request_id, o.observed_at, o.outcome, state="claimed")
    # The latch is one-way, even if the second transmission times out before
    # a database write. Later readers may only verify a committed transition.
    _need(_take(table, pin["RowKey"], optional=True) is None, "attempt_write_unconfirmed")
    _allowed(may_record, *args, reason="attempt_record_denied")
    _commit(table, [create(pin)], deadline, clock)
    latch = _take(table, pin["RowKey"])
    _need(set(latch) == set(pin) and _same(latch, pin), "attempt_write_unconfirmed")
    _allowed(may_record, *args, reason="attempt_record_denied")
    _commit(table, [*actions, replace(latch, state="recorded")], deadline, clock)
    seen = _get(table, scope, parent)
    _need(_same(seen, {**updated, "attemptId": o.attempt_id,
                       "providerRequestId": o.request_id}), "attempt_write_unconfirmed")
    return _status(seen)
