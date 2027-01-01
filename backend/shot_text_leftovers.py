"""Release 5.5 (R251): a list of shot texts that nobody needs any more. It only lists: there is no delete in this file.

Every approved shot's exact request waits in a private table until it was sent; then settlement removes it. One case was
left: the texts of a plan that was closed before its approval ever arrived. The ledger then has a closed mark for the plan
and no shots, and settlement keeps the texts for good, because it deletes only what it can prove shot by shot.

A plan is listed as a candidate only if all of this is proven by the ledger, now:
- its approval row is the closed mark of a plan that never was: cancelled, without lane, project or money. That row is
  written once, and an approval that arrives later is refused because of it, so no shot of it can ever exist;
- none of its shots exists in the ledger, so nothing was sent, is held or can still be billed;
- it is not the plan that the lane works on;
- its last moment for an approval was at least 30 days ago.
Everything else is counted under the reason why it is not one. What cannot be read is never a candidate.

The report holds IDs, counts, days and fixed words. The text itself is never read: it is not even asked for.
Nothing starts this by itself. By hand, with settlement's identity: ``python shot_text_leftovers.py``
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

from ledger_client import COMMITTED, REFUSED

LANE, KEPT_FOR, MAX_ROWS, SHOWN = "long-video", timedelta(days=30), 5000, 200
FIELDS = ["PartitionKey", "RowKey", "approvalId", "cutoff"]                   # never the text
SETTINGS = ("AZURE_CLIENT_ID", "LEDGER_PAYLOAD_STORAGE_ACCOUNT", "LEDGER_PAYLOAD_TABLE")


def _closed_before_it_was(approval, key):
    return (approval.get("RowKey") == key and approval.get("state") == "cancelled" and approval.get("lane") == "" and approval.get("project") == ""
            and approval.get("maxChargeNano") == "0" and not approval.get("quoteDigest"))


def _plan(client, approval_id, rows, now):
    """(reason, whole days since its last moment) for one plan's rows. "candidate" only when everything is proven."""
    if not approval_id or any(r["RowKey"] != f"item:{approval_id}:{r['RowKey'][-3:]}" or not r["RowKey"][-3:].isdigit() for r in rows):
        return "not_readable", None
    try:
        ends = {datetime.fromisoformat(r["cutoff"]) for r in rows}
        if any(e.utcoffset() != timedelta(0) for e in ends):
            raise ValueError
        days = (now - max(ends)).days
    except (KeyError, TypeError, ValueError):
        return "not_readable", None
    key = "approval:" + approval_id
    got = client.read("approval", {"key": key})
    if got.kind == REFUSED and got.code == "not_found":
        return "no_decision_yet", days                                       # settlement's own rule takes these
    if got.kind != COMMITTED:
        return "ledger_unclear", days
    if not _closed_before_it_was(got.result, key):
        return "real_plan", days                                             # settlement decides shot by shot
    for r in rows:
        item = client.read("item", {"key": r["RowKey"]})
        if item.kind == COMMITTED:
            return "has_shots", days                                         # must not be: a person looks
        if item.kind != REFUSED or item.code != "not_found":
            return "ledger_unclear", days
    fence = client.read("fence")
    if fence.kind != COMMITTED and not (fence.kind == REFUSED and fence.code == "not_found"):
        return "ledger_unclear", days
    if fence.kind == COMMITTED and fence.result and fence.result.get("approvalId") == approval_id:
        return "being_worked_on", days
    return ("candidate" if now - max(ends) >= KEPT_FOR else "too_young"), days


def leftovers(table, client, *, clock=lambda: datetime.now(timezone.utc), max_rows=MAX_ROWS):
    """{rows, complete, plans: {reason: [plans, rows]}, candidates: [{approval, rows, days}]}. Reads only."""
    plans, seen, complete = {}, 0, True
    for row in table.query_entities("PartitionKey eq @lane", parameters={"lane": LANE}, select=FIELDS):
        if seen >= max_rows:
            complete = False                                                  # said, never hidden
            break
        seen += 1
        plans.setdefault(row.get("approvalId") or "", []).append({k: row.get(k) for k in FIELDS})
    counts, found = {}, []
    for approval_id, rows in sorted(plans.items()):
        reason, days = _plan(client, approval_id, rows, clock())
        have = counts.setdefault(reason, [0, 0])
        have[0] += 1
        have[1] += len(rows)
        if reason in ("candidate", "has_shots"):
            found.append({"approval": approval_id, "rows": len(rows), "days": days, "reason": reason})
    found.sort(key=lambda f: -(f["days"] or 0))
    return {"rows": seen, "complete": complete, "plans": counts, "listed": found[:SHOWN], "more": max(0, len(found) - SHOWN)}


def main(*, env=None, connect=None, table=None, out=sys.stdout):
    env = os.environ if env is None else env
    say = lambda doc: out.write(json.dumps({"job": "shot-text-leftovers", "deletes": False, **doc}, sort_keys=True) + "\n")  # noqa: E731
    missing = [n for n in SETTINGS if not env.get(n)]
    if missing:
        say({"refused": "missing setting " + missing[0]})
        return 3
    try:
        from ledger_jobs_main import _payload_table
        if connect is None:
            from ledger_identity import connect
        say({"report": leftovers(table if table is not None else _payload_table(env), connect(env))})
        return 0
    except Exception as exc:                                                  # its type only
        say({"held": type(exc).__name__})
        return 5


if __name__ == "__main__":
    sys.exit(main())
