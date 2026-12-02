"""Current project API error contract, through the FastAPI application.

No live Azure, queue, or identity transport: storage boundaries use fixtures.
"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from azure.core.exceptions import HttpResponseError, ServiceResponseError
from fastapi.testclient import TestClient

import dispatch_recovery
import project_video_routes as routes
import storage
import video_routes
from main import app
from project_access import Actor


PID = "11111111-1111-4111-8111-111111111111"
UID = "22222222-2222-4222-8222-222222222222"
JID = "33333333-3333-4333-8333-333333333333"
CREATE = f"/projects/{PID}/jobs"
JOB = f"{CREATE}/{JID}"
VIDEO = f"{JOB}/video"
METADATA = f"{VIDEO}/metadata"
REQUESTS = [
    ("POST", CREATE, {"prompt": "Synthetic fixture"}),
    ("POST", f"{JOB}/queue", None),
    ("GET", JOB, None),
    ("GET", METADATA, None),
    ("GET", VIDEO, None),
]
PRIVATE = "fixture-only upstream diagnostic"


def upstream_throttle():
    upstream = Mock(status_code=429, reason="Too Many Requests",
                    headers={"Retry-After": "37"})
    return HttpResponseError(PRIVATE, response=upstream)


@pytest.fixture
def api(monkeypatch):
    for flag in ("ENABLE_PROJECT_ROUTES", "ENABLE_AUTHENTICATED_VIDEO_JOBS",
                 "ENABLE_VIDEO_DOWNLOADS", "ENABLE_SYNTHETIC_VIDEO_DISPATCH"):
        monkeypatch.setenv(flag, "true")
    monkeypatch.setenv("AZURE_SYNTHETIC_JOBS_QUEUE", "fixture-synthetic")
    table = Mock()
    rows = {
        ("projects", PID): {"RowKey": PID, "ownerId": UID,
                            "name": "Synthetic fixture", "status": "active"},
        (f"project-members:{PID}", f"member:{UID}"): {"role": "owner"},
        ("video", JID): {"PartitionKey": "video", "RowKey": JID,
                         "projectId": PID, "createdBy": UID, "status": "completed",
                         "prompt": "Synthetic fixture", "createdAt": "2000-01-01T00:00:00Z",
                         "dispatchQueueType": "synthetic",
                         "profile": "synthetic-300s", "durationSeconds": 300, "estimatedCents": 0,
                         "promptSha256": __import__("hashlib").sha256(b"Synthetic fixture").hexdigest(),
                         "confirmedAt": "2000-01-01T00:00:01Z"},
    }
    table.get_entity.side_effect = lambda *, partition_key, row_key: rows[partition_key, row_key]
    monkeypatch.setattr(routes, "get_jobs_table_client", lambda: table)
    monkeypatch.setattr(routes, "verify_project_token", lambda *_: Actor(UID, True))
    blob = Mock()
    blob.get_blob_properties.return_value = SimpleNamespace(etag='"fixture"', size=8)
    service = Mock()
    service.get_blob_client.return_value = blob
    monkeypatch.setattr(video_routes, "BlobServiceClient", Mock(return_value=service))
    monkeypatch.setattr(storage, "get_credential", lambda: object())
    dispatch = Mock()
    monkeypatch.setattr(dispatch_recovery, "dispatch_queued_job", dispatch)
    with TestClient(app, headers={"Authorization": "Bearer synthetic"}) as client:
        yield SimpleNamespace(client=client, table=table, rows=rows, blob=blob,
                              dispatch=dispatch)


@pytest.mark.parametrize("method,path,body", REQUESTS)
def test_fixture_table_throttling_is_sanitized_503_not_a_quota(api, method, path, body):
    api.table.get_entity.side_effect = upstream_throttle()
    response = api.client.request(method, path, json=body)
    detail = ("Job storage unavailable" if path.endswith("/queue") else
              "Video storage unavailable" if path in {METADATA, VIDEO} else
              "Project job storage unavailable")
    assert response.status_code == 503
    assert response.json() == {"detail": detail}
    assert "retry-after" not in response.headers
    api.table.create_entity.assert_not_called()
    api.table.update_entity.assert_not_called()
    api.dispatch.assert_not_called()
    api.blob.get_blob_properties.assert_not_called()


@pytest.mark.parametrize("method,path,body", REQUESTS)
def test_unknown_membership_role_is_forbidden_before_job_or_blob_access(api, method, path, body):
    api.rows[(f"project-members:{PID}", f"member:{UID}")]["role"] = "fixture-unknown-role"
    response = api.client.request(method, path, json=body)
    assert response.status_code == 403
    assert response.json() == {"detail": "Project access denied"}
    assert [read.kwargs["partition_key"] for read in api.table.get_entity.call_args_list] == [
        "projects", f"project-members:{PID}",
    ]
    api.table.create_entity.assert_not_called()
    api.table.update_entity.assert_not_called()
    api.dispatch.assert_not_called()
    api.blob.get_blob_properties.assert_not_called()


@pytest.mark.parametrize("failure,status,detail", [
    (dispatch_recovery.DispatchConflict, 409, "Job dispatch conflict"),
    (dispatch_recovery.DispatchUncertain, 503, "Dispatch outcome uncertain; recovery required"),
])
def test_queue_exposes_fixed_conflict_or_uncertainty_without_route_retry(api, failure, status, detail):
    api.rows["video", JID]["status"] = "queued"
    api.dispatch.side_effect = failure(PRIVATE)
    response = api.client.post(f"{JOB}/queue")
    assert response.status_code == status
    assert response.json() == {"detail": detail}
    assert "retry-after" not in response.headers
    api.dispatch.assert_called_once()
    api.table.update_entity.assert_not_called()


@pytest.mark.parametrize("path", [METADATA, VIDEO])
@pytest.mark.parametrize("problem,status,detail", [
    ("throttled", 503, "Video storage unavailable"),
    ("missing-version", 409, "Artifact version unverified"),
    ("invalid-size", 502, "Invalid stored video size"),
])
def test_video_pre_stream_failure_contract(api, path, problem, status, detail):
    if problem == "throttled":
        api.blob.get_blob_properties.side_effect = upstream_throttle()
    elif problem == "missing-version":
        api.blob.get_blob_properties.return_value.etag = ""
    else:
        api.blob.get_blob_properties.return_value.size = 0
    response = api.client.get(path)
    assert response.status_code == status
    assert response.json() == {"detail": detail}
    assert "retry-after" not in response.headers
    api.blob.download_blob.assert_not_called()


def test_stream_error_after_headers_is_not_a_second_http_status(api):
    observed = []

    async def capture_app(scope, receive, send):
        async def capture_send(message):
            observed.append(message.copy())
            await send(message)
        await app(scope, receive, capture_send)

    def interrupted_stream():
        yield b"part"
        raise ServiceResponseError(PRIVATE)

    api.blob.download_blob.return_value.chunks.side_effect = interrupted_stream
    with TestClient(capture_app, headers={"Authorization": "Bearer synthetic"}) as client:
        with pytest.raises(ServiceResponseError, match=PRIVATE):
            client.get(VIDEO)
    starts = [msg for msg in observed if msg["type"] == "http.response.start"]
    assert [msg["status"] for msg in starts] == [200]
    assert dict(starts[0]["headers"])[b"content-length"] == b"8"
    delivered = b"".join(msg["body"] for msg in observed
                         if msg["type"] == "http.response.body")
    assert delivered == b"part"
    api.blob.download_blob.assert_called_once()
