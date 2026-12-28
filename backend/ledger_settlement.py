"""R184 step 2: the settlement tick, run by the settlement job on every start and schedule.

``call(name, body)`` sends one command to the ledger writer as the Settle identity and returns
(status, json). The tick is restart-safe by construction: it rediscovers all release work from
durable ledger rows (pending_release_work) instead of remembering it, and every release is
idempotent, so a crash or a lost reply at any point is recovered by the next tick.

Step-2a Low: the tick's report is progress, never an accounting receipt. The ledger's durable
release records are the only accounting total. For each request the report says how much the
replies it received showed as released, whether any reply was lost (so that figure may be
low), whether the work finished, and how many holds the last reply said remain.
"""

import time

MAX_CONFLICT_RETRIES = 5
MAX_CHUNKS_PER_REQUEST = 50
RELEASE_WAIT_SECONDS = 45         # v5.2.4: one collector tick takes about 10-15 s; the job's own limit is far above this
RELEASE_RETRY_SECONDS = 4
STEP_RETRY_SECONDS = (0.2, 0.5, 1.0, 2.0)


class SettlementHalt(Exception):
    """The tick stopped early; the next tick resumes from durable state."""


def _call(call, name, body, progress=None):
    for _ in range(MAX_CONFLICT_RETRIES):
        status, payload = call(name, body)
        if status == 200:
            return payload["result"]
        if status == 409:            # a concurrent command won; reread and retry
            continue
        if status == 503 and payload.get("code") in ("outcome_unknown", "storage_unavailable"):
            if progress is not None and payload.get("code") == "outcome_unknown":
                progress["replyLost"] = True     # the chunk may have committed unseen
            continue                 # release commands are idempotent: retry
        raise SettlementHalt(f"{name}: {status} {payload.get('code')}")
    raise SettlementHalt(f"{name}: retries exhausted")


def expiry_tick(call):
    """Step-2e review: expire every abandoned send, discovered from durable rows alone
    (pending_expiry_work), so a worker that disappeared mid-send never blocks its lane.

    Returns {attempt_key: "expired" | "settled" | "lane_still_held"}: "expired" is this tick's
    committed 200; "settled" means a refusal (attempt_not_sending) - the attempt left sending, by
    this or another command - which is NOT a receipt: the next discovery pass shows whether it is
    still pending; "lane_still_held" means a sender re-took a live lease; the next tick re-checks."""
    report = {}
    for attempt_key in _call(call, "pending_expiry_work", {}):
        for _ in range(MAX_CONFLICT_RETRIES):
            status, payload = call("expire_sending", {"attempt_key": attempt_key})
            if status == 200:
                report[attempt_key] = "expired"
                break
            if status == 409 or (status == 503 and payload.get("code") in ("outcome_unknown", "storage_unavailable")):
                continue          # safe to retry: expire_sending only moves sending -> unknown
            if status == 422 and payload.get("code") == "attempt_not_sending":
                report[attempt_key] = "settled"
                break
            if status == 422 and payload.get("code") == "lane_still_held":
                report[attempt_key] = "lane_still_held"
                break
            raise SettlementHalt(f"expire_sending: {status} {payload.get('code')}")
        else:
            raise SettlementHalt("expire_sending: retries exhausted")
    return report


def settlement_tick(call, *, v3=False, plan_closed=None):
    """One settlement pass: expire abandoned sends first (which settles their items), then
    release every eligible credited provisional hold.

    Returns {"expired": expiry_tick report, "releases": {request_id: {"repliedReleasedNano",
    "replyLost", "complete", "remaining"}}}. ``complete`` is True only when the last reply
    reported no remaining holds; a request that hit the chunk cap is reported incomplete and is
    picked up again by the next tick."""
    expired = expiry_tick(call)
    report = {}
    for request_id in _call(call, "pending_release_work", {}):
        progress = {"repliedReleasedNano": 0, "replyLost": False, "complete": False, "remaining": None}
        report[request_id] = progress
        for _ in range(MAX_CHUNKS_PER_REQUEST):
            result = _call(call, "release_credited_holds", {"request_id": request_id}, progress)
            progress["repliedReleasedNano"] += int(result["released"])
            progress["remaining"] = int(result["remaining"])
            if progress["remaining"] == 0:
                progress["complete"] = True
                break
    out = {"expired": expired, "releases": report}
    if v3:                                   # pilot (protocol v3) ledgers only
        out["v3"] = v3_tick(call, plan_closed=plan_closed)
    return out


def _step(call, name, body, sleep):
    """5.3: one idempotent settlement step. Repeated only when nothing was written (a concurrent ledger
    write, or storage refused it); any other answer goes back as it is and the next tick rediscovers."""
    for wait in STEP_RETRY_SECONDS:
        status, payload = call(name, body)
        if not (status == 409 or (status == 503 and payload.get("code") == "storage_unavailable")):
            return status, payload
        sleep(wait)
    return call(name, body)


def _recover(call, out, sleep, kinds):
    """5.3: rediscovered from durable rows every time; the writer rechecks each one in its own transaction."""
    work = _call(call, "pending_recovery_work", {})
    for kind, name, arg in (("decline", "decline_build", "approval_id"), ("adopt", "adopt_proven_request", "attempt_key"),
                            ("absent", "settle_never_arrived", "attempt_key"),
                            ("close", "close_stalled", "approval_id"), ("sweep", "sweep", "item_key")):
        if kind not in kinds:
            continue
        for key in work[kind]:
            status, payload = _step(call, name, {arg: key}, sleep)
            result = payload.get("result")
            out.setdefault(kind, {})[key] = (result.get("reason") or result.get("state") or "done") if status == 200 else payload.get("code")
    return any(work[k] for k in kinds)


def _release_fence(call, plan_closed, sleep, clock):
    """Ask the writer to release the fence. While a collector run is between its claim and its tick row the
    writer refuses (correctly), and a job that asks once can lose that race for hours (live 12-27). So when
    the fenced plan is closed, ask again for up to RELEASE_WAIT_SECONDS. Only the asking repeats: the writer
    decides every time under its own rules, and an unknown outcome is left to the next run's discovery."""
    deadline, waiting = clock() + RELEASE_WAIT_SECONDS, False
    while True:
        status, payload = call("release_fence", {})
        if status == 200:
            return payload["result"]
        code = payload.get("code")
        if status != 409 and not (status == 422 and code == "fence_not_releasable"):
            return code
        if not waiting:
            if plan_closed is None or not plan_closed():
                return code                                   # still rendering, or unknown: nothing to wait for
            waiting = True
        if clock() + RELEASE_RETRY_SECONDS > deadline:
            return code
        sleep(RELEASE_RETRY_SECONDS)


def v3_tick(call, *, plan_closed=None, sleep=time.sleep, clock=time.monotonic):
    """Protocol v3 (long video): record provider-terminal evidence the collector has published,
    finalize ready items, then try to release the long-video fence. A refusal is never a receipt:
    each step is rediscovered from durable rows by the next tick.

    5.3: also adopt proven lost replies, settle sends proven never received, close plans that can send
    nothing more, and release the holds of their unsent shots, all before the fence is asked for."""
    out = {"terminal": {}, "finalized": {}, "recovery": {}, "fence": None}
    work = _call(call, "pending_terminal_work", {})
    for w in work["terminal"]:
        status, payload = _step(call, "record_provider_terminal", {
            "attempt_key": w["attemptKey"], "request_id": w["requestId"], "status": w["status"],
            "evidence_key": w["evidenceKey"]}, sleep)
        out["terminal"][w["attemptKey"]] = "recorded" if status == 200 else payload.get("code")
    adopted = _recover(call, out["recovery"], sleep, ("decline", "adopt"))
    if out["terminal"] or adopted:
        work = _call(call, "pending_terminal_work", {})       # finality is rediscovered after recording
    for item_key in work["finalize"]:
        status, payload = _step(call, "finalize_item", {"item_key": item_key}, sleep)
        out["finalized"][item_key] = payload["result"]["state"] if status == 200 else payload.get("code")
    if _recover(call, out["recovery"], sleep, ("absent", "close")):
        _recover(call, out["recovery"], sleep, ("close",))       # a plan whose lost send was just settled
    _recover(call, out["recovery"], sleep, ("sweep",))
    out["fence"] = _release_fence(call, plan_closed, sleep, clock)
    return out
