"""The way back from 5.5 (R243, R256, R219): a gateway of 5.4.4 that also reads what 5.5 wrote.

``fixtures/r55-versions.json`` holds answers of the real 5.5 API, written by ``backend/tests/test_r55_way_back_gateway.py`` of
``claude/v5.5-lane1``: an old list, a mixed one, every version, its captions and its files. Whatever 5.4.4 took or refused, it still does."""
import copy
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from studio_durable_gateway import versions
from test_durable_owner_gateway import RecordingUpstream, _Conn, _real, gateway, send_to_gateway
from test_r522_export_relay import get, video
from test_r54_versions import ASK, FILM, ROOT, SEND, VERSION, write

HERE = Path(__file__).resolve()
ANSWERS = json.loads((HERE.parent / "fixtures/r55-versions.json").read_text(encoding="utf-8"))
READS = {k: v for k, v in ANSWERS.items() if v[0] not in ("lv-version-file", "lv-version-preview")}
FILES = {k: v for k, v in ANSWERS.items() if v[0] == "lv-version-file"}
EXTRA = {"hd_voices", "one_file", "prices", "tones", "segments", "work", "amounts", "keys"}
LIST = ANSWERS["mixed"][2]
BY = {v["version_id"][-1]: v for v in LIST["versions"]}


@pytest.fixture(scope="module")
def before(tmp_path_factory):
    """``versions.py`` exactly as it is installed today."""
    got = subprocess.run(["git", "show", "v5.4.4:gateway/studio_durable_gateway/versions.py"], cwd=HERE.parent, capture_output=True)
    if got.returncode:
        pytest.skip("this checkout has no tag v5.4.4")
    where = tmp_path_factory.mktemp("before") / "versions_544.py"
    where.write_bytes(got.stdout)
    spec = importlib.util.spec_from_file_location("versions_544", where)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def outcome(f, *args):
    try:
        return "taken", f(*copy.deepcopy(args))
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        return "refused", type(e).__name__ != "AttributeError"


def ask_read(tail, answer):
    g, _ = _real(_Conn(200, answer), FILM)
    return send_to_gateway(g, "GET", ROOT + tail)


def test_the_lists_hold_what_5_5_can_write():
    assert set(ANSWERS["old"][2]) == {"versions", "money", "as_of"} and set(LIST) == {"versions", "money", "as_of"} | EXTRA
    assert BY["2"]["kind"] == "one" and BY["2"]["settings"]["one"]["from"] == BY["1"]["version_id"]
    three = BY["3"]["settings"]
    assert three["voice"]["together"] is True and three["voice"]["tone"] == "calm" and "speech_hd" in three["units"] and "DragonHD" in json.dumps(three) and "logo" in three
    assert len(BY["4"]["files"]) == 34 and "voice-all.mp4" in {f["name"] for f in BY["4"]["files"]} and BY["5"]["state"] == "failed"


@pytest.mark.parametrize("name", READS)
def test_every_answer_of_5_5_is_read(name):
    kind, tail, answer = READS[name]
    status, got = ask_read(tail, answer)
    assert status == 200 and got == {k: v for k, v in answer.items() if k not in EXTRA}


@pytest.mark.parametrize("name", FILES)
def test_every_file_of_5_5_is_played(name):
    _, tail, size = FILES[name]
    body = (b"\0\0\0\x20ftypisom" + bytes(range(256)) * (size // 256 + 1))[:size]
    up = RecordingUpstream(video(body))
    g, log = gateway(up, FILM)
    status, headers, got, _ = get(g, ROOT + tail)
    assert (status, got) == (200, body) and headers[b"content-type"] == b"video/mp4" and log[-1]["decision"] == "forwarded"
    assert [r[:2] for r in up.requests] == [("GET", ROOT + tail)]


@pytest.mark.parametrize("tail", ["all.mp4", "al", "ALL", "alle", "all/", "../all"])
def test_no_other_file_name_passes(tail):
    up = RecordingUpstream(video(b"x"))
    g, _ = gateway(up, FILM)
    status = get(g, ROOT + f"film-versions/{BY['3']['version_id']}/file/{tail}")[0]
    assert (status in (400, 404) and not up.requests) or tail == "al"                   # two letters passed before; the API knows no such language


def test_the_installed_gateway_reads_the_old_list_and_not_the_new_ones(before):
    """Why this way back exists."""
    assert outcome(before.read, "lv-version-list", ANSWERS["old"][2])[0] == "taken"
    assert outcome(before.read, "lv-version-read", BY["1"])[0] == "taken"
    for n in "234":
        assert outcome(before.read, "lv-version-read", BY[n])[0] == "refused"
    plain = {k: v for k, v in LIST.items() if k not in EXTRA}
    assert outcome(before.read, "lv-version-list", LIST)[0] == "refused" and outcome(before.read, "lv-version-list", plain)[0] == "refused"


def test_it_asks_for_nothing_of_5_5():
    voice = {"script": "d" * 64, "languages": [{"language": "en", "voice": "en-US-JennyNeural"}], "scene_percent": 25, "captions": True}
    plain = {**ASK, "kind": "voice", "logo": None, "voice": voice}
    assert versions.payload_ok("lv-version-preview", plain)
    hd = [{"language": "en", "voice": "en-US-Ava:DragonHDLatestNeural"}]
    for more in ({"together": True}, {"tone": "calm"}, {"languages": hd}):
        got, conn, _ = write(FILM, "film-versions/preview", {**plain, "voice": {**voice, **more}}, 200, {})
        assert got[0] == 422 and not conn.calls
    got, conn, _ = write(FILM, "film-versions/preview", {"kind": "one", "quote_id": ASK["quote_id"], "from": BY["1"]["version_id"]}, 200, {})
    assert got[0] == 422 and not conn.calls


def test_a_new_voice_over_works_once_the_one_file_is_switched_off_in_the_api():
    """Why the plan takes that switch out of the API before it changes Studio. HD price, tones and prices may stay on."""
    for name, status in (("asked, one file off", 200), ("asked, one file on", 502)):
        _, sent, answer = ANSWERS[name]
        got, conn, _ = write(FILM, "film-versions/preview", sent, 200, answer)
        assert got[0] == status and len(conn.calls) == 1, name
        if status == 200:
            assert got[1] == answer


def test_a_reason_of_5_5_is_read_in_the_list_and_never_passed_as_a_refusal():
    failed = {**BY["5"], "reason": "one_file_too_large"}
    assert versions.read("lv-version-read", copy.deepcopy(failed)) == failed
    got, _, _ = write(FILM, "film-versions", SEND, 422, {"detail": {"code": "one_file_too_large"}})
    assert got[0] == 422 and "code" not in got[1]


def spoiled(doc):
    """Each value of a document once as something else, each key once away and once more."""
    def walk(d, path=()):
        yield path
        for k, v in d.items() if type(d) is dict else enumerate(d) if type(d) is list else ():
            yield from walk(v, (*path, k))
    for path in walk(doc):
        for new in (None, True, -1, "x", [], {}, "together"):
            d = {"at": copy.deepcopy(doc)}
            at = d
            steps = ("at", *path)
            for k in steps[:-1]:
                at = at[k]
            at[steps[-1]] = new
            yield d["at"]
        for change in ("less", "more"):
            d = {"at": copy.deepcopy(doc)}
            at = d
            for k in ("at", *path):
                at = at[k]
            if type(at) is dict:
                at.pop(next(iter(at)), None) if change == "less" else at.update(extra=1)
                yield d["at"]


def test_what_5_4_4_made_is_answered_exactly_as_before(before):
    """Good and spoiled answers and requests: the same is taken, in the same form, and the same is refused."""
    voice = {**ASK, "kind": "voice", "logo": None, "voice": {"script": "d" * 64, "languages": [{"language": "en", "voice": "en-US-JennyNeural"}], "scene_percent": 25, "captions": True}}
    n = 0
    for name in ("old", "services", "version 1", "captions 1"):
        kind, _, answer = ANSWERS[name]
        for d in spoiled(answer):
            assert outcome(versions.read, kind, d) == outcome(before.read, kind, d), d
            n += 1
    for doc, name in ((ASK, "lv-version-preview"), (voice, "lv-version-preview"), (SEND, "lv-version")):
        for d in spoiled(doc):
            assert outcome(versions.payload_ok, name, d) == outcome(before.payload_ok, name, d), d
            n += 1
    for d in spoiled(VERSION):
        assert outcome(versions.receipt, "lv-version", d, SEND) == outcome(before.receipt, "lv-version", d, SEND), d
        n += 1
    assert n > 1500
    for name in ("REASONS", "KINDS", "NAMES", "STATES", "LANGUAGES", "BODY_LIMITS", "NO_BODY"):
        assert getattr(versions, name) == getattr(before, name)


def test_spoiled_answers_of_5_5_are_refused_or_read_and_never_break_the_gateway():
    for n in "235":
        for d in spoiled(BY[n]):
            state, clean = outcome(versions.read, "lv-version-read", d)
            assert state == "taken" or clean, d
    for change in ({"kind": "voice"}, {"kind": "film"}):
        assert outcome(versions.read, "lv-version-read", {**BY["2"], **change})[0] == "refused"
    assert outcome(versions.read, "lv-version-read", {**BY["1"], "kind": "one"})[0] == "refused"
