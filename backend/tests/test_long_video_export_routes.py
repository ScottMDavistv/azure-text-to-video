"""Independently authenticated route, explicitly mounted only in this offline app."""

from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from long_video_export_routes import build_export_router
from project_access import Actor
from project_models import ProjectRole, ProjectStatus
from project_oidc import ProjectIdentityError
from test_long_video_publisher import TARGET, fixture_for, put, uid


@pytest.fixture
def world(monkeypatch, tmp_path):
    raw = tmp_path / "local.mp4"
    raw.write_bytes(b"offline-video" * 180_000)
    table, container, candidate, assembly = fixture_for(raw, tmp_path)
    state = SimpleNamespace(candidate=candidate, active=True, role=ProjectRole.OWNER, seen=[],
                            table_closed=0, container_calls=0, container_closed=0, history=[])
    monkeypatch.setenv("ENABLE_V50_LONG_VIDEO_EXPORT", "true")
    monkeypatch.setenv("ENABLE_AUTHENTICATED_VIDEO_JOBS", "true")
    monkeypatch.setenv("ENABLE_PROJECT_ROUTES", "true")
    def mock_oidc(token, table):
        state.seen.append(token)
        if token not in {"local-owner", "other"}:
            raise ProjectIdentityError("dummy")
        return Actor(uid(13) if token == "local-owner" else uid(14), True)
    monkeypatch.setattr("project_video_routes.verify_project_token", mock_oidc)
    def project(t, pid):
        assert t is table
        return SimpleNamespace(project_id=pid, status=ProjectStatus.ACTIVE) if state.active else None
    monkeypatch.setattr("long_video_routes.get_project", project)
    monkeypatch.setattr("long_video_routes.get_membership_role", lambda *_: state.role)

    @contextmanager
    def open_table():
        try:
            yield table
        finally:
            state.table_closed += 1

    @contextmanager
    def open_container():
        state.container_calls += 1
        try:
            yield container
        finally:
            state.container_closed += 1

    def candidate_reader(t, pid, owner, qid):
        assert t is table
        state.history.append((pid, owner, qid))
        return state.candidate

    app = FastAPI()
    app.include_router(build_export_router(open_table=open_table, load_candidate=candidate_reader,
                                           open_container=open_container, target=TARGET,
                                           max_bytes=500 * 1024 * 1024))
    state.url = f"/projects/{candidate.project_id}/long-video/quotes/{candidate.quote_id}/export"
    state.client = TestClient(app, raise_server_exceptions=False)
    state.publish = lambda: put(table, container, candidate, assembly)
    state.container = container
    state.raw = raw
    return state


AUTH = {"Authorization": "Bearer local-owner"}


def test_active_owner_access_and_close_on_private_range(world):
    world.publish()
    result = world.client.get(world.url, headers={**AUTH, "Range": "bytes=2-9"})
    assert result.status_code == 206 and result.content == world.raw.read_bytes()[2:10]
    assert result.headers["accept-ranges"] == "bytes" and result.headers["cache-control"] == "private, no-store"
    assert result.headers["content-range"] == f"bytes 2-9/{world.candidate.size_bytes}"
    assert world.seen == ["local-owner", "local-owner"]
    assert world.container_calls == world.container_closed == world.table_closed == 1


@pytest.mark.parametrize("mode,expected", [
    ("disabled", 404), ("signout", 401), ("duplicate_header", 401), ("invalid_auth", 401),
    ("inactive", 403), ("member", 403), ("different_owner", 404), ("foreign_quote", 404),
    ("no_receipt", 404), ("unknown_write", 409), ("public_container", 503), ("blob_version_changed", 409),
])
def test_no_media_for_denial_or_unverified_publication(world, monkeypatch, mode, expected):
    h = AUTH
    if mode == "disabled":
        monkeypatch.setenv("ENABLE_V50_LONG_VIDEO_EXPORT", "false")
    elif mode == "signout":
        h = {}
    elif mode == "duplicate_header":
        h = [("Authorization", "Bearer local-owner"), ("authorization", "Bearer other")]
    elif mode == "invalid_auth":
        h = {"Authorization": "Bearer wrong"}
    elif mode == "inactive":
        world.active = False
    elif mode == "member":
        world.role = ProjectRole.MEMBER
    elif mode == "different_owner":
        h = {"Authorization": "Bearer other"}
    elif mode == "foreign_quote":
        world.candidate = replace(world.candidate, quote_id=uid(110))
    elif mode == "unknown_write":
        world.container.blob.lost_commit_ack = True
        from long_video_publisher import PublicationHeld
        with pytest.raises(PublicationHeld):
            world.publish()
    elif mode == "public_container":
        world.publish()
        world.container.public = "blob"
    elif mode == "blob_version_changed":
        world.publish()
        world.container.blob._etag = '"different"'

    prior = len(world.container.blob.reads)
    got = world.client.get(world.url, headers=h)
    assert got.status_code == expected
    assert got.headers["content-type"].startswith("application/json")
    assert b"offline-video" not in got.content and len(world.container.blob.reads) == prior
    assert world.container_closed == world.container_calls
    if mode not in {"public_container", "blob_version_changed"}:
        assert world.container_calls == 0
    if mode in {"disabled", "signout", "duplicate_header", "invalid_auth", "inactive", "member"}:
        assert world.history == []


def test_client_resources_close_if_later_chunk_fails(world):
    world.publish()
    world.container.blob.reads.clear()
    world.container.blob.version_changes = True
    # Starlette's error path must close the clients even after headers were emitted.
    world.client.get(world.url, headers=AUTH)
    assert len(world.container.blob.reads) == 1
    assert world.container_closed == world.table_closed == 1
