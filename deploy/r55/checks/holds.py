"""R220: what became of the plans that hold saved clips? It only reads. It runs twice, because no single job may see everything, each
time with this text instead of the job's own work: first the word ``money`` in settlement's job, or ``files`` in the clip job, then
the plans that ``bin.py`` named.

``money``: every plan by its number in exactly one list. ``closed``: no new shot can be sent for it; that alone says nothing about shots
that were sent before. ``complete``: its paid work is done, so its finished video must have a receipt. ``open`` and ``unknown`` are a no;
a plan that the ledger does not know may still be on its way to an approval, however old it is. To close such a plan, its clip is put into
the bin once and taken back. ``idle`` is the proof about the money of all of them, and of every other plan: both Stops are set, no plan is
under way, nothing is held, unmatched or in doubt. So no shot of a closed plan is unsettled.
``files``: the exact plans whose finished video has its receipt.
Nothing here is a yes by itself: ``tools/rollout/clips_way_back.py`` compares the exact plans of all three answers."""
import hashlib
import json
import os
import re
import sys
import time

out = {"check": "holds", "run": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""), "client": os.environ.get("AZURE_CLIENT_ID", "")}
try:
    import ledger_client
    from ledger_identity import connect
    what, plans = sys.argv[1], sorted(sys.argv[2:])
    if what not in ("money", "files") or len(plans) > 200 or len(set(plans)) != len(plans) or not all(re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", q) for q in plans):
        raise RuntimeError("not a list of plans")
    ledger_client.REQUEST_TIMEOUT_SECONDS = 60.0
    client = connect(os.environ)

    def read(kind, body=None):
        for _ in range(5):
            o = client.read(kind, body) if body is not None else client.read(kind)
            if o.kind == "committed":
                return o.result
            if o.kind == "refused" and o.code == "not_found" and body is not None:
                return None
            time.sleep(3)
        raise RuntimeError("no answer about " + kind)

    def state(q):
        a = read("approval", {"key": "approval:" + q})
        return "unknown" if a is None else {"cancelled": "closed", "complete": "complete"}.get(a["state"], "open")

    def money():
        a, fence = read("account"), read("fence")
        found = {q: state(q) for q in plans}
        idle = (a["admissionStopped"] is True and a["dispatchStopped"] is True and fence is None and a["baselineSet"] is True
                and (a["exposureNano"], a["unmatchedNano"]) == ("0", "0") and (a["openBillAnomalies"], a["openConflicts"]) == (0, 0))
        return {**{k: [q for q in plans if found[q] == k] for k in ("closed", "complete", "open", "unknown")}, "idle": idle, "stopVersion": a["stopVersion"]}

    def files():
        return {"receipts": [q for q in plans if (r := read("final", {"approval_id": q})) is not None and r["approvalId"] == q]}
    look = {"money": money, "files": files}[what]
    first = look()
    if look() != first:
        raise RuntimeError("the ledger moves")
    out.update(first, what=what, plansSha256=hashlib.sha256("\n".join(plans).encode()).hexdigest())
    out["pass"] = True
except Exception as exc:
    out["pass"], out["error"] = False, type(exc).__name__[:40]
print("R55CHECK " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
