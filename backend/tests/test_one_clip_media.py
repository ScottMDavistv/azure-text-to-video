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



def _has_display_rotation():
    """L-50: detect the -display_rotation input option directly (FFmpeg 6+), not by parsing the
    version string, which Git and nightly builds spell differently."""
    out=subprocess.run(['/usr/bin/ffmpeg','-hide_banner','-h','long'],capture_output=True,text=True,timeout=30,
        env={'PATH':'/usr/bin:/bin'}).stdout
    return '-display_rotation' in out


def _written_rotation(path):
    """ffprobe's view of the rotation actually stored in the file (display matrix or rotate tag), in degrees."""
    import json
    out=subprocess.run(['/usr/bin/ffprobe','-v','error','-select_streams','v:0','-show_entries',
        'stream_side_data=rotation:stream_tags=rotate','-of','json',str(path)],check=True,timeout=30,
        capture_output=True,text=True,env={'PATH':'/usr/bin:/bin'}).stdout
    stream=(json.loads(out).get('streams') or [{}])[0]
    for side in stream.get('side_data_list') or []:
        if 'rotation' in side:
            return abs(int(float(side['rotation'])))%360
    tag=(stream.get('tags') or {}).get('rotate')
    return abs(int(tag))%360 if tag is not None else 0


def test_real_rotation_remains_rejected(tmp_path,clip):
    # L-36 / L-39 (D90, D96): runs on the pinned FFmpeg 5.1.9 as well as 6+. FFmpeg 6 added the
    # -display_rotation input option; FFmpeg 5.x writes the same tkhd display matrix from the stream's
    # rotate metadata. The test first proves the rotation was really written, then that it is rejected.
    source=tmp_path/'source.mp4';source.write_bytes(clip);target=tmp_path/'rotated.mp4'
    if _has_display_rotation():
        args=['-display_rotation','90','-i',str(source),'-c','copy']
    else:
        args=['-i',str(source),'-c','copy','-metadata:s:v:0','rotate=90']
    subprocess.run(['/usr/bin/ffmpeg','-v','error','-nostdin',*args,str(target)],check=True,timeout=30,capture_output=True,env={'PATH':'/usr/bin:/bin'})
    assert _written_rotation(target)==90,'the fixture did not write a 90-degree rotation'
    assert _written_rotation(source)==0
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
        # The 4:3 case is now also caught earlier by the tkhd display-size pin.
        with pytest.raises(ClipMediaRejected,
                match='H264 square-pixel evidence rejected|MP4 display geometry rejected'):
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


# --- R4 A20.1 (D7, provisional): unsignalled SAR accepted only at exactly 1280x720.

def _render(path, *, size='1280x720', sar='0', audio=True, extra=()):
    cmd = ['/usr/bin/ffmpeg', '-v', 'error', '-nostdin', '-f', 'lavfi', '-i',
           'color=c=blue:s=' + size + ':r=30:d=5']
    if audio:
        cmd += ['-f', 'lavfi', '-i', 'sine=d=5:r=44100']
    cmd += ['-vf', 'setsar=' + sar, '-c:v', 'libx264', '-threads', '1',
            '-pix_fmt', 'yuv420p']
    if audio:
        cmd += ['-c:a', 'aac', '-shortest']
    cmd += list(extra) + [str(path)]
    subprocess.run(cmd, check=True, timeout=60, capture_output=True,
                   env={'PATH': '/usr/bin:/bin'})
    return path.read_bytes()


def _stream_aspect(path, directory):
    import json
    import one_clip_media
    return json.loads(one_clip_media._tool(['/usr/bin/ffprobe', '-v', 'error',
        '-select_streams', 'v:0', '-show_entries',
        'stream=sample_aspect_ratio,display_aspect_ratio', '-of', 'json',
        str(path)], directory))['streams'][0]


def test_unsignalled_sar_at_exact_1280x720_is_accepted(tmp_path):
    # Shape of Fal's real Wan 2.6 output (A10): H.264 + AAC, 30 fps, no SAR/DAR anywhere.
    path = tmp_path / 'wan-shape.mp4'
    data = _render(path)
    stream = _stream_aspect(path, tmp_path)
    assert stream.get('sample_aspect_ratio', 'N/A') in ('N/A', '0:1')
    assert stream.get('display_aspect_ratio', 'N/A') in ('N/A', '0:1')
    result = validate_one_clip(data)
    assert result['pixel_aspect'] == 'unsignalled-1280x720'
    assert (result['width'], result['height'], result['duration_ms']) == (1280, 720, 5000)
    assert result['sha256'] == hashlib.sha256(data).hexdigest()


def test_square_clip_still_reports_square(clip):
    assert validate_one_clip(clip)['pixel_aspect'] == 'square'


@pytest.mark.parametrize('size', ['1920x1080', '1280x718', '1278x720'])
def test_unsignalled_sar_at_other_sizes_is_rejected(tmp_path, size):
    data = _render(tmp_path / 'other.mp4', size=size)
    with pytest.raises(ClipMediaRejected):
        validate_one_clip(data)


@pytest.mark.parametrize('sar', ['4/3', '32/27'])
def test_explicit_non_square_sar_still_rejected(tmp_path, sar):
    data = _render(tmp_path / 'nonsquare.mp4', sar=sar)
    with pytest.raises(ClipMediaRejected):
        validate_one_clip(data)


def test_unsignalled_stream_with_container_square_override_rejected(tmp_path):
    # Container says square (pasp/aspect) but the H.264 SPS says nothing: a mix
    # of specified and unspecified evidence must still fail closed.
    source = tmp_path / 'nosar.mp4'
    _render(source)
    target = tmp_path / 'override.mp4'
    subprocess.run(['/usr/bin/ffmpeg', '-v', 'error', '-nostdin', '-i', str(source),
                    '-c', 'copy', '-aspect', '16:9', str(target)], check=True,
                   timeout=30, capture_output=True, env={'PATH': '/usr/bin:/bin'})
    with pytest.raises(ClipMediaRejected):
        validate_one_clip(target.read_bytes())


@pytest.mark.parametrize('fault', ['frame_square', 'frame_nonsquare', 'frame_wrong_type',
                                   'stream_dar_only', 'stream_sar_only'])
def test_unsignalled_mixed_evidence_fails_closed(monkeypatch, tmp_path, fault):
    import json
    import one_clip_media
    data = _render(tmp_path / 'nosar.mp4')
    original = one_clip_media._tool

    def probe(args, directory, **kwargs):
        out = original(args, directory, **kwargs)
        value = json.loads(out)
        if '-f' in args and 'h264' in args:
            frames = value['frames']
            if fault == 'frame_square':
                frames[3]['sample_aspect_ratio'] = '1:1'
            if fault == 'frame_nonsquare':
                frames[-1]['sample_aspect_ratio'] = '4:3'
            if fault == 'frame_wrong_type':
                frames[0]['sample_aspect_ratio'] = 1
        elif 'stream=codec_type,codec_name,width,height,duration,sample_rate,pix_fmt,sample_aspect_ratio,display_aspect_ratio:stream_side_data=rotation' in ','.join(args):
            video = [s for s in value['streams'] if s.get('codec_type') == 'video'][0]
            if fault == 'stream_dar_only':
                video['display_aspect_ratio'] = '16:9'
            if fault == 'stream_sar_only':
                video['sample_aspect_ratio'] = '1:1'
        return json.dumps(value).encode()

    monkeypatch.setattr(one_clip_media, '_tool', probe)
    with pytest.raises(ClipMediaRejected):
        validate_one_clip(data)


def test_unsignalled_clip_persists_with_aspect_provenance(monkeypatch, tmp_path):
    data = _render(tmp_path / 'nosar.mp4')
    args, wire = context(monkeypatch)
    container = Container()
    args.update(artifact_writer=PrivateOneClipWriter(container),
                media_session=Download(data))
    assert process_one_clip_job(**args)['status'] == 'awaiting_verified_charge'
    row = args['jobs_table'].rows['video', args['job_id']]
    assert row['artifactPixelAspect'] == 'unsignalled-1280x720'
    assert row['artifactSha256'] == hashlib.sha256(data).hexdigest()
    assert container.writes == 1 and sum(c[0] == 'POST' for c in wire.calls) == 1


# --- B1 pre-review follow-ups: geometry pinned at the MP4 box level ----------

def _tkhd_offsets(data):
    import struct
    i = data.index(b'tkhd') - 4
    version = data[i + 8]
    fixed = i + 8 + 4 + (32 if version == 1 else 20) + 8 + 8
    return fixed, fixed + 36  # matrix offset, width offset


@pytest.mark.parametrize('field', ['width', 'height', 'matrix'])
def test_track_header_display_geometry_is_pinned(tmp_path, field):
    import struct
    data = bytearray(_render(tmp_path / 'nosar.mp4', audio=False))
    matrix, width = _tkhd_offsets(bytes(data))
    if field == 'width':
        data[width:width + 4] = struct.pack('>I', 960 << 16)
    elif field == 'height':
        data[width + 4:width + 8] = struct.pack('>I', 540 << 16)
    else:
        data[matrix:matrix + 4] = struct.pack('>I', 0x0000C000)  # 0.75 x-scale
    with pytest.raises(ClipMediaRejected):
        validate_one_clip(bytes(data))


def test_clean_aperture_box_is_rejected(tmp_path):
    data = _render(tmp_path / 'nosar.mp4', audio=False)
    moov = data.index(b'moov')
    btrt = data.index(b'btrt', moov)
    patched = data[:btrt] + b'clap' + data[btrt + 4:]
    with pytest.raises(ClipMediaRejected, match='clean aperture'):
        validate_one_clip(patched)


def test_unsignalled_stream_with_square_frames_is_rejected(monkeypatch, tmp_path):
    import json
    import one_clip_media
    data = _render(tmp_path / 'nosar.mp4')
    original = one_clip_media._tool

    def probe(args, directory, **kwargs):
        out = original(args, directory, **kwargs)
        if '-f' in args and 'h264' in args:
            value = json.loads(out)
            for frame in value['frames']:
                frame['sample_aspect_ratio'] = '1:1'
            return json.dumps(value).encode()
        return out

    monkeypatch.setattr(one_clip_media, '_tool', probe)
    with pytest.raises(ClipMediaRejected, match='square-pixel'):
        validate_one_clip(data)


# --- ChatGPT verdict M1 (r4-a20-validator-58e7606c): unique box chain, pasp,
# movie transform and sample-description count, with negative container
# fixtures built by editing a real ffmpeg-generated file's box tree. -----------

import struct as _struct

_PLAIN = {b'moov', b'trak', b'mdia', b'minf', b'stbl'}
_PREFIX = {b'stsd': 8, b'avc1': 78, b'mp4a': 28}  # fixed bytes before child boxes


def _parse(data, start=0, end=None):
    end = len(data) if end is None else end
    nodes, offset = [], start
    while offset < end:
        size, kind = _struct.unpack('>I4s', data[offset:offset + 8])
        body = data[offset + 8:offset + size]
        if kind in _PLAIN:
            nodes.append([kind, b'', _parse(body)])
        elif kind in _PREFIX:
            cut = _PREFIX[kind]
            nodes.append([kind, body[:cut], _parse(body[cut:])])
        else:
            nodes.append([kind, body, None])
        offset += size
    return nodes


def _build(nodes):
    out = b''
    for kind, head, children in nodes:
        body = head + (_build(children) if children is not None else b'')
        out += _struct.pack('>I4s', len(body) + 8, kind) + body
    return out


def _find(nodes, *path, handler=b'vide'):
    """Return the node list holding path[-1], following the video track."""
    level = nodes
    for kind in path[:-1]:
        matches = [n for n in level if n[0] == kind]
        if kind == b'trak':
            matches = [n for n in matches
                       if _hdlr(n) == handler]
        level = matches[0][2]
    return level


def _hdlr(trak):
    mdia = [n for n in trak[2] if n[0] == b'mdia'][0]
    hdlr = [n for n in mdia[2] if n[0] == b'hdlr'][0]
    return hdlr[1][8:12]


def _node(level, kind):
    return [n for n in level if n[0] == kind][0]


@pytest.fixture(scope='module')
def unsignalled(tmp_path_factory):
    return _render(tmp_path_factory.mktemp('m1') / 'nosar.mp4')


def _mutate(data, change):
    import copy
    tree = copy.deepcopy(_parse(data))
    change(tree)
    return _build(tree)


def test_box_tree_round_trips_and_is_accepted(unsignalled):
    assert _build(_parse(unsignalled)) == unsignalled
    assert validate_one_clip(_mutate(unsignalled, lambda t: None))['pixel_aspect'] == \
        'unsignalled-1280x720'


def _dup(path, kind):
    def change(tree):
        level = _find(tree, *path, kind)
        level.append(list(_node(level, kind)))
    return change


@pytest.mark.parametrize('path,kind', [
    ((b'moov', b'trak'), b'tkhd'),                          # later tkhd replacing earlier
    ((b'moov', b'trak'), b'mdia'),
    ((b'moov', b'trak', b'mdia'), b'hdlr'),
    ((b'moov', b'trak', b'mdia'), b'minf'),
    ((b'moov', b'trak', b'mdia', b'minf'), b'stbl'),
    ((b'moov', b'trak', b'mdia', b'minf', b'stbl'), b'stsd'),
    ((b'moov',), b'mvhd'),
])
def test_duplicate_box_in_the_chain_is_rejected(unsignalled, path, kind):
    if path == (b'moov',):
        change = lambda tree: _node(tree, b'moov')[2].append(list(_node(_node(tree, b'moov')[2], b'mvhd')))
    else:
        change = _dup(path, kind)
    with pytest.raises(ClipMediaRejected, match='Duplicate'):
        validate_one_clip(_mutate(unsignalled, change))


def _stsd(tree):
    return _node(_find(tree, b'moov', b'trak', b'mdia', b'minf', b'stbl', b'stsd'), b'stsd')


def test_second_sample_description_entry_is_rejected(unsignalled):
    def change(tree):
        stsd = _stsd(tree)
        stsd[2].append(list(stsd[2][0]))
        stsd[1] = stsd[1][:4] + _struct.pack('>I', 2)
    with pytest.raises(ClipMediaRejected, match='count'):
        validate_one_clip(_mutate(unsignalled, change))


def test_sample_description_count_must_match_entries(unsignalled):
    def change(tree):
        stsd = _stsd(tree)
        stsd[1] = stsd[1][:4] + _struct.pack('>I', 2)
    with pytest.raises(ClipMediaRejected, match='count'):
        validate_one_clip(_mutate(unsignalled, change))


def test_coded_size_in_sample_entry_is_pinned(unsignalled):
    def change(tree):
        avc1 = _stsd(tree)[2][0]
        avc1[1] = avc1[1][:24] + _struct.pack('>HH', 1280, 718) + avc1[1][28:]
    with pytest.raises(ClipMediaRejected, match='coded size'):
        validate_one_clip(_mutate(unsignalled, change))


def test_movie_level_transform_is_rejected(unsignalled):
    def change(tree):
        mvhd = _node(_node(tree, b'moov')[2], b'mvhd')
        at = 4 + (28 if mvhd[1][0] == 1 else 16) + 16
        mvhd[1] = mvhd[1][:at] + _struct.pack('>I', 0x0000C000) + mvhd[1][at + 4:]
    with pytest.raises(ClipMediaRejected, match='movie transform'):
        validate_one_clip(_mutate(unsignalled, change))


def test_box_outside_its_track_is_rejected(unsignalled):
    def change(tree):
        moov = _node(tree, b'moov')
        stbl = _node(_find(tree, b'moov', b'trak', b'mdia', b'minf', b'stbl'), b'stbl')
        moov[2].append(list(stbl))
    with pytest.raises(ClipMediaRejected, match='wrong parent'):
        validate_one_clip(_mutate(unsignalled, change))


def test_unknown_track_handler_is_rejected(tmp_path):
    data = _render(tmp_path / 'av.mp4')  # video + audio

    def change(tree):
        level = _find(tree, b'moov', b'trak', b'mdia', b'hdlr', handler=b'soun')
        hdlr = _node(level, b'hdlr')
        hdlr[1] = hdlr[1][:8] + b'text' + hdlr[1][12:]
    with pytest.raises(ClipMediaRejected):
        validate_one_clip(_mutate(data, change))


def _with_pasp(h, v):
    def change(tree):
        avc1 = _stsd(tree)[2][0]
        avc1[2].append([b'pasp', _struct.pack('>II', h, v), None])
    return change


@pytest.mark.parametrize('h,v', [(1, 1), (4, 3), (0, 0)])
def test_unsignalled_stream_rejects_any_explicit_pasp(unsignalled, h, v):
    # D7: "unsignalled" must be consistent everywhere, including the container.
    with pytest.raises(ClipMediaRejected):
        validate_one_clip(_mutate(unsignalled, _with_pasp(h, v)))


def _set_pasp(h, v):
    def change(tree):
        children = _stsd(tree)[2][0][2]
        children[:] = [n for n in children if n[0] != b'pasp']
        children.append([b'pasp', _struct.pack('>II', h, v), None])
    return change


def test_square_stream_allows_only_an_equal_spacing_pasp(clip):
    assert validate_one_clip(_mutate(clip, _set_pasp(1, 1)))['pixel_aspect'] == 'square'
    for h, v in ((4, 3), (0, 0), (2, 2)):
        if (h, v) == (2, 2):
            # Equal spacing other than 1:1 still means square pixels.
            assert validate_one_clip(_mutate(clip, _set_pasp(h, v)))['pixel_aspect'] == 'square'
            continue
        with pytest.raises(ClipMediaRejected):
            validate_one_clip(_mutate(clip, _set_pasp(h, v)))


def test_duplicate_pasp_is_rejected(clip):
    def change(tree):
        _set_pasp(1, 1)(tree)
        _with_pasp(1, 1)(tree)
    with pytest.raises(ClipMediaRejected, match='Duplicate'):
        validate_one_clip(_mutate(clip, change))


def test_validation_receipt_holds_on_hash_mismatch_and_passes_on_match(tmp_path, unsignalled):
    import json
    import pathlib
    import sys
    script = pathlib.Path(__file__).resolve().parents[2] / 'scripts' / 'one_clip_validation_receipt.py'
    clip_path = tmp_path / 'c.mp4'
    clip_path.write_bytes(unsignalled)
    good = hashlib.sha256(unsignalled).hexdigest()
    run = lambda sha, size: subprocess.run([sys.executable, str(script), str(clip_path), sha, str(size)],
                                           capture_output=True, text=True, timeout=120)
    held = run('0' * 64, len(unsignalled))
    assert held.returncode == 1 and json.loads(held.stdout)['result'] == 'HOLD'
    passed = run(good, len(unsignalled))
    receipt = json.loads(passed.stdout)
    assert passed.returncode == 0 and receipt['result'] == 'PASS'
    assert receipt['validation']['pixel_aspect'] == 'unsignalled-1280x720'
    assert receipt['ffprobe'].startswith('ffprobe version')


# --- ChatGPT re-review R4-05: structural boxes in a wrong parent, every level ---

def _insert(path, box_kind, *, into):
    """Copy the first `box_kind` found along `path` (video track) into the
    children of the node named by `into` (a path tuple)."""
    def change(tree):
        import copy
        source = copy.deepcopy(_node(_find(tree, *path, box_kind), box_kind))
        if into == ():
            tree.append(list(source))
            return
        target = _node(_find(tree, *into), into[-1])
        target[2].append(list(source))
    return change


@pytest.mark.parametrize('path,kind,into', [
    ((b'moov', b'trak', b'mdia', b'minf', b'stbl'), b'stsd', ()),                      # file level
    ((b'moov', b'trak', b'mdia', b'minf'), b'stbl', (b'moov', b'trak')),               # stbl in trak
    ((b'moov', b'trak'), b'tkhd', (b'moov', b'trak', b'mdia')),                        # tkhd in mdia
    ((b'moov',), b'mvhd', (b'moov', b'trak', b'mdia', b'minf')),                       # mvhd in minf
    ((b'moov', b'trak', b'mdia'), b'minf', (b'moov', b'trak', b'mdia', b'minf', b'stbl')),  # minf in stbl
    ((b'moov', b'trak', b'mdia', b'minf', b'stbl'), b'stsd', (b'moov', b'trak', b'mdia')),  # stsd in mdia
])
def test_structural_box_in_a_wrong_parent_is_rejected(unsignalled, path, kind, into):
    with pytest.raises(ClipMediaRejected, match='wrong parent'):
        validate_one_clip(_mutate(unsignalled, _insert(path, kind, into=into)))


def test_structural_box_inside_the_sample_entry_is_rejected(unsignalled):
    def change(tree):
        hdlr = _node(_find(tree, b'moov', b'trak', b'mdia', b'hdlr'), b'hdlr')
        _stsd(tree)[2][0][2].append(list(hdlr))
    with pytest.raises(ClipMediaRejected, match='wrong parent'):
        validate_one_clip(_mutate(unsignalled, change))


def test_second_movie_box_is_rejected(unsignalled):
    def change(tree):
        tree.append(list(_node(tree, b'moov')))
    with pytest.raises(ClipMediaRejected):
        validate_one_clip(_mutate(unsignalled, change))


def test_ancillary_boxes_are_still_allowed(unsignalled):
    def change(tree):
        _node(tree, b'moov')[2].append([b'udta', b'', []])
        _node(_find(tree, b'moov', b'trak'), b'trak')[2].append([b'free', b'\x00' * 4, None])
        _stsd(tree)[2][0][2].append([b'btrt', b'\x00' * 12, None])
    assert validate_one_clip(_mutate(unsignalled, change))['pixel_aspect'] == 'unsignalled-1280x720'



# --- ChatGPT re-review 2, R4-05: the audio sample entry is placement-checked --

@pytest.fixture(scope='module')
def with_audio(tmp_path_factory):
    return _render(tmp_path_factory.mktemp('r405') / 'av.mp4')


def _audio_entry(tree):
    level = _find(tree, b'moov', b'trak', b'mdia', b'minf', b'stbl', b'stsd', handler=b'soun')
    return _node(level, b'stsd')[2][0]


def _audio_minf(tree):
    return _node(_find(tree, b'moov', b'trak', b'mdia', b'minf', handler=b'soun'), b'minf')


def test_audio_track_with_ancillary_box_is_accepted(with_audio):
    assert validate_one_clip(with_audio)
    def change(tree):
        _audio_entry(tree)[2].append([b'btrt', b'\x00' * 12, None])
    assert validate_one_clip(_mutate(with_audio, change))


@pytest.mark.parametrize('change,match', [
    (lambda t: _audio_entry(t)[2].append([b'avcC', b'\x01' * 8, None]), 'wrong parent'),
    (lambda t: _audio_entry(t)[2].append([b'pasp', _struct.pack('>II', 4, 3), None]), 'wrong parent'),
    (lambda t: _audio_entry(t)[2].append([b'clap', b'\x00' * 32, None]), 'wrong parent'),
    (lambda t: _audio_entry(t)[2].append(list(_node(_audio_entry(t)[2], b'esds'))), 'Duplicate'),
    (lambda t: _audio_entry(t)[2].__setitem__(slice(None), [n for n in _audio_entry(t)[2] if n[0] != b'esds']),
     'audio sample description'),
    (lambda t: _audio_entry(t).__setitem__(0, b'avc1'), 'wrong parent'),
    (lambda t: _audio_entry(t).__setitem__(0, b'ac-3'), 'audio sample description'),
    (lambda t: _audio_entry(t).__setitem__(1, _audio_entry(t)[1][:8] + b'\x00\x01' + _audio_entry(t)[1][10:]),
     'audio sample description'),
    (lambda t: _audio_minf(t)[2].__setitem__(
        slice(None), [[b'vmhd', b'\x00' * 12, None] if n[0] == b'smhd' else n for n in _audio_minf(t)[2]]),
     'wrong parent'),
])
def test_audio_sample_entry_structure_is_checked(with_audio, change, match):
    with pytest.raises(ClipMediaRejected, match=match):
        validate_one_clip(_mutate(with_audio, change))


def test_video_entry_type_is_checked_against_the_video_handler(unsignalled):
    def change(tree):
        _stsd(tree)[2][0][0] = b'mp4a'
    with pytest.raises(ClipMediaRejected, match='wrong parent'):
        validate_one_clip(_mutate(unsignalled, change))
