"""Release 5.4.2: Studio's first page, and what it says while logos and voice-overs are not turned on.

Synthetic demo only, this computer only. Run as r53-build-video.browser.py: python frontend/e2e/r542-start-page.browser.py [folder for screenshots]"""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys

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
            page = browser.new_context(viewport={"width": 1100, "height": 800}).new_page()
            page.set_default_timeout(20000)
            fail, asked = [True], []

            def projects(route):
                if fail[0]:
                    return route.fulfill(status=503, json={})
                return route.continue_()
            page.route(lambda url: url.endswith("/studio-projects"), projects)
            page.goto(origin, wait_until="domcontentloaded")
            expect(page.get_by_role("heading", level=1)).to_have_text("Sign in to open Studio")
            expect(page.get_by_role("combobox")).to_have_count(0)                                   # none of the earlier test forms
            base.picture(page, "20-signed-out")
            page.get_by_role("button", name="Sign in with Microsoft").click()
            expect(page.get_by_role("heading", level=1)).to_have_text("Your projects could not be loaded")
            base.picture(page, "21-could-not-load")
            fail[0] = False
            page.get_by_role("button", name="Try again").click()
            expect(page.get_by_role("heading", name="New video", level=1)).to_be_visible()

            def off(route):                                                                         # as Studio's own server answers today
                asked.append(route.request.method)
                route.fulfill(status=404 if route.request.method == "GET" else 405, body="")
            page.close()

            def before(page):
                page.route(lambda url: "/film-versions" in url, off)
            page = base.open_long_video(browser, origin, before)
            page.get_by_label("Paste shot prompts (one per line)").fill("A red kite\nA blue kite")
            page.get_by_role("button", name="Add pasted shots").click()
            page.get_by_role("button", name="Get exact quote").click()
            build = page.get_by_role("button", name="Build Video")
            expect(build).to_be_enabled(timeout=30000)
            build.click()
            base.go(page, "My videos")
            expect(page.get_by_role("row").filter(has=page.get_by_role("button", name="Play"))).to_have_count(1, timeout=120000)
            page.get_by_role("button", name="Play").click()
            for name in ("Add a voice-over", "Add a logo"):
                item = page.get_by_role("navigation", name="Studio").get_by_role("button", name=name)
                expect(item).to_contain_text("Not available yet")
                expect(item).to_be_disabled()
            expect(page.get_by_text("This could not be confirmed")).to_have_count(0)
            base.picture(page, "22-not-available-yet")
            assert "POST" not in asked and page.problems == [], (asked, page.problems)
            page.close()

            page = base.open_long_video(browser, origin)                                            # everything turned on
            base.go(page, "Money and key")
            card = page.get_by_role("region", name="Services")
            expect(card).to_contain_text("On. New videos can be approved.")
            expect(card.get_by_role("button", name="Start the services")).to_be_disabled()
            base.picture(page, "23-services-on")
            card.get_by_role("button", name="Stop the services").click()
            expect(card.get_by_role("status")).to_have_text("The services are stopped.")
            expect(card).to_contain_text("Stopped. No shot is sent to Fal.")
            expect(card).to_contain_text("Nothing new is approved or started.")
            base.picture(page, "24-services-stopped")
            card.get_by_role("button", name="Start the services").click()
            expect(card.get_by_role("status")).to_have_text("Voice-overs, translations and logos are on.")
            expect(card.get_by_role("button", name="Resume video renders")).to_be_visible()           # its own checked steps
            page.set_viewport_size({"width": 390, "height": 900})
            base.picture(page, "25-services-phone")
            assert page.problems == [], page.problems
            print("ok: signed out, could not load, one project opens by itself; voice-over and logo say that they are not available yet; Stop and Start the services")
    finally:
        demo.terminate()
        demo.wait(timeout=20)


if __name__ == "__main__":
    main()
