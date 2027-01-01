"""R216, keys part: is the key service there, closed to strangers, and do the ledger and the jobs name the same keys? One run of
an existing job with this text instead of its own work. It only reads, never sees a key, and sends nothing to Fal.
  service <address>   from inside the private network: alive, and every address refuses a caller without its own identity
  recorded <purpose>… with the job's own identity: the version the ledger names is the one this job is set to today
  used <purpose>…     with the job's own identity: this very job really loaded each key lately, and when the key last really worked
  service-used        in the balance reader: the key service takes this job's own identity and answers from the ledger; switches off nothing
  stops               in the balance reader: the ledger's own word that it is stopped and nothing is open (for old_entries.ps1)"""
import json
import os
import sys
import urllib.error
import urllib.request

NAMES = {"billing": "STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION", "requests": "STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION", "clip": "STUDIO_FAL_ADOPTER_SECRET_VERSION",
         "render": "STUDIO_FAL_RENDER_SECRET_VERSION"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def status(method, url, more=None):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
    request = urllib.request.Request(url, method=method, data=b"{}" if method == "POST" else None, headers={**({"Content-Type": "application/json"} if method == "POST" else {}), **(more or {})})
    try:
        with opener.open(request, timeout=90) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception as e:
        return type(e).__name__


mode, rest = sys.argv[1], sys.argv[2:]
out = {"check": "keys-" + mode, "run": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", "")}
try:
    if mode == "service":
        base = rest[0].rstrip("/")
        out["target"], out["alive"] = base, status("GET", base + "/healthz")
        for name in ("open", "save", "tidy"):
            out[name] = status("POST", f"{base}/v1/{name}")
        out["pass"] = out["alive"] == 200 and {out[n] for n in ("open", "save", "tidy")} == {403}
    elif mode == "recorded":
        from ledger_identity import connect
        client = connect(os.environ)
        for purpose in rest:
            got = client.read("key_version", {"purpose": purpose, "use": "work"})
            out[purpose] = "the same" if got.kind == "committed" and got.result["version"] == os.environ.get(NAMES[purpose]) else "another" if got.kind == "committed" else str(got.code or got.kind)
        out["pass"] = bool(rest) and all(out[p] == "the same" for p in rest)
    elif mode == "used":
        from ledger_identity import connect
        client = connect(os.environ)
        for purpose in rest:
            got = client.read("key_worked", {"purpose": purpose})
            out[purpose] = {k: got.result[k] for k in ("version", "confirmed", "execution", "workedAt")} if got.kind == "committed" else {"confirmed": False, "why": str(got.code or got.kind)}
            out[purpose + "Confirmed"], out[purpose + "Worked"] = out[purpose]["confirmed"], bool(out[purpose].get("workedAt"))
        out["pass"] = bool(rest) and all(out[p]["confirmed"] is True for p in rest)
    elif mode == "service-used":
        from fal_key_callers import bearer
        from ledger_identity import connect
        got = connect(os.environ).read("key_switch_off")
        out["nothingToDo"] = got.kind == "committed" and got.result["versions"] == []
        if out["nothingToDo"]:                                        # otherwise the question itself would switch something off
            out["asked"] = status("POST", os.environ["FAL_KEY_SERVICE_URL"] + "/v1/tidy", {"Authorization": bearer(os.environ)})
        out["pass"] = out.get("asked") == 200
    elif mode == "stops":
        from ledger_identity import connect
        got = connect(os.environ).read("key_stop_state")
        if got.kind == "committed":
            out |= {k: got.result[k] for k in ("asOf", "admissionStopped", "dispatchStopped", "stopVersion", "planOpen", "idle", "keyFence")}
        out["pass"] = (got.kind == "committed" and out["admissionStopped"] is True and out["dispatchStopped"] is True and out["planOpen"] is False
                       and out["idle"] is True and out["keyFence"] == "")
    else:
        out["pass"] = False
except Exception as exc:                                              # its kind only
    out["pass"], out["error"] = False, type(exc).__name__[:40]
print("R55CHECK " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
