"""Owner-run capture of Fal Platform API records into canonical envelopes.

Runs only in the owner's settlement step, never in the worker. Uses a read-only
key passed explicitly: FAL_BILLING_KEY for billing events, FAL_REQUESTS_KEY for
request records (in the settlement command). A key is never logged, stored in a
capture, or accepted from a page. Each page is
requested at exactly the canonical URL; the next page is requested only with the
cursor the previous page returned. No retries, redirects or proxies.
"""
import json
from datetime import datetime, timezone

from fal_capture_envelope import API, CAPTURED_BY, MAX_PAGES, page_url

MAX_PAGE_BYTES = 1024 * 1024


class CaptureFailed(RuntimeError):
    pass


def capture(*, kind, base_url, items_key, session, read_key, clock=None):
    if not base_url.startswith(API) or not isinstance(read_key, str) or not read_key.strip():
        raise CaptureFailed('Canonical query and read key required')
    clock = clock or (lambda: datetime.now(timezone.utc))
    pages, cursor, seen = [], None, set()
    for _ in range(MAX_PAGES):
        url = page_url(base_url, cursor)
        response = session.request('GET', url, headers={'Authorization': 'Key ' + read_key},
                                   timeout=30, allow_redirects=False, stream=True)
        try:
            if response.status_code != 200:
                raise CaptureFailed('Fal platform read failed')
            body = bytearray()
            for chunk in response.iter_content(chunk_size=16384):
                if len(body) + len(chunk) > MAX_PAGE_BYTES:
                    raise CaptureFailed('Fal platform page oversized')
                body.extend(chunk)
        finally:
            response.close()
        try:
            page = json.loads(body)
        except ValueError:
            raise CaptureFailed('Fal platform page unreadable') from None
        if type(page) is not dict or items_key not in page:
            raise CaptureFailed('Unexpected Fal platform page')
        pages.append({'request': url, 'response': page})
        cursor = page.get('next_cursor')
        if page.get('has_more') is not True:
            # A terminal page must say so exactly: has_more false and no cursor.
            if page.get('has_more') is not False or 'next_cursor' not in page or cursor is not None:
                raise CaptureFailed('Fal platform terminal page inconsistent')
            break
        if type(cursor) is not str or not cursor or cursor in seen:
            raise CaptureFailed('Fal platform cursor missing or repeated')
        seen.add(cursor)
    else:
        raise CaptureFailed('Too many pages')
    return {'kind': kind, 'captured_by': CAPTURED_BY,
            'retrieved_at': clock().strftime('%Y-%m-%dT%H:%M:%S.%fZ'), 'pages': pages}
