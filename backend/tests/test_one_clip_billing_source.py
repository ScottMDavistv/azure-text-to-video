"""A5 evidence as F4-A's trusted receipt source, through the real settle_one_clip."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from fal_one_clip import OneClipHeld
from fal_provider import ONE_CLIP_MODEL
from finance_controls import load
from one_clip_billing_source import CapturedBillingSource
from one_clip_receipts import settle_one_clip
from test_one_clip_media import clip  # noqa: F401  (fixture)
from test_one_clip_receipts import prepared

def created_for(args):
    from fal_capture_envelope import utc
    from provider_submission_ledger import read_intent
    return utc(read_intent(args['submission_table'], args['job_id'])['createdAt'])


def stamp(created, seconds):
    return (created + timedelta(seconds=seconds)).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def captures(created, rid, events, status=200, started=10, ended=40):
    from fal_capture_envelope import CAPTURED_BY
    from fal_settlement_evidence import canonical_queries
    request_url, billing_url = canonical_queries(rid, created)

    def env(kind, url, key, items):
        return {'kind': kind, 'captured_by': CAPTURED_BY, 'retrieved_at': stamp(created, 70),
                'pages': [{'request': url, 'response': {key: items, 'next_cursor': None, 'has_more': False}}]}
    record = {'request_id': rid, 'endpoint_id': ONE_CLIP_MODEL,
              'started_at': stamp(created, started), 'sent_at': stamp(created, started),
              'ended_at': stamp(created, ended), 'status_code': status}
    return (env('fal_request_record', request_url, 'items', [record]),
            env('fal_billing_events', billing_url, 'billing_events', events))


def event(created, rid, quantity=5, unit_price=0.10, *, offset=25):
    total = round(quantity * unit_price, 9)
    return {'request_id': rid, 'endpoint_id': ONE_CLIP_MODEL, 'timestamp': stamp(created, offset),
            'quantity': quantity, 'output_units': quantity, 'unit': 'seconds', 'unit_price': unit_price,
            'percent_discount': None, 'cost_subtotal': total, 'cost_discount': 0, 'cost_total': total,
            'cost_estimate_nano_usd': int(round(total * 1e9))}


def source_for(args, rid, events, **kw):
    created = created_for(args)
    return CapturedBillingSource(pinned_event=False, job_id=args['job_id'], project_id=args['project_id'],
                                 submission_table=args['submission_table'], finance_table=args['finance_table'],
                                 captures=lambda: captures(created, rid, events, **kw),
                                 clock=lambda: created + timedelta(seconds=71))


def test_request_level_event_settles_once_through_one_clip(monkeypatch, clip):
    args, wire, bill, container = prepared(monkeypatch, clip)
    bill['source'] = source_for(args, wire.rid, [event(created_for(args), wire.rid)])
    assert settle_one_clip(**bill) == {'status': 'completed', 'replayed': False, 'event': 'one_clip_completed'}
    assert settle_one_clip(**bill)['replayed'] is True
    r = load(args['finance_table'], 'reservation:' + args['job_id'])
    assert r['state'] == 'settled' and r['actualCents'] == 50 and r['providerRequestId'] == wire.rid
    assert load(args['finance_table'], 'global:fal')['spentCents'] == 50
    assert sum(c[0] == 'POST' for c in wire.calls) == 1 and container.writes == 1


@pytest.mark.parametrize('case', ['delayed', 'duplicate', 'wrong_request', 'rate', 'aggregate', 'failed_no_event'])
def test_pending_or_held_evidence_keeps_reservation(monkeypatch, clip, case):
    args, wire, bill, _ = prepared(monkeypatch, clip)
    rid, created, kw = wire.rid, created_for(args), {}
    events = {'delayed': [], 'duplicate': [event(created, rid), event(created, rid)], 'wrong_request': [event(created, str(uuid4()))],
              'rate': [event(created, rid, unit_price=0.15)], 'aggregate': None, 'failed_no_event': []}[case]
    if case == 'failed_no_event':
        kw['status'] = 500
    src = source_for(args, rid, events if events is not None else [], **kw)
    if case == 'aggregate':
        req, _ = captures(created, rid, [])
        _, dash = captures(created, rid, [])
        dash['pages'][0]['response'] = {'time_series': [], 'next_cursor': None, 'has_more': False}
        src.captures = lambda: (req, dash)
    bill['source'] = src
    with pytest.raises(OneClipHeld):
        settle_one_clip(**bill)
    assert load(args['finance_table'], 'reservation:' + args['job_id'])['state'] == 'reserved'
    assert args['jobs_table'].rows['video', args['job_id']]['status'] == 'processing'


def test_source_rejects_other_request_and_scope(monkeypatch, clip):
    args, wire, bill, _ = prepared(monkeypatch, clip)
    src = source_for(args, wire.rid, [event(created_for(args), wire.rid)])
    with pytest.raises(OneClipHeld):
        src.fetch_verified(str(uuid4()))
    other = CapturedBillingSource(pinned_event=False, job_id=args['job_id'], project_id=str(uuid4()),
                                  submission_table=args['submission_table'], finance_table=args['finance_table'],
                                  captures=src.captures, clock=src.clock)
    with pytest.raises(OneClipHeld):
        other.fetch_verified(wire.rid)
    assert src.fetch_verified(wire.rid) == src.fetch_verified(wire.rid)   # deterministic re-fetch


def test_concurrent_settlement_attempts_commit_once(monkeypatch, clip):
    from concurrent.futures import ThreadPoolExecutor
    args, wire, bill, _ = prepared(monkeypatch, clip)
    bill['source'] = source_for(args, wire.rid, [event(created_for(args), wire.rid)])

    def attempt(_):
        try:
            return settle_one_clip(**bill)['replayed']
        except OneClipHeld:
            return 'held'
    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(attempt, range(6)))
    assert outcomes.count(False) == 1
    assert load(args['finance_table'], 'global:fal')['spentCents'] == 50


def test_failed_request_with_explicit_zero_event_settles_zero(monkeypatch, clip):
    args, wire, bill, _ = prepared(monkeypatch, clip)
    bill['source'] = source_for(args, wire.rid, [event(created_for(args), wire.rid, quantity=0)], status=500)
    assert settle_one_clip(**bill)['status'] == 'completed'
    assert load(args['finance_table'], 'reservation:' + args['job_id'])['actualCents'] == 0


# --- L-49 (round-11 Q1): a permanent 0025 acceptance test over the full settlement path --------------
@pytest.mark.parametrize('changed_read', [1, 2, 3])
def test_a_changed_event_on_any_of_the_three_billing_reads_writes_nothing(monkeypatch, clip, changed_read):
    """The billing evidence is read three times on the way to the ledger: the first capture, the
    reconciliation verifier, and the finance verifier at the ledger boundary. A different event on ANY one
    of them must stop settlement with zero writes (reservation, ledger rows and job row byte-identical)."""
    import copy
    args, wire, bill, container = prepared(monkeypatch, clip)
    good, other = [event(created_for(args), wire.rid)], [event(created_for(args), wire.rid, quantity=4)]
    src = source_for(args, wire.rid, good)
    calls = {'n': 0}

    def captures_seq():
        calls['n'] += 1
        return captures(created_for(args), wire.rid, other if calls['n'] == changed_read else good)
    src.captures = captures_seq
    bill['source'] = src
    before = (copy.deepcopy(args['finance_table'].rows), copy.deepcopy(args['jobs_table'].rows))
    with pytest.raises(OneClipHeld) as e:
        settle_one_clip(**bill)
    assert (args['finance_table'].rows, args['jobs_table'].rows) == before
    assert e.value.ledger == 'not_written' and e.value.finalize == 'not_sent'
    assert calls['n'] == changed_read            # it stopped at the changed read, not later
    if changed_read > 1:
        assert e.value.detail.startswith('at the ledger boundary: ')


def test_the_three_reads_all_happen_on_a_clean_settlement(monkeypatch, clip):
    """Guards the test above: a clean settlement really performs three billing reads, so removing a
    verifier call would make the changed-read cases fail."""
    args, wire, bill, _ = prepared(monkeypatch, clip)
    src = source_for(args, wire.rid, [event(created_for(args), wire.rid)])
    calls = {'n': 0}
    real = src.captures

    def counted():
        calls['n'] += 1
        return real()
    src.captures = counted
    bill['source'] = src
    assert settle_one_clip(**bill)['status'] == 'completed'
    assert calls['n'] == 3


def test_evidence_stays_fresh_when_intent_is_created_long_after_collection(monkeypatch, clip):
    # No sleep and no weakened production freshness checks: advance only the
    # recorded submission clock more than the old import-time fixture tolerated.
    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 20, 17, 30, tzinfo=timezone.utc)

    monkeypatch.setattr("provider_submission_ledger.datetime", Later)
    args, wire, bill, _ = prepared(monkeypatch, clip)
    created = created_for(args)
    assert created == Later.now()
    bill['source'] = source_for(args, wire.rid, [event(created, wire.rid)])
    assert settle_one_clip(**bill)['status'] == 'completed'
    assert bill['source'].last_code == 'SETTLE_READY'


@pytest.mark.parametrize('stale_field', ['request_start', 'usage'])
def test_real_stale_evidence_still_holds_before_writes(monkeypatch, clip, stale_field):
    from copy import deepcopy
    args, wire, bill, container = prepared(monkeypatch, clip)
    created = created_for(args)
    bill['source'] = source_for(args, wire.rid, [
        event(created, wire.rid, offset=-301 if stale_field == 'usage' else 25)],
        started=-301 if stale_field == 'request_start' else 10)
    before = (deepcopy(args['finance_table'].rows), deepcopy(args['jobs_table'].rows), container.writes)
    provider_calls = list(wire.calls)
    with pytest.raises(OneClipHeld) as held:
        settle_one_clip(**bill)
    assert bill['source'].last_code == 'HOLD_STALE_EVIDENCE'
    assert (args['finance_table'].rows, args['jobs_table'].rows, container.writes) == before
    assert held.value.ledger == 'not_written' and held.value.finalize == 'not_sent'
    assert wire.calls == provider_calls
