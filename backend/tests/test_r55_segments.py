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

import pytest
from azure.core.exceptions import ServiceRequestError

import film_segment_bin as job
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


@pytest.fixture
def lib(studio, monkeypatch):  # noqa: F811
    st = studio
    st.films = films(st.s, monkeypatch)
    monkeypatch.setenv(seg.SETTING, "1")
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


def sweep(st, delete=True, **env):
    out = io.StringIO()
    code_ = job.main(env={"AZURE_CLIENT_ID": "x", "STUDIO_VERSIONS_TABLE_ACCOUNT": "synthetic", "STUDIO_VERSIONS_TABLE": "versions", "STUDIO_FINISHING_PROJECT": PROJECT,
                          "STUDIO_FILMS_CONTAINER": "https://synthetic.blob.core.windows.net/films", "STUDIO_SEGMENT_LIBRARY": "1", **({"STUDIO_SEGMENT_BIN": "delete"} if delete else {}), **env},
                     deps=(seg.Bin(st.table, clock=st.s.clock), st.films), out=out)
    return code_, json.loads(out.getvalue())


def clips(st, quote=None):
    return get(st, f"/{quote or st.quote_id}").json()["clips"]


# ------------------------------------------------------------------ the list and the download
def test_every_saved_clip_is_listed_and_downloads_byte_for_byte(lib):
    st = lib
    doc = get(st).json()
    assert [(v["quote_id"], v["clips"], v["binned"]) for v in doc["videos"]] == [(st.quote_id, 2, 0)] and doc["bin_days"] == 30 and doc["videos"][0]["approved_at"]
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
    held = object()
    assert seg.without_binned(held, {}, None) is held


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
    assert (row["position"], row["state"]) == (1, "binned") and row["until"] == (st.s.clock() + timedelta(days=30)).isoformat()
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


def test_after_30_days_only_the_clip_is_deleted_and_records_and_charges_stay(lib):
    st = lib
    binned(st)
    money, others = st.s.money(), set(st.films.objects)
    st.s.clock.step(days=29, hours=23)
    code_, report = sweep(st)
    assert code_ == 0 and {**report, "at": 0} == {"at": 0, "job": "segment-bin", "deletes": True, "due": 0, "deleted": 0, "held": 0, "failed": 0}
    assert post(st, f"/{st.quote_id}/1/back").status_code == 200 and binned(st).status_code == 200      # the 30 days begin again
    st.s.clock.step(hours=2)
    assert sweep(st)[1]["due"] == 0
    st.s.clock.step(days=30)
    assert (sweep(st, delete=False)[1]["due"], st.films.deleted) == (1, [])             # the switch is off: it only counts
    code_, report = sweep(st)
    assert (code_, report["deleted"]) == (0, 1) and len(st.films.deleted) == 1 and "/shots/001/" in st.films.deleted[0]
    assert others - set(st.films.objects) == set(st.films.deleted)
    assert sweep(st)[1]["due"] == 0 and len(st.films.deleted) == 1
    assert [r["state"] for r in clips(st)] == ["gone", "saved"]                          # the owner wanted it: not "missing"
    assert code(get(st, f"/{st.quote_id}/1/file")) == (409, "segment_gone") and code(post(st, f"/{st.quote_id}/1/back")) == (409, "segment_gone")
    assert code(binned(st)) == (409, "segment_gone")
    assert st.s.money() == money and st.s.play(st.quote_id).status_code == 200 and seen(st.s, st.quote_id)["phase"] == "ready"


def test_a_cut_off_job_goes_on_and_never_deletes_what_was_given_back(lib, monkeypatch):
    st = lib
    binned(st)
    binned(st, 2)
    st.s.clock.step(days=31)
    real = MemBlob.delete_blob

    def lost(self, **kw):
        real(self, **kw)
        raise ServiceRequestError("synthetic: the answer was lost")
    monkeypatch.setattr(MemBlob, "delete_blob", lost)
    assert sweep(st)[0] == 2 and len(st.films.deleted) == 2
    assert [r["state"] for r in clips(st)] == ["gone", "gone"] and code(post(st, f"/{st.quote_id}/1/back")) == (409, "segment_gone")
    monkeypatch.setattr(MemBlob, "delete_blob", real)
    assert sweep(st)[1] | {"at": 0} == {"at": 0, "deletes": True, "due": 2, "deleted": 2, "held": 0, "failed": 0, "job": "segment-bin"} and len(st.films.deleted) == 2


def test_given_back_in_the_same_moment_it_is_not_deleted(lib):
    st = lib
    binned(st)
    st.s.clock.step(days=31)

    def first(ops):
        st.table.before_batch = None
        assert post(st, f"/{st.quote_id}/1/back").status_code == 200
    st.table.before_batch = first
    assert sweep(st)[1]["deleted"] == 0 and st.films.deleted == [] and clips(st)[0]["state"] == "saved"


@pytest.mark.parametrize("change", ["etag", "key", "project", "stamp", "after"])
def test_a_record_that_does_not_fit_deletes_nothing(lib, change):
    st = lib
    binned(st)
    at = next(k for k in st.table.rows if k[1].startswith("clip:"))
    doc = json.loads(st.table.rows[at]["doc"])
    st.s.clock.step(days=31)
    if change == "etag":
        doc["etag"] = '"other"'
    if change == "key":
        doc["key"] = f"long-videos/{PROJECT}/{st.quote_id}/final.mp4"
    if change == "project":
        doc["project"] = "00000000-0000-4000-8000-000000000001"
    if change == "after":
        doc["deleteAfter"] = (st.s.clock() + timedelta(days=1)).isoformat()
    if change == "stamp":
        st.table.stamps[at] = None
    st.table.rows[at] = {**st.table.rows[at], "doc": json.dumps(doc)}
    before = set(st.films.objects)
    sweep(st)
    assert set(st.films.objects) == before


@pytest.mark.parametrize("env", [{"FAL_KEY": "x"}, {"LEDGER_WRITER_URL": "x"}, {"STUDIO_FAL_VAULT_NAME": "x"}, {"STUDIO_FILMS_CONTAINER": "https://elsewhere.example/x"}, {"STUDIO_FINISHING_PROJECT": "x"},
                                 {"AZURE_CLIENT_ID": ""}])
def test_the_job_refuses_wrong_settings(lib, env):
    assert sweep(lib, **env)[0] == 3


@pytest.mark.parametrize("value", ["", "0", "true"])
def test_nothing_is_deleted_while_the_library_is_off(lib, value):
    """Without the library a new plan may take a clip that is in the bin. So its 30 days count for nothing then."""
    st = lib
    assert binned(st).status_code == 200
    st.s.clock.t += timedelta(days=31)
    before = set(st.films.objects)
    code_, said = sweep(st, STUDIO_SEGMENT_LIBRARY=value)
    assert code_ == 3 and said["refused"] == "nothing is deleted while the library is off"
    assert set(st.films.objects) == before
    assert sweep(st, delete=False, STUDIO_SEGMENT_LIBRARY=value)[1]["due"] == 1          # looking is always allowed
    assert sweep(st)[1]["deleted"] == 1 and len(before - set(st.films.objects)) == 1     # on again: as before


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


def test_an_approval_that_is_still_on_its_way_holds_the_clip_until_it_can_no_longer_arrive(lib, monkeypatch):
    """The ledger does not know the plan yet; only the clip's own row does."""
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
    st.s.minutes(75)                                                    # its quote has ended, and an hour more
    assert not get(st, f"/{st.quote_id}/1/uses").json()["in_use"] and binned(st).status_code == 200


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


@pytest.mark.parametrize("state", [seg.BINNED, seg.DELETING])
def test_switched_off_again_the_marks_still_count_and_never_switched_on_nothing_is_touched(lib, monkeypatch, state):
    st = lib
    assert binned(st).status_code == 200
    at = (seg.PARTITION, seg.Bin.key(st.quote_id, 1))
    st.table.rows[at] = {**st.table.rows[at], "doc": json.dumps({**json.loads(st.table.rows[at]["doc"]), "state": state})}
    monkeypatch.setenv(seg.SETTING, "closed")
    assert code(get(st)) == (404, "segments_off") and sweep(st, STUDIO_SEGMENT_LIBRARY="closed")[0] == 3
    assert code(st.s.redo(st.quote_id, {2: "synthetic again"})) == (422, "redo_base_unavailable")
    monkeypatch.delenv(seg.SETTING)                                     # as in 5.4.4: no row is read or written
    monkeypatch.setattr(st.table, "get_entity", lambda *a, **k: pytest.fail("the table was asked") if k.get("partition_key") == seg.PARTITION else None)
    rows = {k: v for k, v in st.table.rows.items() if k[0] == seg.PARTITION}
    q = st.s.redo(st.quote_id, {2: "synthetic again"})
    assert q.status_code == 201 or q.status_code == 200, q.text
    assert st.s.build(q.json(), st.s.preview(q.json()).json()).status_code == 200
    assert {k: v for k, v in st.table.rows.items() if k[0] == seg.PARTITION} == rows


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


def test_no_plan_lives_as_long_as_a_clip_stays_in_the_bin():
    from fal_capacity_ledger import FINAL_DISCOVERY
    from ledger_builds import PUBLISH_WINDOW
    assert seg.KEPT_FOR >= 2 * max(PUBLISH_WINDOW, FINAL_DISCOVERY)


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


def test_a_clip_of_a_video_that_is_held_back_or_not_checked_is_not_given(lib, monkeypatch):
    import content_safety as cs
    st, answers = lib, []
    monkeypatch.setenv("STUDIO_SAFETY_SINCE", (st.s.clock() - timedelta(days=1)).isoformat())
    monkeypatch.setattr(fvr, "_versions_table", lambda: st.table)

    def may(self, project, shas, *, released):
        assert released is False                                   # a release of the whole video lets no clip go
        answers.append(list(shas))
        raise cs.SafetyRefused("content_held")
    final = json.loads(json.dumps(syn.st.delivery_receipt(st.s.client(syn.ROLE_API), {}, PROJECT, st.quote_id)))
    with monkeypatch.context() as m:
        m.setattr(cs.Store, "may_be_seen", may)
        assert code(get(st, f"/{st.quote_id}/1/file")) == (409, "content_held") and answers == [[final["sha256"]]]
    assert code(get(st, f"/{st.quote_id}/1/file")) == (409, "content_not_checked")
    monkeypatch.setattr(cs.Store, "may_be_seen", lambda self, project, shas, *, released: None)
    assert get(st, f"/{st.quote_id}/1/file").status_code == 200


def test_the_pause_of_the_studio_stops_the_bin_and_its_own_scope_opens_it(lib, monkeypatch):
    st = lib
    confirm = get(st, f"/{st.quote_id}/1/uses").json()["confirm"]
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "all")
    assert code(post(st, f"/{st.quote_id}/1/bin", {"confirm": confirm})) == (503, "studio_intake_paused")
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", "film-versions")
    assert post(st, f"/{st.quote_id}/1/bin", {"confirm": confirm}).status_code == 200 and post(st, f"/{st.quote_id}/1/back").status_code == 200
