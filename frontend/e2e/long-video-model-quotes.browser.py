"""5.1 Studio exact-model quote walkthrough, with loopback and synthetic API only."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import subprocess
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


PROJECT = "72300000-1234-4abc-8abc-01234567890a"
OWNER = "82300000-1234-4abc-8abc-01234567890a"
QUOTES = f"/projects/{PROJECT}/long-video/quotes"
MODELS = {
    "wan26-720p": ("92300000-1234-4abc-8abc-01234567890a", "a" * 64, "wan/v2.6/text-to-video"),
    "wan27-720p-fixture": ("92300000-1234-4abc-8abc-01234567890b", "b" * 64, "fal-ai/wan/v2.7/text-to-video"),
}


def exercise(browser, origin):
    context = browser.new_context()
    page = context.new_page()
    minted, approvals, blocked = [], [], []

    def serve(route):
        req = route.request
        url = urlsplit(req.url)
        if f"{url.scheme}://{url.netloc}" != origin:
            blocked.append(req.url)
            return route.abort()
        if not url.path.startswith("/projects/"):
            return route.continue_()
        assert req.headers.get("authorization") == "Bearer offline-mocked-account-A"
        if req.method == "GET" and url.path == "/projects/studio-projects":
            return route.fulfill(json={"projects": [{"id": PROJECT, "owner_id": OWNER, "name": "Fixture project"}]})
        if req.method == "GET" and url.path == f"/projects/{PROJECT}/jobs":
            return route.fulfill(json={"jobs": [], "next_after": None})
        if req.method == "GET" and url.path in {f"/projects/{PROJECT}/limits", f"/projects/{PROJECT}/paid-limits"}:
            return route.fulfill(status=403, json={})
        if req.method == "POST" and url.path == QUOTES:
            plan = req.post_data_json
            model = plan["model_id"]
            minted.append(plan)
            quote_id, digest, endpoint = MODELS[model]
            return route.fulfill(status=201, json={
                "state": "quoted", "submission_authorized": False, "profile": model,
                "model_id": model, "endpoint_id": endpoint, "resolution": "720p",
                "quote_id": quote_id, "quote_digest": digest, "project_id": PROJECT, "currency": "USD",
                "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
                "concurrency": 1, "estimated_cents": 600, "quote_ceiling_cents": 600,
                "duration_s": 60, "shot_count": 6,
                "shots": [{"position": i, "duration_s": 10, "estimated_cents": 100} for i in range(1, 7)],
            })
        fixture_id, digest, _ = MODELS["wan27-720p-fixture"]
        if req.method == "POST" and url.path == f"{QUOTES}/{fixture_id}/approve":
            approvals.append((url.path, req.post_data_json))
            return route.fulfill(json={
                "state": "reserved", "quote_id": fixture_id, "reservation_id": fixture_id,
                "project_id": PROJECT, "quote_digest": digest, "reserved_cents": 600,
                "reserved_seconds": 60, "shot_count": 6, "currency": "USD", "submission_authorized": False,
            })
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
    quote = page.get_by_role("region", name="Server estimate")
    request = page.get_by_role("button", name="Get exact quote")
    approve = page.get_by_role("button", name="Approve quote")
    page.get_by_role("combobox", name="Fal model").select_option("wan26-720p")      # this fixture's first model
    request.click()
    expect(quote).to_contain_text("$6.00")
    expect(quote).to_contain_text(MODELS["wan26-720p"][0])
    expect(approve).to_be_visible()
    page.get_by_role("combobox", name="Fal model").select_option("wan27-720p-fixture")
    expect(approve).to_have_count(0)
    expect(quote).to_have_count(0)
    assert not approvals
    request.click()
    expect(quote).to_contain_text("$6.00")
    expect(quote).to_contain_text(MODELS["wan27-720p-fixture"][0])
    assert len(minted) == 2 and minted[0]["shots"] == minted[1]["shots"]
    assert [doc["model_id"] for doc in minted] == list(MODELS)
    approve.click()
    expect(page.get_by_role("status").filter(has_text="Quote approved and budget reserved")).to_be_visible()
    expect(approve).to_have_count(0)
    assert approvals == [(f"{QUOTES}/{MODELS['wan27-720p-fixture'][0]}/approve", {"quote_digest": "b" * 64})]
    assert not blocked, blocked
    context.close()


if __name__ == "__main__":
    frontend = Path(__file__).resolve().parents[1]
    env = {**os.environ, "VITE_ENABLE_LONG_VIDEO_DRAFT": "true", "VITE_ENABLE_LONG_VIDEO_MODEL_QUOTES": "true",
           "VITE_ENABLE_LONG_VIDEO_FIXTURE_MODEL": "true"}
    server = subprocess.Popen(["node", "e2e/serve-hosted-resume.mjs"], cwd=frontend, env=env,
                              stdout=subprocess.PIPE, text=True)
    try:
        port = int(server.stdout.readline().strip())
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ["CHROMIUM_BIN"])
            exercise(browser, f"http://127.0.0.1:{port}")
            browser.close()
        print("PASS: same-price model change invalidates the old quote; only the new exact quote can be approved")
    finally:
        server.terminate()
        server.wait(timeout=10)
