"""Bounded local media validation for the explicit one-clip pilot only."""
import hashlib
import json
import math
import os
from pathlib import Path
import resource
import struct
import subprocess
import tempfile

MAX_BYTES = 25 * 1024 * 1024


class ClipMediaRejected(RuntimeError):
    pass


# R4 A20.1 (D7, provisional): an H.264 stream that signals no pixel aspect ratio
# at all is accepted only at exactly 1280x720 (checked by the caller). "No
# signal" must be consistent everywhere: stream SAR and DAR both unspecified,
# no container override, and every Annex-B decoded frame unspecified. Any
# explicit non-1:1 value, or any mix of specified and unspecified, is rejected.
_UNSPECIFIED = object()
_SQUARE = '1:1'


def _aspect(entry, key):
    """Classify one SAR/DAR field as square, unspecified or explicit."""
    if not isinstance(entry, dict):
        raise ClipMediaRejected('H264 aspect evidence unavailable')
    if key not in entry:
        return _UNSPECIFIED
    value = entry[key]
    if type(value) is not str:
        raise ClipMediaRejected('H264 square-pixel evidence rejected')
    if value in ('N/A', '0:1'):
        return _UNSPECIFIED
    return value


def _limits():
    resource.setrlimit(resource.RLIMIT_CPU, (15, 15))
    resource.setrlimit(resource.RLIMIT_FSIZE, (65536, 65536))
    resource.setrlimit(resource.RLIMIT_AS, (1024*1024*1024, 1024*1024*1024))


def _tool(args, directory, *, stdin=subprocess.DEVNULL):
    # Fixed executable arguments, local file protocol only, no inherited creds.
    with tempfile.TemporaryFile(dir=directory) as out, tempfile.TemporaryFile(dir=directory) as err:
        try:
            result = subprocess.run(args, stdin=stdin, stdout=out, stderr=err,
                timeout=20, env={'PATH':os.defpath}, preexec_fn=_limits, check=False)
            if result.returncode != 0:
                raise ClipMediaRejected('Media decode rejected')
            out.seek(0); data=out.read(65537)
            if len(data)>65536:raise ClipMediaRejected('Media metadata oversized')
            return data
        except (OSError, subprocess.SubprocessError):
            raise ClipMediaRejected('Local media validator unavailable or bounded out') from None



def _h264_square_pixels(path, directory, frame_count, *, allow_unspecified=False):
    # MP4 pasp can override even decoded frame SAR. Demux without re-encoding,
    # then decode elementary H.264 independently of all container aspect metadata.
    # Raw bytes travel only through a bounded OS pipe, not a large temporary file.
    producer = None
    with tempfile.TemporaryFile(dir=directory) as err:
        try:
            producer = subprocess.Popen(['/usr/bin/ffmpeg','-v','error','-xerror',
                '-nostdin','-threads','1','-protocol_whitelist','file,pipe',
                '-i',str(path),'-map','0:v:0','-c:v','copy',
                '-bsf:v','h264_mp4toannexb','-f','h264','pipe:1'],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err,
                env={'PATH':os.defpath}, preexec_fn=_limits)
            frames = json.loads(_tool(['/usr/bin/ffprobe','-v','error','-threads','1',
                '-protocol_whitelist','pipe','-f','h264','-select_streams','v:0',
                '-show_frames','-show_entries','frame=sample_aspect_ratio',
                '-of','json','pipe:0'],directory,stdin=producer.stdout))['frames']
            if producer.wait(timeout=1) != 0:
                raise ClipMediaRejected('H264 aspect evidence rejected')
            # Every decoded frame must agree, including any later SPS changes.
            # Unspecified VUI SAR is accepted only when the caller has already
            # proven the whole file is consistently unsignalled at 1280x720.
            if not isinstance(frames, list) or len(frames) != frame_count:
                raise ClipMediaRejected('H264 square-pixel evidence rejected')
            seen = {_aspect(frame, 'sample_aspect_ratio') for frame in frames}
            if seen != {_SQUARE} and not (allow_unspecified and seen == {_UNSPECIFIED}):
                raise ClipMediaRejected('H264 square-pixel evidence rejected')
        except ClipMediaRejected:
            raise
        except Exception:
            raise ClipMediaRejected('H264 aspect evidence unavailable') from None
        finally:
            if producer is not None:
                if producer.stdout is not None:
                    producer.stdout.close()
                if producer.poll() is None:
                    producer.kill()
                try:
                    producer.wait(timeout=2)
                except subprocess.SubprocessError:
                    raise ClipMediaRejected('H264 validator cleanup rejected') from None


def validate_one_clip(data):
    try:
        if type(data) is not bytes or not 12 <= len(data) <= MAX_BYTES:
            raise ClipMediaRejected('Media size rejected')
        # Reject truncation and unbounded/fragmented files before decoding.
        offset=0; boxes=[]
        while offset < len(data):
            if len(data)-offset<8:raise ClipMediaRejected('Truncated MP4')
            size,kind=struct.unpack('>I4s',data[offset:offset+8])
            if size<8 or size>len(data)-offset:raise ClipMediaRejected('Invalid MP4 box')
            boxes.append(kind);offset+=size
        if boxes[0]!=b'ftyp' or boxes.count(b'moov')!=1 or boxes.count(b'mdat')!=1 or b'moof' in boxes:
            raise ClipMediaRejected('MP4 container rejected')
        with tempfile.TemporaryDirectory(prefix='one-clip-') as temp:
            path=Path(temp)/'clip.mp4';path.write_bytes(data)
            probe=json.loads(_tool(['/usr/bin/ffprobe','-v','error','-protocol_whitelist','file,pipe',
                '-show_entries','format=format_name,duration:stream=codec_type,codec_name,width,height,duration,sample_rate,pix_fmt,sample_aspect_ratio,display_aspect_ratio:stream_side_data=rotation',
                '-of','json',str(path)],temp))
            streams=probe.get('streams',[]);video=[s for s in streams if s.get('codec_type')=='video']
            audio=[s for s in streams if s.get('codec_type')=='audio']
            duration=float(probe['format']['duration'])
            if (len(video)!=1 or len(audio)>1 or len(streams)!=len(video)+len(audio)
                    or video[0].get('codec_name')!='h264' or video[0].get('width')!=1280
                    or video[0].get('height')!=720 or any(s.get('codec_name')!='aac' for s in audio)
                    or 'mp4' not in probe['format']['format_name'].split(',')
                    or not math.isfinite(duration) or not 4.8<=duration<=5.2):
                raise ClipMediaRejected('Media profile rejected')
            v = video[0]
            video_duration = float(v['duration'])
            sar = _aspect(v, 'sample_aspect_ratio')
            dar = _aspect(v, 'display_aspect_ratio')
            square = sar == _SQUARE and dar == '16:9'
            # Width/height are already pinned to exactly 1280x720 above.
            unsignalled = sar is _UNSPECIFIED and dar is _UNSPECIFIED
            if (not math.isfinite(video_duration) or not 4.8 <= video_duration <= 5.2
                    or v.get('pix_fmt') != 'yuv420p'
                    or not (square or unsignalled)
                    or any(float(side.get('rotation', 0)) != 0 for side in v.get('side_data_list', []))):
                raise ClipMediaRejected('Video track profile rejected')
            for stream in audio:
                audio_duration = float(stream['duration'])
                if not math.isfinite(audio_duration) or not 4.8 <= audio_duration <= 5.2:
                    raise ClipMediaRejected('Audio track duration rejected')
                rate = int(stream['sample_rate'])
                if not 8000 <= rate <= 96000:
                    raise ClipMediaRejected('Audio sample rate rejected')
                audio_frames = json.loads(_tool(['/usr/bin/ffprobe','-v','error',
                    '-threads','1','-protocol_whitelist','file,pipe','-select_streams','a:0',
                    '-show_frames','-show_entries','frame=best_effort_timestamp_time,nb_samples',
                    '-of','json',str(path)],temp))['frames']
                audio_end = 0.0
                if not 1 <= len(audio_frames) <= 512:
                    raise ClipMediaRejected('Decoded audio coverage rejected')
                for frame in audio_frames:
                    start = float(frame['best_effort_timestamp_time'])
                    samples = frame['nb_samples']
                    if (not math.isfinite(start) or type(samples) is not int
                            or not 0 < samples <= 4096 or abs(start-audio_end) > 0.002):
                        raise ClipMediaRejected('Decoded audio timeline rejected')
                    audio_end = start + samples/rate
                if not 4.8 <= audio_end <= 5.2 or abs(audio_end-audio_duration) > 0.15:
                    raise ClipMediaRejected('Decoded audio duration rejected')

            # show_frames decodes the video, unlike nb_frames/container metadata.
            decoded = json.loads(_tool(['/usr/bin/ffprobe','-v','error',
                '-threads','1','-protocol_whitelist','file,pipe','-select_streams','v:0',
                '-show_frames','-show_entries','frame=best_effort_timestamp_time,pkt_duration_time,duration_time',
                '-of','json',str(path)],temp))['frames']
            if not 72 <= len(decoded) <= 312:
                raise ClipMediaRejected('Decoded video coverage rejected')
            end = 0.0
            for frame in decoded:
                start = float(frame['best_effort_timestamp_time'])
                span = float(frame.get('duration_time', frame.get('pkt_duration_time')))
                if (not math.isfinite(start) or not math.isfinite(span)
                        or not 0 < span <= 0.1
                        or abs(start - end) > 0.002):
                    raise ClipMediaRejected('Decoded video timeline rejected')
                end = start + span
            if not 4.8 <= end <= 5.2 or abs(end - video_duration) > 0.05:
                raise ClipMediaRejected('Decoded video duration rejected')
            _h264_square_pixels(path, temp, len(decoded), allow_unspecified=unsignalled)
            _tool(['/usr/bin/ffmpeg','-v','error','-xerror','-nostdin','-threads','1',
                '-protocol_whitelist','file,pipe','-i',str(path),'-map','0','-f','null','-'],temp)
        return {'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data),
                'width':1280,'height':720,'duration_ms':round(end*1000),'codec':'h264',
                'pixel_aspect':'square' if square else 'unsignalled-1280x720'}
    except ClipMediaRejected:raise
    except Exception:raise ClipMediaRejected('Media profile rejected') from None


def persist_one_clip(*,job_id,project_id,owner_id,expected,jobs_table,authorize_job,video,writer,media_session):
    from fal_one_clip import authorized_job,binding,etag,PROFILE,OneClipHeld
    from video_download import download_mp4
    from storage import PrivateOneClipWriter
    from azure.core import MatchConditions
    from azure.data.tables import UpdateMode
    if type(writer) is not PrivateOneClipWriter:
        raise OneClipHeld('Reviewed private writer required')
    current=authorized_job(jobs_table,job_id,project_id,owner_id,authorize_job)
    if current.get('status')!='processing' or binding(current)!=expected:
        raise OneClipHeld('Job changed before download')
    data=download_mp4(video.get('url'),session=media_session,max_bytes=MAX_BYTES,strict_length=True)
    metadata=validate_one_clip(data)
    if 'file_size' in video and (type(video['file_size']) is not int or video['file_size']!=len(data)):
        raise OneClipHeld('Provider size mismatch')
    current=authorized_job(jobs_table,job_id,project_id,owner_id,authorize_job)
    if current.get('status')!='processing' or binding(current)!=expected:
        raise OneClipHeld('Job changed before persistence')
    blob=writer(job_id,data,metadata)
    current=authorized_job(jobs_table,job_id,project_id,owner_id,authorize_job)
    if current.get('status')!='processing' or binding(current)!=expected:
        raise OneClipHeld('Job changed after persistence')
    if current.get('blobName') and (current['blobName']!=blob or current.get('artifactSha256')!=metadata['sha256']):
        raise OneClipHeld('Artifact conflict')
    jobs_table.update_entity(entity={**dict(current),'blobName':blob,'artifactSha256':metadata['sha256'],
        'artifactBytes':metadata['bytes'],'artifactProfile':PROFILE,
        'artifactPixelAspect':metadata['pixel_aspect'],'billingStatus':'awaiting_verified_charge'},
        mode=UpdateMode.REPLACE,etag=etag(current),match_condition=MatchConditions.IfNotModified)
    return {'status':'awaiting_verified_charge','event':'one_clip_artifact_verified'}
