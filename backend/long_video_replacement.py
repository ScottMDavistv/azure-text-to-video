"""Dormant original-shot replacement quote and reservation. Never dispatches.

The private composition must check active owner, intake, and current parent
eligibility before invoking these functions. No HTTP or provider client here.
An unknown reservation result cannot confer submission or another write.
"""

from datetime import timedelta
from hmac import compare_digest
from uuid import uuid4

from deadline_send import DeadlineSend
from finance_controls import FinanceConflict, FinanceDenied, PARTITION, audit, commit, create, replace, scope_key
from long_video_plan import PlanRejected, QuoteLimits, _PRICING_VERSION, _canonical_hash, admit_quote, make_quote, restore_quote
from long_video_reservations import AdmissionRejected, _counter, _id, _instant, utc_now, valid_digest
from long_video_settlement import SettlementHeld, _read, _same, settled_failed_attempt
from paid_admission import available_cents, duration_key


class ReplacementHeld(RuntimeError):
    """Fixed safe codes only."""


_KIND = "long-video-original-replacement-v1"


def _need(ok, code):
    if not ok:
        raise ReplacementHeld(code)


def _read_row(table, row_key, *, optional=False):
    try:
        return _read(table, row_key, optional=optional)
    except SettlementHeld:
        raise ReplacementHeld("replacement_record_unverified") from None


def _proposal_key(proposal):
    try:
        return "long-replacement-proposal:" + _id(proposal)
    except AdmissionRejected:
        raise ReplacementHeld("replacement_proposal_not_found") from None


def _authorized(active_owner, project, owner):
    try:
        allowed = active_owner(project, owner) is True
    except Exception:
        allowed = False
    _need(allowed, "replacement_owner_required")


def _eligible(parent_available, project, owner, quote_id, position):
    try:
        allowed = parent_available(project, owner, quote_id, position) is True
    except Exception:
        allowed = False
    _need(allowed, "replacement_parent_not_eligible")


def _source(table, project, owner, quote_id, position):
    try:
        parent, attempt, parent_hold, proof, cancel_phase = settled_failed_attempt(
            table, project=project, owner=owner, quote_id=quote_id, position=position)
    except SettlementHeld:
        raise ReplacementHeld("verified_settled_failure_required") from None
    binding = _canonical_hash({k: attempt[k] for k in (
        "operationId", "attemptId", "providerRequestId", "providerReceiptId",
        "actualCents", "billedSeconds", "submittedIntentAt", "outcome")})
    return parent, attempt, parent_hold, proof, cancel_phase, {
        "projectId": project, "ownerId": owner, "originalQuoteId": quote_id,
        "originalQuoteDigest": parent.quote_digest, "position": position,
        "sourceAttemptId": attempt["attemptId"], "failedBindingSha256": binding,
        "schemaVersion": 1, "kind": _KIND, "currency": "USD",
    }


def _offer(parent, scope, proposal, *, limits, issued, historical=None):
    shot = parent.shots[scope["position"] - 1]
    try:
        body = {"shared_brief": parent.shared_brief, "concurrency": 1,
                "shots": [{"duration_s": shot.duration_s, "prompt": shot.prompt}]}
        args = dict(project_id=parent.project_id, owner_id=parent.owner_id, now=issued, quote_id=proposal)
        if historical is None:
            plan = make_quote(body, limits=limits, **args)
        else:
            plan = restore_quote(body, **args, pricing_version=historical.get("pricingVersion", _PRICING_VERSION),
                                 expires_at=_instant(historical.get("expiresAt")))
            if limits is not None:                     # about to be reserved: today's limits (R247)
                admit_quote(plan, limits, offered_terms=True)
    except (PlanRejected, AdmissionRejected):
        raise ReplacementHeld("replacement_terms_unavailable") from None
    data = {**scope, "proposalId": proposal, "issuedAt": plan.issued_at.isoformat(),
            "expiresAt": plan.expires_at.isoformat(), "durationSeconds": plan.total_seconds,
            "maximumCents": plan.estimated_cents, "replacementPlanDigest": plan.plan_digest,
            "replacementQuoteDigest": plan.quote_digest}
    if historical is None or "pricingVersion" in historical:
        data["pricingVersion"] = plan.pricing_version
    return {**data, "offerDigest": _canonical_hash(data)}


def _send_once(table, rows, *, deadline, clock, code, retry_conflict=False):
    try:
        commit(table, rows, send_guard=DeadlineSend(deadline, clock=clock))
    except FinanceConflict:
        if retry_conflict:
            raise
        raise ReplacementHeld(code) from None
    except FinanceDenied:
        raise ReplacementHeld(code) from None


def _public(row, *, reserved=False):
    return {"state": "replacement_reserved" if reserved else "replacement_proposed",
            "proposal_id": row["proposalId"], "original_quote_id": row["originalQuoteId"],
            "position": row["position"], "offer_digest": row["offerDigest"],
            "expires_at": row["expiresAt"], "currency": "USD",
            "maximum_cents": row["maximumCents"], "duration_s": row["durationSeconds"],
            "attempt_id": row["replacementAttemptId"] if reserved else None,
            "submission_authorized": False, "automatic_retry_allowed": False}


def propose(table, *, project, owner, quote_id, position, limits, active_owner, parent_available, clock=utc_now):
    """Requote the same verified failed slot; never re-use the old price or approval."""
    _authorized(active_owner, project, owner)
    _need(type(limits) is QuoteLimits, "replacement_terms_unavailable")
    _eligible(parent_available, project, owner, quote_id, position)
    parent, _, parent_hold, _, cancel_phase, scope = _source(table, project, owner, quote_id, position)
    _need(cancel_phase == "open", "replacement_parent_not_eligible")
    _need(_read_row(table, _slot_key(quote_id, position), optional=True) is None,
          "replacement_slot_already_claimed")
    offer = _offer(parent, scope, str(uuid4()), limits=limits, issued=clock())
    key = _proposal_key(offer["proposalId"])
    original = {**offer, "PartitionKey": PARTITION, "RowKey": key, "state": "proposed"}
    _authorized(active_owner, project, owner)
    _eligible(parent_available, project, owner, quote_id, position)
    _send_once(table, [replace(parent_hold), create(original)], deadline=_deadline(offer, clock),
               clock=clock, code="replacement_proposal_unconfirmed")
    _need(_same(_read_row(table, key), original), "replacement_proposal_unconfirmed")
    return _public(offer)


def _slot_key(quote_id, position):
    return f"long-replacement-slot:{quote_id}:{position}"


def _deadline(fields, clock):
    try:
        now = _instant(clock().isoformat())
        _need(_instant(fields["issuedAt"]) <= now < _instant(fields["expiresAt"]), "replacement_quote_expired")
        return min(_instant(fields["expiresAt"]), now + timedelta(seconds=30))
    except (AdmissionRejected, AttributeError):
        raise ReplacementHeld("replacement_quote_expired") from None


def _bound(table, *, project, owner, quote_id, position, proposal, offer_digest, limits=None):
    parent, attempt, parent_hold, proof, cancel_phase, scope = _source(table, project, owner, quote_id, position)
    row = _read_row(table, _proposal_key(proposal), optional=True)
    _need(row is not None and _same(row, scope), "replacement_proposal_not_found")
    try:
        issued = _instant(row.get("issuedAt"))
        _counter(row.get("maximumCents"), positive=True)
    except AdmissionRejected:
        raise ReplacementHeld("replacement_terms_unavailable") from None
    offer = _offer(parent, scope, proposal, limits=limits, issued=issued, historical=row)
    _need(_same(row, offer) and valid_digest(offer_digest)
          and compare_digest(offer["offerDigest"], offer_digest), "replacement_proposal_mismatch")
    return row, offer, attempt, parent_hold, proof, cancel_phase


def _budget(table, project, offer):
    cents, seconds = offer["maximumCents"], offer["durationSeconds"]
    actions = []
    try:
        for key in (scope_key(project), scope_key()):
            row = _read_row(table, key)
            _need(available_cents(row) >= cents, "replacement_budget_insufficient")
            actions.append(replace(row, reservedCents=row["reservedCents"] + cents))
        row = _read_row(table, duration_key(project))
        used, reserved, ceiling = (_counter(row.get(k)) for k in (
            "usedSeconds", "reservedSeconds", "ceilingSeconds"))
        _need(ceiling - used - reserved >= seconds, "replacement_duration_insufficient")
    except (AdmissionRejected, FinanceDenied):
        raise ReplacementHeld("replacement_budget_unverified") from None
    return [*actions, replace(row, reservedSeconds=reserved + seconds)]


def _hold(offer, ids):
    return {**offer, **ids, "PartitionKey": PARTITION,
            "RowKey": "long-replacement-reservation:" + ids["replacementReservationId"], "state": "reserved",
            "reservedCents": offer["maximumCents"], "reservedSeconds": offer["durationSeconds"]}


def read_reservation(table, *, project, owner, quote_id, position, proposal, offer_digest, active_owner):
    """A read-only, exact commit receipt; a 404 or claimed slot is not a failure proof."""
    _authorized(active_owner, project, owner)
    record, offer, _, _, _, _ = _bound(table, project=project, owner=owner, quote_id=quote_id,
                              position=position, proposal=proposal, offer_digest=offer_digest)
    slot = _read_row(table, _slot_key(quote_id, position), optional=True)
    names = ("operationId", "replacementAttemptId", "replacementReservationId", "approvedAt")
    _need(slot is not None and _same(slot, {**offer, "state": "reserved"}), "replacement_reservation_unconfirmed")
    ids = {k: slot.get(k) for k in names}
    try:
        for k in names[:3]:
            _id(ids[k])
        _need(len({offer["sourceAttemptId"], *[ids[k] for k in names[:3]]}) == 4
              and _instant(offer["issuedAt"]) <= _instant(ids["approvedAt"]) < _instant(offer["expiresAt"]),
              "replacement_reservation_unconfirmed")
    except AdmissionRejected:
        raise ReplacementHeld("replacement_reservation_unconfirmed") from None
    expected = _hold(offer, ids)
    hold = _read_row(table, expected["RowKey"])
    audit_row = _read_row(table, "audit:" + ids["operationId"])
    _need(_same(record, {**ids, "state": "reserved"}) and _same(hold, expected)
          and _same(audit_row, {**ids, "eventType": "long_video_replacement_reserved",
                                "projectId": project, "originalQuoteId": quote_id, "position": position,
                                "proposalId": proposal, "offerDigest": offer_digest}),
          "replacement_reservation_unconfirmed")
    _authorized(active_owner, project, owner)
    return _public({**offer, **ids}, reserved=True)


def reserve(table, *, project, owner, quote_id, position, proposal, offer_digest,
            limits, active_owner, parent_available, clock=utc_now):
    """A distinct approval can reserve once; uncertain writes use read_reservation."""
    args = dict(project=project, owner=owner, quote_id=quote_id, position=position,
                proposal=proposal, offer_digest=offer_digest, limits=limits, active_owner=active_owner,
                parent_available=parent_available, clock=clock)
    for retry in (False, True):
        try:
            return _reserve(table, **args)
        except FinanceConflict:
            if retry:
                raise ReplacementHeld("replacement_reservation_contention") from None


def _reserve(table, *, project, owner, quote_id, position, proposal, offer_digest,
             limits, active_owner, parent_available, clock):
    _authorized(active_owner, project, owner)
    scope_args = dict(project=project, owner=owner, quote_id=quote_id, position=position,
                      proposal=proposal, offer_digest=offer_digest)
    proposal_row, _, _, _, _, cancel_phase = _bound(table, **scope_args)
    key = _slot_key(quote_id, position)
    if _read_row(table, key, optional=True) is not None:
        return read_reservation(table, **scope_args, active_owner=active_owner)
    _need(cancel_phase == "open", "replacement_parent_not_eligible")
    _need(proposal_row.get("state") == "proposed", "replacement_reservation_unconfirmed")
    _need(type(limits) is QuoteLimits, "replacement_terms_unavailable")
    _eligible(parent_available, project, owner, quote_id, position)
    proposal_row, offer, attempt, parent_hold, proof, cancel_phase = _bound(table, **scope_args, limits=limits)
    _need(cancel_phase == "open", "replacement_parent_not_eligible")
    deadline = _deadline(offer, clock)
    actions = _budget(table, project, offer)
    _authorized(active_owner, project, owner)
    _eligible(parent_available, project, owner, quote_id, position)
    _deadline(offer, clock)
    ids = {"operationId": str(uuid4()), "replacementAttemptId": str(uuid4()),
           "replacementReservationId": str(uuid4()), "approvedAt": clock().isoformat()}
    slot = {**offer, **ids, "PartitionKey": PARTITION, "RowKey": key, "state": "reserved"}
    # Fence the exact journal, settlement, failed attempt and parent in the same batch.
    # The hosted cancellation writer must fence on this same parent row.
    _send_once(table, [*actions, replace(attempt), replace(parent_hold), *(replace(row) for row in proof),
                       replace(proposal_row, **ids, state="reserved"), create(slot),
                       create(_hold(offer, ids)),
                       create(audit("long_video_replacement_reserved", op_id=ids["operationId"], **ids,
                                    projectId=project, originalQuoteId=quote_id, position=position,
                                    proposalId=proposal, offerDigest=offer_digest))],
               deadline=deadline, clock=clock, code="replacement_reservation_unconfirmed", retry_conflict=True)
    return read_reservation(table, **scope_args, active_owner=active_owner)
