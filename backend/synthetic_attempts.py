"""Fenced synthetic finalization. No queue send, render replay or paid provider.

Attempt identity is immutable; operator repair rotates control ownership and
verifies the already-produced artifact. Expiry alone never grants takeover.
"""
import hashlib
import re
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from azure.core import MatchConditions
from azure.core.exceptions import HttpResponseError
from azure.data.tables import UpdateMode
from jobs import concurrency_etag
from project_models import validate_id

MAX_BYTES = 100 * 1024 * 1024

class AttemptHeld(RuntimeError):
    pass


def utc(value=None):
    value = value or datetime.now(timezone.utc)
    if not isinstance(value,datetime) or value.tzinfo is None:
        raise AttemptHeld('Aware clock required')
    return value.astimezone(timezone.utc)


def scope(row, jid):
    validate_id(jid)
    if row.get('RowKey')!=jid or row.get('PartitionKey')!='video' or row.get('dispatchQueueType')!='synthetic':
        raise AttemptHeld('Synthetic job scope required')
    validate_id(row.get('projectId'));validate_id(row.get('createdBy'))
    concurrency_etag(row)


def artifact_name(jid, aid):
    validate_id(jid);validate_id(aid)
    return f'renders/{jid}/attempts/{aid}.mp4'


def update(table,row,**fields):
    table.update_entity(entity={**dict(row),**fields},mode=UpdateMode.REPLACE,
        etag=concurrency_etag(row),match_condition=MatchConditions.IfNotModified)


def claim(table,jid,*,now=None,lease_seconds=900):
    if type(lease_seconds) is not int or not 1<=lease_seconds<=3600:
        raise AttemptHeld('Invalid attempt bound')
    row=table.get_entity(partition_key='video',row_key=jid);scope(row,jid)
    if row.get('status')!='queued' or row.get('executionAttemptId'):
        return None
    at=utc(now);aid=str(uuid4());owner=str(uuid4())
    try:
        update(table,row,status='processing',startedAt=at.isoformat(),
            executionAttemptId=aid,executionOwnerToken=owner,executionPhase='rendering',
            executionLeaseUntil=(at+timedelta(seconds=lease_seconds)).isoformat())
    except HttpResponseError as exc:
        if exc.status_code in (409,412):return None
        raise AttemptHeld('Attempt claim outcome uncertain') from None
    except Exception:raise AttemptHeld('Attempt claim outcome uncertain') from None
    return {'job_id':jid,'attempt_id':aid,'owner_token':owner,
            'project_id':row['projectId'],'owner_id':row['createdBy'],'input':dict(row)}


def owned(table,attempt,*,now=None,repair=False,allow_completed=False):
    row=table.get_entity(partition_key='video',row_key=attempt['job_id']);scope(row,attempt['job_id'])
    if (row.get('executionAttemptId')!=attempt['attempt_id']
        or row.get('executionOwnerToken')!=attempt['owner_token']
        or row['projectId']!=attempt['project_id'] or row['createdBy']!=attempt['owner_id']):
        raise AttemptHeld('Attempt fenced or scope changed')
    if allow_completed and row.get('status')=='completed':return row
    if row.get('status')!='processing':raise AttemptHeld('Attempt not processing')
    if not repair:
        if row.get('executionPhase')=='fenced':raise AttemptHeld('Attempt fenced')
        try:deadline=datetime.fromisoformat(row['executionLeaseUntil'])
        except (KeyError,ValueError,TypeError):raise AttemptHeld('Lease evidence missing') from None
        if utc(now)>=utc(deadline):raise AttemptHeld('Attempt lease expired; inspect only')
    return row


def prepare_artifact(table,attempt,data,*,now=None):
    if type(data) is not bytes or not 12<=len(data)<=MAX_BYTES or data[4:8]!=b'ftyp':
        raise AttemptHeld('Synthetic MP4 candidate rejected')
    row=owned(table,attempt,now=now)
    if row.get('executionPhase')!='rendering':raise AttemptHeld('Artifact already prepared')
    update(table,row,executionPhase='artifact_prepared',
        artifactExpectedName=artifact_name(attempt['job_id'],attempt['attempt_id']),
        artifactExpectedSha256=hashlib.sha256(data).hexdigest(),artifactExpectedBytes=len(data))
    return owned(table,attempt,now=now)


def manifest(row):
    jid=row['RowKey'];scope(row,jid)
    name=artifact_name(jid,row.get('executionAttemptId'))
    digest=row.get('artifactExpectedSha256');size=row.get('artifactExpectedBytes')
    if row.get('artifactExpectedName')!=name or type(digest) is not str or not re.fullmatch('[0-9a-f]{64}',digest) or type(size) is not int or not 12<=size<=MAX_BYTES:
        raise AttemptHeld('Artifact evidence incomplete')
    return {'name':name,'sha256':digest,'bytes':size,'attempt_id':row['executionAttemptId'],
            'job_id':jid,'project_id':row['projectId'],'owner_id':row['createdBy']}


def finalize(table,attempt,store,*,now=None,repair=False):
    row=owned(table,attempt,now=now,repair=repair,allow_completed=True);expected=manifest(row)
    if row.get('status')=='completed':
        if row.get('blobName')!=expected['name'] or row.get('artifactSha256')!=expected['sha256'] or store.verify(expected) is not True:
            raise AttemptHeld('Completed artifact evidence inconsistent')
        return {'status':'completed','event':'synthetic_completed','replayed':True}
    if store.verify(expected) is not True:raise AttemptHeld('Storage outcome unverified')
    row=owned(table,attempt,now=now,repair=repair)
    if manifest(row)!=expected:raise AttemptHeld('Artifact evidence changed')
    update(table,row,status='completed',executionPhase='completed',blobName=expected['name'],
        artifactSha256=expected['sha256'],artifactBytes=expected['bytes'],completedAt=utc(now).isoformat())
    return {'status':'completed','event':'synthetic_completed'}


def fail_render(table,attempt,*,now=None):
    row=owned(table,attempt,now=now)
    if row.get('executionPhase')!='rendering' or row.get('artifactExpectedName'):
        raise AttemptHeld('Failure not proven before storage')
    update(table,row,status='failed',executionPhase='render_failed',errorType='RenderFailed',failedAt=utc(now).isoformat())


def classify(row,*,now=None):
    """Read-only; a manifest is not a verified blob and timestamps prove no stop."""
    try:
        scope(row,row['RowKey']);aid=row.get('executionAttemptId');validate_id(aid)
        if row.get('status')=='completed':state='completed_requires_storage_verification'
        elif row.get('status')!='processing':state='not_active'
        elif row.get('executionPhase')=='fenced':state='fenced_requires_evidence'
        elif row.get('executionPhase')=='artifact_prepared':
            manifest(row);state='interrupted_finalization_possible'
        elif row.get('executionPhase')=='rendering':
            deadline=datetime.fromisoformat(row['executionLeaseUntil'])
            state='active' if utc(now)<utc(deadline) else 'expired_not_proven_stopped'
        else:state='incomplete_evidence'
        return {'state':state,'attempt_id':aid,'etag':concurrency_etag(row),'automatic_replay':False}
    except Exception:
        return {'state':'incomplete_evidence','automatic_replay':False}


def repair_finalize(table,jid,store,*,enabled=False,expected_attempt,expected_etag,
                    confirmed_worker_stopped=False,authorize_operator=None,now=None):
    if enabled is not True or confirmed_worker_stopped is not True or not callable(authorize_operator) or authorize_operator(jid) is not True:
        raise AttemptHeld('Explicit operator repair authorization required')
    row=table.get_entity(partition_key='video',row_key=jid);scope(row,jid)
    validate_id(expected_attempt)
    if row.get('executionAttemptId')!=expected_attempt or concurrency_etag(row)!=expected_etag:
        raise AttemptHeld('Repair snapshot changed')
    if row.get('status')=='completed':
        expected=manifest(row)
        if row.get('blobName')!=expected['name'] or row.get('artifactSha256')!=expected['sha256'] or store.verify(expected) is not True:
            raise AttemptHeld('Completed artifact evidence inconsistent')
        return {'status':'completed','replayed':True,'event':'synthetic_completed'}
    if row.get('status')!='processing':raise AttemptHeld('Repair requires processing job')
    # Validate local evidence before fencing: incomplete rows must remain untouched.
    manifest(row)
    try:
        validate_id(row.get('executionOwnerToken'))
    except (ValueError, TypeError):
        raise AttemptHeld('Repair owner evidence incomplete') from None
    if row.get('executionPhase') not in {'artifact_prepared', 'fenced'}:
        raise AttemptHeld('Repair preparation evidence incomplete')
    token=str(uuid4())
    update(table,row,executionOwnerToken=token,executionPhase='fenced')
    attempt={'job_id':jid,'attempt_id':expected_attempt,'owner_token':token,
             'project_id':row['projectId'],'owner_id':row['createdBy']}
    if authorize_operator(jid) is not True:raise AttemptHeld('Operator authorization changed')
    result=finalize(table,attempt,store,now=now,repair=True)
    return {**result,'replayed':False}
