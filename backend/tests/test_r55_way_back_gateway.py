"""Release 5.5 (R243, R256, R219): what this release writes into the list of versions, for the way back to a gateway of 5.4.4.

The real API, voice job and FFmpeg of 5.5 make a project with old, new and mixed versions; the speech is a stand-in. The branch
``claude/v5.4.4-gateway-way-back`` keeps these very answers and proves that its gateway lists and plays them. If this file changes what
it finds, that branch needs the new answers:

  WAY_BACK_ANSWERS=<folder> python -m pytest backend/tests/test_r55_way_back_gateway.py        writes them, with the films
  WAY_BACK_GATEWAY=<worktree>/gateway  …                                                      also asks that gateway's own reader"""
import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

import film_voice as voice
from test_r54_part2 import show, vid
from test_r54_part3 import TEXT, ask, keep, make, run, studio, voiced  # noqa: F401
from test_r55_one_of_a_finished import wish

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs FFmpeg")
KEEP = os.environ.get("WAY_BACK_ANSWERS")
HD, ONE, TONES, PRICES = "STUDIO_SPEECH_HD_MICRO_PER_MILLION", "STUDIO_FILM_ONE_FILE", "STUDIO_VOICE_TONES", "STUDIO_FILM_PRICES"


def older_reader():
    """The way back's own ``versions.py``, beside this release's."""
    where = os.environ.get("WAY_BACK_GATEWAY")
    if not where:
        return None
    sys.path.insert(0, str(Path(where).parent / "gateway"))
    spec = importlib.util.spec_from_file_location("way_back_versions", Path(where) / "studio_durable_gateway/versions.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_old_new_and_mixed_lists_of_this_release(studio, monkeypatch):  # noqa: F811
    st, answers, older = studio, {}, older_reader()

    def take(name, tail, kind):
        got = st.get(tail)
        assert got.status_code == 200, got.text
        st.checked(kind, got)
        answers[name] = [kind, tail, got.json()]
        if older:
            read = older.read(kind, got.json())
            assert read == ({k: v for k, v in got.json().items() if k in ("versions", "money", "as_of")} if kind == "lv-version-list" else got.json())

    def made(n, doc):
        seen = st.preview(doc)
        assert seen.status_code == 200, seen.text
        assert st.approve(doc, seen.json(), n).status_code == 202
        report = run(st)[1]
        assert report["state"] == "ready", report

    script = keep(st, TEXT).json()["script"]
    made(1, ask(st, "voice", voice=voiced(script, "en", "fr", "ar")))                                       # as 5.4.4 makes it
    image = st.upload().json()["image"]
    take("old", "film-versions", "lv-version-list")
    for k, v in {HD: "22000000", ONE: "1", TONES: "calm,warm,lively", PRICES: "1", "STUDIO_SEGMENT_LIBRARY": "1", "STUDIO_WORK_IDS": "1", "STUDIO_MONEY_APART": "1", "STUDIO_FAL_KEYS": "1"}.items():
        monkeypatch.setenv(k, v)
        st.env[k] = v
    made(2, wish(st, vid(1)))                                                                                # the one file of the first
    spoken = voiced(script, "en", "fr", "ar")
    for r in spoken["languages"]:
        r["voice"] = voice.HD.get(r["language"], (r["voice"],))[0]
    made(3, ask(st, "voice", voice={**spoken, "tone": "calm"}, logo={"image": image, "appearances": [show()]}))
    every = {"source": "en", "lines": [{"shot": 1, "text": {c: TEXT["lines"][0]["text"].get(c, "Ja.") for c in voice.LANGUAGES}}]}
    every_script = keep(st, every).json()["script"]
    made(4, ask(st, "voice", voice=voiced(every_script, *voice.LANGUAGES)))
    st.env[HD] = "15000000"                                                                                  # one that is not made, for a reason
    doc = ask(st, "voice", voice={**spoken, "captions": False})
    assert st.approve(doc, st.preview(doc).json(), 5).status_code == 202 and run(st)[1]["state"] == "failed"

    take("mixed", "film-versions", "lv-version-list")
    take("services", "film-services", "lv-services")
    for n in range(1, 6):
        take(f"version {n}", f"film-versions/{vid(n)}", "lv-version-read")
    for n in (1, 3, 4):
        take(f"captions {n}", f"film-versions/{vid(n)}/captions", "lv-version-captions")
    # a plain voice-over, asked for by the earlier page: with this release's other switches on, and the one file off or on
    plain = ask(st, "voice", voice=voiced(script, "en", "fr"))
    for name, on in (("one file off", "0"), ("one file on", "1")):
        monkeypatch.setenv(ONE, on)
        seen = st.preview(plain).json()
        assert ("together" in seen["settings"]["voice"]) is (on == "1")
        answers["asked, " + name] = ["lv-version-preview", plain, seen]
        if older:
            assert older.payload_ok("lv-version-preview", plain)
            try:
                older.receipt("lv-version-preview", json.loads(json.dumps(seen)), plain)
                taken = True
            except ValueError:
                taken = False
            assert taken is (on == "0")                                                                      # so the API's switch goes off before Studio goes back
    of = {v["version_id"]: v for v in answers["mixed"][2]["versions"]}
    assert set(answers["mixed"][2]) >= {"hd_voices", "tones", "one_file", "prices", "segments", "work", "amounts", "keys"} and of[vid(2)]["kind"] == "one" and len(of[vid(4)]["files"]) == 34
    three = of[vid(3)]["settings"]
    assert three["voice"]["together"] is True and three["voice"]["tone"] == "calm" and "speech_hd" in three["units"] and "logo" in three
    for n, c in ((1, "fr"), (2, "all"), (3, "all"), (3, "en"), (4, "all"), (4, "ko")):
        film = st.get(f"film-versions/{vid(n)}/file/{c}")
        assert film.status_code == 200 and film.content[4:8] == b"ftyp"
        if KEEP:
            Path(KEEP, f"{n}-{c}.mp4").write_bytes(film.content)
        answers[f"file {n} {c}"] = ["lv-version-file", f"film-versions/{vid(n)}/file/{c}", len(film.content)]
    if KEEP:
        Path(KEEP, "r55-versions.json").write_text(json.dumps(answers, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
