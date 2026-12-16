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

MAX_CONFLICT_RETRIES = 5
MAX_CHUNKS_PER_REQUEST = 50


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


def settlement_tick(call):
    """Release every eligible credited provisional hold.

    Returns {request_id: {"repliedReleasedNano", "replyLost", "complete", "remaining"}}.
    ``complete`` is True only when the last reply reported no remaining holds; a request that hit
    the chunk cap is reported incomplete and is picked up again by the next tick."""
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
    return report
