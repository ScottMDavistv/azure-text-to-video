"""Release 5.5 (R220) at the gateway: off by default, owner only, exact shapes in both directions."""
import pytest

from studio_durable_gateway import app, segments
from test_durable_owner_gateway import PROJECT, _Conn, _real, send_to_gateway
from test_r54_versions import FILM

ON = {**FILM, "STUDIO_ENABLE_SEGMENT_LIBRARY": "true"}
ROOT = f"/projects/{PROJECT}/film-segments"
QUOTE, AT = "55555555-5555-4555-8555-555555555555", "2026-12-31T23:00:00.5+00:00"
CLIP = {"position": 2, "duration_s": 10, "state": "saved", "size_bytes": 9, "sha256": "c" * 64, "saved_at": AT, "until": None}
BINNED, LOST = {**CLIP, "state": "binned"}, {**CLIP, "state": "not_saved", "size_bytes": None, "sha256": None, "saved_at": None}
LIST = {"left_out": 0, "project_id": PROJECT, "as_of": AT, "bytes": 9, "videos": [{"quote_id": QUOTE, "approved_at": AT, "clips": 2, "binned": 0, "bytes": 9, "newest_at": None}]}
USES = {"quote_id": QUOTE, "position": 2, "used_by": [{"quote_id": QUOTE, "finished_at": AT}], "in_use": False, "confirm": "a" * 64}
READS = [("", LIST), ("", {**LIST, "no_files": True}), ("", {**LIST, "ledger_cut": True}), (f"/{QUOTE}", {"quote_id": QUOTE, "as_of": AT, "clips": [{**LOST, "position": 1}, CLIP]}), (f"/{QUOTE}/2/uses", USES)]
WRITES = [(f"/{QUOTE}/2/bin", {"confirm": "a" * 64}, {"quote_id": QUOTE, "clip": BINNED}), (f"/{QUOTE}/2/back", None, {"quote_id": QUOTE, "clip": CLIP})]


def write(env, tail, doc, status, answer, **kw):
    conn = _Conn(status, answer)
    g, _ = _real(conn, env)
    return send_to_gateway(g, "POST", ROOT + tail, doc, **kw), conn


@pytest.mark.parametrize("tail,answer", READS)
def test_each_read_passes_only_when_switched_on(tail, answer):
    g, _ = _real(_Conn(200, answer), ON)
    assert send_to_gateway(g, "GET", ROOT + tail) == (200, answer)
    for env in (FILM, {**ON, "STUDIO_ENABLE_FILM_VERSIONS": "false"}, {**ON, "STUDIO_ENABLE_SEGMENT_LIBRARY": "1"}):
        conn = _Conn(200, answer)
        g, _ = _real(conn, env)
        assert send_to_gateway(g, "GET", ROOT + tail)[0] == 404 and not conn.calls


@pytest.mark.parametrize("tail,doc,answer", WRITES)
def test_each_write_passes_once_and_only_when_switched_on(tail, doc, answer):
    got, conn = write(ON, tail, doc, 200, answer)
    assert got == (200, answer) and len(conn.calls) == 1
    got, conn = write(FILM, tail, doc, 200, answer)
    assert got[0] in (404, 405) and not conn.calls
    got, conn = write(ON, tail, doc, 200, answer, token=False)
    assert got[0] == 401 and not conn.calls


@pytest.mark.parametrize("tail,doc", [(f"/{QUOTE}/2/bin", {}), (f"/{QUOTE}/2/bin", {"confirm": "x"}), (f"/{QUOTE}/2/bin", {"confirm": "a" * 64, "more": 1}), (f"/{QUOTE}/2/back", {"confirm": "a" * 64}),
                                      (f"/{QUOTE}/0/bin", {"confirm": "a" * 64}), (f"/{QUOTE}/100/bin", {"confirm": "a" * 64}), ("/x/2/bin", {"confirm": "a" * 64})])
def test_a_wrong_request_never_reaches_the_api(tail, doc):
    got, conn = write(ON, tail, doc, 200, {"quote_id": QUOTE, "clip": BINNED})
    assert got[0] >= 400 and not conn.calls


@pytest.mark.parametrize("change", [{"state": "saved"}, {"state": "free text"}, {"sha256": "x"}, {"size_bytes": 1.0}, {"position": 0}, {"until": AT}, {"until": "soon"}, {"etag": "x"}])
def test_an_answer_for_anything_else_is_unconfirmed_never_a_success(change):
    assert write(ON, f"/{QUOTE}/2/bin", {"confirm": "a" * 64}, 200, {"quote_id": QUOTE, "clip": {**BINNED, **change}})[0][0] == 502
    assert write(ON, f"/{QUOTE}/2/bin", {"confirm": "a" * 64}, 200, {"quote_id": PROJECT, "clip": BINNED})[0][0] == 502


@pytest.mark.parametrize("tail,answer", [("", {**LIST, "url": "https://x"}), ("", {**LIST, "videos": LIST["videos"] * 2}), (f"/{QUOTE}", {"quote_id": QUOTE, "as_of": AT, "clips": [CLIP, CLIP]}),
                                         (f"/{QUOTE}", {"quote_id": QUOTE, "as_of": AT, "clips": [{**LOST, "sha256": "c" * 64}]}), (f"/{QUOTE}/2/uses", {**USES, "in_use": 0}), (f"/{QUOTE}/2/uses", {**USES, "used_by": [{"quote_id": QUOTE, "finished_at": "x"}]})])
def test_a_read_with_anything_unexpected_is_refused(tail, answer):
    g, _ = _real(_Conn(200, answer), ON)
    assert send_to_gateway(g, "GET", ROOT + tail)[0] == 502


def test_a_known_reason_reaches_the_owner_and_free_text_does_not():
    for code, shown in (("segment_in_use", True), ("some free text", False)):
        got, _ = write(ON, f"/{QUOTE}/2/bin", {"confirm": "a" * 64}, 409, {"detail": {"code": code}})
        assert got[0] == 409 and (got[1].get("code") == code) is shown


def test_the_clip_streams_like_every_other_long_video():
    g, _ = _real(_Conn(200, {}), ON)
    assert segments.FILE.kind == "video" and g._video_limit(segments.FILE) == app.LONG_VIDEO_MAX_BYTES and g._match_read_route("GET", ROOT + f"/{QUOTE}/2/file", b"") is not None
