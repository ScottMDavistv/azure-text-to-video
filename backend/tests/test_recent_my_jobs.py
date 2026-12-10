from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import project_video_routes as routes

PROJECT = "c7e6a845-cb0c-468c-9a18-1e9df0b20545"
ACTOR = SimpleNamespace(user_id="9f8c8c43-9457-4c2f-9bee-29fe6b94911a")


def row(key, when, **fields):
    return {"PartitionKey": "video", "RowKey": f"00000000-0000-4000-8000-{key:012d}",
            "projectId": PROJECT, "createdBy": ACTOR.user_id, "status": "completed",
            "createdAt": when, **fields}


class FakeTable:
    def __init__(self, pages):
        self.pages = pages
        self.requested_cursors = []

    def query_entities(self, where, **kwargs):
        assert "createdBy eq @owner" in where and kwargs["parameters"]["owner"] == ACTOR.user_id
        return self

    def by_page(self, continuation_token=None):
        self.requested_cursors.append(continuation_token)
        start = 0 if continuation_token is None else int(continuation_token["RowKey"])
        return FakePages(self.pages, start)


class FakePages:
    def __init__(self, pages, start):
        self.pages = pages
        self.index = start

    def __next__(self):
        if self.index >= len(self.pages):
            raise StopIteration
        result = self.pages[self.index]
        self.index += 1
        self.continuation_token = ({"PartitionKey": "opaque", "RowKey": str(self.index)}
                                   if self.index < len(self.pages) else None)
        return result


def read(table, *, before=None, resume=None, project=PROJECT):
    return routes.recent_my_jobs(table, project, ACTOR, before, resume,
                                 studio_visible=False, hosted_visible=False)


def test_recent_history_resumes_after_empty_storage_pages_without_returning_foreign_data():
    oldest = row(2, "2026-12-09T00:00:00.000001+00:00")
    newest = row(1, "2026-12-08T17:00:00.000002-07:00")
    undated = row(3, "bad")
    table = FakeTable([[oldest], [], [], [], [newest, undated, row(4, None, createdBy="other")]])
    first = read(table)
    assert [item["job_id"] for item in first["jobs"]] == [oldest["RowKey"]]
    assert first["next_scan"] and first["next_scan"] != "4"
    second = read(table, resume=first["next_scan"])
    assert [item["job_id"] for item in second["jobs"]] == [newest["RowKey"], undated["RowKey"]]
    assert second["jobs"][0]["created_at"] == "2026-12-09T00:00:00.000002Z"
    assert second["next_scan"] is None
    assert table.requested_cursors == [None, {"PartitionKey": "opaque", "RowKey": "4"}]


def test_recent_cursor_fails_closed_after_project_or_page_boundary_changes():
    table = FakeTable([[], [], [], [], []])
    saved = read(table)["next_scan"]
    for options in [{"project": ACTOR.user_id}, {"before": "n-" + PROJECT}, {"resume": "not-the-saved-cursor"}]:
        with pytest.raises(HTTPException) as exc:
            read(table, **({"resume": saved} | options))
        assert exc.value.status_code == 400
    assert table.requested_cursors == [None]
