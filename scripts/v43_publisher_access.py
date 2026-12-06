"""Plan and compare A18 registry access offline. Does not grant or revoke access."""
import hashlib
import re
from datetime import timedelta
from uuid import UUID

from v43_restore_gate import RestoreHeld, _object, _time
from v43_window_target import parse_target

_READ = "b93aa761-3e63-49ed-ac28-beffa264f7ac"
_WRITE = "2a1e307c-b015-4ebd-883e-5b7698a07328"
_PREFIX = "Microsoft.ContainerRegistry/registries/repositories"
_PURPOSES = ("api", "worker", "publisher")
_PROPERTIES = {
    "roleAssignmentMode": "AbacRepositoryPermissions",
    "publicNetworkAccess": "Disabled",
    "adminUserEnabled": False,
    "anonymousPullEnabled": False,
    "networkRuleBypassOptions": "None",
    "dataEndpointEnabled": True,
    "armAudienceStatus": "enabled",
}


def _id(value):
    try:
        if type(value) is str and str(UUID(value)) == value and UUID(value).int != 0:
            return value
    except ValueError:
        pass
    raise RestoreHeld("principal and assignment IDs must be canonical nonzero UUIDs")


def _condition(repos, *, writer):
    actions = ("content/read", "metadata/read", "content/write", "metadata/write") if writer else (
        "content/read", "metadata/read")
    outside_actions = " AND ".join(f"!(ActionMatches{{'{_PREFIX}/{action}'}})" for action in actions)
    inside_scope = " OR ".join(
        f"@Request[{_PREFIX}:name] StringEqualsIgnoreCase '{repo}'" for repo in repos)
    return f"(({outside_actions}) OR ({inside_scope}))"


def plan_publisher_access(target_raw, plan_raw):
    target = parse_target(target_raw)
    plan = _object(plan_raw)
    if set(plan) != {"targetSha256", "runId", "sourceRegistry", "destinationRegistry", "access"}:
        raise RestoreHeld("unexpected or missing publisher plan fields")
    if plan["targetSha256"] != hashlib.sha256(target_raw).hexdigest():
        raise RestoreHeld("publisher is not bound to the selected target")
    run = plan["runId"]
    if type(run) is not str or not re.fullmatch(r"[0-9a-f]{12}", run, re.ASCII):
        raise RestoreHeld("invalid run ID")
    source, dest = plan["sourceRegistry"], plan["destinationRegistry"]
    if (any(type(s) is not str or not re.fullmatch(r"[a-z0-9]{5,50}", s, re.ASCII) for s in (source, dest)) or
            source == dest):
        raise RestoreHeld("expected two distinct registry names")
    roles = plan["access"]
    if type(roles) is not dict or set(roles) != set(_PURPOSES):
        raise RestoreHeld("expected three distinct role purposes")
    scope = (f"/subscriptions/{target['subscriptionId']}/resourceGroups/{target['windowResourceGroup']}"
             f"/providers/Microsoft.ContainerRegistry/registries/{dest}")
    role_prefix = f"/subscriptions/{target['subscriptionId']}/providers/Microsoft.Authorization/roleDefinitions/"
    names = {purpose: f"v43/{run}/{purpose}" for purpose in _PURPOSES}
    grants = []
    for purpose in _PURPOSES:
        item = roles[purpose]
        if type(item) is not dict or set(item) != {"principalId", "assignmentId"}:
            raise RestoreHeld("expected only a pinned principal and assignment ID")
        aid, pid = _id(item["assignmentId"]), _id(item["principalId"])
        writer = purpose == "publisher"
        repositories = (names["api"], names["worker"]) if writer else (names[purpose],)
        key = "publisherAcrWrite" if writer else f"{purpose}AcrPull"
        grants.append({"id": f"{scope}/providers/Microsoft.Authorization/roleAssignments/{aid}",
                       "scope": scope, "principalId": pid,
                       "roleDefinitionId": role_prefix + (_WRITE if writer else _READ),
                       "conditionVersion": "2.0", "condition": _condition(repositories, writer=writer),
                       "description": f"R4 A18 run {run} {key}"})
    if any(len({g[k] for g in grants}) != len(grants) for k in ("id", "principalId")):
        raise RestoreHeld("the publisher, API and worker cannot share a principal or assignment")
    return {"status": "offline_publisher_access_plan", "registryId": scope,
            "requiredRegistryProperties": dict(_PROPERTIES), "expectedAssignments": grants,
            "stagingRepositories": names, "writesAuthorized": False}


def verify_publisher_access(target_raw, plan_raw, capture_raw):
    """Accept only a trusted and complete destination/ancestor grant capture.

    The capture adapter must enumerate all effective ACR access for the three
    identities (including inheritance/group effects). This check does not
    attest Azure captures or substitute for actual authorized/denied pulls.
    """
    expected = plan_publisher_access(target_raw, plan_raw)
    captured = _object(capture_raw)
    if (captured.get("planSha256") != hashlib.sha256(plan_raw).hexdigest() or
            captured.get("registryId") != expected["registryId"] or
            captured.get("effectiveRegistryGrantsComplete") is not True):
        raise RestoreHeld("destination or effective grant inventory was not proven")
    props = captured.get("registryProperties")
    if type(props) is not dict or any(type(props.get(k)) is not type(v) or props[k] != v
                                      for k, v in _PROPERTIES.items()):
        raise RestoreHeld("destination registry settings do not match the private plan")
    rows = captured.get("effectiveRegistryGrants")
    grants = expected["expectedAssignments"]
    if (type(rows) is not list or len(rows) != len(grants) or
            any(sum(row == grant for row in rows) != 1 for grant in grants)):
        raise RestoreHeld("effective registry grants include missing, broad or unrelated access")
    return {"status": "publisher_access_evidence_matched_offline", "writesAuthorized": False,
            "evidenceSha256": hashlib.sha256(capture_raw).hexdigest()}


def verify_registry_grant_closeout(target_raw, plan_raw, capture_raw, *, now):
    """Match fresh ownership and per-ID 404 responses from a trusted collector.

    This reducer does not remove anything. It covers only the publisher/API/
    worker ACR grant subset, not all A18 roles or staging registry tokens.
    """
    expected = plan_publisher_access(target_raw, plan_raw)["expectedAssignments"]
    report = _object(capture_raw)
    rows = report.get("closures")
    if (report.get("planSha256") != hashlib.sha256(plan_raw).hexdigest() or
            now.utcoffset() != timedelta(0) or type(rows) is not list or len(rows) != len(expected)):
        raise RestoreHeld("registry grant closeout is missing or from another window")
    for grant in expected:
        matches = [row for row in rows if type(row) is dict and row.get("id") == grant["id"]]
        if len(matches) != 1:
            raise RestoreHeld("each exact registry assignment needs one closure")
        row = matches[0]
        if (row.get("ownership") != grant or row.get("ownershipStatus") != 200 or
                row.get("finalStatus") != 404 or row.get("finalCode") != "RoleAssignmentNotFound"):
            raise RestoreHeld("fresh exact ownership and role-assignment 404 are both required")
        owned, sent, seen = (_time(row.get(key)) for key in
                             ("ownershipAtUtc", "removalDispatchedAtUtc", "finalObservedAtUtc"))
        freshness = timedelta(seconds=60)
        if not owned < sent < seen <= now or sent - owned > freshness or now - seen > freshness:
            raise RestoreHeld("registry grant closeout is out of sequence or stale")
    return {"status": "registry_grant_subset_closed_offline", "writesAuthorized": False,
            "reopenAuthorized": False, "evidenceSha256": hashlib.sha256(capture_raw).hexdigest()}
