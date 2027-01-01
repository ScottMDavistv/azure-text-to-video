"""Validate Dockerfile COPY payloads without building images or fetching inputs.

Set PACKAGING_AZURITE_BIN to an already installed Azurite executable for the
loopback API/worker journey. It runs in isolated Python subprocesses against
the separately staged API and worker payloads, not the backend source directory.
"""
import hashlib
import ast
from contextlib import contextmanager
import json
import os
from pathlib import Path
import runpy
import secrets
import shutil
import socket
import subprocess
import sys
import time
from base64 import b64encode
from uuid import uuid4

import pytest

BACKEND = Path(__file__).resolve().parents[1]
TEST = Path(__file__).resolve()
ACCOUNT = "packagingfixture"
TABLE = "PackagingJobs"
QUEUE = "packaging-synthetic"
CONTAINER = "packaging-private"
WORKER_DEFAULT = ["python", "worker_runtime.py", "--check"]


def instructions(dockerfile, instruction):
    lines = (line.split(None, 1) for line in dockerfile.read_text().splitlines())
    return [parts[1] for parts in lines if parts and parts[0].upper() == instruction]


# 5.4: patterns that Docker and Python read the same way; together every module except film_*.py and finishing_*.py
WORKER_SOURCES = ("[a-e]*.py", "fal_*.py", "finance_*.py", "financial_*.py", "first_*.py", "[g-z]*.py")


def payload(dockerfile):
    """Only accept the current flat COPY forms; don't silently skip new forms."""
    result = {}
    for copy in instructions(dockerfile, "COPY"):
        *sources, dest = copy.split()
        if copy == "v43_private_probe/ /app/v43_private_probe/":
            probe = BACKEND / "v43_private_probe"
            assert probe.is_dir() and not probe.is_symlink()
            for path in sorted(probe.iterdir()):
                if path.name == "__pycache__":
                    continue  # excluded by .dockerignore
                assert path.is_file() and not path.is_symlink()
                assert path.name == "SHA256SUMS" or path.name.endswith(".py")
                result[f"v43_private_probe/{path.name}"] = path
            continue
        assert dest in {".", "./"} and sources
        for source in sources:
            # R184 v3: the ledger client reads its contract file at import (one named data file)
            assert source in {"requirements.txt", "worker-requirements.lock", "*.py", "ledger_writer_protocol.json", *WORKER_SOURCES} or (
                source.endswith(".py") and source[:-3].isidentifier())
            matches = sorted(BACKEND.glob(source))
            assert matches, f"{dockerfile.name}: empty COPY source {source}"
            for path in matches:
                assert path.is_file() and not path.is_symlink()
                result[path.name] = path
    return result


def imports(path):
    for node in ast.walk(ast.parse(path.read_bytes(), filename=path.name)):
        if isinstance(node, ast.Import):
            yield from (name.name.split(".")[0] for name in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            yield node.module.split(".")[0]
        elif isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
            fn = node.func
            dynamic = (isinstance(fn, ast.Name) and fn.id in {"__import__", "import_module"}
                       or isinstance(fn, ast.Attribute) and fn.attr == "import_module")
            value = node.args[0].value
            if dynamic and isinstance(value, str):
                yield value.split(".")[0]


@pytest.mark.parametrize("recipe", ["Dockerfile", "Dockerfile.worker", "Dockerfile.writer"])
def test_runtime_imports_are_in_copy_payload(recipe):
    packaged = payload(BACKEND / recipe)
    entrypoint = {"Dockerfile": "main.py", "Dockerfile.worker": "worker_runtime.py",
                  "Dockerfile.writer": "ledger_writer_main.py"}[recipe]
    deps = "worker-requirements.lock" if recipe == "Dockerfile.worker" else "requirements.txt"
    assert {deps, entrypoint} <= packaged.keys()
    local_modules = {path.stem for path in BACKEND.glob("*.py")}
    missing = {(path.name, mod) for path in packaged.values() if path.suffix == ".py"
               for mod in imports(path) if mod in local_modules and mod + ".py" not in packaged}
    # 5.4: the patterns also bring the API's own two entry files, which no job starts (see the closure test below)
    api_only = {("main.py", "film_version_routes"), ("main.py", "film_override_routes"), ("main.py", "film_segment_routes"), ("main.py", "find_work"), ("long_video_routes.py", "film_version_routes"), ("long_video_routes.py", "film_segments")}
    assert missing == (api_only if recipe == "Dockerfile.worker" else set()), sorted(missing)


def test_worker_default_cannot_consume():
    dockerfile = BACKEND / "Dockerfile.worker"
    assert [json.loads(cmd) for cmd in instructions(dockerfile, "CMD")] == [WORKER_DEFAULT]
    assert not instructions(dockerfile, "ENTRYPOINT")
    assert {"worker_runtime.py", "synthetic_worker_cli.py", "synthetic_job_renderer.py"} <= payload(dockerfile).keys()


DIST = {"azure.core": "azure-core", "azure.data": "azure-data-tables", "azure.identity": "azure-identity",
        "azure.keyvault": "azure-keyvault-secrets",
        "azure.storage": None, "requests": "requests",
        "urllib3": "urllib3"}   # A20.5 round 9: deadline_send's first-write gate subclasses urllib3 connections


def worker_lock():
    lock = BACKEND / "worker-requirements.lock"
    return dict(line.split(" ")[0].split("==") for line in lock.read_text().splitlines()
                if line and not line.startswith(("#", " ")))


def test_worker_lock_covers_worker_imports_and_matches_api_pins():
    packaged = payload(BACKEND / "Dockerfile.worker")
    local = {path.stem for path in BACKEND.glob("*.py")}
    third, seen = set(), set()
    # Import closure of the worker's entrypoints, including imports inside functions.
    stack = ["worker_runtime", "synthetic_worker_cli", "budgeted_worker_service", "fal_auth_diagnostic",
             "one_clip_pilot_cli", "studio_vault_credentials", "studio_settlement_attempt",
             "studio_settlement_worker", "studio_vault_probe"]
    while stack:
        module = stack.pop()
        if module in seen:
            continue
        seen.add(module)
        path = packaged[module + ".py"]
        for node in ast.walk(ast.parse(path.read_bytes())):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import) else
                     [node.module] if isinstance(node, ast.ImportFrom) and node.module and not node.level else [])
            for name in names:
                top = name.split(".")[0]
                if top in local:
                    stack.append(top)
                elif top not in sys.stdlib_module_names:
                    third.add(".".join(name.split(".")[:2]) if top == "azure" else top)
    locked = worker_lock()
    for module in third:
        assert module in DIST, f"worker imports unlocked third-party module {module}"
        if DIST[module] is not None:
            assert DIST[module] in locked, f"worker lock is missing {DIST[module]}"
    for dist in ("azure-core", "azure-data-tables", "azure-identity", "azure-storage-blob",
                 "azure-storage-queue", "requests", "urllib3"):
        assert dist in locked
    api = dict(line.split("==") for line in (BACKEND / "requirements.txt").read_text().split()
               if "==" in line)
    api = {k.lower().replace("_", "-"): v for k, v in api.items()}
    assert {k: v for k, v in locked.items() if k in api} == {k: api[k] for k in locked if k in api}
    assert not {"fastapi", "uvicorn", "openai", "fal-client", "pydantic"} & locked.keys()


def test_worker_build_input_checker_accepts_committed_pins_and_refuses_drift(tmp_path):
    checker = runpy.run_path(str(BACKEND.parent / "scripts" / "check_worker_build_inputs.py"))
    lock = BACKEND / "worker-requirements.lock"
    pinned = (BACKEND / "Dockerfile.worker").read_text()
    # Preserve the base/dependency pins and the verified local wheel archive path.
    assert "@sha256:1475c4f5b6bcb7d35e57661d6f5d7429ec4041275633c15f2b49350ac898276d" in pinned
    assert pinned.count("/20261127T000000Z ") == 2 and "ffmpeg=7:5.1.9-0+deb12u1" in pinned
    # R184 v3 (12-19): re-pinned after adding the one COPY of ledger_writer_protocol.json; 5.4: without the versions code
    assert hashlib.sha256(pinned.encode()).hexdigest() == \
        "fd808f3682f2ee1a23de6f5e973db9be1f49377472e8dfa2c8dfbab14924738e"
    assert checker["problems"](BACKEND / "Dockerfile.worker", lock) == []
    bad_file = tmp_path / "Dockerfile.worker"
    digest = "@sha256:1475c4f5b6bcb7d35e57661d6f5d7429ec4041275633c15f2b49350ac898276d"
    for bad in (pinned.replace(digest, ""), pinned.replace(digest, "@sha256:UNRESOLVED_BASE_DIGEST"),
                pinned.replace("FROM python", "FROM --platform=linux/amd64 python"),
                pinned.replace("--require-hashes ", ""), pinned.replace("ffmpeg=7:5.1.9-0+deb12u1", "ffmpeg"),
                pinned.replace("debian-security/20261127T000000Z", "debian-security/20261128T000000Z")):
        bad_file.write_text(bad)
        assert checker["problems"](bad_file, lock)


def test_local_build_script_verifies_and_never_rewrites_pins():
    script = (BACKEND.parent / "scripts" / "build_worker_image_local.sh").read_text()
    assert "sed -i" not in script and "UNRESOLVED" not in script
    assert 'hold "snapshot $SNAPSHOT offers ffmpeg' in script and 'fetch_base_image.sh' in script


def test_worker_image_runs_as_non_root():
    assert instructions(BACKEND / "Dockerfile.worker", "USER") == ["10001:10001"]
    api = (BACKEND / "Dockerfile").read_text().rstrip()
    assert instructions(BACKEND / "Dockerfile", "USER") == ["10001:10001"] and api.endswith("USER 10001:10001")     # 5.4


def stage(recipe, path):
    path.mkdir()
    for name, source in payload(BACKEND / recipe).items():
        dest = path / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
    return path


@pytest.mark.parametrize("recipe", ["Dockerfile", "Dockerfile.worker"])
def test_staged_private_probe_holds_without_approved_runner(recipe, tmp_path):
    p = stage(recipe, tmp_path / "staged") / "v43_private_probe"
    raw = (p / "SHA256SUMS").read_bytes()
    for line in raw.decode("ascii").splitlines():
        expected, name = line.split("  ")
        assert hashlib.sha256((p / name).read_bytes()).hexdigest() == expected
    result = subprocess.run(
        [sys.executable, "-I", "-B", str(p / "v43_private_entrypoint.py")],
        env={"V43_CAPTURE_ENABLED": "true",
             "V43_CAPTURE_PACKAGE_SHA256": hashlib.sha256(raw).hexdigest()},
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 2 and not result.stdout
    assert result.stderr.strip() == "HOLD: approved private-path capture did not complete"


@contextmanager
def azurite(executable, directory):
    # Bind privately and disable telemetry. This credential exists only in this
    # temporary emulator, with no inherited cloud credentials or proxy settings.
    directory.mkdir()
    ports = []
    reservations = []
    try:
        for _ in range(3):
            listener = socket.socket()
            reservations.append(listener)
            listener.bind(("127.0.0.1", 0))
            ports.append(listener.getsockname()[1])
    finally:
        for listener in reservations:
            listener.close()
    key = b64encode(secrets.token_bytes(32)).decode()
    env = {"PATH": os.environ.get("PATH", os.defpath), "AZURITE_ACCOUNTS": f"{ACCOUNT}:{key}",
           "PACKAGING_KEY": key, "PACKAGING_PORTS": ",".join(map(str, ports))}
    args = [executable, "--location", str(directory), "--disableTelemetry", "--silent"]
    for service, port in zip(("blob", "queue", "table"), ports):
        args += [f"--{service}Host", "127.0.0.1", f"--{service}Port", str(port)]
    # Do not pass fixture SDK settings to the emulator, or emit credential values.
    with subprocess.Popen(args, cwd=directory, env={"PATH": env["PATH"],
                          "AZURITE_ACCOUNTS": env.pop("AZURITE_ACCOUNTS")},
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
        try:
            deadline = time.monotonic() + 15
            for port in ports:
                while True:
                    assert proc.poll() is None and time.monotonic() < deadline, "Azurite failed to start"
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                            break
                    except OSError:
                        time.sleep(0.05)
            yield env
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)


def isolated_command(mode, *args):
    return [sys.executable, "-I", "-B", str(TEST), mode, *map(str, args)]


def test_staged_api_and_worker_journey(tmp_path):
    executable = os.getenv("PACKAGING_AZURITE_BIN")
    if not executable:
        pytest.skip("Set PACKAGING_AZURITE_BIN to an already installed local Azurite executable")
    executable = Path(executable).resolve(strict=True)
    assert shutil.which("ffmpeg") and shutil.which("ffprobe"), "Local FFmpeg and ffprobe required"
    api = stage("Dockerfile", tmp_path / "api")
    worker = stage("Dockerfile.worker", tmp_path / "worker")
    with azurite(str(executable), tmp_path / "azurite") as env:
        result = subprocess.run(isolated_command("journey", api, worker, tmp_path), cwd=api,
                                env=env, capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stderr
    print(result.stdout, end="")


def restrict_network(ports):
    """Fail closed on network attempts outside the named fixture sockets."""
    def audit(event, args):
        if event in {"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyname_ex"}:
            if not ports or args[0] != "127.0.0.1":
                raise AssertionError("Unexpected DNS in packaging fixture")
        if event in {"socket.connect", "socket.sendto"}:
            address = args[1]
            if not isinstance(address, tuple) or address[:2] not in allowed:
                raise AssertionError("Unexpected socket destination in packaging fixture")
    allowed = {("127.0.0.1", port) for port in ports}
    sys.addaudithook(audit)


@contextmanager
def clients(ports, *, create=False):
    from azure.data.tables import TableServiceClient
    from azure.storage.blob import BlobServiceClient
    from azure.storage.queue import QueueClient

    blob, queue, table = (f"http://127.0.0.1:{port}/{ACCOUNT}" for port in ports)
    connection = (f"AccountName={ACCOUNT};AccountKey={os.environ['PACKAGING_KEY']};"
                  f"BlobEndpoint={blob};QueueEndpoint={queue};TableEndpoint={table}")
    with (BlobServiceClient.from_connection_string(connection, api_version="2023-11-03") as blobs,
          QueueClient.from_connection_string(connection, QUEUE, api_version="2023-11-03") as jobs_queue,
          TableServiceClient.from_connection_string(connection) as tables):
        if create:
            tables.create_table(TABLE)
            jobs_queue.create_queue()
            blobs.create_container(CONTAINER)
        yield tables.get_table_client(TABLE), jobs_queue, blobs


@contextmanager
def fixture_boundaries(ports, *, create=False):
    """Configure only service edges. No job logic or authorization is replaced."""
    import storage
    with clients(ports, create=create) as (table, queue, blobs):
        container = blobs.get_container_client(CONTAINER)
        storage.get_jobs_table_client = lambda: table
        storage.get_blob_container_client = lambda: container
        storage.get_credential = lambda: None
        import job_queue
        job_queue.get_synthetic_queue_client = lambda: queue
        yield table, queue, blobs, container


def fixtures_env():
    os.environ.update(
        ENABLE_AUTHENTICATED_VIDEO_JOBS="true", ENABLE_PROJECT_ROUTES="true",
        ENABLE_SYNTHETIC_VIDEO_DISPATCH="true", ENABLE_VIDEO_DOWNLOADS="true",
        ENABLE_PAID_FAL_WORKER="false", ENABLE_LIVE_VIDEO_RENDERING="false",
        ENABLE_WORKER_CONSUMPTION="false", ALLOW_UNAUTHENTICATED_DEV="false",
        VIDEO_PROVIDER="disabled", VIDEO_RENDER_PROVIDER="disabled",
        AZURE_SYNTHETIC_JOBS_QUEUE=QUEUE, AZURE_BLOB_CONTAINER=CONTAINER,
    )


def once(ports):
    fixtures_env()
    with fixture_boundaries(ports):
        sys.argv[:] = ["synthetic_worker_cli", "--once"]
        # Exercise the exact module __main__/argv path with only SDK endpoints replaced.
        runpy.run_module("synthetic_worker_cli", run_name="__main__", alter_sys=True)


def check_default():
    sys.argv[:] = WORKER_DEFAULT[1:]
    runpy.run_path(WORKER_DEFAULT[1], run_name="__main__")


def journey(ports, worker, directory):
    import hashlib
    from azure.core.exceptions import HttpResponseError
    from azure.storage.blob import BlobClient
    from fastapi.testclient import TestClient

    fixtures_env()
    with fixture_boundaries(ports, create=True) as (table, queue, blobs, container):
        from main import app
        from project_access import Actor
        from project_models import Project, ProjectRole
        from project_oidc import ProjectIdentityError
        from project_store import add_membership, create_project
        import project_video_routes
        import video_routes

        project, owner, member, nonmember = (str(uuid4()) for _ in range(4))
        create_project(table, Project(project, "Packaging fixture", owner))
        # R4 A21-H1: Studio routes are owner-only, so the fixture caller is an owner.
        add_membership(table, project, member, ProjectRole.OWNER)
        identities = {"fixture-member": member, "fixture-nonmember": nonmember}

        def verify_fixture(token, store):
            assert store is table
            if token not in identities:
                raise ProjectIdentityError("Unknown fixture identity")
            return Actor(identities[token], True)

        project_video_routes.verify_project_token = verify_fixture
        video_routes.BlobServiceClient = lambda **_: blobs
        # The real authorization and Azure SDK data paths run against the fixture table/container.
        member_header = {"Authorization": "Bearer fixture-member"}
        nonmember_header = {"Authorization": "Bearer fixture-nonmember"}
        with TestClient(app) as client:
            created = client.post(f"/projects/{project}/jobs", headers=member_header,
                                  json={"prompt": "A quiet lake at dawn"})
            # R4 A22: a new request is a draft; only an exact confirmation makes it queueable.
            assert created.status_code == 201 and created.json()["status"] == "draft"
            draft = created.json()
            job = draft["job_id"]
            route = f"/projects/{project}/jobs/{job}"
            assert client.post(route + "/queue", headers=member_header).status_code == 409
            assert len(queue.peek_messages()) == 0
            confirmed = client.post(route + "/confirm", headers=member_header, json={
                key: draft[key] for key in ("prompt_sha256", "profile", "duration_s",
                                            "estimated_cents", "draft_version")})
            assert confirmed.status_code == 200 and confirmed.json()["status"] == "created"
            queued = client.post(route + "/queue", headers=member_header)
            assert queued.status_code == 200
            assert queued.json() == {"job_id": job, "status": "queued", "dispatched": True}
            row = table.get_entity("video", job)
            assert (row["createdBy"], row["dispatchAttempts"]) == (member, 1)
            assert len(queue.peek_messages()) == 1

            inspected = subprocess.run(isolated_command("default", worker), cwd=worker,
                                       capture_output=True, text=True, timeout=20, check=True)
            assert isinstance(json.loads(inspected.stdout), dict)
            assert len(queue.peek_messages()) == 1 and list(container.list_blob_names()) == []
            assert table.get_entity("video", job)["status"] == "queued"
            ran = subprocess.run(isolated_command("once", worker), cwd=worker, capture_output=True,
                                 text=True, timeout=120, check=True)
            assert ran.stdout.strip() == "acknowledged"
            assert len(queue.peek_messages()) == 0
            assert sum(1 for _ in table.query_entities("PartitionKey eq 'video' and RowKey lt '~'")) == 1
            # Synthetic attempts are fenced (main 9dcd6d7): the artifact lives at the
            # attempt-scoped name recorded on the job row.
            done = table.get_entity("video", job)
            key = f"renders/{job}/attempts/{done['executionAttemptId']}.mp4"
            assert done["blobName"] == key
            assert list(container.list_blob_names()) == [key]
            stored_blob = container.get_blob_client(key)

            status, metadata, data = [client.get(route + suffix, headers=member_header)
                                      for suffix in ("", "/video/metadata", "/video")]
            assert (status.status_code, metadata.status_code, data.status_code) == (200, 200, 200)
            assert status.json()["status"] == "completed"
            assert metadata.json()["download_endpoint"] == route + "/video"
            assert metadata.json()["size_bytes"] == len(data.content)
            assert data.headers["content-type"] == "video/mp4"
            assert data.headers["cache-control"] == "private, no-store"
            assert hashlib.sha256(data.content).digest() == hashlib.sha256(
                stored_blob.download_blob().readall()).digest()
            for headers, expected, detail in (
                (nonmember_header, 403, "Project access denied"),
                ({}, 401, "Bearer token required"),
            ):
                for suffix in ("", "/video/metadata", "/video"):
                    denied = client.get(route + suffix, headers=headers)
                    assert denied.status_code == expected and denied.json() == {"detail": detail}
            with BlobClient.from_blob_url(stored_blob.url, retry_total=0) as anonymous:
                with pytest.raises(HttpResponseError) as denial:
                    anonymous.download_blob()
                assert denial.value.status_code in {401, 403, 404}

        mp4 = directory / "fixture.mp4"
        mp4.write_bytes(data.content)
        probe = json.loads(subprocess.check_output([
            "ffprobe", "-v", "error", "-show_entries",
            "format=duration:stream=codec_name,codec_type", "-of", "json", str(mp4),
        ], timeout=20))
        duration = float(probe["format"]["duration"])
        assert abs(duration - 300) <= 0.6
        assert {(s["codec_type"], s["codec_name"]) for s in probe["streams"]} == {
            ("video", "h264"), ("audio", "aac")}
        subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-nostdin", "-i", str(mp4),
                        "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"],
                       check=True, timeout=60)
        print("owner create(draft)/confirm/queue 201/200/200; draft queue 409; default no consumption; explicit --once acknowledged one job")
        print("status/metadata/bytes: owner 200/200/200, nonmember 403/403/403, signed-out 401/401/401")
        print(f"private MP4 {duration:.3f}s, H.264/AAC fully decoded, delivered/stored SHA-256 matched")


if __name__ == "__main__":
    mode, stage_dir, *args = sys.argv[1:]
    sys.path.insert(0, stage_dir)
    ports = tuple(map(int, os.environ["PACKAGING_PORTS"].split(",")))
    restrict_network(() if mode == "default" else ports)
    if mode == "default":
        check_default()
    elif mode == "once":
        once(ports)
    else:
        assert mode == "journey"
        journey(ports, *map(Path, args))


# ------------------------------------------------------------------ base image verifier (fail closed, also under -O)

def _base_fixture(tmp_path, *, os_="linux", arch="amd64", variant=None, manifest_over=None, config_over=None):
    config = {"architecture": arch, "os": os_, "rootfs": {"type": "layers", "diff_ids": ["sha256:" + "1" * 64]}}
    if variant is not None:
        config["variant"] = variant
    if config_over:
        config.update(config_over)
    config_bytes = json.dumps(config).encode()
    manifest = {"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "config": {"mediaType": "application/vnd.oci.image.config.v1+json", "size": len(config_bytes),
                           "digest": "sha256:" + hashlib.sha256(config_bytes).hexdigest()},
                "layers": [{"mediaType": "application/vnd.oci.image.layer.v1.tar+gzip", "size": 1,
                            "digest": "sha256:" + "2" * 64}]}
    if manifest_over:
        manifest.update(manifest_over)
    manifest_bytes = json.dumps(manifest).encode()
    (tmp_path / "m.json").write_bytes(manifest_bytes)
    (tmp_path / "c.json").write_bytes(config_bytes)
    return "sha256:" + hashlib.sha256(manifest_bytes).hexdigest()


def _verify_base(tmp_path, pin, optimize):
    script = BACKEND.parent / "scripts" / "verify_base_image.py"
    cmd = [sys.executable] + (["-O"] if optimize else []) + [str(script), "verify", pin,
                                                            str(tmp_path / "m.json"), str(tmp_path / "c.json")]
    env = {"PATH": "/usr/bin:/bin", "PYTHONOPTIMIZE": "1" if optimize else ""}
    return subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=30)


@pytest.mark.parametrize("optimize", [False, True])
def test_base_image_verifier_accepts_only_bound_linux_amd64(tmp_path, optimize):
    pin = _base_fixture(tmp_path)
    good = _verify_base(tmp_path, pin, optimize)
    assert good.returncode == 0 and good.stdout.strip() == "BASE_IMAGE_LINUX_AMD64"
    cases = {
        "arm64": dict(arch="arm64"), "windows": dict(os_="windows"), "variant": dict(variant="v8"),
        "manifest_list": dict(manifest_over={"mediaType": "application/vnd.oci.image.index.v1+json",
                                             "manifests": [{"digest": "sha256:" + "3" * 64}]}),
        "list_key_only": dict(manifest_over={"manifests": []}),
        "no_config": dict(manifest_over={"config": None}),
        "bad_config_digest": dict(manifest_over={"config": {"mediaType": "application/vnd.oci.image.config.v1+json",
                                                            "digest": "sha256:XYZ"}}),
        "no_layers": dict(manifest_over={"layers": []}),
        "schema1": dict(manifest_over={"schemaVersion": 1}),
    }
    for name, kwargs in cases.items():
        case_dir = tmp_path / name
        case_dir.mkdir()
        pin_case = _base_fixture(case_dir, **kwargs)
        out = _verify_base(case_dir, pin_case, optimize)
        assert out.returncode == 2 and out.stdout == "" and "HOLD_BASE_IMAGE" in out.stderr, name
    # Bytes must be bound to the pin and to the manifest's config digest.
    assert _verify_base(tmp_path, "sha256:" + "0" * 64, optimize).returncode == 2
    (tmp_path / "c.json").write_bytes(b'{"os":"linux","architecture":"amd64"}')
    assert _verify_base(tmp_path, pin, optimize).returncode == 2
    for junk in (b"", b"not json", b"[]", b"\xff\xfe"):
        (tmp_path / "m.json").write_bytes(junk)
        assert _verify_base(tmp_path, pin, optimize).returncode == 2


def test_build_script_uses_the_verifier_and_has_no_asserts():
    script = (BACKEND.parent / "scripts" / "build_worker_image_local.sh").read_text()
    assert "assert" not in script
    assert 'fetch_base_image.sh" "$AMD64_DIGEST"' in script and "BASE_IMAGE_LINUX_AMD64" in script
    fetch = (BACKEND.parent / "scripts" / "fetch_base_image.sh").read_text()
    assert "assert" not in fetch and "{ set +x; } 2>/dev/null" in fetch and "-H @<(auth_header)" in fetch
    assert all(line.strip().startswith("curl -q ") for line in fetch.splitlines() if line.strip().startswith("curl "))
    assert "HDR" not in fetch and ".registry-auth" not in fetch
    assert "TOKEN" not in fetch.replace("Bearer", "")


@pytest.mark.parametrize("optimize", [False, True])
def test_base_image_verifier_rejects_non_string_types_without_traceback(tmp_path, optimize):
    bad = {
        "manifest_type_list": dict(manifest_over={"mediaType": ["application/vnd.oci.image.manifest.v1+json"]}),
        "manifest_type_dict": dict(manifest_over={"mediaType": {"x": 1}}),
        "config_type_list": dict(manifest_over={"config": {"mediaType": ["application/vnd.oci.image.config.v1+json"],
                                                           "digest": "sha256:" + "4" * 64}}),
        "config_not_dict": dict(manifest_over={"config": ["x"]}),
        "os_list": dict(config_over={"os": ["linux"]}),
        "arch_int": dict(config_over={"architecture": 64}),
        "variant_list": dict(config_over={"variant": ["v8"]}),
        "layers_dict": dict(manifest_over={"layers": {"a": 1}}),
    }
    for name, kwargs in bad.items():
        case = tmp_path / name
        case.mkdir()
        pin = _base_fixture(case, **kwargs)
        out = _verify_base(case, pin, optimize)
        assert out.returncode == 2 and "HOLD_BASE_IMAGE" in out.stderr and "Traceback" not in out.stderr, name


def test_registry_token_never_traced_logged_or_saved(tmp_path):
    """bash -x over the fetch step with a fake curl: the token appears nowhere."""
    sentinel = "SECRET_TRACE_SENTINEL_TOKEN"
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    pin = _base_fixture(fixtures)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "curl-argv.log"
    fake = bin_dir / "curl"
    fake.write_text(f"""#!/usr/bin/env python3
import sys, shutil
import os, time
args = sys.argv[1:]
open({str(log)!r}, 'a').write(' '.join(args) + '\\n')
if not args or args[0] != '-q':
    sys.exit(97)                       # every curl must start with -q (no .curlrc)
url = args[-1]
if os.environ.get('FAKE_SLOW') and '/manifests/' in url:
    time.sleep(30)
headers = [args[i + 1] for i, a in enumerate(args) if a == '-H']
auth = [h for h in headers if h.startswith('@')]
if 'auth.' in url:
    print('{{"token": "{sentinel}"}}'); sys.exit(0)
if not auth or open(auth[0][1:]).read() != 'Authorization: Bearer {sentinel}\\n':
    sys.exit(22)
out = args[args.index('-o') + 1]
shutil.copyfile({str(fixtures)!r} + ('/m.json' if '/manifests/' in url else '/c.json'), out)
""")
    fake.chmod(0o755)
    work, out_dir = tmp_path / "work", tmp_path / "out"
    work.mkdir()
    out_dir.mkdir()
    script = BACKEND.parent / "scripts" / "fetch_base_image.sh"
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "BASE_IMAGE_REGISTRY": "https://registry.invalid/v2/library/python",
           "BASE_IMAGE_AUTH_URL": "https://auth.invalid/token"}
    for runner in (["bash", "-x"], ["bash"]):
        res = subprocess.run(runner + [str(script), pin, str(work), str(out_dir)], capture_output=True, text=True,
                             env=env, timeout=60)
        assert res.returncode == 0 and res.stdout.strip() == "BASE_IMAGE_LINUX_AMD64", res.stderr[-400:]
        assert sentinel not in res.stdout and sentinel not in res.stderr
    assert sentinel not in log.read_text()                       # never a curl argument
    leftovers = [p for p in list(work.rglob("*")) + list(out_dir.rglob("*")) if p.is_file()]
    assert sorted(p.name for p in out_dir.iterdir()) == ["base-config.json", "base-manifest.json"]
    assert [p.name for p in work.iterdir()] and all(p.name in ("base-manifest.json", "base-config.json")
                                                   for p in work.iterdir())
    assert all(sentinel not in p.read_text(errors="ignore") for p in leftovers)


def test_registry_token_leaves_no_file_after_sigkill(tmp_path):
    """kill -9 during the authenticated fetch: no file anywhere under work/out holds the token."""
    import signal, time
    sentinel = "SECRET_KILL_SENTINEL_TOKEN"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "curl").write_text(f"""#!/usr/bin/env python3
import sys, time
args = sys.argv[1:]
if 'auth.' in args[-1]:
    print('{{"token": "{sentinel}"}}'); sys.exit(0)
time.sleep(30)
""")
    (bin_dir / "curl").chmod(0o755)
    work, out_dir = tmp_path / "work", tmp_path / "out"
    work.mkdir()
    out_dir.mkdir()
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "BASE_IMAGE_REGISTRY": "https://registry.invalid/v2/library/python",
           "BASE_IMAGE_AUTH_URL": "https://auth.invalid/token"}
    proc = subprocess.Popen(["bash", str(BACKEND.parent / "scripts" / "fetch_base_image.sh"), "sha256:" + "a" * 64,
                             str(work), str(out_dir)], env=env, start_new_session=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.5)
    os.killpg(proc.pid, signal.SIGKILL)
    proc.wait(timeout=10)
    files = [p for p in list(work.rglob("*")) + list(out_dir.rglob("*")) + list(tmp_path.glob("*")) if p.is_file()]
    assert all(sentinel not in p.read_text(errors="ignore") for p in files)
    assert not any(work.iterdir()) and not any(out_dir.iterdir())


def test_smoke_script_reaches_the_container_on_stdin_not_a_bind_mount():
    """B3 HOLD fix: a bind-mounted private workspace folder was unreadable by UID 10001."""
    script = (BACKEND.parent / "scripts" / "build_worker_image_local.sh").read_text()
    docker_runs = [l for l in script.splitlines() if "docker run" in l]
    assert docker_runs and not any(" -v " in l or "--volume" in l or "--mount" in l for l in docker_runs)
    assert ":/smoke" not in script and "python -I /smoke" not in script
    assert ('"$TAG" python -I - /app /usr/local/bin/python < "$WORK/scripts/worker_local_smoke.py"' in script)
    assert "docker run --rm -i --network none --user 10001:10001 --read-only --tmpfs /tmp" in script
    smoke = (BACKEND.parent / "scripts" / "worker_local_smoke.py").read_text()
    assert "__file__" not in smoke and "sys.stdin" not in smoke   # safe to run as `python -`



def test_r184_images_carry_the_ledger_contract_and_the_writer_runs_only_the_writer():
    assert "ledger_writer_protocol.json" in payload(BACKEND / "Dockerfile.worker")
    writer = BACKEND / "Dockerfile.writer"
    packaged = payload(writer)
    assert "ledger_writer_protocol.json" in packaged
    assert not ({"worker_runtime.py", "ledger_worker_main.py", "ledger_adopter.py", "studio_vault_credentials.py"}
                & packaged.keys())                                   # no worker, no Fal key path
    assert [json.loads(c) for c in instructions(writer, "CMD")] == [
        ["uvicorn", "ledger_writer_main:app", "--host", "0.0.0.0", "--port", "8080"]]
    assert instructions(writer, "USER") == ["10001:10001"] and not instructions(writer, "ENTRYPOINT")


def test_the_image_with_the_fal_key_has_no_code_for_versions():
    """5.4: the build of 12-29 stopped here. The versions code is in the API and finishing images only."""
    def about_versions(recipe):
        return {n for n in payload(BACKEND / recipe) if n.startswith(("film_", "finishing_"))}
    assert about_versions("Dockerfile.worker") == set() == about_versions("Dockerfile.writer")
    assert {"film_versions.py", "film_version_routes.py"} <= about_versions("Dockerfile")
    assert {"film_versions.py", "finishing_job_main.py"} <= about_versions("Dockerfile.finishing")
    # they are never copied, so no layer has them; and nothing else is left out
    recipe = (BACKEND / "Dockerfile.worker").read_text()
    assert "*.py ./" not in recipe.replace("[g-z]*.py ./", "") and "\nRUN rm " not in recipe
    packed, seen = payload(BACKEND / "Dockerfile.worker"), set()
    signs_in = {"fresh_sign_in.py"}           # R208: only programs that the owner speaks to check a sign-in; this one never does
    assert {p.name for p in BACKEND.glob("*.py")} - packed.keys() == ({"find_work.py"} |                                       # 5.5 (R242): reads the versions too, for the API only
        about_versions("Dockerfile") | about_versions("Dockerfile.finishing") | signs_in)
    # no job that this image starts needs one of them
    stack = ["worker_runtime", "ledger_worker_main", "ledger_jobs_main", "ledger_adopter_main"]
    while stack:
        name = stack.pop()
        if name in seen:
            continue
        seen.add(name)
        assert name + ".py" in packed, name
        stack += [m for m in imports(packed[name + ".py"]) if (BACKEND / f"{m}.py").exists()]


def test_the_finishing_job_has_its_own_small_image_without_any_sender(tmp_path):
    """5.4 part 2: the same pinned base, packages and FFmpeg as the worker, and none of its senders."""
    recipe = BACKEND / "Dockerfile.finishing"
    worker = (BACKEND / "Dockerfile.worker").read_text()
    text = recipe.read_text()
    assert instructions(recipe, "USER") == ["10001:10001"] and [json.loads(c) for c in instructions(recipe, "CMD")] == [["python", "finishing_job_main.py"]]
    for line in ("FROM ", "pip install", "ffmpeg="):
        assert [x for x in worker.splitlines() if line in x] == [x for x in text.splitlines() if line in x]
    packed = {n for n in payload(recipe) if n.endswith(".py")}
    assert not packed & {"ledger_worker_main.py", "ledger_adopter.py", "fal_provider.py", "studio_vault_credentials.py", "fal_capacity_ledger.py", "ledger_writer_service.py",
                         "reference_images.py", "fal_safe_submission.py"}, packed
    if not shutil.which("ffmpeg", path="/usr/bin"):
        pytest.skip("requires local ffmpeg")
    # the whole job, storage and queue in memory, from the packed files alone
    code = """
import io, json, sys, uuid
from datetime import datetime, timezone
sys.path[:0] = [sys.argv[1]]
import finishing_job_main as job, film_versions as fv
here = {m.__name__ for m in sys.modules.values() if getattr(m, "__file__", None) and "/backend/" in str(m.__file__) and "/tests/" not in str(m.__file__)}
assert not here, here
sys.path.append(sys.argv[2])
from test_r54_part2_box import box
print(json.dumps(box(job, fv, sys.argv[3])))
"""
    done = subprocess.run([sys.executable, "-c", code, str(stage("Dockerfile.finishing", tmp_path / "app")), str(BACKEND / "tests"), str(tmp_path)],
                          cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-1500:]
    assert json.loads(done.stdout) == {"state": "ready", "files": ["version.mp4"]}
