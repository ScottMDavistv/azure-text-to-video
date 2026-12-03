"""A20.5 (ChatGPT collect-window review, Medium): settlement of the A10 pilot is pinned.

- Production storage is the owner-collected target only (account, VideoJobs, oneclip-pilot)
  through the owner- and tenant-bound credential; never the 'videos' default.
- Before any ledger write, the live job row, the submission intent and the stored bytes
  must be exactly the pinned pilot; otherwise settlement holds and the reservation is untouched.
"""
import pytest

from finance_controls import load
from test_one_clip_r3_fixes import billing_event, platform_for, settle_deps
from test_one_clip_media import clip  # noqa: F401  (fixture)


@pytest.fixture
def world(monkeypatch, clip):
    from test_one_clip_receipts import prepared
    args, wire, bill, container = prepared(monkeypatch, clip)
    container.container_name = 'oneclip-pilot'
    job = args['jobs_table'].rows['video', args['job_id']]
    pilot = {'job_id': args['job_id'], 'project_id': args['project_id'], 'owner_id': args['owner_id'],
             'request_id': wire.rid, 'sha256': job['artifactSha256'], 'bytes': job['artifactBytes']}
    d = settle_deps(args, bill, platform_for(args, wire.rid, [billing_event(wire.rid)]))
    d['pilot'] = pilot
    ids = (args['job_id'], args['project_id'], args['owner_id'])
    return args, d, ids, container


def reservation(args):
    return load(args['finance_table'], 'reservation:' + args['job_id'])


def test_pinned_settlement_completes_once(world):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    assert cli.settle(*ids, enable_settlement=True, deps=d) == {'status': 'completed', 'replayed': False}
    assert cli.settle(*ids, enable_settlement=True, deps=d) == {'status': 'completed', 'replayed': True}
    assert reservation(args)['state'] == 'settled'


@pytest.mark.parametrize('field,value', [
    ('job_id', 'bedab896-f256-52ca-a017-7231c9c48009'), ('project_id', '00000000-0000-0000-0000-000000000000'),
    ('owner_id', '00000000-0000-0000-0000-000000000000'), ('request_id', '01a2348b-600e-7841-8444-4b142760b780'),
    ('sha256', 'a9ab75e4b8f2df079b2f1f05bb3f32da8f66e9454ef45027b305b721d3a9d88f'), ('bytes', 979963)])
def test_any_pin_difference_holds_before_ledger_write(world, field, value):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    d['pilot'] = dict(d['pilot'], **{field: value})
    calls = len(d['session'].calls)
    out = cli.settle(*ids, enable_settlement=True, deps=d)
    assert out == {'status': 'held', 'reason': 'pilot pin mismatch'}
    assert reservation(args)['state'] == 'reserved'
    assert args['jobs_table'].rows['video', args['job_id']]['status'] == 'processing'
    assert len(d['session'].calls) == calls            # no Fal read either


def test_wrong_container_holds(world):
    import one_clip_settle_cli as cli
    args, d, ids, container = world
    container.container_name = 'videos'
    assert cli.settle(*ids, enable_settlement=True, deps=d)['reason'] == 'pilot pin mismatch'
    assert reservation(args)['state'] == 'reserved'


def test_stored_bytes_changed_holds(world):
    import one_clip_settle_cli as cli
    args, d, ids, container = world
    container.data = container.data[:-1] + bytes([container.data[-1] ^ 1])
    out = cli.settle(*ids, enable_settlement=True, deps=d)
    assert out['status'] == 'held'
    assert reservation(args)['state'] == 'reserved'


def test_stored_blob_missing_holds(world):
    import one_clip_settle_cli as cli
    from azure.core.exceptions import ResourceNotFoundError
    args, d, ids, container = world

    def gone():
        raise ResourceNotFoundError('missing')
    container.download_blob = gone
    assert cli.settle(*ids, enable_settlement=True, deps=d)['status'] == 'held'
    assert reservation(args)['state'] == 'reserved'


def test_job_not_awaiting_settlement_holds(world):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    args['jobs_table'].rows['video', args['job_id']]['billingStatus'] = 'something-else'
    assert cli.settle(*ids, enable_settlement=True, deps=d)['reason'] == 'pilot pin mismatch'
    assert reservation(args)['state'] == 'reserved'


def test_intent_rebound_to_other_request_holds(world):
    import one_clip_settle_cli as cli
    from provider_submission_ledger import read_intent
    args, d, ids, _ = world
    d['pilot'] = dict(d['pilot'], request_id=read_intent(args['submission_table'], args['job_id'])['providerRequestId'] + 'x')
    assert cli.settle(*ids, enable_settlement=True, deps=d)['reason'] == 'pilot pin mismatch'


def test_production_deps_are_owner_bound_and_pinned(monkeypatch):
    import one_clip_settle_cli as cli
    import one_clip_collect_cli
    from one_clip_collect import APPROVED_OWNER_OID, PILOT
    seen = {}

    def fake_owner_file_deps(oid):
        seen['oid'] = oid
        return {'jobs_table': 'T', 'finance_table': 'T', 'submission_table': 'T',
                'authorize_job': 'A', 'artifact_writer': 'W'}
    monkeypatch.setattr(one_clip_collect_cli, 'owner_file_deps', fake_owner_file_deps)
    d = cli.production_deps('kb:1', 'kr:2')
    assert seen['oid'] == APPROVED_OWNER_OID
    assert d['pilot'] == PILOT and d['billing_key'] == 'kb:1' and d['requests_key'] == 'kr:2'
    assert d['session'].trust_env is False


def test_production_storage_never_uses_videos_default():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / 'one_clip_settle_cli.py').read_text()
    assert 'get_blob_container_client' not in src and 'get_jobs_table_client' not in src
    assert 'owner_file_deps(APPROVED_OWNER_OID)' in src


def test_owner_file_deps_refuse_other_storage_targets(monkeypatch):
    from one_clip_collect import APPROVED_OWNER_OID, CollectHeld
    from one_clip_collect_cli import owner_file_deps
    for name, value in (('AZURE_BLOB_CONTAINER', 'videos'), ('AZURE_JOBS_TABLE', 'Other'),
                        ('AZURE_STORAGE_ACCOUNT', 'otheraccount')):
        with pytest.raises(CollectHeld):
            owner_file_deps(APPROVED_OWNER_OID, environ={name: value}, credential=object(), clients=('t', 'c'))


# --- review 1 High: pins hold on every read settlement acts on (not one snapshot) ---------------
def _drift_on_call(d, n, mutate):
    """authorize_job runs right AFTER each authorized row read: 1 pilot_pin_check, 2 settle start,
    3+ ledger-boundary verifier, last before finalization. Mutating during call n changes what
    the NEXT read sees. n may also be a predicate on the call number."""
    inner, count = d['authorize_job'], {'n': 0}

    def hooked(*a):
        count['n'] += 1
        if (n(count['n']) if callable(n) else count['n'] == n):
            mutate()
        return inner(*a)
    d['authorize_job'] = hooked


def _intent_key(args):
    from provider_submission_ledger import PARTITION
    return (PARTITION, args['job_id'])


OTHER_RID = 'ffffffff-ffff-4fff-8fff-ffffffffffff'


def _rebind_intent(args):
    """Consistent drift (the reviewer's reproduction): another request ID with matching polling
    URLs, so every pre-existing binding check still passes."""
    from fal_one_clip import one_clip_urls
    intent = args['submission_table'].rows[_intent_key(args)]
    status, result = one_clip_urls(OTHER_RID)
    intent.update(providerRequestId=OTHER_RID, statusUrl=status, responseUrl=result)


@pytest.mark.parametrize('what', ['sha', 'bytes', 'blob', 'request', 'request-consistent'])
def test_drift_after_pin_check_holds_before_any_fal_read(world, what):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    rows = args['jobs_table'].rows

    def mutate():
        job = rows['video', args['job_id']]
        if what == 'sha': job['artifactSha256'] = '0' * 64
        if what == 'bytes': job['artifactBytes'] = job['artifactBytes'] + 1
        if what == 'blob': job['blobName'] = 'renders/other.mp4'
        if what == 'request': args['submission_table'].rows[_intent_key(args)]['providerRequestId'] = OTHER_RID
        if what == 'request-consistent': _rebind_intent(args)
    writer, first = d['artifact_writer'], {'x': True}
    real_verify = writer.verify

    def verify_then_drift(*a):                        # the pin check's stored-bytes verify is its LAST step
        out = real_verify(*a)
        if first['x']:
            first['x'] = False
            mutate()                                  # drift right after the pin check passed
        return out
    writer.verify = verify_then_drift
    out = cli.settle(*ids, enable_settlement=True, deps=d)
    assert out['status'] == 'held'
    assert d['session'].calls == []                   # no Fal read for the drifted (or any) request
    assert not any(OTHER_RID in c[1] for c in d['session'].calls)
    assert reservation(args)['state'] == 'reserved'


@pytest.mark.parametrize('what', ['sha', 'request', 'request-consistent'])
def test_drift_at_ledger_boundary_keeps_reservation(world, what):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    rows = args['jobs_table'].rows

    def mutate():
        if what == 'sha': rows['video', args['job_id']]['artifactSha256'] = '0' * 64
        if what == 'request': args['submission_table'].rows[_intent_key(args)]['providerRequestId'] = OTHER_RID
        if what == 'request-consistent': _rebind_intent(args)
    _drift_on_call(d, 2, mutate)                      # after settlement's first read, before the ledger boundary
    assert cli.settle(*ids, enable_settlement=True, deps=d)['status'] == 'held'
    assert reservation(args)['state'] == 'reserved'
    assert rows['video', args['job_id']]['status'] == 'processing'


def test_drift_before_finalization_does_not_complete(world):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    rows = args['jobs_table'].rows
    done = {'x': False}

    def once_settled(_n):                             # first authorized read after the ledger settled
        if not done['x'] and reservation(args)['state'] == 'settled':
            done['x'] = True
            return True
        return False
    _drift_on_call(d, once_settled, lambda: _rebind_intent(args))
    assert cli.settle(*ids, enable_settlement=True, deps=d)['status'] == 'held'
    assert done['x'] and rows['video', args['job_id']]['status'] == 'processing'


def test_pinned_request_is_the_only_one_queried(world):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    assert cli.settle(*ids, enable_settlement=True, deps=d)['status'] == 'completed'
    rid = d['pilot']['request_id']
    assert all(rid in c[1] or 'billing-events' in c[1] for c in d['session'].calls)


# --- review 1 Medium: the approved window bounds the whole settlement ------------------------------
def _at(minutes):
    from datetime import datetime, timedelta, timezone
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)


def test_window_already_ending_holds_before_anything(world):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    d['not_after'] = _at(4)                            # under the 5-minute margin
    assert cli.settle(*ids, enable_settlement=True, deps=d) == {'status': 'held', 'reason': 'approved window ending'}
    assert d['session'].calls == [] and reservation(args)['state'] == 'reserved'


def test_window_ending_during_settlement_holds_at_the_ledger_boundary(world):
    import one_clip_settle_cli as cli
    from datetime import timedelta
    args, d, ids, _ = world
    d['not_after'] = _at(30)
    calls = {'n': 0}
    base = _at(0)

    def clock():                                      # each check is 10 minutes later than the last
        calls['n'] += 1
        return base + timedelta(minutes=10 * (calls['n'] - 1))
    d['clock'] = clock
    out = cli.settle(*ids, enable_settlement=True, deps=d)
    assert out['status'] == 'held'
    assert reservation(args)['state'] == 'reserved'


def test_window_with_time_left_settles(world):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    d['not_after'] = _at(50)
    assert cli.settle(*ids, enable_settlement=True, deps=d)['status'] == 'completed'


def test_cli_not_after_validation_and_no_prompt_when_ending(monkeypatch, capsys):
    import one_clip_settle_cli as cli
    from one_clip_collect import PILOT
    ids = ['--job-id', PILOT['job_id'], '--project-id', PILOT['project_id'], '--owner-id', PILOT['owner_id'], '--enable-settlement']
    for bad in ('2026-12-03 10:00:00', 'tomorrow', '2026-12-03T10:00:00+00:00'):
        assert cli.main(ids + ['--not-after', bad], prompt=lambda p: pytest.fail('prompted')) == cli.EXIT_USAGE
    prompted = []
    ending = _at(2).strftime('%Y-%m-%dT%H:%M:%SZ')
    assert cli.main(ids + ['--not-after', ending], prompt=lambda p: prompted.append(p) or 'k:v') == cli.EXIT_HELD
    assert prompted == [] and 'approved window ending' in capsys.readouterr().out


def test_cli_key_prompt_is_time_limited(monkeypatch, capsys):
    import time
    import one_clip_settle_cli as cli
    from one_clip_collect import PILOT
    monkeypatch.setattr(cli, 'KEY_PROMPT_SECONDS', 1)
    ids = ['--job-id', PILOT['job_id'], '--project-id', PILOT['project_id'], '--owner-id', PILOT['owner_id'], '--enable-settlement']

    def slow(p):
        time.sleep(3)
        return 'k:v'
    assert cli.main(ids, prompt=slow, deps_factory=lambda *a: pytest.fail('ran')) == cli.EXIT_HELD
    assert 'key entry timed out' in capsys.readouterr().out
