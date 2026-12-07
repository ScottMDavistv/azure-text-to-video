import copy
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from v43_private_paths import REQUIRED, INSIDE, denial_contract, denial_evidence, verify_private_paths
from v43_restore_gate import RestoreHeld


API_PID = "11111111-1111-4111-8111-111111111111"


def packet():
    planned, results = [], []
    for dep, workload, action, path in sorted(REQUIRED):
        endpoint = {"blob": "10.31.2.11", "table": "10.31.2.12", "queue": "10.31.2.13"}.get(dep, "10.31.2.5")
        storage_host = f"a18testaccount.{dep}.core.windows.net" if dep in {"blob", "table", "queue"} else dep + ".test"
        row = {"dependency": dep, "workload": workload, "operation": action, "path": path,
               "host": "v43-demo.azurecr.io" if dep == "acr" else storage_host, "fixtureId": dep + "-this-run",
               "principalId": "outside-scope" if path == "wrong-identity" else workload,
               "sourceId": "approved-outside-host" if path == "outside" else "private-probe"}
        if dep == "vault" and path == "wrong-identity":
            row["principalId"] = API_PID
        expected = dict(row, endpointIp=endpoint)
        result = dict(row, atUtc="2026-12-06T15:00:30Z", status=200 if path == "inside" else 403,
                      bearerPrincipalVerified=True)
        if path != "inside":
            result["code"], result["denialReasonCode"] = denial_evidence(dep, path)
            expected["denyCode"], expected["denyReasonCode"] = denial_evidence(dep, path)
        if path != "outside":
            result.update(resolvedIp=endpoint, peerIp=endpoint)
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
            expected["versionId"] = result["requestedVersionId"] = "one-test-version"
            if path == "inside":
                result["versionId"] = "one-test-version"
        planned.append(expected)
        results.append(result)
    plan = json.dumps({"stagedAtUtc": "2026-12-06T14:59:00Z", "stopForwardAtUtc": "2026-12-06T16:00:00Z",
                       "operations": planned}).encode()
    return plan, {"operations": results, "observedAtUtc": "2026-12-06T15:00:45Z",
                  "planSha256": hashlib.sha256(plan).hexdigest()}


NOW = datetime(2026, 12, 6, 15, 1, tzinfo=timezone.utc)


def test_all_five_paths_do_not_approve_cutover():
    plan, evidence = packet()
    receipt = verify_private_paths(plan, json.dumps(evidence).encode(), now=NOW, api_principal_id=API_PID)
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
    (("vault", "probe", "get-test-secret", "outside"), {"requestedVersionId": "wrong-version"}),
    (("vault", "probe", "get-test-secret", "wrong-identity"), {"denialReasonCode": "ForbiddenByConnection"}),
    (("acr", "worker", "pull-pinned-image", "wrong-identity"), {"imageDigest": "sha256:" + "b" * 64}),
    (("blob", "api", "read", "outside"), {"bearerPrincipalVerified": False}),
    (("table", "worker", "read", "wrong-identity"), {"denialReasonCode": None}),
])
def test_drift_is_not_a_valid_private_probe(target, change):
    plan, evidence = packet()
    for row in evidence["operations"]:
        if tuple(row[k] for k in ("dependency", "workload", "operation", "path")) == target:
            row.update(change)
    with pytest.raises(RestoreHeld):
        verify_private_paths(plan, json.dumps(evidence).encode(), now=NOW, api_principal_id=API_PID)


def test_missing_or_duplicated_private_operation_is_not_pass():
    plan, evidence = packet()
    for replace in (False, True):
        tampered = copy.deepcopy(evidence)
        tampered["operations"].pop()
        if replace:
            tampered["operations"].append(tampered["operations"][0])
        with pytest.raises(RestoreHeld):
            verify_private_paths(plan, json.dumps(tampered).encode(), now=NOW, api_principal_id=API_PID)


def image_receipt(events, window_sha, pins=None):
    raw = json.dumps({"status": "publisher_copy_and_workload_pins_verified",
                      "windowPlanSha256": window_sha, "stageSha256": events[3]["receiptSha256"],
                      "observedAtUtc": events[4]["atUtc"], "apiPrincipalId": API_PID,
                      "imageDigests": pins or {r: "sha256:" + "a" * 64 for r in ("api", "worker")}}).encode()
    events[4]["receiptSha256"] = hashlib.sha256(raw).hexdigest()
    return raw


def checkpoint_packet():
    from v43_window_order import FORWARD

    cutoff = "2026-12-06T16:00:00Z"
    overall = json.dumps({"stopForwardAtUtc": cutoff}).encode()
    overall_sha = hashlib.sha256(overall).hexdigest()
    private_raw, evidence = packet()
    private_raw = json.dumps(dict(json.loads(private_raw), stagedAtUtc="2026-12-06T15:00:04Z")).encode()
    evidence["planSha256"] = hashlib.sha256(private_raw).hexdigest()
    all_events = [
        {"planSha256": overall_sha, "receiptSha256": f"{i:064x}", "name": name,
         "atUtc": f"2026-12-06T15:00:{i:02d}Z"} for i, name in enumerate(FORWARD[:6], 1)
    ]
    images_raw = image_receipt(all_events, overall_sha)
    fixture_raw = json.dumps({
        "status": "isolated_fixture_verified", "observedAtUtc": all_events[5]["atUtc"],
        "windowPlanSha256": overall_sha, "stageReceiptSha256": all_events[3]["receiptSha256"],
        "imagesReceiptSha256": all_events[4]["receiptSha256"], "privateProofPlanSha256": evidence["planSha256"],
    }).encode()
    all_events[-1]["receiptSha256"] = hashlib.sha256(fixture_raw).hexdigest()
    return dict(plan_raw=overall, images_receipt_raw=images_raw, fixture_receipt_raw=fixture_raw, private_plan_raw=private_raw,
                evidence_raw=json.dumps(evidence).encode(), events=all_events, now=NOW)


def test_checkpoint_derives_event_but_not_permission():
    from v43_window_order import verify_private_checkpoint

    result = verify_private_checkpoint(**checkpoint_packet())
    assert result["event"]["name"] == "private_dependencies_verified"
    assert result["nextGate"] == "rollback_rehearsal_verified"
    assert result["liveAuthorized"] is False
    assert result["receipt"]["cutoverAuthorized"] is False


@pytest.mark.parametrize("change", ["missing-step", "other-image", "other-fixture", "old-probe", "old-layer"])
def test_checkpoint_holds_on_unbound_evidence(change):
    from v43_window_order import verify_private_checkpoint

    args = checkpoint_packet()
    if change == "missing-step":
        args["events"].pop()
    elif change in {"other-image", "other-fixture"}:
        args["events"][4 if change == "other-image" else 5]["receiptSha256"] = "e"*64
    else:
        evidence = json.loads(args["evidence_raw"])
        if change == "old-probe":
            next(row for row in evidence["operations"] if row["dependency"] == "blob")["atUtc"] = "2026-12-06T15:00:05Z"
        else:
            row = next(row for row in evidence["operations"] if row["dependency"] == "acr" and row["path"] == "inside")
            next(iter(row["dataEndpoints"].values()))["atUtc"] = "2026-12-06T15:00:05Z"
            row["layerTransfer"]["atUtc"] = "2026-12-06T15:00:05Z"
        args["evidence_raw"] = json.dumps(evidence).encode()
    with pytest.raises(RestoreHeld):
        verify_private_checkpoint(**args)


def test_storage_routes_cannot_share_one_endpoint_even_if_plan_and_readback_agree():
    plan_raw, capture = packet()
    plan = json.loads(plan_raw)
    for row in (*plan["operations"], *capture["operations"]):
        if row["dependency"] == "queue":
            for field in ("endpointIp", "resolvedIp", "peerIp"):
                if row.get(field) == "10.31.2.13":
                    row[field] = "10.31.2.11"
    plan_raw = json.dumps(plan).encode()
    capture["planSha256"] = hashlib.sha256(plan_raw).hexdigest()
    with pytest.raises(RestoreHeld, match="distinct private endpoints"):
        verify_private_paths(plan_raw, json.dumps(capture).encode(), now=NOW, api_principal_id=API_PID)


def test_vault_wrong_identity_is_the_independently_pinned_api_not_any_other_principal():
    plan, capture = packet()
    with pytest.raises(RestoreHeld, match="staged API principal"):
        verify_private_paths(plan, json.dumps(capture).encode(), now=NOW, api_principal_id="someone-else")


def test_new_registry_401_contract_on_wrong_identity():
    route = "wrong-identity"
    raw, evidence = packet()
    plan = json.loads(raw)
    def target(rows):
        return next(r for r in rows if (r["dependency"], r["workload"], r["path"]) == ("acr", "api", route))
    result = target(evidence["operations"])
    result.update(status=401, code="UNAUTHORIZED", denialReasonCode="insufficient_repository_scope")
    with pytest.raises(RestoreHeld):
        verify_private_paths(raw, json.dumps(evidence).encode(), now=NOW, api_principal_id=API_PID)
    target(plan["operations"]).update(denyCode="UNAUTHORIZED", denyReasonCode="insufficient_repository_scope")
    raw = json.dumps(plan).encode()
    evidence["planSha256"] = hashlib.sha256(raw).hexdigest()
    assert verify_private_paths(raw, json.dumps(evidence).encode(), now=NOW,
                                api_principal_id=API_PID)["cutoverAuthorized"] is False


def test_owner_decision_removes_only_the_two_outside_registry_rows():
    previously_required = {(*op, path) for op in INSIDE
                           for path in ("inside", "outside", "wrong-identity")}
    assert len(REQUIRED) == 34
    assert previously_required - REQUIRED == {
        ("acr", "api", "pull-pinned-image", "outside"),
        ("acr", "worker", "pull-pinned-image", "outside"),
    }


def test_optional_registry_outside_diagnostic_does_not_accept_scope_denial():
    with pytest.raises(RestoreHeld):
        denial_contract("acr", "outside",
                        {"denyCode": "UNAUTHORIZED", "denyReasonCode": "insufficient_repository_scope"})
