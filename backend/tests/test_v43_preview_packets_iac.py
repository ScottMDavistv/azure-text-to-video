"""Offline Bicep snapshots for separate preview boundaries."""
from uuid import UUID
import shutil

import pytest

from test_v43_a18_data_iac import GROUP, RUN, END, INFRA, predict

pytestmark = pytest.mark.skipif(not shutil.which("bicep"), reason="Bicep CLI unavailable")
DEV = "rg-textvideo-dev"
REGISTRY = "previewa18registry"
TARGETS = {"storageAccountName": "previewa18storage", "registryName": REGISTRY}
ROLES = ("apiTable", "apiQueueSend", "apiBlobRead", "apiAcrPull",
         "workerQueue", "workerBlob", "workerTable", "workerAcrPull")


def test_dev_staging_uses_only_three_disabled_tokens_with_exact_scope(tmp_path):
    params = {"runId": RUN, "previewRunChildren": True, "stagingRegistryName": REGISTRY}
    rows = predict(tmp_path, "a18-dev-staging-token-plan.bicep", params, DEV)
    assert len(rows) == 6
    assert all(f"/resourceGroups/{DEV}/providers/Microsoft.ContainerRegistry/registries/{REGISTRY}/" in r["id"]
               for r in rows)
    role_map = {r["name"].split("/")[-1].removeprefix(f"a18-{RUN}-"): r for r in rows if r["type"].endswith("/scopeMaps")}
    assert set(role_map) == {"tool-pull", "workload-read", "stage-write"}
    for suffix, repos, ops in (("tool-pull", ("publisher",), ("read",)),
                               ("workload-read", ("api", "worker"), ("read",)),
                               ("stage-write", ("api", "worker", "publisher"), ("read", "write"))):
        assert set(role_map[suffix]["properties"]["actions"]) == {
            f"repositories/v43/{RUN}/{repo}/content/{op}" for repo in repos for op in ops}
    tokens = [r["properties"] for r in rows if r["type"].endswith("/tokens")]
    assert len(tokens) == 3
    assert all(r["status"] == "disabled" and "credentials" not in r for r in tokens)
    assert not predict(tmp_path, "a18-dev-staging-token-plan.bicep", params, GROUP)
    assert not predict(tmp_path, "a18-dev-staging-token-plan.bicep", params | {"previewRunChildren": False}, DEV)


def test_access_preview_excludes_dev_and_live_workloads(tmp_path):
    params = dict(TARGETS, runId=RUN, windowEndUtc=END,
                  assignmentNames={role: str(UUID(int=i)) for i, role in enumerate(ROLES, 1)},
                  publisherAssignmentName=str(UUID(int=99)))
    for module in ("roles-private.bicep", "a18-publisher-access.bicep"):
        shutil.copyfile(INFRA / module, tmp_path / module)
    items = predict(tmp_path, "a18-stage-access.bicep", params)
    assert not predict(tmp_path, "a18-stage-access.bicep", params, DEV)
    assignments = [row for row in items if row["type"].endswith("/roleAssignments")]
    assert len(assignments) == 9 and len({row["id"] for row in assignments}) == 9
    assert all(f"/resourceGroups/{GROUP}/" in row["id"] for row in items)
    assert not any("Microsoft.App/" in row["type"] for row in items)


def test_dark_runtime_preview_has_closed_api_and_only_a_manual_worker(tmp_path):
    host = REGISTRY + ".azurecr.io"
    params = {"storageAccountName": TARGETS["storageAccountName"], "registryServer": host, "runId": RUN,
              "windowEndUtc": END, "apiImage": f"{host}/v43/{RUN}/api@sha256:" + "a"*64,
              "workerImage": f"{host}/v43/{RUN}/worker@sha256:" + "b"*64,
              "entraTenantId": str(UUID(int=21)), "apiClientId": str(UUID(int=22))}
    for module in ("a18-api.bicep", "synthetic-worker-job.bicep"):
        shutil.copyfile(INFRA / module, tmp_path / module)
    rows = predict(tmp_path, "a18-stage-dark-runtime.bicep", params)
    assert not predict(tmp_path, "a18-stage-dark-runtime.bicep", params, DEV)
    [api] = [row["properties"] for row in rows if row["type"] == "Microsoft.App/containerApps"]
    [job] = [row["properties"] for row in rows if row["type"] == "Microsoft.App/jobs"]
    env = {x["name"]: x["value"] for x in api["template"]["containers"][0]["env"]
           if "value" in x}
    assert api["configuration"]["ingress"]["external"] is False
    assert env["STUDIO_INTAKE_PAUSED"] == "true"
    assert env["VIDEO_PROVIDER"] == "disabled"
    assert job["configuration"]["triggerType"] == "Manual"
    assert job["configuration"]["replicaRetryLimit"] == 0
    assert not any(row["type"].endswith("/roleAssignments") for row in rows)
