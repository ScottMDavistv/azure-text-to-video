"""R220: what became of the plans that hold saved clips? It only reads. It runs twice, because no single job may see everything, each
time with this text instead of the job's own work: first the word ``money`` in settlement's job, or ``files`` in the clip job, then
the plans that ``bin.py`` named.

``money``: ``over`` is true only if the ledger says of every plan that it is closed for good or that its paid work is complete. A plan
that the ledger does not know may still be on its way to an approval: that is a no, however old it is. To close such a plan, its clip
is put into the bin once and taken back. ``files``: ``joined`` counts the plans whose finished video has its receipt.
A yes needs ``over``, and ``joined`` in the clip job equal to ``complete`` in settlement's. Counts only."""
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
    if what not in ("money", "files") or len(set(plans)) != len(plans) or not all(re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", q) for q in plans):
        raise RuntimeError("not a list of plans")
    ledger_client.REQUEST_TIMEOUT_SECONDS = 60.0
    client = connect(os.environ)

    def read(kind, body):
        for _ in range(5):
            o = client.read(kind, body)
            if o.kind == "committed":
                return o.result
            if o.kind == "refused" and o.code == "not_found":
                return None
            time.sleep(3)
        raise RuntimeError("no answer about " + kind)

    def state(q):
        a = read("approval", {"key": "approval:" + q})
        return "unknown" if a is None else {"cancelled": "closed", "complete": "complete", "reconciled": "complete"}.get(a["state"], "open")

    def look():
        if what == "files":
            return {"joined": sum(read("final", {"approval_id": q}) is not None for q in plans)}
        found = [state(q) for q in plans]
        counts = {k: found.count(k) for k in ("closed", "complete", "open", "unknown")}
        return {**counts, "over": counts["open"] == counts["unknown"] == 0}
    first = look()
    if look() != first:
        raise RuntimeError("the ledger moves")
    out.update(first, what=what, plansSha256=hashlib.sha256("\n".join(plans).encode()).hexdigest())
    out["pass"] = True
except Exception as exc:
    out["pass"], out["error"] = False, type(exc).__name__[:40]
print("R55CHECK " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
