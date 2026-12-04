"""A6-02: owner-only intake -> manual worker -> owner settlement, end to end with fakes.

One memory table holds projects, memberships, budgets, jobs and intents, as in
production. The job and its reservation come only from the intake route.
"""
from one_clip_fixtures import settlement_env
from uuid import uuid4

import pytest
from fastapi import HTTPException

import one_clip_intake_routes as intake
from finance_controls import FinanceDenied, load, provision_limit
from one_clip_fixtures import Table, Wire
from test_one_clip_media import Container, Download, clip  # noqa: F401  (fixture)
from project_access import Actor
from project_models import Project, ProjectRole
from project_store import add_membership, create_project

ADMIN = str(uuid4())


def world(monkeypatch, *, ceiling=1000, currency='USD', role=ProjectRole.OWNER, allow=True):
    table = Table()
    pid, owner = str(uuid4()), str(uuid4())
    create_project(table, Project(project_id=pid, name='pilot', owner_id=owner))
    add_membership(table, pid, owner, role)
    admin = Actor(user_id=ADMIN, authenticated=True)
    for scope in ('global:fal', 'project:' + pid):
        provision_limit(table, admin, scope, ceiling, lambda uid: uid == ADMIN, currency=currency)
    for name in ('ENABLE_AUTHENTICATED_VIDEO_JOBS', 'ENABLE_PROJECT_ROUTES', 'ENABLE_ONE_CLIP_INTAKE'):
        monkeypatch.setenv(name, 'true')
    monkeypatch.setenv('ONE_CLIP_INTAKE_OWNER_ID', owner if allow else str(uuid4()))
    monkeypatch.setattr(intake, 'get_jobs_table_client', lambda: table)
    tokens = {'Bearer owner-token': owner}

    def verified(_table, authorization):
        if authorization not in tokens:
            raise HTTPException(401, 'Invalid user identity')
        return Actor(user_id=tokens[authorization], authenticated=True)
    monkeypatch.setattr(intake, 'verified_actor', verified)
    return table, pid, owner, tokens


def create(pid, op=None, prompt='Synthetic test: slow pan over calm ocean waves', auth='Bearer owner-token'):
    return intake.create_one_clip_job(intake.UUID(pid), intake.OneClipRequest(
        prompt=prompt, operation_id=op or str(uuid4())), authorization=auth)


def test_disabled_by_default(monkeypatch):
    table, pid, *_ = world(monkeypatch)
    monkeypatch.delenv('ENABLE_ONE_CLIP_INTAKE')
    with pytest.raises(HTTPException) as e:
        create(pid)
    assert e.value.status_code == 503 and not any(k[0] == 'video' for k in table.rows)


@pytest.mark.parametrize('case', ['no_token', 'member_role', 'not_allowlisted', 'other_project'])
def test_only_the_allowlisted_project_owner(monkeypatch, case):
    table, pid, owner, tokens = world(monkeypatch, role=ProjectRole.MEMBER if case == 'member_role' else
                                      ProjectRole.OWNER, allow=case != 'not_allowlisted')
    target, auth = pid, 'Bearer owner-token'
    if case == 'no_token':
        auth = None
    if case == 'other_project':
        target = str(uuid4())
    with pytest.raises(HTTPException) as e:
        create(target, auth=auth)
    assert e.value.status_code in (401, 403)
    assert not any(k[0] == 'video' for k in table.rows)
    assert load(table, 'global:fal')['reservedCents'] == 0


def test_creates_fixed_profile_job_and_reserves_once(monkeypatch):
    table, pid, owner, _ = world(monkeypatch)
    op = str(uuid4())
    first = create(pid, op)
    again = create(pid, op)
    assert first == again and first['reserved_cents'] == 50 and first['currency'] == 'USD'
    job = table.rows['video', first['job_id']]
    assert (job['dispatchQueueType'], job['oneClipProfile'], job['oneClipCurrency'], job['status']) == \
        (intake.LANE, intake.PROFILE, 'USD', 'queued')
    assert job['createdBy'] == owner and job['projectId'] == pid
    assert load(table, 'global:fal')['reservedCents'] == 50
    assert load(table, 'reservation:' + first['job_id'])['reservedCents'] == 50
    with pytest.raises(HTTPException) as e:
        create(pid, op, prompt='Synthetic test: something else')
    assert e.value.status_code == 409 and load(table, 'global:fal')['reservedCents'] == 50


def test_retry_after_lost_reservation_response_reconciles(monkeypatch):
    table, pid, *_ = world(monkeypatch)
    op = str(uuid4())
    from azure.core.exceptions import AzureError
    real = intake.ensure_reservation

    def committed_then_lost(*a):
        real(*a)
        raise AzureError('response lost after commit')
    monkeypatch.setattr(intake, 'ensure_reservation', committed_then_lost)
    with pytest.raises(HTTPException) as e:
        create(pid, op)
    assert e.value.status_code == 503
    monkeypatch.setattr(intake, 'ensure_reservation', real)
    assert create(pid, op)['reserved_cents'] == 50
    assert load(table, 'global:fal')['reservedCents'] == 50


@pytest.mark.parametrize('ceiling,currency', [(40, 'USD'), (1000, None)])
def test_insufficient_or_undenominated_budget_holds(monkeypatch, ceiling, currency):
    table, pid, *_ = world(monkeypatch, ceiling=ceiling, currency=currency)
    with pytest.raises(HTTPException) as e:
        create(pid)
    assert e.value.status_code == 409
    assert load(table, 'global:fal')['reservedCents'] == 0


def test_rejects_prompt_outside_profile(monkeypatch):
    table, pid, *_ = world(monkeypatch)
    with pytest.raises(HTTPException) as e:
        create(pid, prompt='   ')
    assert e.value.status_code == 422


def test_limit_denomination_is_usd_only():
    with pytest.raises(FinanceDenied):
        provision_limit(Table(), Actor(user_id=ADMIN, authenticated=True), 'global:fal', 100,
                        lambda uid: True, currency='EUR')


def test_intake_to_worker_to_owner_settlement(monkeypatch, clip):
    from fal_provider import FalQueueClient
    from one_clip_pilot_cli import membership_authorizer, run
    from storage import PrivateOneClipWriter
    import one_clip_settle_cli as settle_cli
    from test_one_clip_r3_fixes import billing_event, platform_for, settle_deps
    table, pid, owner, _ = world(monkeypatch)
    jid = create(pid)['job_id']

    monkeypatch.setenv('ENABLE_FAL_ONE_CLIP', 'true')
    monkeypatch.setenv('ENABLE_PAID_FAL_WORKER', 'true')
    monkeypatch.setattr('fal_one_clip.require_one_clip_readiness', lambda *a: None)
    monkeypatch.setattr('worker_readiness.require_one_clip_readiness', lambda *a: None)
    wire, container = Wire(), Container()
    deps = {'jobs_table': table, 'finance_table': table, 'submission_table': table,
            'client': FalQueueClient(model_id='wan/v2.6/text-to-video', api_key='offline-fixture-not-a-key',
                                     session=wire, one_clip=True),
            'authorize_job': membership_authorizer(table), 'artifact_writer': PrivateOneClipWriter(container),
            'media_session': Download(clip)}
    out = run(jid, pid, owner, enable_paid_run=True, deps=deps, sleep=lambda s: None)
    assert out['status'] == 'awaiting_verified_charge', out
    assert sum(c[0] == 'POST' for c in wire.calls) == 1

    args = {'job_id': jid, 'submission_table': table}
    platform = platform_for(args, wire.rid, [billing_event(wire.rid)])
    bill = {'artifact_writer': deps['artifact_writer']}
    settlement_env(monkeypatch)
    sdeps = settle_deps({'jobs_table': table, 'finance_table': table, 'submission_table': table,
                         'authorize_job': membership_authorizer(table)}, bill, platform)
    assert settle_cli.settle(jid, pid, owner, enable_settlement=True, deps=sdeps)['status'] == 'completed'
    r = load(table, 'reservation:' + jid)
    assert r['state'] == 'settled' and r['actualCents'] == 50
    assert load(table, 'global:fal')['spentCents'] == 50 and load(table, 'global:fal')['reservedCents'] == 0
    assert sum(c[0] == 'POST' for c in wire.calls) == 1
