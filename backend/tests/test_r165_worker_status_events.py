"""R165 worker status events. Offline: no Azure, Fal, network, submission or retry.

Drives the real one_clip_pilot_cli entry point and the real vault_dependencies, with
every Azure, Vault and Fal dependency replaced by a local fake.
"""
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

import one_clip_pilot_cli as cli
import one_clip_output
import worker_status_events as events_mod

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import v46_worker_startup_projector as projector  # noqa: E402
import v46_worker_startup_report as reporter  # noqa: E402

JOB = "31430a25-1e13-4f27-87f4-c16fe409caaa"
PROJECT = "22222222-2222-4222-8222-222222222222"
OWNER = "33333333-3333-4333-8333-333333333333"
JOB_NAME = "job-fixture-fal-render-1"
EXECUTION = JOB_NAME + "-a1b2c3"
REPLICA = EXECUTION + "-x9k2p"
SECRET = "fixture-secret-key-material"
PROMPT = "fixture prompt text that must never appear"
RUN = ["--run", "--enable-paid-run", "--job-id", JOB, "--project-id", PROJECT, "--owner-id", OWNER]


@pytest.fixture
def hosted(monkeypatch):
    """A hosted render worker whose dependencies are local fakes."""
    import fal_provider
    import studio_one_clip
    import studio_vault_credentials
    import worker_readiness
    import azure.identity
    import azure.data.tables
    import azure.storage.blob
    import budgeted_worker_service

    state = SimpleNamespace(calls=[], readiness_error=None, process=None, events_file=None,
                            writer_error=None, authorizer_error=None, during_read=None)
    monkeypatch.setenv("CONTAINER_APP_JOB_NAME", JOB_NAME)
    monkeypatch.setenv("CONTAINER_APP_JOB_EXECUTION_NAME", EXECUTION)
    monkeypatch.setenv("CONTAINER_APP_REPLICA_NAME", REPLICA)
    monkeypatch.setenv("AZURE_CLIENT_ID", "44444444-4444-4444-8444-444444444444")
    monkeypatch.setenv("STUDIO_HOSTED_FAL_PROMPT", PROMPT)
    monkeypatch.setattr(cli, "studio_vault_render_requested", lambda: True)
    monkeypatch.setattr(cli, "studio_vault_render_enabled", lambda: True)
    monkeypatch.setattr(studio_one_clip, "approved_job", lambda *ids: ids == (JOB, PROJECT, OWNER))
    monkeypatch.setattr(studio_one_clip, "approved_cents", lambda: 50)
    monkeypatch.setattr(studio_one_clip, "require_storage", lambda: "oneclip-fixture")
    monkeypatch.setattr(worker_readiness, "one_clip_readiness",
                        lambda role: {"checks": {"studio_vault_render_only": True,
                                                 "fal_credential_present": False}})

    def require(role, vault_key=None):
        state.calls.append("readiness")
        assert vault_key == SECRET
        if state.readiness_error:
            print(SECRET)
            os.write(2, (SECRET + "\n").encode())
            raise state.readiness_error

    monkeypatch.setattr(worker_readiness, "require_one_clip_readiness", require)

    def read_key():
        state.calls.append("vault_read")
        print("vault diagnostic " + SECRET)
        if state.during_read:
            state.during_read()
        return SECRET

    monkeypatch.setattr(studio_vault_credentials, "read_render_key", read_key)

    @contextmanager
    def ctx(*args, **kwargs):
        yield SimpleNamespace(get_container_client=lambda name: object())

    monkeypatch.setattr(azure.identity, "ManagedIdentityCredential", ctx)
    monkeypatch.setattr(azure.data.tables, "TableClient", ctx)
    monkeypatch.setattr(azure.storage.blob, "BlobServiceClient", ctx)

    class Client:
        def __init__(self, **kwargs):
            state.calls.append("fal_client_constructed")

    monkeypatch.setattr(fal_provider, "FalQueueClient", Client)

    import storage

    class Writer:
        def __init__(self, container):
            state.calls.append(("writer_constructed", events_seen(state)))
            if state.writer_error:
                raise state.writer_error

    monkeypatch.setattr(storage, "PrivateOneClipWriter", Writer)

    def authorizer(jobs):
        state.calls.append("authorizer_constructed")
        if state.authorizer_error:
            raise state.authorizer_error
        return lambda *a, **k: True

    monkeypatch.setattr(cli, "membership_authorizer", authorizer)

    def process(**kwargs):
        # The first Fal call happens inside here in production.
        state.calls.append(("first_fal_call", events_seen(state)))
        print("provider body " + SECRET)
        os.write(2, ("provider stderr " + SECRET + "\n").encode())
        if state.process:
            return state.process()
        return {"status": "completed"}

    monkeypatch.setattr(budgeted_worker_service, "process_one_clip_job", process)
    return state


def events_seen(state):
    if state.events_file is None:
        return None
    return [json.loads(x)["event"] for x in Path(state.events_file).read_text().splitlines()]


def to_file(monkeypatch, state, tmp_path):
    path = tmp_path / "events.log"
    path.write_text("")
    state.events_file = str(path)
    monkeypatch.setattr(events_mod, "_open_stderr",
                        lambda: os.open(path, os.O_WRONLY | os.O_APPEND))
    monkeypatch.setattr(events_mod, "_separated", lambda fd: True)
    return path


@pytest.fixture
def pipefd(capfd):
    """Capture stdout normally and use a real, separate anonymous pipe for stderr."""
    read_fd, write_fd = os.pipe()
    os.set_blocking(read_fd, False)

    @contextmanager
    def stderr():
        saved = os.dup(2)
        try:
            os.dup2(write_fd, 2)
            yield
        finally:
            os.dup2(saved, 2)
            os.close(saved)

    def run(argv):
        with stderr():
            return cli.main(argv)

    def readouterr():
        out, err = capfd.readouterr()
        pieces = []
        try:
            while chunk := os.read(read_fd, 4096):
                pieces.append(chunk)
        except BlockingIOError:
            pass
        return out, err + b"".join(pieces).decode()

    try:
        yield SimpleNamespace(readouterr=readouterr, stderr=stderr, run=run)
    finally:
        os.close(write_fd)
        os.close(read_fd)


class NoSinkOs:
    """os for one_clip_output only, where the null-device sink cannot be opened."""

    def __getattr__(self, name):
        return getattr(os, name)

    @staticmethod
    def open(*args, **kwargs):
        raise OSError("no sink")


def lines(path):
    return [json.loads(x) for x in Path(path).read_text().splitlines()]


def receipt(out):
    (line,) = out.splitlines()  # the existing final-receipt parser
    return json.loads(line)


def without_time(value):
    return {k: v for k, v in value.items() if k != "reported_at_utc"}


# --- render path ---------------------------------------------------------------

def test_r165_ev_01_started_ready_then_final_receipt_on_real_stderr(hosted, monkeypatch, pipefd):
    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)
    pipefd.readouterr()
    assert pipefd.run(RUN) == cli.EXIT_OK
    out, err = pipefd.readouterr()
    assert receipt(out) == {"status": "completed"}
    events = [json.loads(x) for x in err.splitlines()]
    assert [e["event"] for e in events] == [events_mod.STARTED, events_mod.READY]
    for e in events:
        assert tuple(sorted(e)) == events_mod.KEYS
        assert (e["job"], e["execution"], e["replica"]) == (JOB, None, None)
        assert e["utc"].endswith("Z") and len(e["utc"]) == 27
    assert events[0]["utc"] <= events[1]["utc"]
    assert SECRET not in out + err and PROMPT not in out + err


def test_r165_ev_02_ready_after_all_dependencies_and_before_first_fal_call(hosted, monkeypatch, capfd, tmp_path):
    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)
    path = to_file(monkeypatch, hosted, tmp_path)
    assert cli.main(RUN) == cli.EXIT_OK
    order = [c if isinstance(c, str) else c[0] for c in hosted.calls]
    assert order == ["vault_read", "readiness", "fal_client_constructed", "authorizer_constructed",
                     "writer_constructed", "first_fal_call"]
    seen = dict(c for c in hosted.calls if not isinstance(c, str))
    assert seen["writer_constructed"] == [events_mod.STARTED]              # not ready yet
    assert seen["first_fal_call"] == [events_mod.STARTED, events_mod.READY]  # already written
    assert [e["event"] for e in lines(path)] == [events_mod.STARTED, events_mod.READY]
    out, err = capfd.readouterr()
    assert receipt(out) == {"status": "completed"} and err == ""


def test_r165_ev_03_ready_is_emitted_once_across_poll_passes(hosted, monkeypatch, capfd, tmp_path):
    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)
    path = to_file(monkeypatch, hosted, tmp_path)
    results = iter([{"status": "provider_pending"}, {"status": "completed"}])
    hosted.process = lambda: next(results)
    monkeypatch.setattr("time.sleep", lambda s: None)
    assert cli.main(RUN) == cli.EXIT_OK
    assert [e["event"] for e in lines(path)] == [events_mod.STARTED, events_mod.READY]


@pytest.mark.parametrize("hold", ["paid_flag", "approval", "vault_read", "readiness"])
def test_r165_ev_04_pre_readiness_holds_emit_started_only(hosted, monkeypatch, capfd, tmp_path, hold):
    import studio_one_clip
    import studio_vault_credentials
    from azure.core.exceptions import AzureError

    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)
    path = to_file(monkeypatch, hosted, tmp_path)
    argv = list(RUN)
    if hold == "paid_flag":
        argv.remove("--enable-paid-run")
    elif hold == "approval":
        monkeypatch.setattr(studio_one_clip, "approved_job", lambda *ids: False)
    elif hold == "vault_read":
        def fail():
            print(SECRET)
            raise AzureError(SECRET)
        monkeypatch.setattr(studio_vault_credentials, "read_render_key", fail)
    else:
        hosted.readiness_error = ValueError(SECRET)
    assert cli.main(argv) == cli.EXIT_HELD
    out, err = capfd.readouterr()
    held = receipt(out)
    assert held["status"] == "held"
    assert [e["event"] for e in lines(path)] == [events_mod.STARTED]
    assert not any(c == "first_fal_call" or (isinstance(c, tuple) and c[0] == "first_fal_call")
                   for c in hosted.calls)
    assert SECRET not in out + err + Path(path).read_text()


def test_r165_ev_05_receipt_is_unchanged_by_the_flag(hosted, monkeypatch, pipefd):
    import studio_vault_credentials
    from azure.core.exceptions import AzureError

    def fail():
        raise AzureError(SECRET)

    monkeypatch.setattr(studio_vault_credentials, "read_render_key", fail)
    pipefd.readouterr()
    monkeypatch.delenv(events_mod.FLAG, raising=False)
    assert pipefd.run(RUN) == cli.EXIT_HELD
    off_out, off_err = pipefd.readouterr()
    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)
    assert pipefd.run(RUN) == cli.EXIT_HELD
    on_out, on_err = pipefd.readouterr()
    assert off_err == ""
    assert without_time(receipt(on_out)) == without_time(receipt(off_out))
    assert set(receipt(on_out)) == set(receipt(off_out))
    assert [json.loads(x)["event"] for x in on_err.splitlines()] == [events_mod.STARTED]


@pytest.mark.parametrize("value", ["", "1", "true", "STDERR", "stdout", "stderr "])
def test_r165_ev_06_only_the_exact_flag_value_enables_events(hosted, monkeypatch, pipefd, value):
    monkeypatch.setenv(events_mod.FLAG, value)
    pipefd.readouterr()
    assert pipefd.run(RUN) == cli.EXIT_OK
    out, err = pipefd.readouterr()
    assert receipt(out) == {"status": "completed"} and err == ""


def test_r165_ev_07_no_events_when_containment_cannot_be_established(hosted, monkeypatch, capfd, tmp_path):
    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)
    path = to_file(monkeypatch, hosted, tmp_path)

    monkeypatch.setattr(one_clip_output, "os", NoSinkOs())
    assert cli.main(RUN) == cli.EXIT_HELD
    out, err = capfd.readouterr()
    held = receipt(out)
    assert (held["phase"], held["reason_code"]) == ("output_containment", "OUTPUT_CONTAINMENT_FAILED")
    assert Path(path).read_text() == "" and err == "" and hosted.calls == []


def test_r165_ev_08_arm_refuses_outside_containment(tmp_path):
    path = tmp_path / "e.log"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT)
    events = events_mod.StatusEvents(fd, JOB, mode="render")
    assert events.arm() is False and events.emit(events_mod.READY) is False
    events.close()
    assert path.read_text() == ""


def test_r165_ev_09_unexpected_exception_and_dependency_output_are_not_emitted(hosted, monkeypatch, capfd, tmp_path):
    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)
    path = to_file(monkeypatch, hosted, tmp_path)

    def explode():
        raise RuntimeError(SECRET + " " + PROMPT)

    hosted.process = explode
    assert cli.main(RUN) == cli.EXIT_HELD
    out, err = capfd.readouterr()
    text = out + err + Path(path).read_text()
    assert SECRET not in text and PROMPT not in text and "RuntimeError" not in text
    assert [e["event"] for e in lines(path)] == [events_mod.STARTED, events_mod.READY]
    for e in lines(path):
        assert tuple(sorted(e)) == events_mod.KEYS


@pytest.mark.parametrize(("execution", "replica"), [
    (None, None),
    (EXECUTION, REPLICA),
    (EXECUTION, None),
    ("Job-UPPER", REPLICA),
    (EXECUTION + "\n{\"x\":1}", REPLICA),
    (EXECUTION, "job-other-execution-x9k2p"),
    (EXECUTION, EXECUTION + "-"),
    (EXECUTION, "a" * 70),
    (EXECUTION, EXECUTION + "-x9-k2p"),
    ("other-job-a1b2c3", "other-job-a1b2c3-x9k2p"),
    (JOB_NAME, JOB_NAME + "-x9k2p"),
])
def test_r165_ev_10_ambient_identity_is_never_emitted(hosted, monkeypatch, capfd, tmp_path,
                                                                 execution, replica):
    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)
    for name, value in (("CONTAINER_APP_JOB_EXECUTION_NAME", execution),
                        ("CONTAINER_APP_REPLICA_NAME", replica)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    path = to_file(monkeypatch, hosted, tmp_path)
    assert cli.main(RUN) == cli.EXIT_OK
    got = lines(path)
    assert [e["event"] for e in got] == [events_mod.STARTED, events_mod.READY]
    for e in got:
        assert e["job"] == JOB
        assert (e["execution"], e["replica"]) == (None, None)
    assert "UPPER" not in Path(path).read_text() and '"x"' not in Path(path).read_text()


def test_r165_ev_10b_execution_without_job_name_provenance_is_null(hosted, monkeypatch, capfd, tmp_path):
    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)
    monkeypatch.delenv("CONTAINER_APP_JOB_NAME")
    path = to_file(monkeypatch, hosted, tmp_path)
    assert cli.main(RUN) == cli.EXIT_OK
    assert all((e["execution"], e["replica"]) == (None, None) for e in lines(path))


# --- separation, write failures, containment ------------------------------------

def test_r165_ev_11_shared_stdout_stderr_pipe_disables_telemetry(hosted, monkeypatch, pipefd):
    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)
    pipefd.readouterr()
    with pipefd.stderr():
        saved = os.dup(1)
        os.dup2(2, 1)
        try:
            assert events_mod.reserve(JOB, mode="render") is None
            # Pytest's stdout wrapper has its own fd. Match the real CLI's fd 1.
            with os.fdopen(1, "w", closefd=False) as stdout, monkeypatch.context() as scoped:
                scoped.setattr(sys, "stdout", stdout)
                assert cli.main(RUN) == cli.EXIT_OK
        finally:
            os.dup2(saved, 1)
            os.close(saved)
    out, combined = pipefd.readouterr()
    assert out == "" and receipt(combined) == {"status": "completed"}


@pytest.mark.parametrize("sink", ["file", "named_pipe", "devnull"])
def test_r165_ev_28_unsupported_sink_is_not_reopened(hosted, monkeypatch, capfd, tmp_path, sink):
    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)
    if sink == "file":
        target = os.open(tmp_path / "stderr.log", os.O_WRONLY | os.O_CREAT)
    elif sink == "named_pipe":
        path = tmp_path / "stderr.fifo"
        os.mkfifo(path)
        target = os.open(path, os.O_RDWR | os.O_NONBLOCK)
    else:
        target = os.open(os.devnull, os.O_WRONLY)

    class NoReopen:
        def __getattr__(self, name):
            return getattr(os, name)

        def open(self, *args, **kwargs):
            pytest.fail("unsupported stderr was reopened")

    monkeypatch.setattr(events_mod, "os", NoReopen())
    saved = os.dup(2)
    try:
        os.dup2(target, 2)
        assert events_mod.reserve(JOB, mode="render") is None
        assert cli.main(RUN) == cli.EXIT_OK
    finally:
        os.dup2(saved, 2)
        os.close(saved)
        os.close(target)
    out, err = capfd.readouterr()
    assert receipt(out) == {"status": "completed"} and err == ""
    if sink == "file":
        assert (tmp_path / "stderr.log").read_bytes() == b""


def test_r165_ev_12_real_separation_opens_a_fresh_nonblocking_stderr_description(monkeypatch, pipefd):
    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)
    import fcntl
    with pipefd.stderr():
        before = fcntl.fcntl(2, fcntl.F_GETFL)
        events = events_mod.reserve(JOB, mode="render")
        try:
            assert events is not None
            assert fcntl.fcntl(events._fd, fcntl.F_GETFL) & os.O_NONBLOCK
            assert fcntl.fcntl(2, fcntl.F_GETFL) == before          # worker's own fd 2 unchanged
            assert not (fcntl.fcntl(2, fcntl.F_GETFL) & os.O_NONBLOCK)
        finally:
            events_mod.close(events)


def test_r165_ev_13_blocked_telemetry_write_never_stalls_or_hides_the_receipt(hosted, monkeypatch, capfd):
    import signal
    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)
    r, w = os.pipe()
    os.set_blocking(w, False)
    try:
        while True:
            os.write(w, b"x" * 65536)
    except BlockingIOError:
        pass
    reserved = []

    def open_full_pipe():
        reserved.append(w)
        return w

    monkeypatch.setattr(events_mod, "_open_stderr", open_full_pipe)
    monkeypatch.setattr(events_mod, "_separated", lambda fd: True)

    def too_slow(*args):
        raise AssertionError("telemetry write blocked the worker")

    previous = signal.signal(signal.SIGALRM, too_slow)
    signal.alarm(5)
    try:
        capfd.readouterr()
        assert cli.main(RUN) == cli.EXIT_OK
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)
        os.close(r)
    out, err = capfd.readouterr()
    assert receipt(out) == {"status": "completed"} and err == ""
    assert reserved == [w]


class ShortWriteOs:
    """os for worker_status_events only: the telemetry write is short."""

    def __init__(self, fd):
        self.fd = fd

    def __getattr__(self, name):
        return getattr(os, name)

    def write(self, fd, data):
        if fd == self.fd:
            return os.write(fd, data[: len(data) // 2])
        return os.write(fd, data)


def test_r165_ev_14_short_write_disarms_and_never_touches_the_receipt(hosted, monkeypatch, capfd, tmp_path):
    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)
    path = tmp_path / "events.log"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND)
    monkeypatch.setattr(events_mod, "_open_stderr", lambda: fd)
    monkeypatch.setattr(events_mod, "_separated", lambda f: True)
    monkeypatch.setattr(events_mod, "os", ShortWriteOs(fd))
    capfd.readouterr()
    assert cli.main(RUN) == cli.EXIT_OK
    out, err = capfd.readouterr()
    assert receipt(out) == {"status": "completed"} and err == ""
    text = path.read_text()
    assert text.count("\n") == 0 and events_mod.READY not in text   # one half line, then disarmed


def test_r165_ev_15_failed_write_never_changes_the_run(hosted, monkeypatch, capfd):
    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)
    r, w = os.pipe()
    os.close(r)
    monkeypatch.setattr(events_mod, "_open_stderr", lambda: w)
    monkeypatch.setattr(events_mod, "_separated", lambda fd: True)
    import signal
    previous = signal.signal(signal.SIGPIPE, signal.SIG_IGN)
    try:
        assert cli.main(RUN) == cli.EXIT_OK
    finally:
        signal.signal(signal.SIGPIPE, previous)
    out, _ = capfd.readouterr()
    assert receipt(out) == {"status": "completed"}


def test_r165_ev_16_unavailable_descriptor_means_no_events_and_same_receipt(hosted, monkeypatch, capfd):
    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)

    def refuse():
        raise OSError("no /proc")

    monkeypatch.setattr(events_mod, "_open_stderr", refuse)
    capfd.readouterr()
    assert cli.main(RUN) == cli.EXIT_OK
    out, err = capfd.readouterr()
    assert receipt(out) == {"status": "completed"} and err == ""


def test_r165_ev_17_lost_containment_stops_every_later_event(hosted, monkeypatch, capfd, tmp_path):
    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)
    path = to_file(monkeypatch, hosted, tmp_path)
    leak = tmp_path / "leak.log"

    def lose_containment():
        fd = os.open(leak, os.O_WRONLY | os.O_CREAT)
        os.dup2(fd, 2)                     # a dependency undoes containment of fd 2
        os.close(fd)

    hosted.during_read = lose_containment
    assert cli.main(RUN) == cli.EXIT_OK
    assert [e["event"] for e in lines(path)] == [events_mod.STARTED]   # ready withheld
    out, _ = capfd.readouterr()
    assert receipt(out) == {"status": "completed"}


def test_r165_ev_18_leaving_the_protected_scope_disarms(monkeypatch, tmp_path):
    path = tmp_path / "e.log"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND)
    monkeypatch.setattr(events_mod, "_contained", lambda: True)
    events = events_mod.StatusEvents(fd, JOB, mode="render")
    with events_mod.active(events):
        assert events.sent == [events_mod.STARTED]
    assert events.emit(events_mod.READY) is False and events_mod.mark_ready() is False
    events.close()
    assert [e["event"] for e in lines(path)] == [events_mod.STARTED]


@pytest.mark.parametrize("failure", ["authorizer", "writer"])
def test_r165_ev_19_dependency_setup_failure_never_emits_ready(hosted, monkeypatch, capfd, tmp_path, failure):
    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)
    path = to_file(monkeypatch, hosted, tmp_path)
    setattr(hosted, failure + "_error", RuntimeError(SECRET))
    assert cli.main(RUN) == cli.EXIT_HELD
    out, err = capfd.readouterr()
    assert receipt(out)["status"] == "held"
    assert [e["event"] for e in lines(path)] == [events_mod.STARTED]
    assert not any(isinstance(c, tuple) and c[0] == "first_fal_call" for c in hosted.calls)
    assert SECRET not in out + err + Path(path).read_text()


# --- --check -------------------------------------------------------------------

def no_fal(monkeypatch):
    import fal_provider
    import requests

    def forbidden(*args, **kwargs):
        raise AssertionError("Fal or network reached in --check")

    monkeypatch.setattr(fal_provider, "FalQueueClient", forbidden)
    monkeypatch.setattr(requests, "Session", forbidden)
    monkeypatch.setattr(requests, "request", forbidden)


def check_env(monkeypatch):
    no_fal(monkeypatch)
    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)
    monkeypatch.setenv("CONTAINER_APP_JOB_NAME", JOB_NAME)
    monkeypatch.setenv("CONTAINER_APP_JOB_EXECUTION_NAME", EXECUTION)
    monkeypatch.setenv("CONTAINER_APP_REPLICA_NAME", REPLICA)
    monkeypatch.delenv("ENABLE_FAL_ONE_CLIP", raising=False)


def test_r165_ev_20_check_emits_check_only_events_and_never_a_readiness_verdict(monkeypatch, pipefd):
    check_env(monkeypatch)
    pipefd.readouterr()
    assert pipefd.run(["--check", "--job-id", JOB]) == cli.EXIT_OK
    out, err = pipefd.readouterr()
    result = receipt(out)
    assert result.pop("worker_status_events") == {
        "mode": "check", "emitted": ["started", "check_completed"], "identity_gaps": ["execution", "replica"]}
    assert "ready_for_live_execution" not in result
    assert (result["status"], result["mode"], result["render_readiness"]) == (
        "check_completed", "check", "not_evaluated")
    assert result["automatic_retry_allowed"] is False
    monkeypatch.delenv(events_mod.FLAG)
    assert pipefd.run(["--check"]) == cli.EXIT_OK
    plain_out, plain_err = pipefd.readouterr()
    plain = receipt(plain_out)
    assert plain_err == "" and set(plain) == {"service", "ready_for_live_execution", "readiness_checks",
                                              "one_clip_enabled", "paid_worker_enabled"}   # flag-off unchanged
    for key in ("service", "readiness_checks", "one_clip_enabled", "paid_worker_enabled"):
        assert result[key] == plain[key]
    events = [json.loads(x) for x in err.splitlines()]
    assert [e["event"] for e in events] == [events_mod.STARTED, events_mod.CHECK_COMPLETED]
    assert events_mod.READY not in err
    assert all((e["job"], e["execution"], e["replica"]) == (JOB, None, None) for e in events)


def test_r165_ev_21_check_reports_identity_gaps(monkeypatch, pipefd):
    check_env(monkeypatch)
    monkeypatch.delenv("CONTAINER_APP_JOB_EXECUTION_NAME")
    pipefd.readouterr()
    assert pipefd.run(["--check", "--job-id", JOB]) == cli.EXIT_OK
    out, err = pipefd.readouterr()
    status = receipt(out)["worker_status_events"]
    assert status["identity_gaps"] == ["execution", "replica"]
    assert status["emitted"] == ["started", "check_completed"]
    assert all(json.loads(x)["execution"] is None for x in err.splitlines())


@pytest.mark.parametrize("argv", [["--check"], ["--check", "--job-id", "not-a-uuid"],
                                  ["--check", "--job-id", JOB.upper()]])
def test_r165_ev_22_check_without_a_valid_job_runs_contained_and_emits_nothing(monkeypatch, pipefd, argv):
    check_env(monkeypatch)
    contained = []
    real_check = cli.check

    def spy():
        contained.append(events_mod._contained())
        return real_check()

    monkeypatch.setattr(cli, "check", spy)
    pipefd.readouterr()
    assert pipefd.run(argv) == cli.EXIT_OK
    out, err = pipefd.readouterr()
    result = receipt(out)
    assert contained == [True]                                     # never uncontained
    assert result["worker_status_events"]["emitted"] == [] and "job" in result["worker_status_events"]["identity_gaps"]
    assert err == "" and "not-a-uuid" not in out and JOB.upper() not in out


def test_r165_ev_23_check_containment_failure_is_one_fixed_held_receipt(monkeypatch, pipefd):
    check_env(monkeypatch)
    monkeypatch.setattr(one_clip_output, "os", NoSinkOs())
    monkeypatch.setattr(cli, "check", lambda: pytest.fail("check ran without containment"))
    pipefd.readouterr()
    assert pipefd.run(["--check", "--job-id", JOB]) == cli.EXIT_HELD
    out, err = pipefd.readouterr()
    held = receipt(out)
    assert held == {"status": "held", "mode": "check", "phase": "output_containment",
                    "reason_code": "CHECK_OUTPUT_CONTAINMENT_FAILED", "reason": held["reason"],
                    "render_readiness": "not_evaluated", "automatic_retry_allowed": False,
                    "worker_status_events": {"mode": "check", "emitted": [], "identity_gaps": ["execution", "replica"]}}
    assert err == ""


def test_r165_ev_24_check_exception_is_one_fixed_redacted_held_receipt(monkeypatch, pipefd):
    check_env(monkeypatch)

    def explode():
        print(SECRET)
        os.write(2, SECRET.encode())
        raise RuntimeError(SECRET + " " + PROMPT)

    monkeypatch.setattr(cli, "check", explode)
    pipefd.readouterr()
    assert pipefd.run(["--check", "--job-id", JOB]) == cli.EXIT_HELD
    out, err = pipefd.readouterr()
    held = receipt(out)
    assert (held["status"], held["reason_code"], held["render_readiness"]) == (
        "held", "CHECK_FAILED", "not_evaluated")
    assert held["worker_status_events"]["emitted"] == ["started"]
    assert "worker." not in out
    assert SECRET not in out + err and PROMPT not in out + err and "RuntimeError" not in out + err
    assert [json.loads(x)["event"] for x in err.splitlines()] == [events_mod.STARTED]


def test_r165_ev_25_flag_off_check_is_unchanged(monkeypatch, capfd):
    no_fal(monkeypatch)
    monkeypatch.delenv(events_mod.FLAG, raising=False)
    monkeypatch.delenv("ENABLE_FAL_ONE_CLIP", raising=False)
    capfd.readouterr()
    assert cli.main(["--check", "--job-id", JOB]) == cli.EXIT_OK
    out, err = capfd.readouterr()
    assert set(receipt(out)) == {"service", "ready_for_live_execution", "readiness_checks",
                                 "one_clip_enabled", "paid_worker_enabled"} and err == ""


# --- worker output -> projector -> reporter --------------------------------------

SUB = "0b0b0b0b-1111-4222-8333-444444444444"
JOB_RID = f"/subscriptions/{SUB}/resourceGroups/rg-textvideo-dev/providers/Microsoft.App/jobs/{JOB_NAME}"
EXEC_RID = JOB_RID + "/executions/" + EXECUTION
LEDGER = "https://sttextvideo.table.core.windows.net/VideoJobs"
IMAGE = "fixture.azurecr.io/v43/fixture/worker@sha256:" + "7" * 64
MANIFEST = {"schema": projector.MANIFEST_SCHEMA, "job": JOB, "job_resource_id": JOB_RID,
            "execution": EXECUTION, "ledger_scope": LEDGER, "worker_image": IMAGE}
IDENTITY_GAPS = ["event_execution_identity_null", "event_replica_identity_null"]


def test_r165_ev_26_real_worker_lines_round_trip_through_projector_and_reporter(hosted, monkeypatch, pipefd):
    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)
    pipefd.readouterr()
    assert pipefd.run(RUN) == cli.EXIT_OK
    out, err = pipefd.readouterr()
    started, ready = [json.loads(x) for x in err.splitlines()]
    bundle = projector_bundle(started["utc"], ready["utc"], out_line=out.strip(), err_lines=err.splitlines())
    projected = projector.project(bundle, manifest=MANIFEST)
    assert (projected["mode"], projected["gaps"]) == ("render", IDENTITY_GAPS)
    report = reporter.startup_report(projected["report_input"])
    assert report["status"] == "application_ready"
    assert report["layers"]["application"]["ready_utc"] == ready["utc"]
    assert report["provider_submission"] == "durably_accepted" and report["automatic_retry_allowed"] is False
    # The same real lines with today's ledger row (no execution/replica) stay unknown.
    bundle["ledger"]["row"].update(execution_resource_id=None, replica=None)
    projected = projector.project(bundle, manifest=MANIFEST)
    assert projected["gaps"] == IDENTITY_GAPS + ["ledger_row_not_bound_to_execution_replica"]
    assert reporter.startup_report(projected["report_input"])["provider_submission"] == "unknown"


def test_r165_ev_27_real_check_lines_never_project_as_ready(monkeypatch, pipefd):
    check_env(monkeypatch)
    pipefd.readouterr()
    assert pipefd.run(["--check", "--job-id", JOB]) == cli.EXIT_OK
    out, err = pipefd.readouterr()
    started, done = [json.loads(x) for x in err.splitlines()]
    bundle = projector_bundle(started["utc"], done["utc"], out_line=out.strip(), err_lines=err.splitlines())
    container = bundle["arm_execution"]["body"]["properties"]["template"]["containers"][0]
    container["args"] = ["one_clip_pilot_cli.py", "--check", "--job-id", JOB]
    bundle["ledger"]["row"] = None
    projected = projector.project(bundle, manifest=MANIFEST)
    assert projected["mode"] == "check" and projected["report_input"]["application"]["ready_utc"] is None
    assert reporter.startup_report(projected["report_input"])["status"] == "application_started"
    assert "worker." not in out                      # the receipt is never a status record


def projector_bundle(started_utc, ready_utc, *, out_line, err_lines):
    from datetime import datetime, timedelta

    def at(base, seconds):
        t = datetime.fromisoformat(base[:-1] + "+00:00") + timedelta(seconds=seconds)
        return t.strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    later = at(ready_utc, 30)
    records = [{"resource_id": JOB_RID, "time_generated": at(ready_utc, 1), "stream": "stderr",
                "replica": REPLICA, "line": x} for x in err_lines]
    records.append({"resource_id": JOB_RID, "time_generated": at(ready_utc, 2), "stream": "stdout",
                    "replica": REPLICA, "line": out_line})
    return {
        "schema": projector.INPUT_SCHEMA, "as_of_utc": at(ready_utc, 40),
        "approved": {"job": JOB, "job_resource_id": JOB_RID, "execution": EXECUTION, "ledger_scope": LEDGER},
        "arm_start": {"source": "arm_job_start_response", "received_utc": at(started_utc, -5),
                      "body": {"name": EXECUTION, "id": EXEC_RID}},
        "arm_execution": {"source": "arm_execution_get", "observed_utc": later,
                          "body": {"name": EXECUTION, "id": EXEC_RID, "properties": {
                              "status": "Running",
                              "template": {"containers": [{
                                  "image": IMAGE, "command": ["python"], "args": ["one_clip_pilot_cli.py"] + RUN,
                                  "env": [{"name": "STUDIO_HOSTED_FAL_JOB_ID", "value": JOB},
                                          {"name": "STUDIO_HOSTED_FAL_WORKER", "value": "true"},
                                          {"name": "ENABLE_STUDIO_VAULT_RENDER", "value": "true"}]}]}}}},
        "arm_replicas": {"source": "arm_replica_list", "observed_utc": later,
                         "body": {"value": [{"name": REPLICA, "id": EXEC_RID + "/replicas/" + REPLICA,
                                             "properties": {"containers": [
                                                 {"runningState": "Running", "runningStateDetails": None}]}}]}},
        "worker_log": {"source": "log_analytics_console", "queried_utc": later, "records": records},
        "ledger": {"source": "durable_ledger_readback", "observed_utc": later, "scope": LEDGER,
                   "row": {"job": JOB, "state": "submitted", "request_id": "d98ea53d-a2a5-42d2-b62a-a7c9a93cbe54",
                           "submitted_utc": at(ready_utc, 3), "execution_resource_id": EXEC_RID,
                           "replica": REPLICA}},
    }


def test_r168_and_r165_share_stderr_without_changing_receipt(hosted, monkeypatch, pipefd):
    from job_timeline import FLAG, SCHEMA

    monkeypatch.setenv(events_mod.FLAG, events_mod.FLAG_VALUE)
    monkeypatch.setenv(FLAG, "stderr")
    pipefd.readouterr()
    assert pipefd.run(RUN) == cli.EXIT_OK
    out, err = pipefd.readouterr()
    assert receipt(out) == {"status": "completed"}
    rows = [json.loads(line) for line in err.splitlines()]
    assert [row["event"] for row in rows if row["event"] != SCHEMA] == [events_mod.STARTED, events_mod.READY]
    status = [row for row in rows if row["event"] == SCHEMA]
    assert [(row["stage"], row["outcome"]) for row in status] == [
        ("worker", "started"), ("worker", "ready"),
    ]
    assert {row["job_id"] for row in status} == {JOB}
    assert SECRET not in out + err and PROMPT not in out + err


def test_r168_held_worker_does_not_claim_provider_submission(hosted, monkeypatch, pipefd):
    from job_timeline import FLAG, SCHEMA

    monkeypatch.setenv(FLAG, "stderr")
    hosted.readiness_error = ValueError(SECRET)
    pipefd.readouterr()
    assert pipefd.run(RUN) == cli.EXIT_HELD
    out, err = pipefd.readouterr()
    assert receipt(out)["fal_submission"] == "not_attempted_in_execution"
    rows = [json.loads(line) for line in err.splitlines()]
    assert all(row["event"] == SCHEMA for row in rows)
    assert [(row["stage"], row["outcome"]) for row in rows] == [
        ("worker", "started"), ("worker", "held"), ("job", "held"),
    ]
    assert SECRET not in out + err
