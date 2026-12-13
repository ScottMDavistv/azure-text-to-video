"""Canonical, cursor-chained capture envelopes for Fal Platform API reads. Offline.

A capture is {kind, captured_by, retrieved_at, pages: [{request, response}, ...]}.
Each page's request must be exactly the canonical URL the evaluator derives from
its own trusted inputs (intent, job, request ID): fixed host and path, fixed
parameters in fixed order, and on every later page exactly `&cursor=<previous
page's next_cursor>`. So a capture of some other query, or pages stitched from
different queries, cannot pass. This binds content to the request that produced
it; it does not prove who ran the request: captures come only from the owner-run
fal_billing_capture tool, and a file's authenticity rests on that custody.
"""
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

API = 'https://api.fal.ai/v1/models/'
CAPTURED_BY = 'owner-billing-capture-v1'
# Test-only endpoint: receipt matching never enables a real provider submit.
FAL_WAN27_FIXTURE_ENDPOINT = 'fal-ai/wan/v2.7/text-to-video'
MAX_PAGES = 100
MAX_CAPTURE_AGE = timedelta(hours=2)
AGGREGATE_KEYS = frozenset({'time_series', 'summary', 'results', 'bucket'})


class CaptureHold(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def need(value, code):
    if not value:
        raise CaptureHold(code)


def utc(value, code='HOLD_EVIDENCE'):
    need(type(value) is str and re.fullmatch(
        r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?(Z|[+-]\d{2}:\d{2})', value), code)
    text = value.replace('Z', '+00:00')
    if '.' in text:
        head, tail = text.split('.', 1)
        text = head + '.' + tail[:-6][:6].ljust(6, '0') + tail[-6:]
    try:
        return datetime.fromisoformat(text).astimezone(timezone.utc)
    except ValueError:
        raise CaptureHold(code) from None


def canonical_url(path, params):
    """params: ordered (name, value) pairs; the order is part of the canon."""
    need(path in ('billing-events', 'requests/by-endpoint'), 'HOLD_EVIDENCE_SCOPE')
    return API + path + '?' + urlencode(params)


def page_url(base, cursor):
    return base if cursor is None else base + '&' + urlencode([('cursor', cursor)])


def chained_items(capture, *, kind, base_url, items_key, now):
    """Return (items, retrieved_at) from a complete, canonical cursor chain."""
    need(type(capture) is dict and set(capture) == {'kind', 'captured_by', 'retrieved_at', 'pages'} and
         capture['kind'] == kind and capture['captured_by'] == CAPTURED_BY, 'HOLD_EVIDENCE')
    retrieved = utc(capture['retrieved_at'])
    need(timedelta(0) <= now - retrieved <= MAX_CAPTURE_AGE, 'HOLD_STALE_EVIDENCE')
    pages = capture['pages']
    need(type(pages) is list and 1 <= len(pages) <= MAX_PAGES, 'HOLD_EVIDENCE')
    items, cursor, seen = [], None, set()
    for i, page in enumerate(pages):
        need(type(page) is dict and set(page) == {'request', 'response'}, 'HOLD_EVIDENCE')
        need(page['request'] == page_url(base_url, cursor), 'HOLD_EVIDENCE_SCOPE')
        body = page['response']
        need(type(body) is dict, 'HOLD_EVIDENCE')
        need(not AGGREGATE_KEYS & set(body), 'HOLD_AGGREGATE_EVIDENCE')
        need(set(body) == {items_key, 'next_cursor', 'has_more'} and type(body[items_key]) is list and
             type(body['has_more']) is bool, 'HOLD_EVIDENCE')
        last = i == len(pages) - 1
        nxt = body['next_cursor']
        if last:
            need(nxt is None and body['has_more'] is False, 'HOLD_INCOMPLETE_EVIDENCE')
        else:
            need(type(nxt) is str and nxt and body['has_more'] is True, 'HOLD_INCOMPLETE_EVIDENCE')
            # A cursor may appear once: a repeat means a loop or replayed pages.
            need(nxt not in seen, 'HOLD_EVIDENCE_SCOPE')
            seen.add(nxt)
        items.extend(body[items_key])
        cursor = nxt
    return items, retrieved


def window_start(created):
    """Billing events default to the last 24 h; bind the query to the intent's day."""
    return created.astimezone(timezone.utc).date().isoformat()
