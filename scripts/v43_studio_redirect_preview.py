"""Plan (never apply) the 4.3 owner entry's one SPA redirect: add, then remove.

Every mode reads JSON read-backs and prints JSON. It makes no network call and
never changes Entra. Exit 0 = proceed; exit 2 = STOP (reason on stderr).

Read-back command (same for every step):
    az ad app show --id 6d5e9e96-8be6-445c-9176-3b67d020612c \
      --query "{appId:appId,signInAudience:signInAudience,spa:spa.redirectUris}" -o json

Modes
  add <readback>
      Current list plus exactly one appended entry. Output is the "add record".
      Record its file SHA-256 in the approval record when the redirect is added;
      later modes require that digest, so an edited record is refused.
  plan-remove <add-record> <add-record-sha256> <readback-now>
      Removes only this entry, read from the CURRENT list. Entries added during
      the window are preserved and reported. Stops on ambiguous drift: the entry
      absent, repeated or present in a variant spelling; any pre-window entry
      missing; duplicates; wrong app or tenant mode.
  check-unchanged <plan> <readback-now>
      Run immediately before the PATCH: the list must still equal the plan's
      input exactly, otherwise re-plan. (Graph replaces the whole list.)
  verify-removed <add-record> <add-record-sha256> <plan> <readback-after>
      After the PATCH: the list must equal the plan's result exactly, with the
      entry gone and every other entry unchanged and in order.
"""

import difflib
import hashlib
import json
import sys
from urllib.parse import urlsplit

STUDIO_SPA_CLIENT_ID = "6d5e9e96-8be6-445c-9176-3b67d020612c"
NEW_REDIRECT = "https://ca-textvideo-studio-owner-v43.livelystone-efc4330f.eastus.azurecontainerapps.io"
LOCALHOST = ("http://localhost:5173", "http://localhost:5173/")


class PreviewRefused(ValueError):
    pass


OWN_HOST = urlsplit(NEW_REDIRECT).hostname


def _same_host(uri):
    """True for any spelling that points at this entry's host (scheme, port, path, query, case)."""
    try:
        return (urlsplit(uri.strip()).hostname or "").rstrip(".") == OWN_HOST
    except ValueError:
        return True   # unparseable: treat as ambiguous


def file_sha256(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def _list_digest(uris):
    return hashlib.sha256(json.dumps(uris, separators=(",", ":")).encode()).hexdigest()


def _diff(before, after, a, b):
    return "".join(difflib.unified_diff([u + "\n" for u in before], [u + "\n" for u in after], a, b))


def _current(readback):
    if not isinstance(readback, dict):
        raise PreviewRefused("read-back must be a JSON object")
    if readback.get("appId") != STUDIO_SPA_CLIENT_ID:
        raise PreviewRefused("not the Studio SPA registration")
    if readback.get("signInAudience") != "AzureADMyOrg":
        raise PreviewRefused("registration is not single-tenant")
    current = readback.get("spa")
    if not isinstance(current, list) or not all(isinstance(u, str) and u for u in current):
        raise PreviewRefused("SPA redirect list missing or malformed")
    if len(set(current)) != len(current):
        raise PreviewRefused("SPA redirect list has duplicates; resolve before changing it")
    return list(current)


def preview(readback):
    """The add step."""
    current = _current(readback)
    if not any(u in LOCALHOST for u in current):
        raise PreviewRefused("localhost redirect is not present")
    if any(_same_host(u) for u in current):
        raise PreviewRefused("a redirect to the owner entry's host is already registered")
    proposed = current + [NEW_REDIRECT]
    return {
        "mode": "add",
        "application": STUDIO_SPA_CLIENT_ID,
        "current": current,
        "currentSha256": _list_digest(current),
        "proposed": proposed,
        "added": [NEW_REDIRECT],
        "removed": [],
        "diff": _diff(current, proposed, "spa.redirectUris (current)", "spa.redirectUris (proposed)"),
        "applyPatchBody": {"spa": {"redirectUris": proposed}},
        "closeout": "Remove with plan-remove from a fresh read-back; never replay 'current'.",
        "applied": False,
    }


def plan_remove(add_record, readback):
    if not isinstance(add_record, dict) or add_record.get("mode") != "add" or \
            add_record.get("added") != [NEW_REDIRECT] or not isinstance(add_record.get("current"), list):
        raise PreviewRefused("not an add record for this entry")
    before = add_record["current"]
    if add_record.get("currentSha256") != _list_digest(before):
        raise PreviewRefused("add record has been altered")
    current = _current(readback)
    exact = [u for u in current if u == NEW_REDIRECT]
    variants = [u for u in current if u != NEW_REDIRECT and _same_host(u)]
    if variants:
        raise PreviewRefused("a variant redirect to the entry's host is registered; resolve by hand")
    if len(exact) != 1:
        raise PreviewRefused("the entry is not registered exactly once; nothing to remove safely")
    missing = [u for u in before if u not in current]
    if missing:
        raise PreviewRefused("pre-window redirect(s) missing from the current list; resolve by hand")
    result = [u for u in current if u != NEW_REDIRECT]
    return {
        "mode": "plan-remove",
        "application": STUDIO_SPA_CLIENT_ID,
        "current": current,
        "currentSha256": _list_digest(current),
        "result": result,
        "resultSha256": _list_digest(result),
        "removed": [NEW_REDIRECT],
        "addedDuringWindow": [u for u in result if u not in before],
        "diff": _diff(current, result, "spa.redirectUris (now)", "spa.redirectUris (after removal)"),
        "removePatchBody": {"spa": {"redirectUris": result}},
        "applied": False,
    }


def _plan(plan):
    if not isinstance(plan, dict) or plan.get("mode") != "plan-remove" or \
            not isinstance(plan.get("current"), list) or \
            plan.get("currentSha256") != _list_digest(plan.get("current")) or \
            plan.get("resultSha256") != _list_digest(plan.get("result")):
        raise PreviewRefused("not an intact removal plan")
    # Hashes catch accidents only; recompute the result from the plan's own input.
    if plan["result"] != [u for u in plan["current"] if u != NEW_REDIRECT] or \
            plan["current"].count(NEW_REDIRECT) != 1 or \
            any(_same_host(u) for u in plan["result"]) or \
            not any(u in LOCALHOST for u in plan["result"]):
        raise PreviewRefused("removal plan result is not the current list minus this entry")
    return plan


def check_unchanged(plan, readback):
    plan = _plan(plan)
    if _current(readback) != plan["current"]:
        raise PreviewRefused("the list changed since the plan; run plan-remove again")
    return {"mode": "check-unchanged", "unchanged": True, "currentSha256": plan["currentSha256"]}


def verify_removed(plan, readback, add_record=None):
    plan = _plan(plan)
    after = _current(readback)
    if add_record is not None and any(u not in after for u in add_record.get("current", [None])):
        raise PreviewRefused("a pre-window redirect is missing after the removal")
    if after != plan["result"]:
        raise PreviewRefused("post-removal list does not equal the planned result")
    return {"mode": "verify-removed", "removed": True, "entryAbsent": NEW_REDIRECT not in after,
            "resultSha256": plan["resultSha256"]}


def _load(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    def anchored(path, digest):
        if file_sha256(path) != digest:
            raise PreviewRefused("add record does not match its recorded SHA-256")
        return _load(path)
    modes = {"add": (1, lambda a: preview(_load(a[0]))),
             "plan-remove": (3, lambda a: plan_remove(anchored(a[0], a[1]), _load(a[2]))),
             "check-unchanged": (2, lambda a: check_unchanged(_load(a[0]), _load(a[1]))),
             "verify-removed": (4, lambda a: verify_removed(_load(a[2]), _load(a[3]), anchored(a[0], a[1])))}
    if not argv or argv[0] not in modes or len(argv) - 1 != modes[argv[0]][0]:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        result = modes[argv[0]][1](argv[1:])
    except (OSError, ValueError, TypeError, AttributeError, PreviewRefused) as exc:
        print(json.dumps({"stop": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
