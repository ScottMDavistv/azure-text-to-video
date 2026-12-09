import sys
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

from azure.core.exceptions import ResourceNotFoundError
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from finance_controls import PARTITION
from project_access import Actor
from project_models import Project, ProjectRole, ProjectStatus
import studio_project_limits as limits


PID, OTHER_PROJECT, OWNER = (str(UUID(int=i)) for i in (11, 12, 13))
PROJECT = "project:" + PID
GLOBAL = "global:fal"
DURATION = "duration:" + PID


class Entity(dict):
    metadata = {"etag": 'W/"specific"'}


@pytest.fixture
def scene(monkeypatch):
    rows = {
        PROJECT: Entity(PartitionKey=PARTITION, RowKey=PROJECT, currency="USD",
                        ceilingCents=1000, spentCents=70, reservedCents=30),
        GLOBAL: Entity(PartitionKey=PARTITION, RowKey=GLOBAL, currency="USD",
                       ceilingCents=6000, spentCents=950, reservedCents=50),
        DURATION: Entity(PartitionKey=PARTITION, RowKey=DURATION,
                         ceilingSeconds=30, usedSeconds=8, reservedSeconds=2),
    }
    table = Mock()
    def fetch(*, partition_key, row_key):
        assert partition_key == PARTITION
        if row_key not in rows:
            raise ResourceNotFoundError()
        return rows[row_key]
    table.get_entity.side_effect = fetch
    monkeypatch.setattr(limits, "get_jobs_table_client", lambda: table)
    verification = Mock(return_value=Actor(OWNER, True))
    project = Mock(return_value=Project(PID, "Example", OWNER))
    membership = Mock(return_value=ProjectRole.OWNER)
    hosted = Mock(return_value=True)
    monkeypatch.setattr(limits, "verified_actor", verification)
    monkeypatch.setattr(limits, "get_project", project)
    monkeypatch.setattr(limits, "get_membership_role", membership)
    monkeypatch.setitem(sys.modules, "hosted_studio_one_clip", SimpleNamespace(allowed=hosted))
    app = FastAPI()
    app.include_router(limits.router)
    return SimpleNamespace(client=TestClient(app), rows=rows, table=table, verification=verification,
                           project=project, membership=membership, hosted=hosted)


def read(scene, project=PID):
    return scene.client.get("/projects/" + project + "/limits",
                            headers={"Authorization": "Bearer mock-entra-token"})


def test_bound_snapshot_and_no_writes(scene):
    response = read(scene)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert response.json() == {
        "project_id": PID, "project_limit_cents": 1000, "project_available_cents": 900,
        "global_available_cents": 5000, "available_cents": 900,
        "duration_limit_s": 30, "remaining_duration_s": 20, "paid_path_enabled": True,
    }
    scene.verification.assert_called_once_with(scene.table, "Bearer mock-entra-token")
    scene.project.assert_called_once_with(scene.table, PID)
    scene.membership.assert_called_once_with(scene.table, PID, OWNER)
    scene.hosted.assert_called_once_with(PID, OWNER)
    assert [call.kwargs["row_key"] for call in scene.table.get_entity.call_args_list] == [
        PROJECT, GLOBAL, DURATION,
    ]
    for name in ("create_entity", "update_entity", "upsert_entity", "delete_entity", "submit_transaction"):
        getattr(scene.table, name).assert_not_called()


def test_shared_numeric_snapshot_never_calls_host_scope(scene):
    assert limits.read_limits(scene.table, PID)["available_cents"] == 900
    assert "paid_path_enabled" not in limits.read_limits(scene.table, PID)
    scene.hosted.assert_not_called()


@pytest.mark.parametrize("role", [ProjectRole.MEMBER, ProjectRole.ADMIN, None])
def test_nonowners_never_read_finance(scene, role):
    scene.membership.return_value = role
    response = read(scene)
    assert response.status_code == 403
    assert "global_available_cents" not in response.json()
    scene.table.get_entity.assert_not_called()
    scene.hosted.assert_not_called()


@pytest.mark.parametrize("project", [None, Project(PID, "Old", OWNER, ProjectStatus.ARCHIVED),
                                      Project(OTHER_PROJECT, "Mismatch", OWNER)])
def test_inactive_missing_or_mismatched_project_never_reads_finance(scene, project):
    scene.project.return_value = project
    assert read(scene).status_code == 403
    scene.membership.assert_not_called()
    scene.table.get_entity.assert_not_called()


def test_invalid_identity_never_gets_to_membership_or_finance(scene):
    scene.verification.side_effect = HTTPException(401, "Invalid user identity")
    assert read(scene).status_code == 401
    scene.project.assert_not_called()
    scene.table.get_entity.assert_not_called()


def test_paid_path_disabled_in_unconfigured_scope(scene):
    scene.hosted.return_value = False
    response = read(scene)
    assert response.status_code == 200
    assert response.json()["paid_path_enabled"] is False
    assert response.json()["available_cents"] == 900


@pytest.mark.parametrize("key", [PROJECT, GLOBAL, DURATION])
def test_missing_scope_holds_without_returning_partial_values(scene, key):
    del scene.rows[key]
    response = read(scene)
    assert response.status_code == 503
    assert response.json() == {"detail": "Project limits unavailable"}
    scene.hosted.assert_not_called()


@pytest.mark.parametrize(("key", "updates"), [
    (PROJECT, {"RowKey": "project:" + OTHER_PROJECT}),
    (GLOBAL, {"PartitionKey": "other"}),
    (PROJECT, {"currency": "GBP"}),
    (GLOBAL, {"ceilingCents": 1}),
    (PROJECT, {"reservedCents": 1500}),
    (DURATION, {"usedSeconds": 29}),
    (DURATION, {"ceilingSeconds": True}),
    (DURATION, {"reservedSeconds": 2**31}),
])
def test_malformed_mismatched_or_inconsistent_ledger_holds(scene, key, updates):
    scene.rows[key].update(updates)
    assert read(scene).status_code == 503
    scene.hosted.assert_not_called()


def test_unspecific_ledger_etag_holds(scene):
    scene.rows[PROJECT].metadata = {"etag": "*"}
    assert read(scene).status_code == 503
    scene.hosted.assert_not_called()


@pytest.mark.parametrize(("key", "updates", "cents", "seconds"), [
    (GLOBAL, {"ceilingCents": 1000}, 0, 20),
    (GLOBAL, {"ceilingCents": 1001}, 1, 20),
    (DURATION, {"ceilingSeconds": 10}, 900, 0),
    (DURATION, {"ceilingSeconds": 14}, 900, 4),
])
def test_valid_but_insufficient_capacity_is_shown_without_paid_enablement(scene, key, updates, cents, seconds):
    scene.rows[key].update(updates)
    body = read(scene).json()
    assert body["available_cents"] == cents
    assert body["remaining_duration_s"] == seconds
    assert body["paid_path_enabled"] is False
    scene.hosted.assert_not_called()
