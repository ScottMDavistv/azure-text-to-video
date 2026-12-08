"""Offline order checker for v4.3's window steps. It dispatches nothing.

Callers must verify each referenced receipt, including the owner's approvals,
before recording that event. Hashes bind the recorded evidence; they do not
authenticate an arbitrary transcript. A green result is never permission.
"""
import hashlib
import re
from datetime import timedelta

from v43_restore_gate import RestoreHeld, _object, _time, verify_local_fenced_restore


FORWARD = (
    "targets_and_artifacts_pinned",
    "preview_and_budget_verified",
    "live_plan_approved",
    "staged_dark",
    "images_readback",
    "fixtures_readback",
    "private_dependencies_verified",
    "rollback_rehearsal_verified",
    "baseline_fenced",
    "cutover_approved",
    "studio_switched",
    "synthetic_dispatch_claimed",
    "synthetic_journey_verified",
)
RECOVERY = ("restore_started", "a18_drained", "restore_fenced_verified", "grants_gone")
_HEX = re.compile(r"[a-f0-9]{64}", re.ASCII)


def _sha(value):
    return type(value) is str and _HEX.fullmatch(value) is not None


def next_checkpoint(*, plan_sha, events, stop_forward_at_utc, now, failed=False):
    """Suggest the next gate; restoring and reopening are intentionally distinct."""
    if not _sha(plan_sha) or type(events) is not list or type(failed) is not bool or now.utcoffset() != timedelta(0):
        raise RestoreHeld("invalid window transcript")
    cutoff = _time(stop_forward_at_utc)
    fi, ri, recovery, previous = 0, 0, False, None
    restore_evidence_sha, restore_evidence_at = None, None
    halted = False
    for evt in events:
        if type(evt) is not dict or evt.get("planSha256") != plan_sha or not _sha(evt.get("receiptSha256")):
            raise RestoreHeld("event is not bound to this window and its evidence")
        name = evt.get("name")
        at = _time(evt.get("atUtc"))
        if at > now or (previous is not None and previous >= at):
            raise RestoreHeld("window events must be strictly ordered and observed")
        previous = at
        if name == "forward_halted":
            if halted or recovery:
                raise RestoreHeld("forward halt must be recorded once before recovery")
            halted = True
            continue
        if name == "restore_started" and not recovery:
            if fi < 3:
                raise RestoreHeld("no approved live window to restore")
            recovery = True
        if recovery:
            if ri >= len(RECOVERY) or name != RECOVERY[ri]:
                raise RestoreHeld("forward or reopen action appears after restore began")
            ri += 1
            if name == "restore_fenced_verified":
                restore_evidence_sha = evt["receiptSha256"]
                restore_evidence_at = at
        else:
            if halted or fi >= len(FORWARD) or name != FORWARD[fi] or (fi >= 3 and at >= cutoff):
                raise RestoreHeld("forward steps out of order, duplicated, or after the cutoff")
            fi += 1
    if recovery:
        if ri < len(RECOVERY):
            next_gate = RECOVERY[ri]
        else:
            next_gate = ("ask_owner_separately_to_reopen" if now - restore_evidence_at <= timedelta(seconds=60)
                         else "refresh_fenced_readback_before_asking_owner")
    elif halted or failed or now >= cutoff or fi == len(FORWARD):
        next_gate = "restore_started" if fi >= 3 else "hold_no_live_changes"
    else:
        next_gate = FORWARD[fi]
    return {"nextGate": next_gate, "restoreEvidenceSha256": restore_evidence_sha,
            "liveAuthorized": False, "reopenAuthorized": False}


def verify_local_restore_checkpoint(*, plan_raw, target_raw, evidence_raw, rehearsal_raw,
                                    verified_drain_sha256, events, stop_forward_at_utc, now):
    """Bind verified local read-back to recovery order without dispatching or reopening."""
    _object(plan_raw)
    plan_sha = hashlib.sha256(plan_raw).hexdigest()
    args = dict(plan_sha=plan_sha, stop_forward_at_utc=stop_forward_at_utc, now=now)
    if next_checkpoint(events=events, **args)["nextGate"] != "restore_fenced_verified":
        raise RestoreHeld("restore verification is not the next recovery step")
    drain = events[-1]
    if drain["name"] != "a18_drained" or drain["receiptSha256"] != verified_drain_sha256:
        raise RestoreHeld("verified drain is not the drain for this recovery attempt")
    report = _object(evidence_raw)
    if _time(report.get("switchedAtUtc")) <= _time(drain["atUtc"]):
        raise RestoreHeld("local route was switched before or at the verified drain")
    receipt = verify_local_fenced_restore(plan_raw, evidence_raw, now=now, target_raw=target_raw,
                                          rehearsal_raw=rehearsal_raw,
                                          verified_drain_sha256=verified_drain_sha256)
    event = {"name": "restore_fenced_verified", "planSha256": plan_sha,
             "receiptSha256": receipt["evidenceSha256"], "atUtc": receipt["capturedAtUtc"]}
    return {"event": event, "receipt": receipt,
            **next_checkpoint(events=[*events, event], **args)}


def verify_private_checkpoint(*, plan_raw, images_receipt_raw, fixture_receipt_raw, private_plan_raw,
                              evidence_raw, events, now):
    """Derive the next event from verified observations, not a typed PASS.

    The independently verified fixture receipt pins the private proof plan
    after staging. This function never captures cloud evidence or switches routes.
    """
    from v43_private_paths import verify_private_paths

    plan = _object(plan_raw)
    cutoff = plan.get("stopForwardAtUtc")
    plan_sha = hashlib.sha256(plan_raw).hexdigest()
    args = dict(plan_sha=plan_sha, stop_forward_at_utc=cutoff, now=now)
    if next_checkpoint(events=events, **args)["nextGate"] != "private_dependencies_verified":
        raise RestoreHeld("private dependency verification is not the next window step")
    by_name = {event["name"]: event for event in events}
    stage = by_name["staged_dark"]
    images = by_name["images_readback"]
    fixtures = by_name["fixtures_readback"]
    fixture = _object(fixture_receipt_raw)
    private = _object(private_plan_raw)
    if (hashlib.sha256(fixture_receipt_raw).hexdigest() != fixtures["receiptSha256"] or
            fixture.get("status") != "isolated_fixture_verified" or
            _time(fixture.get("observedAtUtc")) != _time(fixtures["atUtc"]) or
            fixture.get("windowPlanSha256") != plan_sha or
            fixture.get("stageReceiptSha256") != stage["receiptSha256"] or
            fixture.get("imagesReceiptSha256") != images["receiptSha256"] or
            fixture.get("privateProofPlanSha256") != hashlib.sha256(private_plan_raw).hexdigest() or
            _time(private.get("stagedAtUtc")) != _time(stage["atUtc"]) or
            _time(private.get("stopForwardAtUtc")) != _time(cutoff)):
        raise RestoreHeld("private proof plan is not pinned to this staging and fixture receipt")

    image = _object(images_receipt_raw)
    if (hashlib.sha256(images_receipt_raw).hexdigest() != images["receiptSha256"] or
            image.get("status") != "publisher_copy_and_workload_pins_verified" or
            image.get("windowPlanSha256") != plan_sha or image.get("stageSha256") != stage["receiptSha256"] or
            _time(image.get("observedAtUtc")) != _time(images["atUtc"]) or
            type(image.get("imageDigests")) is not dict or set(image["imageDigests"]) != {"api", "worker"} or
            not isinstance(image.get("apiPrincipalId"), str) or not image["apiPrincipalId"] or
            type(private.get("operations")) is not list):
        raise RestoreHeld("private proof does not have this window's verified workload image read-back")
    for op in private["operations"]:
        if (type(op) is dict and op.get("dependency") == "acr" and
                op.get("imageDigest") != image["imageDigests"].get(str(op.get("workload")))):
            raise RestoreHeld("private registry image is not the deployed tested pin")
    receipt = verify_private_paths(private_plan_raw, evidence_raw, now=now,
                                   api_principal_id=image["apiPrincipalId"])
    report = _object(evidence_raw)
    after_fixtures = _time(fixtures["atUtc"])
    for row in report["operations"]:
        if _time(row["atUtc"]) <= after_fixtures:
            raise RestoreHeld("private proof predates verified fixtures")
        if row["dependency"] == "acr" and row["path"] == "inside":
            timings = (*row["dataEndpoints"].values(), row["layerTransfer"])
            if any(_time(timing["atUtc"]) <= after_fixtures for timing in timings):
                raise RestoreHeld("registry transfer predates verified fixtures")
    event = {"name": "private_dependencies_verified", "planSha256": plan_sha,
             "receiptSha256": receipt["evidenceSha256"], "atUtc": report["observedAtUtc"]}
    return {"event": event, "receipt": receipt, **next_checkpoint(events=[*events, event], **args)}
