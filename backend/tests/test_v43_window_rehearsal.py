"""Offline simulation of the v4.3 gate sequence, not a live route switch."""

from copy import deepcopy
from datetime import timedelta
import hashlib
import json

import pytest

from test_v43_project_fixture import staged_packet
from test_v43_private_paths import image_receipt
from test_v43_restore_gate import LOCAL, LOCAL_PLAN, LOCAL_TARGET, REHEARSAL_RAW
from v43_project_fixture import verify_staged_fixture
from v43_restore_gate import RestoreHeld
from v43_window_order import next_checkpoint, verify_local_restore_checkpoint, verify_private_checkpoint

IMAGE_DIGESTS = {
    "api": "sha256:794f37e4f4082addb62c5900fac7c8832b4a2124b88b315e8cace2bf87751954",
    "worker": "sha256:411dfc75f1f058370afa905353af379ae45b575d88da672d95b4af57f6fc66b3",
}


def encoded(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def event(name, second, window_sha, evidence=b"simulated only"):
    return {"name": name, "atUtc": f"2026-12-06T15:00:{second:02d}Z",
            "planSha256": window_sha, "receiptSha256": sha(evidence)}


def run_through_private_gate(fault=None):
    args, capture, evidence_raw = staged_packet()
    plan = json.loads(args["window_plan_raw"]) | json.loads(LOCAL_PLAN)
    plan_raw = encoded(plan)
    window_sha = sha(plan_raw)
    evidence = json.loads(evidence_raw)
    private = json.loads(args["private_plan_raw"])
    for group in (private, evidence):
        for row in group["operations"]:
            if row["dependency"] == "acr":
                row["imageDigest"] = IMAGE_DIGESTS[row["workload"]]
    private_raw = encoded(private)
    evidence["planSha256"] = sha(private_raw)

    # Images and approval are simulated here; the private ACR digest observations
    # are independently compared against the pinned per-workload digests below.
    before = [row | {"planSha256": window_sha} for row in args["events"]]
    images_raw = image_receipt(before, window_sha, IMAGE_DIGESTS)
    capture["windowPlanSha256"] = window_sha
    if fault == "wrong digest":
        next(row for row in evidence["operations"]
             if (row["dependency"], row["workload"], row["path"]) == ("acr", "worker", "inside")
             )["imageDigest"] = IMAGE_DIGESTS["api"]
    elif fault == "missing dependency":
        evidence["operations"] = [row for row in evidence["operations"] if row["dependency"] != "queue"]
    elif fault == "prior run":
        evidence["planSha256"] = "e" * 64

    fixtures = verify_staged_fixture(
        window_plan_raw=plan_raw, private_plan_raw=private_raw, table_capture_raw=encoded(capture),
        events=before, now=args["now"],
    )
    journal = [*before, fixtures["event"]]
    proof = verify_private_checkpoint(
        plan_raw=plan_raw, images_receipt_raw=images_raw, fixture_receipt_raw=fixtures["receiptRaw"], private_plan_raw=private_raw,
        evidence_raw=encoded(evidence), events=journal, now=args["now"],
    )
    kwargs = {"plan_sha": window_sha, "stop_forward_at_utc": plan["stopForwardAtUtc"], "now": args["now"]}
    journal.extend([proof["event"], event("rollback_rehearsal_verified", 46, window_sha, REHEARSAL_RAW),
                    event("baseline_fenced", 47, window_sha)])
    return plan_raw, journal, kwargs


def test_healthy_rehearsal_reaches_approval_but_cannot_switch():
    _, journal, args = run_through_private_gate()
    checked = next_checkpoint(events=journal, **args)
    assert checked["nextGate"] == "cutover_approved"
    assert not checked["liveAuthorized"]
    with pytest.raises(RestoreHeld, match="out of order"):
        next_checkpoint(events=[*journal, event("studio_switched", 48, args["plan_sha"])], **args)


@pytest.mark.parametrize(("fault", "message"), [
    ("wrong digest", "registry image"),
    ("missing dependency", "every planned operation"),
    ("prior run", "another plan"),
])
def test_bad_evidence_cannot_reach_cutover(fault, message):
    with pytest.raises(RestoreHeld, match=message):
        run_through_private_gate(fault)


def test_simulated_failure_restores_closed_and_stale_proof_cannot_reopen():
    plan_raw, journal, args = run_through_private_gate()
    window_sha = args["plan_sha"]
    journal.extend([event("cutover_approved", 48, window_sha), event("studio_switched", 49, window_sha)])
    assert next_checkpoint(events=journal, failed=True, **args)["nextGate"] == "restore_started"
    journal.extend([event("forward_halted", 50, window_sha), event("restore_started", 51, window_sha),
                    event("a18_drained", 52, window_sha)])
    capture = deepcopy(LOCAL)
    capture.update(planSha256=window_sha, switchedAtUtc="2026-12-06T15:00:53Z",
                   capturedAtUtc="2026-12-06T15:00:54Z", drainReceiptSha256=journal[-1]["receiptSha256"])
    capture["studioRouteProbe"]["observedAtUtc"] = capture["capturedAtUtc"]

    def restore(record, **override):
        return verify_local_restore_checkpoint(
            plan_raw=plan_raw, target_raw=LOCAL_TARGET, evidence_raw=encoded(record), rehearsal_raw=REHEARSAL_RAW,
            verified_drain_sha256=journal[-1]["receiptSha256"], events=journal,
            stop_forward_at_utc=args["stop_forward_at_utc"], now=override.get("now", args["now"]),
        )

    bad = deepcopy(capture)
    bad["studioRouteProbe"]["projectReadStatus"] = 200
    with pytest.raises(RestoreHeld):
        restore(bad)
    stale = args["now"] + timedelta(minutes=2)
    with pytest.raises(RestoreHeld, match="stale"):
        restore(capture, now=stale)

    result = restore(capture)
    assert result["nextGate"] == "grants_gone"
    assert not result["reopenAuthorized"]
    completed = [*journal, result["event"], event("grants_gone", 55, window_sha)]
    assert next_checkpoint(events=completed, **args)["nextGate"] == "ask_owner_separately_to_reopen"
    with pytest.raises(RestoreHeld, match="reopen"):
        next_checkpoint(events=[*completed, event("reopen_intake", 56, window_sha)], **args)
    stale_result = next_checkpoint(events=completed, **(args | {"now": stale}))
    assert stale_result["nextGate"] == "refresh_fenced_readback_before_asking_owner"
    assert not stale_result["reopenAuthorized"]
