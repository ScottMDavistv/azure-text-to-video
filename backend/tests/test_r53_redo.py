"""Release 5.3: redo chosen shots of a finished video (Scott, 12-28). Offline, synthetic only (r53_synthetic).

Only the new shots are quoted, held, sent and billed; every other clip is reused byte for byte from the earlier
plan's own receipts; the earlier video is unchanged."""
import json
import re
import subprocess
from datetime import datetime, timezone
from hashlib import sha256

import pytest

import long_video_plan as plan
import r53_synthetic as syn
from fal_capacity_ledger import final_path
from long_video_providers import _PALETTE
from r53_synthetic import OTHER_H, OWNER_H, PROJECT
from test_r53_acceptance import duration, listed, make, pytestmark, seen, settled, shot_blob, start, until  # noqa: F401


def relayed(s, base, prompts, got, silent=True):
    """The quote must also pass the gateway's own request and answer rules."""
    from studio_durable_gateway import app as gw
    assert got.status_code == 201, got.text
    path = s.url(f"quotes/{base}/redo")
    sent = {"replacements": [{"position": p, "prompt": t} for p, t in prompts.items()], "silent": silent}
    spec = gw._mutation("POST", path, long_video=True, ledger=True)
    assert gw._payload_ok(spec.name, sent, hosted=True, ledger=True)
    return gw._long_video_receipt(spec, got.json(), sent, ledger=True)


def finished(s, **kw):
    q, _ = start(s, **kw)
    assert until(s, q, ("ready", "failed", "stopped"), 240)["phase"] == "ready"
    settled(s, q)
    return q


def redo(s, base, prompts, **kw):
    q = relayed(s, base, prompts, s.redo(base, prompts, **kw), kw.get("silent", True))
    hold = s.preview(q).json()
    got = s.build(q, hold)
    assert got.status_code == 200 and got.json()["state"] == "approved", got.text
    return q, hold


def colour_at(data, tmp_path, second):
    f = tmp_path / "frame.mp4"
    f.write_bytes(data)
    raw = subprocess.run(["/usr/bin/ffmpeg", "-v", "error", "-ss", str(second), "-i", str(f), "-frames:v", "1", "-vf",
                          "scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    near = lambda c: sum(abs(a - b) for a, b in zip(raw, bytes.fromhex(c)))         # noqa: E731
    return min(range(len(_PALETTE)), key=lambda i: near(_PALETTE[i]))


def loudest(data, tmp_path):
    f = tmp_path / "sound.mp4"
    f.write_bytes(data)
    err = subprocess.run(["/usr/bin/ffmpeg", "-i", str(f), "-af", "volumedetect", "-vn", "-f", "null", "-"],
                         capture_output=True, text=True, check=True).stderr
    return float(re.search(r"max_volume: (-?[\d.]+|-inf) dB", err)[1])


# ------------------------------------------------------------------ the release's own goal
def test_four_of_twelve_shots_are_made_again_and_the_rest_reused_unchanged(make, tmp_path):
    s = make(shots=12, seconds=10)
    base = finished(s)
    original = s.play(base).content
    kept = {k: dict(v) for k, v in s.container.objects.items()}
    spent = s.money()[0]
    new = {2: "new two", 5: "new five", 10: "new ten", 12: "new twelve"}
    q, hold = redo(s, base, new)
    assert (q["shot_count"], q["duration_s"], q["estimated_cents"]) == (4, 40, 400)           # not 12, not 120
    assert int(hold["values"]["maxChargeNano"]) == 4 * 10**9
    assert [i for i, p in enumerate(q["film"], 1) if p["shot"]] == [2, 5, 10, 12] and len(q["film"]) == 12

    s.api.close()                                                                             # nobody is watching
    s.api = s.new_session()
    b = until(s, q["quote_id"], ("ready", "failed", "stopped"), 120)
    assert b["phase"] == "ready", b
    b = settled(s, q["quote_id"])
    assert s.fal.posts == 16 and s.money() == (spent + 4 * 10**9, 0) and b["charged_nano"] == str(2 * 10**9)
    sent = [r["body"] for r in s.fal.requests.values()][12:]
    assert [x["prompt"] for x in sent] == [f"synthetic brief\n\n{t}" for t in new.values()]   # the video's own brief

    video = s.play(q["quote_id"]).content
    assert abs(duration(video, tmp_path) - 120) < 0.5 and loudest(video, tmp_path) <= -90 < loudest(original, tmp_path)
    clips = {**{p: p for p in range(1, 13)}, 2: 13, 5: 14, 10: 15, 12: 16}                   # Fal's order of arrival
    assert [colour_at(video, tmp_path, 10 * p - 5) for p in range(1, 13)] == [(clips[p] - 1) % 6 for p in range(1, 13)]
    assert s.play(base).content == original                                                  # the earlier video stays
    assert all(s.container.objects[k] == v for k, v in kept.items())
    assert [x["phase"] for x in listed(s)["builds"]] == ["ready", "ready"]


def test_a_video_from_before_5_3_can_be_redone(make):
    """Its final receipt is only in the API's settings; the redo needs only its approval and its clips."""
    s = make()
    base = finished(s)
    for k in [k for k in s.w.table.rows if k[1].startswith("final:")]:
        s.w.table.rows.pop(k)
    q, _ = redo(s, base, {1: "again"})
    assert until(s, q["quote_id"], ("ready",), 60)["phase"] == "ready" and s.fal.posts == 3


def test_a_redo_can_be_redone_and_keeps_sound_when_asked(make, tmp_path):
    s = make(shots=3)
    base = finished(s)
    one, _ = redo(s, base, {2: "second try"})
    until(s, one["quote_id"], ("ready",), 60)
    settled(s, one["quote_id"])
    two, _ = redo(s, one["quote_id"], {3: "third try"}, silent=False)
    assert until(s, two["quote_id"], ("ready",), 60)["phase"] == "ready"
    row = json.loads("".join(v["plan0"] for k, v in s.quotes.rows.items() if two["quote_id"] in k[1]))
    assert [x if type(x) is int else (x["quote_id"], x["position"]) for x in row["film"]["slots"]] \
        == [(base, 1), (one["quote_id"], 1), 1]
    video = s.play(two["quote_id"]).content
    assert [colour_at(video, tmp_path, t) for t in (2, 7, 12)] == [0, 3, 4] and loudest(video, tmp_path) > -60
    assert s.fal.posts == 5


# ------------------------------------------------------------------ what is refused, before any money
@pytest.mark.parametrize("body", [
    {"replacements": [], "silent": True}, {"replacements": [{"position": 1, "prompt": "a"}]},
    {"replacements": [{"position": 0, "prompt": "a"}], "silent": True},
    {"replacements": [{"position": 3, "prompt": "a"}], "silent": True},
    {"replacements": [{"position": True, "prompt": "a"}], "silent": True},
    {"replacements": [{"position": 1, "prompt": "a"}] * 2, "silent": True},
    {"replacements": [{"position": 1, "prompt": "a"}, {"position": 2, "prompt": "b"}], "silent": True},
    {"replacements": [{"position": 1, "prompt": ""}], "silent": True},
    {"replacements": [{"position": 1, "prompt": 5}], "silent": True},
    {"replacements": [{"position": 1, "prompt": "a", "duration_s": 11}], "silent": True},          # 5.4: 2 to 10 may be asked for
    {"replacements": [{"position": 1, "prompt": "a"}], "silent": 1},
    {"replacements": [{"position": 1, "prompt": "a"}], "silent": True, "film": {}}, []])
def test_a_wrong_request_is_refused(make, body):
    s = make()
    base = finished(s)
    before = len(s.quotes.rows)
    got = s.api.post(s.url(f"quotes/{base}/redo"), json=body, headers=OWNER_H)
    assert got.status_code == 422 and len(s.quotes.rows) == before and s.fal.posts == 2


def test_only_the_owner_of_a_finished_video_can_redo_it(make):
    s = make()
    base, _ = start(s)
    got = s.redo(base, {1: "a"})
    assert got.status_code == 422 and got.json()["detail"]["code"] == "redo_base_unavailable"   # still rendering
    until(s, base, ("ready",), 60)
    assert s.redo(base, {1: "a"}, headers=OTHER_H).status_code == 403
    assert s.redo(base, {1: "a"}, headers={"Authorization": "Bearer x"}).status_code == 401
    assert s.redo("9a8b7c6d-0000-4000-8000-0000000000c3", {1: "a"}).status_code == 404


def test_the_page_can_never_name_the_clips_itself(make):
    s = make()
    base = finished(s)
    film = {"base_quote_id": base, "silent": True, "slots": [1]}
    got = s.api.post(s.url("quotes"), headers=OWNER_H, json={
        "model_id": syn.HAPPYWAN, "shots": [{"prompt": "a", "duration_s": 5}], "film": film})
    assert got.status_code == 422


@pytest.mark.parametrize("damage", ["missing", "replaced"])
def test_a_damaged_clip_is_found_before_anything_is_paid(make, damage):
    s = make()
    base = finished(s)
    key = shot_blob(s, base, 2)
    if damage == "missing":
        s.container.objects.pop(key)
    else:
        s.container._put(key, s.fal.clips[0], "video/mp4", {})
    got = s.redo(base, {1: "a"})
    assert got.status_code == 422 and got.json()["detail"]["code"] == "redo_base_unavailable" and s.fal.posts == 2


def refused_build(s, q, hold, code=422, reason="redo_base_unavailable"):
    before = (s.fal.posts, s.money(), len(s.rows.rows))
    got = s.build(q, hold)
    assert (got.status_code, got.json()["detail"]["code"]) == (code, reason), got.text
    s.minutes(15)
    assert (s.fal.posts, s.money()) == before[:2] and not [k for k in s.w.table.rows if k[1].startswith(f"item:{q['quote_id']}")]
    assert seen(s, q["quote_id"])["phase"] == "not_approved" and s.w.ledger.read_fence(s.w.api) is None


@pytest.mark.parametrize("damage", ["missing", "replaced", "receipt", "source"])
def test_a_clip_that_changes_after_the_quote_stops_the_build_before_any_hold(make, damage):
    """ChatGPT round 3: quoted while every clip is there; one changes before Build is selected."""
    s = make(shots=3)
    base = finished(s)
    q = relayed(s, base, {2: "a"}, s.redo(base, {2: "a"}))
    hold = s.preview(q).json()
    key = shot_blob(s, base, 3)
    if damage == "missing":
        s.container.objects.pop(key)
    elif damage == "replaced":
        s.container._put(key, s.fal.clips[0], "video/mp4", {})
    elif damage == "receipt":
        next(v for k, v in s.w.table.rows.items() if k[1] == f"archive:item:{base}:002")["sha256"] = "0" * 64
    else:
        s.w.table.rows[(s.w.ledger.pk, "approval:" + base)]["project"] = "other"
    refused_build(s, q, hold)


def test_a_clip_that_changes_while_the_approval_is_being_retried_stops_it(make):
    s = make()
    base = finished(s)
    q = relayed(s, base, {1: "a"}, s.redo(base, {1: "a"}))
    hold = s.preview(q).json()
    key = shot_blob(s, base, 2)

    def busy_once(send):
        def transport(method, url, headers, body, timeout):
            if url.endswith("/approve") and key in s.container.objects:
                s.container.objects.pop(key)
                return 409, json.dumps({"code": "concurrent_update", "retry": True}).encode()
            assert not url.endswith("/approve"), "a second approve was sent"
            return send(method, url, headers, body, timeout)
        return transport
    s.faults[syn.ROLE_API] = busy_once
    refused_build(s, q, hold)


def test_storage_that_cannot_be_read_approves_nothing(make, monkeypatch):
    from azure.core.exceptions import ServiceRequestError
    s = make()
    base = finished(s)
    q = relayed(s, base, {1: "a"}, s.redo(base, {1: "a"}))
    hold = s.preview(q).json()
    monkeypatch.setattr(s.container, "get_blob_client", lambda key: (_ for _ in ()).throw(ServiceRequestError("down")))
    refused_build(s, q, hold, 503, "ledger_unavailable")


def test_an_approved_redo_stays_approved_when_build_is_repeated_after_a_clip_changed(make):
    s = make()
    base = finished(s)
    q, hold = redo(s, base, {1: "a"})
    held = s.money()
    s.container.objects.pop(shot_blob(s, base, 2))
    assert s.build(q, hold).json()["state"] == "approved" and s.money() == held


@pytest.mark.parametrize("at", ["quote", "build"])
def test_a_redo_of_a_redo_never_adopts_a_changed_receipt(make, at):
    """The clip and its receipt are changed together, so they agree with each other but not with the approved pin."""
    s = make(shots=3)
    base = finished(s)
    one, _ = redo(s, base, {2: "b"})
    assert until(s, one["quote_id"], ("ready",), 60)["phase"] == "ready"
    settled(s, one["quote_id"])

    def swap():
        key, other = shot_blob(s, base, 1), s.fal.clips[2]
        s.container._put(key, other, "video/mp4", {})
        next(v for k, v in s.w.table.rows.items() if k[1] == f"archive:item:{base}:000").update(
            blobEtag=s.container.objects[key]["etag"], sizeBytes=len(other), sha256=sha256(other).hexdigest())
    if at == "quote":
        swap()
        got = s.redo(one["quote_id"], {3: "c"})
        assert got.status_code == 422 and got.json()["detail"]["code"] == "redo_base_unavailable"
        return
    two = relayed(s, one["quote_id"], {3: "c"}, s.redo(one["quote_id"], {3: "c"}))
    hold = s.preview(two).json()
    swap()
    refused_build(s, two, hold)


def test_a_reused_clip_replaced_during_the_build_is_never_joined_or_served(make):
    s = make()
    base = finished(s)
    q, _ = redo(s, base, {1: "a"})
    s.container._put(shot_blob(s, base, 2), s.fal.clips[0], "video/mp4", {})
    b = until(s, q["quote_id"], ("ready", "failed"), 60)
    assert b["phase"] == "finishing" and final_path(PROJECT, q["quote_id"]) not in s.container.objects
    assert s.play(q["quote_id"]).status_code == 404 and s.play(base).status_code == 200


def test_a_changed_receipt_is_never_joined(make):
    s = make()
    base = finished(s)
    q, _ = redo(s, base, {1: "a"})
    row = next(v for k, v in s.w.table.rows.items() if k[1] == f"archive:item:{base}:001")
    row["sha256"] = "0" * 64
    assert until(s, q["quote_id"], ("ready", "failed"), 60)["phase"] == "finishing"
    assert "reused_clip_changed" in json.dumps(s.log, default=str)


def test_a_failed_new_shot_ends_the_redo_and_leaves_the_video_alone(make):
    s = make(shots=3)
    base = finished(s)
    s.fal.fail = {4}
    q, _ = redo(s, base, {1: "a", 2: "b"})
    b = until(s, q["quote_id"], ("ready", "failed"), 90)
    assert (b["phase"], b["reason"], s.fal.posts) == ("failed", "shot_failed", 4)
    settled(s, q["quote_id"])
    assert s.play(base).status_code == 200


def test_no_answer_carries_a_prompt_or_a_clip_detail(make):
    s = make()
    base = finished(s)
    got = s.redo(base, {1: "a private new prompt"})
    text = got.text + s.status(base).text
    for private in ("private", "synthetic", "sha256", "bind", "etag", "shots/"):
        assert private not in text.lower()


# ------------------------------------------------------------------ the stored film
PIN = {"quote_id": "6f0c1d2e-0000-4000-8000-0000000000b2", "position": 1, "bind_id": "a" * 64, "blob_etag": '"1"',
       "size_bytes": 9, "sha256": "b" * 64, "duration_s": 5}


def quoted(film, shots=1, max_seconds=100):
    return plan.make_quote({"shots": [{"prompt": "x", "duration_s": 5}] * shots, "model_id": plan.HAPPYWAN},
                           project_id=PROJECT, owner_id=PIN["quote_id"], now=datetime.now(timezone.utc), model_quotes=True,
                           limits=plan.QuoteLimits(max_seconds=max_seconds, max_cents=5000, max_shots=5, max_concurrency=1), film=film)


def film(slots, **over):
    return {"base_quote_id": PIN["quote_id"], "silent": True, "slots": slots, **over}


@pytest.mark.parametrize("bad", [
    film([1]), film([PIN]), film([1, 1]), film([2, PIN]), film([True, PIN]), film([PIN] * 5 + [1]), film([1, PIN], silent=1),
    film([1, PIN], extra=1), film([1, {**PIN, "sha256": "x"}]), film([1, {**PIN, "position": 0}]),
    film([1, {**PIN, "size_bytes": 0}]), film([1, {**PIN, "duration_s": 11}]), film([1, {**PIN, "blob_etag": ""}]),
    film([1, {k: v for k, v in PIN.items() if k != "bind_id"}]), film([1, {**PIN, "quote_id": "x"}]), []])
def test_a_film_is_strict(bad):
    assert quoted(film([1, PIN])).film_seconds == 10
    with pytest.raises(plan.PlanRejected, match="film_invalid|quote_binding_invalid"):
        quoted(bad)


def test_every_part_of_the_film_is_in_the_approved_digest():
    seen_digests = {quoted(f).plan_digest for f in (
        film([1, PIN]), film([PIN, 1]), film([1, PIN], silent=False), film([1, {**PIN, "sha256": "c" * 64}]),
        film([1, {**PIN, "blob_etag": '"2"'}]), film([1, {**PIN, "position": 2}]), film([1, {**PIN, "bind_id": "c" * 64}]))}
    assert len(seen_digests) == 7
    with pytest.raises(plan.PlanRejected, match="duration_limit"):
        quoted(film([1, PIN]), max_seconds=9)
