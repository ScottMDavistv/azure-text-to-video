"""Read-only contract for the durable original-cancellation fence."""

from dataclasses import dataclass
import re

from finance_controls import PARTITION
from long_video_attempt_proof import _same
from long_video_reservations import AdmissionRejected, _id, _instant


class CancellationHeld(RuntimeError):
    """Fixed diagnostic codes only."""


_KIND = "long-video-original-cancellation-v1"
_EVENT = "long_video_original_unattempted_released"
_FIELDS = {"cancelState", "cancelOperationId", "cancelRequestedAt", "releasedPositions"}
_MASK = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, slots=True)
class CancellationProof:
    phase: str
    bits: int = 0
    cents: int | None = None
    seconds: int | None = None
    rows: tuple = ()


def _check(ok):
    if not ok:
        raise CancellationHeld("original_cancellation_unverified")


def cancel_key(quote_id):
    return "long-original-cancellation:" + quote_id


def cancellation_scope(plan, operation, at):
    return {"PartitionKey": PARTITION, "RowKey": cancel_key(plan.quote_id), "schemaVersion": 1,
            "kind": _KIND, "projectId": plan.project_id, "ownerId": plan.owner_id,
            "quoteId": plan.quote_id, "quoteDigest": plan.quote_digest, "planDigest": plan.plan_digest,
            "operationId": operation, "requestedAt": at}


def cancel_totals(plan, bits):
    selected = [shot for i, shot in enumerate(plan.shots) if bits & (1 << i)]
    return {"releasedCents": sum(s.estimated_cents for s in selected),
            "releasedSeconds": sum(s.duration_s for s in selected)}


def cancel_audit_fields(fields):
    return {"eventType": _EVENT, **{k: fields[k] for k in (
        "projectId", "ownerId", "quoteId", "quoteDigest", "operationId", "requestedAt",
        "releasedPositions", "releasedCents", "releasedSeconds")}}


def prove_cancellation(take, plan, parent, settled_bits):
    """Verify the exact parent version's cancellation state, not an unbound flag.

    A pending fence closes new original and replacement work but releases no
    money. Only a matching applied marker and audit prove an actual release.
    """
    present = set(parent) & _FIELDS
    marker = take(cancel_key(plan.quote_id))
    if not present:
        _check(marker is None)
        return CancellationProof("open")
    phase = parent.get("cancelState")
    _check(phase in ("requested", "released") and marker is not None)
    requested = parent.get("cancelRequestedAt")
    try:
        operation = _id(parent.get("cancelOperationId"))
        _check(_instant(parent["approvedAt"]) <= _instant(requested))
    except (AdmissionRejected, KeyError):
        raise CancellationHeld("original_cancellation_unverified") from None
    expected = {**cancellation_scope(plan, operation, requested), "state": phase}
    if phase == "requested":
        _check(present == _FIELDS - {"releasedPositions"} and set(marker) == set(expected)
               and _same(marker, expected))
        return CancellationProof("requested", rows=(marker,))
    raw = parent.get("releasedPositions")
    _check(present == _FIELDS and type(raw) is str and _MASK.fullmatch(raw))
    bits = int(raw, 16)
    _check(bits < 1 << len(plan.shots) and not (bits & settled_bits))
    totals = cancel_totals(plan, bits)
    expected.update(releasedPositions=raw, **totals)
    _check(set(marker) == set(expected) and _same(marker, expected))
    receipt = take("audit:" + operation)
    _check(receipt is not None and _same(receipt, cancel_audit_fields(expected)))
    return CancellationProof("released", bits, totals["releasedCents"],
                             totals["releasedSeconds"], (marker, receipt))
