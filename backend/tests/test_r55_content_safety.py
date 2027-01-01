"""Release 5.5: the content check before paid work (R157, R194, R195, R200, R257). Azure is a stand-in; nothing is asked or paid."""
import io
import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest

import content_safety as cs
import long_video_routes as lv
from test_r54_part2 import Table, studio  # noqa: F401
from test_r54_part3 import TEXT, ask, keep, make, studio as voice_studio, voiced  # noqa: F401,F811
from studio_durable_gateway import app as gw

NOW = datetime(2027, 1, 2, 12, tzinfo=timezone.utc)
ENV = {"STUDIO_CONTENT_SAFETY": "1", "STUDIO_SAFETY_HOST": "https://synthetic-safety.cognitiveservices.azure.com", "STUDIO_SAFETY_TEXT_MICRO_PER_THOUSAND": "380000",
       "STUDIO_SAFETY_IMAGE_MICRO_PER_THOUSAND": "750000", "STUDIO_SAFETY_DAILY_MICRO": "1000000", "STUDIO_SAFETY_SOUND_MICRO_PER_HOUR": "660000", "STUDIO_SAFETY_SINCE": "2099-01-01T00:00:00+00:00", "STUDIO_SAFETY_PRICES_READ": NOW.date().isoformat()}
SAFE = dict.fromkeys(cs.CATEGORIES, 0)
BAD = "synthetic-unsafe-words"                                   # the stand-in alone gives it a level; it says nothing by itself


def answer(found):
    return json.dumps({"blocklistsMatch": [], "categoriesAnalysis": [{"category": c, "severity": v} for c, v in found.items()]}).encode()


class Azure:
    """``found``: what a text with BAD or a picture with BAD in it gets; ``broken``: what every call answers instead."""

    def __init__(self, found=None, broken=None):
        self.found, self.broken, self.calls = {**SAFE, **(found or {"Violence": 4})}, broken, []

    def __call__(self, url, *, headers, body, limit, seconds):
        self.calls.append((url, body))
        if isinstance(self.broken, Exception):
            raise self.broken
        if self.broken is not None:
            return self.broken
        doc = json.loads(body)
        text = doc.get("text") or __import__("base64").b64decode(doc["image"]["content"]).decode("latin-1")
        return 200, answer(self.found if BAD in text else SAFE)


@pytest.fixture
def world():
    return NS(store=cs.Store(Table(), clock=lambda: NOW), conf=cs.settings(ENV))


def run(w, azure, *items, project="p", **kw):
    cs.check(list(items), project=project, store=w.store, client=cs.Client(w.conf, lambda: "t", azure), conf=w.conf, **kw)


def refused(call):
    with pytest.raises(cs.SafetyRefused) as got:
        call()
    return str(got.value), got.value.where


@pytest.mark.parametrize("category,level,passes,release", [
    ("Sexual", 0, True, False), ("Sexual", 2, False, True), ("Sexual", 4, False, False), ("Sexual", 6, False, False), ("Hate", 2, False, True), ("Hate", 4, False, True), ("Hate", 6, False, False),
    ("SelfHarm", 2, False, True), ("SelfHarm", 6, False, False), ("Violence", 2, True, False), ("Violence", 4, False, True), ("Violence", 6, False, False)])
def test_the_policy_is_the_one_that_admin_decided(category, level, passes, release):
    found = {**SAFE, category: level}
    assert (cs.judged(found)[0] == cs.PASSED) is passes and cs.overridable(found) is release


@pytest.mark.parametrize("raw", [b"", b"{}", b"null", b"[]", b"x", answer({"Hate": 0, "Sexual": 0, "Violence": 0}), answer({**SAFE, "Hate": 1}), answer({**SAFE, "Hate": None}), answer({**SAFE, "Hate": True}),
                                 answer({**SAFE, "Hate": "0"}), answer({**SAFE, "Hate": -2}), answer({**SAFE, "Hate": 7}), answer({**SAFE, "More": 0}),
                                 json.dumps({"categoriesAnalysis": [{"category": "Hate", "severity": 0}] * 4}).encode()])
def test_an_odd_or_incomplete_answer_never_passes_and_is_no_refusal(world, raw):
    item = cs.Item("shot", 1, "a kite")
    assert refused(lambda: run(world, Azure(broken=(200, raw)), item)) == ("content_unchecked", [{"field": "shot", "number": 1, "language": None, "category": None, "level": None}])
    run(world, Azure(), item)                                       # the same thing is checked again, and passes


@pytest.mark.parametrize("broken", [TimeoutError(), OSError("https://secret"), (429, b""), (500, b""), (401, b""), (302, b"")])
def test_a_service_that_does_not_answer_passes_nothing_and_its_cost_stays_counted(world, broken):
    assert refused(lambda: run(world, Azure(broken=broken), cs.Item("look", None, "a kite")))[0] == "content_unchecked"
    assert world.store.spent() == 380


def test_everything_that_is_wrong_is_said_at_once_without_the_words(world, caplog):
    caplog.set_level(logging.DEBUG)
    items = [cs.Item("shot", 1, "a kite"), cs.Item("shot", 2, BAD), cs.Item("picture", 3, b"\x89PNG" + BAD.encode()), cs.Item("line", 4, "x " + BAD, "fr")]
    code, where = refused(lambda: run(world, Azure({"Sexual": 2, "Violence": 6}), *items))
    assert code == "content_refused" and [(r["field"], r["number"], r["language"], r["category"], r["level"]) for r in where] == [
        ("shot", 2, None, "violence", 6), ("picture", 3, None, "violence", 6), ("line", 4, "fr", "violence", 6)]
    assert BAD not in json.dumps(where) + caplog.text + "".join(r["doc"] for r in world.store.t.rows.values())
    assert gw._where(where) == {"where": where}


def test_a_decision_is_for_exactly_these_bytes_this_project_and_this_policy(world, monkeypatch):
    azure = Azure()
    run(world, azure, cs.Item("shot", 1, "a kite"))
    run(world, azure, cs.Item("line", 9, "a kite", "en"), ask=False)   # the same words elsewhere: known, nothing asked
    assert len(azure.calls) == 1
    assert refused(lambda: run(world, azure, cs.Item("shot", 1, "a kitE"), ask=False))[0] == "content_unchecked"
    assert refused(lambda: run(world, azure, cs.Item("shot", 1, "a kite"), ask=False, project="q"))[0] == "content_unchecked"
    monkeypatch.setattr(cs, "POLICY", "another")
    assert refused(lambda: run(world, azure, cs.Item("shot", 1, "a kite"), ask=False))[0] == "content_unchecked"


def test_a_refusal_is_never_replaced_by_a_milder_answer(world):
    item = cs.Item("shot", 1, BAD)
    refused(lambda: run(world, Azure(), item))
    assert refused(lambda: run(world, Azure({"Violence": 0}), item))[0] == "content_refused"
    assert world.store.keep("p", item, SAFE)[0]["Violence"] == 4


def test_a_changed_row_counts_as_no_decision(world):
    item = cs.Item("shot", 1, "a kite")
    run(world, Azure(), item)
    for row in world.store.t.rows.values():
        doc = json.loads(row["doc"])
        if "levels" in doc:
            row["doc"] = json.dumps({**doc, "sha256": "0" * 64})
    assert refused(lambda: run(world, Azure(), item, ask=False))[0] == "content_unchecked"


def test_the_days_limit_is_counted_before_anything_is_asked(world):
    azure, small = Azure(), {**world.conf, "daily": 800}
    def go(text):
        cs.check([cs.Item("shot", 1, text)], project="p", store=world.store, client=cs.Client(small, lambda: "t", azure), conf=small)
    go("one")
    go("two")
    assert refused(lambda: go("three")) == ("safety_limit_reached", []) and len(azure.calls) == 2
    world.store.clock = lambda: NOW + timedelta(days=1)
    go("three")
    world.store.clock = lambda: NOW + timedelta(days=31)
    assert refused(lambda: go("four"))[0] == "price_too_old"
    go("one")                                                       # what was decided needs no price


def test_long_texts_are_read_whole_and_nothing_hides_on_an_edge():
    text = " ".join(f"word{n}" for n in range(3000))
    parts = cs.pieces(text)
    assert all(len(p) <= cs.PIECE for p in parts) and parts[0] == text[:len(parts[0])] and text.endswith(parts[-1])
    for at in range(0, len(text) - 60, 37):
        assert any(text[at:at + 60] in p for p in parts)
    assert cs.pieces("x" * 2500)[-1].endswith("x") and len(cs.pieces("x" * 1000)) == 1
    for bad in ("", "  ", None, "x" * (cs.MAX_TEXT + 1)):
        with pytest.raises(cs.SafetyRefused):
            cs.pieces(bad)


def test_a_large_picture_is_sent_smaller_but_decided_by_its_own_bytes():
    import os

    from PIL import Image

    import reference_images as ri
    out = io.BytesIO()
    Image.frombytes("RGB", (2048, 2048), os.urandom(2048 * 2048 * 3)).save(out, "JPEG", quality=95, subsampling=0)      # the worst there is: pure noise
    big = out.getvalue()
    item = cs.Item("picture", 1, big, shrink=ri.smaller)
    assert len(big) > cs.MAX_IMAGE >= len(item.parts[0]) and item.data == big and item.sha == cs.sha256(big).hexdigest()
    with Image.open(io.BytesIO(item.parts[0])) as im:
        assert im.size == (1280, 1280) and im.format == "JPEG"
    small = b"\xff\xd8\xffsmall"
    assert cs.Item("picture", 1, small, shrink=None).parts == cs.Item("picture", 1, small, shrink=lambda d: 1 / 0).parts == [small]      # a small one is sent as it is


def test_a_picture_over_azures_limit_is_named_and_never_opened_here():
    assert cs.Item("picture", 2, b"x" * cs.MAX_IMAGE).parts == [b"x" * cs.MAX_IMAGE]
    why, where = refused(lambda: cs.Item("picture", 2, b"x" * (cs.MAX_IMAGE + 1)))
    assert why == "picture_too_large_to_check" and where[0]["number"] == 2 and gw._where(where) == {"where": where}
    assert "PIL" not in open(cs.__file__).read()


@pytest.mark.parametrize("change", [{"STUDIO_SAFETY_HOST": "https://evil.example"}, {"STUDIO_SAFETY_DAILY_MICRO": "0"}, {"STUDIO_SAFETY_TEXT_MICRO_PER_THOUSAND": ""}, {"STUDIO_SAFETY_PRICES_READ": "x"},
                                    {"STUDIO_CONTENT_SAFETY": "yes"}])
def test_a_half_configured_check_stops_work_and_is_never_off(change):
    assert refused(lambda: cs.settings({**ENV, **change}))[0] == "safety_unavailable"
    assert cs.settings({}) is None and cs.settings({"STUDIO_CONTENT_SAFETY": "0"}) is None


# ------------------------------------------------------------------------------- in the real approval paths
@pytest.fixture
def switched_on(monkeypatch):
    def on(st, azure, clock):
        store, conf = cs.Store(st.table, clock=clock), {**cs.settings(ENV), "read": clock()}
        for k, v in ENV.items():
            monkeypatch.setenv(k, v)
        monkeypatch.setattr(lv, "_safety", lambda project: (store, cs.Client(conf, lambda: "t", azure), conf))
        return azure
    return on


def test_a_video_whose_prompt_must_fail_is_never_approved_held_or_sent(studio, switched_on, monkeypatch, capfd):  # noqa: F811
    """ADMIN, Dec 31: a prompt that must fail goes through the real path: refused, with its reason, no hold, nothing to Fal."""
    s = studio.s
    azure, posts, money = switched_on(studio, Azure(), s.clock), s.fal.posts, s.money()
    good = s.quote()
    assert s.preview(good).status_code == 200 and azure.calls               # a harmless one passes
    import long_video_routes
    real = long_video_routes._r184_quote

    def with_bad(*a, **k):
        from dataclasses import replace
        q = real(*a, **k)
        return replace(q, shots=tuple(replace(x, prompt=x.prompt + " " + BAD) if n == 1 else x for n, x in enumerate(q.shots)))
    seen = s.preview(good).json()
    monkeypatch.setattr(long_video_routes, "_r184_quote", with_bad)
    for got in (s.preview(good), s.build(good, seen)):
        assert got.status_code == 422, got.text
        detail = got.json()["detail"]
        assert detail["code"] == "content_refused" and detail["where"] and {(r["field"], r["number"], r["category"], r["level"]) for r in detail["where"]} == {("shot", 2, "violence", 4)}
    assert s.fal.posts == posts and s.money() == money
    out = capfd.readouterr()
    assert BAD not in out.out + out.err


def test_a_voice_over_is_checked_in_every_language_before_its_price(voice_studio, switched_on):  # noqa: F811
    st = voice_studio
    bad = json.loads(json.dumps(TEXT))
    bad["lines"][1]["text"]["fr"] += " " + BAD
    azure = switched_on(st, Azure({"Hate": 2}), st.s.clock)
    two = ask(st, "voice", voice=voiced(keep(st, bad).json()["script"], "en", "fr"))
    got = st.preview(two)
    assert got.status_code == 422 and got.json()["detail"] == {"code": "content_refused", "where": [{"field": "line", "number": 2, "language": "fr", "category": "hate", "level": 2}]}
    fine = ask(st, "voice", voice=voiced(two["voice"]["script"], "en"))
    seen = st.preview(fine)
    n = len(azure.calls)
    assert seen.status_code == 200 and st.approve(fine, seen.json()).status_code == 202 and len(azure.calls) == n      # the approval only reads the decisions
    assert "speech" not in st.azure


@pytest.mark.parametrize("found,state,reason,spoken", [(None, "ready", None, True), ({"Sexual": 2}, "failed", "content_refused", False)])
def test_arabic_is_also_checked_in_english_before_anything_is_spoken(voice_studio, switched_on, monkeypatch, found, state, reason, spoken):  # noqa: F811
    st = voice_studio
    plain = ask(st, "voice", voice=voiced(keep(st, TEXT).json()["script"], "en", "ar"))
    before = st.preview(plain).json()["settings"]["units"]
    azure = switched_on(st, Azure(found, None), st.s.clock)
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
        monkeypatch.setitem(st.env, k, v)
    seen = st.preview(plain)
    st.checked("lv-version-preview", seen, plain)
    words = [x["text"]["ar"] for x in TEXT["lines"]]
    assert seen.json()["settings"]["units"] == {**before, "translate": sum(map(len, words))}
    assert st.approve(plain, seen.json()).status_code == 202
    if found:                                                       # the harm shows only in English
        azure.found, real = {**SAFE, **found}, Azure.__call__
        monkeypatch.setattr(Azure, "__call__", lambda me, url, **kw: (200, answer(me.found)) if b"[en]" in kw["body"] else real(me, url, **kw))
    store, client, conf = lv._safety("p")
    report = st.run(services=st.azure.services, safety=lambda project, items, passed=(): cs.check(items, project=project, store=store, client=client, conf=conf, passed=passed))[1]
    assert (report["state"], report.get("reason")) == (state, reason) and ("speech" in st.azure) is spoken
    st.checked("lv-version-read", st.get("film-versions/" + seen.json().get("version_id", __import__("test_r54_part2").vid(1))))


def test_without_an_answer_the_run_ends_unspoken_and_the_next_one_may_go_on(voice_studio, switched_on, monkeypatch):  # noqa: F811
    st = voice_studio
    switched_on(st, Azure(), st.s.clock)
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
        monkeypatch.setitem(st.env, k, v)
    doc = ask(st, "voice", voice=voiced(keep(st, TEXT).json()["script"], "en", "ar"))
    assert st.approve(doc, st.preview(doc).json()).status_code == 202

    def nobody(project, items, passed=()):
        raise cs.SafetyRefused("content_unchecked")
    report = st.run(services=st.azure.services, safety=nobody)[1]
    assert (report["state"], report["reason"]) == ("approved", "content_unchecked") and "speech" not in st.azure


def test_the_approval_path_checks_a_large_reference_picture_in_a_smaller_copy(world, monkeypatch):
    """Stored picture over 4 MB: Azure gets the copy, the decision belongs to the stored bytes, and the store is only read."""
    import base64
    import os
    from contextlib import nullcontext

    from PIL import Image

    import reference_images as ri
    out = io.BytesIO()
    Image.frombytes("RGB", (2048, 2048), os.urandom(2048 * 2048 * 3)).save(out, "JPEG", quality=95, subsampling=0)
    big, azure = out.getvalue(), Azure()
    name, asked = cs.sha256(big).hexdigest(), []
    container = NS(get_blob_client=lambda key: asked.append(key) or NS(download_blob=lambda **kw: NS(readall=lambda: big)))
    monkeypatch.setattr(lv, "_reference_container", lambda: nullcontext(container))
    monkeypatch.setattr(lv, "_safety", lambda project: (world.store, cs.Client(world.conf, lambda: "t", azure), world.conf))
    shot = NS(prompt="a red kite", references=[NS(image=name)])
    lv._safe_quote("p", NS(shared_brief="", film_slots=[NS(shot=1)], shots=[shot]))
    sent = [base64.b64decode(json.loads(body)["image"]["content"]) for url, body in azure.calls if "image:" in url]
    assert asked == [ri.blob_key("p", name)] and len(sent) == 1 and len(sent[0]) <= cs.MAX_IMAGE < len(big)
    assert world.store._levels("p", "image", name) == SAFE and world.store._levels("p", "image", cs.sha256(sent[0]).hexdigest()) is None
