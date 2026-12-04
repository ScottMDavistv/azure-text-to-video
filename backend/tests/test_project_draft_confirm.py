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

    # Entity-group transaction: all operations apply, or none do.
    before_transaction = None  # test hook: called (outside the lock) before commit

    def submit_transaction(self, operations):
        from azure.data.tables import TableTransactionError
        if self.before_transaction:
            self.before_transaction(operations)
        with self.lock:
            for op in operations:
                kind, entity = op[0], op[1]
                key = (entity["PartitionKey"], entity["RowKey"])
                if kind == "create" and key in self.rows:
                    error = TableTransactionError(message="exists")
                    error.status_code = 409
                    raise error
                if kind == "update" and (key not in self.rows
                                         or op[2]["etag"] != 'W/"%d"' % self.versions[key]):
                    error = TableTransactionError(message="etag")
                    error.status_code = 412
                    raise error
            for op in operations:
                key = (op[1]["PartitionKey"], op[1]["RowKey"])
                self.rows[key] = dict(op[1])
                self.versions[key] = self.versions.get(key, 0) + 1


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
            "duration_s": job["duration_s"], "estimated_cents": job["estimated_cents"],
            "draft_version": job["draft_version"]}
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
        "duration_s": job["duration_s"], "expected_draft_version": job["draft_version"]})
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
        "expected_draft_version": 99})
    assert stale.status_code == 409 and table.updates == 0


def test_confirmed_or_queued_jobs_cannot_be_revised(api):
    client, table, _ = api
    job = create(client)
    client.post(path(job) + "/confirm", json=confirm_body(job))
    response = client.put(path(job) + "/draft", json={
        "prompt": "Changed", "profile": job["profile"], "duration_s": job["duration_s"],
        "expected_draft_version": job["draft_version"]})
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
        "expected_draft_version": job["draft_version"]}).status_code == 403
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
    # Verdict M6: assert against the real write boundary (main.create_job ->
    # get_jobs_table_client().create_entity), not a name that does not exist.
    import main
    from unittest.mock import MagicMock
    monkeypatch.delenv("API_ACCESS_TOKEN", raising=False)
    table = MagicMock()
    with patch.object(main, "get_jobs_table_client", return_value=table), TestClient(app) as client:
        response = client.post("/jobs", json={"prompt": "bypass attempt"})
    assert response.status_code in (401, 403, 503)
    table.create_entity.assert_not_called()
    assert not hasattr(main, "create_job_record")  # the old patch target never existed


def test_revision_without_profile_and_duration_is_rejected_not_reset(api):
    client, table, _ = api
    job = create(client, profile="wan26-single-5s-720p-v1", duration_s=15)
    response = client.put(path(job) + "/draft", json={
        "prompt": "Only the prompt", "expected_draft_version": job["draft_version"]})
    assert response.status_code == 422 and table.updates == 0
    kept = client.put(path(job) + "/draft", json={
        "prompt": "Only the prompt", "profile": job["profile"], "duration_s": 15,
        "expected_draft_version": job["draft_version"]}).json()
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



# --- ChatGPT verdict M5 (composer): draft version and immutable creation
# fingerprint ------------------------------------------------------------------

def revise(client, job, **changes):
    body = {"prompt": job["prompt"], "profile": job["profile"],
            "duration_s": job["duration_s"], "expected_draft_version": job["draft_version"]}
    body.update(changes)
    return client.put(path(job) + "/draft", json=body)


def test_every_revision_bumps_the_draft_version(api):
    client, table, _ = api
    job = create(client)
    assert job["draft_version"] == 1
    second = revise(client, job, prompt="Second text").json()
    assert second["draft_version"] == 2
    third = revise(client, second, prompt="Third text").json()
    assert third["draft_version"] == 3


def test_plan_only_edit_is_a_conflict_for_a_client_holding_the_old_version(api):
    # A prompt hash alone would miss this: same prompt, different plan.
    client, table, _ = api
    job = create(client, profile="wan26-single-5s-720p-v1", duration_s=5)
    plan_edit = revise(client, job, duration_s=10)
    assert plan_edit.status_code == 200 and plan_edit.json()["prompt"] == job["prompt"]
    updates = table.updates
    stale = revise(client, job, prompt="Edit from a stale tab")
    assert stale.status_code == 409 and table.updates == updates
    # Confirming the pre-edit view also fails: the version moved.
    assert client.post(path(job) + "/confirm", json=confirm_body(job)).status_code == 409


def test_confirm_requires_the_current_draft_version(api):
    client, table, _ = api
    job = create(client)
    assert client.post(path(job) + "/confirm",
                       json=confirm_body(job, draft_version=2)).status_code == 409
    assert client.post(path(job) + "/confirm", json=confirm_body(job)).status_code == 200


def test_create_replay_still_matches_after_the_draft_was_revised(api):
    client, table, _ = api
    op = str(uuid4())
    body = {"prompt": "Original words", "operation_id": op}
    first = client.post(f"/projects/{PID}/jobs", json=body).json()
    revised = revise(client, first, prompt="Revised words").json()
    replay = client.post(f"/projects/{PID}/jobs", json=body)
    assert replay.status_code == 201
    # The replay returns the job as it is now, not a stale copy.
    assert replay.json()["job_id"] == first["job_id"]
    assert replay.json()["prompt"] == "Revised words" and replay.json()["draft_version"] == 2
    assert revised["draft_version"] == 2


def test_create_replay_with_a_different_original_request_conflicts(api):
    client, table, _ = api
    op = str(uuid4())
    client.post(f"/projects/{PID}/jobs", json={"prompt": "Original words", "operation_id": op})
    other = client.post(f"/projects/{PID}/jobs", json={"prompt": "Different words", "operation_id": op})
    assert other.status_code == 409


def test_creation_fingerprint_is_immutable_across_revisions(api):
    client, table, _ = api
    job = create(client)
    key = ("video", job["job_id"])
    before = table.rows[key]["creationFingerprint"]
    revise(client, job, prompt="Changed")
    assert table.rows[key]["creationFingerprint"] == before


def test_unversioned_legacy_draft_cannot_be_revised(api):
    client, table, _ = api
    job = create(client)
    del table.rows[("video", job["job_id"])]["draftVersion"]
    response = client.put(path(job) + "/draft", json={
        "prompt": "x", "profile": job["profile"], "duration_s": job["duration_s"],
        "expected_draft_version": 1})
    assert response.status_code == 409


# --- ChatGPT verdict L7 (composer): project-approved vocabulary --------------

def test_vocabulary_is_owner_only_and_read_from_the_project(api):
    import json
    client, table, actor = api
    original = table.get_entity

    def with_terms(*, partition_key, row_key):
        row = original(partition_key=partition_key, row_key=row_key)
        if partition_key == "projects":
            row = {**row, "approvedTerms": json.dumps(["Kaleidra", "Starving Man Design"])}
        return row
    table.get_entity = with_terms
    response = client.get(f"/projects/{PID}/vocabulary")
    assert response.status_code == 200
    assert response.json() == {"project_id": PID, "terms": ["Kaleidra", "Starving Man Design"],
                               "source": "project"}
    actor["value"] = Actor(OTHER, True)  # enrolled member, not the owner
    assert client.get(f"/projects/{PID}/vocabulary").status_code == 403


@pytest.mark.parametrize("raw", ["not json", "[1]", '[""]', '["' + "x" * 81 + '"]',
                                 '{"a": 1}', "[" + ",".join(['"t"'] * 201) + "]"])
def test_malformed_vocabulary_is_refused_not_partially_used(api, raw):
    client, table, _ = api
    original = table.get_entity

    def with_terms(*, partition_key, row_key):
        row = original(partition_key=partition_key, row_key=row_key)
        return {**row, "approvedTerms": raw} if partition_key == "projects" else row
    table.get_entity = with_terms
    assert client.get(f"/projects/{PID}/vocabulary").status_code == 503


def test_no_vocabulary_is_reported_as_none(api):
    client, table, _ = api
    assert client.get(f"/projects/{PID}/vocabulary").json()["source"] == "none"


# --- Scott 2026-12-02: same user, exact same prompt within 60 s is asked first -

@pytest.fixture
def clock(monkeypatch):
    import time as real_time
    now = {"t": 1_800_000_000.0}
    monkeypatch.setattr(real_time, "time", lambda: now["t"])
    return now


def video_rows(table):
    return [k for k in table.rows if k[0] == "video" and not k[1].startswith("~")]


def test_same_prompt_within_60_seconds_is_asked_and_stores_nothing(api, clock):
    client, table, _ = api
    first = create(client, prompt="A red kite over the sea")
    clock["t"] += 23
    response = client.post(f"/projects/{PID}/jobs", json={"prompt": "A red kite over the sea"})
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "duplicate_recent_prompt"
    assert detail["job_id"] == first["job_id"] and detail["seconds_ago"] == 23
    assert detail["window_seconds"] == 60
    assert len(video_rows(table)) == 1


def test_confirmed_duplicate_creates_another(api, clock):
    client, table, _ = api
    first = create(client, prompt="A red kite over the sea")
    second = create(client, prompt="A red kite over the sea", confirm_duplicate=True)
    assert second["job_id"] != first["job_id"] and len(video_rows(table)) == 2
    # The confirmed job now anchors the window.
    clock["t"] += 5
    third = client.post(f"/projects/{PID}/jobs", json={"prompt": "A red kite over the sea"})
    assert third.status_code == 409 and third.json()["detail"]["job_id"] == second["job_id"]


def test_after_60_seconds_or_with_any_change_there_is_no_question(api, clock):
    client, table, _ = api
    create(client, prompt="A red kite over the sea")
    create(client, prompt="A red kite over the sea.")   # one character differs
    create(client, prompt="a red kite over the sea")    # case differs: not exact
    clock["t"] += 60
    create(client, prompt="A red kite over the sea")    # window has passed
    assert len(video_rows(table)) == 4


def test_two_identical_submits_at_once_create_exactly_one(api, clock):
    from concurrent.futures import ThreadPoolExecutor
    client, table, _ = api
    with ThreadPoolExecutor(max_workers=6) as pool:
        codes = list(pool.map(lambda _: client.post(
            f"/projects/{PID}/jobs", json={"prompt": "Simultaneous prompt"}).status_code, range(6)))
    assert codes.count(201) == 1 and codes.count(409) == 5
    assert len(video_rows(table)) == 1


def test_claim_without_a_stored_job_is_not_a_duplicate(api, clock):
    client, table, _ = api
    first = create(client, prompt="Lost create")
    del table.rows[("video", first["job_id"])]   # the earlier job never landed
    create(client, prompt="Lost create")
    assert len(video_rows(table)) == 1


def test_keyed_replay_of_the_same_operation_is_not_a_duplicate(api, clock):
    client, table, _ = api
    op = str(uuid4())
    one = client.post(f"/projects/{PID}/jobs", json={"prompt": "Keyed", "operation_id": op})
    two = client.post(f"/projects/{PID}/jobs", json={"prompt": "Keyed", "operation_id": op})
    assert one.status_code == two.status_code == 201
    assert one.json()["job_id"] == two.json()["job_id"]


def test_confirm_duplicate_must_be_a_real_boolean(api):
    client, table, _ = api
    response = client.post(f"/projects/{PID}/jobs", json={"prompt": "x", "confirm_duplicate": "yes"})
    assert response.status_code == 422


# --- ChatGPT R4-02: atomic claim + job, deterministic interleavings ------------

def test_writer_paused_before_commit_cannot_create_a_second_job(api, clock):
    # A reads "no claim" and pauses before its transaction; B creates and
    # commits; A resumes. Exactly one job exists and A is asked.
    import threading
    client, table, _ = api
    a_paused, b_done = threading.Event(), threading.Event()
    calls = {"n": 0}

    def hook(operations):
        calls["n"] += 1
        if calls["n"] == 1:          # A's first commit attempt
            a_paused.set()
            assert b_done.wait(5)
    table.before_transaction = hook
    results = {}

    def run_a():
        results["a"] = client.post(f"/projects/{PID}/jobs", json={"prompt": "Barrier prompt"})
    thread = threading.Thread(target=run_a)
    thread.start()
    assert a_paused.wait(5)
    results["b"] = client.post(f"/projects/{PID}/jobs", json={"prompt": "Barrier prompt"})
    b_done.set()
    thread.join(5)
    codes = sorted([results["a"].status_code, results["b"].status_code])
    assert codes == [201, 409]
    loser = results["a"] if results["a"].status_code == 409 else results["b"]
    assert loser.json()["detail"]["code"] == "duplicate_recent_prompt"
    assert len(video_rows(table)) == 1


def test_failed_confirmed_create_keeps_the_last_successful_claim(api, clock):
    client, table, _ = api
    first = create(client, prompt="Keep the anchor")

    def fail(operations):
        from azure.core.exceptions import ServiceRequestError
        raise ServiceRequestError("network dropped before commit")
    table.before_transaction = fail
    response = client.post(f"/projects/{PID}/jobs",
                           json={"prompt": "Keep the anchor", "confirm_duplicate": True})
    assert response.status_code == 503
    table.before_transaction = None
    clock["t"] += 5
    asked = client.post(f"/projects/{PID}/jobs", json={"prompt": "Keep the anchor"})
    assert asked.status_code == 409 and asked.json()["detail"]["job_id"] == first["job_id"]
    assert len(video_rows(table)) == 1


def test_claim_from_the_near_future_still_counts_as_recent(api, clock):
    client, table, _ = api
    first = create(client, prompt="Skewed clock")
    clock["t"] -= 10          # this instance's clock is 10 s behind the writer's
    asked = client.post(f"/projects/{PID}/jobs", json={"prompt": "Skewed clock"})
    assert asked.status_code == 409 and asked.json()["detail"]["seconds_ago"] == 0
    assert asked.json()["detail"]["job_id"] == first["job_id"]


def test_persistent_contention_is_a_typed_definite_refusal(api, clock):
    client, table, _ = api
    create(client, prompt="Contended", )

    def move_claim(operations):
        claim = [op for op in operations if op[1]["RowKey"].startswith("~")][0][1]
        key = ("video", claim["RowKey"])
        if key in table.rows:
            table.versions[key] += 1   # another writer changed the claim
    table.before_transaction = move_claim
    response = client.post(f"/projects/{PID}/jobs",
                           json={"prompt": "Contended", "confirm_duplicate": True})
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "duplicate_check_contention"
    assert len(video_rows(table)) == 1


def test_claim_rows_are_excluded_from_job_listings(api):
    from job_management import list_jobs
    client, table, _ = api
    create(client, prompt="Listed once")
    seen = {}

    class Recorder:
        def query_entities(self, *, query_filter, results_per_page):
            seen["filter"] = query_filter
            return iter([])
    list_jobs(table=Recorder(), limit=10)
    assert "RowKey lt '~'" in seen["filter"]


def test_malformed_claim_timestamp_is_treated_as_expired_not_a_500(api, clock):
    client, table, _ = api
    create(client, prompt="Bad stamp")
    [key] = [k for k in table.rows if k[1].startswith("~dedupe:")]
    table.rows[key]["createdAtEpoch"] = "not-a-number"
    assert client.post(f"/projects/{PID}/jobs", json={"prompt": "Bad stamp"}).status_code == 201


# --- ChatGPT re-review 2, R4-03: a keyed replay resolves its own operation first --

def test_keyed_replay_after_a_confirmed_second_create_returns_the_original(api, clock):
    # 1. Original keyed create commits but its reply is lost.
    # 2. The owner confirms "create another" (same prompt): the claim now
    #    points at the second job.
    # 3. The original operation is replayed: it must get ITS job back, never
    #    "duplicate", so Studio does not drop a stored draft.
    client, table, _ = api
    op = str(uuid4())
    original = client.post(f"/projects/{PID}/jobs", json={"prompt": "Lost reply", "operation_id": op}).json()
    second = create(client, prompt="Lost reply", confirm_duplicate=True)
    assert second["job_id"] != original["job_id"]
    real_get = table.get_entity
    calls = {"n": 0}

    def miss_first_lookup(*, partition_key, row_key):
        # The replay's first by-ID lookup races the original commit and misses.
        if partition_key == "video" and row_key == original["job_id"] and calls["n"] == 0:
            calls["n"] += 1
            raise ResourceNotFoundError("not yet visible")
        return real_get(partition_key=partition_key, row_key=row_key)
    table.get_entity = miss_first_lookup
    replay = client.post(f"/projects/{PID}/jobs", json={"prompt": "Lost reply", "operation_id": op})
    table.get_entity = real_get
    assert replay.status_code == 201 and replay.json()["job_id"] == original["job_id"]
    assert len(video_rows(table)) == 2


# --- ChatGPT re-review 3, R4-03: contention answers the attempt, not the operation --

def test_original_commits_after_a_recovery_got_contention(api, clock):
    # 1. A confirmed keyed create is sent; its reply is lost and it is still
    #    running (not yet committed).
    # 2. The recovery attempt (same operation ID) exhausts its retries against
    #    another writer and gets contention: nothing committed BY THAT ATTEMPT.
    # 3. The original then commits.
    # 4. The next recovery returns the original draft, so a client that kept
    #    its hold (Studio does) reconciles to the stored job.
    client, table, _ = api
    create(client, prompt="Slow original")
    op = str(uuid4())
    body = {"prompt": "Slow original", "operation_id": op, "confirm_duplicate": True}

    def move_claim(operations):
        claim = [o for o in operations if o[1]["RowKey"].startswith("~")][0][1]
        key = ("video", claim["RowKey"])
        if key in table.rows:
            table.versions[key] += 1
    table.before_transaction = move_claim
    recovery = client.post(f"/projects/{PID}/jobs", json=body)
    assert recovery.status_code == 409
    assert recovery.json()["detail"]["code"] == "duplicate_check_contention"
    assert len(video_rows(table)) == 1
    table.before_transaction = None
    original = client.post(f"/projects/{PID}/jobs", json=body)      # the original lands
    assert original.status_code == 201
    again = client.post(f"/projects/{PID}/jobs", json=body)         # later recovery
    assert again.status_code == 201 and again.json()["job_id"] == original.json()["job_id"]
    assert len(video_rows(table)) == 2


# --- ChatGPT re-review 4, R4-03: duplicate at the 60 s boundary is attempt-level --

def test_recovery_duplicate_inside_the_window_then_original_commits_outside_it(api, clock):
    # The earlier job's claim is at T0. The recovery attempt runs at T0+59.5 s
    # (inside the window) and is told "duplicate"; nothing is created by that
    # attempt. The original request, still running, checks at T0+60.5 s
    # (outside) and commits. A client that cleared its hold on the duplicate
    # would lose that draft; the next recovery returns it.
    client, table, _ = api
    create(client, prompt="Boundary prompt")
    op = str(uuid4())
    body = {"prompt": "Boundary prompt", "operation_id": op}
    clock["t"] += 59.5
    recovery = client.post(f"/projects/{PID}/jobs", json=body)
    assert recovery.status_code == 409
    assert recovery.json()["detail"]["code"] == "duplicate_recent_prompt"
    assert len(video_rows(table)) == 1
    clock["t"] += 1.0
    original = client.post(f"/projects/{PID}/jobs", json=body)
    assert original.status_code == 201
    again = client.post(f"/projects/{PID}/jobs", json=body)
    assert again.status_code == 201 and again.json()["job_id"] == original.json()["job_id"]
    assert len(video_rows(table)) == 2


# --- Low L-01 (a21-a23 round 1): ownership is decided before any job lookup ------

@pytest.mark.parametrize("method,suffix,body", [
    ("get", "", None),
    ("put", "/draft", "draft"),
    ("post", "/confirm", "confirm"),
    ("post", "/queue", None),
    ("get", "/video/metadata", None),
])
def test_non_owner_gets_one_denial_for_stored_and_missing_jobs_without_a_lookup(api, method, suffix, body):
    from uuid import uuid4
    client, table, actor = api
    job = create(client)
    stored = job["job_id"]
    body = {"draft": {"prompt": "A revised pan", "profile": job["profile"],
                      "duration_s": job["duration_s"],
                      "expected_draft_version": job["draft_version"]},
            "confirm": confirm_body(job)}.get(body, body)
    missing = str(uuid4())
    actor["value"] = Actor(OTHER, True)  # enrolled member, not the owner
    lookups = []
    original = table.get_entity

    def recording(*, partition_key, row_key):
        if partition_key == "video":
            lookups.append(row_key)
        return original(partition_key=partition_key, row_key=row_key)
    table.get_entity = recording
    answers = []
    for job_id in (stored, missing):
        kwargs = {"json": body} if body is not None else {}
        response = getattr(client, method)(f"/projects/{PID}/jobs/{job_id}{suffix}", **kwargs)
        answers.append((response.status_code, response.json()))
    assert answers[0] == answers[1]
    assert answers[0][0] == 403
    assert lookups == []


# --- ChatGPT a21-a23 round 1, M1: the 60 s window never moves backward -----------

def test_delayed_confirmed_create_cannot_shorten_a_newer_claims_window(api, clock):
    """B (confirmed) reads the clock at t=900, is overtaken by A at t=1000 while
    in flight, and then replaces A's claim. A third, unconfirmed create at
    t=1030 is still inside A's window and must be asked, not let through."""
    client, table, _ = api
    prompt = "A lighthouse at dusk"
    seed = create(client, prompt=prompt)            # t=1e9: an old claim exists
    clock["t"] = 1_800_000_900.0
    state = {"fired": False}

    def overtake(operations):
        if state["fired"]:
            return
        state["fired"] = True
        clock["t"] = 1_800_001_000.0                # A arrives and commits first
        a = client.post(f"/projects/{PID}/jobs", json={"prompt": prompt, "confirm_duplicate": True})
        assert a.status_code == 201, a.text
    table.before_transaction = overtake
    b = client.post(f"/projects/{PID}/jobs", json={"prompt": prompt, "confirm_duplicate": True})
    assert b.status_code == 201, b.text
    table.before_transaction = None
    claims = [row for key, row in table.rows.items() if key[0] == "video" and key[1].startswith("~")]
    assert len(claims) == 1 and claims[0]["createdAtEpoch"] >= 1_800_001_000.0
    clock["t"] = 1_800_001_030.0
    c = client.post(f"/projects/{PID}/jobs", json={"prompt": prompt})
    assert c.status_code == 409 and c.json()["detail"]["code"] == "duplicate_recent_prompt"
    assert c.json()["detail"]["job_id"] == b.json()["job_id"]   # the newest claim holder
    assert seed["job_id"] != b.json()["job_id"]


def test_malformed_claim_times_are_not_carried_forward():
    import project_video_routes as r
    assert r._claim_epoch({"createdAtEpoch": "nan"}) is None
    assert r._claim_epoch({"createdAtEpoch": None}) is None
    assert r._claim_epoch({"createdAtEpoch": 12.5}) == 12.5


@pytest.mark.parametrize("offset,kept", [(30.0, True), (61.0, False)])
def test_a_newer_prior_claim_time_is_carried_not_replaced(offset, kept):
    """M1 branch: the claim read is newer than this writer's clock (it was read
    after a newer claim landed). The replacing claim keeps that newer time; a
    wildly future value (> 60 s) is not carried."""
    import project_video_routes as r
    now = 1_800_000_000.0
    job = {"PartitionKey": "video", "RowKey": "job-b", "promptSha256": "f" * 64}
    prior = Row({"PartitionKey": "video", "RowKey": r.duplicate_key(PID, UID, "f" * 64),
                 "jobId": "job-a", "createdAtEpoch": now + offset}, 'W/"1"')
    written = []

    class Stub:
        def get_entity(self, *, partition_key, row_key):
            if row_key == prior["RowKey"]:
                return prior
            raise ResourceNotFoundError("absent")

        def submit_transaction(self, operations):
            written.extend(operations)
    assert r.create_job_with_claim(Stub(), job, PID, UID, confirmed=True, now=now) == "created"
    claim = written[1][1]
    assert claim["createdAtEpoch"] == (now + offset if kept else now)


# --- ChatGPT a21-a23 round 2, M1: a delayed claim read never shortens a window ----

def test_claim_read_delayed_past_a_newer_commit_keeps_the_newer_window(api, clock):
    """Round-2 reproduction: B (confirmed) starts at T+1000; its claim read waits
    while A commits a newer claim at T+1061. B must not overwrite A's time with
    its stale clock, so an unconfirmed create at T+1070 is still asked."""
    client, table, _ = api
    prompt = "Snow over a pine ridge"
    T = clock["t"]
    create(client, prompt=prompt)                    # claim at T
    clock["t"] = T + 1000
    original = table.get_entity
    state = {"fired": False}

    def delayed_read(*, partition_key, row_key):
        if partition_key == "video" and row_key.startswith("~") and not state["fired"]:
            state["fired"] = True
            clock["t"] = T + 1061                    # A arrives while B's read waits
            a = client.post(f"/projects/{PID}/jobs", json={"prompt": prompt})
            assert a.status_code == 201, a.text      # T's claim is long expired
        return original(partition_key=partition_key, row_key=row_key)
    table.get_entity = delayed_read
    b = client.post(f"/projects/{PID}/jobs", json={"prompt": prompt, "confirm_duplicate": True})
    table.get_entity = original
    assert b.status_code == 201, b.text
    claims = [row for key, row in table.rows.items() if key[0] == "video" and key[1].startswith("~")]
    assert len(claims) == 1 and claims[0]["createdAtEpoch"] >= T + 1061
    clock["t"] = T + 1070
    c = client.post(f"/projects/{PID}/jobs", json={"prompt": prompt})
    assert c.status_code == 409 and c.json()["detail"]["code"] == "duplicate_recent_prompt"


def test_window_is_measured_from_the_storage_commit_time():
    """Scott 2026-12-03 (ChatGPT Q1): the window starts at the durable commit.
    When storage reports a commit time it anchors the age, whatever time the
    writer stored."""
    from datetime import datetime, timezone
    import project_video_routes as r
    committed = 1_800_000_050.0
    row = Row({"createdAtEpoch": 1_800_000_000.0}, 'W/"1"')
    row.metadata["timestamp"] = datetime.fromtimestamp(committed, tz=timezone.utc)
    assert r._claim_anchor(row) == committed
    plain = Row({"createdAtEpoch": 1_800_000_000.0}, 'W/"1"')
    assert r._claim_anchor(plain) == 1_800_000_000.0
    assert r._claim_anchor(Row({"createdAtEpoch": "nan"}, 'W/"1"')) is None


def test_route_measures_the_window_from_the_storage_commit_time(api, clock):
    """Pre-review: drive the route with storage-stamped commit times (the path
    production takes). The stored createdAtEpoch is made stale on purpose; the
    window must still run from the durable commit."""
    from datetime import datetime, timezone
    client, table, _ = api
    prompt = "Fog lifting off a canal"
    commits = {}

    def stamp(operations):
        for op in operations:
            commits[(op[1]["PartitionKey"], op[1]["RowKey"])] = clock["t"]
    table.before_transaction = stamp
    original = table.get_entity

    def stamped(*, partition_key, row_key):
        row = original(partition_key=partition_key, row_key=row_key)
        when = commits.get((partition_key, row_key))
        if when is not None:
            row.metadata["timestamp"] = datetime.fromtimestamp(when, tz=timezone.utc)
        return row
    table.get_entity = stamped
    first = create(client, prompt=prompt)
    claim_key = next(k for k in table.rows if k[0] == "video" and k[1].startswith("~"))
    table.rows[claim_key]["createdAtEpoch"] = clock["t"] - 1000   # stale writer time
    clock["t"] += 30
    again = client.post(f"/projects/{PID}/jobs", json={"prompt": prompt})
    assert again.status_code == 409 and again.json()["detail"]["job_id"] == first["job_id"]
    clock["t"] += 31                                              # 61 s after the commit
    assert client.post(f"/projects/{PID}/jobs", json={"prompt": prompt}).status_code == 201


def test_naive_commit_times_are_read_as_utc(monkeypatch):
    import time as real_time
    from datetime import datetime
    import project_video_routes as r
    monkeypatch.setenv("TZ", "America/Denver")
    if hasattr(real_time, "tzset"):
        real_time.tzset()
    try:
        row = Row({"createdAtEpoch": 0.0}, 'W/"1"')
        row.metadata["timestamp"] = datetime(2027, 1, 15, 12, 0, 0)   # naive, UTC by contract
        assert r._claim_anchor(row) == 1_800_014_400.0
    finally:
        monkeypatch.delenv("TZ")
        if hasattr(real_time, "tzset"):
            real_time.tzset()
