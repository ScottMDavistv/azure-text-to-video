"""Release 5.4 part 2 at the gateway: off by default, owner only, exact shapes in both directions."""
import copy
import json

import pytest

from studio_durable_gateway import app, versions
from test_durable_owner_gateway import PROJECT, _Conn, _real, send_to_gateway
from test_r184_ledger_gateway import ON

FILM = {**ON, "STUDIO_ENABLE_FILM_VERSIONS": "true"}
ROOT = f"/projects/{PROJECT}/"
VID, QUOTE = "77777777-7777-4777-8777-777777777777", "55555555-5555-4555-8555-555555555555"
SHOW = {"start_ms": 0, "end_ms": 2000, "position": "center", "width_percent": 20, "fade_in_ms": 0, "fade_out_ms": 500, "black_from_ms": None, "black_to_ms": None}
LOGO = {"image": "a" * 64, "width": 400, "height": 100, "light": 255}
ASK = {"kind": "film", "quote_id": QUOTE, "logo": {"image": "a" * 64, "appearances": [SHOW]}, "voice": None, "words": None}
SEND = {**ASK, "version_id": VID, "settings_digest": "b" * 64, "maximum_micro": 500000, "approve_before": "2026-12-29T23:15:00+00:00"}
VERSION = {"version_id": VID, "kind": "film", "quote_id": QUOTE, "seconds": 20, "state": "approved", "reason": None, "created_at": "2026-12-29T23:00:00+00:00", "ended_at": None,
           "maximum_micro": 500000, "settings": {"logo": {**LOGO, "appearances": [SHOW]}}, "settings_digest": "b" * 64, "notes": None, "files": []}
READY = {**VERSION, "state": "ready", "ended_at": "2026-12-29T23:05:00.5+00:00", "files": [{"name": "version.mp4", "type": "video/mp4", "size_bytes": 9, "sha256": "c" * 64}]}
MONEY = {"spent_micro": 1, "reserved_micro": 2, "daily_micro": 3, "preview_spent_micro": 0, "preview_reserved_micro": 0, "preview_daily_micro": 250000, "stored_bytes": 4, "storage_bytes": 5}
SEEN = {"probably_too_long": [], "kind": "film", "quote_id": QUOTE, "seconds": 20, "settings": VERSION["settings"], "settings_digest": "b" * 64, "maximum_micro": 500000, "money": MONEY, "approve_before": "2026-12-29T23:15:00+00:00"}
WRITES = [("film-logos", None, 201, LOGO), (f"film-logos/{'a' * 64}/treated", {"remove_background": True, "white": False}, 201, LOGO),
          ("film-versions/preview", ASK, 200, SEEN), ("film-versions", SEND, 202, VERSION)]
READS = [("film-versions", {"versions": [READY], "money": MONEY, "as_of": "2026-12-29T23:00:00+00:00"}), (f"film-versions/{VID}", READY),
         (f"film-versions/{VID}/stills", {"version_id": VID, "stills": [{"name": "still-1.jpg", "jpeg": "/9j/AAAA"}]})]


def write(env, tail, doc, status, answer, **kw):
    conn = _Conn(status, answer)
    g, log = _real(conn, env)
    if doc is None:
        got = send_to_gateway(g, "POST", ROOT + tail, raw_body=b"file", headers=[(b"content-length", b"4"), (b"content-type", b"image/png")], **kw)
    else:
        got = send_to_gateway(g, "POST", ROOT + tail, doc, **kw)
    return got, conn, log


@pytest.mark.parametrize("tail,doc,status,answer", WRITES)
def test_each_write_passes_once_with_its_exact_answer_and_only_when_switched_on(tail, doc, status, answer):
    got, conn, log = write(FILM, tail, doc, status, answer)
    assert got == (status, answer) and len(conn.calls) == 1 and log[-1]["route"] in versions.NAMES
    got, conn, _ = write(ON, tail, doc, status, answer)
    assert got[0] in (404, 405) and not conn.calls
    got, conn, _ = write(FILM, tail, doc, status, answer, token=False)
    assert got[0] == 401 and not conn.calls


@pytest.mark.parametrize("tail,answer", READS)
def test_each_read_passes_only_when_switched_on(tail, answer):
    g, _ = _real(_Conn(200, answer), FILM)
    assert send_to_gateway(g, "GET", ROOT + tail) == (200, answer)
    conn = _Conn(200, answer)
    g, _ = _real(conn, ON)
    assert send_to_gateway(g, "GET", ROOT + tail)[0] == 404 and not conn.calls


@pytest.mark.parametrize("change", [{"kind": "voice"}, {"quote_id": "x"}, {"extra": 1}, {"settings_digest": "x"}, {"maximum_micro": 1.0}, {"maximum_micro": True}, {"version_id": None},
                                    {"logo": {**ASK["logo"], "width": 1}}, {"logo": {"image": "../x", "appearances": [SHOW]}}, {"logo": {"image": "a" * 64, "appearances": []}},
                                    {"logo": {"image": "a" * 64, "appearances": [SHOW] * 13}}, {"logo": {"image": "a" * 64, "appearances": [{**SHOW, "position": "left;x"}]}}])
def test_a_wrong_request_never_reaches_the_api(change):
    got, conn, _ = write(FILM, "film-versions", {**SEND, **change}, 202, VERSION)
    assert got[0] == 422 and not conn.calls


@pytest.mark.parametrize("change", [{"etag": "x"}, {"state": "done"}, {"reason": "free text"}, {"version_id": QUOTE}, {"settings_digest": "d" * 64}, {"maximum_micro": 1}, {"seconds": -1},
                                    {"files": READY["files"]}, {"settings": {"logo": {**LOGO, "appearances": [{**SHOW, "end_ms": 1999}]}}}, {"created_at": "today"}, {"notes": {"cuts": []}}])
def test_an_answer_for_anything_else_is_unconfirmed_never_a_success(change):
    got, _, _ = write(FILM, "film-versions", SEND, 202, {**VERSION, **change})
    assert got[0] == 502


def test_a_known_reason_reaches_the_owner_and_free_text_does_not():
    for code, shown in (("daily_limit_reached", True), ("some free text", False)):
        got, _, _ = write(FILM, "film-versions", SEND, 422, {"detail": {"code": code}})
        assert got[0] == 422 and (got[1].get("code") == code) is shown


def test_the_finished_file_streams_as_a_video_and_a_changed_read_is_refused():
    assert versions.FILE.kind == "video"
    g, _ = _real(_Conn(200, {}), FILM)
    assert g._video_limit(versions.FILE) == app.LONG_VIDEO_MAX_BYTES and g._video_stream_policy(versions.FILE) == app.LONG_VIDEO_STREAM_DEADLINE_S
    bad = copy.deepcopy(READS)
    bad[0][1]["versions"].append(READY)                                          # the same version twice
    bad[2][1]["stills"][0]["jpeg"] = "PHN2Zz4="                                  # not a JPEG
    for tail, answer in (bad[0], bad[2]):
        g, _ = _real(_Conn(200, answer), FILM)
        assert send_to_gateway(g, "GET", ROOT + tail)[0] == 502
    assert json.dumps(READY)


DESCRIBED = {**VERSION, "kind": "words", "maximum_micro": 70000, "settings": {"words": {"task": "describe", "script": "d" * 64}, "units": {"model_in": 900, "model_out": 1500}, "services": "5" * 64}}


def test_a_description_is_asked_for_by_video_alone_and_only_a_short_plain_one_comes_back():
    got, conn, _ = write(FILM, "film-descriptions", {"quote_id": QUOTE}, 202, DESCRIBED)
    assert got == (202, DESCRIBED) and len(conn.calls) == 1
    for doc in ({"quote_id": "x"}, {}, {"quote_id": QUOTE, "text": "mine"}):
        got, conn, _ = write(FILM, "film-descriptions", doc, 202, DESCRIBED)
        assert got[0] in (400, 422) and not conn.calls
    other = {**DESCRIBED, "settings": {**DESCRIBED["settings"], "words": {"task": "logo", "description": "x"}}}
    for answer in (other, {**DESCRIBED, "quote_id": VID}, VERSION):
        assert write(FILM, "film-descriptions", {"quote_id": QUOTE}, 202, answer)[0][0] == 502
    # no one can ask for a description through the general way
    got, conn, _ = write(FILM, "film-versions/preview", {**ASK, "kind": "words", "logo": None, "words": {"task": "describe", "script": "d" * 64}}, 200, SEEN)
    assert got[0] in (400, 422) and not conn.calls
    path = f"film-versions/{VID}/words"
    for words, ok in (({"task": "describe", "name": "A park", "about": "One day."}, True), ({"task": "describe", "name": None, "about": None}, True),
                      ({"task": "describe", "name": "A", "about": None}, False), ({"task": "describe", "name": "A\nB", "about": "x"}, False), ({"task": "describe", "name": "A", "about": "x" * 161}, False)):
        g, _ = _real(_Conn(200, {"version_id": VID, "words": words}), FILM)
        assert (send_to_gateway(g, "GET", ROOT + path)[0] == 200) is ok, words


SERVICES = {"stopped": True, "stopped_at": "2026-12-30T20:00:00+00:00", "running": 1, "waiting": 2, "running_until": "2026-12-30T20:17:00+00:00", "runs_today": 3,
            "failed": [{"version_id": VID, "kind": "voice", "reason": "service_unavailable", "ended_at": "2026-12-30T19:00:00+00:00"}], "money": MONEY, "as_of": "2026-12-30T20:00:01+00:00"}


def test_stop_and_start_have_no_body_and_their_answer_must_say_what_was_asked():
    started = {**SERVICES, "stopped": False, "stopped_at": None}
    setup = FILM
    for what, answer, other in (("stop", SERVICES, started), ("start", started, SERVICES)):
        conn = _Conn(200, answer)
        g, log = _real(conn, setup)
        assert send_to_gateway(g, "POST", ROOT + "film-services/" + what) == (200, answer) and len(conn.calls) == 1 and log[-1]["route"] == "lv-services-" + what
        assert send_to_gateway(_real(_Conn(200, other), setup)[0], "POST", ROOT + "film-services/" + what)[0] == 502
        conn = _Conn(200, answer)
        assert send_to_gateway(_real(conn, setup)[0], "POST", ROOT + "film-services/" + what, {"x": 1})[0] in (400, 413, 415, 422) and not conn.calls
        assert send_to_gateway(_real(conn, setup)[0], "POST", ROOT + "film-services/" + what, token=False)[0] == 401 and not conn.calls
    # versions off: Start is closed, Stop and the report are not
    off = {k: v for k, v in setup.items() if k != "STUDIO_ENABLE_FILM_VERSIONS"}
    conn = _Conn(200, SERVICES)
    assert send_to_gateway(_real(conn, off)[0], "POST", ROOT + "film-services/start")[0] in (404, 405) and not conn.calls
    assert send_to_gateway(_real(_Conn(200, SERVICES), off)[0], "POST", ROOT + "film-services/stop") == (200, SERVICES)
    from test_r184_ledger_setup_gateway import MODE               # nothing of the ledger or of long video is switched on
    assert send_to_gateway(_real(_Conn(200, SERVICES), MODE)[0], "POST", ROOT + "film-services/stop") == (200, SERVICES)
    assert send_to_gateway(_real(_Conn(200, SERVICES), MODE)[0], "GET", ROOT + "film-services") == (200, SERVICES)
    for answer in (SERVICES, {"installed": False}, {**SERVICES, "money": None}):
        assert send_to_gateway(_real(_Conn(200, answer), off)[0], "GET", ROOT + "film-services") == (200, answer)
    assert send_to_gateway(_real(_Conn(200, {"installed": False}), setup)[0], "POST", ROOT + "film-services/start")[0] == 502
    for change in ({"extra": 1}, {"running": 0}, {"stopped": False}, {"failed": [{**SERVICES["failed"][0], "reason": "secret text"}]}, {"stopped_at": "now"}, {"installed": False}):
        assert send_to_gateway(_real(_Conn(200, {**SERVICES, **change}), setup)[0], "GET", ROOT + "film-services")[0] == 502, change
    got = send_to_gateway(_real(_Conn(409, {"detail": {"code": "services_stopped"}}), setup)[0], "POST", ROOT + "film-versions", SEND)
    assert got[0] == 409 and "services_stopped" in json.dumps(got[1])
