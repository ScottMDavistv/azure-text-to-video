"""Text checks of the one-clip pilot job template (no Bicep compiler offline)."""
import re
from pathlib import Path

INFRA = Path(__file__).resolve().parents[2] / "infra"
PILOT = (INFRA / "one-clip-pilot-job.bicep").read_text()


def test_manual_single_execution_no_retries_bounded_lifetime():
    assert re.search(r"triggerType: 'Manual'", PILOT)
    assert re.search(r"replicaRetryLimit: 0\b", PILOT)
    assert re.search(r"parallelism: 1\b", PILOT) and re.search(r"replicaCompletionCount: 1\b", PILOT)
    timeout = int(re.search(r"replicaTimeout: (\d+)", PILOT).group(1))
    assert 900 < timeout <= 1800
    for forbidden in ("scheduleTriggerConfig", "eventTriggerConfig", "ingress", "cronExpression"):
        assert forbidden not in PILOT


def test_fal_key_only_from_key_vault_through_pilot_identity():
    secrets = re.findall(r"name: '([^']+)'\s+keyVaultUrl: falKeySecretUri\s+identity: identity.id", PILOT)
    assert secrets == ["fal-api-key"]
    assert "value: falKey" not in PILOT and "secret value" not in PILOT.lower()
    assert re.search(r"name: 'FAL_KEY', secretRef: 'fal-api-key'", PILOT)
    assert "@secure()" not in PILOT          # no key ever passes through a parameter


def test_default_command_is_check_and_paid_flags_default_off():
    assert re.search(r"args: \[\s+'one_clip_pilot_cli.py'\s+'--check'\s+\]", PILOT)
    assert "--run" not in PILOT and "--enable-paid-run" not in PILOT
    assert re.search(r"param enableFalOneClip string = 'false'", PILOT)
    assert re.search(r"param enablePaidFalWorker string = 'false'", PILOT)
    for name in ("ENABLE_WORKER_CONSUMPTION", "ENABLE_LIVE_VIDEO_RENDERING"):
        assert re.search(rf"name: '{name}', value: 'false'", PILOT)


def test_image_must_be_digest_pinned_and_identity_dedicated():
    assert "resource pilot 'Microsoft.App/jobs@2024-03-01' = if (imageIsPinned)" in PILOT
    assert "length(last(split(workerImage, digestPattern))) == 64" in PILOT
    assert "userAssignedIdentities" in PILOT and "SystemAssigned" not in PILOT
    assert "roleAssignments" not in PILOT     # grants are a separate, approved change


def test_existing_worker_job_untouched_by_pilot():
    worker = (INFRA / "worker-job.bicep").read_text()
    assert "one_clip" not in worker and "fal-api-key" not in worker
