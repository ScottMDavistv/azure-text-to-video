from copy import deepcopy
import json
import shutil

import pytest

from test_v43_grant_closeout import fixture, raw, sha, stamp
from v43_restore_gate import RestoreHeld
from v43_staging_token_closeout import expected_source_tokens, verify_image_transfer_closeout


def packet():
    args, opening, dest = fixture()
    args |= {"opening_raw": raw(opening), "verified_opening_sha": sha(raw(opening)), "capture_raw": raw(dest)}
    expected = expected_source_tokens(args["target_raw"], args["publisher_plan_raw"])
    same = {"httpStatus": 200, "provisioningState": "Succeeded", "observedAtUtc": stamp(54)}
    rows = [{"token": same | {"id": tid, "status": "disabled", "scopeMapId": scope["scopeMapId"]},
             "scopeMap": same | {"id": scope["scopeMapId"], "description": scope["description"],
                                 "actions": sorted(scope["actions"])}}
            for tid,scope in expected.items()]
    source = {"windowSha256": sha(args["window_raw"]), "publisherPlanSha256": sha(args["publisher_plan_raw"]),
              "restoreEvidenceSha256": args["events"][-1]["receiptSha256"], "observedAtUtc": stamp(55), "tokens": rows}
    return args, source


def test_all_disabled_and_all_destination_grants_gone_is_not_reopen_permission():
    args, source = packet()
    result = verify_image_transfer_closeout(**args, source_capture_raw=raw(source))
    assert result["sourceTokens"]["tokenCount"] == 3
    assert result["destinationRoles"]["assignmentCount"] == 10
    assert not result["sourceTokens"]["issuedSessionsVerifiedClosed"]
    assert not (result["writesAuthorized"] or result["liveAuthorized"] or result["reopenAuthorized"])
    assert not ({"event","nextGate"} & set(result))


@pytest.mark.parametrize("fault", ["enabled", "omitted", "duplicate", "redirect", "foreign token", "wrong map",
                                   "wrong action", "wrong description", "stale", "before restore", "not settled",
                                   "contains credential field", "wrong attempt", "wrong registry plan", "role still present"])
def test_doubt_about_either_side_holds(fault):
    args, source = packet()
    row = source["tokens"][0]
    if fault == "enabled": row["token"]["status"] = "enabled"
    elif fault == "omitted": source["tokens"].pop()
    elif fault == "duplicate": source["tokens"][-1] = deepcopy(row)
    elif fault == "redirect": row["token"]["httpStatus"] = 302
    elif fault == "foreign token": row["token"]["id"] = row["token"]["id"].replace("devtest", "otherreg")
    elif fault == "wrong map": row["token"]["scopeMapId"] = source["tokens"][1]["scopeMap"]["id"]
    elif fault == "wrong action": row["scopeMap"]["actions"].append("repositories/other/content/read")
    elif fault == "wrong description": row["scopeMap"]["description"] = "old token"
    elif fault == "stale": row["token"]["observedAtUtc"] = "2026-12-06T14:59:00Z"
    elif fault == "before restore": row["scopeMap"]["observedAtUtc"] = stamp(48)
    elif fault == "not settled": row["token"]["provisioningState"] = "Updating"
    elif fault == "contains credential field": row["token"]["credentials"] = {}
    elif fault == "wrong attempt": source["restoreEvidenceSha256"] = "a"*64
    elif fault == "wrong registry plan": source["publisherPlanSha256"] = "b"*64
    else:
        dst = json.loads(args["capture_raw"])
        dst["closures"][0]["finalStatus"] = 200
        args["capture_raw"] = raw(dst)
    with pytest.raises(RestoreHeld):
        verify_image_transfer_closeout(**args, source_capture_raw=raw(source))


@pytest.mark.skipif(not shutil.which("bicep"), reason="Bicep CLI unavailable")
def test_token_and_scope_map_metadata_matches_the_compiled_template(tmp_path):
    from test_v43_a18_data_iac import predict

    args, _ = packet()
    target = raw(json.loads(args["target_raw"]) | {"subscriptionId": "33333333-3333-4333-8333-333333333333"})
    access = json.loads(args["publisher_plan_raw"]) | {"targetSha256": sha(target)}
    expected = expected_source_tokens(target, raw(access))
    rows = predict(tmp_path, "a18-dev-staging-token-plan.bicep",
                   {"runId": access["runId"], "previewRunChildren": True, "stagingRegistryName": access["sourceRegistry"]},
                   "rg-textvideo-dev")
    tokens = {r["id"]:r["properties"] for r in rows if r["type"].endswith("/tokens")}
    maps = {r["id"]:r["properties"] for r in rows if r["type"].endswith("/scopeMaps")}
    assert set(tokens) == set(expected) and len(maps) == len(tokens)
    for tid, scope in expected.items():
        assert tokens[tid] == {"scopeMapId": scope["scopeMapId"], "status": "disabled"}
        assert maps[scope["scopeMapId"]]["description"] == scope["description"]
        assert set(maps[scope["scopeMapId"]]["actions"]) == scope["actions"]
