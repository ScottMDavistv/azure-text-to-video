"""Approval-bound, create-only and ownership checks for the 4.3 temporary owner Studio entry.

Offline: every mode reads JSON files and prints JSON. It makes no network call
and changes nothing in Azure. Exit 0 = proceed; exit 2 = STOP (reason on stderr).

Everything is checked against an APPROVAL RECORD that the approver prepares
from independent sources (Entra, the portal or CLI reads of the environment and
identity, the registry's digest from the approved build, the owner's own IP),
never from Azure's what-if output. The approver records its file SHA-256 in the
deployment approval; every mode requires that digest. Records this script
prints are anchored the same way. (An embedded hash alone only catches accidents.)

A what-if is not a reservation, and a creation receipt cannot undo a write.
The apply is an ordinary ARM create-or-update PUT, not an atomic create-only.
These checks narrow the gap and detect it afterwards; one operator, with no
other writer to the target, from the final absent check through apply and
read-back, is what keeps it closed.

  check-approval <approval> <approval-sha256>
      Validates the approval record and prints the exact parameters file it
      implies. Write that output to the parameters file; preflight compares
      the file's content with the approval exactly.

  preflight <approval> <approval-sha256> <template> <params> <account.json>
            <list-before.json> <show-before-error.txt> <whatif.json>
      Immediately before the approved apply. Proceeds only if:
        * the template file's SHA-256 equals the approval's templateSha256 and
          the parameters file says exactly what the approval says;
        * the account context (az account show) is the approved tenant and
          subscription, captured independently of the what-if;
        * the target is absent: a non-empty listing, entirely from the approved
          subscription and resource group, without the app's ID or name, and
          a show of the exact target that failed with ResourceNotFound;
        * the approval's environment default domain gives the pinned origin;
        * the what-if holds exactly one Create, for exactly the approved
          resource ID, and nothing else except NoChange or Ignore; and that
          Create's full payload matches the approval (see _payload);
        * windowEndUtc is 15 min to 8 h from the machine clock (no override).
      Prints the ownership record.

  verify-created <approval> <sha> <record> <sha> <template> <params> <account.json>
                 <deployment.json> <operations.json> <show.json>
      Right after the apply, before any signed-in proof. The deployment must be
      the approved deployment name in the approved subscription and resource
      group, have succeeded with exactly the approved parameters, and output the
      approved resource ID. Its mode must be Incremental, and its operations and
      outputResources must write nothing but the app. The operations may also show
      one successful Read of the exact approved existing environment. They must
      show exactly one successful Create of the app. Created (201) is the normal
      proof; OK (200) alone is ambiguous and stops. The app's full read-back must
      match the approval, and its createdAt must fall inside the deployment run.
      The local template and parameters files must still be the preflight ones.
      (That re-hashes local files only. ARM's read-back cannot show which file
      was sent, so the mode, operations, outputs and payload checks carry that.)
      Prints the creation receipt.

  verify-created-accepted-ok <same 10 args> <owner-acceptance.json> <its sha256>
      Only after a separate owner decision on this exact 200 case. Requires a
      hash-anchored acceptance record binding the approval, ownership record and
      exact deployment/operations/show captures, with a decision reference and
      a named sole writer attesting continuous exclusivity. The 200 stays labeled
      as owner-accepted evidence, not independent proof of Create (201).

  check-origin <approval> <sha> <record> <sha> <receipt> <sha> <add-plan> <sha> <account.json> <show.json>
      Before the redirect PATCH, and again with a fresh show before the
      signed-in read. The approved origin (app name on the approved
      environment's default domain, equal to the pinned origin), the
      deployment's studioOrigin output, the app's ingress host, and the planned
      Entra redirect must all be the same. Any of them missing or different: HOLD.

  predelete <approval> <sha> <record> <sha> <receipt> <sha> <account.json> <show.json> <sole-writer>
      Before deleting: the full ownership test again, and createdAt must equal
      the receipt's exactly. Anything else is not this run's app; do not delete.
      Prints the deletion check (anchor its SHA-256) naming the sole writer and
      the exact delete command. It is not a lock: see its holdIf list.

  postdelete <approval> <sha> <record> <sha> <check> <sha> <list-after.json> <show-error.txt> <sole-writer>
      Same sole writer. The app is gone: show failed with ResourceNotFound, and a
      non-empty listing of the approved subscription and rg contains neither its
      ID nor its name. This cannot prove the removed instance was the checked one.

Read-backs (read-only; every ARM command names the approved subscription):
  account:    az account show -o json
  list:       az resource list --subscription <sub> -g rg-textvideo-r4-window
                --resource-type Microsoft.App/containerApps --query "[].{id:id,name:name}" -o json
  show:       az containerapp show --subscription <sub> -g rg-textvideo-r4-window
                -n ca-textvideo-studio-owner-v43 -o json
  what-if:    az deployment group what-if --subscription <sub> -g rg-textvideo-r4-window
                -n <deployment> -f <template> -p @<params>
                --result-format FullResourcePayloads --no-pretty-print -o json
  APPLY (the one write; separately approved; same compiled JSON and params as the what-if):
              az deployment group create --subscription <sub> -g rg-textvideo-r4-window
                -n <deploymentName> --mode Incremental -f <compiled template.json> -p @<params>
  deployment: az deployment group show --subscription <sub> -g rg-textvideo-r4-window -n <deployment> -o json
  operations: az deployment operation group list --subscription <sub> -g rg-textvideo-r4-window
                -n <deployment> -o json
"""

import hashlib
import ipaddress
from urllib.parse import urlsplit
import json
import re
import sys
from datetime import datetime, timedelta, timezone

APP_NAME = "ca-textvideo-studio-owner-v43"
RESOURCE_GROUP = "rg-textvideo-r4-window"
LOCATION = "eastus"
ENVIRONMENT_NAME = "cae-textvideo-priv"
REPOSITORY = "v43/studio-owner-gateway"
APP_TYPE = "microsoft.app/containerapps"
PURPOSE = "temporary-owner-studio-read-only"
MAX_WINDOW_HOURS = 8
MIN_LEAD_MINUTES = 15
CLOSER = "Scott (owner) runs the closeout; Claude prepares it and checks every read-back"
APPROVAL_SCHEMA = "v43-studio-owner-gateway-approval/2"
RECORD_SCHEMA = "v43-studio-owner-gateway-ownership/3"
RECEIPT_SCHEMA = "v43-studio-owner-gateway-creation/3"
OK_ACCEPTANCE_SCHEMA = "v43-studio-owner-gateway-accepted-ok/1"
DELETION_SCHEMA = "v43-studio-owner-gateway-deletion-check/1"
# The origin the frontend build, the gateway pins and the redirect planner all carry. The approved
# environment's default domain must produce exactly this origin; otherwise HOLD.
PINNED_ORIGIN = "https://ca-textvideo-studio-owner-v43.livelystone-efc4330f.eastus.azurecontainerapps.io"
_EMPTY = (None, [])   # the only accepted representations of "no override" for command and args
NIL = "00000000-0000-0000-0000-000000000000"
ENV_NAMES = ("STUDIO_OWNER_ENTRA_OBJECT_ID", "STUDIO_OWNER_PROJECT_ID", "STUDIO_ENTRY_EXPIRES_UTC")
_RUN = re.compile(r"[0-9a-f]{12}\Z")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+\Z")
_DEPLOYMENT = re.compile(r"[-\w.()]{1,64}\Z")
_IDENTITY = re.compile(r"[A-Za-z0-9][-\w]{2,127}\Z")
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
    if hours * 3600 + minutes * 60 + seconds > 24 * 3600:
        raise Stop("deployment duration implausibly long")
    return timedelta(hours=hours, minutes=minutes, seconds=seconds)


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _same_id(a, b):
    """ARM resource IDs compare case-insensitively."""
    return isinstance(a, str) and isinstance(b, str) and a.lower() == b.lower()


def _location(value):
    return value.replace(" ", "").lower() if isinstance(value, str) else None


def _rg_prefix(subscription):
    return f"/subscriptions/{subscription}/resourceGroups/{RESOURCE_GROUP}/providers/"


# ---------------------------------------------------------------- approval record

def _approval(approval):
    """Validate the independently prepared approval record. Returns it unchanged."""
    a = _obj(approval, "approval record")
    if a.get("schema") != APPROVAL_SCHEMA:
        raise Stop("not an approval record")
    for key in ("tenantId", "subscriptionId", "ownerEntraObjectId", "ownerProjectId"):
        if not isinstance(a.get(key), str) or not _UUID.match(a[key]) or a[key] == NIL:
            raise Stop(f"approval {key} must be a canonical lowercase non-nil UUID")
    if a.get("location") != LOCATION or a.get("resourceGroup") != RESOURCE_GROUP:
        raise Stop("approval location or resource group is not the approved East US window group")
    prefix = _rg_prefix(a["subscriptionId"])
    if a.get("appResourceId") != prefix + f"Microsoft.App/containerApps/{APP_NAME}":
        raise Stop("approval appResourceId is not the full target ID in the approved subscription and rg")
    if a.get("managedEnvironmentId") != prefix + f"Microsoft.App/managedEnvironments/{ENVIRONMENT_NAME}":
        raise Stop("approval managedEnvironmentId is not the existing environment in the approved rg")
    identity = a.get("pullIdentityId")
    id_prefix = prefix + "Microsoft.ManagedIdentity/userAssignedIdentities/"
    if not isinstance(identity, str) or not identity.startswith(id_prefix) or \
            not _IDENTITY.match(identity[len(id_prefix):]):
        raise Stop("approval pullIdentityId is not a full user-assigned identity ID in the approved rg")
    if not isinstance(a.get("registryServer"), str) or not _HOST.match(a["registryServer"]):
        raise Stop("approval registryServer must be a lowercase host name")
    if a.get("repository") != REPOSITORY:
        raise Stop(f"approval repository must be {REPOSITORY}")
    digest = a.get("imageDigest")
    if not isinstance(digest, str) or not digest.startswith("sha256:") or not _HEX64.match(digest[7:]):
        raise Stop("approval imageDigest must be sha256:<64 lowercase hex>")
    ip = a.get("ownerIngressIp")
    try:
        parsed = ipaddress.IPv4Address(ip) if isinstance(ip, str) else None
    except ValueError:
        parsed = None
    if parsed is None or str(parsed) != ip or parsed.is_unspecified or parsed.is_multicast or parsed.is_loopback:
        raise Stop("approval ownerIngressIp must be one canonical unicast IPv4 address (the /32 is implied)")
    if not isinstance(a.get("runId"), str) or not _RUN.match(a["runId"]):
        raise Stop("approval runId must be 12 lowercase hex characters")
    _utc(a.get("windowEndUtc"), "approval windowEndUtc")
    if not isinstance(a.get("deploymentName"), str) or not _DEPLOYMENT.match(a["deploymentName"]):
        raise Stop("approval deploymentName missing or not a valid ARM deployment name")
    if not isinstance(a.get("templateSha256"), str) or not _HEX64.match(a["templateSha256"]):
        raise Stop("approval templateSha256 must be 64 lowercase hex")
    domain = a.get("environmentDefaultDomain")
    if not isinstance(domain, str) or not _HOST.match(domain):
        raise Stop("approval environmentDefaultDomain must be the environment's lowercase default domain")
    if _origin(a) != PINNED_ORIGIN:
        raise Stop("approved origin differs from the origin pinned in the frontend, gateway and redirect plan")
    for key in ("approvedBy", "sources"):
        if not isinstance(a.get(key), str) or not a[key].strip():
            raise Stop(f"approval {key} missing")
    return a


def _origin(a):
    """The HTTPS origin of the approved target: app name on the approved environment's default domain."""
    return f"https://{APP_NAME}.{a['environmentDefaultDomain']}"


def _image(a):
    return f"{a['registryServer']}/{a['repository']}@{a['imageDigest']}"


def _identity_name(a):
    return a["pullIdentityId"].rsplit("/", 1)[1]


def approved_parameters(a):
    """The exact parameter values the approval implies (template parameter names)."""
    return {"runId": a["runId"], "windowEndUtc": a["windowEndUtc"], "registryServer": a["registryServer"],
            "gatewayImage": _image(a), "ownerEntraObjectId": a["ownerEntraObjectId"],
            "ownerProjectId": a["ownerProjectId"], "ownerIngressIp": a["ownerIngressIp"],
            "pullIdentityName": _identity_name(a)}


def check_approval(approval):
    a = _approval(approval)
    return {"$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#",
            "contentVersion": "1.0.0.0",
            "parameters": {k: {"value": v} for k, v in approved_parameters(a).items()}}


def _check_params(a, params):
    """The parameters file must say exactly what the approval says, nothing more."""
    params = _obj(params, "parameters file")
    block = _obj(params.get("parameters"), "parameters block")
    values = {}
    for key, entry in block.items():
        if not isinstance(entry, dict) or set(entry) != {"value"}:
            raise Stop(f"parameter {key} must be a plain value (no references)")
        values[key] = entry["value"]
    if values != approved_parameters(a):
        raise Stop("parameters file differs from the approval")


def _check_deployed_params(a, params):
    """ARM's read-back of the deployment's parameters; it may also list the defaulted location."""
    block = _obj(params, "deployment parameters")
    values = {}
    for key, entry in block.items():
        values[key] = _obj(entry, f"deployment parameter {key}").get("value")
    location = values.pop("location", LOCATION)
    if _location(location) != LOCATION or values != approved_parameters(a):
        raise Stop("deployment parameters differ from the approval")


def _check_account(a, account):
    account = _obj(account, "account context")
    if account.get("tenantId") != a["tenantId"] or account.get("id") != a["subscriptionId"]:
        raise Stop("account context is not the approved tenant and subscription")
    if account.get("state") not in (None, "Enabled"):
        raise Stop("approved subscription is not enabled")


def _rows(a, listing, allow_empty=False):
    if not isinstance(listing, list) or not all(isinstance(r, dict) for r in listing):
        raise Stop("resource listing malformed")
    prefix = _rg_prefix(a["subscriptionId"]).lower()
    if (not listing and not allow_empty) or \
            any(not str(r.get("id", "")).lower().startswith(prefix) for r in listing):
        raise Stop("listing is empty or not from the approved subscription and resource group")
    return listing


def _absent(a, rows, show_error):
    for row in rows:
        if _same_id(row.get("id"), a["appResourceId"]) or str(row.get("name", "")).lower() == APP_NAME:
            raise Stop("the target is listed; it already exists")
    if not isinstance(show_error, str) or "ResourceNotFound" not in show_error:
        raise Stop("show of the target did not report ResourceNotFound")


# ---------------------------------------------------------------- payload

def _one(value, what):
    if not isinstance(value, list) or len(value) != 1 or not isinstance(value[0], dict):
        raise Stop(f"{what} must have exactly one entry")
    return value[0]


def _payload(a, res, where, readback=False):
    """Every essential field of the app, as previewed (what-if 'after') or read back (show)."""
    res = _obj(res, f"{where} payload")
    if not _same_id(res.get("id"), a["appResourceId"]) or res.get("name") != APP_NAME:
        raise Stop(f"{where}: resource ID or name is not the approved target")
    if str(res.get("type", "")).lower() != APP_TYPE:
        raise Stop(f"{where}: not a Container App")
    if _location(res.get("location")) != LOCATION:
        raise Stop(f"{where}: location is not East US")
    tags = _obj(res.get("tags"), f"{where} tags")
    if tags.get("gatewayRun") != a["runId"] or tags.get("windowEndUtc") != a["windowEndUtc"] or \
            tags.get("purpose") != PURPOSE or tags.get("release") != "v4.3":
        raise Stop(f"{where}: ownership tags do not match the approval")
    identity = _obj(res.get("identity"), f"{where} identity")
    assigned = _obj(identity.get("userAssignedIdentities"), f"{where} assigned identities")
    if identity.get("type") != "UserAssigned" or len(assigned) != 1 or \
            not _same_id(next(iter(assigned)), a["pullIdentityId"]):
        raise Stop(f"{where}: identity is not exactly the approved pull identity")
    props = _obj(res.get("properties"), f"{where} properties")
    if not _same_id(props.get("environmentId"), a["managedEnvironmentId"]) or \
            ("managedEnvironmentId" in props and not _same_id(props["managedEnvironmentId"],
                                                              a["managedEnvironmentId"])):
        raise Stop(f"{where}: environment is not the approved managed environment")
    config = _obj(props.get("configuration"), f"{where} configuration")
    if config.get("activeRevisionsMode") != "Single":
        raise Stop(f"{where}: activeRevisionsMode is not Single")
    if config.get("secrets"):
        raise Stop(f"{where}: secrets present")
    setting = _one(config.get("identitySettings"), f"{where} identitySettings")
    if not _same_id(setting.get("identity"), a["pullIdentityId"]) or setting.get("lifecycle") != "None":
        raise Stop(f"{where}: pull identity lifecycle is not None for exactly the approved identity")
    registry = _one(config.get("registries"), f"{where} registries")
    if registry.get("server") != a["registryServer"] or not _same_id(registry.get("identity"), a["pullIdentityId"]):
        raise Stop(f"{where}: registry is not the approved server and pull identity")
    ingress = _obj(config.get("ingress"), f"{where} ingress")
    if ingress.get("additionalPortMappings") or ingress.get("exposedPort") not in (None, 0):
        raise Stop(f"{where}: ingress exposes extra ports")
    if ingress.get("external") is not True or ingress.get("allowInsecure") is not False or \
            ingress.get("targetPort") != 8080 or str(ingress.get("transport", "")).lower() != "http" or \
            ingress.get("corsPolicy"):
        raise Stop(f"{where}: ingress is not external HTTPS-only on 8080 without CORS")
    # The ingress host is computed by Azure: absent from a preview, required on a read-back.
    if (readback or "fqdn" in ingress) and ingress.get("fqdn") != urlsplit(_origin(a)).hostname:
        raise Stop(f"{where}: ingress host is missing or is not the approved origin's host")
    rule = _one(ingress.get("ipSecurityRestrictions"), f"{where} ingress allow rules")
    if rule.get("action") != "Allow" or rule.get("ipAddressRange") != a["ownerIngressIp"] + "/32":
        raise Stop(f"{where}: ingress is not a single Allow rule for the approved owner /32")
    template = _obj(props.get("template"), f"{where} template")
    if template.get("initContainers") or template.get("volumes"):
        raise Stop(f"{where}: init containers or volumes present")
    container = _one(template.get("containers"), f"{where} containers")
    if container.get("image") != _image(a):
        raise Stop(f"{where}: image is not the approved registry/repository@digest")
    for key in ("command", "args"):
        if container.get(key) not in _EMPTY:
            raise Stop(f"{where}: container {key} overrides the image's startup")
    env = container.get("env")
    if not isinstance(env, list) or not all(isinstance(e, dict) for e in env):
        raise Stop(f"{where}: container env malformed")
    if any("secretRef" in e and e["secretRef"] for e in env) or \
            sorted(e.get("name") for e in env) != sorted(ENV_NAMES):
        raise Stop(f"{where}: container settings are not exactly owner, project and expiry")
    values = {e["name"]: e.get("value") for e in env}
    if values["STUDIO_OWNER_ENTRA_OBJECT_ID"] != a["ownerEntraObjectId"] or \
            values["STUDIO_OWNER_PROJECT_ID"] != a["ownerProjectId"]:
        raise Stop(f"{where}: owner or project setting differs from the approval")
    if values["STUDIO_ENTRY_EXPIRES_UTC"] != a["windowEndUtc"]:
        raise Stop(f"{where}: window-end setting differs from the approval")
    scale = _obj(template.get("scale"), f"{where} scale")
    if scale.get("maxReplicas") != 1 or scale.get("minReplicas") not in (0, None):
        raise Stop(f"{where}: scale is not 0-1")


# ---------------------------------------------------------------- modes

def preflight(approval, approval_sha, template_sha, params, account, listing, show_error, whatif, now=None):
    a = _approval(approval)
    now = now or datetime.now(timezone.utc)
    if template_sha != a["templateSha256"]:
        raise Stop("template file is not the approved template")
    _check_params(a, params)
    _check_account(a, account)
    end = _utc(a["windowEndUtc"], "windowEndUtc")
    if end < now + timedelta(minutes=MIN_LEAD_MINUTES) or end > now + timedelta(hours=MAX_WINDOW_HOURS):
        raise Stop(f"windowEndUtc must be {MIN_LEAD_MINUTES} min to {MAX_WINDOW_HOURS} h from now")
    _absent(a, _rows(a, listing), show_error)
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
    # The approved ID decides; the subscription the preview reports is not trusted on its own.
    if not _same_id(create.get("resourceId"), a["appResourceId"]):
        raise Stop("the Create is not the approved target")
    _payload(a, create.get("after"), "what-if Create")
    record = {
        "schema": RECORD_SCHEMA,
        "approvalSha256": approval_sha,
        "tenantId": a["tenantId"],
        "subscriptionId": a["subscriptionId"],
        "resourceId": a["appResourceId"],
        "deploymentName": a["deploymentName"],
        "runId": a["runId"],
        "image": _image(a),
        "windowEndUtc": a["windowEndUtc"],
        "templateSha256": template_sha,
        "parametersSha256": _digest(params),
        "recordedAtUtc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "closer": CLOSER,
        "whatIfCreateSha256": _digest(create),
        "listBeforeSha256": _digest(listing),
    }
    record["recordSha256"] = _digest(record)
    return record


def _record(record, approval_sha):
    record = _obj(record, "ownership record")
    if record.get("schema") != RECORD_SCHEMA:
        raise Stop("not an ownership record")
    if record.get("recordSha256") != _digest({k: v for k, v in record.items() if k != "recordSha256"}):
        raise Stop("ownership record has been altered")
    if record.get("approvalSha256") != approval_sha:
        raise Stop("ownership record was made under a different approval")
    return record


def _owned(a, record, show):
    _payload(a, show, "app read-back", readback=True)
    created = _azure_time(_obj(show.get("systemData"), "systemData").get("createdAt"))
    if created < _utc(record["recordedAtUtc"], "recordedAtUtc") - timedelta(minutes=1):
        raise Stop("app was created before this run's preflight; it is not this run's app")
    return created


def _acceptance_binding(approval_sha, record, deployment, operations, show):
    return {"schema": OK_ACCEPTANCE_SCHEMA,
            "approvalSha256": approval_sha, "recordSha256": record["recordSha256"],
            "deploymentSha256": _digest(deployment), "operationsSha256": _digest(operations),
            "showSha256": _digest(show), "statusCode": "OK"}


def _accepted_ok(acceptance, binding):
    acceptance = _obj(acceptance, "owner acceptance")
    if set(acceptance) != set(binding) | {"soleWriter", "continuousExclusivity", "ownerDecisionRef"} or \
            any(acceptance[key] != value for key, value in binding.items()):
        raise Stop("owner acceptance does not bind these exact 200 captures and approval")
    _writer(acceptance.get("soleWriter"), "creation")
    if acceptance["continuousExclusivity"] is not True:
        raise Stop("owner acceptance must attest continuous sole-writer coordination")
    if not isinstance(acceptance["ownerDecisionRef"], str) or not acceptance["ownerDecisionRef"].strip():
        raise Stop("owner acceptance requires its separate decision reference")
    return _digest(acceptance)


def verify_created(approval, approval_sha, record, template_sha, params, account, deployment, operations, show,
                   *, accepted_ok=None):
    a = _approval(approval)
    record = _record(record, approval_sha)
    if template_sha != record["templateSha256"] or _digest(params) != record["parametersSha256"]:
        raise Stop("template or parameters file changed since preflight")
    _check_params(a, params)
    _check_account(a, account)
    deployment = _obj(deployment, "deployment read-back")
    expected_id = _rg_prefix(a["subscriptionId"]) + f"Microsoft.Resources/deployments/{a['deploymentName']}"
    if deployment.get("name") != a["deploymentName"] or not _same_id(deployment.get("id"), expected_id):
        raise Stop("deployment read-back is not the approved deployment in the approved subscription and rg")
    props = _obj(deployment.get("properties"), "deployment properties")
    if props.get("provisioningState") != "Succeeded":
        raise Stop("deployment did not succeed")
    if props.get("mode") != "Incremental":
        raise Stop("deployment mode is not Incremental")
    resources = props.get("outputResources")
    if not isinstance(resources, list) or len(resources) != 1 or \
            not _same_id(_obj(resources[0], "output resource").get("id"), a["appResourceId"]):
        raise Stop("deployment wrote resources other than exactly the approved app")
    _check_deployed_params(a, props.get("parameters"))
    outputs = _obj(props.get("outputs"), "deployment outputs")
    if _obj(outputs.get("appInPlan"), "appInPlan output").get("value") is not True or \
            not _same_id(_obj(outputs.get("appResourceId"), "appResourceId output").get("value"),
                         a["appResourceId"]):
        raise Stop("deployment outputs do not name the approved target")
    if _obj(outputs.get("studioOrigin"), "studioOrigin output").get("value") != _origin(a):
        raise Stop("deployment studioOrigin is missing or differs from the approved origin")
    finished = _azure_time(props.get("timestamp"), "deployment timestamp")
    started = finished - _duration(props.get("duration"))
    if not isinstance(operations, list):
        raise Stop("operations read-back malformed")
    ours = []
    environment_reads = 0
    for op in operations:
        op_props = _obj(_obj(op, "operation").get("properties"), "operation properties")
        target = op_props.get("targetResource")
        if target is None and op_props.get("provisioningOperation") == "EvaluateDeploymentOutput" and \
                op_props.get("provisioningState") in (None, "Succeeded"):
            continue
        if not isinstance(target, dict):
            raise Stop("deployment operated on a resource other than the approved app")
        if _same_id(target.get("id"), a["managedEnvironmentId"]) and \
                op_props.get("provisioningOperation") == "Read" and \
                op_props.get("provisioningState") == "Succeeded" and op_props.get("statusCode") == "OK":
            environment_reads += 1
            if environment_reads > 1:
                raise Stop("deployment showed more than one approved environment read")
            continue
        if not _same_id(target.get("id"), a["appResourceId"]):
            raise Stop("deployment operated on a resource other than the approved app")
        ours.append(op_props)
    # ARM reports provisioningOperation "Create" for every PUT. OK (200) was
    # observed even when Azure had just created this app, but cannot prove that.
    if len(ours) != 1 or ours[0].get("provisioningOperation") != "Create" or \
            ours[0].get("provisioningState") != "Succeeded":
        raise Stop("deployment operations do not show exactly one successful Create of the app")
    code = ours[0].get("statusCode")
    created = _owned(a, record, show)
    if not started - timedelta(seconds=5) <= created <= finished + timedelta(seconds=5):
        raise Stop("app was not created by this deployment (createdAt outside its run)")
    accepted_sha = None
    if code == "OK" and accepted_ok is not None:
        if not started <= created <= finished:
            raise Stop("for an accepted 200, createdAt must be strictly within the reported deployment run")
        binding = _acceptance_binding(approval_sha, record, deployment, operations, show)
        accepted_sha = _accepted_ok(accepted_ok, binding)
    elif code != "Created":
        if code == "OK":
            binding = _acceptance_binding(approval_sha, record, deployment, operations, show)
            raise Stop("exactly one successful Create (201) is required; 200 is ambiguous. "
                       f"If the owner separately accepts this instance, bind {json.dumps(binding, sort_keys=True)}")
        raise Stop("deployment operations do not show exactly one successful Create (201) of the app")
    elif accepted_ok is not None:
        raise Stop("owner acceptance is restricted to the observed OK (200) response")
    receipt = {"schema": RECEIPT_SCHEMA, "recordSha256": record["recordSha256"], "approvalSha256": approval_sha,
               "resourceId": a["appResourceId"], "runId": a["runId"], "deploymentName": a["deploymentName"],
               "createdAt": show["systemData"]["createdAt"], "studioOrigin": _origin(a),
               "deploymentStartedUtc": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
               "deploymentFinishedUtc": finished.strftime("%Y-%m-%dT%H:%M:%SZ"),
               "creationEvidence": "owner-accepted-200" if accepted_sha else "arm-created-201",
               "armStatusCode": code, "acceptedOkCanonicalSha256": accepted_sha,
               "approvedEnvironmentReads": environment_reads,
               "note": "Evidence of what happened, not an undo: a creation receipt cannot reverse a write."}
    receipt["receiptSha256"] = _digest(receipt)
    return receipt


def _receipt(receipt, record):
    receipt = _obj(receipt, "creation receipt")
    if receipt.get("schema") != RECEIPT_SCHEMA or \
            receipt.get("receiptSha256") != _digest({k: v for k, v in receipt.items() if k != "receiptSha256"}) or \
            receipt.get("recordSha256") != record["recordSha256"]:
        raise Stop("creation receipt is not this run's")
    return receipt


def _writer(name, what):
    if not isinstance(name, str) or not name.strip():
        raise Stop(f"a named sole writer is required for {what}")
    return name.strip()


def check_origin(approval, approval_sha, record, receipt, add_plan, add_plan_sha, account, show):
    """Before the redirect write and again before the signed-in read: four views of one origin must agree."""
    a = _approval(approval)
    record = _record(record, approval_sha)
    receipt = _receipt(receipt, record)
    _check_account(a, account)
    origin = _origin(a)
    if receipt.get("studioOrigin") != origin:
        raise Stop("receipt's deployment studioOrigin differs from the approved origin")
    _owned(a, record, show)   # includes ingress fqdn == approved host
    if show["systemData"]["createdAt"] != receipt["createdAt"]:
        raise Stop("app's creation time differs from the receipt; it was replaced")
    plan = _obj(add_plan, "redirect add plan")
    result = plan.get("result")
    if plan.get("mode") != "plan-add" or plan.get("added") != [origin] or not isinstance(result, list) or \
            result.count(origin) != 1 or plan.get("patchBody") != {"spa": {"redirectUris": result}}:
        raise Stop("the planned Entra redirect is not exactly the approved origin")
    return {"originAgrees": True, "origin": origin, "approvedFrom": "approval environmentDefaultDomain",
            "deploymentStudioOrigin": receipt["studioOrigin"], "ingressFqdn": show["properties"]["configuration"]
            ["ingress"]["fqdn"], "plannedRedirect": origin, "addPlanSha256": add_plan_sha}


def predelete(approval, approval_sha, record, receipt, account, show, writer, now=None):
    a = _approval(approval)
    record = _record(record, approval_sha)
    writer = _writer(writer, "deletion")
    _check_account(a, account)
    receipt = _receipt(receipt, record)
    _owned(a, record, show)
    if show["systemData"]["createdAt"] != receipt["createdAt"]:
        raise Stop("app's creation time differs from the receipt; it was replaced")
    now = now or datetime.now(timezone.utc)
    check = {"schema": DELETION_SCHEMA, "owned": True, "recordSha256": record["recordSha256"],
             "resourceId": a["appResourceId"], "subscriptionId": a["subscriptionId"], "runId": a["runId"],
             "createdAt": receipt["createdAt"], "soleWriter": writer,
             "checkedAtUtc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
             "deleteCommand": (f"az containerapp delete --subscription {a['subscriptionId']} -g {RESOURCE_GROUP} "
                               f"-n {APP_NAME} --yes"),
             "exclusivityProven": False,
             "exclusivity": ("Not a lock. This read shows the app at one moment; the delete is a separate call by "
                             "name. Only the named sole writer, coordinated with every other writer of this app, "
                             "keeps a replacement from appearing in between."),
             "holdIf": DELETE_HOLDS}
    check["checkSha256"] = _digest(check)
    return check


DELETE_HOLDS = [
    "predelete stops for any reason",
    "no named sole writer, or any other human or automated writer of this app not confirmed paused",
    "anything happened to the app since predelete, or more than 5 minutes would pass from checkedAtUtc to the delete",
    "the delete is not approved separately, or would use anything but the exact command in deleteCommand",
    "postdelete stops, or the app or its name reappears afterwards: investigate; never delete again",
]


def postdelete(approval, approval_sha, record, check, listing, show_error, writer):
    a = _approval(approval)
    record = _record(record, approval_sha)
    check = _obj(check, "deletion check")
    if check.get("schema") != DELETION_SCHEMA or \
            check.get("checkSha256") != _digest({k: v for k, v in check.items() if k != "checkSha256"}) or \
            check.get("recordSha256") != record["recordSha256"]:
        raise Stop("deletion check is not this run's")
    if _writer(writer, "deletion") != check.get("soleWriter"):
        raise Stop("postdelete is not run by the sole writer named in the deletion check")
    rows = _rows(a, listing)
    if not isinstance(show_error, str) or "ResourceNotFound" not in show_error:
        raise Stop("show did not report ResourceNotFound")
    for row in rows:
        if _same_id(row.get("id"), a["appResourceId"]) or str(row.get("name", "")).lower() == APP_NAME:
            raise Stop("the app is still listed")
    return {"deleted": True, "resourceId": a["appResourceId"], "runId": record["runId"],
            "soleWriter": check["soleWriter"],
            "provesInstance": False,
            "note": ("Shows only that nothing by this ID or name exists now. It cannot show that the instance "
                     "removed was the one predelete checked.")}


# ---------------------------------------------------------------- CLI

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


def _text(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    mode, args = (argv[0], argv[1:]) if argv else ("", [])
    arity = {"check-approval": 2, "preflight": 8, "verify-created": 10, "verify-created-accepted-ok": 12,
             "check-origin": 10, "predelete": 9, "postdelete": 9}
    try:
        if arity.get(mode) != len(args):
            print(__doc__, file=sys.stderr)
            return 2
        approval = _anchored(args[0], args[1], "approval record")
        if mode == "check-approval":
            result = check_approval(approval)
        elif mode == "preflight":
            result = preflight(approval, args[1], _file_sha256(args[2]), _load(args[3]), _load(args[4]),
                               _load(args[5]), _text(args[6]), _load(args[7]))
        elif mode in ("verify-created", "verify-created-accepted-ok"):
            accepted_ok = (_obj(_anchored(args[10], args[11], "owner acceptance"), "owner acceptance")
                           if mode == "verify-created-accepted-ok" else None)
            result = verify_created(approval, args[1], _anchored(args[2], args[3], "ownership record"),
                                    _file_sha256(args[4]), _load(args[5]), _load(args[6]),
                                    _load(args[7]), _load(args[8]), _load(args[9]), accepted_ok=accepted_ok)
        elif mode == "check-origin":
            result = check_origin(approval, args[1], _anchored(args[2], args[3], "ownership record"),
                                  _anchored(args[4], args[5], "creation receipt"),
                                  _anchored(args[6], args[7], "redirect add plan"), args[7],
                                  _load(args[8]), _load(args[9]))
        elif mode == "predelete":
            result = predelete(approval, args[1], _anchored(args[2], args[3], "ownership record"),
                               _anchored(args[4], args[5], "creation receipt"), _load(args[6]), _load(args[7]),
                               args[8])
        else:
            result = postdelete(approval, args[1], _anchored(args[2], args[3], "ownership record"),
                                _anchored(args[4], args[5], "deletion check"), _load(args[6]), _text(args[7]),
                                args[8])
    except (OSError, ValueError, TypeError, AttributeError, KeyError, ArithmeticError, Stop) as exc:
        print(json.dumps({"stop": str(exc) or type(exc).__name__}), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
