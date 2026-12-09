"""Plan and check (never apply) the 4.3 owner entry's one SPA redirect: add, then remove.

Every mode reads JSON read-backs and prints JSON. It makes no network call and
never changes Entra. Exit 0 = proceed; exit 2 = STOP (reason on stderr).

Both changes follow the same discipline: derive the exact one-entry change from
a FRESH read of the pinned Studio registration, bind the plan by its file
SHA-256, recheck the list immediately before the PATCH, and verify the result
from a fresh read-back. Every unrelated entry (localhost, any Codespace or
other redirect) is kept in order in the PATCH body. Graph may reorder its read-back.
An old full list is never replayed.

What these checks cannot do: Graph replaces the whole list on PATCH, and these
tools do not rely on any If-Match/ETag behaviour. A concurrent edit landing
between the last read and our PATCH can be overwritten, and the post-PATCH read
can still match, because it only shows the final list contains exactly the URLs we sent.
Exclusivity comes from a named sole writer coordinated with every other human
or automated editor of this registration for the short window; if that can't
be established, hold the PATCH.

Read-back command (same for every step):
    az ad app show --id 6d5e9e96-8be6-445c-9176-3b67d020612c \
      --query "{appId:appId,signInAudience:signInAudience,spa:spa.redirectUris}" -o json

Modes (plans are bound by file SHA-256, recorded when each is produced)
  plan-add <readback-now> <sole-writer>
      Fresh list plus exactly one appended entry. Output is the "add plan";
      its digest goes into the approval record.
  plan-remove <add-plan> <add-plan-sha256> <readback-now> <sole-writer>
      Fresh list minus only this entry; entries added during the window are
      kept and reported. Stops on ambiguous drift: the entry absent, repeated
      or present in a variant spelling; any pre-window entry missing;
      duplicates; wrong app or tenant mode.
  check-unchanged <plan> <plan-sha256> <readback-now>
      Immediately before either PATCH: the list must still equal the plan's
      input exactly, otherwise re-plan from a new read.
  verify-added <add-plan> <add-plan-sha256> <readback-after>
  verify-removed <add-plan> <add-plan-sha256> <remove-plan> <remove-plan-sha256> <readback-after>
      After the PATCH: verify the exact unique URLs; report order separately.
"""

import difflib
import hashlib
import json
import sys
from urllib.parse import urlsplit

STUDIO_SPA_CLIENT_ID = "6d5e9e96-8be6-445c-9176-3b67d020612c"
NEW_REDIRECT = "https://ca-textvideo-studio-owner-v43.livelystone-efc4330f.eastus.azurecontainerapps.io"
LOCALHOST = ("http://localhost:5173", "http://localhost:5173/")
EXCLUSIVITY = ("Not established by this check. A matching read-back shows only that the final list has "
               "exactly the URLs we sent; a concurrent edit between the last read and the PATCH could have been "
               "overwritten. Exclusivity rests on the named sole writer and coordination with every other editor.")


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


def _writer(name):
    if not isinstance(name, str) or not name.strip():
        raise PreviewRefused("a named sole writer is required for this window")
    return name.strip()


def _unique_uris(uris, what):
    if not isinstance(uris, list) or not all(isinstance(u, str) and u for u in uris):
        raise PreviewRefused(f"{what} missing or malformed")
    if len(set(uris)) != len(uris):
        raise PreviewRefused(f"{what} has duplicates; resolve before changing it")
    return list(uris)


def _current(readback):
    if not isinstance(readback, dict):
        raise PreviewRefused("read-back must be a JSON object")
    if readback.get("appId") != STUDIO_SPA_CLIENT_ID:
        raise PreviewRefused("not the Studio SPA registration")
    if readback.get("signInAudience") != "AzureADMyOrg":
        raise PreviewRefused("registration is not single-tenant")
    return _unique_uris(readback.get("spa"), "SPA redirect list")


def _add_result(current):
    if not any(u in LOCALHOST for u in current):
        raise PreviewRefused("localhost redirect is not present")
    if any(_same_host(u) for u in current):
        raise PreviewRefused("a redirect to the owner entry's host is already registered")
    return current + [NEW_REDIRECT]


def _remove_result(current):
    if [u for u in current if u != NEW_REDIRECT and _same_host(u)]:
        raise PreviewRefused("a variant redirect to the entry's host is registered; resolve by hand")
    if current.count(NEW_REDIRECT) != 1:
        raise PreviewRefused("the entry is not registered exactly once; nothing to remove safely")
    result = [u for u in current if u != NEW_REDIRECT]
    if not any(u in LOCALHOST for u in result):
        raise PreviewRefused("localhost redirect is not present")
    return result


def _plan(kind, current, result, writer, **extra):
    plan = {
        "mode": kind,
        "application": STUDIO_SPA_CLIENT_ID,
        "soleWriter": _writer(writer),
        "current": current,
        "currentSha256": _list_digest(current),
        "result": result,
        "resultSha256": _list_digest(result),
        **extra,
        "diff": _diff(current, result, "spa.redirectUris (fresh read)", "spa.redirectUris (after PATCH)"),
        "patchBody": {"spa": {"redirectUris": result}},
        "applied": False,
    }
    return plan


def plan_add(readback, writer):
    current = _current(readback)
    return _plan("plan-add", current, _add_result(current), writer, added=[NEW_REDIRECT], removed=[],
                 closeout="Remove with plan-remove from a fresh read-back; never replay this plan's lists.")


def _add_plan(add_plan):
    plan = _intact(add_plan)
    if plan["mode"] != "plan-add" or plan.get("added") != [NEW_REDIRECT]:
        raise PreviewRefused("not an add plan for this entry")
    return plan


def plan_remove(add_plan, add_plan_sha, readback, writer):
    before = _add_plan(add_plan)["current"]
    current = _current(readback)
    result = _remove_result(current)
    missing = [u for u in before if u not in current]
    if missing:
        raise PreviewRefused("pre-window redirect(s) missing from the current list; resolve by hand")
    return _plan("plan-remove", current, result, writer, addPlanSha256=add_plan_sha, added=[],
                 removed=[NEW_REDIRECT], addedDuringWindow=[u for u in result if u not in before])


def _intact(plan):
    if not isinstance(plan, dict) or plan.get("application") != STUDIO_SPA_CLIENT_ID or \
            plan.get("mode") not in ("plan-add", "plan-remove") or \
            not isinstance(plan.get("current"), list) or not isinstance(plan.get("result"), list) or \
            plan.get("currentSha256") != _list_digest(plan["current"]) or \
            plan.get("resultSha256") != _list_digest(plan["result"]) or \
            plan.get("patchBody") != {"spa": {"redirectUris": plan["result"]}}:
        raise PreviewRefused("not an intact plan")
    _writer(plan.get("soleWriter"))
    # Hashes catch accidents only; recompute the one-entry change from the plan's own input.
    try:
        before = _unique_uris(plan["current"], "plan input")
        _unique_uris(plan["result"], "plan result")
        expected = (_add_result if plan["mode"] == "plan-add" else _remove_result)(before)
    except PreviewRefused as exc:
        raise PreviewRefused(f"plan input is not a valid starting list: {exc}") from None
    if plan["result"] != expected:
        raise PreviewRefused("plan result is not the fresh list with exactly this one-entry change")
    return plan


def check_unchanged(plan, readback):
    plan = _intact(plan)
    if _current(readback) != plan["current"]:
        raise PreviewRefused("the list changed since the plan; do not PATCH, plan again from a fresh read")
    return {"mode": "check-unchanged", "plan": plan["mode"], "unchanged": True,
            "currentSha256": plan["currentSha256"], "soleWriter": plan["soleWriter"],
            "next": "PATCH patchBody now, by the sole writer only, then read back."}


def _verified(kind, plan, after):
    expected = plan["result"]
    # Graph can return a different sequence after a PATCH. _current has already
    # rejected duplicate or malformed entries. Match every URL byte-for-byte;
    # do not normalize URI spelling or relax the pre-PATCH ordered snapshot.
    if len(after) != len(expected) or set(after) != set(expected):
        raise PreviewRefused("post-PATCH URL membership does not equal the planned result; stop and compare by hand")
    return {"mode": kind, "matchesPlan": True, "orderMatchesPlan": after == expected,
            "resultSha256": plan["resultSha256"], "observedOrderSha256": _list_digest(after),
            "soleWriter": plan["soleWriter"], "exclusivityProven": False, "exclusivity": EXCLUSIVITY}


def verify_added(add_plan, readback):
    plan = _add_plan(add_plan)
    after = _current(readback)
    out = _verified("verify-added", plan, after)
    out["entryPresentOnce"] = after.count(NEW_REDIRECT) == 1
    return out


def verify_removed(add_plan, add_plan_sha, remove_plan, readback):
    before = _add_plan(add_plan)["current"]
    plan = _intact(remove_plan)
    if plan["mode"] != "plan-remove" or plan.get("addPlanSha256") != add_plan_sha:
        raise PreviewRefused("not the removal plan for this add plan")
    after = _current(readback)
    if any(u not in after for u in before):
        raise PreviewRefused("a pre-window redirect is missing after the removal")
    out = _verified("verify-removed", plan, after)
    out["entryAbsent"] = NEW_REDIRECT not in after
    return out


def _load(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)

    def anchored(path, digest):
        if file_sha256(path) != digest:
            raise PreviewRefused("plan does not match its recorded SHA-256")
        return _load(path)

    modes = {
        "plan-add": (2, lambda a: plan_add(_load(a[0]), a[1])),
        "plan-remove": (4, lambda a: plan_remove(anchored(a[0], a[1]), a[1], _load(a[2]), a[3])),
        "check-unchanged": (3, lambda a: check_unchanged(anchored(a[0], a[1]), _load(a[2]))),
        "verify-added": (3, lambda a: verify_added(anchored(a[0], a[1]), _load(a[2]))),
        "verify-removed": (5, lambda a: verify_removed(anchored(a[0], a[1]), a[1], anchored(a[2], a[3]),
                                                       _load(a[4]))),
    }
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
