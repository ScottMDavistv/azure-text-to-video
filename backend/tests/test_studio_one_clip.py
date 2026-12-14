"""The real Studio HTTP, claim, provider adapter, settlement and delivery path.

Only token verification and external transports are replaced. The MP4 goes
through real FFmpeg. An offline wire counts the exact provider operations.
"""
import hashlib
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from azure.core.exceptions import AzureError
from fastapi.testclient import TestClient

import project_video_routes as routes
from budgeted_worker_service import process_one_clip_job
from duration_policy import WAN26_PROFILE
from fal_one_clip import OneClipHeld
from fal_provider import FalQueueClient
from finance_controls import PARTITION, load
from main import app
from one_clip_fixtures import Table, Wire, settlement_env
from one_clip_pilot_cli import membership_authorizer
from one_clip_receipts import settle_one_clip
from paid_admission import duration_key
from project_access import Actor
from project_models import Project, ProjectRole
from project_store import add_membership, create_project
from storage import PrivateOneClipWriter
from test_one_clip_billing_source import created_for, event, source_for
from test_one_clip_media import Container, Download, clip  # noqa: F401
from test_project_draft_confirm import confirm_body


class PrivateContainer(Container):
    container_name = "studio-private"

    def upload_blob(self, data, **options):
        self.metadata = options["metadata"]
        super().upload_blob(data, **options)

    def get_blob_properties(self):
        return SimpleNamespace(size=len(self.data), etag='"fixture-artifact"', metadata=self.metadata)

    def download_blob(self, **options):
        if options:
            assert options["etag"] == '"fixture-artifact"'
        return self


class HistoryPages:
    def __init__(self, rows, size):
        self.remaining = list(rows)
        self.size = size
        self.continuation_token = None

    def by_page(self):
        return self

    def __next__(self):
        if not self.remaining:
            raise StopIteration
        page, self.remaining = self.remaining[:self.size], self.remaining[self.size:]
        self.continuation_token = "internal" if self.remaining else None
        return iter(page)


class StudioTable(Table):
    def create_entity(self, entity, **kw):
        if entity["PartitionKey"] == "studio-admin-access":
            assert kw == {"retry_total": 0}
        if entity["PartitionKey"] in {"studio-vault-readiness", "studio-auto-settlement", "studio-auto-settlement-outcome",
                                      "studio-admin-settlement-request", "studio-admin-settlement",
                                      "studio-admin-settlement-outcome"}:
            assert kw == {"retry_total": 0, "permit_redirects": False}
        return super().create_entity(entity)

    def get_entity(self, partition_key, row_key, **kw):
        if kw:
            assert kw == {"retry_total": 0, "permit_redirects": False}
        return super().get_entity(partition_key, row_key)

    def query_entities(self, query_filter, **kw):
        if "parameters" not in kw:
            return super().query_entities(query_filter, **kw)
        parameters = kw["parameters"]
        assert "PartitionKey eq @partition" in query_filter and "projectId eq @project" in query_filter
        assert ("status ne @draft" in query_filter) == ("draft" in parameters)
        assert "RowKey lt @claim" in query_filter
        assert ("createdBy eq @owner" in query_filter) == ("owner" in parameters)
        assert ("RowKey gt @after" in query_filter) == ("after" in parameters)
        rows = [row for (partition, key), row in sorted(self.rows.items())
                if partition == parameters["partition"] and row.get("projectId") == parameters["project"]
                and ("draft" not in parameters or row.get("status") != parameters["draft"])
                and key < parameters["claim"]
                and ("owner" not in parameters or row.get("createdBy") == parameters["owner"])
                and key > parameters.get("after", "")]
        return HistoryPages([{key: row[key] for key in kw["select"] if key in row} for row in rows],
                            kw["results_per_page"])


@pytest.fixture
def owner_app(monkeypatch):
    import storage
    jobs = StudioTable()
    pid, owner, other = (str(uuid4()) for _ in range(3))
    create_project(jobs, Project(pid, "Offline Studio", owner))
    add_membership(jobs, pid, owner, ProjectRole.OWNER)
    add_membership(jobs, pid, other, ProjectRole.MEMBER)
    for k, v in {
        "ENABLE_AUTHENTICATED_VIDEO_JOBS": "true", "ENABLE_PROJECT_ROUTES": "true",
        "ENABLE_VIDEO_DOWNLOADS": "true", "ENABLE_LOCAL_STUDIO_ONE_CLIP": "true",
        "STUDIO_ONE_CLIP_OWNER_ID": owner, "STUDIO_ONE_CLIP_PROJECT_ID": pid,
        "STUDIO_ONE_CLIP_STORAGE_ACCOUNT": "stoffline",
        "STUDIO_ONE_CLIP_TABLE": "StudioJobs",
        "STUDIO_ONE_CLIP_CONTAINER": "studio-private",
        "AZURE_STORAGE_ACCOUNT": "stoffline",
    }.items():
        monkeypatch.setenv(k, v)
    for name, value in (("STORAGE_ACCOUNT", "stoffline"), ("JOBS_TABLE", "StudioJobs"),
                        ("BLOB_CONTAINER", "studio-private")):
        monkeypatch.setattr(storage, name, value)
    for key in ("global:fal", f"project:{pid}"):
        jobs.create_entity({"PartitionKey": PARTITION, "RowKey": key, "currency": "USD",
                            "ceilingCents": 100, "reservedCents": 0, "spentCents": 0})
    jobs.create_entity({"PartitionKey": PARTITION, "RowKey": duration_key(pid),
                        "ceilingSeconds": 5, "reservedSeconds": 0, "usedSeconds": 0})
    monkeypatch.setattr(routes, "get_jobs_table_client", lambda: jobs)
    monkeypatch.setattr(routes, "verify_project_token",
                        lambda token, table: Actor(owner if token in {"owner", "offline-mocked-account-A"} else other, True))
    container = PrivateContainer()
    monkeypatch.setattr(storage, "get_blob_container_client", lambda: container)
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 8001)) as http:
        yield SimpleNamespace(http=http, owner=owner, other=other, pid=pid, jobs=jobs, container=container,
                              url=f"/projects/{pid}/jobs", headers={"Authorization": "Bearer owner"})


def create(a, text="A blue cube on a grey floor", **extra):
    body = {"prompt": text, "profile": WAN26_PROFILE, "duration_s": 5,
            "operation_id": str(uuid4()), **extra}
    return a.http.post(a.url, json=body, headers=a.headers)


def ready(a):
    draft = create(a).json()
    target = f"{a.url}/{draft['job_id']}"
    assert a.http.post(target + "/queue", headers=a.headers).status_code == 409
    assert a.http.post(target + "/confirm", headers=a.headers,
                       json=confirm_body(draft, estimated_cents=49)).status_code == 409
    assert a.http.post(target + "/confirm", headers=a.headers,
                       json=confirm_body(draft)).json()["status"] == "created"
    assert load(a.jobs, duration_key(a.pid))["reservedSeconds"] == 0
    for _ in range(2):
        r = a.http.post(target + "/queue", headers=a.headers)
        assert r.status_code == 200, r.text
        assert r.json() == {"job_id": draft["job_id"], "status": "queued", "dispatched": False}
    assert load(a.jobs, duration_key(a.pid))["reservedSeconds"] == 5
    assert load(a.jobs, "global:fal")["reservedCents"] == 50
    return draft, target


def history_row(a, key, **overrides):
    a.jobs.create_entity({"PartitionKey": "video", "RowKey": key,
                          "projectId": a.pid, "createdBy": a.owner, "status": "completed",
                          "createdAt": "2026-12-05T15:35:00Z", "prompt": "private fixture prompt",
                          "internalUrl": "https://private.invalid/never-list", **overrides})


def test_my_jobs_filters_server_side_and_rechecks_owner_project(owner_app, monkeypatch):
    a = owner_app
    own_id = str(uuid4())
    history_row(a, own_id)
    history_row(a, str(uuid4()), projectId=str(uuid4()))
    history_row(a, str(uuid4()), createdBy=a.other)
    history_row(a, str(uuid4()), status="draft")
    history_row(a, "~dedupe:fixture")
    history_row(a, str(uuid4()), createdBy=None)
    before = dict(a.jobs.rows)
    assert a.http.get(a.url).status_code == 401
    assert a.http.get(a.url, headers={"Authorization": "Bearer member"}).status_code == 403
    assert a.http.get(a.url, params={"after": "../bad"}, headers=a.headers).status_code == 422
    response = a.http.get(a.url, headers=a.headers)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert response.json() == {"jobs": [{"job_id": own_id, "status": "completed",
                                        "created_at": "2026-12-05T15:35:00+00:00"}], "next_after": None}
    def storage_ignored_projection(*_args, **_kwargs):
        return HistoryPages([row for _, row in sorted(a.jobs.rows.items())], 100)
    monkeypatch.setattr(a.jobs, "query_entities", storage_ignored_projection)
    assert a.http.get(a.url, headers=a.headers).json() == response.json()
    assert a.jobs.rows == before
    assert a.jobs.updates == 0


def test_my_jobs_cursor_finishes_without_duplicates(owner_app):
    a = owner_app
    ids = sorted(str(uuid4()) for _ in range(27))
    for key in ids:
        history_row(a, key)
    first = a.http.get(a.url, headers=a.headers).json()
    second = a.http.get(a.url, params={"after": first["next_after"]}, headers=a.headers).json()
    assert [job["job_id"] for job in first["jobs"]] == ids[:25]
    assert first["next_after"] == ids[24]
    assert [job["job_id"] for job in second["jobs"]] == ids[25:]
    assert second["next_after"] is None


def test_my_jobs_holds_on_nonterminal_pages_that_cannot_be_completed(owner_app, monkeypatch):
    a = owner_app
    class EmptyContinuation:
        continuation_token = "internal"
        pages = 0
        def by_page(self):
            return self
        def __next__(self):
            self.pages += 1
            return iter([])
    pager = EmptyContinuation()
    monkeypatch.setattr(a.jobs, "query_entities", lambda *_a, **_kw: pager)
    assert a.http.get(a.url, headers=a.headers).status_code == 503
    assert pager.pages == routes.JOB_HISTORY_STORAGE_PAGES


def test_my_jobs_local_lane_respects_existing_gate(owner_app, monkeypatch):
    a = owner_app
    history_row(a, str(uuid4()), studioLane="studio-one-clip-v1")
    assert len(a.http.get(a.url, headers=a.headers).json()["jobs"]) == 1
    monkeypatch.setenv("ENABLE_LOCAL_STUDIO_ONE_CLIP", "false")
    assert a.http.get(a.url, headers=a.headers).json()["jobs"] == []


@pytest.fixture
def admin_app(owner_app, monkeypatch):
    a = owner_app
    tenant, oid, clone_oid = (str(uuid4()) for _ in range(3))
    a.admin = f"/projects/{a.pid}/studio-admin"
    def identity(token, _table):
        if token in ("owner", "offline-mocked-account-A"):
            return Actor(a.owner, True, entra_tenant_id=tenant, entra_object_id=oid)
        if token == "wrong-oid":
            return Actor(a.owner, True, entra_tenant_id=tenant, entra_object_id=clone_oid)
        if token == "wrong-tenant":
            return Actor(a.owner, True, entra_tenant_id=clone_oid, entra_object_id=oid)
        return Actor(a.other, True, system_admin=True)
    monkeypatch.setattr(routes, "verify_project_token", identity)
    for k, v in {"ENABLE_STUDIO_ADMIN": "true", "STUDIO_ADMIN_TENANT_ID": tenant,
                 "STUDIO_ADMIN_OBJECT_ID": oid}.items():
        monkeypatch.setenv(k, v)
    return a


def test_admin_diagnostics_read_redacted_readiness_without_vault_calls(admin_app, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from studio_runtime_readiness import config_hash, publish

    a = admin_app
    render, settle = (str(uuid4()) for _ in range(2))
    scope = {
        "STUDIO_FAL_VAULT_NAME": "offline-vault",
        "STUDIO_FAL_RENDER_CLIENT_ID": render, "STUDIO_FAL_SETTLEMENT_CLIENT_ID": settle,
        "STUDIO_FAL_RENDER_SECRET_VERSION": "1" * 32,
        "STUDIO_FAL_BILLING_SECRET_VERSION": "2" * 32,
        "STUDIO_FAL_REQUESTS_SECRET_VERSION": "3" * 32,
    }
    for k, v in scope.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("ENABLE_STUDIO_VAULT_READINESS", "true")
    now = datetime.now(timezone.utc)
    expiration = now + timedelta(hours=2)
    publish(a.jobs, project=a.pid, role="render", client_id=render, checked=now, expires=expiration,
            config=config_hash(scope, "render"))
    before = dict(a.jobs.rows)
    url = a.admin + "/access"
    assert a.http.get(url, headers={"Authorization": "Bearer member"}).status_code == 403
    checked = a.http.get(url, headers=a.headers).json()
    assert checked["vault_readiness"] == {
        "render": {"state": "verified", "checked_at": now.isoformat(), "expires_at": expiration.isoformat()},
        "settlement": {"state": "unverified", "checked_at": None, "expires_at": None},
    }
    assert render not in str(checked) and scope["STUDIO_FAL_RENDER_SECRET_VERSION"] not in str(checked)
    assert a.jobs.rows == before
    monkeypatch.setenv("STUDIO_FAL_RENDER_SECRET_VERSION", "f" * 32)
    assert a.http.get(url, headers=a.headers).json()["vault_readiness"]["render"]["state"] == "unverified"
    with TestClient(app, base_url="http://localhost", client=("192.0.2.9", 8001)) as http:
        assert "vault_readiness" not in http.get(url, headers=a.headers).json()


def test_admin_is_default_off_and_denies_direct_calls(admin_app, monkeypatch):
    a = admin_app
    job = str(uuid4())
    history_row(a, job, createdBy=a.other)
    suffixes = ("access", "jobs", f"jobs/{job}", f"jobs/{job}/media",
                f"jobs/{job}/media/preview", f"jobs/{job}/media/download")
    for suffix in suffixes:
        assert a.http.get(f"{a.admin}/{suffix}").status_code == 401
        for token in ("member", "wrong-oid", "wrong-tenant"):
            assert a.http.get(f"{a.admin}/{suffix}",
                              headers={"Authorization": f"Bearer {token}"}).status_code == 403
    monkeypatch.delenv("ENABLE_STUDIO_ADMIN")
    for suffix in suffixes:
        assert a.http.get(f"{a.admin}/{suffix}", headers=a.headers).status_code == 403, suffix
    assert not any(k[0] == "studio-admin-access" for k in a.jobs.rows)


def test_admin_list_is_project_scoped_and_open_creates_minimal_audit(admin_app):
    a = admin_app
    own, other, other_project = (str(uuid4()) for _ in range(3))
    history_row(a, own, status="draft", durationSeconds=5, estimatedCents=50)
    history_row(a, other, createdBy=a.other, durationSeconds=10, estimatedCents=100)
    history_row(a, other_project, projectId=str(uuid4()), createdBy=a.other)
    response = a.http.get(a.admin + "/access", headers=a.headers)
    assert response.json() == {"admin": True, "project_read": True, "downloads_enabled": True,
                               "project_name": "Offline Studio"}
    before = dict(a.jobs.rows)
    listed = a.http.get(a.admin + "/jobs", headers=a.headers)
    assert listed.status_code == 200 and listed.headers["cache-control"] == "private, no-store"
    assert {row["job_id"] for row in listed.json()["jobs"]} == {own, other}
    assert "prompt" not in listed.text and "private.invalid" not in listed.text
    assert a.jobs.rows == before
    assert a.http.get(a.url + "/" + other, headers=a.headers).status_code == 404
    assert a.http.get(a.admin + "/jobs/" + other_project, headers=a.headers).status_code == 404
    denial = a.http.get(f"/projects/{uuid4()}/studio-admin/jobs", headers=a.headers)
    assert denial.status_code == 403
    opened = a.http.get(a.admin + "/jobs/" + other, headers=a.headers)
    assert opened.status_code == 200 and opened.json()["prompt"] == "private fixture prompt"
    assert opened.json()["estimated_cents"] == 100
    [audit] = [value for key, value in a.jobs.rows.items() if key[0] == "studio-admin-access"]
    assert set(audit) == {"PartitionKey", "RowKey", "actorId", "projectId", "jobId", "action", "atUtc"}
    assert (audit["actorId"], audit["projectId"], audit["jobId"], audit["action"]) == (a.owner, a.pid, other, "open")


@pytest.mark.parametrize("client_ip, studio_enabled", [("192.0.2.9", True), ("127.0.0.1", False)])
def test_admin_studio_lane_denied_outside_enabled_local_studio(
    admin_app, monkeypatch, client_ip, studio_enabled,
):
    a = admin_app
    studio_job, ordinary_job = (str(uuid4()) for _ in range(2))
    history_row(a, studio_job, studioLane="studio-one-clip-v1")
    history_row(a, ordinary_job, createdBy=a.other)
    # Confirm the same pinned admin can see the seeded Studio job on loopback.
    allowed = a.http.get(a.admin + "/jobs", headers=a.headers)
    assert allowed.status_code == 200
    assert {row["job_id"] for row in allowed.json()["jobs"]} == {studio_job, ordinary_job}

    monkeypatch.setenv("ENABLE_LOCAL_STUDIO_ONE_CLIP", "true" if studio_enabled else "false")

    def unexpected_media_read(*_args, **_kwargs):
        pytest.fail("Denied Studio media must never reach blob verification")

    monkeypatch.setattr(routes, "verified_job_video", unexpected_media_read)
    before = dict(a.jobs.rows)
    with TestClient(app, base_url="http://localhost", client=(client_ip, 8001)) as http:
        listed = http.get(a.admin + "/jobs", headers=a.headers)
        assert listed.status_code == 200
        assert [row["job_id"] for row in listed.json()["jobs"]] == [ordinary_job]
        for suffix in ("", "/media", "/media/preview", "/media/download"):
            denied = http.get(f"{a.admin}/jobs/{studio_job}{suffix}", headers=a.headers)
            assert denied.status_code == 403, suffix
            assert "private fixture prompt" not in denied.text
    assert a.jobs.rows == before  # including the Admin audit partition


def test_admin_preview_and_download_recheck_and_audit_before_bytes(admin_app, monkeypatch):
    a = admin_app
    key = str(uuid4())
    history_row(a, key, createdBy=a.other)
    media = a.admin + f"/jobs/{key}/media"
    payload = b"synthetic video data"
    monkeypatch.setattr(routes, "verified_job_video", lambda *_: {"size_bytes": len(payload), "data": payload})
    assert a.http.get(media, headers=a.headers).json()["size_bytes"] == len(payload)
    for action in ("preview", "download"):
        response = a.http.get(media + "/" + action, headers=a.headers)
        assert response.status_code == 200 and response.content == payload
        assert response.headers["cache-control"] == "private, no-store"
    assert {value["action"] for k, value in a.jobs.rows.items() if k[0] == "studio-admin-access"} == {"preview", "download"}
    monkeypatch.setattr(a.jobs, "create_entity", lambda *_args, **_kwargs: (_ for _ in ()).throw(AzureError("redact")))
    assert a.http.get(a.admin + "/jobs/" + key, headers=a.headers).status_code == 503
    held = a.http.get(media + "/download", headers=a.headers)
    assert held.status_code == 503 and payload not in held.content and "redact" not in held.text
    assert a.jobs.updates == 0


def worker(a, draft, clip, monkeypatch):
    wire = Wire()
    for k in ("ENABLE_ONE_CLIP_PILOT_READINESS", "ENABLE_FAL_ONE_CLIP", "ENABLE_PAID_FAL_WORKER",
              "ACKNOWLEDGE_PROVIDER_BILLING_RISK"):
        monkeypatch.setenv(k, "true")
    from worker_readiness import ONE_CLIP_PILOT_FLAG
    monkeypatch.setenv(ONE_CLIP_PILOT_FLAG, "true")
    monkeypatch.setenv("ENABLE_STUDIO_VAULT_RENDER", "true")
    # Model the dedicated Vault worker independently of blank keys inherited
    # from the CI job. Tests of the refusal reintroduce each variable below.
    for key in ("FAL_KEY", "FAL_API_KEY", "FAL_BILLING_KEY", "FAL_REQUESTS_KEY"):
        monkeypatch.delenv(key, raising=False)
    args = dict(enabled=True, job_id=draft["job_id"], project_id=a.pid, owner_id=a.owner,
                jobs_table=a.jobs, finance_table=a.jobs, submission_table=a.jobs,
                client=FalQueueClient(one_clip=True, model_id="wan/v2.6/text-to-video",
                                     api_key="offline-fixture-not-a-key", session=wire),
                artifact_writer=PrivateOneClipWriter(a.container), media_session=Download(clip),
                authorize_job=membership_authorizer(a.jobs))
    return args, wire


def approve(draft, monkeypatch):
    monkeypatch.setenv("STUDIO_ONE_CLIP_APPROVED_JOB_ID", draft["job_id"])
    monkeypatch.setenv("STUDIO_ONE_CLIP_APPROVED_CENTS", "50")


def test_prompt_to_verified_private_download(owner_app, clip, monkeypatch):
    a = owner_app
    draft, target = ready(a)
    args, wire = worker(a, draft, clip, monkeypatch)
    with pytest.raises(OneClipHeld):
        process_one_clip_job(**args)
    assert wire.calls == []
    approve(draft, monkeypatch)
    assert process_one_clip_job(**args)["status"] == "awaiting_verified_charge"
    assert process_one_clip_job(**args)["status"] == "awaiting_verified_charge"
    posts = [call for call in wire.calls if call[0] == "POST"]
    assert len(posts) == 1 and posts[0][2]["json"]["prompt"] == draft["prompt"]
    assert posts[0][2]["json"]["enable_safety_checker"] is True
    details = a.http.get(target, headers=a.headers).json()
    assert details["status"] == "processing"
    assert details["artifact_status"] == "recorded"
    assert details["billing_status"] == "awaiting_verified_charge"
    assert details["settlement_evidence"] == {"request_id": wire.rid, "sha256": hashlib.sha256(clip).hexdigest(),
                                              "bytes": len(clip)}
    before_media = dict(a.jobs.rows)
    assert a.http.get(target + "/video").status_code == 401
    assert a.http.get(target + "/video", headers={"Authorization": "Bearer member"}).status_code == 403
    assert a.http.get(target + "/video/metadata", headers=a.headers).json()["size_bytes"] == len(clip)
    early = a.http.get(target + "/video", headers=a.headers)
    assert (early.status_code, early.headers["cache-control"], early.content) == (200, "private, no-store", clip)
    assert a.jobs.rows == before_media
    from datetime import datetime, timedelta, timezone

    settlement_env(monkeypatch)
    bill = {k: v for k, v in args.items() if k not in {"client", "media_session"}}
    bill["read_keys"] = ("offline-billing-key", "offline-requests-key")
    bill["pin"] = details["settlement_evidence"]
    bill["not_after"] = datetime.now(timezone.utc) + timedelta(minutes=10)
    bill["source"] = source_for(args, wire.rid, [event(created_for(args), wire.rid)])
    with pytest.raises(OneClipHeld):
        settle_one_clip(**{**bill, "pin": {**bill["pin"], "request_id": str(uuid4())}})
    assert load(a.jobs, "global:fal")["spentCents"] == 0
    bill["source"] = source_for(args, wire.rid, [])
    with pytest.raises(OneClipHeld):
        settle_one_clip(**bill)
    assert a.http.get(target + "/video", headers=a.headers).content == clip
    assert load(a.jobs, "global:fal")["spentCents"] == 0
    bill["source"] = source_for(args, wire.rid, [event(created_for(args), wire.rid)])
    assert settle_one_clip(**bill)["status"] == "completed"
    assert load(a.jobs, duration_key(a.pid))["usedSeconds"] == 5
    assert load(a.jobs, "global:fal")["spentCents"] == 50
    assert a.http.get(target + "/video").status_code == 401
    assert a.http.get(target + "/video", headers={"Authorization": "Bearer member"}).status_code == 403
    metadata = a.http.get(target + "/video/metadata", headers=a.headers)
    assert metadata.json()["size_bytes"] == len(clip)
    video = a.http.get(target + "/video", headers=a.headers)
    assert (video.status_code, video.headers["cache-control"], video.content) == (200, "private, no-store", clip)
    a.container.data = bytes([a.container.data[0] ^ 1]) + a.container.data[1:]
    assert a.http.get(target + "/video", headers=a.headers).status_code == 409
    later = create(a, text="Another prompt").json()
    later_target = f"{a.url}/{later['job_id']}"
    assert a.http.post(later_target + "/confirm", headers=a.headers, json=confirm_body(later)).status_code == 200
    assert a.http.post(later_target + "/queue", headers=a.headers).status_code == 409
    assert len([call for call in wire.calls if call[0] == "POST"]) == 1


def test_lost_provider_reply_never_posts_again(owner_app, clip, monkeypatch):
    a = owner_app
    draft, _ = ready(a)
    args, wire = worker(a, draft, clip, monkeypatch)
    approve(draft, monkeypatch)
    wire.lost = True
    for _ in range(2):
        with pytest.raises(OneClipHeld):
            process_one_clip_job(**args)
    assert [call[0] for call in wire.calls] == ["POST"]
    assert a.container.writes == 0


@pytest.mark.parametrize("studio_flag, studio_setting, typo", [
    (True, False, False),
    (True, False, True),
    (False, True, False),
    (False, False, True),
])
def test_studio_render_rejects_missing_exact_vault_switch_before_dependencies(
    owner_app, clip, monkeypatch, studio_flag, studio_setting, typo,
):
    import one_clip_pilot_cli as cli

    a = owner_app
    draft, _ = ready(a)
    _, wire = worker(a, draft, clip, monkeypatch)
    approve(draft, monkeypatch)
    monkeypatch.delenv("ENABLE_STUDIO_VAULT_RENDER", raising=False)
    if not studio_flag:
        monkeypatch.delenv("ENABLE_LOCAL_STUDIO_ONE_CLIP", raising=False)
        for name in tuple(os.environ):
            if name.startswith("STUDIO_ONE_CLIP_"):
                monkeypatch.delenv(name)
    if studio_setting:
        monkeypatch.setenv("STUDIO_FAL_VAULT_NAME", "offline-studio-vault")
    if typo:
        monkeypatch.setenv("ENABLE_STUDIO_VAULT_RENDR", "true")
    monkeypatch.setenv("FAL_KEY", "offline-legacy-credential")

    def forbidden():
        pytest.fail("No dependency construction with incomplete Vault configuration")

    monkeypatch.setattr(cli, "production_deps", forbidden)
    monkeypatch.setattr(cli, "vault_dependencies", forbidden)
    assert cli.run(draft["job_id"], a.pid, a.owner, enable_paid_run=True)["status"] == "held"
    assert wire.calls == [] and a.container.writes == 0
    assert a.jobs.rows["video", draft["job_id"]]["status"] == "queued"


def test_stored_studio_job_cannot_render_as_a_legacy_job(owner_app, clip, monkeypatch):
    from copy import deepcopy

    a = owner_app
    draft, _ = ready(a)
    args, wire = worker(a, draft, clip, monkeypatch)
    approve(draft, monkeypatch)
    # Simulate a direct worker caller that presents a valid legacy credential
    # and no Studio activation flag. The durable Studio job is still decisive.
    monkeypatch.delenv("ENABLE_STUDIO_VAULT_RENDER", raising=False)
    monkeypatch.delenv("ENABLE_LOCAL_STUDIO_ONE_CLIP", raising=False)
    for name in tuple(os.environ):
        if name.startswith(("STUDIO_FAL_", "STUDIO_ONE_CLIP_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("FAL_KEY", "offline-legacy-credential")
    def forbidden():
        pytest.fail("Legacy mode must not reach Studio storage or reservation checks")

    monkeypatch.setattr("studio_one_clip.require_storage", forbidden)
    before = deepcopy(a.jobs.rows)
    with pytest.raises(OneClipHeld):
        process_one_clip_job(**args)
    assert wire.calls == [] and a.container.writes == 0 and a.jobs.rows == before


@pytest.mark.parametrize("key", ["FAL_KEY", "FAL_API_KEY", "FAL_BILLING_KEY", "FAL_REQUESTS_KEY"])
def test_vault_worker_refuses_even_an_empty_key_variable(owner_app, clip, monkeypatch, key):
    from copy import deepcopy

    a = owner_app
    draft, _ = ready(a)
    args, wire = worker(a, draft, clip, monkeypatch)
    approve(draft, monkeypatch)
    monkeypatch.setenv(key, "")
    before = deepcopy(a.jobs.rows)
    with pytest.raises(OneClipHeld):
        process_one_clip_job(**args)
    assert wire.calls == [] and a.container.writes == 0
    assert a.jobs.rows == before


def test_vault_render_worker_never_falls_back_to_the_historical_credential(owner_app, clip, monkeypatch):
    from contextlib import contextmanager
    import one_clip_pilot_cli as cli

    a = owner_app
    draft, _ = ready(a)
    deps, wire = worker(a, draft, clip, monkeypatch)
    approve(draft, monkeypatch)
    calls = []

    @contextmanager
    def missing():
        calls.append("vault")
        raise RuntimeError("vault failure with fixture details")
        yield  # pragma: no cover

    def forbidden():
        pytest.fail("Historical credential path cannot be used in Vault mode")

    monkeypatch.setenv("ENABLE_STUDIO_VAULT_RENDER", "true")
    for name in ("FAL_KEY", "FAL_API_KEY", "FAL_BILLING_KEY", "FAL_REQUESTS_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cli, "vault_dependencies", missing)
    monkeypatch.setattr(cli, "production_deps", forbidden)
    ids = draft["job_id"], a.pid, a.owner
    assert cli.run(*ids, enable_paid_run=False)["status"] == "held"
    assert calls == []
    monkeypatch.setenv("ENABLE_STUDIO_VAULT_RENDER", "TRUE")
    assert cli.run(*ids, enable_paid_run=True)["status"] == "held"
    assert calls == []
    monkeypatch.setenv("ENABLE_STUDIO_VAULT_RENDER", "true")
    receipt = cli.run(*ids, enable_paid_run=True)
    assert (receipt["status"], receipt["reason_code"], receipt["fal_submission"]) == (
        "held", "BOOTSTRAP_FAILED", "not_attempted_in_execution")
    assert receipt["job_id"] == ids[0] and "fixture details" not in str(receipt)
    assert calls == ["vault"] and wire.calls == []
    assert a.jobs.rows["video", ids[0]]["status"] == "queued"

    @contextmanager
    def configured():
        calls.append("vault")
        yield deps

    monkeypatch.setattr(cli, "vault_dependencies", configured)
    assert cli.run(*ids, enable_paid_run=True)["status"] == "awaiting_verified_charge"
    assert len([call for call in wire.calls if call[0] == "POST"]) == 1


def test_pending_media_preserves_admin_gates_and_fails_on_drift(admin_app, clip, monkeypatch):
    a = admin_app
    draft, target = ready(a)
    admin_media = f"{a.admin}/jobs/{draft['job_id']}/media"
    assert a.http.get(target + "/video", headers=a.headers).status_code == 409
    args, wire = worker(a, draft, clip, monkeypatch)
    approve(draft, monkeypatch)
    assert process_one_clip_job(**args)["status"] == "awaiting_verified_charge"
    job = a.jobs.rows["video", draft["job_id"]]
    assert a.http.get(admin_media + "/preview").status_code == 401
    assert a.http.get(admin_media + "/preview", headers={"Authorization": "Bearer member"}).status_code == 403
    meta = a.http.get(admin_media, headers=a.headers)
    assert meta.status_code == 200 and meta.headers["cache-control"] == "private, no-store"
    assert meta.json() == {"job_id": draft["job_id"], "status": "processing", "available": True,
                           "content_type": "video/mp4", "size_bytes": len(clip)}
    for action in ("preview", "download"):
        assert a.http.get(admin_media + "/" + action, headers=a.headers).content == clip
    audit = {r["action"] for (partition, _), r in a.jobs.rows.items() if partition == "studio-admin-access"}
    assert audit == {"preview", "download"}
    assert job["status"] == "processing"
    assert job["billingStatus"] == "awaiting_verified_charge"
    assert load(a.jobs, "global:fal")["reservedCents"] == 50
    assert len([call for call in wire.calls if call[0] == "POST"]) == 1

    a.container.data = bytes([a.container.data[0] ^ 1]) + a.container.data[1:]
    assert a.http.get(target + "/video", headers=a.headers).status_code == 409
    before = dict(a.jobs.rows)
    assert a.http.get(admin_media, headers=a.headers).status_code == 409
    assert a.http.get(admin_media + "/download", headers=a.headers).status_code == 409
    assert a.jobs.rows == before

    a.container.data = clip
    job["status"] = "failed"
    assert a.http.get(target, headers=a.headers).json().get("artifact_status") is None
    assert a.http.get(target + "/video", headers=a.headers).status_code == 409
    assert a.http.get(admin_media, headers=a.headers).status_code == 409
    assert a.http.get(admin_media + "/download", headers=a.headers).status_code == 409


@pytest.mark.parametrize("billed, expire", [(False, False), (True, False), (False, True)])
def test_dedicated_worker_feeds_scoped_admin_timeline(admin_app, clip, monkeypatch, billed, expire):
    from contextlib import contextmanager
    from datetime import timedelta
    from studio_settlement_worker import execute


    a = admin_app
    draft, _ = ready(a)
    jid = draft["job_id"]
    args, wire = worker(a, draft, clip, monkeypatch)
    approve(draft, monkeypatch)
    assert process_one_clip_job(**args)["status"] == "awaiting_verified_charge"

    settlement_env(monkeypatch)
    timeline = f"{a.admin}/jobs/{jid}/settlement"
    before = a.http.get(timeline, headers=a.headers)
    assert before.status_code == 200 and before.headers["cache-control"] == "private, no-store"
    assert before.json()["request_id"] == wire.rid and before.json()["artifact_verified_at"]
    assert before.json()["billing_check"] == "not_started"
    assert a.http.get(timeline).status_code == 401
    for token in ("member", "wrong-oid", "wrong-tenant"):
        assert a.http.get(timeline, headers={"Authorization": f"Bearer {token}"}).status_code == 403
    calls = []

    @contextmanager
    def clients():
        yield a.jobs, args["artifact_writer"], object(), args["authorize_job"]

    def keys():
        calls.append("key-read")
        assert ("studio-auto-settlement", jid) in a.jobs.rows
        return "fixture-billing:offline", "fixture-requests:offline"

    source = source_for(args, wire.rid, [event(created_for(args), wire.rid)] if billed else [])
    def capture_factory(**kw):
        assert (kw["pinned_request_id"], kw["billing_key"], kw["requests_key"]) == (
            wire.rid, "fixture-billing:offline", "fixture-requests:offline")
        calls.append("billing-attempt")
        return source.captures

    monkeypatch.setattr("one_clip_settle_cli.captures_for", capture_factory)
    now = created_for(args) + timedelta(seconds=71)
    deadline = now + timedelta(minutes=20)
    options = {"clients": clients, "key_reader": keys, "clock": lambda: now}
    assert execute(jid, a.pid, a.owner, deadline, **options) == "disabled"
    assert not calls
    monkeypatch.setenv("ENABLE_STUDIO_AUTO_SETTLEMENT", "true")
    assert execute(jid, a.pid, a.owner, deadline, **options) == ("settled" if billed else "admin_review")
    assert execute(jid, a.pid, a.owner, deadline, **options) in {"already_claimed", "not_ready"}
    assert calls == ["key-read", "billing-attempt"]
    facts = a.http.get(timeline, headers=a.headers).json()
    assert set(facts) == {"job_id", "request_id", "artifact_verified_at", "reserved_cents",
                          "ledger", "billing_check", "actual_cents", "admin_check", "can_verify_and_settle"}
    assert facts["billing_check"] == "finished"
    assert facts["ledger"] == ("committed" if billed else "not_written")
    assert facts["actual_cents"] == (50 if billed else None)
    assert load(a.jobs, "global:fal")["reservedCents"] == (0 if billed else 50)
    assert load(a.jobs, "global:fal")["spentCents"] == (50 if billed else 0)
    assert facts["can_verify_and_settle"] is False
    assert a.http.post(timeline, headers=a.headers, json={"request_id": wire.rid}).status_code == 403
    monkeypatch.setenv("ENABLE_STUDIO_ADMIN_SETTLEMENT", "true")
    monkeypatch.setattr("studio_settlement_status._now", lambda: now)
    assert a.http.post(timeline, headers={"Authorization": "Bearer member"},
                       json={"request_id": wire.rid}).status_code == 403
    if billed:
        assert a.http.post(timeline, headers=a.headers, json={"request_id": wire.rid}).status_code == 409
    else:
        assert execute(jid, a.pid, a.owner, deadline, manual=True, **options) == "not_ready"
        assert a.http.get(timeline, headers=a.headers).json()["can_verify_and_settle"] is True
        outcome_key = "studio-auto-settlement-outcome", jid
        outcome = a.jobs.rows[outcome_key]
        outcome["ledger"] = "uncertain"
        assert a.http.post(timeline, headers=a.headers, json={"request_id": wire.rid}).status_code == 409
        outcome["ledger"] = "not_written"
        assert a.http.post(timeline, headers=a.headers, json={"request_id": str(uuid4())}).status_code == 409
        assert a.http.post(timeline, headers=a.headers, json={"request_id": wire.rid}).status_code == 202
        assert a.http.post(timeline, headers=a.headers, json={"request_id": wire.rid}).status_code == 409
        assert a.http.get(timeline, headers=a.headers).json()["admin_check"] == "queued"
        assert calls == ["key-read", "billing-attempt"]
        assert load(a.jobs, "global:fal")["reservedCents"] == 50
        if expire:
            from copy import deepcopy
            at_boundary = now + timedelta(hours=1)
            expired = at_boundary + timedelta(microseconds=1)
            monkeypatch.setattr("studio_settlement_status._now", lambda: at_boundary)
            assert a.http.get(timeline, headers=a.headers).json()["admin_check"] == "queued"
            monkeypatch.setattr("studio_settlement_status._now", lambda: expired)
            before = deepcopy(a.jobs.rows)
            result = a.http.get(timeline, headers=a.headers).json()
            assert (result["admin_check"], result["can_verify_and_settle"], result["ledger"]) == (
                "expired", False, "not_written")
            assert a.http.post(timeline, headers=a.headers, json={"request_id": wire.rid}).status_code == 409
            assert execute(jid, a.pid, a.owner, expired + timedelta(minutes=20), manual=True,
                           **{**options, "clock": lambda: expired}) == "not_ready"
            assert a.jobs.rows == before
            assert calls == ["key-read", "billing-attempt"]
            assert [call[0] for call in wire.calls].count("POST") == 1
            return
        source = source_for(args, wire.rid, [event(created_for(args), wire.rid)])
        assert execute(jid, a.pid, a.owner, deadline, manual=True, **options) == "settled"
        assert execute(jid, a.pid, a.owner, deadline, manual=True, **options) == "already_claimed"
        assert calls == ["key-read", "billing-attempt"] * 2
        monkeypatch.setattr("studio_settlement_status._now", lambda: now + timedelta(hours=2))
        after = a.http.get(timeline, headers=a.headers).json()
        assert (after["ledger"], after["admin_check"], after["actual_cents"]) == ("committed", "finished", 50)
    assert len([call for call in wire.calls if call[0] == "POST"]) == 1


def test_local_and_profile_limits(owner_app):
    a = owner_app
    assert create(a, duration_s=7).status_code == 422
    assert create(a, text=" no silent trim ").status_code == 422
    with TestClient(app, base_url="http://localhost", client=("192.0.2.9", 8001)) as http:
        reply = http.post(a.url, headers=a.headers, json={"profile": WAN26_PROFILE,
                          "duration_s": 5, "operation_id": str(uuid4()), "prompt": "Locked"})
        assert reply.status_code == 403
    assert not any(key[0] == "video" for key in a.jobs.rows)


def test_duration_provisioning_is_check_only_then_create_only(owner_app, monkeypatch):
    from budget_limit_cli import studio_duration_limit
    a = owner_app
    monkeypatch.setattr("budget_limit_cli.ACCOUNT", "stoffline")
    monkeypatch.setattr("budget_limit_cli.TABLE", "StudioJobs")
    key = (PARTITION, duration_key(a.pid))
    del a.jobs.rows[key]  # unprovisioned fixture
    owner = Actor(a.owner, True)
    assert studio_duration_limit(a.jobs, owner, a.pid, False) == 0
    assert key not in a.jobs.rows
    assert studio_duration_limit(a.jobs, owner, a.pid, True) == 0
    assert a.jobs.rows[key]["ceilingSeconds"] == 5
    a.jobs.rows[key]["usedSeconds"] = 5
    assert studio_duration_limit(a.jobs, owner, a.pid, True) == 0
    assert a.jobs.rows[key]["usedSeconds"] == 5


@pytest.mark.skipif(not os.getenv("STUDIO_TEST_CHROME"), reason="Optional local Chromium path")
def test_owner_can_play_and_download_in_real_studio(admin_app, clip, monkeypatch, tmp_path):
    """Existing test Vite entrypoint, real browser and API, fake identity/provider."""
    import re
    import select
    import socket
    import subprocess
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timedelta, timezone
    from pathlib import Path
    import uvicorn
    from playwright.sync_api import expect, sync_playwright


    a = admin_app
    frontend = Path(__file__).resolve().parents[2] / "frontend"
    monkeypatch.setenv("VITE_ENABLE_LOCAL_STUDIO_ONE_CLIP", "true")
    with socket.socket() as listener, ThreadPoolExecutor(max_workers=1) as pool:
        listener.bind(("127.0.0.1", 0))
        api = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False,
                                            proxy_headers=False))
        running = pool.submit(api.run, sockets=[listener])
        try:
            with subprocess.Popen(["node", "e2e/serve-synthetic-studio.mjs", str(listener.getsockname()[1])],
                                  cwd=frontend, stdout=subprocess.PIPE, text=True) as vite:
                try:
                    assert select.select([vite.stdout], [], [], 20)[0], "Vite did not start"
                    port = int(vite.stdout.readline())
                    with sync_playwright() as pw:
                        browser = pw.chromium.launch(executable_path=os.environ["STUDIO_TEST_CHROME"])
                        try:
                            page = browser.new_page(accept_downloads=True)
                            allowed_origins = {f"http://localhost:{port}", f"http://127.0.0.1:{port}"}
                            page.route("**/*", lambda route: route.continue_()
                                       if any(route.request.url.startswith(origin + "/") for origin in allowed_origins)
                                       else route.abort())
                            page.goto(f"http://localhost:{port}")
                            page.get_by_role("button", name="Sign in with Microsoft").click()
                            page.get_by_text("Signed in: Account A").wait_for()
                            page.get_by_label("Authorized project ID").fill(a.pid)
                            page.get_by_label("Video prompt").fill("A blue cube on a grey floor")
                            with page.expect_response(lambda r: r.url.endswith(a.url) and r.request.method == "POST") as created:
                                page.get_by_role("button", name="Submit authenticated job").click()
                            assert created.value.status == 201
                            draft = created.value.json()
                            expect(page.get_by_text("$0.50", exact=True)).to_be_visible()
                            page.get_by_role("button", name="Keep 5 seconds").click()
                            with page.expect_response(lambda r: r.url.endswith("/queue")) as queued:
                                page.get_by_role("button", name="Confirm prompt, duration and estimate").click()
                            assert queued.value.status == 200
                            args, wire = worker(a, draft, clip, monkeypatch)
                            approve(draft, monkeypatch)
                            assert process_one_clip_job(**args)["status"] == "awaiting_verified_charge"
                            expect(page.get_by_text("Billing is awaiting a verified Fal charge", exact=False)).to_be_visible()
                            expect(page.get_by_role("button", name="Retrieve private MP4")).to_be_visible()
                            writes = []
                            page.on("request", lambda req: writes.append(req.method)
                                    if "/projects/" in req.url and req.method != "GET" else None)
                            page.reload()
                            sign_in = page.get_by_role("button", name="Sign in with Microsoft")
                            if sign_in.is_visible():
                                sign_in.click()
                            page.get_by_text("Signed in: Account A").wait_for()
                            page.get_by_label("Authorized project ID").fill(a.pid)
                            job_url = f"{a.url}/{draft['job_id']}"
                            with page.expect_response(lambda r: r.url.endswith(job_url) and r.request.method == "GET") as reopened:
                                page.get_by_role("button", name=re.compile(draft["job_id"])).click()
                            assert reopened.value.json()["job_id"] == draft["job_id"]
                            expect(page.get_by_text("Billing is awaiting a verified Fal charge", exact=False)).to_be_visible()
                            page.get_by_role("button", name="Retrieve private MP4").click()
                            expect(page.locator("video")).to_have_attribute("src", re.compile(r"^blob:"))
                            settlement_env(monkeypatch)

                            deps = {k: v for k, v in args.items() if k not in {"client", "media_session"}}
                            deps.update(source=source_for(args, wire.rid, [event(created_for(args), wire.rid)]),
                                        read_keys=("offline-billing-key", "offline-requests-key"),
                                        pin={"request_id": wire.rid, "sha256": hashlib.sha256(clip).hexdigest(),
                                             "bytes": len(clip)},
                                        not_after=datetime.now(timezone.utc) + timedelta(minutes=10))
                            assert settle_one_clip(**deps)["status"] == "completed"
                            video = page.locator("video")
                            expect(video).to_have_attribute("src", re.compile(r"^blob:"))
                            video.evaluate("(video) => { video.muted = true; return video.play(); }")
                            page.wait_for_function("document.querySelector('video').currentTime > 0")
                            assert abs(video.evaluate("(video) => video.duration") - 5) <= 0.1
                            with page.expect_download() as download:
                                page.get_by_role("link", name="Download authorized MP4").click()
                            saved = tmp_path / "studio.mp4"
                            download.value.save_as(saved)
                            assert saved.read_bytes() == clip
                            expect(page.get_by_role("button", name="Offline Demo")).to_have_count(0)
                            expect(page.get_by_role("button", name="Check API permission")).to_have_count(0)
                            page.get_by_role("button", name="Open Studio Admin").click()
                            expect(page.get_by_text("Selected project:", exact=False)).to_contain_text("Offline Studio")
                            expect(page.get_by_text("$0.50 settled", exact=False)).to_be_visible()
                            expect(page.get_by_text(draft["prompt"], exact=True)).to_have_count(0)
                            page.get_by_role("button", name=re.compile("Open Admin job " + draft["job_id"])).click()
                            expect(page.get_by_text(draft["prompt"], exact=True)).to_be_visible()
                            page.get_by_role("button", name="Preview private video").click()
                            expect(page.locator("video")).to_have_attribute("src", re.compile(r"^blob:"))
                            with page.expect_download() as admin_download:
                                page.get_by_role("button", name="Download private video").click()
                            admin_saved = tmp_path / "studio-admin.mp4"
                            admin_download.value.save_as(admin_saved)
                            assert admin_saved.read_bytes() == clip
                            page.get_by_role("button", name="API permission diagnostics").click()
                            page.get_by_role("button", name="Run access check").click()
                            expect(page.get_by_text("Admin project read: allowed.", exact=False)).to_be_visible()
                            before_demo = dict(a.jobs.rows)
                            page.get_by_role("button", name="Offline Demo").click()
                            page.get_by_role("button", name="Create mock job").click()
                            expect(page.get_by_text("Mock status:", exact=False)).to_be_visible()
                            assert a.jobs.rows == before_demo
                            page.get_by_label("Authorized project ID").fill(str(uuid4()))
                            expect(page.get_by_role("button", name="Offline Demo")).to_have_count(0)
                            assert {row["action"] for key, row in a.jobs.rows.items()
                                    if key[0] == "studio-admin-access"} == {"open", "preview", "download"}
                            assert sum(c[0] == "POST" for c in wire.calls) == 1
                            assert writes == []
                        finally:
                            browser.close()
                finally:
                    vite.terminate()
                    vite.wait(timeout=10)
        finally:
            api.should_exit = True
            running.result(timeout=10)


@pytest.mark.parametrize("duration_s", [10, 15])
def test_configured_render_preserves_old_hold(owner_app, tmp_path, monkeypatch, duration_s):
    import subprocess
    from datetime import datetime, timedelta, timezone
    from provider_submission_ledger import PARTITION as INTENT_PARTITION

    from budget_limit_cli import configure_studio_limits, Blocked
    from one_clip_settle_cli import pilot_pin_check

    a = owner_app
    expected_cents = duration_s * 10
    total_reserved_seconds = duration_s + 5
    total_reserved_cents = expected_cents + 50
    global_ceiling = total_reserved_cents + 30
    current_limits = f"{global_ceiling}:100:5"
    a.jobs.rows[PARTITION, "global:fal"]["ceilingCents"] = global_ceiling
    prior, _ = ready(a)
    old_key = (PARTITION, "reservation:" + prior["job_id"])
    a.jobs.rows[old_key]["submissionFence"] = prior["job_id"]
    original = dict(a.jobs.rows[old_key])
    actor = Actor(a.owner, True)
    monkeypatch.setattr("budget_limit_cli.ACCOUNT", "stoffline")
    monkeypatch.setattr("budget_limit_cli.TABLE", "StudioJobs")
    setup = SimpleNamespace(studio_project_cents=total_reserved_cents,
                            studio_project_seconds=total_reserved_seconds, studio_expect=current_limits,
                            execute_writes=False)
    assert configure_studio_limits(a.jobs, actor, a.pid, setup) == 0
    assert load(a.jobs, "global:fal")["ceilingCents"] == global_ceiling
    assert load(a.jobs, "project:" + a.pid)["ceilingCents"] == 100
    setup.execute_writes = True
    setup.studio_expect = "99:100:5"
    with pytest.raises(Blocked):
        configure_studio_limits(a.jobs, actor, a.pid, setup)
    setup.studio_expect = current_limits
    assert configure_studio_limits(a.jobs, actor, a.pid, setup) == 0
    assert dict(a.jobs.rows[old_key]) == original

    draft = create(a, text="A red cube on a grey floor", duration_s=duration_s).json()
    target = f"{a.url}/{draft['job_id']}"
    assert (draft["duration_s"], draft["estimated_cents"]) == (duration_s, expected_cents)
    assert a.http.post(target + "/confirm", headers=a.headers,
                       json=confirm_body(draft, estimated_cents=50)).status_code == 409
    assert a.http.post(target + "/confirm", headers=a.headers,
                       json=confirm_body(draft)).status_code == 200
    assert a.http.post(target + "/queue", headers=a.headers).status_code == 200
    assert a.http.post(target + "/queue", headers=a.headers).status_code == 200
    assert load(a.jobs, duration_key(a.pid))["reservedSeconds"] == total_reserved_seconds
    assert load(a.jobs, "global:fal")["reservedCents"] == total_reserved_cents

    path = tmp_path / f"{duration_s}s.mp4"
    subprocess.run(["/usr/bin/ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi",
                    "-i", "color=c=blue:s=1280x720:r=24", "-t", str(duration_s), "-c:v",
                    "libx264", "-threads", "1", "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart", str(path)], check=True, timeout=30,
                   capture_output=True, env={"PATH": "/usr/bin:/bin"})
    data = path.read_bytes()
    args, wire = worker(a, draft, data, monkeypatch)
    approve(draft, monkeypatch)
    with pytest.raises(OneClipHeld):
        process_one_clip_job(**args)
    assert not wire.calls
    monkeypatch.setenv("STUDIO_ONE_CLIP_APPROVED_CENTS", str(expected_cents))
    assert process_one_clip_job(**args)["status"] == "awaiting_verified_charge"
    assert process_one_clip_job(**args)["status"] == "awaiting_verified_charge"
    posts = [x for x in wire.calls if x[0] == "POST"]
    assert len(posts) == 1 and posts[0][2]["json"]["duration"] == str(duration_s)
    assert a.jobs.rows[INTENT_PARTITION, draft["job_id"]]["durationSeconds"] == duration_s


    details = a.http.get(target, headers=a.headers).json()
    settlement_env(monkeypatch)
    bill = {k: v for k, v in args.items() if k not in {"client", "media_session"}}
    bill.update(read_keys=("offline-billing-key", "offline-requests-key"),
                pin=details["settlement_evidence"],
                not_after=datetime.now(timezone.utc) + timedelta(minutes=10))
    pin = {**bill["pin"], "job_id": draft["job_id"], "project_id": a.pid, "owner_id": a.owner}
    pilot_pin_check(draft["job_id"], a.pid, a.owner, {**bill, "studio": True}, pin)
    for seconds in (0, duration_s - 5, duration_s):
        source = source_for(args, wire.rid, [event(created_for(args), wire.rid, quantity=seconds)])
        source.require_success = True
        bill["source"] = source
        if seconds != duration_s:
            with pytest.raises(OneClipHeld):
                settle_one_clip(**bill)
            assert load(a.jobs, "global:fal")["spentCents"] == 0
            assert load(a.jobs, "global:fal")["reservedCents"] == total_reserved_cents
            assert load(a.jobs, duration_key(a.pid))["reservedSeconds"] == total_reserved_seconds
        else:
            assert settle_one_clip(**bill) == {"status": "completed", "replayed": False,
                                              "event": "one_clip_completed"}
            assert settle_one_clip(**bill)["replayed"] is True
    assert a.http.get(target + "/video", headers=a.headers).content == data
    assert load(a.jobs, duration_key(a.pid))["usedSeconds"] == duration_s
    assert load(a.jobs, duration_key(a.pid))["reservedSeconds"] == 5
    assert load(a.jobs, "global:fal")["spentCents"] == expected_cents
    assert load(a.jobs, "global:fal")["reservedCents"] == 50
    assert dict(a.jobs.rows[old_key]) == original


def test_studio_production_settlement_uses_guarded_table(owner_app, monkeypatch):
    from azure.identity import AzureCliCredential
    from deadline_send import has_guard
    from studio_settlement_worker import _production_clients

    render_id, settle_id = (str(uuid4()) for _ in range(2))
    monkeypatch.setenv("STUDIO_FAL_RENDER_CLIENT_ID", render_id)
    monkeypatch.setenv("STUDIO_FAL_SETTLEMENT_CLIENT_ID", settle_id)
    monkeypatch.setenv("AZURE_CLIENT_ID", settle_id)

    def credential(*, client_id):
        assert client_id == settle_id
        # Construction is offline; any token request signals a regression.
        cred = AzureCliCredential()
        monkeypatch.setattr(cred, "get_token", lambda *_a, **_kw: pytest.fail("Unexpected Azure call"))
        return cred

    monkeypatch.setattr("azure.identity.ManagedIdentityCredential", credential)
    with _production_clients() as (table, writer, session, authorize):
        assert has_guard(table)
        assert writer.container.container_name == "studio-private"
        assert session.trust_env is False
        assert callable(authorize)


@pytest.mark.parametrize(("fault", "phase", "code"), [
    ("vault config", "vault_config", "VAULT_CONFIG_REJECTED"),
    ("vault connect", "vault_connect", "VAULT_CONNECTION_FAILED"),
    ("vault read", "vault_read", "VAULT_READ_FAILED"),
    ("vault 403", "vault_read", "VAULT_READ_FAILED"),
    ("vault version", "vault_version", "VAULT_VERSION_REJECTED"),
    ("vault format", "vault_key_format", "VAULT_KEY_FORMAT_REJECTED"),
    ("storage setup", "storage_clients", "STORAGE_CLIENT_SETUP_FAILED"),
])
def test_cli_held_reports_startup_phase_without_exposing_vault_input(owner_app, clip, monkeypatch, capfd,
                                                                     fault, phase, code):
    from contextlib import contextmanager
    from datetime import datetime, timedelta, timezone
    from copy import deepcopy
    import json
    import one_clip_pilot_cli as cli
    import studio_vault_credentials as vault

    a = owner_app
    draft, _ = ready(a)
    _, wire = worker(a, draft, clip, monkeypatch)
    approve(draft, monkeypatch)
    capfd.readouterr()
    snapshot = deepcopy(a.jobs.rows)
    version = "a" * 32
    identity, settle_identity = str(uuid4()), str(uuid4())
    for k, v in {
        "STUDIO_FAL_VAULT_NAME": "vault-fixture",
        "STUDIO_FAL_RENDER_CLIENT_ID": identity,
        "STUDIO_FAL_SETTLEMENT_CLIENT_ID": settle_identity,
        "AZURE_CLIENT_ID": identity,
        "STUDIO_FAL_RENDER_SECRET_VERSION": version,
    }.items():
        monkeypatch.setenv(k, v)
    if fault == "vault config":
        monkeypatch.delenv("STUDIO_FAL_RENDER_SECRET_VERSION")
    now = datetime.now(timezone.utc)
    payload = "fixture-unredacted-test-value"
    location = "https://vault-fixture.vault.azure.net"
    paths = []

    def fail():
        print(payload)
        os.write(2, (location + "\n").encode())
        raise AzureError(payload)

    def secret(name, pinned, **options):
        paths.append("vault read")
        assert (name, pinned, options) == ("fal-render", version, {"logging_enable": False})
        if fault == "vault read":
            fail()
        if fault == "vault 403":
            from azure.core.exceptions import HttpResponseError
            exc = HttpResponseError(message=payload)
            exc.status_code = 403
            raise exc
        return SimpleNamespace(id=f"{location}/secrets/{name}/{version}",
                               properties=SimpleNamespace(enabled=fault != "vault version",
                                                         expires_on=now + timedelta(hours=1),
                                                         not_before=None),
                               value=payload if fault == "vault format" else ("id:" + payload))

    @contextmanager
    def client(endpoint, subject):
        paths.append("vault connect")
        assert (endpoint, subject) == (location, identity)
        if fault == "vault connect":
            fail()
        yield SimpleNamespace(get_secret=secret)

    read = vault.read_render_key
    monkeypatch.setattr(vault, "read_render_key", lambda: read(client_factory=client, clock=lambda: now))
    def no_storage(**kwargs):
        paths.append("storage setup")
        assert fault == "storage setup"
        fail()

    monkeypatch.setattr("azure.identity.ManagedIdentityCredential", no_storage)
    monkeypatch.setattr("budgeted_worker_service.process_one_clip_job", lambda **kw: pytest.fail("job processing reached"))
    assert cli.main(["--run", "--enable-paid-run", "--job-id", draft["job_id"],
                     "--project-id", a.pid, "--owner-id", a.owner]) == cli.EXIT_HELD
    captured = capfd.readouterr()
    (line,) = captured.out.splitlines()
    receipt = json.loads(line)
    assert receipt["reported_at_utc"].endswith("+00:00")
    if fault == "vault 403":
        assert receipt.pop("dependency_http_status") == 403
    assert receipt == {
        "status": "held", "phase": phase, "reason_code": code, "reason": receipt["reason"],
        "fal_submission": "not_attempted_in_execution", "job_id": draft["job_id"],
        "reported_at_utc": receipt["reported_at_utc"],
    }
    assert captured.err == "" and all(secret not in captured.out for secret in (
        payload, location, version, identity, settle_identity, a.pid, a.owner, draft["prompt"]))
    if fault == "vault config":
        assert paths == []
    assert a.jobs.rows == snapshot and wire.calls == []


@pytest.mark.parametrize(("fault", "phase", "state", "posts"), [
    ("claim", "job_claim", "not_attempted_in_execution", 0),
    ("lost submit", "fal_dispatch", "outcome_unknown", 1),
    ("bad status", "fal_status", "request_confirmed", 1),
    ("bad result", "fal_result", "request_confirmed", 1),
    ("artifact", "private_artifact", "request_confirmed", 1),
])
def test_worker_report_distinguishes_fal_submission_states(owner_app, clip, monkeypatch,
                                                          fault, phase, state, posts):
    import one_clip_pilot_cli as cli

    a = owner_app
    draft, _ = ready(a)
    args, wire = worker(a, draft, clip, monkeypatch)
    approve(draft, monkeypatch)
    payload = "unredacted-test-provider-response"

    def fail(*args, **kwargs):
        raise AzureError(payload)

    if fault == "claim":
        monkeypatch.setattr("budgeted_worker_service._claim_on_table", fail)
    elif fault == "lost submit":
        wire.lost = True
    elif fault == "bad status":
        monkeypatch.setattr(FalQueueClient, "status", fail)
    elif fault == "bad result":
        monkeypatch.setattr(FalQueueClient, "result", fail)
    else:
        monkeypatch.setattr("one_clip_media.persist_one_clip", fail)
    scope = ("job_id", "project_id", "owner_id")
    deps = {k: v for k, v in args.items() if k not in (*scope, "enabled")}
    receipt = cli.run(*(args[k] for k in scope), enable_paid_run=True, deps=deps)
    assert (receipt["status"], receipt["phase"], receipt["fal_submission"]) == ("held", phase, state)
    assert payload not in str(receipt) and receipt["job_id"] == draft["job_id"]
    assert len([x for x in wire.calls if x[0] == "POST"]) == posts
    if fault == "lost submit":
        repeated = cli.run(*(args[k] for k in scope), enable_paid_run=True, deps=deps)
        assert repeated["fal_submission"] == "outcome_unknown" and repeated["phase"] == "submission_readback"
        assert len([x for x in wire.calls if x[0] == "POST"]) == 1


@pytest.mark.parametrize("pause", ["true", "all"])
def test_paused_and_hard_stop_refuse_writes_but_keep_admin_read_audit(admin_app, monkeypatch, pause):
    # Release 5.2 (ChatGPT review of 72a3d9a, Medium 1): STUDIO_INTAKE_PAUSED=all
    # refuses every mutating API request and every intake scope. It is not a
    # storage write freeze: an audited Admin read (GET) still records its
    # studio-admin-access row before releasing the prompt, by design.
    a = admin_app
    other = str(uuid4())
    history_row(a, other, createdBy=a.other, durationSeconds=10, estimatedCents=100)
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", pause)
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", "long-video-quotes")
    refused = a.http.post(f"/projects/{a.pid}/jobs", headers=a.headers, json={})
    assert refused.status_code == 503 and refused.json() == {"detail": {"code": "studio_intake_paused"}}
    quote = a.http.post(f"/projects/{a.pid}/long-video/quotes", headers=a.headers, json={})
    assert (quote.status_code == 503) is (pause == "all")
    before = [k for k in a.jobs.rows if k[0] == "studio-admin-access"]
    opened = a.http.get(a.admin + "/jobs/" + other, headers=a.headers)
    assert opened.status_code == 200 and opened.json()["prompt"] == "private fixture prompt"
    after = [v for k, v in a.jobs.rows.items() if k[0] == "studio-admin-access"]
    assert len(after) == len(before) + 1 and after[-1]["action"] == "open"
