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
    return {"name": "job-vr-oneclip-pilot01", "properties": {
        "configuration": {"triggerType": "Manual", "replicaRetryLimit": 0, "replicaTimeout": 1800,
                          "manualTriggerConfig": {"parallelism": 1, "replicaCompletionCount": 1},
                          "secrets": [{"name": "fal-api-key"}],
                          "registries": [{"server": "acrtextvideo1794671698.azurecr.io", "identity": "x"}]},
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
    assert st.diff_summary(job["properties"]["template"], out) == ["args"] + sorted("env." + n for n in st.SWITCHES)
    assert job == deployed()   # input not mutated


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
    "other registry": mutate(("properties", "configuration", "registries"), [{"server": "evil.azurecr.io"}]),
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
