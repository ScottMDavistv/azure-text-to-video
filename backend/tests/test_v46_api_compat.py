"""Release 4.6 API compatibility: the 4.4 Studio's job-history and limits
requests get the 4.4 contract from the new API. Offline, no storage."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request

import project_video_routes as routes
import studio_project_limits

PROJECT = "c7e6a845-cb0c-468c-9a18-1e9df0b20545"
ACTOR = SimpleNamespace(user_id="9f8c8c43-9457-4c2f-9bee-29fe6b94911a")
AFTER = "00000000-0000-4000-8000-000000000025"
# The 4.4 Studio validates exactly these keys (frontend/src/secureJourney.mjs).
STUDIO_44_LIMIT_KEYS = {"project_id", "project_limit_cents", "project_available_cents",
                        "global_available_cents", "available_cents", "duration_limit_s",
                        "remaining_duration_s", "paid_path_enabled"}


def request(query=""):
    return Request({"type": "http", "method": "GET", "path": f"/projects/{PROJECT}/jobs",
                    "query_string": query.encode(), "headers": [], "client": ("203.0.113.9", 4000)})


@pytest.fixture
def calls(monkeypatch):
    seen = []
    monkeypatch.setattr(routes, "get_context", lambda project, auth, action: ("table", ACTOR))
    monkeypatch.setattr(routes.studio, "loopback_request", lambda http: False)
    monkeypatch.setattr(routes.hosted, "read_allowed", lambda project, user: False)
    monkeypatch.setattr(routes, "job_history", lambda *a, **k: seen.append(("legacy", a, k)) or
                        {"jobs": [], "next_after": None})
    monkeypatch.setattr(routes, "recent_my_jobs", lambda *a, **k: seen.append(("recent", a, k)) or
                        {"jobs": [], "next_scan": None})
    return seen


def call(query="", **params):
    from uuid import UUID
    after = params.pop("after", None)
    return routes.list_my_jobs(UUID(PROJECT), request(query), SimpleNamespace(headers={}),
                               after=UUID(after) if after else None, authorization="Bearer fixture", **params)


def test_compat_api_01_studio44_first_page_gets_legacy_contract(calls):
    assert call() == {"jobs": [], "next_after": None}
    assert calls == [("legacy", ("table", PROJECT, ACTOR.user_id, None),
                      {"studio_visible": False, "hosted_visible": False})]


def test_compat_api_02_studio44_after_cursor_gets_legacy_page(calls):
    assert call("after=" + AFTER, after=AFTER) == {"jobs": [], "next_after": None}
    assert calls[0][1] == ("table", PROJECT, ACTOR.user_id, AFTER)


def test_compat_api_03_recent_query_is_separate_and_exact(calls):
    assert call("history=recent", history="recent") == {"jobs": [], "next_scan": None}
    assert [kind for kind, *_ in calls] == ["recent"]


@pytest.mark.parametrize("query,params", [
    ("history=recent&after=" + AFTER, {"history": "recent", "after": AFTER}),
    ("history=all", {"history": "all"}),
    ("before=n-" + PROJECT, {"before": "n-" + PROJECT}),
    ("history=recent&history=recent", {"history": "recent"}),
    ("history=recent&page=2", {"history": "recent"}),
])
def test_compat_api_04_mixed_or_unknown_history_queries_are_refused_without_reads(calls, query, params):
    with pytest.raises(HTTPException) as caught:
        call(query, **params)
    assert caught.value.status_code == 400
    assert calls == []


def test_compat_api_05_limits_response_has_exactly_the_studio44_keys(monkeypatch):
    rows = {"project": {"ceilingCents": 1000}, "global": {"ceilingCents": 5000},
            "duration": {"ceilingSeconds": 30, "usedSeconds": 5, "reservedSeconds": 5}}
    monkeypatch.setattr(studio_project_limits, "_exact_row", lambda table, key: (
        rows["duration"] if key == studio_project_limits.duration_key(PROJECT)
        else rows["global"] if key == studio_project_limits.scope_key() else rows["project"]))
    monkeypatch.setattr(studio_project_limits, "available_cents", lambda row: row["ceilingCents"])
    result = studio_project_limits.read_limits("table", PROJECT)
    result["paid_path_enabled"] = False  # added by the route, as in 4.4
    assert set(result) == STUDIO_44_LIMIT_KEYS
    assert result["remaining_duration_s"] == 20 and result["available_cents"] == 1000
