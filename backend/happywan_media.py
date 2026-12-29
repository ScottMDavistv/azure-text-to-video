"""12-26: the file check for one HappyWan clip, before it is archived.

Fal documents the length and resolution tier but not the codec, frame rate or exact size, so this accepts
the plausible ones and refuses anything the join step could not turn into the planned 1280x720 video. The
join step re-encodes every clip to H.264, 1280x720, 24 frames a second, so none of this reaches a viewer
unchecked. Every frame is decoded once here; a truncated or damaged file is refused."""
import json
import math
from decimal import Decimal
import tempfile
from pathlib import Path

from one_clip_media import ClipMediaRejected, _tool

MAX_BYTES = 80 * 1024 * 1024
CODECS = ("h264", "hevc")


def validate_happywan(data, *, duration_s):
    from duration_policy import HAPPYWAN_READABLE, happywan_tolerance_ms
    if type(duration_s) is not int or duration_s not in HAPPYWAN_READABLE:
        raise ClipMediaRejected("HappyWan duration policy rejected")
    if type(data) is not bytes or not 12 <= len(data) <= MAX_BYTES or data[4:8] != b"ftyp":
        raise ClipMediaRejected("HappyWan file size or container rejected")
    try:
        with tempfile.TemporaryDirectory(prefix="happywan-") as temp:
            path = Path(temp) / "clip.mp4"
            path.write_bytes(data)
            probe = json.loads(_tool(["/usr/bin/ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
                                      "-show_entries", "format=format_name,duration:stream=codec_type,codec_name,width,"
                                      "height,duration,avg_frame_rate,pix_fmt:stream_side_data=rotation",
                                      "-of", "json", str(path)], temp))
            streams = probe["streams"]
            video = [s for s in streams if s.get("codec_type") == "video"]
            audio = [s for s in streams if s.get("codec_type") == "audio"]
            if len(video) != 1 or len(audio) > 1 or len(streams) != len(video) + len(audio):
                raise ClipMediaRejected("HappyWan tracks rejected: " + ",".join(
                    str(s.get("codec_type"))[:8] for s in streams[:6]))
            v = video[0]
            if v.get("codec_name") not in CODECS or "mp4" not in probe["format"]["format_name"].split(","):
                raise ClipMediaRejected("HappyWan codec rejected: " + str(v.get("codec_name"))[:12])
            w, h = v.get("width"), v.get("height")
            if (type(w) is not int or type(h) is not int or not 700 <= h <= 1088 or abs(w / h - 16 / 9) > 0.03):
                raise ClipMediaRejected(f"HappyWan size rejected: {w}x{h}"[:60])
            num, den = (int(x) for x in v["avg_frame_rate"].split("/"))
            if den <= 0 or not 15 <= num / den <= 61:
                raise ClipMediaRejected("HappyWan frame rate rejected: " + str(v["avg_frame_rate"])[:12])
            for name, value in (("file", probe["format"]["duration"]), ("video", v["duration"])):
                if not math.isfinite(float(value)) or abs(Decimal(value) - duration_s) * 1000 > happywan_tolerance_ms(duration_s):
                    raise ClipMediaRejected(f"HappyWan {name} length rejected: {str(value)[:10]}")
            if any(float(side.get("rotation", 0)) != 0 for side in v.get("side_data_list", [])):
                raise ClipMediaRejected("HappyWan rotation rejected")
            _tool(["/usr/bin/ffmpeg", "-nostdin", "-v", "error", "-xerror", "-threads", "1",
                   "-protocol_whitelist", "file,pipe", "-i", str(path), "-map", "0:v:0", "-f", "null", "-"], temp)
    except ClipMediaRejected:
        raise
    except Exception:
        raise ClipMediaRejected("HappyWan file could not be read") from None
