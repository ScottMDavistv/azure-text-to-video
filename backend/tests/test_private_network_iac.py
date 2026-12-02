"""R4 A18: offline checks that the private-network templates match the dependency map.

Compiles the Bicep with the real CLI. Nothing here contacts Azure.
"""
import json
import pathlib
import re
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
INFRA = ROOT / "infra"
DOC = (ROOT / "docs" / "release-4-private-network.md").read_text()

pytestmark = pytest.mark.skipif(not shutil.which("bicep"), reason="bicep CLI unavailable")


def compiled(name):
    out = subprocess.run(["bicep", "build", str(INFRA / name), "--stdout"], check=True,
                         capture_output=True, text=True, timeout=120).stdout
    return json.loads(out)


def resources(template, kind):
    found = template["resources"]
    if isinstance(found, dict):  # languageVersion 2.0 symbolic names
        found = list(found.values())
    return [r for r in found if r["type"] == kind]


@pytest.fixture(scope="module")
def network():
    return compiled("private-network.bicep")


@pytest.fixture(scope="module")
def roles():
    return compiled("roles-private.bicep")


def test_one_private_endpoint_and_zone_per_dependency(network):
    source = (INFRA / "private-network.bicep").read_text()
    for group, zone in [("blob", "privatelink.blob."), ("table", "privatelink.table."),
                        ("queue", "privatelink.queue."), ("vault", "privatelink.vaultcore.azure.net"),
                        ("registry", "privatelink.azurecr.io")]:
        assert f"groupId: '{group}'" in source
        assert zone in source
    assert len(resources(network, "Microsoft.Network/privateEndpoints")) == 1  # one copy loop
    assert "privateDnsZoneGroups" in json.dumps(network)
    assert "virtualNetworkLinks" in json.dumps(network)


def test_new_environment_is_vnet_integrated_workload_profiles(network):
    env = resources(network, "Microsoft.App/managedEnvironments")
    assert len(env) == 1
    props = env[0]["properties"]
    assert "vnetConfiguration" in props and props["vnetConfiguration"]["internal"] is False
    assert props["workloadProfiles"][0]["workloadProfileType"] == "Consumption"
    assert "cae-textvideo-priv" in json.dumps(network["parameters"])


def test_template_never_redeclares_existing_storage_vault_or_environment(network):
    for kind in ("Microsoft.Storage/storageAccounts", "Microsoft.KeyVault/vaults",
                 "Microsoft.OperationalInsights/workspaces", "Microsoft.ContainerRegistry/registries"):
        for resource in resources(network, kind):
            assert resource.get("existing") is True, kind
    text = json.dumps(network)
    assert "cae-textvideo-dev" not in text
    assert "publicNetworkAccess" not in text  # switched by the reversible owner step only


def test_subnets_have_nsgs_nat_and_delegation(network):
    vnet = resources(network, "Microsoft.Network/virtualNetworks")[0]
    subnets = {s["name"]: s["properties"] for s in vnet["properties"]["subnets"]}
    assert set(subnets) == {"snet-cae", "snet-pe"}
    assert subnets["snet-cae"]["delegations"][0]["properties"]["serviceName"] == "Microsoft.App/environments"
    assert "natGateway" in subnets["snet-cae"] and "networkSecurityGroup" in subnets["snet-cae"]
    assert "networkSecurityGroup" in subnets["snet-pe"]
    nsgs = resources(network, "Microsoft.Network/networkSecurityGroups")
    pe_rules = [r for n in nsgs if n["name"] == "nsg-textvideo-pe" for r in n["properties"]["securityRules"]]
    assert any(r["properties"]["access"] == "Deny" and r["properties"]["sourceAddressPrefix"] == "*"
               for r in pe_rules)


def test_roles_are_scoped_to_one_container_table_or_queue(roles):
    source = (INFRA / "roles-private.bicep").read_text()
    scopes = re.findall(r"^\s+scope: (\w+)$", source, re.M)
    assert set(scopes) == {"videoContainer", "jobsTable", "syntheticQueue", "registry"}
    for broad in ("scope: storage\n", "scope: resourceGroup()", "scope: vault", "scope: subscription()"):
        assert broad not in source
    # Only data-plane roles plus AcrPull; never Owner/Contributor/Key Vault roles.
    allowed = {"ba92f5b4-2d11-453d-a403-e96b0029c9fe", "2a2b9908-6ea1-4ae2-8e65-a410df84e7d1",
               "0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3",
               "c6a89b2d-59bc-44d0-9896-0f6e12d7b80a", "974c5e8b-45b9-4653-ba55-5f855dd0fb88",
               "7f951dda-4ed3-4680-a7ca-43fe172d538d"}
    assert set(re.findall(r"'([0-9a-f-]{36})'", source)) == allowed
    assert len(resources(roles, "Microsoft.Authorization/roleAssignments")) == 4  # 3 loops + AcrPull


def test_synthetic_queue_is_distinct_from_legacy_queue(roles):
    source = (INFRA / "roles-private.bicep").read_text()
    assert "param syntheticQueueName string = 'textvideo-synthetic'" in source
    assert "name: 'textvideo-jobs'" not in source and "= 'textvideo-jobs'" not in source


def test_dependency_map_lists_every_dependency_with_a_separate_check():
    assert "privatelink.azurecr.io" in DOC and "--sku Premium" in DOC and "--sku Basic" in DOC
    for name in ("Blob", "Table", "Queue", "Key Vault", "ACR", "Entra", "Log Analytics", "Fal", "Studio SPA"):
        assert name in DOC, name
    assert "run separately for Table" in DOC and "Same three checks for Queue" in DOC
    assert "Which acceptance checks need live Azure approval" in DOC
    assert "Rollback" in DOC and "D29" in DOC


def test_environment_nsg_allows_only_the_owner_ip_on_443(network):
    nsg = [n for n in resources(network, "Microsoft.Network/networkSecurityGroups")
           if n["name"] == "nsg-textvideo-cae"][0]
    rules = json.dumps(nsg["properties"]["securityRules"])
    assert "ownerIngressIp" in rules and "443" in rules and "'Allow'" in rules
    assert "Internet" not in rules and "'*'" not in rules.split("sourceAddressPrefix")[1][:40]


def test_api_only_reads_blobs():
    source = (INFRA / "roles-private.bicep").read_text()
    assert "{ who: 'api', role: blobDataReader, scope: 'blob'" in source
    assert "{ who: 'api', role: blobDataContributor" not in source


def test_doc_lists_clients_cut_off_by_public_access_off_and_rollback_order():
    assert "Clients that \"public access off\" would cut off" in DOC
    assert "re-enable public access first" in DOC
    assert "r3-network-prechange.json" in DOC and "evidence-check" in DOC
    assert "VITE_VIDEO_API_ORIGIN" in DOC
