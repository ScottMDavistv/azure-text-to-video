"""LV-05: actual local ffmpeg, no network, upload, credentials or Fal."""
from array import array
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import file_digest
from pathlib import Path
import os
import shutil
import subprocess
import sys
from uuid import UUID

import pytest

from long_video_assembly import AssemblyHeld, StagedShot, assemble
from long_video_plan import QuoteLimits, make_quote
from long_video_publication_proof import CompletedShot, bind_assembly


def quote(n=3, seconds=5):
    return make_quote({"shots": [{"prompt": "offline fixture", "duration_s": seconds}] * n},
                      project_id=str(UUID(int=1)), owner_id=str(UUID(int=2)),
                      limits=QuoteLimits(120, 12, 1, 1200), now=datetime.now(timezone.utc))


def run(*args):
    return subprocess.run(["/usr/bin/ffmpeg", "-v", "error", "-xerror", "-nostdin", *map(str, args)],
                          stdin=subprocess.DEVNULL, check=True, capture_output=True, timeout=45).stdout


def staged(q, i, path):
    with path.open("rb") as f:
        digest = file_digest(f, "sha256").hexdigest()
    return StagedShot(q.quote_id, q.quote_digest, i, path, path.stat().st_size, digest)


def local(q, shots, **kw):
    return assemble(q, shots, **{"max_input_bytes": 25_000_000, "max_output_bytes": 30_000_000,
                                "timeout_s": 90, **kw})


@pytest.fixture
def plan_inputs(tmp_path):
    if not all(shutil.which(t, path="/usr/bin") for t in ("ffmpeg", "ffprobe")):
        pytest.skip("requires local ffmpeg and ffprobe")
    q = quote()
    shots = []
    for i, (color, size, fps, hz) in enumerate((("red", "320x180", 24, 330),
                                                ("green", "320x240", 30, None),
                                                ("blue", "640x360", 20, 550)), 1):
        name = tmp_path / f"input-{i}.mp4"
        args = ["-f", "lavfi", "-i", f"color=c={color}:s={size}:r={fps}:d=5"]
        if hz:
            args += ["-f", "lavfi", "-i", f"sine=frequency={hz}:sample_rate=22050:duration=5", "-c:a", "aac"]
        run(*args, "-c:v", "libx264", "-threads:v", "1", "-pix_fmt", "yuv420p", "-t", 5, name)
        shots.append(staged(q, i, name))
    return q, tuple(shots)


def verify_order_and_audio(path):
    pixels = run("-i", path, "-map", "0:v", "-vf", "crop=12:12:634:354,scale=1:1,format=rgb24",
                 "-f", "rawvideo", "-")
    assert len(pixels) == 15 * 24 * 3
    for i in range(15 * 24):
        r, g, b = pixels[3 * i:3 * i + 3]
        assert (r > 220 and g < 15 and b < 15) if i < 120 else (
            g > 105 and r < 15 and b < 15) if i < 240 else (b > 220 and r < 15 and g < 15)
    audio = array("h")
    audio.frombytes(run("-i", path, "-map", "0:a", "-ac", 1, "-ar", 48000, "-f", "s16le", "-"))
    if sys.byteorder != "little":
        audio.byteswap()
    assert abs(len(audio) - 15 * 48000) < 2000
    for i, hz in enumerate((330, None, 550)):
        for t in (0.1, 2.5, 4.7):
            k = int((5 * i + t) * 48000)
            sample = audio[k:k + 9600]
            if hz is None:
                assert max(map(abs, sample)) < 8
            else:
                cycles = sum(a <= 0 < b for a, b in zip(sample, sample[1:]))
                assert abs(cycles * 5 - hz) <= 10


def test_lv05_order_audio_pad_and_exact_digest(plan_inputs):
    q, inputs = plan_inputs
    with local(q, inputs) as result:
        assert result.duration_s == 15 and result.size_bytes == result.path.stat().st_size
        assert result.path.is_file() and result.quote_digest == q.quote_digest
        with result.path.open("rb") as f:
            assert result.sha256 == file_digest(f, "sha256").hexdigest()
        assert result.ordered_bytes == tuple((x.position, x.size_bytes, x.sha256) for x in inputs)
        attempts = tuple(str(UUID(int=100 + x.position)) for x in inputs)
        prefix = f"long-videos/{q.project_id}/{q.quote_id}"
        receipts = tuple(
            CompletedShot(q.quote_id, q.quote_digest, q.project_id, q.owner_id, x.position,
                          attempt, "completed", f"{prefix}/shots/{x.position:03d}/{attempt}.mp4",
                          '"local-fixture-version"', x.size_bytes, x.sha256)
            for x, attempt in zip(inputs, attempts, strict=True)
        )
        candidate = bind_assembly(q, attempts, receipts, result,
                                  max_input_bytes=25_000_000, max_output_bytes=30_000_000)
        assert (candidate.blob_key, candidate.sha256, candidate.size_bytes) == (
            f"{prefix}/final.mp4", result.sha256, result.size_bytes)
        verify_order_and_audio(result.path)
    assert not result.path.exists() and not result.path.parent.exists()
    with local(q, inputs) as repeated:
        assert (repeated.sha256, repeated.size_bytes) == (result.sha256, result.size_bytes)


@pytest.mark.parametrize("kind", ["missing", "out_of_order", "foreign_quote", "tampered", "missing_file",
                                "symlink", "size", "total_cap", "bad_policy"])
def test_lv05_holds_before_media_processing(tmp_path, monkeypatch, kind):
    q = quote(n=1)
    path = tmp_path / "x.mp4"
    path.write_bytes(b"locally staged fake")
    shot = staged(q, 1, path)
    options = {}
    if kind == "out_of_order":
        shot = replace(shot, position=2)
    elif kind == "foreign_quote":
        shot = replace(shot, quote_id=str(UUID(int=10)))
    elif kind == "tampered":
        path.write_bytes(b"x" * shot.size_bytes)
    elif kind == "missing_file":
        path.unlink()
    elif kind == "symlink":
        other = tmp_path / "link"
        other.symlink_to(path)
        shot = replace(shot, path=other)
    elif kind == "size":
        shot = replace(shot, size_bytes=shot.size_bytes + 1)
    elif kind == "total_cap":
        options["max_input_bytes"] = 1
    elif kind == "bad_policy":
        options["timeout_s"] = True
    monkeypatch.setattr("long_video_assembly.subprocess.run", lambda *a, **k: pytest.fail("must not decode"))
    with pytest.raises(AssemblyHeld):
        with local(q, () if kind == "missing" else (shot,), **options):
            pytest.fail("not publishable")


def test_quote_duration_cannot_be_changed_with_valid_media(plan_inputs):
    _, inputs = plan_inputs
    different = quote(seconds=10)
    relabeled = tuple(replace(r, quote_id=different.quote_id, quote_digest=different.quote_digest) for r in inputs)
    with pytest.raises(AssemblyHeld, match="assembly_shot_duration_mismatch"):
        with local(different, relabeled):
            pytest.fail("not publishable")


def test_too_small_output_cap_never_returns_a_file(plan_inputs):
    q, inputs = plan_inputs
    with pytest.raises(AssemblyHeld, match="assembly_(output_exceeds_cap|media_rejected|output_unverified)"):
        with local(q, inputs, max_output_bytes=512):
            pytest.fail("truncated media is not publishable")


def test_publisher_failure_still_cleans_private_workdir(plan_inputs):
    q, inputs = plan_inputs
    with pytest.raises(RuntimeError, match="publisher unavailable"):
        with local(q, inputs) as result:
            out = result.path
            raise RuntimeError("publisher unavailable")
    assert not out.exists()


def test_lv05_sixty_second_saved_fixture():
    fixture = os.environ.get("LV05_FIXTURES")
    if not fixture:
        pytest.skip("provide a local directory of six verified 10 s synthetic MP4s")
    q = quote(n=6, seconds=10)
    inputs = tuple(staged(q, i, Path(fixture) / f"fixture-{i:02d}.mp4") for i in range(1, 7))
    with local(q, inputs, timeout_s=135) as result:
        assert result.duration_s == 60
        with result.path.open("rb") as f:
            assert result.sha256 == file_digest(f, "sha256").hexdigest()
        # Verify all 1,440 frames keep the frozen shot ordering, not just
        # the container duration. Compare safely away from our fixture labels.
        colors = tuple(bytes.fromhex(c) for c in ("2354aa", "a53430", "11805c", "6d3690", "924617", "1d667a"))
        pixels = run("-i", result.path, "-map", "0:v", "-vf", "crop=12:12:4:4,scale=1:1,format=rgb24",
                     "-f", "rawvideo", "-")
        assert len(pixels) == 60 * 24 * 3
        for frame in range(60 * 24):
            rgb = pixels[3 * frame:3 * frame + 3]
            assert all(abs(a - b) < 14 for a, b in zip(rgb, colors[frame // 240]))
        pcm = array("h")
        pcm.frombytes(run("-i", result.path, "-map", "0:a", "-ac", 1, "-ar", 48000, "-f", "s16le", "-"))
        if sys.byteorder != "little":
            pcm.byteswap()
        for i, hz in enumerate((330, 440, None, 550, 660, 770)):
            for offset in (0.1, 4.9, 9.725):
                k = int((i * 10 + offset) * 48000)
                sample = pcm[k:k + 9600]
                if hz is None:
                    assert max(map(abs, sample)) < 8
                else:
                    cycles = sum(a <= 0 < b for a, b in zip(sample, sample[1:]))
                    assert abs(cycles * 5 - hz) <= 10


# ------------------------------------------------------------------ 5.4: each clip's own timing, never only the total
def _colour_clip(tmp_path, q, i, *source, name=None):
    path = tmp_path / f"{name or 'timing'}-{i}.mp4"
    run(*source, "-c:v", "libx264", "-threads:v", "1", "-pix_fmt", "yuv420p", "-fps_mode", "vfr", path)
    return staged(q, i, path)


def _plain(colour, seconds, fps=24):
    return ("-f", "lavfi", "-i", f"color=c={colour}:s=320x180:r={fps}:d={seconds}",
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}")


@pytest.mark.parametrize("kind", ["hole", "late start", "early end", "one picture"])
def test_a_clip_with_a_hole_in_its_pictures_is_refused_though_its_header_and_the_total_look_right(tmp_path, kind):
    q = quote()
    video = "color=c=green:s=320x180:r=24:d=5"
    sound = ("-f", "lavfi", "-i", "sine=duration=5")
    odd = {"hole": ("-f", "lavfi", "-i", video, *sound, "-vf", "select='not(between(t,1,3))'"),
           "late start": ("-f", "lavfi", "-i", video, *sound, "-vf", "select='gte(t,1)'"),
           "early end": ("-f", "lavfi", "-i", video, *sound, "-vf", "select='lt(t,3)+gte(t,4.95)'"),
           "one picture": ("-f", "lavfi", "-i", video, *sound, "-vf", "select='eq(n,0)+eq(n,119)'")}[kind]
    shots = (_colour_clip(tmp_path, q, 1, *_plain("red", 5)), _colour_clip(tmp_path, q, 2, *odd), _colour_clip(tmp_path, q, 3, *_plain("blue", 5)))
    with pytest.raises(AssemblyHeld, match="assembly_shot_(timing|duration)_mismatch"):
        with local(q, shots):
            pytest.fail("joined")


def test_short_and_long_clips_never_move_the_next_clips_first_picture_or_sound(tmp_path):
    q = quote(4)
    shots = (_colour_clip(tmp_path, q, 1, *_plain("red", "4.92")), _colour_clip(tmp_path, q, 2, *_plain("green", "5.08", 30)),
             _colour_clip(tmp_path, q, 3, *_plain("blue", "4.92", 25)), _colour_clip(tmp_path, q, 4, *_plain("red", 5)))
    with local(q, shots) as out:
        px = run("-i", out.path, "-map", "0:v", "-vf", "crop=12:12:634:354,scale=1:1,format=rgb24", "-f", "rawvideo", "-")
        assert len(px) == 20 * 24 * 3
        seen = ["rgb"[max(range(3), key=lambda c: px[3 * i + c])] for i in range(480)]          # noqa: B023
        assert "".join(seen) == "r" * 120 + "g" * 120 + "b" * 120 + "r" * 120
        audio = array("h")
        audio.frombytes(run("-i", out.path, "-map", "0:a", "-ac", 1, "-ar", 48000, "-f", "s16le", "-"))
        if sys.byteorder != "little":
            audio.byteswap()
        loud = lambda t: max(map(abs, audio[int(t * 48000):int(t * 48000) + 480]))                # noqa: E731
        assert loud(4.96) < loud(4.5) / 4 and all(loud(t) > 1000 for t in (4.8, 5.02, 9.9, 10.02, 14.8, 15.02, 19.9))
