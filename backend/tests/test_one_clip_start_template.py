"""A10 start-time override: exactly args + four switches change; anything else HOLDs."""
import copy
import importlib.util
import json
import re
from pathlib import Path
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("start_template", ROOT / "scripts/one_clip_start_template.py")
st = importlib.util.module_from_spec(spec)
spec.loader.exec_module(st)

IMAGE = "acrtextvideo1794671698.azurecr.io/textvideo-worker@sha256:" + "750e19a0" + "a" * 56
IDENTITY = st.PILOT_IDENTITY_ID
IDS = dict(job_id=str(uuid4()), project_id=str(uuid4()), owner_id=str(uuid4()))


def deployed():
    env = [{"name": "FAL_KEY", "secretRef": "fal-api-key"},
           {"name": "AZURE_CLIENT_ID", "value": "193eb049-ff71-4d54-9afc-44aa098f2ffc"},
           {"name": "AZURE_STORAGE_ACCOUNT", "value": "sttextvideo1794671698"},
           {"name": "AZURE_JOBS_TABLE", "value": "VideoJobs"},
           {"name": "AZURE_BLOB_CONTAINER", "value": "oneclip-pilot"}]
    env += [{"name": n, "value": "false"} for n in st.SWITCHES]
    env += [{"name": "ENABLE_WORKER_CONSUMPTION", "value": "false"},
            {"name": "ENABLE_LIVE_VIDEO_RENDERING", "value": "false"}]
    return {"name": "job-vr-oneclip-pilot01", "id": st.JOB_ID.lower(), "location": "East US",
            "identity": {"type": "UserAssigned", "userAssignedIdentities": {IDENTITY.lower(): {
                "principalId": "873dfdf8-8656-4b27-adee-bdf85b553e12", "clientId": "193eb049-ff71-4d54-9afc-44aa098f2ffc"}}},
            "properties": {
        "environmentId": st.ENVIRONMENT_ID, "workloadProfileName": "Consumption",
        "configuration": {"triggerType": "Manual", "replicaRetryLimit": 0, "replicaTimeout": 1800,
                          "manualTriggerConfig": {"parallelism": 1, "replicaCompletionCount": 1},
                          "scheduleTriggerConfig": None, "eventTriggerConfig": None,
                          "secrets": [{"name": "fal-api-key", "keyVaultUrl": st.FAL_SECRET_URI, "identity": IDENTITY}],
                          "registries": [{"server": "acrtextvideo1794671698.azurecr.io", "identity": IDENTITY,
                                          "username": "", "passwordSecretRef": ""}]},
        "template": {"containers": [{"name": "one-clip-pilot", "image": IMAGE, "command": ["python"],
                                     "args": ["one_clip_pilot_cli.py", "--check"], "env": env,
                                     "resources": {"cpu": 0.5, "memory": "1Gi", "ephemeralStorage": "2Gi"}}],
                     "initContainers": None, "volumes": None}}}


def test_only_args_and_four_switches_change():
    job = deployed()
    out = st.build(job, expected_image=IMAGE, **IDS)
    c = out["containers"][0]
    assert c["args"] == ["one_clip_pilot_cli.py", "--run", "--enable-paid-run", "--job-id", IDS["job_id"],
                         "--project-id", IDS["project_id"], "--owner-id", IDS["owner_id"]]
    env = {e["name"]: e for e in c["env"]}
    assert all(env[n]["value"] == "true" for n in st.SWITCHES)
    assert env["FAL_KEY"] == {"name": "FAL_KEY", "secretRef": "fal-api-key"}
    assert env["ENABLE_WORKER_CONSUMPTION"]["value"] == env["ENABLE_LIVE_VIDEO_RENDERING"]["value"] == "false"
    assert c["image"] == IMAGE and c["resources"] == job["properties"]["template"]["containers"][0]["resources"]
    tpl = job["properties"]["template"]
    assert sorted(st.changed_paths(tpl, out)) == st.expected_paths(tpl)
    assert set(out) == set(tpl) and out["initContainers"] is None and out["volumes"] is None  # whole template kept
    assert job == deployed()   # input not mutated


@pytest.mark.parametrize("location", ["eastus", "East US"])
@pytest.mark.parametrize("entry", [None, {}, {"principalId": "p"}, {"clientId": "193eb049-ff71-4d54-9afc-44aa098f2ffc"}])
def test_accepted_location_spellings_and_client_id_forms(location, entry):
    job = deployed()
    job["location"] = location
    job["identity"]["userAssignedIdentities"] = {IDENTITY.lower(): entry}
    assert st.build(job, expected_image=IMAGE, **IDS)["containers"][0]["args"][1] == "--run"


def test_cli_prints_template_and_holds_on_drift(tmp_path, capsys):
    path = tmp_path / "job.json"
    path.write_text("﻿" + json.dumps(deployed()))  # PowerShell often writes a BOM
    argv = ["--job-json", str(path), "--expected-image", IMAGE, "--job-id", IDS["job_id"],
            "--project-id", IDS["project_id"], "--owner-id", IDS["owner_id"]]
    assert st.main(argv) == 0
    assert json.loads(capsys.readouterr().out)["containers"][0]["args"][1] == "--run"
    job = deployed(); job["properties"]["template"]["containers"][0]["env"][0] = {"name": "FAL_KEY", "value": "x"}
    path.write_text(json.dumps(job))
    assert st.main(argv) == 2 and capsys.readouterr().out == ""


def mutate(path, value):
    def apply(job):
        *head, last = path
        node = job
        for key in head:
            node = node[key]
        if value is DELETE:
            node.pop(last) if isinstance(node, dict) else node.pop(last)
        else:
            node[last] = value
    return apply


DELETE = object()
C = ("properties", "template", "containers", 0)
ENV = C + ("env",)
CASES = {
    "other job": mutate(("name",), "job-textvideo-worker-dev"),
    "schedule trigger": mutate(("properties", "configuration", "triggerType"), "Schedule"),
    "retries": mutate(("properties", "configuration", "replicaRetryLimit"), 1),
    "parallel": mutate(("properties", "configuration", "manualTriggerConfig", "parallelism"), 2),
    "extra secret": mutate(("properties", "configuration", "secrets"), [{"name": "fal-api-key"}, {"name": "x"}]),
    "other registry": mutate(("properties", "configuration", "registries"), [{"server": "evil.azurecr.io", "identity": IDENTITY}]),
    "registry identity": mutate(("properties", "configuration", "registries", 0, "identity"), IDENTITY + "x"),
    "secret uri": mutate(("properties", "configuration", "secrets", 0, "keyVaultUrl"), st.FAL_SECRET_URI + "-old"),
    "secret identity": mutate(("properties", "configuration", "secrets", 0, "identity"), "/x"),
    "job identity": mutate(("identity", "userAssignedIdentities"), {"/subscriptions/x/other": {}}),
    "extra job identity": mutate(("identity", "userAssignedIdentities"), {IDENTITY: {}, "/other": {}}),
    "cpu": mutate(C + ("resources", "cpu"), 2.0),
    "memory": mutate(C + ("resources", "memory"), "8Gi"),
    "client id": mutate(ENV + (1, "value"), "00000000-0000-4000-8000-000000000000"),
    "other image": mutate(C + ("image",), IMAGE[:-1] + "b"),
    "tag image": mutate(C + ("image",), "acrtextvideo1794671698.azurecr.io/textvideo-worker:latest"),
    "command": mutate(C + ("command",), ["sh", "-c"]),
    "args already paid": mutate(C + ("args",), ["one_clip_pilot_cli.py", "--run"]),
    "switch already on": mutate(ENV + (5, "value"), "true"),
    "consumption on": mutate(ENV + (9, "value"), "true"),
    "live render on": mutate(ENV + (10, "value"), "true"),
    "fal key literal": mutate(ENV + (0,), {"name": "FAL_KEY", "value": "secret"}),
    "other container": mutate(ENV + (4, "value"), "videos"),
    "extra env": mutate(ENV + (11,), {"name": "FAL_BILLING_KEY", "secretRef": "fal-billing-key"}),
    "missing env": mutate(ENV + (10,), DELETE),
    "second container": mutate(("properties", "template", "containers", 1), {"name": "side"}),
    "init container": mutate(("properties", "template", "initContainers"), [{"name": "init"}]),
    "volume mount": mutate(C + ("volumeMounts",), [{"volumeName": "v"}]),
    "unknown container field": mutate(C + ("workingDir",), "/tmp"),
    # reviewer finding 3 (7a42c72d): bind the full approved job configuration
    "other job ARM id": mutate(("id",), st.RG_ID + "/providers/Microsoft.App/jobs/job-textvideo-worker-dev"),
    "job ARM id other rg": mutate(("id",), st.JOB_ID.replace("rg-textvideo-dev", "rg-other")),
    "no job ARM id": mutate(("id",), DELETE),
    "other region": mutate(("location",), "West US 2"),
    "other environment": mutate(("properties", "environmentId"), st.RG_ID + "/providers/Microsoft.App/managedEnvironments/cae-other"),
    "no environment": mutate(("properties", "environmentId"), DELETE),
    "dedicated profile": mutate(("properties", "workloadProfileName"), "D4"),
    "no profile": mutate(("properties", "workloadProfileName"), DELETE),
    "system+user identity": mutate(("identity", "type"), "SystemAssigned, UserAssigned"),
    "no identity type": mutate(("identity", "type"), DELETE),
    "identity client differs": mutate(("identity", "userAssignedIdentities", IDENTITY.lower(), "clientId"), "00000000-0000-4000-8000-000000000001"),
    "schedule config set": mutate(("properties", "configuration", "scheduleTriggerConfig"), {"cronExpression": "* * * * *"}),
    "event config set": mutate(("properties", "configuration", "eventTriggerConfig"), {"parallelism": 1}),
    "unknown config field": mutate(("properties", "configuration", "dapr"), {"enabled": True}),
    "manual extra field": mutate(("properties", "configuration", "manualTriggerConfig", "extra"), 1),
    "secret extra field": mutate(("properties", "configuration", "secrets", 0, "extra"), "x"),
    "secret literal value": mutate(("properties", "configuration", "secrets", 0, "value"), "plaintext"),
    "registry username": mutate(("properties", "configuration", "registries", 0, "username"), "admin"),
    "registry password ref": mutate(("properties", "configuration", "registries", 0, "passwordSecretRef"), "acr-pass"),
    "registry extra field": mutate(("properties", "configuration", "registries", 0, "extra"), "x"),
    "identity not a dict": mutate(("identity",), "UserAssigned"),
    # reviewer finding 3 (79ba1ccf): a listed null client ID, and odd region spellings
    "identity client null": mutate(("identity", "userAssignedIdentities", IDENTITY.lower(), "clientId"), None),
    "identity client empty": mutate(("identity", "userAssignedIdentities", IDENTITY.lower(), "clientId"), ""),
    "spaced region": mutate(("location",), "e a s t u s"),
    "region case": mutate(("location",), "EASTUS"),
    "region eastus2": mutate(("location",), "eastus2"),
    "region padded": mutate(("location",), " East US"),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_every_drift_holds(name):
    job = deployed()
    if name == "extra env":
        job["properties"]["template"]["containers"][0]["env"].append({"name": "FAL_BILLING_KEY", "secretRef": "k"})
    elif name == "second container":
        job["properties"]["template"]["containers"].append({"name": "side"})
    else:
        CASES[name](job)
    with pytest.raises(st.Hold):
        st.build(job, expected_image=IMAGE, **IDS)


@pytest.mark.parametrize("field", ["job_id", "project_id", "owner_id"])
def test_ids_must_be_canonical(field):
    ids = dict(IDS); ids[field] = ids[field].upper()
    with pytest.raises(st.Hold):
        st.build(deployed(), expected_image=IMAGE, **ids)


def test_non_hex_digest_rejected_even_when_it_matches():
    bad = "acrtextvideo1794671698.azurecr.io/textvideo-worker@sha256:" + "z" * 64
    job = deployed(); job["properties"]["template"]["containers"][0]["image"] = bad
    with pytest.raises(st.Hold):
        st.build(job, expected_image=bad, **IDS)


def test_any_extra_difference_in_output_is_caught():
    tpl = deployed()["properties"]["template"]
    out = st.build(deployed(), expected_image=IMAGE, **IDS)
    out["containers"][0]["resources"]["cpu"] = 4.0
    assert sorted(st.changed_paths(tpl, out)) != st.expected_paths(tpl)


def test_expected_image_must_be_the_approved_digest_form():
    job = deployed()
    bad = "other.azurecr.io/textvideo-worker@sha256:" + "a" * 64
    job["properties"]["template"]["containers"][0]["image"] = bad
    with pytest.raises(st.Hold):
        st.build(job, expected_image=bad, **IDS)


def test_tool_matches_the_reviewed_bicep_env():
    """Drift guard: the env names and fixed values the tool requires are the template's."""
    text = (ROOT / "infra/one-clip-pilot-job.bicep").read_text()
    names = re.findall(r"\{ name: '([A-Z_]+)', (?:value|secretRef):", text)
    assert set(names) == st.ENV_NAMES and len(names) == len(st.ENV_NAMES)
    for name, value in (("ENABLE_WORKER_CONSUMPTION", "false"), ("ENABLE_LIVE_VIDEO_RENDERING", "false")):
        assert f"{{ name: '{name}', value: '{value}' }}" in text
    assert "{ name: 'FAL_KEY', secretRef: 'fal-api-key' }" in text
    assert "'one_clip_pilot_cli.py'\n            '--check'" in text
    assert st.JOB_NAME in text and f"name: '{st.CONTAINER}'" in text


# --- The real deployed pilot job, read back with `az containerapp job show -o json` on 2026-11-29
# (B8 apply). It carries fields the hand-made model above did not: configuration.dapr = null and
# resources.ephemeralStorage = "". No secret values: the Fal key is a Key Vault reference.
REAL_IMAGE = ("acrtextvideo1794671698.azurecr.io/textvideo-worker@sha256:"
              "750e19a057ae88044c59faba6c308169717f05a0c77b49b3448e1200e55ccb13")


def real_job():
    return json.loads((ROOT / "backend/tests/fixtures/r3_pilot_job_show_2026-11-29.json").read_text(encoding="utf-8"))


def test_real_deployed_job_builds_with_only_args_and_switches_changed():
    job = real_job()
    assert job["properties"]["configuration"]["dapr"] is None
    assert job["properties"]["template"]["containers"][0]["resources"]["ephemeralStorage"] == ""
    out = st.build(job, expected_image=REAL_IMAGE, **IDS)
    tpl = job["properties"]["template"]
    assert sorted(st.changed_paths(tpl, out)) == st.expected_paths(tpl)
    assert out["containers"][0]["resources"] == {"cpu": 0.5, "ephemeralStorage": "", "memory": "1Gi"}


def test_real_deployed_job_cli_prints_template(tmp_path, capsys):
    path = tmp_path / "job.json"
    path.write_text(json.dumps(real_job()), encoding="utf-8")
    assert st.main(["--job-json", str(path), "--expected-image", REAL_IMAGE, "--job-id", IDS["job_id"],
                    "--project-id", IDS["project_id"], "--owner-id", IDS["owner_id"]]) == 0
    out = capsys.readouterr()
    assert json.loads(out.out)["containers"][0]["args"][1:3] == ["--run", "--enable-paid-run"]


@pytest.mark.parametrize("dapr", [{"enabled": True}, {"enabled": False}, {}, "", "x", [], ["x"], 0, False])
def test_dapr_must_be_exactly_null(dapr):
    job = real_job()
    job["properties"]["configuration"]["dapr"] = dapr
    with pytest.raises(st.Hold, match="unexpected job configuration fields"):
        st.build(job, expected_image=REAL_IMAGE, **IDS)


def test_dapr_absent_is_still_accepted():
    job = real_job()
    del job["properties"]["configuration"]["dapr"]
    st.build(job, expected_image=REAL_IMAGE, **IDS)


@pytest.mark.parametrize("storage", [" ", "4Gi", "1Gi", 0, False, ["2Gi"]])
def test_ephemeral_storage_only_unset_empty_or_2gi(storage):
    job = real_job()
    job["properties"]["template"]["containers"][0]["resources"]["ephemeralStorage"] = storage
    with pytest.raises(st.Hold, match="resources"):
        st.build(job, expected_image=REAL_IMAGE, **IDS)


def test_real_job_with_a_switch_on_or_live_args_holds():
    job = real_job()
    c = job["properties"]["template"]["containers"][0]
    next(e for e in c["env"] if e["name"] == "ENABLE_FAL_ONE_CLIP")["value"] = "true"
    with pytest.raises(st.Hold):
        st.build(job, expected_image=REAL_IMAGE, **IDS)
    job = real_job()
    job["properties"]["template"]["containers"][0]["args"] = ["one_clip_pilot_cli.py", "--run"]
    with pytest.raises(st.Hold):
        st.build(job, expected_image=REAL_IMAGE, **IDS)


@pytest.mark.parametrize("config", ["missing", None, [], "x", 0])
def test_malformed_configuration_is_a_controlled_hold(config, tmp_path, capsys):
    job = real_job()
    if config == "missing":
        del job["properties"]["configuration"]
    else:
        job["properties"]["configuration"] = config
    with pytest.raises(st.Hold, match="unexpected job configuration fields"):
        st.build(job, expected_image=REAL_IMAGE, **IDS)
    path = tmp_path / "job.json"
    path.write_text(json.dumps(job), encoding="utf-8")
    assert st.main(["--job-json", str(path), "--expected-image", REAL_IMAGE, "--job-id", IDS["job_id"],
                    "--project-id", IDS["project_id"], "--owner-id", IDS["owner_id"]]) == 2
    out = capsys.readouterr()
    assert out.out == "" and out.err.strip() == "HOLD: unexpected job configuration fields; no template written"
