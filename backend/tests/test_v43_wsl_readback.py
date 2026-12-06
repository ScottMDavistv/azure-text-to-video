import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from v43_local_restore_capture import capture_local_restore_checkpoint
from v43_restore_gate import RestoreHeld, _LOCAL_FLAGS
from v43_window_order import FORWARD
from v43_wsl_readback import ListenerPin, _socket_inode, _start_ticks, _tracked_tree, read_local_processes
from test_v43_restore_gate import LOCAL_REHEARSAL, local_target


FIXTURE = r"""
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json, sys
port = int(sys.argv[1])

class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass
    def do_GET(self):
        if port == 5173:
            conn = HTTPConnection("127.0.0.1", 8000, timeout=2)
            try:
                conn.request("GET", self.path)
                r = conn.getresponse()
                status, body = r.status, r.read()
            finally:
                conn.close()
        else:
            if self.path == "/health":
                status, body = 200, {"status":"healthy", "service":"textvideo-api"}
            elif self.path.startswith("/projects/"):
                status, body = 503, {"detail":"Authenticated video jobs are disabled"}
            else:
                status, body = 503, {"detail":"Job API authentication is not configured"}
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

with HTTPServer(("127.0.0.1", port), Handler) as server:
    print("ready", flush=True)
    server.serve_forever()
"""


def _create_repo(repo):
    repo.mkdir()
    (repo / "app.py").write_text(FIXTURE)
    for args in (("init", "-q"), ("add", "app.py")):
        subprocess.run(["/usr/bin/git", "-C", str(repo), *args], check=True, capture_output=True)
    return subprocess.check_output(["/usr/bin/git", "-C", str(repo), "write-tree"], text=True).strip()


def _pin(p, repo):
    proc = Path("/proc") / str(p.pid)
    return ListenerPin(p.pid, _start_ticks(proc, p.pid), Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                       (proc / "exe").resolve(strict=True), repo,
                       hashlib.sha256((proc / "cmdline").read_bytes()).hexdigest())


def test_workspace_fingerprint_matches_index_and_catches_changed_bytes(tmp_path):
    repo = tmp_path / "repo"
    wanted = _create_repo(repo)
    assert _tracked_tree(repo) == wanted
    (repo / "app.py").write_text("different\n")
    with pytest.raises(RestoreHeld, match="differs"):
        _tracked_tree(repo)


def test_socket_inventory_refuses_additional_or_non_loopback_listener(tmp_path):
    net = tmp_path / "net"
    net.mkdir()
    (net / "tcp6").write_text("header\n")
    def line(address, inode):
        return f" 0: {address}:1F40 00000000:0000 0A 00000000:00000000 00:00000000 00000000 0 0 {inode}\n"
    tcp = net / "tcp"
    tcp.write_text("header\n" + line("0100007F", "51"))
    assert _socket_inode(tmp_path, 8000) == "51"
    for extra in (line("0100007F", "52"), line("00000000", "52")):
        tcp.write_text("header\n" + line("0100007F", "51") + extra)
        with pytest.raises(RestoreHeld):
            _socket_inode(tmp_path, 8000)


@pytest.mark.skipif(os.environ.get("V43_RUN_DISPOSABLE_LOOPBACK") != "1",
                    reason="requires explicit disposable local fixture environment")
def test_real_proc_and_http_capture_restores_fenced_without_reopen(tmp_path):
    repo = tmp_path / "repo"
    tree = _create_repo(repo)
    proc = Path("/proc")
    kids = []
    try:
        for port in (8000, 5173):
            p = subprocess.Popen([sys.executable, "-I", "-B", str(repo / "app.py"), str(port)],
                                 cwd=repo, env={"PATH": "/usr/bin:/bin", **_LOCAL_FLAGS},
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            kids.append(p)
            # Only disposable test children are started or stopped here.
            until = time.monotonic() + 5
            while True:
                if p.poll() is not None:
                    pytest.fail(p.stderr.read())
                try:
                    _socket_inode(proc, port)
                    break
                except RestoreHeld:
                    if time.monotonic() >= until:
                        pytest.fail("fixture listener unavailable")
                    time.sleep(0.01)
        api, studio = [_pin(p, repo) for p in kids]
        def read():
            return read_local_processes(checkout=repo, tree=tree, api=api, studio=studio,
                                        read_worker_inventory=lambda: {"inventory":"complete","activeCount":0})
        assert read()["loadedTree"] == tree
        with pytest.raises(RestoreHeld, match="inventory"):
            read_local_processes(checkout=repo, tree=tree, api=api, studio=studio,
                                 read_worker_inventory=lambda: {"inventory":"partial","activeCount":0})
        rehearsal = json.dumps(copy.deepcopy(LOCAL_REHEARSAL) | {"sourceTree": tree}).encode()
        target_raw = local_target(tree)
        plan = json.dumps({"targetSha256": hashlib.sha256(target_raw).hexdigest(), "tree":tree, "baselineKind":"local-wsl", "oldStudioOrigin":"http://localhost:5173",
                           "oldApiOrigin":"http://127.0.0.1:8000",
                           "offlineRehearsalSha256":hashlib.sha256(rehearsal).hexdigest()}).encode()
        start = datetime.now(timezone.utc)
        def stamp(delta):
            return (start + timedelta(seconds=delta)).isoformat().replace("+00:00","Z")
        sha = hashlib.sha256(plan).hexdigest()
        drain = "a" * 64
        events = [{"name":name, "planSha256":sha, "receiptSha256":drain, "atUtc":stamp(i - 10)}
                  for i, name in enumerate([*FORWARD[:3], "restore_started", "a18_drained"])]
        result = capture_local_restore_checkpoint(
            plan_raw=plan, target_raw=target_raw, rehearsal_raw=rehearsal, verified_drain_sha256=drain, events=events,
            stop_forward_at_utc=stamp(120), switched_at_utc=stamp(-1),
            utc_now=lambda: datetime.now(timezone.utc), read_processes=read,
        )
        assert result["nextGate"] == "grants_gone"
        assert result["reopenAuthorized"] is False
        assert result["receipt"]["status"] == "restored_fenced_owner_decision_pending"
    finally:
        for p in kids:
            p.terminate()
            p.communicate(timeout=5)
