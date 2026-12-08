"""Predict draft Azure publisher resources from synthetic inputs, never deploy."""
from copy import deepcopy
import json
import shutil
import subprocess

import pytest

from test_v43_a18_data_iac import GROUP, RUN, END, INFRA, predict

pytestmark = pytest.mark.skipif(not shutil.which("bicep"), reason="Bicep CLI unavailable")
TEMPLATE = "a18-publisher-job.bicep"
PARAMS = dict(runId=RUN, windowEndUtc=END, stopForwardAtUtc="2026-12-06T19:00:00Z", stagePublisher=True, sourceRegistryName="devstaging",
              destinationRegistryName="privatea18", publisherDigestHex="a" * 64, apiDigestHex="b" * 64,
              workerDigestHex="c" * 64, releaseSha256="d" * 64,
              bootstrapPullPassword="SYNTHETIC-TOOL", workloadReadAuthFile="SYNTHETIC-WORKLOAD")


def test_job_uses_bounded_manual_start_and_separate_credential_references(tmp_path):
    [job] = predict(tmp_path, TEMPLATE, PARAMS)
    assert f"/resourceGroups/{GROUP}/" in job["id"]
    assert job["name"] == "job-v43-pub-" + "d" * 16
    assert "id-textvideo-a18-publisher" in next(iter(job["identity"]["userAssignedIdentities"]))
    p = job["properties"]
    cfg = p["configuration"]
    assert cfg["triggerType"] == "Manual" and cfg["manualTriggerConfig"] == {
        "parallelism": 1, "replicaCompletionCount": 1}
    assert cfg["replicaTimeout"] == 900 and cfg["replicaRetryLimit"] == 0
    assert "eventTriggerConfig" not in cfg and "scheduleTriggerConfig" not in cfg
    assert p["workloadProfileName"] == "Consumption"
    [auth] = cfg["registries"]
    assert auth["server"] == "devstaging.azurecr.io" and auth["passwordSecretRef"] == "staging-tool-pull"
    [container] = p["template"]["containers"]
    assert container["image"] == f"devstaging.azurecr.io/v43/{RUN}/publisher@sha256:{'a'*64}"
    assert container["volumeMounts"] == [{"volumeName": "source-auth", "mountPath": "/run/publisher"}]
    [volume] = p["template"]["volumes"]
    assert volume["storageType"] == "Secret"
    assert volume["secrets"] == [{"secretRef": "staging-workload-read", "path": "source"}]
    scrubbed = deepcopy(job)
    del scrubbed["properties"]["configuration"]["secrets"]
    assert "SYNTHETIC-" not in repr(scrubbed)
    assert "staging-tool-pull" not in repr(p["template"])


def test_new_release_uses_distinct_job_in_same_isolated_scope(tmp_path):
    [job] = predict(tmp_path, TEMPLATE, PARAMS | {"releaseSha256": "e" * 64})
    assert job["name"] == "job-v43-pub-" + "e" * 16
    assert f"/resourceGroups/{GROUP}/" in job["id"]


@pytest.mark.parametrize(("group", "changes"), [
    ("rg-textvideo-dev", {}),
    (GROUP, {"stagePublisher": False}),
    (GROUP, {"destinationRegistryName": "devstaging"}),
    (GROUP, {"destinationRegistryName": "url/escape"}),
    (GROUP, {"apiDigestHex": "g" * 64}),
    (GROUP, {"apiDigestHex": "a" * 64}),
    (GROUP, {"runId": "g" + RUN[1:]}),
])
def test_job_does_not_exist_outside_the_pinned_plan(tmp_path, group, changes):
    assert not predict(tmp_path, TEMPLATE, PARAMS | changes, group)

def test_both_credential_inputs_are_required_and_secure_without_leaking_outputs():
    built = subprocess.run(["bicep", "build", str(INFRA / TEMPLATE), "--no-restore", "--stdout"],
                           capture_output=True, text=True, timeout=60)
    assert built.returncode == 0, built.stderr
    arm = json.loads(built.stdout)
    for field in ("bootstrapPullPassword", "workloadReadAuthFile"):
        assert arm["parameters"][field] == {"type": "securestring", "minLength": 1}
        assert field not in json.dumps(arm["outputs"])
