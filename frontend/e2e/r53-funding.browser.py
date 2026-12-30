"""P1 funding hotfix in a real browser, against the R91 demo (synthetic only, this computer only).

After a finished video the next plan does not fit and is refused in plain words with the amount
missing; money added at Fal counts by itself; one click builds. Run:
  python frontend/e2e/r53-funding.browser.py [folder for screenshots]"""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import urllib.request

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("base", Path(__file__).with_name("r53-build-video.browser.py"))
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)


def quote(page, prompts):
    page.get_by_label("Paste shot prompts (one per line)").fill(prompts)
    page.get_by_role("button", name="Add pasted shots").click()
    page.get_by_role("button", name="Get exact quote").click()


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "the page is wider than the window"


def main():
    env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp"), "PYTHONUNBUFFERED": "1"}
    demo = subprocess.Popen([os.environ.get("PYTHON", sys.executable), str(ROOT / "tools/demo/build_video_demo.py"), "--shots", "3",
                             "--balance", "5"], env=env, stdout=subprocess.PIPE, text=True)
    try:
        origin = next((line.split()[2] for line in demo.stdout if line.startswith("Demo Studio: ")), None)
        assert origin, "the demo did not start"
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ.get("CHROME_PATH", "/usr/bin/google-chrome"))
            page = base.open_long_video(browser, origin)
            money, approval = page.get_by_role("region", name="Money available"), page.get_by_label("Build approval")
            base.go(page, "Money and key")
            expect(money).to_contain_text("Fal balance$5.00", timeout=30000)
            expect(money).to_contain_text("Can be used for a new video$3.00")
            base.go(page, "New video")
            quote(page, "A red kite\nA blue kite\nA green kite")
            build = page.get_by_role("button", name="Build Video")
            expect(build).to_be_enabled(timeout=30000)
            build.click()
            expect(page.get_by_role("row").filter(has=page.get_by_role("button", name="Play"))).to_contain_text("$1.50", timeout=180000)
            page.context.close()

            page = base.open_long_video(browser, origin)
            money, approval = page.get_by_role("region", name="Money available"), page.get_by_label("Build approval")
            base.go(page, "Money and key")
            expect(money).to_contain_text("Fal balance$3.50", timeout=30000)
            page.get_by_text("Spending details").click()
            fits(page)
            base.go(page, "New video")
            quote(page, "A yellow kite\nA white kite")
            expect(approval).to_contain_text("does not cover this plan’s maximum charge", timeout=30000)
            expect(approval).to_contain_text("It is short by $")
            build = page.get_by_role("button", name="Build Video")
            expect(build).to_be_disabled()
            fits(page)
            base.picture(page, "1-refused-with-the-reason")

            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                urllib.request.Request(origin + "/projects/demo-deposit", method="POST", data=b"{}"), timeout=30).read()
            expect(build).to_be_enabled(timeout=60000)                                    # by itself
            fits(page)
            base.picture(page, "2-money-added-counts-by-itself")
            page.set_viewport_size({"width": 390, "height": 900})
            fits(page)
            base.picture(page, "3-narrow")
            assert page.approvals == []
            build.click()
            expect(page.get_by_role("row").filter(has=page.get_by_role("button", name="Play")).first).to_contain_text("$1.00", timeout=180000)
            assert len(page.approvals) == 1 and page.problems == [], (page.approvals, page.problems)
            browser.close()
        print("ok: refused with the reason, $25.00 added at Fal counted by itself, one click built")
    finally:
        demo.terminate()
        demo.wait(10)


if __name__ == "__main__":
    main()
