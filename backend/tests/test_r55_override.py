"""Release 5.5 (R259): ADMIN's override, one exact item at a time. Azure and the fresh sign-in are stand-ins."""
import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[2] / "gateway"))               # GitHub's run has only the backend on its path

import json
import sys
from datetime import timedelta
from types import ModuleType, SimpleNamespace

import pytest

import content_safety as cs
import film_override_routes as routes
import r53_synthetic
from studio_durable_gateway import app as gw, versions as gwv
from test_r54_part2 import OTHER_H, OWNER_H
from test_r54_part3 import make, studio  # noqa: F401
from test_r55_content_safety import BAD, Azure, refused, run, world  # noqa: F401
from test_r55_finished_safety import code, on, state, wish  # noqa: F401

WHY, ws = "A kite, not a weapon.", r53_synthetic.ws


@pytest.fixture
def signed(monkeypatch):
    """Lane 3's check, as a stand-in with the agreed shape."""
    mod = ModuleType("fresh_sign_in")
    mod.NotFresh, mod.who, mod.times, mod.same = type("NotFresh", (Exception,), {}), None, 0, False

    def proven_sign_in(project, headers):
        if mod.who is None:
            raise mod.NotFresh
        mod.times += not mod.same                                  # ``same``: the page sends the token of the last sign-in again
        return mod.who, SimpleNamespace(sign_in_id=f"sign-in {mod.times}")
    mod.proven_sign_in = proven_sign_in
    monkeypatch.setitem(sys.modules, "fresh_sign_in", mod)
    monkeypatch.setenv("STUDIO_SAFETY_OVERRIDE", "1")
    monkeypatch.setenv("STUDIO_SAFETY_ADMIN", ws.OWNER_OID)
    return mod


@pytest.fixture
def held(on, signed):  # noqa: F811
    on.bad_frame = 7
    state(on)
    assert on.look()["state"] == "ready"
    got = wish(on).json()
    assert got["state"] == "refused" and len(got["may_release"]) == 1
    on.item, on.signed = got["may_release"][0]["item"], signed
    on.owner = next(iter(on.store.t.rows.values()))["project"] and on.s.bearers[OWNER_H["Authorization"]]
    return on


def view(st, item=None, headers=OWNER_H, version=None):
    doc = {"quote_id": st.quote_id, "version_id": version, "item": item or st.item}
    got = st.s.api.post(st.url("film-viewings"), json=doc, headers=headers)
    if got.status_code == 201:
        assert gwv.payload_ok("lv-viewing", doc) and gwv.receipt("lv-viewing", got.json(), doc) == got.json()
    return got


def let_go(st, viewing, item=None, reason=WHY, headers=OWNER_H, looked=True):
    return st.s.api.post(st.url(f"film-viewings/{viewing}/release"), json={"item": item or st.item, "reason": reason, "looked": looked}, headers=headers)


def test_two_steps_release_exactly_the_file_that_was_looked_at(held):
    st, s = held, held.s
    money, posts = s.money(), s.fal.posts
    assert code(view(st)) == (422, "sign_in_again")
    st.signed.who = st.owner
    begun = view(st)
    assert begun.status_code == 201
    one = begun.json()["viewing_id"]
    assert code(let_go(st, one)) == (422, "override_not_allowed")                                        # nothing was looked at yet
    assert view(st, headers=OTHER_H).status_code == 403 == st.get(f"film-viewings/{one}/video", headers=OTHER_H).status_code
    assert st.get(f"film-viewings/{one}/video", Range="bytes=0-99").status_code == 206
    assert code(let_go(st, one)) == (422, "override_not_allowed")                                        # only a part of it was sent
    seen = st.get(f"film-viewings/{one}/video")
    assert seen.status_code == 200 and "no-store" in seen.headers["cache-control"] and cs.sha256(seen.content).hexdigest() == st.item
    assert code(s.play(st.quote_id)) == (409, "content_held")                                            # looking releases nothing
    for reason in ("", "  ", "ab", "x" * 301, "a\nb", 5, None):
        assert code(let_go(st, one, reason=reason)) == (422, "override_not_allowed")
    assert code(let_go(st, one, item="0" * 64)) == (422, "override_not_allowed")
    for word in (False, None, 1, "yes"):
        assert code(let_go(st, one, looked=word)) == (422, "override_not_allowed")                       # without ADMIN's word
    st.signed.who = None                                                                                 # the sign-in that opened it covers this step
    done = let_go(st, one)
    assert done.status_code == 200 and gwv.receipt("lv-film-release", done.json(), {"item": st.item, "reason": WHY, "looked": True})
    assert code(let_go(st, one)) == (409, "viewing_over") == code(st.get(f"film-viewings/{one}/video"))  # once, and then it is over
    assert s.play(st.quote_id).status_code == 200 and state(st) == "released"
    st.signed.who = st.owner
    assert code(view(st)) == (422, "override_not_allowed")                                               # there is nothing left to release
    assert (s.money(), s.fal.posts) == (money, posts)
    row = st.store._read(f"release:{st.url('').split('/')[2]}:{cs.POLICY}:{st.item}")[0]
    assert (row["who"], row["reason"], row["sha256"], row["levels"]["Violence"], row["policy"]) == (st.owner, WHY, st.item, 4, cs.POLICY) and row["at"]


def test_a_session_ends_by_itself_and_belongs_to_one_person(held):
    st = held
    st.signed.who = st.owner
    one, bearer = view(st).json()["viewing_id"], routes._bearer(OWNER_H["Authorization"])
    with pytest.raises(cs.SafetyRefused, match="viewing_over"):
        st.store.look(st.url("").split("/")[2], one, who="somebody else", bearer=bearer)
    with pytest.raises(cs.SafetyRefused, match="viewing_over"):
        st.store.look("another project", one, who=st.owner, bearer=bearer)
    clock = st.store.clock
    st.store.clock = lambda: clock() + cs.VIEWING
    with pytest.raises(cs.SafetyRefused, match="viewing_over"):
        st.store.look(st.url("").split("/")[2], one, who=st.owner, bearer=bearer)
    st.signed.who = "another owner"
    assert code(view(st)) == (422, "sign_in_again")                                                      # a fresh sign-in of somebody else


def test_switched_off_or_without_the_sign_in_check_nothing_is_offered(held, monkeypatch):
    st = held
    st.signed.who = st.owner
    one = view(st).json()["viewing_id"]
    monkeypatch.setitem(sys.modules, "fresh_sign_in", None)
    assert code(view(st)) == (422, "override_off")
    monkeypatch.setenv("STUDIO_SAFETY_OVERRIDE", "0")
    assert code(view(st)) == (422, "override_off") == code(st.get(f"film-viewings/{one}/video")) and "may_release" not in wish(st).json()
    assert code(st.s.play(st.quote_id)) == (409, "content_held")


def test_a_released_text_passes_and_one_changed_letter_does_not(world):  # noqa: F811
    conf, s, text = {**world.conf, "override": True}, world.store, BAD + " a red kite"
    def go(words, azure, conf=conf):
        return cs.check([cs.Item("shot", 3, words)], project="p", store=s, client=cs.Client(conf, lambda: "t", azure), conf=conf)
    why, where = refused(lambda: go(text, Azure({"Violence": 4})))
    row = where[0]
    assert why == "content_refused" and row["item"] == cs.sha256(text.encode()).hexdigest() and row["kind"] == "text" and gw._where(where) == {"where": where}
    assert "item" not in refused(lambda: go(text, Azure(), world.conf))[1][0]                             # switched off: the answer is as before
    for args in (("q", "text", row["item"]), ("p", "image", row["item"]), ("p", "text", "0" * 64)):
        assert refused(lambda: s.release_item(*args, who="admin", reason=WHY))[0] == "override_not_allowed"
    s.release_item("p", "text", row["item"], who="admin", reason=WHY)
    s.release_item("p", "text", row["item"], who="admin", reason=WHY)                                     # pressed twice
    go(text, Azure({"Violence": 4}))
    go(text, Azure({"Violence": 4}), world.conf)                                                          # what was released stays released
    assert refused(lambda: go(text + "s", Azure({"Violence": 4})))[0] == "content_refused"
    assert refused(lambda: cs.check([cs.Item("shot", 3, text)], project="q", store=s, client=cs.Client(conf, lambda: "t", Azure({"Violence": 4})), conf=conf))[0] == "content_refused"


@pytest.mark.parametrize("found,may", [({"Violence": 6}, False), ({"Sexual": 4}, False), ({"Sexual": 2}, True), ({"Hate": 4}, True), ({"SelfHarm": 6}, False), ({"Hate": 2, "Sexual": 4}, False)])
def test_no_override_above_a_fixed_limit(world, found, may):  # noqa: F811
    conf, s = {**world.conf, "override": True}, world.store
    _, where = refused(lambda: cs.check([cs.Item("look", None, BAD)], project="p", store=s, client=cs.Client(conf, lambda: "t", Azure(found)), conf=conf))
    sha = cs.sha256(BAD.encode()).hexdigest()
    assert ("item" in where[0]) is may
    if not may:
        assert refused(lambda: s.release_item("p", "text", sha, who="admin", reason=WHY))[0] == "override_not_allowed"
    rows = [{"field": "frame", "number": 1, "language": None, "category": cs.SHOWN[c], "level": v} for c, v in found.items()]
    s.keep_verdict("p", "a" * 64, cs.REFUSED, rows)
    if may:
        assert s.begin_viewing("p", "a" * 64, who="admin", quote="q", version=None, bearer="b")["ends"]
    else:
        assert refused(lambda: s.begin_viewing("p", "a" * 64, who="admin", quote="q", version=None, bearer="b"))[0] == "override_not_allowed"


def test_a_finding_that_is_too_many_to_list_still_counts(world):  # noqa: F811
    many = [{"field": "frame", "number": n, "language": None, "category": "violence", "level": 4} for n in range(1, 61)] + [{"field": "sound", "number": None, "language": "fr", "category": "sexual", "level": 6}]
    world.store.keep_verdict("p", "b" * 64, cs.REFUSED, many)
    assert not world.store.may_be_released("p", "b" * 64)


def test_what_could_not_be_checked_has_no_override(world):  # noqa: F811
    conf = {**world.conf, "override": True}
    _, where = refused(lambda: cs.check([cs.Item("look", None, "a kite")], project="p", store=world.store, client=cs.Client(conf, lambda: "t", Azure(broken=(503, b""))), conf=conf))
    assert "item" not in where[0]
    world.store.keep_verdict("p", "c" * 64, cs.UNCHECKED)
    assert refused(lambda: world.store.begin_viewing("p", "c" * 64, who="admin", quote="q", version=None, bearer="b"))[0] == "override_not_allowed"


def test_the_gateway_refuses_anything_else():
    item = "a" * 64
    assert gwv.payload_ok("lv-item-release", {"kind": "text", "item": item, "reason": WHY}) and not gwv.payload_ok("lv-item-release", {"kind": "film", "item": item, "reason": WHY})
    assert gwv.payload_ok("lv-film-release", {"item": item, "reason": WHY, "looked": True})
    for bad in ({"item": "x", "reason": WHY, "looked": True}, {"item": item, "reason": "", "looked": True}, {"item": item, "reason": WHY, "looked": True, "who": "me"}, {"item": item, "looked": True}, {"item": item, "reason": WHY},
                {"item": item, "reason": WHY, "looked": False}, {"item": item, "reason": WHY, "looked": 1}):
        assert not gwv.payload_ok("lv-film-release", bad)
    row = {"field": "shot", "number": 1, "language": None, "category": "hate", "level": 2, "item": item, "kind": "text"}
    assert gw._where([row]) == {"where": [row]}
    for bad in ({"item": "x"}, {"kind": "film"}, {"text": "x"}, {"category": None, "level": None}):
        assert gw._where([{**row, **bad}]) == {}
    assert timedelta(0) < cs.VIEWING <= timedelta(minutes=30)


def test_a_finding_beside_a_part_that_could_not_be_checked_is_not_releasable_until_all_is_checked(on, signed):  # noqa: F811
    st = on
    signed.who = st.s.bearers[OWNER_H["Authorization"]]
    st.bad_frame, st.azure_safe.found = 3, {**dict.fromkeys(cs.CATEGORIES, 0), "Violence": 4}
    real, lost, found = cs.Client.image, [True], []

    def image(me, data):
        if lost and found:                                             # the picture after the finding has no answer
            raise cs.NoAnswer
        found.extend([1] * (BAD.encode() in data))
        return real(me, data)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(cs, "AT_ONCE", 1)
        m.setattr(cs.Client, "image", image)
        state(st)
        assert st.look()["state"] == "ready"
        got = wish(st).json()
        assert (got["state"], got["may_release"], got["incomplete"]) == ("refused", [], True)
        assert code(st.s.play(st.quote_id)) == (409, "content_held")
        lost.clear()
        st.s.clock.t += cs.PATIENCE
        st.bad_frame = None                                            # even if the next look finds nothing: what was refused stays refused
        assert state(st, again=True) == "checking" and st.look()["state"] == "ready"
    got = wish(st).json()
    assert got["state"] == "refused" and len(got["may_release"]) == 1 and got["incomplete"] is False and got["findings"]


# ------------------------------------------------------------------ 5.5-V10, round 2 (January 1, 2027)
def test_only_the_named_admin_looks_and_releases_at_every_step(held, monkeypatch):
    st = held
    st.signed.who = st.owner
    one = view(st).json()["viewing_id"]
    for other in ("", "x", ws.OWNER_OID.upper() + " ", "00000000-0000-0000-0000-0000000000aa"):           # an owner who is not ADMIN, or nobody is named
        monkeypatch.setenv("STUDIO_SAFETY_ADMIN", other)
        assert code(view(st)) == code(st.get(f"film-viewings/{one}/video")) == code(let_go(st, one)) == (422, "override_not_allowed")
    monkeypatch.setenv("STUDIO_SAFETY_ADMIN", ws.OWNER_OID)
    assert st.get(f"film-viewings/{one}/video").status_code == 200 == let_go(st, one).status_code


def test_another_token_of_the_same_admin_sees_and_releases_nothing(held):
    st, newer = held, {"Authorization": "Bearer a-newer-token"}
    st.s.bearers[newer["Authorization"]] = st.signed.who = st.owner
    one = view(st).json()["viewing_id"]
    assert code(st.get(f"film-viewings/{one}/video", headers=newer)) == (409, "viewing_over") == code(let_go(st, one, headers=newer))
    row = next(json.loads(r["doc"]) for k, r in st.store.t.rows.items() if k[1].startswith("viewing:"))
    assert OWNER_H["Authorization"].split()[1] not in json.dumps(row) and row["bearer"] == routes._bearer(OWNER_H["Authorization"])


def test_the_look_breaks_off_when_its_time_is_over(monkeypatch):
    import asyncio
    told, went = [], []

    async def parts():
        for n in range(4):
            yield n

    def open_():
        if len(went) >= 2:
            raise cs.SafetyRefused("viewing_over")

    async def run_it(arrived):
        async for p in routes._told(parts(), open_, arrived):
            went.append(p)
    monkeypatch.setattr(routes, "ASK_AGAIN", 0)
    with pytest.raises(cs.SafetyRefused):
        asyncio.run(run_it(lambda: told.append(1)))
    assert went == [0, 1] and told == []
