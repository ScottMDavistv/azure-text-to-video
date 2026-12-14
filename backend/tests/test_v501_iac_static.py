"""Static checks of the Release 5.0.1 clean-subscription template. No Azure access."""

import json
from functools import reduce
from pathlib import Path
import shutil
import subprocess

import pytest

INFRA = Path(__file__).resolve().parents[2] / "infra"
SOURCE = INFRA / "v501-long-video-hosted.bicep"


@pytest.fixture(scope="module")
def arm(tmp_path_factory):
    if not shutil.which("bicep"):
        pytest.skip("bicep CLI not on PATH")
    out = subprocess.run(["bicep", "build", str(SOURCE), "--stdout"], capture_output=True, text=True, timeout=180)
    assert out.returncode == 0, out.stderr[-3000:]
    unexpected = [line for line in out.stderr.splitlines()
                  if "Warning" in line and "BCP318" not in line and "BCP422" not in line]
    assert not unexpected, unexpected   # Only conditional-resource nullability warnings remain.
    return json.loads(out.stdout)


def test_defaults_are_dark(arm):
    p = arm["parameters"]
    assert (p["intakePaused"]["defaultValue"], p["longVideoApiEnabled"]["defaultValue"],
            p["armedRole"]["defaultValue"]) == (True, False, "none")
    # No default: every deployment must name its ledger, so a redeploy can't switch it silently.
    assert "defaultValue" not in p["provider"]
    assert p["privateOperatorIngress"]["defaultValue"] is False
    assert p["approvedCents"]["defaultValue"] == 0 and p["notAfterUtc"]["defaultValue"] == ""


def test_jobs_never_retry_and_check_unless_armed(arm):
    jobs = arm["resources"]["jobs"]
    assert jobs["properties"]["configuration"]["replicaRetryLimit"] == 0
    assert jobs["properties"]["configuration"]["manualTriggerConfig"]["parallelism"] == 1
    assert jobs["properties"]["configuration"]["secrets"] == []
    args = json.dumps(jobs["properties"]["template"]["containers"][0]["args"])
    assert "'--run'" in args and "'--check'" in args and "parameters('armedRole')" in args


def test_storage_vault_registry_private(arm):
    r = arm["resources"]
    s = r["storage"]["properties"]
    assert (s["allowSharedKeyAccess"], s["allowBlobPublicAccess"], s["publicNetworkAccess"]) == (False, False, "Disabled")
    assert r["vault"]["properties"]["enableRbacAuthorization"] is True
    assert r["vault"]["properties"]["publicNetworkAccess"] == "Disabled"
    assert r["registry"]["properties"]["adminUserEnabled"] is False
    # Private unless a phase-1 push window names exactly one IP.
    assert r["registry"]["properties"]["publicNetworkAccess"] == "[if(variables('pushWindow'), 'Enabled', 'Disabled')]"
    assert r["cae"]["properties"]["vnetConfiguration"]["internal"] is True
    assert r["api"]["properties"]["configuration"]["ingress"]["external"] == "[parameters('privateOperatorIngress')]"
    assert r["storageLock"]["properties"]["level"] == "CanNotDelete"


def test_no_secret_values_no_vault_grants_and_api_has_no_provider_access():
    text = SOURCE.read_text()
    assert "4633458b-17de-408a-b874-0445c86b69e6" not in text   # Key Vault Secrets User applied separately.
    api = text[text.index("resource api 'Microsoft.App/containerApps"):text.index("func roleFlags")]
    for name in ("STUDIO_FAL_", "V50_LONG_VIDEO_PROVIDER", "PAID_SUBMIT", "FAL_KEY"):
        assert name not in api
    assert "secrets: []" in api and "listSecrets" not in text and "FAL_KEY" not in text


def test_blob_writers_role_is_group_bound_and_has_no_delete_or_container_management(arm):
    resources = arm["resources"]
    role = resources["blobObjectWriterRole"]
    assert role["type"] == "Microsoft.Authorization/roleDefinitions"
    assert role["condition"] == "[variables('inPlan')]"
    assert role["properties"]["type"] == "CustomRole"
    assert role["properties"]["assignableScopes"] == ["[resourceGroup().id]"]
    # The jobs check container privacy with Get Container Properties.
    container = "Microsoft.Storage/storageAccounts/blobServices/containers"
    assert role["properties"]["permissions"] == [{
        "actions": [f"{container}/read"],
        "notActions": [],
        "dataActions": [f"{container}/blobs/{op}" for op in ("read", "write", "add/action")],
        "notDataActions": [],
    }]
    assert "ba92f5b4-2d11-453d-a403-e96b0029c9fe" not in json.dumps(arm)
    refs = [key for key, res in resources.items()
            if res["type"] == "Microsoft.Authorization/roleAssignments"
            and "roleDefinitions" in res["properties"]["roleDefinitionId"]
            and "v501-long-video-blob-object-writer" in res["properties"]["roleDefinitionId"]]
    assert refs == ["blobWriters"]


def test_blob_writers_are_path_conditioned_in_private_container(arm):
    resources = arm["resources"]
    assignment = resources["blobWriters"]
    assert assignment["scope"] == resources["apiBlobRead"]["scope"] == (
        "[resourceId('Microsoft.Storage/storageAccounts/blobServices/containers',"
        " variables('storageName'), 'default', variables('containerName'))]"
    )
    assert "blobObjectWriterRole" in assignment["dependsOn"]
    w = assignment["properties"]
    assert w["principalType"] == "ServicePrincipal" and w["conditionVersion"] == "2.0"
    v = arm["variables"]
    assert "/write" in v["noWrite"] and "/add/action" in v["noWrite"]
    assert "variables('noWrite')" in w["condition"] and "StringLike" in w["condition"]
    assert v["writers"] == [
        {"index": 1, "name": "worker", "path": "long-videos/*/shots/*"},
        {"index": 3, "name": "assembly", "path": "long-videos/*/final.mp4"},
    ]


def test_two_phase_deploy_and_grants_before_runtime(arm):
    p = arm["parameters"]
    assert (p["deployRuntime"]["defaultValue"], p["registryPushIp"]["defaultValue"]) == (False, "")
    text = SOURCE.read_text()
    assert "var phaseOk = deployRuntime ? (imagesPinned && !pushWindow) : (armedRole == 'none' && !longVideoApiEnabled)" in text
    expected = {"api": {"pull", "jobsGrant", "apiBlobRead"},
                "jobs": {"pull", "jobsGrant", "sourceWrite", "sourceRead", "blobWriters"}}
    for name, needs in expected.items():
        assert needs <= set(arm["resources"][name].get("dependsOn", [])), name
    assert "if (runtime)" in text.split("resource cae")[1].split("\n")[0]


def test_push_ip_and_drain_switch_are_guarded():
    text = SOURCE.read_text()
    assert "var inPlan = scoped && phaseOk && armOk && pushIpOk && drainOk && operatorOk" in text
    assert "!contains(v, '/')" in text      # no CIDR, so never 0.0.0.0/0
    assert "drainWorker && j.name == 'worker'" in text
    assert "roleFlags(drainWorker ? 'worker' : armedRole, j.name)" in text
    drain = text.split("var drainOk =")[1].split("\n")[0]
    assert "armedRole == 'none'" in drain and "deployRuntime" in drain


def test_scope_binds_resource_group_id_and_tenant_not_a_name(arm):
    text = SOURCE.read_text()
    assert "expectedResourceGroup " not in text and "resourceGroup().name" not in text
    assert ("var scoped = toLower(resourceGroup().id) == toLower(expectedResourceGroupId) && "
            "tenant().tenantId == expectedTenantId && subscription().tenantId == expectedTenantId && entraTenantId == expectedTenantId") in text


def test_outputs_never_claim_live_state(arm):
    outputs = arm["outputs"]
    assert "intakeClosed" not in outputs and "guardPassed" in outputs
    assert {"requestedArmedRole", "requestedPaidSubmit", "requestedIntakePaused"} <= set(outputs)


def test_api_access_log_off_and_mode_specific_tables(arm):
    api = arm["resources"]["api"]["properties"]["template"]["containers"][0]
    assert api["command"] == ["uvicorn"] and "--no-access-log" in api["args"]
    v = arm["variables"]
    assert "parameters('provider')" in json.dumps(v["modeTag"])
    assert "variables('modeTag')" in json.dumps(v["jobsTable"]) and "variables('modeTag')" in json.dumps(v["sourceTable"])


def test_dev_operator_has_no_hosted_token_relay(arm):
    r = arm["resources"]
    assert {k for k, v in r.items() if v.get("type") == "Microsoft.App/jobs"} == {"jobs"}
    assert r["api"]["properties"]["configuration"]["secrets"] == []
    assert r["jobs"]["properties"]["configuration"]["secrets"] == []
    text = SOURCE.read_text()
    for marker in ("clientJob", "setupJob", "secretRef", "LV_OWNER_TOKEN", "LV_ADMIN_TOKEN", "setupTable"):
        assert marker not in text
    assert arm["parameters"]["privateOperatorIngress"]["defaultValue"] is False
    assert "var operatorOk = !privateOperatorIngress || (deployRuntime && provider == 'synthetic')" in text


def test_operator_dns_is_private_synthetic_only_and_uses_environment_readback(arm):
    resources = arm["resources"]
    dns = resources["operatorDns"]
    assert dns["condition"] == "[variables('operatorDnsEnabled')]"
    assert arm["variables"]["operatorDnsEnabled"] == "[and(variables('runtime'), parameters('privateOperatorIngress'))]"
    assert set(dns["dependsOn"]) == {"cae", "vnet"}
    assert "variables('inPlan')" in arm["variables"]["runtime"] and "variables('operatorOk')" in arm["variables"]["inPlan"]
    assert "synthetic" in arm["variables"]["operatorOk"]
    props = dns["properties"]
    params = props["parameters"]
    for parameter, field in (("zoneName", "defaultDomain"), ("privateIp", "staticIp")):
        assert params[parameter] == (
            f"[if(variables('operatorDnsEnabled'), createObject('value', reference('cae').{field}),"
            " createObject('value', ''))]"
        )
    assert params["operatorVnetId"]["value"] == (
        "[resourceId('Microsoft.Network/virtualNetworks', format('vnet-lv-{0}', parameters('runId')))]"
    )
    items = {item["type"]: item for item in props["template"]["resources"]}
    zone = "Microsoft.Network/privateDnsZones"
    assert set(items) == {zone, f"{zone}/A", f"{zone}/virtualNetworkLinks"}
    assert items[zone]["name"] == "[parameters('zoneName')]"
    assert items[f"{zone}/A"]["name"].endswith(", '*')]")
    assert items[f"{zone}/A"]["properties"]["aRecords"] == [{"ipv4Address": "[parameters('privateIp')]"}]
    assert items[f"{zone}/virtualNetworkLinks"]["properties"] == {
        "registrationEnabled": False, "virtualNetwork": {"id": "[parameters('operatorVnetId')]"},
    }


def test_browser_cors_only_on_opted_in_private_synthetic_runtime(arm):
    assert arm["parameters"]["privateOperatorBrowserCors"]["defaultValue"] is False
    variables = arm["variables"]
    assert variables["browserCorsEnabled"] == (
        "[and(and(variables('operatorDnsEnabled'), equals(parameters('provider'), 'synthetic')),"
        " parameters('privateOperatorBrowserCors'))]"
    )
    api = arm["resources"]["api"]
    assert api["condition"] == "[variables('runtime')]"
    ingress = api["properties"]["configuration"]["ingress"]
    assert ingress["corsPolicy"] == "[if(variables('browserCorsEnabled'), variables('browserCorsPolicy'), null())]"
    assert ingress["external"] == "[parameters('privateOperatorIngress')]"
    assert ingress["allowInsecure"] is False
    assert arm["resources"]["cae"]["properties"]["vnetConfiguration"]["internal"] is True


def test_browser_cors_allows_only_required_origin_methods_and_headers(arm):
    assert arm["variables"]["browserCorsPolicy"] == {
        "allowedOrigins": ["http://localhost:5173"],
        "allowedMethods": ["GET", "POST"],
        "allowedHeaders": ["Authorization", "Content-Type", "Range", "If-Range"],
        "exposeHeaders": ["Accept-Ranges", "Content-Range", "ETag"],
        "allowCredentials": False,
        "maxAge": 0,
    }


def test_single_approver_is_dark_and_only_exact_dev_api_gets_settings(arm):
    assert arm["parameters"]["devSingleApproverEnrollment"]["defaultValue"] is False
    assert arm["parameters"]["devEnrollmentNotAfterUtc"]["defaultValue"] == ""
    v = arm["variables"]
    expression = v["devEnrollmentEnabled"]
    terms = (
        "variables('browserCorsEnabled')", "parameters('deployRuntime')",
        "equals(parameters('provider'), 'synthetic')", "parameters('devSingleApproverEnrollment')",
        "parameters('longVideoApiEnabled')", "not(variables('effectiveIntakePaused'))",
        "equals(parameters('armedRole'), 'none')", "not(parameters('drainWorker'))",
        "equals(subscription().subscriptionId, '9cc39db6-29da-4971-9b3c-4e1a4feb83dc')",
        "equals(tenant().tenantId, '773e9051-c546-4b75-9432-90f4f8242660')",
        "equals(parameters('apiClientId'), 'a5a09b74-aead-455f-9de7-9b844c8a8465')",
        "equals(length(parameters('devEnrollmentNotAfterUtc')), 20)",
        "endsWith(parameters('devEnrollmentNotAfterUtc'), 'Z')",
    )
    assert expression == "[" + reduce(lambda left, right: f"and({left}, {right})", terms) + "]"
    # Release 5.2: the intake hard stop also keeps Dev enrollment dark.
    assert v["effectiveIntakePaused"] == "[or(parameters('intakePaused'), parameters('intakeHardStop'))]"
    env = v["devEnrollmentEnv"]
    assert env.startswith("[if(variables('devEnrollmentEnabled'),") and env.endswith(", createArray())]")
    assert "'V501_DEV_ENROLLMENT_SCOPE', 'value', resourceGroup().id" in env
    assert "variables('devEnrollmentEnv')" in json.dumps(arm["resources"]["api"])
    assert "devEnrollmentEnv" not in json.dumps(arm["resources"]["jobs"])
