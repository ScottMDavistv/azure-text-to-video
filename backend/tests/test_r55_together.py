"""Release 5.5, R243: one MP4 with every language's sound and captions inside."""
import shutil
import subprocess
import time

import pytest

import film_voice as voice
import finishing_media as fm
import finishing_together as one
from test_r54_part3 import make, studio  # noqa: F401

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


def test_a_sound_that_starts_later_or_ends_early_is_refused(tmp_path):
    """The same encoded sound at another time: the data's fingerprint alone would not see it."""
    given = parts(tmp_path, ("en", "fr"))
    made = one.together(given, root=tmp_path, max_bytes=50_000_000, deadline=far())
    ffmpeg("-i", "voice-fr.mp4", "-itsoffset", "0.3", "-i", "voice-fr.mp4", "-map", "0:v", "-map", "1:a", "-c", "copy", "late.mp4", cwd=tmp_path)
    given[1] = ("fr", tmp_path / "late.mp4", given[1][2])
    assert refused(lambda: one.checked(made, given, root=tmp_path, deadline=far())) == ("version_unexpected", "together_times")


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


# ------------------------------------------------------------------ from the price to the download
@pytest.fixture
def switched_on(monkeypatch):
    monkeypatch.setenv("STUDIO_FILM_ONE_FILE", "1")


def _made(st, *codes, **more):
    """A voice-over from the owner's request to the finished version, as Studio's own server sees each answer."""
    from test_r54_part3 import TEXT, ask, keep, run, voiced
    doc = ask(st, "voice", voice=voiced(keep(st, TEXT).json()["script"], *codes) | more)
    seen = st.preview(doc)
    if seen.status_code != 200:
        return seen, None
    assert st.approve(doc, seen.json()).status_code == 202
    return seen, run(st)[1]


def test_one_approval_makes_every_language_and_the_one_file(studio, switched_on):  # noqa: F811
    from test_r54_part2 import vid
    st = studio
    seen, report = _made(st, "en", "fr")
    assert seen.json()["settings"]["voice"]["together"] is True
    assert report["state"] == "ready", report
    got = st.get(f"film-versions/{vid(1)}")
    st.checked("lv-version-read", got)
    names = [f["name"] for f in got.json()["files"]]
    assert "voice-all.mp4" in names and {"voice-en.mp4", "voice-fr.mp4", "captions-en.srt", "captions-fr.vtt"} <= set(names)
    answer = st.get(f"film-versions/{vid(1)}/file/all")
    size = next(f["size_bytes"] for f in got.json()["files"] if f["name"] == "voice-all.mp4")
    assert answer.status_code == 200 and len(answer.content) == size


def test_it_costs_nothing_more_and_what_was_approved_before_stays_as_it_was(studio, monkeypatch):  # noqa: F811
    from test_r54_part2 import vid
    old, report = _made(studio, "en", "fr")
    assert report["state"] == "ready" and "voice-all.mp4" not in [f["name"] for f in studio.get(f"film-versions/{vid(1)}").json()["files"]]
    assert "together" not in old.json()["settings"]["voice"]
    assert studio.get(f"film-versions/{vid(1)}/file/all").status_code == 404
    from test_r54_part3 import TEXT, ask, keep, voiced
    asked = ask(studio, "voice", voice=voiced(keep(studio, TEXT).json()["script"], "en", "fr"))
    monkeypatch.setenv("STUDIO_FILM_ONE_FILE", "1")
    new = studio.preview(asked)
    assert new.json()["maximum_micro"] == old.json()["maximum_micro"] and new.json()["settings_digest"] != old.json()["settings_digest"]


@pytest.mark.parametrize("on", ["", "0", "true", "1"])
@pytest.mark.parametrize("value", [True, False, None, 1, "yes"])
def test_nobody_asks_for_it_the_server_decides(studio, monkeypatch, on, value):  # noqa: F811
    from studio_durable_gateway import versions as gw
    monkeypatch.setenv("STUDIO_FILM_ONE_FILE", on)
    assert _made(studio, "en", together=value)[0].status_code == 422            # also from an old page or without the gateway
    asked = {"script": "a" * 64, "languages": [{"language": "en", "voice": "en-US-JennyNeural"}], "scene_percent": 25, "captions": True}
    assert gw._voice(asked) and not gw._voice(asked | {"together": value})
    made = asked | {"languages": [{"language": "en", "voice": "en-US-JennyNeural", "billed": 5}]}
    assert gw._voice(made, billed=True) and gw._voice(made | {"together": value}, billed=True) is (value is True)


def test_off_is_exactly_as_before(studio, monkeypatch):  # noqa: F811
    from test_r54_part3 import TEXT, ask, keep, voiced
    doc = ask(studio, "voice", voice=voiced(keep(studio, TEXT).json()["script"], "en", "fr"))
    answers = []
    for value in (None, "", "0", "yes"):
        monkeypatch.delenv("STUDIO_FILM_ONE_FILE", raising=False) if value is None else monkeypatch.setenv("STUDIO_FILM_ONE_FILE", value)
        got = studio.preview(doc)
        assert got.status_code == 200 and "together" not in got.text
        answers.append((got.json()["settings_digest"], got.json()["maximum_micro"], got.json()["settings"]))
    assert all(a == answers[0] for a in answers)


def test_a_price_from_before_the_switch_cannot_be_approved_after_it(studio, monkeypatch):  # noqa: F811
    from test_r54_part3 import TEXT, ask, keep, voiced
    doc = ask(studio, "voice", voice=voiced(keep(studio, TEXT).json()["script"], "en"))
    for before, after in (("0", "1"), ("1", "0")):
        monkeypatch.setenv("STUDIO_FILM_ONE_FILE", before)
        seen = studio.preview(doc).json()
        monkeypatch.setenv("STUDIO_FILM_ONE_FILE", after)
        assert studio.approve(doc, seen).status_code == 409


def test_storage_is_held_for_the_one_file_too():
    import film_versions as fv
    base, row = {"seconds": 120, "size_bytes": 60_000_000}, {"language": "en"}
    room = lambda n, **more: fv.output_room("voice", base, {"voice": {"languages": [row] * n, **more}})      # noqa: E731
    assert room(5, together=True) == room(5) + 60_000_000 + 5 * (120 * 20_000 + 2 * 1024 * 1024)


def test_the_address_of_the_file_is_the_only_new_one():
    from studio_durable_gateway import versions as gw
    root = "/projects/2f5544c3-264e-42d4-8efc-89dd73a22f16/film-versions/2f5544c3-264e-42d4-8efc-89dd73a22f17/file"
    assert all(gw.FILE.pattern.fullmatch(root + end) for end in ("", "/en", "/all"))
    assert not any(gw.FILE.pattern.fullmatch(root + end) for end in ("/alle", "/ALL", "/all/", "/all.mp4", "/../all"))


def test_the_gateway_takes_the_servers_own_addition(studio, switched_on):  # noqa: F811
    """What was asked for has no "together"; the answer has. The gateway must see that nothing else differs."""
    from test_r54_part2 import vid
    from test_r54_part3 import TEXT, ask, keep, voiced
    doc = ask(studio, "voice", voice=voiced(keep(studio, TEXT).json()["script"], "en", "fr"))
    seen = studio.preview(doc)
    studio.checked("lv-version-preview", seen, doc)
    sent = {**doc, "version_id": vid(1), **{k: seen.json()[k] for k in ("settings_digest", "maximum_micro", "approve_before")}}
    studio.checked("lv-version", studio.approve(doc, seen.json()), sent)
    other = {**doc, "voice": {**doc["voice"], "scene_percent": doc["voice"]["scene_percent"] + 5}}
    with pytest.raises(Exception):  # noqa: B017
        studio.checked("lv-version-preview", seen, other)
