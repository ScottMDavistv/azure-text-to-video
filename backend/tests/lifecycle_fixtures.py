import copy
import threading
from types import SimpleNamespace
from uuid import uuid4
from azure.core.exceptions import ResourceExistsError,ResourceNotFoundError,HttpResponseError
from azure.data.tables import UpdateMode

MP4=b'\x00\x00\x00\x18ftypisom'+b'benign-synthetic-fixture'

class Row(dict):
    def __init__(self,row,tag):super().__init__(copy.deepcopy(row));self.metadata={'etag':str(tag) if tag is not None else None}
class Table:
    def __init__(self):self.rows={};self.tags={};self.lock=threading.RLock();self.writes=0;self.after_update=None
    def create_entity(self,entity):
        with self.lock:
            key=(entity['PartitionKey'],entity['RowKey'])
            if key in self.rows:raise ResourceExistsError('exists')
            self.rows[key]=copy.deepcopy(entity);self.tags[key]=1
    def submit_transaction(self,operations):
        # Entity-group transaction (Studio duplicate-prompt claim + job): all or nothing.
        from azure.data.tables import TableTransactionError
        with self.lock:
            for op in operations:
                key=(op[1]['PartitionKey'],op[1]['RowKey'])
                ok = key not in self.rows if op[0]=='create' else (
                    key in self.rows and str(self.tags[key])==str(op[2]['etag']))
                if not ok:
                    error=TableTransactionError(message='conflict');error.status_code=409;raise error
            for op in operations:
                key=(op[1]['PartitionKey'],op[1]['RowKey'])
                self.rows[key]=copy.deepcopy(op[1]);self.tags[key]=self.tags.get(key,0)+1
    def get_entity(self,partition_key,row_key):
        with self.lock:
            key=(partition_key,row_key)
            if key not in self.rows:raise ResourceNotFoundError('missing')
            return Row(self.rows[key],self.tags[key])
    def update_entity(self,entity,mode,etag,match_condition):
        with self.lock:
            key=(entity['PartitionKey'],entity['RowKey'])
            if etag=='*' or etag!=str(self.tags[key]):raise HttpResponseError('conflict',status_code=412)
            if mode==UpdateMode.REPLACE:self.rows[key]=copy.deepcopy(dict(entity))
            else:self.rows[key].update(copy.deepcopy(entity))
            self.tags[key]+=1;self.writes+=1
            if self.after_update:self.after_update(entity)
    def query_entities(self,query_filter,**kwargs):
        import re
        cursor=re.search("RowKey gt '([^']+)'",query_filter)
        return iter([self.get_entity(*key) for key in sorted(self.rows) if key[0]=='video' and self.rows[key].get('status')=='queued' and (not cursor or key[1]>cursor.group(1))])

class Container:
    def __init__(self):self.blobs={};self.public=None;self.lose_upload=False;self.uploads=0
    def get_container_properties(self):return {'public_access':self.public}
    def get_blob_client(self,name):return Blob(self,name)
class Blob:
    def __init__(self,container,name):self.container=container;self.name=name
    def upload_blob(self,data,overwrite,metadata,**kw):
        assert overwrite is False and kw['retry_total']==0
        if self.name in self.container.blobs:raise ResourceExistsError('exists')
        self.container.blobs[self.name]=(bytes(data),dict(metadata));self.container.uploads+=1
        if self.container.lose_upload:raise RuntimeError('SECRET lost upload ACK')
    def get_blob_properties(self):
        if self.name not in self.container.blobs:raise ResourceNotFoundError('missing')
        data,meta=self.container.blobs[self.name]
        return SimpleNamespace(size=len(data),metadata=meta,etag='blob-etag')
    def download_blob(self,**kwargs):
        assert kwargs['etag']=='blob-etag' and kwargs['max_concurrency']==1
        return self
    def chunks(self):yield self.container.blobs[self.name][0]

def context():
    from synthetic_artifacts import SyntheticArtifactStore
    table=Table();jid,pid,uid=(str(uuid4()) for _ in range(3));container=Container()
    table.create_entity({'PartitionKey':'video','RowKey':jid,'projectId':pid,'createdBy':uid,
        'prompt':'A quiet blue lake','status':'queued','dispatchQueueType':'synthetic','dispatchState':'pending'})
    return table,jid,container,SyntheticArtifactStore(container)
