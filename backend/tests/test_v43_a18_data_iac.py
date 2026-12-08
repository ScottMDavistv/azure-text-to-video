"""Evaluate the dedicated v4.3 data boundary and network offline with Bicep."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

INFRA = Path(__file__).resolve().parents[2] / "infra"
pytestmark = pytest.mark.skipif(not shutil.which("bicep"), reason="Bicep CLI unavailable")
RUN = "0123456789ab"
END = "2026-12-06T20:00:00Z"
GROUP = "rg-textvideo-r4-window"
TARGETS = {
    "storageAccountName": "a18testdata01234567",
    "vaultName": "a18testvault01234",
    "registryName": "a18testacr012345",
}


def predict(tmp_path, name, params, group=GROUP):
    shutil.copyfile(INFRA / name, tmp_path / name)
    fixture = tmp_path / "case.bicepparam"
    fixture.write_text(f"using '{name}'\n" + "\n".join(
        f"param {k} = {json.dumps(v).replace(chr(34), chr(39))}" for k, v in params.items()))
    result = subprocess.run(["bicep", "snapshot", str(fixture), "--mode", "overwrite",
                             "--subscription-id", "33333333-3333-4333-8333-333333333333",
                             "--resource-group", group, "--location", "eastus"],
                            capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stderr
    return json.loads((tmp_path / "case.snapshot.json").read_text())["predictedResources"]


def test_dedicated_services_are_private_and_shared_group_is_not_mutated(tmp_path):
    rows = predict(tmp_path, "a18-window-data.bicep", {"runId": RUN, "windowEndUtc": END, **TARGETS})
    bytype = {r["type"]: r for r in rows}
    assert all(f"/resourceGroups/{GROUP}/" in r["id"] for r in rows)
    storage = bytype["Microsoft.Storage/storageAccounts"]["properties"]
    assert storage["publicNetworkAccess"] == "Disabled"
    assert storage["allowSharedKeyAccess"] is False and storage["allowBlobPublicAccess"] is False
    assert storage["networkAcls"] == {"bypass": "None", "defaultAction": "Deny"}
    assert bytype["Microsoft.Storage/storageAccounts/blobServices/containers"]["name"].endswith("r4w-" + RUN)
    assert bytype["Microsoft.Storage/storageAccounts/tableServices/tables"]["name"].endswith("R4w" + RUN)
    assert bytype["Microsoft.Storage/storageAccounts/queueServices/queues"]["name"].endswith("r4w-" + RUN)
    vault = bytype["Microsoft.KeyVault/vaults"]["properties"]
    assert vault["publicNetworkAccess"] == "Disabled" and vault["enableRbacAuthorization"] is True
    registry = bytype["Microsoft.ContainerRegistry/registries"]
    assert registry["sku"]["name"] == "Premium"
    assert registry["properties"]["adminUserEnabled"] is False
    assert registry["properties"]["publicNetworkAccess"] == "Disabled"
    assert registry["properties"]["networkRuleBypassOptions"] == "None"
    assert registry["properties"]["anonymousPullEnabled"] is False
    assert registry["properties"]["roleAssignmentMode"] == "AbacRepositoryPermissions"
    assert registry["properties"]["policies"]["azureADAuthenticationAsArmPolicy"]["status"] == "enabled"
    assert not any("roleAssignments" in r["type"] or "secrets" in r["type"] for r in rows)


def test_staging_shared_group_or_malformed_run_creates_nothing(tmp_path):
    for group, run in (("rg-textvideo-dev", RUN), (GROUP, "G123456789ab")):
        rows = predict(tmp_path, "a18-window-data.bicep", {"runId": run, "windowEndUtc": END, **TARGETS}, group)
        assert rows == []


def test_every_private_endpoint_targets_only_the_fresh_group(tmp_path):
    params = {"runId": RUN, "windowEndUtc": END, "storageAccountName": TARGETS["storageAccountName"],
              "registryName": TARGETS["registryName"], "keyVaultName": TARGETS["vaultName"]}
    rows = predict(tmp_path, "private-network.bicep", params)
    endpoints = [r for r in rows if r["type"] == "Microsoft.Network/privateEndpoints"]
    assert len(endpoints) == 5
    links = [e["properties"]["privateLinkServiceConnections"][0]["properties"] for e in endpoints]
    assert {x["groupIds"][0] for x in links} == {"blob", "table", "queue", "vault", "registry"}
    assert all(f"/resourceGroups/{GROUP}/" in x["privateLinkServiceId"] for x in links)
    assert not predict(tmp_path, "private-network.bicep", params, "rg-textvideo-dev")


def test_vault_canary_role_only_scopes_to_the_disposable_secret(tmp_path):
    params = {"runId": RUN, "vaultName": TARGETS["vaultName"],
              "assignmentName": "11111111-1111-4111-8111-111111111111"}
    rows = predict(tmp_path, "a18-vault-canary-access.bicep", params)
    grants = [r for r in rows if r["type"].endswith("/roleAssignments")]
    [grant] = grants
    assert f"/vaults/{TARGETS['vaultName']}/secrets/a18-proof-{RUN}/" in grant["id"]
    assert grant["properties"]["roleDefinitionId"].endswith("/4633458b-17de-408a-b874-0445c86b69e6")
    assert "id-textvideo-a18-vault-probe" in grant["properties"]["principalId"]
    assert not predict(tmp_path, "a18-vault-canary-access.bicep", params, "rg-textvideo-dev")


def test_signed_in_api_and_worker_roles_do_not_touch_historical_data(tmp_path):
    roles = ["apiTable", "apiQueueSend", "apiBlobRead", "apiAcrPull",
             "workerQueue", "workerBlob", "workerTable", "workerAcrPull"]
    from uuid import UUID
    names = {r: str(UUID(int=i)) for i, r in enumerate(roles, 1)}
    params = {"runId": RUN, "windowEndUtc": END, "registryName": TARGETS["registryName"],
              "storageAccountName": TARGETS["storageAccountName"], "assignmentNames": names}
    rows = predict(tmp_path, "roles-private.bicep", params)
    assert len(rows) == 8
    assert all(r["type"].endswith("/roleAssignments") and f"/resourceGroups/{GROUP}/" in r["id"] for r in rows)
    blob = [r for r in rows if "/containers/" in r["id"]]
    assert len(blob) == 2 and all(f"/containers/r4w-{RUN}/" in r["id"] for r in blob)
    acr = [r for r in rows if "/registries/" in r["id"]]
    assert len(acr) == 2
    for grant in acr:
        properties = grant["properties"]
        who = "api" if properties["description"].endswith("apiAcrPull") else "worker"
        assert properties["conditionVersion"] == "2.0"
        assert properties["roleDefinitionId"].endswith("/b93aa761-3e63-49ed-ac28-beffa264f7ac")
        assert f"v43/{RUN}/{who}" in properties["condition"]
        assert "content/write" not in properties["condition"]
    assert not predict(tmp_path, "roles-private.bicep", params, "rg-textvideo-dev")


def test_publisher_role_is_restricted_to_two_exact_destinations(tmp_path):
    params = {"runId": RUN, "registryName": TARGETS["registryName"],
              "publisherAssignmentName": "11111111-1111-4111-8111-111111111111"}
    rows = predict(tmp_path, "a18-publisher-access.bicep", params)
    assert len(rows) == 2
    [grant] = [r for r in rows if r["type"].endswith("/roleAssignments")]
    assert f"/registries/{TARGETS['registryName']}/" in grant["id"]
    properties = grant["properties"]
    assert properties["conditionVersion"] == "2.0"
    assert properties["roleDefinitionId"].endswith("/2a1e307c-b015-4ebd-883e-5b7698a07328")
    assert f"v43/{RUN}/api" in properties["condition"] and f"v43/{RUN}/worker" in properties["condition"]
    assert "content/delete" not in properties["condition"]
    assert not predict(tmp_path, "a18-publisher-access.bicep", params, "rg-textvideo-dev")
