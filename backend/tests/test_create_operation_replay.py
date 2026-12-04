"""Optional create-operation contract through HTTP; atomic local storage fixture."""
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from unittest.mock import patch
from uuid import uuid4
import pytest
from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError, ServiceResponseError
from fastapi.testclient import TestClient
from main import app
from project_access import Actor
import project_video_routes as routes

PID, UID, OP = (str(uuid4()) for _ in range(3))

class AtomicTable:
    def __init__(self):
        self.lock = Lock()
        self.member = True
        self.projects = {PID}
        self.members = {UID}
        self.rows = {}
        self.writes = 0
        self.lose_ack = False
        self.unreadable = False
        self.revoke_on_conflict = False
    # Duplicate-prompt claim rows ("~dedupe:..." in the video partition) are
    # kept apart so the job-row counts below stay about jobs.
    claims = None
    def _claim_store(self):
        if self.claims is None: self.claims = {}
        return self.claims
    def create_entity(self, *, entity):
        with self.lock:
            key = (entity['PartitionKey'], entity['RowKey'])
            if key in self.rows:
                if self.revoke_on_conflict: self.member = False
                raise ResourceExistsError('Fixture row exists')
            self.rows[key] = dict(entity)
            self.writes += 1
            if self.lose_ack: raise ServiceResponseError('Synthetic lost create acknowledgement')
    def submit_transaction(self, operations):
        from azure.data.tables import TableTransactionError
        with self.lock:
            store = self._claim_store()
            for op in operations:
                kind, entity = op[0], op[1]
                if entity['RowKey'].startswith('~'):
                    current = store.get(entity['RowKey'])
                    ok = current is None if kind == 'create' else (
                        current is not None and op[2]['etag'] == current['__etag'])
                else:
                    ok = (entity['PartitionKey'], entity['RowKey']) not in self.rows
                    if not ok and self.revoke_on_conflict: self.member = False
                if not ok:
                    error = TableTransactionError(message='conflict'); error.status_code = 409
                    raise error
            for op in operations:
                entity = dict(op[1])
                if entity['RowKey'].startswith('~'):
                    previous = store.get(entity['RowKey'])
                    entity['__etag'] = 'W/"%d"' % (int(previous['__etag'][3:-1]) + 1 if previous else 1)
                    store[entity['RowKey']] = entity
                else:
                    self.rows[(entity['PartitionKey'], entity['RowKey'])] = entity
                    self.writes += 1
            if self.lose_ack: raise ServiceResponseError('Synthetic lost create acknowledgement')
    def get_entity(self, *, partition_key, row_key):
        if partition_key == 'video' and row_key.startswith('~'):
            row = self._claim_store().get(row_key)
            if row is None: raise ResourceNotFoundError('no claim')
            out = type('Row', (dict,), {})({k: v for k, v in row.items() if k != '__etag'})
            out.metadata = {'etag': row['__etag']}
            return out
        if partition_key == 'projects' and row_key in self.projects:
            return {'RowKey':row_key,'name':'Fixture','ownerId':UID,'status':'active'}
        if partition_key.removeprefix('project-members:') in self.projects and row_key.removeprefix('member:') in self.members and self.member:
            return {'role':'owner'}
        if partition_key == 'video' and self.unreadable:
            raise ServiceResponseError('Synthetic read unavailable')
        if (partition_key, row_key) in self.rows and partition_key == 'video' and self.revoke_on_conflict:
            self.member = False  # membership revoked while the replay is detected
        try: return dict(self.rows[(partition_key,row_key)])
        except KeyError: raise ResourceNotFoundError('Fixture absent') from None

@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv('ENABLE_AUTHENTICATED_VIDEO_JOBS','true')
    monkeypatch.setenv('ENABLE_PROJECT_ROUTES','true')
    table = AtomicTable()
    with patch.object(routes,'get_jobs_table_client',return_value=table), \
         patch.object(routes,'verify_project_token',return_value=Actor(UID,True)), \
         TestClient(app) as client:
        yield client,table

def post(client, **changes):
    return client.post(f'/projects/{PID}/jobs', json={'prompt':'  Fixture prompt  ','operation_id':OP,**changes},
                       headers={'Authorization':'Bearer synthetic'})

def test_concurrent_same_operation_creates_exactly_one_row(api):
    client,table=api
    with ThreadPoolExecutor(max_workers=8) as pool:
        responses=list(pool.map(lambda _:post(client),range(16)))
    assert {r.status_code for r in responses} == {201}
    assert len({r.json()['job_id'] for r in responses}) == 1
    assert table.writes == len(table.rows) == 1
    row=next(iter(table.rows.values()))
    # R4 A21/A22: the exact submitted text is stored; nothing is trimmed or rewritten.
    assert row['prompt']=='  Fixture prompt  '
    assert set(row)=={'PartitionKey','RowKey','prompt','status','createdAt','projectId','createdBy','dispatchQueueType','createOperationId',
                      'profile','durationSeconds','estimatedCents','promptSha256','draftVersion','creationFingerprint'}
    assert row['status']=='draft'

def test_committed_row_lost_ack_replays_without_second_creation(api):
    client,table=api
    table.lose_ack=True
    assert post(client).status_code==503
    assert table.writes==len(table.rows)==1
    assert next(iter(table.rows.values()))['status']=='draft'
    result=post(client)
    assert result.status_code==201
    assert result.json()['job_id']==next(iter(table.rows.values()))['RowKey']
    assert table.writes==1

def test_same_key_different_content_conflicts_without_overwrite(api):
    client,table=api
    first=post(client)
    assert post(client,prompt='Different').status_code==409
    assert post(client).json()==first.json()
    assert table.writes==1

@pytest.mark.parametrize('revoke_on_conflict',[False,True])
def test_membership_revocation_denies_replay(api,revoke_on_conflict):
    client,table=api
    assert post(client).status_code==201
    table.revoke_on_conflict=revoke_on_conflict
    table.member=revoke_on_conflict
    assert post(client).status_code==403
    assert table.writes==1

def test_nonmember_cannot_create(api):
    client,table=api
    table.member=False
    assert post(client).status_code==403
    assert table.writes==0

def test_legacy_clients_keep_independent_random_creations(api):
    client,table=api
    headers={'Authorization':'Bearer synthetic'}
    first=client.post(f'/projects/{PID}/jobs',json={'prompt':'Same'},headers=headers)
    # Scott 2026-12-02: the same prompt within 60 s is asked first.
    asked=client.post(f'/projects/{PID}/jobs',json={'prompt':'Same'},headers=headers)
    assert asked.status_code==409 and asked.json()['detail']['code']=='duplicate_recent_prompt'
    again=client.post(f'/projects/{PID}/jobs',json={'prompt':'Same','confirm_duplicate':True},headers=headers)
    results=[first,again]
    assert all(r.status_code==201 for r in results)
    assert results[0].json()['job_id']!=results[1].json()['job_id']
    assert all('createOperationId' not in row for row in table.rows.values())

def test_ambiguous_conflict_read_fails_closed(api):
    client,table=api
    assert post(client).status_code==201
    table.unreadable=True
    assert post(client).status_code==503
    assert table.writes==1

@pytest.mark.parametrize('field,value',[('createdBy',str(uuid4())),('projectId',str(uuid4())),
 ('createOperationId',None),('dispatchQueueType','other'),('status','unknown'),('createdAt',None)])
def test_mismatched_or_malformed_stored_result_is_not_replayed(api,field,value):
    client,table=api
    assert post(client).status_code==201
    next(iter(table.rows.values()))[field]=value
    assert post(client).status_code in (409,503)
    assert table.writes==1

def test_replay_reports_current_state_without_requeue(api):
    client,table=api
    assert post(client).status_code==201
    next(iter(table.rows.values()))['status']='completed'
    assert post(client).json()['status']=='completed'
    assert table.writes==1

@pytest.mark.parametrize('operation_id',['',OP.upper(),'not-an-id',7])
def test_invalid_operation_is_rejected(api,operation_id):
    client,table=api
    assert post(client,operation_id=operation_id).status_code==422
    assert table.writes==0


def test_operation_namespace_is_bound_to_verified_actor_and_project(api):
    client,table=api
    first=post(client).json()['job_id']
    other_user,other_project=str(uuid4()),str(uuid4())
    table.members.add(other_user)
    with patch.object(routes,'verify_project_token',return_value=Actor(other_user,True)):
        second=post(client).json()['job_id']
    table.projects.add(other_project)
    third=client.post(f'/projects/{other_project}/jobs',json={'prompt':'Fixture prompt','operation_id':OP},
                      headers={'Authorization':'Bearer synthetic'})
    assert third.status_code==201
    assert len({first,second,third.json()['job_id']})==3
    assert table.writes==3


def test_unauthenticated_or_other_project_request_never_replays(api):
    client,table=api
    assert post(client).status_code==201
    assert client.post(f'/projects/{PID}/jobs',json={'prompt':'Fixture prompt','operation_id':OP}).status_code==401
    assert client.post(f'/projects/{uuid4()}/jobs',json={'prompt':'Fixture prompt','operation_id':OP},
                       headers={'Authorization':'Bearer synthetic'}).status_code==403
    assert table.writes==1


def test_ambiguous_error_before_commit_does_not_invent_a_job(api):
    client,table=api
    with patch.object(table,'submit_transaction',side_effect=ServiceResponseError('Synthetic unavailable')):
        assert post(client).status_code==503
    assert table.writes==0
    assert post(client).status_code==201
    assert table.writes==1

# --- ChatGPT a21-a23 round 1, M3: a create replay across the v3.0.0 -> R4 upgrade ---
R4_FIELDS = ('profile','durationSeconds','estimatedCents','promptSha256','draftVersion','creationFingerprint')

def _as_base_row(row):
    """Rewrite a row to the exact shape the v3.0.0 create path stored."""
    for name in R4_FIELDS: row.pop(name)
    row['prompt'] = row['prompt'].strip()
    row['status'] = 'created'

def test_pre_r4_row_replays_as_itself_without_new_fields(api):
    client,table=api
    first=post(client)
    row=next(iter(table.rows.values()))
    _as_base_row(row)
    before=dict(row)
    replay=post(client)
    assert replay.status_code==201
    assert replay.json()['job_id']==first.json()['job_id']
    assert replay.json()['status']=='created' and 'profile' not in replay.json()
    assert row==before                      # nothing added: no confirmation, no plan
    assert table.writes==1

@pytest.mark.parametrize('changes',[{'prompt':'Different'},{'prompt':'Fixture prompt, edited'}])
def test_pre_r4_row_still_conflicts_on_a_different_prompt(api,changes):
    client,table=api
    post(client)
    _as_base_row(next(iter(table.rows.values())))
    assert post(client,**changes).status_code==409
    assert table.writes==1

def test_r4_shaped_row_without_fingerprint_still_compares_its_plan(api):
    client,table=api
    post(client)
    row=next(iter(table.rows.values()))
    row.pop('creationFingerprint'); row['durationSeconds']=row['durationSeconds']+1
    assert post(client).status_code==409

@pytest.mark.parametrize('changes',[{'profile':'wan26-single-5s-720p-v1','duration_s':5},{'duration_s':300},{'profile':'synthetic-300s','duration_s':300}])
def test_pre_r4_row_conflicts_when_the_replay_asks_for_another_plan(api,changes):
    # Pre-review: v3.0.0 had no profile or duration choice, so only the default
    # request can be that operation.
    client,table=api
    post(client)
    _as_base_row(next(iter(table.rows.values())))
    assert post(client,**changes).status_code==409
    assert table.writes==1
