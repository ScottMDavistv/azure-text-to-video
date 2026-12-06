from copy import deepcopy
from datetime import timedelta
import json

import pytest

from test_v43_restore_gate import LOCAL, LOCAL_PLAN, LOCAL_TARGET, NOW, REHEARSAL_RAW
from test_v43_window_rehearsal import encoded, event, sha
from v43_reopen_readiness import verify_reopen_readiness
from v43_restore_gate import RestoreHeld
from v43_window_order import FORWARD, next_checkpoint, verify_local_restore_checkpoint

GROUP = "/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/a18/providers/Microsoft.App"
API, WORKER, PUBLISHER = GROUP + "/containerApps/studio", GROUP + "/jobs/worker", GROUP + "/jobs/publisher"


def packet():
    cutoff = "2026-12-06T15:00:44Z"
    plan = encoded(json.loads(LOCAL_PLAN) | {"stopForwardAtUtc": cutoff, "a18ApiId": API,
                                           "a18JobIds": [WORKER, PUBLISHER]})
    head = sha(plan)
    events = [event(p, 30 + i, head) for i, p in enumerate(FORWARD[:3])]
    events.extend([event("restore_started", 45, head), event("a18_drained", 46, head)])
    initial = deepcopy(LOCAL)
    initial.update(planSha256=head, capturedAtUtc="2026-12-06T15:00:50Z", switchedAtUtc="2026-12-06T15:00:48Z",
                   drainReceiptSha256=events[-1]["receiptSha256"])
    initial["studioRouteProbe"]["observedAtUtc"] = initial["capturedAtUtc"]
    initial_raw = encoded(initial)
    restored = verify_local_restore_checkpoint(plan_raw=plan, target_raw=LOCAL_TARGET, evidence_raw=initial_raw, rehearsal_raw=REHEARSAL_RAW,
                                              verified_drain_sha256=events[-1]["receiptSha256"],
                                              events=events, stop_forward_at_utc=cutoff, now=NOW)
    events.extend([restored["event"], event("grants_gone", 55, head)])
    now = NOW + timedelta(minutes=2)
    fresh = deepcopy(initial)
    fresh["capturedAtUtc"] = fresh["studioRouteProbe"]["observedAtUtc"] = "2026-12-06T15:02:40Z"
    job = {"canAutoStart": False, "dispatchClosed": True, "executionInventoryComplete": True, "nonterminalExecutions": 0,
           "observedAtUtc": "2026-12-06T15:02:45Z"}
    writers = {"planSha256": head, "closedGrantEvidenceSha256": events[-1]["receiptSha256"],
               "localRestoreEvidenceSha256": sha(encoded(fresh)), "inventoryComplete": True,
               "ambiguousDispatch": False, "observedAtUtc": "2026-12-06T15:02:50Z",
               "a18Api": {"id": API, "acceptsNewJobs": False, "observedAtUtc": "2026-12-06T15:02:45Z"},
               "a18Jobs": {WORKER: dict(job), PUBLISHER: dict(job)}}
    return ({"plan_raw": plan, "target_raw": LOCAL_TARGET, "events": events, "initial_restore_raw": initial_raw, "now": now,
             "rehearsal_raw": REHEARSAL_RAW}, fresh, writers)


def check(args, fresh, writers):
    return verify_reopen_readiness(**args, fresh_restore_raw=encoded(fresh), writer_capture_raw=encoded(writers))


def test_fresh_proof_recovers_from_expired_snapshot_but_only_prepares_owner_question():
    args, fresh, writers = packet()
    state = next_checkpoint(plan_sha=sha(args["plan_raw"]), events=args["events"],
                            stop_forward_at_utc="2026-12-06T15:00:44Z", now=args["now"])
    assert state["nextGate"] == "refresh_fenced_readback_before_asking_owner"
    result = check(args, fresh, writers)
    assert result["nextGate"] == "ask_owner_separately_to_reopen"
    assert not result["reopenAuthorized"] and not result["liveAuthorized"]


@pytest.mark.parametrize("problem", ["wrong-closure", "missing-job", "active-job", "new-start", "active-api",
                                     "stale-route-probe", "stale-job", "dispatch-open", "second-restore", "unsettled-dispatch", "no-closure"])
def test_refresh_holds_without_complete_fresh_same_attempt_evidence(problem):
    args, fresh, writers = packet()
    if problem == "wrong-closure":
        writers["closedGrantEvidenceSha256"] = "e" * 64
    elif problem == "missing-job":
        writers["a18Jobs"].pop(PUBLISHER)
    elif problem == "active-job":
        writers["a18Jobs"][WORKER]["nonterminalExecutions"] = 1
    elif problem == "new-start":
        writers["a18Jobs"][PUBLISHER]["canAutoStart"] = True
    elif problem == "active-api":
        writers["a18Api"]["acceptsNewJobs"] = True
    elif problem == "stale-route-probe":
        fresh["studioRouteProbe"]["observedAtUtc"] = "2026-12-06T15:00:51Z"
    elif problem == "stale-job":
        writers["a18Jobs"][WORKER]["observedAtUtc"] = "2026-12-06T15:01:55Z"
    elif problem == "dispatch-open":
        writers["a18Jobs"][PUBLISHER]["dispatchClosed"] = False
    elif problem == "second-restore":
        fresh["switchedAtUtc"] = "2026-12-06T15:02:30Z"
    elif problem == "unsettled-dispatch":
        writers["ambiguousDispatch"] = True
    else:
        args["events"].pop()
    writers["localRestoreEvidenceSha256"] = sha(encoded(fresh))
    with pytest.raises(RestoreHeld):
        check(args, fresh, writers)
