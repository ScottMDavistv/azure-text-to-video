"""Release 5.5, R247 and R204: a stored quote is read by the frozen terms of its own version, never by today's limits;
anything that leads to paid work must also meet today's. The fixed rows were written by the code of 5.4.4 (adf00c3)."""
import copy
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType

import pytest

import ledger_adopter_main as lam
import ledger_studio as st
import long_video_plan as plan
import long_video_reservations as res
from hosted_lv_fakes import MemTable
from ledger_payload_rows import canonical_payload
from r53_synthetic import OWNER_H, SyntheticStudio
from test_r53_acceptance import make, pytestmark, settled, start, until  # noqa: F401

STORED = json.loads((Path(__file__).parent / "data_r55_stored_quotes_5_4_4.json").read_text())
LIMITS = plan.QuoteLimits(300, 24, 1, 3000)
NOW = datetime(2026, 12, 20, 12, 0, 1, tzinfo=timezone.utc)
SWITCH = "STUDIO_QUOTE_WORDS_BOUND"


def snapshot(name, **over):
    row = {**STORED[name]["row"], **over}
    return res._frozen_snapshot(row, quote_id=row["RowKey"].split(":", 1)[1], project=row["projectId"], owner=row["ownerId"])


@pytest.mark.parametrize("name", sorted(STORED))
def test_a_quote_of_5_4_4_is_read_word_for_word(name):
    q, want = snapshot(name), STORED[name]
    assert (q.quote_digest, q.plan_digest) == (want["row"]["quoteDigest"], want["row"]["planDigest"])
    assert [q.provider_text(s) for s in q.shots] == want["texts"] and json.loads(json.dumps(q.preview())) == want["preview"]


# the table of the source-of-truth audit, section 3: (what somebody changes later)
CHANGES = {
    "nothing": lambda m: None,
    "quote lifetime 15 minutes": lambda m: m.setattr(plan, "_QUOTE_LIFETIME", timedelta(minutes=15)),
    "longest new shot 8 seconds": lambda m: m.setattr(plan, "_OFFERED", MappingProxyType(
        {plan._PROFILE: (5,), plan.HAPPYWAN: tuple(range(2, 9))})),
    "shorter texts": lambda m: (m.setattr(plan, "_MODEL_TEXT", MappingProxyType({plan.HAPPYWAN: 3})), m.setattr(plan, "_MAX_TEXT", 3)),
    "fewer and smaller pictures": lambda m: (m.setattr(plan, "MAX_REFERENCE_IMAGES", 0), m.setattr(plan, "MAX_REFERENCE_BYTES", 1)),
    "a newer version of the terms": lambda m: m.setattr(plan, "_LATEST_TERMS", MappingProxyType(
        {plan.HAPPYWAN: (plan.FAL_HAPPYWAN_ENDPOINT, "r99-happywan-v9", 20, (4,))})),
}


@pytest.mark.parametrize("change", sorted(CHANGES))
@pytest.mark.parametrize("name", sorted(STORED))
def test_no_later_change_closes_a_stored_quote(monkeypatch, name, change):
    CHANGES[change](monkeypatch)
    if change == "a newer version of the terms" and name in ("happy2", "redo"):
        # the new version is added; an entry that quotes already use is never taken away
        monkeypatch.setattr(plan, "_BOUND_TERMS", MappingProxyType({plan.HAPPYWAN: (plan.FAL_HAPPYWAN_ENDPOINT, plan._HAPPYWAN_V2, 10, tuple(range(2, 11)))}))
    assert snapshot(name).quote_digest == STORED[name]["row"]["quoteDigest"]


@pytest.mark.parametrize("limits, code", [
    (plan.QuoteLimits(11, 24, 1, 3000), "duration_limit"), (plan.QuoteLimits(300, 1, 1, 3000), "shot_limit"),
    (plan.QuoteLimits(300, 24, 1, 119), "spend_limit")])
def test_the_same_quote_is_refused_for_new_work_by_lower_limits(limits, code):
    q = snapshot("happy2")
    assert plan.admit_quote(q, LIMITS) is q
    with pytest.raises(plan.PlanRejected, match=code):
        plan.admit_quote(q, limits)
    with pytest.raises(res.AdmissionRejected, match="^quote_policy_or_snapshot_changed$"):       # the answer of 5.4.4
        res.admitted(q, limits)


def test_a_redo_counts_the_whole_video_for_new_work():
    q = snapshot("redo")                                          # 7 new seconds, 22 in the whole video
    assert plan.admit_quote(q, plan.QuoteLimits(22, 2, 1, 70)) is q
    for limits, code in ((plan.QuoteLimits(21, 2, 1, 70), "duration_limit"), (plan.QuoteLimits(22, 1, 1, 70), "shot_limit")):
        with pytest.raises(plan.PlanRejected, match=code):
            plan.admit_quote(q, limits)


@pytest.mark.parametrize("change, name, code", [
    ("longest new shot 8 seconds", "happy2", "shot_duration_unsupported"), ("fewer and smaller pictures", "happy2", "reference_images_invalid"), ("shorter texts", "happy2", "effective_prompt_too_long"),
    ("a newer version of the terms", "happy2", "quote_pricing_invalid")])
def test_what_is_no_longer_offered_is_not_approved_either(monkeypatch, change, name, code):
    q = snapshot(name)
    CHANGES[change](monkeypatch)
    with pytest.raises(plan.PlanRejected, match=code):
        plan.admit_quote(q, LIMITS)


def test_terms_from_before_5_4_are_read_but_never_approved_again():
    with pytest.raises(plan.PlanRejected, match="quote_pricing_invalid"):
        plan.admit_quote(snapshot("happy1"), LIMITS)
    with pytest.raises(plan.PlanRejected, match="shot_duration_unsupported"):
        plan.admit_quote(snapshot("wan"), LIMITS)


@pytest.mark.parametrize("name", sorted(STORED))
@pytest.mark.parametrize("field, value", [
    ("expiresAt", "2026-12-20T12:10:01.123456+00:00"), ("expiresAt", "2026-12-20T11:00:00+00:00"), ("expiresAt", "2027-12-20T12:00:00+00:00"),
    ("expiresAt", "soon"), ("expiresAt", None), ("quoteDigest", "0" * 64), ("planDigest", "0" * 64),
    ("issuedAt", "2026-12-20T12:00:01.123456+00:00"), ("plan0", "{}")])
def test_a_changed_row_is_still_refused(name, field, value):
    with pytest.raises(res.AdmissionRejected, match="^quote_policy_or_snapshot_changed$"):
        snapshot(name, **{field: value})


@pytest.mark.parametrize("name", ["wan", "happy1", "happy2", "redo"])
def test_a_changed_amount_is_still_refused(name):
    with pytest.raises(res.AdmissionRejected, match="^quote_policy_or_snapshot_changed$"):
        snapshot(name, shotCents="[1]")


# ------------------------------------------------------------------ the whole path, with limits lowered afterwards
def lower(monkeypatch, seconds=5, shots=1, cents=50):
    for k, v in (("SECONDS", None), ("TOTAL_SECONDS", seconds), ("SHOTS", shots), ("CENTS", cents)):
        if v is not None:
            monkeypatch.setenv("V50_LONG_VIDEO_MAX_" + k, str(v))


def test_a_finished_video_stays_open_after_the_limits_were_lowered(make, monkeypatch):
    s = make(shots=2, seconds=5)
    q, _ = start(s)
    assert until(s, q, ("ready", "failed", "stopped"), 240)["phase"] == "ready"
    settled(s, q)
    before = s.play(q)
    lower(monkeypatch)
    after = s.play(q)
    assert after.status_code == 200 and after.content == before.content
    assert s.status(q).json()["phase"] == "ready"
    assert s.api.get(s.url(f"quotes/{q}/prompts"), headers=OWNER_H).status_code == 200
    got = s.redo(q, {1: "another lake"})                # a redo is new work
    assert got.status_code == 422 and got.json()["detail"]["code"] == "film_invalid"
    lower(monkeypatch, 10, 2, 50)                                   # one new shot of 5 s in a video of 10 s is allowed
    assert s.redo(q, {1: "another lake"}).status_code == 201


def test_a_running_build_is_still_saved_joined_and_can_be_cancelled(make, monkeypatch):
    s = make(shots=2, seconds=5)
    s.collector()
    full = s.quote()
    hold, q = s.preview(full).json(), full["quote_id"]
    assert s.build(full, hold).json()["state"] == "approved"
    lower(monkeypatch)
    again = s.build(full, hold)                                        # pressing Build again is asked against today's limits
    assert again.status_code == 409 and again.json()["detail"]["code"] == "quote_policy_or_snapshot_changed"
    assert until(s, q, ("ready", "failed", "stopped"), 240)["phase"] == "ready"      # the clips were saved and joined
    s2 = s.api.post(s.url(f"quotes/{q}/cancel"), headers=OWNER_H)
    assert s2.status_code != 409 or s2.json()["detail"]["code"] != "quote_policy_or_snapshot_changed"


def test_a_running_build_can_be_cancelled_after_the_limits_were_lowered(make, monkeypatch):
    s = make(shots=2, seconds=5)
    q, _ = start(s)
    lower(monkeypatch)
    got = s.api.post(s.url(f"quotes/{q}/cancel"), headers=OWNER_H)
    assert got.status_code == 200, got.text


def test_an_unapproved_quote_is_refused_by_preview_and_by_build(make, monkeypatch):
    s = make(shots=2, seconds=5)
    s.collector()
    q = s.quote()
    hold = s.preview(q).json()
    lower(monkeypatch)
    for got in (s.preview(q), s.build(q, hold)):
        assert got.status_code == 409 and got.json()["detail"]["code"] == "quote_policy_or_snapshot_changed"
    assert s.money() == (0, 0) and s.fal.posts == 0


# ------------------------------------------------------------------ R204: the exact words
def test_the_words_of_5_4_are_fixed():
    assert plan._canonical_hash(dict(plan._V2_SOUND)) == plan._V2_WORDS


def edit_the_words(monkeypatch):
    other = MappingProxyType({**plan._V2_SOUND, "scene": "Sound: other words."})
    monkeypatch.setattr(plan, "SOUND_SENTENCE", other)
    monkeypatch.setattr(plan, "_FROZEN", MappingProxyType({**plan._FROZEN, **{
        v: replace(plan._FROZEN[v], sound=other) for v in (plan._HAPPYWAN_V2, plan._HAPPYWAN_V3)}}))


def test_an_edited_sentence_stops_new_work_and_no_finished_video(monkeypatch):
    edit_the_words(monkeypatch)
    q = snapshot("happy2")                                          # still readable
    with pytest.raises(plan.PlanRejected, match="quote_policy_invalid"):
        plan.admit_quote(q, LIMITS)
    with pytest.raises(plan.PlanRejected, match="quote_policy_invalid"):
        new()


def new(bound=False, sound="scene", **kw):
    return plan.make_quote({"model_id": plan.HAPPYWAN, "shared_brief": "x", "concurrency": 1, "sound": sound,
                            "shots": [{"prompt": "a lake", "duration_s": 5}]}, project_id=STORED["happy2"]["row"]["projectId"],
                           owner_id=STORED["happy2"]["row"]["ownerId"], limits=LIMITS, now=NOW, model_quotes=True, bound=bound, **kw)


def stored(q):
    table = MemTable()
    res.persist_quote(table, q)
    return next(iter(table.rows.values())) if hasattr(table, "rows") else table.get_entity(res.PARTITION, res._quote_key(q.quote_id))


def read(q, row=None):
    return res._frozen_snapshot(row or stored(q), quote_id=q.quote_id, project=q.project_id, owner=q.owner_id)


@pytest.mark.parametrize("sound", ["scene", "all", "silent"])
def test_a_bound_quote_holds_its_words_and_every_payload(monkeypatch, sound):
    q = new(True, sound)
    assert q.pricing_version == "r66-happywan-720p-v3" and q.per_shot
    assert q.sound_text == plan.SOUND_SENTENCE[sound]
    assert list(q.payloads) == [canonical_payload(s["body"])[1] for s in st.ledger_shots(q)]
    again = read(q)
    assert again == q and plan.admit_quote(again, LIMITS, bound=True) is again
    with pytest.raises(plan.PlanRejected):                           # switched off: the server refuses the new form
        plan.admit_quote(again, LIMITS)
    if sound == "scene":
        edit_the_words(monkeypatch)
        kept = read(q)                                              # its own words, whatever today's are
        assert kept.provider_text(kept.shots[0]).endswith("No music, no singing, no soundtrack.")
        with pytest.raises(plan.PlanRejected):
            plan.admit_quote(kept, LIMITS, bound=True)


def test_a_changed_word_or_payload_in_the_row_is_refused():
    q = new(True)
    for change in (lambda b: b.update(sound_text="Sound: other."), lambda b: b.update(payloads=["0" * 64]), lambda b: b.update(sound_text=None),
                   lambda b: b.pop("payloads"), lambda b: b.update(payloads=[])):
        row = dict(stored(q))
        body = json.loads(row["plan0"])
        change(body)
        row["plan0"] = json.dumps(body, ensure_ascii=True, separators=(",", ":"))
        with pytest.raises(res.AdmissionRejected, match="quote_policy_or_snapshot_changed"):
            read(q, row)


def test_a_program_that_would_send_something_else_cannot_approve(monkeypatch):
    q, real = new(True), st.shot_body
    monkeypatch.setattr(st, "shot_body", lambda *a: {**real(*a), "seed": 1})
    with pytest.raises(plan.PlanRejected):
        plan.admit_quote(q, LIMITS, bound=True)


@pytest.mark.parametrize("field", ["sound_text", "payloads"])
def test_a_request_can_never_name_the_words_or_payloads(field):
    with pytest.raises(plan.PlanRejected, match="plan_shape_invalid"):
        plan.make_quote({"model_id": plan.HAPPYWAN, "shots": [{"prompt": "a", "duration_s": 5}], field: None}, project_id=STORED["happy2"]["row"]["projectId"],
                        owner_id=STORED["happy2"]["row"]["ownerId"], limits=LIMITS, now=NOW, model_quotes=True, bound=True)


def test_switched_off_a_new_quote_is_exactly_that_of_5_4_4(make, monkeypatch):
    s = make(shots=1, seconds=5)
    assert s.quote()["pricing_version"] == "r64-happywan-720p-v2"
    monkeypatch.setenv(SWITCH, "1")
    assert s.quote()["pricing_version"] == "r66-happywan-720p-v3"


def test_switched_on_the_whole_video_is_built_and_redone(make, monkeypatch):
    monkeypatch.setenv(SWITCH, "1")
    s = make(shots=2, seconds=5)
    q, hold = start(s)
    assert until(s, q, ("ready", "failed", "stopped"), 240)["phase"] == "ready"
    settled(s, q)
    monkeypatch.delenv(SWITCH)                                       # switching off never closes what was made
    assert s.play(q).status_code == 200
    assert s.redo(q, {1: "another lake"}).json()["pricing_version"] == "r64-happywan-720p-v2"


# ------------------------------------------------------------------ review V8, HIGH 3: switched on, nothing else is approved
@pytest.mark.parametrize("name", sorted(STORED))
def test_switched_on_no_older_quote_leads_to_a_new_approval(name):
    with pytest.raises(plan.PlanRejected, match="quote_pricing_invalid"):
        plan.admit_quote(snapshot(name), LIMITS, bound=True)
    with pytest.raises(plan.PlanRejected, match="quote_pricing_invalid"):
        plan.admit_quote(snapshot(name), LIMITS, bound=True, offered_terms=True)


@pytest.mark.parametrize("model", [{}, {"model_id": "wan26-720p"}])
def test_switched_on_a_model_without_such_a_quote_is_not_offered(model):
    args = dict(project_id=STORED["happy2"]["row"]["projectId"], owner_id=STORED["happy2"]["row"]["ownerId"], limits=LIMITS, now=NOW, model_quotes=True)
    body = {**model, "shared_brief": "", "concurrency": 1, "shots": [{"prompt": "a", "duration_s": 5}]}
    assert plan.make_quote(body, **args)
    with pytest.raises(plan.PlanRejected, match="model_unavailable"):
        plan.make_quote(body, bound=True, **args)


def test_a_quote_from_before_the_switch_is_seen_but_needs_a_new_one(make, monkeypatch):
    s = make(shots=2, seconds=5)
    s.collector()
    q = s.quote()
    hold = s.preview(q).json()                                       # seen, its price read, not approved
    monkeypatch.setenv(SWITCH, "1")
    for got in (s.preview(q), s.build(q, hold)):
        assert got.status_code == 409 and got.json()["detail"]["code"] == "quote_policy_or_snapshot_changed", got.text
    assert s.money() == (0, 0) and not s.w.ledger._rows("approval:") and s.fal.posts == 0
    assert s.status(q["quote_id"]).status_code == 200
    new_one, _ = start(s)
    assert until(s, new_one, ("ready", "failed", "stopped"), 240)["phase"] == "ready" and s.fal.posts == 2


def test_a_video_approved_before_the_switch_is_finished_and_never_approved_twice(make, monkeypatch):
    from fal_capacity_ledger import ROLE_API
    s = make(shots=2, seconds=5)
    s.collector()
    q, other = s.quote(), s.quote()
    hold = s.preview(q).json()
    assert s.build(q, hold).json()["state"] == "approved"
    held = s.money()
    monkeypatch.setenv(SWITCH, "1")
    again = s.build(q, hold)                                         # the first answer was lost
    assert again.status_code == 200 and again.json()["state"] == "approved" and s.money() == held
    assert s.build(other, hold).status_code in (409, 422) and s.money() == held
    client = s.client(ROLE_API)
    from types import SimpleNamespace as NS
    asked = lambda doc, digest=None: st.approved_before(client, NS(quote_id=doc["quote_id"], quote_digest=digest or doc["quote_digest"]))  # noqa: E731
    assert asked(q) == {"state": "approved", "approval_id": q["quote_id"]}
    assert asked(other) is None and asked(q, "0" * 64) is None
    with pytest.raises(st.StudioHeld, match="ledger_unavailable"):   # no answer is not "nothing was approved"
        st.approved_before(NS(read=lambda *_a: NS(kind="unavailable", code=None, result=None)), NS(quote_id="q", quote_digest="d"))
    assert until(s, q["quote_id"], ("ready", "failed", "stopped"), 240)["phase"] == "ready" and s.fal.posts == 2
    settled(s, q["quote_id"])
