"""CI gate for the Stage 3 historical-proof cases, run in an isolated process.

Like test_v43_private_collector_harness, this keeps the release reducer
(backend/v43_private_probe/v43_private_paths.py) from being shadowed by the
legacy scripts/v43_private_paths.py that other tests import in this process.
"""
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
EXPECTED = 72


def test_v43_stage3_history_cases_in_isolation():
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR") if k in os.environ}
    env["PYTHONPATH"] = os.pathsep.join(map(str, (ROOT / "backend/v43_private_probe", ROOT / "scripts")))
    case = ROOT / "backend/tests/v43_history_cases/case_stage3_history.py"
    r = subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", str(case)],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
    # Fail if the case set silently shrinks or is skipped.
    assert re.search(rf"\b{EXPECTED} passed\b", r.stdout) and "skipped" not in r.stdout, r.stdout[-2000:]
