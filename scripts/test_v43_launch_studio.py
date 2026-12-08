import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import v43_launch_studio as launcher
from test_v43_window_target import VALID


class TestLauncher(unittest.TestCase):
    def test_fixed_windows_and_wsl_browser_targets(self):
        open_browser = Mock(return_value=True)
        self.assertTrue(launcher.open_studio(system="Windows", opener=open_browser))
        open_browser.assert_called_once_with("http://localhost:5173/", new=2)
        run = Mock()
        run.return_value.returncode = 0
        self.assertTrue(launcher.open_studio(system="Linux", which=lambda name: "/usr/bin/" + name, run=run))
        run.assert_called_once_with(["/usr/bin/wslview", "http://localhost:5173/"], check=False, timeout=10)

    def test_no_fallback_to_other_browser_or_target(self):
        run = Mock()
        self.assertFalse(launcher.open_studio(system="Linux", which=lambda _: None, run=run))
        run.assert_not_called()

    def test_plan_and_digest_hold_cannot_open(self):
        with TemporaryDirectory() as tmp, patch.object(launcher, "open_studio", return_value=True) as opened:
            path = Path(tmp) / "target.json"
            raw = json.dumps(VALID).encode()
            path.write_bytes(raw)
            base = [str(path), "--expect-target-sha256"]
            self.assertEqual(launcher.main(base + [hashlib.sha256(raw).hexdigest()]), 0)
            self.assertEqual(launcher.main(base + ["a" * 64, "--open"]), 2)
            opened.assert_not_called()
            self.assertEqual(launcher.main(base + [hashlib.sha256(raw).hexdigest(), "--open"]), 0)
            opened.assert_called_once_with()
