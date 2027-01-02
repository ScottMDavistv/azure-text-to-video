"""Release 5.5, content safety: an answer that arrives after something already passed (V10, round 5). The first attempt was given up, the
second one passed the file, and then the first one's answer is there after all. Nothing that passed with less may go on counting."""
import json
import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[2] / "gateway"))               # GitHub's run has only the backend on its path

from datetime import timedelta

import pytest

import content_safety as cs
import long_video_routes as lv
from test_r54_part2 import OWNER_H, show, vid
from test_r54_part3 import TEXT, ask, keep, make, studio, voiced  # noqa: F401
from test_r55_finished_safety import on, state  # noqa: F401
from test_r55_content_safety import SAFE, refused, world  # noqa: F401

BAD = {**SAFE, "Violence": 6}
SHA, COPY = "a" * 64, "c" * 64


class Azure:
    """Every picture and text is clean, unless ``bad`` holds it. Counts what it is asked."""

    def __init__(self, *bad):
        self.bad, self.asked = bad, []

    def _ask(self, data):
        self.asked.append(data)
        return BAD if data in self.bad else SAFE
    text = image = _ask


def rows(w, what):
    return {k[1]: json.loads(v["doc"]) for k, v in w.store.t.rows.items() if k[1].startswith(what + ":")}


def project_of(st):
    return st.url("").split("/")[2]


def look(w, azure, listen=lambda *a: "", sound=None, language=None, sha=SHA, **kw):
    return cs.look_at(sha, [(0, b"one"), (1, b"two")], sound, 2, language, project="p", store=w.store, client=azure, conf=w.conf, listen=listen, **kw)


def overtaken(w, part, now, item=None, then=None):
    """The first attempt for ``part`` hangs until it is given up; ``then`` runs meanwhile; then it answers ``now`` after all."""
    start = w.store.clock()

    def slow():
        w.store.clock = lambda: start + cs.PATIENCE
        w.conf["read"] = start
        then()
        return now
    w.store.ask("p", part, 1, slow, cs.Event(), item)


def seen(w, sha=SHA):
    return refused(lambda: w.store.may_be_seen("p", [sha]))[0]


@pytest.mark.parametrize("named", [True, False])
def test_a_finding_that_comes_later_ends_a_pass_and_that_of_its_copy(world, named):  # noqa: F811
    azure, item = Azure(), cs.Item("frame", 1, b"one")

    def then():
        assert look(world, azure) == cs.PASSED and world.store.copied("p", COPY, [SHA])
        world.store.may_be_seen("p", [SHA, COPY])
    overtaken(world, item.marks[0], BAD, item if named else None, then)
    asked, spent = len(azure.asked), world.store.spent()
    assert seen(world) == seen(world, COPY) == "content_not_checked"
    assert world.store.copied("p", COPY, [SHA]) is False                                     # the part has no result that counts
    with pytest.raises(cs.SafetyRefused):
        world.store.picture_may_be_seen("p", item.sha)                                       # the picture by itself, at once
    assert look(world, azure) == cs.REFUSED and (len(azure.asked), world.store.spent()) == (asked, spent)      # worked out again from the record: free
    assert seen(world) == "content_held" and seen(world, COPY) == "content_not_checked"
    assert world.store.copied("p", COPY, [SHA]) is True and seen(world, COPY) == "content_held"


def test_a_mild_answer_that_comes_later_asks_for_a_new_look_that_passes_and_costs_nothing(world):  # noqa: F811
    azure, item = Azure(), cs.Item("frame", 1, b"one")
    overtaken(world, item.marks[0], SAFE, item, lambda: look(world, azure))
    asked = len(azure.asked)
    assert seen(world) == "content_not_checked" and look(world, azure) == cs.PASSED and len(azure.asked) == asked
    world.store.may_be_seen("p", [SHA])
    assert look(world, azure) == cs.PASSED                                                   # and it stays


@pytest.mark.parametrize("bad,ends", [(True, cs.REFUSED), (False, cs.PASSED)])
def test_words_that_are_heard_later_are_judged_before_the_file_counts_again(world, bad, ends):  # noqa: F811
    both = " ".join(sorted(["a kite", "a storm"]))
    azure, part = Azure(*([both] if bad else [])), cs._sound_part(b"voice", "en", 2)

    def go():
        return look(world, azure, lambda *a: "a kite", b"voice", "en")
    overtaken(world, part, "a storm", None, lambda: go() == cs.PASSED or pytest.fail("it passes with the first words"))
    assert seen(world) == "content_not_checked" and both not in azure.asked
    assert go() == ends and azure.asked.count(both) == 1


def test_a_second_attempt_that_answers_after_the_first_ones_late_answer_counts_too(world):  # noqa: F811
    """No file passed with the second attempt's answer; it arrives in its ordinary row, and must not be missed for that."""
    azure, item, start, got = Azure(), cs.Item("frame", 1, b"one"), world.store.clock(), []
    world.conf["read"] = start
    with pytest.raises(KeyboardInterrupt):
        world.store.ask("p", item.marks[0], 1, lambda: (_ for _ in ()).throw(KeyboardInterrupt), cs.Event())
    world.store.clock = lambda: start + cs.PATIENCE
    assert world.store.answer("p", item.marks[0]) == (None, 2)                               # given up
    began = world.store._read(world.store._row("attempt", "p", item.marks[0], 1))[0]

    def second_is_slow():
        late = {"project": "p", "attempt": began["id"], "state": "answered", "answer": SAFE, "at": world.store.clock().isoformat()}
        assert world.store._answered(world.store._row("late", "p", item.marks[0], 1), "p", item.marks[0], late)
        got.append(look(world, azure))
        return BAD
    world.store.ask("p", item.marks[0], 2, second_is_slow, cs.Event(), item)
    assert got == [cs.PASSED] and seen(world) == "content_not_checked" and look(world, azure) == cs.REFUSED


def test_a_release_ends_when_something_worse_is_found_later(world):  # noqa: F811
    mild, item = {**SAFE, "Violence": 4}, cs.Item("frame", 1, b"one")
    azure = Azure()
    azure.image = lambda data: mild if data == b"one" else SAFE

    def then():
        assert look(world, azure) == cs.REFUSED
        world.store.release("p", SHA, who="ADMIN", reason="a storm at sea")
        world.store.may_be_seen("p", [SHA])
    overtaken(world, item.marks[0], BAD, item, then)
    assert seen(world) == "content_not_checked" and not world.store.may_be_released("p", SHA)
    assert look(world, azure) == cs.REFUSED and seen(world) == "content_held" and not world.store.may_be_released("p", SHA)      # above the fixed limit now


def test_the_record_of_checked_words_is_joined_too(world):  # noqa: F811
    azure, line = Azure(), cs.Item("line", 1, "a boat", "ar")

    def then():
        cs.check([line], project="p", store=world.store, client=azure, conf=world.conf, passed=[("5" * 64, "ar", "ar")])
        assert look(world, azure, sound=b"voice", language="ar", script="5" * 64) == cs.PASSED
    overtaken(world, line.marks[0], BAD, line, then)
    assert world.store.text_levels("p", "5" * 64, "ar") == BAD and seen(world) == "content_not_checked"
    assert look(world, azure, sound=b"voice", language="ar", script="5" * 64) == cs.REFUSED


def test_what_comes_while_a_file_is_worked_out_leaves_it_open(world, monkeypatch):  # noqa: F811
    azure, item, real = Azure(), cs.Item("frame", 1, b"one"), cs.Store.keep_verdict

    def keep_verdict(me, *a, **k):                               # the answer lands between the last read and the write
        overtaken_now()
        return real(me, *a, **k)
    release = []

    def overtaken_now():
        if release:
            release.pop()()
    start = world.store.clock()
    world.conf["read"] = start
    with pytest.raises(KeyboardInterrupt):
        world.store.ask("p", item.marks[0], 1, lambda: (_ for _ in ()).throw(KeyboardInterrupt), cs.Event())
    began = world.store._read(world.store._row("attempt", "p", item.marks[0], 1))[0]
    world.store.clock = lambda: start + cs.PATIENCE
    world.store.answer("p", item.marks[0])
    world.store.clock = lambda: start + 2 * cs.PATIENCE
    release.append(lambda: world.store._answered(world.store._row("late", "p", item.marks[0], 1), "p", item.marks[0],
                                                 {"project": "p", "attempt": began["id"], "state": "answered", "answer": BAD, "at": began["at"]}))
    monkeypatch.setattr(cs.Store, "keep_verdict", keep_verdict)
    look(world, azure)
    assert not release and seen(world) == "content_not_checked" and look(world, azure) == cs.REFUSED


def other(w, azure):
    return cs.look_at("b" * 64, [(0, b"three")], None, 1, None, project="p", store=w.store, client=azure, conf=w.conf, listen=lambda *a: "")


def test_files_made_from_other_parts_are_not_touched(world):  # noqa: F811
    azure, item = Azure(), cs.Item("frame", 1, b"one")
    overtaken(world, item.marks[0], SAFE, item, lambda: (other(world, azure), look(world, azure)))
    world.store.may_be_seen("p", ["b" * 64])


@pytest.mark.parametrize("answer,ends", [(BAD, cs.REFUSED), (SAFE, cs.PASSED)])
def test_a_full_list_holds_everything_until_it_was_worked_out_again(world, monkeypatch, answer, ends):  # noqa: F811
    """V10, round 6: what the list can no longer name must not stay eligible. Nobody is asked or paid again."""
    azure, item = Azure(), cs.Item("frame", 1, b"one")
    monkeypatch.setattr(cs, "MOST_AGAIN", 0)

    def then():
        assert (other(world, azure), look(world, azure)) == (cs.PASSED, cs.PASSED) and world.store.copied("p", COPY, [SHA])
    overtaken(world, item.marks[0], answer, None, then)
    asked, spent = len(azure.asked), world.store.spent()
    assert len(rows(world, "late")) == 1 and seen(world) == seen(world, COPY) == seen(world, "b" * 64) == "content_not_checked"
    assert world.store.known("p", item) == (answer, True)                                    # a decision is joined with it at once
    assert look(world, azure) == ends and other(world, azure) == cs.PASSED and (len(azure.asked), world.store.spent()) == (asked, spent)
    world.store.may_be_seen("p", ["b" * 64])
    assert ends == cs.REFUSED or world.store.may_be_seen("p", [SHA]) is None
    world.store._commit(world.store._named_again("p", ["image:" + "9" * 64]))                 # and again, each time
    assert seen(world, "b" * 64) == "content_not_checked"


# ------------------------------------------------------------------ before paid work (V10, round 6)
def test_a_check_that_began_earlier_never_passes_what_was_refused_meanwhile(world):  # noqa: F811
    first, second = cs.Item("shot", 1, "a kite"), cs.Item("shot", 2, "a boat")

    class Slow(Azure):
        def text(self, data):
            if data == "a boat":                                     # while this is asked, something worse is recorded about the first one
                world.store.keep("p", first, BAD)
            return super().text(data)
    azure = Slow()

    cs.check([first], project="p", store=world.store, client=azure, conf=world.conf)
    assert refused(lambda: cs.check([first, second], project="p", store=world.store, client=azure, conf=world.conf))[0] == "content_refused"


def test_what_is_admitted_is_what_is_on_record_at_that_moment(world, monkeypatch):  # noqa: F811
    store, item = world.store, cs.Item("shot", 1, "a kite")
    assert refused(lambda: store.admit("p", "film:1", "d", [item]))[0] == "content_unchecked"
    cs.check([item], project="p", store=store, client=Azure(), conf=world.conf)
    store.admit("p", "film:1", "d", [item])
    (first,) = rows(world, "admitted").values()
    assert (first["about"], first["work"], first["items"]) == ("d", "film:1", ["t" + item.sha])
    real = cs.Store._commit

    def lands_first(me, *writes):                                    # something stricter is written between the last read and this write
        if writes[0][0].startswith("admitted:"):
            monkeypatch.setattr(cs.Store, "_commit", real)
            store.keep("p", item, {**SAFE, "Violence": 4})
        return real(me, *writes)
    monkeypatch.setattr(cs.Store, "_commit", lands_first)
    why, where = refused(lambda: store.admit("p", "film:2", "d", [item]))
    assert why == "content_refused" and where[0]["category"] == "violence" and len(rows(world, "admitted")) == 1
    store.release_item("p", "text", item.sha, who="ADMIN", reason="a storm at sea")
    store.admit("p", "film:2", "d", [item])
    assert len({r["sha256"] for r in rows(world, "admitted").values()}) == 2


def test_a_video_is_not_approved_when_a_finding_lands_after_its_check(on, monkeypatch):  # noqa: F811
    import ledger_studio
    st, s = on, on.s
    q, posts, money = s.quote(), s.fal.posts, s.money()
    seen_ = s.preview(q).json()
    item = next(i for i in cs.quote_items(lv._r184_quote(project_of(st), OWNER_H["Authorization"], q["quote_id"]), None) if i.field == "shot")
    real = ledger_studio.check_references

    def late(*a):                                                    # after the check, among the last steps before the approval
        st.store.keep(project_of(st), item, {**SAFE, "Violence": 4})
        return real(*a)
    with monkeypatch.context() as m:
        m.setattr(ledger_studio, "check_references", late)
        got = s.build(q, seen_)
    assert got.status_code == 422 and got.json()["detail"]["code"] == "content_refused" and got.json()["detail"]["where"][0]["category"] == "violence"
    assert s.fal.posts == posts and s.money() == money and not rows(st, "admitted")


def test_a_voice_over_is_not_approved_when_a_finding_lands_after_its_check(on, monkeypatch):  # noqa: F811
    st = on
    state(st)
    st.look()
    doc = ask(st, "voice", voice=voiced(keep(st, TEXT).json()["script"], "en"))
    got = st.preview(doc); assert got.status_code == 200, got.text
    shown, real = got.json(), lv.set_aside
    item = cs.Item("line", 1, TEXT["lines"][0]["text"]["en"], "en")

    def late(*a, **k):
        st.store.keep(project_of(st), item, {**SAFE, "Violence": 4})
        return real(*a, **k)
    with monkeypatch.context() as m:
        m.setattr(lv, "set_aside", late)
        got = st.approve(doc, shown)
    assert got.status_code == 422 and got.json()["detail"]["code"] == "content_refused" and not any("version" in k for k in rows(st, "admitted"))


# ------------------------------------------------------------------ before each paid request (V10, round 7)
def logo_and_voice(st, *codes):
    state(st)
    st.look()
    return ask(st, "voice", voice=voiced(keep(st, TEXT).json()["script"], *codes, captions=False), logo={"image": st.upload().json()["image"], "appearances": [show()]})


@pytest.mark.parametrize("which", ["logo", "line"])
def test_logo_and_words_of_one_version_are_admitted_together(on, monkeypatch, which):  # noqa: F811
    st = on
    doc = logo_and_voice(st, "en")
    shown, real, asked = st.preview(doc).json(), lv.admit, []
    line = cs.Item("line", 1, TEXT["lines"][0]["text"]["en"], "en")

    def late(project, work, about, items, sends=()):                 # right before the one write that stands for all of it
        asked.append({i.kind for i in items})
        bad = next(i for i in items if i.kind == "image") if which == "logo" else line
        have = next(k for k in st.table.rows if k[1] == f"decision:{project}:{cs.POLICY}:{bad.kind}:{bad.sha}")
        st.store._commit((have[1], {**json.loads(st.table.rows[have]["doc"]), "levels": {**SAFE, "Violence": 4}}, st.store._read(have[1])[1]), st.store._named_again(project, [cs._mark((bad.kind, bad.sha))]))
        return real(project, work, about, items, sends)
    with monkeypatch.context() as m:
        m.setattr(lv, "admit", late)
        got = st.approve(doc, shown)
    assert got.status_code == 422 and got.json()["detail"]["code"] == "content_refused" and asked == [{"image", "text"}]
    assert not any("version" in k for k in rows(st, "admitted")) and not st.azure.paid
    assert st.look().get("idle") is True                             # no message, so no run


def worse(st, project, item):
    st.store.keep(project, item, {**SAFE, "Violence": 4})


@pytest.mark.parametrize("when", ["before the first word", "between two sentences"])
@pytest.mark.parametrize("logo", [False, True])
def test_a_finding_after_the_approval_stops_the_next_paid_word(on, when, logo):  # noqa: F811
    st = on
    if logo:
        doc = logo_and_voice(st, "en")
    else:
        state(st)
        st.look()
        doc = ask(st, "voice", voice=voiced(keep(st, TEXT).json()["script"], "en"))
    assert st.approve(doc, st.preview(doc).json()).status_code == 202
    bad, project, real = cs.Item("line", 2, TEXT["lines"][1]["text"]["en"], "en"), project_of(st), st.azure.services
    if when == "before the first word":
        worse(st, project, bad)
    else:
        def services(meter):
            got = real(meter)
            speak = got.speak

            def once_then_worse(*a, **k):
                out = speak(*a, **k)
                worse(st, project, bad)
                return out
            got.speak = once_then_worse
            return got
        st.azure.services = services
    told = st.look()
    assert (told["state"], told["reason"]) == ("failed", "content_refused")
    assert len([c for c in st.azure.paid if c[0] == "speech"]) == (0 if when == "before the first word" else 1)
    st.azure.services = real
    assert st.look().get("idle") is True                             # it is over: no later start asks for anything


def test_a_mild_later_answer_stops_nothing_and_without_an_admission_nothing_is_paid(on):  # noqa: F811
    st = on
    state(st)
    st.look()
    doc = ask(st, "voice", voice=voiced(keep(st, TEXT).json()["script"], "en"))
    assert st.approve(doc, st.preview(doc).json()).status_code == 202
    line, project = cs.Item("line", 1, TEXT["lines"][0]["text"]["en"], "en"), project_of(st)
    assert st.store._commit(st.store._named_again(project, [cs._mark(line.marks[0])]))
    row = next(k for k in st.table.rows if k[1].startswith("admitted:") and ":version:" in k[1])
    kept = st.table.rows.pop(row)
    assert st.look()["reason"] == "content_unchecked" and not st.azure.paid
    st.table.rows[row] = kept
    st.s.clock.t += timedelta(minutes=5)
    assert st.look()["state"] == "ready" and st.azure.paid


@pytest.mark.parametrize("what,why", [("stricter", "input_refused"), ("mild", None), ("gone", "input_not_admitted"), ("other bytes", "input_not_admitted"), ("no table", "input_check_unclear")])
def test_the_rendering_job_looks_once_more_right_before_it_sends(on, monkeypatch, what, why):  # noqa: F811
    import ledger_worker_main as lwm
    st, s = on, on.s
    q, posts, project = s.quote(), s.fal.posts, project_of(st)
    monkeypatch.setattr(lwm, "input_gate", lambda env: lwm.gate_of(st.store))
    assert s.build(q, s.preview(q).json()).status_code == 200
    held, item = s.money(), next(i for i in cs.quote_items(lv._r184_quote(project, OWNER_H["Authorization"], q["quote_id"]), None) if i.field == "shot")
    row = next(k for k in st.table.rows if k[1].startswith("admitted:") and ":film:" in k[1])
    doc = json.loads(st.table.rows[row]["doc"])
    if what == "stricter":
        worse(st, project, item)
    if what == "mild":
        assert st.store._commit(st.store._named_again(project, [cs._mark(item.marks[0])]))
    if what == "gone":
        del st.table.rows[row]
    if what == "other bytes":
        st.table.rows[row] = {**st.table.rows[row], "doc": json.dumps({**doc, "sends": ["0" * 64]})}
    if what == "no table":
        monkeypatch.setattr(lwm, "input_gate", lambda env: lwm.gate_of(None))
    _, report = s.lane()
    if why is None:
        assert s.fal.posts > posts
        return
    assert s.fal.posts == posts and {x["detail"] for x in report["shots"]} == {why} and s.money() == held      # nothing sent, nothing more booked
    s.lane()
    assert s.fal.posts == posts


def test_a_finding_between_the_attempt_and_the_word_to_send_still_stops_it(on, monkeypatch):  # noqa: F811
    import ledger_worker_main as lwm
    st, s = on, on.s
    q, posts, project, looks = s.quote(), s.fal.posts, project_of(st), []
    item = next(i for i in cs.quote_items(lv._r184_quote(project, OWNER_H["Authorization"], q["quote_id"]), None) if i.field == "shot")
    real = lwm.gate_of(st.store)

    def gate(key, payload):
        looks.append(key)
        if len(looks) == 2:                                          # the attempt is on the ledger's record now
            worse(st, project, item)
        return real(key, payload)
    monkeypatch.setattr(lwm, "input_gate", lambda env: gate)
    assert s.build(q, s.preview(q).json()).status_code == 200
    held = s.money()
    _, report = s.lane()
    assert report["shots"][0]["detail"] == "input_refused" and s.fal.posts == posts and s.money() == held
    s.clock.t += timedelta(minutes=20)
    s.lane()
    assert s.fal.posts == posts and s.money() == held                # the unsent attempt is taken back; nothing is sent


def test_the_words_and_their_translation_back_are_judged_together(on, monkeypatch):  # noqa: F811
    """V10, round 8: the version's own words and the job's translations back into English are two admissions, and one question."""
    st = on
    state(st)
    st.look()
    doc = ask(st, "voice", voice=voiced(keep(st, TEXT).json()["script"], "en", "ar"))
    assert st.approve(doc, st.preview(doc).json()).status_code == 202
    project, real, judge, looks = project_of(st), cs.Store.still_admitted, cs.Store._judge, []
    original = cs.Item("line", 1, TEXT["lines"][0]["text"]["en"], "en")

    def still(me, *works, **k):
        looks.append(works)
        if len(works) == 2 and sum(len(w) == 2 for w in looks) == 1:
            st.store._commit(st.store._named_again(project, ["text:" + "9" * 64]))                # something changed, so everything is read again

            def judged(store, project_, items):                      # and while it is read, a word that was read already gets a stricter decision
                monkeypatch.setattr(cs.Store, "_judge", judge)
                got = judge(store, project_, items)
                worse(st, project, original)
                return got
            monkeypatch.setattr(cs.Store, "_judge", judged)
        return real(me, *works, **k)
    monkeypatch.setattr(cs.Store, "still_admitted", still)
    told = st.look()
    assert (told["state"], told["reason"]) == ("failed", "content_refused") and not [c for c in st.azure.paid if c[0] == "speech"]
    assert [c for c in st.azure.paid if c[0] == "translate"] and looks[-1][1].endswith(":english")


def test_unchanged_results_go_on_without_another_question(on):  # noqa: F811
    st = on
    state(st)
    st.look()
    doc = ask(st, "voice", voice=voiced(keep(st, TEXT).json()["script"], "en", "ar"))
    assert st.approve(doc, st.preview(doc).json()).status_code == 202 and st.look()["state"] == "ready"
    work = next(k[1].removeprefix(f"admitted:{cs.POLICY}:") for k in st.table.rows if k[1].startswith("admitted:") and k[1].endswith(":english"))
    asked, spent = len(st.azure_safe.calls), st.store.spent()
    st.store._commit(st.store._named_again(project_of(st), ["text:" + "9" * 64]))
    st.store.still_admitted(work, work.removesuffix(":english"))
    assert (len(st.azure_safe.calls), st.store.spent()) == (asked, spent)
    with pytest.raises(cs.SafetyRefused):
        st.store.still_admitted(work, "version:another")


def test_a_look_that_took_too_long_proves_nothing(on, monkeypatch):  # noqa: F811
    import finishing_job_main as job
    import ledger_worker_main as lwm
    st, s = on, on.s
    state(st)
    st.look()
    doc = ask(st, "voice", voice=voiced(keep(st, TEXT).json()["script"], "en"))
    assert st.approve(doc, st.preview(doc).json()).status_code == 202
    monkeypatch.setattr(job, "LOOK_LASTS", -1)
    assert st.look()["reason"] == "content_unchecked" and not st.azure.paid
    q, posts, now = s.quote(), s.fal.posts, [1000.0]                 # the rendering job: the send window of 20 seconds holds the look too
    assert s.build(q, s.preview(q).json()).status_code == 200
    held = s.money()
    from ledger_worker import run_shot

    def slow():
        now[0] += 21
    monkeypatch.setattr(lwm, "run_shot", lambda *a, **k: run_shot(*a, **{**k, "clock": lambda: now[0], "last": slow}))
    _, report = s.lane()
    assert s.fal.posts == posts and report["shots"][0]["detail"] == "input_check_slow" and s.money() == held


def test_the_rendering_jobs_switch_is_off_or_whole():
    import ledger_worker_main as lwm
    assert lwm.input_gate({}) is None and lwm.input_gate({"LEDGER_INPUT_CHECK": "0"}) is None
    for env in ({"LEDGER_INPUT_CHECK": "1"}, {"LEDGER_INPUT_CHECK": "yes", "STUDIO_VERSIONS_TABLE": "T", "STUDIO_VERSIONS_TABLE_ACCOUNT": "a"}):
        assert lwm.input_gate(env)("item:x:000", b"") == "input_check_unclear"


def test_a_result_without_its_list_of_parts_does_not_count_once_something_came_later(world):  # noqa: F811
    azure, item = Azure(), cs.Item("frame", 1, b"one")
    overtaken(world, item.marks[0], SAFE, item, lambda: cs.look_at("b" * 64, [(0, b"three")], None, 1, None, project="p", store=world.store, client=azure, conf=world.conf, listen=lambda *a: "") and look(world, azure))
    key = next(k for k in world.store.t.rows if k[1].startswith("made-from:") and k[1].endswith("b" * 64))
    del world.store.t.rows[key]
    assert seen(world, "b" * 64) == "content_not_checked"


def test_studio_never_says_passed_for_a_voice_over_with_later_evidence(on, monkeypatch):  # noqa: F811
    st = on
    monkeypatch.setenv("STUDIO_FILM_ONE_FILE", "1")
    state(st)
    st.look()
    doc = ask(st, "voice", voice=voiced(keep(st, TEXT).json()["script"], "en", "fr"))
    assert st.approve(doc, st.preview(doc).json()).status_code == 202 and st.look()["state"] == "ready"
    assert state(st, version=vid(1)) == "checking" and st.look()["state"] == "ready" and state(st, version=vid(1)) == "passed"
    assert all(st.get(f"film-versions/{vid(1)}/file/{one}").status_code == 200 for one in ("en", "fr", "all"))
    row = next(k[1] for k in st.table.rows if k[1].startswith("made-from:") and "sound:" in st.table.rows[k]["doc"])
    project, mark = row.split(":")[1], next(m for m in st.store._read(row)[0]["marks"].split() if m.startswith("image:"))
    assert st.store._commit(st.store._named_again(project, [mark]))                          # what the write of a later answer does
    assert state(st, version=vid(1)) == "unchecked"
    assert {st.get(f"film-versions/{vid(1)}/file/{one}").status_code for one in ("en", "fr", "all")} - {200}
    assert st.get(f"film-versions/{vid(1)}/file/all").status_code != 200
