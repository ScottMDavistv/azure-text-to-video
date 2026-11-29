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

@pytest.mark.parametrize('kind',['short_video_audio','one_frame_audio','short_audio','long_audio','yuv444p','nonsquare','sparse_video','held_single_frame','valid_audio'])
def test_real_track_coverage_and_browser_profile(tmp_path,kind,monkeypatch):
    path=tmp_path/'track.mp4'
    video_duration = '1' if kind=='short_video_audio' else ('0.041667' if kind=='one_frame_audio' else '5')
    rate='1/5' if kind=='held_single_frame' else ('1' if kind=='sparse_video' else '24')
    args=['/usr/bin/ffmpeg','-v','error','-nostdin','-f','lavfi','-i',f'color=c=blue:s=1280x720:r={rate}:d={video_duration}']
    if kind in ('short_video_audio','one_frame_audio','short_audio','long_audio','valid_audio'):
        audio_duration='1' if kind=='short_audio' else ('6' if kind=='long_audio' else '5')
        args+=['-f','lavfi','-i',f'anullsrc=r=48000:cl=stereo:d={audio_duration}','-c:a','aac']
    if kind=='nonsquare':args+=['-vf','setsar=4/3']
    args+=['-c:v','libx264','-threads','1','-pix_fmt','yuv444p' if kind=='yuv444p' else 'yuv420p','-movflags','+faststart',str(path)]
    subprocess.run(args,check=True,timeout=30,capture_output=True,env={'PATH':'/usr/bin:/bin'})
    if kind=='valid_audio':assert validate_one_clip(path.read_bytes())['duration_ms']==5000
    else:
        with pytest.raises(ClipMediaRejected):validate_one_clip(path.read_bytes())
        if kind in ('short_video_audio','one_frame_audio'):
            import json
            probe=json.loads(subprocess.check_output(['/usr/bin/ffprobe','-v','error','-show_entries','format=duration:stream=codec_type,duration','-of','json',str(path)],env={'PATH':'/usr/bin:/bin'},timeout=10))
            assert float(probe['format']['duration'])==5.0
            assert float(next(s for s in probe['streams'] if s['codec_type']=='video')['duration'])<=1.0
            args,wire=context(monkeypatch);container=Container()
            args.update(artifact_writer=PrivateOneClipWriter(container),media_session=Download(path.read_bytes()))
            with pytest.raises(OneClipHeld):process_one_clip_job(**args)
            assert container.writes==0
            row=args['jobs_table'].rows['video',args['job_id']]
            assert row['status']=='processing' and 'blobName' not in row



def test_real_rotation_remains_rejected(tmp_path,clip):
    source=tmp_path/'source.mp4';source.write_bytes(clip);target=tmp_path/'rotated.mp4'
    subprocess.run(['/usr/bin/ffmpeg','-v','error','-nostdin','-display_rotation','90','-i',str(source),'-c','copy',str(target)],check=True,timeout=30,capture_output=True,env={'PATH':'/usr/bin:/bin'})
    with pytest.raises(ClipMediaRejected):validate_one_clip(target.read_bytes())


@pytest.mark.parametrize('sar',['1','4/3','0'])
def test_real_h264_aspect_evidence_agrees_with_container(tmp_path,sar,monkeypatch):
    import json
    import struct
    import one_clip_media
    source=tmp_path/'sps.mp4';path=tmp_path/'container-square.mp4'
    subprocess.run(['/usr/bin/ffmpeg','-v','error','-nostdin','-f','lavfi','-i',
        'color=c=blue:s=1280x720:r=24:d=5','-vf','setsar='+sar,
        '-c:v','libx264','-threads','1','-pix_fmt','yuv420p',str(source)],
        check=True,timeout=30,capture_output=True,env={'PATH':'/usr/bin:/bin'})
    if sar=='4/3':
        # Alter only the container pasp; leave the encoded SPS and samples intact.
        data=source.read_bytes();old=b'pasp'+struct.pack('>II',4,3)
        assert data.count(old)==1
        path.write_bytes(data.replace(old,b'pasp'+struct.pack('>II',1,1)))
    elif sar=='0':
        # Missing SPS SAR is unspecified, not implicitly square. Supply a square
        # container declaration without re-encoding to test this distinction.
        subprocess.run(['/usr/bin/ffmpeg','-v','error','-nostdin','-i',str(source),
            '-c:v','copy','-aspect','16:9',str(path)],check=True,timeout=30,
            capture_output=True,env={'PATH':'/usr/bin:/bin'})
    else:path.write_bytes(source.read_bytes())
    probe=json.loads(one_clip_media._tool(['/usr/bin/ffprobe','-v','error',
        '-show_entries','stream=sample_aspect_ratio,display_aspect_ratio',
        '-of','json',str(path)],tmp_path))['streams'][0]
    assert probe['sample_aspect_ratio']=='1:1'
    assert probe['display_aspect_ratio']=='16:9'
    if sar=='1':assert validate_one_clip(path.read_bytes())['duration_ms']==5000
    else:
        with pytest.raises(ClipMediaRejected,match='H264 square-pixel evidence rejected'):
            validate_one_clip(path.read_bytes())
        args,wire=context(monkeypatch);container=Container()
        args.update(artifact_writer=PrivateOneClipWriter(container),media_session=Download(path.read_bytes()))
        with pytest.raises(OneClipHeld):process_one_clip_job(**args)
        assert container.writes==0
        row=args['jobs_table'].rows['video',args['job_id']]
        assert row['status']=='processing' and 'blobName' not in row
        assert sum(c[0]=='POST' for c in wire.calls)==1


@pytest.mark.parametrize('fault',['missing','unspecified','nonsquare','late_conflict',
    'wrong_type','wrong_count','empty','malformed','unreadable','timeout'])
def test_h264_aspect_unknown_and_ambiguous_fail_closed(monkeypatch,clip,fault):
    import json
    import one_clip_media
    original=one_clip_media._tool
    processes=[]
    popen=one_clip_media.subprocess.Popen
    def tracked(*args,**kwargs):
        proc=popen(*args,**kwargs);processes.append(proc);return proc
    monkeypatch.setattr(one_clip_media.subprocess,'Popen',tracked)
    def probe(args,directory,**kwargs):
        if fault=='timeout' and '-f' in args and 'h264' in args:
            raise subprocess.TimeoutExpired('SECRET_SENTINEL',20)
        data=original(args,directory,**kwargs)
        if '-f' not in args or 'h264' not in args:return data
        if fault=='unreadable':raise OSError('SECRET_SENTINEL')
        if fault=='malformed':return b'SECRET_SENTINEL'
        value=json.loads(data);frames=value['frames']
        if fault=='missing':frames[0].pop('sample_aspect_ratio')
        if fault=='unspecified':frames[0]['sample_aspect_ratio']='N/A'
        if fault=='nonsquare':frames[0]['sample_aspect_ratio']='4:3'
        if fault=='late_conflict':frames[-1]['sample_aspect_ratio']='4:3'
        if fault=='wrong_type':frames[0]['sample_aspect_ratio']={'secret':'SECRET_SENTINEL'}
        if fault=='wrong_count':frames.pop()
        if fault=='empty':value['frames']=[]
        return json.dumps(value).encode()
    monkeypatch.setattr(one_clip_media,'_tool',probe)
    with pytest.raises(ClipMediaRejected) as error:validate_one_clip(clip)
    assert 'SECRET_SENTINEL' not in str(error.value)
    assert processes and all(p.poll() is not None for p in processes)
    assert all(p.stdout is None or p.stdout.closed for p in processes)


def test_h264_demux_unavailable_fails_closed(monkeypatch,clip):
    import one_clip_media
    original=one_clip_media.subprocess.Popen
    def unavailable(args,**kwargs):
        if 'h264_mp4toannexb' in args:raise OSError('SECRET_SENTINEL')
        return original(args,**kwargs)
    monkeypatch.setattr(one_clip_media.subprocess,'Popen',unavailable)
    with pytest.raises(ClipMediaRejected) as error:validate_one_clip(clip)
    assert str(error.value)=='H264 aspect evidence unavailable'
