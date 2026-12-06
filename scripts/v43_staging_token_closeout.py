"""Offline closure evidence for the three staging ACR repository tokens.

Use only a sanitized, trusted ARM metadata projection. A disabled token
record is not a proof that previously issued sessions have stopped working.
This module emits no commands, never handles secrets, and never reopens intake.
"""
from datetime import timedelta

from v43_grant_closeout import _sha, verify_grant_closeout_checkpoint
from v43_publisher_access import plan_publisher_access
from v43_restore_gate import RestoreHeld, _object, _time
from v43_window_target import parse_target

_PURPOSES = {
    "tool-pull": (("publisher",), ("read",)),
    "workload-read": (("api", "worker"), ("read",)),
    "stage-write": (("api", "worker", "publisher"), ("read", "write")),
}
_MAX_AGE = timedelta(seconds=60)


def expected_source_tokens(target_raw, access_raw):
    target = parse_target(target_raw)
    plan_publisher_access(target_raw, access_raw)
    plan = _object(access_raw)
    if target["baselineResourceGroup"] != "rg-textvideo-dev":
        raise RestoreHeld("the source registry must match the isolated staging-child plan")
    root = (f"/subscriptions/{target['subscriptionId']}/resourceGroups/{target['baselineResourceGroup']}"
            f"/providers/Microsoft.ContainerRegistry/registries/{plan['sourceRegistry']}")
    run = plan["runId"]
    expected = {}
    for purpose, (repos, ops) in _PURPOSES.items():
        name = f"a18-{run}-{purpose}"
        expected[root + "/tokens/" + name] = {
            "scopeMapId": root + "/scopeMaps/" + name,
            "description": f"Release 4.3 A18 staging {run} {purpose}",
            "actions": {f"repositories/v43/{run}/{repo}/content/{op}" for repo in repos for op in ops},
        }
    return expected


def verify_source_token_metadata(*, target_raw, window_raw, access_raw, closure_plan_raw,
                                 capture_raw, restore_event, now):
    """After restore, match fresh exact token and scope-map GET metadata."""
    window, capture = map(_object, (window_raw, capture_raw))
    plan_sha = _sha(window_raw)
    if (type(restore_event) is not dict or restore_event.get("name") != "restore_fenced_verified" or
            restore_event.get("planSha256") != plan_sha or window.get("targetSha256") != _sha(target_raw) or
            window.get("grantClosurePlanSha256") != _sha(closure_plan_raw) or
            _object(closure_plan_raw).get("publisherPlanSha256") != _sha(access_raw) or
            set(capture) != {"windowSha256", "publisherPlanSha256", "restoreEvidenceSha256", "observedAtUtc", "tokens"} or
            capture["windowSha256"] != plan_sha or capture["publisherPlanSha256"] != _sha(access_raw) or
            capture["restoreEvidenceSha256"] != restore_event.get("receiptSha256") or now.utcoffset() != timedelta(0)):
        raise RestoreHeld("staging token metadata is not bound to the same restored window")
    expected = expected_source_tokens(target_raw, access_raw)
    rows = capture["tokens"]
    restored_at = _time(restore_event.get("atUtc"))
    checked = _time(capture["observedAtUtc"])
    if not restored_at < checked <= now or now - checked > _MAX_AGE:
        raise RestoreHeld("staging token metadata is stale or not after verified restore")
    if type(rows) is not list or len(rows) != len(expected):
        raise RestoreHeld("all three staging token views are required")
    unseen = set(expected)
    for row in rows:
        if (type(row) is not dict or set(row) != {"token", "scopeMap"} or
                type(row["token"]) is not dict or type(row["scopeMap"]) is not dict):
            raise RestoreHeld("invalid normalized token or scope-map metadata")
        token, sm = row["token"], row["scopeMap"]
        tid = token.get("id")
        if type(tid) is not str or tid not in unseen:
            raise RestoreHeld("unexpected or repeated staging token")
        unseen.remove(tid)
        match = expected[tid]
        if (set(token) != {"id", "scopeMapId", "status", "provisioningState", "httpStatus", "observedAtUtc"} or
                set(sm) != {"id", "description", "actions", "provisioningState", "httpStatus", "observedAtUtc"} or
                token["scopeMapId"] != match["scopeMapId"] or sm["id"] != match["scopeMapId"] or
                sm["description"] != match["description"] or token["status"] != "disabled"):
            raise RestoreHeld("expected sanitized disabled token and its exact run scope map")
        actions = sm["actions"]
        if (type(actions) is not list or any(type(a) is not str for a in actions) or
                len(actions) != len(match["actions"]) or set(actions) != match["actions"]):
            raise RestoreHeld("staging scope-map actions differ from the approved run scope")
        for evidence in (token, sm):
            at = _time(evidence["observedAtUtc"])
            if (type(evidence["httpStatus"]) is not int or evidence["httpStatus"] != 200 or
                    evidence["provisioningState"] != "Succeeded" or
                    not restored_at < at <= checked or now - at > _MAX_AGE):
                raise RestoreHeld("fresh successful read-back of the exact token and map is required")
    return {"status": "source_token_arm_metadata_disabled", "tokenCount": len(expected),
            "evidenceSha256": _sha(capture_raw), "planSha256": plan_sha, "issuedSessionsVerifiedClosed": False}


def verify_image_transfer_closeout(*, source_capture_raw, **destination_inputs):
    """Produce separately named evidence, never the grants_gone journal event."""
    dest = verify_grant_closeout_checkpoint(**destination_inputs)
    restore = next(evt for evt in destination_inputs["events"] if evt["name"] == "restore_fenced_verified")
    source = verify_source_token_metadata(
        target_raw=destination_inputs["target_raw"], window_raw=destination_inputs["window_raw"],
        access_raw=destination_inputs["publisher_plan_raw"], closure_plan_raw=destination_inputs["closure_plan_raw"],
        capture_raw=source_capture_raw,
        restore_event=restore, now=destination_inputs["now"],
    )
    return {"destinationRoles": dest, "sourceTokens": source,
            "liveAuthorized": False, "writesAuthorized": False, "reopenAuthorized": False}
