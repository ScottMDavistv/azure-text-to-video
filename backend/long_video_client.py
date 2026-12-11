"""Isolated synthetic acceptance from an approved private Dev operator host.

There is no hosted credential relay. Preflight requests carry no token; other
requests use an independently signed-in Dev-only profile, in memory.
"""
import argparse
from hashlib import sha256
from hmac import compare_digest
import json
import os
import re
import sys
import time
from urllib.parse import urlsplit
from uuid import UUID

import long_video_dev_identity as identity

SYNTHETIC_PLAN = {"shared_brief": "Synthetic acceptance run; plain coloured scene.",
                  "shots": [{"duration_s": 10, "prompt": f"Synthetic shot {i}: a calm coloured background."}
                            for i in range(1, 7)]}
_RUN = re.compile(r"[0-9a-f]{12}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ETAG = re.compile(r'"[!#-~]{1,100}"')
_CHUNK = 64 * 1024
_MAX_EXPORT = 512 * 1024 ** 2
_MAX_REPLY = 32 * 1024
_ACTIONS = ("check", "preflight", "preview", "mint", "approve", "status", "cancel",
            "cancel-status", "verify-export", "deny-signed-out", "deny-wrong-owner")


class ClientHeld(RuntimeError):
    """Fixed result code only."""


def _need(ok, code):
    if not ok:
        raise ClientHeld(code)


def _uuid(value):
    try:
        return type(value) is str and str(UUID(value)) == value and UUID(value).int != 0
    except (TypeError, ValueError):
        return False


def _config(env):
    identity.operator_process(env)
    run, base = env.get("LV_RUN_ID", ""), env.get("LV_API_BASE", "")
    project = env.get("V50_LONG_VIDEO_PROJECT_ID", "")
    _need(bool(_RUN.fullmatch(run)) and _uuid(project), "client_configuration_invalid")
    # Use the exact approved ARM read-back, never a response/client-input URL.
    expected = rf"https://ca-lv-api-{run}\.(?:internal\.)?[a-z0-9-]+\.eastus\.azurecontainerapps\.io"
    _need(base == env.get("LV_APPROVED_API_BASE") and re.fullmatch(expected, base) is not None,
          "client_configuration_invalid")
    return base, project


def _read(response, limit, deadline):
    total = 0
    for part in response.iter_content(chunk_size=_CHUNK):
        _need(time.monotonic() < deadline, "reply_deadline")
        _need(type(part) is bytes and len(part) <= _CHUNK, "reply_not_bounded")
        if not part:
            continue
        total += len(part)
        _need(total <= limit, "reply_too_large")
        yield part


def _json(response, deadline):
    _need(response.headers.get("content-type", "").split(";", 1)[0] == "application/json",
          "unexpected_reply_type")
    try:
        data = json.loads(b"".join(_read(response, _MAX_REPLY, deadline)))
    except (ValueError, RecursionError):
        raise ClientHeld("invalid_json_reply") from None
    _need(type(data) is dict, "invalid_json_reply")
    return data


def _media(response, status, length, content_range, etag=None):
    h = response.headers
    _need(response.status_code == status and
          h.get("content-type", "").split(";", 1)[0] == "video/mp4" and
          h.get("content-encoding", "identity") in ("", "identity") and
          h.get("content-length") == str(length) and h.get("content-range") == content_range and
          h.get("accept-ranges") == "bytes" and
          {"private", "no-store"} <= {x.strip().lower() for x in h.get("cache-control", "").split(",")} and
          _ETAG.fullmatch(h.get("etag", "")) is not None and
          (etag is None or h.get("etag") == etag), "export_headers_unverified")
    return h["etag"]


def _export(request, url, size, expected_sha256, deadline):
    _need(type(size) is int and 0 < size <= _MAX_EXPORT
          and _DIGEST.fullmatch(expected_sha256 or "") is not None, "expected_receipt_required")
    head, tail, digest, total = b"", b"", sha256(), 0
    head_size, tail_size = min(size, 1024), min(size, 4096)
    with request("GET", url) as response:
        etag = _media(response, 200, size, None)
        for part in _read(response, size, deadline):
            if len(head) < head_size:
                head += part[:head_size - len(head)]
            tail = (tail + part)[-tail_size:]
            digest.update(part)
            total += len(part)
    _need(total == size and compare_digest(digest.hexdigest(), expected_sha256), "export_checksum_mismatch")
    for value, start, sample in ((f"bytes=0-{head_size - 1}", 0, head),
                                  (f"bytes=-{tail_size}", size - tail_size, tail)):
        with request("GET", url, extra={"Range": value, "If-Range": etag}) as response:
            _media(response, 206, len(sample), f"bytes {start}-{start + len(sample) - 1}/{size}", etag)
            _need(compare_digest(b"".join(_read(response, len(sample), deadline)), sample),
                  "export_range_mismatch")
    with request("GET", url, extra={"Range": f"bytes={size}-", "If-Range": etag}) as response:
        _need(response.status_code == 416 and response.headers.get("content-range") == f"bytes */{size}",
              "export_rejection_unverified")
        _need(_json(response, deadline).get("detail") == {"code": "byte_range_unsatisfiable"},
              "export_rejection_unverified")
    return {"status": 200, "size_bytes": total, "sha256": digest.hexdigest(),
            "start_range": 206, "suffix_range": 206, "invalid_range": 416}


def _safe_receipt(data):
    out = {}
    for key in ("quote_id", "project_id"):
        if _uuid(data.get(key)):
            out[key] = data[key]
    if type(data.get("quote_digest")) is str and _DIGEST.fullmatch(data["quote_digest"]):
        out["quote_digest"] = data["quote_digest"]
    if data.get("state") in ("quoted", "reserved", "not_cancelled", "cancellation_requested", "cancelled"):
        out["state"] = data["state"]
    for key in ("shot_count", "duration_s", "estimated_cents", "reserved_cents", "reserved_seconds",
                "released_cents", "released_seconds"):
        if type(data.get(key)) is int and 0 <= data[key] <= 100_000:
            out[key] = data[key]
    if data.get("submission_authorized") is False:
        out["submission_authorized"] = False
    return out


def _call(action, quote, digest, size, env, session, token_source):
    base, project = _config(env)
    _need(action in _ACTIONS, "client_arguments_invalid")
    if action == "check":
        return {"state": "configuration_ok"}
    if action not in ("preflight", "preview", "mint"):
        _need(_uuid(quote), "client_arguments_invalid")
    if action == "approve":
        _need(_DIGEST.fullmatch(digest or "") is not None, "client_arguments_invalid")
    if action == "verify-export":
        _need(type(size) is int and 0 < size <= _MAX_EXPORT and _DIGEST.fullmatch(digest or "") is not None,
              "expected_receipt_required")

    root = f"{base}/projects/{project}/long-video"
    headers = {"Accept-Encoding": "identity"}
    if action not in ("preflight", "deny-signed-out"):
        role = "nonowner" if action == "deny-wrong-owner" else "owner"
        if role == "nonowner":
            _need(env.get("LV_NONOWNER_SUBJECT_DIGEST") != env.get("LV_OWNER_SUBJECT_DIGEST"),
                  "distinct_nonowner_required")
        headers["Authorization"] = "Bearer " + token_source(env, role)

    deadline = time.monotonic() + 180
    def request(method, url, *, body=None, extra=None):
        _need(time.monotonic() < deadline, "reply_deadline")
        return session.request(method, url, json=body, headers={**headers, **(extra or {})},
                               timeout=(5, 20), allow_redirects=False, stream=True, verify=True)

    if action == "preflight":
        with request("GET", f"{base}/health") as response:
            _need(response.status_code == 200 and _json(response, deadline).get("status") == "healthy",
                  "private_health_unverified")
        for path in ("/quote", "/quotes"):
            with request("POST", root + path, body=SYNTHETIC_PLAN) as response:
                _need(response.status_code == 503 and
                      _json(response, deadline).get("detail") == {"code": "studio_intake_paused"},
                      "closed_intake_unverified")
        return {"status": 503, "state": "closed_intake_verified"}

    export = f"{root}/quotes/{quote}/export"
    if action == "verify-export":
        return _export(request, export, size, digest, deadline)
    if action in ("deny-signed-out", "deny-wrong-owner"):
        status = 401 if action == "deny-signed-out" else 403
        with request("GET", export) as response:
            _need(response.status_code == status and
                  response.headers.get("content-type", "").split(";", 1)[0] == "application/json" and
                  not response.headers.get("content-range"), "export_denial_unverified")
            _need(set(_json(response, deadline)) == {"detail"}, "export_denial_unverified")
            return {"status": status, "media_bytes": 0}

    if action in ("preview", "mint"):
        method, url, body = "POST", root + ("/quote" if action == "preview" else "/quotes"), SYNTHETIC_PLAN
        expected = 200 if action == "preview" else 201
    else:
        url = f"{root}/quotes/{quote}" + {"status": "", "cancel-status": "/cancel",
                                          "cancel": "/cancel", "approve": "/approve"}[action]
        method = "POST" if action in ("cancel", "approve") else "GET"
        body = {"quote_digest": digest} if action == "approve" else None
        expected = 200
    with request(method, url, body=body) as response:
        _need(response.status_code == expected, "unexpected_api_status")
        data = _json(response, deadline)
        out = _safe_receipt(data)
        if action in ("preview", "mint"):
            _need(out.get("shot_count") == 6 and out.get("duration_s") == 60
                  and out.get("estimated_cents") == 600, "quote_preview_unverified")
        if action == "mint":
            _need(out.get("state") == "quoted" and "quote_id" in out and "quote_digest" in out,
                  "quote_receipt_unverified")
        if action in ("approve", "status"):
            _need(out.get("quote_id") == quote and out.get("state") == "reserved" and
                  out.get("reserved_cents") == 600 and out.get("reserved_seconds") == 60 and
                  out.get("submission_authorized") is False, "reservation_receipt_unverified")
        return {"status": expected, **out}


def call(action, *, quote=None, digest=None, size=None, env=None, session=None,
         token_source=identity.delegated_token):
    import requests
    from requests.adapters import HTTPAdapter

    env = os.environ if env is None else env
    owned = None
    try:
        base, _ = _config(env)
        if session is None and action != "check":
            identity.private_destination(urlsplit(base).hostname)
            owned = session = requests.Session()
            session.trust_env = False
            session.mount("https://", HTTPAdapter(max_retries=0))
        if session is not None:
            session.trust_env = False
        return {"action": action, **_call(action, quote, digest, size, env, session, token_source)}
    except (ClientHeld, identity.LocalIdentityRefused) as error:
        return {"action": action, "state": "held", "reason": str(error)}
    except Exception:
        # A mutation with uncertain acknowledgement is never repeated here.
        return {"action": action, "state": "held", "reason": "client_request_unconfirmed"}
    finally:
        if owned is not None:
            owned.close()


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("action", nargs="?", default="check", choices=_ACTIONS)
    parser.add_argument("--quote")
    parser.add_argument("--digest")
    parser.add_argument("--bytes", type=int, dest="size")
    args = parser.parse_args(argv)
    result = call(args.action, quote=args.quote, digest=args.digest, size=args.size)
    print(json.dumps(result, sort_keys=True), flush=True)
    return 3 if result.get("state") == "held" else 0


if __name__ == "__main__":
    sys.exit(main())
