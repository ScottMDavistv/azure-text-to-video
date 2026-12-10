"""Offline LV-12 wiring rehearsal. Real HTTP handlers and media; no Azure or Fal."""

from contextlib import nullcontext
from dataclasses import replace
from hashlib import sha256
import os
from pathlib import Path
import shutil
import socket

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from finance_controls import scope_key
from long_video_export_routes import build_export_router
from long_video_publication_proof import CompletedShot, bind_assembly
from long_video_publisher import PublicationHeld
from long_video_reservations import exact_reserved_snapshot
from paid_admission import duration_key
from project_access import Actor
from project_models import Project, ProjectRole
import long_video_replay as replay
import long_video_routes as routes
from test_long_video_assembly import local, staged
from test_long_video_publisher import TARGET, Blob, Container, Table, assert_publication_verified_once, full_hash, put
from test_long_video_quote import BRIEF, OTHER_OWNER, OWNER, PROJECT, PROMPT, plan
from test_long_video_replay import restore
from test_long_video_reservations import FakeTable, URL


OWNER_HEADERS = {"Authorization": "Bearer fixture-owner"}
OTHER_HEADERS = {"Authorization": "Bearer fixture-other"}


def _never_network(*_args, **_kw):
    pytest.fail("The local wiring rehearsal must never open a network connection")


@pytest.fixture
def harness(monkeypatch, tmp_path):
    monkeypatch.setattr(socket.socket, "connect", _never_network)
    monkeypatch.setattr(socket.socket, "connect_ex", _never_network)
    monkeypatch.setattr(socket, "create_connection", _never_network)
    for name, value in {
        "ENABLE_V50_LONG_VIDEO_QUOTES": "true",
        "ENABLE_V50_LONG_VIDEO_RESERVATIONS": "true",
        "ENABLE_V50_LONG_VIDEO_EXPORT": "true",
        "STUDIO_INTAKE_PAUSED": "false",
        "V50_LONG_VIDEO_MAX_TOTAL_SECONDS": "60",
        "V50_LONG_VIDEO_MAX_SHOTS": "6",
        "V50_LONG_VIDEO_MAX_CONCURRENCY": "1",
        "V50_LONG_VIDEO_MAX_CENTS": "600",
    }.items():
        monkeypatch.setenv(name, value)

    storage = {"finance": FakeTable(), "published": {}}
    publication_table, container = Table(), Container(Blob(tmp_path / "private-export.mp4"))
    # Use local fake transport only. Conditional options and no-retry have a
    # separate real Azure SDK offline transport suite.
    monkeypatch.setattr("long_video_publisher._send", lambda end, call: call(retry_total=0))
    monkeypatch.setattr("long_video_publisher._send_blob", lambda end, call: call(retry_total=0))
    monkeypatch.setattr(routes, "_reservation_table", lambda: nullcontext(storage["finance"]))

    def actor(table, authorization):
        if authorization in (OWNER_HEADERS["Authorization"], OTHER_HEADERS["Authorization"]):
            uid = OWNER if authorization == OWNER_HEADERS["Authorization"] else OTHER_OWNER
            return Actor(uid, True)
        raise HTTPException(401)

    monkeypatch.setattr(routes, "verified_actor", actor)
    monkeypatch.setattr(routes, "get_project",
                        lambda _table, pid: Project(PROJECT, "fixture", OWNER) if pid == PROJECT else None)
    monkeypatch.setattr(routes, "get_membership_role",
                        lambda _table, pid, uid: ProjectRole.OWNER if (pid, uid) == (PROJECT, OWNER) else None)
    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(build_export_router(
        open_table=lambda: nullcontext(publication_table), open_container=lambda: nullcontext(container),
        load_candidate=lambda _table, pid, uid, qid: storage["published"].get((pid, uid, qid)),
        target=TARGET, max_bytes=30_000_000,
    ))
    with TestClient(app) as client:
        yield client, storage, publication_table, container


def _approve(client, storage):
    mint = client.post(URL, json=plan(), headers=OWNER_HEADERS)
    assert mint.status_code == 201, mint.text
    promised = mint.json()
    qid, digest = promised["quote_id"], promised["quote_digest"]
    q_url = f"{URL}/{qid}"
    assert client.get(q_url + "/export", headers=OWNER_HEADERS).status_code == 404
    assert not storage["finance"].calls

    approved = client.post(q_url + "/approve", json={"quote_digest": digest}, headers=OWNER_HEADERS)
    assert approved.status_code == 200, approved.text
    checked = client.get(q_url, headers=OWNER_HEADERS)
    assert checked.status_code == 200 and checked.json() == approved.json()
    assert checked.json()["reserved_cents"] == 600
    assert checked.json()["submission_authorized"] is False
    assert all(response.headers["cache-control"] == "private, no-store" and
               PROMPT not in response.text and BRIEF not in response.text
               for response in (mint, approved, checked))
    finance = storage["finance"]
    assert finance.records[scope_key()]["reservedCents"] == 600
    assert finance.records[scope_key(PROJECT)]["reservedCents"] == 600
    assert finance.records[duration_key(PROJECT)]["reservedSeconds"] == 60
    return q_url, exact_reserved_snapshot(finance, project=PROJECT, owner=OWNER, quote_id=qid)


def test_lv12_authenticated_quote_to_private_60s_export(harness, tmp_path):
    fixtures = os.getenv("LV05_FIXTURES")
    if not fixtures or not all(shutil.which(t, path="/usr/bin") for t in ("ffmpeg", "ffprobe")):
        pytest.skip("Requires six independent offline LV05 fixtures and local FFmpeg")
    client, storage, publication_table, container = harness
    q_url, quote = _approve(client, storage)
    provider = replay.SyntheticProvider()  # type-checked by replay; no real provider adapter
    replay.create_rehearsal(storage["finance"], quote)
    shot_inputs, accepted = [], []
    for position in range(1, 7):
        s = staged(quote, position, Path(fixtures) / f"fixture-{position:02d}.mp4")
        shot_inputs.append(s)
        assert replay.advance(storage["finance"], quote, provider, reauthorize=lambda: None)["state"] == "running"
        request = next(reversed(provider.observations))
        accepted.append(request)
        storage["finance"] = restore(storage["finance"], tmp_path / "loopback-replay.json")
        assert replay.advance(storage["finance"], quote, provider, reauthorize=lambda: None)["completed_shots"] == position - 1
        assert provider.lookups[-1] == request and len(provider.submissions) == position
        provider.finish(request)
        # Test-fixture adapter attaches the actual local source hash to that
        # exact synthetic observation. This does not prove real provider provenance.
        provider.observations[request] = replace(provider.observations[request], artifact_sha256=s.sha256)
        assert replay.advance(storage["finance"], quote, provider, reauthorize=lambda: None)["completed_shots"] == position
        storage["finance"] = restore(storage["finance"], tmp_path / "loopback-replay.json")

    assert replay.status(storage["finance"], quote) == {
        "state": "completed", "completed_shots": 6, "automatic_retry_allowed": False,
    }
    _, cancelled, finished = replay._validate_row(storage["finance"], quote)
    assert not cancelled
    assert [item["request"] for item in finished] == accepted
    assert [item["attempt"] for item in finished] == provider.submissions
    assert len(set(accepted)) == len(set(provider.submissions)) == 6
    assert len(provider.lookups) == 12
    base = f"long-videos/{quote.project_id}/{quote.quote_id}"
    source_records = []
    for s, item in zip(shot_inputs, finished, strict=True):
        replay._prove_binding(storage["finance"], quote, item)
        assert (item["position"], item["artifact_sha256"]) == (s.position, s.sha256)
        attempt = item["attempt"]
        source_records.append(CompletedShot(
            quote.quote_id, quote.quote_digest, PROJECT, OWNER, s.position, attempt,
            "completed", f"{base}/shots/{s.position:03d}/{attempt}.mp4",
            f'"offline-fixture-{s.position}"', s.size_bytes, item["artifact_sha256"],
        ))
    def owner(pid, uid):
        return (pid, uid) == (PROJECT, OWNER)

    with local(quote, tuple(shot_inputs), timeout_s=135) as assembly:
        assert assembly.duration_s == 60
        candidate = bind_assembly(quote, tuple(provider.submissions), tuple(source_records), assembly,
                                  max_input_bytes=25_000_000, max_output_bytes=30_000_000)
        result = put(publication_table, container, candidate, assembly, active_owner=owner)
        assert result.sha256 == full_hash(assembly.path)
        with pytest.raises(PublicationHeld, match="publication_already_claimed"):
            put(publication_table, container, candidate, assembly, active_owner=owner)
        storage["published"][(PROJECT, OWNER, quote.quote_id)] = candidate

    denied = len(container.names)
    for headers, expected in (({}, 401), (OTHER_HEADERS, 403)):
        no_media = client.get(q_url + "/export", headers=headers)
        assert no_media.status_code == expected and no_media.headers["content-type"].startswith("application/json")
    assert len(container.names) == denied

    exported = client.get(q_url + "/export", headers=OWNER_HEADERS)
    assert exported.status_code == 200 and exported.headers["content-type"] == "video/mp4"
    assert exported.headers["cache-control"] == "private, no-store"
    assert sha256(exported.content).hexdigest() == result.sha256
    span = client.get(q_url + "/export", headers={**OWNER_HEADERS, "Range": "bytes=3-14"})
    assert span.status_code == 206 and span.content == exported.content[3:15]
    assert span.headers["content-range"] == f"bytes 3-14/{len(exported.content)}"
    assert len(exported.content) == result.size_bytes
    assert_publication_verified_once(publication_table, container, result)
    assert client.post(q_url + "/submit", headers=OWNER_HEADERS).status_code == 404


def test_lv12_a_missing_acceptance_never_leads_to_an_export(harness, tmp_path):
    client, storage, publication_table, container = harness
    q_url, quote = _approve(client, storage)
    provider = replay.SyntheticProvider()
    replay.create_rehearsal(storage["finance"], quote)

    class SimulatedLostReply(RuntimeError):
        pass

    def lose():
        raise SimulatedLostReply

    with pytest.raises(SimulatedLostReply):
        replay.advance(storage["finance"], quote, provider, reauthorize=lambda: None, after_submit=lose)
    storage["finance"] = restore(storage["finance"], tmp_path / "unknown-reply.json")
    for _ in range(2):
        result = replay.advance(storage["finance"], quote, provider, reauthorize=lambda: None)
        assert result == {"state": "held_unknown", "completed_shots": 0, "automatic_retry_allowed": False}
    assert len(provider.submissions) == 1 and provider.lookups == []
    assert client.get(q_url + "/export", headers=OWNER_HEADERS).status_code == 404
    assert (publication_table.created, publication_table.replaced, container.blob.commits) == (0, 0, 0)
    assert storage["finance"].records[scope_key()]["reservedCents"] == 600
