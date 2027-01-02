"""The way back from 5.5: Studio of 5.4.4 in a real browser with the versions that 5.5 wrote. This computer only.

The answers and films are those of the real 5.5 code; each answer goes through this gateway's own reader first. Write them on
``claude/v5.5-lane1`` with WAY_BACK_ANSWERS=<folder> (backend/tests/test_r55_way_back_gateway.py), then run

  python frontend/e2e/r55-way-back.browser.py <that folder> [folder for screenshots]"""
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "gateway"))
from studio_durable_gateway import versions as gateway  # noqa: E402

FILES = Path(sys.argv[1])
sys.argv[1:] = sys.argv[2:]                                                    # the helper reads the folder for screenshots there
spec = importlib.util.spec_from_file_location("base", Path(__file__).with_name("r53-build-video.browser.py"))
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)
ANSWERS = json.loads((FILES / "r55-versions.json").read_text(encoding="utf-8"))
ANSWERS["hd last"] = [ANSWERS["mixed"][0], "", {**ANSWERS["mixed"][2], "versions": [v for v in ANSWERS["mixed"][2]["versions"] if v["version_id"][-1] in "123"]}]


def main():
    env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp"), "PYTHONUNBUFFERED": "1"}
    demo = subprocess.Popen([os.environ.get("PYTHON", sys.executable), str(ROOT / "tools/demo/build_video_demo.py"), "--shots", "2"], env=env, stdout=subprocess.PIPE, text=True)
    try:
        origin = next((line.split()[2] for line in demo.stdout if line.startswith("Demo Studio: ")), None)
        assert origin, "the demo did not start"
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ.get("CHROME_PATH", "/usr/bin/google-chrome"))
            shown, quote, asked = ["old"], [], []

            def answer(route):
                tail = route.request.url.split("/film-versions", 1)[1].strip("/").split("?")[0]
                if not quote:
                    return route.continue_()
                assert route.request.method == "GET", route.request.url
                one = re.fullmatch(r"[0-9a-f-]{35}(\d)/file(?:/([a-z]+))?", tail)
                if one:
                    asked.append(f"{one[1]} {one[2]}")
                    file = FILES / f"{one[1]}-{one[2]}.mp4"
                    return route.fulfill(status=200, body=file.read_bytes(), content_type="video/mp4") if file.exists() else route.fulfill(status=404, body="")
                kind, doc = next(((v[0], v[2]) for k, v in ANSWERS.items() if (k == shown[0] if not tail else v[1] == "film-versions/" + tail)), (None, None))
                if kind is None:                                                           # the demo's own: the name and description of its video
                    return route.continue_()
                text = json.dumps(gateway.read(kind, json.loads(json.dumps(doc))))
                return route.fulfill(status=200, json=json.loads(re.sub(r'"quote_id": "[^"]+"', f'"quote_id": "{quote[0]}"', text)))

            page = base.open_long_video(browser, origin, lambda page: page.route(lambda url: "/film-versions" in url, answer))
            page.set_default_timeout(30000)
            page.on("request", lambda r: seen.extend(re.findall(r"/long-video/quotes/([0-9a-f-]{36})/approve", r.url)))
            seen, saved = [], []
            page.on("download", lambda d: saved.append(d.suggested_filename))
            page.get_by_label("Paste shot prompts (one per line)").fill("A red kite\nA blue kite")
            page.get_by_role("button", name="Add pasted shots").click()
            page.get_by_role("button", name="Get exact quote").click()
            build = page.get_by_role("button", name="Build Video")
            expect(build).to_be_enabled(timeout=30000)
            build.click()
            row = page.get_by_role("row").filter(has=page.get_by_role("button", name="Play"))
            expect(row).to_have_count(1, timeout=120000)
            quote.append(seen[0])

            def watch():
                page.reload(wait_until="domcontentloaded")
                sign = page.get_by_role("button", name="Sign in with Microsoft")
                heading = page.get_by_role("heading", name="New video", level=1)
                expect(sign.or_(heading)).to_be_visible()
                if sign.count():
                    sign.click()
                expect(heading).to_be_visible()
                base.go(page, "Watch a video")
                return page.get_by_role("list").filter(has=page.get_by_role("button", name="Original", exact=True)).get_by_role("listitem")

            def playing(n, language):
                page.wait_for_function("document.querySelector('video')?.readyState >= 2")
                assert f"{n} {language}" in asked, asked
                assert page.evaluate("async () => { const v = document.querySelector('video'); v.muted = true; await v.play(); await new Promise(d => setTimeout(d, 700)); return v.currentTime }") > 0.3

            rows = watch()
            expect(rows).to_have_count(2)                                                          # old: one voice-over and the original
            shown[0] = "mixed"
            rows = watch()
            expect(rows).to_have_count(6)                                                          # five versions and the original
            print([r.inner_text() for r in rows.all()])
            expect(page.get_by_text("One file with")).to_have_count(1)
            expect(rows.filter(has_text="One file with").get_by_role("button")).to_have_count(0)   # listed, not a film of its own to choose
            expect(page.get_by_text("Not made.")).to_have_count(1)
            base.picture(page, "30-way-back-list")
            whole = page.get_by_role("button", name="Download all languages in one video")
            expect(page.get_by_text("could not")).to_have_count(0)
            opened = 0
            for i in range(rows.count()):
                button = rows.nth(i).get_by_role("button")
                if not button.count() or button.inner_text() == "Original":
                    continue
                button.click()
                expect(button).to_have_attribute("aria-pressed", "true")
                expect(whole).to_be_visible()                                                      # its own, or the one made from it
                before = len(saved)
                whole.click()
                for _ in range(40):
                    if len(saved) > before:
                        break
                    page.wait_for_timeout(250)
                assert saved[-1].endswith("all languages.mp4"), saved
                opened += 1
                print(i, button.inner_text(), asked[-4:])
            assert opened == 3
            assert {"2 all", "3 all", "4 all"} <= set(asked), asked
            rows.filter(has_text="logo").get_by_role("button").first.click()
            playing(3, "en")
            base.picture(page, "31-way-back-playing")
            assert not page.problems, page.problems
            said = page.get_by_text("Your last voice-over uses a voice that this Studio cannot make again. The new version will have the logo only.")
            keep = page.get_by_text("Keep the voice-over from your last version")
            base.go(page, "Add a logo")                                                            # the newest has eleven ordinary voices
            expect(keep).to_be_visible()
            expect(said).to_have_count(0)
            shown[0] = "hd last"
            watch()
            base.go(page, "Add a logo")                                                            # the newest has HD voices and a tone
            expect(said).to_be_visible()
            expect(keep).to_have_count(0)
            base.picture(page, "32-way-back-logo")
            assert not page.problems, page.problems
            for name in ("Add a voice-over", "Add a logo"):
                base.go(page, name)
                for word in ("High definition", "HD", "Tone", "all languages in one"):             # offered nowhere
                    expect(page.get_by_text(word)).to_have_count(0)
            assert not page.problems, page.problems
            browser.close()
        print("The way back lists and plays what 5.5 wrote.")
    finally:
        demo.terminate()


if __name__ == "__main__":
    main()
