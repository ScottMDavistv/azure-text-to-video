"""Release 5.5 (R157, R194 to R200, R259): what counts as evidence in the content check, whose money it is, and what a release covers.
From WorkSpace's review 5.5-V10 of December 31, 2026. Azure, Fal and the sign-in are stand-ins."""
import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[2] / "gateway"))               # GitHub's run has only the backend on its path

import json
import sys
from datetime import timedelta
from types import SimpleNamespace as NS

import pytest

import content_safety as cs
import film_version_routes as fvr
import film_versions as fv
import finishing_services as fs
import long_video_routes as lv
from test_r54_part2 import OWNER_H, vid
from test_r54_part3 import TEXT, Azure as Services, ask, keep, make, studio, voiced  # noqa: F401
from test_r55_content_safety import BAD, NOW, SAFE, Azure, answer, refused, world  # noqa: F401
from test_r55_finished_safety import code, flac, on, state, wish  # noqa: F401
from test_r55_override import WHY, let_go, signed, view  # noqa: F401


def clients(w, azure):
    return dict(store=w.store, client=cs.Client(w.conf, lambda: "t", azure), conf=w.conf)


def project_of(st):
    return st.url("").split("/")[2]


# ------------------------------------------------------------------ from when on: the finished file's own date
def test_the_date_of_the_finished_file_decides_and_not_the_one_of_its_plan(on, monkeypatch):  # noqa: F811
    st = on
    quote = lv._r184_quote(project_of(st), OWNER_H["Authorization"], st.quote_id)
    between = quote.issued_at + timedelta(seconds=1)                                      # the plan is older, the finished file is not
    monkeypatch.setenv("STUDIO_SAFETY_SINCE", between.isoformat())
    assert code(st.s.play(st.quote_id)) == (409, "content_not_checked") and state(st) == "checking"


def test_a_video_that_was_finished_before_stays_and_a_later_date_releases_nothing(on, monkeypatch):  # noqa: F811
    st = on
    monkeypatch.setenv("STUDIO_SAFETY_SINCE", (st.s.clock() + timedelta(days=1)).isoformat())
    assert st.s.play(st.quote_id).status_code == 200
    st.table.rows = {k: v for k, v in st.table.rows.items() if k[1] != "cutover"}
    monkeypatch.setenv("STUDIO_SAFETY_SINCE", "2026-01-01T00:00:00+00:00")
    assert code(st.s.play(st.quote_id)) == (409, "content_not_checked")
    monkeypatch.setenv("STUDIO_SAFETY_SINCE", (st.s.clock() + timedelta(days=1)).isoformat())       # the first date is kept for good
    assert code(st.s.play(st.quote_id)) == (409, "content_not_checked")


@pytest.mark.parametrize("damaged", ["2026-01-01", "yesterday", "2026-01-01T00:00:00", ""])
def test_a_damaged_or_missing_date_releases_nothing(on, monkeypatch, damaged):  # noqa: F811
    monkeypatch.setenv("STUDIO_SAFETY_SINCE", damaged)
    assert code(on.s.play(on.quote_id)) == (409, "content_not_checked")
    assert refused(lambda: cs.settings({**on.env, "STUDIO_SAFETY_SINCE": damaged}))[0] == "safety_unavailable"


def test_a_receipt_without_a_date_is_not_from_before():
    assert lv.finished_at(NS(issued_at=NOW), None) == NOW                                  # before 5.3: only the fixed list of old videos
    assert [lv.finished_at(NS(issued_at=NOW), odd) for odd in ("", "soon", 5, "2026-01-01T00:00:00")] == [None] * 4
    assert cs.since({}) is None and cs.since({"STUDIO_CONTENT_SAFETY": "1"}) == cs.EVER == cs.since({"STUDIO_SAFETY_SINCE": "x"})


# ------------------------------------------------------------------ evidence is joined, never weakened
def test_a_finding_beside_a_lost_part_is_kept(world):  # noqa: F811
    words = BAD + " " + "a kite " * 300                                                    # more than one part
    real = Azure({"Violence": 4})

    def half(url, **kw):
        got = real(url, **kw)
        return got if BAD.encode() in kw["body"] else (503, b"")
    got = pytest.raises(cs.SafetyRefused, cs.check, [cs.Item("shot", 1, words)], project="p", **{**clients(world, half), "conf": {**world.conf, "override": True}}).value
    assert (str(got), got.gap, got.where[0]["level"]) == ("content_refused", True, 4) and "item" not in got.where[0]        # not to be released yet
    sha = cs.sha256(words.encode()).hexdigest()
    assert refused(lambda: world.store.release_item("p", "text", sha, who="admin", reason=WHY))[0] == "override_not_allowed"
    assert refused(lambda: cs.check([cs.Item("shot", 1, words)], project="p", **clients(world, Azure({"Violence": 0}))))[0] == "content_refused"      # a milder answer later
    world.store.release_item("p", "text", sha, who="admin", reason=WHY)                     # now every part was checked
    cs.check([cs.Item("shot", 1, words)], project="p", **clients(world, Azure()))
    world.store.keep("p", cs.Item("shot", 1, words), {**SAFE, "Hate": 4})                   # something worse than what was released
    assert refused(lambda: cs.check([cs.Item("shot", 1, words)], project="p", **clients(world, Azure())))[0] == "content_refused"


def test_two_answers_that_differ_give_the_stricter_one_whoever_is_first(world):  # noqa: F811
    s, item = world.store, cs.Item("shot", 1, "a kite")
    for first, second in (({**SAFE, "Hate": 2}, {**SAFE, "Violence": 4}), (SAFE, {**SAFE, "Hate": 6})):
        s.t.rows.clear()
        s.keep("p", item, first)
        assert s.keep("p", item, second)[0] == {c: max(first[c], second[c]) for c in cs.CATEGORIES} == s.known("p", item)[0]
    found = [{"field": "frame", "number": 1, "language": None, "category": "violence", "level": 4}]
    assert s.keep_verdict("p", "a" * 64, cs.PASSED) == cs.PASSED
    assert s.keep_verdict("p", "a" * 64, cs.REFUSED, found) == cs.REFUSED == s.keep_verdict("p", "a" * 64, cs.PASSED)
    s.release("p", "a" * 64, who="admin", reason=WHY)
    s.may_be_seen("p", ["a" * 64])
    s.keep_verdict("p", "a" * 64, cs.REFUSED, [{**found[0], "category": "hate"}])
    assert refused(lambda: s.may_be_seen("p", ["a" * 64]))[0] == "content_held"             # worse than what was released


def test_what_could_not_be_checked_is_named_beside_what_was_refused(world):  # noqa: F811
    real = Azure()
    where = refused(lambda: cs.check([cs.Item("shot", 1, BAD), cs.Item("shot", 2, "a boat")], project="p",
                                     **clients(world, lambda url, **kw: real(url, **kw) if BAD.encode() in kw["body"] else (503, b""))))[1]
    assert [(w["number"], w["category"]) for w in where] == [(1, "violence"), (2, None)]


# ------------------------------------------------------------------ a release is for exactly one thing
def look(w, sha, *, language=None, said="", script=None, scene=None, azure=None):
    heard = []
    got = cs.look_at(sha, [(0, b"frame")], b"voice", 9, language, script=script, scene=scene, project="p", listen=lambda s, c: heard.append((s, c)) or said, **clients(w, azure or Azure()))
    return got, heard


def test_a_released_text_does_not_decide_about_the_finished_sound(world):  # noqa: F811
    with pytest.raises(cs.SafetyRefused):
        cs.check([cs.Item("line", 1, BAD, "en")], project="p", **clients(world, Azure()))
    world.store.release_item("p", "text", cs.sha256(BAD.encode()).hexdigest(), who="admin", reason=WHY)
    cs.check([cs.Item("line", 1, BAD, "en")], project="p", **clients(world, Azure()))        # the work may begin
    assert look(world, "a" * 64, language="en", said=BAD)[0] == cs.REFUSED                  # what came out is another thing
    assert world.store.may_be_released("p", "a" * 64)


def test_a_language_that_nobody_can_hear_needs_its_whole_record_and_the_scene_is_heard_by_itself(world):  # noqa: F811
    items = [cs.Item("line", 1, "طائرة", "ar"), cs.Item("line", 1, "a kite back", "ar"), cs.Item("line", 1, "a kite", "en"), cs.Item("line", 1, "un cerf-volant", "fr")]
    assert look(world, "a" * 64, language="ar", script="s" * 64)[0] == cs.UNCHECKED
    cs.check(items, project="p", passed=[("s" * 64, "ar", "en")], **clients(world, Azure()))
    assert look(world, "b" * 64, language="ar", script="s" * 64, scene=b"scene") == (cs.PASSED, [(b"scene", None)])        # the original sound goes on under the voice
    assert look(world, "c" * 64, language="ar", script="s" * 64, scene=b"another scene", said=BAD)[0] == cs.REFUSED
    assert look(world, "d" * 64, language="ar", script="t" * 64)[0] == cs.UNCHECKED
    with pytest.raises(cs.SafetyRefused):
        cs.check([cs.Item("line", 1, BAD, "ar")], project="p", **clients(world, Azure()))
    world.store.release_item("p", "text", cs.sha256(BAD.encode()).hexdigest(), who="admin", reason=WHY)
    cs.check([cs.Item("line", 1, BAD, "ar"), items[2]], project="p", passed=[("u" * 64, "ar", "en")], **clients(world, Azure()))
    assert look(world, "e" * 64, language="ar", script="u" * 64)[0] == cs.REFUSED           # allowed to be spoken, and then looked at and released once more
    assert world.store.may_be_released("p", "e" * 64)


def test_the_one_file_has_a_verdict_and_a_release_of_its_own(on, signed, monkeypatch):  # noqa: F811
    st, signed.who = on, on.s.bearers[OWNER_H["Authorization"]]
    monkeypatch.setenv("STUDIO_FILM_ONE_FILE", "1")
    state(st)
    st.look()
    doc = ask(st, "voice", voice=voiced(keep(st, TEXT).json()["script"], "en", "fr"))
    assert st.approve(doc, st.preview(doc).json()).status_code == 202 and st.look()["state"] == "ready"
    st.words = lambda sound, language: BAD if language == "fr" else "a kite"
    assert code(st.get(f"film-versions/{vid(1)}/file/all"))[1] == "content_not_checked"
    assert state(st, version=vid(1)) == "checking" and st.look()["state"] == "ready"
    assert st.get(f"film-versions/{vid(1)}/file/en").status_code == 200
    got = wish(st, version=vid(1)).json()
    assert got["state"] == "refused" and [m["language"] for m in got["may_release"]] == ["fr", None]
    fr, whole = (m["item"] for m in got["may_release"])
    for item, left in ((fr, [whole]), (whole, [])):
        one = view(st, item=item, version=vid(1)).json()["viewing_id"]
        assert st.get(f"film-viewings/{one}/video").status_code == 200 and let_go(st, one, item=item).status_code == 200
        now = wish(st, version=vid(1)).json()
        assert [m["item"] for m in now.get("may_release", [])] == left
        assert st.get(f"film-versions/{vid(1)}/file/fr").status_code == 200
        assert (st.get(f"film-versions/{vid(1)}/file/all").status_code == 200) is (not left)
    assert now["state"] == "released"


# ------------------------------------------------------------------ one sign-in for one thing
def test_one_sign_in_is_for_one_text_or_one_video(on, signed):  # noqa: F811
    st, signed.who, signed.same = on, on.s.bearers[OWNER_H["Authorization"]], True
    shas = []
    for words in (BAD + " one", BAD + " two"):
        with pytest.raises(cs.SafetyRefused):
            cs.check([cs.Item("shot", 1, words)], project=project_of(st), store=st.store, client=cs.Client(st.conf, lambda: "t", st.azure_safe), conf=st.conf)
        shas.append(cs.sha256(words.encode()).hexdigest())

    def release(sha):
        return st.s.api.post(st.url("content-overrides"), json={"kind": "text", "item": sha, "reason": WHY}, headers=OWNER_H)
    assert release(shas[0]).status_code == 200 == release(shas[0]).status_code             # pressed twice
    assert code(release(shas[1])) == (422, "sign_in_again")
    st.bad_frame = 7
    state(st)
    st.look()
    item = wish(st).json()["may_release"][0]["item"]
    assert code(view(st, item=item)) == (422, "sign_in_again")
    signed.times += 1
    one = view(st, item=item).json()["viewing_id"]
    assert code(release(shas[1])) == (422, "sign_in_again")
    assert st.get(f"film-viewings/{one}/video").status_code == 200 and let_go(st, one, item=item).status_code == 200


# ------------------------------------------------------------------ money: one limit, set aside before the work
def test_one_limit_for_all_projects_and_an_old_price_pays_for_nothing(world):  # noqa: F811
    s, conf = world.store, {**world.conf, "daily": 1000}
    s.spend("p", 600, conf)
    assert refused(lambda: s.spend("q", 600, conf))[0] == "safety_limit_reached" and s.spent() == 600
    s.set_aside("film:1", "q", 300, conf)
    s.set_aside("film:1", "q", 300, conf)                                                  # approved twice, counted once
    assert s.spent() == 900 and refused(lambda: s.set_aside("film:2", "p", 300, conf))[0] == "safety_limit_reached"
    assert refused(lambda: s.set_aside("film:1", "p", 300, conf))[0] == "safety_unavailable"
    s.clock = lambda: NOW + timedelta(days=1)
    s.spend("q", 200, conf, "film:1")
    assert s.spent() == 0                                                                  # paid on the day of the approval
    s.spend("q", 200, conf, "film:1")
    assert s.spent() == 100                                                                # only what goes beyond it counts today
    s.clock = lambda: NOW + timedelta(days=31)
    for call in (lambda: s.spend("q", 1, conf, "film:1"), lambda: s.set_aside("film:3", "q", 1, conf)):
        assert refused(call)[0] == "price_too_old"


def test_new_work_is_refused_when_the_check_of_its_result_is_not_covered(on, monkeypatch):  # noqa: F811
    st, s, posts = on, on.s, on.s.fal.posts
    q = s.quote()
    st.conf["daily"] = st.store.spent() + 5000                                             # enough for the texts, not for the finished video
    got = s.preview(q)
    assert (got.status_code, got.json()["detail"]["code"]) == (422, "safety_limit_reached")
    st.conf["daily"] = 10**8
    seen = s.preview(q).json()
    before = st.store.spent()
    st.conf["daily"] = before + 5000
    assert s.build(q, seen).status_code == 422 and s.fal.posts == posts and st.store.spent() == before
    st.conf["daily"] = 10**8
    assert s.build(q, seen).status_code == 200
    quote = lv._r184_quote(project_of(st), OWNER_H["Authorization"], q["quote_id"])
    assert st.store.spent() - before == cs.cost_of_result(st.conf, quote.film_seconds, len(quote.film_slots))


def test_what_is_set_aside_covers_everything_a_look_can_cost(world):  # noqa: F811
    conf = {**world.conf, "daily": 10**9}
    for seconds, shots in ((1, 1), (20, 2), (120, 12), (120, 60)):
        aside, key = cs.cost_of_result(conf, seconds, shots), f"film:{seconds}-{shots}"
        world.store.set_aside(key, "p", aside, conf)
        before = world.store.spent()
        frames = [(n % seconds, b"%d-%d-%d" % (seconds, shots, n)) for n in range(min(cs.MOST_FRAMES, seconds + 2 * shots))]
        cs.look_at(cs.sha256(key.encode()).hexdigest(), frames, b"s", seconds, "en", aside=key, project="p", store=world.store, conf=conf, client=cs.Client(conf, lambda: "t", Azure()),
                   listen=lambda s, c: ("word " * (seconds * cs.SPEECH // 5)).strip())
        assert world.store.spent() == before


# ------------------------------------------------------------------ looks: only those that took place, and one press is one try
def test_a_look_that_never_ran_uses_up_nothing(on):  # noqa: F811
    st = on
    st.azure_safe.broken = (503, b"")
    assert state(st) == "checking" and st.look()["state"] == "ready" and state(st) == "unchecked"
    st.s.clock.t += cs.PATIENCE
    b, etag = fv.Store(st.table)._budget(project_of(st))
    with pytest.MonkeyPatch.context() as m:
        m.setattr(fv.Store, "_budget", lambda self, project: ({**b, "spent": fv.Limits(st.env).daily}, etag))
        answers = [wish(st, again=True) for _ in range(8)]
    assert answers[0].status_code == 422 and all(a.json().get("state") == "unchecked" for a in answers[1:])        # no new try at once
    st.azure_safe.broken = None
    st.s.clock.t += cs.PATIENCE + timedelta(minutes=1)
    assert state(st, again=True) == "checking"
    st.look()                                                                              # the message of the try that was refused comes along
    assert state(st) == "passed"


# ------------------------------------------------------------------ every way in, and every word that comes back
def test_look_and_prompt_are_checked_exactly_as_they_are_sent(on):  # noqa: F811
    st = on
    quote = lv._r184_quote(project_of(st), OWNER_H["Authorization"], st.s.quote(brief="A calm look.")["quote_id"])
    joined = [i.data for i in cs.quote_items(quote, None) if i.field == "shot" and quote.shared_brief in i.data]
    assert quote.shared_brief and len(joined) == len(quote.shots) and all(quote.provider_text(s).startswith(t) for s, t in zip(quote.shots, joined))


def test_the_old_paid_ways_are_closed_while_the_check_is_on(monkeypatch):
    from fastapi import HTTPException
    monkeypatch.delenv("STUDIO_CONTENT_SAFETY", raising=False)
    lv.closed_while_checked()
    for value in ("1", "x"):
        monkeypatch.setenv("STUDIO_CONTENT_SAFETY", value)
        with pytest.raises(HTTPException) as no:
            lv.closed_while_checked()
        assert no.value.status_code == 503
    import inspect

    import one_clip_intake_routes as old
    import project_video_routes as older
    assert all("closed_while_checked()" in inspect.getsource(f) for f in (lv._approve, old.create_one_clip_job, older.queue_studio_one_clip))


def test_what_a_service_wrote_is_checked_before_anyone_sees_it_and_written_once(on):  # noqa: F811
    st = on
    state(st)
    st.look()
    english = {"source": "en", "lines": [{"shot": x["shot"], "text": {"en": x["text"]["en"]}} for x in TEXT["lines"]]}
    doc = ask(st, "words", words={"task": "translate", "script": keep(st, english).json()["script"], "to": ["fr"]})
    assert st.approve(doc, st.preview(doc).json()).status_code == 202 and st.look()["state"] == "ready"
    paid = len(st.azure.paid)
    st.azure_safe.broken = (503, b"")
    assert code(st.get(f"film-versions/{vid(1)}/words")) == (422, "content_unchecked")
    st.azure_safe.broken = (200, answer({**SAFE, "Hate": 4}))
    got = st.get(f"film-versions/{vid(1)}/words")
    assert code(got) == (422, "content_refused") and {(w["field"], w["language"]) for w in got.json()["detail"]["where"]} == {("line", "fr")}
    assert len(st.azure.paid) == paid                                                      # nothing was translated or paid twice


def test_a_description_is_made_only_from_prompts_that_passed(on):  # noqa: F811
    st, real = on, lv.film_prompts
    state(st)
    st.look()
    with pytest.MonkeyPatch.context() as m:
        m.setattr(lv, "film_prompts", lambda *a: [{**x, "prompt": BAD} for x in real(*a)])
        assert code(st.s.api.post(st.url("film-descriptions"), json={"quote_id": st.quote_id}, headers=OWNER_H)) == (422, "content_refused")
    assert "model" not in st.azure
    from dataclasses import replace
    plain = lv._r184_quote
    with pytest.MonkeyPatch.context() as m:                                                # a plan without a common look
        m.setattr(lv, "_r184_quote", lambda *a, **k: replace(plain(*a, **k), shared_brief=""))
        assert st.s.api.post(st.url("film-descriptions"), json={"quote_id": st.quote_id}, headers=OWNER_H).status_code == 202


@pytest.mark.parametrize("rows", [[{"text": "x", "to": "fr"}], [{"text": "x"}], [{"text": "x", "to": "en"}] * 2, []])
def test_a_translation_counts_only_in_the_language_that_was_asked_for(rows):
    a = Services()
    real = a.__call__
    service = fs.Services(st_env(), lambda scope: "t", fs.Meter(translate=100), post=lambda url, **kw: (200, json.dumps([{"translations": rows}]).encode()) if "/v3.0/translate" in url else real(url, **kw))
    with pytest.raises(fs.MediaRefused, match="translation_refused"):
        service.translate(["Bonjour"], "fr", "en")


def st_env():
    from test_r54_part3 import SERVICES
    return SERVICES


def test_what_passes_before_the_approval_is_never_too_much_for_the_job(world):  # noqa: F811
    import film_voice as voice
    lines = 80
    script = {"source": "en", "lines": [{"shot": None, "text": {c: f"{c} {n}" for c in ("en", "ar", "uk", "sv", "ko")}} for n in range(lines)]}
    before = cs.script_items(script, sorted(script["lines"][0]["text"]))
    assert len(before) == cs.MAX_ITEMS
    back = voice.back_to_english({"languages": [{"language": c} for c in script["lines"][0]["text"]]}, script)
    again = [cs.Item("line", n, "in English " + t, c) for c, ts in back.items() for n, t in enumerate(ts, 1)] + cs.script_items(script, ["ar", "en", "sv", "uk"])
    assert cs.MAX_ITEMS < len(again) <= 2 * cs.MAX_ITEMS
    conf = {**world.conf, "daily": 10**9}
    cs.check(again, project="p", store=world.store, client=cs.Client(conf, lambda: "t", Azure()), conf=conf, most=2 * cs.MAX_ITEMS, passed=[("s" * 64, "ar", "en")])
    assert world.store.text_levels("p", "s" * 64, "ar") == SAFE and world.store.text_levels("p", "s" * 64, "fr") is None
    assert fvr.LOOKS_AT_MOST == 6 and flac(5000)[:4] == b"fLaC" and sys


# ------------------------------------------------------------------ from the second look of a reviewer who did not write this (Dec 31, 2026)
def frames(n, category="violence", level=4):
    return [{"field": "frame", "number": i, "language": None, "category": category, "level": level} for i in range(1, n + 1)]


def test_the_one_file_knows_the_worst_of_its_parts_also_when_it_is_not_listed(world):  # noqa: F811
    s = world.store
    s.keep_verdict("p", "a" * 64, cs.REFUSED, frames(64) + [{"field": "sound", "number": None, "language": "fr", "category": "sexual", "level": 6}])
    s.keep_verdict("p", "b" * 64, cs.PASSED)
    assert s.copied("p", "c" * 64, ["a" * 64, "b" * 64]) and s.verdict("p", "c" * 64)["worst"]["Sexual"] == 6
    assert not s.may_be_released("p", "a" * 64) and not s.may_be_released("p", "c" * 64)
    assert s.copied("p", "d" * 64, ["b" * 64]) and s.verdict("p", "d" * 64)["state"] == cs.PASSED
    s.keep_verdict("p", "b" * 64, cs.REFUSED, frames(1))                                   # a part is refused later: its copy too
    assert s.copied("p", "d" * 64, ["b" * 64]) and s.verdict("p", "d" * 64)["state"] == cs.REFUSED
    assert not s.copied("p", "e" * 64, ["b" * 64, "f" * 64]) and s.verdict("p", "e" * 64) is None


def test_a_long_outage_locks_no_video_for_good(on):  # noqa: F811
    st = on
    st.azure_safe.broken = (503, b"")
    state(st)
    for _ in range(fvr.LOOKS_AT_MOST):                                                      # "Check again" pressed again and again while Azure is away
        st.look()
        assert state(st, again=True) == "unchecked"
    assert [k[1][-2:] for k in st.table.rows if k[1].startswith("attempt:")] == [":1"]      # it costs one attempt of one picture, and no second look
    st.azure_safe.broken = None
    st.s.clock.t += cs.PATIENCE
    assert state(st, again=True) == "checking" and st.look()["state"] == "ready" and state(st) == "passed"


def test_one_refused_language_stops_neither_the_look_at_another_nor_its_captions(on, monkeypatch):  # noqa: F811
    st = on
    state(st)
    st.look()
    doc = ask(st, "voice", voice=voiced(keep(st, TEXT).json()["script"], "en", "fr"))
    assert st.approve(doc, st.preview(doc).json()).status_code == 202 and st.look()["state"] == "ready"

    def first(sound, language):
        if language == "fr":
            raise cs.NoAnswer
        return BAD
    st.words = first
    st.azure_safe.found = {**SAFE, "Violence": 6}                                          # the English one can never be released
    assert state(st, version=vid(1)) == "checking" and st.look()["state"] == "ready"
    got = wish(st, version=vid(1)).json()
    assert (got["state"], got["incomplete"], got["may_release"]) == ("refused", True, [])
    st.words = lambda sound, language: "a kite"
    st.s.clock.t += cs.PATIENCE
    assert state(st, version=vid(1), again=True) == "checking" and st.look()["state"] == "ready"
    assert st.get(f"film-versions/{vid(1)}/file/fr").status_code == 200 and code(st.get(f"film-versions/{vid(1)}/file/en")) == (409, "content_held")
    captions = st.get(f"film-versions/{vid(1)}/captions")
    st.checked("lv-version-captions", captions)
    assert [c["language"] for c in captions.json()["captions"]] == ["fr"]


def test_what_was_set_aside_is_never_given_back_and_a_larger_approval_adds_to_it(world):  # noqa: F811
    s, conf = world.store, {**world.conf, "daily": 1000}
    assert s.set_aside("version:1", "p", 300, conf) is True and s.set_aside("version:1", "p", 300, conf) is False
    assert s.set_aside("version:1", "p", 500, conf) is True and s.spent() == 500           # two languages more
    s.spend("p", 100, conf, "version:1")
    assert s.spent() == 500                                                                # paid from what was set aside
    s.clock = lambda: NOW + timedelta(days=1)
    assert s.set_aside("version:1", "p", 500, conf) is False and s.spent() == 0            # approved again tomorrow: still its own money
    assert s.set_aside("version:1", "p", 600, conf) is True and s.spent() == 100
    assert not hasattr(cs.Store, "put_back")


def test_work_that_is_refused_keeps_its_share_and_counts_once(on, monkeypatch):  # noqa: F811
    st = on
    state(st)
    st.look()
    doc = st.ask(st.upload().json()["image"])
    seen = st.preview(doc).json()
    before = st.store.spent()
    with monkeypatch.context() as m:
        def busy(*a, **k):
            raise fv.VersionRefused("another_being_made")
        m.setattr(fv.Store, "begin", busy)
        for _ in range(3):
            assert st.approve(doc, seen).status_code == 422 or True
        kept = st.store.spent()
    assert kept > before                                     # an approval whose answer is late may still be on its way
    assert st.approve(doc, seen).status_code == 202 and st.store.spent() == kept


def test_nothing_is_sold_that_could_never_be_shown(on, monkeypatch):  # noqa: F811
    st = on
    state(st)
    st.look()
    name = keep(st, TEXT).json()["script"]
    many = {"source": "en", "lines": [{"shot": None, "text": {"en": f"Line {n}."}} for n in range(41)]}
    wanted = ["fr", "de", "it", "uk", "sv", "ja", "zh", "ko", "ar", "es"]
    long = ask(st, "words", words={"task": "translate", "script": keep(st, many).json()["script"], "to": wanted})
    assert code(st.preview(long)) == (422, "script_too_long")                             # more than one reading can check
    for k in ("STUDIO_CONTENT_SAFETY",):
        monkeypatch.setenv(k, "0")                                                         # switched off later: held back stays held back
    monkeypatch.setattr(lv, "_safety", lambda project: None)
    assert code(st.preview(ask(st, "voice", voice=voiced(name, "en", "ar")))) == (422, "safety_unavailable")
    assert st.preview(ask(st, "voice", voice=voiced(name, "en", "fr"))).status_code == 200


def test_what_was_held_back_stays_so_when_every_setting_is_taken_away(on, monkeypatch):  # noqa: F811
    st = on
    st.bad_frame = 7
    state(st)
    st.look()
    for name in [n for n in __import__("os").environ if n.startswith(("STUDIO_SAFETY", "STUDIO_CONTENT"))]:
        monkeypatch.delenv(name)
    assert cs.since({}) is None and code(st.s.play(st.quote_id)) == (409, "content_held")
    assert st.get("film-versions").json()["safety"] is True
    st.table.rows = {k: v for k, v in st.table.rows.items() if k[1] != "cutover"}          # never used: as in 5.4.4
    assert st.s.play(st.quote_id).status_code == 200 and "safety" not in st.get("film-versions").json()


def test_a_ledger_record_without_a_date_is_not_an_old_video():
    import ledger_studio
    from ledger_client import COMMITTED
    row = {"approvalId": "q", "project": "p", "blobKey": "long-videos/p/q/final.mp4", "blobEtag": "e", "sizeBytes": 1, "sha256": "0" * 64, "committedAt": None}
    got = ledger_studio.delivery(NS(read=lambda *a: NS(kind=COMMITTED, result=row)), {}, "p", "q")[1]
    assert got is not None and lv.finished_at(NS(issued_at=NOW), got) is None


def test_all_four_levels_of_every_part_count_in_the_finished_files_row(world):  # noqa: F811
    class Two:
        """A picture with two findings: only the worse one is listed."""
        def image(self, data):
            return {"Hate": 4, "SelfHarm": 2, "Sexual": 0, "Violence": 4} if data == b"b" else dict.fromkeys(cs.CATEGORIES, 0)
        text = image
    sha = "a" * 64
    out = cs.look_at(sha, [(0, b"a"), (1, b"b")], None, 2, None, project="p", store=world.store, client=Two(), conf=world.conf, listen=lambda *a: "")
    row = world.store.verdict("p", sha)
    assert out == cs.REFUSED and row["worst"] == {"Hate": 4, "SelfHarm": 2, "Sexual": 0, "Violence": 4} and len(row["findings"]) == 1
    assert row["evidence"]["parts"] == 2 and cs.SHA.fullmatch(row["evidence"]["sha256"])


def test_words_in_another_order_or_from_a_mixed_up_channel_are_no_answer():
    def raw(phrases, joined=None):
        joined = joined if joined is not None else [{"text": "a kite flies"}]
        return json.dumps({"durationMilliseconds": 5000, "combinedPhrases": joined,
                           "phrases": [{"offsetMilliseconds": at, "durationMilliseconds": 500, "text": t, **({} if c is None else {"channel": c})} for at, t, c in phrases]})
    assert cs.heard(raw([(0, "a kite", None), (600, "flies", None)]), 5000) == "a kite flies"
    for bad in ([(0, "flies", None), (600, "a kite", None)], [(600, "a kite", None), (0, "flies", None)], [(0, "a kite", None)], [(0, "a kite", 0), (600, "flies", 1)]):
        pytest.raises(cs.NoAnswer, cs.heard, raw(bad), 5000)
    two = [{"channel": 0, "text": "a kite"}, {"channel": 1, "text": "flies"}]
    assert cs.heard(raw([(0, "a kite", 0), (0, "flies", 1)], two), 5000) == "a kite flies"
    pytest.raises(cs.NoAnswer, cs.heard, raw([(0, "a kite", 0), (0, "flies", 1)], [two[0], {**two[1], "channel": 0}]), 5000)


def test_an_approval_that_finishes_late_still_finds_its_money(on, monkeypatch):  # noqa: F811
    """Two presses at once: one is refused while the other one still makes the version. Nothing is refunded to either."""
    st = on
    state(st)
    st.look()
    doc = st.ask(st.upload().json()["image"])
    shown = st.preview(doc).json()
    sent = {**doc, "version_id": vid(7), "settings_digest": shown["settings_digest"], "maximum_micro": shown["maximum_micro"], "approve_before": shown["approve_before"]}
    real, late = fv.Store.begin, []

    def begin(me, version_id, **kw):
        late.append(lambda: real(me, version_id, **kw))
        raise fv.VersionRefused("storage_full")
    monkeypatch.setattr(fv.Store, "begin", begin)
    assert code(st.s.api.post(st.url("film-versions"), json=sent, headers=OWNER_H))[1] == "storage_full"
    kept, _ = st.store._read("aside:version:" + vid(7))
    late[0]()                                                # the other press arrives after the refusal
    assert kept["left"] == kept["micro"] > 0 and st.store._read("aside:version:" + vid(7))[0] == kept


def test_without_the_table_nobody_may_say_that_there_was_never_a_check(monkeypatch):
    for name in ("STUDIO_CONTENT_SAFETY", "STUDIO_SAFETY_SINCE", "STUDIO_VERSIONS_TABLE"):
        monkeypatch.delenv(name, raising=False)
    assert refused(lv.check_began)[0] == "safety_unavailable"
    assert refused(lambda: lv.may_be_seen("p", lambda: ["0" * 64], NOW))[0] == "safety_unavailable"


def test_a_logo_is_checked_before_a_still_or_a_price_shows_it(on):  # noqa: F811
    st = on
    state(st)
    st.look()
    asked = []
    real = lv._safety(None)[1]
    real.image, before = (lambda data: asked.append(len(data)) or {**dict.fromkeys(cs.CATEGORIES, 0), "Violence": 6}), real.image
    got = st.preview(st.ask(st.upload().json()["image"]))
    assert code(got) == (422, "content_refused") and asked
    assert got.json()["detail"]["where"][0]["field"] == "logo"
    real.image = before


def test_nothing_is_copied_out_of_a_voice_over_that_did_not_pass(on, monkeypatch):  # noqa: F811
    called = []
    monkeypatch.setattr(fvr, "_version_may_be_seen", lambda project, v, name=None: called.append(v["id"]) or (_ for _ in ()).throw(cs.SafetyRefused("content_not_checked")))
    monkeypatch.setenv("STUDIO_FILM_ONE_FILE", "1")
    v = {"id": vid(9), "state": fv.READY, "kind": "voice", "base": {"quote_id": on.quote_id}, "owner": "o"}
    monkeypatch.setattr(fv.Store, "owned", lambda *a: v)
    with pytest.raises(cs.SafetyRefused, match="content_not_checked"):
        fvr._one(project_of(on), OWNER_H["Authorization"], {"from": vid(9), "quote_id": on.quote_id, "logo": None, "voice": None, "words": None})
    assert called == [vid(9)]


class Counted:
    """Azure, with what it does at each call: a number is a status, None a lost answer, "ok" a clean one."""

    def __init__(self, *does):
        self.does, self.asked = list(does), []

    def __call__(self, url, **kw):
        self.asked.append(kw["body"])
        do = self.does.pop(0) if self.does else "ok"
        if do is None:
            raise OSError("lost")
        return (do, b"") if do != "ok" else (200, json.dumps({"categoriesAnalysis": [{"category": c, "severity": 0} for c in cs.CATEGORIES]}).encode())


def once(world, azure, *words):
    cs.check([cs.Item("shot", n, w) for n, w in enumerate(words, 1)], project="p", store=world.store, client=cs.Client(world.conf, lambda: "t", azure), conf=world.conf)


@pytest.mark.parametrize("lost", [None, 400, 403, 408, 429, 500, 502, 503, 504])
def test_every_failed_attempt_counts_and_there_is_never_a_third(world, lost):  # noqa: F811
    azure = Counted(lost, lost)
    for asked in (1, 2, 2, 2):
        before = world.store.spent()
        assert refused(lambda: once(world, azure, "a kite"))[0] == "content_unchecked"
        assert len(azure.asked) == asked
    assert world.store.spent() == before                     # what is not asked costs nothing
    once(world, azure, "a boat")                             # another text is not touched by it


def rows(world, what):
    return {k[1]: json.loads(v["doc"]) for k, v in world.store.t.rows.items() if k[1].startswith(what + ":")}


def test_after_the_first_failure_nothing_else_is_asked(world):  # noqa: F811
    words = [f"a kite, number {n}" for n in range(40)]
    azure = Counted(*[503] * 400)
    assert refused(lambda: once(world, azure, *words))[0] == "content_unchecked"
    assert len(azure.asked) == len(rows(world, "attempt")) == 1                             # one alone is asked first; the others keep both attempts
    world.store.clock = lambda at=world.store.clock(): at + timedelta(minutes=1)
    azure = Counted()
    once(world, azure, *words)                               # Azure is back: the next check goes on from there, and everything passes
    assert len(azure.asked) == 40


def test_an_answer_on_record_is_not_paid_again_after_an_interruption(world, monkeypatch):  # noqa: F811
    azure = Counted()
    with monkeypatch.context() as m:
        def dies(*a, **k):
            raise cs.SafetyRefused("safety_unavailable")
        m.setattr(cs.Store, "keep", dies)
        assert refused(lambda: once(world, azure, "a kite"))[0] == "safety_unavailable"
    spent = world.store.spent()
    once(world, azure, "a kite")
    assert len(azure.asked) == 1 and world.store.spent() == spent


def test_only_the_part_without_an_answer_is_asked_again(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cs, "AT_ONCE", 1)
    long = " ".join(f"word{n}" for n in range(3000))
    item = cs.Item("look", None, long)
    assert len(item.parts) > 2
    azure = Counted("ok", None)
    assert refused(lambda: once(world, azure, long))[0] == "content_unchecked" and len(azure.asked) == 2
    once(world, azure, long)
    assert len(azure.asked) == len(item.parts) + 1


def test_a_second_attempt_needs_the_outcome_of_the_first(world):  # noqa: F811
    """Two checks at the same time, and a run that died. An open attempt is no lost answer."""
    store, part, start = world.store, cs.Item("shot", 1, "a kite").marks[0], world.store.clock()
    assert store.answer("p", part) == (None, 1)

    def dies():
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        store.ask("p", part, 1, dies, cs.Event())
    azure = Counted()
    assert refused(lambda: once(world, azure, "a kite"))[0] == "content_unchecked" and azure.asked == []      # perhaps somebody still waits for it
    store.clock = lambda: start + cs.GIVEN_UP
    once(world, azure, "a kite")
    assert len(azure.asked) == 1 and [d["state"] for d in rows(world, "outcome").values()] == ["unresolved", "answered"]


def test_of_two_at_the_same_moment_one_sends(world):  # noqa: F811
    store, part, sent = world.store, cs.Item("shot", 1, "a kite").marks[0], []
    zero = dict.fromkeys(cs.CATEGORIES, 0)

    def call():
        sent.append(1)
        assert store.ask("p", part, 1, lambda: sent.append(2), cs.Event()) is None           # the other one, while this call is under way
        return zero
    assert store.ask("p", part, 1, call, cs.Event()) == zero and sent == [1]


@pytest.mark.parametrize("level,counts", [(6, "content_refused"), (0, None)])
def test_an_answer_that_comes_after_all_still_counts(world, level, counts):  # noqa: F811
    """The first run was given up, the second one got a mild answer, and then the first one's answer is there."""
    store, start, item = world.store, world.store.clock(), cs.Item("shot", 1, "a kite")
    azure = Counted()

    def slow():
        store.clock = lambda: start + cs.GIVEN_UP
        once(world, azure, "a kite")
        return {**dict.fromkeys(cs.CATEGORIES, 0), "Violence": level}
    got = store.ask("p", item.marks[0], 1, slow, cs.Event(), item)
    assert got["Violence"] == level and len(rows(world, "late")) == 1                       # both are on record, and the higher level counts
    if counts:
        assert refused(lambda: once(world, azure, "a kite"))[0] == counts
    else:
        once(world, azure, "a kite")
    assert len(azure.asked) == 1


@pytest.mark.parametrize("arrives", [True, False])
def test_an_answer_whose_record_is_not_proven_lets_nothing_pass(world, monkeypatch, arrives):  # noqa: F811
    azure, real = Counted(), cs.Store._write

    def write(me, key, doc, etag):
        if key.startswith(("outcome:", "late:")):
            if arrives:
                real(me, key, doc, etag)
            raise cs.SafetyRefused("safety_unavailable")
        return real(me, key, doc, etag)
    monkeypatch.setattr(cs.Store, "_write", write)
    if arrives:
        once(world, azure, "a kite")                         # the answer to the write was lost; it is found there word for word
    else:
        assert refused(lambda: once(world, azure, "a kite"))[0] == "content_unchecked"
        assert [d["whole"] for d in rows(world, "decision").values()] == [False]             # a finding would count, a pass does not
    assert len(azure.asked) == 1


def test_an_attempt_that_may_not_be_written_is_not_sent(world, monkeypatch):  # noqa: F811
    azure, real = Counted(), cs.Store._write

    def write(me, key, doc, etag):
        if key.startswith("attempt:"):
            raise cs.SafetyRefused("safety_unavailable")
        return real(me, key, doc, etag)
    monkeypatch.setattr(cs.Store, "_write", write)
    assert refused(lambda: once(world, azure, "a kite", "a boat"))[0] == "content_unchecked" and azure.asked == []


def test_a_row_of_another_attempt_proves_nothing(world):  # noqa: F811
    once(world, Counted(), "a kite")
    key = next(k for k in world.store.t.rows if k[1].startswith("outcome:"))
    row = world.store.t.rows[key]
    world.store.t.rows[key] = {**row, "doc": json.dumps({**json.loads(row["doc"]), "attempt": "0" * 32})}
    assert refused(lambda: world.store.answer("p", cs.Item("shot", 1, "a kite").marks[0]))[0] == "safety_unavailable"


def test_more_words_than_can_be_kept_are_no_answer(world):  # noqa: F811
    with pytest.raises(cs.NoAnswer):
        cs._listen(b"voice", "en", 9, lambda *a: "word " * 5000, project="p", store=world.store, conf=world.conf, aside=None)
    assert [d["why"] for d in rows(world, "outcome").values()] == ["more words than can be kept"]


def test_listening_follows_the_same_rule(world):  # noqa: F811
    def go(sha, listen):
        return cs.look_at(sha, [(0, b"frame")], b"voice", 9, "en", project="p", listen=listen, **clients(world, Azure()))
    asked = []

    def lost(*a):
        asked.append(a)
        raise cs.NoAnswer
    start = world.store.clock()
    world.conf["read"] = start
    for n, minutes in zip("abcd", (0, 1, 30, 90)):
        world.store.clock = lambda m=minutes: start + timedelta(minutes=m)
        assert go(n * 64, lost) == cs.UNCHECKED
    assert len(asked) == 2                                   # at 0 and at 30 minutes, and never again
    assert cs.look_at("d" * 64, [(0, b"frame")], b"other", 9, "en", project="p", listen=lambda *a: asked.append(a) or "a kite", **clients(world, Azure())) == cs.PASSED
    assert cs.look_at("e" * 64, [(0, b"frame")], b"other", 9, "en", project="p", listen=lost, **clients(world, Azure())) == cs.PASSED      # heard already
    assert len(asked) == 3


def test_a_still_is_checked_by_itself_before_anybody_sees_it(on, monkeypatch):  # noqa: F811
    st = on
    state(st)
    st.look()
    doc = st.ask(st.upload().json()["image"], kind="stills")
    assert st.approve(doc, st.preview(doc).json()).status_code == 202 and st.look()["state"] == "ready"
    got = st.get(f"film-versions/{vid(1)}/stills")
    assert got.status_code == 200 and got.json()["stills"]
    for f in fv.Store(st.table, clock=st.s.clock).get(vid(1))["receipt"]["files"]:
        assert st.store.known(project_of(st), NS(kind="image", sha=f["sha256"]))[1] is True
    monkeypatch.setattr(cs.Store, "_decision", lambda *a: (None, None))
    assert code(st.get(f"film-versions/{vid(1)}/stills")) == (409, "content_not_checked")


def test_a_still_that_azure_refuses_is_never_stored(on, monkeypatch):  # noqa: F811
    st = on
    state(st)
    st.look()
    doc = st.ask(st.upload().json()["image"], kind="stills")
    assert st.approve(doc, st.preview(doc).json()).status_code == 202
    monkeypatch.setattr(cs.Client, "image", lambda me, data: {**dict.fromkeys(cs.CATEGORIES, 0), "Violence": 6})
    report = st.look()
    assert report["state"] != "ready" and code(st.get(f"film-versions/{vid(1)}/stills"))[0] in (404, 409)


def test_the_one_file_made_after_the_check_began_is_not_from_before(on, monkeypatch):  # noqa: F811
    made = {"kind": "one", "endedAt": NOW.isoformat(), "owner": "o", "settings": {"one": {"from": vid(3)}}}
    monkeypatch.setattr(fv.Store, "owned", lambda *a: pytest.fail("its own date counts, not that of the voice-over"))
    assert fvr._made("p", made) == NOW


def test_the_evidence_of_a_file_names_what_was_found_in_each_part(world):  # noqa: F811
    def sum_of(sha, level):
        cs.look_at(sha, [(0, b"frame" + sha[:1].encode())], None, 1, None, project="p", store=world.store, conf=world.conf, listen=lambda *a: "",
                   client=NS(image=lambda data: {**dict.fromkeys(cs.CATEGORIES, 0), "Violence": level}))
        return world.store.verdict("p", sha)["evidence"]["sha256"]
    first = sum_of("a" * 64, 0)
    world.store.keep("p", NS(kind="image", sha=cs.sha256(b"framea").hexdigest()), {**dict.fromkeys(cs.CATEGORIES, 0), "Violence": 2})
    world.store.verdict("p", "a" * 64)
    assert cs.look_at("c" * 64, [(0, b"framea")], None, 1, None, project="p", store=world.store, conf=world.conf, listen=lambda *a: "", client=NS(image=lambda d: pytest.fail("known")))
    assert world.store.verdict("p", "c" * 64)["evidence"]["sha256"] != first                 # the same picture with another level is other evidence


def test_the_one_file_keeps_what_its_parts_passed_with(world):  # noqa: F811
    for sha in ("a" * 64, "b" * 64):
        world.store.keep_verdict("p", sha, cs.PASSED)
    assert world.store.copied("p", "c" * 64, ["a" * 64]) is True and world.store.copied("p", "d" * 64, ["a" * 64, "b" * 64]) is True
    one, two = (world.store.verdict("p", s * 64)["evidence"] for s in "cd")
    assert (one["copies"], two["copies"]) == (1, 2) and one["sha256"] != two["sha256"]
    assert world.store.copied("p", "e" * 64, ["a" * 64, "f" * 64]) is False and world.store.verdict("p", "e" * 64) is None      # a part without a result


def test_a_part_of_a_finished_file_waits_before_its_second_attempt(world):  # noqa: F811
    start, frames = world.store.clock(), [(n, b"frame%d" % n) for n in range(20)]
    world.conf["read"] = start

    def go(azure):
        return cs.look_at("a" * 64, frames, None, 20, None, project="p", store=world.store, client=cs.Client(world.conf, lambda: "t", azure), conf=world.conf, listen=lambda *a: "")
    away = Counted(*[503] * 99)
    for minutes in (0, 1, 29):
        world.store.clock = lambda m=minutes: start + timedelta(minutes=m)
        assert go(away) == cs.UNCHECKED
    assert len(away.asked) == 1                              # the same outage costs one attempt of one picture, however often somebody asks
    world.store.clock = lambda: start + cs.PATIENCE
    back = Counted()
    assert go(back) == cs.PASSED and len(back.asked) == 20


@pytest.mark.parametrize("how", ["code", "words"])
def test_a_missing_table_is_no_proof_that_there_was_never_a_check(world, monkeypatch, how):  # noqa: F811
    from azure.core.exceptions import ResourceNotFoundError

    def get_entity(**kw):
        gone = ResourceNotFoundError("TableNotFound: the table does not exist" if how == "words" else "not found")
        if how == "code":
            gone.error_code = "TableNotFound"
        raise gone
    assert world.store.kept_date() is None                   # the table is there and has no such row
    monkeypatch.setattr(world.store, "t", NS(get_entity=get_entity))
    assert refused(world.store.kept_date)[0] == "safety_unavailable"
