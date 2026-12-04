"""A20.5 round 11 (settle review 10, Medium): the A10 re-run settles only Fal's exact observed event.

The saved Fal answers (round 10) must still settle at 50 cents; any other billing event for the SAME
request -- fewer output units, a discount with a zero or lower total, an explicit-zero record, an extra
or missing field, a type change -- holds HOLD_PILOT_EVENT_MISMATCH. Exercised through the first capture
AND the ledger-boundary re-fetch (CapturedBillingSource.fetch_verified twice, review-10 Q3).
"""
import copy

import pytest

from test_a20_settle_round10 import BILLING_EVENT, JOB, NOW, REQUEST_PAGE, RID

PROJECT = '05b384c7-aa3f-5954-80fb-0398e3bc0aa8'


def _env(kind, url, page):
    from fal_capture_envelope import CAPTURED_BY
    return {'kind': kind, 'captured_by': CAPTURED_BY, 'retrieved_at': '2026-12-04T16:24:20Z',
            'pages': [{'request': url, 'response': page}]}


INTENT = {'RowKey': JOB, 'state': 'submitted', 'providerRequestId': RID, 'createdAt': '2026-12-02T02:17:58Z',
          'modelId': 'wan/v2.6/text-to-video'}
RESERVATION = {'state': 'reserved', 'reservedCents': 50, 'currency': 'USD', 'projectId': PROJECT}


def _captures(event):
    from fal_capture_envelope import utc
    from fal_settlement_evidence import canonical_queries
    rq, bl = canonical_queries(RID, utc(INTENT['createdAt']))
    return lambda: (_env('fal_request_record', rq, REQUEST_PAGE),
                    _env('fal_billing_events', bl, {"billing_events": [copy.deepcopy(event)],
                                                     "next_cursor": None, "has_more": False}))


def _source(event, pinned=True, monkeypatch=None):
    import one_clip_billing_source as m
    monkeypatch.setattr(m, 'read_intent', lambda t, j: dict(INTENT))
    monkeypatch.setattr(m, 'load', lambda t, k: dict(RESERVATION))
    return m.CapturedBillingSource(job_id=JOB, project_id=PROJECT, submission_table=None, finance_table=None,
                                   captures=_captures(event), clock=lambda: NOW, pinned_event=pinned)


def test_the_observed_event_settles_on_first_capture_and_on_the_refetch(monkeypatch):
    src = _source(BILLING_EVENT, monkeypatch=monkeypatch)
    first, again = src.fetch_verified(RID), src.fetch_verified(RID)
    assert first == again and first.amount_cents == 50 and first.currency == 'USD'


VARIANTS = {
    'output_units 4': dict(BILLING_EVENT, output_units=4),
    'discount to zero': dict(BILLING_EVENT, cost_discount=0.5, cost_total=0, cost_estimate_nano_usd=0),
    'explicit zero': dict(BILLING_EVENT, quantity=0, output_units=0, cost_subtotal=0, cost_total=0,
                          cost_estimate_nano_usd=0),
    'percent discount': dict(BILLING_EVENT, percent_discount=10),
    'extra field': dict(BILLING_EVENT, tags={'a': 'b'}),
    'missing field': {k: v for k, v in BILLING_EVENT.items() if k != 'output_units'},
    'float quantity': dict(BILLING_EVENT, quantity=5.0),
    'other timestamp': dict(BILLING_EVENT, timestamp='2026-12-02T02:18:53.000000000Z'),
}


@pytest.mark.parametrize('name', sorted(VARIANTS))
def test_any_other_event_for_the_same_request_holds(name, monkeypatch):
    from fal_one_clip import OneClipHeld
    src = _source(VARIANTS[name], monkeypatch=monkeypatch)
    with pytest.raises(OneClipHeld) as e:
        src.fetch_verified(RID)
    assert str(e.value) == 'Billing evidence held: HOLD_PILOT_EVENT_MISMATCH'


def test_round_10_settled_the_discount_variant_at_zero_without_the_pin(monkeypatch):
    """The review-10 reproduction: without the pin the evaluator returns SETTLE_READY at 0 cents."""
    src = _source(VARIANTS['discount to zero'], pinned=False, monkeypatch=monkeypatch)
    assert src.fetch_verified(RID).amount_cents == 0


def test_the_cli_pins_the_event_for_the_pilot(monkeypatch):
    import one_clip_billing_source
    import one_clip_receipts
    import one_clip_settle_cli as cli
    seen = {}

    def source(**kw):
        seen.update(kw)
        return object()
    monkeypatch.setattr(one_clip_billing_source, 'CapturedBillingSource', source)
    monkeypatch.setattr(one_clip_receipts, 'settle_one_clip', lambda **kw: {'status': 'settled'})
    monkeypatch.setattr(cli, 'captures_for', lambda **kw: (lambda: None))
    monkeypatch.setattr(cli, 'pilot_pin_check', lambda *a, **k: None)
    deps = {'submission_table': None, 'finance_table': None, 'jobs_table': None, 'session': None,
            'billing_key': 'a:b', 'requests_key': 'c:d', 'authorize_job': None, 'artifact_writer': None,
            'pilot': {'request_id': RID}, 'pinned_event': True}
    cli.settle(JOB, 'p', 'o', enable_settlement=True, deps=deps)
    assert seen['pinned_event'] is True


def test_production_deps_always_pin_the_event(monkeypatch):
    import one_clip_collect_cli
    import one_clip_settle_cli as cli
    monkeypatch.setattr(one_clip_collect_cli, 'owner_file_deps', lambda oid: {})
    deps = cli.production_deps('a:b', 'c:d')
    assert deps['pinned_event'] is True and deps['pilot']['request_id'] == RID
