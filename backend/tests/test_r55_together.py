"""Release 5.5, R243: one MP4 with every language's sound and captions inside."""
import shutil
import subprocess
import time

import pytest

import film_voice as voice
import finishing_media as fm
import finishing_together as one

FIVE = ("en", "fr", "de", "uk", "ja")
WORDS = {"en": "Rock & roll: 3 < 5, <b>not</b> bold", "fr": "Dès l’arrivée, « bonjour »", "de": "Größe zählt", "uk": "Щойно прибувають гості",
         "ja": "魔法は、ここから始まります。", "ar": "مرحبا بالعالم 123", "ko": "안녕하세요"}
pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs FFmpeg")


def far():
    return time.monotonic() + 120


def ffmpeg(*args, cwd):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], cwd=cwd, check=True, stdin=subprocess.DEVNULL)


def parts(root, codes, *, seconds=4, captions=True):
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=s=1280x720:r=24:d={seconds}", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "picture.mp4", cwd=root)
    out = []
    for n, code in enumerate(codes):
        ffmpeg("-i", "picture.mp4", "-f", "lavfi", "-i", f"sine={300 + 90 * n}:r=48000:d={seconds}", "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac",
               "-ac", "1", "-map_metadata", "-1", f"voice-{code}.mp4", cwd=root)
        srt = None
        if captions:
            srt = root / f"captions-{code}.srt"
            srt.write_text(voice.srt([(200, 1500, WORDS[code]), (2000, 3900, WORDS[code] + "\nsecond line")]), encoding="utf-8", newline="\n")
        out.append((code, root / f"voice-{code}.mp4", srt))
    return out


def refused(call):
    with pytest.raises(fm.MediaRefused) as got:
        call()
    return str(got.value), got.value.step


def enabled(path):
    data, out = path.read_bytes(), []
    for a, b in one._inside(data, 0, len(data), b"moov", b"trak"):
        head, kind = next(one._inside(data, a, b, b"tkhd")), next(one._inside(data, a, b, b"mdia", b"hdlr"))
        out.append((data[kind[0] + 8:kind[0] + 12], data[head[0] + 3] & 1))
    return out


@pytest.mark.parametrize("codes", [FIVE, ("en", "ar", "ko"), ("ja",)])
def test_every_language_is_inside_with_its_name_and_no_caption_is_on(tmp_path, codes):
    made = one.together(parts(tmp_path, codes), root=tmp_path, max_bytes=50_000_000, deadline=far())      # checks itself: picture, sound, names, words
    assert made.name == "voice-all.mp4"
    assert enabled(made) == [(b"vide", 1), (b"soun", 1), *[(b"soun", 0)] * (len(codes) - 1), *[(b"sbtl", 0)] * len(codes)]


def test_the_picture_is_stored_once(tmp_path):
    given = parts(tmp_path, FIVE)
    made = one.together(given, root=tmp_path, max_bytes=50_000_000, deadline=far())
    assert made.stat().st_size < sum(p.stat().st_size for _, p, _ in given) / 2


def test_without_captions_there_is_no_caption_track(tmp_path):
    made = one.together(parts(tmp_path, ("en", "fr"), captions=False), root=tmp_path, max_bytes=50_000_000, deadline=far())
    assert [k for k, _ in enabled(made)] == [b"vide", b"soun", b"soun"]


def test_ffmpeg_alone_would_leave_a_caption_on(tmp_path, monkeypatch):
    """The reason for captions_off. If this fails one day, FFmpeg has changed and the step may go."""
    monkeypatch.setattr(one, "captions_off", lambda path: 2)
    assert refused(lambda: one.together(parts(tmp_path, ("en", "fr")), root=tmp_path, max_bytes=50_000_000, deadline=far())) == ("version_unexpected", "together_names")


@pytest.mark.parametrize("change,step", [("order", "together_names"), ("sound", "together_sound"), ("words", "together_captions"), ("picture", "picture")])
def test_a_file_that_is_not_exactly_what_was_approved_is_refused(tmp_path, change, step):
    given = parts(tmp_path, ("en", "fr"))
    made = one.together(given, root=tmp_path, max_bytes=50_000_000, deadline=far())
    if change == "order":
        given.reverse()
    elif change == "sound":
        given[1] = ("fr", given[0][1], given[1][2])
    elif change == "words":
        given[1][2].write_text(voice.srt([(200, 1500, "Autre chose"), (2000, 3900, "Fin")]), encoding="utf-8")
    else:
        ffmpeg("-i", "voice-en.mp4", "-vf", "negate", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "copy", "other.mp4", cwd=tmp_path)
        given[0] = ("en", tmp_path / "other.mp4", given[0][2])
    assert refused(lambda: one.checked(made, given, root=tmp_path, deadline=far())) == ("version_unexpected", step)


def test_a_wrong_list_a_broken_index_and_no_time_are_refused(tmp_path):
    given = parts(tmp_path, ("en", "fr"))
    for wrong in ([], [given[0], given[0]], [("xx", *given[0][1:])]):
        assert refused(lambda wrong=wrong: one.together(wrong, root=tmp_path, max_bytes=50_000_000, deadline=far()))[1] == "together_parts"
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(given[0][1].read_bytes()[:-50])
    assert refused(lambda: one.captions_off(broken))[1] == "together_index"
    assert refused(lambda: one.together(given, root=tmp_path, max_bytes=50_000_000, deadline=time.monotonic() - 1))[0] == "took_too_long"


def test_every_language_that_studio_offers_has_a_name():
    assert set(one.SHOWN) == set(voice.LANGUAGES)
