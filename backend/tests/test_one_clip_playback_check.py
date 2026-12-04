"""A12: the owner playback check is read-only and PASSes only on the settled, pinned A10 clip."""
import json

import pytest

from test_one_clip_media import clip  # noqa: F401  (fixture)
from test_one_clip_settle_pins import world  # noqa: F401  (fixture)


def _soon(minutes):
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime('%Y-%m-%dT%H:%M:%SZ')


def _settled(world):
    import one_clip_settle_cli as cli
    args, d, ids, container = world
    assert cli.settle(*ids, enable_settlement=True, deps=d)['status'] == 'completed'
    return args, d, container


def _check(args, d, container, anonymous=(409, 'PublicAccessNotPermitted')):
    from one_clip_playback_check import check_playback
    return check_playback(jobs_table=args['jobs_table'], finance_table=args['finance_table'],
                          submission_table=args['submission_table'], container=container,
                          pin=d['pilot'], anonymous_get=lambda url: anonymous)


def _states(out):
    return {c['check']: c['state'] for c in out['checks']}


def test_settled_pilot_passes_and_writes_nothing(world):
    args, d, container = _settled(world)
    before = (args['jobs_table'].updates, dict(args['jobs_table'].tags))
    out = _check(args, d, container)
    assert out['result'] == 'PASS' and set(_states(out).values()) == {'pass'} and out['writes'] == 0
    assert (args['jobs_table'].updates, dict(args['jobs_table'].tags)) == before


def test_before_settlement_it_fails_not_passes(world):
    args, d, ids, container = world
    out = _check(args, d, container)
    assert out['result'] == 'FAIL'
    assert _states(out)['job'] == 'fail' and _states(out)['settlement'] == 'fail'


@pytest.mark.parametrize('field,value', [('status', 'processing'), ('billingStatus', 'awaiting_verified_charge'),
                                         ('artifactSha256', '0' * 64), ('artifactBytes', 1),
                                         ('blobName', 'renders/other.mp4')])
def test_any_job_row_difference_fails(world, field, value):
    args, d, container = _settled(world)
    args['jobs_table'].rows['video', args['job_id']][field] = value
    out = _check(args, d, container)
    assert out['result'] == 'FAIL' and _states(out)['job'] == 'fail'


@pytest.mark.parametrize('field,value', [('state', 'reserved'), ('providerRequestId', 'other'),
                                         ('receiptKey', ''), ('actualCents', 999), ('actualCents', 1.5)])
def test_any_settlement_difference_fails(world, field, value):
    from finance_controls import PARTITION
    args, d, container = _settled(world)
    args['finance_table'].rows[PARTITION, 'reservation:' + args['job_id']][field] = value
    out = _check(args, d, container)
    assert out['result'] == 'FAIL' and _states(out)['settlement'] == 'fail'


def test_public_container_or_changed_bytes_is_not_a_pass(world, monkeypatch):
    args, d, container = _settled(world)
    monkeypatch.setattr(container, 'get_container_properties', lambda **kw: {'public_access': 'blob'})
    out = _check(args, d, container)
    assert out['result'] != 'PASS' and _states(out)['artifact'] != 'pass'


@pytest.mark.parametrize('status', [200, 206, 302])
def test_anonymous_access_that_is_not_refused_fails(world, status):
    args, d, container = _settled(world)
    out = _check(args, d, container, anonymous=(status, None))
    assert out['result'] == 'FAIL' and _states(out)['anonymous'] == 'fail'


@pytest.mark.parametrize('answer', [(409, 'ContainerBeingDeleted'), (409, None), (500, 'InternalError'), (403, None)])
def test_a_status_without_a_recognized_azure_denial_is_unverified(world, answer):
    args, d, container = _settled(world)
    out = _check(args, d, container, anonymous=answer)
    assert out['result'] == 'UNVERIFIED' and _states(out)['anonymous'] == 'unverified'


def test_unreadable_record_is_unverified_never_pass(world, monkeypatch):
    args, d, container = _settled(world)

    def boom(**kw):
        raise ConnectionError('network')
    monkeypatch.setattr(args['finance_table'], 'get_entity', boom)
    out = _check(args, d, container)
    assert out['result'] == 'UNVERIFIED' and _states(out)['settlement'] == 'unverified'


def test_no_write_call_is_reachable(world):
    from one_clip_playback_check import _ReadOnlyContainer, _ReadOnlyTable, ReadOnlyViolation
    args, d, container = _settled(world)
    t = _ReadOnlyTable(args['jobs_table'])
    for name in ('update_entity', 'upsert_entity', 'create_entity', 'delete_entity', 'submit_transaction'):
        with pytest.raises(ReadOnlyViolation):
            getattr(t, name)
    c = _ReadOnlyContainer(container)
    for name in ('upload_blob', 'delete_blob', 'set_container_access_policy', 'delete_container'):
        with pytest.raises(ReadOnlyViolation):
            getattr(c, name)
    b = c.get_blob_client('renders/%s.mp4' % args['job_id'])
    for name in ('upload_blob', 'delete_blob', 'set_blob_metadata', 'start_copy_from_url'):
        with pytest.raises(ReadOnlyViolation):
            getattr(b, name)


def test_cli_one_line_and_exit_codes(world, capfd):
    import one_clip_playback_check as m
    args, d, container = _settled(world)

    class Merged:                                    # production uses one table for all three
        def get_entity(self, partition_key, row_key, **kw):
            for t in (args['jobs_table'], args['finance_table'], args['submission_table']):
                try:
                    return t.get_entity(partition_key=partition_key, row_key=row_key)
                except Exception:
                    continue
            from azure.core.exceptions import ResourceNotFoundError
            raise ResourceNotFoundError('missing')

        def query_entities(self, query_filter, **kw):
            return args['finance_table'].query_entities(query_filter=query_filter, **kw)
    import one_clip_playback_check
    real = one_clip_playback_check.check_playback

    def pinned(**kw):
        return real(pin=d['pilot'], **kw)
    one_clip_playback_check.check_playback = pinned
    try:
        code = m.main(['--check-pilot', '--not-after', _soon(30)], clients_factory=lambda: (Merged(), container),
                      anonymous_get=lambda url: (409, 'PublicAccessNotPermitted'))
    finally:
        one_clip_playback_check.check_playback = real
    out = capfd.readouterr().out.strip().splitlines()
    assert code == 0 and len(out) == 1 and json.loads(out[0])['result'] == 'PASS'
    assert m.main(['--settle']) == 64


def test_cli_setup_failure_is_unverified(capfd):
    import one_clip_playback_check as m

    def no_sign_in():
        raise RuntimeError('no owner sign-in')
    assert m.main(['--check-pilot', '--not-after', _soon(30)], clients_factory=no_sign_in) == 78
    line = capfd.readouterr().out.strip().splitlines()[-1]
    assert json.loads(line) == {'reason': 'playback check setup failed', 'result': 'UNVERIFIED'}


# --- round 8 (review 7, A12 Medium): owner, currency and the receipt row itself ------------------------
def test_a_different_owner_fails(world):
    args, d, container = _settled(world)
    args['jobs_table'].rows['video', args['job_id']]['createdBy'] = 'someone-else'
    out = _check(args, d, container)
    assert out['result'] == 'FAIL' and _states(out)['job'] == 'fail'


def test_a_non_usd_reservation_fails(world):
    from finance_controls import PARTITION
    args, d, container = _settled(world)
    args['finance_table'].rows[PARTITION, 'reservation:' + args['job_id']]['currency'] = 'EUR'
    out = _check(args, d, container)
    assert out['result'] == 'FAIL' and _states(out)['settlement'] == 'fail'


def test_a_receipt_key_pointing_to_no_row_fails(world):
    from finance_controls import PARTITION
    args, d, container = _settled(world)
    args['finance_table'].rows[PARTITION, 'reservation:' + args['job_id']]['receiptKey'] = 'receipt:fal:nope'
    out = _check(args, d, container)
    assert out['result'] == 'FAIL' and 'not found' in [c for c in out['checks'] if c['check'] == 'settlement'][0]['detail']


@pytest.mark.parametrize('field,value', [('jobId', 'other'), ('providerRequestId', 'other'), ('actualCents', 1)])
def test_a_receipt_row_bound_to_something_else_fails(world, field, value):
    from finance_controls import PARTITION, load
    args, d, container = _settled(world)
    key = load(args['finance_table'], 'reservation:' + args['job_id'])['receiptKey']
    args['finance_table'].rows[PARTITION, key][field] = value
    out = _check(args, d, container)
    assert out['result'] == 'FAIL' and _states(out)['settlement'] == 'fail'


def test_the_receipt_says_what_was_proven(world):
    args, d, container = _settled(world)
    out = _check(args, d, container)
    assert 'not playback through the product' in out['proves']


# --- round 8 (review 7, A12 Medium): the read phase is bounded by the window deadline -----------------
def test_a_stalled_read_phase_ends_before_the_window_deadline(capfd):
    import json
    import time
    import one_clip_playback_check as m
    from datetime import datetime, timedelta, timezone
    real_now = lambda: datetime.now(timezone.utc)
    not_after = real_now() + timedelta(seconds=m.READ_MARGIN_SECONDS + 1.5)

    def stalled():
        time.sleep(10)
    start = time.monotonic()
    code = m.main(['--check-pilot', '--not-after', not_after.strftime('%Y-%m-%dT%H:%M:%SZ')], clients_factory=stalled)
    took = time.monotonic() - start
    line = json.loads(capfd.readouterr().out.strip().splitlines()[-1])
    assert code == 78 and line['result'] == 'UNVERIFIED' and 'deadline' in line['reason'] and took < 3.5, took


def test_cli_refuses_without_a_window_deadline(capfd):
    import one_clip_playback_check as m
    assert m.main(['--check-pilot']) == 64
    assert m.main(['--check-pilot', '--not-after', 'tomorrow']) == 64


def test_anonymous_probe_reads_headers_only_even_on_a_redirect():
    """Review 7: requests consumed a 302 body even with redirects off. The urllib3 probe returns after the
    headers; a body that never arrives does not hold it."""
    import socket
    import threading
    import time
    import one_clip_playback_check as m
    srv = socket.socket()
    srv.bind(('127.0.0.1', 0))
    srv.listen(2)
    seen = []

    def serve():
        c, _ = srv.accept()
        seen.append(c.recv(65536).split(b'\r\n', 1)[0])
        c.sendall(b'HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:1/x\r\nContent-Length: 100000\r\n\r\npartial')
        time.sleep(5)                                     # the rest of the body never comes
        c.close()
    threading.Thread(target=serve, daemon=True).start()
    start = time.monotonic()
    status, code = m._anonymous_get('http://127.0.0.1:%d/oneclip-pilot/renders/x.mp4' % srv.getsockname()[1], timeout=4)
    assert status == 302 and time.monotonic() - start < 1.0 and len(seen) == 1
    srv.close()


# --- round 9 (Scott's queue decisions L-21 and L-25) ------------------------------------------------
@pytest.mark.parametrize('answer', [(409, 'ResourceNotFound'), (404, 'PublicAccessNotPermitted'),
                                    (401, 'AuthorizationFailure'), (403, 'NoAuthenticationInformation')])
def test_l21_a_mismatched_status_and_denial_code_is_not_a_pass(world, answer):
    args, d, container = _settled(world)
    out = _check(args, d, container, anonymous=answer)
    assert out['result'] == 'UNVERIFIED' and _states(out)['anonymous'] == 'unverified'


@pytest.mark.parametrize('answer', [(404, 'ResourceNotFound'), (409, 'PublicAccessNotPermitted'),
                                    (401, 'NoAuthenticationInformation'), (404, 'BlobNotFound')])
def test_l21_exact_azure_denial_pairs_pass(world, answer):
    args, d, container = _settled(world)
    out = _check(args, d, container, anonymous=answer)
    assert out['result'] == 'PASS'


def test_l25_a_noncanonical_receipt_row_fails(world):
    """A receipt row whose fields match but whose key does not derive from its stored receipt ID."""
    from finance_controls import PARTITION, load
    args, d, container = _settled(world)
    key = load(args['finance_table'], 'reservation:' + args['job_id'])['receiptKey']
    args['finance_table'].rows[PARTITION, key]['receiptId'] = 'some-other-receipt'
    out = _check(args, d, container)
    assert out['result'] == 'FAIL' and 'receiptId' in [c for c in out['checks'] if c['check'] == 'settlement'][0]['detail']


def test_l25_proves_only_on_pass_and_scope_always(world, monkeypatch):
    args, d, container = _settled(world)
    out = _check(args, d, container)
    assert out['result'] == 'PASS' and out['proves'] == out['scope']
    monkeypatch.setattr(container, 'get_container_properties', lambda **kw: {'public_access': 'blob'})
    out = _check(args, d, container)
    assert out['result'] != 'PASS' and 'proves' not in out and 'not playback through the product' in out['scope']


# --- 0026 round (D99): A12 pins the exact settlement 0025 made --------------------------------------
def test_production_pin_is_the_exact_d99_receipt_and_50_cents():
    import one_clip_playback_check as m
    assert m.PILOT_RECEIPT_ID == ('fal-billing-v1:01a2348b-600e-7841-8444-4b142760b780:'
                                  '3d0d0dc1535f6303c3c4cd9d9e46a6c4')
    assert m.PILOT_SETTLEMENT == {'receipt_id': m.PILOT_RECEIPT_ID, 'cents': 50,
                                  'settled_window': ('2026-12-04T18:23:21+00:00', '2026-12-04T18:24:42+00:00')}


def _pinned_to_actual(args, d):
    from finance_controls import load
    res = load(args['finance_table'], 'reservation:' + args['job_id'])
    receipt = load(args['finance_table'], res['receiptKey'])
    return dict(d['pilot'], receipt_id=receipt['receiptId'], cents=res['actualCents'])


def _check_pin(args, container, pin):
    from one_clip_playback_check import check_playback
    return check_playback(jobs_table=args['jobs_table'], finance_table=args['finance_table'],
                          submission_table=args['submission_table'], container=container, pin=pin,
                          anonymous_get=lambda url: (409, 'PublicAccessNotPermitted'))


def test_the_exact_receipt_and_amount_pass(world):
    args, d, container = _settled(world)
    out = _check_pin(args, container, _pinned_to_actual(args, d))
    assert out['result'] == 'PASS' and 'the pinned receipt' in [c for c in out['checks'] if c['check'] == 'settlement'][0]['detail']


@pytest.mark.parametrize('field,value', [('receipt_id', 'fal-billing-v1:01a2348b-600e-7841-8444-4b142760b780:' + '0' * 32),
                                         ('cents', 49)])
def test_any_other_receipt_or_amount_fails(world, field, value):
    args, d, container = _settled(world)
    pin = dict(_pinned_to_actual(args, d), **{field: value})
    out = _check_pin(args, container, pin)
    assert out['result'] == 'FAIL' and _states(out)['settlement'] == 'fail'


# --- ChatGPT live-evidence review (Medium): guard row, audit row and the D99 window ----------------------
def _row(args, prefix):
    from finance_controls import PARTITION
    keys = [k for k in args['finance_table'].rows if k[0] == PARTITION and k[1].startswith(prefix)]
    return keys


def test_a_missing_or_foreign_guard_row_fails(world):
    args, d, container = _settled(world)
    (key,) = _row(args, 'provider-request:')
    args['finance_table'].rows[key]['receiptKey'] = 'receipt:' + '0' * 64
    out = _check_pin(args, container, _pinned_to_actual(args, d))
    assert out['result'] == 'FAIL' and 'guard' in [c for c in out['checks'] if c['check'] == 'settlement'][0]['detail']
    del args['finance_table'].rows[key]
    out = _check_pin(args, container, _pinned_to_actual(args, d))
    assert out['result'] == 'FAIL'


@pytest.mark.parametrize('how', ['missing', 'duplicate', 'other_amount'])
def test_the_audit_row_must_be_exactly_one_and_match(world, how):
    import copy
    args, d, container = _settled(world)
    rows = args['finance_table'].rows
    (key,) = [k for k in rows if rows[k].get('eventType') == 'verified_receipt_settled']
    if how == 'missing':
        del rows[key]
    elif how == 'duplicate':
        rows[(key[0], 'audit:dup')] = dict(copy.deepcopy(rows[key]), RowKey='audit:dup'); args['finance_table'].tags[(key[0], 'audit:dup')] = 1
    else:
        rows[key]['amountCents'] = 49
    out = _check_pin(args, container, _pinned_to_actual(args, d))
    assert out['result'] == 'FAIL' and _states(out)['settlement'] == 'fail'


def test_a_settlement_outside_the_pinned_window_fails_and_inside_passes(world):
    from datetime import datetime, timedelta, timezone
    args, d, container = _settled(world)
    pin = _pinned_to_actual(args, d)
    now = datetime.now(timezone.utc)
    inside = ((now - timedelta(minutes=5)).isoformat(), (now + timedelta(minutes=5)).isoformat())
    assert _check_pin(args, container, dict(pin, settled_window=inside))['result'] == 'PASS'
    earlier = ('2026-12-04T18:23:21+00:00', '2026-12-04T18:24:42+00:00')
    out = _check_pin(args, container, dict(pin, settled_window=earlier))
    assert out['result'] == 'FAIL' and 'outside the D99 run window' in [c for c in out['checks'] if c['check'] == 'settlement'][0]['detail']


def test_the_audit_lookup_is_the_only_query_and_reads_only():
    import one_clip_playback_check as m

    class T:
        def query_entities(self, query_filter, **kw):
            return ['ok', query_filter]
    ro = m._ReadOnlyTable(T())
    assert ro.query_entities("x")[0] == 'ok'
    for name in ('upsert_entity', 'update_entity', 'delete_entity', 'submit_transaction', 'create_entity'):
        with pytest.raises(m.ReadOnlyViolation):
            getattr(ro, name)
