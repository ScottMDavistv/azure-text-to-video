"""R4 A23: duration policy, estimate route and paid admission (offline only)."""
from project_models import ProjectRole
import ast
import pathlib
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

import duration_policy as policy
from duration_policy import DurationPolicyError, plan_request
from render_request import RenderRequest

BACKEND = pathlib.Path(__file__).resolve().parents[1]


def test_synthetic_profile_is_fixed_free_and_unpaid():
    plan = plan_request(policy.SYNTHETIC_PROFILE)
    assert plan.paid is False
    assert plan.total_seconds == 300 and plan.segments == (60,) * 5
    assert plan.estimated_cents == 0
    assert plan_request(policy.SYNTHETIC_PROFILE, 300) == plan


@pytest.mark.parametrize("value", [5, 299, 301, 600, "300", 300.0, True])
def test_synthetic_duration_never_silently_changed(value):
    with pytest.raises(DurationPolicyError):
        plan_request(policy.SYNTHETIC_PROFILE, value)


@pytest.mark.parametrize("seconds,segments,cents", [(5, 1, 50), (10, 2, 100), (15, 3, 150)])
def test_paid_wan_stitched_total_and_price(seconds, segments, cents):
    plan = plan_request(policy.WAN26_PROFILE, seconds)
    assert plan.paid is True
    assert plan.segments == (5,) * segments
    assert plan.total_seconds == seconds and plan.estimated_cents == cents


@pytest.mark.parametrize("seconds", [0, 4, 6, 7, 16, 20, 30, -5, None, "5", 5.0, True])
def test_paid_wan_over_limit_or_malformed_rejected(seconds):
    with pytest.raises(DurationPolicyError):
        plan_request(policy.WAN26_PROFILE, seconds)


@pytest.mark.parametrize("profile", ["", "kling", "WAN26-SINGLE-5S-720P-V1", None, 5])
def test_unknown_profiles_rejected(profile):
    with pytest.raises(DurationPolicyError):
        plan_request(profile, 5)


def test_paid_policy_is_never_looser_than_generic_request_bound():
    for profile in policy.PROFILES.values():
        if not profile.paid:
            continue
        for seconds in profile.allowed_segment_seconds:
            RenderRequest(prompt="bound", duration_seconds=seconds)  # must not raise
        assert profile.per_request_max_seconds <= 30
        assert profile.per_job_max_seconds <= 30


def test_only_approved_paid_model_is_listed():
    paid = {p.model for p in policy.PROFILES.values() if p.paid}
    assert paid == {"wan/v2.6/text-to-video"}


@pytest.mark.parametrize("env", [{}, {"ENABLE_PAID_FAL_WORKER": "true"},
    {name: "true" for name in policy.PAID_SWITCHES[:-1]},
    {name: "1" for name in policy.PAID_SWITCHES},
    {name: "yes" for name in policy.PAID_SWITCHES}])
def test_paid_requests_off_unless_every_switch_exactly_true(env):
    assert policy.paid_requests_enabled(env) is False


def test_paid_requests_on_only_with_all_switches():
    assert policy.paid_requests_enabled({n: "true" for n in policy.PAID_SWITCHES}) is True


@pytest.mark.parametrize("module", ["duration_policy.py", "paid_admission.py"])
def test_policy_modules_import_no_provider_or_network_code(module):
    tree = ast.parse((BACKEND / module).read_text())
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.add(node.module or "")
    banned = {"fal_provider", "fal_one_clip", "fal_renderer", "requests", "httpx",
              "fal_client", "urllib", "budgeted_fal_execution", "provider_execution"}
    assert not {n.split(".")[0] for n in names} & banned


# --- estimate route -----------------------------------------------------------

import project_video_routes as routes
from project_access import Actor

PID = str(uuid4())
ACTOR = Actor(str(uuid4()), True)


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("ENABLE_AUTHENTICATED_VIDEO_JOBS", "true")
    monkeypatch.setenv("ENABLE_PROJECT_ROUTES", "true")
    for name in policy.PAID_SWITCHES:
        monkeypatch.delenv(name, raising=False)


def call_estimate(body, table=None):
    table = table or MagicMock()
    with patch.object(routes, "get_jobs_table_client", return_value=table), \
         patch.object(routes, "verify_project_token", return_value=ACTOR), \
         patch.object(routes, "require_project_role", return_value=ProjectRole.OWNER):
        return routes.estimate_project_request(
            PID, routes.EstimateRequest(**body), authorization="Bearer signed"), table


def test_estimate_route_is_read_only_and_reports_paid_disabled(enabled):
    result, table = call_estimate({"profile": policy.WAN26_PROFILE, "duration_s": 15})
    assert result == {"profile": policy.WAN26_PROFILE, "paid": True, "segments": [5, 5, 5],
                      "duration_s": 15, "estimated_cents": 150, "paid_enabled": False,
                      "paid_available": False}
    for name in ("create_entity", "update_entity", "upsert_entity",
                 "submit_transaction", "delete_entity"):
        getattr(table, name).assert_not_called()


def test_estimate_default_is_synthetic(enabled):
    result, _ = call_estimate({})
    assert result["profile"] == "synthetic-300s" and result["estimated_cents"] == 0
    assert result["paid_enabled"] is False


def test_estimate_over_limit_is_422_before_any_write(enabled):
    with pytest.raises(HTTPException) as error:
        call_estimate({"profile": policy.WAN26_PROFILE, "duration_s": 20})
    assert error.value.status_code == 422


def test_estimate_requires_project_membership(enabled):
    from project_access import AccessDenied
    with patch.object(routes, "get_jobs_table_client", return_value=MagicMock()), \
         patch.object(routes, "verify_project_token", return_value=ACTOR), \
         patch.object(routes, "require_project_role", side_effect=AccessDenied()), \
         pytest.raises(HTTPException) as error:
        routes.estimate_project_request(PID, routes.EstimateRequest(), authorization="Bearer x")
    assert error.value.status_code == 403


def test_estimate_disabled_without_journey_flags(monkeypatch):
    monkeypatch.delenv("ENABLE_AUTHENTICATED_VIDEO_JOBS", raising=False)
    with pytest.raises(HTTPException) as error:
        call_estimate({})
    assert error.value.status_code == 503


def test_estimate_reports_paid_unavailable_even_with_every_switch_on(enabled, monkeypatch):
    # Verdict L4: Release 4 never advertises paid execution.
    for name in policy.PAID_SWITCHES:
        monkeypatch.setenv(name, "true")
    result, _ = call_estimate({"profile": policy.WAN26_PROFILE, "duration_s": 5})
    assert result["paid_enabled"] is False and result["paid_available"] is False


@pytest.mark.parametrize("body", [
    {"profile": policy.WAN26_PROFILE, "duration_s": "5"},
    {"profile": policy.WAN26_PROFILE, "duration_s": 5.0},
    {"profile": policy.WAN26_PROFILE, "duration_s": True},
    {"profile": 7, "duration_s": 5},
    {"profile": policy.WAN26_PROFILE, "duration_s": 5, "extra": 1},
])
def test_estimate_input_is_strict(body):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        routes.EstimateRequest(**body)
