"""Pilot entry point with fake Fal and fake storage. No network, credentials or Azure."""
import json

import pytest

import one_clip_pilot_cli as cli
from finance_controls import load
from one_clip_fixtures import Wire, context
from provider_submission_ledger import read_intent
from storage import PrivateOneClipWriter
from test_one_clip_media import Container, Download, clip  # noqa: F401  (clip fixture)


def deps(monkeypatch, data, *, container=None, download=None):
    args, wire = context(monkeypatch)
    container = container or Container()
    d = {k: args[k] for k in ('jobs_table', 'finance_table', 'submission_table', 'client', 'authorize_job')}
    d.update(artifact_writer=PrivateOneClipWriter(container), media_session=download or Download(data))
    return args, wire, container, d


def go(args, d, enable=True):
    return cli.run(args['job_id'], args['project_id'], args['owner_id'], enable_paid_run=enable, deps=d)


def posts(wire):
    return sum(c[0] == 'POST' for c in wire.calls)


def job(args):
    return args['jobs_table'].rows['video', args['job_id']]


def test_success_one_post_private_artifact_then_get_only(monkeypatch, clip):
    args, wire, container, d = deps(monkeypatch, clip)
    assert go(args, d) == {'status': 'awaiting_verified_charge'}
    assert go(args, d) == {'status': 'awaiting_verified_charge'}   # replay verifies, no new work
    assert posts(wire) == 1 and container.writes == 1
    assert job(args)['billingStatus'] == 'awaiting_verified_charge'
    assert load(args['finance_table'], 'reservation:' + args['job_id'])['state'] == 'reserved'


def test_lost_submit_acknowledgment_holds_and_never_reposts(monkeypatch, clip):
    args, wire, container, d = deps(monkeypatch, clip)
    wire.lost = True
    for _ in range(3):
        assert go(args, d)['status'] == 'held'
    assert posts(wire) == 1 and container.writes == 0
    intent = read_intent(args['submission_table'], args['job_id'])
    assert intent['state'] == 'submitting' and intent['providerRequestId'] == ''


def test_duplicate_start_of_same_job(monkeypatch, clip):
    args, wire, container, d = deps(monkeypatch, clip)
    first, second = go(args, d), go(args, dict(d))
    assert first == second == {'status': 'awaiting_verified_charge'}
    assert posts(wire) == 1 and container.writes == 1


def test_invalid_output_is_held_without_storage_or_completion(monkeypatch, clip):
    args, wire, container, d = deps(monkeypatch, clip, download=Download(b'\x00' * 4096))
    assert go(args, d)['status'] == 'held'
    assert container.writes == 0 and job(args)['status'] == 'processing'
    assert posts(wire) == 1
    assert go(args, d)['status'] == 'held' and posts(wire) == 1


def test_storage_failure_lost_upload_ack_recovers_without_rewrite(monkeypatch, clip):
    container = Container()
    container.lost = True
    args, wire, _, d = deps(monkeypatch, clip, container=container)
    assert go(args, d)['status'] == 'held'           # bytes may be written, ACK lost
    container.lost = False
    assert go(args, d) == {'status': 'awaiting_verified_charge'}
    assert container.writes == 1 and posts(wire) == 1


def test_public_container_is_refused(monkeypatch, clip):
    container = Container()
    container.public = 'blob'
    args, wire, _, d = deps(monkeypatch, clip, container=container)
    assert go(args, d)['status'] == 'held'
    assert container.writes == 0 and job(args)['status'] == 'processing'


def test_interrupted_download_holds_then_completes_from_known_id(monkeypatch, clip):
    download = Download(clip)
    download.cut = True
    args, wire, container, d = deps(monkeypatch, clip, download=download)
    assert go(args, d)['status'] == 'held'
    download.cut = False
    assert go(args, d) == {'status': 'awaiting_verified_charge'}
    assert posts(wire) == 1 and container.writes == 1


def test_process_interruption_after_accept_holds_on_restart(monkeypatch, clip):
    args, wire, container, d = deps(monkeypatch, clip)

    def killed(*a, **k):
        raise SystemExit('replica stopped before request ID write')
    with monkeypatch.context() as m:
        m.setattr('fal_safe_submission.record_provider_request_id', killed)
        with pytest.raises(SystemExit):
            go(args, d)
    d['client'] = type(d['client'])(model_id=d['client'].model_id, api_key='offline-fixture-not-a-key',
                                    session=Wire(), one_clip=True)
    assert go(args, d)['status'] == 'held'
    assert d['client'].session.calls == [] and posts(wire) == 1 and container.writes == 0


def test_paid_run_flag_and_readiness_gates(monkeypatch, clip):
    args, wire, container, d = deps(monkeypatch, clip)
    assert go(args, d, enable=False)['status'] == 'held' and wire.calls == []
    from worker_readiness import require_one_clip_readiness
    monkeypatch.setattr('fal_one_clip.require_one_clip_readiness', require_one_clip_readiness)
    assert go(args, d)['status'] == 'held' and wire.calls == []   # readiness stays hard-blocked
    monkeypatch.delenv('ENABLE_FAL_ONE_CLIP')
    assert go(args, d)['status'] == 'held' and wire.calls == []


def test_main_check_is_offline_and_run_requires_ids(monkeypatch, capsys):
    monkeypatch.delenv('ENABLE_FAL_ONE_CLIP', raising=False)
    assert cli.main(['--check']) == cli.EXIT_OK
    out = json.loads(capsys.readouterr().out)
    checks = out.pop('readiness_checks')
    assert out == {'one_clip_enabled': False, 'paid_worker_enabled': False,
                   'ready_for_live_execution': False, 'service': 'one-clip-pilot'}
    # Names and booleans only: never a value, key or path.
    assert set(checks) == {'one_clip_pilot_readiness_enabled', 'one_clip_enabled', 'paid_worker_enabled',
                           'billing_risk_acknowledged', 'fal_credential_present',
                           'azure_storage_account_configured', 'generic_queue_consumption_off',
                           'generic_live_rendering_off'}
    assert all(type(v) is bool for v in checks.values())
    assert cli.main(['--run', '--job-id', 'x']) == cli.EXIT_USAGE
    assert cli.main(['--run', '--job-id', '11111111-1111-4111-8111-111111111111',
                     '--project-id', '22222222-2222-4222-8222-222222222222',
                     '--owner-id', '33333333-3333-4333-8333-333333333333']) == cli.EXIT_HELD
    assert 'Key' not in capsys.readouterr().out


def test_membership_authorizer_reads_backend_tables_only(monkeypatch):
    from uuid import uuid4
    from one_clip_fixtures import Table
    from project_models import ProjectRole
    import project_store
    table, pid, oid = Table(), str(uuid4()), str(uuid4())
    assert cli.membership_authorizer(table)(str(uuid4()), pid, oid) is False      # no project row
    active = type('P', (), {'status': type('S', (), {'value': 'active'})()})()
    monkeypatch.setattr(project_store, 'get_project', lambda t, p: active)
    for role, expected in ((None, False), (ProjectRole.MEMBER, False), (ProjectRole.ADMIN, False),
                           (ProjectRole.OWNER, True)):
        monkeypatch.setattr(project_store, 'get_membership_role', lambda t, p, u, r=role: r)
        assert cli.membership_authorizer(table)(str(uuid4()), pid, oid) is expected
