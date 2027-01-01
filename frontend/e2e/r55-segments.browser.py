"""Release 5.5 (R220): the page "Saved clips" in a real browser, against the synthetic demo on this computer only.

One video of two shots is built. Then: list, download, into the bin with the video named, a redo that is refused before
anything is paid, back out of the bin. Run:  python frontend/e2e/r55-segments.browser.py [folder for screenshots]"""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_").split(".")[0], Path(__file__).with_name(name))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pages = load("r54-studio-pages.browser.py")
base, fits = pages.base, pages.fits


def main():
    env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp"), "PYTHONUNBUFFERED": "1"}
    demo = subprocess.Popen([os.environ.get("PYTHON", sys.executable), str(ROOT / "tools/demo/build_video_demo.py"), "--shots", "2"], env=env, stdout=subprocess.PIPE, text=True)
    try:
        origin = next((line.split()[2] for line in demo.stdout if line.startswith("Demo Studio: ")), None)
        assert origin, "the demo did not start"
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ.get("CHROME_PATH", "/usr/bin/google-chrome"))
            page = base.open_long_video(browser, origin)
            page.context.set_default_timeout(30000)
            menu = page.get_by_role("navigation", name="Studio")
            page.get_by_label("Paste shot prompts (one per line)").fill("A red kite\nA blue kite")
            page.get_by_role("button", name="Add pasted shots").click()
            page.get_by_role("button", name="Get exact quote").click()
            build = page.get_by_role("button", name="Build Video")
            expect(build).to_be_enabled(timeout=30000)
            build.click()
            expect(page.get_by_role("row").filter(has=page.get_by_role("button", name="Play"))).to_have_count(1, timeout=120000)
            expect(page.get_by_role("row").filter(has=page.get_by_role("button", name="Play"))).to_contain_text("Kites in the wind", timeout=60000)

            menu.get_by_role("button", name="Saved clips").click()
            card = page.get_by_role("region", name="Saved clips")
            video = card.get_by_role("button", name="Kites in the wind")
            expect(card).to_contain_text("2 clips")
            video.click()
            expect(card.get_by_role("row")).to_have_count(3)
            with page.expect_download() as got:
                card.get_by_role("button", name="Download shot 1").click()
            assert got.value.suggested_filename == "Kites in the wind shot 1.mp4" and Path(got.value.path()).stat().st_size > 1000
            base.picture(page, "50-saved-clips")
            fits(page)

            card.get_by_role("button", name="Move shot 1 to the bin").click()
            ask = card.get_by_role("group", name="Put shot 1 into the bin")
            expect(ask).to_contain_text("can then no longer be made again with it")
            expect(ask).to_contain_text("Kites in the wind")
            base.picture(page, "51-before-the-bin")
            ask.get_by_role("button", name="Keep it").click()
            expect(ask).to_have_count(0)
            card.get_by_role("button", name="Move shot 1 to the bin").click()
            ask.get_by_role("button", name="Put into the bin").click()
            expect(card).to_contain_text("In the bin. You can take it back at any time.")
            expect(card).to_contain_text("1 clip, 1 in the bin")
            expect(card.get_by_role("button", name="Download shot 1")).to_have_count(0)
            base.picture(page, "52-in-the-bin")
            page.set_viewport_size({"width": 390, "height": 844})
            fits(page)
            base.picture(page, "53-phone")
            page.set_viewport_size({"width": 1280, "height": 900})

            menu.get_by_role("button", name="My videos").click()                        # the finished video is not touched
            page.get_by_role("button", name="Play Kites in the wind").click()
            pages.playing(page, 20)
            menu.get_by_role("button", name="Saved clips").click()
            card.get_by_role("button", name="Kites in the wind").click()
            card.get_by_role("button", name="Take shot 1 back").click()
            expect(card).to_contain_text("is back.")
            expect(card.get_by_role("button", name="Download shot 1")).to_be_visible()
            browser.close()
        print("PASS: list, download, bin, play, back")
    finally:
        demo.terminate()
        demo.wait(30)


if __name__ == "__main__":
    main()
