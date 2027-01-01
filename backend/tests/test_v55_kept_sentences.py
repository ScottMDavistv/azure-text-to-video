"""5.5 (R242, V9 HIGH 1, offline): a voice-over that is started again never pays again for a finished sentence.

The real routes, the real job and the real meter; only Azure's three services and its storage are stand-ins."""
import threading
from datetime import timedelta

import pytest
from azure.core.exceptions import ServiceResponseError

import film_versions as fv
import film_voice as voice
import finishing_job_main as job
import finishing_kept as fk
import finishing_media as fm
import finishing_services as fs
from test_r54_part2 import PROJECT, budget, vid
from test_r54_part3 import SERVICES, Azure, ask, keep, make, run, script, studio, tone, voiced  # noqa: F401

THREE = script((1, {"en": "Hello and welcome. We are glad."}), (2, {"en": "This is the end."}))
WORDS = ["Hello and welcome.", "We are glad.", "This is the end."]


class Killed(BaseException):
    """Azure ends the program: nothing after this line runs."""


def spoken(st):
    return [next(w for w in WORDS if w in c[3].decode()) for c in st.azure.calls if c[0] == "speech"]


def files(st, end=""):
    return [k for k in st.outputs.objects if "/spoken/" in k and k.endswith(end)]


@pytest.fixture
def shop(studio, monkeypatch):  # noqa: F811
    monkeypatch.setenv("STUDIO_KEEP_SENTENCES", "1")
    return studio


def approved(st, n=1, doc=THREE, **more):
    asked = ask(st, "voice", voice={**voiced(keep(st, doc).json()["script"], "en"), **more})
    seen = st.preview(asked).json()
    assert st.approve(asked, seen, n).status_code == 202
    return seen


def ready(st, n=1):
    return st.get(f"film-versions/{vid(n)}").json()


def later(st):
    st.s.clock.t += timedelta(minutes=20)


def test_a_lost_answer_is_the_only_sentence_that_is_asked_for_again(shop):
    st = shop
    seen = approved(st)
    st.azure.fail = [0, TimeoutError()]
    assert run(st)[1]["state"] == "approved" and spoken(st) == WORDS[:2]
    later(st)
    assert run(st)[1]["state"] == "ready"
    assert spoken(st) == [WORDS[0], WORDS[1], WORDS[1], WORDS[2]]
    assert len(files(st, ".pcm")) == 3 and len(files(st, ".asked-1")) == 3 and len(files(st, ".asked-2")) == 1
    assert budget(fv.Store(st.table), PROJECT)["spent"] <= seen["maximum_micro"]


def test_a_run_killed_after_an_accepted_sentence_does_not_pay_for_it_again(shop, monkeypatch):
    st, real = shop, fk.Kept._write

    def dies(me, key, data, kind):
        out = real(me, key, data, kind)
        if key.endswith(".pcm"):
            raise Killed
        return out
    approved(st)
    with monkeypatch.context() as m:
        m.setattr(fk.Kept, "_write", dies)
        with pytest.raises(Killed):
            run(st)
    later(st)
    later(st)
    assert run(st)[1]["state"] == "ready" and spoken(st) == WORDS


def test_a_run_killed_before_its_answer_was_saved_repeats_that_one_sentence(shop, monkeypatch):
    st, real = shop, fk.Kept._write

    def dies(me, key, data, kind):
        if key.endswith(".pcm") and len(files(st, ".pcm")) == 1:
            raise Killed
        return real(me, key, data, kind)
    approved(st)
    with monkeypatch.context() as m:
        m.setattr(fk.Kept, "_write", dies)
        with pytest.raises(Killed):
            run(st)
    later(st)
    later(st)
    assert run(st)[1]["state"] == "ready" and spoken(st) == [WORDS[0], WORDS[1], WORDS[1], WORDS[2]]


def test_an_uncertain_note_means_nothing_is_asked_for(shop, monkeypatch):
    st = shop
    approved(st)
    with monkeypatch.context() as m:
        from hosted_lv_fakes import MemBlob
        real = MemBlob.upload_blob

        def upload(me, data, **k):
            if ".asked-" in me.name:
                raise ServiceResponseError("synthetic")
            return real(me, data, **k)
        m.setattr(MemBlob, "upload_blob", upload)
        assert run(st)[1]["state"] == "approved" and not spoken(st)
    later(st)
    assert run(st)[1]["state"] == "ready" and spoken(st) == WORDS


def kept(st, services, *, hold=lambda: None, version=None):
    version = version or fv.Store(st.table).get(vid(1))
    return fk.Kept(services, st.outputs, version, hold=hold, again=job.TryAgain, uncertain=job.WriteUncertain)


def test_two_starts_at_once_never_pay_for_more_than_one_extra_call(shop):
    st = shop
    approved(st)
    paid, lock, go = [], threading.Lock(), threading.Barrier(8)

    class Service:
        def speak(self, words, *_):
            with lock:
                paid.append(words)
            return tone(0.3)

    def start():
        me = kept(st, Service())
        go.wait()
        try:
            me.speak(WORDS[0], "en", voice.LANGUAGES["en"][1][0])
        except (fm.MediaRefused, job.TryAgain):
            pass
    threads = [threading.Thread(target=start) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert 1 <= len(paid) <= fk.MAX_ASKED and len(files(st, ".pcm")) == 1
    # the whole job: while one run holds the version, another start speaks nothing
    store = fv.Store(st.table)
    limits = fv.Limits(st.env)
    assert store.claim(vid(1), limits, lambda: True)[0] not in ("later", "drop", "close")
    run(st)
    assert not spoken(st)


def test_a_run_that_lost_the_version_asks_for_nothing(shop):
    st = shop
    approved(st)

    def gone():
        raise job.LeaseLost("lease_lost")
    with pytest.raises(job.LeaseLost):
        kept(st, None, hold=gone).speak(WORDS[0], "en", "x")
    assert not files(st)


def test_other_words_voice_tone_language_or_version_are_never_taken_from_what_is_kept(shop):
    st = shop
    approved(st)
    asked = []

    class Service:
        def speak(self, *what):
            asked.append(what)
            return tone(0.3)
    first = ("Hello.", "en", "voice-a", "calm")
    version = fv.Store(st.table).get(vid(1))
    for what in (first, ("Hello!", *first[1:]), ("Hello.", "fr", *first[2:]), ("Hello.", "en", "voice-b", "calm"), (*first[:3], "cheerful"), first[:3]):
        kept(st, Service()).speak(*what)
    kept(st, Service(), version={**version, "id": vid(9)}).speak(*first)
    assert len(asked) == 7
    kept(st, Service()).speak(*first)
    assert len(asked) == 7


def test_a_sentence_said_twice_in_one_script_is_two_sentences(shop):
    st = shop
    approved(st)
    asked = []

    class Service:
        def speak(self, *what):
            asked.append(what)
            return tone(0.3)
    for _ in range(2):
        me = kept(st, Service())
        me.speak("Yes.", "en", "v")
        me.speak("Yes.", "en", "v")
    assert len(asked) == 2


def test_a_third_question_and_a_second_lost_one_end_the_version(shop):
    st = shop
    approved(st)

    class Down:
        def speak(self, *_):
            raise fs.ServiceDown("service_unavailable")
    for _ in range(2):
        with pytest.raises(fs.ServiceDown):
            kept(st, Down()).speak("One.", "en", "v")
    with pytest.raises(fm.MediaRefused, match="stopped_too_often"):
        kept(st, Down()).speak("One.", "en", "v")


def test_a_changed_kept_file_is_never_used(shop):
    st = shop
    approved(st)

    class Service:
        def speak(self, *_):
            return tone(0.3)
    kept(st, Service()).speak("One.", "en", "v")
    st.outputs.objects[files(st, ".pcm")[0]]["path"].write_bytes(tone(0.4))
    with pytest.raises(fm.MediaRefused, match="version_unexpected"):
        kept(st, Service()).speak("One.", "en", "v")


def test_translations_are_kept_in_the_parts_that_were_paid(shop):
    st = shop
    approved(st)
    azure, texts = Azure(), [f"Phrase {n}." for n in range(120)]
    real = azure.services(fs.Meter(translate=10_000))
    azure.fail = [0, 0, 503]
    with pytest.raises(fs.ServiceDown):
        kept(st, real).translate(texts, "fr", "en")
    before = len(azure.paid)
    assert kept(st, real).translate(texts, "fr", "en") == [f"[en] {t}" for t in texts]
    assert before == 3 and len(azure.paid) == 4
    plain = Azure()
    plain.services(fs.Meter(translate=10_000)).translate(texts, "fr", "en")
    assert [c[3] for c in plain.paid] == [azure.paid[n][3] for n in (0, 1, 3)]            # the same parts as without keeping
    assert kept(st, real).translate([], "fr", "en") == [] and len(azure.paid) == 4


def test_the_room_is_held_before_and_no_money_is_added(shop, monkeypatch):
    st = shop
    on = approved(st)
    held = fv.Store(st.table).get(vid(1))
    assert held["heldBytes"] == fv.whole_room("voice", held["base"], held["settings"], True) and fv.keeps(held)
    monkeypatch.delenv("STUDIO_KEEP_SENTENCES")
    assert run(st)[1]["state"] == "ready" and len(files(st, ".pcm")) == 3      # approved with it: it stays, also when it is off now
    shown = ready(st)
    assert not any("spoken" in str(f) for f in shown["files"])
    off = approved(st, 2)
    assert off["maximum_micro"] == on["maximum_micro"]
    held = fv.Store(st.table).get(vid(2))
    assert held["heldBytes"] == fv.MAX_RUNS["voice"] * fv.output_room("voice", held["base"], held["settings"]) and not fv.keeps(held)


def test_switched_off_everything_is_as_before(studio):  # noqa: F811
    st = studio
    approved(st)
    st.azure.fail = [0, 503]
    assert run(st)[1]["state"] == "approved"
    later(st)
    assert run(st)[1]["state"] == "ready" and not files(st) and len(spoken(st)) == 2 + 3


def test_the_image_of_the_job_holds_the_new_file():
    from pathlib import Path
    assert "finishing_kept.py" in (Path(job.__file__).parent / "Dockerfile.finishing").read_text() and set(SERVICES)


# ------------------------------------------------------------------ 5.5-V16 HIGH 1 (January 1, 2027): language tasks too
def test_a_language_task_pays_once_for_an_answer_that_was_saved(shop, monkeypatch):
    """The run dies after the model answered and before its result was stored: the next run takes the kept answer."""
    st = shop
    asked = ask(st, "words", words={"task": "shorten", "script": keep(st, THREE).json()["script"], "language": "en", "line": 1, "characters": 20})
    seen = st.preview(asked)
    if seen.status_code != 200:
        pytest.fail(seen.text)
    assert st.approve(asked, seen.json(), 5).status_code == 202
    held = fv.Store(st.table).get(vid(5))
    assert fv.keeps(held) and held["heldBytes"] == fv.whole_room("words", held["base"], held["settings"], True)
    real, died = job._keep, []

    def dies(outputs, key, path, kind, go):
        if not died:
            died.append(1)
            raise Killed
        return real(outputs, key, path, kind, go)
    monkeypatch.setattr(job, "_keep", dies)
    with pytest.raises(Killed):
        run(st)
    paid = len(st.azure.calls)
    later(st)
    assert run(st)[1]["state"] == "ready"
    assert [c[0] for c in st.azure.calls[paid:] if c[0] in ("model", "speech", "translate")] == []


def test_another_task_never_takes_a_kept_answer(shop):
    st, asked = shop, []
    approved(st)

    class Model:
        def ask(self, *what, most):
            asked.append(what)
            return {"text": f"answer {len(asked)}"}
    one = lambda *what: kept(st, Model()).ask(*what, most=10)                              # noqa: E731
    assert one("rules", "given", {"a": 1}) == one("rules", "given", {"a": 1}) == {"text": "answer 1"}
    for other in (("rules", "other", {"a": 1}), ("Rules", "given", {"a": 1}), ("rules", "given", {"a": 2})):
        assert one(*other)["text"] == f"answer {len(asked)}"
    assert len(asked) == 4
