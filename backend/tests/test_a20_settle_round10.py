"""A20.5 round 10: the live 0025 hold of 2026-12-04 07:44 MT, reproduced offline.

The two Fal answers below are the exact JSON Fal returned to the read-only check 0028 at 16:24Z
(request record and billing events for request 01a2348b; no secrets in them). With the round-9 terms
(unit 'second') the evaluator held HOLD_TERMS_MISMATCH: Fal spells the unit 'seconds'. Round 10 pins
Fal's spelling and reports the specific hold reason instead of the generic message.
"""
from datetime import datetime, timezone

import pytest

RID = '01a2348b-600e-7841-8444-4b142760b780'
JOB = 'bedab896-f256-52ca-a017-7231c9c48009'
REQUEST_PAGE = {"items": [{"request_id": RID, "endpoint_id": "wan/v2.6/text-to-video",
                           "started_at": "2026-12-02T02:18:05.989Z", "sent_at": "2026-12-02T02:17:59.054Z",
                           "ended_at": "2026-12-02T02:18:52.494Z", "status_code": 200, "duration": 46.50486}],
                "next_cursor": None, "has_more": False}
BILLING_EVENT = {"request_id": RID, "endpoint_id": "wan/v2.6/text-to-video",
                 "timestamp": "2026-12-02T02:18:52.494321000Z", "quantity": 5, "output_units": 5,
                 "unit": "seconds", "unit_price": 0.1, "percent_discount": 0, "cost_subtotal": 0.5,
                 "cost_discount": 0, "cost_total": 0.5, "cost_estimate_nano_usd": 500000000}
NOW = datetime(2026, 12, 4, 16, 24, 30, tzinfo=timezone.utc)


def _evaluate(event):
    from fal_capture_envelope import CAPTURED_BY, utc
    from fal_settlement_evidence import canonical_queries, evaluate
    intent = {'RowKey': JOB, 'state': 'submitted', 'providerRequestId': RID, 'createdAt': '2026-12-02T02:17:58Z'}
    reservation = {'state': 'reserved', 'reservedCents': 50, 'currency': 'USD'}
    rq, bl = canonical_queries(RID, utc(intent['createdAt']))

    def env(kind, url, page):
        return {'kind': kind, 'captured_by': CAPTURED_BY, 'retrieved_at': '2026-12-04T16:24:20Z',
                'pages': [{'request': url, 'response': page}]}
    return evaluate(intent, reservation, env('fal_request_record', rq, REQUEST_PAGE),
                    env('fal_billing_events', bl, {"billing_events": [event], "next_cursor": None, "has_more": False}),
                    now=NOW, ledger_state_checked=False)


def test_the_real_fal_answers_settle_ready_at_50_cents():
    out = _evaluate(BILLING_EVENT)
    assert out['code'] == 'SETTLE_READY' and out['receipt']['amount_cents'] == 50
    assert out['receipt']['cost_nano_usd'] == 500000000 and out['receipt']['terminal_status_code'] == 200


@pytest.mark.parametrize('unit', ['second', 'Seconds', 'sec', 'video'])
def test_any_other_unit_spelling_still_holds(unit):
    assert _evaluate(dict(BILLING_EVENT, unit=unit))['code'] == 'HOLD_TERMS_MISMATCH'


def test_a_billing_hold_reports_its_code():
    from fal_one_clip import OneClipHeld
    from one_clip_billing_source import CapturedBillingSource
    src = CapturedBillingSource.__new__(CapturedBillingSource)
    src.job_id, src.project_id, src.submission_table, src.finance_table = JOB, 'p', None, None
    src.captures = lambda: (_ for _ in ()).throw(__import__('fal_billing_capture').CaptureFailed('Fal platform read failed (HTTP 403)'))
    src.clock = lambda: NOW
    import one_clip_billing_source as m
    m_read, m_load = m.read_intent, m.load
    m.read_intent = lambda t, j: {'providerRequestId': RID}
    m.load = lambda t, k: {'projectId': 'p'}
    try:
        with pytest.raises(OneClipHeld) as e:
            src.fetch_verified(RID)
        assert str(e.value) == 'Fal read failed: Fal platform read failed (HTTP 403)'
    finally:
        m.read_intent, m.load = m_read, m_load


def test_the_cli_result_carries_the_specific_reason(monkeypatch):
    import one_clip_settle_cli as cli
    from fal_one_clip import OneClipHeld

    def held(**kw):
        exc = OneClipHeld('One-clip billing held; verified evidence required')
        exc.ledger, exc.finalize, exc.detail = 'not_written', 'not_sent', 'Billing evidence held: HOLD_TERMS_MISMATCH'
        raise exc
    import one_clip_receipts
    monkeypatch.setattr(one_clip_receipts, 'settle_one_clip', held)
    monkeypatch.setattr(cli, 'captures_for', lambda **kw: (lambda: None))
    import one_clip_billing_source
    monkeypatch.setattr(one_clip_billing_source, 'CapturedBillingSource', lambda **kw: object())
    out = cli.settle(JOB, 'p', 'o', enable_settlement=True,
                     deps={'submission_table': None, 'finance_table': None, 'jobs_table': None, 'session': None,
                           'billing_key': 'a:b', 'requests_key': 'c:d', 'authorize_job': None,
                           'artifact_writer': None})
    assert out['status'] == 'held' and out['ledger'] == 'not_written'
    assert out['detail'] == 'Billing evidence held: HOLD_TERMS_MISMATCH'


def test_settle_one_clip_names_only_the_type_of_an_unexpected_error():
    from fal_one_clip import OneClipHeld
    from one_clip_receipts import settle_one_clip

    class Boom(Exception):
        pass

    def bad(**kw):
        raise Boom('secret-looking text that must not appear')
    import one_clip_receipts as r
    real = r._settle
    r._settle = bad
    try:
        with pytest.raises(OneClipHeld) as e:
            settle_one_clip(job_id=JOB, project_id='p', owner_id='o', jobs_table=None, finance_table=None,
                            submission_table=None, authorize_job=None, artifact_writer=None)
        assert e.value.detail == 'Boom' and 'secret' not in e.value.detail
    finally:
        r._settle = real
