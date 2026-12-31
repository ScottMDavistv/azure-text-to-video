"""Release 5.4 part 3: the voice-over's sound. Samples are placed by number, so nothing can drift.

The scene's sound is lowered while someone speaks, every line has the same loudness, and nothing clips. The mix has
exactly the film's length. The picture is copied, never encoded again.
"""
import subprocess
import sys
from array import array
from math import log
from pathlib import Path

import film_voice as voice
import finishing_media as fm
from long_video_assembly import _MOV_INPUT

# at most this is silence: under -78 dB nobody hears anything. A quiet last consonant or a room's own tone is far above it, so it
# counts as speech and stays. Then: what is kept of the silence before and after
HUSH, HEAD, TAIL = 4, voice.RATE // 25, voice.RATE // 8
ALIKE = 0.8                                                  # a factor of 2.2, in loudness and in brightness
MIDDLE = 1.15                                                # the most for the part between a sentence's two ends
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


def _shape(values):
    """How loud and how bright (a hiss against a hum) every 10 ms is, one look each 5 ms; 50 ms of silence after the end."""
    size, hop, power, change, e, d, before = voice.RATE // 100, voice.RATE // 200, [0], [0], 0, 0, 0
    for v in values + array("h", bytes(2 * (voice.RATE // 20))):
        e += v * v
        d += (v - before) ** 2
        before = v
        power.append(e)
        change.append(d)
    out = []
    for i in range(0, len(power) - size, hop):
        e = power[i + size] - power[i]
        out.append((log(e / size + 1) / 2, log((change[i + size] - change[i] + 1) / (e + 1)) / 2))
    return out


def _survives(values, out, speed):
    """Every sound of the slow sentence is there in the fast one, in its order and at its place. Not just something loud
    nearby: each moment needs its own counterpart that is about as loud and as bright, within 50 ms of where it belongs, and
    never before the counterpart of the moment before. 10 ms may blur where the tool joins two pieces; a missing sound of
    20 ms has no counterpart, also right after a loud vowel or in a room's tone."""
    slow, fast, near, silent = _shape(values), _shape(out), 10, log(HUSH + 1)
    reached = dict.fromkeys(range(min(near, len(fast))), 0)          # a moment of the fast one: how many before it had no counterpart
    for k, (loud, bright) in enumerate(slow):
        middle, then = int(k / speed), {}
        for j in range(max(0, middle - near), min(len(fast), middle + near + 1)):
            missed = min((reached[i] for i in range(j - 3, j + 1) if i in reached), default=None)
            if missed is None:
                continue
            same = (loud < silent and fast[j][0] < silent + 0.7) or (abs(loud - fast[j][0]) <= ALIKE and abs(bright - fast[j][1]) <= ALIKE)
            if same or missed < 2:
                then[j] = 0 if same else missed + 1
        if not then:
            return False
        reached = then
    return True


def _joined(one, two, size):
    """``one`` and ``two`` as one sound. Both hold the same stretch of a loud vowel, ``one`` at its end and ``two`` at its beginning.
    They are laid where the two waves fit, 10 to 55 ms before the end, and one fades into the other for 10 ms. A vowel's wave
    repeats itself, so of the places that fit about equally well the one is taken that comes nearest to ``size`` samples in
    all. None: they do not fit."""
    fade = voice.RATE // 100
    want, fits = two[:fade:4], []
    power = sum(v * v for v in want) or 1
    for back in range(voice.RATE * 11 // 200, fade, -4):                   # where the join begins, counted from the end of ``one``
        part = one[len(one) - back:len(one) - back + fade:4]
        mine = sum(v * v for v in part)
        if len(part) == len(want) and mine:
            fits.append((sum(v * w for v, w in zip(part, want, strict=True)) / (mine * power) ** 0.5, back))
    good = max(fits, default=(0, 0))[0]
    if good < 0.7:
        return None
    at = len(one) - min((back for fit, back in fits if fit >= max(0.7, good - 0.05)), key=lambda back: abs(len(one) - back + len(two) - size))
    return one[:at] + array("h", [(v * (fade - i) + w * i) // fade for i, (v, w) in enumerate(zip(one[at:at + fade], two[:fade], strict=True))]) + two[fade:]


def faster(data, speed, *, root, deadline):
    """The same words at most 8% faster, with the voice's own pitch, or None: then the line does not fit, and says so.
    Everything before the first loud vowel and after the last one is copied as it is, sample by sample, and never goes through the
    sound tool: the quiet consonants at both ends cannot get lost, whatever stands beside them. Only what lies between is
    spoken faster, by as much more as the ends need. The tool gives a few hundredths of a second more or less at an edge, so it
    gets silence to work in, and what is heard counts. Before any silence is added the whole must take the time that the speed
    gives, and no sound may be missing inside. Where the tool joins its pieces depends on where the sentence begins, so one that
    did not come out right is tried twice more with other places for both."""
    values = samples(data)
    first, end = _heard(values)
    if speed <= 1:
        return data
    loud, planned = max(map(abs, values)) // 5, int((end - first) / speed)
    over = voice.RATE * 3 // 100                                     # what both sides of a join hold
    edges = [next(i for i, v in enumerate(values) if abs(v) > loud), next(i for i in range(len(values) - 1, -1, -1) if abs(values[i]) > loud)]
    form = ["-f", "s16le", "-ar", str(voice.RATE), "-ac", "1"]

    def places(edge, way):
        """Where the copied end may reach into the vowels, 40 to 250 ms: the loudest places first, never a gap between two sounds."""
        spots = [edge + way * voice.RATE * ms // 1000 for ms in range(40, 251, 15)]
        return sorted((at for at in spots if first + over <= at <= end - over), key=lambda at: -min(
            sum(v * v for v in values[i:i + over // 3:8]) for i in range(at - over, at + over, over // 3)))

    def middle(head, tail):
        """How much faster the part between two such places must be, or None: it would be too much."""
        left = (end - first) / speed - (head - first) - (end - tail)
        return (tail - head) / left if tail - head >= voice.RATE // 10 and tail - head <= left * MIDDLE else None
    pairs = sorted((i + j, head, tail) for i, head in enumerate(places(edges[0], 1)) for j, tail in enumerate(places(edges[1], -1)) if middle(head, tail))
    for shift, (_, head, tail) in zip((0, 331, 797), pairs[::3], strict=False):
        room = array("h", bytes(2 * (voice.RATE // 4 + shift)))
        (Path(root) / "slow.raw").write_bytes(raw(room + values[head - over:tail + over] + room))
        target = Path(root) / "fast.raw"
        target.unlink(missing_ok=True)
        fm._run([*form, "-i", "slow.raw", "-af", f"atempo={middle(head, tail):.6f}", *form, target.name], root=root, deadline=deadline)
        out = samples(target.read_bytes())
        if not any(abs(v) > HUSH for v in out):
            continue
        begin, last = _heard(out)
        # joined from the back, then, turned round, from the front: each time the copied end is the part that stays whole
        out = _joined(out[begin:last], values[tail:end], planned - (head - first) + over)
        out = out and _joined(out[::-1], values[first:head][::-1], planned)
        if out is None:
            continue
        out = out[::-1]
        if abs(len(out) - planned) <= voice.RATE // 50 and _survives(values[first:end], out, speed):
            # its own silence at both ends, as much shorter; the end's gives way so that the whole takes exactly the planned time
            before = min(int(first / speed), voice.RATE // 4)
            whole = array("h", bytes(2 * before)) + out
            return raw(whole + array("h", bytes(2 * max(0, int(len(values) / speed) - len(whole)))))
    return None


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
