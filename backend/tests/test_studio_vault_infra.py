"""Offline template controls. Compilation never opens an Azure session."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2] / "infra"
VAULT = "studio-fal-vault.bicep"
ACCESS = "studio-fal-vault-access.bicep"
AUDIT = "studio-fal-vault-audit.bicep"


def test_vault_is_standalone_private_rbac_and_outside_dev_teardown():
    text = (ROOT / VAULT).read_text()
    assert VAULT not in (ROOT / "main.bicep").read_text()
    assert "if (targetOk)" in text
    assert "toLower(resourceGroup().id) != toLower(routineDevResourceGroupId)" in text
    for setting in ("enableRbacAuthorization: true", "enableSoftDelete: true",
                    "enablePurgeProtection: true", "publicNetworkAccess: 'Disabled'",
                    "bypass: 'None'", "defaultAction: 'Deny'", "accessPolicies: []"):
        assert setting in text
    assert "Microsoft.Authorization/roleAssignments" not in text
    assert "Microsoft.KeyVault/vaults/secrets" not in text


def test_access_is_standalone_and_assigns_named_secrets_only():
    text = (ROOT / ACCESS).read_text()
    assert ACCESS not in (ROOT / "main.bicep").read_text()
    assert "scope: falSecrets[i]" in text and "scope: vault" not in text
    assert "'fal-render'\n  'fal-billing-read'\n  'fal-requests-read'" in text
    assert "renderPrincipalId\n  settlementPrincipalId\n  settlementPrincipalId" in text
    assert "toLower(renderPrincipalId) != toLower(settlementPrincipalId)" in text
    assert "toLower(vault.id) == toLower(approvedVaultResourceId)" in text
    assert "if (configurationAccepted)" in text
    assert "4633458b-17de-408a-b874-0445c86b69e6" in text
    assert "'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing" in text


@pytest.mark.parametrize("name, resource_type", [
    (VAULT, "Microsoft.KeyVault/vaults"),
    (ACCESS, "Microsoft.Authorization/roleAssignments"),
    (AUDIT, "Microsoft.Insights/diagnosticSettings"),
])
def test_compiles_as_one_resource_definition_without_secret_values(name, resource_type):
    bicep = shutil.which("bicep")
    if not bicep:
        pytest.skip("Bicep CLI unavailable")
    result = subprocess.run([bicep, "build", str(ROOT / name), "--stdout"],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    doc = json.loads(result.stdout)
    assert [r["type"] for r in doc["resources"]] == [resource_type]
    assert all(p["type"] != "securestring" for p in doc["parameters"].values())
