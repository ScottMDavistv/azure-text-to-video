"""Offline hosted Studio acceptance through the real API and worker boundaries."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import os
import subprocess

import pytest
from fastapi.testclient import TestClient

import hosted_studio_one_clip as hosted
from budgeted_worker_service import process_one_clip_job
from duration_policy import WAN26_PROFILE
from fal_one_clip import OneClipHeld
from finance_controls import PARTITION, load
from main import app
from one_clip_receipts import settle_one_clip
from paid_admission import duration_key
from provider_submission_ledger import PARTITION as INTENT_PARTITION
from test_one_clip_billing_source import event, source_for, stamp
from test_one_clip_media import clip  # noqa: F401
from test_project_draft_confirm import confirm_body
from test_studio_one_clip import create, owner_app, settlement_env, worker  # noqa: F401


def deadline():
    return (datetime.now(timezone.utc) + timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")


def arm(monkeypatch, a, draft, role):
    duration = draft["duration_s"]
    key = hosted.PREFIX + "APPROVED_DURATION_SECONDS"
    if duration == 5:
        monkeypatch.delenv(key, raising=False)  # old permits must still work
    else:
        monkeypatch.setenv(key, str(duration))
    for current, name in hosted.FLAGS.items():
        monkeypatch.setenv(name, "true" if current == role else "false")
    for key, value in (("JOB_ID", draft["job_id"]), ("APPROVED_CENTS", str(draft["estimated_cents"])),
                       ("PROMPT_SHA256", draft["prompt_sha256"]), ("NOT_AFTER", deadline()),
                       ("OWNER_ID", a.owner), ("PROJECT_ID", a.pid)):
        monkeypatch.setenv(hosted.PREFIX + key, value)


@pytest.fixture
def hosted_app(owner_app, monkeypatch):  # noqa: F811
    a = owner_app
    monkeypatch.setenv("ENABLE_LOCAL_STUDIO_ONE_CLIP", "false")
    monkeypatch.setenv("STUDIO_HOSTED_FAL_ENABLED", "true")
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "false")
    monkeypatch.setenv("STUDIO_HOSTED_FAL_READS", "true")
    monkeypatch.setenv("STUDIO_HOSTED_FAL_OWNER_ID", a.owner)
    monkeypatch.setenv("STUDIO_HOSTED_FAL_PROJECT_ID", a.pid)
    with TestClient(app, base_url="https://private-api.invalid", client=("192.0.2.44", 8001)) as http:
        a.http = http
        yield a


def confirmed(a, duration=5):
    r = create(a, duration_s=duration)
    assert r.status_code == 201, r.text
    draft = r.json()
    assert draft["owner_id"] == a.owner
    assert draft["status"] == "draft"
    url = f"{a.url}/{draft['job_id']}"
    assert a.http.post(url + "/confirm", headers=a.headers,
                       json=confirm_body(draft)).json()["status"] == "created"
    return draft, url


@pytest.mark.parametrize("duration", (5, 10, 15))
def test_one_hosted_paid_video_and_matching_settlement(hosted_app, clip, monkeypatch, duration, tmp_path):
    a = hosted_app
    for key in ("global:fal", f"project:{a.pid}"):
        a.jobs.rows[PARTITION, key]["ceilingCents"] = 200
    a.jobs.rows[PARTITION, duration_key(a.pid)]["ceilingSeconds"] = 30
    if duration != 5:
        media = tmp_path / "hosted-fixture.mp4"
        subprocess.run(["/usr/bin/ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi",
                        "-i", "color=c=blue:s=1280x720:r=24", "-t", str(duration), "-c:v", "libx264",
                        "-threads", "1", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(media)],
                       check=True, timeout=30, capture_output=True, env={"PATH": "/usr/bin:/bin"})
        clip = media.read_bytes()
    cents = duration * 10
    assert a.http.post(a.url, headers={"Authorization": "Bearer member"},
                       json={"prompt": "Fixture", "profile": WAN26_PROFILE,
                             "duration_s": 5, "operation_id": str(uuid4())}).status_code == 403
    assert create(a, duration_s=20).status_code == 422
    draft, url = confirmed(a, duration)
    assert (draft["duration_s"], draft["estimated_cents"]) == (duration, cents)
    assert a.http.post(url + "/queue", headers=a.headers).status_code == 403
    assert load(a.jobs, "global:fal")["reservedCents"] == 0
    arm(monkeypatch, a, draft, "api")
    for _ in range(2):
        assert a.http.post(url + "/queue", headers=a.headers).json() == {
            "job_id": draft["job_id"], "status": "queued", "dispatched": False}
    assert load(a.jobs, "global:fal")["reservedCents"] == cents
    assert load(a.jobs, duration_key(a.pid))["reservedSeconds"] == duration

    args, wire = worker(a, draft, clip, monkeypatch)
    arm(monkeypatch, a, draft, "worker")
    assert process_one_clip_job(**args)["status"] == "awaiting_verified_charge"
    assert process_one_clip_job(**args)["status"] == "awaiting_verified_charge"
    post, = [call for call in wire.calls if call[0] == "POST"]
    assert post[2]["json"]["duration"] == str(duration)
    a.jobs.rows[INTENT_PARTITION, draft["job_id"]]["createdAt"] = stamp(-61)

    settlement_env(monkeypatch)
    monkeypatch.setenv("STUDIO_HOSTED_FAL_SETTLEMENT", "false")
    details = a.http.get(url, headers=a.headers).json()  # reads still work after paid intake is closed
    assert details["owner_id"] == a.owner
    assert details["billing_status"] == "awaiting_verified_charge"
    assert a.http.get(url + "/video", headers=a.headers).content == clip
    assert a.http.get(url + "/video", headers={"Authorization": "Bearer member"}).status_code == 403
    arm(monkeypatch, a, draft, "settlement")
    bill = {k: v for k, v in args.items() if k not in {"client", "media_session"}}
    bill.update(read_keys=("offline-billing", "offline-requests"), pin=details["settlement_evidence"],
                not_after=datetime.fromisoformat(os.environ[hosted.PREFIX + "NOT_AFTER"]))
    bill["source"] = source_for(args, wire.rid, [])
    bill["source"].require_success = True
    with pytest.raises(OneClipHeld):
        settle_one_clip(**bill)
    assert load(a.jobs, "global:fal")["spentCents"] == 0
    bill["source"] = source_for(args, wire.rid, [event(wire.rid, quantity=duration)])
    bill["source"].require_success = True
    with pytest.raises(OneClipHeld):
        settle_one_clip(**{**bill, "not_after": bill["not_after"] + timedelta(minutes=1)})
    assert load(a.jobs, "global:fal")["spentCents"] == 0
    assert settle_one_clip(**bill)["status"] == "completed"
    assert load(a.jobs, "global:fal")["spentCents"] == cents
    assert load(a.jobs, duration_key(a.pid))["usedSeconds"] == duration
    assert len([call for call in wire.calls if call[0] == "POST"]) == 1


@pytest.mark.parametrize(("suffix", "bad"), [
    ("JOB_ID", "00000000-0000-0000-0000-000000000099"),
    ("PROMPT_SHA256", "2" * 64), ("APPROVED_CENTS", "100"),
    ("APPROVED_DURATION_SECONDS", "10"), ("APPROVED_DURATION_SECONDS", ""),
    ("NOT_AFTER", "2000-01-01T00:00:00Z")])
def test_hosted_permit_drift_cannot_reserve(hosted_app, monkeypatch, suffix, bad):
    a = hosted_app
    draft, url = confirmed(a)
    arm(monkeypatch, a, draft, "api")
    monkeypatch.setenv(hosted.PREFIX + suffix, bad)
    assert a.http.post(url + "/queue", headers=a.headers).status_code == 403
    assert (PARTITION, "reservation:" + draft["job_id"]) not in a.jobs.rows


def test_hosted_lost_provider_response_does_not_resubmit(hosted_app, clip, monkeypatch):
    a = hosted_app
    draft, url = confirmed(a)
    arm(monkeypatch, a, draft, "api")
    assert a.http.post(url + "/queue", headers=a.headers).status_code == 200
    args, wire = worker(a, draft, clip, monkeypatch)
    arm(monkeypatch, a, draft, "worker")
    wire.lost = True
    for _ in range(2):
        with pytest.raises(OneClipHeld):
            process_one_clip_job(**args)
    assert [call[0] for call in wire.calls] == ["POST"]
    assert a.container.writes == 0

def test_missing_explicit_intake_open_flag_cannot_authorize(hosted_app, monkeypatch):
    a = hosted_app
    draft, url = confirmed(a)
    arm(monkeypatch, a, draft, "api")
    monkeypatch.delenv("STUDIO_INTAKE_PAUSED")
    assert a.http.post(url + "/queue", headers=a.headers).status_code == 403
    assert load(a.jobs, "global:fal")["reservedCents"] == 0


def test_membership_revoked_during_fence_holds_without_send(hosted_app, clip, monkeypatch):
    import fal_one_clip

    a = hosted_app
    draft, url = confirmed(a)
    arm(monkeypatch, a, draft, "api")
    assert a.http.post(url + "/queue", headers=a.headers).status_code == 200
    args, wire = worker(a, draft, clip, monkeypatch)
    arm(monkeypatch, a, draft, "worker")
    fence = fal_one_clip.fence_reservation_for_submit

    def fence_then_revoke(*args, **kwargs):
        result = fence(*args, **kwargs)
        a.jobs.rows[f"project-members:{a.pid}", f"member:{a.owner}"]["role"] = "member"
        return result

    monkeypatch.setattr(fal_one_clip, "fence_reservation_for_submit", fence_then_revoke)
    with pytest.raises(OneClipHeld):
        process_one_clip_job(**args)
    assert wire.calls == []

def test_cutoff_crossed_during_final_reservation_read_never_posts(hosted_app, clip, monkeypatch):
    import fal_one_clip

    a = hosted_app
    draft, url = confirmed(a)
    arm(monkeypatch, a, draft, "api")
    assert a.http.post(url + "/queue", headers=a.headers).status_code == 200
    args, wire = worker(a, draft, clip, monkeypatch)
    arm(monkeypatch, a, draft, "worker")
    real_fence = fal_one_clip.fence_reservation_for_submit
    real_read = fal_one_clip.reservation_covers_profile
    fenced = False

    def fence(*args, **kwargs):
        nonlocal fenced
        result = real_fence(*args, **kwargs)
        fenced = True
        return result

    def fetch_and_expire(*args, **kwargs):
        result = real_read(*args, **kwargs)
        if fenced:
            monkeypatch.setenv("STUDIO_HOSTED_FAL_NOT_AFTER", "2000-01-01T00:00:00Z")
        return result

    monkeypatch.setattr(fal_one_clip, "fence_reservation_for_submit", fence)
    monkeypatch.setattr(fal_one_clip, "reservation_covers_profile", fetch_and_expire)
    with pytest.raises(OneClipHeld):
        process_one_clip_job(**args)
    assert fenced and wire.calls == []


def test_legacy_job_owner_field_requires_explicit_hosted_scope(hosted_app, monkeypatch):
    from project_video_routes import response_job

    a = hosted_app
    # An authorized older job may be displayed in the hosted Studio, but its
    # legacy response shape must not change on the original interface.
    row = {"RowKey": str(uuid4()), "projectId": a.pid, "createdBy": a.owner,
           "status": "failed", "prompt": "Synthetic fixture",
           "createdAt": "2026-12-01T00:00:00Z", "errorType": "private-diagnostic"}
    baseline = {"job_id": row["RowKey"], "status": "failed", "prompt": row["prompt"],
                "created_at": row["createdAt"], "error_type": "RenderFailed"}
    assert response_job(row) == {**baseline, "owner_id": a.owner}
    assert response_job({**row, "projectId": str(uuid4())}) == baseline
    assert response_job({**row, "createdBy": str(uuid4())}) == baseline
    monkeypatch.setenv("STUDIO_HOSTED_FAL_ENABLED", "false")
    assert response_job(row) == {**baseline, "owner_id": a.owner}
    monkeypatch.setenv("STUDIO_HOSTED_FAL_READS", "false")
    assert response_job(row) == baseline


def test_longer_clip_cannot_inherit_an_old_or_mismatched_permit(hosted_app, monkeypatch):
    a = hosted_app
    draft, url = confirmed(a, 10)
    arm(monkeypatch, a, draft, "api")
    monkeypatch.delenv(hosted.PREFIX + "APPROVED_DURATION_SECONDS")
    assert a.http.post(url + "/queue", headers=a.headers).status_code == 403
    monkeypatch.setenv(hosted.PREFIX + "APPROVED_CENTS", "50")
    assert a.http.post(url + "/queue", headers=a.headers).status_code == 403
    monkeypatch.setenv(hosted.PREFIX + "APPROVED_DURATION_SECONDS", "15")
    monkeypatch.setenv(hosted.PREFIX + "APPROVED_CENTS", "150")
    assert a.http.post(url + "/queue", headers=a.headers).status_code == 403
    assert (PARTITION, "reservation:" + draft["job_id"]) not in a.jobs.rows


def test_hosted_options_are_opt_in_scoped_and_keep_legacy_limits_shape(hosted_app, monkeypatch):
    a = hosted_app
    import studio_project_limits

    monkeypatch.setattr(studio_project_limits, "get_jobs_table_client", lambda: a.jobs)
    root = a.url.removesuffix("/jobs")
    before = a.jobs.updates
    legacy = a.http.get(root + "/limits", headers=a.headers).json()
    assert legacy["paid_path_enabled"] is True and "paid_clip_options" not in legacy
    response = a.http.get(root + "/paid-limits", headers=a.headers)
    options = [{"duration_s": s, "estimated_cents": s * 10} for s in (5, 10, 15)
               if s <= legacy["remaining_duration_s"] and s * 10 <= legacy["available_cents"]]
    assert response.status_code == 200 and response.json() == {**legacy, "paid_clip_options": options}
    assert response.headers["cache-control"] == "private, no-store"
    for key, bad in (("STUDIO_HOSTED_FAL_ENABLED", "false"), ("STUDIO_INTAKE_PAUSED", "true")):
        with monkeypatch.context() as patch:
            patch.setenv(key, bad)
            assert a.http.get(root + "/paid-limits", headers=a.headers).json() == {
                **legacy, "paid_path_enabled": False, "paid_clip_options": []}
    assert a.http.get(root + "/paid-limits", headers={"Authorization": "Bearer member"}).status_code == 403
    assert a.jobs.updates == before


@pytest.mark.parametrize(("capacity", "amount"), [("duration", 9), ("project", 99), ("global", 99)])
def test_exact_permit_does_not_override_project_or_overall_capacity(hosted_app, monkeypatch, capacity, amount):
    a = hosted_app
    draft, url = confirmed(a, 10)
    arm(monkeypatch, a, draft, "api")
    if capacity == "duration":
        a.jobs.rows[PARTITION, duration_key(a.pid)]["ceilingSeconds"] = amount
    else:
        key = "global:fal" if capacity == "global" else f"project:{a.pid}"
        a.jobs.rows[PARTITION, key]["ceilingCents"] = amount
        a.jobs.rows[PARTITION, duration_key(a.pid)]["ceilingSeconds"] = 30
    response = a.http.post(url + "/queue", headers=a.headers)
    assert response.status_code in (403, 409)
    assert (PARTITION, "reservation:" + draft["job_id"]) not in a.jobs.rows
    assert load(a.jobs, "global:fal")["reservedCents"] == 0
    assert load(a.jobs, duration_key(a.pid))["reservedSeconds"] == 0
