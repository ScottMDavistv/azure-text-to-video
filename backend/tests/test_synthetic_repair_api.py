from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from lifecycle_fixtures import context,MP4
from synthetic_attempts import claim,prepare_artifact,manifest
import job_admin_routes as routes
import storage

@pytest.fixture
def api(monkeypatch):
    table,jid,container,store=context()
    monkeypatch.setenv('ENABLE_JOB_ADMIN_ENDPOINTS','true');monkeypatch.setenv('JOB_ADMIN_TOKEN','synthetic-fixture-admin-token-0123456789')
    monkeypatch.setattr(storage,'get_jobs_table_client',lambda:table)
    monkeypatch.setattr(storage,'get_blob_container_client',lambda:container)
    app=FastAPI();app.include_router(routes.router)
    return TestClient(app),table,jid,container,store,{'Authorization':'Bearer synthetic-fixture-admin-token-0123456789'}


def test_admin_read_only_inspection_and_disabled_repair(api):
    client,table,jid,container,store,headers=api
    a=claim(table,jid);row=prepare_artifact(table,a,MP4);writes=table.writes
    url=f'/admin/jobs/{jid}'
    assert client.get(url+'/synthetic-recovery').status_code==401
    state=client.get(url+'/synthetic-recovery',headers=headers)
    assert state.status_code==200 and state.json()['state']=='interrupted_finalization_possible'
    assert table.writes==writes and container.uploads==0
    response=client.post(url+'/repair-synthetic-finalization',headers=headers,json={'expected_attempt':a['attempt_id'],'expected_etag':row.metadata['etag'],'confirmed_worker_stopped':True})
    assert response.status_code==503 and table.writes==writes


def test_admin_repair_requires_strict_confirmation_and_exact_snapshot(api,monkeypatch):
    client,table,jid,container,store,headers=api
    for f in ['ENABLE_SYNTHETIC_FINALIZATION_REPAIR','ENABLE_AUTHENTICATED_VIDEO_JOBS','ENABLE_PROJECT_ROUTES','ENABLE_SYNTHETIC_VIDEO_DISPATCH']:monkeypatch.setenv(f,'true')
    for f in ['ENABLE_PAID_FAL_WORKER','ENABLE_LIVE_VIDEO_RENDERING','ENABLE_WORKER_CONSUMPTION','ALLOW_UNAUTHENTICATED_DEV']:monkeypatch.setenv(f,'false')
    monkeypatch.setenv('VIDEO_RENDER_PROVIDER','disabled');monkeypatch.setenv('VIDEO_PROVIDER','disabled');monkeypatch.setenv('AZURE_SYNTHETIC_JOBS_QUEUE','fixture-synthetic-only')
    a=claim(table,jid);row=prepare_artifact(table,a,MP4);store.put(manifest(row),MP4)
    url=f'/admin/jobs/{jid}/repair-synthetic-finalization'
    body={'expected_attempt':a['attempt_id'],'expected_etag':row.metadata['etag'],'confirmed_worker_stopped':True}
    assert client.post(url,headers=headers,json={**body,'confirmed_worker_stopped':'true'}).status_code==422
    assert client.post(url,headers=headers,json={**body,'expected_etag':'*'}).status_code==409
    assert client.post(url,headers=headers,json=body).json()['status']=='completed'
    row=table.get_entity('video',jid)
    assert client.post(url,headers=headers,json={**body,'expected_etag':row.metadata['etag']}).json()['replayed'] is True
    assert container.uploads==1
