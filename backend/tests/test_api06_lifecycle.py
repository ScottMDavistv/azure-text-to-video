"""Cross-entrypoint recovery proof with in-memory storage, no external services."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

import dispatch_recovery
import job_queue
import jobs
import project_video_routes
import storage
import synthetic_worker_cli
import video_routes
from dispatch_reconcile_cli import run_cli
from lifecycle_fixtures import Container, MP4, Table
from main import app
from project_access import Actor


class InMemoryQueue:
    """Model acceptance, invisibility, redelivery and exact acknowledgment."""
    def __init__(self):
        self.messages = []
        self.delete_count = 0
        self.lose_send_ack = True
        self.visible = True

    def send_message(self, content):
        self.messages.append(SimpleNamespace(
            content=content, id=str(len(self.messages) + self.delete_count),
            dequeue_count=0, pop_receipt=None,
        ))
        if self.lose_send_ack:
            raise ConnectionError("synthetic-send-ack-detail")

    def receive_messages(self, *, max_messages, visibility_timeout):
        assert max_messages == 1 and visibility_timeout > 0
        if not self.messages or not self.visible:
            return iter(())
        msg = self.messages[0]
        msg.dequeue_count += 1
        msg.pop_receipt = f"receipt-{msg.dequeue_count}"
        self.visible = False
        return iter((msg,))

    def delete_message(self, message_id, pop_receipt):
        assert (message_id, pop_receipt) == (
            self.messages[0].id, self.messages[0].pop_receipt)
        assert not self.visible
        self.messages.pop(0)
        self.delete_count += 1
        self.visible = True


@pytest.mark.parametrize("lost_ack", ["artifact_upload", "finalize_commit"])
def test_recover_ambiguous_dispatch_and_completion(monkeypatch, capsys, lost_ack):
    for flag in (
        "ENABLE_AUTHENTICATED_VIDEO_JOBS", "ENABLE_PROJECT_ROUTES",
        "ENABLE_SYNTHETIC_VIDEO_DISPATCH", "ENABLE_DISPATCH_RECONCILIATION",
        "ENABLE_SYNTHETIC_DISPATCH_RECONCILIATION", "ENABLE_VIDEO_DOWNLOADS",
        "ENABLE_JOB_ADMIN_ENDPOINTS", "ENABLE_SYNTHETIC_FINALIZATION_REPAIR",
    ):
        monkeypatch.setenv(flag, "true")
    for flag in (
        "ENABLE_PAID_FAL_WORKER", "ENABLE_LIVE_VIDEO_RENDERING",
        "ENABLE_WORKER_CONSUMPTION", "ALLOW_UNAUTHENTICATED_DEV",
    ):
        monkeypatch.setenv(flag, "false")
    for flag in ("VIDEO_RENDER_PROVIDER", "VIDEO_PROVIDER"):
        monkeypatch.setenv(flag, "disabled")
    monkeypatch.setenv("AZURE_SYNTHETIC_JOBS_QUEUE", "api06-synthetic-fixture")
    monkeypatch.setenv("AZURE_BLOB_CONTAINER", "api06-private-fixture")
    admin_token = "api06-synthetic-admin-fixture-token-not-a-secret"
    monkeypatch.setenv("JOB_ADMIN_TOKEN", admin_token)

    table, queue, container = Table(), InMemoryQueue(), Container()
    pid, uid = str(uuid4()), str(uuid4())
    table.create_entity({
        "PartitionKey": "projects", "RowKey": pid, "name": "Fixture",
        "ownerId": uid, "status": "active",
    })
    table.create_entity({
        "PartitionKey": f"project-members:{pid}", "RowKey": f"member:{uid}",
        "role": "owner",
    })
    for module in (dispatch_recovery, jobs, project_video_routes, storage,
                   synthetic_worker_cli):
        monkeypatch.setattr(module, "get_jobs_table_client", lambda: table)
    for module in (job_queue, synthetic_worker_cli):
        monkeypatch.setattr(module, "get_synthetic_queue_client", lambda: queue)
    monkeypatch.setattr(storage, "get_blob_container_client", lambda: container)
    monkeypatch.setattr(storage, "get_credential", lambda: None)

    def read_blob(*, container, blob):
        assert container == "api06-private-fixture"
        return fixture_container.get_blob_client(blob)

    fixture_container = container
    monkeypatch.setattr(video_routes, "BlobServiceClient", lambda **kwargs:
                        SimpleNamespace(get_blob_client=read_blob))

    def fixture_identity(token, store):
        assert token == "api06-member-fixture" and store is table
        return Actor(uid, True)

    monkeypatch.setattr(project_video_routes, "verify_project_token", fixture_identity)

    # Share one controllable clock only for dispatch; prove the hold without sleeps.
    base_time = datetime(2026, 11, 27, 16, tzinfo=timezone.utc)
    clock = [base_time]
    normalize = dispatch_recovery._utc
    monkeypatch.setattr(dispatch_recovery, "_utc", lambda value=None:
                        normalize(clock[0] if value is None else value))

    renders = []

    def render(plan):
        renders.append(plan)
        return MP4

    real_worker_once = synthetic_worker_cli.run_once
    # Replace rendering only. CLI, consumer, worker, artifact store and state
    # transitions all still run their production implementations.
    monkeypatch.setattr(synthetic_worker_cli, "run_once",
                        lambda: real_worker_once(renderer=render))
    dispatch = ["--run-once", "--lane", "synthetic", "--batch-size", "1", "--max-pages", "1"]
    admin = {"Authorization": "Bearer " + admin_token}
    with TestClient(app, headers={"Authorization": "Bearer api06-member-fixture"}) as client:
        path = f"/projects/{pid}/jobs"
        create_body = {"prompt": "A quiet lake", "operation_id": str(uuid4())}
        created = client.post(path, json=create_body)
        assert created.status_code == 201
        # R4 A22: a new request is a draft until the owner confirms it.
        assert created.json()["status"] == "draft"
        jid = created.json()["job_id"]
        path += "/" + jid
        assert client.post(path + "/queue").status_code == 409  # drafts never queue
        draft = created.json()
        confirmed = client.post(path + "/confirm", json={
            "prompt_sha256": draft["prompt_sha256"], "profile": draft["profile"],
            "duration_s": draft["duration_s"], "estimated_cents": draft["estimated_cents"],
        "draft_version": draft["draft_version"]})
        assert confirmed.status_code == 200 and confirmed.json()["status"] == "created"
        queue_path = path + "/queue"
        assert client.post(queue_path).status_code == 503
        assert client.get(path).json()["status"] == "queued"
        assert client.get(path + "/video").status_code == 409
        assert client.post(queue_path).status_code == 409
        assert table.get_entity("video", jid)["dispatchAttempts"] == 1
        assert len(queue.messages) == 1

        queue.lose_send_ack = False
        assert run_cli(dispatch) == 0
        assert len(queue.messages) == 1
        clock[0] += timedelta(seconds=dispatch_recovery.LEASE_SECONDS + 1)
        assert run_cli(dispatch) == 0
        assert table.get_entity("video", jid)["dispatchAttempts"] == 2
        assert table.get_entity("video", jid)["dispatchState"] == "sent"
        assert len(queue.messages) == 2
        assert [job_queue.parse_job_message(item.content) for item in queue.messages] == [jid, jid]

        def after_update(entity):
            if entity.get("status") == "completed":
                raise ConnectionError("synthetic-finalize-ack-detail")

        if lost_ack == "artifact_upload":
            container.lose_upload = True
        else:
            table.after_update = after_update

        assert synthetic_worker_cli.main(["--once"]) == 2
        output = capsys.readouterr()
        assert "Synthetic worker execution blocked or failed" in output.err
        assert "-ack-detail" not in output.err + output.out
        assert queue.delete_count == 0 and len(queue.messages) == 2
        assert len(renders) == container.uploads == len(container.blobs) == 1
        row = table.get_entity("video", jid)
        assert "errorType" not in row and "failedAt" not in row
        expected_status = "processing" if lost_ack == "artifact_upload" else "completed"
        assert client.get(path).json()["status"] == expected_status
        assert client.get(path + "/video").status_code == (
            409 if expected_status == "processing" else 200)

        table.after_update = None
        container.lose_upload = False
        repair_url = f"/admin/jobs/{jid}/repair-synthetic-finalization"
        body = {
            "expected_attempt": row["executionAttemptId"], "expected_etag": row.metadata["etag"],
            "confirmed_worker_stopped": True,
        }
        repaired = client.post(repair_url, headers=admin, json=body)
        assert repaired.status_code == 200, repaired.text
        assert repaired.json()["status"] == "completed"
        assert repaired.json()["replayed"] is (lost_ack == "finalize_commit")

        queue.visible = True  # Simulate visibility timeout before redelivery.
        assert [synthetic_worker_cli.main(["--once"]) for _ in range(3)] == [0, 0, 0]
        assert capsys.readouterr().out.splitlines() == ["acknowledged", "acknowledged", "empty"]
        assert queue.delete_count == 2 and not queue.messages
        assert len(renders) == container.uploads == len(container.blobs) == 1
        done = table.get_entity("video", jid)
        name = f"renders/{jid}/attempts/{done['executionAttemptId']}.mp4"
        assert list(container.blobs) == [name]
        assert done["blobName"] == name and done["artifactSha256"] == sha256(MP4).hexdigest()
        assert "errorType" not in done and "failedAt" not in done
        assert client.get(path).json()["status"] == "completed"
        video = client.get(path + "/video")
        assert video.status_code == 200 and video.content == MP4
        assert video.headers["cache-control"] == "private, no-store"
        replay = client.post(f"/projects/{pid}/jobs", json=create_body)
        assert replay.status_code == 201 and replay.json()["job_id"] == jid
        assert replay.json()["status"] == "completed"
        assert [key for key in table.rows if key[0] == "video" and not key[1].startswith("~")] == [("video", jid)]
