"""Test the 4.4 allowlist without credentials or network."""
import pytest

from studio_durable_gateway import app
from test_durable_owner_gateway import (
    MODE, ROOT, OP, RecordingUpstream, gateway, job, response, send_to_gateway,
)
from test_owner_gateway import PROJECT, JOB


PAID = {"prompt": "Fixture", "operation_id": OP,
        "profile": app.PAID_PROFILE, "duration_s": 5}
APP_OWNER = "00000000-0000-4000-8000-000000000222"
ON = {**MODE, app.MODE_KEY: app.HOSTED_PAID, app.HOSTED_OWNER_KEY: APP_OWNER}


@pytest.mark.parametrize("mode", [app.SYNTHETIC, app.SHUT])
def test_hosted_post_not_forwarded_in_existing_modes(mode):
    upstream = RecordingUpstream(None)
    g, _ = gateway(upstream, {**MODE, app.MODE_KEY: mode})
    assert send_to_gateway(g, "POST", ROOT, PAID)[0] in {405, 422}
    assert upstream.requests == []


def test_hosted_draft_response_must_match_exact_profile_and_owner():
    upstream = RecordingUpstream(response(201, job("draft", profile=app.PAID_PROFILE,
                                                    duration_s=5, estimated_cents=50, owner_id=APP_OWNER)))
    g, _ = gateway(upstream, ON)
    status, data = send_to_gateway(g, "POST", ROOT, PAID)
    assert status == 201 and data["owner_id"] == APP_OWNER
    assert len(upstream.requests) == 1
    assert send_to_gateway(g, "POST", ROOT, {**PAID, "duration_s": 20})[0] == 422
    # A response for an allowed but different duration is not a confirmation.
    assert send_to_gateway(g, "POST", ROOT, {**PAID, "duration_s": 10})[0] == 502
    upstream.response = response(201, job("draft"))
    assert send_to_gateway(g, "POST", ROOT, PAID)[0] == 502
    upstream.response = response(201, job("draft", profile=app.PAID_PROFILE,
                                          duration_s=5, estimated_cents=50, owner_id=JOB))
    assert send_to_gateway(g, "POST", ROOT, PAID)[0] == 502


def test_project_limits_only_bound_and_paid_exposure_follows_gateway_mode():
    route = f"/projects/{PROJECT}/limits"
    data = {"project_id": PROJECT, "project_limit_cents": 1000, "project_available_cents": 1000,
            "global_available_cents": 5000, "available_cents": 1000, "duration_limit_s": 30,
            "remaining_duration_s": 30, "paid_path_enabled": True}
    upstream = RecordingUpstream(response(200, data))
    g, _ = gateway(upstream, ON)
    assert send_to_gateway(g, "GET", f"/projects/{JOB}/limits")[0] == 403
    assert not upstream.requests
    assert send_to_gateway(g, "GET", route) == (200, data)
    g, _ = gateway(upstream, MODE)
    upstream.response = response(200, data)
    assert send_to_gateway(g, "GET", route) == (200, {**data, "paid_path_enabled": False})
    upstream.response = response(200, {**data, "available_cents": 5000})
    assert send_to_gateway(g, "GET", route)[0] == 502


@pytest.mark.parametrize("seconds,cents", [(5, 50), (10, 100), (15, 150)])
def test_hosted_create_and_confirm_require_exact_model_quote(seconds, cents):
    upstream = RecordingUpstream(response(201, job("draft", profile=app.PAID_PROFILE,
                                                    duration_s=seconds, estimated_cents=cents, owner_id=APP_OWNER)))
    g, _ = gateway(upstream, ON)
    draft = {**PAID, "duration_s": seconds}
    status, data = send_to_gateway(g, "POST", ROOT, draft)
    assert status == 201 and data["duration_s"] == seconds and data["estimated_cents"] == cents
    confirm = {k: data[k] for k in ("profile", "duration_s", "estimated_cents", "prompt_sha256", "draft_version")}
    endpoint = f"{ROOT}/{data['job_id']}/confirm"
    assert send_to_gateway(g, "POST", endpoint, {**confirm, "estimated_cents": cents - 1})[0] == 422
    assert len(upstream.requests) == 1
    upstream.response = response(200, job("created", profile=app.PAID_PROFILE,
                                          duration_s=seconds, estimated_cents=cents, owner_id=APP_OWNER))
    assert send_to_gateway(g, "POST", endpoint, confirm)[0] == 200


def test_versioned_hosted_options_are_owner_project_scoped_and_fail_closed():
    route = f"/projects/{PROJECT}/paid-limits"
    data = {"project_id": PROJECT, "project_limit_cents": 100, "project_available_cents": 100,
            "global_available_cents": 500, "available_cents": 100, "duration_limit_s": 30,
            "remaining_duration_s": 30, "paid_path_enabled": True,
            "paid_clip_options": [{"duration_s": 5, "estimated_cents": 50},
                                  {"duration_s": 10, "estimated_cents": 100}]}
    upstream = RecordingUpstream(response(200, data))
    g, _ = gateway(upstream, ON)
    assert send_to_gateway(g, "GET", f"/projects/{JOB}/paid-limits")[0] == 403
    assert not upstream.requests
    assert send_to_gateway(g, "GET", route) == (200, data)
    upstream.response = response(200, {**data, "paid_clip_options": [{"duration_s": 10, "estimated_cents": 50}]})
    assert send_to_gateway(g, "GET", route)[0] == 502
    upstream.response = response(200, data)
    g, _ = gateway(upstream, MODE)
    assert send_to_gateway(g, "GET", route) == (200, {**data, "paid_path_enabled": False, "paid_clip_options": []})
