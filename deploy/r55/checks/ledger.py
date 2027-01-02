"""R213 to R218: what the ledger says now. One run of settlement's job with this text instead of its own work; it only reads.
It uses the program that is installed in the job, old or new, so it also proves that this program and the writer understand
each other. Amounts and IDs only; no prompt, no key, no request."""
import hashlib
import json
import os
import sys
import time

out = {"check": "ledger", "run": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""), "client": os.environ.get("AZURE_CLIENT_ID", "")}
try:
    import ledger_client
    from ledger_identity import connect
    ledger_client.REQUEST_TIMEOUT_SECONDS = 60.0
    client = connect(os.environ)                                      # also compares protocol and inventory

    def read(kind):
        for n in range(5):
            o = client.read(kind)
            if o.kind == "committed":
                return o.result
            time.sleep(3)
        raise RuntimeError("no answer about " + kind)
    for _ in range(5):                                                # one state: nothing moved between the first and the last read
        account, act, fence = read("account"), read("activation"), read("fence")
        if read("account") == account and read("activation") == act and read("fence") == fence:
            break
    else:
        raise RuntimeError("the ledger moves")
    out["account"] = client.account
    out["plan"] = "none" if fence is None else "under way"
    out["activation"] = "none" if act is None else f"{act.get('activationId')} {act.get('state')} {act.get('vaultVersion')}"
    out["activationSha256"] = hashlib.sha256(json.dumps(act, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    for k in ("admissionStopped", "dispatchStopped", "baselineSet", "collectorEpoch", "stopVersion", "exposureNano", "unmatchedNano", "postedNano", "openBillAnomalies", "openConflicts"):
        out[k] = account[k]
    out["pass"] = True
except Exception as exc:                                              # its kind only
    out["pass"], out["error"] = False, type(exc).__name__[:40]
print("R55CHECK " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
