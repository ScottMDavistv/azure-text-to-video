"""Open the already-staged Video Render Studio in the system browser.

Do not install software, start services, sign in on the user's behalf, or
modify Azure. Microsoft sign-in and MFA are handled by the existing Studio UI.
"""
import argparse
import platform
import shutil
import subprocess
import webbrowser
from pathlib import Path

from v43_window_target import TargetError, target_receipt

STUDIO = "http://localhost:5173/"  # existing Entra SPA redirect; never a free-form URL


def open_studio(*, system=None, opener=None, which=None, run=None):
    system = system or platform.system()
    if system == "Windows":
        return bool((opener or webbrowser.open)(STUDIO, new=2))
    if system == "Linux":
        wsl = (which or shutil.which)("wslview")
        if wsl:
            return (run or subprocess.run)([wsl, STUDIO], check=False, timeout=10).returncode == 0
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path, help="approved non-secret v4.3 target record")
    parser.add_argument("--expect-target-sha256", required=True, help="digest from the approved window plan")
    parser.add_argument("--open", action="store_true", help="open the fixed Studio address after target validation")
    args = parser.parse_args(argv)
    try:
        receipt = target_receipt(args.target)
        if receipt["targetSha256"] != args.expect_target_sha256:
            raise TargetError("target drift")
        if args.open and not open_studio():
            raise TargetError("system browser unavailable")
    except (OSError, ValueError, subprocess.SubprocessError):
        print("HOLD: Studio was not opened; check the target record and browser.")
        return 2
    print("Studio opened. Use Sign in with Microsoft." if args.open else
          "Offline target check passed. Azure and Microsoft sign-in were not checked.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
