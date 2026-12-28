"""5.2.1 Studio Stop rendering walkthrough (ChatGPT v5), loopback and synthetic API only.

- A held Enter key (auto-repeat) never turns the arming press into a confirm.
- A fresh press confirms and sends exactly one bodiless POST.
- A later failed or stale status read never replaces a verified stop.
"""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import subprocess
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


PROJECT = "72300000-1234-4abc-8abc-01234567890a"
OWNER = "82300000-1234-4abc-8abc-01234567890a"
QUOTE = "92300000-1234-4abc-8abc-01234567890a"
QUOTES = f"/projects/{PROJECT}/long-video/quotes"
CANCEL = f"{QUOTES}/{QUOTE}/cancel"
REQUESTED = {"project_id": PROJECT, "quote_id": QUOTE, "state": "cancellation_requested",
             "released_cents": None, "released_seconds": None, "released_shots": None,
             "running_attempts_stopped": False, "submission_authorized": False, "automatic_retry_allowed": False}


def exercise(browser, origin):
    context = browser.new_context()
    page = context.new_page()
    posts, gets, blocked = [], [], []
    status_answers = [(500, {}), (200, {**REQUESTED, "state": "not_cancelled"})]

    def serve(route):
        req = route.request
        url = urlsplit(req.url)
        if f"{url.scheme}://{url.netloc}" != origin:
            blocked.append(req.url)
            return route.abort()
        if not url.path.startswith("/projects/"):
            return route.continue_()
        if req.method == "GET" and url.path == "/projects/studio-projects":
            return route.fulfill(json={"projects": [{"id": PROJECT, "owner_id": OWNER, "name": "Fixture project"}]})
        if req.method == "GET" and url.path == f"/projects/{PROJECT}/jobs":
            return route.fulfill(json={"jobs": [], "next_after": None})
        if req.method == "GET" and url.path in {f"/projects/{PROJECT}/limits", f"/projects/{PROJECT}/paid-limits"}:
            return route.fulfill(status=403, json={})
        if req.method == "POST" and url.path == QUOTES:
            return route.fulfill(status=201, json={
                "state": "quoted", "submission_authorized": False, "profile": "wan26-720p",
                "model_id": "wan26-720p", "endpoint_id": "wan/v2.6/text-to-video", "resolution": "720p",
                "quote_id": QUOTE, "quote_digest": "a" * 64, "project_id": PROJECT, "currency": "USD",
                "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
                "concurrency": 1, "estimated_cents": 600, "quote_ceiling_cents": 600,
                "duration_s": 60, "shot_count": 6,
                "shots": [{"position": i, "duration_s": 10, "estimated_cents": 100} for i in range(1, 7)],
            })
        if req.method == "POST" and url.path == f"{QUOTES}/{QUOTE}/approve":
            return route.fulfill(json={
                "state": "reserved", "quote_id": QUOTE, "reservation_id": QUOTE, "project_id": PROJECT,
                "quote_digest": "a" * 64, "reserved_cents": 600, "reserved_seconds": 60, "shot_count": 6,
                "currency": "USD", "submission_authorized": False})
        if req.method == "POST" and url.path == CANCEL:
            posts.append((req.post_data, req.headers.get("content-type")))
            return route.fulfill(json=REQUESTED)
        if req.method == "GET" and url.path == CANCEL:
            gets.append(url.path)
            status, body = status_answers.pop(0)
            return route.fulfill(status=status, json=body)
        blocked.append((req.method, url.path))
        return route.fulfill(status=500, json={})

    page.route("**/*", serve)
    page.goto(origin, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in with Microsoft").click()
    project = page.get_by_role("combobox", name="PROJECT")
    expect(project.locator(f'option[value="{PROJECT}"]')).to_have_count(1)
    project.select_option(PROJECT)
    page.get_by_role("button", name="Open Long Video draft").click()
    page.get_by_label("Paste shot prompts (one per line)").fill("\n".join(f"Fixture shot {i}" for i in range(1, 7)))
    page.get_by_role("button", name="Add pasted shots").click()
    page.get_by_role("combobox", name="Fal model").select_option("wan26-720p")      # this fixture's model
    page.get_by_role("button", name="Get exact quote").click()
    page.get_by_role("button", name="Approve quote").click()
    expect(page.get_by_role("status").filter(has_text="Quote approved and budget reserved")).to_be_visible()
    page.get_by_role("button", name="Stop this plan…").click()

    # 1. Hold Enter: the first keydown arms; auto-repeats past 600 ms must not confirm.
    stop = page.get_by_role("button", name="Stop rendering")
    stop.focus()
    page.keyboard.down("Enter")
    confirm = page.get_by_role("button", name="Confirm stop")
    expect(confirm).to_be_visible()
    for _ in range(4):
        page.wait_for_timeout(250)
        page.keyboard.down("Enter")      # Playwright marks these as auto-repeat
    page.keyboard.up("Enter")
    page.wait_for_timeout(300)
    assert posts == [], posts
    expect(confirm).to_be_visible()

    # 2. A fresh press confirms and sends exactly one bodiless POST.
    page.keyboard.press("Enter")
    expect(page.get_by_role("status").filter(has_text="Stop recorded")).to_be_visible()
    assert posts == [(None, None)], posts

    # 3. A failed refresh, then a stale "not stopped", never replace the verified stop.
    check = page.get_by_role("button", name="Check stop status")
    check.click()
    expect(page.get_by_role("status").filter(has_text="the stop confirmed earlier still stands")).to_be_visible()
    check.click()
    expect(page.get_by_role("status").filter(has_text="Stop recorded")).to_be_visible()
    expect(page.get_by_role("status").filter(has_text="No stop is recorded")).to_have_count(0)
    assert len(gets) == 2 and len(posts) == 1
    assert not blocked, blocked
    context.close()


if __name__ == "__main__":
    frontend = Path(__file__).resolve().parents[1]
    env = {**os.environ, "VITE_ENABLE_LONG_VIDEO_DRAFT": "true", "VITE_ENABLE_LONG_VIDEO_MODEL_QUOTES": "true"}
    server = subprocess.Popen(["node", "e2e/serve-hosted-resume.mjs"], cwd=frontend, env=env,
                              stdout=subprocess.PIPE, text=True)
    try:
        port = int(server.stdout.readline().strip())
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ["CHROMIUM_BIN"])
            exercise(browser, f"http://127.0.0.1:{port}")
            browser.close()
        print("PASS: held Enter never confirms; a fresh press sends one bodiless stop; a verified stop survives later reads")
    finally:
        server.terminate()
        server.wait(timeout=10)
