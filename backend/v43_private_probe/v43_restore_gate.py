"""Offline validation of the restore-with-intake-closed read-back.

Inputs must be populated by the reviewed capture tool from fresh observations,
not operator assertions. A passing receipt cannot switch routes or reopen
intake. In particular, an old API that lacks a verifiable fence is a hold.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit


class RestoreHeld(ValueError):
    pass


_SHA = re.compile(r"[0-9a-f]{64}", re.ASCII)
_IMAGE = re.compile(r"[a-z0-9][a-z0-9./_-]*@sha256:[0-9a-f]{64}", re.ASCII)
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z", re.ASCII)


def _unique(fields):
    obj = {}
    for name, value in fields:
        if name in obj:
            raise RestoreHeld("duplicate fields")
        obj[name] = value
    return obj


def _object(raw):
    if type(raw) is not bytes or len(raw) > 128 * 1024:
        raise RestoreHeld("invalid record size")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise RestoreHeld("invalid record") from exc
    if type(data) is not dict:
        raise RestoreHeld("expected an object")
    return data


def _time(text):
    if not isinstance(text, str) or not _TIME.fullmatch(text):
        raise RestoreHeld("invalid capture time")
    try:
        return datetime.fromisoformat(text.removesuffix("Z") + "+00:00")
    except ValueError as exc:
        raise RestoreHeld("invalid capture time") from exc


def _https_origin(origin):
    if not isinstance(origin, str) or not origin.isascii():
        return False
    try:
        u = urlsplit(origin)
        return (u.scheme == "https" and u.hostname is not None and
                origin == f"https://{u.hostname}" and
                re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", u.hostname, re.ASCII) is not None)
    except ValueError:
        return False


def _job_ids(ids):
    if (type(ids) is not list or not ids or
            not all(isinstance(i, str) and "/providers/Microsoft.App/jobs/" in i
                    and i.startswith("/subscriptions/") for i in ids) or
            len({i.lower() for i in ids}) != len(ids)):
        raise RestoreHeld("expected exact job identities")
    return set(ids)


def verify_fenced_restore(plan_raw: bytes, evidence_raw: bytes, *, now: datetime) -> dict:
    plan = _object(plan_raw)
    report = _object(evidence_raw)
    plan_sha = hashlib.sha256(plan_raw).hexdigest()
    if report.get("planSha256") != plan_sha:
        raise RestoreHeld("read-back belongs to another plan")
    if not _https_origin(plan.get("oldOrigin")) or report.get("studioOrigin") != plan["oldOrigin"]:
        raise RestoreHeld("Studio is not back on the pinned 4.1 origin")
    if now.utcoffset() != timedelta(0):
        raise RestoreHeld("verification requires a UTC clock")
    captured = _time(report.get("capturedAtUtc"))
    switched = _time(report.get("switchedAtUtc"))
    if not switched < captured <= now or now - captured > timedelta(seconds=60):
        raise RestoreHeld("restored route read-back is stale or predates the switch")
    api = report.get("activeApi")
    image, baseline, revision = plan.get("oldImage"), plan.get("oldApiId"), plan.get("oldRevision")
    if (type(api) is not dict or not isinstance(image, str) or not _IMAGE.fullmatch(image) or
            not isinstance(baseline, str) or not baseline.startswith("/subscriptions/") or
            "/providers/Microsoft.App/containerApps/" not in baseline or
            not isinstance(revision, str) or not revision or
            api.get("id") != baseline or api.get("image") != image or api.get("revision") != revision or
            api.get("runningStatus") != "Running" or api.get("provisioningState") != "Succeeded" or
            api.get("intakePausedFlag") != "true"):
        raise RestoreHeld("pinned 4.1 API is not converged and fenced")
    probe = report.get("routeProbe")
    if (type(probe) is not dict or probe.get("origin") != plan["oldOrigin"] or
            not switched < _time(probe.get("observedAtUtc")) <= captured or
            probe.get("healthStatus") != 200 or probe.get("intakeStatus") != 503 or
            probe.get("intakeCode") != "studio_intake_paused"):
        raise RestoreHeld("working route and a server-side mutation refusal have not both been observed")
    old_jobs, a18_jobs = _job_ids(plan.get("oldJobIds")), _job_ids(plan.get("a18JobIds"))
    if {x.lower() for x in old_jobs} & {x.lower() for x in a18_jobs}:
        raise RestoreHeld("writer identities overlap")
    writers = report.get("jobReadback")
    if type(writers) is not dict or set(writers) != old_jobs | a18_jobs:
        raise RestoreHeld("job read-back does not cover all pinned writers")
    for row in writers.values():
        if (type(row) is not dict or row.get("triggerType") != "Manual" or
                row.get("provisioningState") != "Succeeded" or
                row.get("executionInventory") != "complete" or
                type(row.get("nonterminalExecutions")) is not int or row["nonterminalExecutions"] != 0 or
                not switched < _time(row.get("observedAtUtc")) <= captured):
            raise RestoreHeld("a writer is active or its execution inventory is incomplete")
    drained = report.get("drainReceiptSha256")
    if not isinstance(drained, str) or not _SHA.fullmatch(drained):
        raise RestoreHeld("the attempt-bound drain receipt is missing")
    return {
        "status": "restored_fenced_owner_decision_pending",
        "reopenAuthorized": False,
        "planSha256": plan_sha,
        "evidenceSha256": hashlib.sha256(evidence_raw).hexdigest(),
        "capturedAtUtc": report["capturedAtUtc"],
    }

_LOCAL_STUDIO = "http://localhost:5173"
_LOCAL_API = "http://127.0.0.1:8000"
_TREE = re.compile(r"[0-9a-f]{40}", re.ASCII)
_LOCAL_FLAGS = {
    "ALLOW_UNAUTHENTICATED_DEV": "false",
    "ENABLE_AUTHENTICATED_VIDEO_JOBS": "false",
    "ENABLE_PROJECT_ROUTES": "false",
    "ENABLE_ONE_CLIP_INTAKE": "false",
    "ENABLE_LOCAL_STUDIO_ONE_CLIP": "false",
    "ENABLE_SYNTHETIC_VIDEO_DISPATCH": "false",
}
_LOCAL_UNSET = {"API_ACCESS_TOKEN", "FAL_KEY", "FAL_API_KEY", "FAL_BILLING_KEY", "FAL_REQUESTS_KEY"}
_LOCAL_PROJECT_REFUSAL = "Authenticated video jobs are disabled"
_LOCAL_LEGACY_REFUSAL = "Job API authentication is not configured"
LOCAL_INTAKE_PROBES = {
    "legacyCreate": _LOCAL_LEGACY_REFUSAL,
    "legacyQueue": _LOCAL_LEGACY_REFUSAL,
    "legacyRetry": _LOCAL_LEGACY_REFUSAL,
    "projectCreate": _LOCAL_PROJECT_REFUSAL,
    "projectRevise": _LOCAL_PROJECT_REFUSAL,
    "projectConfirm": _LOCAL_PROJECT_REFUSAL,
    "projectQueue": _LOCAL_PROJECT_REFUSAL,
    "oneClipIntake": "One-clip intake is disabled",
}


def local_fence_environment(baseline: dict[str, str]) -> dict[str, str]:
    """Closed launch settings; never mutate the supplied baseline or reopen it."""
    return {k: v for k, v in (baseline | _LOCAL_FLAGS).items() if k not in _LOCAL_UNSET}


def verify_local_intake_rehearsal(raw: bytes, *, tree: str) -> str:
    rehearsal = _object(raw)
    if (set(rehearsal) != {"sourceTree", "networkIsolated", "healthStatus", "fenceFlags",
                          "unsetCredentialNames", "refusals", "positiveControls", "fencedWrites"} or
            not isinstance(tree, str) or not _TREE.fullmatch(tree) or rehearsal["sourceTree"] != tree or
            rehearsal["networkIsolated"] is not True or rehearsal["healthStatus"] != 200 or
            rehearsal["fenceFlags"] != _LOCAL_FLAGS or
            rehearsal["unsetCredentialNames"] != sorted(_LOCAL_UNSET) or
            type(rehearsal["fencedWrites"]) is not int or rehearsal["fencedWrites"] != 0 or
            rehearsal["positiveControls"] != ["projectAuthReached", "legacyFakeWrite"] or
            rehearsal["refusals"] != {name: {"status": 503, "detail": detail}
                                      for name, detail in LOCAL_INTAKE_PROBES.items()}):
        raise RestoreHeld("exact offline local intake rehearsal is incomplete")
    return hashlib.sha256(raw).hexdigest()


def verify_local_restore_target(plan_raw, target_raw):
    from v43_window_target import TargetError, parse_target

    plan = _object(plan_raw)
    try:
        target = parse_target(target_raw)
    except TargetError as exc:
        raise RestoreHeld("invalid approved local restore target") from exc
    if (plan.get("targetSha256") != hashlib.sha256(target_raw).hexdigest() or
            (plan.get("baselineKind"), target["baselineKind"]) != ("local-wsl", "local-wsl") or
            plan.get("tree") != target["baselineTree"] or
            plan.get("oldApiOrigin") != target["baselineApiOrigin"] or
            plan.get("oldStudioOrigin") != target["baselineStudioOrigin"]):
        raise RestoreHeld("local restore plan does not match the approved baseline target")
    return target["baselineTree"]


def verify_local_fenced_restore(plan_raw: bytes, evidence_raw: bytes, *, now: datetime, target_raw: bytes,
                                rehearsal_raw: bytes, verified_drain_sha256: str) -> dict:
    """Local 4.1 keeps its source tree; its existing closed flags are the fence."""
    plan, row = _object(plan_raw), _object(evidence_raw)
    digest = hashlib.sha256(plan_raw).hexdigest()
    if row.get("planSha256") != digest or plan.get("baselineKind") != "local-wsl":
        raise RestoreHeld("evidence is not bound to the local rollback plan")
    captured = _time(row.get("capturedAtUtc"))
    switched = _time(row.get("switchedAtUtc"))
    if now.utcoffset() != timedelta(0) or not switched < captured <= now or now - captured > timedelta(seconds=60):
        raise RestoreHeld("local route or fence evidence is stale")
    if (plan.get("oldStudioOrigin") != _LOCAL_STUDIO or plan.get("oldApiOrigin") != _LOCAL_API or
            row.get("studioOrigin") != _LOCAL_STUDIO or row.get("upstreamOrigin") != _LOCAL_API):
        raise RestoreHeld("Studio is not back on its pinned local API")
    tree = verify_local_restore_target(plan_raw, target_raw)
    if (not isinstance(tree, str) or not _TREE.fullmatch(tree) or row.get("loadedTree") != tree or
            row.get("workspacePristine") is not True or row.get("processInventory") != "complete"):
        raise RestoreHeld("local API build or process identity is unverified")
    rehearsal = verify_local_intake_rehearsal(rehearsal_raw, tree=tree)
    if plan.get("offlineRehearsalSha256") != rehearsal or row.get("offlineRehearsalSha256") != rehearsal:
        raise RestoreHeld("local restore is not bound to its offline intake rehearsal")
    if (row.get("fenceFlags") != _LOCAL_FLAGS or row.get("unsetCredentialNames") != sorted(_LOCAL_UNSET) or
            type(row.get("localWorkerCount")) is not int or row["localWorkerCount"] != 0):
        raise RestoreHeld("local intake is not demonstrably closed")
    probe = row.get("studioRouteProbe")
    if (type(probe) is not dict or not switched < _time(probe.get("observedAtUtc")) <= captured or
            probe.get("healthStatus") != 200 or probe.get("projectReadStatus") != 503 or
            probe.get("projectReadDetail") != _LOCAL_PROJECT_REFUSAL or
            probe.get("legacyReadStatus") != 503 or
            probe.get("legacyReadDetail") != _LOCAL_LEGACY_REFUSAL):
        raise RestoreHeld("local health and the closed route guards are not proven")
    # This must come from the current A18 drain gate, not from a listing guess.
    drained = row.get("drainReceiptSha256")
    if not isinstance(drained, str) or not _SHA.fullmatch(drained) or drained != verified_drain_sha256:
        raise RestoreHeld("attempt-bound A18 drain evidence is missing")
    return {"status": "restored_fenced_owner_decision_pending", "reopenAuthorized": False,
            "planSha256": digest, "evidenceSha256": hashlib.sha256(evidence_raw).hexdigest(),
            "capturedAtUtc": row["capturedAtUtc"]}
