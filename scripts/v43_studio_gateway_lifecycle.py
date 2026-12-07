"""Create-only and ownership checks for the 4.3 temporary owner Studio entry.

Offline: every mode reads JSON read-backs and prints JSON. It makes no network
call and changes nothing in Azure. Exit 0 = proceed; exit 2 = STOP.

  preflight <params.json> <list-before.json> <whatif.json> [--now <UTC>]
      Immediately before an approved apply. Proceeds only if:
        * no Container App named ca-textvideo-studio-owner-v43 exists in the rg;
        * the what-if contains exactly one Create, for exactly that resource ID,
          carrying this run's gatewayRun tag, and nothing else except NoChange
          or Ignore (no Modify, Delete or Deploy anywhere);
        * runId is 12 lowercase hex, windowEndUtc is UTC, at least 15 minutes and
          at most MAX_WINDOW_HOURS ahead.
      Prints the ownership record. Keep it, unchanged, until closeout.

  verify-created <record.json> <show.json>
  predelete      <record.json> <show.json>
      The same ownership test: exact resource ID and name, gatewayRun and
      windowEndUtc tags, image digest and window-end setting as recorded, and a
      creation time no earlier than the record. A pre-existing or foreign app
      fails it, and must not be deleted.

  postdelete <record.json> <list-after.json> [<show-error.txt>]
      The app is gone: neither its ID nor its name is in the rg listing and,
      if given, `az containerapp show` failed with ResourceNotFound.

Read-backs (all read-only):
  list:    az resource list -g rg-textvideo-r4-window
             --resource-type Microsoft.App/containerApps --query "[].{id:id,name:name}" -o json
  what-if: az deployment group what-if -g rg-textvideo-r4-window
             -f infra/v43-studio-owner-gateway.bicep -p @params.json --no-pretty-print -o json
  show:    az containerapp show -g rg-textvideo-r4-window -n ca-textvideo-studio-owner-v43 -o json
"""

import hashlib
import json
import re
import sys
from datetime import datetime, timedelta, timezone

APP_NAME = "ca-textvideo-studio-owner-v43"
RESOURCE_GROUP = "rg-textvideo-r4-window"
APP_TYPE = "microsoft.app/containerapps"
PURPOSE = "temporary-owner-studio-read-only"
MAX_WINDOW_HOURS = 8
MIN_LEAD_MINUTES = 15
CLOSER = "Scott (owner) runs the closeout; Claude prepares it and checks every read-back"
_RUN = re.compile(r"[0-9a-f]{12}\Z")
_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
_SUB = re.compile(r"/subscriptions/([0-9a-f-]{36})/resourcegroups/" + RESOURCE_GROUP + r"/providers/", re.I)


class Stop(ValueError):
    pass


def _utc(value, what):
    if not isinstance(value, str) or not _UTC.match(value):
        raise Stop(f"{what} must be YYYY-MM-DDTHH:MM:SSZ")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _azure_time(value):
    """Parse ARM systemData times (fractions and +00:00 or Z)."""
    if not isinstance(value, str):
        raise Stop("creation time missing")
    text = value.replace("Z", "+00:00")
    match = re.match(r"(.*T\d{2}:\d{2}:\d{2})(\.\d+)?([+-]\d{2}:\d{2})\Z", text)
    if not match:
        raise Stop("creation time malformed")
    fraction = (match.group(2) or ".0")[:7]
    return datetime.fromisoformat(match.group(1) + fraction + match.group(3)).astimezone(timezone.utc)


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _param(params, name):
    block = params.get("parameters", params) if isinstance(params, dict) else None
    value = block.get(name) if isinstance(block, dict) else None
    return value.get("value") if isinstance(value, dict) else value


def _names(listing):
    if not isinstance(listing, list) or not all(isinstance(r, dict) for r in listing):
        raise Stop("resource listing malformed")
    return listing


def preflight(params, listing, whatif, now=None):
    now = now or datetime.now(timezone.utc)
    run_id, window, image = _param(params, "runId"), _param(params, "windowEndUtc"), _param(params, "gatewayImage")
    if not isinstance(run_id, str) or not _RUN.match(run_id):
        raise Stop("runId must be 12 lowercase hex characters")
    end = _utc(window, "windowEndUtc")
    if end < now + timedelta(minutes=MIN_LEAD_MINUTES) or end > now + timedelta(hours=MAX_WINDOW_HOURS):
        raise Stop(f"windowEndUtc must be {MIN_LEAD_MINUTES} min to {MAX_WINDOW_HOURS} h from now")
    if not isinstance(image, str) or "@sha256:" not in image:
        raise Stop("gatewayImage must be pinned by digest")
    for row in _names(listing):
        if str(row.get("name", "")).lower() == APP_NAME:
            raise Stop("target app already exists; this deployment would modify it")
    changes = whatif.get("changes") if isinstance(whatif, dict) else None
    if whatif.get("status") not in (None, "Succeeded") or not isinstance(changes, list):
        raise Stop("what-if result malformed or not succeeded")
    creates = []
    for change in changes:
        kind = change.get("changeType") if isinstance(change, dict) else None
        if kind == "Create":
            creates.append(change)
        elif kind not in ("NoChange", "Ignore"):
            raise Stop(f"what-if contains a {kind} change; only one Create is allowed")
    if len(creates) != 1:
        raise Stop("what-if must contain exactly one Create")
    create = creates[0]
    resource_id = create.get("resourceId")
    if not isinstance(resource_id, str):
        raise Stop("Create has no resource ID")
    subscription = _SUB.match(resource_id)
    expected = f"/subscriptions/{subscription.group(1) if subscription else '?'}/resourceGroups/{RESOURCE_GROUP}" \
               f"/providers/Microsoft.App/containerApps/{APP_NAME}"
    if not subscription or resource_id.lower() != expected.lower():
        raise Stop("the Create is not the expected app")
    after = create.get("after") or {}
    if (after.get("tags") or {}).get("gatewayRun") != run_id:
        raise Stop("the Create does not carry this run's gatewayRun tag")
    record = {
        "schema": "v43-studio-owner-gateway-ownership/1",
        "name": APP_NAME,
        "resourceGroup": RESOURCE_GROUP,
        "resourceId": expected,
        "runId": run_id,
        "image": image,
        "windowEndUtc": window,
        "recordedAtUtc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "closer": CLOSER,
        "whatIfCreateSha256": _digest(create),
        "listBeforeSha256": _digest(listing),
    }
    record["recordSha256"] = _digest(record)
    return record


def _record(record):
    if not isinstance(record, dict) or record.get("schema") != "v43-studio-owner-gateway-ownership/1":
        raise Stop("not an ownership record")
    body = {k: v for k, v in record.items() if k != "recordSha256"}
    if record.get("recordSha256") != _digest(body):
        raise Stop("ownership record has been altered")
    return record


def owned(record, show):
    record = _record(record)
    if not isinstance(show, dict):
        raise Stop("show read-back malformed")
    if str(show.get("id", "")).lower() != record["resourceId"].lower() or show.get("name") != APP_NAME:
        raise Stop("resource ID or name does not match the record")
    if str(show.get("type", "")).lower() != APP_TYPE:
        raise Stop("not a Container App")
    tags = show.get("tags") or {}
    if tags.get("gatewayRun") != record["runId"] or tags.get("windowEndUtc") != record["windowEndUtc"] \
            or tags.get("purpose") != PURPOSE:
        raise Stop("ownership tags do not match the record")
    created = _azure_time((show.get("systemData") or {}).get("createdAt"))
    if created < _utc(record["recordedAtUtc"], "recordedAtUtc") - timedelta(minutes=1):
        raise Stop("app was created before this run's preflight; it is not this run's app")
    containers = (((show.get("properties") or {}).get("template") or {}).get("containers")) or []
    if len(containers) != 1 or containers[0].get("image") != record["image"]:
        raise Stop("image does not match the record")
    env = {e.get("name"): e.get("value") for e in containers[0].get("env") or [] if isinstance(e, dict)}
    if env.get("STUDIO_ENTRY_EXPIRES_UTC") != record["windowEndUtc"]:
        raise Stop("window-end setting does not match the record")
    return {"owned": True, "resourceId": show["id"], "runId": record["runId"],
            "createdAt": created.strftime("%Y-%m-%dT%H:%M:%SZ")}


def postdelete(record, listing, show_error=None):
    record = _record(record)
    for row in _names(listing):
        if str(row.get("id", "")).lower() == record["resourceId"].lower() or \
                str(row.get("name", "")).lower() == APP_NAME:
            raise Stop("the app is still listed")
    if show_error is not None and "ResourceNotFound" not in show_error:
        raise Stop("show did not report ResourceNotFound")
    return {"deleted": True, "resourceId": record["resourceId"], "runId": record["runId"]}


def _load(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if argv[:1] == ["preflight"] and len(argv) in (4, 6):
            now = None
            if len(argv) == 6:
                if argv[4] != "--now":
                    raise Stop("unknown option")
                now = _utc(argv[5], "--now")
            result = preflight(_load(argv[1]), _load(argv[2]), _load(argv[3]), now)
        elif argv[:1] in (["verify-created"], ["predelete"]) and len(argv) == 3:
            result = owned(_load(argv[1]), _load(argv[2]))
        elif argv[:1] == ["postdelete"] and len(argv) in (3, 4):
            error = open(argv[3], encoding="utf-8").read() if len(argv) == 4 else None
            result = postdelete(_load(argv[1]), _load(argv[2]), error)
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except (OSError, ValueError, Stop) as exc:
        print(json.dumps({"stop": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
