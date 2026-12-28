"""Release 5.3, acceptance I (R91): the demo runs with no cloud, cannot start beside one, cannot reach out, and is
in no deployed image. The page itself is checked in a browser by frontend/e2e/r53-build-video.browser.py."""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "tools" / "demo" / "build_video_demo.py"
CLEAN = {"PATH": "/usr/bin:/bin", "HOME": "/tmp"}


def run(env=None, *args):
    return subprocess.run([sys.executable, str(DEMO), "--check", *args], env={**CLEAN, **(env or {})}, cwd="/tmp",
                          capture_output=True, text=True, timeout=300)


@pytest.mark.skipif(not all(shutil.which(t, path="/usr/bin") for t in ("ffmpeg", "ffprobe")),
                    reason="requires /usr/bin/ffmpeg and ffprobe")
def test_i_the_demo_builds_a_video_with_no_azure_or_fal_credential():
    got = run()
    assert got.returncode == 0, got.stderr[-2000:]
    out = json.loads(got.stdout.strip().splitlines()[-1])
    assert (out["phase"], out["approvals"], out["sent"], out["heldUsd"]) == ("ready", 1, 3, 0.0) and out["videoBytes"] > 1000


@pytest.mark.parametrize("name", ["FAL_KEY", "FAL_BILLING_KEY", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET", "IDENTITY_ENDPOINT",
                                  "MSI_ENDPOINT", "AZURE_STORAGE_ACCOUNT", "LEDGER_WRITER_URL", "R184_FINAL_RECEIPTS",
                                  "STUDIO_FAL_VAULT_NAME", "AZURE_FEDERATED_TOKEN_FILE"])
def test_i_the_demo_refuses_to_start_beside_any_cloud_setting(name):
    got = run({name: "secret-value"})
    assert got.returncode == 2 and name in got.stderr and "secret-value" not in got.stderr + got.stdout


def test_i_the_demo_can_only_connect_to_this_computer(monkeypatch):
    sys.path.insert(0, str(DEMO.parent))
    try:
        import build_video_demo as demo
    finally:
        sys.path.remove(str(DEMO.parent))
    demo.only_this_computer(monkeypatch)
    for host in ("10.0.0.1", "queue.fal.run", "login.microsoftonline.com"):
        with socket.socket() as s, pytest.raises(demo.Refused):
            s.connect((host, 443))
        with socket.socket() as s, pytest.raises(demo.Refused):
            s.connect_ex((host, 443))


def test_i_a_demo_sign_in_is_worthless_at_another_ledger(tmp_path, monkeypatch):
    """Its signing key is made in memory each time; a writer that trusts any other key refuses it."""
    from unittest.mock import MagicMock
    from fastapi.testclient import TestClient
    import test_r184_ledger_writer_service as ws
    from ledger_writer_service import create_app
    from test_r184_protocol_v3 import V3World
    from fal_capacity_ledger import ROLE_API
    w = V3World()
    jwks = MagicMock()
    jwks.get_signing_key_from_jwt.return_value = MagicMock(key=ws.OTHER_KEY.public_key())     # "production"
    cfg = ws.WC(tenant=ws.TENANT, audience=ws.AUDIENCE, studio_client_id=ws.STUDIO, owner_oids=[ws.OWNER_OID],
                role_oids={ROLE_API: [ws.API_OID]})
    writer = TestClient(create_app(w.ledger, cfg, jwks), headers=ws.ledger_hdr(w))
    got = writer.post("/v1/read/account", json={}, headers=ws.hdr(ROLE_API))
    assert got.status_code == 401


def test_i_no_deployed_image_or_product_module_contains_the_demo():
    names = re.compile(r"r53_synthetic|build_video_demo|demoAuth|tools/demo|serve-demo-studio")
    for f in list(ROOT.glob("*/Dockerfile*")) + list((ROOT / "backend").glob("*.py")) + \
            list((ROOT / "gateway").glob("studio_*/*.py")) + list((ROOT / "frontend" / "src").rglob("*.*ts*")) + \
            list((ROOT / "frontend" / "src").rglob("*.mjs")) + [ROOT / "frontend" / "vite.config.ts"]:
        if f.is_file():
            assert not names.search(f.read_text(errors="ignore")), f
    ignore = (ROOT / "backend" / ".dockerignore")
    copies = "\n".join(p.read_text() for p in (ROOT / "backend").glob("Dockerfile*"))
    assert not re.search(r"^COPY\s+(\.|tests\S*)\s", copies, re.M) or "tests" in ignore.read_text()
    assert os.path.exists(DEMO)
