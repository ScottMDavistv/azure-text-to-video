"""R168 offline. No Azure, credentials, or paid requests."""
import json
import os
from pathlib import Path
from uuid import UUID

from azure.core.exceptions import ResourceNotFoundError
from fastapi.testclient import TestClient
import pytest

import job_timeline as timeline
from lifecycle_fixtures import context as synthetic_context, MP4
from main import app
from one_clip_fixtures import context as paid_context
from project_access import Actor
from project_models import ProjectRole
import project_video_routes as routes
from unittest.mock import MagicMock
from fal_one_clip import OneClipHeld, process_one_clip
from worker import process_attempted_synthetic_job

PROJECT, ACTOR, REQUEST = (str(UUID(int=n)) for n in (21, 22, 23))
BASE = f"/projects/{PROJECT}/jobs"
SENTINEL = "fixture-secret https://not-a-real-service.invalid/signed?sig=fixture"
KEYS = {"event", "event_id", "service", "stage", "outcome", "job_id", "request_id",
        "attempt_id", "provider_request_id", "utc", "reason", "elapsed_ms"}


@pytest.fixture
def events(monkeypatch):
    captured = []
    monkeypatch.setenv(timeline.FLAG, "stderr")
    monkeypatch.setenv("ENABLE_AUTHENTICATED_VIDEO_JOBS", "true")
    monkeypatch.setenv("ENABLE_PROJECT_ROUTES", "true")
    monkeypatch.setenv("VIDEO_RENDER_PROVIDER", "disabled")
    monkeypatch.setenv("VIDEO_PROVIDER", "disabled")
    monkeypatch.setenv("ENABLE_PAID_FAL_WORKER", "false")

    class Sink:
        def __init__(self, *, contained):
            pass

        def __call__(self, data):
            captured.append(json.loads(data))

        def close(self):
            pass

    monkeypatch.setattr(timeline, "_Pipe", Sink)
    return captured


def labels(events):
    return [(e["stage"], e["outcome"]) for e in events]


def test_obs01_real_api_intake_assigns_job_and_links_request(monkeypatch, events):
    table = MagicMock()
    table.get_entity.side_effect = ResourceNotFoundError(SENTINEL)
    monkeypatch.setattr(routes, "get_jobs_table_client", lambda: table)
    monkeypatch.setattr(routes, "verify_project_token", lambda *_: Actor(ACTOR, True))
    monkeypatch.setattr(routes, "require_project_role", lambda *_: ProjectRole.OWNER)
    with TestClient(app) as client:
        response = client.post(BASE, json={"prompt": SENTINEL},
                               headers={"Authorization": "Bearer fixture", "X-Video-Trace-Id": REQUEST})
    assert response.status_code == 201
    assert labels(events) == [("intake", "received"), ("intake", "accepted")]
    assert {e["request_id"] for e in events} == {REQUEST}
    assert events[0]["job_id"] is None and events[1]["job_id"] == response.json()["job_id"]
    assert all(set(e) == KEYS for e in events)
    assert len({e["event_id"] for e in events}) == 2
    assert SENTINEL not in str(events)


@pytest.mark.parametrize(("closed", "expected", "reason"), [
    (False, 422, "validation"),
    (True, 503, "intake_paused"),
])
def test_obs02_failures_before_a_job_are_queryable(monkeypatch, events, closed, expected, reason):
    if closed:
        monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    with TestClient(app) as client:
        response = client.post(BASE, json={"untrusted": SENTINEL},
                               headers={"X-Video-Trace-Id": SENTINEL})
    assert response.status_code == expected
    assert labels(events) == [("intake", "received"), ("intake", "rejected")]
    assert all(e["job_id"] is None and e["request_id"] != SENTINEL for e in events)
    assert events[-1]["reason"] == reason and SENTINEL not in str(events)


@pytest.mark.parametrize("mode", ["done", "lost_artifact_ack", "render_failed"])
def test_actual_synthetic_steps_distinguish_verified_from_held(events, mode):
    table, job, container, store = synthetic_context()
    if mode == "lost_artifact_ack":
        container.lose_upload = True

    def render(_):
        if mode == "render_failed":
            raise RuntimeError(SENTINEL)
        return MP4

    with timeline.worker_channel(contained=False) as channel, timeline.worker_attempt(channel, "synthetic", job):
        if mode == "done":
            assert process_attempted_synthetic_job(job, render, table=table, store=store)["status"] == "completed"
        else:
            with pytest.raises(Exception):
                process_attempted_synthetic_job(job, render, table=table, store=store)
    expected = [("worker", "ready"), ("provider", "skipped"), ("settlement", "skipped")]
    if mode == "done":
        expected += [("artifact", "verified"), ("job", "completed")]
    if mode == "render_failed":
        expected += [("job", "failed")]
    assert labels(events) == expected and {e["job_id"] for e in events} == {job}
    assert len({e["attempt_id"] for e in events}) == 1 and SENTINEL not in str(events)


@pytest.mark.parametrize("lose_write", [False, True])
def test_obs03_only_durable_fal_readback_is_accepted(monkeypatch, events, lose_write):
    args, wire = paid_context(monkeypatch)
    table = args["submission_table"]
    update = table.update_entity
    if lose_write:
        def broken(**kw):
            if kw["entity"]["state"] == "submitted":
                raise RuntimeError(SENTINEL)
            return update(**kw)

        monkeypatch.setattr(table, "update_entity", broken)
    with timeline.worker_channel() as channel, timeline.worker_attempt(channel, "render", args["job_id"]):
        if lose_write:
            for _ in range(2):
                with pytest.raises(OneClipHeld):
                    process_one_clip(**args)
        else:
            for _ in range(2):
                process_one_clip(**args)

    expected = [("provider", "requested")]
    if not lose_write:
        expected += [("provider", "accepted"), ("provider", "completed")]
    assert labels(events) == expected
    assert sum(call[0] == "POST" for call in wire.calls) == 1
    assert SENTINEL not in str(events)


@pytest.mark.parametrize("status", ["settled", "outcome_unconfirmed", "not_ready"])
def test_settlement_reports_only_matching_terminal_outcome(monkeypatch, events, status):
    import studio_settlement_worker as settlement

    monkeypatch.setattr(settlement, "_execute", lambda *a, **kw: status)
    with timeline.worker_channel() as channel:
        token = settlement._SETTLEMENT_CHANNEL.set(channel)
        try:
            assert settlement.execute(REQUEST, PROJECT, ACTOR, None) == status
        finally:
            settlement._SETTLEMENT_CHANNEL.reset(token)
    assert labels(events) == [
        ("settlement", "started"),
        *({"settled": [("settlement", "settled"), ("job", "completed")],
           "outcome_unconfirmed": [("settlement", "unknown")],
           "not_ready": [("settlement", "held")]}[status]),
    ]


def test_failed_sink_never_propagates_or_smuggles_fields():
    def sink(data):
        assert SENTINEL not in data.decode()
        raise BlockingIOError("sink exhausted")

    with timeline.worker_attempt(sink, "render", REQUEST):
        timeline.mark("provider", "accepted", provider_request_id=SENTINEL)
        timeline.mark("provider", "accepted", reason=SENTINEL)
    assert timeline._ACTIVE.get() is None


def test_contained_sink_disarms_without_writing_when_fds_are_not_contained(monkeypatch):
    read, write = os.pipe()
    monkeypatch.setattr(timeline.console, "_open_stderr", lambda: write)
    monkeypatch.setattr(timeline.console, "_separated", lambda fd: True)
    monkeypatch.setattr(timeline.console, "_contained", lambda: False)
    p = timeline._Pipe(contained=True)
    try:
        p(b"do not write\n")
        assert p.fd is None and os.read(read, 128) == b""
    finally:
        p.close()
        os.close(read)


def test_opt_in_is_off_across_all_templates_and_requires_verified_export():
    infra = Path(__file__).resolve().parents[2] / "infra"
    for name in ("v44-hosted-fal-job", "v44-hosted-studio-api",
                 "v44-hosted-studio-gateway", "synthetic-worker-job"):
        text = (infra / (name + ".bicep")).read_text()
        assert "param r168JobTimelineEnabled bool = false" in text
        assert "name: 'STUDIO_JOB_TIMELINE', value: 'stderr'" in text
    route = (infra / "v46-job-timeline-monitor.bicep").read_text()
    assert "param ingestionTransformsVerified bool = false" in route
    assert "if (accepted)" in route and "destination == 'azure-monitor'" in route
    setting = (infra / "v46-job-timeline-setting.bicep").read_text()
    assert "if (enabled)" in setting and "logAnalyticsDestinationType: 'Dedicated'" in setting


def test_headers_alone_never_prove_video_delivery(events):
    import asyncio

    async def broken_delivery(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"fixture", "more_body": True})
        raise RuntimeError(SENTINEL)

    async def send(message):
        pass

    wrapped = timeline.JobTimelineMiddleware(broken_delivery)
    with pytest.raises(RuntimeError):
        asyncio.run(wrapped({"type": "http", "method": "GET",
                             "path": f"{BASE}/{REQUEST}/video", "headers": []}, None, send))
    assert labels(events) == [("delivery", "received"), ("delivery", "unknown")]
    assert events[-1]["reason"] == "stream_incomplete" and SENTINEL not in str(events)


def test_ingestion_transform_uses_azure_dialect_and_keeps_strict_utc():
    # Local guard on the Azure-verified source; this does not execute KQL.
    infra = Path(__file__).resolve().parents[2] / "infra"
    console = (infra / "v46-job-timeline-console-transform.kql").read_text()
    system = (infra / "v46-job-timeline-system-transform.kql").read_text()
    for text in (console, system):
        assert not any(op in text for op in ("bag_pack(", "dynamic(", "coalesce(", " between ", "iff("))
    normalize = (
        'iif(gettype(d.utc) == "datetime" and strlen(utc) == 28 and '
        'substring(utc, 26, 2) == "0Z", strcat(substring(utc, 0, 26), "Z"), utc)'
    )
    assert console.index(normalize) < console.index("| where utc matches regex")
    assert "[0-9]{1,6}" in console and "isnotnull(todatetime(utc))" in console
    assert console.count('parse_json("null")') == 2
    assert 'Stream == "stderr"' in console and '| extend Log = iif(' in console
    assert 'Reason = iif(' in system and '| extend Log = ""' in system


def test_platform_timeline_requires_exact_arm_replica_or_reports_unavailable():
    # Offline guard on the real operator query, not a KQL execution.
    infra = Path(__file__).resolve().parents[2] / "infra"
    query = (infra / "v46-job-timeline-query.kql").read_text()
    assert 'let verifiedAzureJobName = "";' in query
    assert 'let verifiedReplicaName = "";' in query
    assert (
        "let canBindPlatform = hasVerifiedStart and isnotempty(verifiedAzureJobName) "
        "and isnotempty(verifiedReplicaName);" in query
    )
    platform = query.split("let systemEvents = materialize(", 1)[1].split("let platformGap", 1)[0]
    assert "| where canBindPlatform" in platform
    assert "_ResourceId =~ approvedEnvironment" in platform
    assert 'JobName == verifiedAzureJobName and ReplicaName == verifiedReplicaName' in platform
    assert "TimeGenerated >= azureAcceptedUtc" in platform
    assert "JobName == verifiedExecution" not in query and "startswith" not in platform
    assert "| where isnotnull(JobId) and not(hasMatchingPlatform)" in query
    assert 'Stage="platform", Outcome="unavailable"' in query
    assert '"no_exact_platform_rows", "missing_verified_binding"' in query
    assert "union appEvents, armAccepted, systemEvents, platformGap" in query
