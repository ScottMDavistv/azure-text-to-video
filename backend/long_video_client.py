"""Release 5.0.1 private test client for the internal long-video API (worker image only).

Runs as the one-off job `job-lv-client-<runId>` inside the Container Apps
environment, because the API has internal ingress only. The owner's bearer token
comes from the job secret LV_OWNER_TOKEN, set just before one start and removed
afterwards. It is never printed, logged or written. Output is one JSON line per
call with fixed keys only: no prompt, token, URL or response body text.

    python long_video_client.py --check
    python long_video_client.py preview|mint
    python long_video_client.py approve --quote Q --digest D
    python long_video_client.py status|cancel|cancel-status|export-head --quote Q
"""

import argparse
import json
import os
import re
import sys
from uuid import UUID

# Fixed synthetic plan: six 10-second shots, no customer content.
SYNTHETIC_PLAN = {"shared_brief": "Synthetic acceptance run; plain coloured scene.",
                  "shots": [{"duration_s": 10, "prompt": f"Synthetic shot {i}: a calm coloured background."}
                            for i in range(1, 7)]}
_KEEP = ("state", "quote_id", "quote_digest", "expires_at", "shot_count", "duration_s", "estimated_cents",
         "reserved_cents", "reserved_seconds", "submission_authorized", "released_cents", "released_seconds")
_BASE = re.compile(r"https://[a-z0-9-]{1,63}\.internal\.[a-z0-9.-]+\.azurecontainerapps\.io")


def _uuid(value):
    try:
        return str(UUID(value)) == value
    except (TypeError, ValueError):
        return False


def _config(env):
    base, project, token = env.get("LV_API_BASE", ""), env.get("V50_LONG_VIDEO_PROJECT_ID", ""), env.get("LV_OWNER_TOKEN", "")
    ok = bool(_BASE.fullmatch(base)) and _uuid(project) and 20 <= len(token) <= 8192 and " " not in token
    return (base, project, token) if ok else None


def _out(**fields):
    print(json.dumps(fields, sort_keys=True), flush=True)


def call(action, *, quote=None, digest=None, env=None, session=None):
    import requests
    cfg = _config(os.environ if env is None else env)
    if cfg is None:
        return {"action": action, "status": None, "code": "client_configuration_invalid"}
    base, project, token = cfg
    root = f"{base}/projects/{project}/long-video"
    method, url, body, headers = "GET", None, None, {"Authorization": "Bearer " + token}
    if action in ("preview", "mint"):
        method, url, body = "POST", root + ("/quote" if action == "preview" else "/quotes"), SYNTHETIC_PLAN
    elif action == "approve" and _uuid(quote) and re.fullmatch(r"[0-9a-f]{64}", digest or ""):
        method, url, body = "POST", f"{root}/quotes/{quote}/approve", {"quote_digest": digest}
    elif action in ("status", "cancel", "cancel-status", "export-head") and _uuid(quote):
        url = {"status": f"{root}/quotes/{quote}", "cancel": f"{root}/quotes/{quote}/cancel",
               "cancel-status": f"{root}/quotes/{quote}/cancel",
               "export-head": f"{root}/quotes/{quote}/export"}[action]
        method = "POST" if action == "cancel" else "GET"
        if action == "export-head":
            headers["Range"] = "bytes=0-1023"
    else:
        return {"action": action, "status": None, "code": "client_arguments_invalid"}
    s = session or requests.Session()
    s.trust_env = False
    try:
        r = s.request(method, url, json=body, headers=headers, timeout=30, allow_redirects=False)
    except Exception:
        return {"action": action, "status": None, "code": "client_request_failed"}
    result = {"action": action, "status": r.status_code}
    if action == "export-head":
        result.update(bytes=len(r.content), content_range=r.headers.get("content-range"))
        return result
    try:
        data = r.json()
    except ValueError:
        return {**result, "code": "non_json_response"}
    if isinstance(data, dict) and isinstance(data.get("detail"), dict):
        result["code"] = data["detail"].get("code")
    elif isinstance(data, dict):
        result.update({k: data[k] for k in _KEEP if k in data})
    return result


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("action", nargs="?", default="check",
                        choices=("check", "preview", "mint", "approve", "status", "cancel", "cancel-status",
                                 "export-head"))
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--quote")
    parser.add_argument("--digest")
    args = parser.parse_args(argv)
    if args.check or args.action == "check":
        _out(action="check", configured=_config(os.environ) is not None)
        return 0
    result = call(args.action, quote=args.quote, digest=args.digest)
    _out(**result)
    return 0 if result.get("status") and result["status"] < 500 else 3


if __name__ == "__main__":
    sys.exit(main())
