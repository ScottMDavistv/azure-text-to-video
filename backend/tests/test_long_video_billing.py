"""LV-08 offline exact request evidence. No authenticated reads, money or writes."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from long_video_billing import AttemptBinding, ChargeHeld, verify_parent, verify_shot
from long_video_plan import make_quote
from test_long_video_quote import LIMITS, OTHER_OWNER, OTHER_PROJECT, OWNER, PROJECT, plan
from test_one_clip_billing_source import captures, event


CREATED = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
NOW = CREATED + timedelta(seconds=71)


def fixture():
    return make_quote(plan(3), project_id=PROJECT, owner_id=OWNER, limits=LIMITS, now=CREATED)


def proof(q, position=1, *, outcome="completed", attempt=None, req=None, events=None, **capture_options):
    rid = req or str(uuid4())
    bind = AttemptBinding(q.quote_id, q.quote_digest, PROJECT, OWNER, position,
                          attempt or str(uuid4()), rid, CREATED.isoformat(), outcome)
    if events is None:
        events = [event(CREATED, rid, quantity=10 if outcome == "completed" else 0)]
    return (bind, *captures(CREATED, rid, events, status=200 if outcome == "completed" else 500,
                            **capture_options))


def test_three_exact_charges_are_counted_once_without_permission_to_write():
    q = fixture()
    inputs = tuple(proof(q, i) for i in range(1, 4))
    amount = verify_parent(q, inputs, now=NOW)
    assert amount == verify_parent(q, inputs, now=NOW)
    assert amount.cents == 300 and amount.billed_seconds == 30
    assert amount.ledger_write_authorized is False
    assert [row.position for row in amount.charges] == [1, 2, 3]


def test_confirmed_failed_with_explicit_zero_is_distinct_from_no_event():
    q = fixture()
    measured = verify_shot(q, *proof(q, outcome="failed"), now=NOW)
    assert (measured.cents, measured.billed_seconds, measured.terminal_state) == (0, 0, "failed")
    with pytest.raises(ChargeHeld, match="trusted_charge_unverified"):
        verify_shot(q, *proof(q, outcome="failed", events=[]), now=NOW)


@pytest.mark.parametrize("case", ["missing", "stale", "other_request", "duplicate", "wrong_rate", "partial_quantity"])
def test_invalid_provider_evidence_cannot_create_estimated_charge(case):
    q = fixture()
    rid = str(uuid4())
    good = event(CREATED, rid, quantity=10)
    values = {
        "missing": [], "stale": [event(CREATED, rid, quantity=10, offset=-301)],
        "other_request": [event(CREATED, str(uuid4()), quantity=10)],
        "duplicate": [good, good], "wrong_rate": [event(CREATED, rid, quantity=10, unit_price=0.15)],
        "partial_quantity": [event(CREATED, rid, quantity=5)],
    }
    with pytest.raises(ChargeHeld, match="trusted_charge_unverified"):
        verify_shot(q, *proof(q, req=rid, events=values[case]), now=NOW)


@pytest.mark.parametrize("fields", [
    {"owner_id": OTHER_OWNER}, {"project_id": OTHER_PROJECT}, {"quote_digest": "f" * 64},
    {"position": True}, {"terminal_state": "intent"}, {"request_id": ""}, {"attempt_id": "bogus"},
])
def test_obscured_or_wrong_binding_holds_before_evidence_can_count(fields):
    q = fixture()
    binding, claims, bill = proof(q)
    with pytest.raises(ChargeHeld, match="shot_binding_unverified"):
        verify_shot(q, replace(binding, **fields), claims, bill, now=NOW)


def test_durable_terminal_outcome_must_agree_with_provider_record():
    q = fixture()
    binding, claims, bill = proof(q)
    with pytest.raises(ChargeHeld, match="charge_does_not_match_attempt"):
        verify_shot(q, replace(binding, terminal_state="failed"), claims, bill, now=NOW)


@pytest.mark.parametrize("duplicate_type", ["attempt", "request"])
def test_complete_set_cannot_reuse_one_charge_across_two_positions(duplicate_type):
    q = fixture()
    e = proof(q)
    same = {"attempt": e[0].attempt_id} if duplicate_type == "attempt" else {"req": e[0].request_id}
    with pytest.raises(ChargeHeld, match="duplicate_charge_evidence"):
        verify_parent(q, (e, proof(q, 2, **same), proof(q, 3)), now=NOW)


def test_partial_and_misordered_evidence_does_not_release_parent_balance():
    q = fixture()
    e = tuple(proof(q, i) for i in range(1, 4))
    for rows in [e[:2], e[::-1]]:
        with pytest.raises(ChargeHeld, match="complete_charge_set_required"):
            verify_parent(q, rows, now=NOW)
