"""R213 to R218: does this one revision of the API answer as it should to somebody who is not signed in? Asked from inside the
private network, by a run of a job that gets no settings at all. Nothing can start: nobody is signed in here.
Arguments: the revision's own address, the ledger writer's address, ADMIN's project. The plan names every expected answer."""
import json
import os
import sys
import urllib.error
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
base, writer, mine = sys.argv[1].rstrip("/"), sys.argv[2].rstrip("/"), sys.argv[3]
NOBODY, QUOTE, TRACE = "00000000-0000-4000-8000-000000000001", "00000000-0000-4000-8000-000000000002", "00000000-0000-4000-8000-0000000000a1"


def call(method, url):
    """(status, the whole document); the kind of failure instead of a status if there was no answer."""
    post = method == "POST"
    req = urllib.request.Request(url, method=method, data=b"" if post else None, headers={"X-Video-Trace-Id": TRACE, **({"Content-Length": "0"} if post else {})})
    try:
        with opener.open(req, timeout=60) as r:
            status, raw = r.status, r.read(4096)
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read(4096)
    except Exception as e:
        return type(e).__name__, None
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, None


def told(method, path):
    status, doc = call(method, base + path)
    detail = doc.get("detail") if type(doc) is dict else None
    return f"{status} {detail.get('code') if type(detail) is dict else '-'}"


out = {"check": "api", "run": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""), "target": base, "health": call("GET", base + "/health")[0]}
for name, method, path in (
        ("setup", "GET", f"/projects/{NOBODY}/ledger/setup"), ("setupStop", "POST", f"/projects/{NOBODY}/ledger/setup/stop"), ("preview", "POST", f"/projects/{NOBODY}/long-video/quotes/{QUOTE}/ledger-preview"),
        ("builds", "GET", f"/projects/{NOBODY}/long-video/builds"), ("build", "GET", f"/projects/{NOBODY}/long-video/quotes/{QUOTE}/build"), ("redo", "POST", f"/projects/{NOBODY}/long-video/quotes/{QUOTE}/redo"),
        ("prompts", "GET", f"/projects/{NOBODY}/long-video/quotes/{QUOTE}/prompts"), ("export", "GET", f"/projects/{NOBODY}/long-video/quotes/{QUOTE}/export"), ("jobCreate", "POST", f"/projects/{NOBODY}/jobs"),
        ("versionsOther", "GET", f"/projects/{NOBODY}/film-versions"), ("versionsMine", "GET", f"/projects/{mine}/film-versions"), ("start", "POST", f"/projects/{mine}/film-services/start"),
        ("segments", "GET", f"/projects/{mine}/film-segments"), ("keys", "GET", f"/projects/{mine}/fal-keys"),
        ("work", "GET", f"/projects/{mine}/work"), ("money", "GET", f"/projects/{mine}/long-video/quotes/{QUOTE}/money")):
    out[name] = told(method, path)
status, doc = call("GET", writer + "/healthz")
out["writer"] = {"status": status, **({k: doc.get(k) for k in ("ok", "protocol", "inventory")} if type(doc) is dict else {})}
out["pass"] = out["health"] == 200
print("R55CHECK " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
