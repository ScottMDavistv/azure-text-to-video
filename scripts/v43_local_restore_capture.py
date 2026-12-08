"""Assemble a checked local read-back from two trusted host snapshots.

The caller supplies the reviewed host reader and a current verified A18 drain.
No process management, route edits, Azure calls, or reopen operations exist here.
"""

import hashlib
import json
import re

from v43_loopback_readback import collect_closed_loopback
from v43_restore_gate import (
    RestoreHeld, _LOCAL_API, _LOCAL_FLAGS, _LOCAL_STUDIO, _LOCAL_UNSET, _object, _time,
    verify_local_intake_rehearsal, verify_local_restore_target,
)
from v43_window_order import next_checkpoint, verify_local_restore_checkpoint

_PROCESS_KEYS = {"api", "studio"}
_PIN_KEYS = {"pid", "startTicks", "bootId", "binding", "loadedTree"}
_BOOT = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.ASCII)


def _check_snapshot(row, tree):
    required = {"workspacePristine", "loadedTree", "processInventory", "localWorkerCount",
                "fenceFlags", "unsetCredentialNames", "studioOrigin", "upstreamOrigin", "processes"}
    if (type(row) is not dict or set(row) != required or row["workspacePristine"] is not True or
            row["loadedTree"] != tree or row["processInventory"] != "complete" or
            type(row["localWorkerCount"]) is not int or row["localWorkerCount"] != 0 or
            row["fenceFlags"] != _LOCAL_FLAGS or row["unsetCredentialNames"] != sorted(_LOCAL_UNSET) or
            row["studioOrigin"] != _LOCAL_STUDIO or row["upstreamOrigin"] != _LOCAL_API):
        raise RestoreHeld("local process snapshot is incomplete or not fenced")
    processes = row["processes"]
    if type(processes) is not dict or set(processes) != _PROCESS_KEYS:
        raise RestoreHeld("expected separate API and Studio process pins")
    for name, port in (("api", 8000), ("studio", 5173)):
        pin = processes[name]
        if (type(pin) is not dict or set(pin) != _PIN_KEYS or
                any(type(pin[k]) is not int or pin[k] <= 0 for k in ("pid", "startTicks")) or
                type(pin["bootId"]) is not str or not _BOOT.fullmatch(pin["bootId"]) or
                pin["loadedTree"] != tree or pin["binding"] != f"127.0.0.1:{port}"):
            raise RestoreHeld("local listener identity, source, or bind address drifted")
    api, studio = processes["api"], processes["studio"]
    if api["pid"] == studio["pid"] or api["bootId"] != studio["bootId"]:
        raise RestoreHeld("local listeners do not identify the same boot and separate processes")


def capture_local_restore_checkpoint(*, plan_raw, target_raw, rehearsal_raw, verified_drain_sha256,
                                     events, stop_forward_at_utc, switched_at_utc, utc_now,
                                     read_processes, collect_route=collect_closed_loopback):
    plan = _object(plan_raw)
    plan_sha = hashlib.sha256(plan_raw).hexdigest()
    tree = verify_local_restore_target(plan_raw, target_raw)
    rehearsal_sha = verify_local_intake_rehearsal(rehearsal_raw, tree=tree)
    if (plan.get("baselineKind") != "local-wsl" or plan.get("oldStudioOrigin") != _LOCAL_STUDIO or
            plan.get("oldApiOrigin") != _LOCAL_API or plan.get("offlineRehearsalSha256") != rehearsal_sha):
        raise RestoreHeld("local target and rehearsal do not match the plan")
    now = utc_now()
    step = next_checkpoint(plan_sha=plan_sha, events=events, stop_forward_at_utc=stop_forward_at_utc, now=now)
    if (step["nextGate"] != "restore_fenced_verified" or events[-1]["receiptSha256"] != verified_drain_sha256 or
            not _time(events[-1]["atUtc"]) < _time(switched_at_utc) < now):
        raise RestoreHeld("no ordered, verified drain and completed switch for this capture")
    before = read_processes()
    _check_snapshot(before, tree)
    # Freeze before the probes so a caller cannot mutate and reuse its own dict.
    before_bytes = json.dumps(before, sort_keys=True)
    probes = collect_route(switched_at_utc=switched_at_utc, utc_now=utc_now)
    after = read_processes()
    _check_snapshot(after, tree)
    if json.dumps(after, sort_keys=True) != before_bytes:
        raise RestoreHeld("local processes or configuration changed during read-back")
    captured = utc_now()
    raw = json.dumps(after | {"planSha256": plan_sha, "switchedAtUtc": switched_at_utc,
                             "capturedAtUtc": captured.isoformat().replace("+00:00", "Z"),
                             "studioRouteProbe": probes, "offlineRehearsalSha256": rehearsal_sha,
                             "drainReceiptSha256": verified_drain_sha256},
                     sort_keys=True, separators=(",", ":")).encode()
    result = verify_local_restore_checkpoint(
        plan_raw=plan_raw, target_raw=target_raw, evidence_raw=raw, rehearsal_raw=rehearsal_raw,
        verified_drain_sha256=verified_drain_sha256, events=events,
        stop_forward_at_utc=stop_forward_at_utc, now=captured,
    )
    return result | {"evidenceRaw": raw}
