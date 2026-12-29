"""Release 5.0 local media assembly, isolated from all provider and cloud clients.

A later worker must obtain the approved quote and per-shot artifacts from
durable trusted records, stage them privately, and apply its own execution and
disk limits. This module produces a temporary, verified file, never a public
object or publication receipt. It is not an API or worker entrypoint.
"""

from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import stat
import subprocess
import time

from duration_policy import CLIP_DURATIONS, happywan_tolerance_ms
from long_video_plan import MAX_SHOTS_IN_REQUEST, PlanQuote
from long_video_reservations import valid_digest

_FPS = 24
_SAMPLE_RATE = 48_000
_WIDTH, _HEIGHT = 1280, 720
_CHUNK = 1024 * 1024
_TOLERANCE = Decimal(1) / _FPS
_INPUT_FORMAT = "mov,mp4,m4a,3gp,3g2,mj2"
_TOOLS = {"ffprobe": "/usr/bin/ffprobe", "ffmpeg": "/usr/bin/ffmpeg"}
_MOV_INPUT = ["-protocol_whitelist", "file", "-max_streams", "2", "-f", "mov",
              "-enable_drefs", "0", "-use_absolute_path", "0"]
_TOOL_ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "TZ": "UTC"}


class AssemblyHeld(RuntimeError):
    """Fixed reason only. Does not echo paths, prompts or subprocess output."""


@dataclass(frozen=True, slots=True)
class StagedShot:
    quote_id: str
    quote_digest: str
    position: int
    path: Path
    size_bytes: int
    sha256: str


@dataclass(frozen=True, slots=True)
class LocalAssembly:
    quote_id: str
    quote_digest: str
    path: Path
    size_bytes: int
    sha256: str
    duration_s: int
    ordered_bytes: tuple[tuple[int, int, str], ...]


def _require(condition, reason):
    if not condition:
        raise AssemblyHeld(reason)


def _invoke(tool, args, *, root, deadline, probe=False):
    remaining = deadline - time.monotonic()
    _require(remaining > 0, "assembly_deadline_elapsed")
    try:
        return subprocess.run(
            [_TOOLS[tool], "-v", "error", "-max_alloc", "67108864", *args], cwd=root, env=_TOOL_ENV,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if probe else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, check=True, timeout=remaining,
        ).stdout
    except subprocess.TimeoutExpired:
        raise AssemblyHeld("assembly_deadline_elapsed") from None
    except (OSError, subprocess.CalledProcessError):
        raise AssemblyHeld("assembly_media_rejected") from None


def _duration(raw, target, tolerance):
    try:
        n = Decimal(raw) if type(raw) is str and len(raw) <= 32 else Decimal("NaN")
        return n.is_finite() and abs(n - target) <= tolerance
    except InvalidOperation:
        return False


def _accepted_shortfall(model_id, duration_s):
    """(seconds, frames) by which a clip may miss its planned length. The filter below adds at most that many
    frames plus one, and always trims to exactly length x 24, so every accepted clip fills its place exactly."""
    seconds = Decimal(happywan_tolerance_ms(duration_s)) / 1000 if model_id == "happywan-720p" else Decimal("0.10")
    return seconds, int((seconds * _FPS).to_integral_value(rounding=ROUND_CEILING))


def _decoded(path, stream, *, root, deadline):
    """How many frames ("v") or samples ("a") really decode, never what the file's header says."""
    if stream == "v":
        out = _invoke("ffprobe", [*_MOV_INPUT, "-threads", "1", "-count_frames", "-select_streams", "v:0", "-show_entries",
                                  "stream=nb_read_frames", "-of", "csv=p=0", path.name], root=root, deadline=deadline, probe=True)
        text = out.decode("ascii", "replace").strip().strip(",")
    else:
        out = _invoke("ffprobe", [*_MOV_INPUT, "-select_streams", "a:0", "-show_entries", "frame=nb_samples",
                                  "-of", "csv=p=0", path.name], root=root, deadline=deadline, probe=True)
        parts = [p.strip().strip(",") for p in out.decode("ascii", "replace").split()]
        _require(all(p.isdigit() for p in parts), "assembly_media_rejected")
        text = str(sum(map(int, parts)))
    _require(text.isdigit() and len(text) <= 12, "assembly_media_rejected")
    return int(text)


def _steady(path, media, duration, tolerance, *, root, deadline):
    """5.4: from the decoded pictures' own times, never the header: this one clip starts, ends and runs on without
    a hole larger than the tolerance. The film's total could not show it, since a hole is filled by repeating."""
    out = _invoke("ffprobe", [*_MOV_INPUT, "-threads", "1", "-select_streams", "v:0", "-show_entries", "frame=best_effort_timestamp_time",
                              "-of", "csv=p=0", path.name], root=root, deadline=deadline, probe=True)
    try:
        start = Decimal(media.get("start_time") or "0")                 # ffmpeg counts from here too
        at = [Decimal(x.strip().strip(",")) - start for x in out.decode("ascii", "replace").split()]
        _require(2 <= len(at) <= 100_000 and all(t.is_finite() for t in at), "assembly_media_rejected")
    except (InvalidOperation, TypeError):
        raise AssemblyHeld("assembly_media_rejected") from None
    steps = [b - a for a, b in zip(at, at[1:])]
    _require(min(steps) > 0 and 0 <= at[0] <= tolerance and max(steps) <= tolerance
             and at[-1] + sorted(steps)[len(steps) // 2] >= duration - tolerance, "assembly_shot_timing_mismatch")


def _probe(path, *, root, deadline):
    data = _invoke("ffprobe", [*_MOV_INPUT, "-show_entries", "format=format_name,duration,start_time:stream=codec_type,codec_name,width,height,"
                   "duration,avg_frame_rate,sample_rate,channels,nb_frames",
                   "-of", "json", path.name], root=root, deadline=deadline, probe=True)
    try:
        result = json.loads(data)
        streams, media_format = result["streams"], result["format"]
        _require(type(streams) is list and 1 <= len(streams) <= 2 and
                 all(type(s) is dict for s in streams) and media_format.get("format_name") == _INPUT_FORMAT,
                 "assembly_media_rejected")
        video = [s for s in streams if s.get("codec_type") == "video"]
        audio = [s for s in streams if s.get("codec_type") == "audio"]
        _require(len(video) == 1 and len(audio) == len(streams) - 1, "assembly_media_rejected")
        return video[0], audio[0] if audio else None, media_format
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise AssemblyHeld("assembly_media_rejected") from None


def _verified_copy(shot, target, deadline):
    # Copy only opened regular files; reject final-path symlinks and short/extended
    # reads. Parsing uses only the immutable copy whose bytes matched the receipt.
    try:
        fd = os.open(shot.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as src, target.open("xb") as out:
            props = os.fstat(src.fileno())
            _require(stat.S_ISREG(props.st_mode) and props.st_size == shot.size_bytes,
                     "assembly_shot_unverified")
            digest = sha256()
            remaining = shot.size_bytes
            while remaining:
                _require(time.monotonic() < deadline, "assembly_deadline_elapsed")
                chunk = src.read(min(remaining, _CHUNK))
                _require(bool(chunk), "assembly_shot_unverified")
                digest.update(chunk)
                out.write(chunk)
                remaining -= len(chunk)
            _require(not src.read(1) and digest.hexdigest() == shot.sha256, "assembly_shot_unverified")
    except OSError:
        raise AssemblyHeld("assembly_shot_unverified") from None


def _validate(quote, staged, max_input_bytes, max_output_bytes, timeout_s):
    _require(type(quote) is PlanQuote and valid_digest(quote.quote_digest)
             and type(staged) is tuple and 0 < len(staged) == len(quote.film_slots) <= MAX_SHOTS_IN_REQUEST,
             "assembly_plan_unverified")
    _require(type(max_input_bytes) is int and 0 < max_input_bytes < 2**63
             and type(max_output_bytes) is int and 0 < max_output_bytes < 2**63
             and type(timeout_s) is int and 0 < timeout_s <= 86_400,
             "assembly_policy_unverified")
    total_bytes, total_seconds = 0, 0
    for position, (shot, plan_shot) in enumerate(zip(staged, quote.film_slots), 1):
        _require(type(shot) is StagedShot and type(shot.position) is int and shot.position == position
                 and (shot.quote_id, shot.quote_digest) == (quote.quote_id, quote.quote_digest)
                 and isinstance(shot.path, Path) and type(shot.size_bytes) is int and shot.size_bytes > 0
                 and valid_digest(shot.sha256), "assembly_shot_unverified")
        _require(type(plan_shot.duration_s) is int and plan_shot.duration_s in CLIP_DURATIONS,
                 "assembly_plan_unverified")
        total_bytes += shot.size_bytes
        total_seconds += plan_shot.duration_s
    _require(total_seconds == quote.film_seconds, "assembly_plan_unverified")
    _require(total_bytes <= max_input_bytes, "assembly_inputs_exceed_cap")


def _hash_file(path, limit, deadline):
    digest, size = sha256(), 0
    with path.open("rb") as file:
        while chunk := file.read(_CHUNK):
            _require(time.monotonic() < deadline, "assembly_deadline_elapsed")
            size += len(chunk)
            _require(size <= limit, "assembly_output_exceeds_cap")
            digest.update(chunk)
    _require(size > 0, "assembly_output_unverified")
    return size, digest.hexdigest()


@contextmanager
def assemble(quote, staged, *, max_input_bytes, max_output_bytes, timeout_s):
    """Yield a verified local MP4 while its private temporary directory is open.

    The caller may consume the file only within the context. Only server-side
    complete, ordered artifact records may enter this function. A failed
    attempt produces no publishable result and does not touch prior exports.
    """
    _validate(quote, staged, max_input_bytes, max_output_bytes, timeout_s)
    deadline = time.monotonic() + timeout_s
    with TemporaryDirectory(prefix="long-video-assembly-") as work:
        root = Path(work)
        inputs, filters, tracks = [], [], []
        silent = quote.silent
        for index, (shot, expected) in enumerate(zip(staged, quote.film_slots)):
            path = root / f"shot-{index:03d}.mp4"
            _verified_copy(shot, path, deadline)
            duration = expected.duration_s
            video, audio, clip = _probe(path, root=root, deadline=deadline)
            tolerance, missing = _accepted_shortfall(quote.model_id, duration)
            _require(_duration(video.get("duration"), duration, tolerance), "assembly_shot_duration_mismatch")
            _steady(path, clip, duration, tolerance, root=root, deadline=deadline)
            inputs += [*_MOV_INPUT, "-threads", "1", "-i", path.name]
            filters.append(f"[{index}:v:0]scale={_WIDTH}:{_HEIGHT}:force_original_aspect_ratio=decrease:"
                           f"force_divisible_by=2,pad={_WIDTH}:{_HEIGHT}:(ow-iw)/2:(oh-ih)/2,"
                           f"setsar=1,fps={_FPS}:start_time=0,tpad=stop_mode=clone:stop={missing + 1},"
                           f"trim=end_frame={duration * _FPS},setpts=N/({_FPS}*TB),format=yuv420p[v{index}]")
            src = f"[{index}:a:0]aresample={_SAMPLE_RATE}:async=1:first_pts=0" if audio is not None and not silent else f"anullsrc=r={_SAMPLE_RATE}:cl=mono"
            filters.append(f"{src},aformat=sample_rates={_SAMPLE_RATE}:channel_layouts=mono,"
                           f"apad,atrim=end_sample={duration * _SAMPLE_RATE},asetpts=N/({_SAMPLE_RATE}*TB)[a{index}]")
            tracks.append(f"[v{index}][a{index}]")
        filters.append("".join(tracks) + f"concat=n={len(staged)}:v=1:a=1[v][a]")
        target = root / "final.mp4"
        _invoke("ffmpeg", ["-nostdin", "-xerror", "-n", *inputs, "-filter_complex_threads", "1",
                           "-filter_complex", ";".join(filters), "-map", "[v]", "-map", "[a]",
                           "-map_metadata", "-1", "-map_chapters", "-1", "-c:v", "libx264",
                           "-threads:v", "1", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p",
                           "-r", str(_FPS), "-fps_mode", "cfr", "-c:a", "aac", "-b:a", "96k",
                           "-movflags", "+faststart", "-fs", str(max_output_bytes), target.name],
                root=root, deadline=deadline)
        try:
            out_size = target.stat().st_size
            _require(0 < out_size <= max_output_bytes, "assembly_output_exceeds_cap")
            video, audio, media = _probe(target, root=root, deadline=deadline)
            secs = quote.film_seconds
            _require(audio is not None and video.get("codec_name") == "h264" and
                     (video.get("width"), video.get("height"), video.get("avg_frame_rate"), video.get("nb_frames"))
                     == (_WIDTH, _HEIGHT, f"{_FPS}/1", str(secs * _FPS)) and
                     (audio.get("codec_name"), audio.get("sample_rate"), audio.get("channels"))
                     == ("aac", str(_SAMPLE_RATE), 1) and
                     all(_duration(view.get("duration"), secs, _TOLERANCE) for view in (video, audio, media)),
                     "assembly_output_unverified")
            # 5.4 (R190): counted by decoding. AAC may end with a part block, always less than one block long.
            samples = _decoded(target, "a", root=root, deadline=deadline)
            _require(_decoded(target, "v", root=root, deadline=deadline) == secs * _FPS
                     and secs * _SAMPLE_RATE <= samples < secs * _SAMPLE_RATE + 1024, "assembly_output_unverified")
            _invoke("ffmpeg", ["-nostdin", "-xerror", *_MOV_INPUT, "-threads", "1", "-i", target.name, "-map", "0:v:0", "-map", "0:a:0",
                               "-f", "null", "-"], root=root, deadline=deadline)
            size, digest = _hash_file(target, max_output_bytes, deadline)
        except OSError:
            raise AssemblyHeld("assembly_output_unverified") from None
        ordered_bytes = tuple((shot.position, shot.size_bytes, shot.sha256) for shot in staged)
        yield LocalAssembly(quote.quote_id, quote.quote_digest, target, size, digest,
                            quote.film_seconds, ordered_bytes)
