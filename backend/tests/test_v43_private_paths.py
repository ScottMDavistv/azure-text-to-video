import copy
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from v43_private_paths import REQUIRED, verify_private_paths
from v43_restore_gate import RestoreHeld


def packet():
    planned, results = [], []
    for dep, workload, action, path in sorted(REQUIRED):
        row = {"dependency": dep, "workload": workload, "operation": action, "path": path,
               "host": "v43-demo.azurecr.io" if dep == "acr" else dep + ".test", "fixtureId": dep + "-this-run",
               "principalId": "outside-scope" if path == "wrong-identity" else workload,
               "sourceId": "approved-outside-host" if path == "outside" else "private-probe"}
        expected = dict(row, denyCode="FixtureForbidden", endpointIp="10.31.2.5")
        result = dict(row, atUtc="2026-12-06T15:00:30Z", status=200 if path == "inside" else 403)
        if path != "inside":
            result["code"] = "FixtureForbidden"
        if path != "outside":
            result.update(resolvedIp="10.31.2.5", peerIp="10.31.2.5")
        else:
            result.update(resolvedIp="4.2.2.2", peerIp="4.2.2.2")
        if dep == "acr":
            expected["imageDigest"] = result["imageDigest"] = "sha256:" + "a" * 64
            if path == "inside":
                host = "v43-demo.eastus.data.azurecr.io"
                layer = "sha256:" + "b" * 64
                expected.update(authorizationMode="rbac-abac", dataEndpoints={host: "10.31.2.6"},
                                sampleLayerDigest=layer)
                result.update(authorizationMode="rbac-abac", armAudienceEnabled=True,
                              dataEndpoints={host: {"resolvedIp": "10.31.2.6", "peerIp": "10.31.2.6",
                                                    "atUtc": "2026-12-06T15:00:20Z"}},
                              layerTransfer={"host": host, "layerDigest": layer, "bytesTransferred": 32,
                                             "atUtc": "2026-12-06T15:00:25Z"})
        if dep == "vault":
            expected["versionId"] = result["versionId"] = "one-test-version"
        planned.append(expected)
        results.append(result)
    plan = json.dumps({"stagedAtUtc": "2026-12-06T14:59:00Z", "stopForwardAtUtc": "2026-12-06T16:00:00Z",
                       "operations": planned}).encode()
    return plan, {"operations": results, "observedAtUtc": "2026-12-06T15:00:45Z",
                  "planSha256": hashlib.sha256(plan).hexdigest()}


NOW = datetime(2026, 12, 6, 15, 1, tzinfo=timezone.utc)


def test_all_five_paths_do_not_approve_cutover():
    plan, evidence = packet()
    receipt = verify_private_paths(plan, json.dumps(evidence).encode(), now=NOW)
    assert receipt["cutoverAuthorized"] is False


@pytest.mark.parametrize("target,change", [
    (("acr", "api", "pull-pinned-image", "inside"), {"imageDigest": "sha256:" + "b" * 64}),
    (("acr", "api", "pull-pinned-image", "inside"), {"authorizationMode": "rbac"}),
    (("acr", "api", "pull-pinned-image", "inside"), {"armAudienceEnabled": False}),
    (("acr", "worker", "pull-pinned-image", "inside"), {"dataEndpoints": {}}),
    (("acr", "worker", "pull-pinned-image", "inside"), {"layerTransfer": None}),
    (("acr", "worker", "pull-pinned-image", "inside"), {"layerTransfer": {
        "host": "v43-demo.eastus.data.azurecr.io", "layerDigest": "sha256:" + "b" * 64,
        "bytesTransferred": 0, "atUtc": "2026-12-06T15:00:25Z"}}),
    (("blob", "api", "read", "inside"), {"peerIp": "203.0.113.7"}),
    (("blob", "api", "read", "outside"), {"status": 401}),
    (("blob", "api", "read", "outside"), {"peerIp": "10.31.2.5", "resolvedIp": "10.31.2.5"}),
    (("blob", "api", "read", "outside"), {"sourceId": "private-probe"}),
    (("table", "worker", "read", "wrong-identity"), {"principalId": "worker"}),
    (("queue", "worker", "receive", "inside"), {"fixtureId": "old-work"}),
    (("vault", "probe", "get-test-secret", "inside"), {"versionId": None}),
    (("vault", "probe", "get-test-secret", "inside"), {"secretValue": "synthetic-canary"}),
])
def test_drift_is_not_a_valid_private_probe(target, change):
    plan, evidence = packet()
    for row in evidence["operations"]:
        if tuple(row[k] for k in ("dependency", "workload", "operation", "path")) == target:
            row.update(change)
    with pytest.raises(RestoreHeld):
        verify_private_paths(plan, json.dumps(evidence).encode(), now=NOW)


def test_missing_or_duplicated_private_operation_is_not_pass():
    plan, evidence = packet()
    for replace in (False, True):
        tampered = copy.deepcopy(evidence)
        tampered["operations"].pop()
        if replace:
            tampered["operations"].append(tampered["operations"][0])
        with pytest.raises(RestoreHeld):
            verify_private_paths(plan, json.dumps(tampered).encode(), now=NOW)
