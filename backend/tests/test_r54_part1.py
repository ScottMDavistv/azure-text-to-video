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
    g = gw.DurableOwnerGateway(environ={"STUDIO_ENABLE_LONG_VIDEO_QUOTES": "true", "STUDIO_ENABLE_R184_LEDGER": "true",
                                        "STUDIO_REFERENCE_KEY": syn.REFERENCE_KEY},
                               upstream=gw.DurableUpstream(Conn), logger=logs.append)
    g._references._wall = lambda: s.clock().timestamp()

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
    for bad in ([], [pic, pic], ["f" * 64], ["https://studio.example/fal-reference/" + "A" * 112], [pic] * 5, pic, [1], None):
        assert ask(bad).status_code == 422, bad
    assert ask([pic], references=[]).status_code == 422 and ask([pic], duration_s=11).status_code == 422
    other = s.images.objects.pop(ri.blob_key(PROJECT, pic))
    s.images.objects[ri.blob_key(str(uuid.UUID(int=77)), pic)] = other          # another project's picture
    assert ask([pic]).status_code == 422
    wan = s.api.post(s.url("quotes"), headers=OWNER_H, json={"model_id": "wan26-720p", "shared_brief": "", "concurrency": 1,
                                                            "shots": [{"prompt": "a", "duration_s": 5, "images": [pic]}]})
    assert wan.status_code == 422


def test_only_the_picture_reader_uses_pillow_and_never_its_calculator():
    """CVE-2026-137940 is in Pillow's ImageMath. Nothing here imports it, and only one module opens a picture."""
    import re
    from pathlib import Path
    users = {p.name: p.read_text() for p in Path(ri.__file__).parent.glob("*.py") if re.search(r"^\s*(from|import) PIL", p.read_text(), re.M)}
    assert set(users) == {"reference_images.py", "film_logo.py"} and "ImageMath" not in users["reference_images.py"]
    assert users["reference_images.py"].count("Image.open(") == 1 and 'formats=("PNG", "JPEG", "WEBP")' in users["reference_images.py"]
    root = Path(ri.__file__).parent
    assert not [p.name for p in root.glob("*.py") if "ImageMath" in p.read_text()]
    code = ("import io, sys; sys.modules['PIL.ImageMath'] = None\n"                 # any import of it now fails
            "from PIL import Image; import reference_images as r\n"
            "for kind in ('PNG', 'JPEG', 'WEBP'):\n"
            "    for mode in ('RGB', 'RGBA', 'P', 'L'):\n"
            "        if kind == 'JPEG' and mode in ('RGBA', 'P'): continue\n"
            "        b = io.BytesIO(); Image.new(mode, (300, 200)).save(b, kind); assert r.clean(b.getvalue())[1:] == (300, 200)\n"
            "print('ok')")
    done = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True)
    assert done.stdout.strip() == "ok", done.stderr[-400:]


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
    for url in (ORIGIN + "/fal-reference/" + "A" * 112, one + "A", one[:-1], ORIGIN + "/fal-reference/", one + "/..", one.replace("fal-ref", "fal-Ref")):
        assert fetch(url)[0] in (400, 404)
    assert fetch(ORIGIN + "/fal-reference/" + "A" * 112) == refused and fetch(one, "POST")[:2] == refused[:2]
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


def test_the_limits_outlast_a_restart_and_hold_across_two_gateways(grant, monkeypatch):
    """Review H3: every use of a real address counts in the table first. New processes start from there."""
    s, fetch, (one, _), _ = grant
    assert sum(fetch(one, "HEAD")[0] == 200 for _ in range(30)) == ri.MAX_REQUESTS
    records, original = [], ri._record
    monkeypatch.setattr(ri, "_record", lambda *a: records.append(1) or original(*a))
    opened = s.images.clients[:]
    for _ in range(3):                                                          # another replica, then restarts
        again, _logs = gateway(s, monkeypatch)
        assert {again(one)[0] for _ in range(20)} == {404}
    assert len(records) == ri.MAX_TRIES - 30 and s.images.clients == opened     # past the limit: not even the record is read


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
    ri.check_payload(s.rows, s.images, item, good, now, ORIGIN)
    for payload, key, at in ((good, item[:-1] + "1", now), (good, item, now + timedelta(hours=25)),
                             (json.dumps({"reference_image_urls": [url, url]}).encode(), item, now),
                             (json.dumps({"reference_image_urls": ["https://evil.example/x.png"]}).encode(), item, now)):
        with pytest.raises(ri.ReferenceRefused):
            ri.check_payload(s.rows, s.images, key, payload, at, ORIGIN)


# ------------------------------------------------------------------ plans, shapes and the ledger's rules
def ref(n=1, **over):
    return {"image": f"{n:064x}", "etag": '"1"', "size_bytes": 9, "media_type": "image/jpeg",
            "url": f"{ORIGIN}/fal-reference/{chr(64 + n) * 112}", **over}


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
    assert set(st.happywan_shapes(ORIGIN)) == {f"happywan-720p-{d}s" for d in (*range(2, 11), 15)} | {f"happywan-ref-720p-{d}s" for d in range(2, 11)}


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
    shape = st.happywan_shapes(ORIGIN)["happywan-ref-720p-5s"]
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
    text = st.happywan_shapes(ORIGIN)["happywan-720p-5s"]
    w.ledger.shapes = {"r": text}
    assert w.ledger._billing_ok({"shape": "r", "endpoint": text["endpoint"], "specDigest": L.spec_digest(text)}, canonical_payload(body)[0]) is not None


@pytest.fixture
def two():
    """A ledger whose policy allows both HappyWan endpoints, with prices for every shape."""
    w = syn.World()
    shapes = w.ledger.shapes = {**st.pilot_shapes(), **st.happywan_shapes(ORIGIN)}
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
    values = {"approvedRender": w.ledger._scope()["approvedRender"], "currentPolicyDigest": w.policy_digest(), "statement": "something softer",
              "rollback": L.ROLLBACK_STATEMENT}
    with pytest.raises(LedgerRefused) as e:
        w.owner("accept_key_policy", "acceptKeyPolicy", ["scope"], values)
    assert code(e) == "confirm_mismatch"
    w.accept_policy()


def test_nothing_a_release_before_5_4_cannot_read_is_written_before_the_owners_acceptance():
    """The barrier is one transaction: before it every new-form write is refused; with it the marker is there."""
    w = V3World(activate=False)
    acct, key = (w.ledger.pk, "account"), (w.ledger.pk, "keyrisk:" + w.policy_digest())
    w.table.rows.pop(key)
    w.table.rows[acct].pop("format54At")
    before = json.dumps(sorted((k[1] for k in w.table.rows)))
    real = w.table.submit_transaction

    def crash(*_a, **_k):
        raise ConnectionError("cut before the commit")
    w.table.submit_transaction = crash
    with pytest.raises(Exception):
        w.accept_policy()
    w.table.submit_transaction = real
    assert json.dumps(sorted((k[1] for k in w.table.rows))) == before and "format54At" not in w.acct()   # neither half
    w.accept_policy()
    first = w.acct()["format54At"]
    assert first and w.ledger.read_key_policy(w.api)["acceptedAt"]                                      # both halves
    w.activate()
    assert w.acct()["format54At"] == first                                                              # it never moves


def test_without_the_marker_an_activation_and_a_per_shot_approval_are_refused_and_a_preview_never_sets_it(two):
    acct = (two.ledger.pk, "account")
    two.table.rows[acct].pop("format54At")
    with pytest.raises(LedgerRefused) as e:
        terms(two, [shot(1, "happywan-720p-3s", T2V)])
    assert code(e) == "format_not_enabled" and "format54At" not in two.acct()
    before = json.dumps(sorted(k[1] for k in two.table.rows))
    for name, endpoint in (("happywan-720p-3s", T2V), ("happywan-ref-720p-5s", R2V)):               # review H4: the old form, a new shape
        t = dict(approval_id="a1", lane="long-video", project="p1", cutoff=two.cutoff(), shots=[shot(1, name)], quote_digest=H("q"),
                 endpoint=endpoint, quote_expires_at=two.quote_expiry())
        with pytest.raises(LedgerRefused) as e:
            two.ledger.approve_preview(two.api, **t)
        assert code(e) == "format_not_enabled"
        with pytest.raises(LedgerRefused) as e:
            two.ledger.approve(two.api, two.token("approve", [], {}), operation_id="op-" + name, **t)
        assert code(e) == "format_not_enabled"
    assert json.dumps(sorted(k[1] for k in two.table.rows)) == before and not two.ledger._get("approval:a1")   # no hold, approval or item
    assert L.SHAPES_BEFORE_54 == {(s["endpoint"], s["units"]) for s in {**st.pilot_shapes(), **{
        k: v for k, v in st.happywan_shapes(ORIGIN).items() if k in ("happywan-720p-5s", "happywan-720p-10s", "happywan-720p-15s")}}.values()}
    terms(two, [shot(1, "happywan-720p-5s")], endpoint=T2V)                      # what 5.3 also reads still works
    w = V3World(activate=False)
    w.table.rows[(w.ledger.pk, "account")].pop("format54At")
    with pytest.raises(LedgerRefused) as e:
        w.activate()
    assert code(e) == "format_not_enabled" and w.ledger._activation(w.acct()) is None


def test_the_api_writes_no_new_quote_picture_or_grant_before_the_marker(make, monkeypatch):
    s = make()
    monkeypatch.setattr(routes, "_FORMAT_ON", __import__("threading").Event())
    row = s.w.table.rows[(s.w.ledger.pk, "account")]
    mark = row.pop("format54At")
    quotes = len(s.quotes.rows)
    ask = lambda model: s.api.post(s.url("quotes"), headers=OWNER_H, json={"model_id": model, "shared_brief": "", "concurrency": 1,  # noqa: E731
                                                                          "shots": [{"prompt": "a", "duration_s": 5}]})
    for got in (ask(plan.HAPPYWAN), s.image(png())):
        assert got.status_code == 422 and "format_not_enabled" in got.text
    assert len(s.quotes.rows) == quotes and not s.images.objects and not [k for k in s.rows.rows if k[0] == ri.PARTITION]
    assert ask("wan26-720p").status_code == 201                                  # the 5.3 form is not held up
    row["format54At"] = mark
    assert ask(plan.HAPPYWAN).status_code == 201 and s.image(png()).status_code in (200, 201)


# ------------------------------------------------------------------ review H1 to H3: the address decides for itself
def _repin(s, url, pic):
    """What someone who can change the table could do: point an approved address at another stored picture."""
    row = s.rows.rows[(ri.PARTITION, ri._hash(url.rpartition("/")[2]))]
    blob = s.images.objects[ri.blob_key(PROJECT, pic)]
    row.update(image=pic, blobKey=ri.blob_key(PROJECT, pic), blobEtag=blob["etag"], sizeBytes=blob["path"].stat().st_size)


def test_a_grant_pointed_at_another_picture_after_approval_is_never_sent_and_never_served(make, monkeypatch):
    s = make()
    a, b = (s.image(png(c)).json()["image"] for c in ("red", "blue"))
    q, _ = built(s, [{"prompt": "a", "duration_s": 5, "images": [a]}, {"prompt": "b", "duration_s": 5}])
    [one] = stored_addresses(s, q["quote_id"])
    good = dict(s.rows.rows[(ri.PARTITION, ri._hash(one.rpartition("/")[2]))])
    _repin(s, one, b)
    s.lane()
    assert not [r for r in s.fal.requests.values() if "reference_image_urls" in r["body"]]            # the sender refused it
    s.rows.rows[(ri.PARTITION, good["RowKey"])].update(good)
    s.lane()
    fetch, _logs = gateway(s, monkeypatch)
    assert fetch(one, "HEAD")[0] == 200
    _repin(s, one, b)
    assert fetch(one)[0] == 404                                                  # and so does the serving path


@pytest.mark.parametrize("field", ri._COMMITTED)
def test_every_field_of_a_grant_is_bound_to_its_address(grant, field):
    s, fetch, (one, _), _ = grant
    row = s.rows.rows[(ri.PARTITION, ri._hash(one.rpartition("/")[2]))]
    row[field] = row[field] + 1 if type(row[field]) is int else row[field] + "0"
    assert fetch(one)[0] == 404
    with pytest.raises(ri.ReferenceRefused):
        ri.check_payload(s.rows, s.images, row["item"], json.dumps({"reference_image_urls": [one]}).encode(), s.clock(), ORIGIN)


def test_the_sender_reads_the_request_as_json_and_only_this_studios_address(make):
    s = make()
    pic = s.image(png()).json()["image"]
    q = s.quote(rows=[{"prompt": "a", "duration_s": 5, "images": [pic]}])
    [row], [url] = [v for k, v in s.rows.rows.items() if k[0] == ri.PARTITION], stored_addresses(s, q["quote_id"])
    check = lambda raw, origin=ORIGIN: ri.check_payload(s.rows, s.images, row["item"], raw, s.clock(), origin)      # noqa: E731
    body = json.dumps({"reference_image_urls": [url]}).encode()
    check(body)
    escaped = lambda b: b.replace(b"reference_image_urls", b"reference_image\\u005furls")             # noqa: E731
    assert ri.references_in(escaped(body)) == [url] and ri.references_in(b'{"prompt":"reference_image_urls"}') is None
    evil = body.replace(b"studio.example", b"evil.example")
    for raw in (evil, escaped(evil), body[:-1] + b',"reference_image_urls":[]}', b'{"reference_image_urls":[]}', b'{"reference_image_urls":null}',
                b'{"reference_video_urls":["x"]}', b"[]", b"{"):
        with pytest.raises(ri.ReferenceRefused):
            check(raw)
    for origin in (None, "", "https://evil.example", "http://studio.example"):
        with pytest.raises(ri.ReferenceRefused):
            check(body, origin)


def test_the_writer_takes_the_reference_endpoint_only_whole_and_only_from_the_exact_address():
    w, shape = V3World(activate=False), st.happywan_shapes(ORIGIN)["happywan-ref-720p-5s"]
    from ledger_payload_rows import canonical_payload
    body = st.shot_body(plan.HAPPYWAN, "x", 5, quote(references={1: [ref()]}).shots[0].references)
    w.ledger.shapes = {"r": shape}
    item = {"shape": "r", "endpoint": shape["endpoint"], "specDigest": L.spec_digest(shape)}
    ok = lambda b: w.ledger._billing_ok(item, canonical_payload(b)[0])           # noqa: E731
    assert ok(body) is None
    for name in body:
        assert ok({k: v for k, v in body.items() if k != name}) is not None, name
    assert ok({**body, "enable_safety_checker": False}) is not None
    for host in ("https://studio.example.evil.example", "https://evil.example", "https://studio.exampl", "https://studio.example:444", "https://STUDIO.example"):
        assert ok({**body, "reference_image_urls": [ref()["url"].replace(ORIGIN, host)]}) is not None, host
    refs, text = shape["allowed"]["reference_image_urls"], st.happywan_shapes(ORIGIN)["happywan-720p-5s"]
    assert L.spec_digest({**shape, "allowed": {**shape["allowed"], "reference_image_urls": {**refs, "origin": ORIGIN + "/"}}}) is None
    assert L.spec_digest({**shape, "allowed": {**shape["allowed"], "reference_image_urls": {k: v for k, v in refs.items() if k != "origin"}}}) is None
    assert L.spec_digest({**shape, "allowed": {k: v for k, v in shape["allowed"].items() if k != "reference_image_urls"}}) is None
    assert L.spec_digest({**text, "allowed": {**text["allowed"], "reference_image_urls": refs}}) is None
    assert not [k for k in st.happywan_shapes() if "-ref-" in k]                 # no address, no such shape


def test_made_up_addresses_cost_nothing_behind_the_gateway(grant, monkeypatch):
    import base64
    s, fetch, (one, _), logs = grant
    raw = base64.urlsafe_b64decode(one.rpartition("/")[2])
    late = raw[:32] + (int.from_bytes(raw[32:36], "big") + 86400).to_bytes(4, "big") + raw[36:]
    calls, reads, real = [], [], s.api.request
    monkeypatch.setattr(s.api, "request", lambda *a, **k: calls.append(a) or real(*a, **k))
    monkeypatch.setattr(ri, "_record", lambda *a: reads.append(a))
    forged = [ORIGIN + ri.PATH + base64.urlsafe_b64encode(x).decode() for x in
              [late, *(bytes([i % 256, i // 256]) + raw[2:] for i in range(500) if bytes([i % 256, i // 256]) != raw[:2])]]
    assert {fetch(u)[0] for u in forged} == {404} and calls == [] and reads == []
    direct = s.new_session().get("/fal-reference", headers={"X-Reference-Grant": forged[0].rpartition("/")[2]})
    assert direct.status_code == 404 and reads == []                             # the API makes the same check first
    assert {x["decision"] for x in logs[-500:]} == {"reference-refused"} and not any("Aw" * 8 in json.dumps(x) for x in logs)


# ------------------------------------------------------------------ the four older findings
def test_a_key_that_ends_soon_is_said_and_nothing_is_refused_for_it(make):
    s = make()
    show = lambda: s.api.get(s.url("builds"), headers=OWNER_H).json()["readiness"]                      # noqa: E731
    s.collector()
    usual = show()
    assert usual["key_ends"] is None
    row = s.w.table.rows[(s.w.ledger.pk, "account")]
    soon = (s.clock() + timedelta(days=13)).isoformat()
    row["readKeysEndAt"] = soon
    assert show() == {**usual, "key_ends": {"key": "read", "at": soon}}
    act = s.w.table.rows[(s.w.ledger.pk, s.w.ledger._activation(s.w.acct())["RowKey"])]
    act["expiresAt"] = sooner = (s.clock() + timedelta(days=2)).isoformat()
    assert show()["key_ends"] == {"key": "render", "at": sooner} and show()["state"] == usual["state"]


def test_the_key_check_records_when_the_read_keys_end():
    w = V3World(activate=False)
    ends = {k["keyIdFp"]: (w.clock() + timedelta(days=30 + i)).isoformat() for i, k in enumerate(w.scope_doc()["readKeys"])}
    real = w.ledger.attest_key_policy
    w.ledger.attest_key_policy = lambda c, **k: real(c, **k, key_ends=ends)
    w.activate()
    assert w.ledger.read_key_policy(w.api)["readKeysEndAt"] == min(ends.values())
    for bad in ({}, {**ends, list(ends)[0]: None}, {**ends, list(ends)[0]: "soon"}):
        assert w.ledger._read_keys_end(w.ledger._scope(), {"keyEnds": bad}) == ""


def test_clips_too_large_or_a_full_disk_stop_the_joining_before_any_download(make, monkeypatch):
    import shutil
    from types import SimpleNamespace
    la._room([10, 20], "/tmp", 30, 100)
    with pytest.raises(la.AdopterHeld, match="clips_too_large"):
        la._room([10, 21], "/tmp", 30, 100)
    need = 30 + 60 + la.SPARE_DISK
    for free, fits in ((need, True), (need - 1, False)):
        monkeypatch.setattr(shutil, "disk_usage", lambda _p, f=free: SimpleNamespace(free=f))
        if fits:
            la._room([10, 20], "/tmp", 30, 100)
        else:
            with pytest.raises(la.AdopterHeld, match="not_enough_disk"):
                la._room([10, 20], "/tmp", 30, 100)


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
