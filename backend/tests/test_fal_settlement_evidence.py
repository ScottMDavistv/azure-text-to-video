"""Offline settlement-evidence tests. Fabricated Fal records only; no network.

Uses the real reservation, submission-intent and unique-receipt settlement code
against an in-memory table with ETag and atomic-batch semantics.
"""
import copy
from datetime import datetime, timedelta, timezone
from threading import Lock
from uuid import uuid4

import pytest
from azure.core.exceptions import HttpResponseError, ResourceExistsError, ResourceNotFoundError

import fal_settlement_evidence as ev
from finance_controls import PARTITION, FinanceDenied, reserve, scope_key
from provider_submission_ledger import claim_intent, create_intent, read_intent, record_provider_request_id

NOW = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)
REQ = 'a1b2c3d4-e5f6-4789-8bcd-ef1234567890'


class Row(dict):
    def __init__(self, data, version):
        super().__init__(data)
        self.metadata = {'etag': str(version)}


class Table:
    def __init__(self):
        self.rows, self.versions, self.lock = {}, {}, Lock()

    def _key(self, e):
        return (e['PartitionKey'], e['RowKey'])

    def get_entity(self, *, partition_key, row_key):
        with self.lock:
            k = (partition_key, row_key)
            if k not in self.rows:
                raise ResourceNotFoundError('not found')
            return Row(self.rows[k], self.versions[k])

    def create_entity(self, entity):
        with self.lock:
            k = self._key(entity)
            if k in self.rows:
                raise ResourceExistsError('exists')
            self.rows[k], self.versions[k] = dict(entity), 1

    def update_entity(self, *, entity, mode, etag, match_condition):
        with self.lock:
            k = self._key(entity)
            if k not in self.rows or str(self.versions[k]) != etag:
                err = HttpResponseError(message='etag')
                err.status_code = 412
                raise err
            self.rows[k] = dict(entity)
            self.versions[k] += 1

    def submit_transaction(self, operations, *, retry_total=0):
        assert retry_total == 0
        with self.lock:
            seen = set()
            for op in operations:
                kind, entity = op[:2]
                k = self._key(entity)
                assert k not in seen
                seen.add(k)
                if kind == 'create' and k in self.rows:
                    err = HttpResponseError(message='exists')
                    err.status_code = 409
                    raise err
                if kind == 'update' and (k not in self.rows or op[2]['etag'] != str(self.versions[k])):
                    err = HttpResponseError(message='etag')
                    err.status_code = 412
                    raise err
            for op in operations:
                k = self._key(op[1])
                self.rows[k] = dict(op[1])
                self.versions[k] = self.versions.get(k, 0) + 1


def stamp(minutes):
    return (NOW + timedelta(minutes=minutes)).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def world(request_id=REQ, reserved=75):
    fin, subs = Table(), Table()
    project, job = str(uuid4()), str(uuid4())
    for key in ('global:fal', scope_key(project)):
        fin.create_entity({'PartitionKey': PARTITION, 'RowKey': key, 'ceilingCents': 100,
                           'spentCents': 0, 'reservedCents': 0, 'schemaVersion': 1})
    reserve(fin, project, job, reserved)
    create_intent(subs, job)
    # Pin the durable creation time to the fixture clock.
    row = subs.get_entity(partition_key='fal-submission-intents', row_key=job)
    subs.update_entity(entity={**row, 'createdAt': stamp(-60)}, mode=None,
                       etag=row.metadata['etag'], match_condition=None)
    claim_intent(subs, job)
    if request_id:
        record_provider_request_id(subs, job, request_id)
    return fin, subs, project, job


def reservation(fin, job):
    return fin.get_entity(partition_key=PARTITION, row_key='reservation:' + job)


def request_capture(status=200, ended=-30, request_id=REQ, endpoint=ev.ENDPOINT, retrieved=-1, extra=None):
    item = {'request_id': request_id, 'endpoint_id': endpoint, 'started_at': stamp(-50),
            'sent_at': stamp(-50), 'ended_at': None if ended is None else stamp(ended),
            'status_code': status, 'duration': 20.0}
    items = [item] + (extra or [])
    return {'kind': 'fal_request_record', 'request': f'GET /v1/models/requests/by-endpoint?request_id={request_id}',
            'retrieved_at': stamp(retrieved), 'response': [{'items': items, 'next_cursor': None, 'has_more': False}]}


def event(request_id=REQ, quantity=5, unit_price=0.10, unit='second', endpoint=ev.ENDPOINT, minutes=-45):
    total = round(quantity * unit_price, 9)
    return {'request_id': request_id, 'endpoint_id': endpoint, 'timestamp': stamp(minutes),
            'quantity': quantity, 'output_units': quantity, 'unit': unit, 'unit_price': unit_price,
            'percent_discount': None, 'cost_subtotal': total, 'cost_discount': 0, 'cost_total': total,
            'cost_estimate_nano_usd': int(round(total * 1e9))}


def billing_capture(events, retrieved=-1, pages=None):
    return {'kind': 'fal_billing_events', 'request': f'GET /v1/models/billing-events?request_id={REQ}',
            'retrieved_at': stamp(retrieved),
            'response': pages or [{'billing_events': events, 'next_cursor': None, 'has_more': False}]}


def evaluate(subs, fin, job, req, bill, now=NOW):
    return ev.evaluate(read_intent(subs, job), reservation(fin, job), req, bill, now=now)


def never_authorizes(d):
    assert d['resubmit_authorized'] is False and d['release_authorized'] is False


# ------------------------------------------------------------------ happy path

def test_delayed_usage_then_exactly_one_settlement():
    fin, subs, project, job = world()
    pending = evaluate(subs, fin, job, request_capture(), billing_capture([]))
    assert pending['code'] == 'PENDING_USAGE' and pending['settle'] is False
    ready = evaluate(subs, fin, job, request_capture(), billing_capture([event()]))
    assert ready['code'] == ev.SETTLE_READY
    assert ready['receipt']['amount_cents'] == 50          # 5 s x $0.10
    assert ready['receipt']['cost_nano_usd'] == 500000000
    out = ev.settle(fin, subs, ready)
    assert out['state'] == 'settled' and out['actual_cents'] == 50
    for key in ('global:fal', scope_key(project)):
        limit = fin.get_entity(partition_key=PARTITION, row_key=key)
        assert (limit['reservedCents'], limit['spentCents']) == (0, 50)
    again = evaluate(subs, fin, job, request_capture(), billing_capture([event()]))
    assert again['code'] == ev.ALREADY_SETTLED and again['settle'] is False
    with pytest.raises(FinanceDenied):
        ev.settle(fin, subs, ready)   # same evidence, second attempt
    for d in (pending, ready, again):
        never_authorizes(d)


def test_concurrent_double_settlement_commits_once():
    from concurrent.futures import ThreadPoolExecutor
    fin, subs, project, job = world()
    ready = evaluate(subs, fin, job, request_capture(), billing_capture([event()]))

    def attempt(_):
        try:
            ev.settle(fin, subs, ready)
            return 'settled'
        except FinanceDenied:
            return 'denied'
    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(attempt, range(6)))
    assert outcomes.count('settled') == 1
    limit = fin.get_entity(partition_key=PARTITION, row_key='global:fal')
    assert limit['spentCents'] == 50


def test_same_request_evidence_cannot_settle_another_job():
    fin, subs, project, job = world()
    ready = evaluate(subs, fin, job, request_capture(), billing_capture([event()]))
    other = copy.deepcopy(ready)
    other['receipt']['job_id'] = str(uuid4())
    other['job_id'] = other['receipt']['job_id']
    with pytest.raises(FinanceDenied):
        ev.settle(fin, subs, other)
    assert reservation(fin, job)['state'] == 'reserved'


# ------------------------------------------------------------------ never infer a charge

def test_status_flag_alone_never_settles_and_missing_usage_holds_after_window():
    fin, subs, project, job = world()
    for status in (200, 500, 422, 499):
        d = evaluate(subs, fin, job, request_capture(status=status), billing_capture([]))
        assert d['code'] == 'PENDING_USAGE' and not d['settle'], status
    late = NOW + ev.USAGE_WINDOW + timedelta(minutes=1)
    late_req = request_capture(status=500, retrieved=int((late - NOW).total_seconds() // 60) - 1)
    late_bill = billing_capture([], retrieved=int((late - NOW).total_seconds() // 60) - 1)
    d = evaluate(subs, fin, job, late_req, late_bill, now=late)
    assert d['code'] == 'HOLD_USAGE_MISSING_AFTER_WINDOW'
    never_authorizes(d)
    assert reservation(fin, job)['state'] == 'reserved'


def test_failed_or_cancelled_request_settles_only_on_an_explicit_record():
    fin, subs, project, job = world()
    zero = event(quantity=0)
    d = evaluate(subs, fin, job, request_capture(status=500), billing_capture([zero]))
    assert d['code'] == ev.SETTLE_READY and d['receipt']['amount_cents'] == 0
    assert d['receipt']['outcome'] == 'failed_or_cancelled'
    assert ev.settle(fin, subs, d)['actual_cents'] == 0
    fin2, subs2, _, job2 = world()
    charged = evaluate(subs2, fin2, job2, request_capture(status=499), billing_capture([event()]))
    assert charged['code'] == ev.SETTLE_READY and charged['receipt']['amount_cents'] == 50


def test_not_terminal_or_missing_request_record_stays_pending():
    fin, subs, project, job = world()
    assert evaluate(subs, fin, job, request_capture(ended=None, status=None),
                    billing_capture([event()]))['code'] == 'PENDING_NOT_TERMINAL'
    empty = request_capture()
    empty['response'][0]['items'] = []
    assert evaluate(subs, fin, job, empty, billing_capture([event()]))['code'] == 'PENDING_REQUEST_RECORD'


def test_unknown_submit_outcome_holds_even_with_matching_usage():
    fin, subs, project, job = world(request_id=None)
    d = evaluate(subs, fin, job, request_capture(), billing_capture([event()]))
    assert d['code'] == 'HOLD_UNKNOWN_SUBMIT_OUTCOME' and not d['settle']
    never_authorizes(d)
    with pytest.raises(ev.EvidenceHold):
        ev.settle(fin, subs, d)


# ------------------------------------------------------------------ wrong, duplicate, aggregate

def test_duplicate_usage_holds_without_deduplication():
    fin, subs, project, job = world()
    for events in ([event(), event()], [event(), event(minutes=-44)]):
        assert evaluate(subs, fin, job, request_capture(), billing_capture(events))['code'] == 'HOLD_DUPLICATE_USAGE'
    split = [{'billing_events': [event()], 'next_cursor': 'Mg==', 'has_more': True},
             {'billing_events': [event()], 'next_cursor': None, 'has_more': False}]
    assert evaluate(subs, fin, job, request_capture(),
                    billing_capture(None, pages=split))['code'] == 'HOLD_DUPLICATE_USAGE'


def test_wrong_request_or_endpoint_usage_holds():
    fin, subs, project, job = world()
    other = 'ffffffff-e5f6-4789-8bcd-ef1234567890'
    cases = {
        'HOLD_WRONG_REQUEST_USAGE': [event(request_id=other)],
        'HOLD_WRONG_ENDPOINT': [event(endpoint='fal-ai/kling-video/v3/standard/text-to-video')],
    }
    for code, events in cases.items():
        assert evaluate(subs, fin, job, request_capture(), billing_capture(events))['code'] == code
    mixed = [event(), event(request_id=other)]
    assert evaluate(subs, fin, job, request_capture(), billing_capture(mixed))['code'] == 'HOLD_WRONG_REQUEST_USAGE'
    assert evaluate(subs, fin, job, request_capture(request_id=other),
                    billing_capture([event()]))['code'] == 'HOLD_WRONG_REQUEST_RECORD'


def test_dashboard_or_aggregate_totals_are_not_request_level_matches():
    fin, subs, project, job = world()
    dashboard = [{'time_series': [{'bucket': stamp(-60), 'results': [
        {'endpoint_id': ev.ENDPOINT, 'unit': 'second', 'quantity': 3, 'cost': 0.336}]}],
        'next_cursor': None, 'has_more': False}]
    d = evaluate(subs, fin, job, request_capture(), billing_capture(None, pages=dashboard))
    assert d['code'] == 'HOLD_AGGREGATE_EVIDENCE' and not d['settle']
    no_id = event()
    del no_id['request_id']
    assert evaluate(subs, fin, job, request_capture(),
                    billing_capture([no_id]))['code'] == 'HOLD_WRONG_REQUEST_USAGE'


# ------------------------------------------------------------------ terms, arithmetic, freshness

def test_terms_arithmetic_and_reservation_bounds():
    fin, subs, project, job = world()
    bad_sum = event()
    bad_sum['cost_total'] = 0.30
    bad_nano = event()
    bad_nano['cost_estimate_nano_usd'] = 300000000
    boolean = event()
    boolean['quantity'] = True
    cases = {
        'HOLD_TERMS_MISMATCH': [event(unit_price=0.15), event(quantity=10), event(unit='video')],
        'HOLD_INCONSISTENT_EVENT': [bad_sum, bad_nano, boolean],
    }
    for code, events in cases.items():
        for e in events:
            assert evaluate(subs, fin, job, request_capture(), billing_capture([e]))['code'] == code
    fin2, subs2, _, job2 = world(reserved=30)
    assert evaluate(subs2, fin2, job2, request_capture(),
                    billing_capture([event()]))['code'] == 'HOLD_OVER_RESERVATION'


def test_incomplete_stale_reused_and_misordered_evidence_holds():
    fin, subs, project, job = world()
    more = [{'billing_events': [event()], 'next_cursor': 'Mg==', 'has_more': True}]
    assert evaluate(subs, fin, job, request_capture(),
                    billing_capture(None, pages=more))['code'] == 'HOLD_INCOMPLETE_EVIDENCE'
    assert evaluate(subs, fin, job, request_capture(retrieved=-200),
                    billing_capture([event()]))['code'] == 'HOLD_STALE_EVIDENCE'
    assert evaluate(subs, fin, job, request_capture(),
                    billing_capture([event()], retrieved=-40))['code'] == 'HOLD_STALE_EVIDENCE'
    assert evaluate(subs, fin, job, request_capture(),
                    billing_capture([event(minutes=-120)]))['code'] == 'HOLD_STALE_EVIDENCE'
    swapped = request_capture()
    swapped['kind'] = 'fal_billing_events'
    assert evaluate(subs, fin, job, swapped, billing_capture([event()]))['code'] == 'HOLD_EVIDENCE'
    assert evaluate(subs, fin, job, request_capture(),
                    billing_capture([event()], retrieved=5))['code'] == 'HOLD_STALE_EVIDENCE'


def test_verifier_binds_exactly_one_decision():
    fin, subs, project, job = world()
    ready = evaluate(subs, fin, job, request_capture(), billing_capture([event()]))
    r = ready['receipt']
    verify = ev.verifier(ready)
    assert verify(r['job_id'], r['request_id'], r['receipt_id'], r['amount_cents'], r) is True
    assert verify(r['job_id'], r['request_id'], r['receipt_id'], 51, r) is False
    assert verify(r['job_id'], r['request_id'], r['receipt_id'], r['amount_cents'], dict(r)) is False
    assert ev.verifier({'code': 'PENDING_USAGE'})(r['job_id'], r['request_id'], r['receipt_id'],
                                                   r['amount_cents'], r) is False
    assert ev.verifier(True)(r['job_id'], r['request_id'], r['receipt_id'], r['amount_cents'], r) is False


def test_module_has_no_network_or_credential_access():
    import ast
    from pathlib import Path
    tree = ast.parse(Path(ev.__file__).read_text())
    imported = {a.name.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert imported <= {'hashlib', 'json', 'math', 're', 'datetime', 'decimal', 'finance_controls',
                        'finance_recovery', 'fal_provider'}
    assert 'os.getenv' not in Path(ev.__file__).read_text() and 'environ' not in Path(ev.__file__).read_text()
