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
    assert "length(imageDigest) == 64" in PILOT
    assert "userAssignedIdentities" in PILOT and "SystemAssigned" not in PILOT
    assert "roleAssignments" not in PILOT     # grants are a separate, approved change


def test_existing_worker_job_untouched_by_pilot():
    worker = (INFRA / "worker-job.bicep").read_text()
    assert "one_clip" not in worker and "fal-api-key" not in worker


# ------------------------------------------------------------------ A6-04: image guard

import importlib.util as _ilu
import pytest as _pytest

_spec = _ilu.spec_from_file_location('one_clip_pilot_preflight',
                                     INFRA.parent / 'scripts' / 'one_clip_pilot_preflight.py')
preflight_mod = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(preflight_mod)
LOGIN = preflight_mod.digest.LOGIN
GOOD = LOGIN + '/textvideo-worker@sha256:' + 'a' * 64


def bicep_guard(image, registry):
    """Line-for-line mirror of the template's imageIsPinned expression."""
    prefix = registry + '/textvideo-worker@sha256:'
    dig = image.split('@sha256:')[-1]
    non_hex = dig
    for c in '0123456789abcdef':
        non_hex = non_hex.replace(c, '')
    acr = registry == 'acrtextvideo1794671698.azurecr.io'
    return acr and image == prefix + dig and len(dig) == 64 and non_hex == ''


BAD_IMAGES = [
    LOGIN + '/textvideo-worker:latest',                                   # tag
    LOGIN + '/textvideo-worker:' + 'a' * 40,                              # commit tag
    LOGIN + '/textvideo-worker@sha256:' + 'a' * 63,                       # short
    LOGIN + '/textvideo-worker@sha256:' + 'a' * 65,                       # long
    LOGIN + '/textvideo-worker@sha256:' + 'A' * 64,                       # uppercase
    LOGIN + '/textvideo-worker@sha256:' + 'g' * 64,                       # non-hex
    LOGIN + '/textvideo-api@sha256:' + 'a' * 64,                          # other repo
    'evil.azurecr.io/textvideo-worker@sha256:' + 'a' * 64,                # other registry
    'docker.io/textvideo-worker@sha256:' + 'a' * 64,                      # not ACR
    'x/' + LOGIN + '/textvideo-worker@sha256:' + 'a' * 64,                # prefixed
    LOGIN + '/textvideo-worker@sha256:' + 'a' * 64 + '@sha256:' + 'b' * 64,
    '',
]


def test_template_guard_requires_exact_registry_repo_and_hex_digest():
    for text in ("var imagePrefix = '${registryServer}/textvideo-worker@sha256:'",
                 "workerImage == '${imagePrefix}${imageDigest}'", 'length(imageDigest) == 64',
                 'empty(imageDigestNonHex)', 'var registryIsAcr = registryServer == approvedRegistryServer',
                 "var approvedRegistryServer = '" + LOGIN + "'"):
        assert text in PILOT
    for c in '0123456789abcdef':
        assert f"'{c}', '')" in PILOT
    assert bicep_guard(GOOD, LOGIN)
    for image in BAD_IMAGES:
        assert not bicep_guard(image, LOGIN), image
    assert not bicep_guard('evil.azurecr.io/textvideo-worker@sha256:' + 'a' * 64, LOGIN)
    assert not bicep_guard(GOOD.replace(LOGIN, 'x.example'), 'x.example')


@_pytest.mark.parametrize('image', BAD_IMAGES)
def test_preflight_blocks_malformed_or_mutable_images(image, capsys):
    assert preflight_mod.main(['--worker-image', image, '--registry-server', LOGIN]) == 2


def test_preflight_blocks_registry_mismatch_and_passes_exact_pin(capsys):
    assert preflight_mod.main(['--worker-image', GOOD, '--registry-server', 'evil.azurecr.io']) == 2
    assert preflight_mod.main(['--worker-image', GOOD, '--registry-server', LOGIN]) == 0
    out = capsys.readouterr().out
    assert out.startswith('PASS ' + GOOD) and 'separate approval' in out


def test_paired_substitution_of_another_acr_deploys_nothing():
    other = 'otherregistry.azurecr.io'
    paired = other + '/textvideo-worker@sha256:' + 'a' * 64
    assert not bicep_guard(paired, other)
    assert preflight_mod.main(['--worker-image', paired, '--registry-server', other]) == 2
    assert PILOT.count("approvedRegistryServer = '") == 1 and "endsWith(registryServer" not in PILOT


def test_lane_readiness_and_billing_ack_default_off():
    for param in ("enableOneClipPilotReadiness", "acknowledgeProviderBillingRisk"):
        assert f"param {param} string = 'false'" in PILOT
    assert "{ name: 'ENABLE_ONE_CLIP_PILOT_READINESS', value: enableOneClipPilotReadiness }" in PILOT
    assert "{ name: 'ACKNOWLEDGE_PROVIDER_BILLING_RISK', value: acknowledgeProviderBillingRisk }" in PILOT
    assert "{ name: 'ENABLE_WORKER_CONSUMPTION', value: 'false' }" in PILOT
    assert "{ name: 'ENABLE_LIVE_VIDEO_RENDERING', value: 'false' }" in PILOT
