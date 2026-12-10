"""Pure long-video charge verification. No key access, client, ledger write or retry.

The future settlement-only adapter must independently supply authenticated
captures and durable attempt bindings. This module cannot authenticate those
inputs. In particular, no HTTP client should be allowed to build either one.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

from fal_provider import ONE_CLIP_MODEL
from fal_settlement_evidence import REQUEST_ID, SETTLE_READY, evaluate
from long_video_plan import PlanQuote, PlanRejected, pricing_terms
from long_video_reservations import valid_digest


class ChargeHeld(RuntimeError):
    """Fixed reason code only."""


@dataclass(frozen=True, slots=True)
class AttemptBinding:
    quote_id: str
    quote_digest: str
    project_id: str
    owner_id: str
    position: int
    attempt_id: str
    request_id: str
    created_at: str
    terminal_state: str


@dataclass(frozen=True, slots=True)
class ShotCharge:
    position: int
    attempt_id: str
    request_id: str
    receipt_id: str
    cents: int
    billed_seconds: int
    terminal_state: str


@dataclass(frozen=True, slots=True)
class ParentCharge:
    quote_id: str
    quote_digest: str
    project_id: str
    owner_id: str
    charges: tuple[ShotCharge, ...]
    cents: int
    billed_seconds: int
    ledger_write_authorized: bool = False


def _id(value):
    try:
        return type(value) is str and bool(UUID(value).int) and str(UUID(value)) == value
    except ValueError:
        return False


def _require(ok, code):
    if not ok:
        raise ChargeHeld(code)


def _quoted(quote, now):
    _require(type(quote) is PlanQuote and _id(quote.quote_id) and _id(quote.project_id)
             and _id(quote.owner_id) and valid_digest(quote.quote_digest)
             and isinstance(now, datetime) and now.utcoffset() == timedelta(0),
             "charge_context_unverified")


def verify_shot(quote, binding, request_capture, billing_capture, *, now):
    """Reuse the one-clip evaluator with the actual ordered shot's pinned terms."""
    _quoted(quote, now)
    _require(type(binding) is AttemptBinding
             and (binding.quote_id, binding.quote_digest, binding.project_id, binding.owner_id)
             == (quote.quote_id, quote.quote_digest, quote.project_id, quote.owner_id)
             and type(binding.position) is int and 1 <= binding.position <= len(quote.shots)
             and _id(binding.attempt_id) and type(binding.request_id) is str
             and REQUEST_ID.fullmatch(binding.request_id)
             and type(binding.terminal_state) is str and binding.terminal_state in {"completed", "failed"},
             "shot_binding_unverified")
    shot = quote.shots[binding.position - 1]
    try:
        rate, durations = pricing_terms(quote.pricing_version)
    except PlanRejected:
        raise ChargeHeld("shot_terms_unverified") from None
    _require(type(shot.duration_s) is int and shot.duration_s in durations
             and type(shot.estimated_cents) is int
             and shot.estimated_cents == rate * shot.duration_s, "shot_terms_unverified")
    intent = {"RowKey": binding.attempt_id, "providerRequestId": binding.request_id,
              "createdAt": binding.created_at, "state": "submitted"}
    partition_reservation = {"state": "reserved", "reservedCents": shot.estimated_cents}
    terms = {"unit": "seconds", "quantity": Decimal(shot.duration_s), "unit_price": Decimal(rate) / 100}
    result = evaluate(intent, partition_reservation, request_capture, billing_capture,
                      now=now, terms=terms, pinned_event=False)
    _require(result["code"] == SETTLE_READY, "trusted_charge_unverified")
    receipt = result["receipt"]
    expected_outcome = "success" if binding.terminal_state == "completed" else "failed_or_cancelled"
    _require((receipt.get("job_id"), receipt.get("request_id"), receipt.get("endpoint_id"), receipt.get("outcome"))
             == (binding.attempt_id, binding.request_id, ONE_CLIP_MODEL, expected_outcome)
             and type(receipt.get("amount_cents")) is int and valid_digest(receipt.get("event_sha256")),
             "charge_does_not_match_attempt")
    cents = receipt["amount_cents"]
    # The existing evaluator accepts the full quoted quantity or explicit
    # zero for a verified failed request. Do not invent partial usage.
    expected_amounts = (shot.estimated_cents,) if expected_outcome == "success" else (0, shot.estimated_cents)
    _require(cents in expected_amounts, "charge_does_not_match_attempt")
    return ShotCharge(binding.position, binding.attempt_id, binding.request_id, receipt["receipt_id"],
                      cents, shot.duration_s if cents else 0, binding.terminal_state)


def verify_parent(quote, evidence_rows, *, now):
    """Dry-run a complete set of charges for an attempted sequential plan.

    Never equate missing rows, an uncertain POST, or an absent billing event
    with zero. Untouched/cancelled shots and replacements require a later
    durable accounting path; this dry run refuses an incomplete set.
    """
    _quoted(quote, now)
    _require(type(evidence_rows) is tuple and len(evidence_rows) == len(quote.shots) > 0,
             "complete_charge_set_required")
    charges = []
    attempts, requests, receipts = set(), set(), set()
    for position, evidence in enumerate(evidence_rows, start=1):
        _require(type(evidence) is tuple and len(evidence) == 3, "charge_context_unverified")
        charge = verify_shot(quote, *evidence, now=now)
        _require(charge.position == position, "complete_charge_set_required")
        _require(charge.attempt_id not in attempts and charge.request_id not in requests
                 and charge.receipt_id not in receipts, "duplicate_charge_evidence")
        attempts.add(charge.attempt_id)
        requests.add(charge.request_id)
        receipts.add(charge.receipt_id)
        charges.append(charge)
    cents = sum(row.cents for row in charges)
    seconds = sum(row.billed_seconds for row in charges)
    _require(cents <= quote.estimated_cents and seconds <= quote.total_seconds, "parent_charge_exceeds_hold")
    return ParentCharge(quote.quote_id, quote.quote_digest, quote.project_id, quote.owner_id,
                        tuple(charges), cents, seconds)
