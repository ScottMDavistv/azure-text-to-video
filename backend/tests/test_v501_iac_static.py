"""Static checks of the Release 5.0.1 clean-subscription template. No Azure access."""

import json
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
    assert (p["clientEnabled"]["defaultValue"], p["setupEnabled"]["defaultValue"]) == (False, False)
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
    assert r["api"]["properties"]["configuration"]["ingress"]["external"] is False
    assert r["storageLock"]["properties"]["level"] == "CanNotDelete"


def test_no_secret_values_no_vault_grants_and_api_has_no_provider_access():
    text = SOURCE.read_text()
    assert "4633458b-17de-408a-b874-0445c86b69e6" not in text   # Key Vault Secrets User applied separately.
    api = text[text.index("resource api 'Microsoft.App/containerApps"):text.index("func roleFlags")]
    for name in ("STUDIO_FAL_", "V50_LONG_VIDEO_PROVIDER", "PAID_SUBMIT", "FAL_KEY"):
        assert name not in api
    assert "secrets: []" in api and "listSecrets" not in text and "FAL_KEY" not in text


def test_blob_writers_are_path_conditioned_and_cannot_delete(arm):
    w = arm["resources"]["blobWriters"]["properties"]
    assert w["conditionVersion"] == "2.0"
    v = arm["variables"]
    assert "/delete" in v["noDelete"] and "deleteBlobVersion" in v["noDelete"]
    paths = [x["path"] for x in v["writers"]]
    assert paths == ["long-videos/*/shots/*", "long-videos/*/final.mp4"]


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
    assert "var inPlan = scoped && phaseOk && armOk && pushIpOk && drainOk" in text
    assert "!contains(v, '/')" in text      # no CIDR, so never 0.0.0.0/0
    assert "drainWorker && j.name == 'worker'" in text
    assert "roleFlags(drainWorker ? 'worker' : armedRole, j.name)" in text
    drain = text.split("var drainOk =")[1].split("\n")[0]
    assert "armedRole == 'none'" in drain and "deployRuntime" in drain


def test_scope_binds_resource_group_id_and_tenant_not_a_name(arm):
    text = SOURCE.read_text()
    assert "expectedResourceGroup " not in text and "resourceGroup().name" not in text
    assert ("var scoped = toLower(resourceGroup().id) == toLower(expectedResourceGroupId) && "
            "tenant().tenantId == expectedTenantId && subscription().tenantId == expectedTenantId") in text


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


def test_client_job_is_optional_and_has_no_data_access(arm):
    assert arm["parameters"]["clientEnabled"]["defaultValue"] is False
    job = arm["resources"]["clientJob"]
    assert job["properties"]["configuration"]["secrets"] == [{"name": "owner-token", "value": "unset"}]
    assert arm["parameters"]["clientArgs"]["defaultValue"] == ["--check"]
    assert "concat(createArray('long_video_client.py'), parameters('clientArgs'))" in json.dumps(
        job["properties"]["template"]["containers"][0]["args"])
    to_client = [k for k, r in arm["resources"].items()
                 if r.get("type") == "Microsoft.Authorization/roleAssignments"
                 and "clientIdentity" in json.dumps(r["properties"]["principalId"])]
    assert to_client == ["clientPull"]                    # image pull only
    assert "acrPull" in json.dumps(arm["resources"]["clientPull"]["properties"]["roleDefinitionId"])


def test_setup_job_writes_only_this_stack_table(arm):
    r = arm["resources"]
    grants = [k for k, v in r.items() if v.get("type") == "Microsoft.Authorization/roleAssignments"
              and "setupIdentity" in json.dumps(v["properties"]["principalId"])]
    assert sorted(grants) == ["setupPull", "setupTable"]
    assert r["setupTable"]["scope"] == ("[resourceId('Microsoft.Storage/storageAccounts/tableServices/tables', "
                                        "variables('storageName'), 'default', variables('jobsTable'))]")
    assert "tableContributor" in json.dumps(r["setupTable"]["properties"]["roleDefinitionId"])
    secrets = r["setupJob"]["properties"]["configuration"]["secrets"]
    assert {x["value"] for x in secrets} == {"unset"}
    env = {e["name"]: e for e in r["setupJob"]["properties"]["template"]["containers"][0]["env"]}
    assert env["LV_ADMIN_TOKEN"]["secretRef"] == "admin-token" and "value" not in env["LV_ADMIN_TOKEN"]
    assert "jobsTable" in json.dumps(env["AZURE_JOBS_TABLE"])
    assert arm["parameters"]["setupArgs"]["defaultValue"] == ["--check"]
    assert "concat(createArray('long_video_stack_setup.py'), parameters('setupArgs'))" in json.dumps(
        r["setupJob"]["properties"]["template"]["containers"][0]["args"])
