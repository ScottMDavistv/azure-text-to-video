"""Offline rehearsal of the WSL-only 4.1 restore binding and one-writer gate.

Everything runs in a disposable copy under tmp_path. The real Windows/WSL 4.1
launcher, its route and its writer inventory are not touched or certified.
"""
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from v43_local_restore_binding import (  # noqa: E402
    manifest_fingerprint, measure_checkout, tree_manifest, verify_launcher, verify_writer_inventory,
)
from v43_local_restore_capture import capture_local_restore_checkpoint  # noqa: E402
from v43_restore_gate import RestoreHeld, _LOCAL_FLAGS  # noqa: E402
from v43_window_order import FORWARD  # noqa: E402
from v43_wsl_readback import ListenerPin, _socket_inode, _start_ticks, _tracked_tree, read_local_processes  # noqa: E402
from test_v43_restore_gate import LOCAL_REHEARSAL, local_target  # noqa: E402

# Studio proxies to the upstream port given on its command line, so a wrong
# route is a real misroute rather than a changed assertion.
APP = r"""
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json, sys
port, upstream = int(sys.argv[1]), int(sys.argv[2])
class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def do_GET(self):
        if port == 5173:
            try:
                c = HTTPConnection("127.0.0.1", upstream, timeout=2)
                c.request("GET", self.path)
                r = c.getresponse(); status, body = r.status, r.read()
                c.close()
            except OSError:
                status, body = 502, b'{"detail":"bad gateway"}'
        else:
            if self.path == "/health":
                status, body = 200, {"status": "healthy", "service": "textvideo-api"}
            elif self.path.startswith("/projects/"):
                status, body = 503, {"detail": "Authenticated video jobs are disabled"}
            else:
                status, body = 503, {"detail": "Job API authentication is not configured"}
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)
with HTTPServer(("127.0.0.1", port), H) as s:
    s.serve_forever()
"""
LAUNCH = "#!/bin/sh\n# reviewed fixture launcher: no installs, no secrets\nexec python3 app.py \"$@\"\n"


def _approved(tmp_path):
    """Reviewed source (a Git object) and a disposable no-HEAD copy of it."""
    src = tmp_path / "approved"
    src.mkdir()
    (src / "app.py").write_text(APP)
    (src / "launch.sh").write_text(LAUNCH)
    (src / "launch.sh").chmod(0o755)
    (src / "frontend").mkdir()
    (src / "frontend" / "package-lock.json").write_text('{"lockfileVersion":3}\n')
    git = ["/usr/bin/git", "-C", str(src)]
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.email=x@example.invalid", "-c", "user.name=x", "commit", "-qm", "4.1 fixture"]):
        subprocess.run(git + args, check=True, capture_output=True)
    manifest = tree_manifest(src, "HEAD")
    tree = subprocess.check_output(git + ["rev-parse", "HEAD^{tree}"], text=True).strip()
    copy_ = tmp_path / "video-render-4.1-copy"
    shutil.copytree(src, copy_)
    shutil.rmtree(copy_ / ".git")  # the running checkout has no resolvable HEAD
    (copy_ / "node_modules").mkdir()
    (copy_ / "node_modules" / ".package-lock.json").write_text('{"resolved":"fixture"}\n')
    runtime = {"node_modules/.package-lock.json":
               hashlib.sha256((copy_ / "node_modules" / ".package-lock.json").read_bytes()).hexdigest()}
    return copy_, manifest, tree, runtime


def test_no_head_checkout_binds_by_content_to_the_approved_tree(tmp_path):
    checkout, manifest, tree, runtime = _approved(tmp_path)
    with pytest.raises(Exception):
        _tracked_tree(checkout)  # the Git-index path cannot identify it
    assert measure_checkout(checkout, manifest, runtime_artifacts=runtime) == tree


@pytest.mark.parametrize("change,match", [
    (lambda c: (c / "app.py").write_text(APP + "\n# drift\n"), "differs from the approved tree"),
    (lambda c: (c / "extra.py").write_text("x"), "outside the approved tree"),
    (lambda c: (c / "frontend" / "package-lock.json").unlink(), "missing approved files"),
    (lambda c: (c / ".env").write_text("FAL_KEY=x"), "environment override"),
    (lambda c: (c / "app.py").chmod(0o755), "differs from the approved tree"),
    (lambda c: (c / "node_modules" / ".package-lock.json").write_text("{}"), "runtime or build artifact"),
    (lambda c: os.symlink("/etc/hostname", c / "link"), "non-regular"),
])
def test_wrong_source_or_runtime_is_refused(tmp_path, change, match):
    checkout, manifest, _, runtime = _approved(tmp_path)
    change(checkout)
    with pytest.raises(RestoreHeld, match=match):
        measure_checkout(checkout, manifest, runtime_artifacts=runtime)


def test_wrong_launcher_is_refused(tmp_path):
    checkout, *_ = _approved(tmp_path)
    good = hashlib.sha256(LAUNCH.encode()).hexdigest()
    assert verify_launcher(checkout / "launch.sh", good, checkout=checkout) == good
    with pytest.raises(RestoreHeld, match="differ"):
        verify_launcher(checkout / "launch.sh", "0" * 64, checkout=checkout)
    other = tmp_path / "other-launch.sh"
    other.write_text(LAUNCH)
    with pytest.raises(RestoreHeld, match="outside"):
        verify_launcher(other, good, checkout=checkout)


NOW = datetime(2026, 12, 7, 22, 0, tzinfo=timezone.utc)


def _inventory(**edit):
    doc = {"planSha256": "a" * 64, "capturedAtUtc": "2026-12-07T21:59:30Z",
           "oldWriters": {"complete": True, "items": [{"id": "wsl-4.1-api", "state": "fenced"}]},
           "testWriters": {"complete": True, "items": [{"id": "a18-api", "state": "fenced"},
                                                       {"id": "a18-worker", "state": "fenced"}]},
           "inFlightJobs": {"complete": True, "items": []},
           "deployments": {"complete": True, "items": [{"id": "dep-1", "state": "Succeeded"}]},
           "unresolvedDispatches": {"complete": True, "items": []}}
    for k, v in edit.items():
        doc[k] = v
    return json.dumps(doc).encode()


def test_one_writer_gate_passes_only_complete_fenced_inventory():
    out = verify_writer_inventory(_inventory(), plan_sha256="a" * 64, now=NOW)
    assert out["enabledWriters"] == [] and out["reopenAuthorized"] is False


@pytest.mark.parametrize("edit,match", [
    ({"inFlightJobs": {"complete": False, "items": []}}, "inFlightJobs inventory"),
    ({"deployments": None}, "deployments inventory"),
    ({"testWriters": {"complete": True, "items": [{"id": "a18-api", "state": "enabled"},
                                                  {"id": "a18-worker", "state": "enabled"}]}}, "more than one"),
    ({"oldWriters": {"complete": True, "items": [{"id": "wsl-4.1-api", "state": "enabled"}]}}, "designated"),
    ({"oldWriters": {"complete": True, "items": [{"id": "wsl-4.1-api", "state": "unknown"}]}}, "ambiguous"),
    ({"inFlightJobs": {"complete": True, "items": [{"id": "job-1"}]}}, "in-flight"),
    ({"unresolvedDispatches": {"complete": True, "items": [{"id": "d-1"}]}}, "unresolved"),
    ({"deployments": {"complete": True, "items": [{"id": "dep-1", "state": "Running"}]}}, "not settled"),
    ({"capturedAtUtc": "2026-12-07T21:58:59Z"}, "stale"),
    ({"capturedAtUtc": "2026-12-07T22:00:01Z"}, "future"),
    ({"planSha256": "b" * 64}, "another plan"),
])
def test_one_writer_gate_holds(edit, match):
    with pytest.raises(RestoreHeld, match=match):
        verify_writer_inventory(_inventory(**edit), plan_sha256="a" * 64, now=NOW)


def _start(checkout, port, upstream):
    p = subprocess.Popen(["/bin/sh", str(checkout / "launch.sh"), str(port), str(upstream)], cwd=checkout,
                         env={"PATH": "/usr/bin:/bin", **_LOCAL_FLAGS},
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    until = time.monotonic() + 5
    while True:
        if p.poll() is not None:
            pytest.fail(p.stderr.read())
        try:
            _socket_inode(Path("/proc"), port)
            return p
        except RestoreHeld:
            if time.monotonic() >= until:
                pytest.fail("fixture listener unavailable")
            time.sleep(0.02)


def _pin(p, checkout):
    proc = Path("/proc") / str(p.pid)
    return ListenerPin(p.pid, _start_ticks(proc, p.pid), Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                       (proc / "exe").resolve(strict=True), checkout,
                       hashlib.sha256((proc / "cmdline").read_bytes()).hexdigest())


@pytest.mark.skipif(os.environ.get("V43_RUN_DISPOSABLE_LOOPBACK") != "1",
                    reason="requires explicit disposable local fixture environment")
@pytest.mark.parametrize("upstream,ok", [(8000, True), (8001, False)])
def test_disposable_restore_rehearsal_correct_route_healthy_and_fenced(tmp_path, upstream, ok):
    checkout, manifest, tree, runtime = _approved(tmp_path)
    kids = []
    try:
        kids.append(_start(checkout, 8000, 0))
        kids.append(_start(checkout, 5173, upstream))
        api, studio = (_pin(p, checkout) for p in kids)
        fingerprint = manifest_fingerprint(manifest, runtime_artifacts=runtime)

        def read():
            return read_local_processes(checkout=checkout, tree=tree, api=api, studio=studio,
                                        read_worker_inventory=lambda: {"inventory": "complete", "activeCount": 0},
                                        source_fingerprint=fingerprint)
        rehearsal = json.dumps(copy.deepcopy(LOCAL_REHEARSAL) | {"sourceTree": tree}).encode()
        target_raw = local_target(tree)
        plan = json.dumps({"targetSha256": hashlib.sha256(target_raw).hexdigest(), "tree": tree,
                           "baselineKind": "local-wsl", "oldStudioOrigin": "http://localhost:5173",
                           "oldApiOrigin": "http://127.0.0.1:8000",
                           "offlineRehearsalSha256": hashlib.sha256(rehearsal).hexdigest()}).encode()
        start = datetime.now(timezone.utc)

        def stamp(d):
            return (start + timedelta(seconds=d)).isoformat().replace("+00:00", "Z")
        sha, drain = hashlib.sha256(plan).hexdigest(), "a" * 64
        events = [{"name": n, "planSha256": sha, "receiptSha256": drain, "atUtc": stamp(i - 10)}
                  for i, n in enumerate([*FORWARD[:3], "restore_started", "a18_drained"])]
        kw = dict(plan_raw=plan, target_raw=target_raw, rehearsal_raw=rehearsal, verified_drain_sha256=drain,
                  events=events, stop_forward_at_utc=stamp(120), switched_at_utc=stamp(-1),
                  utc_now=lambda: datetime.now(timezone.utc), read_processes=read)
        if ok:
            result = capture_local_restore_checkpoint(**kw)
            assert result["receipt"]["status"] == "restored_fenced_owner_decision_pending"
            assert result["reopenAuthorized"] is False
            probe = json.loads(result["evidenceRaw"])["studioRouteProbe"]
            assert (probe["healthStatus"], probe["projectReadStatus"], probe["legacyReadStatus"]) == (200, 503, 503)
            # A wrong source under the same live listeners is refused.
            (checkout / "app.py").write_text(APP + "\n# drift\n")
            with pytest.raises(RestoreHeld, match="approved tree"):
                read()
        else:
            with pytest.raises(RestoreHeld, match="Studio proxy"):
                capture_local_restore_checkpoint(**kw)
    finally:
        for p in kids:
            p.terminate()
            p.communicate(timeout=5)
