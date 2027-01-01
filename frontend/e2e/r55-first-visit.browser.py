"""Release 5.5 (R161): the project list on the very first visit, in a real browser against the synthetic demo.

Microsoft still wants a press: Studio says so and goes on after it. The sign-in stumbles twice: the list comes by itself.
Run:  python frontend/e2e/r55-first-visit.browser.py [folder for screenshots]"""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("base", Path(__file__).with_name("r53-build-video.browser.py"))
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)


def main():
    env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp"), "PYTHONUNBUFFERED": "1"}
    demo = subprocess.Popen([os.environ.get("PYTHON", sys.executable), str(ROOT / "tools/demo/build_video_demo.py"), "--shots", "2"], env=env, stdout=subprocess.PIPE, text=True)
    try:
        origin = next((line.split()[2] for line in demo.stdout if line.startswith("Demo Studio: ")), None)
        assert origin, "the demo did not start"
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ.get("CHROME_PATH", "/usr/bin/google-chrome"))
            opened = lambda page: page.get_by_role("heading", name="New video", level=1)     # noqa: E731
            for first in ("'ask'", "2"):
                page = browser.new_context(viewport={"width": 1100, "height": 900}).new_page()
                page.add_init_script(f"globalThis.demoFirst = {first}")
                page.goto(origin, wait_until="domcontentloaded")
                page.get_by_role("button", name="Sign in with Microsoft").click()
                if first == "'ask'":
                    expect(page.get_by_role("heading", name="One more step")).to_be_visible(timeout=20000)
                    expect(page.get_by_text("could not be loaded")).to_have_count(0)
                    base.picture(page, "60-one-more-step")
                    page.get_by_role("button", name="Continue").click()
                expect(opened(page)).to_be_visible(timeout=20000)
            browser.close()
        print("PASS: one press when Microsoft wants it, none when it only stumbled")
    finally:
        demo.terminate()
        demo.wait(30)


if __name__ == "__main__":
    main()
