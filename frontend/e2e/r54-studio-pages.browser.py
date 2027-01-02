"""Release 5.4: Studio's pages in a real browser, against the synthetic demo on this computer only.

One video is built; then a voice-over in two languages, a logo that keeps it, captions, downloads and the automatic
download. Run:  python frontend/e2e/r54-studio-pages.browser.py [folder for screenshots]"""
import importlib.util
import json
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


def fits(page):
    wide = page.evaluate("document.documentElement.scrollWidth <= innerWidth ? [] : [...document.querySelectorAll('body *')].filter(e => e.getBoundingClientRect().right > innerWidth + 1).map(e => e.tagName + '.' + e.className).slice(0, 8)")
    assert wide == [], wide


def playing(page, seconds):
    page.wait_for_function("document.querySelector('video')?.readyState >= 1", timeout=30000)
    assert abs(page.evaluate("document.querySelector('video').duration") - seconds) < 0.5


ONCE = """async () => {
  const f = await import('/src/filmVersions.mjs'), open = (owner, now) => f.openDownloadLedger({ owner, project: 'test', now })
  const [a, b, other] = [await open('me'), await open('me'), await open('someone else')]
  const ids = Array.from({ length: 1000 }, (_, i) => 'v:' + i)
  const first = await Promise.all([a.baseline('version', ids.slice(0, 450)), b.baseline('version', ids.slice(0, 450))])
  const got = await Promise.all(ids.flatMap(id => [a.claim(id), b.claim(id)]))
  const finished = await Promise.all(ids.flatMap((id, i) => [a.done(id, got[2 * i] ?? 'x'), b.done(id, got[2 * i + 1] ?? 'x')]))
  const later = await open('me', () => Date.now() + 9e9)
  const again = (await Promise.all(ids.map(id => later.claim(id)))).filter(Boolean).length
  const tries = []
  for (let i = 0; i < 5; i++) { const mine = await a.claim('bad'); tries.push(!!mine); await a.release('bad', mine) }
  const asleep = await a.claim('stopped'), blocked = await b.claim('stopped'), taken = await later.claim('stopped')
  await a.release('stopped', asleep)                                       // the first page wakes up late: it gives back and finishes nothing
  const woke = [blocked, !!taken, await a.done('stopped', asleep), await b.claim('stopped'), await later.done('stopped', taken), await later.done('stopped', taken)]
  await a.setOn(false)
  const off = [await b.isOn(), await other.isOn()]
  await b.setOn(true)
  const fresh = await a.baseline('version', ['v:new'])
  return { first: first.filter(Boolean).length, once: got.filter(Boolean).length, finished: finished.filter(Boolean).length, again, tries, woke, off, fresh, isNew: await a.claim('v:new'), stranger: !!await other.claim('v:1') }
}"""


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
            saved = []
            page.on("download", lambda d: saved.append(d.suggested_filename))
            picture(page, "10-new-video")
            menu = page.get_by_role("navigation", name="Studio")
            expect(menu.get_by_role("button", name="Add a logo")).to_be_disabled()                          # nothing to put it on yet
            page.get_by_label("Paste shot prompts (one per line)").fill("A red kite\nA blue kite")
            page.get_by_role("button", name="Add pasted shots").click()
            page.get_by_role("button", name="Get exact quote").click()
            build = page.get_by_role("button", name="Build Video")
            expect(build).to_be_enabled(timeout=30000)
            build.click()
            row = page.get_by_role("row").filter(has=page.get_by_role("button", name="Play"))
            expect(row).to_have_count(1, timeout=120000)
            expect(row).to_contain_text("Kites in the wind", timeout=60000)                                # the name writes itself
            expect(row).to_contain_text("Colored kites rise over a quiet beach. 2 new shots, with sound.")
            for _ in range(60):
                if saved:
                    break
                page.wait_for_timeout(500)
            assert len(saved) == 1, saved                                                                  # finished while Studio is open: downloaded by itself, once
            picture(page, "11-my-videos")

            go(page, "Add a voice-over")
            page.get_by_label("Upload a text file").set_input_files({"name": "script.txt", "mimeType": "text/plain", "buffer": b"Shot 1: Welcome to the beach.\n\nShot 2: The kites are flying & everyone is happy."})
            expect(page.get_by_label("Script", exact=True)).to_have_value("Shot 1: Welcome to the beach.\n\nShot 2: The kites are flying & everyone is happy.")
            page.get_by_role("button", name="Use this script").click()
            page.get_by_label("Arabic", exact=True).check()
            check = page.get_by_role("button", name="Check length and price")
            expect(check).to_be_disabled()                                                                 # nothing unread is ever spoken
            with page.expect_response(lambda r: r.url.endswith("/film-versions") and r.request.method == "POST"):
                page.get_by_role("button", name="Translate", exact=True).click()
            page.route("**/film-versions/*", lambda route: route.abort())                                  # its result cannot be read for a moment
            note = page.get_by_text("Waiting for the translation: Arabic")                                 # 5.4.4: said where the button is
            expect(note).to_be_visible()
            expect(page.get_by_role("cell", name="Translating…")).to_be_visible()
            picture(page, "11b-waiting")
            go(page, "Watch a video")                                                                      # left and opened again, as after a reload
            go(page, "Add a voice-over")
            expect(note).to_be_visible()
            page.unroute("**/film-versions/*")
            assert "Welcome to the beach." in page.get_by_role("textbox", name="Script").input_value()
            expect(page.get_by_label("Arabic, line 1")).to_have_value("[ar] Welcome to the beach.", timeout=90000)
            expect(note).to_have_count(0)
            page.get_by_label("French", exact=True).check()                                                # a translation is ready, but its text cannot be fetched
            page.route("**/film-versions/*/words", lambda route: route.abort())
            page.get_by_role("button", name="Translate", exact=True).click()
            expect(page.get_by_role("alert")).to_be_visible(timeout=90000)
            fill = page.get_by_label("Fill in translations from a file")                                    # so the owner fills in and approves other words
            fill.set_input_files({"name": "f.txt", "mimeType": "text/plain", "buffer": "French\nLine 1: Mon texte.\nLine 2: Le mien aussi.\n".encode()})
            page.get_by_role("button", name="Approve the French translation").click()
            page.unroute("**/film-versions/*/words")
            go(page, "Watch a video")
            go(page, "Add a voice-over")
            expect(page.get_by_text("An older translation arrived and was not used for French")).to_be_visible(timeout=60000)
            expect(page.get_by_label("French, line 1")).to_have_value("Mon texte.")                         # what was approved is what stands there
            expect(page.get_by_label("French, line 2")).to_have_value("Le mien aussi.")
            expect(page.get_by_role("button", name="Approve the French translation")).to_have_count(0)
            page.get_by_label("French", exact=True).uncheck()
            fill = page.get_by_label("Fill in translations from a file")                                    # 5.4.4: one file fills every language
            fill.set_input_files({"name": "t.txt", "mimeType": "text/plain", "buffer": "German\nLine 1: Hallo.\n".encode()})
            expect(page.get_by_role("alert")).to_contain_text("German: no text for")
            expect(page.get_by_label("German", exact=True)).not_to_be_checked()                             # nothing was changed
            fill.set_input_files({"name": "t.txt", "mimeType": "text/plain", "buffer": "German\nLine 1: Hallo.\nLine 2: Alle freuen sich.\n".encode()})
            expect(page.get_by_label("German, line 2")).to_have_value("Alle freuen sich.")
            with page.expect_download() as texts:
                page.get_by_role("button", name="Download all texts").click()
            assert "Hallo." in Path(texts.value.path()).read_text(encoding="utf-8") and "[ar] Welcome" in Path(texts.value.path()).read_text(encoding="utf-8")
            page.get_by_label("German", exact=True).uncheck()
            page.get_by_label("Arabic, line 1").fill("مرحبا بكم في شاطئ Hitech.")
            page.get_by_label("Arabic, line 2").fill("الطائرات الورقية تطير والجميع سعداء.")
            expect(check).to_be_disabled()
            page.get_by_role("button", name="Approve the Arabic translation").click()
            expect(page.get_by_label("Make captions in each language")).not_to_be_checked()                # captions are off by default
            page.get_by_label("Make captions in each language").check()
            check.click()
            expect(page.get_by_label("Voice-over price")).to_contain_text("Most this can cost$", timeout=30000)
            picture(page, "12-voice-over")
            page.get_by_text("English lines", exact=True).click()
            page.get_by_label("English, line 2").fill("The kites are flying. " * 14)                       # an edit takes the price away
            expect(page.get_by_role("button", name="Make the voice-over")).to_have_count(0)
            check.click()
            expect(page.get_by_role("cell", name="1 line is too long")).to_be_visible()
            expect(page.get_by_role("button", name="Make the voice-over")).to_be_disabled()
            page.get_by_role("button", name="Suggest shorter wording, English line 2").click()
            page.get_by_role("button", name="Use the shorter wording").click(timeout=90000)
            expect(page.get_by_label("English, line 2")).to_have_value("Shorter words.")
            check.click()
            lost = []

            def arrives_but_its_answer_does_not(route):
                route.fetch()
                lost.append(json.loads(route.request.post_data)["version_id"])
                route.abort()
            page.route("**/film-versions", lambda route: arrives_but_its_answer_does_not(route) if route.request.method == "POST" else route.continue_())
            page.get_by_role("button", name="Make the voice-over").click()
            go(page, "My videos")                                                                          # away before any answer
            page.wait_for_timeout(1500)
            page.unroute("**/film-versions")
            assert len(lost) == 2 and lost[0] == lost[1], lost                                              # the same operation, asked twice, made once
            go(page, "Watch a video")
            version = page.get_by_role("button", name="With English and Arabic voice-over", exact=True)
            expect(page.get_by_text("Being made.").or_(version).first).to_be_visible()                     # it may be finished already
            expect(version).to_be_visible(timeout=120000)
            version.click()
            playing(page, 20)
            shown = lambda: page.evaluate("[...document.querySelector('video').textTracks].map(t => [t.language, t.mode, [...(t.cues || [])].map(c => c.text)])")      # noqa: E731
            page.wait_for_function("document.querySelector('video').textTracks[0]?.cues?.length === 2")
            assert shown() == [["en", "hidden", ["Welcome to the beach.", "Shorter words."]]], shown()
            page.get_by_role("button", name="Captions off").click()
            assert shown()[0][1] == "showing"
            page.get_by_role("combobox", name="Voice").select_option("ar")
            page.wait_for_function("document.querySelector('video')?.textTracks[0]?.language === 'ar' && document.querySelector('video').textTracks[0].cues?.length === 2", timeout=30000)
            assert "Hitech" in shown()[0][2][0] and shown()[0][1] == "showing"                               # the choice stays with the next language
            page.get_by_role("button", name="Captions on").click()
            assert shown()[0][1] == "hidden"
            with page.expect_download() as got:
                page.get_by_role("button", name="Caption file, Arabic").click()
            assert got.value.suggested_filename == "Kites in the wind Arabic.srt" and "Hitech" in Path(got.value.path()).read_text(encoding="utf-8")
            picture(page, "13-watch")

            go(page, "Add a logo")
            page.get_by_label("Choose a file").set_input_files({"name": "logo.png", "mimeType": "image/png", "buffer": base.PICTURE})
            expect(page.get_by_text("logo.png (320 × 180)")).to_be_visible()
            stage = page.get_by_role("img", name="Your logo as it will look, in the picture")                # 5.5: seen at once, and edited live
            expect(stage).to_be_visible()
            dot = "(c, [x, y]) => [...c.getContext('2d').getImageData(x, y, 1, 1).data.slice(0, 3)]"
            assert stage.evaluate(dot, [1100, 620]) == [200, 40, 40], stage.evaluate(dot, [1100, 620])
            page.get_by_label("Position").select_option("top-left")
            page.wait_for_timeout(200)
            assert stage.evaluate(dot, [1100, 620]) != [200, 40, 40] and stage.evaluate(dot, [150, 90]) == [200, 40, 40]
            page.get_by_role("checkbox", name="Make it white").check()
            expect(page.get_by_text("would be a plain white box")).to_be_visible()
            page.get_by_role("checkbox", name="Make it white").uncheck()
            expect(page.get_by_role("button", name="Make the new video for at most")).to_be_enabled(timeout=30000)      # the price came by itself
            page.get_by_role("textbox", name="Say what you want").fill("Bottom right for the first three seconds, then fade out.")
            page.get_by_role("button", name="Fill in the settings below").click()
            expect(page.get_by_label("Gone by")).to_have_value("0:03", timeout=90000)
            page.get_by_role("checkbox", name="Shot 2").check()                                             # 5.4.4: times from shots
            page.get_by_role("button", name="Use these shots").click()
            expect(page.get_by_label("Appears at")).to_have_value("0:10")
            expect(page.get_by_label("Gone by")).to_have_value("End")
            page.get_by_label("Appears at").fill("0:00")
            page.get_by_label("Gone by").fill("0:03")
            picture(page, "14a-shots")
            page.get_by_role("button", name="Show test pictures").click()
            page.get_by_label("Size, %").fill("22")                                                         # the form stays usable while the pictures are made
            expect(page.get_by_role("button", name="Make the new video for at most")).to_be_enabled(timeout=30000)
            expect(page.get_by_role("img", name="Test picture 1 with the logo")).to_be_visible(timeout=120000)
            expect(page.get_by_text("These test pictures show your settings from before your last change.")).to_be_visible()
            page.get_by_role("button", name="Add another appearance").click()
            page.get_by_role("region", name="Second appearance").get_by_label("Appears at").fill("0:02")
            expect(page.get_by_role("alert")).to_contain_text("Two logos would show at the same time")
            page.get_by_role("region", name="Second appearance").get_by_label("Appears at").fill("0:15")
            expect(page.get_by_label("Logo price")).to_contain_text("Most this can cost", timeout=30000)
            picture(page, "14-logo")
            newer_voice_over(page)
            page.get_by_role("button", name="Make the new video for at most").click()
            both = page.get_by_role("button", name="With English and Arabic voice-over and logo")
            expect(both).to_be_visible(timeout=180000)                                                     # one version with both, made from the original
            both.click()
            playing(page, 20)
            page.get_by_role("button", name="Original", exact=True).click()
            playing(page, 20)
            assert page.evaluate("document.querySelector('video').textTracks.length") == 0
            go(page, "Add a voice-over")                                                                   # a French script, with English added
            page.get_by_label("This script is written in").select_option("fr")
            page.get_by_role("textbox", name="Script").fill("Bienvenue à la plage.")
            page.get_by_role("button", name="Use this script").click()
            page.get_by_label("Arabic", exact=True).uncheck()                                              # the page still has the last voice-over's choices
            page.get_by_label("English", exact=True).check()
            page.get_by_role("button", name="Translate", exact=True).click()
            expect(page.get_by_label("English, line 1")).to_have_value("[en] Bienvenue à la plage.", timeout=90000)
            page.get_by_role("button", name="Approve the English translation").click()
            page.get_by_label("Make captions in each language").uncheck()
            page.get_by_label("Keep the logo from your last version").uncheck()
            page.get_by_role("button", name="Check length and price").click()
            page.get_by_role("button", name="Make the voice-over").click()
            french = page.get_by_role("button", name="With French and English voice-over", exact=True)
            expect(french).to_be_visible(timeout=120000)
            french.click()
            playing(page, 20)
            expect(page.get_by_role("combobox", name="Voice")).to_have_value("fr")
            expect(page.get_by_role("button", name="Captions")).to_have_count(0)                            # none were asked for
            go(page, "Add a voice-over")                                                                   # exactly the same again is never a second one; the page still has it
            page.get_by_label("Keep the logo from your last version").uncheck()
            page.get_by_role("button", name="Check length and price").click()
            expect(page.get_by_text("You already have exactly this voice-over.")).to_be_visible()
            expect(page.get_by_role("button", name="Make the voice-over")).to_be_disabled()
            assert page.evaluate(ONCE) == {"first": 1, "once": 550, "finished": 550, "again": 0, "tries": [True, True, True, False, False], "woke": [None, True, False, None, True, False], "off": [False, True],
                                           "fresh": True, "isNew": None, "stranger": True}
            go(page, "Money and key")
            expect(page.get_by_role("region", name="Money available")).to_be_visible()
            for width in (390, 1100):
                page.set_viewport_size({"width": width, "height": 900})
                for name in ("New video", "My videos", "Watch a video", "Redo some shots", "Add a voice-over", "Add a logo", "Money and key"):
                    go(page, name)
                    page.wait_for_timeout(200)
                    fits(page)
                    if width == 390:
                        picture(page, "narrow-" + name.replace(" ", "-").lower())
            assert len(page.approvals) == 1 and page.problems == [], (page.approvals, page.problems)       # nothing was sent to Fal again
            drafts = "() => Object.keys(sessionStorage).filter(k => k.startsWith('studio.voice-draft.')).length"
            assert page.evaluate(drafts) == 1
            page.reload()                                                                                  # a reload forgets who is signed in, not the draft
            page.get_by_role("button", name="Sign in with Microsoft").click()
            expect(page.get_by_role("button", name="Sign out")).to_be_visible()
            assert page.evaluate(drafts) == 1
            other = page.context.new_page()
            other.goto(origin)
            expect(other.get_by_role("button", name="Sign in with Microsoft")).to_be_visible()
            other.evaluate("() => { sessionStorage.setItem('studio.voice-draft.a.b.c', '{}'); sessionStorage.setItem('studio.voice-drafts-of', JSON.stringify({ who: 'demo-owner', at: Date.now() + 3600000 })) }")
            other.wait_for_timeout(1500)
            assert other.evaluate(drafts) == 1
            page.get_by_role("button", name="Sign out").click()
            page.wait_for_timeout(1000)
            assert page.evaluate(drafts) == 0 and other.evaluate(drafts) == 0                               # signed out in one tab: gone in both
            page.context.close()

            fresh = base.open_long_video(browser, origin)                                                 # another browser: the past is not downloaded
            late = []
            fresh.on("download", lambda d: late.append(d.suggested_filename))
            go(fresh, "My videos")
            expect(fresh.get_by_role("row").filter(has=fresh.get_by_role("button", name="Play"))).to_contain_text("Kites in the wind", timeout=30000)
            fresh.wait_for_timeout(3000)
            assert late == [] and fresh.problems == []
            browser.close()
        print("ok: one video, named by itself and downloaded once; a voice-over with captions in two languages; a logo that keeps it; every page fits a phone")
    finally:
        demo.terminate()
        demo.wait(10)


def newer_voice_over(page):
    """5.5 (R241, WorkSpace's 5.5-V9): a newer voice-over arrives while a price stands on the logo page. That price is gone at
    once, and the button comes back only with a price for the newer one."""
    asked, new = [], "00000000-0000-4000-8000-00000000abcd"

    def listed(route):
        got = route.fetch()
        doc = got.json()
        old = max((v for v in doc["versions"] if v["settings"].get("voice") and v["state"] == "ready"), key=lambda v: v["created_at"])
        voice = {**old["settings"]["voice"], "scene_percent": 40}
        doc["versions"].insert(0, {**old, "version_id": new, "created_at": doc["as_of"], "ended_at": doc["as_of"], "settings": {**old["settings"], "voice": voice}})
        route.fulfill(response=got, json=doc)

    def priced(route):
        asked.append(route.request.post_data_json["voice"]["scene_percent"])
        page.wait_for_timeout(1500)
        route.continue_()
    make = page.get_by_role("button", name="Make the new video for at most")
    expect(make).to_be_enabled(timeout=30000)
    page.route("**/film-versions", lambda r: listed(r) if r.request.method == "GET" else r.continue_())
    page.route("**/film-versions/preview", priced)
    page.evaluate("() => { document.dispatchEvent(new Event('visibilitychange')); window.dispatchEvent(new Event('focus')) }")
    expect(page.get_by_role("button", name="Confirming the price")).to_be_visible(timeout=20000)
    expect(make).to_have_count(0)
    expect(make).to_be_enabled(timeout=30000)
    assert asked and asked[-1] == 40, asked
    page.unroute("**/film-versions")
    page.unroute("**/film-versions/preview")
    page.evaluate("() => { document.dispatchEvent(new Event('visibilitychange')); window.dispatchEvent(new Event('focus')) }")
    expect(page.get_by_role("button", name="Confirming the price")).to_be_visible(timeout=20000)
    expect(make).to_be_enabled(timeout=30000)


if __name__ == "__main__":
    main()
