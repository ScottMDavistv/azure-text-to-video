"""Offline check of the server-side route fence; no Azure service is required."""
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api_access import JobApiAuthMiddleware


@pytest.fixture
def web():
    app = FastAPI()
    calls = []
    @app.api_route("/{rest:path}", methods=["GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"])
    def any_route(rest: str):
        calls.append(rest)
        return {"reached": rest}
    app.add_middleware(JobApiAuthMiddleware)
    return TestClient(app), calls


@pytest.mark.parametrize("path", [
    "/projects/id/jobs", "/projects/id/jobs/id/confirm", "/projects/id/jobs/id/queue",
    "/projects/id/one-clip-jobs", "/projects/id/studio-admin/jobs/id/settlement",
    "/jobs", "/jobs/id/queue", "/jobs/id/retry-dispatch",
])
def test_pause_refuses_mutations_before_route_dispatch(monkeypatch, web, path):
    client, calls = web
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    monkeypatch.setenv("ALLOW_UNAUTHENTICATED_DEV", "true")
    assert client.get("/health").status_code == 200
    assert client.options(path).status_code == 200
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        result = client.request(method, path, headers={"Authorization": "Bearer test-token"})
        assert result.status_code == 503
        assert result.json() == {"detail": {"code": "studio_intake_paused"}}
        assert result.headers["Cache-Control"] == "no-store"
    assert calls == ["health", path.lstrip("/")]


@pytest.mark.parametrize("value", ["0", "", "False", "false "])
def test_malformed_pause_values_fail_closed(monkeypatch, web, value):
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", value)
    assert web[0].post("/projects/id/jobs").status_code == 503


def test_unconfigured_and_explicitly_open_preserve_legacy_auth(monkeypatch, web):
    client, calls = web
    for value in (None, "false"):
        if value is None:
            monkeypatch.delenv("STUDIO_INTAKE_PAUSED", raising=False)
        else:
            monkeypatch.setenv("STUDIO_INTAKE_PAUSED", value)
        monkeypatch.delenv("ALLOW_UNAUTHENTICATED_DEV", raising=False)
        monkeypatch.delenv("API_ACCESS_TOKEN", raising=False)
        assert client.post("/projects/id/jobs").status_code == 200
        assert client.post("/jobs").status_code == 503
    assert calls == ["projects/id/jobs"] * 2
