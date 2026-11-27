"""Attempt-scoped private synthetic objects. No overwrite or deletion."""
import hashlib
from azure.core import MatchConditions
from azure.core.exceptions import ResourceExistsError
from azure.storage.blob import ContentSettings
from synthetic_attempts import AttemptHeld,MAX_BYTES


def metadata(expected):
    return {k:str(expected[k]) for k in ('sha256','bytes','attempt_id','job_id','project_id','owner_id')}


class SyntheticArtifactStore:
    def __init__(self,container):self.container=container
    def blob(self,expected):
        properties=self.container.get_container_properties()
        if 'public_access' not in properties or properties['public_access'] is not None:
            raise AttemptHeld('Private storage not verified')
        return self.container.get_blob_client(expected['name'])
    def put(self,expected,data):
        if len(data)!=expected['bytes'] or hashlib.sha256(data).hexdigest()!=expected['sha256']:
            raise AttemptHeld('Produced bytes mismatch')
        blob=self.blob(expected)
        try:
            blob.upload_blob(data,overwrite=False,metadata=metadata(expected),
                content_settings=ContentSettings(content_type='video/mp4'),retry_total=0)
        except ResourceExistsError:
            if self.verify(expected) is not True:raise AttemptHeld('Existing artifact mismatch')
    def verify(self,expected):
        blob=self.blob(expected);props=blob.get_blob_properties()
        tag=props.etag
        if (type(tag) is not str or not tag.strip() or tag.strip()!=tag or tag=='*'
                or props.size!=expected['bytes'] or props.metadata!=metadata(expected)):
            raise AttemptHeld('Artifact storage identity mismatch')
        digest=hashlib.sha256();size=0
        for chunk in blob.download_blob(etag=tag,match_condition=MatchConditions.IfNotModified,max_concurrency=1).chunks():
            size+=len(chunk)
            if size>MAX_BYTES or size>expected['bytes']:raise AttemptHeld('Artifact size exceeded')
            digest.update(chunk)
        if size!=expected['bytes'] or digest.hexdigest()!=expected['sha256']:
            raise AttemptHeld('Artifact integrity mismatch')
        return True
