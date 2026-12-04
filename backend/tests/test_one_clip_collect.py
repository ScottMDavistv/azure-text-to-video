"""R4 A20.2: collect-only recovery never sends a Fal request and stores only the A10 bytes."""
import ast
import hashlib
import pathlib
import subprocess

import pytest
from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError

import fal_one_clip
import one_clip_collect as collect
from one_clip_collect import CollectHeld, collect_pilot_clip
from one_clip_fixtures import context
from storage import PrivateOneClipWriter

BACKEND = pathlib.Path(__file__).resolve().parents[1]
CLEAN_ENV = {"ENABLE_ONE_CLIP_COLLECT": "true"}


class Container:
    def __init__(self):
        self.data = None
        self.writes = 0

    def get_container_properties(self):
        return {"public_access": None}

    def get_blob_client(self, name):
        self.name = name
        return self

    def upload_blob(self, data, **kwargs):
        assert kwargs["overwrite"] is False
        self.upload_attempts = getattr(self, "upload_attempts", 0) + 1
        if self.data is not None:
            raise ResourceExistsError("exists")
        self.data = data
        self.writes += 1

    def download_blob(self):
        if self.data is None:
            err = ResourceNotFoundError("missing")
            err.error_code = getattr(self, "missing_code", "BlobNotFound")
            raise err
        return self

    def chunks(self):
        yield self.data


class Cdn:
    """Stands in for *.fal.media. Records every GET; refuses any other verb."""
    def __init__(self, data, status=200):
        self.data = data
        self.status_code = status
        self.calls = []

    def get(self, url, **kwargs):
        assert kwargs["allow_redirects"] is False
        assert "headers" not in kwargs or "Authorization" not in kwargs["headers"]
        self.calls.append(url)
        return self

    @property
    def headers(self):
        return {"Content-Type": "video/mp4", "Content-Length": str(len(self.data))}

    def iter_content(self, **kwargs):
        yield self.data

    def close(self):
        pass


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    path = tmp_path_factory.mktemp("collect") / "wan-shape.mp4"
    subprocess.run(["/usr/bin/ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                    "color=c=blue:s=1280x720:r=30:d=5", "-f", "lavfi", "-i", "sine=d=5:r=44100",
                    "-vf", "setsar=0", "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(path)], check=True, timeout=60,
                   capture_output=True, env={"PATH": "/usr/bin:/bin"})
    return path.read_bytes()


@pytest.fixture
def pilot_state(monkeypatch, clip):
    """Reproduce the A10 end state: one POST, intent submitted, reservation fenced,
    job processing, no stored artifact (the worker had no writer)."""
    args, wire = context(monkeypatch)
    args.update(artifact_writer=None, media_session=None)
    assert fal_one_clip.process_one_clip(**args)["status"] == "awaiting_private_validation"
    assert sum(c[0] == "POST" for c in wire.calls) == 1
    pilot = {"job_id": args["job_id"], "project_id": args["project_id"], "owner_id": args["owner_id"],
             "request_id": wire.rid, "sha256": hashlib.sha256(clip).hexdigest(), "bytes": len(clip)}

    def forbid(*a, **k):
        raise AssertionError("collect must never build a Fal client or submit")

    monkeypatch.setattr(fal_one_clip.FalQueueClient, "__init__", forbid)
    monkeypatch.setattr(fal_one_clip, "submit_once", forbid)
    return args, wire, pilot


def run(args, pilot, **extra):
    container = extra.pop("container", None) or Container()
    result = collect_pilot_clip(
        enabled=True, jobs_table=args["jobs_table"], finance_table=args["finance_table"],
        submission_table=args["submission_table"], authorize_job=args["authorize_job"],
        artifact_writer=PrivateOneClipWriter(container), environ=extra.pop("environ", CLEAN_ENV),
        pilot=pilot, **extra)
    return result, container


def test_cdn_collect_stores_exact_a10_bytes_with_no_fal_request(pilot_state, clip):
    args, wire, pilot = pilot_state
    calls = len(wire.calls)
    cdn = Cdn(clip)
    result, container = run(args, pilot, source="fal-cdn",
                            media_url="https://v3b.fal.media/files/fixture.mp4", media_session=cdn)
    assert result["status"] == "awaiting_verified_charge"
    assert len(wire.calls) == calls  # not one Fal API call of any kind
    assert len(cdn.calls) == 1 and container.writes == 1 and container.data == clip
    row = args["jobs_table"].rows["video", pilot["job_id"]]
    assert row["artifactSource"] == "fal-cdn"
    assert row["artifactSha256"] == pilot["sha256"] and row["artifactProfile"] == fal_one_clip.PROFILE
    assert row["billingStatus"] == "awaiting_verified_charge"
    assert row["artifactPixelAspect"] == "unsignalled-1280x720"


def test_owner_collected_copy_needs_no_network(pilot_state, clip, tmp_path):
    args, wire, pilot = pilot_state
    copy = tmp_path / "r3-a10-paid.mp4"
    copy.write_bytes(clip)
    result, container = run(args, pilot, source="owner-collected", owner_file=str(copy))
    assert result["status"] == "awaiting_verified_charge"
    assert args["jobs_table"].rows["video", pilot["job_id"]]["artifactSource"] == "owner-collected"


def test_rerun_after_storage_verifies_and_never_stores_twice(pilot_state, clip, tmp_path):
    args, wire, pilot = pilot_state
    copy = tmp_path / "c.mp4"
    copy.write_bytes(clip)
    _, container = run(args, pilot, source="owner-collected", owner_file=str(copy))
    again, _ = run(args, pilot, source="owner-collected", owner_file=str(copy), container=container)
    assert again["event"] == "one_clip_collect_already_stored" and container.writes == 1


@pytest.mark.parametrize("mutate", ["one_byte", "truncated", "other_clip"])
def test_bytes_that_differ_from_the_evidence_are_never_stored(pilot_state, clip, mutate, tmp_path):
    args, wire, pilot = pilot_state
    data = {"one_byte": clip[:-1] + bytes([clip[-1] ^ 1]), "truncated": clip[:-10],
            "other_clip": clip[::-1]}[mutate]
    with pytest.raises(CollectHeld):
        run(args, pilot, source="fal-cdn", media_url="https://v3b.fal.media/x.mp4", media_session=Cdn(data))
    assert "blobName" not in args["jobs_table"].rows["video", pilot["job_id"]]


@pytest.mark.parametrize("url", ["https://queue.fal.run/wan/v2.6/requests/x", "http://v3b.fal.media/x.mp4",
                                 "https://evil.example/x.mp4", "https://fal.media.evil.example/x.mp4"])
def test_only_allowlisted_media_urls_are_fetched(pilot_state, clip, url):
    args, wire, pilot = pilot_state
    cdn = Cdn(clip)
    with pytest.raises(CollectHeld):
        run(args, pilot, source="fal-cdn", media_url=url, media_session=cdn)
    assert cdn.calls == []


@pytest.mark.parametrize("name", ["FAL_KEY", "ENABLE_PAID_FAL_WORKER", "ENABLE_FAL_ONE_CLIP",
                                  "ENABLE_LIVE_VIDEO_RENDERING"])
def test_refuses_to_run_with_a_render_key_or_paid_switch(pilot_state, clip, name, tmp_path):
    args, wire, pilot = pilot_state
    with pytest.raises(CollectHeld, match="render key or paid switch"):
        run(args, pilot, source="owner-collected", owner_file=str(tmp_path / "x"),
            environ={**CLEAN_ENV, name: "anything"})


def test_disabled_by_default(pilot_state):
    args, wire, pilot = pilot_state
    with pytest.raises(CollectHeld, match="disabled"):
        run(args, pilot, source="owner-collected", owner_file="x", environ={})


def test_wrong_request_id_is_refused(pilot_state, clip, tmp_path):
    args, wire, pilot = pilot_state
    copy = tmp_path / "c.mp4"
    copy.write_bytes(clip)
    with pytest.raises(CollectHeld, match="not the A10 request"):
        run(args, {**pilot, "request_id": "01a2348b-0000-0000-0000-000000000000"},
            source="owner-collected", owner_file=str(copy))


def test_unfenced_reservation_is_refused(pilot_state, clip, tmp_path):
    args, wire, pilot = pilot_state
    row = args["finance_table"].rows[("render-finance-v1", "reservation:" + pilot["job_id"])]
    row.pop("submissionFence")
    copy = tmp_path / "c.mp4"
    copy.write_bytes(clip)
    with pytest.raises(CollectHeld, match="fenced"):
        run(args, pilot, source="owner-collected", owner_file=str(copy))


def test_unresolved_intent_is_refused(pilot_state, clip, tmp_path):
    args, wire, pilot = pilot_state
    intent = args["submission_table"].rows[("fal-submission-intents", pilot["job_id"])]
    intent["state"] = "pending"
    copy = tmp_path / "c.mp4"
    copy.write_bytes(clip)
    with pytest.raises(CollectHeld):
        run(args, pilot, source="owner-collected", owner_file=str(copy))


def test_collect_module_never_references_submission_code():
    tree = ast.parse((BACKEND / "one_clip_collect.py").read_text())
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {
        a.attr for a in ast.walk(tree) if isinstance(a, ast.Attribute)} | {
        alias.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for alias in n.names}
    assert not names & {"FalQueueClient", "submit_once", "submit", "process_one_clip", "post"}


def test_pinned_pilot_matches_the_a10_evidence():
    assert collect.PILOT == {
        "job_id": "bedab896-f256-52ca-a017-7231c9c48009",
        "project_id": "05b384c7-aa3f-5954-80fb-0398e3bc0aa8",
        "owner_id": "ab8fe50e-915b-523f-b883-e409d87c0ce6",
        "request_id": "01a2348b-600e-7841-8444-4b142760b780",
        "sha256": "a9ab75e4b8f2df079b2f1f05bb3f32da8f66e9454ef45027b305b721d3a9d88f",
        "bytes": 979963,
    }


# --- collect job template and CLI ---------------------------------------------

import json
import shutil

INFRA = BACKEND.parent / "infra"


def compiled_collect_template(**params):
    if not shutil.which("bicep"):
        pytest.skip("bicep CLI unavailable")
    out = subprocess.run(["bicep", "build", str(INFRA / "one-clip-collect-job.bicep"), "--stdout"],
                         check=True, capture_output=True, text=True, timeout=120).stdout
    return json.loads(out)


def test_collect_template_has_no_render_key_or_paid_switch():
    source = (INFRA / "one-clip-collect-job.bicep").read_text()
    text = json.dumps(compiled_collect_template())
    for forbidden in ("FAL_KEY", "fal-api-key", "falKeySecretUri", "ENABLE_PAID_FAL_WORKER",
                      "ENABLE_FAL_ONE_CLIP", "ENABLE_LIVE_VIDEO_RENDERING",
                      "ACKNOWLEDGE_PROVIDER_BILLING_RISK", "one_clip_pilot_cli", "pilotIdentityName"):
        assert forbidden not in text
    assert "'one_clip_collect_cli.py'\n            '--check'" in source
    assert "replicaRetryLimit: 0" in source and "parallelism: 1" in source
    assert "param enableOneClipCollect string = 'false'" in source
    assert "triggerType: 'Manual'" in source


def test_collect_template_binds_identity_targets_digest_and_secret():
    source = (INFRA / "one-clip-collect-job.bicep").read_text()
    # Dedicated identity created here; no caller-chosen identity, image, env or storage.
    assert "name: 'id-textvideo-oneclip-collect'" in source
    params = {line.split()[1] for line in source.splitlines() if line.startswith("param ")}
    assert params == {"location", "useMediaUrlSecret", "enableOneClipCollect"}
    for fixed in ("var environmentName = 'cae-textvideo-dev'", "var storageAccountName = 'sttextvideo1794671698'",
                  "var blobContainerName = 'oneclip-pilot'", "var vaultName = 'kv-textvideo-1794671698'",
                  "var mediaUrlSecretName = 'one-clip-collect-media-url'",
                  "var reviewedImageDigest = 'UNREVIEWED'"):
        assert fixed in source, fixed
    # Fails closed until a reviewed commit sets the digest.
    assert "= if (digestIsHex)" in source and "NOT_DEPLOYED_IMAGE_DIGEST_NOT_REVIEWED" in source
    # Roles: one container, one table, the one secret (only if used), registry pull. Never the render key.
    for scope in ("scope: pilotContainer", "scope: jobsTable", "scope: mediaUrlSecret", "scope: registry"):
        assert scope in source
    assert "scope: vault\n" not in source and "fal-api-key" not in source
    assert "keyVaultUrl: '${vault.properties.vaultUri}secrets/${mediaUrlSecretName}'" in source


def test_collect_cli_check_makes_no_network_call(monkeypatch, capsys):
    import one_clip_collect_cli as cli
    monkeypatch.delenv("FAL_KEY", raising=False)
    monkeypatch.setattr(cli, "production_deps", lambda: (_ for _ in ()).throw(AssertionError("no deps in check")))
    assert cli.main([]) == cli.EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["service"] == "one-clip-collect" and out["pilot_request"] == collect.PILOT["request_id"]


@pytest.mark.parametrize("argv", [["--collect-only"], ["--collect-only", "--source", "owner-collected"],
                                  ["--collect-only", "--source", "fal-cdn", "--owner-file", "x"],
                                  ["--collect-only", "--source", "bogus"], ["--run"]])
def test_collect_cli_usage_errors_are_fixed_lines(argv, capsys):
    import one_clip_collect_cli as cli
    try:
        code = cli.main(argv)
    except SystemExit as exit_:
        code = exit_.code
    assert code == cli.EXIT_USAGE
    out = capsys.readouterr().out
    assert json.loads(out)["status"] == "held" and "bogus" not in out


# --- B4 pre-review follow-ups --------------------------------------------------

def test_pilot_is_read_at_call_time(monkeypatch, pilot_state, clip, tmp_path):
    args, wire, pilot = pilot_state
    monkeypatch.setattr(collect, "PILOT", pilot)
    copy = tmp_path / "c.mp4"
    copy.write_bytes(clip)
    result = collect_pilot_clip(enabled=True, source="owner-collected", owner_file=str(copy),
                                jobs_table=args["jobs_table"], finance_table=args["finance_table"],
                                submission_table=args["submission_table"],
                                authorize_job=args["authorize_job"],
                                artifact_writer=PrivateOneClipWriter(Container()), environ=CLEAN_ENV)
    assert result["status"] == "awaiting_verified_charge"


def _cli_env(monkeypatch, pilot, url=None):
    monkeypatch.setattr(collect, "PILOT", pilot)
    monkeypatch.setenv("ENABLE_ONE_CLIP_COLLECT", "true")
    for name in ("ENABLE_FAL_ONE_CLIP", "ENABLE_PAID_FAL_WORKER", "FAL_KEY", "FAL_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    if url:
        monkeypatch.setenv("ONE_CLIP_COLLECT_MEDIA_URL", url)


def _deps(args):
    return {"jobs_table": args["jobs_table"], "finance_table": args["finance_table"],
            "submission_table": args["submission_table"], "authorize_job": args["authorize_job"],
            "artifact_writer": PrivateOneClipWriter(Container())}


def test_cli_cdn_success_path_and_url_never_printed(monkeypatch, pilot_state, clip):
    import one_clip_collect_cli as cli
    import requests
    args, wire, pilot = pilot_state
    secret_url = "https://v3b.fal.media/files/SECRET-TOKEN/clip.mp4"
    _cli_env(monkeypatch, pilot, secret_url)
    cdn = Cdn(clip)
    result = cli.collect("fal-cdn", deps=_deps(args), session_factory=lambda: cdn)
    assert result == {"status": "awaiting_verified_charge", "event": "one_clip_artifact_verified", "outcome": "fresh"}
    assert cdn.calls == [secret_url] and "SECRET" not in json.dumps(result)


def test_cli_cdn_mismatch_reaches_the_byte_check(monkeypatch, pilot_state, clip):
    import one_clip_collect_cli as cli
    import requests
    args, wire, pilot = pilot_state
    _cli_env(monkeypatch, pilot, "https://v3b.fal.media/files/SECRET-TOKEN/clip.mp4")
    cdn = Cdn(clip[:-1])
    result = cli.collect("fal-cdn", deps=_deps(args), session_factory=lambda: cdn)
    assert result["status"] == "held" and "A10 evidence" in result["reason"]
    assert len(cdn.calls) == 1 and "SECRET" not in json.dumps(result)


@pytest.mark.parametrize("env", [{"FAL_KEY": ""}, {"FAL_API_KEY": "x"},
                                 {"ENABLE_PAID_STUDIO_REQUESTS": "true"}])
def test_any_render_key_presence_refuses(pilot_state, env, tmp_path):
    args, wire, pilot = pilot_state
    with pytest.raises(CollectHeld, match="render key or paid switch"):
        run(args, pilot, source="owner-collected", owner_file=str(tmp_path / "x"),
            environ={**CLEAN_ENV, **env})


def test_already_stored_rechecks_reservation_and_refuses_after_settlement(pilot_state, clip, tmp_path):
    args, wire, pilot = pilot_state
    copy = tmp_path / "c.mp4"
    copy.write_bytes(clip)
    _, container = run(args, pilot, source="owner-collected", owner_file=str(copy))
    reservation = args["finance_table"].rows[("render-finance-v1", "reservation:" + pilot["job_id"])]
    reservation["state"] = "settled"
    with pytest.raises(CollectHeld, match="fenced A10 reservation"):
        run(args, pilot, source="owner-collected", owner_file=str(copy), container=container)




# --- ChatGPT re-review R4-14: bounded, link-free, non-blocking owner-file read --
import os
from one_clip_collect import CollectSourceGap, _read_owner_file


def _pilot_for(data):
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def test_owner_file_read_refuses_a_fifo_without_blocking(tmp_path):
    fifo = tmp_path / "clip.mp4"
    os.mkfifo(fifo)
    with pytest.raises(CollectSourceGap):
        _read_owner_file(str(fifo), {"bytes": 10, "sha256": "0" * 64})


def test_owner_file_read_refuses_a_link_in_a_parent_directory(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "clip.mp4").write_bytes(b"x" * 10)
    (tmp_path / "linked").symlink_to(real, target_is_directory=True)
    with pytest.raises(CollectSourceGap, match="no links"):
        _read_owner_file(str(tmp_path / "linked" / "clip.mp4"), _pilot_for(b"x" * 10))


def test_owner_file_read_refuses_relative_paths_and_wrong_size_before_reading(tmp_path, monkeypatch):
    (tmp_path / "clip.mp4").write_bytes(b"x" * 11)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(CollectSourceGap, match="absolute"):
        _read_owner_file("clip.mp4", _pilot_for(b"x" * 11))
    with pytest.raises(CollectSourceGap, match="size"):
        _read_owner_file(str(tmp_path / "clip.mp4"), _pilot_for(b"x" * 10))


def test_owner_file_read_accepts_the_exact_file(tmp_path):
    (tmp_path / "clip.mp4").write_bytes(b"y" * 12)
    assert _read_owner_file(str(tmp_path / "clip.mp4"), _pilot_for(b"y" * 12)) == b"y" * 12


# --- ChatGPT re-review R4-06: owner-file collect bound to exact targets ---------
import base64 as _b64
import json as _json
import one_clip_collect_cli as _cli

OWNER_OID = "d707e5a8-c225-40f3-a3c2-978ab90114b7"


class _Cred:
    def __init__(self, oid, tid="773e9051-c546-4b75-9432-90f4f8242660"):
        body = _b64.urlsafe_b64encode(_json.dumps({"oid": oid, "tid": tid}).encode()).decode().rstrip("=")
        self.token = "e30." + body + ".sig"

    def get_token(self, scope):
        assert scope == "https://storage.azure.com/.default"
        return type("T", (), {"token": self.token})()


def test_owner_file_deps_bind_principal_and_targets(pilot_state):
    args, _, _ = pilot_state
    deps = _cli.owner_file_deps(OWNER_OID, environ={}, credential=_Cred(OWNER_OID),
                                clients=(args["jobs_table"], Container()))
    assert set(deps) == {"jobs_table", "finance_table", "submission_table", "authorize_job",
                         "artifact_writer"}
    assert _cli.OWNER_COLLECT_TARGET == {"account": "sttextvideo1794671698", "table": "VideoJobs",
                                         "container": "oneclip-pilot"}


@pytest.mark.parametrize("oid,cred_oid,env,reason", [
    (OWNER_OID, "00000000-0000-0000-0000-000000000001", {}, "not the approved owner"),
    # Pre-review M-4: a signed-in user who types their OWN id is still refused.
    ("00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-000000000001", {},
     "not the approved owner"),
    ("not-a-uuid", OWNER_OID, {}, "principal required"),
    (OWNER_OID, OWNER_OID, {"AZURE_STORAGE_ACCOUNT": "stother"}, "differs"),
    (OWNER_OID, OWNER_OID, {"AZURE_JOBS_TABLE": "OtherJobs"}, "differs"),
    (OWNER_OID, OWNER_OID, {"AZURE_BLOB_CONTAINER": "videos"}, "differs"),
])
def test_owner_file_deps_refuse_drift_before_any_storage_client(oid, cred_oid, env, reason):
    with pytest.raises(collect.CollectHeld, match=reason):
        _cli.owner_file_deps(oid, environ=env, credential=_Cred(cred_oid),
                             clients=(object(), object()))


def test_owner_collected_cli_requires_the_principal(capsys):
    code = _cli.main(["--collect-only", "--source", "owner-collected", "--owner-file", "/x.mp4"])
    assert code == _cli.EXIT_USAGE
    assert "principal" in _json.loads(capsys.readouterr().out)["reason"]


def test_lost_blob_write_ack_is_resolved_by_reading_the_blob_back(pilot_state, clip, tmp_path):
    # The upload commits but its reply is lost: the writer reads the exact
    # blob back, verifies bytes and hash, and records the row. One write only.
    args, wire, pilot = pilot_state
    copy = tmp_path / "clip.mp4"
    copy.write_bytes(clip)
    container = Container()
    container.lost = True
    result, _ = run(args, pilot, source="owner-collected", owner_file=str(copy), container=container)
    assert result["status"] == "awaiting_verified_charge" and container.writes == 1
    container.lost = False
    again, _ = run(args, pilot, source="owner-collected", owner_file=str(copy), container=container)
    assert again["event"] == "one_clip_collect_already_stored" and container.writes == 1
    assert sum(c[0] == "POST" for c in wire.calls) == 1


def test_lost_row_write_ack_is_uncertain_then_reads_back_as_already_stored(pilot_state, clip, tmp_path):
    from azure.core.exceptions import ServiceResponseError
    args, wire, pilot = pilot_state
    copy = tmp_path / "clip.mp4"
    copy.write_bytes(clip)
    container = Container()
    table = args["jobs_table"]
    original = table.update_entity

    def lose_ack(*a, **k):
        original(*a, **k)            # the row update commits ...
        raise ServiceResponseError("synthetic lost acknowledgement")   # ... the reply is lost
    table.update_entity = lose_ack
    try:
        with pytest.raises(collect.CollectHeld, match="uncertain"):
            run(args, pilot, source="owner-collected", owner_file=str(copy), container=container)
    finally:
        table.update_entity = original
    result, _ = run(args, pilot, source="owner-collected", owner_file=str(copy), container=container)
    assert result["event"] == "one_clip_collect_already_stored" and container.writes == 1
    assert sum(c[0] == "POST" for c in wire.calls) == 1



def test_approved_owner_is_pinned_next_to_the_pilot():
    assert collect.APPROVED_OWNER_OID == OWNER_OID


# --- ChatGPT re-review 2, R4-13: one paid-off predicate everywhere ----------

import worker_readiness as _wr
import one_clip_collect_cli as _cli

_EVERY_PAID_NAME = (_wr.SETTLEMENT_PROHIBITED_SWITCHES + _wr.SETTLEMENT_PROHIBITED_CREDENTIALS
                    + _wr.SETTLEMENT_PROVIDER_SETTINGS)


def _clean(monkeypatch):
    for name in _EVERY_PAID_NAME:
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize('name', _wr.SETTLEMENT_PROVIDER_SETTINGS)
@pytest.mark.parametrize('value', ['fal', 'FAL', ' disabled', 'true'])
def test_each_provider_setting_holds_collect_check_and_settlement(monkeypatch, name, value):
    _clean(monkeypatch)
    monkeypatch.setenv('ENABLE_ONE_CLIP_COLLECT', 'true')
    monkeypatch.setenv(name, value)
    assert _wr.paid_off_violations() == [name]
    with pytest.raises(CollectHeld):
        collect.preflight()
    report = _cli.check()
    assert report['render_provider_set'] and not report['paid_off']
    monkeypatch.setenv('ENABLE_ONE_CLIP_SETTLEMENT', 'true')
    monkeypatch.setenv('AZURE_STORAGE_ACCOUNT', 'acct')
    status = _wr.one_clip_readiness('settlement', read_keys=('b-key', 'r-key'))
    assert status['checks']['render_provider_disabled'] is False and not status['ready_for_live_execution']


@pytest.mark.parametrize('value', ['', 'disabled'])
@pytest.mark.parametrize('name', _wr.SETTLEMENT_PROVIDER_SETTINGS)
def test_provider_setting_absent_empty_or_disabled_is_paid_off(monkeypatch, name, value):
    _clean(monkeypatch)
    monkeypatch.setenv(name, value)
    assert _wr.paid_off_violations() == []


@pytest.mark.parametrize('name', _EVERY_PAID_NAME)
def test_collect_check_and_preflight_agree_for_every_name(monkeypatch, name):
    _clean(monkeypatch)
    monkeypatch.setenv('ENABLE_ONE_CLIP_COLLECT', 'true')
    monkeypatch.setenv(name, 'x')
    assert _cli.check()['paid_off'] is False
    with pytest.raises(CollectHeld):
        collect.preflight()
    monkeypatch.delenv(name)
    assert _cli.check()['paid_off'] is True
    collect.preflight()


# --- ChatGPT re-review 2, R4-06 (credential part): later tokens are re-checked --

class _SwitchingCred:
    """First token is the owner's; later tokens belong to someone else."""

    def __init__(self):
        self.calls = 0

    def get_token(self, *scopes, **kwargs):
        self.calls += 1
        return _Cred(OWNER_OID if self.calls == 1 else "00000000-0000-0000-0000-000000000009") \
            .get_token("https://storage.azure.com/.default")


def test_clients_receive_the_bound_credential_and_every_token_is_rechecked(monkeypatch):
    seen = {}

    class _Svc:
        def __init__(self, *a, credential=None, **k):
            seen.setdefault("creds", []).append(credential)

        def get_table_client(self, name):
            return object()

        def get_container_client(self, name):
            return object()
    import azure.data.tables as _t
    import azure.storage.blob as _b
    monkeypatch.setattr(_t, "TableServiceClient", _Svc)
    monkeypatch.setattr(_b, "BlobServiceClient", _Svc)
    import deadline_send                          # A20.5 review 7: the Tables client is built by the guard factory
    monkeypatch.setattr(deadline_send, "guarded_table_client",
                        lambda *, endpoint, table_name, credential, inner_transport=None:
                        seen.setdefault("creds", []).append(credential) or object())
    monkeypatch.setattr(_cli, "membership_authorizer", lambda jobs: None, raising=False)
    import one_clip_pilot_cli
    monkeypatch.setattr(one_clip_pilot_cli, "membership_authorizer", lambda jobs: None)
    inner = _SwitchingCred()
    _cli.owner_file_deps(OWNER_OID, environ={}, credential=inner)
    assert len(seen["creds"]) == 2
    for cred in seen["creds"]:
        assert cred is not inner and isinstance(cred, _cli._OwnerBoundCredential)
        with pytest.raises(collect.CollectHeld, match="not the approved owner"):
            cred.get_token("https://storage.azure.com/.default")


# --- B7: tenant binding and the read-only --preflight mode -------------------

def test_a_token_from_another_tenant_is_refused(pilot_state):
    with pytest.raises(collect.CollectHeld, match="not the approved tenant"):
        _cli.owner_file_deps(OWNER_OID, environ={},
                             credential=_Cred(OWNER_OID, tid="00000000-0000-0000-0000-0000000000aa"),
                             clients=(object(), object()))


def test_default_cli_credential_is_pinned_to_the_approved_tenant(monkeypatch):
    seen = {}

    class _Cli:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        def get_token(self, scope):
            return _Cred(OWNER_OID).get_token(scope)
    import azure.identity
    monkeypatch.setattr(azure.identity, "AzureCliCredential", _Cli)
    import one_clip_pilot_cli
    monkeypatch.setattr(one_clip_pilot_cli, "membership_authorizer", lambda jobs: None)
    _cli.owner_file_deps(OWNER_OID, environ={}, clients=(object(), object()))
    assert seen == {"tenant_id": collect.APPROVED_TENANT_ID}


def test_preflight_runs_every_read_check_and_writes_nothing(pilot_state, clip, tmp_path):
    args, wire, pilot = pilot_state
    copy = tmp_path / "c.mp4"
    copy.write_bytes(clip)
    before = {k: dict(v) for k, v in args["jobs_table"].rows.items()}
    calls = len(wire.calls)
    result, container = run(args, pilot, source="owner-collected", owner_file=str(copy), dry_run=True)
    assert result == {"status": "preflight_ok", "event": "one_clip_collect_preflight_ok", "target": "absent",
                      "container_read": "ok"}
    assert container.writes == 0 and container.data is None
    assert {k: dict(v) for k, v in args["jobs_table"].rows.items()} == before
    assert len(wire.calls) == calls
    # The real collect still works afterwards.
    stored, _ = run(args, pilot, source="owner-collected", owner_file=str(copy), container=container)
    assert stored["status"] == "awaiting_verified_charge"


def test_preflight_holds_on_a_public_container_or_wrong_bytes(pilot_state, clip, tmp_path):
    args, _, pilot = pilot_state
    copy = tmp_path / "c.mp4"
    copy.write_bytes(clip)
    public = Container()
    public.get_container_properties = lambda: {"public_access": "blob"}
    with pytest.raises(collect.CollectHeld, match="not verifiably private"):
        run(args, pilot, source="owner-collected", owner_file=str(copy), dry_run=True, container=public)
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(clip[:-1] + bytes([clip[-1] ^ 1]))
    with pytest.raises(collect.CollectHeld):
        run(args, pilot, source="owner-collected", owner_file=str(bad), dry_run=True)


def test_preflight_cli_mode_passes_dry_run(monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(_cli, "collect", lambda *a, **k: seen.update(k) or {"status": "preflight_ok",
                                                                         "event": "x"})
    code = _cli.main(["--preflight", "--source", "owner-collected", "--owner-file", "/x.mp4",
                      "--principal-oid", OWNER_OID])
    assert code == 0 and seen["dry_run"] is True



# --- B7 review: B7-05 target blob in preflight; B7-06 overlapping collect ----

def test_preflight_reports_a_matching_unrecorded_blob_and_holds_on_a_conflict(pilot_state, clip, tmp_path):
    args, _, pilot = pilot_state
    copy = tmp_path / "c.mp4"
    copy.write_bytes(clip)
    matching = Container()
    matching.data = clip          # an earlier run stored it but never recorded blobName
    result, _ = run(args, pilot, source="owner-collected", owner_file=str(copy), dry_run=True, container=matching)
    assert result["target"] == "matching" and matching.writes == 0
    other = Container()
    other.data = clip[:-1] + bytes([clip[-1] ^ 1])
    with pytest.raises(collect.CollectHeld, match="different blob"):
        run(args, pilot, source="owner-collected", owner_file=str(copy), dry_run=True, container=other)


def test_an_overlapping_second_persist_of_the_same_artifact_changes_nothing(pilot_state, clip, tmp_path):
    from one_clip_media import persist_verified_bytes
    from fal_one_clip import binding
    args, _, pilot = pilot_state
    copy = tmp_path / "c.mp4"
    copy.write_bytes(clip)
    _, container = run(args, pilot, source="owner-collected", owner_file=str(copy))
    key = ("video", pilot["job_id"])
    before = dict(args["jobs_table"].rows[key])
    updates = {"n": 0}
    real = args["jobs_table"].update_entity

    def counting(**kwargs):
        updates["n"] += 1
        return real(**kwargs)
    args["jobs_table"].update_entity = counting
    # The second invocation had already passed the "not yet stored" read, so it reaches persist.
    result = persist_verified_bytes(job_id=pilot["job_id"], project_id=pilot["project_id"], owner_id=pilot["owner_id"],
                                    expected=binding(before), jobs_table=args["jobs_table"],
                                    authorize_job=args["authorize_job"], data=clip,
                                    writer=PrivateOneClipWriter(container), provider_file_size=len(clip),
                                    artifact_source="owner-collected")
    assert result["event"] == "one_clip_artifact_already_recorded"
    assert updates["n"] == 0 and container.writes == 1 and dict(args["jobs_table"].rows[key]) == before
    # Round 2, B7-06: no second upload is even attempted for an already-recorded artifact.
    assert container.upload_attempts == 1



# --- B7 review round 2: B7-05 missing container, B7-06 outcome labels --------

def test_preflight_holds_when_the_container_itself_is_missing(pilot_state, clip, tmp_path):
    args, _, pilot = pilot_state
    copy = tmp_path / "c.mp4"
    copy.write_bytes(clip)
    gone = Container()
    gone.missing_code = "ContainerNotFound"
    with pytest.raises(collect.CollectHeld):
        run(args, pilot, source="owner-collected", owner_file=str(copy), dry_run=True, container=gone)


def test_uncertain_outcome_points_to_read_only_reconciliation():
    assert "read-only preflight" in collect.OPERATOR_UNCERTAIN
    assert "Run collect again" not in collect.OPERATOR_UNCERTAIN


@pytest.mark.parametrize("event,outcome", [
    ("one_clip_artifact_verified", "fresh"),
    ("one_clip_artifact_already_recorded", "already_recorded"),
    ("one_clip_collect_already_stored", "already_recorded"),
    ("one_clip_collect_preflight_ok", "preflight_ok"),
])
def test_cli_result_names_the_outcome_and_keeps_the_target(monkeypatch, event, outcome):
    monkeypatch.setattr(collect, "preflight", lambda *a, **k: None)
    monkeypatch.setattr(collect, "collect_pilot_clip",
                        lambda **k: {"status": "x", "event": event, "target": "absent"})
    result = _cli.collect("owner-collected", "/x.mp4", deps={}, principal_oid=OWNER_OID, dry_run=True)
    assert result["outcome"] == outcome and result["target"] == "absent"


def test_cli_labels_an_uncertain_hold(monkeypatch):
    monkeypatch.setattr(collect, "preflight", lambda *a, **k: None)

    def uncertain(**k):
        raise collect.CollectHeld("Collect held; " + collect.OPERATOR_UNCERTAIN)
    monkeypatch.setattr(collect, "collect_pilot_clip", uncertain)
    result = _cli.collect("owner-collected", "/x.mp4", deps={}, principal_oid=OWNER_OID)
    assert result["status"] == "held" and result["outcome"] == "uncertain"


# --- B7 review round 3: B7-05 structured conflict, B7-06 post-write holds, B7-04 container read --

def test_conflict_hold_carries_a_structured_target(pilot_state, clip, tmp_path, monkeypatch):
    args, _, pilot = pilot_state
    copy = tmp_path / "c.mp4"
    copy.write_bytes(clip)
    other = Container()
    other.data = clip[:-1] + bytes([clip[-1] ^ 1])
    with pytest.raises(collect.CollectHeld) as info:
        run(args, pilot, source="owner-collected", owner_file=str(copy), dry_run=True, container=other)
    assert info.value.target == "conflict"
    monkeypatch.setattr(collect, "preflight", lambda *a, **k: None)

    def raising(**k):
        raise info.value
    monkeypatch.setattr(collect, "collect_pilot_clip", raising)
    result = _cli.collect("owner-collected", "/x.mp4", deps={}, principal_oid=OWNER_OID, dry_run=True)
    assert result["status"] == "held" and result["target"] == "conflict" and result["outcome"] == "held"


def test_a_typed_hold_after_a_possible_write_becomes_uncertain(pilot_state, clip, tmp_path):
    # Upload succeeds, then the credential refuses during the read-back.
    args, _, pilot = pilot_state
    copy = tmp_path / "c.mp4"
    copy.write_bytes(clip)

    class CredentialFailsAfterUpload(Container):
        def download_blob(self):
            if self.writes:
                raise collect.CollectHeld("Signed-in tenant is not the approved tenant")
            return super().download_blob()
    box = CredentialFailsAfterUpload()
    with pytest.raises(collect.CollectHeld) as info:
        run(args, pilot, source="owner-collected", owner_file=str(copy), container=box)
    assert box.writes == 1
    assert collect.OPERATOR_UNCERTAIN in str(info.value)


def test_a_typed_hold_before_any_write_stays_an_ordinary_hold(pilot_state, clip, tmp_path):
    args, _, pilot = pilot_state
    copy = tmp_path / "c.mp4"
    copy.write_bytes(clip)
    public = Container()
    public.get_container_properties = lambda: {"public_access": "blob"}
    with pytest.raises(collect.CollectHeld) as info:
        run(args, pilot, source="owner-collected", owner_file=str(copy), dry_run=True, container=public)
    assert collect.OPERATOR_UNCERTAIN not in str(info.value)


def test_preflight_reports_the_container_read_explicitly(pilot_state, clip, tmp_path):
    args, _, pilot = pilot_state
    copy = tmp_path / "c.mp4"
    copy.write_bytes(clip)
    result, _ = run(args, pilot, source="owner-collected", owner_file=str(copy), dry_run=True)
    assert result["container_read"] == "ok"
