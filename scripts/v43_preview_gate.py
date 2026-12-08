"""Fail-closed offline check of an approved A18 ARM what-if capture.

The trusted external capture supplies unmodified What-If changes, diagnostics
and request fingerprints. This reducer never opens a subscription or applies
changes. It cannot vouch for a capture made by an unverified caller.
"""
import hashlib
import json
import re
from datetime import timedelta

from v43_restore_gate import RestoreHeld, _object, _time
from v43_window_target import parse_target

_SHA = re.compile(r"[0-9a-f]{64}", re.ASCII)
_SEGMENT = re.compile(r"[a-z0-9_.()-]+", re.ASCII)
_ALLOWED = {"Create", "NoChange"}


def _id(value, group):
    if type(value) is not str or not value or not value.isascii():
        raise RestoreHeld("invalid preview resource ID")
    lowered = value.lower()
    if lowered == group:
        return lowered
    if not lowered.startswith(group + "/providers/"):
        raise RestoreHeld("preview resource lies outside the isolated window")
    tail = lowered.removeprefix(group + "/providers/").split("/")
    if len(tail) < 3 or len(tail) % 2 != 1 or not all(
            _SEGMENT.fullmatch(part) and part not in (".", "..") for part in tail):
        raise RestoreHeld("invalid preview resource ID")
    return lowered


def _index(rows, group):
    if type(rows) is not list or not rows:
        raise RestoreHeld("preview resource inventory is empty or malformed")
    result = {}
    for row in rows:
        if type(row) is not dict:
            raise RestoreHeld("invalid preview resource row")
        rid = _id(row.get("resourceId"), group)
        change = row.get("changeType")
        if rid in result or type(change) is not str or change not in _ALLOWED:
            raise RestoreHeld("unexpected, ambiguous, incomplete or destructive change")
        if change == "Create":
            after = row.get("after")
            if type(after) is not dict or not after:
                raise RestoreHeld("resource creation is missing its full proposed payload")
            try:
                encoded = json.dumps(after, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
            except (TypeError, ValueError) as exc:
                raise RestoreHeld("invalid proposed resource payload") from exc
            result[rid] = (change, hashlib.sha256(encoded).hexdigest())
        else:
            result[rid] = (change, None)
    return result


def verify_window_preview(plan_raw, target_raw, capture_raw, *, now):
    plan, report = _object(plan_raw), _object(capture_raw)
    target = parse_target(target_raw)
    group = f"/subscriptions/{target['subscriptionId']}/resourcegroups/{target['windowResourceGroup']}"
    plan_sha = hashlib.sha256(plan_raw).hexdigest()
    if (plan.get("targetSha256") != hashlib.sha256(target_raw).hexdigest() or
            report.get("planSha256") != plan_sha or report.get("mode") != "Incremental"):
        raise RestoreHeld("preview not bound to the exact incremental window plan")
    for field in ("templateSha256", "parametersSha256"):
        value = plan.get(field)
        if type(value) is not str or not _SHA.fullmatch(value) or value != report.get(field):
            raise RestoreHeld("preview request files did not match")
    if report.get("status") != "Succeeded" or report.get("diagnostics") != [] or report.get("complete") is not True:
        raise RestoreHeld("what-if has diagnostics or incomplete analysis")
    observed = _time(report.get("observedAtUtc"))
    if (now.utcoffset() != timedelta(0) or observed > now or now - observed > timedelta(minutes=10)):
        raise RestoreHeld("what-if capture is stale")
    desired = _index(plan.get("expectedChanges"), group)
    actual = _index(report.get("changes"), group)
    if group not in desired or desired[group][0] != "Create" or desired != actual:
        raise RestoreHeld("preview did not cover the exact separate resource-group inventory")
    return {"status": "preview_verified_offline", "planSha256": plan_sha,
            "evidenceSha256": hashlib.sha256(capture_raw).hexdigest(),
            "resourceCount": len(actual), "deploymentAuthorized": False}
