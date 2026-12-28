"""Release 5.3: Build Video in a real browser, against the R91 demo (synthetic only, this computer only).

One click, the page closed mid-build, a fresh browser that knows nothing, then playback. Run:
  python frontend/e2e/r53-build-video.browser.py [folder for screenshots]
PYTHON is the interpreter with the backend's packages (default: this one)."""
import os
from pathlib import Path
import subprocess
import sys

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
SHOTS = Path(sys.argv[1]) if len(sys.argv) > 1 else None


def open_long_video(browser, origin):
    context = browser.new_context(viewport={"width": 1100, "height": 1000})
    context.set_default_timeout(20000)
    page = context.new_page()
    page.problems, page.approvals = [], []
    page.on("pageerror", lambda e: page.problems.append(str(e)))
    page.on("request", lambda r: page.approvals.append(r.url) if r.url.endswith("/approve") else None)
    page.goto(origin, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in with Microsoft").click()
    project = page.get_by_role("combobox", name="PROJECT")
    expect(project.locator("option")).not_to_have_count(0)
    project.select_option(label="Demo project")
    page.get_by_role("button", name="Open Long Video").click()
    return page


def picture(page, name):
    if SHOTS:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=SHOTS / f"{name}.png", full_page=True)


def main():
    env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp"), "PYTHONUNBUFFERED": "1"}
    demo = subprocess.Popen([os.environ.get("PYTHON", sys.executable), str(ROOT / "tools/demo/build_video_demo.py"), "--shots", "3"],
                            env=env, stdout=subprocess.PIPE, text=True)
    try:
        origin = None
        for line in demo.stdout:
            if line.startswith("Demo Studio: "):
                origin = line.split()[2]
                break
        assert origin, "the demo did not start"
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ.get("CHROME_PATH", "/usr/bin/google-chrome"))
            page = open_long_video(browser, origin)
            expect(page.get_by_text("No builds yet.")).to_be_visible(timeout=20000)
            page.get_by_label("Paste shot prompts (one per line)").fill("A red kite\nA blue kite\nA green kite")
            page.get_by_role("button", name="Add pasted shots").click()
            page.get_by_role("button", name="Get exact quote").click()
            build = page.get_by_role("button", name="Build Video")
            expect(build).to_be_enabled(timeout=30000)
            expect(page.get_by_label("Build approval")).to_contain_text("Most this video can cost: $3.00")
            picture(page, "1-ready-to-build")
            build.click()
            status = page.get_by_label("Selected build")
            expect(status).to_contain_text("You can close this page", timeout=20000)
            expect(status).to_contain_text("Approved maximum$3.00")
            expect(build).to_have_count(0)
            picture(page, "2-building")
            assert len(page.approvals) == 1 and page.problems == [], (page.approvals, page.problems)
            page.context.close()                                        # the browser is gone

            fresh = open_long_video(browser, origin)
            play = fresh.get_by_role("button", name="Play or download")
            expect(play).to_be_visible(timeout=120000)
            status = fresh.get_by_label("Selected build")
            expect(status).to_contain_text("Costs are final. Nothing is held.", timeout=60000)
            expect(status).to_contain_text("Charged by Fal$1.50")
            play.click()
            video = fresh.get_by_label("Finished long video")
            expect(video).to_be_visible(timeout=20000)
            fresh.wait_for_function("document.querySelector('video').readyState >= 1")
            length = fresh.evaluate("document.querySelector('video').duration")
            assert abs(length - 30) < 0.5, length
            assert fresh.evaluate("document.documentElement.scrollWidth <= innerWidth"), "the video spills out of the page"
            expect(fresh.get_by_role("link", name="Save MP4")).to_be_visible()
            picture(fresh, "3-ready-to-play")
            assert fresh.approvals == [] and fresh.problems == []
            assert fresh.get_by_label("Quote ID").count() == 0
            browser.close()
        print("ok: one Build Video, closed browser, fresh session played 30 s, charged $1.50, held $0.00")
    finally:
        demo.terminate()
        demo.wait(10)


if __name__ == "__main__":
    main()
