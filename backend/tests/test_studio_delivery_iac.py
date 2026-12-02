"""R4 A25: Studio delivery templates (offline, real Bicep CLI)."""
import json
import pathlib
import shutil
import subprocess

import pytest

INFRA = pathlib.Path(__file__).resolve().parents[2] / "infra"
pytestmark = pytest.mark.skipif(not shutil.which("bicep"), reason="bicep CLI unavailable")


def build(name):
    return json.loads(subprocess.run(["bicep", "build", str(INFRA / name), "--stdout"], check=True,
                                     capture_output=True, text=True, timeout=120).stdout)


def test_synthetic_worker_has_no_provider_key_and_no_paid_switch():
    text = json.dumps(build("synthetic-worker-job.bicep"))
    for forbidden in ("FAL_KEY", "fal-api-key", "keyVaultUrl", "ENABLE_PAID", "ENABLE_FAL_ONE_CLIP",
                      "ENABLE_LIVE_VIDEO_RENDERING", "ACKNOWLEDGE_PROVIDER_BILLING_RISK"):
        assert forbidden not in text
    source = (INFRA / "synthetic-worker-job.bicep").read_text()
    assert "'synthetic_worker_cli.py'\n            '--once'" in source
    assert "triggerType: 'Manual'" in source and "Schedule" not in source.replace("schedule", "")
    assert "replicaRetryLimit: 0" in source and "{ name: 'VIDEO_RENDER_PROVIDER', value: 'disabled' }" in source
    assert "syntheticQueueName != 'textvideo-jobs'" in source


def test_api_journey_is_off_by_default_and_never_paid():
    source = (INFRA / "backend-app.bicep").read_text()
    assert "param enableStudioJourney string = 'false'" in source
    assert "@allowed(['http://localhost:5173'])" in source
    text = json.dumps(build("backend-app.bicep"))
    assert "ENABLE_PAID" not in text and "FAL_KEY" not in text
    assert "allowCredentials" in text and "corsPolicy" in text


def test_api_image_must_be_digest_pinned_and_journey_excludes_paid_intake():
    source = (INFRA / "backend-app.bicep").read_text()
    assert "param backendImage string\n" in source  # no tag default
    assert "resource backendApp 'Microsoft.App/containerApps@2024-03-01' = if (deployApi)" in source
    assert "var deployApi = apiImageIsPinned && !journeyConflict" in source
    assert "enableOneClipIntake == 'true' || legacyJobsAuth" in source


def test_synthetic_queue_name_agrees_across_templates():
    import re
    api = (INFRA / "backend-app.bicep").read_text()
    worker = (INFRA / "synthetic-worker-job.bicep").read_text()
    names = {re.search(r"param syntheticQueueName string = '([^']+)'", t).group(1) for t in (api, worker)}
    assert names == {"textvideo-synthetic"}
