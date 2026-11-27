import hashlib
import subprocess
import pytest
from azure.core.exceptions import ResourceExistsError
from one_clip_fixtures import context
from one_clip_media import validate_one_clip,ClipMediaRejected
from storage import PrivateOneClipWriter
from budgeted_worker_service import process_one_clip_job
from fal_one_clip import OneClipHeld

@pytest.fixture(scope='module')
def clip(tmp_path_factory):
    p=tmp_path_factory.mktemp('benign-clip')/'clip.mp4'
    subprocess.run(['/usr/bin/ffmpeg','-v','error','-nostdin','-f','lavfi','-i','color=c=blue:s=1280x720:r=24','-t','5','-c:v','libx264','-threads','1','-pix_fmt','yuv420p','-movflags','+faststart',str(p)],check=True,timeout=30,capture_output=True,env={'PATH':'/usr/bin:/bin'})
    return p.read_bytes()

class Container:
    def __init__(self):self.data=None;self.public=None;self.lost=False;self.writes=0
    def get_container_properties(self):return {'public_access':self.public}
    def get_blob_client(self,name):self.name=name;return self
    def upload_blob(self,data,**kwargs):
        assert kwargs['overwrite'] is False and kwargs['retry_total']==0
        if self.data is not None:raise ResourceExistsError('exists')
        self.data=data;self.writes+=1
        if self.lost:raise RuntimeError('SECRET upload ACK lost')
    def download_blob(self):return self
    def chunks(self):yield self.data

class Download:
    def __init__(self,data):self.data=data;self.calls=0;self.cut=False
    def get(self,url,**kwargs):
        assert kwargs['allow_redirects'] is False
        self.calls+=1;return self
    status_code=200
    @property
    def headers(self):return {'Content-Type':'video/mp4','Content-Length':str(len(self.data))}
    def iter_content(self,**kwargs):yield self.data[:30] if self.cut else self.data
    def close(self):pass


def test_actual_profile_hash_and_container(clip):
    result=validate_one_clip(clip)
    assert result['sha256']==hashlib.sha256(clip).hexdigest()
    assert (result['width'],result['height'],result['duration_ms'])==(1280,720,5000)

@pytest.mark.parametrize('kind',['truncated','signature_only','garbage','oversize','corrupt_decode'])
def test_bad_media(clip,kind):
    data={'truncated':clip[:-50],'signature_only':b'\x00\x00\x00\x0cftypxxxx','garbage':b'not a movie','oversize':b'x'*(25*1024*1024+1),'corrupt_decode':clip.replace(b'avc1',b'xxxx')}[kind]
    with pytest.raises(ClipMediaRejected):validate_one_clip(data)

@pytest.mark.parametrize('size,duration,codec',[('640x360','5','libx264'),('1280x720','1','libx264'),('1280x720','5','mpeg4')])
def test_wrong_real_profile(tmp_path,size,duration,codec):
    p=tmp_path/'wrong.mp4'
    subprocess.run(['/usr/bin/ffmpeg','-v','error','-f','lavfi','-i','color=s='+size+':r=24','-t',duration,'-c:v',codec,'-threads','1',str(p)],capture_output=True,check=True,timeout=30,env={'PATH':'/usr/bin:/bin'})
    with pytest.raises(ClipMediaRejected):validate_one_clip(p.read_bytes())


def test_private_upload_lost_ack_resume_and_no_provider_repeat(monkeypatch,clip):
    args,wire=context(monkeypatch);container=Container();download=Download(clip)
    args.update(artifact_writer=PrivateOneClipWriter(container),media_session=download)
    container.lost=True
    with pytest.raises(OneClipHeld):process_one_clip_job(**args)
    assert container.writes==1 and container.data==clip
    container.lost=False
    assert process_one_clip_job(**args)['status']=='awaiting_verified_charge'
    wire.result_status=404
    n=len(wire.calls)
    assert process_one_clip_job(**args)['status']=='awaiting_verified_charge'
    assert len(wire.calls)==n # local verified artifact, no provider result refetch
    assert container.writes==1 and sum(c[0]=='POST' for c in wire.calls)==1
    job=args['jobs_table'].rows['video',args['job_id']]
    assert job['artifactSha256']==hashlib.sha256(clip).hexdigest()
    assert job['status']=='processing' and 'url' not in str(job.keys())


def test_interrupted_download_retries_get_only(monkeypatch,clip):
    args,wire=context(monkeypatch);download=Download(clip);download.cut=True;container=Container()
    args.update(artifact_writer=PrivateOneClipWriter(container),media_session=download)
    with pytest.raises(OneClipHeld):process_one_clip_job(**args)
    assert container.writes==0
    download.cut=False
    assert process_one_clip_job(**args)['status']=='awaiting_verified_charge'
    assert sum(c[0]=='POST' for c in wire.calls)==1

@pytest.mark.parametrize('fault',['public','conflict','wrong_size','revoked'])
def test_persistence_denials(monkeypatch,clip,fault):
    args,wire=context(monkeypatch);container=Container()
    args.update(artifact_writer=PrivateOneClipWriter(container),media_session=Download(clip))
    if fault=='public':container.public='blob'
    if fault=='conflict':container.data=clip[:-10]
    if fault=='wrong_size':wire.result['video']['file_size']=1
    if fault=='revoked':args['authorize_job']=lambda *a:False
    with pytest.raises(OneClipHeld):process_one_clip_job(**args)
    assert container.writes==0 and 'blobName' not in args['jobs_table'].rows['video',args['job_id']]


def test_unknown_private_setting_fails_closed(monkeypatch,clip):
    args,wire=context(monkeypatch);container=Container()
    monkeypatch.setattr(container,'get_container_properties',lambda:{})
    args.update(artifact_writer=PrivateOneClipWriter(container),media_session=Download(clip))
    with pytest.raises(OneClipHeld):process_one_clip_job(**args)
    assert container.writes==0


def test_revocation_during_download_prevents_write(monkeypatch,clip):
    args,wire=context(monkeypatch);container=Container();download=Download(clip)
    valid=[True];args['authorize_job']=lambda *a:valid[0]
    original=download.iter_content
    def stream(**kw):
        yield from original(**kw)
        valid[0]=False
    monkeypatch.setattr(download,'iter_content',stream)
    args.update(artifact_writer=PrivateOneClipWriter(container),media_session=download)
    with pytest.raises(OneClipHeld):process_one_clip_job(**args)
    assert container.writes==0
