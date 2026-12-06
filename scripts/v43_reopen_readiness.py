"""Read-only owner handoff after an A18 rollback. Never reopens intake."""
from datetime import timedelta
import hashlib

from v43_restore_gate import RestoreHeld, _job_ids, _object, _time, verify_local_fenced_restore
from v43_window_order import next_checkpoint


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _within(at, *, after, now):
    stamp = _time(at)
    return after < stamp <= now and now - stamp <= timedelta(seconds=60)


def verify_reopen_readiness(*, plan_raw, target_raw, events, initial_restore_raw, fresh_restore_raw,
                            writer_capture_raw, rehearsal_raw, now):
    """Refresh the operator handoff using same-attempt evidence after grant closeout.

    Job and API observations must come from a trusted read-only collector.
    This does not validate a deployment, authenticate arbitrary JSON, or
    issue the separate owner authorization for an intake change.
    """
    plan = _object(plan_raw)
    window_sha = _sha(plan_raw)
    journal = next_checkpoint(plan_sha=window_sha, events=events,
                              stop_forward_at_utc=plan.get("stopForwardAtUtc"), now=now)
    if journal["nextGate"] not in {"ask_owner_separately_to_reopen", "refresh_fenced_readback_before_asking_owner"}:
        raise RestoreHeld("reopen handoff requires verified restore and grant closeout")
    by_name = {event["name"]: event for event in events}
    closed = by_name["grants_gone"]
    restored = by_name["restore_fenced_verified"]
    drain = by_name["a18_drained"]
    initial, current, capture = map(_object, (initial_restore_raw, fresh_restore_raw, writer_capture_raw))
    closed_at = _time(closed["atUtc"])
    route_probe = current.get("studioRouteProbe")
    if (_sha(initial_restore_raw) != restored["receiptSha256"] or
            _time(initial.get("capturedAtUtc")) != _time(restored["atUtc"]) or
            _time(initial.get("switchedAtUtc")) != _time(current.get("switchedAtUtc")) or
            not _within(current.get("capturedAtUtc"), after=closed_at, now=now) or
            type(route_probe) is not dict or
            not _within(route_probe.get("observedAtUtc"), after=closed_at, now=now)):
        raise RestoreHeld("fresh local read-back must match the exact restore and follow grant closeout")
    local = verify_local_fenced_restore(plan_raw, fresh_restore_raw, now=now, target_raw=target_raw, rehearsal_raw=rehearsal_raw,
                                        verified_drain_sha256=drain["receiptSha256"])
    if (capture.get("planSha256") != window_sha or
            capture.get("closedGrantEvidenceSha256") != closed["receiptSha256"] or
            capture.get("localRestoreEvidenceSha256") != local["evidenceSha256"] or
            capture.get("inventoryComplete") is not True or capture.get("ambiguousDispatch") is not False or
            not _within(capture.get("observedAtUtc"), after=closed_at, now=now)):
        raise RestoreHeld("fresh writer census is incomplete or from another restore")
    census_at = _time(capture["observedAtUtc"])
    if census_at < _time(local["capturedAtUtc"]):
        raise RestoreHeld("writer census must finish after the refreshed local route read-back")
    def observed(at):
        return _within(at, after=closed_at, now=now) and _time(at) <= census_at

    api = capture.get("a18Api")
    api_id = plan.get("a18ApiId")
    if (type(api_id) is not str or not api_id.startswith("/subscriptions/") or
            "/providers/Microsoft.App/containerApps/" not in api_id or
            type(api) is not dict or api.get("id") != api_id or api.get("acceptsNewJobs") is not False or
            not observed(api.get("observedAtUtc"))):
        raise RestoreHeld("the exact A18 API must still refuse new jobs")
    jobs = capture.get("a18Jobs")
    ids = _job_ids(plan.get("a18JobIds"))
    if type(jobs) is not dict or set(jobs) != ids:
        raise RestoreHeld("the fresh census must cover every exact A18 writer job")
    for job in jobs.values():
        if (type(job) is not dict or job.get("canAutoStart") is not False or job.get("dispatchClosed") is not True or
                job.get("executionInventoryComplete") is not True or
                type(job.get("nonterminalExecutions")) is not int or job["nonterminalExecutions"] != 0 or
                not observed(job.get("observedAtUtc"))):
            raise RestoreHeld("an A18 writer can still start or has unresolved work")
    return {"nextGate": "ask_owner_separately_to_reopen", "planSha256": window_sha,
            "priorRestoreEvidenceSha256": restored["receiptSha256"],
            "freshLocalRestoreEvidenceSha256": local["evidenceSha256"],
            "writerEvidenceSha256": _sha(writer_capture_raw), "observedAtUtc": capture["observedAtUtc"],
            "reopenAuthorized": False, "liveAuthorized": False}
