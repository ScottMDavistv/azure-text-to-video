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


LOCAL_PLAN = json.dumps({"baselineKind": "local-wsl", "oldStudioOrigin": "http://localhost:5173",
                         "oldApiOrigin": "http://127.0.0.1:8000", "tree": "d" * 40}).encode()
LOCAL = {
    "planSha256": hashlib.sha256(LOCAL_PLAN).hexdigest(),
    "capturedAtUtc": STAMP, "switchedAtUtc": "2026-12-06T15:00:00Z",
    "studioOrigin": "http://localhost:5173", "upstreamOrigin": "http://127.0.0.1:8000",
    "workspacePristine": True, "loadedTree": "d" * 40, "processInventory": "complete",
    "fenceFlags": {"ALLOW_UNAUTHENTICATED_DEV": "false", "ENABLE_AUTHENTICATED_VIDEO_JOBS": "false",
                   "ENABLE_PROJECT_ROUTES": "false", "ENABLE_ONE_CLIP_INTAKE": "false"},
    "unsetCredentialNames": sorted(["API_ACCESS_TOKEN", "FAL_KEY", "FAL_API_KEY", "FAL_BILLING_KEY", "FAL_REQUESTS_KEY"]),
    "localWorkerCount": 0,
    "studioRouteProbe": {"observedAtUtc": STAMP, "healthStatus": 200, "projectReadStatus": 503,
                         "projectReadDetail": "Authenticated video jobs are disabled", "legacyReadStatus": 503,
                         "legacyReadDetail": "Job API authentication is not configured"},
    "drainReceiptSha256": "c" * 64,
}


def test_unchanged_local_41_tree_can_have_a_separate_fence():
    from v43_restore_gate import verify_local_fenced_restore
    receipt = verify_local_fenced_restore(LOCAL_PLAN, json.dumps(LOCAL).encode(), now=NOW)
    assert receipt["reopenAuthorized"] is False


@pytest.mark.parametrize("change", [
    {"upstreamOrigin": "https://a18.example.test"},
    {"loadedTree": "a" * 40},
    {"workspacePristine": False},
    {"fenceFlags": dict(LOCAL["fenceFlags"], ENABLE_AUTHENTICATED_VIDEO_JOBS="true")},
    {"localWorkerCount": 1},
    {"unsetCredentialNames": ["FAL_KEY"]},
    {"studioRouteProbe": dict(LOCAL["studioRouteProbe"], projectReadStatus=401)},
    {"studioRouteProbe": dict(LOCAL["studioRouteProbe"], legacyReadDetail="Other error")},
])
def test_local_41_restored_but_not_fenced_stays_held(change):
    from v43_restore_gate import verify_local_fenced_restore
    with pytest.raises(RestoreHeld):
        verify_local_fenced_restore(LOCAL_PLAN, json.dumps(LOCAL | change).encode(), now=NOW)
