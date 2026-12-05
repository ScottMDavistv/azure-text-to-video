"""Real HTTP/token/membership boundaries; only storage/transport use fixtures."""
import hashlib
from copy import deepcopy
from uuid import uuid4
from unittest.mock import Mock
import pytest
from azure.core.exceptions import ResourceNotFoundError
from azure.data.tables import TableEntity
from fastapi.testclient import TestClient
from main import app
import project_oidc
import project_video_routes as routes
import jobs
import storage
import job_queue
from project_signing_keys import SigningKeyCache,KeyDependencyError
from test_project_api_security import configured,signing_key,claims,signed_token,ISSUER,APPLICATION,AUDIENCE
from test_signing_key_cache import jwk

class Table:
    def __init__(self):self.rows={};self.writes=0;self.reads=[]
    def get_entity(self,partition_key,row_key):
        self.reads.append((partition_key,row_key))
        if (partition_key,row_key) not in self.rows:raise ResourceNotFoundError('fixture missing')
        row=TableEntity(deepcopy(self.rows[partition_key,row_key]));row._metadata={'etag':'specific-fixture-etag'};return row
    def create_entity(self,entity):self.writes+=1;self.rows[entity['PartitionKey'],entity['RowKey']]=deepcopy(entity)
    def update_entity(self,entity,**kwargs):self.writes+=1;self.rows[entity['PartitionKey'],entity['RowKey']].update(entity)
    def submit_transaction(self,operations):
        # Studio create: the job row and its duplicate-prompt claim commit together.
        for op in operations:self.create_entity(op[1]) if op[0]=='create' else self.update_entity(op[1])

@pytest.fixture(params=[APPLICATION,AUDIENCE],ids=["guid-audience","legacy-uri-audience"])
def http(configured,signing_key,monkeypatch,request):
    monkeypatch.setenv("PROJECT_OIDC_AUDIENCE",request.param)
    table=Table();pid,uid,jid=[str(uuid4()) for _ in range(3)]
    mapping=hashlib.sha256((ISSUER+'|subject-123').encode()).hexdigest()
    table.rows['project-oidc-users',mapping]={'active':True,'userId':uid}
    table.rows['projects',pid]={'RowKey':pid,'name':'Fixture','ownerId':uid,'status':'active'}
    table.rows['project-members:'+pid,'member:'+uid]={'role':'owner'}
    table.rows['video',jid]={'PartitionKey':'video','RowKey':jid,'createdBy':uid,'projectId':pid,'status':'queued','dispatchState':'sent','dispatchQueueType':'synthetic','prompt':'Fixture','createdAt':'2026-11-27T00:00:00Z'}
    for name in ('ENABLE_AUTHENTICATED_VIDEO_JOBS','ENABLE_PROJECT_ROUTES','ENABLE_VIDEO_DOWNLOADS','ENABLE_SYNTHETIC_VIDEO_DISPATCH'):monkeypatch.setenv(name,'true')
    monkeypatch.setenv('AZURE_SYNTHETIC_JOBS_QUEUE','fixture-synthetic')
    monkeypatch.setattr(project_oidc,'CACHE',SigningKeyCache(lambda _: {'keys':[jwk(signing_key,'b1-test')]}))
    for module in (routes,jobs,storage):monkeypatch.setattr(module,'get_jobs_table_client',lambda:table)
    send=Mock();monkeypatch.setattr(job_queue,'enqueue_synthetic_job',send)
    blob=Mock();blob.download_blob.return_value.chunks.return_value=iter([b'private-fixture'])
    media=Mock(return_value={'blob':blob,'etag':'specific','size_bytes':15})
    monkeypatch.setattr(routes,'get_video_resource',media)
    headers={'Authorization':'Bearer '+signed_token(signing_key,claims(aud=request.param))}
    with TestClient(app) as client:yield client,table,pid,uid,jid,mapping,headers,send,media


def paths(pid,jid):return [('POST',f'/projects/{pid}/jobs'),('POST',f'/projects/{pid}/jobs/{jid}/queue'),('GET',f'/projects/{pid}/jobs/{jid}'),('GET',f'/projects/{pid}/jobs/{jid}/video/metadata'),('GET',f'/projects/{pid}/jobs/{jid}/video')]

def request(client,method,path,headers):return client.request(method,path,headers=headers,json={'prompt':'Fixture'} if path.endswith('/jobs') else None)

@pytest.mark.parametrize('denial,expected',[('revoked',403),('unknown',403),('inactive',403),('no_membership',403),('missing',401),('invalid',401),('dependency',503)])
def test_all_routes_denied_before_side_effects(http,monkeypatch,denial,expected):
    client,table,pid,uid,jid,mapping,headers,send,media=http
    if denial=='revoked':del table.rows['project-members:'+pid,'member:'+uid]
    elif denial=='unknown':del table.rows['project-oidc-users',mapping]
    elif denial=='inactive':table.rows['project-oidc-users',mapping]['active']=False
    elif denial=='no_membership':
        pid=str(uuid4())
        table.rows['projects',pid]={'RowKey':pid,'name':'Existing nonmember project','ownerId':str(uuid4()),'status':'active'}
    elif denial=='missing':headers={}
    elif denial=='invalid':headers={'Authorization':'Bearer malformed'}
    else:
        def fail(*args):raise KeyDependencyError('SECRET')
        monkeypatch.setattr(project_oidc.CACHE,'get',fail)
    for method,path in paths(pid,jid):
        response=request(client,method,path,headers)
        assert response.status_code==expected,response.text
        assert 'SECRET' not in response.text
    assert table.writes==0;send.assert_not_called();media.assert_not_called()


def test_signed_authorized_create_queue_status_metadata_private_download(http):
    client,table,pid,uid,jid,mapping,headers,send,media=http
    assert request(client,'POST',f'/projects/{pid}/jobs',headers).status_code==201
    table.rows['video',jid]['status']='created'
    # R4: a persisted owner confirmation of this exact prompt and plan.
    table.rows['video',jid].update(confirmedAt='2026-12-01T00:00:00Z',profile='synthetic-300s',
        durationSeconds=300,estimatedCents=0,promptSha256=__import__('hashlib').sha256(b'Fixture').hexdigest())
    response=request(client,'POST',f'/projects/{pid}/jobs/{jid}/queue',headers)
    assert response.status_code==200,response.text
    send.assert_called_once_with(jid)
    assert request(client,'GET',f'/projects/{pid}/jobs/{jid}',headers).status_code==200
    table.rows['video',jid]['status']='completed'
    assert request(client,'GET',f'/projects/{pid}/jobs/{jid}/video/metadata',headers).status_code==200
    assert request(client,'GET',f'/projects/{pid}/jobs/{jid}/video',headers).content==b'private-fixture'
    del table.rows['project-members:'+pid,'member:'+uid]
    assert request(client,'GET',f'/projects/{pid}/jobs/{jid}/video',headers).status_code==403
    assert media.call_count==2 # no new storage access after revocation; delivered bytes cannot be recalled


@pytest.mark.parametrize('method,suffix',[('GET',''),('POST','/queue'),('GET','/video/metadata'),('GET','/video')])
def test_existing_job_not_disclosed_through_second_member_project(http,method,suffix):
    client,table,pid,uid,jid,mapping,headers,send,media=http
    project_b=str(uuid4())
    table.rows['projects',project_b]={'RowKey':project_b,'name':'Real active project B','ownerId':uid,'status':'active'}
    table.rows['project-members:'+project_b,'member:'+uid]={'role':'owner'}
    table.rows['video',jid]['status']='completed'
    before=deepcopy(table.rows)
    response=request(client,method,f'/projects/{project_b}/jobs/{jid}{suffix}',headers)
    assert response.status_code==404,response.text
    assert response.json()=={'detail':'Video job not found'}
    assert ('video',jid) in table.reads # membership passed and the existing A job was checked
    assert table.rows==before and table.writes==0
    send.assert_not_called();media.assert_not_called()


def test_admin_uses_signed_tenant_and_object_not_email_or_mapping_alone(http, signing_key, monkeypatch):
    client,table,pid,uid,jid,mapping,old_headers,send,media=http
    tenant=ISSUER.split("/")[3]
    oid=str(uuid4())
    monkeypatch.setenv("ENABLE_STUDIO_ADMIN","true")
    monkeypatch.setenv("STUDIO_ADMIN_TENANT_ID",tenant)
    monkeypatch.setenv("STUDIO_ADMIN_OBJECT_ID",oid)
    url=f"/projects/{pid}/studio-admin/access"
    current=project_oidc.oidc_config()[1]
    def signed(**overrides):
        return {"Authorization":"Bearer "+signed_token(signing_key,claims(aud=current,**overrides))}
    assert client.get(url,headers=old_headers).status_code==403
    assert client.get(url,headers=signed(oid=str(uuid4()),preferred_username="owner@example.test")).status_code==403
    assert client.get(url,headers=signed(oid=oid,preferred_username="another-name@example.test")).status_code==200
    del table.rows["project-members:"+pid,"member:"+uid]
    assert client.get(url,headers=signed(oid=oid)).status_code==403
    assert table.writes==0
