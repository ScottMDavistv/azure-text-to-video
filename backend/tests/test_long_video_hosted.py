"""Release 5.0.1 hosted acceptance (offline). Shipped entry points, local stand-ins.

* API: the real `main.app` (reloaded with the export flag on), not a test app.
  Only the identity verifier and the storage handle are replaced.
* Worker, settlement and assembly: the real `long_video_worker.run` role loop
  and role_config gates; only `ports` (local Table/Blob) are injected.
* Provider: the synthetic provider behind the synthetic egress fence. Fal's
  client is booby-trapped and every socket connect fails the test.
"""

from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import importlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tracemalloc
from uuid import UUID

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

import long_video_attempt_journal as journal
import long_video_cancel as cancellation
import long_video_hosted as hosted
import long_video_providers as providers
import long_video_routes as routes
import long_video_settlement as settlement
import long_video_worker as worker
from finance_controls import scope_key
from hosted_lv_fakes import MemContainer, MemTable
from paid_admission import duration_key
from project_access import Actor

BACKEND = Path(__file__).resolve().parents[1]
PROJECT, OWNER, OTHER = (str(UUID(int=0x5010 + i)) for i in range(3))
ACCOUNT, CONTAINER = "lvfixture501", "long-video-private"
TARGET = f"https://{ACCOUNT}.blob.core.windows.net/{CONTAINER}"
OWNER_H, OTHER_H = {"Authorization": "Bearer fixture-owner"}, {"Authorization": "Bearer fixture-other"}
PROMPT, BRIEF = "Private synthetic scene number", "Private shared synthetic brief"
PALETTE = ("2354aa", "a53430", "11805c", "6d3690", "924617", "1d667a")
API_ENV = {
    "ENABLE_V50_LONG_VIDEO_QUOTES": "true", "ENABLE_V50_LONG_VIDEO_RESERVATIONS": "true",
    "STUDIO_INTAKE_PAUSED": "false", "V50_LONG_VIDEO_MAX_TOTAL_SECONDS": "60",
    "V50_LONG_VIDEO_MAX_SHOTS": "6", "V50_LONG_VIDEO_MAX_CONCURRENCY": "1",
    "V50_LONG_VIDEO_MAX_CENTS": "600",
}
NEEDS_FFMPEG = pytest.mark.skipif(not all(shutil.which(t, path="/usr/bin") for t in ("ffmpeg", "ffprobe")),
                                  reason="requires /usr/bin/ffmpeg and ffprobe")


def plan(count=6):
    return {"shared_brief": BRIEF, "shots": [{"duration_s": 10, "prompt": f"{PROMPT} {i}"} for i in range(count)]}


def seeded_table(cents=600, seconds=60):
    t = MemTable()
    fin = "render-finance-v1"
    for key in (scope_key(PROJECT), scope_key()):
        t.rows[(fin, key)] = {"PartitionKey": fin, "RowKey": key, "ceilingCents": cents,
                              "spentCents": 0, "reservedCents": 0, "currency": "USD"}
    d = duration_key(PROJECT)
    t.rows[(fin, d)] = {"PartitionKey": fin, "RowKey": d, "ceilingSeconds": seconds,
                        "usedSeconds": 0, "reservedSeconds": 0}
    t.rows[("projects", PROJECT)] = {"PartitionKey": "projects", "RowKey": PROJECT, "name": "fixture",
                                     "ownerId": OWNER, "status": "active"}
    t.rows[(f"project-members:{PROJECT}", f"member:{OWNER}")] = {
        "PartitionKey": f"project-members:{PROJECT}", "RowKey": f"member:{OWNER}", "role": "owner"}
    t.versions = {k: 1 for k in t.rows}
    return t


def money(t):
    p, g, d = t.finance(scope_key(PROJECT)), t.finance(scope_key()), t.finance(duration_key(PROJECT))
    assert (p["spentCents"], p["reservedCents"]) == (g["spentCents"], g["reservedCents"])
    return p["spentCents"], p["reservedCents"], d["usedSeconds"], d["reservedSeconds"]


class World:
    """Shared persisted state for the API process and the three role processes."""

    def __init__(self, tmp_path, monkeypatch):
        self.tmp, self.mp = tmp_path, monkeypatch
        self.jobs, self.sources = seeded_table(), MemTable()
        self.container = MemContainer(TARGET, tmp_path / "blob")
        self.client = None
        self.quote = None

    def role_env(self, role, **more):
        q = self.quote
        env = {**API_ENV, "V50_LONG_VIDEO_ROLE": role, hosted.ROLE_FLAGS[role]: "true",
               "AZURE_STORAGE_ACCOUNT": ACCOUNT, "AZURE_JOBS_TABLE": "VideoJobs",
               "V50_LONG_VIDEO_SOURCE_TABLE": "LongVideoSources", "V50_LONG_VIDEO_CONTAINER": CONTAINER,
               "AZURE_CLIENT_ID": str(UUID(int=0x9000 + hosted.ROLES.index(role) + 1)),
               "V50_LONG_VIDEO_PROJECT_ID": PROJECT, "V50_LONG_VIDEO_OWNER_ID": OWNER,
               "V50_LONG_VIDEO_QUOTE_ID": q["quote_id"], "V50_LONG_VIDEO_QUOTE_DIGEST": q["quote_digest"],
               "V50_LONG_VIDEO_EXPORT_MAX_BYTES": "60000000",
               "V50_LONG_VIDEO_ASSEMBLY_MAX_INPUT_BYTES": "60000000"}
        if role != "assembly":
            env["V50_LONG_VIDEO_PROVIDER"] = "synthetic"
        env.update(more)
        return env

    def run(self, role, provider=None, **env_more):
        ports = {"worker": (self.jobs, self.sources, self.container, None),
                 "settlement": (self.jobs, self.sources, None, None),
                 "assembly": (self.jobs, self.sources, self.container, self.container.guarded)}[role]
        if provider is not None:
            self.mp.setattr(providers, "build_worker_provider", lambda *a, **k: provider)
        import job_timeline
        with job_timeline.worker_channel() as channel:
            return worker.run(role, env=self.role_env(role, **env_more), ports=ports, budget_s=20,
                              poll_s=0, sleep=lambda _s: None, sink=channel)

    def restart(self):
        self.jobs = self.jobs.restore(self.jobs.snapshot())
        self.sources = self.sources.restore(self.sources.snapshot())

    def sends(self):
        return [v for k, v in self.sources.rows.items() if k[0] == hosted.SYNTHETIC_PARTITION]

    def export_url(self):
        return f"/projects/{PROJECT}/long-video/quotes/{self.quote['quote_id']}/export"


def never_checked(monkeypatch):
    """5.5: the table answers that no content check was ever used here. Without that answer nothing is shown."""
    from azure.core.exceptions import ResourceNotFoundError
    import film_version_routes

    class Empty:
        def get_entity(self, **_):
            raise ResourceNotFoundError("none")
    monkeypatch.setenv("STUDIO_VERSIONS_TABLE", "FilmVersions")
    monkeypatch.setattr(film_version_routes, "_versions_table", Empty)


@pytest.fixture
def world(monkeypatch, tmp_path):
    def no_network(*_a, **_k):
        pytest.fail("hosted offline acceptance must not open a network connection")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket.socket, "connect_ex", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    # The synthetic fence is process-wide and one-way in production; restore it here.
    monkeypatch.setattr(socket, "getaddrinfo", socket.getaddrinfo)
    monkeypatch.setitem(hosted._FENCE, "installed", False)
    monkeypatch.setitem(hosted._FENCE, "refused", 0)

    import fal_provider

    def fal_trap(*_a, **_k):
        pytest.fail("Fal client constructed in the synthetic acceptance path")
    monkeypatch.setattr(fal_provider.FalQueueClient, "__init__", fal_trap)
    for k in [k for k in os.environ if k.startswith(("ENABLE_V50", "V50_", "STUDIO_HOSTED_FAL", "FAL_"))]:
        monkeypatch.delenv(k)
    for k, v in {**API_ENV, "ENABLE_V50_LONG_VIDEO_EXPORT": "true", "AZURE_STORAGE_ACCOUNT": ACCOUNT,
                 "V50_LONG_VIDEO_CONTAINER": CONTAINER, "V50_LONG_VIDEO_EXPORT_MAX_BYTES": "300000000",
                 "AZURE_CLIENT_ID": str(UUID(int=0x9100))}.items():
        monkeypatch.setenv(k, v)
    w = World(tmp_path, monkeypatch)
    never_checked(monkeypatch)

    def actor(_table, authorization):
        return {OWNER_H["Authorization"]: Actor(OWNER, True),
                OTHER_H["Authorization"]: Actor(OTHER, True)}.get(authorization) or (_ for _ in ()).throw(
                    HTTPException(401))
    monkeypatch.setattr(routes, "verified_actor", actor)
    monkeypatch.setattr(routes, "_reservation_table", lambda: nullcontext(w.jobs))
    monkeypatch.setattr(routes, "get_jobs_table_client", lambda: w.jobs)   # preview's direct read
    monkeypatch.setattr(hosted, "open_export_container", lambda target, env=None: nullcontext(w.container))
    import main
    main = importlib.reload(main)  # Rebuild the shipped composition with the export flag on.
    with TestClient(main.app) as client:
        w.client = client
        yield w
    for k in ("ENABLE_V50_LONG_VIDEO_EXPORT",):
        monkeypatch.delenv(k, raising=False)
    importlib.reload(main)


def approve(w, body=None):
    url = f"/projects/{PROJECT}/long-video/quotes"
    mint = w.client.post(url, json=body or plan(), headers=OWNER_H)
    assert mint.status_code == 201, mint.text
    q = mint.json()
    ok = w.client.post(f"{url}/{q['quote_id']}/approve", json={"quote_digest": q["quote_digest"]}, headers=OWNER_H)
    assert ok.status_code == 200, ok.text
    for r in (mint, ok):
        assert PROMPT not in r.text and BRIEF not in r.text and r.json()["submission_authorized"] is False
    w.quote = q
    return q


def frames_in_order(path):
    rgb = subprocess.run(["/usr/bin/ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(path), "-map", "0:v",
                          "-vf", "crop=12:12:4:4,scale=1:1,format=rgb24", "-f", "rawvideo", "-"],
                         check=True, capture_output=True, timeout=300).stdout
    assert len(rgb) == 60 * 24 * 3
    pal = [bytes.fromhex(c) for c in PALETTE]
    for i in range(60 * 24):
        assert all(abs(a - b) < 14 for a, b in zip(rgb[i * 3:i * 3 + 3], pal[i // 240])), i


def tones_in_order(path):
    from array import array
    raw = subprocess.run(["/usr/bin/ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(path), "-map", "0:a",
                          "-ac", "1", "-ar", "48000", "-f", "s16le", "-"], check=True, capture_output=True,
                         timeout=300).stdout
    pcm = array("h")
    pcm.frombytes(raw)
    if sys.byteorder != "little":
        pcm.byteswap()
    for i, hz in enumerate((330, 440, None, 550, 660, 770)):
        for offset in (0.1, 4.9, 9.725):
            k = int((i * 10 + offset) * 48000)
            sample = pcm[k:k + 9600]
            if hz is None:
                assert max(map(abs, sample)) < 8
            else:
                assert abs(sum(a <= 0 < b for a, b in zip(sample, sample[1:])) * 5 - hz) <= 10


def probe(path):
    out = subprocess.run(["/usr/bin/ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json",
                          str(path)], check=True, capture_output=True, timeout=60).stdout
    return json.loads(out)


# --------------------------------------------------------------------------
# Default configuration and role isolation
# --------------------------------------------------------------------------

def test_default_configuration_refuses_every_role_and_write():
    for role in hosted.ROLES:
        with pytest.raises(hosted.HostedHeld, match="^long_video_disabled$"):
            hosted.role_config(role, {})
    assert hosted.export_settings({}) is None


@pytest.mark.parametrize("role", hosted.ROLES)
def test_cli_launch_commands_refuse_default_configuration(role):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ENABLE_V50", "V50_", "FAL_"))}
    for mode in ("--check", "--run"):
        done = subprocess.run([sys.executable, "long_video_worker.py", "--role", role, mode], cwd=BACKEND,
                              env=env, capture_output=True, text=True, timeout=60)
        assert done.returncode == 2
        assert json.loads(done.stdout) == {"reason": "long_video_disabled", "role": role, "state": "refused"}


def _base(role, **more):
    env = {**API_ENV, "V50_LONG_VIDEO_ROLE": role, hosted.ROLE_FLAGS[role]: "true",
           "AZURE_STORAGE_ACCOUNT": ACCOUNT, "AZURE_JOBS_TABLE": "VideoJobs",
           "V50_LONG_VIDEO_SOURCE_TABLE": "LongVideoSources", "V50_LONG_VIDEO_CONTAINER": CONTAINER,
           "AZURE_CLIENT_ID": str(UUID(int=0x9001)), "V50_LONG_VIDEO_PROJECT_ID": PROJECT,
           "V50_LONG_VIDEO_OWNER_ID": OWNER, "V50_LONG_VIDEO_QUOTE_ID": str(UUID(int=0x77)),
           "V50_LONG_VIDEO_QUOTE_DIGEST": "a" * 64}
    if role != "assembly":
        env["V50_LONG_VIDEO_PROVIDER"] = "synthetic"
    env.update(more)
    return {k: v for k, v in env.items() if v is not None}


NOW = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)


@pytest.mark.parametrize("role,more,code", [
    ("worker", {"ENABLE_V50_LONG_VIDEO_SETTLEMENT": "true"}, "role_flags_conflict"),
    ("worker", {"ENABLE_V50_LONG_VIDEO_EXPORT": "true"}, "role_flags_conflict"),
    ("worker", {"V50_LONG_VIDEO_ROLE": "settlement"}, "role_mismatch"),
    ("worker", {"FAL_KEY": "id:secret"}, "pasted_provider_key_refused"),
    ("worker", {"STUDIO_HOSTED_FAL_WORKER": "true"}, "legacy_lane_enabled"),
    ("worker", {"V50_LONG_VIDEO_PROVIDER": None}, "provider_unconfigured"),
    ("worker", {"ENABLE_V50_LONG_VIDEO_PAID_SUBMIT": "true"}, "synthetic_provider_access_refused"),
    ("worker", {"STUDIO_FAL_VAULT_NAME": "kv-x"}, "synthetic_provider_access_refused"),
    ("worker", {"V50_LONG_VIDEO_PROVIDER": "fal"}, "paid_submit_disabled"),
    ("worker", {"V50_LONG_VIDEO_PROVIDER": "fal", "ENABLE_V50_LONG_VIDEO_PAID_SUBMIT": "true"}, "paid_window_closed"),
    ("worker", {"V50_LONG_VIDEO_PROVIDER": "fal", "ENABLE_V50_LONG_VIDEO_PAID_SUBMIT": "true",
                "V50_LONG_VIDEO_NOT_AFTER": "2026-12-10T21:00:00Z"}, "paid_window_closed"),
    ("worker", {"V50_LONG_VIDEO_PROVIDER": "fal", "ENABLE_V50_LONG_VIDEO_PAID_SUBMIT": "true",
                "V50_LONG_VIDEO_NOT_AFTER": "2026-12-10T13:00:00Z"}, "paid_permit_invalid"),
    ("worker", {"V50_LONG_VIDEO_PROVIDER": "fal", "ENABLE_V50_LONG_VIDEO_PAID_SUBMIT": "true",
                "V50_LONG_VIDEO_NOT_AFTER": "2026-12-10T13:00:00Z", "V50_LONG_VIDEO_APPROVED_CENTS": "600",
                "STUDIO_FAL_BILLING_SECRET_VERSION": "0" * 32}, "render_role_settlement_key_refused"),
    ("settlement", {"V50_LONG_VIDEO_PROVIDER": "fal", "STUDIO_FAL_RENDER_SECRET_VERSION": "0" * 32},
     "settlement_role_render_key_refused"),
    ("settlement", {"V50_LONG_VIDEO_PROVIDER": "fal", "ENABLE_V50_LONG_VIDEO_PAID_SUBMIT": "true"},
     "settlement_cannot_submit"),
    ("assembly", {"V50_LONG_VIDEO_PROVIDER": "synthetic"}, "assembly_provider_access_refused"),
    ("assembly", {"STUDIO_FAL_VAULT_NAME": "kv-x"}, "assembly_provider_access_refused"),
    ("assembly", {"V50_LONG_VIDEO_SOURCE_TABLE": "VideoJobs"}, "storage_configuration_invalid"),
])
def test_role_isolation_refuses_borrowed_flags_and_keys(role, more, code):
    with pytest.raises(hosted.HostedHeld, match=f"^{code}$"):
        hosted.role_config(role, _base(role, **more), now=NOW)


def test_paid_worker_permit_and_api_isolation():
    cfg = hosted.role_config("worker", _base(
        "worker", V50_LONG_VIDEO_PROVIDER="fal", ENABLE_V50_LONG_VIDEO_PAID_SUBMIT="true",
        V50_LONG_VIDEO_NOT_AFTER="2026-12-10T13:00:00Z", V50_LONG_VIDEO_APPROVED_CENTS="600"), now=NOW)
    assert (cfg.provider, cfg.approved_cents) == ("fal", 600)
    api = {**API_ENV, "ENABLE_V50_LONG_VIDEO_EXPORT": "true", "AZURE_STORAGE_ACCOUNT": ACCOUNT,
           "V50_LONG_VIDEO_CONTAINER": CONTAINER, "V50_LONG_VIDEO_EXPORT_MAX_BYTES": "1000"}
    assert hosted.export_settings(api) == (TARGET, 1000)
    for extra in ({"STUDIO_FAL_VAULT_NAME": "kv"}, {"V50_LONG_VIDEO_PROVIDER": "fal"},
                  {"ENABLE_V50_LONG_VIDEO_WORKER": "true"}, {"FAL_KEY": "a:b"}):
        with pytest.raises(hosted.HostedHeld):
            hosted.export_settings({**api, **extra})


def test_synthetic_fence_cannot_reach_fal_even_if_fal_client_is_used(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", socket.getaddrinfo)
    monkeypatch.setitem(hosted._FENCE, "installed", False)
    monkeypatch.setitem(hosted._FENCE, "refused", 0)
    cfg = hosted.role_config("worker", _base("worker"))
    hosted.install_synthetic_fence(cfg, {"IDENTITY_ENDPOINT": "http://localhost:42356/msi/token"})
    for host in ("queue.fal.run", "api.fal.ai", "v3.fal.media", "fal.run.", "example.com", "8.8.8.8"):
        with pytest.raises(OSError, match="egress_refused_by_synthetic_fence"):
            socket.getaddrinfo(host, 443)
    # A real Fal client in this process (as if started incorrectly) still cannot connect.
    import requests
    from fal_provider import FalQueueClient
    client = FalQueueClient(model_id="wan/v2.6/text-to-video", api_key="id:secret", one_clip=True,
                            session=requests.Session(), timeout=5)
    with pytest.raises(Exception):
        client.submit("synthetic", operation_id=str(UUID(int=1)), duration_s=10)
    assert hosted.fence_refusals() >= 7


# --------------------------------------------------------------------------
# Six synthetic 10 s shots: quote -> approval -> worker -> settlement -> assembly -> export
# --------------------------------------------------------------------------

class Sink:
    lines = []

    def __init__(self, *, contained):
        self.contained = contained

    def __call__(self, data):
        Sink.lines.append(data.decode("ascii"))

    def close(self):
        pass


@NEEDS_FFMPEG
def test_hosted_six_shot_synthetic_end_to_end(world, monkeypatch, capsys):
    import job_timeline
    Sink.lines = []
    monkeypatch.setenv("STUDIO_JOB_TIMELINE", "stderr")
    monkeypatch.setattr(job_timeline, "_Pipe", Sink)
    w = world
    q = approve(w)
    assert money(w.jobs) == (0, 600, 0, 60)
    assert w.client.get(w.export_url(), headers=OWNER_H).status_code == 404

    done = w.run("worker")
    assert done["state"] == "shots_complete" and done["fence_refusals"] == 0
    assert len(w.sends()) == 6 and len({s["attemptId"] for s in w.sends()}) == 6
    assert money(w.jobs) == (0, 600, 0, 60)          # Nothing settles in the worker.
    assert w.run("worker")["state"] == "shots_complete" and len(w.sends()) == 6

    w.restart()
    settled = w.run("settlement")
    assert settled["state"] == "all_settled" and settled["settled"] == 6, settled
    assert money(w.jobs) == (600, 0, 60, 0)
    # Duplicate settlement evidence: a second full pass changes nothing.
    before = w.jobs.snapshot()
    assert w.run("settlement")["state"] == "all_settled"
    assert w.jobs.snapshot() == before and money(w.jobs) == (600, 0, 60, 0)

    w.restart()
    published = w.run("assembly")
    assert published["state"] == "published", published
    finals = [n for n in w.container.objects if n.endswith("/final.mp4")]
    assert finals == [f"long-videos/{PROJECT}/{q['quote_id']}/final.mp4"] and w.container.final_commits == 1
    assert w.run("assembly")["state"] == "published" and w.container.final_commits == 1

    full = w.client.get(w.export_url(), headers=OWNER_H)
    assert full.status_code == 200 and full.headers["content-type"] == "video/mp4"
    assert full.headers["cache-control"] == "private, no-store"
    assert sha256(full.content).hexdigest() == w.container.sha(finals[0])
    out = w.tmp / "owner-download.mp4"
    out.write_bytes(full.content)
    info = probe(out)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    a = next(s for s in info["streams"] if s["codec_type"] == "audio")
    assert (v["codec_name"], v["width"], v["height"], v["nb_frames"], a["codec_name"]) == ("h264", 1280, 720, "1440", "aac")
    assert abs(float(info["format"]["duration"]) - 60) < 0.05
    frames_in_order(out)
    tones_in_order(out)
    part = w.client.get(w.export_url(), headers={**OWNER_H, "Range": "bytes=100-299"})
    assert part.status_code == 206 and part.content == full.content[100:300]
    reads = len(w.container.reads)
    for headers, status in (({}, 401), (OTHER_H, 403)):
        r = w.client.get(w.export_url(), headers=headers)
        assert r.status_code == status and r.headers["content-type"].startswith("application/json")
    assert len(w.container.reads) == reads              # Zero media bytes for refused callers.
    assert w.client.post(w.export_url().replace("/export", "/submit"), headers=OWNER_H).status_code in (404, 405)

    # Drive the shipped private operator verifier through the real export router.
    from contextlib import contextmanager
    from types import SimpleNamespace
    import long_video_client as lvc

    run_id = "0123456789ab"
    base = f"https://ca-lv-api-{run_id}.fixture.eastus.azurecontainerapps.io"
    cfg = {"LV_OPERATOR_DEV_ONLY": "true", "LV_RUN_ID": run_id, "LV_API_BASE": base,
           "LV_APPROVED_API_BASE": base, "V50_LONG_VIDEO_PROJECT_ID": PROJECT,
           "LV_OWNER_SUBJECT_DIGEST": "a" * 64, "LV_NONOWNER_SUBJECT_DIGEST": "b" * 64}

    @contextmanager
    def relay(method, url, json=None, headers=None, **opts):
        assert url.startswith(base) and opts["stream"] is True and opts["verify"] is True
        with w.client.stream(method, url[len(base):], json=json, headers=headers) as response:
            yield SimpleNamespace(status_code=response.status_code, headers=response.headers,
                                  iter_content=lambda chunk_size: response.iter_bytes(chunk_size=chunk_size))

    def fixture_credential(_env, role):
        return (OWNER_H if role == "owner" else OTHER_H)["Authorization"].split()[1]

    for action in ("verify-export", "deny-signed-out", "deny-wrong-owner"):
        receipt = lvc.call(action, quote=q["quote_id"], digest=published["sha256"], size=published["size_bytes"],
                           env=cfg, session=SimpleNamespace(request=relay), token_source=fixture_credential)
        if action == "verify-export":
            assert receipt["sha256"] == sha256(full.content).hexdigest(), receipt
            assert (receipt["start_range"], receipt["suffix_range"], receipt["invalid_range"]) == (206, 206, 416)
        else:
            assert receipt["media_bytes"] == 0, receipt
    assert hosted.fence_refusals() == 0

    # Correlated, redacted status from ingress through export (LV-09 source side).
    events = [json.loads(line) for line in Sink.lines]
    seen = {(e["service"], e["stage"], e["outcome"]) for e in events if e["job_id"] == q["quote_id"]}
    for expected in (("api", "confirm", "accepted"), ("long-video-worker", "provider", "requested"),
                     ("long-video-worker", "provider", "accepted"), ("long-video-worker", "provider", "completed"),
                     ("long-video-worker", "artifact", "verified"), ("long-video-settlement", "settlement", "settled"),
                     ("long-video-assembly", "job", "completed"), ("api", "delivery", "accepted")):
        assert expected in seen, expected
    anywhere = {(e["service"], e["stage"], e["outcome"], e["job_id"]) for e in events}
    assert ("api", "intake", "accepted", None) in anywhere
    # A refused caller is logged, but the URL alone never binds the job ID.
    assert ("api", "delivery", "rejected", None) in anywhere
    assert not any(e["stage"] == "provider" and e["outcome"] == "unknown" for e in events)
    allowed = {"event", "event_id", "service", "stage", "outcome", "reason", "job_id", "request_id",
               "attempt_id", "provider_request_id", "utc", "elapsed_ms"}
    assert all(set(e) == allowed for e in events)
    captured = capsys.readouterr()
    blob = "".join(Sink.lines) + captured.out + captured.err
    for secret in (PROMPT, BRIEF, "fal.run", "fal.ai", "fal.media", "sig=", "Key ", "id:secret",
                   "blob.core.windows.net", "long-videos/"):
        assert secret not in blob, secret


# --------------------------------------------------------------------------
# Restart, lost acknowledgment and races: no duplicate submit or charge
# --------------------------------------------------------------------------

class Crash(Exception):
    pass


class CrashBeforeSend(providers.SyntheticShotProvider):
    def submit(self, *a, **k):
        raise Crash()


def _cfg(w, role="worker"):
    return hosted.role_config(role, w.role_env(role))


def _provider(w):
    return providers.SyntheticShotProvider(w.sources, clock=worker.utc_now)


def test_restart_after_intent_holds_without_any_send(world):
    w = world
    approve(w)
    cfg = _cfg(w)
    held = worker.worker_step(cfg, w.jobs, w.sources, w.container,
                              CrashBeforeSend(w.sources, clock=worker.utc_now), env=w.role_env("worker"))
    assert held["reason"] == "submit_outcome_unknown" and not w.sends()
    w.restart()
    again = worker.worker_step(cfg, w.jobs, w.sources, w.container, _provider(w), env=w.role_env("worker"))
    assert again["reason"] == "submit_outcome_unknown" and not w.sends()
    with pytest.raises(journal.AttemptHeld, match="attempt_slot_already_claimed"):
        journal.claim_original(w.jobs, project=PROJECT, owner=OWNER, quote_id=w.quote["quote_id"], position=1,
                               deadline=worker.utc_now() + timedelta(seconds=20), may_claim=lambda *a: True)
    assert money(w.jobs) == (0, 600, 0, 60)


def test_restart_after_known_acceptance_polls_by_id_without_resubmit(world):
    w = world
    approve(w)
    cfg = _cfg(w)
    first = worker.worker_step(cfg, w.jobs, w.sources, w.container, _provider(w), env=w.role_env("worker"))
    assert first["state"] == "submitted" and len(w.sends()) == 1
    w.restart()
    p2 = _provider(w)
    second = worker.worker_step(cfg, w.jobs, w.sources, w.container, p2, env=w.role_env("worker"))
    assert second["state"] == "shot_completed" and p2.sent == 0 and len(w.sends()) == 1


@pytest.mark.parametrize("applied", [False, True])
def test_lost_acceptance_acknowledgment(world, applied):
    w = world
    approve(w)
    cfg = _cfg(w)
    accepted = lambda ops: any(op[1]["RowKey"].startswith("long-original-request:") for op in ops)  # noqa: E731
    if applied:
        w.jobs.lose_ack_after = accepted
    else:
        w.jobs.drop_before = accepted
    out = worker.worker_step(cfg, w.jobs, w.sources, w.container, _provider(w), env=w.role_env("worker"))
    assert len(w.sends()) == 1
    if applied:
        assert out["state"] == "submitted"   # Exact read-back proved the commit.
    else:
        assert out["reason"] == "acceptance_unrecorded"
        w.restart()
        p2 = _provider(w)
        again = worker.worker_step(cfg, w.jobs, w.sources, w.container, p2, env=w.role_env("worker"))
        assert again["reason"] == "submit_outcome_unknown" and p2.sent == 0
    assert len(w.sends()) == 1 and money(w.jobs) == (0, 600, 0, 60)


def test_budget_write_racing_the_intent_rejects_claim_without_send(world):
    w = world
    approve(w)
    cfg = _cfg(w)

    def legacy_reservation(_ops):
        key = ("render-finance-v1", scope_key())
        w.jobs.rows[key] = {**w.jobs.rows[key], "reservedCents": w.jobs.rows[key]["reservedCents"] + 0}
        w.jobs.versions[key] += 1   # Same values, new version: a racing shared-budget write.
    w.jobs.before_batch = legacy_reservation
    out = worker.worker_step(cfg, w.jobs, w.sources, w.container, _provider(w), env=w.role_env("worker"))
    assert out["state"] == "held" and not w.sends()
    assert ("render-finance-v1", f"long-active-attempt:{w.quote['quote_id']}:1") not in w.jobs.rows
    nxt = worker.worker_step(cfg, w.jobs, w.sources, w.container, _provider(w), env=w.role_env("worker"))
    assert nxt["state"] == "submitted" and len(w.sends()) == 1


def test_cancel_racing_the_intent_fences_the_claim(world):
    w = world
    approve(w)
    cfg = _cfg(w)

    def cancel_first(_ops):
        w.jobs.before_batch = None
        cancellation.cancel_original(w.jobs, project=PROJECT, owner=OWNER, quote_id=w.quote["quote_id"],
                                     may_cancel=lambda *a: True,
                                     deadline=worker.utc_now() + timedelta(seconds=20))
    w.jobs.before_batch = cancel_first
    out = worker.worker_step(cfg, w.jobs, w.sources, w.container, _provider(w), env=w.role_env("worker"))
    assert out["state"] == "held" and not w.sends()
    assert worker.worker_step(cfg, w.jobs, w.sources, w.container, _provider(w),
                              env=w.role_env("worker"))["state"] == "cancelled"
    assert money(w.jobs) == (0, 0, 0, 0) and not w.sends()


@pytest.mark.parametrize("revoke", ["intake", "owner"])
def test_admission_rechecks_owner_and_intake(world, revoke):
    w = world
    approve(w)
    cfg = _cfg(w)
    env = w.role_env("worker")
    if revoke == "intake":
        env["STUDIO_INTAKE_PAUSED"] = "true"
    else:
        w.jobs.rows[(f"project-members:{PROJECT}", f"member:{OWNER}")]["role"] = "member"
    out = worker.worker_step(cfg, w.jobs, w.sources, w.container, _provider(w), env=env)
    assert out["reason"] == "admission_refused" and not w.sends()
    assert not any(k[1].startswith("long-active-attempt:") for k in w.jobs.rows)


@pytest.mark.parametrize("pause,scopes,admits", [
    ("true", "long-video-render", True),                       # Release 5.2.1 render scope
    ("true", "long-video-quotes,long-video-render", True),
    ("yes", "long-video-render", True),                        # any non-"false", non-"all" is paused
    ("", "long-video-render", True),                           # empty is paused too (was closed in 5.2.0)
    ("true", "", False), ("true", "long-video-quotes", False),  # the API scope never admits a shot
    ("all", "long-video-render", False),                       # the hard stop ignores every scope
    ("true", "long-video-render,long-video-render", False),    # malformed opens nothing
    ("true", "long-video-render ", False), ("true", "Long-Video-Render", False),
    (None, "long-video-render", False),                        # unset is never open
])
def test_worker_admission_follows_the_render_scope(world, pause, scopes, admits):
    w = world
    approve(w)
    cfg = _cfg(w)
    env = w.role_env("worker", STUDIO_INTAKE_SCOPES=scopes)
    if pause is None:
        env.pop("STUDIO_INTAKE_PAUSED")
    else:
        env["STUDIO_INTAKE_PAUSED"] = pause
    out = worker.worker_step(cfg, w.jobs, w.sources, w.container, _provider(w), env=env)
    if admits:
        assert out["state"] == "submitted" and len(w.sends()) == 1
    else:
        assert out["reason"] == "admission_refused" and not w.sends()
        assert not any(k[1].startswith("long-active-attempt:") for k in w.jobs.rows)


def test_render_scope_is_rechecked_before_every_shot(world):
    # Removing the scope (or setting the hard stop) between shots stops the
    # next admission; accepted work is kept, nothing new is sent.
    w = world
    approve(w)
    cfg = _cfg(w)
    env = w.role_env("worker", STUDIO_INTAKE_PAUSED="true", STUDIO_INTAKE_SCOPES="long-video-render")
    p = _provider(w)
    assert worker.worker_step(cfg, w.jobs, w.sources, w.container, p, env=env)["state"] == "submitted"
    for _ in range(3):
        if len(w.sends()) == 2:
            break
        worker.worker_step(cfg, w.jobs, w.sources, w.container, p, env=env)
    sent = len(w.sends())
    for stop in ({"STUDIO_INTAKE_SCOPES": ""}, {"STUDIO_INTAKE_PAUSED": "all"}):
        held_env = {**env, **stop}
        for _ in range(3):
            out = worker.worker_step(cfg, w.jobs, w.sources, w.container, p, env=held_env)
            if out.get("reason") == "admission_refused":
                break
        assert out.get("reason") == "admission_refused", out
        assert len(w.sends()) == sent


def test_worker_intake_open_matrix():
    ok = {"STUDIO_INTAKE_PAUSED": "true", "STUDIO_INTAKE_SCOPES": "long-video-render"}
    assert hosted.intake_open(ok) is True
    assert hosted.intake_open({"STUDIO_INTAKE_PAUSED": "false"}) is True  # as in 5.2.0
    # Changed from 5.2.0 (fails closed): Dev quote mode never admits a worker
    # shot, even with intake fully open. No template gives the jobs that flag.
    for dev in ("true", "1"):
        assert hosted.intake_open({"STUDIO_INTAKE_PAUSED": "false", "ENABLE_V501_DEV_QUOTE_ONLY": dev}) is False
    assert hosted.intake_open({"STUDIO_INTAKE_PAUSED": "false", "ENABLE_V501_DEV_QUOTE_ONLY": "false"}) is True
    # ChatGPT 5.2.1 Low: malformed scope lists cannot open paused intake; with
    # intake fully open the list is not consulted (unchanged from 5.2.0).
    for bad in ("long-video-render,long-video-render", "long-video-render ", "Long-Video-Render", "x", ","):
        assert hosted.intake_open({"STUDIO_INTAKE_PAUSED": "true", "STUDIO_INTAKE_SCOPES": bad}) is False
        assert hosted.intake_open({"STUDIO_INTAKE_PAUSED": "false", "STUDIO_INTAKE_SCOPES": bad}) is True
    assert hosted.intake_open({"STUDIO_INTAKE_PAUSED": "false", "STUDIO_INTAKE_SCOPES": ""}) is True
    assert hosted.intake_open({}) is False
    assert hosted.intake_open({**ok, "STUDIO_INTAKE_PAUSED": "all"}) is False
    assert hosted.intake_open({**ok, "ENABLE_V501_DEV_QUOTE_ONLY": "true"}) is False
    assert hosted.intake_open({**ok, "STUDIO_INTAKE_SCOPES": "long-video-quotes"}) is False


@NEEDS_FFMPEG
def test_cancel_after_two_shots_keeps_accepted_work_and_releases_only_unused(world):
    w = world
    approve(w)
    cfg = _cfg(w)
    env = w.role_env("worker")
    p = _provider(w)
    for _ in range(4):   # shot 1 submit+complete, shot 2 submit+complete
        worker.worker_step(cfg, w.jobs, w.sources, w.container, p, env=env)
    assert worker.worker_step(cfg, w.jobs, w.sources, w.container, p, env=env)["state"] == "submitted"
    cancelled = cancellation.cancel_original(w.jobs, project=PROJECT, owner=OWNER, quote_id=w.quote["quote_id"],
                                             may_cancel=lambda *a: True,
                                             deadline=worker.utc_now() + timedelta(seconds=20))
    assert (cancelled["released_cents"], cancelled["released_seconds"]) == (300, 30)
    # The accepted third shot is still accounted for, then no new shot starts.
    assert worker.worker_step(cfg, w.jobs, w.sources, w.container, p, env=env)["state"] == "shot_completed"
    assert worker.worker_step(cfg, w.jobs, w.sources, w.container, p, env=env)["state"] == "cancelled"
    assert len(w.sends()) == 3
    done = w.run("settlement")
    assert (done["state"], done["settled"]) == ("settled_after_cancellation", 3)
    assert money(w.jobs) == (300, 0, 30, 0)
    held = w.run("assembly")
    assert (held["state"], held["reason"]) == ("held", "plan_cancelled") and not [n for n in w.container.objects if n.endswith("final.mp4")]
    assert w.client.get(w.export_url(), headers=OWNER_H).status_code == 404


@pytest.mark.parametrize("api_pause,api_scopes", [("all", ""), ("true", ""), ("true", "long-video-quotes")])
def test_owner_cancel_is_the_live_stop_for_a_running_worker(world, monkeypatch, api_pause, api_scopes):
    # ChatGPT 5.2.1 Medium 1: the running worker keeps its own environment
    # (render scope still named), yet the owner's cancel through the API, even
    # under the hard stop, stops the next claim durably. Accepted work finishes.
    w = world
    approve(w)
    cfg = _cfg(w)
    env = w.role_env("worker", STUDIO_INTAKE_PAUSED="true", STUDIO_INTAKE_SCOPES="long-video-render")
    p = _provider(w)
    for _ in range(2):   # shot 1 submit + complete
        worker.worker_step(cfg, w.jobs, w.sources, w.container, p, env=env)
    assert worker.worker_step(cfg, w.jobs, w.sources, w.container, p, env=env)["state"] == "submitted"
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", api_pause)
    monkeypatch.setenv("STUDIO_INTAKE_SCOPES", api_scopes)
    url = f"/projects/{PROJECT}/long-video/quotes/{w.quote['quote_id']}/cancel"
    assert w.client.post(url, headers=OTHER_H).status_code == 403  # owner only
    stop = w.client.post(url, headers=OWNER_H)
    assert stop.status_code == 200, stop.text
    assert stop.json()["state"] in {"cancellation_requested", "cancelled"}
    # The answer is bound to the exact project and quote (ChatGPT 5.2.1 Low).
    assert (stop.json()["project_id"], stop.json()["quote_id"]) == (PROJECT, w.quote["quote_id"])
    status = w.client.get(url, headers=OWNER_H)       # the read-only status the Studio uses
    assert status.status_code == 200 and status.json()["state"] == stop.json()["state"]
    assert (status.json()["project_id"], status.json()["quote_id"]) == (PROJECT, w.quote["quote_id"])
    # The worker's environment never changed: the stop is read from storage.
    assert env["STUDIO_INTAKE_SCOPES"] == "long-video-render"
    assert worker.worker_step(cfg, w.jobs, w.sources, w.container, p, env=env)["state"] == "shot_completed"
    assert worker.worker_step(cfg, w.jobs, w.sources, w.container, p, env=env)["state"] == "cancelled"
    assert len(w.sends()) == 2
    for _ in range(3):
        assert worker.worker_step(cfg, w.jobs, w.sources, w.container, p, env=env)["state"] == "cancelled"
    assert len(w.sends()) == 2


def test_stop_boundary_is_the_final_pre_send_check(world):
    # ChatGPT 5.2.1 Medium: a cancel that lands after the worker's post-claim
    # cancellation read does not recall that one shot: it may still be
    # submitted, and any charge is decided by settlement. No later shot is
    # claimed, its hold is kept, and only untouched shots are released.
    w = world
    approve(w)
    cfg = _cfg(w)
    env = w.role_env("worker", STUDIO_INTAKE_PAUSED="true", STUDIO_INTAKE_SCOPES="long-video-render")

    class CancelDuringDispatch(providers.SyntheticShotProvider):
        def submit(self, *args, **kwargs):
            if not getattr(self, "done", False):
                self.done = True
                self.stop = cancellation.cancel_original(
                    w.jobs, project=PROJECT, owner=OWNER, quote_id=w.quote["quote_id"],
                    may_cancel=lambda *a: True, deadline=worker.utc_now() + timedelta(seconds=20))
            return super().submit(*args, **kwargs)

    p = CancelDuringDispatch(w.sources, clock=worker.utc_now)
    assert worker.worker_step(cfg, w.jobs, w.sources, w.container, p, env=env)["state"] == "submitted"
    assert len(w.sends()) == 1                       # the dispatching shot went out
    shots = len(w.quote["shots"])
    assert p.stop["state"] in {"cancellation_requested", "cancelled"}
    for _ in range(4):
        out = worker.worker_step(cfg, w.jobs, w.sources, w.container, p, env=env)
        if out["state"] == "cancelled":
            break
    assert out["state"] == "cancelled" and len(w.sends()) == 1
    done = w.run("settlement")
    assert done["state"] == "settled_after_cancellation" and done["settled"] == 1
    assert shots > 1


def test_repeated_or_racing_stop_is_recorded_once_and_releases_once(world):
    # 5.2.1 (ChatGPT v4): Studio has no client lock because a repeated stop is
    # safe. A second cancel, sequential or racing, writes nothing new and never
    # releases money twice: every cancel conditions on the parent ETag.
    w = world
    approve(w)
    url = f"/projects/{PROJECT}/long-video/quotes/{w.quote['quote_id']}/cancel"
    first = w.client.post(url, headers=OWNER_H)
    assert first.status_code == 200, first.text
    after_first = money(w.jobs)
    rows_after_first = len(w.jobs.rows)
    again = w.client.post(url, headers=OWNER_H)
    assert again.status_code == 200 and again.json() == first.json()
    assert money(w.jobs) == after_first and len(w.jobs.rows) == rows_after_first


def test_racing_stop_loses_on_an_etag_conflict_and_reports_the_winner(world):
    w = world
    approve(w)
    quote = w.quote["quote_id"]
    deadline = lambda: worker.utc_now() + timedelta(seconds=20)
    calls = {"n": 0}

    def slow_owner_check(*_args):
        # Called before reading and again just before sending: let the other
        # stop win in between, so this one's batch hits a changed ETag (the
        # batch conditions the scope rows and the parent on what it read).
        calls["n"] += 1
        if calls["n"] == 2:
            cancellation.cancel_original(w.jobs, project=PROJECT, owner=OWNER, quote_id=quote,
                                         may_cancel=lambda *a: True, deadline=deadline())
        return True
    before = money(w.jobs)
    loser = cancellation.cancel_original(w.jobs, project=PROJECT, owner=OWNER, quote_id=quote,
                                         may_cancel=slow_owner_check, deadline=deadline())
    winner = cancellation.read_cancellation(w.jobs, project=PROJECT, owner=OWNER, quote_id=quote,
                                            may_read=lambda *a: True)
    # Checks: start and pre-send (the other stop lands there), then the retry after
    # the ETag conflict, which finds the stop recorded (two more checks).
    assert calls["n"] == 4 and loser == winner and winner["state"] == "cancelled"
    released, seconds = winner["released_cents"], winner["released_seconds"]
    spent, reserved, used, reserved_s = money(w.jobs)
    # Exactly one release: reserved fell by exactly the reported amounts.
    assert released > 0 and (spent, reserved, used, reserved_s) == (
        before[0], before[1] - released, before[2], before[3] - seconds)
    markers = [k for k in w.jobs.rows if k[1].startswith("long-original-cancellation:")]
    assert len(markers) == 1
    # Exactly one release: a third stop changes nothing either.
    after = money(w.jobs)
    cancellation.cancel_original(w.jobs, project=PROJECT, owner=OWNER, quote_id=quote,
                                 may_cancel=lambda *a: True, deadline=deadline())
    assert money(w.jobs) == after


def test_missing_foreign_and_stale_settlement_evidence_hold(world):
    w = world
    approve(w)
    cfg = _cfg(w)
    p = _provider(w)
    env = w.role_env("worker")
    for _ in range(2):
        worker.worker_step(cfg, w.jobs, w.sources, w.container, p, env=env)
    row = w.jobs.finance(f"long-active-attempt:{w.quote['quote_id']}:1")
    assert row["state"] == "terminal"
    ev = providers.SyntheticSettlementEvidence(w.sources, clock=worker.utc_now)
    scope = dict(project=PROJECT, owner=OWNER, quote_id=w.quote["quote_id"], position=1)
    good = ev.captures(request_id=row["providerRequestId"], submitted_intent_at=row["submittedIntentAt"],
                       duration_s=10, outcome="completed")
    other = str(UUID(int=0xDEAD))
    w.sources.rows[(hosted.SYNTHETIC_PARTITION, other)] = {**w.sources.rows[(hosted.SYNTHETIC_PARTITION,
                                                           row["providerRequestId"])], "RowKey": other}
    w.sources.versions[(hosted.SYNTHETIC_PARTITION, other)] = 1
    foreign = ev.captures(request_id=other, submitted_intent_at=row["submittedIntentAt"], duration_s=10,
                          outcome="completed")
    later = lambda: worker.utc_now() + timedelta(hours=3)  # noqa: E731
    for req, bill, clock in ((None, None, worker.utc_now), (*foreign, worker.utc_now), (*good, later)):
        with pytest.raises(settlement.SettlementHeld):
            settlement.settle_original(w.jobs, **scope, request_capture=req, billing_capture=bill,
                                       deadline=clock() + timedelta(seconds=20), clock=clock)
    assert money(w.jobs) == (0, 600, 0, 60)
    settlement.settle_original(w.jobs, **scope, request_capture=good[0], billing_capture=good[1],
                               deadline=worker.utc_now() + timedelta(seconds=20))
    assert money(w.jobs) == (100, 500, 10, 50)
    again = settlement.settle_original(w.jobs, **scope, request_capture=good[0], billing_capture=good[1],
                                       deadline=worker.utc_now() + timedelta(seconds=20))
    assert again["state"] == "settled" and money(w.jobs) == (100, 500, 10, 50)


# --------------------------------------------------------------------------
# >100 MiB export through the shipped API route
# --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def big_fixture(tmp_path_factory):
    path = os.getenv("LV06A_FIXTURE")
    if path:
        return Path(path)
    if not shutil.which("ffmpeg", path="/usr/bin"):
        pytest.skip("requires /usr/bin/ffmpeg")
    out = tmp_path_factory.mktemp("big") / "large-60s.mp4"
    subprocess.run(["/usr/bin/ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc2=s=1280x720:r=24:d=60", "-f", "lavfi", "-i", "sine=frequency=440:duration=60",
                    "-c:v", "libx264", "-preset", "ultrafast", "-b:v", "16M", "-minrate", "16M",
                    "-maxrate", "16M", "-bufsize", "4M", "-x264-params", "nal-hrd=cbr:filler=1",
                    "-c:a", "aac", "-shortest", "-movflags", "+faststart", str(out)],
                   check=True, timeout=600)
    return out


def test_export_above_100_mib_ranges_and_bounded_reads(world, big_fixture):
    w = world
    q = approve(w)
    size = big_fixture.stat().st_size
    assert size > 100 * 1024 * 1024
    digest = sha256()
    with big_fixture.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    key = f"long-videos/{PROJECT}/{q['quote_id']}/final.mp4"
    etag = w.container.put_file(key, big_fixture, {"sha256": digest.hexdigest()})
    attempt = str(UUID(int=0xABC))
    w.jobs.rows[(f"long-exports:{PROJECT}", q["quote_id"])] = {
        "PartitionKey": f"long-exports:{PROJECT}", "RowKey": q["quote_id"], "schema": 1, "state": "verified",
        "attempt": attempt, "owner": OWNER, "quote_hash": q["quote_digest"], "snapshot_hash": "b" * 64,
        "blob_key": key, "target": TARGET, "bytes": str(size), "sha256": digest.hexdigest(), "blob_etag": etag}
    w.jobs.versions[(f"long-exports:{PROJECT}", q["quote_id"])] = 1
    for headers, status in (({}, 401), (OTHER_H, 403)):
        assert w.client.get(w.export_url(), headers=headers).status_code == status
    assert not w.container.reads
    head = w.client.get(w.export_url(), headers={**OWNER_H, "Range": "bytes=0-1023"})
    assert head.status_code == 206 and head.headers["content-range"] == f"bytes 0-1023/{size}"
    tail = w.client.get(w.export_url(), headers={**OWNER_H, "Range": "bytes=-4096"})
    assert tail.status_code == 206 and tail.headers["content-range"] == f"bytes {size - 4096}-{size - 1}/{size}"
    with big_fixture.open("rb") as f:
        assert head.content == f.read(1024)
        f.seek(size - 4096)
        assert tail.content == f.read()
    bad = w.client.get(w.export_url(), headers={**OWNER_H, "Range": f"bytes={size}-"})
    assert bad.status_code == 416 and bad.headers["content-range"] == f"bytes */{size}"
    tracemalloc.start()
    seen = sha256()
    total = 0
    with w.client.stream("GET", w.export_url(), headers=OWNER_H) as r:
        assert r.status_code == 200
        for chunk in r.iter_bytes():
            seen.update(chunk)
            total += len(chunk)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert total == size and seen.hexdigest() == digest.hexdigest()
    assert w.container.max_read <= 2 * 1024 * 1024
    assert peak < 16 * 1024 * 1024, peak


# --------------------------------------------------------------------------
# Review follow-ups: drain mode and a failed original
# --------------------------------------------------------------------------

def test_drain_polls_known_request_and_never_admits(world):
    w = world
    approve(w)
    first = worker.worker_step(_cfg(w), w.jobs, w.sources, w.container, _provider(w), env=w.role_env("worker"))
    assert first["state"] == "submitted"
    denv = w.role_env("worker", V50_LONG_VIDEO_DRAIN="true")
    dcfg = hosted.role_config("worker", denv)
    assert dcfg.drain is True
    p = _provider(w)
    assert worker.worker_step(dcfg, w.jobs, w.sources, w.container, p, env=denv)["state"] == "shot_completed"
    assert worker.worker_step(dcfg, w.jobs, w.sources, w.container, p, env=denv)["state"] == "drained"
    assert p.sent == 0 and len(w.sends()) == 1
    assert w.run("worker", V50_LONG_VIDEO_DRAIN="true")["state"] == "drained" and len(w.sends()) == 1
    for bad in ({"ENABLE_V50_LONG_VIDEO_PAID_SUBMIT": "true"}, ):
        with pytest.raises(hosted.HostedHeld, match="^drain_cannot_submit$"):
            hosted.role_config("worker", w.role_env("worker", V50_LONG_VIDEO_PROVIDER="fal",
                                                     V50_LONG_VIDEO_DRAIN="true", **bad))
    with pytest.raises(hosted.HostedHeld, match="^drain_flag_invalid$"):
        hosted.role_config("settlement", w.role_env("settlement", V50_LONG_VIDEO_DRAIN="true"))


@NEEDS_FFMPEG
def test_failed_original_settles_and_blocks_plan_without_replacement(world):
    w = world
    approve(w)
    cfg, env = _cfg(w), w.role_env("worker")
    p = providers.SyntheticShotProvider(w.sources, clock=worker.utc_now, fail_positions={2})
    states = [worker.worker_step(cfg, w.jobs, w.sources, w.container, p, env=env) for _ in range(6)]
    assert [s["state"] for s in states[:4]] == ["submitted", "shot_completed", "submitted", "shot_failed"]
    assert states[4]["reason"] == states[5]["reason"] == "shot_failed_no_replacement"
    assert len(w.sends()) == 2
    done = w.run("settlement")
    assert (done["state"], done["settled"]) == ("settled_plan_blocked", 2)
    # Verified zero charge for the failed request; attempted seconds consumed; four holds kept.
    assert money(w.jobs) == (100, 400, 20, 40)
    held = w.run("assembly")
    assert (held["state"], held["reason"]) == ("held", "plan_has_failed_shot")
    assert not [n for n in w.container.objects if n.endswith("final.mp4")]


@NEEDS_FFMPEG
def test_real_stderr_events_from_all_three_roles_under_containment():
    """No writer substitution: the shipped contained_run in a subprocess, stderr a real pipe."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ENABLE_V50", "V50_", "FAL_"))}
    env["STUDIO_JOB_TIMELINE"] = "stderr"
    done = subprocess.run([sys.executable, str(BACKEND / "tests" / "lv_real_stderr_harness.py")],
                          cwd=BACKEND, env=env, capture_output=True, text=True, timeout=600)
    assert done.returncode == 0, done.stderr[-1500:]
    results = [json.loads(x) for x in done.stdout.splitlines() if x.strip()]
    finals = [(r["role"], r["state"]) for r in results if r["state"] != "heartbeat"]
    assert finals == [("worker", "shots_complete"), ("settlement", "all_settled"), ("assembly", "published")]
    lines = [x for x in done.stderr.splitlines() if x.strip()]
    events = [json.loads(x) for x in lines]          # every stderr line is a timeline event
    assert all(e["event"] == "video.job.timeline.v1" for e in events)
    services = {(e["service"], e["stage"], e["outcome"]) for e in events}
    for expected in (("long-video-worker", "provider", "requested"), ("long-video-worker", "provider", "accepted"),
                     ("long-video-worker", "artifact", "verified"), ("long-video-settlement", "settlement", "settled"),
                     ("long-video-assembly", "job", "completed")):
        assert expected in services, expected
    assert len({e["job_id"] for e in events}) == 1 and None not in {e["job_id"] for e in events}
    blob = done.stdout + done.stderr
    for secret in (PROMPT, BRIEF, "fal.", "Traceback", "ffmpeg", "blob.core.windows.net", "long-videos/", "NOISE"):
        assert secret not in blob, secret


# --------------------------------------------------------------------------
# Cancellation vs final publication (review finding 4)
# --------------------------------------------------------------------------

def _all_shots_settled(w):
    assert w.run("worker")["state"] == "shots_complete"
    assert w.run("settlement")["state"] == "all_settled"


def _is_fence(ops):
    return any(op[1]["RowKey"].startswith("long-publish-intent:") for op in ops)


@NEEDS_FFMPEG
def test_cancel_landing_before_final_commit_publishes_nothing(world):
    w = world
    approve(w)
    _all_shots_settled(w)

    def cancel_first(ops):
        assert _is_fence(ops)
        cancellation.cancel_original(w.jobs, project=PROJECT, owner=OWNER, quote_id=w.quote["quote_id"],
                                     may_cancel=lambda *a: True,
                                     deadline=worker.utc_now() + timedelta(seconds=20))
    w.jobs.before_batch = cancel_first
    held = w.run("assembly")
    assert (held["state"], held["reason"]) == ("held", "plan_cancelled")
    assert w.container.final_commits == 0 and not [n for n in w.container.objects if n.endswith("final.mp4")]
    assert w.client.get(w.export_url(), headers=OWNER_H).status_code == 404
    assert money(w.jobs) == (600, 0, 60, 0)          # Settled work is kept; nothing left to release.


@NEEDS_FFMPEG
def test_cancel_after_publication_fence_is_refused_explicitly(world):
    w = world
    approve(w)
    _all_shots_settled(w)
    url = f"/projects/{PROJECT}/long-video/quotes/{w.quote['quote_id']}/cancel"
    seen = {}

    def cancel_after(ops):
        seen["fence"] = _is_fence(ops)
    w.jobs.before_batch = cancel_after
    # Fence commits, then a cancel arrives while the final commit is in flight.
    import long_video_publisher
    real = long_video_publisher.publish_once

    def racing_publish(*a, **k):
        r = w.client.post(url, headers=OWNER_H)
        seen["cancel"] = (r.status_code, r.json()["detail"]["code"])
        return real(*a, **k)
    w.mp.setattr(long_video_publisher, "publish_once", racing_publish)
    done = w.run("assembly")
    assert seen == {"fence": True, "cancel": (409, "original_cancel_publication_committed")}
    assert done["state"] == "published" and w.container.final_commits == 1
    assert w.client.get(f"{url}", headers=OWNER_H).json()["state"] == "not_cancelled"
    assert w.client.get(w.export_url(), headers=OWNER_H).status_code == 200


@NEEDS_FFMPEG
def test_publication_fence_lost_ack_reads_back(world):
    w = world
    approve(w)
    _all_shots_settled(w)
    w.jobs.lose_ack_after = _is_fence
    assert w.run("assembly")["state"] == "published" and w.container.final_commits == 1


# --------------------------------------------------------------------------
# Paid cutoff at dispatch and provider-mode binding (review finding 5)
# --------------------------------------------------------------------------

class RecordingFal:
    kind = "fal"

    def __init__(self):
        self.sent = 0

    def submit(self, *a, **k):
        self.sent += 1
        raise AssertionError("no paid send expected")


def _fal_cfg(w, not_after):
    env = w.role_env("worker", V50_LONG_VIDEO_PROVIDER="fal", ENABLE_V50_LONG_VIDEO_PAID_SUBMIT="true",
                     V50_LONG_VIDEO_APPROVED_CENTS="600",
                     V50_LONG_VIDEO_NOT_AFTER=not_after.strftime("%Y-%m-%dT%H:%M:%SZ"))
    return hosted.role_config("worker", env), env


def test_paid_cutoff_refuses_claim_near_the_window_end(world):
    w = world
    approve(w)
    cutoff = (worker.utc_now() + timedelta(minutes=30)).replace(microsecond=0)
    cfg, env = _fal_cfg(w, cutoff)
    fal = RecordingFal()
    late = lambda: cutoff - timedelta(seconds=60)  # noqa: E731  (< 30 s window + 45 s margin)
    for _ in range(2):
        out = worker.worker_step(cfg, w.jobs, w.sources, w.container, fal, clock=late, env=env)
        assert out["reason"] == "paid_window_closing" and fal.sent == 0
    # No intent was written, so the slot is not stranded and cancel can release it.
    assert not any(k[1].startswith("long-active-attempt:") for k in w.jobs.rows)
    done = cancellation.cancel_original(w.jobs, project=PROJECT, owner=OWNER, quote_id=w.quote["quote_id"],
                                        may_cancel=lambda *a: True, deadline=worker.utc_now() + timedelta(seconds=20))
    assert done["released_cents"] == 600


def test_paid_cutoff_is_enforced_again_at_dispatch(world, monkeypatch):
    w = world
    approve(w)
    cutoff = (worker.utc_now() + timedelta(minutes=30)).replace(microsecond=0)
    cfg, env = _fal_cfg(w, cutoff)
    fal = RecordingFal()
    now = {"t": cutoff - timedelta(minutes=10)}
    real_claim = journal.claim_original

    def slow_claim(*a, **k):
        out = real_claim(*a, **k)
        now["t"] = cutoff - timedelta(seconds=40)   # the claim and rechecks ran long
        return out
    monkeypatch.setattr(journal, "claim_original", slow_claim)
    out = worker.worker_step(cfg, w.jobs, w.sources, w.container, fal, clock=lambda: now["t"], env=env)
    assert out["reason"] == "paid_window_closed_before_send" and fal.sent == 0


def test_provider_mode_is_bound_to_the_quote_and_its_attempts(world):
    w = world
    approve(w)
    syn = _cfg(w)
    p = _provider(w)
    assert worker.worker_step(syn, w.jobs, w.sources, w.container, p, env=w.role_env("worker"))["state"] == "submitted"
    binding = w.jobs.finance(f"long-provider-binding:{w.quote['quote_id']}")
    assert binding["provider"] == "synthetic"
    cutoff = (worker.utc_now() + timedelta(hours=1)).replace(microsecond=0)
    fal_cfg, fal_env = _fal_cfg(w, cutoff)
    fal = RecordingFal()
    # A Fal worker can neither poll the synthetic attempt nor admit the next shot.
    out = worker.worker_step(fal_cfg, w.jobs, w.sources, w.container, fal, env=fal_env)
    assert out["reason"] == "provider_mode_mismatch" and fal.sent == 0
    worker.worker_step(syn, w.jobs, w.sources, w.container, p, env=w.role_env("worker"))
    out = worker.worker_step(fal_cfg, w.jobs, w.sources, w.container, fal, env=fal_env)
    assert out["reason"] == "provider_mode_mismatch" and fal.sent == 0
    # Fal settlement evidence can never settle the synthetic-bound attempt.
    fal_settle = hosted.role_config("settlement", w.role_env("settlement", V50_LONG_VIDEO_PROVIDER="fal"))
    with pytest.raises(hosted.HostedHeld, match="^provider_mode_mismatch$"):
        worker.settlement_step(fal_settle, w.jobs, evidence=None)
    assert money(w.jobs) == (0, 600, 0, 60)


# --------------------------------------------------------------------------
# Private test client (review finding 2)
# --------------------------------------------------------------------------

def test_paused_intake_refuses_every_long_video_write(world, monkeypatch):
    w = world
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    root = f"/projects/{PROJECT}/long-video"
    for path in ("/quote", "/quotes"):
        r = w.client.post(root + path, json=plan(), headers=OWNER_H)
        assert (r.status_code, r.json()["detail"]["code"]) == (503, "studio_intake_paused"), path


# --------------------------------------------------------------------------
def test_paid_claim_deadline_ends_before_send_margin(world, monkeypatch):
    w = world
    approve(w)
    cutoff = (worker.utc_now() + timedelta(minutes=30)).replace(microsecond=0)
    cfg, env = _fal_cfg(w, cutoff)
    seen = {}

    def capture(*a, **k):
        seen["deadline"] = k["deadline"]
        raise journal.AttemptHeld("attempt_write_unconfirmed")
    monkeypatch.setattr(journal, "claim_original", capture)
    worker.worker_step(cfg, w.jobs, w.sources, w.container, RecordingFal(),
                       clock=lambda: cutoff - timedelta(seconds=80), env=env)
    assert seen["deadline"] == cutoff - worker._SEND_MARGIN - worker._RECHECK

@NEEDS_FFMPEG
def test_51_same_price_model_requires_the_new_exact_approval_and_evidence(world, monkeypatch):
    from api_access import DevQuotePermit
    from dataclasses import replace
    from long_video_plan import FAL_WAN26_ENDPOINT, FAL_WAN27_FIXTURE_ENDPOINT
    w = world
    prefix = f"/projects/{PROJECT}/long-video/quotes"
    same_shots = plan()
    a_body = {**same_shots, "model_id": "wan26-720p"}
    b_body = {**same_shots, "model_id": "wan27-720p-fixture"}
    # The new contract is dark by default. The fixture is separately gated.
    assert w.client.post(prefix, json=a_body, headers=OWNER_H).status_code == 422
    monkeypatch.setenv("ENABLE_V51_LONG_VIDEO_MODEL_QUOTES", "true")
    monkeypatch.setenv("ENABLE_V51_LONG_VIDEO_FIXTURE_MODEL", "true")
    assert w.client.post(prefix, json=b_body, headers=OWNER_H).status_code == 422

    # Inject only the independently already-verified Dev permit; API and storage
    # code, owner checks, canonical digest, approval and ledger are real.
    def permit(request):
        approve_path = request.url.path.endswith("/approve")
        qid = request.url.path.split("/")[-2] if approve_path else None
        return DevQuotePermit("approve" if approve_path else "mint", PROJECT, OWNER, qid,
                              datetime.now(timezone.utc) + timedelta(minutes=5))
    monkeypatch.setattr(routes, "dev_quote_request_permit", permit)
    # ChatGPT re-review R2-L1: the route gate trusts a Dev permit only in exact
    # Dev quote mode with intake paused "true", as the middleware issues it.
    import api_access
    monkeypatch.setattr(api_access, "_dev_quote_permit", lambda request, **_k: permit(request))
    monkeypatch.setenv("ENABLE_V501_DEV_QUOTE_ONLY", "true")
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")

    a = w.client.post(prefix, json=a_body, headers=OWNER_H)
    b = w.client.post(prefix, json=b_body, headers=OWNER_H)
    assert a.status_code == b.status_code == 201, (a.text, b.text)
    a, b = a.json(), b.json()
    assert a["estimated_cents"] == b["estimated_cents"] == 600
    assert a["resolution"] == b["resolution"] == "720p"
    assert a["endpoint_id"] == FAL_WAN26_ENDPOINT and b["endpoint_id"] == FAL_WAN27_FIXTURE_ENDPOINT
    assert a["quote_digest"] != b["quote_digest"]
    before = w.jobs.snapshot()
    b_url = prefix + "/" + b["quote_id"] + "/approve"
    assert w.client.post(b_url, json={"quote_digest": a["quote_digest"]}, headers=OWNER_H).status_code == 422
    assert w.jobs.snapshot() == before and money(w.jobs) == (0, 0, 0, 0) and not w.sends()
    assert w.client.post(b_url, json={"quote_digest": b["quote_digest"]}, headers=OTHER_H).status_code == 403
    monkeypatch.setenv("ENABLE_V51_LONG_VIDEO_FIXTURE_MODEL", "false")
    assert w.client.post(b_url, json={"quote_digest": b["quote_digest"]}, headers=OWNER_H).status_code == 403
    assert w.jobs.snapshot() == before
    monkeypatch.setenv("ENABLE_V51_LONG_VIDEO_FIXTURE_MODEL", "true")
    approved = w.client.post(b_url, json={"quote_digest": b["quote_digest"]}, headers=OWNER_H)
    assert approved.status_code == 200 and approved.json()["quote_digest"] == b["quote_digest"]
    w.quote = b
    assert money(w.jobs) == (0, 600, 0, 60)

    # The approved fixture cannot be handed to the real paid adapter.
    conf = hosted.role_config("worker", w.role_env("worker"))
    with pytest.raises(hosted.HostedHeld, match="model_not_enabled_for_fal"):
        hosted.approved_quote(w.jobs, replace(conf, provider="fal"))

    # Persist one accepted request, then simulate a process restart.
    kwargs = {"env": w.role_env("worker")}
    local_provider = providers.SyntheticShotProvider(w.sources, clock=worker.utc_now)
    assert worker.worker_step(conf, w.jobs, w.sources, w.container, local_provider, **kwargs)["state"] == "submitted"
    assert len(w.sends()) == 1  # The restart polls this request, it never sends it again.
    w.restart()
    assert w.run("worker")["state"] == "shots_complete"
    assert len(w.sends()) == 6 and len({row["attemptId"] for row in w.sends()}) == 6
    assert all(row["modelEndpoint"] == FAL_WAN27_FIXTURE_ENDPOINT and row["resolution"] == "720p" for row in w.sends())

    correct = providers.SyntheticSettlementEvidence(w.sources, clock=worker.utc_now)

    class SameCostWrongEndpoint:
        def captures(self, **kwargs):
            req, bill = correct.captures(**kwargs)
            event = bill["pages"][0]["response"]["billing_events"][0]
            assert event["cost_total"] == 1.0
            event["endpoint_id"] = FAL_WAN26_ENDPOINT
            return req, bill

    before = w.jobs.snapshot()
    settled_cfg = hosted.role_config("settlement", w.role_env("settlement"))
    refused = worker.settlement_step(settled_cfg, w.jobs, SameCostWrongEndpoint())
    assert refused["state"] == "held" and refused["reason"] == "verified_charge_required"
    assert w.jobs.snapshot() == before and money(w.jobs) == (0, 600, 0, 60)
    assert w.run("settlement")["state"] == "all_settled"
    final = w.jobs.snapshot()
    assert w.run("settlement")["state"] == "all_settled"
    assert w.jobs.snapshot() == final and money(w.jobs) == (600, 0, 60, 0)
