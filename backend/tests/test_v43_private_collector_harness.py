"""Standard backend CI gate for the exact packaged v4.3 collector and coordinator."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]


def test_v43_offline_collector_and_launcher():
    cases = ROOT / "backend/tests/v43_probe_cases"
    probe = ROOT / "backend/v43_private_probe"
    coordinator = ROOT / "scripts"
    # Process isolation preserves the normal CI PYTHONPATH=backend for all
    # other tests. No inherited credentials, provider settings, or network clients.
    environment = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR") if k in os.environ}
    environment["PYTHONPATH"] = os.pathsep.join(map(str, (probe, coordinator)))
    command = [sys.executable, "-B", "-m", "unittest", "discover", "-s", str(cases),
               "-p", "case_v43_private_*.py", "-v"]
    result = subprocess.run(command, cwd=ROOT, env=environment, capture_output=True, text=True, timeout=60)
    # unittest treats zero cases (or unexpected skips) as successful. Fail
    # explicitly if CI is no longer exercising the approved case set.
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Ran 89 tests" in result.stderr and result.stderr.rstrip().endswith("\nOK"), result.stderr
