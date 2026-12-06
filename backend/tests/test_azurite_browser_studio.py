"""Real Chromium -> studio -> project API -> Azurite/FFmpeg, with test identity."""
import os
import re
import select
import shutil
import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from threading import Event

import pytest
import uvicorn

import project_video_routes
import storage
import synthetic_worker_cli
import video_routes
from main import app
from project_access import Actor
from project_models import Project, ProjectRole
from project_oidc import ProjectIdentityError
from project_security import require_project_role
from project_store import add_membership, create_project
from synthetic_job_renderer import SyntheticRenderError, render_scene_plan
from test_azurite_synthetic_journey import journey  # noqa: F401 - shared emulator fixture

pytestmark = pytest.mark.skipif(
    os.getenv("AZURITE_BROWSER_TEST") != "1",
    reason="Opt in with local Azurite, Chromium, Playwright, and FFmpeg",
)
FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
USER_ID = "c7e6a845-cb0c-468c-9a18-1e9df0b20545"


@pytest.fixture
def studio(journey, monkeypatch, request):
    from playwright.sync_api import sync_playwright

    _, base, table, queue, container = journey
    project_id = base.split("/")[2]
    use_picker = bool(getattr(request, "param", False))
    create_project(table, Project(project_id, "Local test project", USER_ID))
    add_membership(table, project_id, USER_ID, ProjectRole.OWNER)

    def verify_fixture(token, _table):
        if token != "offline-mocked-account-A":
            raise ProjectIdentityError("Unknown local test identity")
        return Actor(USER_ID, True)

    monkeypatch.setattr(project_video_routes, "verify_project_token", verify_fixture)
    monkeypatch.setattr(project_video_routes, "require_project_role", require_project_role)
    monkeypatch.setattr(storage, "get_jobs_table_client", lambda: table)
    monkeypatch.setattr(storage, "get_credential", lambda: None)
    monkeypatch.setenv("ENABLE_VIDEO_DOWNLOADS", "true")
    monkeypatch.setenv("ENABLE_STUDIO_PROJECT_PICKER", str(use_picker).lower())

    class LocalBlobService:
        def __init__(self, **_kwargs):
            pass

        def get_blob_client(self, *, container, blob):
            assert container == local_container.container_name
            return local_container.get_blob_client(blob)

    local_container = container
    monkeypatch.setenv("AZURE_BLOB_CONTAINER", container.container_name)
    monkeypatch.setattr(video_routes, "BlobServiceClient", LocalBlobService)

    # Socket reservation avoids hard-coded API ports or accidentally talking
    # to a running service. Only frontend and API loopback ports are exposed.
    with socket.socket() as listener, ThreadPoolExecutor(max_workers=1) as pool:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        api = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        running = pool.submit(api.run, sockets=[listener])
        try:
            with subprocess.Popen(
                ["node", "e2e/serve-synthetic-studio.mjs", str(port)],
                cwd=FRONTEND, stdout=subprocess.PIPE, text=True,
                env=dict(os.environ, VITE_ENABLE_STUDIO_PROJECT_PICKER=str(use_picker).lower()),
            ) as frontend:
                try:
                    assert select.select([frontend.stdout], [], [], 20)[0], "Vite did not start"
                    frontend_port = int(frontend.stdout.readline())
                    with sync_playwright() as pw:
                        chrome = os.getenv("CHROME_BIN") or shutil.which("chromium")
                        browser = pw.chromium.launch(executable_path=chrome)
                        try:
                            page = browser.new_page(accept_downloads=True)
                            page.goto(f"http://127.0.0.1:{frontend_port}")
                            page.get_by_role("button", name="Sign in with Microsoft").click()
                            page.get_by_text("Signed in: Account A").wait_for()
                            if use_picker:
                                page.get_by_role("combobox", name="Project", exact=True).select_option(label="Local test project")
                                assert page.get_by_label("Authorized project ID").count() == 0
                            else:
                                page.get_by_label("Authorized project ID").fill(project_id)
                            yield page, base, table, queue, container
                        finally:
                            browser.close()
                finally:
                    frontend.terminate()
                    frontend.wait(timeout=10)
        finally:
            api.should_exit = True
            running.result(timeout=10)


def job_status(page):
    return page.get_by_role("region", name="Last confirmed job status").get_by_role("status")


def submit_prompt(page, base, table, *, queue_status=200):
    from playwright.sync_api import expect

    prompt = "Morning light over a lake"
    page.get_by_label("Video prompt").fill(prompt)
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(base)) as created:
        page.get_by_role("button", name="Submit authenticated job").click()
    assert created.value.status == 201
    job = created.value.json()
    assert job["prompt"] == prompt and job["status"] == "draft"
    # R4 A22: the draft is reviewed and confirmed before anything is queued.
    expect(page.get_by_role("heading", name="Review your request")).to_be_visible()
    assert table.get_entity("video", job["job_id"]).get("dispatchAttempts") is None
    with (
        page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/confirm")) as confirmed,
        page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/queue")) as queued,
    ):
        page.get_by_role("button", name="Confirm prompt, duration and estimate").click()
    assert confirmed.value.status == 200
    assert queued.value.status == queue_status
    expect(job_status(page)).to_have_text("Status: queued")
    row = table.get_entity("video", job["job_id"])
    assert row["createdBy"] == USER_ID
    assert row["projectId"] == base.split("/")[2]
    assert row["dispatchAttempts"] == 1
    return job["job_id"]


@pytest.mark.parametrize("studio", [False, True], indirect=True, ids=["legacy-project", "project-picker"])
def test_studio_plays_and_downloads_private_worker_artifact(studio, tmp_path):
    from playwright.sync_api import expect

    page, base, table, queue, container = studio
    job_id = submit_prompt(page, base, table)
    assert len(queue.peek_messages()) == 1

    release = Event()

    def render(plan):
        # The real worker claims the job before this barrier. Let the browser
        # observe processing via normal API polling before FFmpeg can finish.
        if not release.wait(20):
            raise TimeoutError("Browser did not observe processing")
        return render_scene_plan(plan)

    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(synthetic_worker_cli.run_once, renderer=render)
        try:
            expect(job_status(page)).to_have_text("Status: processing", timeout=12000)
            expect(page.get_by_role("button", name="Retrieve private MP4")).to_have_count(0)
        finally:
            release.set()
        assert worker.result(timeout=90)["result"]["status"] == "completed"

    expect(job_status(page)).to_have_text("Status: completed", timeout=15000)
    video_path = f"{base}/{job_id}/video"
    with page.expect_response(lambda r: r.url.endswith(video_path)) as response:
        page.get_by_role("button", name="Retrieve private MP4").click()
    assert response.value.status == 200
    assert response.value.headers["content-type"] == "video/mp4"
    assert response.value.headers["cache-control"] == "private, no-store"
    assert page.request.get(page.url.rstrip("/") + video_path).status == 401
    video = page.locator("video")
    expect(video).to_have_attribute("src", re.compile(r"^blob:"))
    video.evaluate("(video) => { video.muted = true; return video.play(); }")
    page.wait_for_function("document.querySelector('video').currentTime > 0")
    duration = video.evaluate("(video) => video.duration")
    assert abs(duration - 300) <= 0.6
    link = page.get_by_role("link", name="Download authorized MP4")
    with page.expect_download() as download:
        link.click()
    assert download.value.suggested_filename == f"{job_id}.mp4"
    path = tmp_path / "download.mp4"
    download.value.save_as(path)
    # Synthetic attempts write an attempt-specific name recorded on the job
    # row (video_routes.get_video_resource uses the same manifest name).
    blob_name = table.get_entity("video", job_id)["blobName"]
    blob = container.get_blob_client(blob_name)
    assert path.read_bytes() == blob.download_blob().readall()
    print(f"Browser played a {duration:.3f}s private MP4 and downloaded identical bytes")


def test_studio_shows_safe_worker_failure_without_video(studio):
    from playwright.sync_api import expect

    page, base, table, _, container = studio
    job_id = submit_prompt(page, base, table)

    def fail_ffmpeg(args, **kwargs):
        assert args[0] == "ffmpeg"
        return subprocess.run(["ffmpeg", "-invalid-studio-test-option"], **kwargs)

    # The attempt-based worker records a render failure as RenderFailed and
    # raises AttemptHeld (worker.process_attempted_synthetic_job).
    from synthetic_attempts import AttemptHeld
    with pytest.raises((SyntheticRenderError, AttemptHeld)):
        synthetic_worker_cli.run_once(renderer=partial(render_scene_plan, runner=fail_ffmpeg))
    row = table.get_entity("video", job_id)
    assert row["status"] == "failed" and row["errorType"] == "RenderFailed"
    expect(job_status(page)).to_have_text("Status: failed", timeout=12000)
    expect(page.get_by_role("alert")).to_have_text("The job failed. Review server-side evidence before retrying.")
    expect(page.get_by_text("SyntheticRenderError")).to_have_count(0)
    expect(page.get_by_role("button", name="Retrieve private MP4")).to_have_count(0)
    expect(page.get_by_role("link", name="Download authorized MP4")).to_have_count(0)
    expect(page.locator("video")).to_have_count(0)
    assert list(container.list_blob_names()) == []


def test_studio_queue_retry_preserves_dispatch_lease(studio, monkeypatch):
    from playwright.sync_api import expect

    page, base, table, queue, _ = studio
    send = queue.send_message

    def lose_ack(payload):
        send(payload)
        raise ConnectionError("Test fixture lost acknowledgement")

    monkeypatch.setattr(queue, "send_message", lose_ack)
    job_id = submit_prompt(page, base, table, queue_status=503)
    retry = page.get_by_role("button", name="Retry synthetic queue")
    expect(retry).to_be_enabled()
    with page.expect_response(lambda r: r.url.endswith(f"{base}/{job_id}/queue")) as response:
        retry.click()
    assert response.value.status == 409
    assert table.get_entity("video", job_id)["dispatchAttempts"] == 1
    assert len(queue.peek_messages()) == 1
    expect(page.get_by_text("Test fixture lost acknowledgement")).to_have_count(0)


def install_status_fixture(page, terminal=None):
    """Fault-inject status only; submission and queue requests remain real."""
    page.evaluate("""(terminal) => {
        const original = window.fetch.bind(window);
        const state = window.statusFixture = {calls: 0, active: 0, overlap: false, aborted: 0};
        window.fetch = (url, options) => {
            if (options.method !== 'GET' || !String(url).match(/\\/jobs\\/[0-9a-f-]+$/)) {
                return original(url, options);
            }
            if (++state.calls > 1) {
                if (state.active) state.overlap = true;
                return original(url, options);
            }
            if (terminal) return Promise.resolve(new Response('internal fixture detail', {status: terminal}));
            state.active++;
            options.signal.addEventListener('abort', () => {
                state.active--;
                state.aborted++;
            }, {once: true});
            // Intentionally ignore asynchronous cancellation. The late response
            // claims completion but must not be accepted by the studio.
            return new Promise(resolve => {
                state.finish = () => resolve(new Response(JSON.stringify({
                    job_id: String(url).split('/').at(-1), status: 'completed',
                    prompt: 'stale response', created_at: '2026-01-01'
                })));
            });
        };
    }""", terminal)


def start_polling(page):
    page.get_by_label("Video prompt").fill("Exercise status polling")
    page.get_by_role("button", name="Submit authenticated job").click()
    page.get_by_role("button", name="Confirm prompt, duration and estimate").click()
    page.wait_for_function("window.statusFixture.calls === 1")


def test_stalled_status_times_out_then_recovers_without_overlap(studio):
    from playwright.sync_api import expect

    page, *_ = studio
    install_status_fixture(page)
    start_polling(page)
    # A stalled request must last beyond a normal poll interval without overlap.
    page.wait_for_timeout(3500)
    assert page.evaluate("window.statusFixture.calls") == 1
    expect(page.get_by_text("The status check timed out. The studio will try again.")).to_be_visible(
        timeout=12000)
    assert page.evaluate("window.statusFixture.aborted") == 1
    assert page.evaluate("window.statusFixture.active") == 0
    expect(job_status(page)).to_have_text("Status: queued", timeout=6000)
    # The queue response already shows "queued"; wait for the next real poll.
    page.wait_for_function("window.statusFixture.calls >= 2", timeout=12000)
    assert not page.evaluate("window.statusFixture.overlap")
    expect(page.get_by_text("The status check timed out. The studio will try again.")).to_have_count(0)
    page.evaluate("window.statusFixture.finish()")
    expect(job_status(page)).to_have_text("Status: queued")
    expect(page.get_by_role("button", name="Retrieve private MP4")).to_have_count(0)


@pytest.mark.parametrize("code", [401, 403, 404])
def test_polling_stops_on_terminal_status(studio, code):
    from playwright.sync_api import expect

    page, *_ = studio
    install_status_fixture(page, terminal=code)
    start_polling(page)
    expect(page.get_by_role("region", name="Last confirmed job status").get_by_role("alert")).to_be_visible()
    expect(page.get_by_text("internal fixture detail")).to_have_count(0)
    page.wait_for_timeout(3500)
    assert page.evaluate("window.statusFixture.calls") == 1


def test_project_change_aborts_status_and_ignores_late_result(studio):
    from playwright.sync_api import expect

    page, *_ = studio
    install_status_fixture(page)
    start_polling(page)
    page.get_by_label("Authorized project ID").fill("00000000-0000-0000-0000-000000000000")
    page.wait_for_function("window.statusFixture.aborted === 1")
    page.evaluate("window.statusFixture.finish()")
    expect(page.get_by_text("No authorized job in this session.")).to_be_visible()
    expect(page.get_by_role("button", name="Retrieve private MP4")).to_have_count(0)


def test_accepted_spelling_suggestion_updates_the_editor_and_allows_confirm(studio):
    # Pre-review M-C: after "Use suggestion" saves, the editor shows the saved
    # text (not the old wording as unsaved) and Confirm is enabled.
    from playwright.sync_api import expect

    page, base, table, _, _ = studio
    page.get_by_label("Video prompt").fill("Morning lihgt over a lake")
    page.get_by_role("button", name="Submit authenticated job").click()
    expect(page.get_by_role("heading", name="Review your request")).to_be_visible()
    with page.expect_response(lambda r: r.request.method == "PUT" and r.url.endswith("/draft")) as saved:
        page.get_by_role("button", name="Use “light”").click()
    assert saved.value.status == 200 and saved.value.json()["draft_version"] == 2
    editor = page.get_by_label("Draft prompt (exactly as it will be used)")
    expect(editor).to_have_value("Morning light over a lake")
    expect(page.get_by_role("button", name="Save changes to draft")).to_have_count(0)
    expect(page.get_by_role("button", name="Confirm prompt, duration and estimate")).to_be_enabled()


@pytest.mark.parametrize("studio", [True], indirect=True, ids=["project-picker"])
def test_picker_studio_preserves_project_brand_and_saves_only_accepted_spelling(studio):
    from playwright.sync_api import expect

    page, base, table, queue, _ = studio
    project_id = base.split("/")[2]
    table.update_entity({"PartitionKey": "projects", "RowKey": project_id, "approvedTerms": '["lihgt"]'})
    original = "Morning lihgt near teh lake"
    page.get_by_label("Video prompt").fill(original)
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(base)) as created, \
            page.expect_response(lambda r: r.url.endswith("/vocabulary")) as vocabulary:
        page.get_by_role("button", name="Submit authenticated job").click()
    assert vocabulary.value.json()["terms"] == ["lihgt"]
    job = created.value.json()["job_id"]
    editor = page.get_by_label("Draft prompt (exactly as it will be used)")
    suggestion = page.get_by_role("button", name="Use “the”")
    expect(suggestion).to_be_visible()
    expect(editor).to_have_value(original)
    expect(page.get_by_role("button", name="Use “light”")).to_have_count(0)
    assert table.get_entity("video", job)["prompt"] == original
    with page.expect_response(lambda r: r.request.method == "PUT" and r.url.endswith("/draft")) as saved:
        suggestion.click()
    assert saved.value.status == 200
    expect(editor).to_have_value("Morning lihgt near the lake")
    assert table.get_entity("video", job)["prompt"] == "Morning lihgt near the lake"
    assert not list(queue.peek_messages())


def test_same_prompt_within_a_minute_asks_before_creating_another(studio):
    # Scott 2026-12-02: same user, exact same prompt within 60 s -> ask first.
    from playwright.sync_api import expect

    page, base, table, _, _ = studio
    prompt = "Duplicate guard prompt"
    page.get_by_label("Video prompt").fill(prompt)
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(base)) as first:
        page.get_by_role("button", name="Submit authenticated job").click()
    first_id = first.value.json()["job_id"]
    expect(page.get_by_role("heading", name="Review your request")).to_be_visible()

    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(base)) as asked:
        page.get_by_role("button", name="Submit authenticated job").click()
    assert asked.value.status == 409
    dialog = page.get_by_role("alertdialog", name="Run the same prompt again?")
    expect(dialog).to_contain_text("You submitted this exact prompt")
    jobs = [e for e in table.query_entities("PartitionKey eq 'video'") if e.get("prompt") == prompt]
    assert len(jobs) == 1  # nothing new was stored

    dialog.get_by_role("button", name="Open the earlier job").click()
    expect(page.get_by_role("alertdialog")).to_have_count(0)
    expect(page.get_by_text(first_id)).to_be_visible()

    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(base)) as asked_again:
        page.get_by_role("button", name="Submit authenticated job").click()
    assert asked_again.value.status == 409
    expect(page.get_by_role("alertdialog")).to_be_visible()
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(base)) as again:
        page.get_by_role("alertdialog").get_by_role("button", name="Yes, create another").click()
    assert again.value.status == 201 and again.value.json()["job_id"] != first_id
    jobs = [e for e in table.query_entities("PartitionKey eq 'video'") if e.get("prompt") == prompt]
    assert len(jobs) == 2


def test_failed_save_and_failed_readback_cannot_be_acknowledged(studio):
    # ChatGPT R4-04: only a successful same-session read unlocks review.
    from playwright.sync_api import expect

    page, base, table, _, _ = studio
    page.get_by_label("Video prompt").fill("Morning lihgt over a lake")
    page.get_by_role("button", name="Submit authenticated job").click()
    expect(page.get_by_role("heading", name="Review your request")).to_be_visible()
    block = {"reads": True}
    page.route("**/draft", lambda route: route.abort())
    page.route("**/jobs/*", lambda route: route.abort() if block["reads"] and route.request.method == "GET"
               else route.continue_())
    page.get_by_role("button", name="Use “light”").click()
    expect(page.get_by_role("button", name="Reload the draft from the server")).to_be_visible()
    expect(page.get_by_role("button", name="I have reviewed the reloaded draft")).to_have_count(0)
    expect(page.get_by_role("button", name="Confirm prompt, duration and estimate")).to_be_disabled()
    block["reads"] = False
    page.get_by_role("button", name="Reload the draft from the server").click()
    # Re-review 2, R4-04: the server never got the suggestion, so the editor
    # shows the attempted correction as unsaved text (not the old prompt).
    editor = page.get_by_label("Draft prompt (exactly as it will be used)")
    expect(editor).to_have_value("Morning light over a lake")
    expect(page.get_by_role("button", name="Confirm prompt, duration and estimate")).to_be_disabled()
    page.unroute("**/draft")
    page.get_by_role("button", name="Save changes to draft").click()
    expect(editor).to_have_value("Morning light over a lake")
    expect(page.get_by_role("button", name="Confirm prompt, duration and estimate")).to_be_enabled()


def test_stale_readback_after_the_account_wait_changes_nothing(studio):
    # ChatGPT re-review 3, R4-04: the read-back is invalidated (project change)
    # while it waits for the account lookup; it must not touch state afterwards.
    from playwright.sync_api import expect

    page, base, table, _, _ = studio
    page.get_by_label("Video prompt").fill("Evening lihgt over a lake")
    page.get_by_role("button", name="Submit authenticated job").click()
    expect(page.get_by_role("heading", name="Review your request")).to_be_visible()
    page.route("**/draft", lambda route: route.abort())
    # Hold only the account lookups made after the read-back GET has answered,
    # i.e. the read-back's final account check.
    page.evaluate("""() => {
      const realFetch = window.fetch
      window.fetch = async (url, options) => {
        let response
        try { response = await realFetch(url, options) } catch (error) {
          if (String(url).endsWith('/draft')) window.__raceDraftFailed = true
          throw error
        }
        if (window.__raceDraftFailed && (options?.method ?? 'GET') === 'GET' && /[/]jobs[/][^/]+$/.test(String(url))) {
          const body = await response.clone().json()   // the read-back has its answer
          window.__raceReadBackDone = true
          return new Response(JSON.stringify(body), {status: response.status, headers: response.headers})
        }
        return response
      }
      // The first lookup after the GET is the API fetcher's own response
      // check; the next one is the read-back's final account check.
      let skip = 1
      window.__raceGateWhen = () => window.__raceReadBackDone === true && skip-- <= 0
      window.__raceAccountGate = new Promise(r => { window.__raceReleaseAccount = r })
    }""")
    page.get_by_role("button", name="Use “light”").click()
    page.wait_for_function("window.__raceAccountWaiting === true")
    page.get_by_label("Authorized project ID").fill("33333333-3333-4333-8333-333333333333")
    page.evaluate("window.__raceReleaseAccount(); window.__raceAccountGate = null")
    page.wait_for_timeout(500)
    expect(page.get_by_role("heading", name="Review your request")).to_have_count(0)
    expect(page.get_by_text("reloaded from the server")).to_have_count(0)
    expect(page.get_by_role("button", name="I have reviewed the reloaded draft")).to_have_count(0)


def test_duplicate_dialog_focuses_the_safe_action(studio):
    from playwright.sync_api import expect

    page, base, table, _, _ = studio
    page.get_by_label("Video prompt").fill("Focus check prompt")
    page.get_by_role("button", name="Submit authenticated job").click()
    expect(page.get_by_role("heading", name="Review your request")).to_be_visible()
    page.get_by_role("button", name="Submit authenticated job").click()
    expect(page.get_by_role("button", name="Open the earlier job")).to_be_focused()


def test_confirm_after_a_revision_in_another_tab_reloads_and_requires_review(studio):
    # ChatGPT a21-a23 round 1, M2: the server refuses the stale confirmation
    # (409); Studio reloads the draft through the same-session read-back and
    # requires a renewed review. Nothing is queued.
    from azure.data.tables import UpdateMode
    from playwright.sync_api import expect

    page, base, table, _, _ = studio
    page.get_by_label("Video prompt").fill("A quiet harbour at noon")
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(base)) as created:
        page.get_by_role("button", name="Submit authenticated job").click()
    job_id = created.value.json()["job_id"]
    expect(page.get_by_role("heading", name="Review your request")).to_be_visible()
    # Another tab saves a revision: new text, new draft version.
    row = table.get_entity("video", job_id)
    revised = "A quiet harbour at dusk"
    table.update_entity({"PartitionKey": "video", "RowKey": job_id, "prompt": revised,
                         "promptSha256": project_video_routes.prompt_digest(revised),
                         "draftVersion": row["draftVersion"] + 1}, mode=UpdateMode.MERGE)
    queued = []
    page.on("request", lambda r: queued.append(r.url) if r.url.endswith("/queue") else None)
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/confirm")) as refused:
        page.get_by_role("button", name="Confirm prompt, duration and estimate").click()
    assert refused.value.status == 409
    editor = page.get_by_label("Draft prompt (exactly as it will be used)")
    expect(editor).to_have_value(revised)
    expect(page.get_by_text("The draft was reloaded from the server")).to_be_visible()
    expect(page.get_by_role("button", name="Confirm prompt, duration and estimate")).to_be_disabled()
    page.get_by_role("button", name="I have reviewed the reloaded draft").click()
    with (
        page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/confirm")) as confirmed,
        page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/queue")),
    ):
        page.get_by_role("button", name="Confirm prompt, duration and estimate").click()
    assert confirmed.value.status == 200
    assert len(queued) == 1   # only the explicit, reviewed confirmation queued
    assert table.get_entity("video", job_id)["prompt"] == revised


def test_lost_confirmation_response_shows_the_confirmed_job_without_queuing(studio):
    # ChatGPT a21-a23 round 1, M2: the confirmation reached the server but its
    # response was lost. Studio reads the job back, shows it as confirmed, and
    # does NOT dispatch it; queuing stays an explicit owner action.
    from playwright.sync_api import expect

    page, base, table, _, _ = studio
    page.get_by_label("Video prompt").fill("Rain on a tin roof")
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(base)) as created:
        page.get_by_role("button", name="Submit authenticated job").click()
    job_id = created.value.json()["job_id"]
    expect(page.get_by_role("heading", name="Review your request")).to_be_visible()

    def deliver_then_drop(route):
        route.fetch()          # the server applies the confirmation
        route.abort()          # ...but the browser never sees the answer
    page.route("**/confirm", deliver_then_drop)
    queued = []
    page.on("request", lambda r: queued.append(r.url) if r.url.endswith("/queue") else None)
    page.get_by_role("button", name="Confirm prompt, duration and estimate").click()
    expect(page.get_by_text("it has not been queued automatically")).to_be_visible()
    expect(page.get_by_role("heading", name="Review your request")).to_have_count(0)
    expect(job_status(page)).to_have_text("Status: created")
    expect(page.get_by_role("button", name="Retry synthetic queue")).to_be_visible()
    page.wait_for_timeout(500)
    assert queued == []
    row = table.get_entity("video", job_id)
    assert row["status"] == "created" and row.get("dispatchAttempts") is None


def test_cancelled_draft_is_reported_as_cancelled_without_a_queue_control(studio):
    # L-13 (D69): a draft cancelled elsewhere was never confirmed. Read-back
    # reports the real status and offers no queue control.
    from azure.data.tables import UpdateMode
    from playwright.sync_api import expect

    page, base, table, _, _ = studio
    page.get_by_label("Video prompt").fill("Tide pools at low water")
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(base)) as created:
        page.get_by_role("button", name="Submit authenticated job").click()
    job_id = created.value.json()["job_id"]
    expect(page.get_by_role("heading", name="Review your request")).to_be_visible()
    table.update_entity({"PartitionKey": "video", "RowKey": job_id, "status": "cancelled"},
                        mode=UpdateMode.MERGE)
    queued = []
    page.on("request", lambda r: queued.append(r.url) if r.url.endswith("/queue") else None)
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/confirm")) as refused:
        page.get_by_role("button", name="Confirm prompt, duration and estimate").click()
    assert refused.value.status == 409
    expect(page.get_by_text("The server shows this job was cancelled")).to_be_visible()
    expect(page.get_by_text("already confirmed")).to_have_count(0)
    expect(page.get_by_role("button", name="Retry synthetic queue")).to_have_count(0)
    expect(page.get_by_role("heading", name="Review your request")).to_have_count(0)
    page.wait_for_timeout(500)
    assert queued == []
    assert table.get_entity("video", job_id)["status"] == "cancelled"


def test_queued_job_is_reported_as_queued_without_a_queue_control(studio):
    # L-13 (D69): a job another session already queued is reported as queued,
    # not as "already confirmed", and no queue control is offered.
    from azure.data.tables import UpdateMode
    from playwright.sync_api import expect

    page, base, table, _, _ = studio
    page.get_by_label("Video prompt").fill("Lanterns on a night river")
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(base)) as created:
        page.get_by_role("button", name="Submit authenticated job").click()
    job_id = created.value.json()["job_id"]
    expect(page.get_by_role("heading", name="Review your request")).to_be_visible()
    table.update_entity({"PartitionKey": "video", "RowKey": job_id, "status": "queued"},
                        mode=UpdateMode.MERGE)
    queued = []
    page.on("request", lambda r: queued.append(r.url) if r.url.endswith("/queue") else None)
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/confirm")) as refused:
        page.get_by_role("button", name="Confirm prompt, duration and estimate").click()
    assert refused.value.status == 409
    expect(page.get_by_text("The server shows this job is already queued")).to_be_visible()
    expect(page.get_by_text("already confirmed")).to_have_count(0)
    expect(page.get_by_role("button", name="Retry synthetic queue")).to_have_count(0)
    page.wait_for_timeout(500)
    assert queued == []
