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
