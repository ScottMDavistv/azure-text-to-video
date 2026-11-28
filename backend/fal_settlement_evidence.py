"""Settlement evidence for one pinned Fal request. Offline; no network, no credentials.

Binds one durable submission intent (job/operation ID, canonical Fal request ID)
and its open reservation to the provider's own request-level records:

- request record   GET /v1/models/requests/by-endpoint  (terminal outcome only)
- billing events   GET /v1/models/billing-events         (the only charge evidence)

Both are captured by the owner with a billing-scoped key that never enters the
worker, saved as envelopes {kind, request, retrieved_at, response}. A status code
is never a charge, a missing event is never a zero charge, and an aggregate or
dashboard total is never a request-level match. Settlement itself still goes
through finance_recovery.settle_unique_receipt, which deduplicates by provider
request and receipt atomically; this module only decides whether evidence allows it.
"""
import hashlib
import json
import math
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from finance_controls import check_id
from fal_provider import ONE_CLIP_MODEL

ENDPOINT = ONE_CLIP_MODEL
# Pinned Release 3 request: Wan 2.6, 5 s at 720p (profile wan26-single-5s-720p-v1).
# Rate from the model page: $0.10 per second for 720p.
PILOT_TERMS = {'unit': 'second', 'quantity': Decimal('5'), 'unit_price': Decimal('0.10')}
USAGE_WINDOW = timedelta(hours=24)       # after this, missing usage needs a human
MAX_CAPTURE_AGE = timedelta(hours=2)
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


def envelope(capture, kind, now):
    need(type(capture) is dict and set(capture) == {'kind', 'request', 'retrieved_at', 'response'} and
         capture['kind'] == kind and type(capture['request']) is str, 'HOLD_EVIDENCE')
    retrieved = utc(capture['retrieved_at'])
    need(timedelta(0) <= now - retrieved <= MAX_CAPTURE_AGE, 'HOLD_STALE_EVIDENCE')
    return capture['response'], retrieved


def pages(response, items_key):
    """Complete cursor chain: every page but the last has a cursor; the last has none."""
    need(type(response) is list and 1 <= len(response) <= 100, 'HOLD_EVIDENCE')
    out = []
    for i, page in enumerate(response):
        need(type(page) is dict, 'HOLD_EVIDENCE')
        # A dashboard or aggregate usage view is not request-level evidence.
        need(not {'time_series', 'summary', 'results', 'bucket'} & set(page), 'HOLD_AGGREGATE_EVIDENCE')
        need(set(page) == {items_key, 'next_cursor', 'has_more'} and type(page[items_key]) is list and
             type(page['has_more']) is bool, 'HOLD_EVIDENCE')
        last = i == len(response) - 1
        need(page['has_more'] is (not last) and
             ((page['next_cursor'] is None) if last else (type(page['next_cursor']) is str and page['next_cursor'])),
             'HOLD_INCOMPLETE_EVIDENCE')
        out.extend(page[items_key])
    return out


def terminal_record(items, request_id):
    rows = [r for r in items if type(r) is dict and r.get('request_id') == request_id]
    need(len(rows) == len(items), 'HOLD_WRONG_REQUEST_RECORD')
    if not rows:
        return None
    need(len(rows) == 1, 'HOLD_DUPLICATE_REQUEST_RECORD')
    row = rows[0]
    need(row.get('endpoint_id') == ENDPOINT, 'HOLD_WRONG_ENDPOINT')
    started = utc(row.get('started_at'))
    ended = row.get('ended_at')
    status = row.get('status_code')
    if ended is None:
        return {'terminal': False, 'started': started}
    need(type(status) is int and not isinstance(status, bool) and 100 <= status <= 599, 'HOLD_EVIDENCE')
    ended = utc(ended)
    need(started <= ended, 'HOLD_EVIDENCE')
    return {'terminal': True, 'started': started, 'ended': ended, 'status_code': status}


def event_charge(event, request_id, terms):
    need(type(event) is dict, 'HOLD_EVIDENCE')
    need(event.get('request_id') == request_id, 'HOLD_WRONG_REQUEST_USAGE')
    need(event.get('endpoint_id') == ENDPOINT, 'HOLD_WRONG_ENDPOINT')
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
        return 0, nano       # an explicit zero-charge record, not an inferred one
    need(event.get('unit') == terms['unit'] and quantity == terms['quantity'] and
         price == terms['unit_price'], 'HOLD_TERMS_MISMATCH')
    # Round up to whole cents: never settle below the provider's charge.
    return -(-nano // 10000000), nano


def evaluate(intent, reservation, request_capture, billing_capture, *, now, terms=PILOT_TERMS,
             ledger_state_checked=True):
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

        response, req_time = envelope(request_capture, 'fal_request_record', now)
        record = terminal_record(pages(response, 'items'), request_id)
        if record is None:
            return decision('PENDING_REQUEST_RECORD', job_id=job_id, request_id=request_id)
        need(record['started'] >= created - CLOCK_SKEW, 'HOLD_STALE_EVIDENCE')
        if not record['terminal']:
            return decision('PENDING_NOT_TERMINAL', job_id=job_id, request_id=request_id)
        need(req_time >= record['ended'], 'HOLD_STALE_EVIDENCE')

        response, bill_time = envelope(billing_capture, 'fal_billing_events', now)
        need(bill_time >= record['ended'], 'HOLD_STALE_EVIDENCE')
        events = pages(response, 'billing_events')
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
        when = utc(event.get('timestamp'))
        need(created - CLOCK_SKEW <= when <= bill_time + CLOCK_SKEW, 'HOLD_STALE_EVIDENCE')
        cents, nano = event_charge(event, request_id, terms)
        need(cents <= reservation['reservedCents'], 'HOLD_OVER_RESERVATION')
        canonical = json.dumps(event, sort_keys=True, separators=(',', ':'))
        digest = hashlib.sha256(canonical.encode()).hexdigest()
        receipt = {'provider': 'fal', 'job_id': job_id, 'request_id': request_id,
                   'endpoint_id': ENDPOINT, 'receipt_id': 'fal-billing-v1:' + request_id + ':' + digest[:32],
                   'amount_cents': cents, 'cost_nano_usd': nano, 'event_sha256': digest,
                   'terminal_status_code': record['status_code'], 'outcome': outcome}
        return decision(SETTLE_READY, job_id=job_id, request_id=request_id, receipt=receipt)
    except EvidenceHold as exc:
        return decision(exc.code)
    except BaseException:
        return decision('HOLD_UNKNOWN')


def verifier(result):
    """Verifier for settle_unique_receipt bound to exactly one SETTLE_READY decision."""
    ready = type(result) is dict and result.get('code') == SETTLE_READY
    receipt = result.get('receipt') if ready else None

    def verify(job_id, request_id, receipt_id, cents, provider_receipt):
        return (ready and provider_receipt is receipt and job_id == receipt['job_id'] and
                request_id == receipt['request_id'] and receipt_id == receipt['receipt_id'] and
                type(cents) is int and cents == receipt['amount_cents'])
    return verify


def settle(finance_table, submission_table, result):
    """Settle once through the atomic, deduplicating ledger path."""
    from finance_recovery import settle_unique_receipt
    need(type(result) is dict and result.get('code') == SETTLE_READY, 'HOLD_NOT_SETTLE_READY')
    r = result['receipt']
    return settle_unique_receipt(
        finance_table, submission_table=submission_table, job_id=r['job_id'],
        actual_cents=r['amount_cents'], provider_request_id=r['request_id'],
        receipt_id=r['receipt_id'], provider_receipt=r, verify_provider_receipt=verifier(result))

