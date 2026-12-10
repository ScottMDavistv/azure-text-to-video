"""Release 4.6 two-way API compatibility, rendered in a local Chromium.

Every API response is an offline fixture served by page.route. Nothing reaches
Azure, Entra or Fal; auth is the e2e fakeAuth alias. Usage:

  python e2e/compat-44-46.browser.py [path-to-4.4-frontend]

Without the 4.4 frontend path, the "4.4 Studio" cases are reported Not Run.
"""
import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from playwright.sync_api import expect, sync_playwright

P1 = "72300000-1234-4abc-8abc-01234567890a"
P2 = "72300000-1234-4abc-8abc-0123456789bb"
OWNER = "82300000-1234-4abc-8abc-01234567890a"
STATES = ["created", "queued", "processing", "completed", "failed", "cancelled"]
LIMITS = {"project_limit_cents": 1000, "project_available_cents": 1000, "global_available_cents": 5000,
          "available_cents": 1000, "duration_limit_s": 30, "remaining_duration_s": 30,
          "paid_path_enabled": False}
ACCOUNT = {"account-A": [P1, P2], "account-B": [P2]}


def jid(project, n):
    return f"9{'1' if project == P1 else '2'}300000-1234-4abc-8abc-{n:012d}"


def make_jobs():
    jobs = {P1: [], P2: []}
    for n in range(1, 31):  # 30 jobs: legacy needs two pages, recent needs a "before" page
        jobs[P1].append({"job_id": jid(P1, n), "status": STATES[n % len(STATES)],
                         "created_at": f"2026-12-08T10:{n:02d}:00.000000Z"})
    jobs[P1].append({"job_id": jid(P1, 99), "status": "draft", "created_at": "2026-12-08T11:00:00.000000Z"})
    jobs[P2] = [{"job_id": jid(P2, n), "status": "completed",
                 "created_at": f"2026-12-08T09:0{n}:00.000000Z"} for n in (1, 2)]
    return jobs


def rank(item):
    return item["created_at"].translate(str.maketrans("", "", "-T:.Z")) + "-" + item["job_id"]


class Api:
    """mode: api46 (new API), api44 (rolled-back API ignores new params),
    gw44 (rolled-back gateway rejects unknown params with 400)."""

    def __init__(self, mode, *, limits_extra=False, create_status=None):
        self.mode, self.limits_extra, self.create_status = mode, limits_extra, create_status
        self.jobs = make_jobs()
        self.calls, self.writes, self.unexpected = [], [], []

    def visible(self, project):
        return [j for j in self.jobs[project] if j["status"] != "draft"]

    def legacy_page(self, project, after):
        rows = sorted(self.visible(project), key=lambda j: j["job_id"])
        if after:
            rows = [j for j in rows if j["job_id"] > after]
        page = rows[:25]
        return {"jobs": page, "next_after": page[-1]["job_id"] if len(rows) > 25 else None}

    def handle(self, route, account):
        url = urlsplit(route.request.url)
        method, path = route.request.method, url.path
        if not path.startswith("/projects"):
            route.continue_()
            return
        query = parse_qsl(url.query, keep_blank_values=True)
        self.calls.append((account, method, path, url.query))
        if route.request.headers.get("authorization") != "Bearer offline-mocked-" + account:
            self.unexpected.append(("auth", path))
            route.fulfill(status=401, json={"detail": "sign-in required"})
            return
        allowed = ACCOUNT[account]
        if method == "GET" and path == "/projects/studio-projects":
            route.fulfill(json={"projects": [{"id": p, "name": "Fixture " + p[-2:], "owner_id": OWNER}
                                             for p in allowed]})
            return
        parts = path.split("/")
        project = parts[2] if len(parts) > 2 else None
        if project not in allowed:
            route.fulfill(status=403, json={"detail": "Project access denied"})
            return
        if method == "GET" and parts[3:] == ["limits"]:
            body = {"project_id": project, **LIMITS}
            if self.limits_extra:
                body["reserved_cents"] = 0
            route.fulfill(json=body)
        elif method == "GET" and parts[3:] == ["jobs"]:
            self.history(route, project, query)
        elif method == "GET" and len(parts) == 5 and parts[3] == "jobs":
            found = next((j for j in self.jobs[project] if j["job_id"] == parts[4]), None)
            if not found:
                route.fulfill(status=404, json={"detail": "Not found"})
                return
            route.fulfill(json={**found, "owner_id": OWNER, "prompt": "Fixture prompt",
                                "profile": "synthetic-300s", "duration_s": 300, "estimated_cents": 0,
                                "draft_version": 1, "prompt_sha256": "a" * 64})
        elif method == "GET" and parts[3:] == ["studio-admin", "access"]:
            route.fulfill(status=403, json={"detail": "no admin"})
        elif method == "POST" and parts[3:] == ["jobs"]:
            self.writes.append((method, path))
            route.fulfill(status=self.create_status or 500, json={"detail": "Fixture creation response"})
        else:
            self.unexpected.append((method, path, url.query))
            route.fulfill(status=500, json={"detail": "unexpected fixture call"})

    def history(self, route, project, query):
        keys = [k for k, _ in query]
        params = dict(query)
        modern = bool(set(keys) & {"history", "before", "resume"})
        if not modern:
            if len(keys) != len(set(keys)) or not set(keys) <= {"after"}:
                route.fulfill(status=400, json={"detail": "Invalid job history query"})
                return
            route.fulfill(json=self.legacy_page(project, params.get("after")))
            return
        if self.mode == "gw44":
            route.fulfill(status=400, json={"detail": "Bad request."})
            return
        if self.mode == "api44":
            # The rolled-back API ignores unknown parameters.
            route.fulfill(json=self.legacy_page(project, params.get("after")))
            return
        if (params.get("history") != "recent" or "after" in params or len(keys) != len(set(keys))
                or not set(keys) <= {"history", "before", "resume"} or "resume" in params):
            route.fulfill(status=400, json={"detail": "Invalid job history query"})
            return
        rows = sorted(self.visible(project), key=rank, reverse=True)
        if "before" in params:
            rows = [j for j in rows if rank(j) < params["before"]]
        route.fulfill(json={"jobs": rows[:26], "next_scan": None})


class Studio:
    def __init__(self, directory):
        self.process = subprocess.Popen(["node", "e2e/serve-hosted-resume.mjs"], cwd=directory,
                                        stdout=subprocess.PIPE, text=True)
        self.origin = f"http://127.0.0.1:{int(self.process.stdout.readline())}"

    def close(self):
        self.process.terminate()
        self.process.wait(timeout=10)


RESULTS = []


def run_case(name, fn, *args):
    try:
        fn(*args)
        RESULTS.append((name, "PASS", ""))
        print("PASS:", name, flush=True)
    except Exception as error:  # report every case
        RESULTS.append((name, "FAIL", str(error).splitlines()[0][:300]))
        print("FAIL:", name, "-", str(error).splitlines()[0][:300], flush=True)


def open_page(browser, studio, api, account="account-A"):
    context = browser.new_context()
    page = context.new_page()
    state = {"account": account}
    page.add_init_script("window.__raceAccount = " + json.dumps(
        {"homeAccountId": account, "name": account, "username": account + "@example.test"}))
    page.route("**/*", lambda route: api.handle(route, state["account"]))
    page.goto(studio.origin)
    return context, page, state


def pick(page, project):
    picker = page.get_by_role("combobox", name="PROJECT")
    expect(picker.locator(f'option[value="{project}"]')).to_have_count(1)
    picker.select_option(project)


def my_jobs(page):
    return page.get_by_role("region", name="My Jobs")


def job_buttons(page):
    return my_jobs(page).get_by_role("button", name="Open ")


def history_calls(api, project):
    return [c for c in api.calls if c[1] == "GET" and c[2] == f"/projects/{project}/jobs"]


def case_paging(browser, studio, mode, new_studio):
    api = Api(mode)
    context, page, _ = open_page(browser, studio, api)
    pick(page, P1)
    expect(job_buttons(page)).to_have_count(25)
    page.get_by_role("button", name="Next page").click()
    expect(job_buttons(page)).to_have_count(5)
    page.get_by_role("button", name="First page").click()
    expect(job_buttons(page)).to_have_count(25)
    queries = [c[3] for c in history_calls(api, P1)]
    if not new_studio:
        assert all(q == "" or q.startswith("after=") for q in queries), queries
    elif mode == "api46":
        assert queries[0] == "history=recent" and any(q.startswith("history=recent&before=") for q in queries), queries
    elif mode == "gw44":
        assert queries[:2] == ["history=recent", ""] and any(q.startswith("after=") for q in queries), queries
    else:
        assert queries[0] == "history=recent" and any(q.startswith("after=") for q in queries), queries
    assert not any("resume=" in q for q in queries), queries
    assert not api.writes and not api.unexpected, (api.writes, api.unexpected)
    context.close()


def case_states_and_refresh(browser, studio, mode, new_studio):
    api = Api(mode)
    context, page, _ = open_page(browser, studio, api)
    pick(page, P1)
    expect(job_buttons(page)).to_have_count(25)
    for state in STATES:
        expect(my_jobs(page).get_by_role("button", name=f"Open {state} job ").first).to_be_visible()
    expect(my_jobs(page).get_by_role("button", name="Open draft job ")).to_have_count(0)
    before = len(history_calls(api, P1))
    # UUID sorts first for the legacy RowKey page and time sorts first for recent.
    newest = {"job_id": jid(P1, 0), "status": "queued", "created_at": "2026-12-08T12:00:00.000000Z"}
    api.jobs[P1].append(newest)
    page.get_by_role("button", name="Refresh jobs").click()
    expect(page.get_by_role("button", name=f"Open queued job {newest['job_id']}")).to_have_count(1)
    assert len(history_calls(api, P1)) > before
    assert not api.writes and not api.unexpected, (api.writes, api.unexpected)
    context.close()


def case_limits(browser, studio, mode, extra):
    api = Api(mode, limits_extra=extra)
    context, page, _ = open_page(browser, studio, api)
    pick(page, P1)
    limits = page.get_by_role("region", name="Project paid limits")
    if extra:
        expect(limits).to_contain_text("Project limits could not be verified.")
    else:
        expect(limits).to_contain_text("Remaining paid-duration allowance")
        expect(limits).to_contain_text("30 seconds")
    assert not api.writes and not api.unexpected, (api.writes, api.unexpected)
    context.close()


def case_project_switch(browser, studio, mode):
    api = Api(mode)
    context, page, _ = open_page(browser, studio, api)
    pick(page, P1)
    expect(job_buttons(page)).to_have_count(25)
    mark = len(api.calls)
    pick(page, P2)
    expect(job_buttons(page)).to_have_count(2)
    expect(my_jobs(page)).not_to_contain_text(jid(P1, 1)[:8] + "-never")
    for button in job_buttons(page).all():
        assert P2[:2] and "92300000" in button.get_attribute("aria-label"), button.get_attribute("aria-label")
    late = [c for c in api.calls[mark:] if f"/projects/{P1}/" in c[2]]
    assert not late, late
    assert not api.writes and not api.unexpected, (api.writes, api.unexpected)
    context.close()


def case_restore_and_account_switch(browser, studio, mode):
    api = Api(mode)
    context, page, state = open_page(browser, studio, api)
    pick(page, P2)
    target = jid(P2, 2)
    page.get_by_role("button", name=f"Open completed job {target}").click()
    expect(page.get_by_role("region", name="Last confirmed job status")).to_contain_text(target)
    page.reload()
    # Restore after an authorized project-list refresh, read-only.
    expect(page.get_by_role("region", name="Last confirmed job status")).to_contain_text(target)
    assert page.get_by_role("combobox", name="PROJECT").input_value() == P2
    # Switch account in the same tab: account-B may see P2 but the saved hint
    # is keyed to account-A and must not be restored for B.
    state["account"] = "account-B"
    page.add_init_script("window.__raceAccount = " + json.dumps(
        {"homeAccountId": "account-B", "name": "B", "username": "b@example.test"}))
    mark = len(api.calls)
    page.reload()
    picker = page.get_by_role("combobox", name="PROJECT")
    expect(picker.locator(f'option[value="{P2}"]')).to_have_count(1)
    expect(picker.locator(f'option[value="{P1}"]')).to_have_count(0)
    page.wait_for_timeout(500)
    status = page.get_by_role("region", name="Last confirmed job status")
    expect(status).to_contain_text("No authorized job in this session.")
    expect(status).not_to_contain_text(target)
    assert picker.input_value() == "", picker.input_value()
    b_calls = api.calls[mark:]
    assert all(c[0] == "account-B" for c in b_calls), b_calls
    assert not any(target in c[2] for c in b_calls), b_calls
    assert not api.writes and not api.unexpected, (api.writes, api.unexpected)
    context.close()


def case_creation_outcome(browser, studio, mode, status):
    api = Api(mode, create_status=status)
    context, page, _ = open_page(browser, studio, api)
    pick(page, P1)
    expect(job_buttons(page)).to_have_count(25)
    page.get_by_label("Video prompt").fill("A quiet harbour at dawn")
    page.get_by_role("button", name="Submit authenticated job").click()
    if status == 503:
        expect(page.get_by_role("button", name="Creation outcome unknown")).to_be_disabled()
        expect(page.get_by_text("Do not submit again", exact=False).first).to_be_visible()
    else:
        expect(page.get_by_role("button", name="Submit authenticated job")).to_be_enabled()
        expect(page.get_by_role("button", name="Creation outcome unknown")).to_have_count(0)
    page.wait_for_timeout(500)
    assert api.writes == [("POST", f"/projects/{P1}/jobs")], api.writes
    assert not api.unexpected, api.unexpected
    context.close()


def suite(browser, studio, label, new_studio, modes):
    for mode in modes:
        tag = f"{label} × {mode}"
        run_case(f"COMPAT-PAGE {tag}: My Jobs paging, next/first", case_paging, browser, studio, mode, new_studio)
        run_case(f"COMPAT-STATES {tag}: all job states, draft hidden, refresh re-reads", case_states_and_refresh,
                 browser, studio, mode, new_studio)
        run_case(f"COMPAT-LIMITS {tag}: exact legacy limits accepted", case_limits, browser, studio, mode, False)
        run_case(f"COMPAT-LIMITS-EXTRA {tag}: extra limits field held", case_limits, browser, studio, mode, True)
        run_case(f"COMPAT-SWITCH-PROJECT {tag}: no cross-project reads after switch", case_project_switch,
                 browser, studio, mode)
        if new_studio:
            run_case(f"COMPAT-RESTORE {tag}: project/job restore; account switch drops it", case_restore_and_account_switch,
                     browser, studio, mode)
        run_case(f"COMPAT-NOWRITE {tag}: 422 is a definite refusal, one POST", case_creation_outcome,
                 browser, studio, mode, 422)
        run_case(f"COMPAT-UNKNOWN {tag}: 503 is outcome unknown, one POST, no retry", case_creation_outcome,
                 browser, studio, mode, 503)


if __name__ == "__main__":
    here = Path(__file__).resolve().parent.parent
    old = sys.argv[1] if len(sys.argv) > 1 else None
    binary = os.getenv("CHROMIUM_BINARY", "/usr/bin/chromium")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=binary)
        studio = Studio(here)
        try:
            suite(browser, studio, "4.6 Studio", True, ["api46", "api44", "gw44"])
        finally:
            studio.close()
        if old:
            studio = Studio(old)
            try:
                suite(browser, studio, "4.4 Studio", False, ["api46"])
            finally:
                studio.close()
        else:
            RESULTS.append(("4.4 Studio × api46", "NOT RUN", "no 4.4 frontend path given"))
        browser.close()
    failed = [r for r in RESULTS if r[1] == "FAIL"]
    print(json.dumps({"passed": sum(r[1] == "PASS" for r in RESULTS), "failed": len(failed),
                      "not_run": sum(r[1] == "NOT RUN" for r in RESULTS)}))
    sys.exit(1 if failed else 0)
