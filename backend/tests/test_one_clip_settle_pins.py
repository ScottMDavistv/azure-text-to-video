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
