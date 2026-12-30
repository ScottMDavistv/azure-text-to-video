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


def png(width, height):
    """A plain picture, with nothing but the standard library."""
    import struct
    import zlib

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\0" + bytes((200, 40, 40)) * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


PICTURE = png(320, 180)


def open_long_video(browser, origin, before=lambda page: None):
    context = browser.new_context(viewport={"width": 1100, "height": 1000})
    context.set_default_timeout(20000)
    page = context.new_page()
    page.problems, page.approvals = [], []
    page.on("pageerror", lambda e: page.problems.append(str(e)))
    page.on("request", lambda r: page.approvals.append(r.url) if r.url.endswith("/approve") else None)
    before(page)
    page.goto(origin, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in with Microsoft").click()
    project = page.get_by_role("combobox", name="PROJECT")
    expect(project.locator("option")).not_to_have_count(0)
    project.select_option(label="Demo project")
    expect(page.get_by_role("heading", name="New video", level=1)).to_be_visible()          # 5.4: the pages open by themselves
    return page


def go(page, name):
    page.get_by_role("navigation", name="Studio").get_by_role("button", name=name, exact=True).click()
    expect(page.get_by_role("heading", name=name, level=1)).to_be_visible()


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
            go(page, "My videos")
            expect(page.get_by_text("No finished video yet.")).to_be_visible(timeout=20000)
            go(page, "New video")
            page.get_by_label("Paste shot prompts (one per line)").fill("A red kite\nA blue kite\nA green kite")
            page.get_by_role("button", name="Add pasted shots").click()
            assert page.get_by_label("Shot 1 duration").locator("option").all_inner_texts() == [f"{n} seconds" for n in range(2, 11)]
            expect(page.get_by_label("Sound")).to_have_value("scene")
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
            go(fresh, "My videos")
            row = fresh.get_by_role("row").filter(has=fresh.get_by_role("button", name="Play"))
            expect(row).to_have_count(1, timeout=120000)
            expect(row).to_contain_text("$1.50", timeout=60000)
            expect(row).to_contain_text("3 new shots")
            expect(row).to_contain_text("0:30")
            expect(fresh.get_by_label("Selected build")).to_have_count(0, timeout=60000)            # settled: only the table is left
            row.get_by_role("button", name="Play").click()
            video = fresh.get_by_label("Finished video", exact=True)
            expect(video).to_be_visible(timeout=20000)
            fresh.wait_for_function("document.querySelector('video').readyState >= 1")
            length = fresh.evaluate("document.querySelector('video').duration")
            assert abs(length - 30) < 0.5, length
            assert fresh.evaluate("document.documentElement.scrollWidth <= innerWidth"), "the video spills out of the page"
            expect(fresh.get_by_role("button", name="Download video")).to_be_visible()
            picture(fresh, "3-ready-to-play")
            assert fresh.approvals == [] and fresh.problems == []
            assert fresh.get_by_label("Quote ID").count() == 0

            # redo one shot of three: only that one is quoted, sent and billed; the rest is reused
            go(fresh, "Redo some shots")
            fresh.get_by_label("Redo shot 2 (10 seconds)").check()
            fresh.get_by_role("button", name="Start from the old prompt for shot 2").click()
            expect(fresh.get_by_label("New prompt for shot 2")).to_have_value("A blue kite")
            fresh.get_by_label("New prompt for shot 2").fill("A yellow kite")
            expect(fresh.get_by_label("Sound")).to_have_value("silent")
            # 5.4: a new length and a reference image for that shot
            fresh.get_by_label("New length for shot 2").select_option("6")
            fresh.get_by_label("Add image to Shot 2").set_input_files({"name": "notes.txt", "mimeType": "text/plain", "buffer": b"hello"})
            expect(fresh.get_by_role("alert")).to_contain_text("Use a PNG, JPEG or WebP picture")
            fresh.get_by_label("Add image to Shot 2").set_input_files({"name": "truck.png", "mimeType": "image/png", "buffer": PICTURE})
            expect(fresh.get_by_text("truck.png (320 × 180)")).to_be_visible(timeout=20000)
            expect(fresh.get_by_text("Fal may keep a copy.")).to_be_visible()
            picture(fresh, "4-choose-shots-to-redo")
            fresh.get_by_role("button", name="Get exact quote").click()
            expect(fresh.get_by_label("Build approval")).to_contain_text("Most this video can cost: $0.60", timeout=30000)
            expect(fresh.get_by_label("Server estimate")).to_contain_text("You pay only for the 1 new shot.")
            build = fresh.get_by_role("button", name="Build Video")
            expect(build).to_be_enabled(timeout=30000)
            picture(fresh, "5-redo-ready-to-build")
            build.click()
            status = fresh.get_by_label("Selected build")
            expect(status).to_contain_text("2 reused from an earlier video", timeout=20000)
            rows = fresh.get_by_role("row").filter(has=fresh.get_by_role("button", name="Play"))
            expect(rows).to_have_count(2, timeout=120000)                                    # the first video is still there
            expect(rows.first).to_contain_text("$0.30", timeout=60000)
            expect(rows.first).to_contain_text("3 shots, 1 redone and 2 reused, silent")
            rows.first.get_by_role("button", name="Play").click()
            fresh.wait_for_function("document.querySelector('video')?.readyState >= 1")
            assert abs(fresh.evaluate("document.querySelector('video').duration") - 26) < 0.5
            assert len(fresh.approvals) == 1 and fresh.problems == []
            assert fresh.evaluate("document.documentElement.scrollWidth <= innerWidth")
            picture(fresh, "6-redo-ready-to-play")

            # 5.4: another video's form and price never stay behind when the video is changed
            held, free = [], []
            two = open_long_video(browser, origin)
            go(two, "My videos")
            expect(two.get_by_role("row").filter(has=two.get_by_role("button", name="Play"))).to_have_count(2, timeout=30000)
            go(two, "Redo some shots")
            two.get_by_label("Redo shot 1 (10 seconds)").check()
            two.get_by_label("New prompt for shot 1").fill("A white kite")
            two.get_by_role("button", name="Get exact quote").click()
            expect(two.get_by_role("button", name="Build Video")).to_be_visible(timeout=30000)
            picker = two.get_by_role("combobox", name="Video")
            newest, older = [o.get_attribute("value") for o in picker.locator("option").all()]
            picker.select_option(older)
            expect(two.get_by_role("button", name="Build Video")).to_have_count(0)
            expect(two.get_by_label("New prompt for shot 1")).to_have_count(0)
            expect(two.get_by_label("Redo shot 2 (10 seconds)")).to_be_visible()                      # the older video's own form
            two.context.close()

            late = open_long_video(browser, origin, before=lambda p: p.route(f"**/quotes/{older}/build", lambda route: route.continue_() if free else held.append(route)))
            go(late, "My videos")
            expect(late.get_by_role("row").filter(has=late.get_by_role("button", name="Play"))).to_have_count(2, timeout=30000)
            go(late, "Redo some shots")
            late.get_by_label("Redo shot 1 (10 seconds)").check()
            late.get_by_label("New prompt for shot 1").fill("A white kite")
            late.get_by_role("button", name="Get exact quote").click()
            expect(late.get_by_role("button", name="Build Video")).to_be_visible(timeout=30000)
            late.get_by_role("combobox", name="Video").select_option(older)                           # its own record has not arrived yet
            expect(late.get_by_text("Reading this video…")).to_be_visible()
            expect(late.get_by_role("button", name="Build Video")).to_have_count(0)
            expect(late.get_by_label("Redo shot 1 (10 seconds)")).to_have_count(0)
            assert held
            free.append(True)
            [route.continue_() for route in held]
            late.get_by_role("button", name="Choose shots").click()
            expect(late.get_by_label("Redo shot 2 (10 seconds)")).to_be_visible()
            assert late.approvals == [] and late.problems == [] and two.approvals == []
            browser.close()
        print("ok: one Build Video, closed browser, fresh session played 30 s, charged $1.50, held $0.00; "
              "then one shot of three redone at 6 seconds with a picture for $0.30, the others reused")
    finally:
        demo.terminate()
        demo.wait(10)


if __name__ == "__main__":
    main()
