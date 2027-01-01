"""5.5 (R256): the high-definition voices, sentence by sentence. Synthetic services only; nothing is paid."""
import pytest

import film_versions as fv
import film_voice as voice
import finishing_services as fs
from test_r54_part3 import make, studio  # noqa: F401
from test_r54_part2 import vid
from test_r54_part3 import TEXT, Azure, ask, keep, refused, run, voiced
from studio_durable_gateway import versions as gw              # the tests above put the gateway on the path

NAME = "STUDIO_SPEECH_HD_MICRO_PER_MILLION"
AVA = "en-US-Ava:DragonHDLatestNeural"


@pytest.fixture
def hd(studio, monkeypatch):  # noqa: F811
    """The same price for the API and the job, as the install sets it."""
    monkeypatch.setenv(NAME, "22000000")
    monkeypatch.setitem(studio.env, NAME, "22000000")


def wanted(st, *pairs, captions=True):
    return ask(st, "voice", voice=voiced(keep(st, TEXT).json()["script"], captions=captions) | {"languages": [{"language": c, "voice": v} for c, v in pairs]})


def test_the_list_has_a_female_and_a_male_voice_of_the_same_language():
    assert set(voice.HD) == {"en", "fr", "de", "it", "ja", "zh", "ko", "es"}            # not uk, sv, ar: they keep today's
    for code, names in voice.HD.items():
        assert len(set(names)) == 2 and all(n.split("-")[0] == code and voice.known_voice(code, n) and voice.unit(n) == "speech_hd" for n in names)
        assert gw._hd({code: list(names)})
    for code, (_, names) in voice.LANGUAGES.items():
        assert all(voice.known_voice(code, n) and voice.unit(n) == "speech" for n in names)
    for bad in ("en-US-Ava:DragonHDOmniLatestNeural", "en-US-Ava", "fr-FR-Remy:DragonHDLatestNeural", "", None, 5, ["x"]):
        assert not voice.known_voice("en", bad)


@pytest.mark.parametrize("value", [None, "", "0", "x", "-1", "22.0"])
def test_without_a_price_everything_is_exactly_as_before(studio, monkeypatch, value):  # noqa: F811
    doc = ask(studio, "voice", voice=voiced(keep(studio, TEXT).json()["script"], "en", "fr"))
    before, listed = studio.preview(doc).json(), set(studio.get("film-versions").json())
    monkeypatch.delenv(NAME, raising=False) if value is None else monkeypatch.setenv(NAME, value)
    after = studio.preview(doc).json()
    assert [after[k] for k in ("settings", "settings_digest", "maximum_micro")] == [before[k] for k in ("settings", "settings_digest", "maximum_micro")]
    assert set(after["settings"]["units"]) == {"speech"} and set(studio.get("film-versions").json()) == listed == {"versions", "money", "as_of"}
    got = studio.preview(wanted(studio, ("en", AVA)))
    assert got.status_code in (409, 422) and "services_off" in got.text                 # nobody gets them without their price


def test_from_the_list_to_the_finished_film_through_the_gateways_own_checks(studio, hd, monkeypatch):  # noqa: F811
    monkeypatch.setenv("STUDIO_FILM_ONE_FILE", "1")                                       # both new parts together
    offered = studio.checked("lv-version-list", studio.get("film-versions"))["hd_voices"]
    assert offered == {c: list(v) for c, v in voice.HD.items()}
    jenny = voice.LANGUAGES["ar"][1][1]
    doc = wanted(studio, ("en", offered["en"][0]), ("fr", offered["fr"][1]), ("ar", jenny))
    seen = studio.preview(doc)
    studio.checked("lv-version-preview", seen, doc)
    units = seen.json()["settings"]["units"]
    each = {r["language"]: r["billed"] for r in seen.json()["settings"]["voice"]["languages"]}
    assert units == {"speech": each["ar"], "speech_hd": each["en"] + each["fr"]}
    full = {**doc, "version_id": vid(1), **{k: seen.json()[k] for k in ("settings_digest", "maximum_micro", "approve_before")}}
    got = studio.approve(doc, seen.json())
    assert got.status_code == 202
    studio.checked("lv-version", got, full)
    report = run(studio)[1]
    assert report["state"] == "ready", report
    said = [body.decode() for kind, _, _, body in studio.azure.paid if kind == "speech"]
    assert sum(offered["en"][0] in b for b in said) == 2 and sum(offered["fr"][1] in b for b in said) == 2 and sum(jenny in b for b in said) == 2      # one request a sentence
    done = studio.checked("lv-version-read", studio.get(f"film-versions/{vid(1)}"))
    assert "voice-all.mp4" in [f["name"] for f in done["files"]] and done["settings"]["voice"]["languages"][0]["voice"] == AVA


def test_the_price_is_the_high_definition_one(studio, hd):  # noqa: F811
    import os
    limits = fv.Limits(os.environ)
    spoken = {"languages": [{"voice": AVA, "billed": 1_000_000}, {"voice": "fr-FR-DeniseNeural", "billed": 1_000_000}]}
    price = limits.one_run({"units": voice.units(spoken), "services": limits.services}) - limits.run
    assert price == 22_000_000 + limits.rates["speech"]


def test_open_work_of_another_price_is_refused_and_not_paid(studio, monkeypatch):  # noqa: F811
    doc = ask(studio, "voice", voice=voiced(keep(studio, TEXT).json()["script"], "en"))
    seen = studio.preview(doc).json()
    monkeypatch.setenv(NAME, "22000000")
    assert studio.approve(doc, seen).status_code == 409 and not studio.azure.paid


@pytest.mark.parametrize("value", [None, "15000000"])
def test_a_job_with_another_price_speaks_nothing(studio, monkeypatch, value):  # noqa: F811
    monkeypatch.setenv(NAME, "22000000")
    if value:
        monkeypatch.setitem(studio.env, NAME, value)
    doc = wanted(studio, ("en", AVA))
    assert studio.approve(doc, studio.preview(doc).json()).status_code == 202
    report = run(studio)[1]
    assert report["state"] == "failed" and report["reason"] in ("services_off", "services_changed") and not studio.azure.paid


def test_each_price_has_its_own_room_in_the_meter():
    a = Azure()
    s = a.services(fs.Meter(speech=100))
    assert refused(s.speak, "Hi", "en", AVA)[0] == "over_the_approved_amount" and not a.paid
    s = a.services(fs.Meter(speech_hd=2))
    s.speak("Hi", "en", AVA)
    assert refused(s.speak, "Hi", "en", AVA)[0] == "over_the_approved_amount" and len(a.paid) == 1
    assert refused(s.speak, "Hi", "fr", AVA)[0] == "speech_refused" and len(a.paid) == 1


@pytest.mark.parametrize("bad", [[], {"xx": [AVA, AVA]}, {"en": [AVA]}, {"en": ["en-US-JennyNeural", AVA]}, {"en": [AVA, 5]}, {"en": None}])
def test_the_gateway_takes_no_odd_list(bad):
    assert not gw._hd(bad)
