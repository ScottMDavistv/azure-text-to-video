"""R246: does the lasting Fal record hold exactly what the old list holds, with nothing open? Only then may it decide, and only then may it be
switched off again. One run of the balance reader's job with this text instead of its own work. It only
reads the ledger's own facts, twice: they must not move, and every single one must be true. A writer that does not name them is a no.
``residual`` is no fact: it is the value that ADMIN accepts if he accepts that bills later than 89 days cannot be found at Fal."""
import json
import os
import sys

FACTS = ("fits", "sameRequests", "sameBills", "booked", "tagsKnown", "nothingOpen", "explained", "idle")
out = {"check": "coverage", "run": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""), "client": os.environ.get("AZURE_CLIENT_ID", "")}
try:
    import ledger_client
    from ledger_identity import connect
    ledger_client.REQUEST_TIMEOUT_SECONDS = 60.0
    client = connect(os.environ)

    def look():
        o = client.read("coverage")
        if o.kind != "committed" or type(o.result) is not dict:
            raise RuntimeError("no answer")
        r = o.result
        if type(r["back"].get("open")) is not int:                    # the whole number; ``held`` names only the first twenty
            raise RuntimeError("no number of open rows")
        return {**{k: r["back"].get(k) is True for k in (*FACTS, "ok")}, "problem": r["problem"] or "none", "open": r["back"]["open"], "residual": r.get("residual")}
    first = look()
    if look() != first:
        raise RuntimeError("the record moves")
    out.update(first)
    out["pass"] = all(first[k] for k in (*FACTS, "ok")) and first["problem"] == "none" and first["open"] == 0
except Exception as exc:                                              # its kind only
    out["pass"], out["error"] = False, type(exc).__name__[:40]
print("R55CHECK " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
