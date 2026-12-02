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
    assert "param enableSchedule string = 'false'" in source
    assert "replicaRetryLimit: 0" in source and "{ name: 'VIDEO_RENDER_PROVIDER', value: 'disabled' }" in source
    assert "syntheticQueueName != 'textvideo-jobs'" in source


def test_api_journey_is_off_by_default_and_never_paid():
    source = (INFRA / "backend-app.bicep").read_text()
    assert "param enableStudioJourney string = 'false'" in source
    assert "@allowed(['http://localhost:5173'])" in source
    text = json.dumps(build("backend-app.bicep"))
    assert "ENABLE_PAID" not in text and "FAL_KEY" not in text
    assert "allowCredentials" in text and "corsPolicy" in text
