import copy
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from v43_restore_gate import RestoreHeld, verify_fenced_restore

UTC = timezone.utc
ROOT = "/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/"
OLD = ROOT + "old/providers/Microsoft.App/"
NEW = ROOT + "new/providers/Microsoft.App/"
PLAN = {
    "oldOrigin": "https://old-api.example.test",
    "oldApiId": OLD + "containerApps/api",
    "oldImage": "acr.example.test/api@sha256:" + "a" * 64,
    "oldRevision": "api--known",
    "oldJobIds": [OLD + "jobs/worker"],
    "a18JobIds": [NEW + "jobs/worker"],
}
RAW = json.dumps(PLAN).encode()
NOW = datetime(2026, 12, 6, 15, 1, tzinfo=UTC)
STAMP = "2026-12-06T15:00:30Z"
EVIDENCE = {
    "planSha256": hashlib.sha256(RAW).hexdigest(),
    "capturedAtUtc": STAMP,
    "switchedAtUtc": "2026-12-06T15:00:00Z",
    "studioOrigin": PLAN["oldOrigin"],
    "activeApi": {
        "id": PLAN["oldApiId"], "image": PLAN["oldImage"], "revision": PLAN["oldRevision"],
        "provisioningState": "Succeeded", "runningStatus": "Running", "intakePausedFlag": "true",
    },
    "routeProbe": {"origin": PLAN["oldOrigin"], "observedAtUtc": STAMP, "healthStatus": 200,
                   "intakeStatus": 503, "intakeCode": "studio_intake_paused"},
    "jobReadback": {job: {"triggerType": "Manual", "provisioningState": "Succeeded",
                         "executionInventory": "complete", "nonterminalExecutions": 0,
                         "observedAtUtc": STAMP}
                    for job in PLAN["oldJobIds"] + PLAN["a18JobIds"]},
    "drainReceiptSha256": "b" * 64,
}


def test_complete_restore_receipt_never_authorizes_reopen():
    result = verify_fenced_restore(RAW, json.dumps(EVIDENCE).encode(), now=NOW)
    assert result["status"] == "restored_fenced_owner_decision_pending"
    assert result["reopenAuthorized"] is False


@pytest.mark.parametrize("path,value", [
    (["studioOrigin"], "https://other.example.test"),
    (["activeApi", "revision"], "api--other"),
    (["activeApi", "intakePausedFlag"], None),
    (["activeApi", "runningStatus"], "Stopped"),
    (["capturedAtUtc"], "2026-12-06T14:59:45Z"),
    (["routeProbe", "origin"], "https://other.example.test"),
    (["routeProbe", "intakeCode"], "database_unavailable"),
    (["routeProbe", "intakeStatus"], 200),
    (["routeProbe", "observedAtUtc"], "2026-12-06T15:00:00Z"),
    (["jobReadback", NEW + "jobs/worker", "triggerType"], "Event"),
    (["jobReadback", NEW + "jobs/worker", "nonterminalExecutions"], 1),
    (["jobReadback", OLD + "jobs/worker", "executionInventory"], "truncated"),
    (["jobReadback", OLD + "jobs/worker", "observedAtUtc"], "2026-12-06T14:59:55Z"),
    (["planSha256"], "c" * 64),
    (["jobReadback"], {}),
    (["drainReceiptSha256"], None),
])
def test_fence_or_route_drift_holds(path, value):
    evidence = copy.deepcopy(EVIDENCE)
    parent = evidence
    for part in path[:-1]:
        parent = parent[part]
    parent[path[-1]] = value
    with pytest.raises(RestoreHeld):
        verify_fenced_restore(RAW, json.dumps(evidence).encode(), now=NOW)


LOCAL_REHEARSAL = {
    "sourceTree": "d" * 40,
    "networkIsolated": True,
    "healthStatus": 200,
    "fenceFlags": {key: "false" for key in (
        "ALLOW_UNAUTHENTICATED_DEV", "ENABLE_AUTHENTICATED_VIDEO_JOBS",
        "ENABLE_PROJECT_ROUTES", "ENABLE_ONE_CLIP_INTAKE", "ENABLE_LOCAL_STUDIO_ONE_CLIP",
        "ENABLE_SYNTHETIC_VIDEO_DISPATCH",
    )},
    "unsetCredentialNames": sorted(
        ["API_ACCESS_TOKEN", "FAL_KEY", "FAL_API_KEY", "FAL_BILLING_KEY", "FAL_REQUESTS_KEY"]
    ),
    "refusals": {
        **{key: {"status": 503, "detail": "Job API authentication is not configured"}
           for key in ("legacyCreate", "legacyQueue", "legacyRetry")},
        **{key: {"status": 503, "detail": "Authenticated video jobs are disabled"}
           for key in ("projectCreate", "projectRevise", "projectConfirm", "projectQueue")},
        "oneClipIntake": {"status": 503, "detail": "One-clip intake is disabled"},
    },
    "positiveControls": ["projectAuthReached", "legacyFakeWrite"],
    "fencedWrites": 0,
}
REHEARSAL_RAW = json.dumps(LOCAL_REHEARSAL).encode()
REHEARSAL_SHA = hashlib.sha256(REHEARSAL_RAW).hexdigest()
def local_target(tree="d" * 40):
    return json.dumps({
        "tenantId": "11111111-1111-4111-8111-111111111111",
        "subscriptionId": "22222222-2222-4222-8222-222222222222",
        "studioProjectId": "33333333-3333-4333-8333-333333333333",
        "location": "eastus", "baselineResourceGroup": "rg-old", "baselineKind": "local-wsl",
        "windowResourceGroup": "rg-textvideo-r4-window", "windowEnvironment": "cae-textvideo-priv",
        "baselineApiOrigin": "http://127.0.0.1:8000", "baselineStudioOrigin": "http://localhost:5173",
        "baselineTree": tree,
    }).encode()


LOCAL_TARGET = local_target()
LOCAL_PLAN = json.dumps({"baselineKind": "local-wsl", "oldStudioOrigin": "http://localhost:5173",
                         "oldApiOrigin": "http://127.0.0.1:8000", "tree": "d" * 40,
                         "offlineRehearsalSha256": REHEARSAL_SHA,
                         "targetSha256": hashlib.sha256(LOCAL_TARGET).hexdigest()}).encode()
LOCAL = {
    "planSha256": hashlib.sha256(LOCAL_PLAN).hexdigest(),
    "capturedAtUtc": STAMP, "switchedAtUtc": "2026-12-06T15:00:00Z",
    "studioOrigin": "http://localhost:5173", "upstreamOrigin": "http://127.0.0.1:8000",
    "workspacePristine": True, "loadedTree": "d" * 40, "processInventory": "complete",
    "fenceFlags": LOCAL_REHEARSAL["fenceFlags"],
    "unsetCredentialNames": LOCAL_REHEARSAL["unsetCredentialNames"],
    "offlineRehearsalSha256": REHEARSAL_SHA,
    "localWorkerCount": 0,
    "studioRouteProbe": {"observedAtUtc": STAMP, "healthStatus": 200, "projectReadStatus": 503,
                         "projectReadDetail": "Authenticated video jobs are disabled", "legacyReadStatus": 503,
                         "legacyReadDetail": "Job API authentication is not configured"},
    "drainReceiptSha256": "c" * 64,
}


def test_unchanged_local_41_tree_can_have_a_separate_fence():
    from v43_restore_gate import verify_local_fenced_restore
    receipt = verify_local_fenced_restore(LOCAL_PLAN, json.dumps(LOCAL).encode(), now=NOW, target_raw=LOCAL_TARGET,
                                              rehearsal_raw=REHEARSAL_RAW, verified_drain_sha256="c" * 64)
    assert receipt["reopenAuthorized"] is False


@pytest.mark.parametrize("change", [
    {"upstreamOrigin": "https://a18.example.test"},
    {"loadedTree": "a" * 40},
    {"workspacePristine": False},
    {"fenceFlags": dict(LOCAL["fenceFlags"], ENABLE_AUTHENTICATED_VIDEO_JOBS="true")},
    {"localWorkerCount": 1},
    {"offlineRehearsalSha256": "f" * 64},
    {"drainReceiptSha256": "f" * 64},
    {"unsetCredentialNames": ["FAL_KEY"]},
    {"studioRouteProbe": dict(LOCAL["studioRouteProbe"], projectReadStatus=401)},
    {"studioRouteProbe": dict(LOCAL["studioRouteProbe"], legacyReadDetail="Other error")},
])
def test_local_41_restored_but_not_fenced_stays_held(change):
    from v43_restore_gate import verify_local_fenced_restore
    with pytest.raises(RestoreHeld):
        verify_local_fenced_restore(LOCAL_PLAN, json.dumps(LOCAL | change).encode(), now=NOW, target_raw=LOCAL_TARGET,
                                              rehearsal_raw=REHEARSAL_RAW, verified_drain_sha256="c" * 64)


@pytest.mark.parametrize("change", [
    {"sourceTree": "f" * 40},
    {"networkIsolated": False},
    {"positiveControls": ["projectAuthReached"]},
    {"fencedWrites": False},
    {"fencedWrites": 1},
    {"refusals": {k: v for k, v in LOCAL_REHEARSAL["refusals"].items() if k != "legacyRetry"}},
])
def test_local_rehearsal_requires_all_eight_refusals_and_positive_controls(change):
    from v43_restore_gate import verify_local_intake_rehearsal
    with pytest.raises(RestoreHeld):
        verify_local_intake_rehearsal(json.dumps(LOCAL_REHEARSAL | change).encode(), tree="d" * 40)


def test_local_fence_disables_switches_and_never_passes_through_credentials():
    from v43_restore_gate import local_fence_environment
    original = dict.fromkeys(LOCAL_REHEARSAL["fenceFlags"], "true")
    original.update(dict.fromkeys(LOCAL_REHEARSAL["unsetCredentialNames"], "fixture"))
    original["PATH"] = "/usr/bin"
    assert local_fence_environment(original) == LOCAL_REHEARSAL["fenceFlags"] | {"PATH": "/usr/bin"}
    assert original["API_ACCESS_TOKEN"] == "fixture"


def local_recovery_prefix(drain_time="2026-12-06T14:59:59Z"):
    from v43_window_order import FORWARD
    names = [*FORWARD[:3], "restore_started", "a18_drained"]
    times = [f"2026-12-06T14:59:5{i}Z" for i in range(4)] + [drain_time]
    return [{"name": name, "atUtc": when, "planSha256": LOCAL["planSha256"], "receiptSha256": "c" * 64}
            for name, when in zip(names, times)]


def test_coupled_local_recovery_verifies_restore_then_requires_grant_readback():
    from v43_window_order import verify_local_restore_checkpoint
    result = verify_local_restore_checkpoint(
        plan_raw=LOCAL_PLAN, target_raw=LOCAL_TARGET, evidence_raw=json.dumps(LOCAL).encode(), rehearsal_raw=REHEARSAL_RAW,
        verified_drain_sha256="c" * 64, events=local_recovery_prefix(),
        stop_forward_at_utc="2026-12-06T15:30:00Z", now=NOW,
    )
    assert result["nextGate"] == "grants_gone"
    assert result["event"]["name"] == "restore_fenced_verified"
    assert result["event"]["receiptSha256"] == result["receipt"]["evidenceSha256"]
    assert not result["reopenAuthorized"] and not result["liveAuthorized"]


@pytest.mark.parametrize("case", ["before_drain", "wrong_verified_drain", "no_drain"])
def test_coupled_local_recovery_rejects_out_of_order_or_unrelated_drains(case):
    from v43_window_order import verify_local_restore_checkpoint
    events = local_recovery_prefix("2026-12-06T15:00:01Z" if case == "before_drain" else "2026-12-06T14:59:59Z")
    if case == "no_drain":
        events.pop()
    with pytest.raises(RestoreHeld):
        verify_local_restore_checkpoint(
            plan_raw=LOCAL_PLAN, target_raw=LOCAL_TARGET, evidence_raw=json.dumps(LOCAL).encode(), rehearsal_raw=REHEARSAL_RAW,
            verified_drain_sha256=("e" if case == "wrong_verified_drain" else "c") * 64,
            events=events, stop_forward_at_utc="2026-12-06T15:30:00Z", now=NOW,
        )


def local_process_snapshot():
    names = ("workspacePristine", "loadedTree", "processInventory", "localWorkerCount",
             "fenceFlags", "unsetCredentialNames", "studioOrigin", "upstreamOrigin")
    return {**{k: copy.deepcopy(LOCAL[k]) for k in names}, "processes": {
        name: {"pid": i + 1, "startTicks": 100 + i, "bootId": "11111111-1111-1111-1111-111111111111",
               "binding": f"127.0.0.1:{port}", "loadedTree": "d" * 40}
        for i, (name, port) in enumerate((("api", 8000), ("studio", 5173)))}
    }


@pytest.mark.parametrize("fault", [None, "open_before", "process_replaced", "wrong_drain"])
def test_capture_checks_processes_on_both_sides_of_readback(fault):
    from v43_local_restore_capture import capture_local_restore_checkpoint
    before, after = local_process_snapshot(), local_process_snapshot()
    if fault == "open_before":
        before["fenceFlags"]["ENABLE_PROJECT_ROUTES"] = "true"
    if fault == "process_replaced":
        after["processes"]["api"]["startTicks"] += 1
    snapshots = iter([before, after])
    read_calls = []
    def route(**unused):
        read_calls.append("route")
        return LOCAL["studioRouteProbe"]
    def capture():
        return capture_local_restore_checkpoint(
            plan_raw=LOCAL_PLAN, target_raw=LOCAL_TARGET, rehearsal_raw=REHEARSAL_RAW,
            verified_drain_sha256=("e" if fault == "wrong_drain" else "c") * 64,
            events=local_recovery_prefix(), stop_forward_at_utc="2026-12-06T15:30:00Z",
            switched_at_utc=LOCAL["switchedAtUtc"], utc_now=lambda: NOW,
            read_processes=lambda: next(snapshots), collect_route=route,
        )
    if fault:
        with pytest.raises(RestoreHeld):
            capture()
        assert read_calls == (["route"] if fault == "process_replaced" else [])
    else:
        result = capture()
        assert result["nextGate"] == "grants_gone"
        assert result["reopenAuthorized"] is False
        assert hashlib.sha256(result["evidenceRaw"]).hexdigest() == result["event"]["receiptSha256"]


def test_restore_refuses_rehashed_plan_that_names_a_different_tree():
    from v43_restore_gate import verify_local_restore_target

    for plan, target in (
        (json.loads(LOCAL_PLAN) | {"tree": "e" * 40}, LOCAL_TARGET),
        (json.loads(LOCAL_PLAN), local_target("e" * 40)),
        (json.loads(LOCAL_PLAN) | {"targetSha256": hashlib.sha256(local_target("e" * 40)).hexdigest()},
         local_target("e" * 40)),
    ):
        with pytest.raises(RestoreHeld, match="approved baseline"):
            verify_local_restore_target(json.dumps(plan).encode(), target)
