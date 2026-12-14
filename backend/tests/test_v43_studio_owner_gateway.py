"""CI gate for the 4.3 owner-only Studio gateway fixtures, run in an isolated process.

The gateway is its own package (gateway/studio_owner_gateway) with its own
socket guard; running it in a child process keeps backend test modules and
monkeypatches out of its import path.
"""
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(("cases", "expected"), [
    (["tests/test_owner_gateway.py", "tests/test_deploy_artifacts.py"], 328),
    (["tests/test_durable_owner_gateway.py"], 111),  # 5.2.1: +34 owner stop, status read and real-adapter cases
    (["tests/test_hosted_owner_gateway.py"], 8),
], ids=["temporary-read-only", "durable-owner", "hosted-paid-owner"])
def test_v43_studio_owner_gateway_cases_in_isolation(cases, expected):
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR") if k in os.environ}
    r = subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", *cases],
                       cwd=ROOT / "gateway", env=env, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
    # Fail if the case set silently shrinks or is skipped.
    assert re.search(rf"\b{expected} passed\b", r.stdout) and "skipped" not in r.stdout, r.stdout[-2000:]
