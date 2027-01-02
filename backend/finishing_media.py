"""Release 5.4 part 2: the pictures and sound of a version, made with FFmpeg from the original joined film only.

Same tools, limits and environment as the joining step. The film's own bytes were checked against its receipt and
the logo is a PNG this system wrote itself. The result must have exactly the film's frames and samples.
"""
import re
import subprocess
import time
from pathlib import Path

import film_logo as fl
from long_video_assembly import (_MOV_INPUT, _TOOL_ENV, _TOOLS, AssemblyHeld, _decoded, _hash_file, _probe)

CUT = 0.35                                      # FFmpeg's scene score for a change of picture
TOO_ALIKE = 60                                  # brightness steps between the logo and what is behind it


class MediaRefused(RuntimeError):
    """A fixed reason: the same inputs would fail again. ``step``: a fixed word for the job's own log."""

    def __init__(self, reason, *, step=None):
        super().__init__(reason)
        self.step = step


def _run(args, *, root, deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise MediaRefused("took_too_long")
    try:
        subprocess.run([_TOOLS["ffmpeg"], "-v", "error", "-nostdin", "-xerror", "-n", "-max_alloc", "67108864", *args], cwd=root, env=_TOOL_ENV,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=left)
    except subprocess.TimeoutExpired:
        raise MediaRefused("took_too_long") from None
    except subprocess.CalledProcessError:
        raise MediaRefused("media_refused") from None


def film_facts(path, seconds, *, root, deadline):
    """The film is what its plan says: exact pictures, sound and form. Returns its number of samples."""
    try:
        video, audio, _ = _probe(path, root=root, deadline=deadline)
        ok = (audio is not None and (video.get("codec_name"), video.get("width"), video.get("height"), video.get("avg_frame_rate"))
              == ("h264", fl.WIDTH, fl.HEIGHT, f"{fl.FPS}/1") and (audio.get("codec_name"), audio.get("channels")) == ("aac", 1)
              and _decoded(path, "v", root=root, deadline=deadline) == seconds * fl.FPS)
        samples = _decoded(path, "a", root=root, deadline=deadline)
    except AssemblyHeld:
        raise MediaRefused("film_unreadable") from None
    if not ok or not seconds * 48_000 <= samples < seconds * 48_000 + 1024:
        raise MediaRefused("film_unexpected")
    return samples


def _graph(logo):
    """(inputs, filter chain from [0:v] to [film]) for every appearance."""
    inputs, chain, last = [], [], "0:v:0"
    for i, a in enumerate(logo["appearances"], 1):
        w, h, x, y = fl.placed(logo, a)
        start, end = fl.frames(a["start_ms"]), fl.frames(a["end_ms"])
        fade_in, fade_out = fl.frames(a["fade_in_ms"]), fl.frames(a["fade_out_ms"])
        inputs += ["-loop", "1", "-framerate", str(fl.FPS), "-f", "image2", "-i", "logo.png"]
        shape = f"[{i}:v:0]format=rgba,scale={w}:{h}:flags=lanczos"
        shape += f",fade=t=in:s={start}:n={fade_in}:alpha=1" if fade_in else ""
        shape += f",fade=t=out:s={end - fade_out}:n={fade_out}:alpha=1" if fade_out else ""
        chain.append(shape + f"[logo{i}]")
        if a["black_from_ms"] is not None:
            dark, full = fl.frames(a["black_from_ms"]), fl.frames(a["black_to_ms"])
            chain.append(f"[{last}]fade=t=out:s={dark}:n={max(1, full - dark)}:enable='between(n,{dark},{end - 1})'[dark{i}]")
            last = f"dark{i}"
        chain.append(f"[{last}][logo{i}]overlay=x={x}:y={y}:shortest=1:enable='between(n,{start},{end - 1})'[over{i}]")
        last = f"over{i}"
    chain.append(f"[{last}]format=yuv420p,setsar=1[film]")
    return inputs, chain


def make_film(film, logo, seconds, *, root, max_bytes, deadline):
    """The film with its logo: (path, size, SHA-256). The sound is copied, never encoded again."""
    samples = film_facts(film, seconds, root=root, deadline=deadline)
    inputs, chain = _graph(logo)
    target = Path(root) / "version.mp4"
    _run([*_MOV_INPUT, "-i", film.name, *inputs, "-filter_complex", ";".join(chain), "-map", "[film]", "-map", "0:a:0",
          "-map_metadata", "-1", "-map_chapters", "-1", "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p", "-threads:v", "2",
          "-r", str(fl.FPS), "-fps_mode", "cfr", "-frames:v", str(seconds * fl.FPS), "-c:a", "copy", "-movflags", "+faststart",
          "-fs", str(max_bytes), target.name], root=root, deadline=deadline)
    if film_facts(target, seconds, root=root, deadline=deadline) != samples:
        raise MediaRefused("version_unexpected", step="logo_sound")
    try:
        size, digest = _hash_file(target, max_bytes, deadline)
    except AssemblyHeld:
        raise MediaRefused("version_unexpected", step="size") from None
    return target, size, digest


def moments(a):
    """The three frames shown for one appearance: first and last with the logo fully there, and the middle."""
    start, end = fl.frames(a["start_ms"]), fl.frames(a["end_ms"])
    first, last = start + fl.frames(a["fade_in_ms"]), max(start, end - fl.frames(a["fade_out_ms"]) - 1)
    first = min(first, last)
    return [first, (first + last) // 2, last]


def looks(rows):
    """The frames of the test pictures: three for each appearance, or with more than three appearances the middle one."""
    return [n for a in rows for n in (moments(a) if len(rows) <= 3 else moments(a)[1:2])]


def make_stills(film, logo, seconds, *, root, deadline):
    """([JPEG paths], notes). Notes: cuts inside an appearance (ms), and stills where the logo is hard to see."""
    film_facts(film, seconds, root=root, deadline=deadline)
    inputs, chain = _graph(logo)
    base = [*_MOV_INPUT, "-i", film.name]
    wanted, fine = looks(logo["appearances"]), "5" if len(logo["appearances"]) <= 3 else "9"          # together inside one answer
    paths = []
    for k in range(1, len(wanted) + 1):                         # one pass, one output for each still, so repeats are fine
        chain.append(f"[{'film' if k == 1 else f'rest{k - 1}'}]split=2[take{k}][rest{k}]" if k < len(wanted) else
                     f"[{'film' if k == 1 else f'rest{k - 1}'}]null[take{k}]")
        chain.append(f"[take{k}]select='eq(n,{wanted[k - 1]})',scale=640:360[still{k}]")
        paths.append(Path(root) / f"still-{k}.jpg")
    outs = [x for k, p in enumerate(paths, 1) for x in ("-map", f"[still{k}]", "-map_metadata", "-1", "-frames:v", "1", "-q:v", fine, "-f", "image2",
                                                        "-update", "1", p.name)]
    _run([*base, *inputs, "-filter_complex", ";".join(chain), *outs], root=root, deadline=deadline)
    notes = {"cuts": [], "hard_to_see": []}
    checks = ["[0:v:0]" + f"split={len(logo['appearances']) + 1}[scan]" + "".join(f"[b{i}]" for i in range(1, len(logo["appearances"]) + 1)),
              # every frame goes on with its score: an output with no frame at all is an error in newer FFmpeg releases
              "[scan]select='gte(scene,0)',metadata=print:key=lavfi.scene_score:file=cuts.txt[c0]"]
    maps = ["-map", "[c0]", "-f", "null", "-"]
    for i, a in enumerate(logo["appearances"], 1):
        w, h, x, y = fl.placed(logo, a)
        at = "+".join(f"eq(n,{n})" for n in moments(a))
        checks.append(f"[b{i}]select='{at}',crop={w}:{h}:{x}:{y},signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=light{i}.txt[c{i}]")
        maps += ["-map", f"[c{i}]", "-f", "null", "-"]
    _run([*base, "-filter_complex", ";".join(checks), *maps], root=root, deadline=deadline)
    scores = re.findall(r"pts_time:([0-9.]+)\s+lavfi\.scene_score=([0-9.]+)", (Path(root) / "cuts.txt").read_text())
    if len(scores) != seconds * fl.FPS:                         # never "no cut" only because nothing was read
        raise MediaRefused("media_refused")
    cuts = [round(float(t) * 1000) for t, score in scores if float(score) > CUT]
    for i, a in enumerate(logo["appearances"], 1):
        notes["cuts"] += [{"appearance": i, "at_ms": c} for c in cuts if a["start_ms"] < c < a["end_ms"]][:60 // max(3, len(logo["appearances"]))]
        light = [float(v) for v in re.findall(r"YAVG=([0-9.]+)", (Path(root) / f"light{i}.txt").read_text())]
        for n, v in zip(sorted(set(moments(a))), light):
            if abs((v - 16) * 255 / 219 - logo["light"]) < TOO_ALIKE:
                notes["hard_to_see"].append({"appearance": i, "at_ms": n * 1000 // fl.FPS})
    return paths, notes


def samples_of(path, seconds, shots, *, root, deadline):
    """5.5 (R197): ([(second, JPEG)], FLAC) of a finished video for the content check: a picture in the middle of every second, and
    the first and last picture of every shot, so a shot of any length is seen. Something shorter than a second can still be
    missed between them; Studio says so."""
    film_facts(path, seconds, root=root, deadline=deadline)
    edges, at = set(), 0
    for s in shots:
        edges |= {at * fl.FPS, (at + s) * fl.FPS - 1}
        at += s
    wanted = sorted({n * fl.FPS + fl.FPS // 2 for n in range(seconds)} | {n for n in edges if 0 <= n < seconds * fl.FPS})
    folder = Path(root) / (path.name + "-frames")
    folder.mkdir()
    pick = "+".join(f"eq(n,{n})" for n in wanted)
    _run([*_MOV_INPUT, "-i", path.name, "-map", "0:v:0", "-vf", f"select='{pick}',scale=640:360", "-fps_mode", "passthrough", "-q:v", "4", "-map_metadata", "-1", "-f", "image2", f"{folder.name}/%04d.jpg"],
         root=root, deadline=deadline)
    got = sorted(folder.glob("*.jpg"))
    if len(got) != len(wanted):                                 # never "nothing found" only because a picture is missing
        raise MediaRefused("media_refused")
    return [(n // fl.FPS, p.read_bytes()) for n, p in zip(wanted, got, strict=True)], sound_of(path, root=root, deadline=deadline)


def sound_of(path, *, root, deadline):
    """The whole sound of a finished video as FLAC, for the content check."""
    sound = Path(root) / (path.name + ".flac")
    _run([*_MOV_INPUT, "-i", path.name, "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-map_metadata", "-1", "-c:a", "flac", sound.name], root=root, deadline=deadline)
    return sound.read_bytes()
