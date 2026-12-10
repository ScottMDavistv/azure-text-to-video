"""Run the offline startup reporter's operator-facing suite in backend CI."""
import os
from pathlib import Path
import subprocess
import sys


def test_v46_startup_reporter_offline_suite():
    root = Path(__file__).resolve().parents[2]
    scripts = root / "scripts"
    environment = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR") if key in os.environ}
    environment["PYTHONPATH"] = str(scripts)
    result = subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "discover", "-s", str(scripts),
         "-p", "test_v46_worker_startup_report.py", "-v"],
        cwd=root, env=environment, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "test_r165_stale_application_cannot_bypass_provider_prerequisites" in result.stderr
    assert result.stderr.rstrip().endswith("\nOK"), result.stderr
