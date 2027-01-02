"""R246: does the lasting Fal record hold exactly what the old list holds, with nothing open? Only then may it decide, and only then may it be
switched off again. One run of the balance reader's job with this text instead of its own work. It only
reads the ledger's own facts, twice: they must not move, and every single one must be true. A writer that does not name them is a no.
While the reader sends a long list in parts, the ledger shows an open row for some seconds; so a no is looked at again, up to four times in
about a minute. What is really open stays.
``residual`` is no fact: it is the value that ADMIN accepts if he accepts that bills later than 89 days cannot be found at Fal.

With the word ``deciding``: for the time after the old list is no longer read. Then the comparison with it says nothing any more. Asked is only
that no row is open, and that nothing waits except ADMIN's decision about late bills (``residual_undecided``). That both Stops are set and
nothing is under way is proven by the check ``ledger``, not here."""
import json
import os
import sys
import time

FACTS = ("fits", "sameRequests", "sameBills", "booked", "tagsKnown", "nothingOpen", "explained", "idle")
DECIDING = "deciding" in sys.argv[1:]
out = {"check": "coverage", "run": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""), "client": os.environ.get("AZURE_CLIENT_ID", "")}
try:
    import ledger_client
    from ledger_identity import connect
    ledger_client.REQUEST_TIMEOUT_SECONDS = 60.0
    client, began = connect(os.environ), time.monotonic()

    def look():
        o = client.read("coverage")
        if o.kind != "committed" or type(o.result) is not dict:
            raise RuntimeError("no answer")
        r = o.result
        if type(r["back"].get("open")) is not int:                    # the whole number; ``held`` names only the first twenty
            raise RuntimeError("no number of open rows")
        facts = {} if DECIDING else {k: r["back"].get(k) is True for k in (*FACTS, "ok")}
        return {**facts, "problem": r["problem"] or "none", "open": r["back"]["open"], "residual": r.get("residual")}

    def good(x):
        return x["open"] == 0 and (x["problem"] in ("none", "residual_undecided") if DECIDING else x["problem"] == "none" and all(x[k] for k in (*FACTS, "ok")))
    for n in range(4):
        if n:
            time.sleep(20)
        first = look()
        still = look() == first
        if still and good(first) or time.monotonic() - began > 120:    # the run has five minutes
            break
    if not still:
        raise RuntimeError("the record moves")
    out.update(first)
    out["pass"] = good(first)
except Exception as exc:                                              # its kind only
    out["pass"], out["error"] = False, type(exc).__name__[:40]
print("R55CHECK " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
