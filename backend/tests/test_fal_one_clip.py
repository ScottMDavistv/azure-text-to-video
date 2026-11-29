import json
from uuid import uuid4
import pytest
from one_clip_fixtures import context
from budgeted_worker_service import process_one_clip_job
from fal_one_clip import OneClipHeld
from provider_submission_ledger import read_intent


def test_fixed_wire_profile_and_restart_only_get(monkeypatch):
    args,wire=context(monkeypatch)
    assert process_one_clip_job(**args)['status']=='awaiting_private_validation'
    assert process_one_clip_job(**args)['status']=='awaiting_private_validation'
    posts=[c for c in wire.calls if c[0]=='POST'];assert len(posts)==1
    _,url,kw=posts[0]
    assert url=='https://queue.fal.run/wan/v2.6/text-to-video'
    assert kw['json']==dict(prompt='Benign ocean waves',duration='5',resolution='720p',aspect_ratio='16:9',enable_safety_checker=True,enable_prompt_expansion=False,multi_shots=False)
    assert kw['headers']['X-Fal-No-Retry']=='1'
    assert kw['headers']['X-Fal-Store-IO']=='0'
    assert kw['headers']['x-app-fal-disable-fallback']=='true'
    assert kw['allow_redirects'] is False
    intent=read_intent(args['submission_table'],args['job_id'])
    assert intent['modelId']=='wan/v2.6/text-to-video'
    assert intent['projectId']==args['project_id'] and intent['ownerId']==args['owner_id']


def test_lost_post_held_never_reposted(monkeypatch,capsys):
    args,wire=context(monkeypatch);wire.lost=True
    for _ in range(2):
        with pytest.raises(OneClipHeld) as error:process_one_clip_job(**args)
        assert 'SECRET' not in str(error.value) and error.value.__suppress_context__
    assert len(wire.calls)==1
    assert read_intent(args['submission_table'],args['job_id'])['state']=='submitting'
    assert not capsys.readouterr().out

@pytest.mark.parametrize('change', ['disabled','scope','owner','lane','reservation','auth','wildcard','profile','readiness'])
def test_preconditions_no_post(monkeypatch,change):
    args,wire=context(monkeypatch);row=args['jobs_table'].rows['video',args['job_id']]
    if change=='disabled':args['enabled']=False
    if change=='scope':args['project_id']=str(uuid4())
    if change=='owner':args['owner_id']=str(uuid4())
    if change=='lane':row['dispatchQueueType']='synthetic'
    if change=='profile':row['oneClipProfile']='other'
    if change=='reservation':args['finance_table'].rows.clear()
    if change=='auth':args['authorize_job']=lambda *a:False
    if change=='wildcard':args['jobs_table'].tags['video',args['job_id']]='*'
    if change=='readiness':
        from worker_readiness import require_one_clip_readiness
        monkeypatch.setattr('fal_one_clip.require_one_clip_readiness',require_one_clip_readiness)
    with pytest.raises(OneClipHeld):process_one_clip_job(**args)
    assert not wire.calls

@pytest.mark.parametrize('change',['wrong_id','error','cancel','bad_state','missing_video','expired','wrong_result_id','wrong_url'])
def test_queue_completed_not_media(monkeypatch,change):
    args,wire=context(monkeypatch)
    if change=='wrong_id':wire.status['request_id']=str(uuid4())
    if change=='error':wire.status['error']='SECRET'
    if change=='cancel':wire.status['cancelled']=True
    if change=='bad_state':wire.status['status']='SECRET'
    if change=='missing_video':wire.result={}
    if change=='expired':wire.result_status=404
    if change=='wrong_result_id':wire.result['request_id']=str(uuid4())
    if change=='wrong_url':wire.submission['response_url']+='?secret=x'
    for _ in range(2):
        with pytest.raises(OneClipHeld):process_one_clip_job(**args)
    assert sum(c[0]=='POST' for c in wire.calls)==1
    assert args['jobs_table'].rows['video',args['job_id']]['status']=='processing'


def test_pending_and_binding_drift(monkeypatch):
    args,wire=context(monkeypatch);wire.status['status']='IN_PROGRESS'
    assert process_one_clip_job(**args)['status']=='provider_pending'
    args['submission_table'].rows['fal-submission-intents',args['job_id']]['modelId']='other'
    n=len(wire.calls)
    with pytest.raises(OneClipHeld):process_one_clip_job(**args)
    assert len(wire.calls)==n


def test_duplicate_claim_no_second_post(monkeypatch):
    args,wire=context(monkeypatch);process_one_clip_job(**args)
    args['jobs_table'].rows['video',args['job_id']]['status']='queued'
    with pytest.raises(OneClipHeld):process_one_clip_job(**args)
    assert sum(c[0]=='POST' for c in wire.calls)==1


def test_committed_provider_id_lost_ack_resumes_get(monkeypatch):
    args,wire=context(monkeypatch);table=args['submission_table'];update=table.update_entity
    def interrupted(**kw):
        update(**kw)
        if kw['entity']['state']=='submitted':raise RuntimeError('SECRET lost storage ACK')
    monkeypatch.setattr(table,'update_entity',interrupted)
    with pytest.raises(OneClipHeld):process_one_clip_job(**args)
    assert read_intent(table,args['job_id'])['state']=='submitted'
    assert process_one_clip_job(**args)['status']=='awaiting_private_validation'
    assert sum(c[0]=='POST' for c in wire.calls)==1


def test_provider_id_write_fails_before_commit_restart_does_not_call_provider(monkeypatch, capsys):
    from copy import deepcopy
    from unittest.mock import Mock
    from fal_provider import FalQueueClient, ONE_CLIP_MODEL
    from one_clip_fixtures import Wire

    args, wire = context(monkeypatch)
    intents = args['submission_table']
    finance = args['finance_table']
    finance_before = (deepcopy(finance.rows), finance.tags.copy(), finance.updates)
    artifact_writer = Mock()
    args['artifact_writer'] = artifact_writer
    update = intents.update_entity
    dropped_writes = []

    def fail_before_commit(**kwargs):
        entity = kwargs['entity']
        if entity['state'] == 'submitted':
            dropped_writes.append(entity['providerRequestId'])
            raise RuntimeError('SECRET request-ID write never committed')
        return update(**kwargs)

    with monkeypatch.context() as write_fault:
        write_fault.setattr(intents, 'update_entity', fail_before_commit)
        with pytest.raises(OneClipHeld) as original:
            process_one_clip_job(**args)

    # Prove the response was accepted and its ID reached the write boundary.
    assert [call[0] for call in wire.calls] == ['POST']
    assert dropped_writes == [wire.rid]
    held = read_intent(intents, args['job_id'])
    assert held['state'] == 'submitting'
    assert held['providerRequestId'] == ''
    jobs = args['jobs_table']
    job_key = ('video', args['job_id'])
    assert jobs.rows[job_key]['status'] == 'processing'
    before_restart = (deepcopy(jobs.rows), jobs.tags.copy(), jobs.updates)
    # The only finance change from the first run is the pre-POST submission fence:
    # same amounts and state, fence fields on the reservation, one audit row.
    rkey = next(k for k in finance.rows if k[1] == 'reservation:' + args['job_id'])
    fenced = finance.rows[rkey]
    assert fenced['submissionFence'] == args['job_id'] and fenced['state'] == 'reserved'
    assert {k: v for k, v in fenced.items() if k not in ('submissionFence', 'submissionFencedAt')} == \
        finance_before[0][rkey]
    added = set(finance.rows) - set(finance_before[0])
    assert len(added) == 1 and next(iter(added))[1].startswith('audit:')
    assert all(finance.rows[k] == v for k, v in finance_before[0].items() if k != rkey)
    finance_before = (deepcopy(finance.rows), finance.tags.copy(), finance.updates)

    restart_wire = Wire()
    args['client'] = FalQueueClient(model_id=ONE_CLIP_MODEL,
        api_key='offline-fixture-not-a-key', session=restart_wire, one_clip=True)
    with pytest.raises(OneClipHeld) as restarted:
        process_one_clip_job(**args)

    for error in (original.value, restarted.value):
        assert str(error) == 'One-clip held; reconcile existing evidence'
        assert error.__suppress_context__
    assert restart_wire.calls == []
    assert artifact_writer.mock_calls == []
    latest = read_intent(intents, args['job_id'])
    assert latest == held and latest.metadata == held.metadata
    assert (jobs.rows, jobs.tags, jobs.updates) == before_restart
    assert (finance.rows, finance.tags, finance.updates) == finance_before
    assert capsys.readouterr() == ('', '')


def test_two_workers_only_one_submit(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    args,wire=context(monkeypatch)
    def run():
        try:return process_one_clip_job(**args)
        except OneClipHeld:return {'status':'held'}
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(lambda _:run(),range(2)))
    assert sum(c[0]=='POST' for c in wire.calls)==1
    assert all(r['status'] in {'held','awaiting_private_validation'} for r in results)


def test_oversized_provider_response_is_held(monkeypatch):
    args,wire=context(monkeypatch);wire.result['ignored']='x'*(1024*1024+1)
    with pytest.raises(OneClipHeld):process_one_clip_job(**args)
    assert sum(c[0]=='POST' for c in wire.calls)==1


def test_post_claim_ambiguous_commit_never_posts(monkeypatch):
    args,wire=context(monkeypatch);table=args['submission_table'];update=table.update_entity
    def interrupted(**kw):
        update(**kw)
        if kw['entity']['state']=='submitting':raise RuntimeError('SECRET claim ACK lost')
    monkeypatch.setattr(table,'update_entity',interrupted)
    for _ in range(2):
        with pytest.raises(OneClipHeld):process_one_clip_job(**args)
    assert not wire.calls and read_intent(table,args['job_id'])['state']=='submitting'


def test_no_implicit_proxy_or_transport_retries():
    import requests
    from fal_provider import FalQueueClient
    session=requests.Session()
    client=FalQueueClient(model_id='wan/v2.6/text-to-video',api_key='offline-fixture',session=session,one_clip=True)
    assert client.session.trust_env is False
    session.mount('https://',requests.adapters.HTTPAdapter(max_retries=1))
    with pytest.raises(ValueError):FalQueueClient(model_id='wan/v2.6/text-to-video',api_key='offline-fixture',session=session,one_clip=True)


@pytest.mark.parametrize('timeout',[True,float('nan'),float('inf'),0,31])
def test_one_clip_timeout_bounded(timeout):
    from fal_provider import FalQueueClient
    from one_clip_fixtures import Wire
    with pytest.raises(ValueError):FalQueueClient(model_id='wan/v2.6/text-to-video',api_key='offline-fixture',session=Wire(),one_clip=True,timeout=timeout)
