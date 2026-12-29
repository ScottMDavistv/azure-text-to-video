"""Release 5.4 part 2 (offline, synthetic only): versions, their approval and money, the finishing job, and the logo."""
import dataclasses
import io
import json
import re
import subprocess
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import pytest
from PIL import Image, ImageDraw

import film_logo as fl
import film_versions as fv
import finishing_media as fm
from hosted_lv_fakes import MemTable

NOW = datetime(2026, 12, 29, 23, 30, tzinfo=timezone.utc)
P1, OWNER_ID = str(uuid.UUID(int=0x51)), str(uuid.UUID(int=0x52))
ENV = {"STUDIO_FINISHING_DAILY_MICRO": "3000000", "STUDIO_FINISHING_VERSION_MICRO": "1000000", "STUDIO_FINISHING_HELD_BACK_MICRO": "200000",
       "STUDIO_FINISHING_RUN_MICRO": "100000", "STUDIO_FINISHING_STORAGE_BYTES": str(50 * 1024**3), "STUDIO_FINISHING_PRICES_READ": "2026-12-20"}
BASE = {"quote_id": str(uuid.UUID(int=9)), "blob_key": "x", "blob_etag": '"1"', "size_bytes": 1, "sha256": "a" * 64, "seconds": 4}


class Clock:
    def __init__(self, at=NOW):
        self.at = at

    def __call__(self):
        return self.at

    def go(self, **kw):
        self.at += timedelta(**kw)


class Table(MemTable):
    def query_entities(self, flt, *, parameters):
        """Only the one filter the store uses."""
        assert flt == "PartitionKey eq @p and project eq @j and RowKey ge 'version:' and RowKey lt 'version;'"
        return [dict(v) for (p, r), v in sorted(self.rows.items()) if p == parameters["p"] and v["project"] == parameters["j"] and r.startswith("version:")]


@pytest.fixture
def world():
    clock = Clock()
    table = Table()
    return fv.Store(table, clock=clock), fv.Limits(ENV), clock, table


def vid(n):
    return str(uuid.UUID(int=0x1000 + n))


def begun(store, limits, n=1, **kw):
    return store.begin(vid(n), **{**dict(project=P1, owner=OWNER_ID, kind="film", base=BASE, settings={"logo": n}, maximum=limits.maximum()), **kw})


def approved(store, limits, n=1, **kw):
    begun(store, limits, n, **kw)
    return store.approve(vid(n), limits)


def budget(store, project=P1):
    return store._budget(project)[0]


def reason(call, *a, **k):
    with pytest.raises((fv.VersionRefused, fl.LogoRefused, fm.MediaRefused)) as e:
        call(*a, **k)
    return str(e.value)


# ------------------------------------------------------------------ approval and expiry: only one can win
def test_an_approval_is_one_step_with_its_reservation_and_is_safe_to_repeat(world):
    store, limits, _, table = world
    begun(store, limits)
    assert budget(store) == {"project": P1, "day": "2026-12-29", "spent": 0, "reserved": 0, "stored": 0}
    got = store.approve(vid(1), limits)
    assert got["state"] == "approved" and budget(store)["reserved"] == limits.maximum() == 500_000
    assert store.approve(vid(1), limits)["approvedAt"] == got["approvedAt"] and budget(store)["reserved"] == 500_000
    assert begun(store, limits)["state"] == "approved"                           # the same request again reads it
    assert reason(begun, store, limits, settings={"logo": 99}) == "version_id_used"
    begun(store, limits, 2)
    before = budget(store)
    table.drop_before = lambda ops: True
    with pytest.raises(fv.VersionUncertain):
        store.approve(vid(2), limits)
    assert budget(store) == before and store.get(vid(2))["state"] == "intent"    # neither half


def test_a_lost_answer_after_the_commit_is_found_again(world):
    store, limits, _, table = world
    begun(store, limits)
    table.lose_ack_after = lambda ops: True
    with pytest.raises(fv.VersionUncertain):
        store.approve(vid(1), limits)
    assert store.approve(vid(1), limits)["state"] == "approved" and budget(store)["reserved"] == 500_000


def test_approval_and_expiry_exclude_each_other_whatever_the_order(world):
    store, limits, clock, table = world
    begun(store, limits)
    assert store.claim(vid(1), limits) == ("later", 901)                         # the message waits for the decision
    clock.go(minutes=15)
    assert reason(store.approve, vid(1), limits) == "approval_too_late"
    assert store.claim(vid(1), limits) == ("drop", None) and store.get(vid(1))["state"] == "expired"
    assert reason(store.approve, vid(1), limits) == "approval_too_late" and budget(store)["reserved"] == 0
    # the race itself: the job expires the intent between the approval's read and its write
    begun(store, limits, 2)
    real = store._budget

    def late(project):
        store._budget = real
        clock.go(minutes=16)
        assert store.claim(vid(2), limits) == ("drop", None)
        clock.go(minutes=-16)
        return real(project)
    store._budget = late
    assert reason(store.approve, vid(2), limits) == "approval_too_late"
    assert store.get(vid(2))["state"] == "expired" and budget(store)["reserved"] == 0


# ------------------------------------------------------------------ money
def test_two_approvals_at_once_never_take_the_last_dollar_twice(world):
    store, limits, _, table = world
    for n in range(1, 11):
        begun(store, limits, n)
    results = []

    def one(n):
        try:
            results.append(fv.Store(table, clock=store.clock).approve(vid(n), limits)["state"])
        except (fv.VersionRefused, fv.VersionUncertain) as e:
            results.append(str(e))
    threads = [threading.Thread(target=one, args=(n,)) for n in range(1, 11)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count("approved") <= 5 and budget(store)["reserved"] == 500_000 * results.count("approved")
    for n in range(1, 11):
        try:
            store.approve(vid(n), limits)
        except fv.VersionRefused as e:
            assert str(e) == "daily_limit_reached"
    assert budget(store)["reserved"] == 2_500_000                               # 5 x $0.50; a sixth would pass $3.00 less the $0.20 held back


def test_yesterdays_open_version_still_counts_after_midnight(world):
    store, limits, clock, _ = world
    for n in range(1, 6):
        approved(store, limits, n)
    assert store.claim(vid(1), limits)[0] == "work"
    assert (budget(store)["spent"], budget(store)["reserved"]) == (100_000, 2_400_000)
    clock.go(hours=1)                                                            # 00:30 UTC
    assert (budget(store)["spent"], budget(store)["reserved"]) == (0, 2_400_000)
    begun(store, limits, 7)
    assert reason(store.approve, vid(7), limits) == "daily_limit_reached"
    assert store.claim(vid(2), limits)[0] == "work" and budget(store)["spent"] == 100_000    # a run is paid on the day it is made


def test_every_run_is_recorded_and_paid_before_it_starts_and_the_rest_is_given_back(world):
    store, limits, clock, table = world
    approved(store, limits)
    for n in range(1, fv.MAX_RUNS + 1):
        what, mine = store.claim(vid(1), limits)
        assert (what, mine["runs"], mine["claim"]) == ("work", n, n)
        assert (fv.PARTITION, f"run:{vid(1)}:{n:02d}") in table.rows
        assert budget(store)["spent"] == n * limits.run and budget(store)["reserved"] == (5 - n) * limits.run
        assert store.claim(vid(1), limits)[0] == "later"                         # someone is on it
        clock.go(seconds=1)
        store.give_back(mine, "media_refused")
    what, doc = store.claim(vid(1), limits)
    assert what == "used up" and store.finish(doc, "failed", reason=doc["reason"], used=0)
    b = budget(store)
    assert (b["spent"], b["reserved"], b["stored"]) == (500_000, 0, 0) and store.get(vid(1))["reason"] == "media_refused"
    approved(store, limits, 2)
    _, mine = store.claim(vid(2), limits)
    assert store.finish(mine, "ready", receipt={"x": 1}, used=123)
    assert (budget(store)["reserved"], budget(store)["stored"]) == (0, 123)


def test_a_run_that_lost_its_lease_can_write_nothing(world):
    store, limits, clock, _ = world
    approved(store, limits)
    _, old = store.claim(vid(1), limits)
    clock.go(seconds=fv.LEASE.total_seconds())
    _, new = store.claim(vid(1), limits)
    assert not store.finish(old, "ready", receipt={"from": "old"}, used=1)
    store.give_back(old, "x")
    assert store.claim(vid(1), limits)[0] == "later"                             # the old run could not free the new lease
    assert store.finish(new, "ready", receipt={"from": "new"}, used=1) and store.get(vid(1))["receipt"] == {"from": "new"}
    assert not store.finish(new, "failed", reason="x") and store.claim(vid(1), limits) == ("drop", None)


def test_an_old_price_a_changed_price_and_full_storage_stop_new_work_only(world):
    store, limits, clock, _ = world
    done = approved(store, limits)
    begun(store, limits, 2)
    small = fv.Limits({**ENV, "STUDIO_FINISHING_STORAGE_BYTES": str(fv.MAX_OUTPUT["film"] * 2 - 1)})
    assert reason(store.approve, vid(2), small) == "storage_full"
    assert store.claim(vid(2), limits) == ("drop", None) and reason(store.approve, vid(2), limits) == "storage_full"        # decided for good
    for n, over in ((3, {"STUDIO_FINISHING_RUN_MICRO": "100001"}), (4, {"STUDIO_FINISHING_VERSION_MICRO": "499999"})):
        begun(store, limits, n)
        assert reason(store.approve, vid(n), fv.Limits({**ENV, **over})) == "price_changed"
    clock.go(days=30)
    begun(store, limits, 5)
    assert reason(store.approve, vid(5), limits) == "price_too_old"
    assert store.owned(P1, OWNER_ID, done["id"]) and len(store.listed(P1, OWNER_ID)) == 5


@pytest.mark.parametrize("name", sorted(ENV))
def test_a_missing_or_odd_limit_turns_the_feature_off(name):
    for bad in (None, "", "-1", "1.5", "x", " 1"):
        env = {**ENV, name: bad} if bad is not None else {k: v for k, v in ENV.items() if k != name}
        assert reason(fv.Limits, env) == "versions_off"


def test_someone_elses_version_looks_like_a_missing_one(world):
    store, limits, _, _ = world
    approved(store, limits)
    other = str(uuid.UUID(int=0x99))
    for project, owner, version in ((other, OWNER_ID, vid(1)), (P1, other, vid(1)), (P1, OWNER_ID, vid(2)), (P1, OWNER_ID, "x"), (P1, OWNER_ID, None)):
        assert reason(store.owned, project, owner, version) == "version_missing"
    assert store.listed(P1, other) == [] and store.listed(other, OWNER_ID) == []
    assert reason(begun, store, limits, owner=other) == "version_missing"


# ------------------------------------------------------------------ the logo file
def logo_file(kind="PNG", mode="RGBA", size=(400, 100), ink="blue", page=(0, 0, 0, 0)):
    im = Image.new("RGBA", size, page)
    ImageDraw.Draw(im).rectangle((size[0] // 8, size[1] // 4, size[0] * 7 // 8, size[1] * 3 // 4), fill=ink)
    out = io.BytesIO()
    im.convert(mode).save(out, kind, **({"exif": b"Exif\0\0secret-place"} if kind == "JPEG" else {}))
    return out.getvalue()


def test_a_logo_is_written_again_trimmed_and_can_lose_a_plain_background_or_turn_white():
    data, w, h, light = fl.clean(logo_file())
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and (w, h) == (301, 51) and light < 60
    flat = logo_file("JPEG", "RGB", page="white")
    kept, w0, h0, _ = fl.clean(flat)
    assert (w0, h0) == (400, 100) and b"secret-place" not in kept
    cut, w1, h1, _ = fl.clean(flat, remove_background=True)
    assert abs(w1 - 301) < 12 and abs(h1 - 51) < 12
    white, *_, light = fl.clean(flat, remove_background=True, white=True)
    im = Image.open(io.BytesIO(white))
    assert light == 255 and im.mode == "RGBA" and im.convert("RGB").getextrema() == ((255, 255),) * 3 and im.getpixel((w1 // 2, h1 // 2))[3] == 255
    assert fl.clean(logo_file(size=(4000, 3000)))[1] <= 1280


@pytest.mark.parametrize("raw,why", [(b"<svg xmlns='http://www.w3.org/2000/svg'/>", "logo_invalid"), (b"", "logo_invalid"), (b"%PDF-1.7", "logo_invalid"),
                                     (logo_file()[:200], "logo_invalid"), (b"x" * (fl.MAX_UPLOAD + 1), "logo_too_large"),
                                     (logo_file(ink=(0, 0, 0, 0)), "logo_empty"), (logo_file(size=(9000, 20)), "logo_too_large"), (logo_file(size=(15, 100)), "logo_too_small")])
def test_a_wrong_logo_file_is_refused(raw, why):
    assert reason(fl.clean, raw) == why


def test_a_busy_background_is_never_removed_by_guessing():
    im = Image.linear_gradient("L").convert("RGB")
    out = io.BytesIO()
    im.save(out, "PNG")
    assert reason(fl.clean, out.getvalue(), remove_background=True) == "logo_background_not_plain"


def show(**over):
    return {"start_ms": 0, "end_ms": 2000, "position": "bottom-right", "width_percent": 20, "fade_in_ms": 0, "fade_out_ms": 0, "black_from_ms": None, "black_to_ms": None, **over}


def logo(*rows, **over):
    return {"image": "a" * 64, "width": 400, "height": 100, "light": 255, "appearances": list(rows) or [show()], **over}


@pytest.mark.parametrize("doc,why", [
    (logo(show(position="middle")), "logo_settings_invalid"), (logo(show(width_percent=81)), "logo_settings_invalid"), (logo(show(width_percent=20.0)), "logo_settings_invalid"),
    (logo(show(start_ms=True)), "logo_settings_invalid"), (logo(show(end_ms=4001)), "logo_settings_invalid"), (logo(show(extra=1)), "logo_settings_invalid"),
    (logo(show(end_ms=499)), "logo_time_invalid"), (logo(show(fade_in_ms=1500, fade_out_ms=501)), "logo_time_invalid"),
    (logo(show(), show(start_ms=1999, end_ms=3000)), "logo_times_overlap"), (logo(*[show()] * 4), "logo_settings_invalid"), (logo(appearances=[]), "logo_settings_invalid"),
    (logo(show(black_from_ms=100)), "logo_settings_invalid"), (logo(show(black_from_ms=500, black_to_ms=2001)), "logo_time_invalid"), (logo(show(black_from_ms=500, black_to_ms=500)), "logo_time_invalid"),
    (logo(show(width_percent=60), width=100, height=100), "logo_too_tall"), (logo(image="../x"), "logo_settings_invalid"), ([], "logo_settings_invalid"),
    (logo(show(position="0:enable=1")), "logo_settings_invalid")])
def test_settings_outside_the_ranges_are_refused_whoever_filled_them_in(doc, why):
    got = reason(fl.checked, doc, 4)
    assert got == why or (why, got) == ("logo_settings_invalid", "logo_time_invalid")


# ------------------------------------------------------------------ the picture itself
FF = "/usr/bin/ffmpeg"


@pytest.fixture(scope="module")
def film(tmp_path_factory):
    """Four seconds: grey, with a cut to lighter grey at 2.5 s, and a tone."""
    root = tmp_path_factory.mktemp("film")
    out = root / "film.mp4"
    subprocess.run([FF, "-v", "error", "-f", "lavfi", "-i", "color=c=0x303030:s=1280x720:r=24:d=2.5", "-f", "lavfi", "-i", "color=c=0xe0e0e0:s=1280x720:r=24:d=1.5",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=4", "-filter_complex", "[0][1]concat=n=2:v=1:a=0,format=yuv420p[v]",
                    "-map", "[v]", "-map", "2:a", "-c:v", "libx264", "-crf", "10", "-c:a", "aac", "-ac", "1", "-t", "4", str(out)], check=True)
    return out


def work(tmp_path, film, **over):
    import shutil
    shutil.copy(film, tmp_path / "film.mp4")
    data, w, h, light = fl.clean(logo_file(ink="white"), white=True)
    (tmp_path / "logo.png").write_bytes(data)
    return tmp_path / "film.mp4", dict(width=w, height=h, light=light, **over)


def pixels(path, x, y):
    raw = subprocess.run([FF, "-v", "error", "-i", str(path), "-vf", f"crop=8:8:{x}:{y},scale=1:1,format=gray", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    assert len(raw) == 96
    return list(raw)


def test_the_two_treatments_of_december_29_on_exact_frames_with_the_sound_untouched(tmp_path, film):
    path, extra = work(tmp_path, film)
    doc = fl.checked(logo(show(end_ms=1500, width_percent=18, fade_out_ms=500),
                          show(start_ms=2000, end_ms=4000, position="center", width_percent=48, fade_in_ms=500, black_from_ms=3000, black_to_ms=3500), **extra), 4)
    out, size, digest = fm.make_film(path, doc, 4, root=tmp_path, max_bytes=10**8, deadline=time.monotonic() + 120)
    assert size == out.stat().st_size and digest == sha256(out.read_bytes()).hexdigest()
    w, h, x, y = fl.placed(doc, doc["appearances"][0])
    corner = pixels(out, x + w // 2 - 4, y + h // 2 - 4)
    assert all(v > 225 for v in corner[:24]) and all(a >= b - 3 for a, b in zip(corner[24:36], corner[25:36])) and all(abs(v - 0x30) < 6 for v in corner[36:60])
    middle, edge = pixels(out, 636, 356), pixels(out, 20, 20)
    assert all(abs(v - 0x30) < 6 for v in middle[:48]) and all(v > 225 for v in middle[60:])     # fully there from 2.5 s and it stays
    assert all(abs(v - 0xE0) < 6 for v in edge[60:72]) and all(v < 20 for v in edge[84:])         # the picture behind it is black from 3.5 s
    sound = lambda p: subprocess.run([FF, "-v", "error", "-i", str(p), "-map", "0:a", "-c", "copy", "-f", "adts", "-"], capture_output=True, check=True).stdout  # noqa: E731
    assert sound(out) == sound(film)


@pytest.mark.parametrize("position", fl.POSITIONS)
def test_every_position_is_where_the_form_says(tmp_path, film, position):
    path, extra = work(tmp_path, film)
    doc = fl.checked(logo(show(position=position), **extra), 4)
    out, *_ = fm.make_film(path, doc, 4, root=tmp_path, max_bytes=10**8, deadline=time.monotonic() + 120)
    w, h, x, y = fl.placed(doc, doc["appearances"][0])
    assert pixels(out, x + w // 2 - 4, y + h // 2 - 4)[10] > 225 and pixels(out, x + w // 2 - 4, y + h // 2 - 4)[48] < 60
    for px, py in ((max(0, x - 20), max(0, y - 20)), (min(1272, x + w + 12), min(712, y + h + 12))):
        assert abs(pixels(out, px, py)[10] - 0x30) < 6


def test_stills_show_the_right_moments_and_warn_of_a_cut_and_of_a_hidden_logo(tmp_path, film):
    path, extra = work(tmp_path, film)
    doc = fl.checked(logo(show(end_ms=1000, position="top-left"), show(start_ms=2000, end_ms=4000, position="center"), **extra), 4)
    paths, notes = fm.make_stills(path, doc, 4, root=tmp_path, deadline=time.monotonic() + 120)
    assert len(paths) == 6 and all(Image.open(p).size == (640, 360) for p in paths)
    assert [c["appearance"] for c in notes["cuts"]] == [2] and abs(notes["cuts"][0]["at_ms"] - 2500) < 45
    assert {n["appearance"] for n in notes["hard_to_see"]} == {2} and all(n["at_ms"] >= 2500 for n in notes["hard_to_see"])


def test_a_film_that_is_not_what_its_plan_says_is_refused(tmp_path, film):
    path, extra = work(tmp_path, film)
    doc = logo(**extra)
    late = time.monotonic() + 120
    assert reason(fm.make_film, path, doc, 5, root=tmp_path, max_bytes=10**8, deadline=late) == "film_unexpected"
    path.write_bytes(b"not a film")
    assert reason(fm.make_film, path, doc, 4, root=tmp_path, max_bytes=10**8, deadline=late) == "film_unreadable"


# ------------------------------------------------------------------ the whole path: API, queue, job, file
import film_version_routes as fvr  # noqa: E402
import finishing_job_main as job  # noqa: E402
import intake_scope  # noqa: E402
from azure.core.exceptions import ServiceRequestError  # noqa: E402
from hosted_lv_fakes import MemContainer  # noqa: E402
from r53_synthetic import OTHER_H, OWNER_H, PROJECT  # noqa: E402
from test_r53_acceptance import make, pytestmark as needs_ffmpeg, until  # noqa: E402, F401

CONTAINERS = {"STUDIO_FILMS_CONTAINER": "https://synthetic.blob.core.windows.net/videos", "STUDIO_VERSIONS_CONTAINER": "https://synthetic.blob.core.windows.net/versions",
              "STUDIO_FINISHING_QUEUE": "https://synthetic.queue.core.windows.net/finishing", "STUDIO_VERSIONS_TABLE_ACCOUNT": "synthetic", "STUDIO_VERSIONS_TABLE": "FilmVersions"}


class Queue:
    """At least once, with a hidden time, like Azure's."""

    def __init__(self, clock):
        self.clock, self.rows, self.down = clock, [], False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def send_message(self, content, *, time_to_live):
        assert time_to_live == -1
        if self.down:
            raise ServiceRequestError("synthetic")
        self.rows.append({"content": content, "at": self.clock(), "n": 0})

    def receive_messages(self, *, max_messages, visibility_timeout):
        from types import SimpleNamespace
        for r in self.rows:
            if r["at"] <= self.clock():
                r["n"] += 1
                r["at"] = self.clock() + timedelta(seconds=visibility_timeout)
                return [SimpleNamespace(content=r["content"], dequeue_count=r["n"], row=r)]
        return []

    def update_message(self, m, *, visibility_timeout):
        m.row["at"] = self.clock() + timedelta(seconds=visibility_timeout)

    def delete_message(self, m):
        self.rows.remove(m.row)


class Outputs(MemContainer):
    def list_blobs(self, *, name_starts_with):
        return [{"name": k, "size": v["path"].stat().st_size} for k, v in self.objects.items() if k.startswith(name_starts_with)]


class Studio54:
    """The real API routes and the real job over the synthetic Studio's finished film."""

    def __init__(self, s, monkeypatch, tmp_path):
        self.s, self.table, self.queue = s, Table(), Queue(s.clock)
        self.outputs = Outputs(CONTAINERS["STUDIO_VERSIONS_CONTAINER"], tmp_path / "versions")
        self.env = {**ENV, **CONTAINERS, "STUDIO_FINISHING_PRICES_READ": s.clock().date().isoformat()}
        for k, v in self.env.items():
            monkeypatch.setenv(k, v)
        import os
        monkeypatch.setenv("STUDIO_INTAKE_SCOPES", ",".join(x for x in (os.environ.get("STUDIO_INTAKE_SCOPES"), intake_scope.VERSION_SCOPE) if x))
        monkeypatch.setattr(fvr, "_versions_table", lambda: self.table)
        monkeypatch.setattr(fvr, "_versions_container", lambda: _Open(self.outputs))
        monkeypatch.setattr(fvr, "_queue", lambda: self.queue)
        real = fv.Store.__init__
        monkeypatch.setattr(fv.Store, "__init__", lambda me, table, *, clock=s.clock: real(me, table, clock=clock))
        s.collector()
        q = s.quote()
        assert s.build(q, s.preview(q).json()).status_code == 200
        assert until(s, q["quote_id"], ("ready",), 60)["phase"] == "ready"
        self.quote_id = q["quote_id"]

    def url(self, tail):
        return f"/projects/{PROJECT}/{tail}"

    def upload(self, raw=None, headers=OWNER_H):
        return self.s.api.post(self.url("film-logos"), content=raw or logo_file(ink="white"), headers={**headers, "Content-Type": "image/png"})

    def ask(self, image, kind="film", **over):
        return {"kind": kind, "quote_id": self.quote_id, "logo": {"image": image, "appearances": [show(fade_out_ms=500)]}, **over}

    def preview(self, doc, headers=OWNER_H):
        return self.s.api.post(self.url("film-versions/preview"), json=doc, headers=headers)

    def approve(self, doc, seen, n=1, headers=OWNER_H, **over):
        return self.s.api.post(self.url("film-versions"), headers=headers, json={
            **doc, "version_id": vid(n), "settings_digest": seen["settings_digest"], "maximum_micro": seen["maximum_micro"], **over})

    def checked(self, name, answer, sent=None):
        """Every real answer must also pass the gateway's own field-by-field check."""
        from studio_durable_gateway import versions as gwv
        if sent is not None:
            assert name == gwv.LOGO or gwv.payload_ok(name, sent)
            return gwv.receipt(name, answer.json(), sent)
        return gwv.read(name, answer.json())

    def made(self, n=1, **kw):
        doc = self.ask(self.upload().json()["image"], **kw)
        got = self.approve(doc, self.preview(doc).json(), n)
        assert got.status_code == 202, got.text
        return got.json()

    def run(self, **containers):
        out = io.StringIO()
        env = {**self.env, "AZURE_CLIENT_ID": str(uuid.UUID(int=1)), "STUDIO_REFERENCE_CONTAINER": "https://synthetic.blob.core.windows.net/references"}
        code = job.main(env=env, out=out, deps=(self.queue, fv.Store(self.table), {"films": self.s.container, "uploads": self.s.images, "outputs": self.outputs, **containers}))
        return code, json.loads(out.getvalue())

    def get(self, tail, headers=OWNER_H, **kw):
        return self.s.api.get(self.url(tail), headers={**headers, **kw})


class _Open:
    def __init__(self, container):
        self.container = container

    def __enter__(self):
        return self.container

    def __exit__(self, *_):
        pass


@pytest.fixture
def studio(make, monkeypatch, tmp_path):  # noqa: F811
    return Studio54(make(), monkeypatch, tmp_path)


def test_a_logo_becomes_a_new_version_beside_an_unchanged_film_and_nothing_goes_to_fal(studio, capfd):
    st, s = studio, studio.s
    posts, money = s.fal.posts, s.money()
    before = {k: (v["etag"], v["path"].read_bytes()) for k, v in s.container.objects.items()}
    kept = st.upload()
    assert kept.status_code == 201, kept.text
    assert set(kept.json()) == {"image", "width", "height", "light"}
    white = s.api.post(st.url(f"film-logos/{kept.json()['image']}/treated"), json={"remove_background": False, "white": True}, headers=OWNER_H)
    assert white.status_code == 201 and white.json()["light"] == 255
    doc = st.ask(white.json()["image"])
    seen = st.preview(doc)
    assert seen.status_code == 200 and seen.json()["maximum_micro"] == 500_000 and not st.table.rows and not st.queue.rows        # a look writes nothing
    st.checked("lv-logo", kept, {})
    st.checked("lv-logo-treated", white, {"remove_background": False, "white": True})
    st.checked("lv-version-preview", seen, doc)
    got = st.approve(doc, seen.json())
    st.checked("lv-version", got, {**doc, "version_id": vid(1), "settings_digest": seen.json()["settings_digest"], "maximum_micro": 500_000})
    assert got.status_code == 202 and got.json()["state"] == "approved" and [r["content"] for r in st.queue.rows] == [vid(1)]
    assert st.approve(doc, seen.json()).json() == got.json() and len(st.queue.rows) == 1                                          # sent twice, made once
    code, report = st.run()
    assert (code, report["state"], report["version"]) == (0, "ready", vid(1)) and st.queue.rows == []
    v = st.get(f"film-versions/{vid(1)}").json()
    assert v["state"] == "ready" and [f["name"] for f in v["files"]] == ["version.mp4"] and "etag" not in json.dumps(v) and "film-versions/" not in json.dumps(v)
    body = st.get(f"film-versions/{vid(1)}/file")
    assert body.status_code == 200 and sha256(body.content).hexdigest() == v["files"][0]["sha256"] and body.headers["content-type"] == "video/mp4"
    part = st.get(f"film-versions/{vid(1)}/file", Range="bytes=0-9")
    assert part.status_code == 206 and part.content == body.content[:10]
    assert (s.fal.posts, s.money()) == (posts, money) and {k: (v["etag"], v["path"].read_bytes()) for k, v in s.container.objects.items()} == before
    st.checked("lv-version-list", st.get("film-versions"))
    st.checked("lv-version-read", st.get(f"film-versions/{vid(1)}"))
    listed = st.get("film-versions").json()
    assert [x["version_id"] for x in listed["versions"]] == [vid(1)] and listed["money"]["reserved_micro"] == 0 and listed["money"]["spent_micro"] == 100_000
    assert listed["money"]["stored_bytes"] == len(body.content)
    logs = capfd.readouterr()
    assert white.json()["image"] not in logs.out + logs.err and "appearances" not in logs.out + logs.err


def test_stills_come_first_and_name_what_to_look_at(studio):
    st = studio
    st.made(kind="stills")
    assert st.run()[1]["state"] == "ready"
    v = st.get(f"film-versions/{vid(1)}").json()
    assert [f["name"] for f in v["files"]] == ["still-1.jpg", "still-2.jpg", "still-3.jpg"] and set(v["notes"]) == {"cuts", "hard_to_see"}
    import base64
    got = st.get(f"film-versions/{vid(1)}/stills")
    st.checked("lv-version-stills", got)
    st.checked("lv-version-read", st.get(f"film-versions/{vid(1)}"))
    pictures = [base64.b64decode(p["jpeg"]) for p in got.json()["stills"]]
    assert got.status_code == 200 and [Image.open(io.BytesIO(p)).size for p in pictures] == [(640, 360)] * 3 and len(got.content) < 1024 * 1024
    assert st.get(f"film-versions/{vid(1)}/file").status_code == 404


def test_another_person_is_refused_everywhere_and_learns_nothing(studio):
    st, s = studio, studio.s
    st.made()
    st.run()
    doc = st.ask("a" * 64)
    answers = [st.upload(headers=OTHER_H), st.preview(doc, headers=OTHER_H), st.approve(doc, {"settings_digest": "a" * 64, "maximum_micro": 1}, 2, headers=OTHER_H),
               s.api.post(st.url(f"film-logos/{'a' * 64}/treated"), json={"remove_background": True, "white": True}, headers=OTHER_H)]
    answers += [st.get(t, headers=OTHER_H) for t in ("film-versions", f"film-versions/{vid(1)}", f"film-versions/{vid(1)}/file", f"film-versions/{vid(1)}/stills")]
    assert {a.status_code for a in answers} == {403} and {s.api.get(st.url("film-versions")).status_code} == {401}


def test_a_changed_setting_price_or_film_needs_a_new_look(studio):
    st = studio
    image = st.upload().json()["image"]
    doc = st.ask(image)
    seen = st.preview(doc).json()
    other = {**doc, "logo": {"image": image, "appearances": [show(fade_out_ms=501)]}}
    for changed, over in ((other, {}), (doc, {"maximum_micro": 499_999}), (doc, {"maximum_micro": 500_000.0}), (doc, {"settings_digest": "b" * 64}), ({**doc, "kind": "stills"}, {})):
        assert st.approve(changed, seen, **over).status_code == 409, over
    for bad in ({**doc, "extra": 1}, {**doc, "kind": "voice"}, {**doc, "quote_id": "x"}, {**doc, "logo": {**doc["logo"], "width": 5}}, st.ask("f" * 64), st.ask("../../x")):
        assert st.preview(bad).status_code in (404, 422), bad
    assert not st.table.rows and not st.queue.rows


def test_without_a_message_there_is_no_approval_and_no_money_is_held(studio):
    st = studio
    doc = st.ask(st.upload().json()["image"])
    seen = st.preview(doc).json()
    st.queue.down = True
    assert st.approve(doc, seen).status_code == 503
    assert fv.Store(st.table).get(vid(1))["state"] == "intent" and budget(fv.Store(st.table), PROJECT)["reserved"] == 0
    st.queue.down = False
    assert st.approve(doc, seen).json()["state"] == "approved"                   # the same request again finishes it
    assert st.run()[1]["state"] == "ready"


@pytest.mark.parametrize("step", ["film read", "upload", "read back", "final write", "delete"])
def test_a_crash_at_any_step_leaves_no_false_result_and_the_next_run_finishes_once(studio, monkeypatch, step):
    st = studio
    st.made()
    armed = {"on": True}

    def once(real):
        def call(*a, **k):
            if armed.pop("on", None):
                raise ServiceRequestError("synthetic: the run died here")
            return real(*a, **k)
        return call
    if step == "film read":
        monkeypatch.setattr(job, "_film", once(job._film))
    elif step == "upload":
        monkeypatch.setattr(job, "_keep", once(job._keep))
    elif step == "read back":
        monkeypatch.setattr(job, "_read_back", once(job._read_back))
    elif step == "final write":
        monkeypatch.setattr(fv.Store, "_end", once(fv.Store._end))
    else:
        monkeypatch.setattr(st.queue, "delete_message", once(st.queue.delete_message))
    code, _ = st.run()
    v = st.get(f"film-versions/{vid(1)}").json()
    assert v["state"] == ("ready" if step == "delete" else "approved") and len(st.queue.rows) == 1 and (v["files"] != []) == (step == "delete")
    st.s.clock.t += timedelta(minutes=20)
    code, report = st.run()
    done = st.get(f"film-versions/{vid(1)}").json()
    assert (code, report["state"], st.queue.rows, done["state"]) == (0, "ready" if step != "delete" else "final", [], "ready")
    b = budget(fv.Store(st.table), PROJECT)
    assert b["reserved"] == 0 and b["spent"] == (100_000 if step == "delete" else 200_000)
    assert b["stored"] == sum(f["size"] for f in st.outputs.list_blobs(name_starts_with="film-versions/"))          # a lost run's file still counts


def test_a_repeated_and_a_reordered_message_make_nothing_twice(studio):
    st = studio
    st.made(1)
    st.queue.rows.append(dict(st.queue.rows[0]))
    st.queue.rows.insert(0, {"content": vid(77), "at": st.s.clock(), "n": 0})                    # no such version
    st.queue.rows.append({"content": "not an id", "at": st.s.clock(), "n": 0})
    reports = [st.run() for _ in range(5)]
    assert [r["state"] for _, r in reports if "state" in r] == ["final", "ready", "final"] and reports[3][0] == 2 and reports[4][1]["idle"]
    assert st.queue.rows == [] and len(st.outputs.objects) == 1


def test_a_changed_film_or_logo_fails_with_its_reason_and_gives_the_money_back(studio):
    st = studio
    st.made(1)
    st.made(2, logo={"image": st.upload(logo_file(ink="red")).json()["image"], "appearances": [show()]})
    red = [k for k in st.s.images.objects if k.startswith("logos/")][-1]
    st.s.images.objects[red]["path"].write_bytes(b"other bytes")
    film_key = next(k for k in st.s.container.objects if k.endswith("final.mp4"))
    assert st.run()[1]["state"] == "ready"
    assert st.run()[1] | {"at": 0} == {"at": 0, "job": "finishing", "version": vid(2), "state": "failed", "run": 1, "reason": "logo_changed"}
    st.made(3)
    st.s.container.objects[film_key]["etag"] = '"changed"'
    assert st.run()[1]["reason"] == "film_changed"
    assert budget(fv.Store(st.table), PROJECT)["reserved"] == 0
    assert st.get(f"film-versions/{vid(1)}/file").status_code == 200            # what was made stays


def test_five_runs_that_cannot_reach_storage_end_with_the_reason(studio, monkeypatch):
    st = studio
    st.made()

    def down(*_a, **_k):
        raise job.TryAgain("storage_unavailable")
    monkeypatch.setattr(job, "_film", down)
    states = []
    for _ in range(6):
        states.append(st.run()[1]["state"])
        st.s.clock.t += timedelta(minutes=20)
    assert states == ["approved"] * 5 + ["failed"] and st.queue.rows == []
    v = st.get(f"film-versions/{vid(1)}").json()
    st.checked("lv-version-list", st.get("film-versions"))
    assert (v["state"], v["reason"]) == ("failed", "storage_unavailable") and budget(fv.Store(st.table), PROJECT)["spent"] <= 500_000


def test_it_is_off_until_every_setting_is_there_and_paused_with_the_intake(studio, monkeypatch):
    st = studio
    for name in (*ENV, "STUDIO_FINISHING_QUEUE", "STUDIO_VERSIONS_CONTAINER"):
        with monkeypatch.context() as m:
            m.delenv(name)
            assert st.get("film-versions").status_code == 404 and st.upload().status_code == 404, name
    with monkeypatch.context() as m:
        m.setenv("STUDIO_INTAKE_PAUSED", "true")
        m.setenv("STUDIO_INTAKE_SCOPES", "long-video-quotes")
        assert st.upload().status_code == 503 and st.get("film-versions").status_code == 200
        m.setenv("STUDIO_INTAKE_SCOPES", intake_scope.VERSION_SCOPE)
        assert st.upload().status_code == 201
        m.setenv("STUDIO_INTAKE_PAUSED", "all")
        assert st.upload().status_code == 503


def test_the_job_refuses_a_fal_key_a_ledger_address_and_shared_containers():
    env = {**ENV, **CONTAINERS, "AZURE_CLIENT_ID": str(uuid.UUID(int=1)), "STUDIO_REFERENCE_CONTAINER": "https://synthetic.blob.core.windows.net/references"}
    assert job.validate_settings(env)
    for over in ({k: "x"} for k in job.FORBIDDEN):
        with pytest.raises(ValueError, match="not allowed"):
            job.validate_settings({**env, **over})
    for over in ({k: ""} for k in job.SETTINGS):
        with pytest.raises(ValueError, match="missing"):
            job.validate_settings({**env, **over})
    for over in ({"STUDIO_VERSIONS_CONTAINER": env["STUDIO_FILMS_CONTAINER"]}, {"STUDIO_FINISHING_QUEUE": "https://evil.example/q"}):
        with pytest.raises(ValueError):
            job.validate_settings({**env, **over})


def test_every_reason_the_code_can_give_is_known_to_the_gateway():
    from pathlib import Path

    from studio_durable_gateway import versions as gwv
    root = Path(fv.__file__).parent
    text = "".join((root / n).read_text() for n in ("film_logo.py", "film_versions.py", "finishing_media.py", "finishing_job_main.py"))
    said = set(re.findall(r'(?:LogoRefused|MediaRefused|TryAgain|VersionRefused)\("([a-z_]+)"\)', text)) | set(re.findall(r'_need\(.*, "([a-z_]+)"\)', text))
    internal = {"unavailable", "version_missing", "version_invalid", "versions_off"}                # a 404 or 503, never a reason
    assert said - internal <= gwv._ENDED, said - internal - gwv._ENDED
