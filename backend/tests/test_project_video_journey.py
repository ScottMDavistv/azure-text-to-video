"""Regression tests for project- and owner-scoped Entra browser workflow."""
from project_models import ProjectRole
from unittest.mock import patch, MagicMock
from uuid import uuid4
import pytest
from fastapi import HTTPException
from project_access import Actor, AccessDenied
import project_video_routes as routes

PID = str(uuid4())
UID = str(uuid4())
OTHER = str(uuid4())
JID = str(uuid4())
ACTOR = Actor(UID, True)

def record(owner=UID, project=PID, state="completed"):
    return {"PartitionKey": "video", "RowKey": JID, "prompt": "Morning light",
            "createdAt": "2026-11-16T00:00:00Z", "status": state,
            "createdBy": owner, "projectId": project,
            "dispatchQueueType": "synthetic",
            # R4: a persisted owner confirmation of this exact prompt and plan.
            "profile": "synthetic-300s", "durationSeconds": 300, "estimatedCents": 0,
            "promptSha256": __import__("hashlib").sha256(b"Morning light").hexdigest(),
            "confirmedAt": "2026-11-16T00:00:01Z"}

@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("ENABLE_AUTHENTICATED_VIDEO_JOBS", "true")
    monkeypatch.setenv("ENABLE_PROJECT_ROUTES", "true")
    monkeypatch.setenv("AZURE_SYNTHETIC_JOBS_QUEUE", "textvideo-synthetic-only")

def test_routes_disabled_without_configuration(monkeypatch):
    monkeypatch.delenv("ENABLE_AUTHENTICATED_VIDEO_JOBS", raising=False)
    with pytest.raises(HTTPException) as e:
        routes.verified_actor(MagicMock(), "Bearer token")
    assert e.value.status_code == 503

def test_bearer_validation_no_service_token_fallback(enabled):
    for supplied in (None, "", "Basic credential", "Bearer "):
        with pytest.raises(HTTPException) as e:
            routes.verified_actor(MagicMock(), supplied)
        assert e.value.status_code == 401
    with patch.object(routes, "verify_project_token", return_value=ACTOR) as verifier:
        assert routes.verified_actor(MagicMock(), "Bearer signed-token") == ACTOR
        assert verifier.call_args.args[0] == "signed-token"

def test_non_member_cannot_create_or_access_jobs(enabled):
    table = MagicMock()
    with patch.object(routes, "verify_project_token", return_value=ACTOR), \
         patch.object(routes, "require_project_role", side_effect=AccessDenied()):
        with patch.object(routes, "get_jobs_table_client", return_value=table):
            with pytest.raises(HTTPException) as e:
                routes.create_project_job(PID, routes.PromptRequest(prompt="Mountain"),
                                          authorization="Bearer signed")
            assert e.value.status_code == 403
            table.create_entity.assert_not_called()

@pytest.mark.parametrize("owner,project", [(OTHER, PID), (UID, OTHER), (None, None)])
def test_cross_user_cross_project_or_legacy_jobs_hidden(enabled, owner, project):
    table = MagicMock()
    table.get_entity.return_value = record(owner=owner, project=project)
    with patch.object(routes, "require_project_role", return_value=ProjectRole.OWNER), \
         pytest.raises(HTTPException) as error:
        routes.authorized_job(table, PID, JID, ACTOR)
    assert error.value.status_code == 404

def test_authorized_creation_records_server_identity_not_caller_fields(enabled):
    from azure.core.exceptions import ResourceNotFoundError
    table = MagicMock()
    table.get_entity.side_effect = ResourceNotFoundError("no earlier claim")  # duplicate guard
    with patch.object(routes, "get_jobs_table_client", return_value=table), \
         patch.object(routes, "verify_project_token", return_value=ACTOR), \
         patch.object(routes, "require_project_role", return_value=ProjectRole.OWNER):
        response = routes.create_project_job(
            PID, routes.PromptRequest(prompt="  Morning light  "),
            authorization="Bearer signed")
    [operations] = [c.args[0] for c in table.submit_transaction.call_args_list]
    [entity] = [op[1] for op in operations if not op[1]["RowKey"].startswith("~")]
    assert entity["createdBy"] == UID
    assert entity["projectId"] == PID
    # R4 A21/A22: exact text stored, starts as a draft.
    assert entity["prompt"] == "  Morning light  "
    assert entity["dispatchQueueType"] == "synthetic"
    assert response["status"] == "draft"
    assert "createdBy" not in response

def test_queue_requires_synthetic_enabled_and_never_paid(enabled, monkeypatch):
    table = MagicMock()
    table.get_entity.return_value = record(state="created")
    monkeypatch.setenv("ENABLE_SYNTHETIC_VIDEO_DISPATCH", "true")
    monkeypatch.setenv("VIDEO_RENDER_PROVIDER", "fal")
    with patch.object(routes, "get_jobs_table_client", return_value=table), \
         patch.object(routes, "verify_project_token", return_value=ACTOR), \
         patch.object(routes, "require_project_role", return_value=ProjectRole.OWNER), \
         patch("jobs.transition_job") as transition:
        with pytest.raises(HTTPException) as e:
            routes.queue_project_job(PID, JID, authorization="Bearer signed")
    assert e.value.status_code == 503
    transition.assert_not_called()

def test_download_disabled_even_for_owner(enabled, monkeypatch):
    monkeypatch.setenv("ENABLE_VIDEO_DOWNLOADS", "false")
    table = MagicMock()
    table.get_entity.return_value = record()
    with patch.object(routes, "get_jobs_table_client", return_value=table), \
         patch.object(routes, "verify_project_token", return_value=ACTOR), \
         patch.object(routes, "require_project_role", return_value=ProjectRole.OWNER), \
         patch.object(routes, "get_video_resource") as video:
        with pytest.raises(HTTPException) as e:
            routes.project_video_metadata(PID, JID, authorization="Bearer signed")
    assert e.value.status_code == 503
    video.assert_not_called()

def test_cross_owner_download_never_touches_blob(enabled, monkeypatch):
    monkeypatch.setenv("ENABLE_VIDEO_DOWNLOADS", "true")
    table = MagicMock()
    table.get_entity.return_value = record(owner=OTHER)
    with patch.object(routes, "get_jobs_table_client", return_value=table), \
         patch.object(routes, "verify_project_token", return_value=ACTOR), \
         patch.object(routes, "require_project_role", return_value=ProjectRole.OWNER), \
         patch.object(routes, "get_video_resource") as video:
        with pytest.raises(HTTPException) as e:
            routes.project_video_download(PID, JID, authorization="Bearer signed")
    assert e.value.status_code == 404
    video.assert_not_called()

def test_owner_metadata_uses_private_project_download_path(enabled, monkeypatch):
    monkeypatch.setenv("ENABLE_VIDEO_DOWNLOADS", "true")
    table = MagicMock()
    table.get_entity.return_value = record()
    with patch.object(routes, "get_jobs_table_client", return_value=table), \
         patch.object(routes, "verify_project_token", return_value=ACTOR), \
         patch.object(routes, "require_project_role", return_value=ProjectRole.OWNER), \
         patch.object(routes, "get_video_resource", return_value={"size_bytes": 1024}):
        data = routes.project_video_metadata(PID, JID, authorization="Bearer signed")
    assert data["available"] is True
    assert data["download_endpoint"] == f"/projects/{PID}/jobs/{JID}/video"

def test_project_video_routes_are_registered_and_disabled_by_default(monkeypatch):
    from fastapi.testclient import TestClient
    from main import app
    monkeypatch.setenv("ENABLE_AUTHENTICATED_VIDEO_JOBS", "false")
    monkeypatch.setenv("ENABLE_PROJECT_ROUTES", "false")
    with TestClient(app) as client:
        response = client.get(f"/projects/{PID}/jobs/{JID}")
    assert response.status_code == 503
    assert response.json()["detail"] == "Authenticated video jobs are disabled"

def test_private_video_not_exposed_before_completed_even_to_owner(enabled, monkeypatch):
    monkeypatch.setenv("ENABLE_VIDEO_DOWNLOADS", "true")
    table = MagicMock()
    table.get_entity.return_value = record(state="processing")
    with patch.object(routes, "get_jobs_table_client", return_value=table), \
         patch.object(routes, "verify_project_token", return_value=ACTOR), \
         patch.object(routes, "require_project_role", return_value=ProjectRole.OWNER), \
         patch.object(routes, "get_video_resource") as video:
        with pytest.raises(HTTPException) as e:
            routes.project_video_metadata(PID, JID, authorization="Bearer signed")
    assert e.value.status_code == 409
    video.assert_not_called()

def test_revoked_membership_denies_status_queue_and_blob(enabled, monkeypatch):
    monkeypatch.setenv("ENABLE_VIDEO_DOWNLOADS", "true")
    monkeypatch.setenv("ENABLE_SYNTHETIC_VIDEO_DISPATCH", "true")
    table = MagicMock()
    table.get_entity.return_value = record()
    with patch.object(routes, "get_jobs_table_client", return_value=table), \
         patch.object(routes, "verify_project_token", return_value=ACTOR), \
         patch.object(routes, "require_project_role", side_effect=AccessDenied()), \
         patch.object(routes, "get_video_resource") as video, \
         patch("jobs.transition_job") as transition:
        for call in (
            lambda: routes.read_project_job(PID, JID, authorization="Bearer signed"),
            lambda: routes.queue_project_job(PID, JID, authorization="Bearer signed"),
            lambda: routes.project_video_download(PID, JID, authorization="Bearer signed"),
        ):
            with pytest.raises(HTTPException) as error:
                call()
            assert error.value.status_code == 403
    video.assert_not_called()
    transition.assert_not_called()

def test_noncanonical_or_cross_project_row_not_accessible(enabled):
    table = MagicMock()
    table.get_entity.return_value = record(project=OTHER)
    with patch.object(routes, "require_project_role", return_value=ProjectRole.OWNER), \
         pytest.raises(HTTPException) as error:
        routes.authorized_job(table, PID, JID, ACTOR)
    assert error.value.status_code == 404

def test_forged_or_insufficient_scope_token_is_rejected(enabled):
    from project_oidc import ProjectIdentityError, ProjectScopeDenied
    table = MagicMock()
    with patch.object(routes, "verify_project_token", side_effect=ProjectIdentityError()):
        with pytest.raises(HTTPException) as error:
            routes.verified_actor(table, "Bearer forged")
    assert error.value.status_code == 401
    with patch.object(routes, "verify_project_token", side_effect=ProjectScopeDenied()):
        with pytest.raises(HTTPException) as error:
            routes.verified_actor(table, "Bearer no-scope")
    assert error.value.status_code == 403

@pytest.mark.parametrize("name,value", [
    ("ENABLE_PAID_FAL_WORKER", "1"),
    ("ENABLE_PAID_FAL_WORKER", "yes"),
    ("ENABLE_LIVE_VIDEO_RENDERING", "1"),
    ("ENABLE_WORKER_CONSUMPTION", "true"),
    ("ALLOW_UNAUTHENTICATED_DEV", "yes"),
    ("VIDEO_PROVIDER", "fal"),
])
def test_synthetic_dispatch_rejects_alternate_unsafe_runtime_flags(enabled, monkeypatch, name, value):
    monkeypatch.setenv("ENABLE_SYNTHETIC_VIDEO_DISPATCH", "true")
    monkeypatch.setenv("VIDEO_RENDER_PROVIDER", "disabled")
    monkeypatch.setenv(name, value)
    assert routes.synthetic_dispatch_enabled() is False

def test_synthetic_dispatch_safe_defaults_require_opt_in(enabled, monkeypatch):
    monkeypatch.setenv("ENABLE_SYNTHETIC_VIDEO_DISPATCH", "false")
    assert routes.synthetic_dispatch_enabled() is False


@pytest.mark.parametrize("chunks,expected_error", [
    ([b"abc", b"de"], False),
    ([b"abc", b"def"], True),
    ([b"abc"], True),
])
def test_private_download_pins_blob_etag_and_exact_size(
        enabled, monkeypatch, chunks, expected_error):
    """Detect replacement and length mismatches without exposing extra bytes."""
    monkeypatch.setenv("ENABLE_VIDEO_DOWNLOADS", "true")
    table = MagicMock()
    table.get_entity.return_value = record()
    blob = MagicMock()
    downloader = MagicMock()
    downloader.chunks.return_value = iter(chunks)
    blob.download_blob.return_value = downloader
    resource = {"size_bytes": 5, "etag": '"expected-etag"', "blob": blob}
    with patch.object(routes, "get_jobs_table_client", return_value=table), \
         patch.object(routes, "verify_project_token", return_value=ACTOR), \
         patch.object(routes, "require_project_role", return_value=ProjectRole.OWNER), \
         patch.object(routes, "get_video_resource", return_value=resource):
        response = routes.project_video_download(PID, JID,
                                                 authorization="Bearer signed")
    import asyncio
    async def consume():
        result = []
        async for part in response.body_iterator:
            result.append(part)
        return b"".join(result)
    if expected_error:
        with pytest.raises(RuntimeError):
            asyncio.run(consume())
    else:
        assert asyncio.run(consume()) == b"abcde"
    from azure.core import MatchConditions
    assert blob.download_blob.call_args.kwargs == {
        "max_concurrency": 1, "etag": '"expected-etag"',
        "match_condition": MatchConditions.IfNotModified,
    }


def test_real_rs256_signed_token_through_project_status_route(enabled, monkeypatch):
    """C42-07: exercise real JWT verification, not a mocked verifier."""
    from datetime import datetime, timedelta, timezone
    from cryptography.hazmat.primitives.asymmetric import rsa
    from fastapi.testclient import TestClient
    import jwt
    from main import app

    tenant = "773e9051-c546-4b75-9432-90f4f8242660"
    app_id = "a5a09b74-aead-455f-9de7-9b844c8a8465"
    issuer = f"https://login.microsoftonline.com/{tenant}/v2.0"
    monkeypatch.setenv("PROJECT_OIDC_ISSUER", issuer)
    monkeypatch.setenv("PROJECT_OIDC_JWKS_URL",
                       f"https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys")
    monkeypatch.setenv("PROJECT_OIDC_AUDIENCE", f"api://{app_id}")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwks = MagicMock()
    jwks.get_signing_key_from_jwt.return_value = MagicMock(key=key.public_key())
    table = MagicMock()
    def get_entity(*, partition_key, row_key):
        if partition_key == "project-oidc-users":
            return {"active": True, "userId": UID}
        assert partition_key == "video" and row_key == JID
        return record()
    table.get_entity.side_effect = get_entity
    now = datetime.now(timezone.utc)
    claims = {
        "iss": issuer, "aud": f"api://{app_id}", "tid": tenant,
        "sub": "c42-signed-route", "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
        "scp": "access_as_user",
    }
    def sign(payload):
        return jwt.encode(payload, key, algorithm="RS256",
                          headers={"kid": "c42-test"})
    with patch("project_oidc.CACHE.get", return_value=key.public_key()), \
         patch.object(routes, "get_jobs_table_client", return_value=table), \
         patch.object(routes, "require_project_role", return_value=ProjectRole.OWNER), \
         TestClient(app) as client:
        url = f"/projects/{PID}/jobs/{JID}"
        good = client.get(url, headers={"Authorization": "Bearer " + sign(claims)})
        assert good.status_code == 200
        assert good.json()["job_id"] == JID
        denied = client.get(url, headers={"Authorization": "Bearer " +
                           sign({**claims, "scp": "access_as_user_extra"})})
        assert denied.status_code == 403
        forged = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        bad = jwt.encode(claims, forged, algorithm="RS256",
                         headers={"kid": "c42-test"})
        assert client.get(url, headers={"Authorization": "Bearer " + bad}).status_code == 401


def test_synthetic_dispatch_fails_closed_on_shared_queue(enabled, monkeypatch):
    from job_queue import QUEUE_NAME
    monkeypatch.setenv("ENABLE_SYNTHETIC_VIDEO_DISPATCH", "true")
    monkeypatch.setenv("VIDEO_RENDER_PROVIDER", "disabled")
    for value in ("", QUEUE_NAME, "BAD_QUEUE"):
        monkeypatch.setenv("AZURE_SYNTHETIC_JOBS_QUEUE", value)
        assert routes.synthetic_dispatch_enabled() is False


def test_legacy_reconciler_refuses_synthetic_job_without_queue_send(enabled):
    from dispatch_recovery import dispatch_queued_job, DispatchConflict
    from unittest.mock import Mock
    job = record(state="queued")
    job["dispatchQueueType"] = "synthetic"
    job["dispatchAttempts"] = 1
    table = Mock()
    table.get_entity.return_value = job
    with patch("job_queue.enqueue_job") as legacy_send, \
         pytest.raises(DispatchConflict, match="dedicated queue"):
        dispatch_queued_job(JID, table=table)
    table.update_entity.assert_not_called()
    legacy_send.assert_not_called()


def test_queue_rejects_unclassified_job_before_state_mutation(enabled, monkeypatch):
    monkeypatch.setenv("ENABLE_SYNTHETIC_VIDEO_DISPATCH", "true")
    table = MagicMock()
    old_job = record(state="created")
    del old_job["dispatchQueueType"]
    table.get_entity.return_value = old_job
    with patch.object(routes, "get_jobs_table_client", return_value=table), \
         patch.object(routes, "verify_project_token", return_value=ACTOR), \
         patch.object(routes, "require_project_role", return_value=ProjectRole.OWNER), \
         patch("jobs.transition_job") as transition:
        with pytest.raises(HTTPException) as error:
            routes.queue_project_job(PID, JID, authorization="Bearer signed")
    assert error.value.status_code == 409
    transition.assert_not_called()


@pytest.mark.parametrize("attempt_scoped", [False, True], ids=["project", "completed-attempt"])
def test_authorized_http_download_real_resolver_snapshot_and_etag(
        enabled, monkeypatch, attempt_scoped):
    """Positive route/resolver integration; only identity and storage I/O are fake."""
    import hashlib
    from types import SimpleNamespace
    from azure.core import MatchConditions
    from azure.data.tables import TableEntity
    from fastapi.testclient import TestClient
    from main import app
    import video_routes
    from synthetic_attempts import artifact_name, manifest
    from synthetic_artifacts import metadata

    monkeypatch.setenv("ENABLE_VIDEO_DOWNLOADS", "true")
    monkeypatch.setenv("AZURE_STORAGE_ACCOUNT", "syntheticdownloadfixture")
    monkeypatch.setenv("AZURE_BLOB_CONTAINER", "private-fixture")
    payload = b"synthetic-private-video-bytes-for-route-test"
    etag = '"checked-object-version"'
    snapshot = TableEntity(record())
    snapshot._metadata = {"etag": '"authorized-row-version"'}
    blob_name = f"renders/{JID}.mp4"
    blob_metadata = {}
    if attempt_scoped:
        aid = str(uuid4())
        blob_name = artifact_name(JID, aid)
        digest = hashlib.sha256(payload).hexdigest()
        snapshot.update({
            "executionAttemptId": aid, "executionOwnerToken": str(uuid4()),
            "executionPhase": "completed", "artifactExpectedName": blob_name,
            "artifactExpectedSha256": digest, "artifactExpectedBytes": len(payload),
            "blobName": blob_name, "artifactSha256": digest,
            "artifactBytes": len(payload),
        })
        expected = manifest(snapshot)
        assert expected == {"name": blob_name, "sha256": digest,
                            "bytes": len(payload), "attempt_id": aid,
                            "job_id": JID, "project_id": PID, "owner_id": UID}
        blob_metadata = metadata(expected)

    table = MagicMock()
    reads = []
    def get_entity(*, partition_key, row_key):
        reads.append((partition_key, row_key))
        if (partition_key, row_key) == ("projects", PID):
            return {"RowKey": PID, "name": "Synthetic project", "ownerId": UID,
                    "status": "active"}
        if (partition_key, row_key) == (f"project-members:{PID}", f"member:{UID}"):
            return {"role": "owner"}
        assert (partition_key, row_key) == ("video", JID)
        assert reads.count(("video", JID)) == 1  # no resolver re-fetch after authorization
        return snapshot
    table.get_entity.side_effect = get_entity
    blob = MagicMock()
    blob.get_blob_properties.return_value = SimpleNamespace(
        size=len(payload), etag=etag, metadata=blob_metadata)
    def download_blob(**kwargs):
        blob.get_blob_properties.assert_called_once_with()
        assert kwargs == {"etag": etag, "max_concurrency": 1,
                          "match_condition": MatchConditions.IfNotModified}
        return SimpleNamespace(chunks=lambda: iter([payload[:13], payload[13:]]))
    blob.download_blob.side_effect = download_blob
    service = MagicMock()
    service.get_blob_client.return_value = blob
    fake_credential = object()
    # Assert the real imported function is wired; do not replace or wrap it.
    assert routes.get_video_resource is video_routes.get_video_resource
    with patch.object(routes, "get_jobs_table_client", return_value=table), \
         patch.object(routes, "verify_project_token", return_value=ACTOR) as verify, \
         patch.object(video_routes.storage, "get_jobs_table_client",
                      side_effect=AssertionError("Resolver must use authorized snapshot")) as reread, \
         patch.object(video_routes.storage, "get_credential", return_value=fake_credential), \
         patch.object(video_routes, "BlobServiceClient", return_value=service) as factory, \
         TestClient(app) as client:
        response = client.get(f"/projects/{PID}/jobs/{JID}/video",
                              headers={"Authorization": "Bearer synthetic-fixture"})
    assert response.status_code == 200
    assert response.content == payload
    assert response.headers["content-type"] == "video/mp4"
    assert response.headers["content-length"] == str(len(payload))
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    verify.assert_called_once_with("synthetic-fixture", table)
    assert reads == [("projects", PID), (f"project-members:{PID}", f"member:{UID}"),
                     ("video", JID)]
    reread.assert_not_called()
    factory.assert_called_once_with(
        account_url="https://syntheticdownloadfixture.blob.core.windows.net",
        credential=fake_credential)
    service.get_blob_client.assert_called_once_with(container="private-fixture", blob=blob_name)
    blob.download_blob.assert_called_once_with(
        max_concurrency=1, etag=etag, match_condition=MatchConditions.IfNotModified)
    table.create_entity.assert_not_called()
    table.update_entity.assert_not_called()
    blob.upload_blob.assert_not_called()
    blob.delete_blob.assert_not_called()
