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


def _limits(output_cap=65536):
    resource.setrlimit(resource.RLIMIT_CPU, (15, 15))
    resource.setrlimit(resource.RLIMIT_FSIZE, (output_cap, output_cap))
    resource.setrlimit(resource.RLIMIT_AS, (1024*1024*1024, 1024*1024*1024))


def _tool(args, directory, *, stdin=subprocess.DEVNULL, output_cap=65536):
    # Fixed executable arguments, local file protocol only, no inherited creds.
    with tempfile.TemporaryFile(dir=directory) as out, tempfile.TemporaryFile(dir=directory) as err:
        try:
            result = subprocess.run(args, stdin=stdin, stdout=out, stderr=err,
                timeout=20, env={'PATH':os.defpath}, preexec_fn=lambda: _limits(output_cap), check=False)
            if result.returncode != 0:
                raise ClipMediaRejected('Media decode rejected')
            out.seek(0); data=out.read(output_cap + 1)
            if len(data)>output_cap:raise ClipMediaRejected('Media metadata oversized')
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
            # D7 "consistent everywhere": an unsignalled stream must have
            # unsignalled frames too; a square stream must have square frames.
            if seen != ({_UNSPECIFIED} if allow_unspecified else {_SQUARE}):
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


_IDENTITY = (0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000)
_VISUAL_ENTRIES = {b'avc1'}
_AUDIO_ENTRIES = {b'mp4a'}


def _children(data, start, end):
    offset = start
    while offset < end:
        if end - offset < 8:
            raise ClipMediaRejected('Invalid MP4 box')
        size, kind = struct.unpack('>I4s', data[offset:offset+8])
        if size < 8 or size > end - offset:
            raise ClipMediaRejected('Invalid MP4 box')
        yield kind, offset + 8, offset + size
        offset += size


# Boxes that carry track structure or display geometry. Each may appear only
# under its canonical parent (ChatGPT re-review R4-05): anywhere else the file
# is refused, whatever a decoder would make of it. Ancillary boxes (udta, meta,
# edts, free, colr, btrt, ...) are left alone.
_STRUCTURAL = frozenset({b'moov', b'mvhd', b'trak', b'tkhd', b'mdia', b'mdhd', b'hdlr', b'minf',
                         b'vmhd', b'smhd', b'dinf', b'stbl', b'stsd', b'avc1', b'avcC', b'pasp',
                         b'clap', b'mp4a', b'esds'})
_PLACEMENT = {
    'file': frozenset({b'moov'}),
    'movie': frozenset({b'mvhd', b'trak'}),
    'track': frozenset({b'tkhd', b'mdia'}),
    'media': frozenset({b'mdhd', b'hdlr', b'minf'}),
    # QuickTime-style files may carry a data-handler hdlr inside minf.
    # Re-review 2, R4-05: the media header must match the track handler.
    'video media information': frozenset({b'vmhd', b'dinf', b'stbl', b'hdlr'}),
    'sound media information': frozenset({b'smhd', b'dinf', b'stbl', b'hdlr'}),
    'sample table': frozenset({b'stsd'}),
    'video sample description': frozenset({b'avc1'}),
    'sound sample description': frozenset({b'mp4a'}),
    'sample entry': frozenset({b'avcC', b'pasp'}),
    'audio sample entry': frozenset({b'esds'}),
}
_HANDLERS = {
    b'vide': ('video media information', b'vmhd', 'video sample description'),
    b'soun': ('sound media information', b'smhd', 'sound sample description'),
}


def _placed(kind, where):
    if kind in _STRUCTURAL and kind not in _PLACEMENT[where]:
        raise ClipMediaRejected('MP4 %s box in the wrong parent' % kind.decode('latin-1'))


def _unique(data, start, end, required, *, where):
    """Children of one box, with each box in ``required`` present exactly once.

    Verdict M1: a later tkhd/hdlr/stsd (or a second mdia/minf/stbl) can no
    longer replace an earlier one, because duplicates are refused outright.
    R4-05: any structural box placed under the wrong parent is refused too.
    """
    found = {}
    for kind, body, stop in _children(data, start, end):
        _placed(kind, where)
        if kind in required:
            if kind in found:
                raise ClipMediaRejected('Duplicate MP4 %s box' % where)
            found[kind] = (body, stop)
    if set(found) != set(required):
        raise ClipMediaRejected('MP4 %s box chain rejected' % where)
    return found


def _matrix(box, prefix_v0, prefix_v1, *, where):
    if len(box) < 4 or box[0] not in (0, 1):
        raise ClipMediaRejected('MP4 %s header rejected' % where)
    at = 4 + (prefix_v1 if box[0] == 1 else prefix_v0)
    if len(box) < at + 36:
        raise ClipMediaRejected('MP4 %s header rejected' % where)
    return at, struct.unpack('>9I', box[at:at+36])


def _check_track_geometry(data, start, end):
    """Pin display geometry at the MP4 box level (R4 A20.1, verdict M1).

    Canonical, unique chain moov/mvhd and trak/{tkhd, mdia/{hdlr,
    minf/stbl/stsd}}. Movie and track matrices are identity; the one video
    track displays 1280x720; its stsd has exactly one avc1 entry whose coded
    size is 1280x720; no clean aperture. Returns the pasp ratio of the video
    sample entry, or None when there is no pasp, so the caller can require it
    to agree with the H.264 evidence.
    """
    moov = _unique(data, start, end, {b'mvhd'}, where='movie')
    mvhd = data[moov[b'mvhd'][0]:moov[b'mvhd'][1]]
    # mvhd: times/timescale/duration (16 or 28), rate 4, volume 2, reserved 10.
    _, movie_matrix = _matrix(mvhd, 16 + 16, 28 + 16, where='movie')
    if movie_matrix != _IDENTITY:
        raise ClipMediaRejected('MP4 movie transform rejected')
    video_tracks = 0
    pasp = None
    for kind, body, stop in _children(data, start, end):
        if kind != b'trak':
            continue
        trak = _unique(data, body, stop, {b'tkhd', b'mdia'}, where='track')
        mdia = _unique(data, *trak[b'mdia'], {b'hdlr', b'minf'}, where='media')
        hb, he = mdia[b'hdlr']
        if he - hb < 12:
            raise ClipMediaRejected('MP4 handler rejected')
        handler = data[hb+8:hb+12]
        if handler not in _HANDLERS:
            raise ClipMediaRejected('MP4 track handler rejected')
        info_where, media_header, entry_where = _HANDLERS[handler]
        minf = _unique(data, *mdia[b'minf'], {b'stbl', media_header}, where=info_where)
        stbl = _unique(data, *minf[b'stbl'], {b'stsd'}, where='sample table')
        tkhd = data[trak[b'tkhd'][0]:trak[b'tkhd'][1]]
        # tkhd: times/track/reserved/duration (20 or 32), reserved 8, layer..volume 8.
        at, matrix = _matrix(tkhd, 20 + 16, 32 + 16, where='track')
        if len(tkhd) < at + 44:
            raise ClipMediaRejected('MP4 track header rejected')
        width, height = struct.unpack('>II', tkhd[at+36:at+44])
        if matrix != _IDENTITY:
            raise ClipMediaRejected('MP4 display geometry rejected')
        sb, se = stbl[b'stsd']
        if se - sb < 8:
            raise ClipMediaRejected('MP4 sample description rejected')
        (count,) = struct.unpack('>I', data[sb+4:sb+8])
        entries = list(_children(data, sb + 8, se))
        if count != 1 or len(entries) != 1:
            raise ClipMediaRejected('MP4 sample description count rejected')
        # R4-05: the sole entry's type is checked against the handler before
        # branching, and each handler's entry has its own permitted children.
        _placed(entries[0][0], entry_where)
        if handler == b'soun':
            _check_audio_entry(data, *entries[0])
            continue
        video_tracks += 1
        if width != 1280 << 16 or height != 720 << 16:
            raise ClipMediaRejected('MP4 display geometry rejected')
        entry, eb, et = entries[0]
        # Visual sample entry: 78 bytes of fixed fields before child boxes;
        # coded width/height at bytes 24..28.
        if entry not in _VISUAL_ENTRIES or et - eb < 78:
            raise ClipMediaRejected('MP4 sample description rejected')
        if struct.unpack('>HH', data[eb+24:eb+28]) != (1280, 720):
            raise ClipMediaRejected('MP4 coded size rejected')
        seen = set()
        for child, cb, ct in _children(data, eb + 78, et):
            if child == b'clap':
                raise ClipMediaRejected('MP4 clean aperture rejected')
            _placed(child, 'sample entry')
            if child in seen and child in (b'avcC', b'pasp'):
                raise ClipMediaRejected('Duplicate MP4 sample entry box')
            seen.add(child)
            if child == b'pasp':
                if ct - cb != 8:
                    raise ClipMediaRejected('MP4 pixel aspect box rejected')
                pasp = struct.unpack('>II', data[cb:ct])
        if b'avcC' not in seen:
            raise ClipMediaRejected('MP4 sample description rejected')
    if video_tracks != 1:
        raise ClipMediaRejected('MP4 container rejected')
    return pasp


def _check_audio_entry(data, entry, eb, et):
    # ISO AudioSampleEntry v0: 28 fixed bytes (6 reserved, data reference
    # index, 8 reserved incl. version 0, channels, sample size, 4 reserved,
    # rate) before child boxes. QuickTime v1/v2 layouts are refused.
    if entry not in _AUDIO_ENTRIES or et - eb < 28 or data[eb+8:eb+10] != b'\x00\x00':
        raise ClipMediaRejected('MP4 audio sample description rejected')
    seen = set()
    for child, _cb, _ct in _children(data, eb + 28, et):
        _placed(child, 'audio sample entry')
        if child == b'esds':
            if child in seen:
                raise ClipMediaRejected('Duplicate MP4 audio sample entry box')
            seen.add(child)
    if b'esds' not in seen:
        raise ClipMediaRejected('MP4 audio sample description rejected')


def validate_one_clip(data, *, duration_s=5):
    from duration_policy import STUDIO_DURATIONS
    if type(duration_s) is not int or duration_s not in STUDIO_DURATIONS:
        raise ClipMediaRejected("Media duration policy rejected")
    minimum, maximum = duration_s - 0.2, duration_s + 0.2
    frame_output_cap = 65536 * duration_s // 5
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
        pasp = None
        movies = 0
        for kind, body, stop in _children(data, 0, len(data)):
            _placed(kind, 'file')
            if kind == b'moov':
                movies += 1
                pasp = _check_track_geometry(data, body, stop)
        if movies != 1:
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
                    or not math.isfinite(duration) or not minimum<=duration<=maximum):
                raise ClipMediaRejected('Media profile rejected')
            v = video[0]
            video_duration = float(v['duration'])
            sar = _aspect(v, 'sample_aspect_ratio')
            dar = _aspect(v, 'display_aspect_ratio')
            square = sar == _SQUARE and dar == '16:9'
            # Width/height are already pinned to exactly 1280x720 above.
            unsignalled = sar is _UNSPECIFIED and dar is _UNSPECIFIED
            # Verdict M1: an explicit container pasp must agree independently
            # of FFprobe's normalised output. Unsignalled means no pasp at all;
            # square allows only an absent or exactly equal-spacing pasp.
            if pasp is not None and (unsignalled or pasp[0] == 0 or pasp[0] != pasp[1]):
                raise ClipMediaRejected('MP4 pixel aspect box rejected')
            if (not math.isfinite(video_duration) or not minimum <= video_duration <= maximum
                    or v.get('pix_fmt') != 'yuv420p'
                    or not (square or unsignalled)
                    or any(float(side.get('rotation', 0)) != 0 for side in v.get('side_data_list', []))):
                raise ClipMediaRejected('Video track profile rejected')
            for stream in audio:
                audio_duration = float(stream['duration'])
                if not math.isfinite(audio_duration) or not minimum <= audio_duration <= maximum:
                    raise ClipMediaRejected('Audio track duration rejected')
                rate = int(stream['sample_rate'])
                if not 8000 <= rate <= 96000:
                    raise ClipMediaRejected('Audio sample rate rejected')
                audio_frames = json.loads(_tool(['/usr/bin/ffprobe','-v','error',
                    '-threads','1','-protocol_whitelist','file,pipe','-select_streams','a:0',
                    '-show_frames','-show_entries','frame=best_effort_timestamp_time,nb_samples',
                    '-of','json',str(path)],temp,output_cap=frame_output_cap))['frames']
                audio_end = 0.0
                if not 1 <= len(audio_frames) <= 512 * duration_s // 5:
                    raise ClipMediaRejected('Decoded audio coverage rejected')
                for frame in audio_frames:
                    start = float(frame['best_effort_timestamp_time'])
                    samples = frame['nb_samples']
                    if (not math.isfinite(start) or type(samples) is not int
                            or not 0 < samples <= 4096 or abs(start-audio_end) > 0.002):
                        raise ClipMediaRejected('Decoded audio timeline rejected')
                    audio_end = start + samples/rate
                if not minimum <= audio_end <= maximum or abs(audio_end-audio_duration) > 0.15:
                    raise ClipMediaRejected('Decoded audio duration rejected')

            # show_frames decodes the video, unlike nb_frames/container metadata.
            decoded = json.loads(_tool(['/usr/bin/ffprobe','-v','error',
                '-threads','1','-protocol_whitelist','file,pipe','-select_streams','v:0',
                '-show_frames','-show_entries','frame=best_effort_timestamp_time,pkt_duration_time,duration_time',
                '-of','json',str(path)],temp,output_cap=frame_output_cap))['frames']
            if not 72 * duration_s // 5 <= len(decoded) <= 312 * duration_s // 5:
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
            if not minimum <= end <= maximum or abs(end - video_duration) > 0.05:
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
    from fal_one_clip import authorized_job,binding,OneClipHeld
    from video_download import download_mp4
    current=authorized_job(jobs_table,job_id,project_id,owner_id,authorize_job)
    if current.get('status')!='processing' or binding(current)!=expected:
        raise OneClipHeld('Job changed before download')
    data=download_mp4(video.get('url'),session=media_session,max_bytes=MAX_BYTES,strict_length=True)
    return persist_verified_bytes(job_id=job_id,project_id=project_id,owner_id=owner_id,
        expected=expected,jobs_table=jobs_table,authorize_job=authorize_job,data=data,
        writer=writer,provider_file_size=video.get('file_size',None) if 'file_size' in video else _ABSENT)


_ABSENT=object()


def _already_recorded(row,metadata,profile):
    return (bool(row.get('blobName')) and row.get('artifactSha256')==metadata['sha256']
            and row.get('artifactBytes')==metadata['bytes'] and row.get('artifactProfile')==profile
            and row.get('billingStatus')=='awaiting_verified_charge')


def persist_verified_bytes(*,job_id,project_id,owner_id,expected,jobs_table,authorize_job,data,writer,
                           provider_file_size=_ABSENT,artifact_source=None):
    """Validate bytes, store them privately once, and record the verified artifact.

    Shared by the worker path (bytes from the provider's media URL) and the R4
    collect-only path (A20.2), so settlement sees exactly the same row shape.
    """
    from fal_one_clip import authorized_job,binding,etag,PROFILE,OneClipHeld
    from storage import PrivateOneClipWriter
    from azure.core import MatchConditions
    from azure.data.tables import UpdateMode
    if type(writer) is not PrivateOneClipWriter:
        raise OneClipHeld('Reviewed private writer required')
    duration_args = {"duration_s": expected["durationSeconds"]} if "durationSeconds" in expected else {}
    metadata=validate_one_clip(data, **duration_args)
    if provider_file_size is not _ABSENT and (type(provider_file_size) is not int or provider_file_size!=len(data)):
        raise OneClipHeld('Provider size mismatch')
    current=authorized_job(jobs_table,job_id,project_id,owner_id,authorize_job)
    if current.get('status')!='processing' or binding(current)!=expected:
        raise OneClipHeld('Job changed before persistence')
    # B7 round 2, B7-06: an identical artifact already committed is verified read-only
    # and returned; no second upload is attempted.
    if _already_recorded(current,metadata,PROFILE):
        if writer.verify(job_id,{'sha256':metadata['sha256'],'bytes':metadata['bytes']}, **duration_args)!=current['blobName']:
            raise OneClipHeld('Recorded artifact does not verify')
        return {'status':'awaiting_verified_charge','event':'one_clip_artifact_already_recorded'}
    blob=writer(job_id,data,metadata, **duration_args)
    current=authorized_job(jobs_table,job_id,project_id,owner_id,authorize_job)
    if current.get('status')!='processing' or binding(current)!=expected:
        raise OneClipHeld('Job changed after persistence')
    if current.get('blobName') and (current['blobName']!=blob or current.get('artifactSha256')!=metadata['sha256']):
        raise OneClipHeld('Artifact conflict')
    # B7-06: an identical artifact committed by an overlapping run meanwhile is a no-op.
    if current.get('blobName')==blob and _already_recorded(current,metadata,PROFILE):
        return {'status':'awaiting_verified_charge','event':'one_clip_artifact_already_recorded'}
    row={**dict(current),'blobName':blob,'artifactSha256':metadata['sha256'],
        'artifactBytes':metadata['bytes'],'artifactProfile':PROFILE,
        'artifactPixelAspect':metadata['pixel_aspect'],'billingStatus':'awaiting_verified_charge'}
    if 'studioLane' in current:
        from datetime import datetime, timezone
        row['artifactVerifiedAt'] = datetime.now(timezone.utc).isoformat()
    if artifact_source is not None:
        if artifact_source not in ('fal-cdn','owner-collected'):
            raise OneClipHeld('Unknown artifact source')
        row['artifactSource']=artifact_source
    jobs_table.update_entity(entity=row,
        mode=UpdateMode.REPLACE,etag=etag(current),match_condition=MatchConditions.IfNotModified)
    return {'status':'awaiting_verified_charge','event':'one_clip_artifact_verified'}
