from datetime import datetime, timezone
from pathlib import Path
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from v43_window_order import FORWARD, RECOVERY, next_checkpoint
from v43_restore_gate import RestoreHeld

SHA = "a" * 64
NOW = datetime(2026, 12, 6, 15, 1, tzinfo=timezone.utc)


def events(*phases):
    return [{"planSha256": SHA, "receiptSha256": "b" * 64, "name": p,
             "atUtc": f"2026-12-06T15:00:{i+1:02d}Z"} for i, p in enumerate(phases)]


def check(*phases, cutoff="2026-12-06T15:02:00Z", failed=False):
    return next_checkpoint(plan_sha=SHA, events=events(*phases), now=NOW,
                           stop_forward_at_utc=cutoff, failed=failed)


def test_cutover_needs_staging_proofs_and_explicit_owner_gate():
    assert check(*FORWARD[:9])["nextGate"] == "cutover_approved"
    with pytest.raises(RestoreHeld):
        check(*FORWARD[:9], "studio_switched")


def test_one_job_then_restore_and_separate_reopen():
    assert check(*FORWARD)["nextGate"] == "restore_started"
    with pytest.raises(RestoreHeld):
        check(*FORWARD[:12], "synthetic_dispatch_claimed")
    receipt = check(*FORWARD, *RECOVERY)
    assert receipt["nextGate"] == "ask_owner_separately_to_reopen"
    assert not receipt["reopenAuthorized"] and not receipt["liveAuthorized"]
    with pytest.raises(RestoreHeld):
        check(*FORWARD, *RECOVERY, "reopen_intake")


def test_failure_or_cutoff_cancels_remaining_forward_actions():
    assert check(*FORWARD[:6], cutoff="2026-12-06T15:00:59Z")["nextGate"] == "restore_started"
    assert check(*FORWARD[:10], failed=True)["nextGate"] == "restore_started"
    assert check(*FORWARD[:2], failed=True)["nextGate"] == "hold_no_live_changes"
    assert check(*FORWARD[:9], "forward_halted")["nextGate"] == "restore_started"
    with pytest.raises(RestoreHeld):
        check(*FORWARD[:9], "forward_halted", "cutover_approved")
    with pytest.raises(RestoreHeld):
        check(*FORWARD[:6], "restore_started", "studio_switched")


def test_recovery_stays_available_after_cutoff():
    phases = (*FORWARD[:6], *RECOVERY)
    actual = events(*phases)
    for i, evt in enumerate(actual[6:], 1):
        evt["atUtc"] = f"2026-12-06T15:00:{40+i:02d}Z"
    report = next_checkpoint(plan_sha=SHA, events=actual, now=NOW,
                             stop_forward_at_utc="2026-12-06T15:00:25Z")
    assert report["nextGate"] == "ask_owner_separately_to_reopen"


def test_stale_restore_receipt_requires_readback_refresh():
    clock = datetime(2026, 12, 6, 15, 5, tzinfo=timezone.utc)
    report = next_checkpoint(plan_sha=SHA, events=events(*FORWARD, *RECOVERY), now=clock,
                             stop_forward_at_utc="2026-12-06T15:02:00Z")
    assert report["nextGate"] == "refresh_fenced_readback_before_asking_owner"
    assert report["reopenAuthorized"] is False
