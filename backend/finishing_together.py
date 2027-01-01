"""Release 5.5, R243: one MP4 with every language's sound and captions inside, each named.

Made only by copying what is already made and checked: the picture once, every language's sound, and the captions as
text tracks. Nothing is encoded, spoken or paid again. Captions are off until the viewer turns them on.
"""
import json
import struct
import subprocess
import time
from pathlib import Path

import finishing_media as fm
from long_video_assembly import _MOV_INPUT, AssemblyHeld, _hash_file

NAME = "voice-all.mp4"
# language: (the code that players read, the name that they show)
SHOWN = {"en": ("eng", "English"), "fr": ("fra", "French"), "de": ("deu", "German"), "it": ("ita", "Italian"), "uk": ("ukr", "Ukrainian"),
         "sv": ("swe", "Swedish"), "ja": ("jpn", "Japanese"), "zh": ("zho", "Chinese"), "ko": ("kor", "Korean"), "ar": ("ara", "Arabic"),
         "es": ("spa", "Spanish")}
# our own file has more tracks than any other: one picture, and a sound and a caption for each language at most
_ONE_INPUT = [str(1 + 2 * len(SHOWN)) if before == "-max_streams" else x for before, x in zip(["", *_MOV_INPUT], _MOV_INPUT)]
MAX_HEAD = 32 * 1024 * 1024                                      # the file's index; two minutes in eleven languages need far less


def _bad(step):
    return fm.MediaRefused("version_unexpected", step=step)


def _read(tool, args, *, root, deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise fm.MediaRefused("took_too_long")
    try:
        return subprocess.run([fm._TOOLS[tool], "-v", "error", *args], cwd=root, env=fm._TOOL_ENV, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, check=True, timeout=left).stdout
    except subprocess.TimeoutExpired:
        raise fm.MediaRefused("took_too_long") from None
    except subprocess.CalledProcessError:
        raise fm.MediaRefused("media_refused") from None


def _boxes(data, at, end):
    while at < end:
        if end - at < 8:
            raise _bad("together_index")
        size, kind = struct.unpack_from(">I4s", data, at)
        head = 8
        if size == 1 and end - at >= 16:
            size, head = struct.unpack_from(">Q", data, at + 8)[0], 16
        if size < head or at + size > end:
            raise _bad("together_index")
        yield kind, at + head, at + size
        at += size


def _inside(data, at, end, *path):
    for kind, a, b in _boxes(data, at, end):
        if kind == path[0]:
            yield from [(a, b)] if len(path) == 1 else _inside(data, a, b, *path[1:])


def captions_off(path):
    """FFmpeg switches the first caption track on whatever it is told, so some players would show it unasked. This clears
    that one bit of every caption track, in place: no size and no position changes. Returns how many there are."""
    with open(path, "r+b") as file:
        file.seek(0, 2)
        whole, at, index = file.tell(), 0, None
        while at < whole:                                        # only the headers are read until the index is found
            file.seek(at)
            head = file.read(16)
            if len(head) < 8:
                raise _bad("together_index")
            size, kind = struct.unpack_from(">I4s", head)
            if size == 1 and len(head) == 16:
                size = struct.unpack_from(">Q", head, 8)[0]
            if size < 8 or at + size > whole:
                raise _bad("together_index")
            if kind == b"moov":
                if index is not None or size > MAX_HEAD:
                    raise _bad("together_index")
                file.seek(at)
                index = (at, file.read(size))
            at += size
        if index is None:
            raise _bad("together_index")
        start, data = index
        tracks = 0
        for a, b in _inside(data, 0, len(data), b"moov", b"trak"):
            heads, kinds = list(_inside(data, a, b, b"tkhd")), list(_inside(data, a, b, b"mdia", b"hdlr"))
            if len(heads) != 1 or len(kinds) != 1 or heads[0][1] - heads[0][0] < 4 or kinds[0][1] - kinds[0][0] < 12:
                raise _bad("together_index")
            if data[kinds[0][0] + 8:kinds[0][0] + 12] in (b"sbtl", b"text", b"subt"):
                file.seek(start + heads[0][0] + 3)               # the last of the three flag bytes
                file.write(bytes([data[heads[0][0] + 3] & 0xFE]))
                tracks += 1
    return tracks


def _copy_of(path, stream, *, root, deadline, kind=_MOV_INPUT):
    """A digest of one track's own encoded data: a copy must have the same one."""
    return _read("ffmpeg", ["-nostdin", *kind, "-i", path.name, "-map", stream, "-c", "copy", "-f", "hash", "-hash", "sha256", "-"],
                 root=root, deadline=deadline).strip()


def _said(text):
    """[(time line, words)] of a caption file, line ends and spaces around them apart."""
    parts = [p.strip().splitlines() for p in text.replace("\r\n", "\n").strip().split("\n\n") if p.strip()]
    return [(p[1].strip(), [w.strip() for w in p[2:]]) for p in parts if len(p) >= 3]


def together(parts, *, root, max_bytes, deadline):
    """``parts``: [(language, its finished MP4, its SRT file or None)] in the order the player shows them; the first sound
    is the one that plays by itself. Returns the path of the one file."""
    codes = [code for code, _, _ in parts]
    if not parts or len(set(codes)) != len(codes) or any(c not in SHOWN for c in codes):
        raise _bad("together_parts")
    target, spoken = Path(root) / NAME, [(c, s) for c, _, s in parts if s is not None]
    inputs = [x for _, film, _ in parts for x in (*_MOV_INPUT, "-i", film.name)]
    inputs += [x for _, srt in spoken for x in ("-f", "srt", "-i", srt.name)]
    maps, names = ["-map", "0:v:0"], ["-disposition:v:0", "default"]
    for n, code in enumerate(codes):
        maps += ["-map", f"{n}:a:0"]
        names += [f"-metadata:s:a:{n}", f"language={SHOWN[code][0]}", f"-metadata:s:a:{n}", f"handler_name={SHOWN[code][1]}",
                  f"-disposition:a:{n}", "default" if n == 0 else "0"]
    for n, (code, _) in enumerate(spoken):
        maps += ["-map", f"{len(parts) + n}:s:0"]
        names += [f"-metadata:s:s:{n}", f"language={SHOWN[code][0]}", f"-metadata:s:s:{n}", f"handler_name={SHOWN[code][1]}", f"-disposition:s:{n}", "0"]
    fm._run([*inputs, *maps, "-map_metadata", "-1", "-map_chapters", "-1", "-c:v", "copy", "-c:a", "copy", *(["-c:s", "mov_text"] if spoken else []),
             *names, "-movflags", "+faststart", "-fs", str(max_bytes), target.name], root=root, deadline=deadline)
    if captions_off(target) != len(spoken):
        raise _bad("together_index")
    checked(target, parts, root=root, deadline=deadline)
    try:
        _hash_file(target, max_bytes, deadline)
    except AssemblyHeld:
        raise _bad("size") from None
    return target


NEAR = 0.05                                                     # seconds: about a frame of picture, or two blocks of sound


def _times(path, *, root, deadline, kind=_MOV_INPUT):
    """{"video": [(start, length)], "audio": [...]} of a file, as a player reads them."""
    try:
        out = {"video": [], "audio": []}
        for s in json.loads(_read("ffprobe", ["-show_entries", "stream=codec_type,start_time,duration", "-of", "json", *kind, "-i", path.name], root=root, deadline=deadline))["streams"]:
            if s["codec_type"] in out:
                out[s["codec_type"]].append((float(s["start_time"]), float(s["duration"])))
        return out
    except (ValueError, KeyError, TypeError):
        raise _bad("together_times") from None


def _same_times(target, parts, *, root, deadline):
    """Every track starts and ends where it did in its own file, so picture, sound and captions stay together."""
    got, each = _times(target, root=root, deadline=deadline, kind=_ONE_INPUT), [_times(film, root=root, deadline=deadline) for _, film, _ in parts]
    want = [each[0]["video"][0], *(e["audio"][0] for e in each)] if all(len(e["video"]) == 1 == len(e["audio"]) for e in each) else []
    have = got["video"] + got["audio"]
    if len(have) != len(want) or any(abs(a - b) > NEAR for x, y in zip(have, want) for a, b in zip(x, y)):
        raise _bad("together_times")


def checked(target, parts, *, root, deadline):
    """The file holds exactly the approved languages in their order, with the same picture, the same sound and the same words, each
    at its own time."""
    spoken = [(c, s) for c, _, s in parts if s is not None]
    try:
        streams = json.loads(_read("ffprobe", ["-show_entries", "stream=codec_type,codec_name:stream_tags=language,handler_name:stream_disposition=default,forced",
                                               "-of", "json", *_ONE_INPUT, "-i", target.name], root=root, deadline=deadline))["streams"]
        found = [(s["codec_type"], s["codec_name"], *((s["tags"]["language"], s["tags"]["handler_name"]) if s["codec_type"] != "video" else ()),
                  s["disposition"]["default"], s["disposition"]["forced"]) for s in streams]
    except (ValueError, KeyError, TypeError):
        raise _bad("together_names") from None
    wanted = [("video", "h264", 1, 0)] + [("audio", "aac", *SHOWN[c], int(n == 0), 0) for n, (c, _, _) in enumerate(parts)] \
        + [("subtitle", "mov_text", *SHOWN[c], 0, 0) for c, _ in spoken]
    if found != wanted:
        raise _bad("together_names")
    _same_times(target, parts, root=root, deadline=deadline)
    if _copy_of(target, "0:v:0", root=root, deadline=deadline, kind=_ONE_INPUT) != _copy_of(parts[0][1], "0:v:0", root=root, deadline=deadline):
        raise _bad("picture")
    for n, (_, film, _) in enumerate(parts):
        if _copy_of(target, f"0:a:{n}", root=root, deadline=deadline, kind=_ONE_INPUT) != _copy_of(film, "0:a:0", root=root, deadline=deadline):
            raise _bad("together_sound")
    for n, (_, srt) in enumerate(spoken):
        back = _read("ffmpeg", ["-nostdin", *_ONE_INPUT, "-i", target.name, "-map", f"0:s:{n}", "-f", "srt", "-"], root=root, deadline=deadline)
        if _said(back.decode("utf-8")) != _said((Path(root) / srt.name).read_text(encoding="utf-8")):
            raise _bad("together_captions")
