"""Local fake-provider, real FFmpeg and existing authorized HTTP playback path."""
from one_clip_fixtures import settlement_env
from uuid import uuid4
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi import HTTPException
import pytest
from one_clip_fixtures import context
from test_one_clip_media import clip,Container,Download
from test_one_clip_receipts import FixtureSource
from one_clip_receipts import VerifiedCharge,settle_one_clip
from fal_one_clip import OneClipHeld
from budgeted_worker_service import process_one_clip_job
from storage import PrivateOneClipWriter
from project_access import Actor,Action
from project_models import Project,ProjectRole
from project_store import create_project,add_membership
from one_clip_events import monitoring_event
import project_video_routes as routes


def test_local_full_journey_and_authorized_playback(monkeypatch,clip):
    args,wire=context(monkeypatch);jobs=args['jobs_table'];pid=args['project_id'];oid=args['owner_id'];jid=args['job_id']
    create_project(jobs,Project(pid,'Offline fixture',oid));add_membership(jobs,pid,oid,ProjectRole.OWNER)
    def authorize(j,p,o):
        return routes.authorized_job(jobs,p,j,Actor(o,True),Action.CREATE_JOB)['RowKey']==j
    args['authorize_job']=authorize
    container=Container();args.update(artifact_writer=PrivateOneClipWriter(container),media_session=Download(clip))
    wire.status['status']='IN_PROGRESS'
    assert process_one_clip_job(**args)['status']=='provider_pending'
    # Restart with only durable tables and same provider request; never a new POST.
    wire.status['status']='COMPLETED'
    assert process_one_clip_job(**dict(args))['status']=='awaiting_verified_charge'
    bill={k:v for k,v in args.items() if k not in {'client','media_session'}}
    settlement_env(monkeypatch)
    monkeypatch.setattr('worker_readiness.require_one_clip_readiness',lambda *a:None)
    with pytest.raises(OneClipHeld):settle_one_clip(**bill)
    assert jobs.rows['video',jid]['status']=='processing'
    bill['source']=FixtureSource(VerifiedCharge(jid,pid,'reservation:'+jid,wire.rid,'wan/v2.6/text-to-video','fixture-e2e-receipt',75,'USD'))
    assert settle_one_clip(**bill)['status']=='completed'
    assert settle_one_clip(**bill)['replayed'] is True
    assert container.writes==1 and sum(c[0]=='POST' for c in wire.calls)==1
    # Existing HTTP authorization/membership/owner/stream implementation, with
    # verified identity and private resource boundary injected as local fixtures.
    monkeypatch.setattr(routes,'get_jobs_table_client',lambda:jobs)
    monkeypatch.setattr(routes,'downloads_enabled',lambda:True)
    actors={'Bearer owner':Actor(oid,True),'Bearer other':Actor(str(uuid4()),True)}
    def actor(table,authorization):
        if authorization not in actors:raise HTTPException(401,'Invalid user identity')
        return actors[authorization]
    monkeypatch.setattr(routes,'verified_actor',actor)
    class Blob:
        def download_blob(self,**kw):
            assert kw['max_concurrency']==1 and kw['etag']=='fixture-blob'
            return self
        def chunks(self):yield container.data
    def resource(jobid, *, authorized_job):
        # Release 2 main passes the already-authorized job; never a bare ID lookup.
        assert jobid == jid and authorized_job['RowKey'] == jid and authorized_job['status'] == 'completed'
        return {'blob':Blob(),'etag':'fixture-blob','size_bytes':len(container.data)}
    monkeypatch.setattr(routes,'get_video_resource',resource)
    app=FastAPI();app.include_router(routes.router);client=TestClient(app)
    url=f'/projects/{pid}/jobs/{jid}/video'
    response=client.get(url,headers={'Authorization':'Bearer owner'})
    assert response.status_code==200 and response.content==clip
    assert response.headers['cache-control']=='private, no-store'
    assert b'fal.media' not in response.content
    assert client.get(url).status_code==401
    assert client.get(url,headers={'Authorization':'Bearer other'}).status_code==403
    # A different member cannot read the owner's artifact (R4: Studio routes are owner-only, 403).
    add_membership(jobs,pid,actors['Bearer other'].user_id,ProjectRole.MEMBER)
    assert client.get(url,headers={'Authorization':'Bearer other'}).status_code==403
    del jobs.rows['project-members:'+pid,'member:'+oid]
    assert client.get(url,headers={'Authorization':'Bearer owner'}).status_code==403
    with pytest.raises(OneClipHeld):settle_one_clip(**bill)


def test_fixed_monitoring_mapping_no_payloads():
    assert monitoring_event('one_clip_held')=={'event':'video_operational_v1','family':'recovery','category':'requires_attention'}
    assert monitoring_event('one_clip_completed')['category']=='playable'
    assert monitoring_event({'prompt':'SECRET'}) is None
    assert monitoring_event('https://fal.media/SECRET') is None
