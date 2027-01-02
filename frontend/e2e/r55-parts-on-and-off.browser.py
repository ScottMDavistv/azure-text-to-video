"""Release 5.5 (R242, R188, R205): "All approved jobs", the amounts of each shot and the Fal keys page show only while the server says that
they are on, each for itself; the Ledger setup stays reachable. Synthetic demo on this computer only, with the page as the build r55 makes it.

Run:  python frontend/e2e/r55-parts-on-and-off.browser.py [folder for screenshots]"""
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
ALL = ("work", "amounts", "keys")


def main():
    env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp"), "PYTHONUNBUFFERED": "1"}
    demo = subprocess.Popen([os.environ.get("PYTHON", sys.executable), str(ROOT / "tools/demo/build_video_demo.py"), "--shots", "2"], env=env, stdout=subprocess.PIPE, text=True)
    try:
        origin = next((line.split()[2] for line in demo.stdout if line.startswith("Demo Studio: ")), None)
        assert origin, "the demo did not start"
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ.get("CHROME_PATH", "/usr/bin/google-chrome"))
            page = base.open_long_video(browser, origin)
            page.set_default_timeout(30000)
            page.get_by_label("Paste shot prompts (one per line)").fill("A red kite\nA blue kite")
            page.get_by_role("button", name="Add pasted shots").click()
            page.get_by_role("button", name="Get exact quote").click()
            build = page.get_by_role("button", name="Build Video")
            expect(build).to_be_enabled(timeout=30000)
            build.click()
            expect(page.get_by_role("row").filter(has=page.get_by_role("button", name="Play"))).to_have_count(1, timeout=120000)
            asked = []
            page.on("request", lambda r: asked.append(r.url))
            for on in ((), ("work",), ("amounts",), ("keys",), ALL, ()):                                   # and off again
                page.evaluate("path => fetch(path, { method: 'POST' })", "/projects/demo-parts" + "".join("-" + k for k in on))
                asked.clear()
                page.reload(wait_until="domcontentloaded")
                sign, new = page.get_by_role("button", name="Sign in with Microsoft"), page.get_by_role("heading", name="New video", level=1)
                expect(sign.or_(new)).to_be_visible()
                if sign.count():
                    sign.click()
                expect(new).to_be_visible()
                while not any(u.endswith("/film-versions") for u in asked):                                  # where the server says it
                    page.wait_for_timeout(100)
                base.go(page, "Money and key")
                expect(page.get_by_role("heading", name="Render key")).to_be_visible()
                expect(page.get_by_text("Active", exact=True)).to_be_visible()
                page.wait_for_timeout(1500)
                jobs, shots = page.get_by_text("All approved jobs"), page.get_by_role("heading", name="This video’s money, shot by shot")
                expect(jobs).to_have_count(int("work" in on))
                expect(shots).to_have_count(int("amounts" in on))
                expect(page.get_by_text("not available right now")).to_have_count(0)
                if "work" in on:
                    jobs.click()
                    expect(page.get_by_role("columnheader", name="Approved", exact=True)).to_be_visible()
                    expect(page.get_by_text("could not be read just now")).to_have_count(0)
                base.picture(page, "60-" + ("-".join(on) or "off"))
                page.get_by_role("button", name="Switch, check or stop the key").click()
                setup, keys = page.get_by_role("heading", name="Ledger setup"), page.get_by_role("heading", name="Fal keys", level=1)
                if "keys" in on:
                    expect(keys).to_be_visible()
                    page.get_by_role("button", name="Ledger setup").click()
                expect(setup).to_be_visible()                                                                # always reachable
                expect(keys).to_have_count(0)
                assert any("/fal-keys" in u for u in asked) is ("keys" in on) and any(u.endswith("/work") for u in asked) is ("work" in on) and any(u.endswith("/money") for u in asked) is ("amounts" in on), asked
                assert not page.problems, page.problems
                print("ok:", ", ".join(on) or "all three off")
            browser.close()
        print("PASS: each part shows only while the server has it on; the Ledger setup is always reachable")
    finally:
        demo.terminate()
        demo.wait(30)


if __name__ == "__main__":
    main()
