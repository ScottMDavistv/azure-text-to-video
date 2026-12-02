"""R4 A21/A22: drafts never queue or charge; confirmation must match exactly.

HTTP through the real app; an in-memory table with real ETag semantics.
"""
import hashlib
from threading import Lock
from unittest.mock import patch
from uuid import uuid4

import pytest
from azure.core.exceptions import (ResourceExistsError, ResourceModifiedError,
                                   ResourceNotFoundError)
from fastapi.testclient import TestClient

import project_video_routes as routes
from main import app
from project_access import Actor

PID, UID, OTHER = (str(uuid4()) for _ in range(3))


class Row(dict):
    def __init__(self, data, etag):
        super().__init__(data)
        self.metadata = {"etag": etag}


class Table:
    def __init__(self):
        self.lock = Lock()
        self.rows = {}
        self.versions = {}
        self.updates = 0

    def create_entity(self, *, entity):
        with self.lock:
            key = (entity["PartitionKey"], entity["RowKey"])
            if key in self.rows:
                raise ResourceExistsError("exists")
            self.rows[key] = dict(entity)
            self.versions[key] = 1

    def get_entity(self, *, partition_key, row_key):
        if partition_key == "projects" and row_key == PID:
            return {"RowKey": PID, "name": "Fixture", "ownerId": UID, "status": "active"}
        if partition_key == "project-members:" + PID and row_key == "member:" + UID:
            return {"role": "owner"}
        if partition_key == "project-members:" + PID and row_key == "member:" + OTHER:
            return {"role": "member"}  # enrolled non-owner on the allowed network
        key = (partition_key, row_key)
        if key not in self.rows:
            raise ResourceNotFoundError("absent")
        return Row(self.rows[key], 'W/"%d"' % self.versions[key])

    def update_entity(self, *, entity, mode, etag, match_condition):
        with self.lock:
            key = (entity["PartitionKey"], entity["RowKey"])
            if key not in self.rows:
                raise ResourceNotFoundError("absent")
            if etag != 'W/"%d"' % self.versions[key]:
                error = ResourceModifiedError("etag")
                error.status_code = 412
                raise error
            self.rows[key] = dict(entity)
            self.versions[key] += 1
            self.updates += 1


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("ENABLE_AUTHENTICATED_VIDEO_JOBS", "true")
    monkeypatch.setenv("ENABLE_PROJECT_ROUTES", "true")
    monkeypatch.setenv("AZURE_SYNTHETIC_JOBS_QUEUE", "textvideo-synthetic-only")
    monkeypatch.setenv("ENABLE_SYNTHETIC_VIDEO_DISPATCH", "true")
    monkeypatch.setenv("ENABLE_VIDEO_DOWNLOADS", "true")
    for name in ("ENABLE_PAID_FAL_WORKER", "ENABLE_LIVE_VIDEO_RENDERING",
                 "ENABLE_PAID_STUDIO_REQUESTS"):
        monkeypatch.setenv(name, "true")  # even with paid switches on, paid can't confirm
    table = Table()
    actor = {"value": Actor(UID, True)}
    with patch.object(routes, "get_jobs_table_client", return_value=table), \
         patch.object(routes, "verify_project_token", side_effect=lambda *a: actor["value"]), \
         TestClient(app, headers={"Authorization": "Bearer fixture"}) as client:
        yield client, table, actor


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def create(client, prompt="A slow pan over a grey cube  ", **extra):
    response = client.post(f"/projects/{PID}/jobs", json={"prompt": prompt, **extra})
    assert response.status_code == 201, response.text
    return response.json()


def confirm_body(job, **changes):
    body = {"prompt_sha256": job["prompt_sha256"], "profile": job["profile"],
            "duration_s": job["duration_s"], "estimated_cents": job["estimated_cents"]}
    body.update(changes)
    return body


def path(job):
    return f"/projects/{PID}/jobs/{job['job_id']}"


def test_new_request_is_a_draft_with_exact_prompt_and_server_estimate(api):
    client, table, _ = api
    job = create(client)
    assert job["status"] == "draft"
    assert job["prompt"] == "A slow pan over a grey cube  "  # never trimmed or corrected
    assert job["prompt_sha256"] == sha("A slow pan over a grey cube  ")
    assert (job["profile"], job["duration_s"], job["estimated_cents"]) == ("synthetic-300s", 300, 0)


def test_draft_can_never_be_queued(api):
    client, table, _ = api
    job = create(client)
    with patch("job_queue.enqueue_synthetic_job") as send:
        assert client.post(path(job) + "/queue").status_code == 409
        send.assert_not_called()
    assert table.rows[("video", job["job_id"])]["status"] == "draft"


def test_confirm_moves_draft_to_created_only(api):
    client, table, _ = api
    job = create(client)
    with patch("job_queue.enqueue_synthetic_job") as send:
        response = client.post(path(job) + "/confirm", json=confirm_body(job))
        send.assert_not_called()  # confirming does not queue
    assert response.status_code == 200 and response.json()["status"] == "created"
    row = table.rows[("video", job["job_id"])]
    assert row["status"] == "created" and row["confirmedAt"]
    # Replaying the identical confirmation is idempotent.
    again = client.post(path(job) + "/confirm", json=confirm_body(job))
    assert again.status_code == 200 and table.updates == 1


@pytest.mark.parametrize("field,value", [
    ("prompt_sha256", "0" * 64), ("duration_s", 60), ("estimated_cents", 1),
    ("profile", "wan26-single-5s-720p-v1")])
def test_any_mismatch_is_409_and_nothing_changes(api, field, value):
    client, table, _ = api
    job = create(client)
    response = client.post(path(job) + "/confirm", json=confirm_body(job, **{field: value}))
    assert response.status_code == 409
    assert table.rows[("video", job["job_id"])]["status"] == "draft" and table.updates == 0


def test_revision_changes_digest_and_stale_confirmation_is_rejected(api):
    client, table, _ = api
    job = create(client)
    revised = client.put(path(job) + "/draft", json={
        "prompt": "A slow pan over a gray cube", "profile": job["profile"],
        "duration_s": job["duration_s"], "expected_prompt_sha256": job["prompt_sha256"]})
    assert revised.status_code == 200
    new = revised.json()
    assert new["status"] == "draft" and new["prompt"] == "A slow pan over a gray cube"
    # Confirming what the owner saw before the revision must fail.
    assert client.post(path(job) + "/confirm", json=confirm_body(job)).status_code == 409
    assert client.post(path(job) + "/confirm", json=confirm_body(new)).status_code == 200


def test_revision_requires_current_digest(api):
    client, table, _ = api
    job = create(client)
    stale = client.put(path(job) + "/draft", json={
        "prompt": "Other text", "profile": job["profile"], "duration_s": job["duration_s"],
        "expected_prompt_sha256": "f" * 64})
    assert stale.status_code == 409 and table.updates == 0


def test_confirmed_or_queued_jobs_cannot_be_revised(api):
    client, table, _ = api
    job = create(client)
    client.post(path(job) + "/confirm", json=confirm_body(job))
    response = client.put(path(job) + "/draft", json={
        "prompt": "Changed", "profile": job["profile"], "duration_s": job["duration_s"],
        "expected_prompt_sha256": job["prompt_sha256"]})
    assert response.status_code == 409


def test_paid_profile_draft_can_never_be_confirmed(api):
    client, table, _ = api
    job = create(client, profile="wan26-single-5s-720p-v1", duration_s=5)
    assert (job["duration_s"], job["estimated_cents"]) == (5, 50)
    with patch("paid_admission.admit_paid_request") as admit:
        response = client.post(path(job) + "/confirm", json=confirm_body(job))
        admit.assert_not_called()
    assert response.status_code == 409
    assert table.rows[("video", job["job_id"])]["status"] == "draft"


@pytest.mark.parametrize("body", [
    {"prompt": "x", "duration_s": 60},                               # synthetic is fixed
    {"prompt": "x", "profile": "wan26-single-5s-720p-v1", "duration_s": 20},  # over cap
    {"prompt": "x", "profile": "kling"},
    {"prompt": "   "},
])
def test_invalid_drafts_are_rejected_before_any_write(api, body):
    client, table, _ = api
    response = client.post(f"/projects/{PID}/jobs", json=body)
    assert response.status_code == 422 and not table.rows


def test_other_member_cannot_revise_or_confirm_someone_elses_draft(api):
    client, table, actor = api
    job = create(client)
    actor["value"] = Actor(OTHER, True)
    # R4 owner-only: an enrolled non-owner on the allowed network is refused outright.
    assert client.post(path(job) + "/confirm", json=confirm_body(job)).status_code == 403
    assert client.put(path(job) + "/draft", json={
        "prompt": "x", "profile": job["profile"], "duration_s": job["duration_s"],
        "expected_prompt_sha256": job["prompt_sha256"]}).status_code == 403
    for method, url in (("POST", f"/projects/{PID}/jobs"), ("POST", path(job) + "/queue"),
                        ("GET", path(job)), ("GET", path(job) + "/video"),
                        ("POST", f"/projects/{PID}/estimates")):
        body = {"prompt": "x"} if url.endswith("/jobs") else ({} if url.endswith("estimates") else None)
        assert client.request(method, url, json=body).status_code == 403, url
    assert table.rows[("video", job["job_id"])]["status"] == "draft"


def test_confirm_race_has_one_winner(api):
    client, table, _ = api
    job = create(client)
    row = table.get_entity(partition_key="video", row_key=job["job_id"])
    # Simulate a concurrent change between read and write: stale ETag -> 409.
    original = table.get_entity

    def stale_read(*, partition_key, row_key):
        value = original(partition_key=partition_key, row_key=row_key)
        if partition_key == "video":
            value.metadata = {"etag": 'W/"0"'}
        return value

    table.get_entity = stale_read
    assert client.post(path(job) + "/confirm", json=confirm_body(job)).status_code == 409
    assert table.rows[("video", job["job_id"])]["status"] == "draft"
    assert row["status"] == "draft"


def test_draft_routes_import_no_provider_code():
    import ast
    import pathlib
    source = (pathlib.Path(routes.__file__)).read_text()
    names = {n.module.split(".")[0] if isinstance(n, ast.ImportFrom) and n.module else a.name.split(".")[0]
             for n in ast.walk(ast.parse(source)) if isinstance(n, (ast.Import, ast.ImportFrom))
             for a in (n.names if isinstance(n, ast.Import) else [n])}
    assert not names & {"fal_provider", "fal_one_clip", "fal_renderer", "fal_client",
                        "budgeted_fal_execution", "provider_execution", "paid_admission"}


def test_legacy_jobs_route_stays_closed_without_its_token(monkeypatch):
    # Plan L3: the legacy /jobs route bypasses drafts, so it must stay closed in
    # the Studio journey configuration (no API_ACCESS_TOKEN deployed).
    monkeypatch.delenv("API_ACCESS_TOKEN", raising=False)
    with patch("main.create_job_record", create=True) as writer, TestClient(app) as client:
        response = client.post("/jobs", json={"prompt": "bypass attempt"})
    assert response.status_code in (401, 403, 503)
    writer.assert_not_called()


def test_revision_without_profile_and_duration_is_rejected_not_reset(api):
    client, table, _ = api
    job = create(client, profile="wan26-single-5s-720p-v1", duration_s=15)
    response = client.put(path(job) + "/draft", json={
        "prompt": "Only the prompt", "expected_prompt_sha256": job["prompt_sha256"]})
    assert response.status_code == 422 and table.updates == 0
    kept = client.put(path(job) + "/draft", json={
        "prompt": "Only the prompt", "profile": job["profile"], "duration_s": 15,
        "expected_prompt_sha256": job["prompt_sha256"]}).json()
    assert (kept["profile"], kept["duration_s"], kept["estimated_cents"]) == (
        "wan26-single-5s-720p-v1", 15, 150)


@pytest.mark.parametrize("field,value", [("duration_s", "300"), ("duration_s", 300.0),
                                         ("estimated_cents", False), ("estimated_cents", "0")])
def test_confirm_numbers_must_be_strict_integers(api, field, value):
    client, table, _ = api
    job = create(client)
    response = client.post(path(job) + "/confirm", json=confirm_body(job, **{field: value}))
    assert response.status_code == 422 and table.updates == 0


def test_queue_refuses_a_created_row_without_recorded_confirmation(api):
    client, table, _ = api
    job = create(client)
    row = table.rows[("video", job["job_id"])]
    row["status"] = "created"  # e.g. a pre-R4 or migrated row: never confirmed
    with patch("job_queue.enqueue_synthetic_job") as send:
        response = client.post(path(job) + "/queue")
        send.assert_not_called()
    assert response.status_code == 409 and "confirmation" in response.json()["detail"]
    row["confirmedAt"] = "2026-12-01T00:00:00Z"
    row["prompt"] = "tampered after confirmation"
    assert client.post(path(job) + "/queue").status_code == 409


def test_legacy_jobs_route_never_writes_without_its_token(monkeypatch):
    import main
    monkeypatch.delenv("API_ACCESS_TOKEN", raising=False)
    table = Table()
    with patch.object(main, "get_jobs_table_client", return_value=table), TestClient(app) as client:
        response = client.post("/jobs", json={"prompt": "bypass attempt"})
    assert response.status_code in (401, 403, 503) and not table.rows
