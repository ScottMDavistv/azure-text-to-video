"""Read-only Linux listener/process evidence for the local 4.1 fallback.

The reviewed launcher supplies exact process pins and checkout paths; the
separate writer inventory supplies verified local-worker evidence. This
reader does not start, stop or signal processes, execute Azure or use tokens.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import subprocess

from v43_restore_gate import RestoreHeld, _LOCAL_API, _LOCAL_FLAGS, _LOCAL_STUDIO, _LOCAL_UNSET, _TREE


@dataclass(frozen=True)
class ListenerPin:
    pid: int
    start_ticks: int
    boot_id: str
    executable: Path
    cwd: Path
    argv_sha256: str


def _sha_prefix(kind: bytes, data: bytes) -> bytes:
    return hashlib.sha1(kind + b" " + str(len(data)).encode() + b"\0" + data).digest()


def _git(repo: Path, *args: str) -> bytes:
    env = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "GIT_OPTIONAL_LOCKS": "0",
           "GIT_CONFIG_NOSYSTEM": "1", "LC_ALL": "C"}
    run = subprocess.run(["/usr/bin/git", "-C", str(repo), *args], env=env,
                         stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=15)
    return run.stdout


def _tracked_tree(repo: Path) -> str:
    if _git(repo, "ls-files", "--others", "--exclude-standard", "-z"):
        raise RestoreHeld("local checkout has untracked files")
    index = _git(repo, "ls-files", "--stage", "-z")
    if not index:
        raise RestoreHeld("local checkout has no tracked source")
    root = {}
    for item in index.rstrip(b"\0").split(b"\0"):
        header, name = item.split(b"\t", 1)
        mode, oid, stage = header.split()
        *dirs, leaf = name.split(b"/")
        if stage != b"0" or mode not in (b"100644", b"100755") or any(
                item in (b"", b".", b"..", b".git") for item in [*dirs, leaf]):
            raise RestoreHeld("local checkout includes an unsupported index entry")
        path = repo / os.fsdecode(name)
        if path.resolve(strict=True) != path or not path.is_file():
            raise RestoreHeld("local tracked path is not a regular file")
        if path.stat().st_size > 32 * 1024 * 1024:
            raise RestoreHeld("local tracked file exceeds verification bound")
        blob = _sha_prefix(b"blob", path.read_bytes())
        if blob.hex().encode() != oid or bool(path.stat().st_mode & 0o100) != (mode == b"100755"):
            raise RestoreHeld("local tracked file differs from the index")
        branch = root
        for directory in dirs:
            branch = branch.setdefault(directory, {})
        if leaf in branch:
            raise RestoreHeld("duplicate tracked path")
        branch[leaf] = (mode, blob)

    def tree(entries):
        parts = []
        for name, value in entries.items():
            if type(value) is dict:
                parts.append((name + b"/", b"40000 " + name + b"\0" + tree(value)))
            else:
                mode, blob = value
                parts.append((name, mode + b" " + name + b"\0" + blob))
        return _sha_prefix(b"tree", b"".join(item for _, item in sorted(parts)))

    if index != _git(repo, "ls-files", "--stage", "-z"):
        raise RestoreHeld("local source index changed during capture")
    return tree(root).hex()


def _socket_inode(proc: Path, port: int) -> str:
    matches = []
    for version in ("tcp", "tcp6"):
        for line in (proc / "net" / version).read_text().splitlines()[1:]:
            fields = line.split()
            if len(fields) < 10:
                raise RestoreHeld("malformed socket inventory")
            ip, number = fields[1].rsplit(":", 1)
            if int(number, 16) == port and fields[3] == "0A":
                if version != "tcp" or ip != "0100007F" or not fields[9].isdigit() or fields[9] == "0":
                    raise RestoreHeld("listener bound outside the expected IPv4 loopback")
                matches.append(fields[9])
    if len(matches) != 1:
        raise RestoreHeld("expected exactly one loopback listener")
    return matches[0]


def _start_ticks(path: Path, pid: int) -> int:
    raw = (path / "stat").read_text()
    prefix, sep, tail = raw.rpartition(") ")
    if not sep or not prefix.startswith(f"{pid} ("):
        raise RestoreHeld("listener process identity was not readable")
    return int(tail.split()[19])


def _listener(proc: Path, pin: ListenerPin, port: int, boot: str, tree: str):
    if type(pin.pid) is not int or pin.pid <= 0 or pin.boot_id != boot:
        raise RestoreHeld("listener pin does not belong to this boot")
    p = proc / str(pin.pid)
    if (_start_ticks(p, pin.pid) != pin.start_ticks or
            (p / "exe").resolve(strict=True) != pin.executable or
            (p / "cwd").resolve(strict=True) != pin.cwd or
            hashlib.sha256((p / "cmdline").read_bytes()).hexdigest() != pin.argv_sha256 or
            os.readlink(p / "ns" / "net") != os.readlink(proc / "self" / "ns" / "net")):
        raise RestoreHeld("listener process differs from the exact launch pin")
    inode = _socket_inode(proc, port)
    expected = f"socket:[{inode}]"
    held = []
    for fd in (p / "fd").iterdir():
        try:
            held.append(os.readlink(fd))
        except FileNotFoundError:
            continue
    if expected not in held or _start_ticks(p, pin.pid) != pin.start_ticks or _socket_inode(proc, port) != inode:
        raise RestoreHeld("pinned process does not own the exact listening socket")
    result = {"pid": pin.pid, "startTicks": pin.start_ticks, "bootId": boot,
              "binding": f"127.0.0.1:{port}", "loadedTree": tree}
    env = {}
    watched = {*_LOCAL_FLAGS, *_LOCAL_UNSET, "VITE_VIDEO_API_ORIGIN", "V43_STUDIO_UPSTREAM_ORIGIN",
               "BASH_ENV", "ENV", "NODE_OPTIONS", "PYTHONPATH", "PYTHONHOME"}
    with (p / "environ").open("rb") as data:
        raw = data.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise RestoreHeld("listener configuration exceeded verification bound")
    names = {name.encode(): name for name in watched}
    for entry in raw.split(b"\0"):
        k, _, value = entry.partition(b"=")
        if k in names:
            key = names[k]
            if key in env:
                raise RestoreHeld("listener configuration is ambiguous")
            env[key] = value
    return result, env


def read_local_processes(*, checkout: Path, tree: str, api: ListenerPin, studio: ListenerPin,
                         read_worker_inventory, proc: Path = Path("/proc"), source_fingerprint=None):
    """Capture the local pair; the writer reader is a separately reviewed dependency.

    ``source_fingerprint`` defaults to the Git-index check. A checkout without a
    usable Git HEAD/index uses the reviewed manifest measurement from
    v43_local_restore_binding instead; both must return the approved tree ID.
    """
    try:
        if type(tree) is not str or not _TREE.fullmatch(tree) or checkout.resolve(strict=True) != checkout:
            raise RestoreHeld("checkout input is not an exact local target")
        if api.cwd not in (checkout, checkout / "backend") or studio.cwd not in (checkout, checkout / "frontend"):
            raise RestoreHeld("listener checkout differs from the approved target")
        # The old frontend uses the tracked Vite proxy. Do not infer its
        # destination from flags if any override file is present.
        for directory in (checkout, checkout / "frontend", checkout / "backend"):
            if any(path.name not in (".env.example", ".env.sample", ".env.template")
                   for path in directory.glob(".env*")):
                raise RestoreHeld("unexpected local environment override file")
        if (source_fingerprint or _tracked_tree)(checkout) != tree:
            raise RestoreHeld("checkout does not match the approved tree")
        boot = (proc / "sys/kernel/random/boot_id").read_text().strip()
        api_pin, api_env = _listener(proc, api, 8000, boot, tree)
        studio_pin, studio_env = _listener(proc, studio, 5173, boot, tree)
        override = {"BASH_ENV", "ENV", "NODE_OPTIONS", "PYTHONPATH", "PYTHONHOME", "V43_STUDIO_UPSTREAM_ORIGIN"}
        if (any(k in api_env or k in studio_env for k in _LOCAL_UNSET | override) or
                studio_env.get("VITE_VIDEO_API_ORIGIN", b"") != b"" or
                any(api_env.get(k) != v.encode() for k, v in _LOCAL_FLAGS.items())):
            raise RestoreHeld("observed local listener configuration is not the tested fence")
        workers = read_worker_inventory()
        if (type(workers) is not dict or set(workers) != {"inventory", "activeCount"} or
                workers["inventory"] != "complete" or type(workers["activeCount"]) is not int or workers["activeCount"] != 0):
            raise RestoreHeld("local writer inventory is incomplete or active")
        return {"workspacePristine": True, "loadedTree": tree, "processInventory": "complete",
                "localWorkerCount": 0, "fenceFlags": dict(_LOCAL_FLAGS), "unsetCredentialNames": sorted(_LOCAL_UNSET),
                "studioOrigin": _LOCAL_STUDIO, "upstreamOrigin": _LOCAL_API,
                "processes": {"api": api_pin, "studio": studio_pin}}
    except (OSError, IndexError, TypeError, ValueError, subprocess.SubprocessError) as exc:
        if isinstance(exc, RestoreHeld):
            raise
        raise RestoreHeld("local process or source inventory could not be collected") from exc
