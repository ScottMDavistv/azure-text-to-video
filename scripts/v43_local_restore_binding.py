"""Bind the running WSL 4.1 fallback to a reproducible restore target, offline.

The active 4.1 checkout had no resolvable Git HEAD at the last readback, so a
HEAD/branch name cannot identify it. Identity here is content, not a ref:

* source  - every file of an approved Git tree (path, mode, blob ID), measured
            from the working files without Git. Missing, changed or extra
            files, symlinks, and local .env overrides hold. The result is the
            same 40-hex tree ID the existing restore checker already uses.
* runtime - exact SHA-256 of named runtime/build artifacts (dependency lock
            snapshots, the interpreter config) that the source tree does not
            cover.
* launcher- the exact launcher file bytes and the listener argv pins.
* writers - complete, fresh inventories of old and test writers, in-flight
            jobs, deployments and unresolved dispatches. Missing inventory or
            a second enabled writer holds.

Nothing here starts, stops or signals a process, edits a route, touches the
running 4.1 checkout, calls Azure, or reopens intake. A restore result always
returns ``reopenAuthorized: False``; reopening is a separate decision.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess

from v43_restore_gate import RestoreHeld, _object, _time
from v43_wsl_readback import _sha_prefix

# Runtime-only directories that never carry tracked source. Their contents are
# bound separately through ``runtime_artifacts`` when they matter.
RUNTIME_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache",
                          ".mypy_cache", ".ruff_cache"})
_ENV_TEMPLATES = frozenset({".env.example", ".env.sample", ".env.template"})
_INVENTORIES = ("oldWriters", "testWriters", "inFlightJobs", "deployments", "unresolvedDispatches")
_SETTLED_DEPLOYMENT = frozenset({"Succeeded", "Failed", "Canceled", "Stopped"})
INVENTORY_MAX_AGE = timedelta(seconds=60)
_MAX_FILE = 32 * 1024 * 1024


def tree_manifest(repo: Path, rev: str) -> dict[str, tuple[str, str]]:
    """Approved manifest from a reviewed local Git object (never the running checkout)."""
    env = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "GIT_CONFIG_NOSYSTEM": "1", "LC_ALL": "C"}
    out = subprocess.run(["/usr/bin/git", "-C", str(repo), "ls-tree", "-r", "-z", "--full-tree", rev],
                         env=env, capture_output=True, check=True, timeout=30).stdout
    manifest = {}
    for item in out.rstrip(b"\0").split(b"\0"):
        header, name = item.split(b"\t", 1)
        mode, kind, oid = header.split()
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            raise RestoreHeld("approved tree contains an unsupported entry")
        manifest[os.fsdecode(name)] = (mode.decode(), oid.decode())
    return manifest


def manifest_tree_id(manifest) -> str:
    root = {}
    for name, (mode, oid) in manifest.items():
        *dirs, leaf = name.encode().split(b"/")
        branch = root
        for d in dirs:
            branch = branch.setdefault(d, {})
        branch[leaf] = (mode.encode(), bytes.fromhex(oid))

    def tree(entries):
        parts = []
        for name, value in entries.items():
            if type(value) is dict:
                parts.append((name + b"/", b"40000 " + name + b"\0" + tree(value)))
            else:
                parts.append((name, value[0] + b" " + name + b"\0" + value[1]))
        return _sha_prefix(b"tree", b"".join(p for _, p in sorted(parts)))
    return tree(root).hex()


def measure_checkout(checkout: Path, manifest, *, runtime_artifacts=None) -> str:
    """Git-free, read-only measurement. Returns the approved tree ID or holds."""
    if checkout.resolve(strict=True) != checkout or not checkout.is_dir():
        raise RestoreHeld("restore checkout is not an exact local directory")
    if not manifest:
        raise RestoreHeld("approved restore manifest is empty")
    seen = set()
    for dirpath, dirnames, filenames in os.walk(checkout, followlinks=False):
        here = Path(dirpath)
        rel_dir = here.relative_to(checkout)
        dirnames[:] = sorted(d for d in dirnames if d not in RUNTIME_DIRS)
        for d in dirnames:
            if (here / d).is_symlink():
                raise RestoreHeld("restore checkout contains a directory link")
        for f in filenames:
            path = here / f
            rel = (rel_dir / f).as_posix()
            if f.startswith(".env") and f not in _ENV_TEMPLATES:
                raise RestoreHeld("unexpected local environment override file")
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise RestoreHeld("restore checkout contains a non-regular file")
            if rel not in manifest:
                raise RestoreHeld("restore checkout has a file outside the approved tree")
            if info.st_size > _MAX_FILE:
                raise RestoreHeld("restore file exceeds verification bound")
            mode, oid = manifest[rel]
            if (_sha_prefix(b"blob", path.read_bytes()).hex() != oid or
                    bool(info.st_mode & 0o100) != (mode == "100755")):
                raise RestoreHeld("restore checkout file differs from the approved tree")
            seen.add(rel)
    if seen != set(manifest):
        raise RestoreHeld("restore checkout is missing approved files")
    for rel, digest in (runtime_artifacts or {}).items():
        path = checkout / rel
        if (path.is_symlink() or not path.is_file() or not re.fullmatch(r"[0-9a-f]{64}", str(digest)) or
                hashlib.sha256(path.read_bytes()).hexdigest() != digest):
            raise RestoreHeld("runtime or build artifact differs from its approved pin")
    return manifest_tree_id(manifest)


def manifest_fingerprint(manifest, *, runtime_artifacts=None):
    """Drop-in source fingerprint for v43_wsl_readback.read_local_processes."""
    return lambda checkout: measure_checkout(checkout, manifest, runtime_artifacts=runtime_artifacts)


def verify_launcher(path: Path, approved_sha256: str, *, checkout: Path) -> str:
    if (path.is_symlink() or not path.is_file() or path.resolve(strict=True) != path or
            not re.fullmatch(r"[0-9a-f]{64}", str(approved_sha256))):
        raise RestoreHeld("launcher is not an exact regular file")
    if checkout not in path.parents:
        raise RestoreHeld("launcher is outside the approved restore checkout")
    if hashlib.sha256(path.read_bytes()).hexdigest() != approved_sha256:
        raise RestoreHeld("launcher bytes differ from the approved restore launcher")
    return approved_sha256


def verify_writer_inventory(raw: bytes, *, plan_sha256: str, now: datetime, designated_writer=None) -> dict:
    """One-writer gate before any switch. Missing inventory or a second writer holds."""
    doc = _object(raw)
    if set(doc) != {"planSha256", "capturedAtUtc", *_INVENTORIES} or doc["planSha256"] != plan_sha256:
        raise RestoreHeld("writer inventory is incomplete or bound to another plan")
    captured = _time(doc["capturedAtUtc"])
    if now.utcoffset() != timedelta(0) or not captured <= now or now - captured > INVENTORY_MAX_AGE:
        raise RestoreHeld("writer inventory is stale or from the future")
    sections = {}
    for name in _INVENTORIES:
        sec = doc[name]
        if type(sec) is not dict or set(sec) != {"complete", "items"} or sec["complete"] is not True or \
                type(sec["items"]) is not list:
            raise RestoreHeld(f"{name} inventory is missing or incomplete")
        ids = [i.get("id") if type(i) is dict else None for i in sec["items"]]
        if any(type(x) is not str or not x for x in ids) or len(set(ids)) != len(ids):
            raise RestoreHeld(f"{name} inventory has unidentified or duplicate entries")
        sections[name] = sec["items"]
    writers = sections["oldWriters"] + sections["testWriters"]
    if len({w["id"] for w in writers}) != len(writers):
        raise RestoreHeld("a writer appears in both old and test inventories")
    if any(w.get("state") not in ("enabled", "fenced") for w in writers):
        raise RestoreHeld("writer state is ambiguous")
    enabled = sorted(w["id"] for w in writers if w["state"] == "enabled")
    if len(enabled) > 1:
        raise RestoreHeld("more than one writer is enabled")
    if enabled and enabled != [designated_writer]:
        raise RestoreHeld("the enabled writer is not the designated one")
    if sections["inFlightJobs"]:
        raise RestoreHeld("in-flight jobs are not settled")
    if sections["unresolvedDispatches"]:
        raise RestoreHeld("unresolved dispatches remain")
    if any(d.get("state") not in _SETTLED_DEPLOYMENT for d in sections["deployments"]):
        raise RestoreHeld("a deployment is not settled")
    return {"status": "writer_inventory_complete", "enabledWriters": enabled,
            "inventorySha256": hashlib.sha256(raw).hexdigest(), "reopenAuthorized": False}
