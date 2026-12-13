"""Settlement evidence for one pinned Fal request. Offline; no network, no credentials.

Binds one durable submission intent (job/operation ID, canonical Fal request ID)
and its open reservation to the provider's own request-level records:

- request record   GET /v1/models/requests/by-endpoint  (terminal outcome only)
- billing events   GET /v1/models/billing-events         (the only charge evidence)

Both are captured by the owner-run fal_billing_capture tool with a billing-scoped
key that never enters the worker, as canonical cursor-chained envelopes (see
fal_capture_envelope). A status code is never a charge, a missing event is never
a zero charge, and an aggregate or dashboard total is never a request-level match.
This module only decides. The one settlement path is one_clip_receipts.settle_one_clip,
fed by one_clip_billing_source.CapturedBillingSource.
"""
import hashlib
import json
import math
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fal_capture_envelope import (CaptureHold, FAL_WAN27_FIXTURE_ENDPOINT, canonical_url,
                                  chained_items, window_start)
from finance_controls import check_id
from fal_provider import ONE_CLIP_MODEL

ENDPOINT = ONE_CLIP_MODEL
# Pinned Release 3 request: Wan 2.6, 5 s at 720p (profile wan26-single-5s-720p-v1).
# Rate from the model page: $0.10 per second for 720p. Unit spelled exactly as Fal's billing events
# report it: "seconds" (live billing-events read for request 01a2348b, 2026-12-04; round 10).
PILOT_TERMS = {'unit': 'seconds', 'quantity': Decimal('5'), 'unit_price': Decimal('0.10')}
# Round 11 (settle review 10, Medium): for the ONE A10 re-run, settlement accepts only the exact billing
# event Fal reported for request 01a2348b (0028 read, 2026-12-04 16:24Z): 5 seconds billed and output at
# $0.10, no discount, $0.50 total -- every field and the canonical fingerprint. Any other event for the same
# request (fewer output units, a discount, an explicit zero, a changed amount) holds HOLD_PILOT_EVENT_MISMATCH.
PILOT_EVENT = {'request_id': '01a2348b-600e-7841-8444-4b142760b780', 'endpoint_id': 'wan/v2.6/text-to-video',
               'timestamp': '2026-12-02T02:18:52.494321000Z', 'quantity': 5, 'output_units': 5,
               'unit': 'seconds', 'unit_price': 0.1, 'percent_discount': 0, 'cost_subtotal': 0.5,
               'cost_discount': 0, 'cost_total': 0.5, 'cost_estimate_nano_usd': 500000000}
PILOT_EVENT_SHA256 = '3d0d0dc1535f6303c3c4cd9d9e46a6c4df879e80b83f31727f94a5b2f8383955'
PILOT_CENTS = 50
USAGE_WINDOW = timedelta(hours=24)       # after this, missing usage needs a human
CLOCK_SKEW = timedelta(minutes=5)
REQUEST_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')

SETTLE_READY = 'SETTLE_READY'
ALREADY_SETTLED = 'ALREADY_SETTLED'


class EvidenceHold(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def need(value, code):
    if not value:
        raise EvidenceHold(code)


def decision(code, **extra):
    out = {'code': code, 'settle': code == SETTLE_READY, 'resubmit_authorized': False,
           'release_authorized': False}
    out.update(extra)
    return out


def utc(value, code='HOLD_EVIDENCE'):
    need(type(value) is str and re.fullmatch(
        r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?(Z|[+-]\d{2}:\d{2})', value), code)
    text = value.replace('Z', '+00:00')
    if '.' in text:
        head, tail = text.split('.', 1)
        frac, zone = tail[:-6], tail[-6:]
        text = head + '.' + frac[:6].ljust(6, '0') + zone
    try:
        return datetime.fromisoformat(text).astimezone(timezone.utc)
    except ValueError:
        raise EvidenceHold(code) from None


def number(value, code):
    # Booleans are ints in Python; never accept them as amounts.
    need(type(value) in (int, float) and not isinstance(value, bool) and
         math.isfinite(value) and value >= 0, code)
    return Decimal(str(value))


def terminal_record(items, request_id, *, endpoint=ENDPOINT):
    rows = [r for r in items if type(r) is dict and r.get('request_id') == request_id]
    need(len(rows) == len(items), 'HOLD_WRONG_REQUEST_RECORD')
    if not rows:
        return None
    need(len(rows) == 1, 'HOLD_DUPLICATE_REQUEST_RECORD')
    row = rows[0]
    need(row.get('endpoint_id') == endpoint, 'HOLD_WRONG_ENDPOINT')
    started = utc(row.get('started_at'))
    ended = row.get('ended_at')
    status = row.get('status_code')
    if ended is None:
        return {'terminal': False, 'started': started}
    need(type(status) is int and not isinstance(status, bool) and 100 <= status <= 599, 'HOLD_EVIDENCE')
    ended = utc(ended)
    need(started <= ended, 'HOLD_EVIDENCE')
    return {'terminal': True, 'started': started, 'ended': ended, 'status_code': status}


def event_charge(event, request_id, terms, *, allow_zero_quantity, endpoint=ENDPOINT):
    need(type(event) is dict, 'HOLD_EVIDENCE')
    need(event.get('request_id') == request_id, 'HOLD_WRONG_REQUEST_USAGE')
    need(event.get('endpoint_id') == endpoint, 'HOLD_WRONG_ENDPOINT')
    quantity = number(event.get('quantity'), 'HOLD_INCONSISTENT_EVENT')
    price = number(event.get('unit_price'), 'HOLD_INCONSISTENT_EVENT')
    subtotal = number(event.get('cost_subtotal'), 'HOLD_INCONSISTENT_EVENT')
    discount = number(event.get('cost_discount'), 'HOLD_INCONSISTENT_EVENT')
    total = number(event.get('cost_total'), 'HOLD_INCONSISTENT_EVENT')
    nano = event.get('cost_estimate_nano_usd')
    need(type(nano) in (int, float) and not isinstance(nano, bool) and nano >= 0 and
         Decimal(str(nano)) == Decimal(str(nano)).to_integral_value(), 'HOLD_INCONSISTENT_EVENT')
    nano = int(nano)
    # Arithmetic must agree with itself before the amount is trusted.
    need(abs(quantity * price - subtotal) <= Decimal('0.000001') and
         abs(subtotal - discount - total) <= Decimal('0.000001') and
         abs(total * 1000000000 - nano) <= 1, 'HOLD_INCONSISTENT_EVENT')
    if total == 0 and quantity == 0:
        # A completed render must still report its agreed usage, even if a
        # discount made the charge zero. Preserve explicit no-usage settlement
        # only for the existing failed/cancelled request path.
        need(allow_zero_quantity, 'HOLD_TERMS_MISMATCH')
        need(nano == 0 and subtotal == 0 and discount == 0, 'HOLD_INCONSISTENT_EVENT')
        return 0, 0
    need(event.get('unit') == terms['unit'] and quantity == terms['quantity'] and
         price == terms['unit_price'], 'HOLD_TERMS_MISMATCH')
    # Round up to whole cents: never settle below the provider's charge.
    return -(-nano // 10000000), nano


def canonical_queries(request_id, created, *, endpoint=ENDPOINT):
    """The only two Fal reads settlement accepts, derived from the durable intent."""
    need(type(request_id) is str and REQUEST_ID.fullmatch(request_id), 'HOLD_EVIDENCE')
    need(type(endpoint) is str and endpoint in (ENDPOINT, FAL_WAN27_FIXTURE_ENDPOINT),
         'HOLD_WRONG_ENDPOINT')
    return (canonical_url('requests/by-endpoint', [('endpoint_id', endpoint), ('request_id', request_id)]),
            canonical_url('billing-events', [('endpoint_id', endpoint), ('request_id', request_id),
                                             ('start', window_start(created))]))


def pilot_event_ok(event):
    """Exactly the observed A10 event: same keys, same values, same JSON types, same fingerprint."""
    if type(event) is not dict or set(event) != set(PILOT_EVENT):
        return False
    if any(type(event[k]) is not type(v) or event[k] != v for k, v in PILOT_EVENT.items()):
        return False
    canonical = json.dumps(event, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(canonical.encode()).hexdigest() == PILOT_EVENT_SHA256


def evaluate(intent, reservation, request_capture, billing_capture, *, now, terms=PILOT_TERMS,
             ledger_state_checked=True, pinned_event=False, endpoint=ENDPOINT):
    """Return one decision. Never raises; never resubmits; never releases funds.

    ledger_state_checked=False is for the receipt source used by settle_one_clip,
    which enforces reservation state itself; the reservation amount bound stays.
    """
    try:
        need(type(intent) is not bool and hasattr(intent, 'get'), 'HOLD_EVIDENCE')
        job_id = check_id(intent.get('RowKey'))
        state = intent.get('state')
        request_id = intent.get('providerRequestId')
        # Fal may have accepted the POST, but without a durable ID nothing here binds.
        need(state == 'submitted' and type(request_id) is str and REQUEST_ID.fullmatch(request_id),
             'HOLD_UNKNOWN_SUBMIT_OUTCOME')
        need(hasattr(reservation, 'get'), 'HOLD_EVIDENCE')
        if ledger_state_checked and reservation.get('state') == 'settled':
            need(reservation.get('providerRequestId') == request_id, 'HOLD_SETTLED_FOR_OTHER_REQUEST')
            return decision(ALREADY_SETTLED, job_id=job_id, request_id=request_id)
        need((reservation.get('state') == 'reserved' or not ledger_state_checked) and
             type(reservation.get('reservedCents')) is int, 'HOLD_RESERVATION')
        created = utc(intent.get('createdAt'))

        request_url, billing_url = canonical_queries(request_id, created, endpoint=endpoint)
        items, req_time = chained_items(request_capture, kind='fal_request_record', base_url=request_url,
                                        items_key='items', now=now)
        record = terminal_record(items, request_id, endpoint=endpoint)
        if record is None:
            return decision('PENDING_REQUEST_RECORD', job_id=job_id, request_id=request_id)
        need(record['started'] >= created - CLOCK_SKEW, 'HOLD_STALE_EVIDENCE')
        if not record['terminal']:
            return decision('PENDING_NOT_TERMINAL', job_id=job_id, request_id=request_id)
        need(req_time >= record['ended'], 'HOLD_STALE_EVIDENCE')

        events, bill_time = chained_items(billing_capture, kind='fal_billing_events', base_url=billing_url,
                                          items_key='billing_events', now=now)
        need(bill_time >= record['ended'], 'HOLD_STALE_EVIDENCE')
        outcome = 'success' if 200 <= record['status_code'] < 300 else 'failed_or_cancelled'
        if not events:
            # No event is not a zero charge, whatever the status code says.
            code = ('PENDING_USAGE' if bill_time - record['ended'] < USAGE_WINDOW
                    else 'HOLD_USAGE_MISSING_AFTER_WINDOW')
            return decision(code, job_id=job_id, request_id=request_id, outcome=outcome)
        for e in events:
            need(type(e) is dict and e.get('request_id') == request_id, 'HOLD_WRONG_REQUEST_USAGE')
        need(len(events) == 1, 'HOLD_DUPLICATE_USAGE')
        event = events[0]
        if pinned_event:
            # Round 11: before any amount logic (also before failed-request zero usage).
            need(request_id == PILOT_EVENT['request_id'] and pilot_event_ok(event), 'HOLD_PILOT_EVENT_MISMATCH')
        when = utc(event.get('timestamp'))
        need(created - CLOCK_SKEW <= when <= bill_time + CLOCK_SKEW, 'HOLD_STALE_EVIDENCE')
        cents, nano = event_charge(event, request_id, terms,
                                   allow_zero_quantity=outcome == 'failed_or_cancelled', endpoint=endpoint)
        need(cents <= reservation['reservedCents'], 'HOLD_OVER_RESERVATION')
        if pinned_event:
            need(cents == PILOT_CENTS and nano == PILOT_EVENT['cost_estimate_nano_usd'], 'HOLD_PILOT_EVENT_MISMATCH')
        canonical = json.dumps(event, sort_keys=True, separators=(',', ':'))
        digest = hashlib.sha256(canonical.encode()).hexdigest()
        receipt = {'provider': 'fal', 'job_id': job_id, 'request_id': request_id,
                   'endpoint_id': endpoint, 'receipt_id': 'fal-billing-v1:' + request_id + ':' + digest[:32],
                   'amount_cents': cents, 'cost_nano_usd': nano, 'event_sha256': digest,
                   'terminal_status_code': record['status_code'], 'outcome': outcome}
        return decision(SETTLE_READY, job_id=job_id, request_id=request_id, receipt=receipt)
    except (EvidenceHold, CaptureHold) as exc:
        return decision(exc.code)
    except BaseException:
        return decision('HOLD_UNKNOWN')

