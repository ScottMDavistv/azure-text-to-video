"""Preview (never apply) the one additive SPA redirect for the 4.3 owner entry.

Input: a read-back of the existing Studio SPA registration, for example
    az ad app show --id 6d5e9e96-8be6-445c-9176-3b67d020612c \
      --query "{appId:appId,signInAudience:signInAudience,spa:spa.redirectUris}" -o json

Output (stdout, JSON): the current list, the proposed list (current plus
exactly one origin, appended), a unified diff, the Graph PATCH body that would
apply it, and the PATCH body that would restore the current list.

Refuses (exit 2) unless: the app ID is the Studio SPA, the registration is
single-tenant, the localhost redirect is present, and the new origin is not
already there. It makes no network call and never changes Entra.
"""

import difflib
import json
import sys

STUDIO_SPA_CLIENT_ID = "6d5e9e96-8be6-445c-9176-3b67d020612c"
NEW_REDIRECT = "https://ca-textvideo-studio-owner-v43.livelystone-efc4330f.eastus.azurecontainerapps.io"
LOCALHOST = ("http://localhost:5173", "http://localhost:5173/")


class PreviewRefused(ValueError):
    pass


def preview(readback):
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
        raise PreviewRefused("SPA redirect list has duplicates; resolve before adding")
    if not any(u in LOCALHOST for u in current):
        raise PreviewRefused("localhost redirect is not present")
    if any(u.rstrip("/").lower() == NEW_REDIRECT.lower() for u in current):
        raise PreviewRefused("owner entry redirect is already registered")
    proposed = list(current) + [NEW_REDIRECT]
    diff = list(difflib.unified_diff([u + "\n" for u in current], [u + "\n" for u in proposed],
                                     "spa.redirectUris (current)", "spa.redirectUris (proposed)"))
    return {
        "application": STUDIO_SPA_CLIENT_ID,
        "current": current,
        "proposed": proposed,
        "added": [NEW_REDIRECT],
        "removed": [],
        "diff": "".join(diff),
        "applyPatchBody": {"spa": {"redirectUris": proposed}},
        "rollbackPatchBody": {"spa": {"redirectUris": list(current)}},
        "applied": False,
    }


def main(argv=None):
    data = sys.stdin.read() if not argv or argv[0] == "-" else open(argv[0], encoding="utf-8").read()
    try:
        result = preview(json.loads(data))
    except (ValueError, PreviewRefused) as exc:
        print(json.dumps({"refused": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
