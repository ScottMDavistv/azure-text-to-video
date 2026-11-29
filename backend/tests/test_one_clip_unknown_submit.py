"""Unknown submit outcome: no second POST, tagged evidence only. Fixtures only."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from uuid import uuid4

import pytest
import requests

from budgeted_worker_service import process_one_clip_job
from fal_one_clip import OneClipHeld, binding
from fal_provider import FalQueueClient, ONE_CLIP_MODEL, one_clip_tag
from one_clip_fixtures import Wire, context
from one_clip_reconciliation import CANDIDATE, reconcile_unknown_submission
from provider_submission_ledger import read_intent


def posts(wire):
    return [c for c in wire.calls if c[0] == 'POST']


def fresh_client(wire=None):
    wire = wire or Wire()
    return FalQueueClient(model_id=ONE_CLIP_MODEL, api_key='offline-fixture-not-a-key',
                          session=wire, one_clip=True), wire


def held(args):
    with pytest.raises(OneClipHeld) as error:
        process_one_clip_job(**args)
    assert str(error.value) == 'One-clip held; reconcile existing evidence'
    return error.value


def unresolved(args):
    intent = read_intent(args['submission_table'], args['job_id'])
    assert intent['state'] == 'submitting' and intent['providerRequestId'] == ''
    return intent


# ------------------------------------------------------------------ the tag

def test_post_carries_operation_tag_and_polling_does_not(monkeypatch):
    args, wire = context(monkeypatch)
    process_one_clip_job(**args)
    [post] = posts(wire)
    assert post[2]['headers']['X-Fal-Tags'] == 'vr-op=' + args['job_id']
    assert all('X-Fal-Tags' not in c[2]['headers'] for c in wire.calls if c[0] == 'GET')
    for bad in (None, '', 'not-a-uuid', args['job_id'].upper(), 'vr-op=x,other=y'):
        with pytest.raises(ValueError):
            one_clip_tag(bad)
    with pytest.raises(ValueError):
        FalQueueClient(model_id='fal-ai/x/y', api_key='k', session=Wire()).submit('p', operation_id=args['job_id'])


# ------------------------------------------------------------------ no second POST

def test_transport_timeout_holds_and_restarts_never_repost(monkeypatch):
    args, wire = context(monkeypatch)

    class TimeoutWire(Wire):
        def request(self, method, url, **kwargs):
            if method == 'POST':
                self.calls.append((method, url, kwargs))
                raise requests.Timeout('SECRET read timeout after accept')
            return super().request(method, url, **kwargs)
    timing_out = TimeoutWire()
    args['client'], _ = fresh_client(timing_out)
    held(args)
    assert len(posts(timing_out)) == 1
    for _ in range(3):
        args['client'], restart = fresh_client()
        held(args)
        assert restart.calls == []
    unresolved(args)


def test_crash_after_accept_before_id_persistence_never_reposts(monkeypatch):
    args, wire = context(monkeypatch)

    def killed(*a, **k):
        raise SystemExit('process killed before request ID write')
    with monkeypatch.context() as m:
        m.setattr('fal_safe_submission.record_provider_request_id', killed)
        with pytest.raises(SystemExit):
            process_one_clip_job(**args)
    assert len(posts(wire)) == 1
    intent = unresolved(args)
    args['client'], restart = fresh_client()
    held(args)
    assert restart.calls == [] and read_intent(args['submission_table'], args['job_id']) == intent


def test_duplicate_deliveries_after_unknown_and_after_success(monkeypatch):
    args, wire = context(monkeypatch)
    wire.lost = True
    held(args)
    for _ in range(5):                       # the same job delivered again and again
        args['client'], restart = fresh_client()
        held(args)
        assert restart.calls == []
    assert len(posts(wire)) == 1
    ok, ok_wire = context(monkeypatch)
    for _ in range(5):
        assert process_one_clip_job(**ok)['status'] == 'awaiting_private_validation'
    assert len(posts(ok_wire)) == 1
    assert all(c[0] == 'GET' for c in ok_wire.calls[1:])


@pytest.mark.parametrize('workers', [2, 8, 16])
def test_concurrent_workers_from_queued_submit_once(monkeypatch, workers):
    args, wire = context(monkeypatch)
    gate = Barrier(workers)

    def run(_):
        gate.wait()
        try:
            return process_one_clip_job(**args)['status']
        except OneClipHeld:
            return 'held'
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(run, range(workers)))
    assert len(posts(wire)) == 1
    assert set(results) <= {'held', 'awaiting_private_validation'}


def test_concurrent_workers_on_unknown_outcome_never_post(monkeypatch):
    args, wire = context(monkeypatch)
    wire.lost = True
    held(args)
    gate, clients = Barrier(8), [fresh_client() for _ in range(8)]

    def run(i):
        gate.wait()
        try:
            process_one_clip_job(**dict(args, client=clients[i][0]))
            return 'ran'
        except OneClipHeld:
            return 'held'
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert set(pool.map(run, range(8))) == {'held'}
    assert all(w.calls == [] for _, w in clients) and len(posts(wire)) == 1
    unresolved(args)


# ------------------------------------------------------------------ reconciliation

NOW = datetime.now(timezone.utc)


def stamp(minutes):
    return (NOW + timedelta(minutes=minutes)).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def unknown(monkeypatch):
    args, wire = context(monkeypatch)
    wire.lost = True
    held(args)
    intent = dict(read_intent(args['submission_table'], args['job_id']))
    intent['createdAt'] = stamp(-30)
    job = args['jobs_table'].rows['video', args['job_id']]
    return intent, binding(job), args['job_id'], wire.rid


CREATED = {}


def canon(path, params):
    from fal_capture_envelope import canonical_url
    return canonical_url(path, params)


def envelope(kind, url, key, items):
    from fal_capture_envelope import CAPTURED_BY
    return {'kind': kind, 'captured_by': CAPTURED_BY, 'retrieved_at': stamp(-1),
            'pages': [{'request': url, 'response': {key: items, 'next_cursor': None, 'has_more': False}}]}


def tagged_url(job_id):
    from fal_capture_envelope import utc, window_start
    return canon('billing-events', [('source', 'tagged-billed'), ('endpoint_id', ONE_CLIP_MODEL),
                                    ('tag', 'vr-op=' + job_id), ('start', window_start(utc(stamp(-30))))])


def tagged(job_id, events):
    return envelope('fal_tagged_billing_events', tagged_url(job_id), 'billing_events', events)


def event(job_id, rid, **over):
    row = {'request_id': rid, 'endpoint_id': ONE_CLIP_MODEL, 'timestamp': stamp(-20),
           'tags': {'vr-op': job_id}, 'quantity': 5, 'unit': 'second', 'cost_total': 0.5}
    row.update(over)
    return row


def record(rid, endpoint=ONE_CLIP_MODEL):
    url = canon('requests/by-endpoint', [('endpoint_id', ONE_CLIP_MODEL), ('request_id', rid)])
    return envelope('fal_request_record', url, 'items',
                    [{'request_id': rid, 'endpoint_id': endpoint, 'started_at': stamp(-20),
                      'sent_at': stamp(-20), 'ended_at': stamp(-10), 'status_code': 200}])


def never_authorizes(d):
    assert not any(d[k] for k in ('resubmit_authorized', 'attach_authorized',
                                  'settle_authorized', 'release_authorized'))


def test_single_tagged_request_is_identified_not_attached(monkeypatch):
    intent, expected, jid, rid = unknown(monkeypatch)
    d = reconcile_unknown_submission(intent, expected, tagged(jid, [event(jid, rid)]), record(rid), now=NOW)
    assert d['code'] == CANDIDATE and d['request_id'] == rid and d['terminal'] is True
    never_authorizes(d)


def test_absent_evidence_never_means_refused(monkeypatch):
    intent, expected, jid, rid = unknown(monkeypatch)
    d = reconcile_unknown_submission(intent, expected, tagged(jid, []), None, now=NOW)
    assert d['code'] == 'HOLD_NO_PROVIDER_EVIDENCE'
    never_authorizes(d)


def test_two_requests_under_one_tag_hold(monkeypatch):
    intent, expected, jid, rid = unknown(monkeypatch)
    other = str(uuid4())
    d = reconcile_unknown_submission(intent, expected, tagged(jid, [event(jid, rid), event(jid, other)]),
                                     record(rid), now=NOW)
    assert d['code'] == 'HOLD_MULTIPLE_PROVIDER_REQUESTS'


@pytest.mark.parametrize('case', ['wrong_tag', 'no_tags', 'wrong_endpoint', 'untagged_query', 'default_source',
                                  'aggregate', 'incomplete', 'stale', 'event_before_intent', 'record_mismatch',
                                  'record_wrong_endpoint', 'binding_drift', 'known_id'])
def test_wrong_scope_stale_or_partial_evidence_holds(monkeypatch, case):
    intent, expected, jid, rid = unknown(monkeypatch)
    bill, rec = tagged(jid, [event(jid, rid)]), record(rid)
    if case == 'wrong_tag':
        bill = tagged(jid, [event(jid, rid, tags={'vr-op': str(uuid4())})])
    if case == 'no_tags':
        bill = tagged(jid, [event(jid, rid, tags={})])
    if case == 'wrong_endpoint':
        bill = tagged(jid, [event(jid, rid, endpoint_id='fal-ai/kling-video/v3/pro/text-to-video')])
    if case == 'untagged_query':
        bill['pages'][0]['request'] = bill['pages'][0]['request'].split('&tag=')[0]
    if case == 'default_source':
        bill['pages'][0]['request'] = bill['pages'][0]['request'].replace('source=tagged-billed&', '')
    if case == 'aggregate':
        bill['pages'][0]['response'] = {'time_series': [], 'next_cursor': None, 'has_more': False}
    if case == 'incomplete':
        bill['pages'][0]['response'].update(next_cursor='Mg==', has_more=True)
    if case == 'stale':
        bill['retrieved_at'] = stamp(-300)
    if case == 'event_before_intent':
        bill = tagged(jid, [event(jid, rid, timestamp=stamp(-90))])
    if case == 'record_mismatch':
        rec = record(str(uuid4()))
    if case == 'record_wrong_endpoint':
        rec = record(rid, endpoint='fal-ai/other/model')
    if case == 'binding_drift':
        expected = dict(expected, promptHash='0' * 64)
    if case == 'known_id':
        intent = dict(intent, state='submitted', providerRequestId=rid)
    d = reconcile_unknown_submission(intent, expected, bill, rec, now=NOW)
    if case == 'known_id':
        assert d['code'] == 'NOT_APPLICABLE_REQUEST_ID_KNOWN'
    else:
        assert d['code'].startswith('HOLD'), case
    never_authorizes(d)


def test_reconciler_has_no_network_or_storage_writes():
    import ast
    from pathlib import Path
    import one_clip_reconciliation as r
    tree = ast.parse(Path(r.__file__).read_text())
    calls = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert not calls & {'submit', 'status', 'result', 'request', 'update_entity', 'create_entity',
                        'submit_transaction', 'urlopen', 'get_entity'}
