"""Keep the v4.4 rollback/discovery contract in normal backend regressions."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]


def test_v44_restore_and_discovery_contract():
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR") if key in os.environ}
    env["PYTHONPATH"] = str(ROOT / "scripts")
    r = subprocess.run(
        [sys.executable, "-B", "-m", "unittest",
         "test_v44_hosted_restore", "test_v44_restore_discovery"],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=45, check=False,
    )
    assert r.returncode == 0 and "Ran 20 tests" in r.stderr, r.stdout + r.stderr
