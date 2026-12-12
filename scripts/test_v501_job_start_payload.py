from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from v501_job_start_payload import validate


def request(role="worker"):
    return {"containers": [{
        "name": role, "image": "fixture.azurecr.io/long-video@sha256:" + "a" * 64,
        "command": ["python"], "args": ["long_video_worker.py", "--role", role, "--run"],
        "env": [{"name": "V50_LONG_VIDEO_ROLE", "value": role}],
        "resources": {"cpu": 0.5, "memory": "1Gi"},
    }]}


@pytest.mark.parametrize("role", ["worker", "settlement", "assembly"])
def test_accepted_shape(role):
    validate(request(role))


@pytest.mark.parametrize("field,value", [("volumes", []), ("initContainers", []),
                                        ("ephemeralStorage", ""), ("properties", {})])
def test_get_shape_is_not_a_post_body(field, value):
    with pytest.raises(ValueError):
        validate({**request(), field: value})


def test_nested_server_fields_refs_and_ambiguous_env_rejected():
    clean = request()
    for override in ({"resources": {"cpu": 0.5, "memory": "1Gi", "ephemeralStorage": ""}},
                     {"image": "fixture.azurecr.io/long-video:latest"},
                     {"env": [{"name": "SETTING", "secretRef": "a"}]},
                     {"env": clean["containers"][0]["env"] * 2},
                     {"args": ["long_video_worker.py", "--role", "worker", "--check"]}):
        bad = deepcopy(clean)
        bad["containers"][0].update(override)
        with pytest.raises(ValueError):
            validate(bad)


def test_cli_rejects_duplicate_json_keys(tmp_path):
    data = json.dumps(request())
    script = Path(__file__).with_name("v501_job_start_payload.py")
    path = tmp_path / "request.json"
    path.write_text(data, encoding="utf-8")
    out = subprocess.run([sys.executable, str(script), str(path)], capture_output=True, text=True)
    assert out.returncode == 0 and out.stdout.startswith("VALID_V501_JOB_START sha256:")
    path.write_text(data.replace('"containers":', '"containers": [], "containers":', 1),
                    encoding="utf-8")
    out = subprocess.run([sys.executable, str(script), str(path)], capture_output=True, text=True)
    assert out.returncode == 2 and out.stderr.strip() == "duplicate JSON key"
