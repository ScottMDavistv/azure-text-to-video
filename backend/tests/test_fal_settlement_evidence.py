"""Settlement evidence decisions from canonical captures. Pure; no ledger writes, no network."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

import fal_settlement_evidence as ev
from fal_capture_envelope import CAPTURED_BY, page_url

NOW = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)
REQ = 'a1b2c3d4-e5f6-4789-8bcd-ef1234567890'
JOB = str(uuid4())


def stamp(minutes):
    return (NOW + timedelta(minutes=minutes)).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def intent(**over):
    row = {'RowKey': JOB, 'state': 'submitted', 'providerRequestId': REQ, 'createdAt': stamp(-60)}
    row.update(over)
    return row


def reservation(**over):
    row = {'state': 'reserved', 'reservedCents': 75, 'projectId': str(uuid4())}
    row.update(over)
    return row


def urls(rid=REQ):
    return ev.canonical_queries(rid, NOW + timedelta(minutes=-60))


def chained(kind, base, key, pages_items, retrieved=-1, cursors=None):
    pages, cursor = [], None
    for i, items in enumerate(pages_items):
        last = i == len(pages_items) - 1
        nxt = None if last else (cursors[i] if cursors else f'c{i + 1}')
        pages.append({'request': page_url(base, cursor),
                      'response': {key: items, 'next_cursor': nxt, 'has_more': not last}})
        cursor = nxt
    return {'kind': kind, 'captured_by': CAPTURED_BY, 'retrieved_at': stamp(retrieved), 'pages': pages}


def request_capture(status=200, ended=-30, rid=REQ, endpoint=ev.ENDPOINT, retrieved=-1, items=None):
    item = {'request_id': rid, 'endpoint_id': endpoint, 'started_at': stamp(-50), 'sent_at': stamp(-50),
            'ended_at': None if ended is None else stamp(ended), 'status_code': status, 'duration': 20.0}
    return chained('fal_request_record', urls()[0], 'items', [items if items is not None else [item]], retrieved)


def event(rid=REQ, quantity=5, unit_price=0.10, unit='seconds', endpoint=ev.ENDPOINT, minutes=-45):
    total = round(quantity * unit_price, 9)
    return {'request_id': rid, 'endpoint_id': endpoint, 'timestamp': stamp(minutes), 'quantity': quantity,
            'output_units': quantity, 'unit': unit, 'unit_price': unit_price, 'percent_discount': None,
            'cost_subtotal': total, 'cost_discount': 0, 'cost_total': total,
            'cost_estimate_nano_usd': int(round(total * 1e9))}


def billing_capture(events, retrieved=-1, pages=None, cursors=None):
    return chained('fal_billing_events', urls()[1], 'billing_events', pages or [events], retrieved, cursors)


def run(i=None, r=None, req=None, bill=None, now=NOW):
    return ev.evaluate(i or intent(), r or reservation(), req or request_capture(), bill, now=now)


def never_authorizes(d):
    assert d['resubmit_authorized'] is False and d['release_authorized'] is False


# ------------------------------------------------------------------ decisions

def test_delayed_then_ready_at_pinned_terms():
    d = run(bill=billing_capture([]))
    assert d['code'] == 'PENDING_USAGE' and d['settle'] is False
    d = run(bill=billing_capture([event()]))
    assert d['code'] == ev.SETTLE_READY and d['receipt']['amount_cents'] == 50
    assert d['receipt']['cost_nano_usd'] == 500000000
    assert run(bill=billing_capture([event()]))['receipt'] == d['receipt']       # deterministic
    never_authorizes(d)


def test_already_settled_and_settled_for_other_request():
    assert run(r=reservation(state='settled', providerRequestId=REQ), bill=billing_capture([event()]))['code'] \
        == ev.ALREADY_SETTLED
    assert run(r=reservation(state='settled', providerRequestId='other'),
               bill=billing_capture([event()]))['code'] == 'HOLD_SETTLED_FOR_OTHER_REQUEST'


def test_status_flag_never_settles_and_missing_usage_holds_after_window():
    for status in (200, 500, 422, 499):
        d = run(req=request_capture(status=status), bill=billing_capture([]))
        assert d['code'] == 'PENDING_USAGE' and not d['settle']
    late = NOW + ev.USAGE_WINDOW + timedelta(minutes=1)
    mins = int((late - NOW).total_seconds() // 60) - 1
    d = run(req=request_capture(status=500, retrieved=mins), bill=billing_capture([], retrieved=mins), now=late)
    assert d['code'] == 'HOLD_USAGE_MISSING_AFTER_WINDOW'
    never_authorizes(d)


def test_failed_request_settles_only_on_explicit_record():
    d = run(req=request_capture(status=500), bill=billing_capture([event(quantity=0)]))
    assert d['code'] == ev.SETTLE_READY and d['receipt']['amount_cents'] == 0
    d = run(req=request_capture(status=499), bill=billing_capture([event()]))
    assert d['code'] == ev.SETTLE_READY and d['receipt']['amount_cents'] == 50


def test_successful_request_requires_usage_but_can_be_fully_discounted():
    zero_usage = run(bill=billing_capture([event(quantity=0)]))
    assert zero_usage['code'] == 'HOLD_TERMS_MISMATCH'
    assert not zero_usage['settle'] and 'receipt' not in zero_usage
    never_authorizes(zero_usage)

    discounted = dict(event(), percent_discount=100, cost_discount=0.5,
                      cost_total=0, cost_estimate_nano_usd=0)
    clean = run(bill=billing_capture([discounted]))
    assert clean['code'] == ev.SETTLE_READY
    assert clean['receipt']['amount_cents'] == clean['receipt']['cost_nano_usd'] == 0
    never_authorizes(clean)

    for wrong_terms in (dict(discounted, unit='video'),
                        dict(discounted, unit_price=0.20, cost_subtotal=1.0, cost_discount=1.0)):
        assert run(bill=billing_capture([wrong_terms]))['code'] == 'HOLD_TERMS_MISMATCH'


def test_failed_request_zero_usage_requires_truly_zero_charge():
    near_zero = dict(event(quantity=0), cost_estimate_nano_usd=1)
    d = run(req=request_capture(status=500), bill=billing_capture([near_zero]))
    assert d['code'] == 'HOLD_INCONSISTENT_EVENT' and not d['settle']
    never_authorizes(d)


def test_not_terminal_or_missing_record_pending_and_unknown_submit_holds():
    assert run(req=request_capture(ended=None, status=None), bill=billing_capture([event()]))['code'] \
        == 'PENDING_NOT_TERMINAL'
    assert run(req=request_capture(items=[]), bill=billing_capture([event()]))['code'] == 'PENDING_REQUEST_RECORD'
    d = run(i=intent(state='submitting', providerRequestId=''), bill=billing_capture([event()]))
    assert d['code'] == 'HOLD_UNKNOWN_SUBMIT_OUTCOME' and not d['settle']


def test_duplicate_wrong_request_endpoint_and_aggregate_hold():
    other = str(uuid4())
    assert run(bill=billing_capture([event(), event()]))['code'] == 'HOLD_DUPLICATE_USAGE'
    assert run(bill=billing_capture(None, pages=[[event()], [event()]]))['code'] == 'HOLD_DUPLICATE_USAGE'
    assert run(bill=billing_capture([event(rid=other)]))['code'] == 'HOLD_WRONG_REQUEST_USAGE'
    assert run(bill=billing_capture([event(endpoint='wan/v2.6/image-to-video')]))['code'] == 'HOLD_WRONG_ENDPOINT'
    agg = billing_capture([])
    agg['pages'][0]['response'] = {'time_series': [], 'next_cursor': None, 'has_more': False}
    assert run(bill=agg)['code'] == 'HOLD_AGGREGATE_EVIDENCE'


def test_terms_arithmetic_and_reservation_bound():
    bad_sum, bad_nano, boolean = event(), event(), event()
    bad_sum['cost_total'] = 0.30
    bad_nano['cost_estimate_nano_usd'] = 300000000
    boolean['quantity'] = True
    for e in (event(unit_price=0.15), event(quantity=10), event(unit='video')):
        assert run(bill=billing_capture([e]))['code'] == 'HOLD_TERMS_MISMATCH'
    for e in (bad_sum, bad_nano, boolean):
        assert run(bill=billing_capture([e]))['code'] == 'HOLD_INCONSISTENT_EVENT'
    assert run(r=reservation(reservedCents=30), bill=billing_capture([event()]))['code'] == 'HOLD_OVER_RESERVATION'


def test_stale_or_future_evidence_holds():
    assert run(req=request_capture(retrieved=-200), bill=billing_capture([event()]))['code'] == 'HOLD_STALE_EVIDENCE'
    assert run(bill=billing_capture([event()], retrieved=-40))['code'] == 'HOLD_STALE_EVIDENCE'
    assert run(bill=billing_capture([event(minutes=-120)]))['code'] == 'HOLD_STALE_EVIDENCE'
    assert run(bill=billing_capture([event()], retrieved=5))['code'] == 'HOLD_STALE_EVIDENCE'


# ------------------------------------------------------------------ A6-05: scope and chain

@pytest.mark.parametrize('case', ['unrelated_request', 'other_request_id', 'dropped_start', 'reordered_params',
                                  'other_host', 'swapped_kinds', 'captured_by', 'extra_key'])
def test_capture_must_be_the_canonical_query(case):
    req, bill = request_capture(), billing_capture([event()])
    if case == 'unrelated_request':
        bill['pages'][0]['request'] = 'GET something else entirely'
        req['pages'][0]['request'] = 'GET unrelated'
    if case == 'other_request_id':
        bill['pages'][0]['request'] = urls(str(uuid4()))[1]
    if case == 'dropped_start':
        bill['pages'][0]['request'] = bill['pages'][0]['request'].split('&start=')[0]
    if case == 'reordered_params':
        base, query = bill['pages'][0]['request'].split('?')
        bill['pages'][0]['request'] = base + '?' + '&'.join(reversed(query.split('&')))
    if case == 'other_host':
        bill['pages'][0]['request'] = bill['pages'][0]['request'].replace('api.fal.ai', 'api.fal.ai.example')
    if case == 'swapped_kinds':
        req['kind'], bill['kind'] = bill['kind'], req['kind']
    if case == 'captured_by':
        bill['captured_by'] = 'worker'
    if case == 'extra_key':
        bill['note'] = 'x'
    d = run(req=req, bill=bill)
    assert d['code'].startswith('HOLD') and not d['settle'], case


def test_pages_must_follow_the_previous_cursor():
    good = billing_capture(None, pages=[[], [event()]])
    assert run(bill=good)['code'] == ev.SETTLE_READY
    wrong_cursor = billing_capture(None, pages=[[], [event()]])
    wrong_cursor['pages'][1]['request'] = page_url(urls()[1], 'some-other-cursor')
    spliced = billing_capture(None, pages=[[], [event()]])
    spliced['pages'][1]['request'] = urls()[1]             # page 2 re-requested page 1
    dangling = billing_capture(None, pages=[[], [event()]])
    dangling['pages'].pop()
    for capture in (wrong_cursor, spliced):
        assert run(bill=capture)['code'] == 'HOLD_EVIDENCE_SCOPE'
    assert run(bill=dangling)['code'] == 'HOLD_INCOMPLETE_EVIDENCE'


def test_module_decides_only():
    assert not hasattr(ev, 'settle') and not hasattr(ev, 'verifier')
    import ast
    from pathlib import Path
    tree = ast.parse(Path(ev.__file__).read_text())
    imported = {a.name.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert imported <= {'hashlib', 'json', 'math', 're', 'datetime', 'decimal', 'finance_controls',
                        'fal_provider', 'fal_capture_envelope'}


def test_repeated_cursor_holds():
    looped = billing_capture(None, pages=[[], [], [event()]], cursors=['c1', 'c1'])
    assert run(bill=looped)['code'] == 'HOLD_EVIDENCE_SCOPE'
    distinct = billing_capture(None, pages=[[], [], [event()]], cursors=['c1', 'c2'])
    assert run(bill=distinct)['code'] == ev.SETTLE_READY
