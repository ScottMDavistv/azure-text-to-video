import json
from datetime import datetime,timedelta,timezone
from uuid import uuid4
import pytest
from lifecycle_fixtures import context
import dispatch_recovery as recovery
import job_queue
from dispatch_reconcile_cli import run_cli,run_once

NOW=datetime(2026,11,27,16,tzinfo=timezone.utc)
class Queue:
    def __init__(self):self.messages=[];self.lose=False
    def send_message(self,message):
        self.messages.append(json.loads(message))
        if self.lose:raise RuntimeError('SECRET send ACK lost')


def test_selected_lane_cursor_and_no_cross_lane(monkeypatch):
    table,jid,_,_=context();queue=Queue();monkeypatch.setattr(job_queue,'get_synthetic_queue_client',lambda:queue)
    for lane in ['legacy','paid-fal-one-clip','unknown']:
        table.create_entity({'PartitionKey':'video','RowKey':str(uuid4()),'status':'queued','dispatchQueueType':lane})
    cursor=None;inspected=0
    while True:
        result=recovery.reconcile_queued_jobs(table=table,lane='synthetic',limit=1,cursor=cursor,now=NOW)
        inspected+=result['inspected'];cursor=result['next_cursor']
        if cursor is None:break
    assert inspected==4 and queue.messages==[{'job_id':jid}]
    for row in table.rows.values():
        if row['dispatchQueueType']!='synthetic':assert 'dispatchState' not in row


def test_unknown_send_holds_until_lease_expiry_then_worker_claim_dedups(monkeypatch):
    from synthetic_attempts import claim
    table,jid,_,_=context();queue=Queue();queue.lose=True
    monkeypatch.setattr(job_queue,'get_synthetic_queue_client',lambda:queue)
    first=recovery.reconcile_queued_jobs(table=table,lane='synthetic',now=NOW)
    assert first['results'][0]['outcome']=='uncertain' and len(queue.messages)==1
    again=recovery.reconcile_queued_jobs(table=table,lane='synthetic',now=NOW+timedelta(seconds=1))
    assert again['results'][0]['outcome']=='held' and len(queue.messages)==1
    queue.lose=False
    recovery.reconcile_queued_jobs(table=table,lane='synthetic',now=NOW+timedelta(seconds=301))
    assert len(queue.messages)==2
    assert claim(table,jid,now=NOW+timedelta(seconds=302)) is not None
    assert claim(table,jid,now=NOW+timedelta(seconds=303)) is None


def test_legacy_sweep_cannot_become_synthetic_sender(monkeypatch):
    table,jid,_,_=context();queue=Queue();monkeypatch.setattr(job_queue,'get_synthetic_queue_client',lambda:queue)
    result=recovery.reconcile_queued_jobs(table=table,send=job_queue.enqueue_synthetic_job,now=NOW)
    assert result['results'][0]['outcome']=='held' and not queue.messages
    table.rows['video',jid]['dispatchQueueType']='legacy'
    with pytest.raises(recovery.DispatchConflict):recovery.dispatch_queued_job(jid,table=table,send=job_queue.enqueue_synthetic_job,now=NOW)

@pytest.mark.parametrize('tag',['*','',None,' '])
def test_dispatch_no_write_without_specific_etag(monkeypatch,tag):
    table,jid,_,_=context();table.tags['video',jid]=tag;queue=Queue()
    monkeypatch.setattr(job_queue,'get_synthetic_queue_client',lambda:queue)
    result=recovery.reconcile_queued_jobs(table=table,lane='synthetic',now=NOW)
    assert not queue.messages and table.writes==0
    assert result['results'][0]['outcome'] in {'held','uncertain'}


def test_cli_synthetic_disabled_before_queue(monkeypatch,capsys):
    monkeypatch.setenv('VIDEO_RENDER_PROVIDER','disabled');monkeypatch.setenv('VIDEO_PROVIDER','disabled')
    for flag in ['ENABLE_WORKER_CONSUMPTION','ENABLE_LIVE_VIDEO_RENDERING','ENABLE_PAID_FAL_WORKER']:monkeypatch.setenv(flag,'false')
    monkeypatch.setenv('ENABLE_DISPATCH_RECONCILIATION','true')
    monkeypatch.delenv('ENABLE_SYNTHETIC_DISPATCH_RECONCILIATION',raising=False)
    called=[];monkeypatch.setattr(job_queue,'get_synthetic_queue_client',lambda:called.append(1))
    with pytest.raises(SystemExit):run_cli(['--run-once','--lane','synthetic'])
    assert not called
    assert run_cli(['--check','--lane','synthetic'])==0


def test_cli_selected_synthetic_real_summary_entry(monkeypatch,capsys):
    table,jid,_,_=context();queue=Queue()
    for flag in ['ENABLE_DISPATCH_RECONCILIATION','ENABLE_SYNTHETIC_DISPATCH_RECONCILIATION','ENABLE_AUTHENTICATED_VIDEO_JOBS','ENABLE_PROJECT_ROUTES','ENABLE_SYNTHETIC_VIDEO_DISPATCH']:monkeypatch.setenv(flag,'true')
    for flag in ['ENABLE_WORKER_CONSUMPTION','ENABLE_LIVE_VIDEO_RENDERING','ENABLE_PAID_FAL_WORKER','ALLOW_UNAUTHENTICATED_DEV']:monkeypatch.setenv(flag,'false')
    monkeypatch.setenv('VIDEO_RENDER_PROVIDER','disabled');monkeypatch.setenv('VIDEO_PROVIDER','disabled')
    monkeypatch.setenv('AZURE_SYNTHETIC_JOBS_QUEUE','fixture-synthetic-only')
    monkeypatch.setattr(recovery,'get_jobs_table_client',lambda:table)
    monkeypatch.setattr(job_queue,'get_synthetic_queue_client',lambda:queue)
    assert run_cli(['--run-once','--lane','synthetic','--batch-size','1','--max-pages','1'])==0
    assert queue.messages==[{'job_id':jid}]
    output=capsys.readouterr();assert 'quiet blue lake' not in output.out+output.err
