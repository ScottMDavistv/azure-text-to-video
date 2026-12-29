"""Release 5.4 part 1 (offline, synthetic only): shot lengths of 2 to 10 seconds, reference images with their own
Fal endpoint, sound choice, activation without a screenshot, and exact joining. No network, no credential, no spend."""
import dataclasses
import io
import json
import logging
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import pytest
from PIL import Image

import duration_policy as dp
import fal_capacity_ledger as L
import ledger_adopter as la
import ledger_studio as st
import long_video_plan as plan
import long_video_routes as routes
import r53_synthetic as syn
import reference_images as ri
from fal_capacity_ledger import LedgerRefused, ROLE_API, final_path
from r53_synthetic import ORIGIN, OTHER_H, OWNER_H, PROJECT
from test_r184_protocol_v3 import H, V3World, code
from test_r53_acceptance import make, pytestmark, seen, settled, shot_blob, until  # noqa: F401

T2V, R2V = plan.FAL_HAPPYWAN_ENDPOINT, plan.FAL_HAPPYWAN_REFERENCE_ENDPOINT
LIMITS = plan.QuoteLimits(300, 24, 1, 3000)
NOW = datetime(2026, 12, 29, tzinfo=timezone.utc)
MUSIC = plan.SOUND_SENTENCE["scene"]


def png(colour="red", size=(320, 180), mode="RGB", kind="PNG", **save):
    out = io.BytesIO()
    Image.new(mode, size, colour).save(out, kind, **save)
    return out.getvalue()


def gateway(s, monkeypatch):
    """The real gateway code in front of the synthetic API, for Fal's image requests and the owner's own."""
    from studio_durable_gateway import app as gw
    logs = []

    class Response:
        def __init__(self, r):
            self.status, self._h, self._b = r.status_code, dict(r.headers), r.content

        def getheaders(self):
            return list(self._h.items())

        def read(self, n=-1):
            out, self._b = (self._b, b"") if n < 0 else (self._b[:n], self._b[n:])
            return out

    class Conn:
        def request(self, method, path, body=None, headers=None):
            self.r = s.api.request(method, path, content=body, headers=headers)

        def getresponse(self):
            return Response(self.r)

        def close(self):
            pass
    g = gw.DurableOwnerGateway(environ={"STUDIO_ENABLE_LONG_VIDEO_QUOTES": "true", "STUDIO_ENABLE_R184_LEDGER": "true"},
                               upstream=gw.DurableUpstream(Conn), logger=logs.append)

    def fetch(url, method="GET", headers=(), query=b""):
        import asyncio
        path, sent = url.removeprefix(ORIGIN), []

        async def send(m):
            sent.append(m)

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}
        asyncio.run(g({"type": "http", "method": method, "path": path, "raw_path": path.encode(), "query_string": query,
                       "headers": list(headers)}, receive, send))
        return sent[0]["status"], b"".join(m.get("body", b"") for m in sent[1:]), dict(sent[0]["headers"])
    return fetch, logs


def built(s, rows, clips=(), **kw):
    s.fal.clips = list(clips)                                                   # Fal answers with the length it was asked for
    s.collector()
    q = s.quote(rows=rows, **kw)
    hold = s.preview(q)
    assert hold.status_code == 200, hold.text
    got = s.build(q, hold.json())
    assert got.status_code == 200 and got.json()["state"] == "approved", got.text
    return q, hold.json()


def addresses(s):
    return [u for r in s.fal.requests.values() for u in r["body"].get("reference_image_urls", [])]


def stored_addresses(s, quote_id):
    row = next(v for k, v in s.quotes.rows.items() if quote_id in k[1])
    return [r["url"] for x in json.loads("".join(row[f"plan{i}"] for i in range(row["planChunks"])))["shots"] for r in x.get("references", [])]


# ------------------------------------------------------------------ the part's own goal
def test_a_text_shot_and_an_image_shot_in_one_video_make_two_sends_and_two_bills(make, monkeypatch, tmp_path, capfd, caplog):
    caplog.set_level(logging.DEBUG)
    s = make(balance_usd=40)
    fetch, logs = gateway(s, monkeypatch)
    pic = s.image(png()).json()
    q, hold = built(s, [{"prompt": "a kite", "duration_s": 3}, {"prompt": "the logo on a truck", "duration_s": 7, "images": [pic["image"]]}],
                    sound="scene")
    assert (q["duration_s"], q["estimated_cents"], [x["reference_images"] for x in q["shots"]]) == (10, 100, [0, 1])
    assert hold["values"]["endpoint"] == sorted([R2V, T2V]) and [x[5] for x in hold["values"]["shots"]] == [T2V, R2V]
    assert hold["values"]["maxChargeNano"] == str(10**9)
    url = stored_addresses(s, q["quote_id"])[0]
    assert fetch(url)[0] == 404                                                 # approved is not enough
    served = []
    real = s.fal.post

    def post(u, headers, body, deadline):                                       # Fal takes the picture as it accepts
        out = real(u, headers, body, deadline)
        for x in json.loads(body).get("reference_image_urls", []):
            served.append(fetch(x))
        return out
    monkeypatch.setattr(s.fal, "post", post)
    b = until(s, q["quote_id"], ("ready", "failed", "stopped"), 120)
    assert b["phase"] == "ready", b
    b = settled(s, q["quote_id"])
    sent = list(s.fal.requests.values())
    assert s.fal.posts == 2 and [(r["endpoint"], r["body"]["duration"]) for r in sent] == [(T2V, 3), (R2V, 7)]
    assert all(r["body"]["prompt"].endswith("\n\n" + MUSIC) for r in sent) and addresses(s) == [url]
    assert b["charged_nano"] == str(5 * 10**8) and s.money() == (10**9, 0)       # half-price offer; the full hold posted
    [(status, body, headers)] = served
    assert status == 200 and sha256(body).hexdigest() == pic["image"] and headers[b"cache-control"] == b"private, no-store"
    assert fetch(url)[0] == 404                                                 # final: closed again
    film = s.container.objects[final_path(PROJECT, q["quote_id"])]["path"]
    n = subprocess.run(["/usr/bin/ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                        "stream=nb_read_frames", "-of", "csv=p=0", str(film)], capture_output=True, text=True).stdout
    assert int(n.strip().strip(",")) == 240
    # the address is in no log, answer, ledger row, report or telemetry
    grant = url.rpartition("/")[2]
    out, err = capfd.readouterr()
    for text in (out, err, caplog.text, json.dumps(logs), json.dumps(s.log), repr(s.w.table.rows), json.dumps(q), json.dumps(hold),
                 json.dumps(seen(s, q["quote_id"])), repr({k: v for k, v in s.rows.rows.items() if k[0] == ri.PARTITION})):
        assert grant not in text
    assert {x["route"] for x in logs} == {"fal-reference"} and s.w.acct()["format54At"]


def test_a_change_to_a_picture_stops_the_build_before_any_hold(make):
    s = make()
    pic = s.image(png()).json()["image"]
    s.collector()
    q = s.quote(rows=[{"prompt": "a", "duration_s": 5, "images": [pic]}])
    hold = s.preview(q).json()
    s.images.objects[ri.blob_key(PROJECT, pic)]["etag"] = '"other"'
    got = s.build(q, hold)
    assert got.status_code == 422 and got.json()["detail"]["code"] == "reference_image_changed"
    assert s.money() == (0, 0) and s.fal.posts == 0


def test_a_picture_lost_after_approval_is_never_sent_and_nothing_is_attempted(make):
    s = make()
    pic = s.image(png()).json()["image"]
    q, _ = built(s, [{"prompt": "a", "duration_s": 5, "images": [pic]}])
    gone = s.images.objects.pop(ri.blob_key(PROJECT, pic))
    _, report = s.lane()
    assert report["shots"] == [{"item": f"item:{q['quote_id']}:000", "outcome": "skipped", "detail": "reference_image_missing"}]
    assert s.fal.posts == 0 and not [k for k in s.w.table.rows if k[1].startswith("attempt:")]
    s.images.objects[ri.blob_key(PROJECT, pic)] = gone
    s.collector()
    s.lane()
    assert s.fal.posts == 1


def test_a_failed_fetch_never_causes_a_second_send(make):
    s = make()
    pic = s.image(png()).json()["image"]
    s.fal.fail.add(1)                                                           # Fal could not make the shot
    q, _ = built(s, [{"prompt": "a", "duration_s": 5, "images": [pic]}])
    assert until(s, q["quote_id"], ("failed", "stopped"), 90)["phase"] == "failed" and s.fal.posts == 1


def test_a_redo_may_change_the_length_and_add_a_picture(make, monkeypatch):
    s = make()
    q, _ = built(s, [{"prompt": f"p{i}", "duration_s": 4} for i in range(2)], sound="all")
    assert until(s, q["quote_id"], ("ready",), 120)["phase"] == "ready"
    settled(s, q["quote_id"])
    pic = s.image(png("blue")).json()["image"]
    got = s.api.post(s.url(f"quotes/{q['quote_id']}/redo"), headers=OWNER_H, json={
        "replacements": [{"position": 2, "prompt": "new", "duration_s": 6, "images": [pic]}], "silent": False, "sound": "scene"})
    assert got.status_code == 201, got.text
    r = got.json()
    assert [p["duration_s"] for p in r["film"]] == [4, 6] and r["estimated_cents"] == 60 and r["sound"] == "scene"
    from studio_durable_gateway import app as gw
    spec = gw._mutation("POST", s.url(f"quotes/{q['quote_id']}/redo"), long_video=True, ledger=True)
    gw._long_video_receipt(spec, r, {"replacements": [{"position": 2, "prompt": "new", "duration_s": 6, "images": [pic]}],
                                     "silent": False, "sound": "scene"}, ledger=True)
    s.collector()
    assert s.build(r, s.preview(r).json()).json()["state"] == "approved"
    assert until(s, r["quote_id"], ("ready", "failed"), 120)["phase"] == "ready" and s.fal.posts == 3


@pytest.mark.parametrize("change", [
    {"silent": True, "sound": "scene"}, {"silent": False, "sound": "silent"}, {"silent": False, "sound": "x"}, {"silent": False, "sound": 1},
    {"silent": False, "row": {"duration_s": 11}}, {"silent": False, "row": {"duration_s": 1}}, {"silent": False, "row": {"images": []}},
    {"silent": False, "row": {"images": ["https://x/a.png"]}}, {"silent": False, "row": {"url": "x"}}])
def test_a_wrong_redo_is_refused_before_anything(make, change):
    s = make()
    q, _ = built(s, [{"prompt": f"p{i}", "duration_s": 2} for i in range(2)])
    until(s, q["quote_id"], ("ready",), 120)
    settled(s, q["quote_id"])
    row = {"position": 1, "prompt": "n", "duration_s": 5, **change.pop("row", {})}
    got = s.api.post(s.url(f"quotes/{q['quote_id']}/redo"), headers=OWNER_H, json={"replacements": [row], **change})
    assert got.status_code == 422, got.text


# ------------------------------------------------------------------ uploads
def test_an_upload_is_decoded_upright_stripped_and_stored_once(make):
    s = make()
    exif = Image.Exif()
    exif[0x0112], exif[0x010E] = 6, "secret place"                              # rotated, with a description
    raw = png("green", (400, 200), kind="JPEG", exif=exif)
    a = s.image(raw, kind="image/jpeg")
    assert a.status_code == 201 and (a.json()["width"], a.json()["height"]) == (200, 400)
    data = s.images.objects[ri.blob_key(PROJECT, a.json()["image"])]["path"].read_bytes()
    assert b"secret" in raw and b"secret" not in data and b"Exif" not in data and sha256(data).hexdigest() == a.json()["image"]
    assert s.image(raw, kind="image/jpeg").json() == a.json() and len(s.images.objects) == 1
    assert s.image(png((255, 0, 0, 0), mode="RGBA")).status_code == 201          # transparent becomes white
    assert s.image(png("red", kind="WEBP"), kind="image/webp").status_code == 201
    big = s.image(png("red", (6000, 3000))).json()
    assert (big["width"], big["height"]) == (2048, 1024)


def test_wrong_uploads_are_refused_and_nothing_is_stored(make):
    s = make()
    gif = png("red", kind="GIF")
    moving = io.BytesIO()
    Image.new("RGB", (100, 100)).save(moving, "PNG", save_all=True, append_images=[Image.new("RGB", (100, 100), "red")])
    for raw, status, why in ((b"", 422, "image_invalid"), (b"x" * 500, 422, "image_invalid"), (gif, 422, "image_invalid"),
                             (png()[:80], 422, "image_invalid"), (moving.getvalue(), 422, "image_invalid"),
                             (png(size=(20, 400)), 422, "image_too_small"), (png(size=(8001, 100)), 413, "image_too_large"),
                             (b"\0" * (ri.MAX_UPLOAD + 1), 413, "image_too_large"), (b"<svg xmlns='http://www.w3.org/2000/svg'/>", 422, "image_invalid")):
        got = s.image(raw)
        assert (got.status_code, got.json()["detail"]["code"]) == (status, why)
    assert s.image(png(), headers=OTHER_H).status_code == 403 and s.image(png(), headers={"X-None": "1"}).status_code == 401
    assert not s.images.objects


def test_a_quote_takes_only_this_projects_stored_pictures_and_never_an_address(make):
    s = make()
    pic = s.image(png()).json()["image"]
    def ask(images, **row):
        return s.api.post(s.url("quotes"), headers=OWNER_H, json={"model_id": plan.HAPPYWAN, "shared_brief": "", "concurrency": 1,
                                                                 "shots": [{"prompt": "a", "duration_s": 5, "images": images, **row}]})
    assert ask([pic]).status_code == 201
    for bad in ([], [pic, pic], ["f" * 64], ["https://studio.example/fal-reference/" + "A" * 43], [pic] * 5, pic, [1], None):
        assert ask(bad).status_code == 422, bad
    assert ask([pic], references=[]).status_code == 422 and ask([pic], duration_s=11).status_code == 422
    other = s.images.objects.pop(ri.blob_key(PROJECT, pic))
    s.images.objects[ri.blob_key(str(uuid.UUID(int=77)), pic)] = other          # another project's picture
    assert ask([pic]).status_code == 422
    wan = s.api.post(s.url("quotes"), headers=OWNER_H, json={"model_id": "wan26-720p", "shared_brief": "", "concurrency": 1,
                                                            "shots": [{"prompt": "a", "duration_s": 5, "images": [pic]}]})
    assert wan.status_code == 422


# ------------------------------------------------------------------ the address Fal reads
@pytest.fixture
def grant(make, monkeypatch):
    s = make()
    pic = s.image(png()).json()["image"]
    q, _ = built(s, [{"prompt": "a", "duration_s": 5, "images": [pic]}, {"prompt": "b", "duration_s": 5, "images": [pic]}])
    s.lane()
    assert s.fal.posts == 1
    fetch, logs = gateway(s, monkeypatch)
    return s, fetch, stored_addresses(s, q["quote_id"]), logs


def test_only_the_shot_being_made_opens_its_own_address(grant):
    s, fetch, (one, two), _ = grant
    assert one != two and fetch(one)[0] == 200 and fetch(two)[0] == 404         # the second shot is not sent yet


def test_every_refusal_looks_the_same_and_the_limits_are_exact(grant):
    s, fetch, (one, two), logs = grant
    refused = fetch(two)
    for url in (ORIGIN + "/fal-reference/" + "A" * 43, one + "A", one[:-1], ORIGIN + "/fal-reference/", one + "/..", one.replace("fal-ref", "fal-Ref")):
        assert fetch(url)[0] in (400, 404)
    assert fetch(ORIGIN + "/fal-reference/" + "A" * 43) == refused and fetch(one, "POST")[:2] == refused[:2]
    assert fetch(one, query=b"a=1") == refused and fetch(one, headers=[(b"content-length", b"3")]) == refused
    ranged = fetch(one, headers=[(b"range", b"bytes=0-1")])
    assert ranged[0] == 200 and len(ranged[1]) > 2 and ranged[2][b"accept-ranges"] == b"none"          # always whole
    head = fetch(one, "HEAD")
    assert head[0] == 200 and head[1] == b"" and int(head[2][b"content-length"]) == len(ranged[1])
    got = [fetch(one)[0] for _ in range(12)]
    assert got == [200] * (ri.MAX_BODIES - 1) + [404] * (12 - ri.MAX_BODIES + 1)
    heads = [fetch(one, "HEAD")[0] for _ in range(10)]
    assert heads.count(200) == ri.MAX_REQUESTS - 14 and heads[-1] == 404         # 1 + 1 + 12 used before
    assert not any(one.rpartition("/")[2] in json.dumps(x) for x in logs)


def test_two_requests_at_once_cannot_share_a_place(grant):
    from concurrent.futures import ThreadPoolExecutor
    s, _, (one, _two), _ = grant
    lock, real = __import__("threading").Lock(), s.rows.create_entity

    def create(e):
        with lock:                                                              # the table's own atomic insert
            return real(e)
    s.rows.create_entity = create

    def take(_):
        try:
            ri._take(s.rows, ri._hash(one.rpartition("/")[2]), "body", ri.MAX_BODIES)
            return True
        except ri.ReferenceRefused:
            return False
    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(take, range(40))) == ri.MAX_BODIES


@pytest.mark.parametrize("break_it", ["bytes", "etag", "expired", "deleted", "purpose", "ledger", "blob"])
def test_a_changed_expired_or_revoked_grant_serves_nothing(grant, break_it, monkeypatch):
    s, fetch, (one, _), _ = grant
    row = s.rows.rows[(ri.PARTITION, ri._hash(one.rpartition("/")[2]))]
    blob = s.images.objects[row["blobKey"]]
    if break_it == "bytes":
        blob["path"].write_bytes(blob["path"].read_bytes()[:-1] + b"x")
    elif break_it == "etag":
        blob["etag"] = '"z"'
    elif break_it == "expired":
        row["expiresAt"] = "2026-01-01T00:00:00+00:00"
    elif break_it == "deleted":
        s.rows.rows.pop((ri.PARTITION, row["RowKey"]))
    elif break_it == "purpose":
        row["purpose"] = "other"
    elif break_it == "blob":
        s.images.objects.clear()
    else:
        from ledger_client import UNAVAILABLE, Outcome
        real = routes._r184_deps
        monkeypatch.setattr(routes, "_r184_deps", lambda: (type("C", (), {"read": lambda *a: Outcome(UNAVAILABLE)})(), real()[1]))
    assert fetch(one)[0] == 404


def test_the_grant_outlives_the_send_limit_by_a_day_and_the_sender_checks_its_own_shot(make):
    s = make()
    pic = s.image(png()).json()["image"]
    q = s.quote(rows=[{"prompt": "a", "duration_s": 5, "images": [pic]}])
    [row] = [v for k, v in s.rows.rows.items() if k[0] == ri.PARTITION]
    last = datetime.fromisoformat(q["expires_at"]) + st.APPROVAL_WINDOW - st.QUOTE_LIFETIME
    assert datetime.fromisoformat(row["expiresAt"]) == last + timedelta(hours=24)
    url = stored_addresses(s, q["quote_id"])[0]
    good, item, now = json.dumps({"reference_image_urls": [url]}).encode(), row["item"], last
    ri.check_payload(s.rows, s.images, item, good, now)
    for payload, key, at in ((good, item[:-1] + "1", now), (good, item, now + timedelta(hours=25)),
                             (json.dumps({"reference_image_urls": [url, url]}).encode(), item, now),
                             (json.dumps({"reference_image_urls": ["https://evil.example/x.png"]}).encode(), item, now)):
        with pytest.raises(ri.ReferenceRefused):
            ri.check_payload(s.rows, s.images, key, payload, at)


# ------------------------------------------------------------------ plans, shapes and the ledger's rules
def ref(n=1, **over):
    return {"image": f"{n:064x}", "etag": '"1"', "size_bytes": 9, "media_type": "image/jpeg",
            "url": f"{ORIGIN}/fal-reference/{chr(64 + n) * 43}", **over}


def quote(shots=({"prompt": "a", "duration_s": 3},), references=None, **body):
    return plan.make_quote({"model_id": plan.HAPPYWAN, "shared_brief": "", "shots": list(shots), **body}, project_id=str(uuid.UUID(int=1)),
                           owner_id=str(uuid.UUID(int=2)), limits=LIMITS, now=NOW, model_quotes=True, references=references)


def test_every_whole_second_from_2_to_10_is_offered_and_nothing_else():
    for d in range(-1, 20):
        if 2 <= d <= 10:
            assert quote([{"prompt": "a", "duration_s": d}]).estimated_cents == 10 * d
        else:
            with pytest.raises(plan.PlanRejected, match="shot_duration_unsupported"):
                quote([{"prompt": "a", "duration_s": d}])
    for bad in (2.5, "5", True, None):
        with pytest.raises(plan.PlanRejected):
            quote([{"prompt": "a", "duration_s": bad}])
    assert set(st.happywan_shapes()) == {f"happywan-720p-{d}s" for d in (*range(2, 11), 15)} | {f"happywan-ref-720p-{d}s" for d in range(2, 11)}


def test_every_part_of_a_picture_and_the_sound_is_in_the_quote_digest():
    seen_digests = {quote(references={1: r}).quote_digest for r in (
        [ref()], [ref(2)], [ref(etag='"2"')], [ref(size_bytes=8)], [ref(url=ref(3)["url"])], [ref(), ref(2)], [ref(2), ref()])}
    # one fixed quote ID, so only the content differs
    make_one = lambda **kw: plan.restore_quote(kw, project_id=str(uuid.UUID(int=1)), owner_id=str(uuid.UUID(int=2)), limits=LIMITS,  # noqa: E731
                                               now=NOW, quote_id=str(uuid.UUID(int=3)), pricing_version="r64-happywan-720p-v2").quote_digest
    base = {"model_id": plan.HAPPYWAN, "sound": "all"}
    shot = lambda **kw: [{"prompt": "a", "duration_s": 3, **kw}]                 # noqa: E731
    variants = [make_one(**base, shots=shot(references=r)) for r in (
        [ref()], [ref(2)], [ref(etag='"2"')], [ref(size_bytes=8)], [ref(url=ref(3)["url"])], [ref(), ref(2)], [ref(2), ref()])]
    variants += [make_one(**base, shots=shot()), make_one(**{**base, "sound": "scene"}, shots=shot()), make_one(**{**base, "sound": "silent"}, shots=shot())]
    assert len(seen_digests) == 7 and len(set(variants)) == 10


@pytest.mark.parametrize("bad", [[], [ref()] * 2, [ref(n) for n in range(1, 6)], [ref(url="https://evil.example/a.png")], [ref(media_type="video/mp4")],
                                 [ref(image="x")], [{**ref(), "extra": 1}], [ref(size_bytes=0)], [ref(url=ref()["url"].replace("https", "http"))]])
def test_a_wrong_stored_picture_is_refused(bad):
    with pytest.raises(plan.PlanRejected):
        quote(references={1: bad})


def test_the_music_sentence_counts_against_the_text_limit():
    quote([{"prompt": "a" * (10_000 - len(MUSIC) - 2), "duration_s": 5}], sound="scene")
    with pytest.raises(plan.PlanRejected, match="effective_prompt_too_long"):
        quote([{"prompt": "a" * (10_000 - len(MUSIC) - 1), "duration_s": 5}], sound="scene")


def test_a_shape_takes_only_this_systems_addresses_and_no_video_or_audio():
    w = V3World(activate=False)
    shape = st.happywan_shapes()["happywan-ref-720p-5s"]
    w.ledger.shapes = {"r": shape}
    body = st.shot_body(plan.HAPPYWAN, "x", 5, quote(references={1: [ref(), ref(2)]}).shots[0].references)
    from ledger_payload_rows import canonical_payload
    item = {"shape": "r", "endpoint": shape["endpoint"], "specDigest": L.spec_digest(shape)}
    ok = lambda b: w.ledger._billing_ok(item, canonical_payload(b)[0])           # noqa: E731
    assert ok(body) is None
    for urls in ([], [ref()["url"]] * 2, [ref(n)["url"] for n in range(1, 6)], ["https://evil.example/x.mp4"], ref()["url"], [1], [ref()["url"] + "?a"],
                 [ref()["url"] + "\n"]):
        assert ok({**body, "reference_image_urls": urls}) is not None, urls
    for name in ("reference_video_urls", "reference_audio_urls", "video_url", "image_url"):
        assert ok({**body, name: [ref()["url"]]}) is not None
    text = st.happywan_shapes()["happywan-720p-5s"]
    w.ledger.shapes = {"r": text}
    assert w.ledger._billing_ok({"shape": "r", "endpoint": text["endpoint"], "specDigest": L.spec_digest(text)}, canonical_payload(body)[0]) is not None


@pytest.fixture
def two():
    """A ledger whose policy allows both HappyWan endpoints, with prices for every shape."""
    w = syn.World()
    shapes = w.ledger.shapes = {**st.pilot_shapes(), **st.happywan_shapes()}
    prices = {n: {"unit": "second", "unitPrice": "0.10", "specDigest": L.spec_digest(s), "estimateNano": s["units"] * 10**8} for n, s in shapes.items()}
    w.observe = lambda *_a, **_k: w.publish(w.obs_row(str(20 * 10**9), json.dumps(prices)))
    w.observe()
    w.recon()
    return w


def terms(w, shots, **kw):
    return w.ledger.approve_preview(w.api, approval_id="a1", lane="long-video", project="p1", cutoff=w.cutoff(), shots=shots,
                                    quote_digest=H("q"), quote_expires_at=w.quote_expiry(), **kw)


def shot(n, shape, endpoint=None):
    return {"logicalShotId": f"s{n}", "digest": H(str(n)), "shape": shape, **({"endpoint": endpoint} if endpoint else {})}


def test_the_ledger_takes_one_endpoint_for_a_plan_or_one_for_each_shot_never_both(two):
    text, image = "happywan-720p-3s", "happywan-ref-720p-7s"
    got = terms(two, [shot(1, text, T2V), shot(2, image, R2V)])
    assert got["values"]["endpoint"] == sorted([T2V, R2V])
    assert terms(two, [shot(1, text)], endpoint=T2V)["values"]["endpoint"] == T2V
    for shots, kw in (([shot(1, text, T2V), shot(2, image)], {}), ([shot(1, text, T2V)], {"endpoint": T2V}), ([shot(1, text)], {}),
                      ([shot(1, text, R2V)], {}), ([shot(1, image, T2V)], {}), ([shot(1, text), shot(2, image)], {"endpoint": T2V}),
                      ([shot(1, text, T2V + "/x")], {})):
        with pytest.raises(LedgerRefused) as e:
            terms(two, shots, **kw)
        assert code(e) == "invalid_request", (shots, kw)


def test_an_endpoint_outside_the_policy_is_refused_before_any_hold(two):
    scope = json.loads(two.row("scope")["scope"])
    scope["approvedRender"]["endpoints"] = [T2V]
    two.table.rows[(two.ledger.pk, "scope")]["scope"] = json.dumps(scope)
    act = two.table.rows[(two.ledger.pk, two.ledger._activation(two.acct())["RowKey"])]
    act["approvedPolicyDigest"] = two.policy_digest()                            # a key made for that smaller policy
    terms(two, [shot(1, "happywan-720p-3s", T2V)])
    with pytest.raises(LedgerRefused) as e:
        terms(two, [shot(1, "happywan-720p-3s", T2V), shot(2, "happywan-ref-720p-7s", R2V)])
    assert code(e) == "activation_mismatch"


# ------------------------------------------------------------------ activation: accepted once, bound to the policy
def test_a_key_is_not_activated_before_the_owner_accepted_that_exact_policy():
    w = V3World(activate=False)
    key = (w.ledger.pk, "keyrisk:" + w.policy_digest())
    row = w.table.rows.pop(key)
    with pytest.raises(LedgerRefused) as e:
        w.activate()
    assert code(e) == "policy_not_accepted" and w.ledger._activation(w.acct()) is None
    assert w.ledger.read_key_policy(w.api)["acceptedAt"] is None
    w.table.rows[key] = row
    w.activate()
    act = w.ledger.read_activation(w.api)
    assert act["approvedPolicyDigest"] == w.policy_digest() and act["dashboard"] is None
    got = w.ledger.read_key_policy(w.api)
    assert got["acceptedAt"] and got["format54At"] and got["policyDigest"] == w.policy_digest()


def test_a_policy_that_changes_under_an_activation_ends_its_use_for_approval_send_and_resume():
    w = V3World()
    w.approve("a1", w.shots(2))
    lane = w.worker()
    scope = json.loads(w.row("scope")["scope"])
    scope["approvedRender"]["maxLifetimeDays"] = 7                               # any part of it
    w.table.rows[(w.ledger.pk, "scope")]["scope"] = json.dumps(scope)
    with pytest.raises(LedgerRefused) as e:
        w.send(lane, "item:a1:000")
    assert code(e) == "activation_mismatch" and not w.ledger._get("item:a1:000").get("sent")
    w2 = V3World()
    w2.stop()
    scope = json.loads(w2.row("scope")["scope"])
    scope["approvedRender"]["egressIps"] = ["203.0.113.9"]
    w2.table.rows[(w2.ledger.pk, "scope")]["scope"] = json.dumps(scope)
    with pytest.raises(LedgerRefused) as e:
        w2.resume()
    assert code(e) == "activation_mismatch"


def test_the_acceptance_needs_the_owner_and_its_exact_words():
    w = V3World(activate=False)
    w.table.rows.pop((w.ledger.pk, "keyrisk:" + w.policy_digest()))
    values = {"approvedRender": w.ledger._scope()["approvedRender"], "currentPolicyDigest": w.policy_digest(), "statement": "something softer"}
    with pytest.raises(LedgerRefused) as e:
        w.owner("accept_key_policy", "acceptKeyPolicy", ["scope"], values)
    assert code(e) == "confirm_mismatch"
    w.accept_policy()


def test_the_rollback_marker_is_written_with_the_first_new_record_and_never_moves(two):
    acct = (two.ledger.pk, "account")
    first = two.acct()["format54At"]                                             # the activation itself is a new-form record
    assert first
    two.table.rows[acct].pop("format54At")
    q = quote([{"prompt": "a", "duration_s": 3}])
    shots = [{**x, "digest": H("z")} for x in ({k: v for k, v in s.items() if k != "body"} for s in st.ledger_shots(q))]
    build = dict(approval_id=q.quote_id, project="p1", owner_ref=H("o"), quote_digest=H("q"), quote_expires_at=two.quote_expiry())
    two.ledger.prepare_build(two.api, **build)
    two.ledger.open_build(two.api, **build)
    t = dict(approval_id=q.quote_id, lane="long-video", project="p1", cutoff=two.cutoff(), shots=shots, quote_digest=H("q"),
             quote_expires_at=build["quote_expires_at"])
    pv = two.ledger.approve_preview(two.api, **t)
    assert "format54At" not in two.acct()                                       # a preview commits nothing
    two.ledger.approve(two.api, two.token("approve", pv["objects"], pv["values"]), operation_id="op-new", **t)
    mark = two.acct()["format54At"]
    row = two.ledger._get("approval:" + q.quote_id)
    assert mark and json.loads(row["endpoints"]) == [T2V] and "endpoint" not in row


# ------------------------------------------------------------------ adoption
@pytest.mark.parametrize("approval,ok", [({"endpoint": T2V}, True), ({"endpoints": json.dumps([R2V, T2V])}, True), ({"endpoint": R2V}, False),
                                         ({"endpoints": json.dumps([R2V])}, False), ({"endpoint": T2V, "endpoints": json.dumps([T2V])}, False),
                                         ({}, False), ({"endpoints": "x"}, False), ({"endpoints": json.dumps(T2V)}, False)])
def test_the_adopter_compares_the_shots_own_endpoint(approval, ok):
    rid = str(uuid.uuid4())
    s, r = L.canonical_locators(T2V, rid)
    one = la.Shot("a1", "p1", 1, 5, T2V)
    bind = {"item": one.item_key, "approvalId": "a1", "endpoint": T2V, "requestId": rid, "statusUrl": s, "responseUrl": r, "bindId": "b" * 64}
    if ok:
        la.check_bind(bind, one, approval)
        with pytest.raises(la.AdopterHeld):
            la.check_bind(bind, dataclasses.replace(one, endpoint=R2V), {"endpoints": json.dumps([R2V, T2V])})
    else:
        with pytest.raises(la.AdopterHeld):
            la.check_bind(bind, one, approval)


# ------------------------------------------------------------------ media: padding and exact joining
def test_the_tolerance_is_half_a_second_and_a_tenth_for_short_shots():
    assert [dp.happywan_tolerance_ms(d) for d in (2, 3, 4, 5, 10)] == [200, 300, 400, 500, 500]


@pytest.mark.parametrize("planned,real", [(2, "1.8"), (3, "2.72"), (5, "4.51"), (10, "9.5"), (10, "10.4"), (2, "2.2")])
def test_a_clip_at_the_edge_of_what_is_accepted_still_fills_its_place_exactly(make, tmp_path, planned, real):
    from test_r60_happywan import clip
    s = make()
    data = clip(tmp_path, secs=real, fps="30")
    from happywan_media import validate_happywan
    validate_happywan(data, duration_s=planned)
    q, _ = built(s, [{"prompt": "a", "duration_s": planned}, {"prompt": "b", "duration_s": planned}],
                 clips=[data])
    b = until(s, q["quote_id"], ("ready", "failed", "stopped"), 120)
    assert b["phase"] == "ready", (b, s.log[-4:])
    film = s.container.objects[final_path(PROJECT, q["quote_id"])]["path"]
    n = subprocess.run(["/usr/bin/ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                        "stream=nb_read_frames", "-of", "csv=p=0", str(film)], capture_output=True, text=True).stdout
    assert int(n.strip().strip(",")) == 48 * planned
