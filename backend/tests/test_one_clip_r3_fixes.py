"""Regression tests for the A6 review findings (A6-01 onward). Fixtures only."""
import pytest

from budgeted_worker_service import process_one_clip_job
from fal_one_clip import PROFILE_COST_CENTS, OneClipHeld
from one_clip_fixtures import context


def posts(wire):
    return sum(c[0] == 'POST' for c in wire.calls)


def reservation(args):
    from finance_controls import PARTITION
    return args['finance_table'].rows[PARTITION, 'reservation:' + args['job_id']]


# ------------------------------------------------------------------ A6-01

def test_profile_cost_matches_settlement_terms():
    from fal_settlement_evidence import PILOT_TERMS
    assert PROFILE_COST_CENTS == int(PILOT_TERMS['quantity'] * PILOT_TERMS['unit_price'] * 100) == 50


@pytest.mark.parametrize('change', ['one_cent', 'just_under', 'no_currency', 'eur', 'released', 'bool_amount'])
def test_insufficient_or_wrong_reservation_makes_zero_posts(monkeypatch, change):
    args, wire = context(monkeypatch)
    row = reservation(args)
    if change == 'one_cent':
        row['reservedCents'] = 1
    if change == 'just_under':
        row['reservedCents'] = PROFILE_COST_CENTS - 1
    if change == 'no_currency':
        row.pop('currency')
    if change == 'eur':
        row['currency'] = 'EUR'
    if change == 'released':
        row['state'] = 'released'
    if change == 'bool_amount':
        row['reservedCents'] = True
    with pytest.raises(OneClipHeld):
        process_one_clip_job(**args)
    assert posts(wire) == 0 and wire.calls == []


def test_exact_profile_cost_submits_once(monkeypatch):
    args, wire = context(monkeypatch)
    reservation(args)['reservedCents'] = PROFILE_COST_CENTS
    process_one_clip_job(**args)
    assert posts(wire) == 1


def test_reservation_shrunk_after_claim_is_rechecked_before_post(monkeypatch):
    import fal_one_clip
    args, wire = context(monkeypatch)
    original = fal_one_clip.submit_once

    def shrink_then_submit(*a, **k):
        reservation(args)['reservedCents'] = 1          # concurrent change after admission
        return original(*a, **k)
    monkeypatch.setattr(fal_one_clip, 'submit_once', shrink_then_submit)
    with pytest.raises(OneClipHeld):
        process_one_clip_job(**args)
    assert posts(wire) == 0
