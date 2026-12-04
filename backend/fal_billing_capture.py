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


def _read_page(session, url, read_key, timeout, deadline, clock, state):
    """One GET and its body. The response is always closed HERE, on the thread that reads it
    (A20.5 settle review 5): a caller that has given up only sets state['abandoned']; it never
    calls close() itself, because close() can block behind this thread's socket read."""
    def abandoned():
        return state is not None and state.get('abandoned')
    # A20.5 (settle review 6, Low): a worker that resumes after its caller gave up (or after the
    # deadline) never starts the GET.
    if abandoned() or (deadline is not None and clock() >= deadline):
        raise CaptureFailed('Fal platform read abandoned at the deadline')
    response = session.request('GET', url, headers={'Authorization': 'Key ' + read_key},
                               timeout=timeout, allow_redirects=False, stream=True)
    try:
        if abandoned():
            raise CaptureFailed('Fal platform read abandoned at the deadline')
        if response.status_code != 200:
            # Round 10: the HTTP status (an integer, never the body) says which read failed and why.
            status = response.status_code if type(response.status_code) is int else 0
            raise CaptureFailed('Fal platform read failed (HTTP %d)' % status)
        body = bytearray()
        for chunk in response.iter_content(chunk_size=1024):
            if abandoned():
                raise CaptureFailed('Fal platform read abandoned at the deadline')
            if len(body) + len(chunk) > MAX_PAGE_BYTES:
                raise CaptureFailed('Fal platform page oversized')
            if deadline is not None and clock() > deadline:
                raise CaptureFailed('Fal platform page finished after the read deadline')
            body.extend(chunk)
        if deadline is not None and clock() > deadline:
            raise CaptureFailed('Fal platform page finished after the read deadline')
        return bytes(body)
    finally:
        response.close()


def _read_page_before(session, url, read_key, timeout, deadline, clock):
    """A20.5 (settle review 4): ONE cancellable deadline over the whole page -- connection, response
    headers and body. requests' timeout is only an inactivity timeout, so the page is read on a worker
    thread and the caller waits no longer than the remaining time; on expiry the caller flags the page
    abandoned and returns immediately (the worker closes the response), and the page is refused.
    A late result from the worker is never used."""
    import threading
    state, result = {}, {}

    def work():
        try:
            result['body'] = _read_page(session, url, read_key, timeout, deadline, clock, state)
        except BaseException as exc:               # surfaced to the caller below
            result['error'] = exc
    worker = threading.Thread(target=work, name='fal-capture-page', daemon=True)
    worker.start()
    worker.join(max(0.0, (deadline - clock()).total_seconds()))
    if worker.is_alive():
        # A20.5 (settle review 5, Medium): return at once. The caller does NOT close the response:
        # on a real urllib3 stream close() waits for the worker's in-progress socket read. The worker
        # sees the flag at its next chunk (1 KiB) and closes the response in its own finally. A
        # trickling server can keep that worker (a daemon thread) alive past the deadline -- each
        # socket read is bounded only by the per-read inactivity timeout -- but the caller has already
        # returned, the page is refused, and the worker's late result is never read.
        state['abandoned'] = True
        raise CaptureFailed('Fal platform read did not finish before the read deadline')
    if 'error' in result:
        error = result['error']
        if isinstance(error, CaptureFailed):
            raise error
        raise CaptureFailed('Fal platform read failed') from None
    if clock() > deadline:
        raise CaptureFailed('Fal platform page finished after the read deadline')
    return result['body']


READ_LABELS = {'fal_request_record': 'request record', 'fal_billing_events': 'billing events'}


def _no_duplicate_keys(pairs):
    """L-47: json.loads keeps the last of duplicate keys; a Fal page with a duplicate key is refused."""
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError('duplicate JSON key')
    return dict(pairs)


def capture(*, kind, base_url, items_key, session, read_key, clock=None, deadline=None):
    """L-41: every CaptureFailed names which read failed with a fixed label (request record / billing events)."""
    label = READ_LABELS.get(kind, 'Fal read')
    try:
        return _capture(kind=kind, base_url=base_url, items_key=items_key, session=session,
                        read_key=read_key, clock=clock, deadline=deadline)
    except CaptureFailed as exc:
        raise CaptureFailed(label + ': ' + str(exc)) from None


def _capture(*, kind, base_url, items_key, session, read_key, clock=None, deadline=None):
    """deadline (A20.5, settle reviews 2-4): an aware UTC datetime. No page is started once it has
    passed, and each page -- connection, headers and body -- must finish before it: the caller never
    waits past the deadline (on expiry it returns at once; the reading thread closes the response) and a page that finishes late is refused."""
    if not base_url.startswith(API) or not isinstance(read_key, str) or not read_key.strip():
        raise CaptureFailed('Canonical query and read key required')
    clock = clock or (lambda: datetime.now(timezone.utc))
    pages, cursor, seen = [], None, set()
    for _ in range(MAX_PAGES):
        url = page_url(base_url, cursor)
        timeout = 30
        if deadline is not None:
            remaining = (deadline - clock()).total_seconds()
            if remaining <= 1:
                raise CaptureFailed('Read time budget exhausted')
            timeout = min(30, remaining)
        if deadline is None:
            body = _read_page(session, url, read_key, timeout, None, clock, None)
        else:
            body = _read_page_before(session, url, read_key, timeout, deadline, clock)
        try:
            page = json.loads(body, object_pairs_hook=_no_duplicate_keys)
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
