"""Release 5.3: the owner's build status reads through the durable gateway. Reads only; every field checked."""
import copy

import pytest

from test_durable_owner_gateway import JOB, MODE, PROJECT, RecordingUpstream, gateway, response, send_to_gateway

BUILDS = f"/projects/{PROJECT}/long-video/builds"
BUILD = f"/projects/{PROJECT}/long-video/quotes/{JOB}/build"
ON = {**MODE, "STUDIO_ENABLE_LONG_VIDEO_QUOTES": "true", "STUDIO_ENABLE_R184_LEDGER": "true"}
T = "2026-12-28T07:00:00.123456+00:00"
STATUS = {"quote_id": JOB, "project_id": PROJECT, "as_of": T, "phase": "rendering", "reason": "provider_rendering",
          "shot": 2, "shot_count": 2, "max_charge_nano": "3000000000", "charged_nano": "1500000000",
          "held_nano": "1500000000", "approved_at": T, "closed_at": None, "cutoff": "2026-12-28T13:00:00+00:00",
          "settling": True, "stopped": False, "sound": "scene", "finished_at": None,
          "film": [{"duration_s": 10, "shot": 1}, {"duration_s": 10, "shot": None}, {"duration_s": 10, "shot": 2}],
          "shots": [{"position": 1, "duration_s": 10, "state": "saved", "charged_nano": "1500000000", "held_nano": "0"},
                    {"position": 2, "duration_s": 10, "state": "rendering", "charged_nano": "0",
                     "held_nano": "1500000000"}]}
ACCOUNT = {"as_of": T, "evidence": "fresh", "balance_nano": "36000000000", "observed_at": T, "counted_nano": "36000000000",
           "held_nano": "0", "unmatched_nano": "0", "recent_nano": "1000000000", "reserve_nano": "2000000000",
           "capacity_nano": "33000000000", "quote_id": JOB, "quote_max_nano": "2000000000", "quote_short_nano": "0",
           "baseline_nano": "20000000000", "lowest_nano": "11000000000", "posted_nano": "17500000000", "billed_nano": "9000000000",
           "baseline_set": True, "ready": True, "plan_open": False, "admission_stopped": False, "dispatch_stopped": False,
           "collector_epoch": 3, "collector_generation": 41, "open_conflicts": 0, "open_bill_anomalies": 0}
LIST = {"project_id": PROJECT, "as_of": T, "account": ACCOUNT,
        "readiness": {"state": "waiting", "reasons": ["another_build_open"], "available_nano": "-5", "key_ends": None},
        "builds": [{"quote_id": JOB, "phase": "rendering", "reason": None, "approved_at": T, "closed_at": None,
                    "opened_at": None, "max_charge_nano": "3000000000"}]}


def get(path, doc, env=ON, status=200):
    up = RecordingUpstream(response(status, doc))
    g, _ = gateway(up, env)
    return send_to_gateway(g, "GET", path), up


def change(doc, path, value):
    out = copy.deepcopy(doc)
    at = out
    for k in path[:-1]:
        at = at[k]
    if value is KeyError:
        del at[path[-1]]
    else:
        at[path[-1]] = value
    return out


def test_both_reads_are_relayed_whole_only_with_the_ledger_flag():
    for path, doc in ((BUILDS, LIST), (BUILD, STATUS)):
        got, up = get(path, doc)
        assert got == (200, doc) and up.requests[0][:2] == ("GET", path)
        for env in (MODE, {**ON, "STUDIO_ENABLE_R184_LEDGER": "false"}):
            got, up = get(path, doc, env)
            assert got[0] in (404, 405) and up.requests == []


def test_a_sent_build_with_no_approval_is_listed():
    row = {**LIST["builds"][0], "phase": "unconfirmed", "approved_at": None, "opened_at": T, "max_charge_nano": None}
    doc = {**LIST, "readiness": {**LIST["readiness"], "reasons": ["build_unconfirmed"]}, "builds": [row]}
    assert get(BUILDS, doc)[0] == (200, doc)
    waiting = {**doc, "readiness": {"state": "ready", "reasons": [], "available_nano": "5", "key_ends": {"key": "read", "at": "2027-01-05T00:00:00+00:00"}}, "builds": [{**row, "phase": "prepared"}]}
    assert get(BUILDS, waiting)[0] == (200, waiting)
    assert get(BUILDS, {**doc, "builds": [{**row, "phase": "rendering"}]})[0][0] == 502


def test_a_plan_with_no_approval_passes():
    doc = {**STATUS, "phase": "not_approved", "reason": None, "shot": None, "shots": [], "max_charge_nano": None,
           "charged_nano": None, "held_nano": None, "approved_at": None, "cutoff": None, "settling": False}
    assert get(BUILD, doc)[0] == (200, doc)


@pytest.mark.parametrize("path,value", [
    (("prompt",), "secret"), (("phase",), "done"), (("reason",), "free text"), (("reason",), []), (("shot",), 3),
    (("shot",), True), (("shot_count",), 0), (("max_charge_nano",), 3000000000), (("held_nano",), "-1"),
    (("as_of",), None), (("cutoff",), "soon"), (("settling",), 1), (("quote_id",), PROJECT), (("project_id",), JOB),
    (("shots",), STATUS["shots"][:1]), (("shots", 0, "blobKey"), "x"), (("shots", 0, "state"), "archived"),
    (("shots", 1, "position"), 1), (("shots", 0, "duration_s"), "10"), (("stopped",), KeyError),
    (("film",), KeyError), (("film",), STATUS["film"][:1]), (("film", 0, "shot"), 2), (("film", 1, "sha256"), "x"),
    (("film", 1, "duration_s"), 0), (("film", 0, "shot"), True)])
def test_any_unexpected_build_field_is_refused(path, value):
    assert get(BUILD, change(STATUS, path, value))[0][0] == 502


@pytest.mark.parametrize("path,value", [
    (("extra",), 1), (("readiness", "state"), "ready"), (("readiness", "reasons"), []),
    (("readiness", "reasons"), ["other"]), (("readiness", "available_nano"), 5), (("readiness", "key_ends"), {"key": "read"}), (("readiness", "key_ends"), {"key": "x", "at": "2027-01-05T00:00:00+00:00"}), (("project_id",), JOB),
    (("builds",), LIST["builds"] * 2), (("builds",), LIST["builds"] * 51), (("builds", 0, "quote_id"), "x"),
    (("builds", 0, "phase"), None), (("builds", 0, "digest"), "x"), (("builds", 0, "max_charge_nano"), None)])
def test_any_unexpected_list_field_is_refused(path, value):
    assert get(BUILDS, change(LIST, path, value))[0][0] == 502


@pytest.mark.parametrize("key", sorted(ACCOUNT))
def test_every_account_field_is_required_and_typed(key):
    for bad in (KeyError, ["x"], "free text", 1.5, "-1" if key != "capacity_nano" else "--1"):
        assert get(BUILDS, change(LIST, ("account", key), bad))[0][0] == 502, (key, bad)


@pytest.mark.parametrize("over", [{"token": "x"}, {"balance_nano": None}, {"evidence": "unavailable"}, {"quote_id": None},
                                  {"quote_id": "x"}, {"ready": 1}, {"collector_epoch": True}, {"collector_epoch": -1}])
def test_an_account_that_contradicts_itself_or_carries_more_is_refused(over):
    assert get(BUILDS, {**LIST, "account": {**ACCOUNT, **over}})[0][0] == 502


def test_an_unavailable_account_and_an_older_api_still_show_the_builds():
    old = {k: v for k, v in LIST.items() if k != "account"}
    assert get(BUILDS, old)[0] == get(BUILDS, {**LIST, "account": None})[0] == (200, {**LIST, "account": None})
    no_ends = {**LIST, "readiness": {k: v for k, v in LIST["readiness"].items() if k != "key_ends"}}      # an API before 5.4
    assert get(BUILDS, no_ends)[0] == (200, LIST)
    unread = {**ACCOUNT, "evidence": "unavailable", "balance_nano": None, "observed_at": None, "capacity_nano": "-2000000000",
              "quote_id": None, "quote_max_nano": None, "quote_short_nano": None}
    assert get(BUILDS, {**LIST, "account": unread})[0] == (200, {**LIST, "account": unread})


def test_another_project_and_writes_reach_nothing():
    for method, path in (("GET", BUILDS.replace(PROJECT, JOB)), ("GET", BUILD.replace(PROJECT, JOB)),
                         ("POST", BUILDS), ("POST", BUILD), ("DELETE", BUILD)):
        up = RecordingUpstream(response(200, LIST))
        g, _ = gateway(up, ON)
        assert send_to_gateway(g, method, path)[0] in (403, 404, 405) and up.requests == []


def test_the_apis_refusals_keep_their_status():
    for status in (401, 403, 404, 503):
        assert get(BUILD, {"detail": {"code": "x"}}, status=status)[0][0] == status


PROMPTS = f"/projects/{PROJECT}/long-video/quotes/{JOB}/prompts"
WORDS = {"project_id": PROJECT, "quote_id": JOB, "shared_brief": "", "shots": [{"prompt": "A gate opens.", "same_look": True}, {"prompt": "A train leaves.", "same_look": False}]}


def test_the_old_prompts_pass_only_whole_and_only_with_the_ledger_flag():
    got, up = get(PROMPTS, WORDS)
    assert got == (200, WORDS) and up.requests[0][:2] == ("GET", PROMPTS)
    for env in (MODE, {**ON, "STUDIO_ENABLE_R184_LEDGER": "false"}):
        got, up = get(PROMPTS, WORDS, env)
        assert got[0] in (404, 405) and up.requests == []
    for path, value in ((("quote_id",), "f" * 8), (("extra",), 1), (("shots",), []), (("shots", 0, "prompt"), ""), (("shots", 0, "same_look"), 1), (("shots", 0, "blob"), "x"), (("shared_brief",), None)):
        assert get(PROMPTS, change(WORDS, path, value))[0][0] == 502, path


def test_an_api_from_before_part_four_still_reads():
    old = {k: v for k, v in STATUS.items() if k not in ("sound", "finished_at")}
    assert get(BUILD, old)[0] == (200, STATUS | {"sound": None})
    assert get(BUILD, {**STATUS, "sound": "loud"})[0][0] == 502 and get(BUILD, {**STATUS, "finished_at": "today"})[0][0] == 502
