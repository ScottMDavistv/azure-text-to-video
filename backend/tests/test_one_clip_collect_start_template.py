"""A20.2 collect start template: offline binding of the deployed collect job."""
import copy
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("collect_start", ROOT / "scripts" / "one_clip_collect_start_template.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

IMAGE = tool.REGISTRY + "/textvideo-worker@sha256:" + "ab" * 32
CLIENT = "0f1e2d3c-4b5a-4968-8776-a5b4c3d2e1f0"


def deployed():
    return {
        "name": tool.JOB_NAME, "id": tool.JOB_ID, "location": "East US",
        "identity": {"type": "UserAssigned", "userAssignedIdentities": {tool.IDENTITY_ID: {"clientId": CLIENT}}},
        "properties": {
            "environmentId": tool.ENVIRONMENT_ID, "workloadProfileName": "Consumption",
            "configuration": {
                "triggerType": "Manual", "replicaTimeout": 600, "replicaRetryLimit": 0, "dapr": None,
                "manualTriggerConfig": {"parallelism": 1, "replicaCompletionCount": 1},
                "secrets": [{"name": "collect-media-url", "keyVaultUrl": tool.MEDIA_SECRET_URI, "identity": tool.IDENTITY_ID}],
                "registries": [{"server": tool.REGISTRY, "identity": tool.IDENTITY_ID, "username": "", "passwordSecretRef": ""}],
            },
            "template": {"containers": [{
                "name": "one-clip-collect", "image": IMAGE, "command": ["python"],
                "args": ["one_clip_collect_cli.py", "--check"],
                "env": [
                    {"name": "AZURE_CLIENT_ID", "value": CLIENT},
                    {"name": "AZURE_STORAGE_ACCOUNT", "value": "sttextvideo1794671698"},
                    {"name": "AZURE_JOBS_TABLE", "value": "VideoJobs"},
                    {"name": "AZURE_BLOB_CONTAINER", "value": "oneclip-pilot"},
                    {"name": "ENABLE_ONE_CLIP_COLLECT", "value": "false"},
                    {"name": "ONE_CLIP_COLLECT_MEDIA_URL", "secretRef": "collect-media-url"},
                ],
                "resources": {"cpu": 0.5, "memory": "1Gi", "ephemeralStorage": "2Gi"},
            }]},
        },
    }


def run(tmp_path, job, capsys, image=IMAGE, client=CLIENT):
    path = tmp_path / "job.json"
    path.write_text(json.dumps(job))
    code = tool.main(["--job-json", str(path), "--expected-image", image, "--expected-client-id", client])
    out, err = capsys.readouterr()
    return code, out, err


def test_exact_job_yields_only_args_and_switch(tmp_path, capsys):
    code, out, err = run(tmp_path, deployed(), capsys)
    assert code == 0, err
    start = json.loads(out)
    c = start["containers"][0]
    assert c["args"] == ["one_clip_collect_cli.py", "--collect-only", "--source", "fal-cdn"]
    env = {e["name"]: e for e in c["env"]}
    assert env["ENABLE_ONE_CLIP_COLLECT"]["value"] == "true"
    assert env["ONE_CLIP_COLLECT_MEDIA_URL"] == {"name": "ONE_CLIP_COLLECT_MEDIA_URL", "secretRef": "collect-media-url"}
    assert "FAL_KEY" not in out and "fal-api-key" not in out
    assert "Changed from deployed: containers[0].args, containers[0].env[4].value" in err


def _mut(fn):
    job = deployed()
    fn(job)
    return job


C = lambda j: j["properties"]["template"]["containers"][0]  # noqa: E731
CFG = lambda j: j["properties"]["configuration"]  # noqa: E731

HOLDS = {
    "render key added": lambda j: C(j)["env"].append({"name": "FAL_KEY", "secretRef": "fal-api-key"}),
    "paid switch added": lambda j: C(j)["env"].append({"name": "ENABLE_PAID_FAL_WORKER", "value": "false"}),
    "switch already on": lambda j: C(j)["env"][4].update(value="true"),
    "args not check": lambda j: C(j).update(args=["one_clip_collect_cli.py", "--collect-only"]),
    "other image": lambda j: C(j).update(image=IMAGE.replace("ab", "cd", 1)),
    "storage drift": lambda j: C(j)["env"][1].update(value="stother"),
    "container drift": lambda j: C(j)["env"][3].update(value="videos"),
    "media url inline": lambda j: C(j)["env"][5].update(value="https://x", secretRef=None),
    "client id drift": lambda j: C(j)["env"][0].update(value="11111111-2222-4333-8444-555555555555"),
    "other secret uri": lambda j: CFG(j)["secrets"][0].update(
        keyVaultUrl="https://kv-textvideo-1794671698.vault.azure.net/secrets/fal-api-key"),
    "no secret": lambda j: CFG(j).update(secrets=[]),
    "two identities": lambda j: j["identity"]["userAssignedIdentities"].update({tool.RG_ID + "/x": {}}),
    "pilot identity": lambda j: j["identity"].update(userAssignedIdentities={
        tool.RG_ID + "/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-textvideo-oneclip-pilot-dev": {}}),
    "retries": lambda j: CFG(j).update(replicaRetryLimit=1),
    "parallel": lambda j: CFG(j)["manualTriggerConfig"].update(parallelism=2),
    "schedule": lambda j: CFG(j).update(scheduleTriggerConfig={"cronExpression": "* * * * *"}),
    "other env": lambda j: j["properties"].update(environmentId=tool.RG_ID + "/providers/Microsoft.App/managedEnvironments/cae-textvideo-priv"),
    "volume": lambda j: j["properties"]["template"].update(volumes=[{"name": "v"}]),
    "registry password": lambda j: CFG(j)["registries"][0].update(passwordSecretRef="pw"),
    "other job": lambda j: j.update(name="job-vr-oneclip-pilot01"),
    "location": lambda j: j.update(location="westus"),
    "timeout": lambda j: CFG(j).update(replicaTimeout=1800),
    "duplicate env": lambda j: C(j)["env"].append({"name": "AZURE_JOBS_TABLE", "value": "VideoJobs"}),
}


@pytest.mark.parametrize("case", sorted(HOLDS))
def test_any_drift_holds_with_no_template(tmp_path, capsys, case):
    code, out, err = run(tmp_path, _mut(HOLDS[case]), capsys)
    assert code == 2 and out == "" and err.startswith("HOLD:")


@pytest.mark.parametrize("image,client", [
    ("acrtextvideo1794671698.azurecr.io/textvideo-worker:latest", CLIENT),
    (IMAGE.upper(), CLIENT),
    (IMAGE, CLIENT.upper()),
    (IMAGE, "not-a-uuid"),
])
def test_bad_expectations_hold(tmp_path, capsys, image, client):
    code, out, _ = run(tmp_path, deployed(), capsys, image=image, client=client)
    assert code == 2 and out == ""


def test_unreadable_json_holds(tmp_path, capsys):
    path = tmp_path / "job.json"
    path.write_text("{not json")
    assert tool.main(["--job-json", str(path), "--expected-image", IMAGE, "--expected-client-id", CLIENT]) == 2


def test_tool_constants_match_the_collect_template():
    source = (ROOT / "infra" / "one-clip-collect-job.bicep").read_text()
    for needle in ("name: 'job-vr-oneclip-collect01'", "name: 'one-clip-collect'", "replicaTimeout: 600",
                   "name: 'id-textvideo-oneclip-collect'", "name: 'collect-media-url'",
                   "var environmentName = 'cae-textvideo-dev'", "var mediaUrlSecretName = 'one-clip-collect-media-url'",
                   "'one_clip_collect_cli.py'\n            '--check'"):
        assert needle in source, needle
    for name in tool.ENV_NAMES:
        assert f"name: '{name}'" in source, name
    assert tool.MEDIA_SECRET_URI.endswith("/secrets/one-clip-collect-media-url")
    assert tool.IDENTITY_ID.endswith("/id-textvideo-oneclip-collect")
