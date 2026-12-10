"""LV-03: offline-only persistent sequential replay rehearsal.

No public route, provider SDK, task scheduler, queue, credentials or live submit
adapter. "Submitted" below refers only to the process-local simulator. This
slice proves the durable intent boundary, not hosted orchestration.
"""

from dataclasses import dataclass
from hashlib import sha256
import json
from uuid import UUID, uuid4

from deadline_send import DeadlineSend
from finance_controls import (
    AmbiguousCommit, FinanceConflict, FinanceDenied, PARTITION, commit, create, load, replace,
)
from long_video_plan import PlanQuote
from long_video_reservations import AdmissionRejected, exact_reserved_snapshot, valid_digest


class ReplayHold(RuntimeError):
    """Fixed diagnostic code; never includes prompts or upstream text."""


_VERSION = 1
_PHASES = {"pending", "intent", "accepted", "completed", "failed"}
_CHUNK_SIZE = 16_000
_MAX_CHUNKS = 8


def _id(value):
    try:
        return type(value) is str and bool(UUID(value).int) and str(UUID(value)) == value
    except ValueError:
        return False


def _check(test, code="invalid_replay_journal"):
    if not test:
        raise ReplayHold(code)


def _basic_quote(quote):
    _check(isinstance(quote, PlanQuote) and _id(quote.quote_id) and _id(quote.project_id)
           and _id(quote.owner_id) and valid_digest(quote.quote_digest)
           and valid_digest(quote.plan_digest) and quote.concurrency == 1,
           "sequential_approved_quote_required")


def _approved(table, quote):
    _basic_quote(quote)
    try:
        stored = exact_reserved_snapshot(table, project=quote.project_id, owner=quote.owner_id,
                                         quote_id=quote.quote_id)
    except AdmissionRejected:
        raise ReplayHold("parent_reservation_unverified") from None
    _check(stored == quote, "parent_reservation_unverified")


def _identity(quote):
    return {"PartitionKey": PARTITION, "RowKey": "long-sim-replay:" + quote.quote_id,
            "schemaVersion": _VERSION, "projectId": quote.project_id, "ownerId": quote.owner_id,
            "quoteDigest": quote.quote_digest, "planDigest": quote.plan_digest}


def _encoded(cancelled, shots):
    data = json.dumps(shots, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    _check(0 < len(data) <= _CHUNK_SIZE * _MAX_CHUNKS, "replay_journal_too_large")
    chunks = [data[i:i + _CHUNK_SIZE] for i in range(0, len(data), _CHUNK_SIZE)]
    return {"cancelRequested": cancelled, "chunkCount": len(chunks),
            **{f"state{i}": part for i, part in enumerate(chunks)}}


def _pending(quote):
    return [{"position": i, "duration_s": shot.duration_s, "ceiling_cents": shot.estimated_cents,
             "phase": "pending", "attempt": None, "request": None, "artifact_sha256": None}
            for i, shot in enumerate(quote.shots, start=1)]


def _validate_row(table, quote):
    identity = _identity(quote)
    try:
        row = load(table, identity["RowKey"])
    except FinanceDenied:
        raise ReplayHold("replay_journal_unverified") from None
    _check(all(type(row.get(k)) is type(v) and row[k] == v for k, v in identity.items()))
    cancelled, count = row.get("cancelRequested"), row.get("chunkCount")
    _check(type(cancelled) is bool and type(count) is int and 1 <= count <= _MAX_CHUNKS)
    parts = [row.get(f"state{i}") for i in range(count)]
    _check(all(type(part) is str and part.isascii() and 0 < len(part) <= _CHUNK_SIZE for part in parts))
    try:
        shots = json.loads("".join(parts))
    except (ValueError, RecursionError):
        raise ReplayHold("invalid_replay_journal") from None
    plan = _pending(quote)
    _check(type(shots) is list and len(shots) == len(plan))
    attempts, requests = set(), set()
    encountered_incomplete = False
    for item, expected in zip(shots, plan):
        _check(type(item) is dict and item.keys() == expected.keys())
        for key in ("position", "duration_s", "ceiling_cents"):
            _check(type(item[key]) is int and item[key] == expected[key])
        phase, attempt, request, artifact = (item[k] for k in ("phase", "attempt", "request", "artifact_sha256"))
        _check(type(phase) is str and phase in _PHASES)
        _check(not encountered_incomplete or phase == "pending")
        if phase != "completed":
            encountered_incomplete = True
        if phase == "pending":
            _check(attempt is None and request is None and artifact is None)
        else:
            _check(_id(attempt) and attempt not in attempts)
            attempts.add(attempt)
            if phase == "intent":
                _check(request is None and artifact is None)
            else:
                _check(_id(request) and request not in requests)
                requests.add(request)
                _check(valid_digest(artifact) if phase == "completed" else artifact is None)
    expected_row = {**identity, **_encoded(cancelled, shots)}
    _check(expected_row.items() == dict(row).items())
    return row, cancelled, shots


def _binding(quote, item):
    return {"PartitionKey": PARTITION, "RowKey": "long-sim-request:" + item["request"],
            "quoteId": quote.quote_id, "attempt": item["attempt"], "position": item["position"]}


def _prove_binding(table, quote, item):
    expected = _binding(quote, item)
    try:
        row = load(table, expected["RowKey"])
    except FinanceDenied:
        raise ReplayHold("synthetic_request_binding_unverified") from None
    _check(dict(row) == expected and type(row.get("position")) is int,
           "synthetic_request_binding_unverified")



def _write(table, actions):
    # Even this offline rehearsal exercises the same SDK no-resend shape.
    try:
        commit(table, actions, send_guard=DeadlineSend(None))
    except FinanceConflict:
        raise ReplayHold("journal_contention") from None
    except (AmbiguousCommit, FinanceDenied):
        raise ReplayHold("journal_commit_unconfirmed") from None


def create_rehearsal(table, quote):
    _approved(table, quote)
    _write(table, [create({**_identity(quote), **_encoded(False, _pending(quote))})])


def _replace(table, row, quote, cancelled, shots, *additional):
    changes = {**_identity(quote), **_encoded(cancelled, shots)}
    # encode may change the number of chunks. Use a complete replacement, not
    # a merge with potentially obsolete chunk fields.
    operation = replace(row)
    _write(table, [(operation[0], changes, operation[2]), *additional])


@dataclass(frozen=True, slots=True)
class SyntheticObservation:
    request: str
    state: str
    artifact_sha256: str | None


class SyntheticProvider:
    """Deterministic local stand-in. No URL or network implementation."""

    def __init__(self):
        self.submissions = []
        self.lookups = []
        self.observations = {}

    def submit(self, attempt):
        _check(_id(attempt), "invalid_synthetic_attempt")
        self.submissions.append(attempt)
        request = str(uuid4())
        self.observations[request] = SyntheticObservation(request, "running", None)
        return request

    def finish(self, request, *, succeed=True):
        _check(request in self.observations, "unknown_synthetic_request")
        _check(self.observations[request].state == "running", "synthetic_request_already_terminal")
        digest = sha256(("synthetic-local-artifact:" + request).encode("ascii")).hexdigest()
        self.observations[request] = SyntheticObservation(
            request, "completed" if succeed else "failed", digest if succeed else None)

    def get(self, request):
        self.lookups.append(request)
        _check(request in self.observations, "unknown_synthetic_request")
        return self.observations[request]


def _summary(cancelled, shots):
    phase = next((item["phase"] for item in shots if item["phase"] != "completed"), "completed")
    if cancelled and phase in {"intent", "accepted"}:
        state = "cancel_requested_in_flight"
    elif cancelled and phase != "completed":
        state = "cancelled"
    else:
        state = {"intent": "held_unknown", "accepted": "running", "pending": "pending",
                 "failed": "held_failed", "completed": "completed"}[phase]
    return {"state": state, "completed_shots": sum(i["phase"] == "completed" for i in shots),
            "automatic_retry_allowed": False}


def status(table, quote):
    _approved(table, quote)
    _, cancelled, shots = _validate_row(table, quote)
    return _summary(cancelled, shots)


def cancel(table, quote, *, reauthorize):
    _approved(table, quote)
    row, cancelled, shots = _validate_row(table, quote)
    reauthorize()
    if not cancelled and any(item["phase"] != "completed" for item in shots):
        _replace(table, row, quote, True, shots)
        cancelled = True
    return _summary(cancelled, shots)


def advance(table, quote, provider, *, reauthorize, after_intent=None, after_submit=None):
    """Perform at most one step. Crash seams allow proof without any remote system.

    Intent records are never reused as a permit, even when no simulated
    request can be found. Cancellation fences new intents. Once an intent
    has been durably admitted, cancellation waits for its known or unknown
    outcome; it does not claim a preexisting attempt was stopped.
    """
    _check(type(provider) is SyntheticProvider, "offline_simulator_required")
    _approved(table, quote)
    row, cancelled, shots = _validate_row(table, quote)
    item = next((i for i in shots if i["phase"] != "completed"), None)
    if item is None or item["phase"] in {"intent", "failed"}:
        return _summary(cancelled, shots)
    reauthorize()
    if item["phase"] == "accepted":
        _prove_binding(table, quote, item)
        receipt = provider.get(item["request"])
        _check(type(receipt) is SyntheticObservation and receipt.request == item["request"]
               and receipt.state in {"running", "completed", "failed"}
               and (valid_digest(receipt.artifact_sha256) if receipt.state == "completed"
                    else receipt.artifact_sha256 is None), "synthetic_receipt_unverified")
        if receipt.state != "running":
            item.update(phase=receipt.state, artifact_sha256=receipt.artifact_sha256)
            _replace(table, row, quote, cancelled, shots)
        return _summary(cancelled, shots)
    if cancelled:
        return _summary(cancelled, shots)

    attempt = str(uuid4())
    item.update(phase="intent", attempt=attempt)
    _replace(table, row, quote, cancelled, shots)
    if after_intent:
        after_intent()
    _, latest_cancel, latest_shots = _validate_row(table, quote)
    same_item = latest_shots[item["position"] - 1]
    _check(same_item == item, "admitted_synthetic_intent_unverified")
    if latest_cancel:
        return _summary(latest_cancel, latest_shots)
    # Volatile authority only: any exception or process loss leaves a durable
    # unknown. Fresh readers never receive this branch for an existing intent.
    _approved(table, quote)
    reauthorize()
    request = provider.submit(attempt)
    if after_submit:
        after_submit()
    _check(_id(request), "synthetic_receipt_unverified")
    current, latest_cancel, latest_shots = _validate_row(table, quote)
    same_item = latest_shots[item["position"] - 1]
    _check(same_item == item, "admitted_synthetic_intent_unverified")
    same_item.update(phase="accepted", request=request)
    _replace(table, current, quote, latest_cancel, latest_shots, create(_binding(quote, same_item)))
    return _summary(latest_cancel, latest_shots)
