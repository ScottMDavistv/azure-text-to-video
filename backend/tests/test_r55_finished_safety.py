"""Release 5.5 (R197 to R199, R259): finished videos are looked at before anyone sees them. Azure is a stand-in."""
import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[2] / "gateway"))               # GitHub's run has only the backend on its path

import json
import shutil
from datetime import datetime, timedelta, timezone

import pytest

import content_safety as cs
import finishing_media as fm
import long_video_routes as lv
from studio_durable_gateway import versions as gwv
from test_r54_part2 import OTHER_H, film, vid  # noqa: F401
from test_r54_part3 import TEXT, ask, keep, make, studio, voiced  # noqa: F401
from test_r55_content_safety import BAD, ENV as OLD, SAFE, Azure, refused, world  # noqa: F401

ENV = {**OLD, "STUDIO_SAFETY_SINCE": "2026-01-01T00:00:00+00:00"}              # every video of these tests was made after it
pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs FFmpeg")
def spoken(text="a kite", *, ms=5000, **more):
    """One whole answer of Azure's sound recognition."""
    return json.dumps({"durationMilliseconds": ms, "combinedPhrases": [{"text": text}], "phrases": [{"offsetMilliseconds": 100, "durationMilliseconds": 900, "text": text}] if text else [], **more}).encode()


def flac(ms):
    """Only the first block of a FLAC file: 16 kHz, one channel, 16 bits."""
    return b"fLaC\x80\x00\x00\x22" + bytes(10) + (16000 << 44 | 15 << 36 | ms * 16).to_bytes(8, "big") + bytes(16)


@pytest.fixture
def on(studio, monkeypatch):  # noqa: F811
    st = studio
    st.azure_safe, st.words = Azure({"Violence": 4}), lambda sound, language: "a kite"
    store, conf = cs.Store(st.table, clock=st.s.clock), {**cs.settings({**ENV, "STUDIO_SAFETY_OVERRIDE": "1"}), "read": st.s.clock(), "daily": 10**8}
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
        monkeypatch.setitem(st.env, k, v)
    client = cs.Client(conf, lambda: "t", st.azure_safe)
    monkeypatch.setattr(lv, "_safety", lambda project: (store, client, conf))
    monkeypatch.setattr(cs.Store, "__init__", lambda me, table, *, clock=st.s.clock: (setattr(me, "t", table), setattr(me, "clock", clock))[0])
    st.bad_frame = None

    def inspect(project, sha, frames, sound, seconds, language, said, scene, aside):
        frames = [(at, jpeg + BAD.encode() if at == st.bad_frame else jpeg) for at, jpeg in frames]
        return cs.look_at(sha, frames, sound, seconds, language, script=said, scene=scene, aside=aside, project=project, store=store, client=client, conf=conf, listen=lambda d, c: st.words(d, c))
    st.look = lambda: st.run(services=st.azure.services, inspect=inspect, still=store, safety=lambda project, items, passed=(): cs.check(items, project=project, store=store, client=client, conf=conf, passed=passed))[1]
    st.store, st.conf = store, conf
    return st


def wish(st, version=None, again=False, headers=None):
    doc = {"quote_id": st.quote_id, "version_id": version, "again": again}
    got = st.s.api.post(st.url("film-checks"), json=doc, **({"headers": headers} if headers else {"headers": __import__("test_r54_part2").OWNER_H}))
    if got.status_code == 202:
        st.checked("lv-film-check", got, doc)
    return got


def state(st, **kw):
    got = wish(st, **kw)
    assert got.status_code == 202, got.text
    return got.json()["state"]


def code(answer):
    return answer.status_code, (answer.json().get("detail") or {}).get("code")


def test_a_new_video_is_seen_only_after_its_own_check(on):
    st, s = on, on.s
    posts, money = s.fal.posts, s.money()
    assert code(s.play(st.quote_id)) == (409, "content_not_checked")
    assert code(st.preview(st.ask(st.upload().json()["image"]))) == (409, "content_not_checked")                # nor is anything made from it
    assert state(st) == "checking" == state(st)
    assert st.look()["state"] == "ready"
    assert state(st) == "passed" and s.play(st.quote_id).status_code == 200
    assert s.fal.posts == posts and s.money() == money and "check" not in {v["kind"] for v in st.get("film-versions").json()["versions"]}
    assert st.preview(st.ask(st.upload().json()["image"])).status_code == 200
    st.checked("lv-version-list", st.get("film-versions"))
    assert wish(st, headers=OTHER_H).status_code in (403, 404)


def test_what_is_refused_stays_private_whatever_is_switched_and_whoever_asks(on, monkeypatch):
    st, s = on, on.s
    st.bad_frame = 7
    state(st)
    assert st.look()["state"] == "ready"
    got = wish(st).json()
    assert got["state"] == "refused" and {(f["field"], f["number"], f["category"], f["level"]) for f in got["findings"]} == {("frame", 8, "violence", 4)}
    assert code(s.play(st.quote_id)) == (409, "content_held")
    monkeypatch.setenv("STUDIO_CONTENT_SAFETY", "0")                                       # switched off: still held
    assert code(s.play(st.quote_id)) == (409, "content_held")
    for odd in ("", "x"):                                                                  # only the lasting date says when it began
        monkeypatch.setenv("STUDIO_CONTENT_SAFETY", odd)
        assert code(s.play(st.quote_id)) == (409, "content_held")
    sha = next(r for r in st.table.rows if r[1].startswith("file:"))[1].rpartition(":")[2]
    st.store.release(st.url("").split("/")[2], sha, who="admin", reason="a false alarm")
    assert s.play(st.quote_id).status_code == 200


def test_a_video_from_before_the_check_stays_as_it_is(on, monkeypatch):
    monkeypatch.setenv("STUDIO_SAFETY_SINCE", (on.s.clock() + timedelta(days=1)).isoformat())
    assert state(on) == "before" and on.s.play(on.quote_id).status_code == 200


def test_what_could_not_be_checked_is_looked_at_again_without_rendering(on):
    st = on
    st.azure_safe.broken = (503, b"")
    assert state(st) == "checking" and st.look()["state"] == "ready"
    assert state(st) == "unchecked" and code(st.s.play(st.quote_id)) == (409, "content_not_checked")
    st.azure_safe.broken, posts = None, st.s.fal.posts
    assert state(st, again=True) == "unchecked"                                            # not at once
    st.s.clock.t += cs.PATIENCE
    assert state(st, again=True) == "checking" and st.look()["state"] == "ready"
    assert state(st) == "passed" and st.s.fal.posts == posts


def test_every_language_passes_by_itself_and_a_sound_nobody_can_hear_does_not(on, monkeypatch):
    st = on
    monkeypatch.setattr(cs, "BY_TEXT", frozenset())                                       # no proof about the words
    state(st)
    st.look()
    doc = ask(st, "voice", voice=voiced(keep(st, TEXT).json()["script"], "en", "fr", "ar"))
    assert st.approve(doc, st.preview(doc).json()).status_code == 202 and st.look()["state"] == "ready"
    for c in ("en", "fr", "ar"):
        assert code(st.get(f"film-versions/{vid(1)}/file/{c}")) == (409, "content_not_checked")
    st.words = lambda sound, language: BAD if language == "fr" else "a kite"
    assert state(st, version=vid(1)) == "checking" and st.look()["state"] == "ready"
    assert st.get(f"film-versions/{vid(1)}/file/en").status_code == 200
    assert code(st.get(f"film-versions/{vid(1)}/file/fr")) == (409, "content_held") and code(st.get(f"film-versions/{vid(1)}/file/ar")) == (409, "content_not_checked")
    assert [c["language"] for c in st.get(f"film-versions/{vid(1)}/captions").json()["captions"]] == ["en"]                 # a language that is held back takes only its own along
    assert [(f["field"], f["language"]) for f in wish(st, version=vid(1)).json()["findings"]] == [("sound", "fr")]


def test_a_video_with_only_a_logo_is_checked_too(on):
    st = on
    state(st)
    st.look()
    doc = st.ask(st.upload().json()["image"])
    assert st.approve(doc, st.preview(doc).json()).status_code == 202 and st.look()["state"] == "ready"
    assert state(st, version=vid(1)) == "checking" and st.look()["state"] == "ready"
    assert state(st, version=vid(1)) == "passed" and st.get(f"film-versions/{vid(1)}/file").status_code == 200


def test_arabic_that_was_checked_as_text_is_trusted_and_only_then(on, monkeypatch):
    """ADMIN, December 31: the words that are spoken passed three checks, and that is on record before they are spoken."""
    st, listened = on, []
    state(st)
    st.look()
    st.words = lambda sound, language: listened.append(language) or "a kite"
    doc = ask(st, "voice", voice=voiced(keep(st, TEXT).json()["script"], "en", "ar"))
    assert st.approve(doc, st.preview(doc).json()).status_code == 202 and st.look()["state"] == "ready"
    script, project = doc["voice"]["script"], st.url("").split("/")[2]
    assert st.store.text_levels(project, script, "ar") == SAFE and st.store.text_levels(project, script, "en") is None
    row = st.store._read
    with monkeypatch.context() as m:                                                       # without the record: not checked
        m.setattr(st.store, "_read", lambda key: (None, None) if key.startswith("words:") else row(key))
        assert state(st, version=vid(1)) == "checking" and st.look()["state"] == "ready" and state(st, version=vid(1)) == "unchecked"
    assert code(st.get(f"film-versions/{vid(1)}/file/ar")) == (409, "content_not_checked")
    st.s.clock.t += cs.PATIENCE
    assert state(st, version=vid(1), again=True) == "checking" and st.look()["state"] == "ready"
    assert state(st, version=vid(1)) == "passed" and st.get(f"film-versions/{vid(1)}/file/ar").status_code == 200 and "ar" not in listened


def test_a_finding_at_any_second_is_found_and_weighs_more_than_a_gap(world):  # noqa: F811
    def go(sha, frames, listen=lambda s, c: "", language=None, azure=None, sound=b"s"):
        conf = {**world.conf, "daily": 10**9}
        return cs.look_at(sha, frames, sound, 9, language, project="p", store=world.store, client=cs.Client(conf, lambda: "t", azure or Azure()), conf=conf, listen=listen)
    fine = [(n, b"frame%d" % n) for n in range(9)]
    for n in (0, 4, 8):
        assert go(f"{n:064x}", [(at, j + BAD.encode() if at == n else j) for at, j in fine]) == cs.REFUSED
        assert world.store.verdict("p", f"{n:064x}")["findings"][0]["number"] == n + 1
    assert go("a" * 64, fine) == cs.PASSED and go("b" * 64, fine, language="uk") == cs.UNCHECKED

    def deaf(s, c):
        raise cs.NoAnswer
    assert go("c" * 64, fine, deaf, sound=b"c") == cs.UNCHECKED and go("c" * 64, fine, sound=b"c") == cs.UNCHECKED                       # not at once
    assert go("a" * 64, [(0, BAD.encode())]) == cs.PASSED                                                    # final for these bytes: nothing is asked
    assert go("d" * 64, [(0, BAD.encode())], deaf, sound=b"d") == cs.REFUSED
    assert refused(lambda: go("e" * 64, []))[0] == "safety_unavailable"


def test_only_a_false_alarm_inside_the_limits_can_be_released(world):  # noqa: F811
    s = world.store
    def held(sha, category, level):
        s.keep_verdict("p", sha * 64, cs.REFUSED, [{"field": "frame", "number": 1, "language": None, "category": category, "level": level}])
    for sha, category, level, ok in (("1", "violence", 4, True), ("2", "violence", 6, False), ("3", "sexual", 2, True), ("4", "sexual", 4, False), ("5", "hate", 4, True), ("6", "self_harm", 6, False)):
        held(sha, category, level)
        if ok:
            s.release("p", sha * 64, who="admin", reason="a false alarm")
            s.may_be_seen("p", [sha * 64])
            s.release("p", sha * 64, who="admin", reason="pressed twice")
        else:
            assert refused(lambda: s.release("p", sha * 64, who="admin", reason="a false alarm"))[0] == "override_not_allowed"
        assert refused(lambda: s.may_be_seen("q", [sha * 64]))[0] == "content_not_checked"                    # another project's release counts for nothing
    for sha, reason in (("7" * 64, "nothing there"), ("1" * 64, " "), ("1" * 64, None)):
        assert refused(lambda: s.release("p", sha, who="admin", reason=reason))[0] == "override_not_allowed"
    s.keep_verdict("p", "8" * 64, cs.UNCHECKED)
    assert refused(lambda: s.release("p", "8" * 64, who="admin", reason="not checked"))[0] == "override_not_allowed"
    assert s.keep_verdict("p", "2" * 64, cs.PASSED) == cs.REFUSED                                             # never milder


def test_every_second_and_every_edge_of_a_shot_is_taken(film, tmp_path):  # noqa: F811
    path = tmp_path / "film.mp4"
    source = film if not isinstance(film, tuple) else film[0]
    shutil.copy(source, path)
    import time

    from long_video_assembly import _probe
    seconds = round(float(_probe(path, root=tmp_path, deadline=time.monotonic() + 60)[0]["duration"]))
    frames, sound = fm.samples_of(path, seconds, [seconds - 1, 1], root=tmp_path, deadline=time.monotonic() + 60)
    assert {at for at, _ in frames} == set(range(seconds)) and len(frames) == seconds + 4 and all(j[:3] == b"\xff\xd8\xff" for _, j in frames) and sound[:4] == b"fLaC"


@pytest.mark.parametrize("raw,words", [(spoken(), "a kite"), (spoken(""), ""), (spoken(combinedPhrases=[]), None), (spoken("", combinedPhrases=[]), ""), (b"{}", None), (b"x", None),
                                       (spoken(ms=0), None), (spoken(ms=3900), None), (spoken(ms=6100), None), (spoken(ms=4200), "a kite"), (spoken(combinedPhrases=[{}]), None), (spoken(phrases=[]), None), (spoken(phrases=None), None),
                                       (spoken(phrases=[{"offsetMilliseconds": 5500, "durationMilliseconds": 900, "text": "a kite"}]), None), (spoken(phrases=[{"offsetMilliseconds": 0, "durationMilliseconds": 900, "text": "a"}]), None)])
def test_only_a_whole_answer_says_what_was_heard(raw, words):
    asked = []

    def post(url, **kw):
        asked.append((url, kw))
        return 200, raw
    go = lambda language="fr": cs.transcribe(post, lambda: "t", "https://x.cognitiveservices.azure.com", sound, language, 5)      # noqa: E731
    sound = flac(5000)
    if words is None:
        with pytest.raises(cs.NoAnswer):
            go()
    else:
        assert go() == words and b'"locales": ["fr-FR"]' in asked[0][1]["body"] and asked[0][1]["body"].count(sound) == 1
    with pytest.raises(cs.NoAnswer):
        go("uk")
    for sound in (b"sound", flac(3000), flac(0), b"fLaC"):                                  # cut off before it was sent, or no such file
        with pytest.raises(cs.NoAnswer):
            go()
    assert len(asked) == 1


def test_the_gateway_lets_only_known_fields_through():
    sent = {"quote_id": vid(1), "version_id": None, "again": False}
    good = {"quote_id": vid(1), "version_id": None, "state": "refused", "findings": [{"field": "frame", "number": 3, "language": None, "category": "sexual", "level": 2}]}
    assert gwv.receipt("lv-film-check", dict(good), sent) == good
    for bad in ({"state": "fine"}, {"findings": []}, {"findings": [{**good["findings"][0], "text": "x"}]}, {"version_id": vid(2)}, {"why": 1}, {"state": "passed"}):
        with pytest.raises((ValueError, KeyError)):
            gwv.receipt("lv-film-check", {**good, **bad}, sent)
    assert datetime.now(timezone.utc) and SAFE
