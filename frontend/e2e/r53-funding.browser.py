"""P1 funding hotfix in a real browser, against the R91 demo (synthetic only, this computer only).

A finished video uses up the counted money at list price; the next plan is refused in plain words with the amount
missing; a deposit is seen and the owner confirms it once; then one click builds. Run:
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
            expect(money).to_contain_text("Fal balance$5.00", timeout=30000)
            expect(money).to_contain_text("Can be used for a new video$3.00")
            quote(page, "A red kite\nA blue kite\nA green kite")
            build = page.get_by_role("button", name="Build Video")
            expect(build).to_be_enabled(timeout=30000)
            build.click()
            expect(page.get_by_label("Selected build")).to_contain_text("Costs are final. Nothing is held.", timeout=180000)
            page.context.close()

            page = base.open_long_video(browser, origin)
            money, approval = page.get_by_role("region", name="Money available"), page.get_by_label("Build approval")
            expect(money).to_contain_text("Fal balance$3.50", timeout=30000)
            quote(page, "A yellow kite")
            expect(approval).to_contain_text("finished shots count at full list price", timeout=30000)
            expect(approval).to_contain_text("It is short by $1.00.")
            build = page.get_by_role("button", name="Build Video")
            expect(build).to_be_disabled()
            page.get_by_text("Spending details").click()
            fits(page)
            base.picture(page, "1-refused-with-the-reason")

            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                urllib.request.Request(origin + "/projects/demo-deposit", method="POST", data=b"{}"), timeout=30).read()
            page.get_by_role("button", name="Refresh").click()
            expect(money).to_contain_text("Fal has $25.00 more than the ledger has counted.", timeout=20000)
            expect(build).to_be_disabled()
            base.picture(page, "2-deposit-seen")
            amount, check = page.get_by_label("Amount added at Fal"), page.get_by_role("button", name="Check deposit")
            expect(money).not_to_contain_text("The ledger can check it once", timeout=90000)            # steady for five minutes
            amount.fill("20")
            check.click()
            expect(money).to_contain_text("does not show exactly this deposit", timeout=20000)
            amount.fill("25")
            check.click()
            expect(money).to_contain_text("Counted by the ledger from now on$28.50", timeout=20000)
            fits(page)
            base.picture(page, "3-deposit-checked")
            page.get_by_role("button", name="Confirm deposit").click()
            expect(money).to_contain_text("Your deposit of $25.00 is confirmed.", timeout=20000)
            expect(money).to_contain_text("Can be used for a new video$26.50", timeout=20000)
            expect(build).to_be_enabled(timeout=30000)
            fits(page)
            base.picture(page, "3-deposit-confirmed")
            page.set_viewport_size({"width": 390, "height": 900})
            fits(page)
            base.picture(page, "4-narrow")
            assert page.approvals == []
            build.click()
            expect(page.get_by_label("Selected build")).to_contain_text("Charged by Fal$0.50", timeout=120000)
            expect(page.get_by_label("Selected build")).to_contain_text("Costs are final. Nothing is held.", timeout=120000)
            assert len(page.approvals) == 1 and page.problems == [], (page.approvals, page.problems)
            browser.close()
        print("ok: refused by $1.00 with the reason, $25.00 deposit seen, a wrong amount refused, the right one confirmed once, one click built")
    finally:
        demo.terminate()
        demo.wait(10)


if __name__ == "__main__":
    main()
