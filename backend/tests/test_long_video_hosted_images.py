"""Release 5.0.1 image layout: the shipped Dockerfiles carry every module each launch path needs.

The pinned base images cannot be pulled in an offline sandbox, so this lays
out exactly what each Dockerfile COPYs and starts the real launch commands
from that layout. It is not a substitute for building the digest-pinned image.
"""

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

import pytest

BACKEND = Path(__file__).resolve().parents[1]


def _copy_sources(dockerfile):
    files = []
    ignored = set((BACKEND / ".dockerignore").read_text().splitlines())
    for line in (BACKEND / dockerfile).read_text().splitlines():
        parts = shlex.split(line.split("#", 1)[0]) if line.startswith("COPY ") else []
        if not parts or any(p.startswith("--") for p in parts):
            continue
        for src in parts[1:-1]:
            files.extend(sorted(BACKEND.glob(src)) if "*" in src else [BACKEND / src.rstrip("/")])
    return [p for p in files if p.name not in ignored]


def _layout(tmp_path, dockerfile):
    root = tmp_path / dockerfile.replace(".", "-")
    root.mkdir()
    for src in _copy_sources(dockerfile):
        if src.name in ("requirements.txt", "worker-requirements.lock"):
            continue
        if src.is_dir():
            shutil.copytree(src, root / src.name)
        else:
            shutil.copy2(src, root / src.name)
    return root


def _clean_env(**more):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("ENABLE_V50", "V50_", "FAL_", "PYTHONPATH", "STUDIO_HOSTED_FAL"))}
    env.update(more)
    return env


def test_api_image_layout_mounts_export_route_and_has_no_worker_code(tmp_path):
    root = _layout(tmp_path, "Dockerfile")
    for name in ("long_video_export_routes.py", "long_video_delivery.py", "long_video_publisher.py",
                 "long_video_hosted.py", "long_video_routes.py"):
        assert (root / name).is_file(), name
    for name in ("long_video_worker.py", "long_video_providers.py", "long_video_source.py",
                 "long_video_attempt_journal.py"):
        assert not (root / name).exists(), name
    probe = ("import json, main\n"
             "from fastapi.testclient import TestClient\n"
             "c = TestClient(main.app)\n"
             "p = '/projects/00000000-0000-0000-0000-000000000001/long-video/quotes/00000000-0000-0000-0000-000000000002'\n"
             "print(json.dumps([c.get(p + '/export', headers={'Authorization': 'Bearer x'}).status_code,\n"
             "                  c.post(p + '/approve', json={}).status_code,\n"
             "                  c.post('/dev/v501/enrollment/approve').status_code,\n"
             "                  c.get('/health').json()['status']]))\n")
    out = subprocess.run([sys.executable, "-c", probe], cwd=root, env=_clean_env(), capture_output=True,
                         text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    assert json.loads(out.stdout.strip().splitlines()[-1]) == [404, 404, 404, "healthy"]


def test_api_image_refuses_to_start_with_invalid_export_configuration(tmp_path):
    root = _layout(tmp_path, "Dockerfile")
    out = subprocess.run([sys.executable, "-c", "import main"], cwd=root, capture_output=True, text=True,
                         env=_clean_env(ENABLE_V50_LONG_VIDEO_EXPORT="true", ENABLE_V50_LONG_VIDEO_QUOTES="true",
                                        ENABLE_V50_LONG_VIDEO_RESERVATIONS="true"), timeout=120)
    assert out.returncode != 0 and "export_configuration_invalid" in out.stderr


@pytest.mark.parametrize("role", ["worker", "settlement", "assembly"])
def test_worker_image_layout_runs_each_role_launch_command(tmp_path, role):
    root = _layout(tmp_path, "Dockerfile.worker")
    for name in ("long_video_worker.py", "long_video_providers.py", "long_video_hosted.py",
                 "long_video_source.py", "long_video_assembly.py", "long_video_publisher.py",
                 "studio_vault_credentials.py", "fal_billing_capture.py"):
        assert (root / name).is_file(), name
    refused = subprocess.run([sys.executable, "long_video_worker.py", "--role", role, "--run"], cwd=root,
                             env=_clean_env(), capture_output=True, text=True, timeout=60)
    assert refused.returncode == 2 and json.loads(refused.stdout)["reason"] == "long_video_disabled"
    env = _clean_env(ENABLE_V50_LONG_VIDEO_QUOTES="true", ENABLE_V50_LONG_VIDEO_RESERVATIONS="true",
                     V50_LONG_VIDEO_ROLE=role, AZURE_STORAGE_ACCOUNT="lvfixture501", AZURE_JOBS_TABLE="VideoJobs",
                     V50_LONG_VIDEO_SOURCE_TABLE="LongVideoSources", V50_LONG_VIDEO_CONTAINER="long-video-private",
                     AZURE_CLIENT_ID="00000000-0000-0000-0000-00000000a001",
                     V50_LONG_VIDEO_PROJECT_ID="00000000-0000-0000-0000-000000000001",
                     V50_LONG_VIDEO_OWNER_ID="00000000-0000-0000-0000-000000000003",
                     V50_LONG_VIDEO_QUOTE_ID="00000000-0000-0000-0000-000000000002",
                     V50_LONG_VIDEO_QUOTE_DIGEST="c" * 64,
                     **{f"ENABLE_V50_LONG_VIDEO_{role.upper()}": "true"})
    if role != "assembly":
        env["V50_LONG_VIDEO_PROVIDER"] = "synthetic"
    ok = subprocess.run([sys.executable, "long_video_worker.py", "--role", role, "--check"], cwd=root,
                        env=env, capture_output=True, text=True, timeout=60)
    assert ok.returncode == 0, ok.stdout + ok.stderr[-2000:]
    assert json.loads(ok.stdout) == {"reason": "synthetic" if role != "assembly" else "no_provider",
                                     "role": role, "state": "configuration_ok"}

def test_operator_only_modules_are_excluded_from_hosted_images():
    names = {"long_video_client.py", "long_video_stack_setup.py", "long_video_dev_identity.py"}
    for name in ("Dockerfile", "Dockerfile.worker"):
        assert not names & {p.name for p in _copy_sources(name)}
    root = (BACKEND / "Dockerfile").read_text()
    assert "FROM python:3.12-slim@sha256:4a68d3169325c47e1bafbb86425220f03fbdff6f079a419e8d39407183288217" in root


def test_api_layout_mounts_dev_only_router_when_flagged(tmp_path):
    root = _layout(tmp_path, "Dockerfile")
    code = "from main import app; from fastapi.testclient import TestClient; " \
           "r=TestClient(app).post('/dev/v501/enrollment/approve'); print(r.json())"
    out = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True,
                         text=True, env=_clean_env(ENABLE_V501_DEV_ENROLLMENT="true", STUDIO_INTAKE_PAUSED="false"), timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    assert 'dev_enrollment_not_available' in out.stdout
