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

ROOT = Path(__file__).resolve().parents[2]
EXPECTED = 173


def test_v43_studio_owner_gateway_cases_in_isolation():
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR") if k in os.environ}
    r = subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"],
                       cwd=ROOT / "gateway", env=env, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
    # Fail if the case set silently shrinks or is skipped.
    assert re.search(rf"\b{EXPECTED} passed\b", r.stdout) and "skipped" not in r.stdout, r.stdout[-2000:]
