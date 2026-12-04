"""Memory-only atomic table and provider fixtures. Never production adapters."""
import copy
import threading
from uuid import uuid4
from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError, HttpResponseError
from finance_controls import reserve
from fal_provider import FalQueueClient, one_clip_urls
from fal_one_clip import PROFILE, LANE

class Row(dict):
    def __init__(self, data, tag):
        super().__init__(copy.deepcopy(data)); self.metadata={'etag':str(tag)}

class Table:
    def __init__(self): self.rows={};self.tags={};self.lock=threading.RLock();self.updates=0
    def create_entity(self, entity):
        with self.lock:
            key=(entity['PartitionKey'],entity['RowKey'])
            if key in self.rows:raise ResourceExistsError('exists')
            self.rows[key]=copy.deepcopy(entity);self.tags[key]=1
    def query_entities(self, query_filter, **kw):
        # Equality filters joined by 'and' (field eq 'value'), as the A12 audit lookup sends them.
        import re
        terms=re.findall(r"(\w+) eq '([^']*)'",query_filter)
        with self.lock:
            return [Row(r,self.tags[k]) for k,r in sorted(self.rows.items())
                    if all(str(({'PartitionKey':k[0],'RowKey':k[1]}|r).get(f))==v for f,v in terms)]
    def get_entity(self, partition_key, row_key):
        with self.lock:
            key=(partition_key,row_key)
            if key not in self.rows:raise ResourceNotFoundError('missing')
            return Row(self.rows[key],self.tags[key])
    def update_entity(self, entity, mode=None, etag=None, match_condition=None, **request_options):
        # Like azure-core's CustomHookPolicy (verified on azure-data-tables 12.7.0): the hook runs at
        # dispatch, inside the retry policy; an exception from it means nothing was sent.
        if 'raw_request_hook' in request_options or 'deadline_guard' in request_options:
            from deadline_send import emulate_dispatch
            emulate_dispatch(request_options)  # A20.5 reviews 5-7: guard policy + hook, as in the pipeline
            self.sent_options=dict(request_options)
        with self.lock:
            key=(entity['PartitionKey'],entity['RowKey'])
            if etag=='*' or etag != str(self.tags[key]):raise HttpResponseError('conflict',status_code=412)
            self.rows[key]=copy.deepcopy(dict(entity));self.tags[key]+=1;self.updates+=1
    def submit_transaction(self, operations, retry_total=0, **request_options):
        # A20.5 review 6: like the real pipeline, the dispatch hook (if any) runs before the send.
        if 'raw_request_hook' in request_options or 'deadline_guard' in request_options:
            from deadline_send import emulate_dispatch
            options=dict(request_options, retry_total=retry_total)
            emulate_dispatch(options)
            self.batch_options=options
        with self.lock:
            old=(copy.deepcopy(self.rows),self.tags.copy(),self.updates)
            try:
                for op in operations:
                    action,entity=op[:2];kwargs=op[2] if len(op)>2 else {}
                    if action=='create':self.create_entity(entity)
                    elif action=='update':self.update_entity(entity,**kwargs)
                    else:raise ValueError('unexpected transaction')
            except Exception:
                self.rows,self.tags,self.updates=old;raise

class Response:
    def __init__(self, data, status=200): self.data=data;self.status_code=status
    def json(self):return self.data
    def iter_content(self,**kwargs):
        import json
        yield json.dumps(self.data).encode()
    def close(self):pass

class Wire:
    def __init__(self):
        self.rid=str(uuid4()); self.calls=[];self.lost=False;self.result_status=200
        status,result=one_clip_urls(self.rid)
        self.submission={'request_id':self.rid,'status':'IN_QUEUE','status_url':status,'response_url':result}
        self.status={'request_id':self.rid,'status':'COMPLETED'}
        self.result={'video':{'content_type':'video/mp4','url':'https://v3b.fal.media/fixture.mp4'}}
    def request(self,method,url,**kwargs):
        self.calls.append((method,url,kwargs))
        if method=='POST':
            if self.lost:raise RuntimeError('SECRET lost accepted response')
            return Response(self.submission)
        return Response(self.status if url.endswith('/status') else self.result,200 if url.endswith('/status') else self.result_status)


def context(monkeypatch):
    from finance_controls import PARTITION
    monkeypatch.setenv('ENABLE_FAL_ONE_CLIP','true');monkeypatch.setenv('ENABLE_PAID_FAL_WORKER','true')
    monkeypatch.setattr('fal_one_clip.require_one_clip_readiness',lambda *a:None)
    jid,pid,oid=[str(uuid4()) for _ in range(3)]
    jobs,fin,intents=Table(),Table(),Table()
    jobs.create_entity({'PartitionKey':'video','RowKey':jid,'projectId':pid,'createdBy':oid,'prompt':'Benign ocean waves','status':'queued','dispatchQueueType':LANE,'oneClipProfile':PROFILE,'oneClipCurrency':'USD'})
    for key in ['global:fal','project:'+pid]:
        fin.create_entity({'PartitionKey':PARTITION,'RowKey':key,'ceilingCents':1000,'spentCents':0,'reservedCents':0,'currency':'USD'})
    reserve(fin,pid,jid,100,currency="USD")
    wire=Wire();client=FalQueueClient(model_id='wan/v2.6/text-to-video',api_key='offline-fixture-not-a-key',session=wire,one_clip=True)
    return dict(enabled=True,job_id=jid,project_id=pid,owner_id=oid,jobs_table=jobs,finance_table=fin,submission_table=intents,client=client,authorize_job=lambda *args:True),wire


def settlement_env(monkeypatch):
    """R4: settlement runs with its own switch and every render/paid switch off."""
    monkeypatch.setenv('ENABLE_ONE_CLIP_SETTLEMENT', 'true')
    from worker_readiness import (SETTLEMENT_PROHIBITED_CREDENTIALS, SETTLEMENT_PROHIBITED_SWITCHES,
                                  SETTLEMENT_PROVIDER_SETTINGS)
    for name in SETTLEMENT_PROHIBITED_SWITCHES + SETTLEMENT_PROHIBITED_CREDENTIALS + SETTLEMENT_PROVIDER_SETTINGS:
        monkeypatch.delenv(name, raising=False)
