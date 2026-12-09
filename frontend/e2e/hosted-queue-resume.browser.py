"""Run on a local Chromium with Playwright. All API traffic is a fixture."""
import os
from pathlib import Path
import subprocess
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

PROJECT = "72300000-1234-4abc-8abc-01234567890a"
OWNER = "82300000-1234-4abc-8abc-01234567890a"
JOB = "92300000-1234-4abc-8abc-01234567890a"
DATE = "2026-12-08T22:54:57Z"
PREFIX = "/projects/" + PROJECT
JOB_PATH = PREFIX + "/jobs/" + JOB
BUTTON = "Prepare this job for the approved render"


def case(browser, origin, label, *, error=False, paid=True, owner=OWNER, synthetic=False,
         duration=5, legacy=False):
    status, writes, unexpected = "created", [], []
    context = browser.new_context()
    page = context.new_page()
    page.add_init_script("""window.__raceAccount = {
        homeAccountId: 'fixture-owner', name: 'Fixture Owner',
        username: 'owner@example.test'
    };""")

    def route_request(route):
        nonlocal status
        url = urlsplit(route.request.url)
        if f"{url.scheme}://{url.netloc}" != origin:
            unexpected.append((route.request.method, url.hostname))
            route.abort()
            return
        method, path = route.request.method, url.path
        if not (path == "/projects" or path.startswith("/projects/")):
            route.continue_()
            return
        if method != "GET":
            writes.append((method, path))
        if route.request.headers.get("authorization") != "Bearer offline-mocked-fixture-owner":
            unexpected.append((method, "missing fixture authorization"))
            route.fulfill(status=401, json={"detail": "sign-in required"})
            return
        if method == "GET" and path == "/projects/studio-projects":
            route.fulfill(json={"projects": [{"id": PROJECT, "name": "Fixture project", "owner_id": OWNER}]})
        elif method == "GET" and path in {PREFIX + "/limits", PREFIX + "/paid-limits"}:
            limits = {"project_id": PROJECT, "project_limit_cents": 1000, "project_available_cents": 1000,
                      "global_available_cents": 5000, "available_cents": 1000, "duration_limit_s": 30,
                      "remaining_duration_s": 30, "paid_path_enabled": paid}
            if path.endswith("/paid-limits"):
                if legacy:
                    route.fulfill(status=404, json={"detail": "Optional route not available"})
                    return
                limits["paid_clip_options"] = [{"duration_s": seconds, "estimated_cents": seconds * 10}
                                                for seconds in (5, 10, 15) if paid]
            route.fulfill(json=limits)
        elif method == "GET" and path == PREFIX + "/jobs":
            route.fulfill(json={"jobs": [{"job_id": JOB, "status": status, "created_at": DATE}], "next_after": None})
        elif method == "GET" and path == JOB_PATH:
            route.fulfill(json={"job_id": JOB, "owner_id": owner, "status": status, "prompt": "Fixture street scene",
                                "created_at": DATE, "profile": "synthetic-300s" if synthetic else "wan26-single-5s-720p-v1",
                                "duration_s": 300 if synthetic else duration,
                                "estimated_cents": 0 if synthetic else duration * 10,
                                "draft_version": 1, "prompt_sha256": "a" * 64})
        elif method == "GET" and path == PREFIX + "/studio-admin/access":
            route.fulfill(status=403, json={"detail": "no admin in fixture"})
        elif method == "POST" and path == JOB_PATH + "/queue":
            assert route.request.post_data is None
            if error:
                route.fulfill(status=503, json={"detail": "Fixture ambiguous queue outcome"})
            else:
                status = "queued"
                route.fulfill(json={"job_id": JOB, "status": status, "dispatched": False})
        else:
            unexpected.append((method, path))
            route.fulfill(status=500, json={"detail": "unexpected fixture call"})

    def open_saved():
        page.goto(origin)
        picker = page.get_by_role("combobox", name="PROJECT")
        expect(picker.locator(f'option[value="{PROJECT}"]')).to_have_count(1)
        picker.select_option(PROJECT)
        page.get_by_role("button", name="Open created job " + JOB).click()
        expect(page.get_by_role("region", name="Last confirmed job status")).to_contain_text(JOB)

    page.route("**/*", route_request)
    open_saved()
    assert not writes, writes
    prepare = page.get_by_role("button", name=BUTTON)
    if duration == 10:
        page.get_by_label("Prepare a paid Fal draft").check()
        choice = page.get_by_label("Video duration")
        expect(choice.locator('option[value="10"]')).to_have_count(0 if legacy else 1)
        assert not writes, writes
    if paid and owner == OWNER and not synthetic and (not legacy or duration == 5):
        expect(prepare).to_be_enabled(timeout=4000)
        prepare.click()
        if error:
            expect(page.get_by_text("The job was saved.", exact=False)).to_be_visible()
            open_saved()
            expect(page.get_by_text("Preparing this job is on hold.", exact=False)).to_be_visible()
            expect(prepare).to_have_count(0)
        else:
            expect(page.get_by_text("Ready for the separately approved render.")).to_be_visible()
            expect(prepare).to_have_count(0)
        assert writes == [("POST", JOB_PATH + "/queue")], writes
    else:
        expect(page.get_by_text("Refresh project limits")).to_be_visible()
        expect(prepare).to_have_count(0)
        expect(page.get_by_role("button", name="Retry synthetic queue")).to_have_count(0)
        assert not writes, writes
    assert not unexpected, unexpected
    context.close()
    print("PASS:", label, flush=True)


if __name__ == "__main__":
    frontend = Path(__file__).resolve().parent.parent
    process = subprocess.Popen(["node", "e2e/serve-hosted-resume.mjs"], cwd=frontend, stdout=subprocess.PIPE, text=True)
    try:
        port = int(process.stdout.readline())
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.getenv("CHROMIUM_BINARY", "/usr/bin/chromium"))
            origin = f"http://127.0.0.1:{port}"
            case(browser, origin, "My Jobs opens read-only; one explicit click queues the same job")
            case(browser, origin, "Ambiguous response holds the exact job across reload with no second queue", error=True)
            case(browser, origin, "Paid path disabled: no queue action", paid=False)
            case(browser, origin, "Wrong job owner: no queue action", owner=JOB)
            case(browser, origin, "Reopened synthetic job stays read-only", synthetic=True)
            case(browser, origin, "The current hosted UI offers and can separately queue a 10-second clip", duration=10)
            case(browser, origin, "Rollback UI hides 10 seconds and does not queue a 10-second job",
                 duration=10, legacy=True)
            browser.close()
    finally:
        process.terminate()
        process.wait(timeout=10)
