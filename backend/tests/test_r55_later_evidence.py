"""Release 5.5, content safety: an answer that arrives after something already passed (V10, round 5). The first attempt was given up, the
second one passed the file, and then the first one's answer is there after all. Nothing that passed with less may go on counting."""
import json
import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[2] / "gateway"))               # GitHub's run has only the backend on its path

import pytest

import content_safety as cs
import long_video_routes as lv
from test_r54_part2 import OWNER_H, vid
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
    assert first["about"] == "d" and first["parts"] == 1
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
    shown, real = st.preview(doc).json(), lv.set_aside
    item = cs.Item("line", 1, TEXT["lines"][0]["text"]["en"], "en")

    def late(*a, **k):
        st.store.keep(project_of(st), item, {**SAFE, "Violence": 4})
        return real(*a, **k)
    with monkeypatch.context() as m:
        m.setattr(lv, "set_aside", late)
        got = st.approve(doc, shown)
    assert got.status_code == 422 and got.json()["detail"]["code"] == "content_refused" and not any("version" in k for k in rows(st, "admitted"))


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
