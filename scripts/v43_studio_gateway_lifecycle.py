"""Create-only and ownership checks for the 4.3 temporary owner Studio entry.

Offline: every mode reads JSON read-backs and prints JSON. It makes no network
call and changes nothing in Azure. Exit 0 = proceed; exit 2 = STOP.

Records are anchored by file SHA-256: record each output file's digest in the
approval record when it is produced; later modes require that digest, so an
edited record is refused. (An embedded hash alone only catches accidents.)

  preflight <params.json> <list-before.json> <whatif.json>
      Immediately before an approved apply. Proceeds only if:
        * no Container App named ca-textvideo-studio-owner-v43 exists in the rg;
        * the what-if contains exactly one Create, for exactly that resource ID,
          whose payload carries this run's gatewayRun tag, the params' image and
          the params' window end, and nothing else except NoChange or Ignore;
        * runId is 12 lowercase hex and windowEndUtc is 15 min to 8 h from now
          (the machine clock; there is no override).
      Prints the ownership record.

  verify-created <record> <record-sha256> <deployment.json> <operations.json> <show.json>
      Right after the apply. The deployment named in deployment.json must have
      succeeded with this run's parameters, its operations must include exactly
      one Create of the app with statusCode Created (201, not an update), and the app's createdAt must fall inside that
      deployment's own run (start = timestamp - duration). An app that existed
      before the deployment started, even one created after preflight, fails.
      Prints the creation receipt.

  predelete <record> <record-sha256> <receipt> <receipt-sha256> <show.json>
      Before deleting: the ownership test again, and createdAt must equal the
      receipt's exactly. Anything else is not this run's app; do not delete.

  postdelete <record> <record-sha256> <list-after.json> <show-error.txt>
      The app is gone: show failed with ResourceNotFound, and a non-empty
      listing of this subscription's rg contains neither its ID nor its name.

Read-backs (all read-only):
  list:       az resource list -g rg-textvideo-r4-window
                --resource-type Microsoft.App/containerApps --query "[].{id:id,name:name}" -o json
  what-if:    az deployment group what-if -g rg-textvideo-r4-window -n <deployment>
                -f infra/v43-studio-owner-gateway.bicep -p @params.json
                --result-format FullResourcePayloads --no-pretty-print -o json
  deployment: az deployment group show -g rg-textvideo-r4-window -n <deployment> -o json
  operations: az deployment operation group list -g rg-textvideo-r4-window -n <deployment> -o json
  show:       az containerapp show -g rg-textvideo-r4-window -n ca-textvideo-studio-owner-v43 -o json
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
_DURATION = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?\Z")


class Stop(ValueError):
    pass


def _obj(value, what):
    if not isinstance(value, dict):
        raise Stop(f"{what} malformed")
    return value


def _utc(value, what):
    if not isinstance(value, str) or not _UTC.match(value):
        raise Stop(f"{what} must be YYYY-MM-DDTHH:MM:SSZ")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _azure_time(value, what="creation time"):
    """Parse ARM times: fractions of any length, Z, +00:00, or no zone (taken as UTC)."""
    if not isinstance(value, str):
        raise Stop(f"{what} missing")
    match = re.match(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?(Z|[+-]\d{2}:\d{2})?\Z", value)
    if not match:
        raise Stop(f"{what} malformed")
    zone = match.group(3) or "+00:00"
    zone = "+00:00" if zone == "Z" else zone
    return datetime.fromisoformat(match.group(1) + (match.group(2) or ".0")[:7] + zone).astimezone(timezone.utc)


def _duration(value):
    match = _DURATION.match(value) if isinstance(value, str) else None
    if not match or not any(match.groups()):
        raise Stop("deployment duration malformed")
    hours, minutes, seconds = (float(g) if g else 0.0 for g in match.groups())
    return timedelta(hours=hours, minutes=minutes, seconds=seconds)


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _param(params, name):
    block = params.get("parameters", params) if isinstance(params, dict) else None
    value = block.get(name) if isinstance(block, dict) else None
    return value.get("value") if isinstance(value, dict) else value


def _rows(listing):
    if not isinstance(listing, list) or not all(isinstance(r, dict) for r in listing):
        raise Stop("resource listing malformed")
    return listing


def _app_id(subscription):
    return (f"/subscriptions/{subscription}/resourceGroups/{RESOURCE_GROUP}"
            f"/providers/Microsoft.App/containerApps/{APP_NAME}")


def _container(payload):
    props = _obj(payload.get("properties"), "payload properties")
    containers = _obj(props.get("template"), "payload template").get("containers")
    if not isinstance(containers, list) or len(containers) != 1 or not isinstance(containers[0], dict):
        raise Stop("payload must have exactly one container")
    env = {e.get("name"): e.get("value") for e in containers[0].get("env") or [] if isinstance(e, dict)}
    return containers[0].get("image"), env


def preflight(params, listing, whatif, now=None):
    now = now or datetime.now(timezone.utc)
    run_id, window, image = _param(params, "runId"), _param(params, "windowEndUtc"), _param(params, "gatewayImage")
    if not isinstance(run_id, str) or not _RUN.match(run_id):
        raise Stop("runId must be 12 lowercase hex characters")
    end = _utc(window, "windowEndUtc")
    if end < now + timedelta(minutes=MIN_LEAD_MINUTES) or end > now + timedelta(hours=MAX_WINDOW_HOURS):
        raise Stop(f"windowEndUtc must be {MIN_LEAD_MINUTES} min to {MAX_WINDOW_HOURS} h from now")
    if not isinstance(image, str) or not re.search(r"@sha256:[0-9a-f]{64}\Z", image):
        raise Stop("gatewayImage must be pinned by digest")
    for row in _rows(listing):
        if str(row.get("name", "")).lower() == APP_NAME:
            raise Stop("target app already exists; this deployment would modify it")
    whatif = _obj(whatif, "what-if result")
    changes = whatif.get("changes")
    if whatif.get("status") not in (None, "Succeeded") or not isinstance(changes, list):
        raise Stop("what-if result malformed or not succeeded")
    creates = []
    for change in changes:
        kind = _obj(change, "what-if change").get("changeType")
        if kind == "Create":
            creates.append(change)
        elif kind not in ("NoChange", "Ignore"):
            raise Stop(f"what-if contains a {kind} change; only one Create is allowed")
    if len(creates) != 1:
        raise Stop("what-if must contain exactly one Create")
    create = creates[0]
    resource_id = create.get("resourceId")
    subscription = _SUB.match(resource_id) if isinstance(resource_id, str) else None
    if not subscription or resource_id.lower() != _app_id(subscription.group(1)).lower():
        raise Stop("the Create is not the expected app")
    after = _obj(create.get("after"), "Create payload")
    if _obj(after.get("tags") or {}, "Create tags").get("gatewayRun") != run_id:
        raise Stop("the Create does not carry this run's gatewayRun tag")
    created_image, env = _container(after)
    if created_image != image or env.get("STUDIO_ENTRY_EXPIRES_UTC") != window:
        raise Stop("the Create's image or window end differs from the parameters")
    record = {
        "schema": "v43-studio-owner-gateway-ownership/2",
        "name": APP_NAME,
        "resourceGroup": RESOURCE_GROUP,
        "resourceId": _app_id(subscription.group(1)),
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
    record = _obj(record, "ownership record")
    if record.get("schema") != "v43-studio-owner-gateway-ownership/2":
        raise Stop("not an ownership record")
    if record.get("recordSha256") != _digest({k: v for k, v in record.items() if k != "recordSha256"}):
        raise Stop("ownership record has been altered")
    return record


def _owned(record, show):
    show = _obj(show, "show read-back")
    if str(show.get("id", "")).lower() != record["resourceId"].lower() or show.get("name") != APP_NAME:
        raise Stop("resource ID or name does not match the record")
    if str(show.get("type", "")).lower() != APP_TYPE:
        raise Stop("not a Container App")
    tags = _obj(show.get("tags") or {}, "tags")
    if tags.get("gatewayRun") != record["runId"] or tags.get("windowEndUtc") != record["windowEndUtc"] \
            or tags.get("purpose") != PURPOSE:
        raise Stop("ownership tags do not match the record")
    image, env = _container(show)
    if image != record["image"]:
        raise Stop("image does not match the record")
    if env.get("STUDIO_ENTRY_EXPIRES_UTC") != record["windowEndUtc"]:
        raise Stop("window-end setting does not match the record")
    created = _azure_time(_obj(show.get("systemData"), "systemData").get("createdAt"))
    if created < _utc(record["recordedAtUtc"], "recordedAtUtc") - timedelta(minutes=1):
        raise Stop("app was created before this run's preflight; it is not this run's app")
    return created


def verify_created(record, deployment, operations, show):
    record = _record(record)
    deployment = _obj(deployment, "deployment read-back")
    props = _obj(deployment.get("properties"), "deployment properties")
    if props.get("provisioningState") != "Succeeded":
        raise Stop("deployment did not succeed")
    if _param(props.get("parameters"), "runId") != record["runId"] or \
            _param(props.get("parameters"), "gatewayImage") != record["image"] or \
            _param(props.get("parameters"), "windowEndUtc") != record["windowEndUtc"]:
        raise Stop("deployment parameters are not this run's")
    finished = _azure_time(props.get("timestamp"), "deployment timestamp")
    started = finished - _duration(props.get("duration"))
    if not isinstance(operations, list):
        raise Stop("operations read-back malformed")
    ours = []
    for op in operations:
        op_props = _obj(_obj(op, "operation").get("properties"), "operation properties")
        target = op_props.get("targetResource") or {}
        if isinstance(target, dict) and str(target.get("id", "")).lower() == record["resourceId"].lower():
            ours.append(op_props)
    # ARM reports provisioningOperation "Create" for every PUT; only statusCode
    # "Created" (HTTP 201) distinguishes a new app from an update ("OK", 200).
    if len(ours) != 1 or ours[0].get("provisioningOperation") != "Create" or \
            ours[0].get("provisioningState") != "Succeeded" or ours[0].get("statusCode") != "Created":
        raise Stop("deployment operations do not show exactly one successful Create (201) of the app")
    created = _owned(record, show)
    if not started - timedelta(seconds=5) <= created <= finished + timedelta(seconds=5):
        raise Stop("app was not created by this deployment (createdAt outside its run)")
    receipt = {"schema": "v43-studio-owner-gateway-creation/1", "recordSha256": record["recordSha256"],
               "resourceId": record["resourceId"], "runId": record["runId"],
               "deploymentName": deployment.get("name"), "createdAt": show["systemData"]["createdAt"],
               "deploymentStartedUtc": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
               "deploymentFinishedUtc": finished.strftime("%Y-%m-%dT%H:%M:%SZ")}
    receipt["receiptSha256"] = _digest(receipt)
    return receipt


def predelete(record, receipt, show):
    record = _record(record)
    receipt = _obj(receipt, "creation receipt")
    if receipt.get("schema") != "v43-studio-owner-gateway-creation/1" or \
            receipt.get("receiptSha256") != _digest({k: v for k, v in receipt.items() if k != "receiptSha256"}) or \
            receipt.get("recordSha256") != record["recordSha256"]:
        raise Stop("creation receipt is not this run's")
    _owned(record, show)
    if show["systemData"]["createdAt"] != receipt["createdAt"]:
        raise Stop("app's creation time differs from the receipt; it was replaced")
    return {"owned": True, "resourceId": show["id"], "runId": record["runId"], "createdAt": receipt["createdAt"]}


def postdelete(record, listing, show_error):
    record = _record(record)
    if not isinstance(show_error, str) or "ResourceNotFound" not in show_error:
        raise Stop("show did not report ResourceNotFound")
    rows = _rows(listing)
    prefix = record["resourceId"].lower().rsplit("/providers/", 1)[0] + "/providers/"
    if not rows or any(not str(r.get("id", "")).lower().startswith(prefix) for r in rows):
        raise Stop("listing is empty or not from this subscription and resource group")
    for row in rows:
        if str(row.get("id", "")).lower() == record["resourceId"].lower() or \
                str(row.get("name", "")).lower() == APP_NAME:
            raise Stop("the app is still listed")
    return {"deleted": True, "resourceId": record["resourceId"], "runId": record["runId"]}


def _file_sha256(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def _anchored(path, digest, what):
    if _file_sha256(path) != digest:
        raise Stop(f"{what} does not match its recorded SHA-256")
    return _load(path)


def _load(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    mode, args = (argv[0], argv[1:]) if argv else ("", [])
    try:
        if mode == "preflight" and len(args) == 3:
            result = preflight(_load(args[0]), _load(args[1]), _load(args[2]))
        elif mode == "verify-created" and len(args) == 5:
            result = verify_created(_anchored(args[0], args[1], "ownership record"),
                                    _load(args[2]), _load(args[3]), _load(args[4]))
        elif mode == "predelete" and len(args) == 5:
            result = predelete(_anchored(args[0], args[1], "ownership record"),
                               _anchored(args[2], args[3], "creation receipt"), _load(args[4]))
        elif mode == "postdelete" and len(args) == 4:
            with open(args[3], encoding="utf-8") as handle:
                error = handle.read()
            result = postdelete(_anchored(args[0], args[1], "ownership record"), _load(args[2]), error)
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except (OSError, ValueError, TypeError, AttributeError, KeyError, Stop) as exc:
        print(json.dumps({"stop": str(exc) or type(exc).__name__}), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
