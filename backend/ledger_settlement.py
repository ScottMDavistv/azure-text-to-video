"""R184 step 2: the settlement tick, run by the settlement job on every start and schedule.

``call(name, body)`` sends one command to the ledger writer as the Settle identity and returns
(status, json). The tick is restart-safe by construction: it rediscovers all release work from
durable ledger rows (pending_release_work) instead of remembering it, and every release is
idempotent, so a crash or a lost reply at any point is recovered by the next tick.
"""

MAX_CONFLICT_RETRIES = 5
MAX_CHUNKS_PER_REQUEST = 50


class SettlementHalt(Exception):
    """The tick stopped early; the next tick resumes from durable state."""


def _call(call, name, body):
    for _ in range(MAX_CONFLICT_RETRIES):
        status, payload = call(name, body)
        if status == 200:
            return payload["result"]
        if status == 409:            # a concurrent command won; reread and retry
            continue
        if status == 503:            # outcome unknown: release commands are idempotent, retry
            continue
        raise SettlementHalt(f"{name}: {status} {payload.get('code')}")
    raise SettlementHalt(f"{name}: retries exhausted")


def settlement_tick(call):
    """Release every eligible credited provisional hold. Returns {request_id: released nano}."""
    done = {}
    for request_id in _call(call, "pending_release_work", {}):
        released = 0
        for _ in range(MAX_CHUNKS_PER_REQUEST):
            result = _call(call, "release_credited_holds", {"request_id": request_id})
            released += int(result["released"])
            if result["remaining"] == 0:
                break
        done[request_id] = released
    return done
