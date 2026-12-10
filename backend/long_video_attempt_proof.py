"""Shared offline original-attempt shape and read-only proof contract."""

from hashlib import sha256

from fal_settlement_evidence import REQUEST_ID
from finance_controls import PARTITION
from long_video_reservations import AdmissionRejected, _id, _instant


class AttemptHeld(RuntimeError):
    """A fixed reason code; never includes provider, storage or prompt text."""


_KIND = "long-video-original-attempt-v1"
_BINDING = "long-video-original-request-v1"
_OBSERVATION = "long-video-original-observation-v1"
_RECEIPT_FIELDS = {"providerRequestId", "acceptedObservedAt"}
_TERMINAL_FIELDS = {"outcome", "terminalObservedAt"}
_SETTLED_FIELDS = {"operationId", "providerReceiptId", "actualCents", "billedSeconds"}


def _need(ok, code):
    if not ok:
        raise AttemptHeld(code)


def _same(row, expected):
    return all(type(row.get(k)) is type(v) and row.get(k) == v for k, v in expected.items())


def _utc(value):
    try:
        return _instant(value)
    except AdmissionRejected:
        raise AttemptHeld("attempt_time_unverified") from None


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


def _prove_transition(take, scope, row, seen_at, outcome):
    expected = _transition(scope, row["attemptId"], row["providerRequestId"],
                           seen_at, outcome, state="recorded")
    row = take(expected["RowKey"])
    _need(set(row) == set(expected) and _same(row, expected), "attempt_observation_unverified")
    return row


def prove_attempt(take, scope, parent, row):
    """Verify the exact input row; return matching stored proof rows with their ETags."""
    fixed = {**scope, "PartitionKey": PARTITION, "RowKey": _key(scope), "kind": _KIND,
             "schemaVersion": 1}
    _need(_same(row, fixed) and _id_ok(row.get("attemptId")), "attempt_journal_unverified")
    recorded = _utc(row.get("submittedIntentAt"))
    _need(_utc(parent.get("approvedAt")) <= recorded, "attempt_time_unverified")
    base = set(fixed) | {"attemptId", "submittedIntentAt", "state"}
    state = row.get("state")
    if state == "intent":
        _need(set(row) == base, "attempt_journal_unverified")
        return ()
    _need(state in ("accepted", "terminal", "settled") and _request(row.get("providerRequestId")),
          "attempt_journal_unverified")
    accepted = _utc(row.get("acceptedObservedAt"))
    _need(recorded <= accepted, "attempt_time_unverified")
    binding = _binding(scope, row["attemptId"], row["providerRequestId"], row["acceptedObservedAt"])
    proof = take(binding["RowKey"])
    _need(set(proof) == set(binding) and _same(proof, binding), "attempt_request_unverified")
    rows = [proof, _prove_transition(take, scope, row, row["acceptedObservedAt"], "accepted")]
    keys = base | _RECEIPT_FIELDS
    if state in ("terminal", "settled"):
        _need(row.get("outcome") in ("completed", "failed") and
              accepted <= _utc(row.get("terminalObservedAt")), "attempt_terminal_unverified")
        rows.append(_prove_transition(take, scope, row, row["terminalObservedAt"], row["outcome"]))
        keys |= _TERMINAL_FIELDS
    if state == "settled":
        keys |= _SETTLED_FIELDS
    _need(set(row) == keys, "attempt_journal_unverified")
    return tuple(rows)
