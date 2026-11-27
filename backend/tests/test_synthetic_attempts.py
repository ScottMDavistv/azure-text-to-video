from datetime import datetime,timedelta,timezone
from concurrent.futures import ThreadPoolExecutor
import pytest
from lifecycle_fixtures import context,MP4
from synthetic_attempts import claim,owned,prepare_artifact,manifest,finalize,repair_finalize,classify,AttemptHeld
from worker import process_attempted_synthetic_job
from jobs import concurrency_etag,JobTransitionConflict

NOW=datetime(2026,11,27,16,tzinfo=timezone.utc)

@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv('VIDEO_RENDER_PROVIDER','disabled');monkeypatch.setenv('VIDEO_PROVIDER','disabled')
    for flag in ['ENABLE_PAID_FAL_WORKER','ENABLE_LIVE_VIDEO_RENDERING','ENABLE_WORKER_CONSUMPTION']:monkeypatch.setenv(flag,'false')


def repair(table,jid,store,**kw):
    row=table.get_entity('video',jid)
    return repair_finalize(table,jid,store,enabled=True,expected_attempt=row['executionAttemptId'],
        expected_etag=concurrency_etag(row),confirmed_worker_stopped=True,authorize_operator=lambda _:True,now=NOW,**kw)


def test_one_claim_one_artifact_completed_duplicate_skips():
    table,jid,container,store=context();calls=[]
    def render(plan):calls.append(plan);return MP4
    assert process_attempted_synthetic_job(jid,render,table=table,store=store,now=NOW)['status']=='completed'
    assert process_attempted_synthetic_job(jid,render,table=table,store=store,now=NOW)['status']=='skipped'
    assert len(calls)==1 and container.uploads==1
    row=table.get_entity('video',jid)
    assert row['blobName']==manifest(row)['name'] and row['artifactSha256']==manifest(row)['sha256']
    assert repair(table,jid,store)['replayed'] is True


def test_lost_upload_ack_stays_processing_then_repairs_existing_bytes():
    table,jid,container,store=context();container.lose_upload=True
    with pytest.raises(AttemptHeld):process_attempted_synthetic_job(jid,lambda _:MP4,table=table,store=store,now=NOW)
    row=table.get_entity('video',jid)
    assert row['status']=='processing' and 'errorType' not in row
    assert classify(row,now=NOW)['state']=='interrupted_finalization_possible'
    assert repair(table,jid,store)['status']=='completed' and container.uploads==1


def test_lost_finalize_ack_does_not_mark_failed():
    table,jid,container,store=context()
    def lose(row):
        if row.get('status')=='completed':raise RuntimeError('SECRET finalize ACK lost')
    table.after_update=lose
    with pytest.raises(AttemptHeld):process_attempted_synthetic_job(jid,lambda _:MP4,table=table,store=store,now=NOW)
    assert table.get_entity('video',jid)['status']=='completed'
    table.after_update=None
    assert repair(table,jid,store)['replayed'] and container.uploads==1


def test_conditional_finalizer_idempotent():
    table,jid,container,store=context();attempt=claim(table,jid,now=NOW)
    row=prepare_artifact(table,attempt,MP4,now=NOW);store.put(manifest(row),MP4)
    finalize(table,attempt,store,now=NOW);writes=table.writes
    assert finalize(table,attempt,store,now=NOW)['replayed'] is True and table.writes==writes


def test_fenced_worker_cannot_publish_after_operator_recovery():
    table,jid,container,store=context();attempt=claim(table,jid,now=NOW)
    row=prepare_artifact(table,attempt,MP4,now=NOW);expected=manifest(row)
    # No artifact yet: operator fences, holds incomplete storage; never fails job.
    with pytest.raises(Exception):repair(table,jid,store)
    assert table.get_entity('video',jid)['executionPhase']=='fenced'
    # An already-in-flight upload may land only at its immutable attempt path.
    store.put(expected,MP4)
    with pytest.raises(AttemptHeld):finalize(table,attempt,store,now=NOW)
    assert table.get_entity('video',jid)['status']=='processing'
    assert repair(table,jid,store)['status']=='completed' and container.uploads==1


def test_expiry_does_not_grant_reclaim_or_mark_failure():
    table,jid,container,store=context();attempt=claim(table,jid,now=NOW,lease_seconds=1)
    later=NOW+timedelta(seconds=2)
    assert claim(table,jid,now=later) is None
    assert classify(table.get_entity('video',jid),now=later)['state']=='expired_not_proven_stopped'
    with pytest.raises(AttemptHeld):prepare_artifact(table,attempt,MP4,now=later)
    assert container.uploads==0


def test_render_failure_before_storage_only():
    table,jid,container,store=context()
    def fail(_):raise RuntimeError('SECRET prompt')
    with pytest.raises(AttemptHeld) as error:process_attempted_synthetic_job(jid,fail,table=table,store=store,now=NOW)
    assert 'SECRET' not in str(error.value)
    row=table.get_entity('video',jid)
    assert row['status']=='failed' and row['errorType']=='RenderFailed' and container.uploads==0

@pytest.mark.parametrize('tag',['*','',' ',None])
def test_missing_wildcard_etag_no_claim_or_cancel(tag):
    from job_management import cancel_job,JobConflictError
    table,jid,_,_=context();table.tags['video',jid]=tag
    with pytest.raises((JobTransitionConflict,ValueError)):claim(table,jid,now=NOW)
    with pytest.raises(JobConflictError):cancel_job(jid,table=table)
    assert table.writes==0


def test_concurrent_cancel_claim_only_one_wins():
    from job_management import cancel_job
    table,jid,container,store=context()
    def run(fn):
        try:return fn()
        except Exception:return None
    with ThreadPoolExecutor(2) as pool:
        results=list(pool.map(run,[lambda:claim(table,jid,now=NOW),lambda:cancel_job(jid,table=table)]))
    assert table.writes==1 and table.get_entity('video',jid)['status'] in {'processing','cancelled'}

@pytest.mark.parametrize('fault',['public','hash','size','attempt','project','owner','missing'])
def test_repair_requires_exact_private_storage_evidence(fault):
    table,jid,container,store=context();a=claim(table,jid,now=NOW);row=prepare_artifact(table,a,MP4,now=NOW);expected=manifest(row);store.put(expected,MP4)
    data,meta=container.blobs[expected['name']]
    if fault=='public':container.public='blob'
    elif fault=='hash':container.blobs[expected['name']]=(data[:-1]+b'X',meta)
    elif fault=='size':container.blobs[expected['name']]=(data[:-1],meta)
    elif fault=='missing':container.blobs.clear()
    else:meta[{'attempt':'attempt_id','project':'project_id','owner':'owner_id'}[fault]]='wrong'
    with pytest.raises(Exception):repair(table,jid,store)
    assert table.get_entity('video',jid)['status']=='processing'


def test_operator_confirmation_and_snapshot_required():
    table,jid,_,store=context();a=claim(table,jid,now=NOW);row=prepare_artifact(table,a,MP4,now=NOW)
    for change in [{'enabled':False},{'confirmed_worker_stopped':False},{'authorize_operator':lambda _:False},{'expected_etag':'*'}]:
        kw=dict(enabled=True,expected_attempt=a['attempt_id'],expected_etag=concurrency_etag(row),confirmed_worker_stopped=True,authorize_operator=lambda _:True);kw.update(change)
        with pytest.raises(AttemptHeld):repair_finalize(table,jid,store,**kw)
    assert table.get_entity('video',jid)['executionPhase']=='artifact_prepared'


def test_legacy_transition_stale_recovery_and_poison_do_not_fail_attempt(monkeypatch):
    import jobs,stale_jobs,job_queue
    from types import SimpleNamespace
    table,jid,_,_=context();a=claim(table,jid,now=NOW)
    monkeypatch.setattr(jobs,'get_jobs_table_client',lambda:table)
    monkeypatch.setattr(stale_jobs,'get_jobs_table_client',lambda:table)
    with pytest.raises(ValueError):jobs.transition_job(jid,'failed')
    with pytest.raises(ValueError):stale_jobs.recover_stale_job(jid,confirmed_worker_stopped=True,now=NOW+timedelta(days=1))
    table.upsert_entity=lambda **kw:None
    monkeypatch.setattr(job_queue,'get_jobs_table_client',lambda:table)
    job_queue.record_poison_message(SimpleNamespace(id='fixture',content='{"job_id":"'+jid+'"}',dequeue_count=10),'limit')
    assert table.get_entity('video',jid)['status']=='processing'


def test_claim_committed_but_ack_lost_never_renders_or_reclaims():
    table,jid,container,store=context();calls=[]
    def lose(row):
        if row.get('executionPhase')=='rendering':raise RuntimeError('SECRET claim acknowledgement')
    table.after_update=lose
    with pytest.raises(AttemptHeld,match='claim outcome uncertain') as error:
        process_attempted_synthetic_job(jid,lambda plan:calls.append(plan),table=table,store=store,now=NOW)
    assert 'SECRET' not in str(error.value)
    table.after_update=None
    assert table.get_entity('video',jid)['status']=='processing'
    assert process_attempted_synthetic_job(jid,lambda plan:calls.append(plan),table=table,store=store,now=NOW)['status']=='skipped'
    assert calls==[] and container.uploads==0


def test_finalize_write_rejected_preserves_existing_artifact_for_repair():
    table,jid,container,store=context();attempt=claim(table,jid,now=NOW)
    row=prepare_artifact(table,attempt,MP4,now=NOW);store.put(manifest(row),MP4)
    original=table.update_entity
    def reject(*args,**kwargs):
        if kwargs['entity'].get('status')=='completed':raise RuntimeError('synthetic storage unavailable')
        return original(*args,**kwargs)
    table.update_entity=reject
    with pytest.raises(RuntimeError):finalize(table,attempt,store,now=NOW)
    assert table.get_entity('video',jid)['status']=='processing' and container.uploads==1
    table.update_entity=original
    assert repair(table,jid,store)['status']=='completed' and container.uploads==1

@pytest.mark.parametrize('field,value', [
    ('artifactExpectedName', None), ('artifactExpectedSha256', None),
    ('artifactExpectedSha256', 'bad'), ('artifactExpectedBytes', True),
    ('executionOwnerToken', None), ('executionOwnerToken', '*'),
    ('executionPhase', 'rendering'), ('executionPhase', 'unknown'),
    ('projectId', None), ('createdBy', None),
])
def test_repair_invalid_local_evidence_never_fences(field, value):
    table,jid,container,store=context();a=claim(table,jid,now=NOW)
    prepare_artifact(table,a,MP4,now=NOW)
    table.rows['video',jid][field]=value
    writes=table.writes
    before=table.get_entity('video',jid)
    with pytest.raises((AttemptHeld,ValueError,TypeError)):
        repair(table,jid,store)
    assert table.writes==writes and table.get_entity('video',jid)==before
    assert container.uploads==0

def test_repair_missing_manifest_never_fences():
    table,jid,container,store=context();claim(table,jid,now=NOW)
    writes=table.writes
    with pytest.raises(AttemptHeld):
        repair(table,jid,store)
    assert table.writes==writes
    assert table.get_entity('video',jid)['executionPhase']=='rendering'
