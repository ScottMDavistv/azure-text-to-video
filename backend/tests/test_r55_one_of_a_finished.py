"""Release 5.5, R243: the one file for a voice-over that was finished before, and the checks before speech is paid."""
import json
import shutil
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "gateway"))

import film_version_routes as fvr
import film_versions as fv
import film_voice as voice
from studio_durable_gateway import versions as gwv
from test_r54_part2 import OTHER_H, vid
from test_r54_part3 import TEXT, ask, keep, make, run, studio, voiced  # noqa: F401

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs FFmpeg")
SWITCH = "STUDIO_FILM_ONE_FILE"


def finished(st, *codes, captions=True):
    """A voice-over from before the switch."""
    doc = ask(st, "voice", voice=voiced(keep(st, TEXT).json()["script"], *codes, captions=captions))
    assert st.approve(doc, st.preview(doc).json()).status_code == 202
    assert run(st)[1]["state"] == "ready"
    return vid(1)


def wish(st, source, **over):
    return {**ask(st, "one"), "from": source, **over}


def code(answer):
    body = answer.json()
    return answer.status_code, (body.get("detail") or body).get("code")


@pytest.mark.parametrize("captions", [True, False])
def test_a_finished_voice_over_gets_its_one_file_without_any_service(studio, monkeypatch, captions):  # noqa: F811
    st = studio
    source, posts, money, paid = finished(st, "en", "fr", "ar", captions=captions), st.s.fal.posts, st.s.money(), len(st.azure.calls)
    assert "one_file" not in st.get("film-versions").json()
    monkeypatch.setenv(SWITCH, "1")
    listed = st.get("film-versions")
    st.checked("lv-version-list", listed)
    assert listed.json()["one_file"] is True
    doc = wish(st, source)
    seen = st.preview(doc)
    st.checked("lv-version-preview", seen, doc)
    assert seen.json()["maximum_micro"] == 2 * 100_000 and set(seen.json()["settings"]) == {"one"}        # two runs of computing, nothing else
    got = st.approve(doc, seen.json(), 2)
    st.checked("lv-version", got, {**doc, "version_id": vid(2), **{k: seen.json()[k] for k in ("settings_digest", "maximum_micro", "approve_before")}})
    exit_code, report = st.run(services=lambda meter: pytest.fail("no service may be opened"))
    assert (exit_code, report["state"], report["kind"]) == (0, "ready", "one"), report
    assert len(st.azure.calls) == paid and st.s.fal.posts == posts and st.s.money() == money
    v = st.get(f"film-versions/{vid(2)}")
    st.checked("lv-version-read", v)
    assert [f["name"] for f in v.json()["files"]] == ["voice-all.mp4"]
    film = st.get(f"film-versions/{vid(2)}/file/all")
    assert film.status_code == 200 and film.content.count(b"sbtl") == (3 if captions else 0)
    assert st.get(f"film-versions/{vid(2)}/file/all", headers=OTHER_H).status_code in (403, 404)
    assert st.get(f"film-versions/{vid(1)}/file/en").status_code == 200 and st.get(f"film-versions/{vid(2)}/file/en").status_code == 404
    assert code(st.preview(doc)) == (422, "one_file_there")
    assert st.approve(doc, seen.json(), 2).json()["state"] == "ready"                                      # a repeated approval makes no second one
    assert code(st.preview(wish(st, vid(2)))) == (404, "version_missing")                                  # not of itself


def test_off_it_is_the_request_that_nobody_knows(studio):  # noqa: F811
    source = finished(studio, "en", "fr")
    assert code(studio.preview(wish(studio, source))) == (422, "invalid_request")


def test_only_a_finished_voice_over_of_this_video_and_owner(studio, monkeypatch):  # noqa: F811
    st = studio
    source = finished(st, "en", "fr")
    monkeypatch.setenv(SWITCH, "1")
    assert code(st.preview(wish(st, str(uuid.uuid4())))) == (404, "version_missing")
    assert code(st.preview(wish(st, source, quote_id=str(uuid.uuid4())))) == (404, "version_missing")
    assert st.preview(wish(st, source), headers=OTHER_H).status_code in (403, 404)
    for odd in (None, 5, "x", source.upper()[:-1], [source]):
        assert st.preview(wish(st, odd)).status_code in (404, 422) and not gwv.payload_ok("lv-version-preview", wish(st, odd))
    both = wish(st, source, voice=voiced("0" * 64, "en"))
    assert code(st.preview(both)) == (422, "invalid_request") and not gwv.payload_ok("lv-version-preview", both)
    plain = {**ask(st, "voice", voice=voiced("0" * 64, "en")), "from": source}
    assert code(st.preview(plain)) == (422, "invalid_request") and not gwv.payload_ok("lv-version-preview", plain)
    new = ask(st, "voice", voice=voiced(keep(st, TEXT).json()["script"], "en", "fr"))                        # made with the switch: it has its file
    assert st.approve(new, st.preview(new).json(), 3).status_code == 202 and run(st)[1]["state"] == "ready"
    assert code(st.preview(wish(st, vid(3)))) == (422, "one_file_there")


@pytest.mark.parametrize("harm", ["changed", "gone", "other", "row"])
def test_a_missing_or_changed_file_ends_it_and_nothing_is_spoken_instead(studio, monkeypatch, harm):  # noqa: F811
    st = studio
    source = finished(st, "en", "fr")
    monkeypatch.setenv(SWITCH, "1")
    doc = wish(st, source)
    assert st.approve(doc, st.preview(doc).json(), 2).status_code == 202
    paid, real = len(st.azure.calls), st.outputs.get_blob_client
    row = st.table.rows[(fv.PARTITION, "version:" + source)] if hasattr(st.table, "rows") else None
    if harm == "row":
        if row is None:
            pytest.skip("the table stand-in keeps its rows another way")
        stored = json.loads(row["doc"])
        stored["receipt"]["files"] = [f for f in stored["receipt"]["files"] if f["name"] != "voice-fr.mp4"]
        row["doc"] = fv.canonical(stored)
    else:
        from azure.core.exceptions import ResourceModifiedError, ResourceNotFoundError

        class Harmed:
            def __init__(self, blob):
                self.blob = blob

            def __getattr__(self, name):
                return getattr(self.blob, name)

            def download_blob(self, **kw):
                if harm != "other":
                    raise (ResourceNotFoundError if harm == "gone" else ResourceModifiedError)("x")
                data = self.blob.download_blob(**kw).readall()
                return type("D", (), {"readall": staticmethod(lambda: bytes(len(data)))})()
        monkeypatch.setattr(st.outputs, "get_blob_client", lambda key: Harmed(real(key)) if key.endswith("voice-fr.mp4") else real(key))
    report = run(st)[1]
    assert (report["state"], report["reason"]) == ("failed", "film_changed") and len(st.azure.calls) == paid


def test_a_plan_that_cannot_work_is_refused_before_anything_is_spoken(studio, monkeypatch):  # noqa: F811
    st = studio
    monkeypatch.setenv(SWITCH, "1")
    doc = ask(st, "voice", voice=voiced(keep(st, TEXT).json()["script"], "en", "fr"))
    good = st.preview(doc).json()
    for where, name, value, why in ((fv, "MAX_ONE", 1000, "one_file_too_large"), (fv, "JOB_DISK", 1000, "not_enough_disk"), (fvr, "ONE_RUN", 1, "too_much_for_one_run")):
        with monkeypatch.context() as m:
            m.setattr(where, name, value)
            assert code(st.preview(doc)) == (422, why) and why in gwv.REASONS
            assert code(st.approve(doc, good)) == (422, why)
            m.delenv(SWITCH)
            assert st.preview(doc).status_code == 200                                                       # off: as in 5.4.4
    with monkeypatch.context() as m:
        m.setenv("STUDIO_FINISHING_STORAGE_BYTES", "1000000")
        assert code(st.preview(doc)) == (422, "storage_full")
        m.delenv(SWITCH)
        assert st.preview(doc).status_code == 200
    assert "speech" not in st.azure and len(st.queue.messages if hasattr(st.queue, "messages") else []) == 0


def test_the_goal_film_fits_into_one_run():
    """Twelve shots, 80 seconds, one sentence or two each, five languages and a logo."""
    text = "Define each scene, choose its length, and add images to guide the result."
    script = {"lines": [{"shot": n, "text": dict.fromkeys(("en", "fr", "de", "uk", "ja"), text if n else text) | {"ja": text[:36]}} for n in range(1, 13)]}
    assert voice.run_seconds(script, ("en", "fr", "de", "uk", "ja"), 80, True) < 600
    script["source"] = "en"
    plain, calm = voice.run_seconds(script, ("en", "uk"), 80, False), voice.run_seconds(script, ("en", "uk"), 80, False, longer=lambda c: 1.2)
    assert plain < calm and voice.run_seconds(script, ("en", "uk"), 80, False, safety=True) >= plain + 5          # a slower tone and the check before the first word count too
