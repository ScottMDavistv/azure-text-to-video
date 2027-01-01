"""Release 5.5 (R197 to R199): a finished video is checked before anyone sees it, in a real browser against the synthetic demo.

Azure is a stand-in on this computer. Run as r54-studio-pages.browser.py."""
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
go, picture = base.go, base.picture


def main():
    env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp"), "PYTHONUNBUFFERED": "1"}
    demo = subprocess.Popen([os.environ.get("PYTHON", sys.executable), str(ROOT / "tools/demo/build_video_demo.py"), "--shots", "2", "--safety"], env=env, stdout=subprocess.PIPE, text=True)
    try:
        origin = next((line.split()[2] for line in demo.stdout if line.startswith("Demo Studio: ")), None)
        assert origin, "the demo did not start"
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ.get("CHROME_PATH", "/usr/bin/google-chrome"))
            page = base.open_long_video(browser, origin)
            page.context.set_default_timeout(30000)
            says = lambda what: page.evaluate("async path => (await fetch(path, { method: 'POST' })).status", "/projects/demo-check-" + what)      # noqa: E731
            saved = []
            page.on("download", lambda d: saved.append(d.suggested_filename))
            assert says("down") == 200
            page.get_by_label("Paste shot prompts (one per line)").fill("A red kite\nA synthetic-unsafe-words kite")
            page.get_by_role("button", name="Add pasted shots").click()
            page.get_by_role("button", name="Get exact quote").click()
            refusal = page.get_by_text("Not allowed by the content check. Shot 2, the prompt: violence, medium.")
            expect(refusal).to_be_visible(timeout=30000)
            page.get_by_text("This is a false alarm", exact=True).click()
            let_go = page.get_by_role("button", name="Sign in again and release")
            expect(let_go).to_be_disabled()                                                                 # no reason, no release
            page.get_by_label("Why this is a false alarm").fill("A kite in a film about kites.")
            picture(page, "29-false-alarm")
            for _ in range(let_go.count() and 2):                                                           # each text needs a sign-in of its own
                if page.get_by_text("Released. Try again.").count():
                    break
                let_go.click()
                expect(let_go.or_(page.get_by_text("Released. Try again."))).to_be_enabled()
            expect(page.get_by_text("Released. Try again.")).to_be_visible()
            page.get_by_role("button", name="Get exact quote").click()
            build = page.get_by_role("button", name="Build Video")
            expect(build).to_be_enabled(timeout=30000)
            build.click()
            row = page.get_by_role("row").filter(has=page.get_by_role("button", name="Open"))
            expect(row).to_have_count(1, timeout=120000)                                                    # finished, and not to be played
            expect(row.get_by_role("button", name="Download")).to_be_disabled()
            row.get_by_role("button", name="Open").click()
            player = page.get_by_role("region", name="Player")
            expect(player).to_contain_text("This video could not be checked, so it stays private.", timeout=120000)
            expect(player).not_to_contain_text("can be missed")
            expect(player.locator("video")).to_have_count(0)
            expect(page.get_by_role("button", name="Download video")).to_be_disabled()
            picture(page, "30-not-checked")
            assert saved == []

            expect(player).to_contain_text("You can check it again after 30 minutes.")
            import content_safety
            content_safety.PATIENCE *= 0                       # the half hour has passed
            says("fine")
            player.get_by_role("button", name="Check again").click()
            expect(player).to_contain_text("Studio is checking this video.")
            picture(page, "31-being-checked")
            expect(player.get_by_role("button", name="Play")).to_be_visible(timeout=120000)
            expect(player).to_contain_text("Something that shows only in between can be missed.")                # ADMIN, Jan 1, 2027: Studio says how it looks
            expect(player).to_contain_text("quiet or unclear speech can be missed too.")                          # and how it listens
            expect(page.get_by_role("button", name="Download video")).to_be_enabled()
            player.get_by_role("button", name="Play").click()
            page.wait_for_function("document.querySelector('video')?.readyState >= 1", timeout=30000)
            for _ in range(60):
                if saved:
                    break
                page.wait_for_timeout(500)
            assert len(saved) == 1, saved                                                                  # only now, and once
            expect(page.get_by_role("heading", name="Kites in the wind")).to_be_visible(timeout=90000)      # the name comes after the check

            says("violence")
            go(page, "Add a logo")
            page.get_by_label("Choose a file").set_input_files({"name": "logo.png", "mimeType": "image/png", "buffer": base.PICTURE})
            make = page.get_by_role("button", name="Make the new video for at most")
            expect(make).to_be_enabled(timeout=30000)
            make.click()
            version = page.get_by_role("region", name="Versions of this video").get_by_role("button", name="Logo")
            expect(version).to_be_visible(timeout=120000)
            version.click()
            expect(player).to_contain_text("Held back by the content check. Picture from 0:00 to 0:19: violence, medium.", timeout=120000)
            expect(player.locator("video")).to_have_count(0)
            expect(player.get_by_role("button", name="Check again")).to_have_count(0)
            expect(page.get_by_role("button", name="Download video")).to_be_disabled()
            picture(page, "32-held-back")
            page.get_by_role("button", name="Sign in again and look at it").click()
            expect(page.get_by_label("Held-back video, private look")).to_be_visible(timeout=60000)
            expect(page.get_by_role("button", name="Download video")).to_be_disabled()
            picture(page, "33-private-look")
            page.get_by_label("Why this is a false alarm").fill("Only kites.")
            release = page.get_by_role("button", name="Release this video")
            expect(release).to_be_disabled()                                                                # not before ADMIN says it was looked at
            page.get_by_label("I have looked at it").check()
            release.click()
            expect(player).to_contain_text("The content check held this back, and the administrator released it.", timeout=60000)
            picture(page, "34-released")
            expect(page.get_by_role("button", name="Download video")).to_be_enabled()
            page.get_by_role("button", name="Original").click()                                            # the original has passed and plays
            page.wait_for_function("document.querySelector('video')?.readyState >= 1", timeout=30000)
            page.wait_for_timeout(2000)
            assert len(saved) == 2, saved                                                                  # the released one comes by itself, once
            browser.close()
        print("OK")
    finally:
        demo.terminate()


if __name__ == "__main__":
    main()
