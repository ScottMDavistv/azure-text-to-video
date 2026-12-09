"""Compile the opt-in R165 wiring locally; never start a job or access Azure."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest


TEMPLATE = Path(__file__).resolve().parents[2] / "infra" / "v44-hosted-fal-job.bicep"


@pytest.fixture(scope="module")
def arm():
    bicep = shutil.which("bicep")
    if not bicep:
        pytest.skip("Bicep CLI unavailable")
    compiled = subprocess.run(
        [bicep, "build", str(TEMPLATE), "--no-restore", "--stdout"],
        check=True, capture_output=True, text=True, timeout=30,
    )
    return json.loads(compiled.stdout)


def test_r165_is_opt_in_and_does_not_enable_paid_or_settlement(arm):
    assert arm["parameters"]["r165WorkerStatusEnabled"]["defaultValue"] is False
    assert arm["parameters"]["runEnabled"]["defaultValue"] is False
    v = arm["variables"]
    assert v["renderRun"] == "[and(parameters('runEnabled'), equals(parameters('role'), 'render'))]"
    assert v["settleRun"] == "[and(parameters('runEnabled'), equals(parameters('role'), 'settlement'))]"
    assert v["r165StatusScopeOk"] == (
        "[or(not(parameters('r165WorkerStatusEnabled')), "
        "and(equals(parameters('role'), 'render'), __bicep.canonicalUuid(parameters('hostedJobId'))))]"
    )
    assert "variables('r165StatusScopeOk')" in v["inPlan"]
    assert "and(variables('consentOk'), variables('secretVersionsOk'))" in v["inPlan"]
    assert arm["resources"]["canary"]["condition"] == "[variables('inPlan')]"


def test_r165_check_names_only_a_job_and_preserves_legacy_default(arm):
    v = arm["variables"]
    assert v["noSpendArgs"] == (
        "[if(parameters('r165WorkerStatusEnabled'), "
        "createArray('one_clip_pilot_cli.py', '--check', '--job-id', parameters('hostedJobId')), "
        "createArray('worker_runtime.py', '--check'))]"
    )
    assert v["r165Env"] == (
        "[if(parameters('r165WorkerStatusEnabled'), "
        "createArray(createObject('name', 'STUDIO_WORKER_STATUS_EVENTS', 'value', 'stderr')), createArray())]"
    )
    p = arm["resources"]["canary"]["properties"]
    container, = p["template"]["containers"]
    assert container["command"] == ["python"]
    assert container["image"] == "[parameters('workerImage')]"
    assert container["args"] == (
        "[if(parameters('runEnabled'), if(equals(parameters('role'), 'render'), "
        "variables('renderArgs'), variables('settlementArgs')), variables('noSpendArgs'))]"
    )
    assert container["env"].endswith(
        "variables('roleVersions'), variables('r165Env'), variables('r168Env'))]"
    )
    assert arm["parameters"]["r168JobTimelineEnabled"]["defaultValue"] is False


def test_r165_keeps_manual_single_replica_and_no_new_permissions(arm):
    p = arm["resources"]["canary"]["properties"]
    config = p["configuration"]
    assert config["triggerType"] == "Manual"
    assert config["manualTriggerConfig"] == {"parallelism": 1, "replicaCompletionCount": 1}
    assert config["replicaRetryLimit"] == 0 and config["secrets"] == []
    assert [r["type"] for r in arm["resources"].values() if not r.get("existing")] == [
        "Microsoft.App/jobs",
    ]


def test_hosted_permits_pin_supported_seconds_and_exact_cents(arm):
    api_bicep = TEMPLATE.with_name("v44-hosted-studio-api.bicep")
    compiled = subprocess.run([shutil.which("bicep"), "build", str(api_bicep), "--no-restore", "--stdout"],
                              check=True, capture_output=True, text=True, timeout=30)
    for template, duration, cents, guard in (
        (arm, "approvedDurationSeconds", "approvedCents", "consentOk"),
        (json.loads(compiled.stdout), "hostedPermitDurationSeconds", "hostedPermitCents", "hasPermit"),
    ):
        assert template["parameters"][duration]["defaultValue"] == 5
        assert f"contains(createArray(5, 10, 15), parameters('{duration}'))" in template["variables"][guard]
        assert f"equals(parameters('{cents}'), mul(10, parameters('{duration}')))" in template["variables"][guard]
        assert "STUDIO_HOSTED_FAL_APPROVED_DURATION_SECONDS" in json.dumps(template["resources"])
