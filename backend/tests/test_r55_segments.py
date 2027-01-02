"""Release 5.5 (R220, offline): the private list of saved clips, their download and the bin.

The real API, ledger writer, joining job and media checks over the synthetic Studio. ``films`` adds to the stand-in for the
private storage what only the bin's job uses: a delete under an ETag.
"""
import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[2] / "gateway"))               # GitHub's run has only the backend on its path

import io
import json
import os
import re
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

import pytest
from azure.core.exceptions import ServiceRequestError

import film_segments as seg
import film_version_routes as fvr
import long_video_routes as routes
import r53_synthetic as syn
from hosted_lv_fakes import MemBlob
from studio_durable_gateway import segments as gw
from r53_synthetic import OTHER_H, OWNER_H, PROJECT
from test_r53_acceptance import seen, until
from test_r54_part3 import make, studio  # noqa: F401


def films(s, monkeypatch):
    """The synthetic storage with a delete; every one is written down."""
    c, c.deleted = s.container, []

    def delete_blob(self, *, etag, match_condition):
        self._check(etag, match_condition)
        del c.objects[self.name]
        c.deleted.append(self.name)
    monkeypatch.setattr(MemBlob, "delete_blob", delete_blob, raising=False)
    return c


def installed(table):
    """Every install begins with a Stop of the voice services, which writes the project's budget row; then Start."""
    import film_versions as fv
    store = fv.Store(table)
    store.stop(PROJECT)
    store.start(PROJECT)


@pytest.fixture
def lib(studio, monkeypatch):  # noqa: F811
    st = studio
    st.films = films(st.s, monkeypatch)
    monkeypatch.setenv(seg.SETTING, "1")
    installed(st.table)
    import film_segment_routes as fsr
    monkeypatch.setattr(fsr, "datetime", st.s.time)
    monkeypatch.setattr(fsr, "_bin", lambda: seg.Bin(st.table, clock=st.s.clock))
    # the one line that connects the bin with a redo and with its approval; it belongs to another lane (v5.5-lane-1.md)
    if "without_binned" not in open(routes.__file__).read():
        real = routes._saved_videos

        def saved_videos():
            from contextlib import nullcontext
            with real() as container:
                return nullcontext(seg.without_binned(container, os.environ, lambda: st.table))
        monkeypatch.setattr(routes, "_saved_videos", saved_videos)
    # the same for the line that holds a plan's clips right before its approval
    if "film_segments.reserve" not in open(routes.__file__).read():
        import ledger_studio
        approve = ledger_studio.approve

        def held(rows, client, quote, **k):
            seg.reserve(os.environ, lambda: seg.Bin(st.table, clock=st.s.clock).t, quote)
            return approve(rows, client, quote, **k)
        monkeypatch.setattr(ledger_studio, "approve", held)
    return st


def url(tail=""):
    return f"/projects/{PROJECT}/film-segments" + tail


def get(st, tail="", headers=OWNER_H, **more):
    """Every real answer must also pass the gateway's own field-by-field check."""
    got = st.s.api.get(url(tail), headers={**headers, **more})
    if got.status_code == 200 and not tail.endswith("/file"):
        gw.read("lv-segment-list" if not tail else "lv-segment-uses" if tail.endswith("/uses") else "lv-segment-video", got.json())
    return got


def post(st, tail, doc=None, headers=OWNER_H):
    got = st.s.api.post(url(tail), headers=headers, **({"json": doc} if doc is not None else {}))
    if got.status_code == 200:
        gw.receipt("lv-segment-" + tail.rpartition("/")[2], tail.split("/")[1], got.json())
    elif got.status_code == 409:
        assert got.json()["detail"]["code"] in gw.REASONS
    return got


def code(answer):
    return answer.status_code, answer.json()["detail"]["code"]


def binned(st, n=1, quote=None):
    q = quote or st.quote_id
    had = get(st, f"/{q}/{n}/uses").json()
    return post(st, f"/{q}/{n}/bin", {"confirm": had["confirm"]})


def clips(st, quote=None):
    return get(st, f"/{quote or st.quote_id}").json()["clips"]


# ------------------------------------------------------------------ the list and the download
def test_every_saved_clip_is_listed_and_downloads_byte_for_byte(lib):
    st = lib
    doc = get(st).json()
    assert [(v["quote_id"], v["clips"], v["binned"]) for v in doc["videos"]] == [(st.quote_id, 2, 0)] and doc["videos"][0]["approved_at"]
    rows = clips(st)
    assert [(r["position"], r["state"], r["duration_s"], r["until"]) for r in rows] == [(1, "saved", 5, None), (2, "saved", 5, None)]
    assert doc["bytes"] == sum(r["size_bytes"] for r in rows)
    for r in rows:
        got = get(st, f"/{st.quote_id}/{r['position']}/file")
        assert got.status_code == 200 and sha256(got.content).hexdigest() == r["sha256"] and len(got.content) == r["size_bytes"] and got.headers["content-type"] == "video/mp4"
    part = get(st, f"/{st.quote_id}/1/file", Range="bytes=0-99")
    assert part.status_code == 206 and len(part.content) == 100


def test_nobody_else_sees_or_changes_anything_and_no_address_leaves(lib):
    st = lib
    confirm = get(st, f"/{st.quote_id}/1/uses").json()["confirm"]
    for answer in (get(st, headers=OTHER_H), get(st, f"/{st.quote_id}", headers=OTHER_H), get(st, f"/{st.quote_id}/1/file", headers=OTHER_H), get(st, f"/{st.quote_id}/1/uses", headers=OTHER_H),
                   post(st, f"/{st.quote_id}/1/bin", {"confirm": confirm}, headers=OTHER_H), post(st, f"/{st.quote_id}/1/back", headers=OTHER_H)):
        assert answer.status_code == 403
    assert get(st, headers={"Authorization": "Bearer nobody"}).status_code == 401
    everything = get(st).text + get(st, f"/{st.quote_id}").text + get(st, f"/{st.quote_id}/1/uses").text + binned(st).text
    assert not re.search(r"https?:|fal\.|blob|etag|long-videos|bind|synthetic shot", everything, re.I)


def test_off_there_is_no_route_and_no_row(lib, monkeypatch):
    st = lib
    monkeypatch.setenv(seg.SETTING, "")
    for answer in (get(st), get(st, f"/{st.quote_id}"), get(st, f"/{st.quote_id}/1/file"), get(st, f"/{st.quote_id}/1/uses"), post(st, f"/{st.quote_id}/1/bin", {"confirm": "x"}), post(st, f"/{st.quote_id}/1/back")):
        assert code(answer) == (404, "segments_off")
    assert all(k[0] != seg.PARTITION for k in st.table.rows)


@pytest.mark.parametrize("tail,status", [("/{q}/3/file", 404), ("/{q}/0/file", 404), ("/{q}/100/file", 404), ("/00000000-0000-4000-8000-000000000001", 404), ("/{q}/3/uses", 404)])
def test_a_clip_that_never_was_is_missing(lib, tail, status):
    assert code(get(lib, tail.format(q=lib.quote_id))) == (status, "segment_missing")


def test_a_lost_file_shows_as_missing_and_a_changed_one_is_not_given(lib):
    st = lib
    key = next(k for k in st.films.objects if "/shots/001/" in k)
    kept = st.films.objects.pop(key)
    assert [r["state"] for r in clips(st)] == ["missing", "saved"]
    st.films.objects[key] = {**kept, "etag": '"other"'}
    assert get(st, f"/{st.quote_id}/1/file").status_code in (404, 409, 503)


# ------------------------------------------------------------------ the bin
def test_the_bin_keeps_the_exact_file_and_gives_it_back(lib):
    st = lib
    before = {k: (v["etag"], v["path"].read_bytes()) for k, v in st.films.objects.items()}
    used = get(st, f"/{st.quote_id}/1/uses").json()
    assert [u["quote_id"] for u in used["used_by"]] == [st.quote_id] and used["in_use"] is False and used["used_by"][0]["finished_at"]
    assert code(post(st, f"/{st.quote_id}/1/bin", {"confirm": "0" * 64})) == (409, "confirm_mismatch")
    assert post(st, f"/{st.quote_id}/1/bin", {"confirm": used["confirm"], "more": 1}).status_code == 422
    row = binned(st).json()["clip"]
    assert (row["position"], row["state"]) == (1, "binned") and row["until"] is None
    assert binned(st).status_code == 200                                                # a second press changes nothing
    assert code(get(st, f"/{st.quote_id}/1/file")) == (409, "segment_in_bin")
    assert [(v["clips"], v["binned"]) for v in get(st).json()["videos"]] == [(1, 1)]
    assert st.s.play(st.quote_id).status_code == 200                                    # the finished video plays on
    assert code(st.s.redo(st.quote_id, {2: "synthetic again"})) == (422, "redo_base_unavailable")       # but not with this clip
    assert st.s.redo(st.quote_id, {1: "synthetic again"}).status_code == 201            # without it, it can
    assert post(st, f"/{st.quote_id}/1/back").json()["clip"]["state"] == "saved"
    assert post(st, f"/{st.quote_id}/1/back").status_code == 200
    assert get(st, f"/{st.quote_id}/1/file").status_code == 200 and st.s.redo(st.quote_id, {2: "synthetic again"}).status_code == 201
    assert {k: (v["etag"], v["path"].read_bytes()) for k, v in st.films.objects.items()} == before
    assert code(post(st, f"/{st.quote_id}/2/back")) == (409, "segment_not_in_bin")
    events = [json.loads(v["doc"])["what"] for k, v in sorted(st.table.rows.items()) if k[0] == seg.PARTITION and k[1].startswith("event:")]
    assert events == ["binned", "back"]
    assert (seg.PARTITION, seg.LIBRARY) in st.table.rows                                 # the lasting row, written before the first mark


def test_a_clip_stays_stored_however_long_it_is_in_the_bin(lib):
    """ADMIN, Jan 1, 2027: a bin without deleting in 5.5."""
    st = lib
    before = {k: (v["etag"], v["path"].read_bytes()) for k, v in st.films.objects.items()}
    binned(st)
    st.s.clock.step(days=400)
    assert clips(st)[0]["state"] == "binned" and clips(st)[0]["until"] is None
    assert post(st, f"/{st.quote_id}/1/back").json()["clip"]["state"] == "saved"
    assert {k: (v["etag"], v["path"].read_bytes()) for k, v in st.films.objects.items()} == before and st.films.deleted == []


def test_no_program_of_the_library_can_delete():
    root = Path(seg.__file__).parent
    for name in ("film_segments.py", "film_segment_routes.py"):
        assert not re.search(r"delete_blob|delete_entity|delete_container|set_blob_tier", (root / name).read_text())
    assert not (root / "film_segment_bin.py").exists()


# ------------------------------------------------------------------ plans that use a clip
def test_a_clip_that_an_approved_plan_still_needs_cannot_go_into_the_bin(lib):
    st = lib
    q = st.s.redo(st.quote_id, {2: "synthetic again"}).json()
    used = get(st, f"/{st.quote_id}/1/uses").json()
    assert [u["quote_id"] for u in used["used_by"]] == [st.quote_id] and not used["in_use"]             # only a price so far
    assert st.s.build(q, st.s.preview(q).json()).status_code == 200
    used = get(st, f"/{st.quote_id}/1/uses").json()
    assert used["in_use"] and code(post(st, f"/{st.quote_id}/1/bin", {"confirm": used["confirm"]})) == (409, "segment_in_use")
    assert until(st.s, q["quote_id"], ("ready",), 60)["phase"] == "ready"
    used = get(st, f"/{st.quote_id}/1/uses").json()
    assert {u["quote_id"] for u in used["used_by"]} == {st.quote_id, q["quote_id"]} and not used["in_use"]       # both videos are named
    assert binned(st).status_code == 200 and st.s.play(q["quote_id"]).status_code == 200
    assert code(st.s.redo(q["quote_id"], {2: "synthetic third"})) == (422, "redo_base_unavailable")


def test_a_price_from_before_the_bin_is_refused_at_the_approval_before_anything_is_paid(lib):
    st = lib
    q = st.s.redo(st.quote_id, {2: "synthetic again"}).json()
    hold = st.s.preview(q).json()
    posts = st.s.fal.posts
    assert binned(st).status_code == 200
    got = st.s.build(q, hold)
    assert got.status_code == 422 and code(got)[1] == "redo_base_unavailable"
    st.s.minutes(10)
    assert st.s.fal.posts == posts


@pytest.mark.parametrize("old_api", [False, True])
def test_an_approval_in_the_same_moment_wins_and_the_clip_stays(lib, monkeypatch, old_api):
    """``old_api``: the approval came through a program that holds no clips; then the second look finds it."""
    st = lib
    if old_api:
        monkeypatch.setattr(seg, "reserve", lambda *a: None)
    q = st.s.redo(st.quote_id, {2: "synthetic again"}).json()
    hold, confirm = st.s.preview(q).json(), get(st, f"/{st.quote_id}/1/uses").json()["confirm"]
    real = seg.Bin.put

    def put(self, *a, **k):
        assert st.s.build(q, hold).status_code == 200                                  # after the last look, before the mark
        return real(self, *a, **k)
    with monkeypatch.context() as m:
        m.setattr(seg.Bin, "put", put)
        assert code(post(st, f"/{st.quote_id}/1/bin", {"confirm": confirm})) == ((409, "segment_in_use") if old_api else (503, "segments_busy"))
    assert code(post(st, f"/{st.quote_id}/1/bin", {"confirm": confirm})) == (409, "segment_in_use")
    assert clips(st)[0]["state"] == "saved" and until(st.s, q["quote_id"], ("ready",), 60)["phase"] == "ready"


def test_an_approval_that_is_still_on_its_way_holds_the_clip_until_the_ledger_closes_it_for_good(lib, monkeypatch):
    """The ledger does not know the plan yet; only the clip's own row does. Time alone proves nothing (review V12, round 2)."""
    import ledger_studio
    st = lib
    q = st.s.redo(st.quote_id, {2: "synthetic again"}).json()
    hold = st.s.preview(q).json()
    with monkeypatch.context() as m:
        m.setattr(ledger_studio, "stage_and_approve", lambda *a, **k: (_ for _ in ()).throw(ZeroDivisionError()))      # the API ends right there
        with pytest.raises(ZeroDivisionError):
            st.s.build(q, hold)
    used = get(st, f"/{st.quote_id}/1/uses").json()
    assert used["in_use"] and code(post(st, f"/{st.quote_id}/1/bin", {"confirm": used["confirm"]})) == (409, "segment_in_use")
    assert clips(st)[0]["state"] == "saved" and code(post(st, f"/{st.quote_id}/1/back")) == (409, "segment_not_in_bin")
    st.s.minutes(75)                                                    # the ledger closed it by itself when its price had ended
    closed = st.s.client(syn.ROLE_API).read("approval", {"key": "approval:" + q["quote_id"]}).result
    assert closed["state"] == "cancelled" and not get(st, f"/{st.quote_id}/1/uses").json()["in_use"] and binned(st).status_code == 200


def test_a_plan_that_the_ledger_never_heard_of_frees_the_clip_only_by_the_ledgers_own_word(lib, monkeypatch):
    import ledger_studio as ls
    st, gone = lib, "00000000-0000-4000-8000-00000000000c"
    client = st.s.client(syn.ROLE_API)
    clip = seg.receipt(client, PROJECT, st.quote_id, 1)
    from types import SimpleNamespace
    slot = SimpleNamespace(quote_id=st.quote_id, position=1, bind_id=clip["bindId"], blob_etag=clip["blobEtag"], size_bytes=clip["sizeBytes"], sha256=clip["sha256"])
    seg.Bin(st.table, clock=st.s.clock).reserve(PROJECT, "o", slot, gone, (st.s.clock() + timedelta(minutes=15)).isoformat())
    assert get(st, f"/{st.quote_id}/1/uses").json()["in_use"]                                # its price still holds
    st.s.minutes(80)
    plans, now = seg.Bin(st.table).read(st.quote_id, 1)[0]["plans"], st.s.clock()
    for later in (timedelta(0), timedelta(days=4000)):
        assert seg.uses(st.s.quotes, client, PROJECT, "o", st.quote_id, 1, clip, now + later, {}, plans)[1] is True      # however long ago: still held
    asked = get(st, f"/{st.quote_id}/1/uses").json()
    assert not asked["in_use"] and client.read("approval", {"key": "approval:" + gone}).code == "not_found"              # the question alone closes nothing
    with monkeypatch.context() as m:
        m.setattr(ls, "cancel", lambda *a, **k: pytest.fail("the general cancel also stops approved work"))
        m.setattr(ls, "close_if_never_approved", lambda *a, **k: (_ for _ in ()).throw(ls.StudioHeld("ledger_unavailable")))
        assert code(post(st, f"/{st.quote_id}/1/bin", {"confirm": asked["confirm"]})) == (503, "segments_unavailable")
    assert clips(st)[0]["state"] == "saved"
    monkeypatch.setattr(ls, "cancel", lambda *a, **k: pytest.fail("the general cancel also stops approved work"))
    assert binned(st).status_code == 200
    closed = client.read("approval", {"key": "approval:" + gone}).result
    assert closed["state"] == "cancelled" and closed["lane"] == "" and closed["maxChargeNano"] == "0"                     # for good; a late approval is refused by it


def test_the_bin_first_then_no_approval_gets_the_clip(lib):
    from types import SimpleNamespace
    from ledger_studio import StudioHeld
    st = lib
    assert binned(st).status_code == 200
    slot = SimpleNamespace(shot=None, quote_id=st.quote_id, position=1, bind_id="a" * 64, blob_etag="e", size_bytes=1, sha256="b" * 64)
    quote = SimpleNamespace(film_slots=(slot,), project_id=PROJECT, owner_id="o", quote_id="q", expires_at=st.s.clock())
    rows = dict(st.table.rows)
    with pytest.raises(StudioHeld, match="redo_base_unavailable"):
        seg.reserve(os.environ, lambda: st.table, quote)
    assert st.table.rows == rows


@pytest.mark.parametrize("setting", ["closed", "", None])
@pytest.mark.parametrize("state", [seg.BINNED, seg.DELETING])
def test_a_lost_setting_overlooks_no_mark(lib, monkeypatch, state, setting):
    """Switched off, set to nothing or taken away: the lasting row decides, not this program's setting."""
    st = lib
    q = st.s.redo(st.quote_id, {2: "synthetic again"}).json()
    hold = st.s.preview(q).json()
    assert binned(st).status_code == 200
    at = (seg.PARTITION, seg.Bin.key(st.quote_id, 1))
    st.table.rows[at] = {**st.table.rows[at], "doc": json.dumps({**json.loads(st.table.rows[at]["doc"]), "state": state})}
    monkeypatch.delenv(seg.SETTING) if setting is None else monkeypatch.setenv(seg.SETTING, setting)
    assert code(get(st)) == (404, "segments_off")
    assert code(st.s.redo(st.quote_id, {2: "synthetic again"})) == (422, "redo_base_unavailable")                      # no new plan
    assert code(st.s.build(q, hold)) == (422, "redo_base_unavailable")                                                # and no approval of an old one


def test_off_and_never_used_two_rows_are_asked_for_and_none_is_written(lib, monkeypatch):
    st = lib
    monkeypatch.delenv(seg.SETTING)
    asked, real = [], type(st.table).get_entity

    def get_entity(*a, **k):
        asked.append(k.get("row_key")) if k.get("row_key") in (seg.LIBRARY, "budget:" + PROJECT) else None
        return real(st.table, *a, **k)
    monkeypatch.setattr(st.table, "get_entity", get_entity)
    q = st.s.redo(st.quote_id, {2: "synthetic again"})
    assert q.status_code == 201 and st.s.build(q.json(), st.s.preview(q.json()).json()).status_code == 200
    assert set(asked) == {seg.LIBRARY, "budget:" + PROJECT} and not [k for k in st.table.rows if k[0] == seg.PARTITION]


def test_when_nobody_knows_whether_marks_count_there_is_no_new_plan(lib, monkeypatch):
    st = lib
    q = st.s.redo(st.quote_id, {2: "synthetic again"}).json()
    hold = st.s.preview(q).json()
    monkeypatch.delenv(seg.SETTING)

    def down(self):
        raise seg.SegmentUncertain("segments_unavailable")
    monkeypatch.setattr(seg.Bin, "active", down)
    assert st.s.redo(st.quote_id, {2: "synthetic again"}).status_code == 503
    posts = st.s.fal.posts
    assert st.s.build(q, hold).status_code == 503 and st.s.fal.posts == posts


def test_the_list_says_when_the_ledger_named_only_the_newest(lib, monkeypatch):
    import fal_capacity_ledger as fcl
    assert "ledger_cut" not in get(lib).json()
    assert seg.BUILDS_PAGE == fcl.BUILDS_PAGE
    monkeypatch.setattr(seg, "BUILDS_PAGE", 1)
    assert get(lib).json()["ledger_cut"] is True


def test_the_list_says_when_it_is_not_whole(lib, monkeypatch):
    st = lib
    got = get(st).json()
    assert got["left_out"] == 0
    monkeypatch.setattr(seg, "MOST", 0)
    less = get(st).json()
    assert less["videos"] == [] and less["left_out"] == len(got["videos"]) > 0 and less["bytes"] == got["bytes"]


def test_a_file_of_the_same_size_that_is_another_one_is_not_called_saved(lib):
    st = lib
    name = next(k for k in st.films.objects if "/shots/001/" in k)
    st.films.objects[name] = {**st.films.objects[name], "etag": '"another"'}
    assert [c["state"] for c in clips(st)][:2] == ["missing", "saved"]


@pytest.mark.parametrize("row", [{"planChunks": 1}, {"planChunks": 1, "plan0": "{"}, {"planChunks": "x"}, {"planChunks": 1, "plan0": '{"film": {"slots": 5}}'}])
def test_a_stored_plan_that_cannot_be_read_ends_the_question(lib, row):
    st = lib
    from long_video_reservations import PARTITION as QUOTES
    st.s.quotes.create_entity({"PartitionKey": QUOTES, "RowKey": "long-quote:00000000-0000-4000-8000-000000000009", "projectId": PROJECT, **row})
    assert code(get(st, f"/{st.quote_id}/1/uses")) == (503, "segments_unavailable")


def test_storage_or_the_table_without_an_answer_is_never_an_empty_list(lib, monkeypatch):
    st = lib

    def down(*_, **__):
        raise ServiceRequestError("synthetic")
    with monkeypatch.context() as m:
        m.setattr(st.films, "list_blobs", down)
        assert code(get(st)) == code(get(st, f"/{st.quote_id}")) == (503, "segments_unavailable")
    with monkeypatch.context() as m:
        m.setattr(st.table, "get_entity", down)
        assert code(get(st, f"/{st.quote_id}/1/file")) == (503, "segments_unavailable")
        assert st.s.redo(st.quote_id, {2: "synthetic again"}).status_code == 503       # nobody knows: no new plan


# ------------------------------------------------------------------ only at Fal, and the content check
def test_a_clip_that_our_check_refused_shows_as_not_saved_with_the_last_day_of_fals_copy(make, monkeypatch, tmp_path):  # noqa: F811
    from test_r54_part2 import Studio54
    from one_clip_media import ClipMediaRejected
    import one_clip_media
    s = make()
    st = Studio54(s, monkeypatch, tmp_path, film=False)
    monkeypatch.setenv(seg.SETTING, "1")
    films(s, monkeypatch)

    def refuses(*a, **k):
        raise ClipMediaRejected("synthetic")
    monkeypatch.setattr(one_clip_media, "validate_one_clip", refuses)
    import happywan_media
    monkeypatch.setattr(happywan_media, "validate_happywan", refuses)
    s.collector()
    q = s.quote()
    assert s.build(q, s.preview(q).json()).status_code == 200
    s.minutes(20)
    row, = clips(st, q["quote_id"])
    assert (row["position"], row["state"], row["until"], row["sha256"]) == (1, "not_saved", None, None)
    monkeypatch.setenv(seg.FAL_DAYS, "7")
    row, = clips(st, q["quote_id"])
    sent = next(iter(s.fal.requests.values()))["at"]
    assert timedelta(0) <= datetime.fromisoformat(row["until"]) - sent - timedelta(days=7) < timedelta(minutes=5)
    assert code(get(st, f"/{q['quote_id']}/1/file")) == (404, "segment_missing")


def test_no_single_clip_goes_out_while_the_content_check_is_on(lib, monkeypatch):
    """ADMIN, January 1, 2027. Also not when its finished video passed or is from before; the list, the bin and the way back stay."""
    import content_safety as cs
    st, monkey = lib, monkeypatch
    monkey.setattr(fvr, "_versions_table", lambda: st.table)
    assert get(st, f"/{st.quote_id}/1/file").status_code == 200 and "no_files" not in get(st).json()
    monkey.setattr(cs.Store, "may_be_seen", lambda *a, **k: None)
    for since in (st.s.clock() - timedelta(days=1), st.s.clock() + timedelta(days=300)):
        with monkey.context() as m:
            m.setenv("STUDIO_SAFETY_SINCE", since.isoformat())
            assert code(get(st, f"/{st.quote_id}/1/file")) == (409, "segment_not_checked") and get(st).json()["no_files"] is True
            assert get(st, f"/{st.quote_id}").json()["clips"] and get(st, f"/{st.quote_id}/1/uses").status_code == 200
    assert get(st, f"/{st.quote_id}/1/file").status_code == 200


def test_the_pause_of_the_studio_stops_the_bin_and_its_own_scope_opens_it(lib, monkeypatch):
    st = lib
    confirm = get(st, f"/{st.quote_id}/1/uses").json()["confirm"]
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "all")
    assert code(post(st, f"/{st.quote_id}/1/bin", {"confirm": confirm})) == (503, "studio_intake_paused")
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", "film-versions")
    assert post(st, f"/{st.quote_id}/1/bin", {"confirm": confirm}).status_code == 200 and post(st, f"/{st.quote_id}/1/back").status_code == 200


@pytest.mark.parametrize("setting", [None, "closed"])
def test_without_the_table_nobody_may_say_that_no_clip_was_ever_in_the_bin(setting):
    """A lost table setting is no proof that the library was never used: a plan that wants a saved clip is refused."""
    env = {} if setting is None else {seg.SETTING: setting}
    with pytest.raises(seg.SegmentUncertain):
        seg.marks_count(env, lambda: pytest.fail("there is no table to ask"), PROJECT)


def test_an_approval_at_the_very_moment_of_the_bins_question_is_never_cancelled(lib, monkeypatch):
    """Review V12, round 3, HIGH 3. The ledger did not know the plan when it was asked, and then the approval arrives first."""
    import ledger_studio as ls
    st = lib
    st.s.redo(st.quote_id, {2: "synthetic again"})
    q = st.s.redo(st.quote_id, {2: "synthetic again"}).json()
    hold = st.s.preview(q).json()
    real, seen_ = ls.close_if_never_approved, []
    client = st.s.client(syn.ROLE_API)
    key = {"key": "approval:" + q["quote_id"]}

    def late(c, plan):
        assert plan == q["quote_id"] and client.read("approval", key).code == "not_found"
        with monkeypatch.context() as m:
            m.setattr(seg, "marks_count", lambda *a: False)              # its clips were held before; only the approval itself is late
            assert st.s.build(q, hold).status_code == 200
        seen_.append(real(c, plan))
        return seen_[-1]
    monkeypatch.setattr(ls, "close_if_never_approved", late)
    monkeypatch.setattr(ls, "cancel", lambda *a, **k: pytest.fail("the general cancel also stops approved work"))
    now = datetime.now().astimezone()
    with_past = {q["quote_id"]: (now - timedelta(hours=2)).isoformat()}
    seg.settle(client, with_past, now)
    assert seen_ == [False]
    a = client.read("approval", key).result
    assert a["state"] != "cancelled" and a.get("tombstone") is not True
    clip = seg.receipt(client, PROJECT, st.quote_id, 1)
    assert seg.uses(st.s.quotes, client, PROJECT, "o", st.quote_id, 1, clip, now, {}, with_past)[1] is True        # the clip stays held


class Says:
    """The table of the library with one answer of its own."""

    def __init__(self, table, answer):
        self.table, self.answer = table, answer

    def __getattr__(self, name):
        return getattr(self.table, name)

    def get_entity(self, partition_key=None, row_key=None, **k):
        from azure.core.exceptions import ResourceNotFoundError
        if partition_key == seg.PARTITION:
            no = ResourceNotFoundError("404")
            if self.answer is not None:
                no.error_code = self.answer
            raise no
        return self.table.get_entity(partition_key=partition_key, row_key=row_key, **k)


@pytest.mark.parametrize("setting", ["1", "closed", None])
@pytest.mark.parametrize("answer", ["TableNotFound", "AccountNotFound", "", None])
def test_only_the_tables_own_word_for_a_missing_row_says_that_there_is_none(lib, answer, setting):
    """Review V12, round 3, HIGH 4: a missing table answers 404 as well."""
    env = {**syn.VERSIONS_TABLE, **({seg.SETTING: setting} if setting else {})}
    table = Says(lib.table, answer)
    with pytest.raises(seg.SegmentUncertain):
        seg.marks_count(env, lambda: table, PROJECT)
    with pytest.raises(seg.SegmentUncertain):
        seg.Bin(table).read(lib.quote_id, 1)


def test_azures_own_answers_are_told_apart(lib):
    from azure.data.tables import TableErrorCode
    for word, known in ((TableErrorCode.RESOURCE_NOT_FOUND, True), (TableErrorCode.ENTITY_NOT_FOUND, True), (TableErrorCode.TABLE_NOT_FOUND, False)):
        assert seg.no_such_row(type("E", (), {"error_code": word})()) is known
    env = syn.VERSIONS_TABLE
    for word in ("ResourceNotFound", "EntityNotFound"):
        assert seg.marks_count(env, lambda: Says(lib.table, word), PROJECT) is False


@pytest.mark.parametrize("setting", ["1", "closed", None])
def test_an_empty_or_another_table_is_no_proof_and_gets_no_mark(lib, setting):
    env = {**syn.VERSIONS_TABLE, **({seg.SETTING: setting} if setting else {})}
    empty = type(lib.table)()
    for table, project in ((empty, PROJECT), (lib.table, "00000000-0000-4000-8000-0000000000ff")):
        with pytest.raises(seg.SegmentUncertain):
            seg.marks_count(env, lambda: table, project)
    with pytest.raises(seg.SegmentUncertain):
        seg.Bin(empty).activate(PROJECT, "o")
    assert not empty.rows


@pytest.mark.parametrize("setting", ["1", "closed", None])
@pytest.mark.parametrize("change", [{"STUDIO_VERSIONS_TABLE": "FilmVersionsOld"}, {"STUDIO_VERSIONS_TABLE_ACCOUNT": "another"}, {"STUDIO_VERSIONS_TABLE_ID": None}, {"STUDIO_VERSIONS_TABLE_ID": ""},
                                    {"STUDIO_VERSIONS_TABLE_ID": "FilmVersions"}, {"STUDIO_VERSIONS_TABLE_ID": syn.VERSIONS_TABLE["STUDIO_VERSIONS_TABLE_ID"] + "Old"},
                                    {"STUDIO_VERSIONS_TABLE": None}, {"STUDIO_VERSIONS_TABLE_ACCOUNT": None}])
def test_a_table_with_the_projects_rows_that_is_not_the_approved_one_proves_nothing(lib, monkeypatch, change, setting):
    """Review V12a, HIGH 4. The table has this project's budget row, and the library's own row is not in it. That is exactly how a copy
    or an older table looks. It may allow no new use of a saved clip, take no mark, and say nothing about one."""
    st = lib
    assert ("film-versions-v1", "budget:" + PROJECT) in st.table.rows and (seg.PARTITION, seg.LIBRARY) not in st.table.rows
    q = st.s.redo(st.quote_id, {2: "synthetic again"}).json()
    hold, posts = st.s.preview(q).json(), st.s.fal.posts
    for k, v in {seg.SETTING: setting, **change}.items():
        monkeypatch.delenv(k, raising=False) if v is None else monkeypatch.setenv(k, v)
    with pytest.raises(seg.SegmentUncertain):
        seg.marks_count(os.environ, lambda: pytest.fail("a wrong table is not even asked"), PROJECT)
    assert st.s.redo(st.quote_id, {2: "synthetic again"}).status_code == 503                 # no new plan with a saved clip
    assert st.s.build(q, hold).status_code == 503 and st.s.fal.posts == posts               # and no approval of an old one
    assert not [k for k in st.table.rows if k[0] == seg.PARTITION]


def test_the_page_of_the_library_works_with_the_approved_table_only(studio, monkeypatch):  # noqa: F811
    import film_segment_routes as fsr
    fsr._bin()
    monkeypatch.setenv("STUDIO_VERSIONS_TABLE", "FilmVersionsOld")
    with pytest.raises(seg.SegmentUncertain):
        fsr._bin()
