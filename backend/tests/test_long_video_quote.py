"""Release 5.0 LV-01: no network, provider, dispatch or ledger writes."""

from copy import deepcopy
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock
from uuid import UUID

from azure.core.exceptions import AzureError
from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

import long_video_routes as routes
from duration_policy import WAN26_PROFILE
from long_video_plan import PlanRejected, QuoteLimits, check_acknowledgment, make_quote
from main import app
from paid_admission import PaidAdmissionDenied, require_single_segment
from project_access import Actor
from project_models import Project, ProjectRole, ProjectStatus


PROJECT, OTHER_PROJECT, OWNER, OTHER_OWNER, QUOTE = (str(UUID(int=i)) for i in range(1, 6))
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
LIMITS = QuoteLimits(60, 6, 1, 600)
PROMPT = "Private scene: show the moon over a garden"
BRIEF = "Private shared style"
URL = f"/projects/{PROJECT}/long-video/quote"
AUTH = {"Authorization": "Bearer mock-oidc-token"}


def plan(count=6, duration=10):
    return {"shared_brief": BRIEF, "shots": [
        {"duration_s": duration, "prompt": f"{PROMPT} {index}"}
        for index in range(count)
    ]}


def quote(body=None, **overrides):
    args = {"project_id": PROJECT, "owner_id": OWNER, "limits": LIMITS,
            "quote_id": QUOTE, "now": NOW}
    args.update(overrides)
    return make_quote(plan() if body is None else body, **args)


def ack(candidate, **overrides):
    args = {"project_id": PROJECT, "owner_id": OWNER, "quote_digest": candidate.quote_digest,
            "now": NOW + timedelta(seconds=1)}
    args.update(overrides)
    return check_acknowledgment(candidate, **args)


def test_exact_sixty_second_and_six_dollar_quote_is_immutable_and_redacted():
    body = plan()
    snapshot = quote(body)
    assert (snapshot.total_seconds, snapshot.estimated_cents, snapshot.concurrency) == (60, 600, 1)
    result = snapshot.preview()
    assert result["state"] == "quote_preview" and result["submission_authorized"] is False
    assert result["quote_ceiling_cents"] == 600
    assert result["shots"][0] == {"position": 1, "duration_s": 10, "estimated_cents": 100}
    assert result["shots"][-1]["position"] == 6
    assert PROMPT not in str(result) + repr(snapshot) + repr(snapshot.shots)
    assert BRIEF not in str(result) + repr(snapshot)
    body["shots"][0]["prompt"] = "Changed"
    assert snapshot.shots[0].prompt != "Changed"
    with pytest.raises(FrozenInstanceError):
        snapshot.shots[0].duration_s = 5


@pytest.mark.parametrize(("body", "limits", "reason"), [
    (plan(7), LIMITS, "shot_limit"),
    (plan(), QuoteLimits(59, 6, 1, 600), "duration_limit"),
    (plan(), QuoteLimits(60, 6, 1, 599), "spend_limit"),
    ({**plan(), "concurrency": 2}, LIMITS, "concurrency_limit"),
    ({**plan(1), "concurrency": 2}, QuoteLimits(60, 6, 2, 600), "concurrency_limit"),
    ({**plan(), "concurrency": 2}, QuoteLimits(60, 6, 2, 600), "concurrency_limit"),
    ({**plan(), "concurrency": True}, LIMITS, "concurrency_limit"),
    (plan(1, True), LIMITS, "shot_duration_unsupported"),
    (plan(1, 10.0), LIMITS, "shot_duration_unsupported"),
    (plan(1, 12), LIMITS, "shot_duration_unsupported"),
    (plan(0), LIMITS, "plan_shape_invalid"),
    ({"shots": {}}, LIMITS, "plan_shape_invalid"),
    ({**plan(), "estimated_cents": 1}, LIMITS, "plan_shape_invalid"),
    ({**plan(), "owner_id": OWNER}, LIMITS, "plan_shape_invalid"),
    ({"shots": [{"duration_s": 10, "prompt": "x", "attempt_id": "y"}]}, LIMITS,
     "shot_shape_invalid"),
    ({"shots": [{"duration_s": 10, "prompt": " "}]}, LIMITS, "plan_text_invalid"),
    ({"shots": [{"duration_s": 10, "prompt": "a\ud800"}]}, LIMITS, "plan_text_invalid"),
    ({"shots": [{"duration_s": 10, "prompt": "b" * 2000}], "shared_brief": "a"},
     LIMITS, "effective_prompt_too_long"),
])
def test_refuses_out_of_policy_or_ambiguous_inputs(body, limits, reason):
    with pytest.raises(PlanRejected, match=f"^{reason}$"):
        quote(body, limits=limits)


def test_each_material_change_invalidates_original_ack():
    body = plan(2)
    first = quote(body)
    assert ack(first) is None
    changes = []
    for key in ("prompt", "duration_s"):
        updated = deepcopy(body)
        updated["shots"][0][key] = "Different" if key == "prompt" else 15
        changes.append(quote(updated))
    changes += [
        quote({**body, "shots": list(reversed(body["shots"]))}),
        quote({**body, "shared_brief": "New brief"}),
        quote(body, project_id=OTHER_PROJECT), quote(body, owner_id=OTHER_OWNER),
        quote(body, now=NOW + timedelta(seconds=1)),
    ]
    for changed in changes:
        assert changed.quote_digest != first.quote_digest
        with pytest.raises(PlanRejected, match="quote_binding_invalid"):
            ack(changed, project_id=changed.project_id, owner_id=changed.owner_id,
                quote_digest=first.quote_digest)


@pytest.mark.parametrize("offset", [-1, 600, 601])
def test_acknowledgment_expires_at_exact_cutoff_and_rejects_future_quote(offset):
    with pytest.raises(PlanRejected, match="quote_not_current"):
        ack(quote(), now=NOW + timedelta(seconds=offset))


def test_ack_cannot_cross_identity_or_use_untrusted_wire_document():
    candidate = quote()
    for target, args in [(candidate, {"owner_id": OTHER_OWNER}), (candidate, {"project_id": OTHER_PROJECT}),
                         (candidate, {"quote_digest": "f" * 64}),
                         (candidate.preview(), {"quote_digest": candidate.quote_digest})]:
        full = {"project_id": PROJECT, "owner_id": OWNER, "quote_digest": candidate.quote_digest, "now": NOW}
        with pytest.raises(PlanRejected, match="quote_binding_invalid"):
            check_acknowledgment(target, **(full | args))


@pytest.mark.parametrize("env", [
    {}, {"V50_LONG_VIDEO_MAX_TOTAL_SECONDS": "60"},
    {"V50_LONG_VIDEO_MAX_TOTAL_SECONDS": "60", "V50_LONG_VIDEO_MAX_SHOTS": "257",
     "V50_LONG_VIDEO_MAX_CONCURRENCY": "1", "V50_LONG_VIDEO_MAX_CENTS": "600"},
    {"V50_LONG_VIDEO_MAX_TOTAL_SECONDS": "60", "V50_LONG_VIDEO_MAX_SHOTS": "6",
     "V50_LONG_VIDEO_MAX_CONCURRENCY": "7", "V50_LONG_VIDEO_MAX_CENTS": "600"},
])
def test_no_implicit_or_inconsistent_quote_ceiling(env):
    with pytest.raises(PlanRejected, match="quote_policy_invalid"):
        QuoteLimits.from_env(env)


def test_legacy_paid_settlement_still_refuses_multishot():
    with pytest.raises(PaidAdmissionDenied):
        require_single_segment({"segments": "10,10", "reservedSeconds": 20, "profile": WAN26_PROFILE})


@pytest.fixture
def web(monkeypatch):
    env = {
        "ENABLE_V50_LONG_VIDEO_QUOTES": "true", "STUDIO_INTAKE_PAUSED": "false",
        "V50_LONG_VIDEO_MAX_TOTAL_SECONDS": "60", "V50_LONG_VIDEO_MAX_SHOTS": "6",
        "V50_LONG_VIDEO_MAX_CONCURRENCY": "1", "V50_LONG_VIDEO_MAX_CENTS": "600",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    table = Mock()
    monkeypatch.setattr(routes, "get_jobs_table_client", Mock(return_value=table))
    monkeypatch.setattr(routes, "verified_actor", Mock(return_value=Actor(OWNER, True)))
    monkeypatch.setattr(routes, "get_project", Mock(return_value=Project(PROJECT, "Fixture", OWNER)))
    monkeypatch.setattr(routes, "get_membership_role", Mock(return_value=ProjectRole.OWNER))
    with TestClient(app) as client:
        yield client
    assert not table.mock_calls  # neither ledger reads nor writes or job dispatch


def test_enabled_owner_quote_is_additive_and_does_not_expose_material(web):
    response = web.post(URL, json=plan(), headers=AUTH)
    assert response.status_code == 200
    assert response.json()["shot_count"] == 6 and response.json()["submission_authorized"] is False
    assert response.headers["cache-control"] == "private, no-store"
    assert PROMPT not in response.text and BRIEF not in response.text
    assert OWNER not in response.text
    assert web.post(URL.replace("/quote", "/submit"), json=plan(), headers=AUTH).status_code == 404
    assert web.get("/health").json() == {"status": "healthy", "service": "textvideo-api"}


@pytest.mark.parametrize("enabled", [None, "false", "1", "True", "true "])
def test_disabled_returns_404_before_identity_or_body_parse(web, monkeypatch, enabled):
    if enabled is None:
        monkeypatch.delenv("ENABLE_V50_LONG_VIDEO_QUOTES")
    else:
        monkeypatch.setenv("ENABLE_V50_LONG_VIDEO_QUOTES", enabled)
    assert web.post(URL, content=b"{not json").status_code == 404
    routes.get_jobs_table_client.assert_not_called()


def test_existing_intake_fence_applies(web, monkeypatch):
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    response = web.post(URL, json=plan(), headers=AUTH)
    assert response.status_code == 503 and response.json()["detail"]["code"] == "studio_intake_paused"
    routes.get_jobs_table_client.assert_not_called()


@pytest.mark.parametrize("authorization", [[], [("Authorization", "Bearer one"), ("Authorization", "Bearer two")]])
def test_missing_or_duplicate_identity_header_is_denied_before_access(web, authorization):
    assert web.post(URL, json=plan(), headers=authorization).status_code == 401
    routes.get_jobs_table_client.assert_not_called()


@pytest.mark.parametrize("role", [None, ProjectRole.MEMBER, ProjectRole.ADMIN])
def test_project_members_and_admins_do_not_bypass_owner_requirement(web, role):
    routes.get_membership_role.return_value = role
    response = web.post(URL, json=plan(), headers=AUTH)
    assert response.status_code == 403
    assert "estimated_cents" not in response.text


@pytest.mark.parametrize("project", [None, Project(OTHER_PROJECT, "Other", OWNER),
                                    Project(PROJECT, "Old", OWNER, ProjectStatus.ARCHIVED)])
def test_missing_archived_and_wrong_project_are_denied_before_membership(web, project):
    routes.get_project.return_value = project
    assert web.post(URL, json=plan(), headers=AUTH).status_code == 403
    routes.get_membership_role.assert_not_called()


def test_upstream_error_is_redacted_from_receipt(web):
    routes.verified_actor.side_effect = HTTPException(401, PROMPT)
    response = web.post(URL, json=plan(), headers=AUTH)
    assert response.status_code == 401 and PROMPT not in response.text
    routes.verified_actor.side_effect = AzureError(BRIEF)
    response = web.post(URL, json=plan(), headers=AUTH)
    assert response.status_code == 503 and BRIEF not in response.text


@pytest.mark.parametrize("blob", [
    b'{"shots":[{"prompt":"private marker","prompt":"b","duration_s":10}]}',
    b'{"shots":NaN}', b'{"shots":Infinity}', b'{"shots":',
    b"[" * 1500 + b"0" + b"]" * 1500, b'{"shots":"\xff"}',
])
def test_invalid_json_is_held_without_echo(web, blob):
    response = web.post(URL, content=blob, headers={**AUTH, "Content-Type": "application/json"})
    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "invalid_plan_json"}}
    assert response.headers["cache-control"] == "private, no-store"


def test_content_type_body_ceiling_and_missing_policy(web, monkeypatch):
    assert web.post(URL, content="{}", headers=AUTH).status_code == 415
    assert web.post(URL, content=b" " * (routes._MAX_REQUEST_BYTES + 1),
                    headers={**AUTH, "Content-Type": "application/json"}).status_code == 413
    monkeypatch.delenv("V50_LONG_VIDEO_MAX_CENTS")
    assert web.post(URL, json=plan(), headers=AUTH).status_code == 503


def test_brackets_inside_escaped_prompt_do_not_count_as_nesting(web):
    body = plan(1)
    body["shots"][0]["prompt"] = ('quoted "[{ abc ]' * 100).strip()
    assert web.post(URL, json=body, headers=AUTH).status_code == 200


def test_51_model_binding_changes_digest_even_with_identical_clock_id_and_price():
    a = quote({**plan(), "model_id": "wan26-720p"}, model_quotes=True)
    b = quote({**plan(), "model_id": "wan27-720p-fixture"}, model_quotes=True, fixture_model=True)
    assert a.quote_id == b.quote_id and a.issued_at == b.issued_at
    assert a.estimated_cents == b.estimated_cents == 600
    assert a.plan_digest != b.plan_digest and a.quote_digest != b.quote_digest
    with pytest.raises(PlanRejected, match="quote_binding_invalid"):
        ack(b, quote_digest=a.quote_digest)
    with pytest.raises(PlanRejected, match="plan_shape_invalid"):
        quote({**plan(), "model_id": "wan26-720p", "resolution": "1080p"}, model_quotes=True)
    with pytest.raises(PlanRejected, match="shot_duration_unsupported"):
        quote({**plan(duration=7), "model_id": "wan27-720p-fixture"}, model_quotes=True, fixture_model=True)
