import json
import shutil
import subprocess
from pathlib import Path

import pytest

INFRA = Path(__file__).resolve().parents[2] / "infra"
pytestmark = pytest.mark.skipif(not shutil.which("bicep"), reason="Bicep CLI unavailable")
REGISTRY = "acrtextvideo1794671698.azurecr.io"
RUN = "0123456789ab"
PARAM = {
    "runId": RUN,
    "windowEndUtc": "2026-12-06T21:00:00Z",
    "storageAccountName": "sttextvideo1794671698",
    "registryServer": REGISTRY,
    "apiImage": REGISTRY + f"/v43/{RUN}/api@sha256:" + "f" * 64,
    "entraTenantId": "11111111-1111-4111-8111-111111111111",
    "apiClientId": "22222222-2222-4222-8222-222222222222",
}


def snapshot(tmp_path, *, group="rg-textvideo-r4-window", **overrides):
    shutil.copyfile(INFRA / "a18-api.bicep", tmp_path / "a18-api.bicep")
    fixture = tmp_path / "case.bicepparam"
    fixture.write_text("using 'a18-api.bicep'\n" + "\n".join(
        f"param {k} = {json.dumps(v).replace(chr(34), chr(39))}" for k, v in (PARAM | overrides).items()))
    result = subprocess.run(["bicep", "snapshot", str(fixture), "--mode", "overwrite", "--subscription-id",
                             "33333333-3333-4333-8333-333333333333", "--resource-group", group,
                             "--location", "eastus"], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    data = json.loads((tmp_path / "case.snapshot.json").read_text())
    return data["predictedResources"], data["outputs"]["appInPlan"]


@pytest.mark.parametrize("publish,paused,expected", [
    (False, True, "true"),
    (False, False, "true"),
    (True, True, "true"),
    (True, False, "false"),
])
def test_candidate_api_never_accepts_intake_on_dark_route(tmp_path, publish, paused, expected):
    resources, present = snapshot(tmp_path, publishOwnerRoute=publish, intakePaused=paused,
                                  ownerIngressIp="203.0.113.7" if publish else "")
    assert present is True
    [app] = resources
    assert app["name"] == "ca-textvideo-api-priv"
    config = app["properties"]["configuration"]
    assert config["secrets"] == []
    assert config["ingress"]["external"] is publish
    if publish:
        assert config["ingress"]["ipSecurityRestrictions"][0]["ipAddressRange"] == "203.0.113.7/32"
        assert config["ingress"]["corsPolicy"]["allowedOrigins"] == ["http://localhost:5173"]
    [container] = app["properties"]["template"]["containers"]
    assert container["image"] == PARAM["apiImage"]
    env = {row["name"]: row["value"] for row in container["env"]}
    assert env["STUDIO_INTAKE_PAUSED"] == expected
    assert env["ENABLE_PAID_FAL_WORKER"] == "false"
    assert env["ENABLE_ONE_CLIP_INTAKE"] == "false"
    assert env["ENABLE_LOCAL_STUDIO_ONE_CLIP"] == "false"
    assert env["ENABLE_STUDIO_PROJECT_PICKER"] == "true"
    assert env["AZURE_SYNTHETIC_JOBS_QUEUE"] == "r4w-" + PARAM["runId"]
    assert env["AZURE_JOBS_TABLE"] == "R4w" + PARAM["runId"]
    assert "FAL_KEY" not in env and "API_ACCESS_TOKEN" not in env


@pytest.mark.parametrize("overrides", [
    {"group": "rg-textvideo-dev"}, {"apiImage": REGISTRY + "/textvideo-api:latest"},
    {"runId": "A123456789ab"}, {"publishOwnerRoute": True},
])
def test_candidate_api_wrong_target_mutable_image_and_unpinned_ip_deploy_nothing(tmp_path, overrides):
    resources, present = snapshot(tmp_path, **overrides)
    assert present is False
    assert not resources
