"""Local Chromium exercises the real Studio and a strict fake 5.0.1 API."""
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

PROJECT = "72300000-1234-4abc-8abc-01234567890a"
OWNER = "82300000-1234-4abc-8abc-01234567890a"
ROOT = "/projects/" + PROJECT
PREVIEW = ROOT + "/long-video/quote"


def scenario(browser, origin):
    requests = []
    unexpected = []
    modes = iter(["ok", "deny", "foreign"])
    context = browser.new_context()
    page = context.new_page()

    def handle(route):
        url = urlsplit(route.request.url)
        if f"{url.scheme}://{url.netloc}" != origin:
            unexpected.append((route.request.method, url.hostname))
            return route.abort()
        if not url.path.startswith("/projects/"):
            return route.continue_()
        method, path = route.request.method, url.path
        if route.request.headers.get("authorization") not in {
            "Bearer offline-mocked-account-A", "Bearer offline-mocked-account-B",
        }:
            unexpected.append((method, path, "authorization"))
            return route.fulfill(status=401, json={})
        if method == "GET" and path == "/projects/studio-projects":
            return route.fulfill(json={"projects": [{"id": PROJECT, "owner_id": OWNER, "name": "Fixture project"}]})
        if method == "GET" and path == ROOT + "/jobs":
            return route.fulfill(json={"jobs": [], "next_after": None})
        if method == "GET" and path in {ROOT + "/paid-limits", ROOT + "/limits"}:
            return route.fulfill(status=403, json={})
        if method == "POST" and path == PREVIEW:
            plan = route.request.post_data_json
            requests.append(plan)
            mode = next(modes)
            if mode == "deny":
                return route.fulfill(status=403, json={"detail": "private fixture body"})
            duration = sum(shot["duration_s"] for shot in plan["shots"])
            expiry = datetime.now(timezone.utc) + timedelta(minutes=7)
            return route.fulfill(json={
                "state": "quote_preview", "submission_authorized": False, "profile": "wan26-720p",
                "project_id": PROJECT if mode == "ok" else OWNER, "currency": "USD",
                "expires_at": expiry.isoformat(), "concurrency": 1, "estimated_cents": 10 * duration,
                "quote_ceiling_cents": 10 * duration, "duration_s": duration, "shot_count": len(plan["shots"]),
                "shots": [{"position": index + 1, "duration_s": row["duration_s"], "estimated_cents": 10 * row["duration_s"]}
                          for index, row in enumerate(plan["shots"])],
            })
        unexpected.append((method, path))
        return route.fulfill(status=500, json={})

    page.route("**/*", handle)
    page.goto(origin, wait_until="domcontentloaded")
    launch = page.get_by_role("button", name="Open Long Video draft")
    expect(launch).to_have_count(0)
    page.get_by_role("button", name="Sign in with Microsoft").click()
    picker = page.get_by_role("combobox", name="PROJECT")
    expect(picker.locator(f'option[value="{PROJECT}"]')).to_have_count(1)
    picker.select_option(PROJECT)
    expect(page.get_by_role("heading", name="Authenticated video request")).to_be_visible()
    launch.click()
    expect(page.get_by_role("heading", name="Long Video")).to_be_visible()
    expect(page.get_by_text("Fal only", exact=True)).to_be_visible()
    for label in ("Fal credit remaining", "Azure spend this month"):
        expect(page.get_by_role("region", name=label)).to_contain_text("Unavailable")
    page.get_by_label("Shared visual brief (optional)").fill("Cool tones")
    page.get_by_label("Paste shot prompts (one per line)").fill("First view\nSecond view")
    page.get_by_role("button", name="Add pasted shots").click()
    page.get_by_role("button", name="Move shot 2 up").click()
    page.get_by_role("combobox", name="Shot 2 duration").select_option("5")
    page.get_by_role("button", name="Get server estimate").click()
    estimate = page.get_by_role("region", name="Server estimate")
    expect(estimate).to_contain_text("$1.50")
    assert requests == [{
        "shared_brief": "Cool tones",
        "shots": [{"prompt": "Second view", "duration_s": 10}, {"prompt": "First view", "duration_s": 5}],
        "concurrency": 1,
    }]
    expect(page.get_by_role("button", name="Approve", exact=True)).to_have_count(0)
    page.get_by_label("Shot 1 prompt").fill("Edited private draft")
    expect(estimate).to_have_count(0)
    page.get_by_role("button", name="Get server estimate").click()
    expect(page.get_by_text("An estimate is available only to the project owner.")).to_be_visible()
    expect(page.get_by_text("private fixture body")).to_have_count(0)
    page.get_by_role("button", name="Get server estimate").click()
    expect(page.get_by_text("Could not verify an estimate. No render was submitted.")).to_be_visible()
    expect(estimate).to_have_count(0)
    page.get_by_role("button", name="Back to single-clip Studio").click()
    expect(page.get_by_role("heading", name="Authenticated video request")).to_be_visible()
    expect(picker).to_have_value(PROJECT)
    launch.click()
    expect(page.get_by_label("Shot 1 prompt")).to_have_value("")
    page.get_by_label("Shot 1 prompt").fill("Draft only for account A")
    page.evaluate("window.__raceAccount = {name: 'Account B', homeAccountId: 'account-B'}")
    expect(page.get_by_text("Signed in: Account B")).to_be_visible()
    expect(page.get_by_role("heading", name="Long Video")).to_have_count(0)
    expect(picker).to_have_value("")
    assert page.evaluate("JSON.stringify({...localStorage,...sessionStorage}).includes('Draft only for account A')") is False
    assert not unexpected, unexpected
    assert len(requests) == 3
    context.close()


if __name__ == "__main__":
    frontend = Path(__file__).resolve().parents[1]
    process = subprocess.Popen(["node", "e2e/serve-hosted-resume.mjs"], cwd=frontend,
        env={**os.environ, "VITE_ENABLE_LONG_VIDEO_DRAFT": "true"}, stdout=subprocess.PIPE, text=True)
    try:
        port = int(process.stdout.readline().strip())
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM_BIN", "/usr/bin/chromium"))
            scenario(browser, "http://127.0.0.1:" + str(port))
            browser.close()
        print("PASS: real Studio Long Video draft, preview fencing, same single-clip view, account isolation")
    finally:
        process.terminate()
        process.wait(timeout=10)
