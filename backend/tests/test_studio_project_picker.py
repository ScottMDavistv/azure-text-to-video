from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import project_video_routes as routes
from project_access import Actor
from project_models import Project, ProjectRole, ProjectStatus


USER = str(UUID(int=101))
OTHER = str(UUID(int=102))
PIDS = [str(UUID(int=i)) for i in range(1, 105)]


class Pages:
    def __init__(self, pages):
        self.pages = pages
        self.continuation_token = None

    def __iter__(self):
        for i, page in enumerate(self.pages, 1):
            self.continuation_token = "more" if i < len(self.pages) else None
            yield page


def membership(pid, user=USER):
    return {"PartitionKey": f"project-members:{pid}", "RowKey": f"member:{user}"}


@pytest.fixture
def picker(monkeypatch):
    for key in ("ENABLE_AUTHENTICATED_VIDEO_JOBS", "ENABLE_PROJECT_ROUTES", "ENABLE_STUDIO_PROJECT_PICKER"):
        monkeypatch.setenv(key, "true")
    table = Mock()
    query = table.query_entities
    query.return_value.by_page.return_value = Pages([[membership(pid) for pid in PIDS[:3]]])
    monkeypatch.setattr(routes, "get_jobs_table_client", lambda: table)
    verify = Mock(return_value=Actor(USER, True))
    monkeypatch.setattr(routes, "verify_project_token", verify)
    monkeypatch.setattr(routes, "get_project", lambda _, pid: Project(
        pid, "Project " + pid[-2:], USER,
        ProjectStatus.ARCHIVED if pid == PIDS[2] else ProjectStatus.ACTIVE))
    role = Mock(side_effect=lambda _, pid, _uid: ProjectRole.MEMBER if pid == PIDS[1] else ProjectRole.OWNER)
    monkeypatch.setattr(routes, "get_membership_role", role)
    app = FastAPI()
    app.include_router(routes.router)
    return SimpleNamespace(client=TestClient(app), table=table, query=query, verify=verify, role=role)


def read(picker, token=None):
    return picker.client.get("/projects/studio-projects",
                             headers={"Authorization": f"Bearer {token}"} if token else {})


def test_owner_only_active_project_list(picker):
    response = read(picker, "delegated")
    assert response.status_code == 200
    assert response.json() == {"projects": [{
        "id": PIDS[0], "name": "Project 01", "owner_id": USER, "short_description": None,
    }]}
    assert response.headers["cache-control"] == "private, no-store"
    assert picker.query.call_args.kwargs["parameters"]["member"] == "member:" + USER
    for name in ("create_entity", "update_entity", "upsert_entity", "delete_entity", "submit_transaction"):
        getattr(picker.table, name).assert_not_called()


def test_signed_out_and_disabled_never_list(picker, monkeypatch):
    assert read(picker).status_code == 401
    monkeypatch.delenv("ENABLE_STUDIO_PROJECT_PICKER")
    assert read(picker, "delegated").status_code == 503
    picker.verify.assert_not_called()
    picker.query.assert_not_called()


@pytest.mark.parametrize("pages", [
    [[membership(PIDS[0])], [membership(PIDS[1], OTHER)]],
    [[membership(PIDS[0])], [membership(PIDS[0])]],
    [[membership(pid) for pid in PIDS]],
    [[] for _ in range(11)],
])
def test_corrupt_or_incomplete_listing_returns_no_partial_projects(picker, pages):
    picker.query.return_value.by_page.return_value = Pages(pages)
    response = read(picker, "delegated")
    assert response.status_code == 503
    assert "projects" not in response.json()


def test_revoked_membership_not_listed(picker):
    picker.role.side_effect = None
    picker.role.return_value = None
    assert read(picker, "delegated").json() == {"projects": []}


def test_description_and_project_owner_come_from_authorized_project(picker, monkeypatch):
    # The project's registered owner is data, not the acting user's ID.
    monkeypatch.setattr(routes, "get_project", lambda _, pid: Project(
        pid, "Project " + pid[-2:], OTHER, short_description="Short and specific."))
    picker.role.side_effect = lambda _, pid, _uid: ProjectRole.OWNER if pid == PIDS[0] else ProjectRole.MEMBER
    response = read(picker, "delegated")
    assert response.status_code == 200
    assert response.json() == {"projects": [{
        "id": PIDS[0], "name": "Project 01", "owner_id": OTHER,
        "short_description": "Short and specific.",
    }]}
    picker.table.create_entity.assert_not_called()
    picker.table.update_entity.assert_not_called()
