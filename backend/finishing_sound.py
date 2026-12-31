"""Release 5.4 part 3: the voice-over's sound. Samples are placed by number, so nothing can drift.

The scene's sound is lowered while someone speaks, every line has the same loudness, and nothing clips. The mix has
exactly the film's length. The picture is copied, never encoded again.
"""
import subprocess
import sys
from array import array
from pathlib import Path

import film_voice as voice
import finishing_media as fm
from long_video_assembly import _MOV_INPUT

# at most this is silence: under -78 dB nobody hears anything. A quiet last consonant or a room's own tone is far above it, so it
# counts as speech and stays. Then: what is kept of the silence before and after
HUSH, HEAD, TAIL = 4, voice.RATE // 25, voice.RATE // 8
TARGET, PEAK = 3300, 26_000                                  # about -20 dB, and never above -2 dB
RAMP = voice.RATE * 3 // 20


def samples(data):
    out = array("h")
    out.frombytes(data)
    if sys.byteorder != "little":
        out.byteswap()
    return out


def raw(values):
    if sys.byteorder != "little":
        values = array("h", values)
        values.byteswap()
    return values.tobytes()


def level(line):
    """The factor that brings a line to the usual loudness, measured where it is not silent."""
    loud = [v * v for v in line if abs(v) > 200]
    if not loud:
        raise fm.MediaRefused("speech_refused")
    return min(TARGET / (sum(loud) / len(loud)) ** 0.5, PEAK / max(map(abs, line)))


def _heard(values):
    """(first, one past the last) sample that is not silence."""
    first = next((i for i, v in enumerate(values) if abs(v) > HUSH), None)
    if first is None:
        raise fm.MediaRefused("speech_refused", step="silent")
    return first, next(i for i in range(len(values), 0, -1) if abs(values[i - 1]) > HUSH)


def trimmed(data):
    """One sentence without the silence that a ready-made voice puts around it: a breath of it stays on both sides. The
    pauses between sentences are ours (``film_voice.lay``), so a shot's time is spent on words. No sound is taken away."""
    values = samples(data)
    first, end = _heard(values)
    return raw(values[max(0, first - HEAD):end + TAIL])


def _survives(values, out, speed):
    """Every sound of the slow sentence is there in the fast one, at its place and not much quieter: also a quiet last
    consonant after a pause. Both start with their first sound."""
    size, near = voice.RATE // 25, voice.RATE // 20
    for i in range(0, len(values), size):
        loud = max(map(abs, values[i:i + size]))
        if loud > HUSH and 2 * max(map(abs, out[max(0, int(i / speed) - near):int((i + size) / speed) + near]), default=0) < loud:
            return False
    return True


def faster(data, speed, *, root, deadline):
    """The same words at most 8% faster, with the voice's own pitch, or None: then the line does not fit, and says so.
    The sound tool needs sound to compare at both ends and gives a few hundredths of a second more or less there. So it gets
    silence to work in, and what counts is what is heard, before any silence is added again: from the first sound to the last
    one it must take the time that the speed gives, and no sound of the sentence may be missing."""
    values = samples(data)
    first, end = _heard(values)
    room = array("h", bytes(2 * (voice.RATE // 4)))
    (Path(root) / "slow.raw").write_bytes(raw(room + values[first:end] + room))
    target = Path(root) / "fast.raw"
    target.unlink(missing_ok=True)
    form = ["-f", "s16le", "-ar", str(voice.RATE), "-ac", "1"]
    fm._run([*form, "-i", "slow.raw", "-af", f"atempo={speed:.6f}", *form, target.name], root=root, deadline=deadline)
    out = samples(target.read_bytes())
    begin, last = _heard(out)
    if abs((last - begin) - (end - first) / speed) > voice.RATE // 20 or not _survives(values[first:end], out[begin:last], speed):
        return None
    # its own silence at both ends, as much shorter; the end's gives way so that the whole takes exactly the planned time
    before = min(int(first / speed), begin)
    return raw(out[begin - before:max(last, begin - before + int(len(values) / speed))])


def scene(film, seconds, *, root, deadline):
    """The film's own sound as exactly its length in samples."""
    target = Path(root) / "scene.raw"
    fm._run([*_MOV_INPUT, "-i", film.name, "-map", "0:a:0", "-af", f"apad,atrim=end_sample={seconds * voice.RATE}", "-f", "s16le", "-ar", str(voice.RATE), "-ac", "1",
             target.name], root=root, deadline=deadline)
    out = samples(target.read_bytes())
    if len(out) != seconds * voice.RATE:
        raise fm.MediaRefused("film_unexpected")
    return out


def mix(background, spoken, percent):
    """``spoken``: [(first sample, that line's samples)] in order. Returns the new sound, as long as ``background``."""
    out, low = array("h", background), percent / 100
    end = len(out)
    spans = []                                               # lines closer together than two ramps share one lowering
    for at, line in spoken:
        if at < 0 or at + len(line) > end:
            raise fm.MediaRefused("version_unexpected", step="mix")
        if spans and at - spans[-1][1] < 2 * RAMP:
            spans[-1][1] = at + len(line)
        else:
            spans.append([at, at + len(line)])
    for a, b in spans:
        for i in range(max(0, a - RAMP), a):
            out[i] = int(out[i] * (low + (1 - low) * (a - i) / RAMP))
        out[a:b] = array("h", [int(v * low) for v in out[a:b]])
        for i in range(b, min(end, b + RAMP)):
            out[i] = int(out[i] * (low + (1 - low) * (i - b) / RAMP))
    for at, line in spoken:
        gain = level(line)
        out[at:at + len(line)] = array("h", [max(-32_000, min(32_000, v + int(w * gain))) for v, w in zip(out[at:at + len(line)], line, strict=True)])
    return out


def join(film, sound, seconds, name, *, root, max_bytes, deadline):
    """The film's picture, copied, with the new sound."""
    (Path(root) / "mix.raw").write_bytes(raw(sound))
    target = Path(root) / name
    fm._run([*_MOV_INPUT, "-i", film.name, "-f", "s16le", "-ar", str(voice.RATE), "-ac", "1", "-i", "mix.raw", "-map", "0:v:0", "-map", "1:a:0", "-map_metadata", "-1",
             "-map_chapters", "-1", "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", "-fs", str(max_bytes), target.name], root=root, deadline=deadline)
    fm.film_facts(target, seconds, root=root, deadline=deadline)
    if picture(target, root=root, deadline=deadline) != picture(film, root=root, deadline=deadline):
        raise fm.MediaRefused("version_unexpected", step="picture")
    return target


def picture(path, *, root, deadline):
    """A digest of the encoded picture alone: a copy must have the same one."""
    import time
    left = deadline - time.monotonic()
    if left <= 0:
        raise fm.MediaRefused("took_too_long")
    try:
        return subprocess.run([fm._TOOLS["ffmpeg"], "-v", "error", "-nostdin", *_MOV_INPUT, "-i", path.name, "-map", "0:v:0", "-c", "copy", "-bsf:v", "h264_mp4toannexb",
                               "-f", "hash", "-hash", "sha256", "-"], cwd=root, env=fm._TOOL_ENV, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              check=True, timeout=left).stdout.strip()
    except subprocess.TimeoutExpired:
        raise fm.MediaRefused("took_too_long") from None
    except subprocess.CalledProcessError:
        raise fm.MediaRefused("media_refused") from None
