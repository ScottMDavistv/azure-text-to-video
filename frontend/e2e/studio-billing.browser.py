"""Chromium reads the 5.1 cards from a single authenticated, read-only fixture."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import subprocess
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

PROJECT = "72300000-1234-4abc-8abc-01234567890a"
OWNER = "82300000-1234-4abc-8abc-01234567890a"
SUBSCRIPTION = "92300000-1234-4abc-8abc-01234567890a"
PATH = f"/projects/{PROJECT}/studio-billing"


def card(source, amount):
    checked = datetime.now(timezone.utc) - timedelta(seconds=3)
    stamp = checked.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    fal = source == "fal"
    scope = "test-dev" if fal else SUBSCRIPTION
    kind = "fal-credit" if fal else "azure-month-to-date"
    label = "Dev Fal account" if fal else "Dev subscription"
    value = {"kind": kind, "scope_id": scope, "environment": "dev", "currency": "USD",
             "amount_cents": amount, "checked_at": stamp}
    if not fal:
        value.update(period_start=checked.date().replace(day=1).isoformat(), basis="actual_cost")
    return {"binding": {"kind": kind, "scopeId": scope, "environment": "dev", "scopeLabel": label}, "snapshot": value}


def exercise(browser, origin):
    context = browser.new_context()
    page = context.new_page()
    reads, unexpected = [], []

    def serve(route):
        request = route.request
        url = urlsplit(request.url)
        if f"{url.scheme}://{url.netloc}" != origin:
            unexpected.append(request.url)
            return route.abort()
        if not url.path.startswith("/projects/"):
            return route.continue_()
        if request.method != "GET" or (url.query and (url.path, url.query) != (f"/projects/{PROJECT}/jobs", "history=recent")):
            unexpected.append((request.method, url.path, url.query))
            return route.fulfill(status=405, json={})
        authorization = request.headers.get("authorization")
        if url.path == "/projects/studio-projects":
            return route.fulfill(json={"projects": [{"id": PROJECT, "owner_id": OWNER, "name": "Billing fixture project"}]})
        if url.path == f"/projects/{PROJECT}/jobs":
            return route.fulfill(json={"jobs": [], "next_after": None})
        if url.path in {f"/projects/{PROJECT}/paid-limits", f"/projects/{PROJECT}/limits"}:
            return route.fulfill(status=403, json={})
        if url.path == PATH:
            reads.append(authorization)
            if authorization != "Bearer offline-mocked-account-A":
                return route.fulfill(status=403, json={"message": "private provider error"})
            return route.fulfill(json={
                "project_id": PROJECT, "environment": "dev",
                "fal": card("fal", 0) if len(reads) == 1 else None,
                "azure": None if len(reads) == 1 else card("azure", 2455),
            })
        unexpected.append(request.url)
        return route.fulfill(status=404, json={})

    page.route("**/*", serve)
    page.goto(origin, wait_until="domcontentloaded")
    expect(page.get_by_role("heading", name="Billing summary")).to_have_count(0)
    assert not reads
    page.get_by_role("button", name="Sign in with Microsoft").click()
    picker = page.get_by_role("combobox", name="PROJECT")
    expect(picker.locator(f'option[value="{PROJECT}"]')).to_have_count(1)
    picker.select_option(PROJECT)
    launch = page.get_by_role("button", name="Open Long Video draft")
    launch.click()
    fal = page.get_by_role("region", name="Fal credit remaining")
    azure = page.get_by_role("region", name="Azure spend this month")
    expect(fal).to_contain_text("0.00")
    expect(fal).to_contain_text("Last checked")
    expect(fal).to_contain_text("Dev Fal account")
    expect(azure).to_contain_text("Unavailable")
    assert reads == ["Bearer offline-mocked-account-A"]
    page.get_by_role("button", name="Back to single-clip Studio").click()
    launch.click()
    expect(azure).to_contain_text("24.55")
    expect(azure).to_contain_text("Dev subscription")
    expect(fal).to_contain_text("Unavailable")
    page.evaluate("window.__raceAccount = {name: 'Account B', homeAccountId: 'account-B'}")
    expect(page.get_by_text("Signed in: Account B")).to_be_visible()
    expect(page.get_by_role("heading", name="Billing summary")).to_have_count(0)
    picker.select_option(PROJECT)
    launch.click()
    expect(fal).to_contain_text("Unavailable")
    expect(azure).to_contain_text("Unavailable")
    assert reads == ["Bearer offline-mocked-account-A", "Bearer offline-mocked-account-A", "Bearer offline-mocked-account-B"]
    assert page.get_by_text("private provider error").count() == 0
    assert not unexpected, unexpected
    context.close()


if __name__ == "__main__":
    frontend = Path(__file__).resolve().parents[1]
    env = {**os.environ, "VITE_ENABLE_LONG_VIDEO_DRAFT": "true",
           "VITE_ENABLE_STUDIO_BILLING_READS": "true", "VITE_STUDIO_BILLING_ENV": "dev"}
    server = subprocess.Popen(["node", "e2e/serve-hosted-resume.mjs"], cwd=frontend, env=env,
                              stdout=subprocess.PIPE, text=True)
    try:
        port = int(server.stdout.readline().strip())
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ["CHROMIUM_BIN"])
            exercise(browser, f"http://127.0.0.1:{port}")
            browser.close()
        print("PASS: both 5.1 billing cards read independent, private snapshots; zero, no-data and account switch verified")
    finally:
        server.terminate()
        server.wait(timeout=10)
