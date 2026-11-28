"""Reconcile an unknown one-clip submit outcome from Fal's own records. Offline.

Case: the intent is `submitting` with no provider request ID. Fal may have accepted
the POST (the response was lost, timed out, or the process died before the ID was
written). The only binding we sent is the request tag `vr-op=<job_id>` on the POST.

Evidence is owner-captured, never fetched here and never from the worker:
  tagged billing events  GET /v1/models/billing-events?source=tagged-billed&tag=vr-op=<job_id>
  request record         GET /v1/models/requests/by-endpoint?endpoint_id=...&request_id=<id>

This module decides; it never resubmits, never writes the request ID into the
intent, never settles and never releases a reservation. A missing event is not
proof the POST was refused: tag reporting may be off for the account, the request
may be pending or unbilled, or billing may be delayed.
"""
import re
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fal_provider import ONE_CLIP_MODEL, ONE_CLIP_TAG_KEY

MAX_CAPTURE_AGE = timedelta(hours=2)
CLOCK_SKEW = timedelta(minutes=5)
CANDIDATE = 'CANDIDATE_REQUEST_IDENTIFIED'


class Hold(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def need(value, code):
    if not value:
        raise Hold(code)


def decision(code, **extra):
    out = {'code': code, 'resubmit_authorized': False, 'attach_authorized': False,
           'settle_authorized': False, 'release_authorized': False}
    out.update(extra)
    return out


def canonical_uuid(value, code):
    try:
        need(type(value) is str and str(UUID(value)) == value, code)
    except (ValueError, AttributeError):
        raise Hold(code) from None
    return value


def utc(value):
    need(type(value) is str and re.fullmatch(
        r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?(Z|[+-]\d{2}:\d{2})', value), 'HOLD_EVIDENCE')
    text = value.replace('Z', '+00:00')
    if '.' in text:
        head, tail = text.split('.', 1)
        text = head + '.' + tail[:-6][:6].ljust(6, '0') + tail[-6:]
    try:
        return datetime.fromisoformat(text).astimezone(timezone.utc)
    except ValueError:
        raise Hold('HOLD_EVIDENCE') from None


def envelope(capture, kind, now):
    need(type(capture) is dict and set(capture) == {'kind', 'request', 'retrieved_at', 'response'} and
         capture['kind'] == kind and type(capture['request']) is str, 'HOLD_EVIDENCE')
    retrieved = utc(capture['retrieved_at'])
    need(timedelta(0) <= now - retrieved <= MAX_CAPTURE_AGE, 'HOLD_STALE_EVIDENCE')
    return capture['request'], capture['response'], retrieved


def pages(response, key):
    need(type(response) is list and 1 <= len(response) <= 100, 'HOLD_EVIDENCE')
    out = []
    for i, page in enumerate(response):
        need(type(page) is dict, 'HOLD_EVIDENCE')
        need(not {'time_series', 'summary', 'results', 'bucket'} & set(page), 'HOLD_AGGREGATE_EVIDENCE')
        last = i == len(response) - 1
        need(set(page) == {key, 'next_cursor', 'has_more'} and type(page[key]) is list and
             page['has_more'] is (not last) and
             ((page['next_cursor'] is None) if last else (type(page['next_cursor']) is str and page['next_cursor'])),
             'HOLD_INCOMPLETE_EVIDENCE')
        out.extend(page[key])
    return out


def reconcile_unknown_submission(intent, expected_binding, tagged_billing, request_record, *, now):
    """One decision for an unresolved intent. Never raises; authorizes nothing."""
    try:
        need(hasattr(intent, 'get'), 'HOLD_EVIDENCE')
        job_id = canonical_uuid(intent.get('RowKey'), 'HOLD_EVIDENCE')
        if intent.get('state') == 'submitted' and intent.get('providerRequestId'):
            return decision('NOT_APPLICABLE_REQUEST_ID_KNOWN', job_id=job_id)
        need(intent.get('state') == 'submitting' and intent.get('providerRequestId') == '',
             'HOLD_INTENT_STATE')
        need(type(expected_binding) is dict and expected_binding.get('modelId') == ONE_CLIP_MODEL and
             all(intent.get(k) == v for k, v in expected_binding.items()), 'HOLD_BINDING_MISMATCH')
        created = utc(intent.get('createdAt'))
        tag = ONE_CLIP_TAG_KEY + '=' + job_id

        request, response, retrieved = envelope(tagged_billing, 'fal_tagged_billing_events', now)
        # The query itself must be the tag-scoped, tagged pivot for this job.
        need('source=tagged-billed' in request and 'tag=' + tag in request, 'HOLD_EVIDENCE_SCOPE')
        events = pages(response, 'billing_events')
        for e in events:
            need(type(e) is dict and type(e.get('tags')) is dict and
                 e['tags'].get(ONE_CLIP_TAG_KEY) == job_id, 'HOLD_WRONG_TAG')
            need(e.get('endpoint_id') == ONE_CLIP_MODEL, 'HOLD_WRONG_ENDPOINT')
            canonical_uuid(e.get('request_id'), 'HOLD_EVIDENCE')
            when = utc(e.get('timestamp'))
            need(created - CLOCK_SKEW <= when <= retrieved + CLOCK_SKEW, 'HOLD_STALE_EVIDENCE')
        ids = sorted({e['request_id'] for e in events})
        if not ids:
            # Absence is not refusal: no tag reporting, pending, unbilled or delayed.
            return decision('HOLD_NO_PROVIDER_EVIDENCE', job_id=job_id)
        # Two provider requests under one operation tag means a second POST happened.
        need(len(ids) == 1, 'HOLD_MULTIPLE_PROVIDER_REQUESTS')
        request_id = ids[0]

        request, response, _ = envelope(request_record, 'fal_request_record', now)
        need('request_id=' + request_id in request, 'HOLD_EVIDENCE_SCOPE')
        items = pages(response, 'items')
        need(len(items) == 1 and type(items[0]) is dict and items[0].get('request_id') == request_id and
             items[0].get('endpoint_id') == ONE_CLIP_MODEL, 'HOLD_REQUEST_RECORD')
        need(utc(items[0].get('started_at')) >= created - CLOCK_SKEW, 'HOLD_STALE_EVIDENCE')
        # Identified, not attached: recording this ID and resuming GET-only polling
        # is a separate, explicitly approved operator action.
        return decision(CANDIDATE, job_id=job_id, request_id=request_id,
                        terminal=items[0].get('ended_at') is not None,
                        status_code=items[0].get('status_code'))
    except Hold as exc:
        return decision(exc.code)
    except Exception:
        return decision('HOLD_UNKNOWN')
