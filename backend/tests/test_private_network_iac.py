"""R4 A18 rebuild (D44): offline checks that the templates, the plan tool and the runbook agree.

Compiles the Bicep and predicts resources with the real CLI (`bicep build`,
`bicep snapshot`). Nothing here contacts Azure.
"""
import importlib.util
import json
import pathlib
import re
import shutil
import subprocess
import tempfile

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
INFRA = ROOT / "infra"
DOC = (ROOT / "docs" / "release-4-private-network.md").read_text()
spec = importlib.util.spec_from_file_location("a18_manifest", ROOT / "scripts" / "a18_teardown_manifest.py")
manifest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manifest)

pytestmark = pytest.mark.skipif(not shutil.which("bicep"), reason="bicep CLI unavailable")
SUB = "11111111-2222-3333-4444-555555555555"
END = "2026-12-04T23:00:00Z"


def compiled(name):
    out = subprocess.run(["bicep", "build", str(INFRA / name), "--stdout"], check=True,
                         capture_output=True, text=True, timeout=120).stdout
    return json.loads(out)


def resources(template, kind):
    found = template["resources"]
    if isinstance(found, dict):  # languageVersion 2.0 symbolic names
        found = list(found.values())
    return [r for r in found if r["type"] == kind]


def snapshot(name, group, params):
    with tempfile.TemporaryDirectory() as directory:
        work = pathlib.Path(directory)
        shutil.copy(INFRA / name, work / name)
        (work / "case.bicepparam").write_text(f"using '{name}'\n" + "".join(
            f"param {k} = {json.dumps(v).replace(chr(34), chr(39))}\n" for k, v in params.items()))
        subprocess.run(["bicep", "snapshot", str(work / "case.bicepparam"), "--mode", "overwrite",
                        "--subscription-id", SUB, "--resource-group", group, "--location", "eastus"],
                       check=True, capture_output=True, text=True, timeout=120)
        return json.loads((work / "case.snapshot.json").read_text())


@pytest.fixture(scope="module")
def network():
    return compiled("private-network.bicep")


@pytest.fixture(scope="module")
def roles():
    return compiled("roles-private.bicep")


@pytest.fixture(scope="module")
def plan():
    return manifest.build_plan(SUB, END)


def _source(name):
    return (INFRA / name).read_text()


# ---------------------------------------------------------------- template <-> plan (R4-01)
def test_snapshot_of_network_template_equals_the_planned_creates(plan):
    snap = snapshot("private-network.bicep", "rg-textvideo-r4-window",
                    {"windowEndUtc": END, "ownerIngressIp": "203.0.113.7"})
    predicted = {r["id"].lower() for r in snap["predictedResources"]}
    assert predicted == {x.lower() for x in plan["whatIfNetworkCreates"]}
    window = f"/subscriptions/{SUB}/resourcegroups/rg-textvideo-r4-window/"
    assert all(rid.startswith(window) for rid in predicted)  # nothing outside the window group


def test_snapshot_of_roles_template_equals_the_planned_outside_creates(plan):
    snap = snapshot("roles-private.bicep", "rg-textvideo-dev",
                    {"windowEndUtc": END, "assignmentNames": plan["assignmentNames"]})
    predicted = {r["id"].lower() for r in snap["predictedResources"]}
    planned = {plan["outsideCreates"]["syntheticQueue"].lower()} | \
        {g["id"].lower() for g in plan["outsideCreates"]["grants"].values()}
    assert predicted == planned
    by_id = {r["id"].lower(): r for r in snap["predictedResources"]}
    for grant in plan["outsideCreates"]["grants"].values():
        props = by_id[grant["id"].lower()]["properties"]
        assert props["roleDefinitionId"].endswith(grant["roleDefinition"])
        assert "condition" not in props


def test_every_created_resource_carries_the_window_tags(network):
    tagged = [r for r in (network["resources"].values() if isinstance(network["resources"], dict)
                          else network["resources"])
              if not r.get("existing") and r["type"] not in (
                  "Microsoft.Network/privateEndpoints/privateDnsZoneGroups",)]
    assert tagged and all(r.get("tags") == "[variables('tags')]" for r in tagged), \
        [r["type"] for r in tagged if r.get("tags") != "[variables('tags')]"]
    assert network["variables"]["tags"]["release"] == "r4-a18"


def test_endpoint_nics_and_platform_group_have_fixed_names(network):
    [pe] = resources(network, "Microsoft.Network/privateEndpoints")
    assert pe["properties"]["customNetworkInterfaceName"] == "[format('nic-pe-textvideo-{0}', lambdaVariables('item').name)]" \
        or "nic-pe-textvideo-" in json.dumps(pe["properties"]["customNetworkInterfaceName"])
    [env] = resources(network, "Microsoft.App/managedEnvironments")
    assert "environmentInfrastructureGroup" in json.dumps(env["properties"]["infrastructureResourceGroup"])
    assert network["variables"]["names"]["environmentInfrastructureGroup"] == manifest.PLATFORM_GROUP


# ---------------------------------------------------------------- pins (R4-10)
def test_network_template_pins_every_existing_target(network):
    params = network["parameters"]
    for name, value in (("storageAccountName", "sttextvideo1794671698"), ("keyVaultName", "kv-textvideo-1794671698"),
                        ("registryName", "acrtextvideo1794671698"), ("logAnalyticsName", "log-textvideo-dev"),
                        ("sharedResourceGroupName", "rg-textvideo-dev"), ("location", "eastus")):
        assert params[name]["allowedValues"] == [value], name
    for kind in ("Microsoft.Storage/storageAccounts", "Microsoft.KeyVault/vaults",
                 "Microsoft.OperationalInsights/workspaces", "Microsoft.ContainerRegistry/registries"):
        # Cross-group `existing` references compile to resourceId() only: never deployed.
        assert all(r.get("existing") for r in resources(network, kind)), kind
    source = _source("private-network.bicep")
    assert source.count("scope: resourceGroup(sharedResourceGroupName)") == 4
    assert "privateEndpointTargets" in network["outputs"]


def test_role_template_pins_targets_and_window_identities(roles):
    params = roles["parameters"]
    for name, value in (("storageAccountName", "sttextvideo1794671698"), ("videoContainerName", "videos"),
                        ("jobsTableName", "VideoJobs"), ("syntheticQueueName", "textvideo-synthetic"),
                        ("registryName", "acrtextvideo1794671698"),
                        ("windowResourceGroupName", "rg-textvideo-r4-window"),
                        ("apiIdentityName", "id-textvideo-api-win"),
                        ("workerIdentityName", "id-textvideo-synthetic-worker")):
        assert params[name]["allowedValues"] == [value], name
    source = _source("roles-private.bicep")
    assert "id-textvideo-api-dev'" not in source  # the rollback target's identity gets nothing new
    assert "oneclip-pilot" not in source and "r3-evidence" not in source


# ---------------------------------------------------------------- least privilege
def test_roles_are_scoped_to_one_container_table_queue_or_registry(roles):
    source = _source("roles-private.bicep")
    scopes = re.findall(r"^\s+scope: (\w+)$", source, re.M)
    assert set(scopes) == {"videoContainer", "jobsTable", "syntheticQueue", "registry"}
    for broad in ("scope: storage\n", "scope: resourceGroup()", "scope: vault", "scope: subscription()"):
        assert broad not in source
    allowed = {manifest.BLOB_CONTRIBUTOR, manifest.BLOB_READER, manifest.TABLE_CONTRIBUTOR,
               manifest.QUEUE_SENDER, manifest.QUEUE_CONTRIBUTOR, manifest.ACR_PULL}
    assert set(re.findall(r"'([0-9a-f]{8}-[0-9a-f-]{27})'", source)) == allowed
    assert len(resources(roles, "Microsoft.Authorization/roleAssignments")) == 5  # 3 loops + 2 AcrPull


def test_api_only_reads_blobs_and_nobody_gets_a_vault_role():
    source = _source("roles-private.bicep")
    assert "{ who: 'api', role: blobDataReader, scope: 'blob', key: 'apiBlobRead' }" in source
    assert "{ who: 'api', role: blobDataContributor" not in source
    for role in ("4633458b-17de-408a-b874-0445c86b69e6", "00482a5a-887f-4fb3-b363-3b7fe8e74483"):
        assert role not in source  # Key Vault Secrets User / Administrator


def test_planned_grants_match_the_template_assignment_table(plan):
    source = _source("roles-private.bicep")
    for key, (who, role, scope) in manifest.ASSIGNMENTS.items():
        if scope != "registry":
            var = {manifest.TABLE_CONTRIBUTOR: "tableDataContributor", manifest.QUEUE_SENDER: "queueMessageSender",
                   manifest.BLOB_READER: "blobDataReader", manifest.QUEUE_CONTRIBUTOR: "queueDataContributor",
                   manifest.BLOB_CONTRIBUTOR: "blobDataContributor"}[role]
            assert f"{{ who: '{who}', role: {var}, scope: '{scope}', key: '{key}' }}" in source
        else:
            assert f"name: assignmentNames.{key}" in source


# ---------------------------------------------------------------- network shape
def test_new_environment_is_vnet_integrated_workload_profiles(network):
    [env] = resources(network, "Microsoft.App/managedEnvironments")
    props = env["properties"]
    assert props["vnetConfiguration"]["internal"] is False
    assert props["workloadProfiles"][0]["workloadProfileType"] == "Consumption"
    assert "cae-textvideo-dev" not in json.dumps(network)
    assert "publicNetworkAccess" not in json.dumps(network)  # switched by the reversible owner step only


def test_subnets_have_nsgs_nat_and_delegation(network):
    [vnet] = resources(network, "Microsoft.Network/virtualNetworks")
    subnets = {s["name"]: s["properties"] for s in vnet["properties"]["subnets"]}
    assert set(subnets) == {"snet-cae", "snet-pe"}
    assert subnets["snet-cae"]["delegations"][0]["properties"]["serviceName"] == "Microsoft.App/environments"
    assert "natGateway" in subnets["snet-cae"] and "networkSecurityGroup" in subnets["snet-pe"]


def test_zone_links_bind_only_this_vnet_and_never_auto_register(network):
    [links] = resources(network, "Microsoft.Network/privateDnsZones/virtualNetworkLinks")
    assert links["properties"]["registrationEnabled"] is False
    assert "vnet" in json.dumps(links["properties"]["virtualNetwork"])
    [zones] = resources(network, "Microsoft.Network/privateDnsZones")
    assert "condition" not in zones  # every zone is new, in the window group


def test_owner_ip_uses_the_same_canonical_check_as_the_api():  # M5
    network, api = _source("private-network.bicep"), _source("backend-app.bicep")
    for line in ("var ownerIpIsV4Text = !contains(ownerIpForCheck, ':') && length(split(ownerIpForCheck, '.')) == 4",
                 "var ownerCidr = parseCidr(ownerIpIsV4Text ? '${ownerIpForCheck}/32' : '192.0.2.1/32')"):
        assert line in network and line in api
    assert "ownerCidr.network == ownerIngressIp && ownerCidr.cidr == 32" in network


def test_environment_nsg_evaluated_rules_override_default_vnet_inbound(network):  # M5
    rules = {r["name"]: r["properties"] for r in network["variables"]["platformInboundRules"]}
    assert set(rules) == {"allow-azure-load-balancer", "allow-environment-internal",
                          "deny-other-vnet-inbound", "deny-all-other-inbound"}
    assert rules["deny-other-vnet-inbound"]["sourceAddressPrefix"] == "VirtualNetwork"
    assert all(r["priority"] < 65000 for r in rules.values())
    allows = [r for r in rules.values() if r["access"] == "Allow"]
    assert all(r["sourceAddressPrefix"] in ("AzureLoadBalancer", "[variables('environmentSubnetPrefix')]")
               for r in allows)


def test_window_end_is_required(network):  # D29
    param = network["parameters"]["windowEndUtc"]
    assert "defaultValue" not in param and param["minLength"] == 20 and param["maxLength"] == 20


# ---------------------------------------------------------------- runbook
def test_runbook_has_check_matrix_with_network_error_codes():
    section = DOC.split("## 3. Checks per dependency")[1].split("## 4.")[0]
    for row in ("| Blob |", "| Table |", "| Queue |", "| Key Vault |", "| ACR |"):
        assert row in section, row
    assert "AuthorizationFailure" in section and "AuthorizationPermissionMismatch" in section
    assert "ForbiddenByFirewall" in section and "is not allowed access" in section
    assert "same identity and the same command" in section
    assert "No in-path operation exists" in section and "Limitation (R4-07)" in section
    assert "verify-effective" in section and "Any extra entry is a HOLD" in section


def test_runbook_inventory_classes_cover_delete_and_protect():
    section = DOC.split("## 4. Delete / protect inventory")[1].split("## 5.")[0]
    for label in ("**A. Window-created, in the window group**", "**B. Window-created, outside the group**",
                  "**C. Platform-created**", "**D. Changed, then restored", "**E. Left intact",
                  "**F. Protected", "**G. Retirement"):
        assert label in section, label
    assert "**`r3-evidence`**" in section and "RoleAssignmentNotFound" in section
    assert "`dataEndpointEnabled`" in section.split("**E. Left intact")[1].split("**F.")[0]
    assert "dataEndpointEnabled" not in section.split("**D. Changed")[1].split("**E.")[0]


def test_runbook_teardown_order_matches_the_tool(plan):
    section = DOC.split("## 8. Rollback and teardown sequence")[1].split("## 9.")[0]
    points = [section.index(s) for s in ("Restore public access", "Delete the eight grants",
                                         "Delete the synthetic queue", "Delete `rg-textvideo-r4-window`",
                                         "Return ACR to the snapshot SKU", "`verify-gone`")]
    assert points == sorted(points)
    order = " ".join(plan["teardownOrder"])
    assert order.index("restore public access") < order.index("role assignments") < order.index("delete the window group")


def test_runbook_keeps_rollback_proof_evidence_pin_and_start_gate():
    assert "Retirement stays held until this passes" in DOC
    assert "9143bb2da8911743cbf3aefec3bc6cc7c56317b7268f72555567badd18ff4e3e" in DOC
    assert "no window opens until the A18 window runner" in DOC
    assert "R4-08 hard start gate" in DOC
    assert "--sku Basic" not in DOC and "This is an estimate, not a limit" in DOC


def test_runbook_names_single_writer_boundaries():
    section = DOC.split("## 10. Not in this branch")[1].split("## 11.")[0]
    assert "claude/r4-b7-owner-scripts" in section and "infra/backend-app.bicep" in section
    assert "already fits unchanged" in section
    assert "This branch does not edit those files" in section
