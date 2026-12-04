"""A12: the owner playback check is read-only and PASSes only on the settled, pinned A10 clip."""
import json

import pytest

from test_one_clip_media import clip  # noqa: F401  (fixture)
from test_one_clip_settle_pins import world  # noqa: F401  (fixture)


def _settled(world):
    import one_clip_settle_cli as cli
    args, d, ids, container = world
    assert cli.settle(*ids, enable_settlement=True, deps=d)['status'] == 'completed'
    return args, d, container


def _check(args, d, container, anonymous=403):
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


@pytest.mark.parametrize('status', [200, 206, 302, 500])
def test_anonymous_access_that_is_not_refused_fails(world, status):
    args, d, container = _settled(world)
    out = _check(args, d, container, anonymous=status)
    assert out['result'] == 'FAIL' and _states(out)['anonymous'] == 'fail'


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
    import one_clip_playback_check
    real = one_clip_playback_check.check_playback

    def pinned(**kw):
        return real(pin=d['pilot'], **kw)
    one_clip_playback_check.check_playback = pinned
    try:
        code = m.main(['--check-pilot'], clients_factory=lambda: (Merged(), container),
                      anonymous_get=lambda url: 409)
    finally:
        one_clip_playback_check.check_playback = real
    out = capfd.readouterr().out.strip().splitlines()
    assert code == 0 and len(out) == 1 and json.loads(out[0])['result'] == 'PASS'
    assert m.main(['--settle']) == 64


def test_cli_setup_failure_is_unverified(capfd):
    import one_clip_playback_check as m

    def no_sign_in():
        raise RuntimeError('no owner sign-in')
    assert m.main(['--check-pilot'], clients_factory=no_sign_in) == 78
    line = capfd.readouterr().out.strip().splitlines()[-1]
    assert json.loads(line) == {'reason': 'playback check setup failed', 'result': 'UNVERIFIED'}
