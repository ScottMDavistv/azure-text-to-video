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
    assert len(resources(roles, "Microsoft.Authorization/roleAssignments")) == 5  # 3 loops + 2 AcrPull


def test_synthetic_queue_is_distinct_from_legacy_queue(roles):
    source = (INFRA / "roles-private.bicep").read_text()
    assert "param syntheticQueueName string = 'textvideo-synthetic'" in source
    assert "name: 'textvideo-jobs'" not in source and "= 'textvideo-jobs'" not in source


def test_dependency_map_lists_every_dependency_with_a_separate_check():
    assert "privatelink.azurecr.io" in DOC and "--sku Premium" in DOC
    assert "--sku Basic" not in DOC and "--sku <snapshot sku>" in DOC   # re-review R4-07
    for name in ("Blob", "Table", "Queue", "Key Vault", "ACR", "Entra", "Log Analytics", "Fal", "Studio SPA"):
        assert name in DOC, name
    assert "run separately for Table" in DOC and "Same three checks for Queue" in DOC
    assert "Which acceptance checks need live Azure approval" in DOC
    assert "Rollback" in DOC and "D29" in DOC


def test_environment_nsg_allows_only_the_owner_ip_on_443(network):
    nsg = [n for n in resources(network, "Microsoft.Network/networkSecurityGroups")
           if n["name"] == "nsg-textvideo-cae"][0]
    rules = json.dumps(nsg["properties"]["securityRules"])
    assert "ownerIpValid" in rules and "ownerIngressIp" in rules and "443" in rules
    assert "Internet" not in rules


def test_api_only_reads_blobs():
    source = (INFRA / "roles-private.bicep").read_text()
    assert "{ who: 'api', role: blobDataReader, scope: 'blob'" in source
    assert "{ who: 'api', role: blobDataContributor" not in source


def test_doc_lists_clients_cut_off_by_public_access_off_and_rollback_order():
    assert "Clients that \"public access off\" would cut off" in DOC
    assert "re-enable public access first" in DOC
    assert "r3-network-prechange.json" in DOC and "evidence-check" in DOC
    assert "VITE_VIDEO_API_ORIGIN" in DOC


# --- ChatGPT verdict on r4-a18-network-85e0dc4f ---------------------------------

def _source(name):
    return (INFRA / name).read_text()


def test_owner_ip_uses_the_same_canonical_check_as_the_api():  # M5
    network, api = _source("private-network.bicep"), _source("backend-app.bicep")
    for line in ("var ownerIpIsV4Text = !contains(ownerIpForCheck, ':') && length(split(ownerIpForCheck, '.')) == 4",
                 "var ownerCidr = parseCidr(ownerIpIsV4Text ? '${ownerIpForCheck}/32' : '192.0.2.1/32')"):
        assert line in network and line in api
    assert "ownerCidr.network == ownerIngressIp && ownerCidr.cidr == 32" in network
    assert "@maxLength(15)\nparam ownerIngressIp" in network


def test_environment_nsg_evaluated_rules_override_default_vnet_inbound(network):  # M5
    rules = {r["name"]: r["properties"] for r in network["variables"]["platformInboundRules"]}
    assert set(rules) == {"allow-azure-load-balancer", "allow-environment-internal",
                          "deny-other-vnet-inbound", "deny-all-other-inbound"}
    assert rules["allow-azure-load-balancer"]["sourceAddressPrefix"] == "AzureLoadBalancer"
    assert rules["deny-other-vnet-inbound"]["access"] == "Deny"
    assert rules["deny-other-vnet-inbound"]["sourceAddressPrefix"] == "VirtualNetwork"
    # Every explicit rule outranks the default AllowVnetInBound (65000).
    assert all(r["priority"] < 65000 for r in rules.values())
    allows = [r for r in rules.values() if r["access"] == "Allow"]
    assert all(r["sourceAddressPrefix"] in ("AzureLoadBalancer", "[parameters('environmentSubnetPrefix')]")
               for r in allows)


def test_window_end_is_required_and_tagged(network):  # M5 / D29
    param = network["parameters"]["windowEndUtc"]
    assert "defaultValue" not in param and param["minLength"] == 20
    assert "windowEndUtc" in json.dumps(network["variables"]["tags"])


def test_template_reports_exact_created_and_protected_ids(network):  # H2 / H3
    outputs = network["outputs"]
    for name in ("createdResourceIds", "createdPrivateEndpointIds", "createdPrivateDnsZoneIds",
                 "protectedResourceIds", "ownerIngressRuleDeployed"):
        assert name in outputs, name
    protected = json.dumps(outputs["protectedResourceIds"])
    created = json.dumps(outputs["createdResourceIds"])
    for existing in ("storageAccounts", "vaults", "registries"):
        assert existing in protected and existing not in created


def test_api_pull_is_granted_at_registry_scope():  # M4
    source = _source("roles-private.bicep")
    assert "resource apiPull" in source and "principalId: apiIdentity.properties.principalId" in source
    assert source.count("scope: registry") == 2


def test_acr_public_access_is_inventoried_disabled_and_restored():  # H1
    for text in ("networkRuleBypassOptions", "anonymousPullEnabled", "dataEndpointEnabled",
                 "az acr update -g rg-textvideo-dev -n acrtextvideo1794671698 "
                 "--public-network-enabled false --allow-trusted-services false",
                 "restoring exactly the values in `r3-network-prechange.json`"):
        assert text in DOC, text
    step6 = DOC.split("6. **Public access off")[1].split("7. **Rollback proof")[0]
    # Outside denial is proven only after the switch, for every dependency.
    assert step6.index("--public-network-access Disabled") < step6.index("outside is denied")
    assert "Blob, Table, Queue, Vault, ACR" in step6


def test_cutover_uses_distinct_ids_closes_ingress_and_drains():  # H2
    assert "ca-textvideo-api-priv" in DOC and "caj-textvideo-synthetic-priv" in DOC
    assert "Nothing is moved by a same-name redeploy" in DOC
    assert "environmentName=cae-textvideo-dev" not in DOC
    assert "az containerapp ingress disable" in DOC
    assert "Scaling to zero does not close ingress" in DOC
    assert "az containerapp job execution list" in DOC
    assert "r4-a18-resource-ids.json" in DOC and "Hold every deletion" in DOC


def test_evidence_reader_survives_cleanup():  # H3
    section = DOC.split("## 6. Evidence")[1].split("## 7.")[0]
    assert "owner-run `evidence-check` script on Scott's PC" in section
    assert "After window teardown" in section and "full download, byte count and hash" in section
    assert "Restoring an ACL is not proof" in section
    assert "protectedResourceIds" in section


def test_one_capped_cost_estimate_and_hard_window_end():  # M5
    section = DOC.split("## 7.")[1].split("## 8.")[0]
    assert "$6.50 for a one-day window, all in" in section and "**≤ $6.50**" in section
    assert "$2–3" not in DOC and "$65–70" not in DOC
    assert "windowEndUtc" in section and "at most 24 hours" in section
    assert "Shutdown is verified" in section


def test_dependency_map_names_caller_route_and_operation_per_dependency():  # M4
    header = [l for l in DOC.splitlines() if l.startswith("| # | Dependency")][0]
    for column in ("Caller", "DNS name and route", "Data operation", "Role needed"):
        assert column in header
    assert "owner-entered" in DOC and "--include-inherited --include-groups" in DOC
    assert "The A20.2 collect job runs in the **old** environment" in DOC



# --- ChatGPT re-review R4-01, R4-07, R4-08, R4-10 -----------------------------

def test_preexisting_dns_zones_are_never_declared_or_reported_as_created(network):  # R4-01
    zones = [r for r in network["resources"].values() if r["type"] == "Microsoft.Network/privateDnsZones"] \
        if isinstance(network["resources"], dict) else \
        [r for r in network["resources"] if r["type"] == "Microsoft.Network/privateDnsZones"]
    assert zones and all("preexistingDnsZones" in zone.get("condition", "") for zone in zones)
    created = json.dumps(network["outputs"]["createdPrivateDnsZoneIds"])
    assert "preexistingDnsZones" in created
    assert "preexistingDnsZoneIds" in network["outputs"] and "createdDnsZoneLinkIds" in network["outputs"]


def test_starting_snapshot_precedes_every_change_and_drives_restores():  # R4-07
    step0 = DOC.split("0. **Starting snapshot")[1].split("1. **A18.3 preview")[0]
    assert "before the ACR SKU upgrade or any other change" in step0
    assert "a18_teardown_manifest.py" in step0 and "three disjoint allowlists" in step0
    step6 = DOC.split("6. **Public access off")[1].split("7. **Rollback proof")[0]
    assert "**Changed**" in step6 and "**Left intact**" in step6
    assert "the same identity and the same operation" in step6


def test_rollback_is_proven_in_window_and_evidence_manifest_is_pinned():  # Q3, R4-08
    assert "Retirement stays held until this passes" in DOC
    assert "9143bb2da8911743cbf3aefec3bc6cc7c56317b7268f72555567badd18ff4e3e" in DOC
    assert "No identity in the new environment is granted any role on `r3-evidence`" in DOC
    assert "Until that script exists and is reviewed, no window opens" in DOC


def test_role_template_pins_targets_and_identities():  # R4-10
    source = (INFRA / "roles-private.bicep").read_text()
    for line in ("@allowed(['sttextvideo1794671698'])", "@allowed(['videos'])", "@allowed(['VideoJobs'])",
                 "@allowed(['id-textvideo-api-dev'])", "@allowed(['id-textvideo-synthetic-worker'])",
                 "@allowed(['acrtextvideo1794671698'])"):
        assert line in source, line
    assert "oneclip-pilot" not in source.replace("never the pilot container", "")


def test_evaluated_preexisting_zone_is_referenced_not_created():  # R4-01, bicep snapshot
    import shutil
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        work = pathlib.Path(directory)
        shutil.copy(INFRA / "private-network.bicep", work / "private-network.bicep")
        (work / "case.bicepparam").write_text(
            "using 'private-network.bicep'\n"
            "param windowEndUtc = '2026-12-03T23:00:00Z'\n"
            "param ownerIngressIp = '203.0.113.7'\n"
            "param preexistingDnsZones = ['privatelink.vaultcore.azure.net']\n")
        subprocess.run(["bicep", "snapshot", str(work / "case.bicepparam"), "--mode", "overwrite",
                        "--subscription-id", "00000000-0000-0000-0000-000000000000",
                        "--resource-group", "rg-textvideo-dev", "--location", "eastus"],
                       check=True, capture_output=True, text=True, timeout=120)
        snap = json.loads((work / "case.snapshot.json").read_text())
    zones = [r["name"] for r in snap["predictedResources"] if r["type"] == "Microsoft.Network/privateDnsZones"]
    links = [r["name"] for r in snap["predictedResources"]
             if r["type"] == "Microsoft.Network/privateDnsZones/virtualNetworkLinks"]
    # The storage zone names use environment().suffixes, which only a real
    # deployment resolves; the literal vault zone exercises the same rule.
    assert "privatelink.vaultcore.azure.net" not in zones and len(zones) == 4
    assert "privatelink.vaultcore.azure.net/link-vnet-textvideo-dev" in links and len(links) == 5
    # Snapshot does not always return outputs; the output expression is checked
    # on the compiled template (test_preexisting_dns_zones_are_never_declared...).
    created = (snap.get("outputs") or {}).get("createdPrivateDnsZoneIds")
    if created is not None:
        created = created["value"] if isinstance(created, dict) else created
        assert not any("privatelink.vaultcore.azure.net" in str(x) for x in created)


def test_zone_groups_wait_for_zones_and_links(network):  # pre-review M-1
    resources = network["resources"].values() if isinstance(network["resources"], dict) else network["resources"]
    [groups] = [r for r in resources if r["type"].endswith("privateDnsZoneGroups")]
    depends = json.dumps(groups.get("dependsOn", []))
    assert "zones" in depends and "zoneLinks" in depends


def test_rollback_proof_restores_public_access_first():  # pre-review M-2
    step7 = DOC.split("7. **Rollback proof")[1].split("8. **A18.7 retirement")[0]
    assert step7.index("restore public access") < step7.index("re-open the old API")
    assert "turn public access off again" in step7
    assert "First record the current state" not in DOC and "ACR reads back as Basic" not in DOC
