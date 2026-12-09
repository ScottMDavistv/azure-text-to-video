import json
from uuid import UUID

from studio_durable_gateway import app, timeline
from test_durable_owner_gateway import (
    MODE, ROOT, OP, CREATE, RecordingUpstream, gateway, job, response, send_to_gateway,
)
from test_owner_gateway import JOB


def test_gate_logs_accept_and_rejection_without_prompt_or_unverified_job(monkeypatch):
    captured = []
    monkeypatch.setattr(timeline, "_write", lambda data: captured.append(json.loads(data)))
    upstream = RecordingUpstream(response(201, job("draft")))
    service, _ = gateway(upstream, {**MODE, "STUDIO_JOB_TIMELINE": "stderr"})
    assert send_to_gateway(service, "POST", ROOT, CREATE, token=False)[0] == 401
    assert send_to_gateway(service, "POST", ROOT, CREATE)[0] == 201
    assert [(r["outcome"], r["job_id"]) for r in captured] == [
        ("received", None), ("rejected", None), ("received", None), ("accepted", JOB),
    ]
    assert captured[0]["request_id"] == captured[1]["request_id"] != captured[2]["request_id"]
    assert captured[2]["request_id"] == captured[3]["request_id"]
    assert OP not in str(captured) and CREATE["prompt"] not in str(captured)
    assert len(upstream.requests) == 1


def test_failed_gateway_logging_does_not_change_receipt_or_duplicate_access(monkeypatch):
    def block(data):
        raise BlockingIOError("fixture")

    monkeypatch.setattr(timeline, "_write", block)
    upstream = RecordingUpstream(response(201, job("draft")))
    service, _ = gateway(upstream, {**MODE, "STUDIO_JOB_TIMELINE": "stderr"})
    assert send_to_gateway(service, "POST", ROOT, CREATE) == (201, job("draft"))
    assert len(upstream.requests) == 1


def test_internal_header_uses_only_server_generated_trace():
    requests = []

    class Connection:
        def request(self, *args, **kwargs):
            requests.append(kwargs["headers"])

        def getresponse(self):
            class R:
                status = 201

                def getheaders(self):
                    return []

                def read(self):
                    return b""

            return R()

        def close(self):
            pass

    upstream = app.DurableUpstream(Connection)
    context = timeline.begin()
    token = timeline.TRACE.set(context)
    try:
        upstream.mutate("POST", ROOT, "fixture", b"{}").close()
    finally:
        timeline.TRACE.reset(token)
    assert requests[0]["X-Video-Trace-Id"] == str(UUID(context["request"]))
    assert requests[0]["X-Video-Trace-Id"] != OP
