"""R4 A18 (rebuild, D44): plan and check the private-network window by exact resource ID.

Offline only. Reads JSON that owner scripts produce with read-only `az` commands;
makes no Azure call and deletes nothing. Every check either prints a JSON PASS
document (exit 0) or a JSON REFUSED document (exit 1). A refusal means HOLD.

Answers ChatGPT re-review R4-01 (High), R4-07, R4-10 and Q3 (role lifecycle):
- every create is listed by exact ID, children included, BEFORE any mutation;
- the window lives in its own new resource group (D44), so no shared or
  pre-existing resource can be adopted, re-tagged or deleted by teardown;
- the few window objects outside that group (role assignments, the synthetic
  queue, the environment's platform group, private endpoint connections on
  the targets) are planned and checked by exact ID too;
- protected IDs, the evidence container among them, are explicit and checked
  present before and after.

Subcommands (all files are JSON):
  plan SUBSCRIPTION_ID WINDOW_END_UTC [ROLLBACK.json]       -> PLAN.json on stdout
      Fresh GUIDs for the eight role assignments. Write PLAN.json to the window
      evidence folder before anything else; every later step reads it.
  preflight PLAN GROUPS.json PRE_SHARED.json PRE_ROLES.json
      GROUPS:     `az group list` (window and platform groups must be absent).
      PRE_SHARED: ARM objects that exist now in rg-textvideo-dev, including the
                  data children (containers, tables, queues) listed with
                  `az storage container-rm list`, `az resource show --ids` etc.
      PRE_ROLES:  `az role assignment list --scope <each planned scope>` results.
  check-whatif PLAN NETWORK_WHATIF.json ROLES_WHATIF.json
      `az deployment group what-if ... -o json` for private-network.bicep (window
      group) and roles-private.bicep (rg-textvideo-dev).
  verify-post PLAN STAGE POST_WINDOW.json LINKS.json ZONE_GROUPS.json ROLES.json
              PE_CONNECTIONS.json NETWORK_OUTPUTS.json
      STAGE is `network` (before the apps) or `full` (after the two A25 apps).
      POST_WINDOW: `az resource list -g rg-textvideo-r4-window` (it may list the
                   zone links; zone groups and subnets never appear there).
      ROLES:       one GET per planned assignment ID (`az rest --method get --url
                   https://management.azure.com<id>?api-version=2022-04-01`), not a
                   scope listing, which also returns unrelated existing grants.
      PE_CONNECTIONS: {"<target id>": [connections...]} for storage, vault and
                   registry (`az network private-endpoint-connection list --id <target>`).
  verify-effective PLAN NETWORK_OUTPUTS.json EFFECTIVE_API.json EFFECTIVE_WORKER.json
      `az role assignment list --assignee <principal> --all --include-inherited
      --include-groups -o json` for each window identity.
  teardown-ready PLAN WINDOW_NOW.json
      `az resource list -g rg-textvideo-r4-window` just before teardown.
      Prints the exact, ordered teardown sequence.
  verify-gone PLAN GROUPS.json ROLE_READBACK.json QUEUE_READBACK.json
              PE_CONNECTIONS.json PROTECTED_NOW.json
      ROLE_READBACK / QUEUE_READBACK: {"<id>": {"httpStatus": 404, "errorCode": "..."}}
      from an exact-ID GET each.

Every PASS document carries `planSha256`, the sha256 of the PLAN file as read.
The runner records it at step 0 and refuses any later PASS whose value differs,
so a plan edited consistently after step 0 is still caught.
"""
import hashlib
import json
import re
import sys
import uuid

RELEASE_TAG = "r4-a18"
SHARED_GROUP = "rg-textvideo-dev"
WINDOW_GROUP = "rg-textvideo-r4-window"
PLATFORM_GROUP = "rg-textvideo-r4-window-infra"
STORAGE = "sttextvideo1794671698"
VAULT = "kv-textvideo-1794671698"
REGISTRY = "acrtextvideo1794671698"
LOG_ANALYTICS = "log-textvideo-dev"
VNET = "vnet-textvideo-r4-window"
ENDPOINT_GROUPS = ("blob", "table", "queue", "vault", "registry")
ZONES = {"blob": "privatelink.blob.core.windows.net",
         "table": "privatelink.table.core.windows.net",
         "queue": "privatelink.queue.core.windows.net",
         "vault": "privatelink.vaultcore.azure.net",
         "registry": "privatelink.azurecr.io"}
APPS = ("Microsoft.App/containerApps/ca-textvideo-api-priv",
        "Microsoft.App/jobs/caj-textvideo-synthetic-priv")

# Built-in role definition GUIDs (roles-private.bicep).
BLOB_CONTRIBUTOR = "ba92f5b4-2d11-453d-a403-e96b0029c9fe"
BLOB_READER = "2a2b9908-6ea1-4ae2-8e65-a410df84e7d1"
TABLE_CONTRIBUTOR = "0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3"
QUEUE_SENDER = "c6a89b2d-59bc-44d0-9896-0f6e12d7b80a"
QUEUE_CONTRIBUTOR = "974c5e8b-45b9-4653-ba55-5f855dd0fb88"
ACR_PULL = "7f951dda-4ed3-4680-a7ca-43fe172d538d"
# key -> (who, role definition, scope key)
ASSIGNMENTS = {
    "apiTable": ("api", TABLE_CONTRIBUTOR, "table"),
    "apiQueueSend": ("api", QUEUE_SENDER, "queue"),
    "apiBlobRead": ("api", BLOB_READER, "blob"),
    "apiAcrPull": ("api", ACR_PULL, "registry"),
    "workerQueue": ("worker", QUEUE_CONTRIBUTOR, "queue"),
    "workerBlob": ("worker", BLOB_CONTRIBUTOR, "blob"),
    "workerTable": ("worker", TABLE_CONTRIBUTOR, "table"),
    "workerAcrPull": ("worker", ACR_PULL, "registry"),
}
SUBSCRIPTION_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
GUID_RE = SUBSCRIPTION_RE
WINDOW_END_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
DISALLOWED_WHATIF = ("Delete", "Modify", "Deploy", "Unsupported", "NoChange", "NoEffect")


class Refused(Exception):
    pass


def _k(resource_id):
    return resource_id.rstrip("/").lower()


def _group_id(sub, group):
    return f"/subscriptions/{sub}/resourceGroups/{group}"


def _rid(sub, group, provider_path):
    return f"{_group_id(sub, group)}/providers/{provider_path}"


def protected_ids(sub):
    storage = _rid(sub, SHARED_GROUP, f"Microsoft.Storage/storageAccounts/{STORAGE}")
    return {
        "sharedGroup": _group_id(sub, SHARED_GROUP),
        "storage": storage,
        "videosContainer": f"{storage}/blobServices/default/containers/videos",
        "pilotContainer": f"{storage}/blobServices/default/containers/oneclip-pilot",
        # Explicit evidence protection (R4-01 fix list, §6).
        "evidenceContainer": f"{storage}/blobServices/default/containers/r3-evidence",
        "jobsTable": f"{storage}/tableServices/default/tables/VideoJobs",
        "legacyQueue": f"{storage}/queueServices/default/queues/textvideo-jobs",
        "vault": _rid(sub, SHARED_GROUP, f"Microsoft.KeyVault/vaults/{VAULT}"),
        "registry": _rid(sub, SHARED_GROUP, f"Microsoft.ContainerRegistry/registries/{REGISTRY}"),
        "logAnalytics": _rid(sub, SHARED_GROUP, f"Microsoft.OperationalInsights/workspaces/{LOG_ANALYTICS}"),
        "oldEnvironment": _rid(sub, SHARED_GROUP, "Microsoft.App/managedEnvironments/cae-textvideo-dev"),
        "oldApi": _rid(sub, SHARED_GROUP, "Microsoft.App/containerApps/ca-textvideo-api-dev"),
        "oldApiIdentity": _rid(sub, SHARED_GROUP,
                               "Microsoft.ManagedIdentity/userAssignedIdentities/id-textvideo-api-dev"),
    }


def build_plan(sub, window_end, rollback=(), assignment_names=None):
    if not SUBSCRIPTION_RE.match(sub or ""):
        raise Refused("Subscription ID must be a lower-case GUID")
    if not WINDOW_END_RE.match(window_end or ""):
        raise Refused("windowEndUtc must be YYYY-MM-DDTHH:MM:SSZ")
    names = assignment_names or {key: str(uuid.uuid4()) for key in ASSIGNMENTS}
    if set(names) != set(ASSIGNMENTS) or not all(GUID_RE.match(v) for v in names.values()) \
            or len(set(names.values())) != len(ASSIGNMENTS):
        raise Refused("Assignment names must be eight distinct lower-case GUIDs, one per planned grant")
    win = lambda path: _rid(sub, WINDOW_GROUP, path)  # noqa: E731
    prot = protected_ids(sub)
    vnet = win(f"Microsoft.Network/virtualNetworks/{VNET}")
    top = {
        "apiIdentity": win("Microsoft.ManagedIdentity/userAssignedIdentities/id-textvideo-api-win"),
        "workerIdentity": win("Microsoft.ManagedIdentity/userAssignedIdentities/id-textvideo-synthetic-worker"),
        "natIp": win("Microsoft.Network/publicIPAddresses/pip-textvideo-r4-nat"),
        "nat": win("Microsoft.Network/natGateways/ng-textvideo-r4-window"),
        "environmentNsg": win("Microsoft.Network/networkSecurityGroups/nsg-textvideo-r4-cae"),
        "endpointNsg": win("Microsoft.Network/networkSecurityGroups/nsg-textvideo-r4-pe"),
        "vnet": vnet,
        "environment": win("Microsoft.App/managedEnvironments/cae-textvideo-priv"),
    }
    endpoints, nics, zones, links, zone_groups = {}, {}, {}, {}, {}
    for group in ENDPOINT_GROUPS:
        endpoints[group] = win(f"Microsoft.Network/privateEndpoints/pe-textvideo-{group}")
        nics[group] = win(f"Microsoft.Network/networkInterfaces/nic-pe-textvideo-{group}")
        zones[group] = win(f"Microsoft.Network/privateDnsZones/{ZONES[group]}")
        links[group] = f"{zones[group]}/virtualNetworkLinks/link-{VNET}"
        zone_groups[group] = f"{endpoints[group]}/privateDnsZoneGroups/default"
    targets = {"blob": prot["storage"], "table": prot["storage"], "queue": prot["storage"],
               "vault": prot["vault"], "registry": prot["registry"]}
    scopes = {"blob": prot["videosContainer"], "table": prot["jobsTable"],
              "queue": f"{prot['storage']}/queueServices/default/queues/textvideo-synthetic",
              "registry": prot["registry"]}
    grants = {}
    for key, (who, role, scope_key) in ASSIGNMENTS.items():
        grants[key] = {"id": f"{scopes[scope_key]}/providers/Microsoft.Authorization/roleAssignments/{names[key]}",
                       "who": who, "roleDefinition": role, "scope": scopes[scope_key]}
    rollback = [_check_id(x, "rollback target") for x in rollback]
    if any(_k(x).startswith(_k(_group_id(sub, WINDOW_GROUP)) + "/") for x in rollback):
        raise Refused("A rollback target cannot live in the window group")
    whatif_network = sorted(list(top.values()) + list(endpoints.values()) + list(zones.values())
                            + list(links.values()) + list(zone_groups.values()))
    post_network = sorted(list(top.values()) + list(endpoints.values()) + list(nics.values())
                          + list(zones.values()))
    plan = {
        "planVersion": 2,
        "subscriptionId": sub,
        "windowEndUtc": window_end,
        "windowGroup": _group_id(sub, WINDOW_GROUP),
        "platformGroup": _group_id(sub, PLATFORM_GROUP),
        # Azure may create this when the first VNet in the region appears. Not
        # the window's to delete: preflight records whether it pre-existed and
        # verify-gone reports it if the window caused it (decision Q-E).
        "networkWatcher": _rid(sub, "NetworkWatcherRG", "Microsoft.Network/networkWatchers/NetworkWatcher_eastus"),
        "vnetId": vnet,
        "assignmentNames": names,
        "endpoints": endpoints,
        "endpointTargets": targets,
        "zones": zones,
        "links": links,
        "zoneGroups": zone_groups,
        "whatIfNetworkCreates": whatif_network,
        "postApplyWindow": {"network": post_network,
                            "full": sorted(post_network + [win(a) for a in APPS])},
        "outsideCreates": {"syntheticQueue": scopes["queue"], "grants": grants},
        "protected": prot,
        "rollbackTargets": sorted(rollback),
        "teardownOrder": [
            "1 ALWAYS: restore public access on storage, vault and registry from the step-0 snapshot; read back",
            "2 ALWAYS: re-open the old API ingress and job triggers from their records, restore the old"
            " VITE_VIDEO_API_ORIGIN, close the window API ingress and set the window worker to manual; drain",
            "3 teardown-ready gates every deletion below: the window group holds only planned IDs"
            " (else HOLD and delete nothing; steps 1-2 have already run)",
            "4 delete the eight planned role assignments by exact ID; each reads back 404 RoleAssignmentNotFound",
            "5 delete the synthetic queue by exact ID after it reads back empty; read back 404",
            "6 delete the window group rg-textvideo-r4-window; read back absent",
            "7 confirm the platform group rg-textvideo-r4-window-infra is absent",
            "8 confirm no private endpoint connection on storage, vault or registry references the window group",
            "9 return ACR to the snapshot SKU (endpoint gone first); read back",
            "10 verify-gone, then evidence check 3 (full download, bytes and sha256)",
        ],
    }
    _disjoint(plan)
    return plan


def _check_id(value, what):
    if not isinstance(value, str) or not value.startswith("/subscriptions/"):
        raise Refused(f"{what} must be a full resource ID")
    return value


def _all_creates(plan):
    out = list(plan["postApplyWindow"]["full"]) + list(plan["links"].values()) \
        + list(plan["zoneGroups"].values()) + [plan["outsideCreates"]["syntheticQueue"]] \
        + [g["id"] for g in plan["outsideCreates"]["grants"].values()]
    return {_k(x) for x in out}


def _disjoint(plan):
    created = _all_creates(plan)
    keep = {_k(x) for x in list(plan["protected"].values()) + plan["rollbackTargets"]}
    overlap = created & keep
    if overlap:
        raise Refused(f"Planned create overlaps a protected or rollback ID: {sorted(overlap)[0]}")
    window = _k(plan["windowGroup"]) + "/"
    for rid in keep:
        if rid.startswith(window):
            raise Refused(f"Protected ID inside the window group: {rid}")


def _load_plan(plan):
    if plan.get("planVersion") != 2:
        raise Refused("Not a version-2 A18 plan")
    rebuilt = build_plan(plan["subscriptionId"], plan["windowEndUtc"], plan.get("rollbackTargets", []),
                         plan.get("assignmentNames"))
    for key in rebuilt:
        if rebuilt[key] != plan.get(key):
            raise Refused(f"Plan was edited after it was generated: {key}")
    return rebuilt


def _ids_of(items, what):
    if not isinstance(items, list):
        raise Refused(f"{what} must be a JSON list")
    out = []
    for item in items:
        rid = item.get("id") if isinstance(item, dict) else None
        out.append(_k(_check_id(rid, f"{what} entry")))
    return out


# ---------------------------------------------------------------- preflight
def preflight(plan, groups, pre_shared, pre_roles):
    plan = _load_plan(plan)
    present_groups = {_k(x) for x in _ids_of(groups, "group list")}
    for gid in (plan["windowGroup"], plan["platformGroup"]):
        if _k(gid) in present_groups:
            raise Refused(f"Group exists before the window opens: {gid}")
    shared = set(_ids_of(pre_shared, "shared inventory"))
    for name, rid in plan["protected"].items():
        if name == "sharedGroup":
            continue
        if _k(rid) not in shared:
            raise Refused(f"Protected resource not found before the window ({name}): {rid}")
    for rid in plan["rollbackTargets"]:
        if _k(rid) not in shared:
            raise Refused(f"Rollback target not found before the window: {rid}")
    queue = _k(plan["outsideCreates"]["syntheticQueue"])
    if queue in shared:
        raise Refused("The synthetic queue already exists, so this window cannot own or remove it")
    existing_roles = set(_ids_of(pre_roles, "role list"))
    for key, grant in plan["outsideCreates"]["grants"].items():
        if _k(grant["id"]) in existing_roles:
            raise Refused(f"Planned role assignment already exists ({key})")
    return {"result": "PASS", "check": "preflight", "windowEndUtc": plan["windowEndUtc"],
            "networkWatcherGroupPresent": _k(plan["networkWatcher"].split("/providers/")[0]) in present_groups,
            "protectedChecked": len(plan["protected"]) - 1,
            "rollbackTargetsChecked": len(plan["rollbackTargets"])}


# ---------------------------------------------------------------- what-if
def _changes(whatif, what):
    if not isinstance(whatif, dict) or whatif.get("status") not in (None, "Succeeded"):
        raise Refused(f"{what} what-if did not succeed")
    changes = whatif.get("changes")
    if not isinstance(changes, list):
        raise Refused(f"{what} what-if has no change list")
    return [(c.get("changeType"), _k(_check_id(c.get("resourceId"), f"{what} change"))) for c in changes]


def check_whatif(plan, network, roles):
    plan = _load_plan(plan)
    window = _k(plan["windowGroup"]) + "/"
    creates = set()
    for change, rid in _changes(network, "network"):
        if change != "Create":
            # Ignore here means the window group is not empty.
            raise Refused(f"Network what-if: {change} on {rid} (only Create of planned IDs is allowed)")
        if not rid.startswith(window):
            raise Refused(f"Network what-if creates outside the window group: {rid}")
        creates.add(rid)
    expected = {_k(x) for x in plan["whatIfNetworkCreates"]}
    if creates != expected:
        missing, extra = sorted(expected - creates), sorted(creates - expected)
        raise Refused(f"Network what-if differs from the plan: missing {missing[:1]}, unplanned {extra[:1]}")
    outside = {_k(plan["outsideCreates"]["syntheticQueue"])} | \
        {_k(g["id"]) for g in plan["outsideCreates"]["grants"].values()}
    role_creates = set()
    for change, rid in _changes(roles, "roles"):
        if change == "Ignore" and rid not in outside:
            continue  # unrelated existing resources in rg-textvideo-dev, untouched
        if change != "Create":
            raise Refused(f"Roles what-if: {change} on {rid}")
        role_creates.add(rid)
    if role_creates != outside:
        missing, extra = sorted(outside - role_creates), sorted(role_creates - outside)
        raise Refused(f"Roles what-if differs from the plan: missing {missing[:1]}, unplanned {extra[:1]}")
    return {"result": "PASS", "check": "what-if", "networkCreates": len(creates),
            "outsideCreates": len(role_creates)}


# ---------------------------------------------------------------- post-apply
def _value(outputs, name):
    item = outputs.get(name)
    return item["value"] if isinstance(item, dict) and "value" in item else item


def _listing(plan, items, what):
    """`az resource list` output; zone links may or may not be listed (pre-review H1)."""
    seen = {}
    for item in items:
        seen[_k(_check_id(item.get("id"), what))] = item
    link_ids = {_k(x) for x in plan["links"].values()}
    return {rid: item for rid, item in seen.items() if rid not in link_ids}, \
        {rid: item for rid, item in seen.items() if rid in link_ids}


def verify_post(plan, stage, post_window, links, zone_groups, roles, pe_connections, outputs):
    plan = _load_plan(plan)
    if stage not in ("network", "full"):
        raise Refused("Stage must be network or full")
    expected = {_k(x) for x in plan["postApplyWindow"][stage]}
    seen, _listed_links = _listing(plan, post_window, "window resource")
    if set(seen) != expected:
        missing, extra = sorted(expected - set(seen)), sorted(set(seen) - expected)
        raise Refused(f"Window group differs from the plan: missing {missing[:1]}, unplanned {extra[:1]}")
    for rid, item in seen.items():
        if "/networkinterfaces/" in rid:
            continue  # NICs are created by the endpoint, untagged; their exact names are planned
        tags = item.get("tags") or {}
        if tags.get("release") != RELEASE_TAG or tags.get("windowEndUtc") != plan["windowEndUtc"]:
            raise Refused(f"Created resource lacks this window's ownership tags: {rid}")
    # DNS zone links: exact ID, bound to this window's VNet, not auto-registering.
    link_ids = {}
    for link in links:
        rid = _k(_check_id(link.get("id"), "zone link"))
        link_ids[rid] = link
    if set(link_ids) != {_k(x) for x in plan["links"].values()}:
        raise Refused("Zone links differ from the plan")
    for rid, link in link_ids.items():
        vnet = _k(((link.get("virtualNetwork") or {}).get("id")) or "")
        if vnet != _k(plan["vnetId"]) or link.get("registrationEnabled") is not False:
            raise Refused(f"Zone link not bound to this window's VNet only: {rid}")
        tags = link.get("tags") or {}
        if tags.get("release") != RELEASE_TAG or tags.get("windowEndUtc") != plan["windowEndUtc"]:
            raise Refused(f"Zone link lacks this window's ownership tags: {rid}")
    # Zone groups: each endpoint's DNS record lands in its own planned zone.
    groups = {_k(_check_id(g.get("id"), "zone group")): g for g in zone_groups}
    for name, rid in plan["zoneGroups"].items():
        group = groups.get(_k(rid))
        if group is None:
            raise Refused(f"Zone group missing for {name}")
        configs = group.get("privateDnsZoneConfigs") or []
        zone_ids = {_k(c.get("privateDnsZoneId", "")) for c in configs}
        if zone_ids != {_k(plan["zones"][name])}:
            raise Refused(f"Zone group for {name} does not point at its planned zone only")
    if len(groups) != len(plan["zoneGroups"]):
        raise Refused("Unplanned zone group present")
    _verify_grants(plan, roles, outputs)
    _verify_connections(plan, pe_connections, expect_window=True)
    targets = _value(outputs, "privateEndpointTargets") or {}
    for name, target in plan["endpointTargets"].items():
        if _k(targets.get(name, "")) != _k(target):
            raise Refused(f"Endpoint {name} targets something other than the pinned resource (R4-10)")
    if _value(outputs, "windowEndUtc") != plan["windowEndUtc"]:
        raise Refused("Deployment belongs to a different window")
    if _value(outputs, "environmentInfrastructureGroup") != PLATFORM_GROUP:
        raise Refused("Environment platform group is not the planned name")
    return {"result": "PASS", "check": f"post-apply ({stage})", "windowResources": len(seen),
            "links": len(link_ids), "grants": len(plan["outsideCreates"]["grants"])}


def _principals(outputs):
    api, worker = _value(outputs, "apiIdentityPrincipalId"), _value(outputs, "workerIdentityPrincipalId")
    if not api or not worker or api == worker:
        raise Refused("Network outputs lack distinct window identity principal IDs")
    return {"api": api.lower(), "worker": worker.lower()}


def _verify_grants(plan, roles, outputs):
    principals = _principals(outputs)
    by_id = {_k(_check_id(r.get("id"), "role assignment")): r for r in roles}
    planned = {_k(g["id"]): g for g in plan["outsideCreates"]["grants"].values()}
    if set(by_id) != set(planned):
        raise Refused("Role assignments read back differ from the planned exact IDs")
    for rid, grant in planned.items():
        found = by_id[rid]
        role = (found.get("roleDefinitionId") or "").rstrip("/").split("/")[-1].lower()
        if role != grant["roleDefinition"] or _k(found.get("scope", "")) != _k(grant["scope"]) \
                or (found.get("principalId") or "").lower() != principals[grant["who"]] \
                or found.get("condition"):
            raise Refused(f"Role assignment does not match its plan: {rid}")


def _connections(plan, by_target):
    """{target id: [connections]}; every pinned target must be present (pre-review 8)."""
    if not isinstance(by_target, dict):
        raise Refused("Endpoint connections must be an object keyed by target ID")
    keys = {_k(k): v for k, v in by_target.items()}
    targets = {_k(t) for t in plan["endpointTargets"].values()}
    if set(keys) != targets:
        raise Refused("Endpoint connections must be read from exactly storage, vault and registry")
    items = []
    for target, listed in keys.items():
        if not isinstance(listed, list):
            raise Refused("Endpoint connections per target must be a list")
        for item in listed:
            rid = _k(_check_id(item.get("id"), "endpoint connection"))
            if not rid.startswith(target + "/privateendpointconnections/"):
                raise Refused(f"Connection listed under the wrong target: {rid}")
        items += listed
    out = []
    for item in items:
        rid = _k(_check_id(item.get("id"), "endpoint connection"))
        if "/privateendpointconnections/" not in rid:
            raise Refused(f"Not a private endpoint connection ID: {rid}")
        target = rid.split("/privateendpointconnections/")[0]
        pe = _k(((item.get("privateEndpoint") or {}).get("id")) or "")
        state = ((item.get("privateLinkServiceConnectionState") or {}).get("status")) or ""
        out.append((target, pe, state))
    return out


def _verify_connections(plan, items, expect_window):
    window = _k(plan["windowGroup"]) + "/"
    mine = [(t, pe, s) for t, pe, s in _connections(plan, items) if pe.startswith(window)]
    if not expect_window:
        if mine:
            raise Refused(f"A target still has a connection from the window: {mine[0][1]}")
        return
    expected = {(_k(plan["endpointTargets"][g]), _k(plan["endpoints"][g])) for g in ENDPOINT_GROUPS}
    got = {(t, pe) for t, pe, _ in mine}
    if got != expected or any(s != "Approved" for _, _, s in mine):
        raise Refused("Private endpoint connections on the targets differ from the plan")


def verify_effective(plan, outputs, effective_api, effective_worker):
    plan = _load_plan(plan)
    principals = _principals(outputs)
    for who, items in (("api", effective_api), ("worker", effective_worker)):
        want = {(_k(g["id"]), _k(g["scope"]), g["roleDefinition"])
                for g in plan["outsideCreates"]["grants"].values() if g["who"] == who}
        got = []
        for item in items:
            if (item.get("principalId") or "").lower() != principals[who]:
                raise Refused(f"Effective list for {who} contains another principal's assignment")
            role = (item.get("roleDefinitionId") or "").rstrip("/").split("/")[-1].lower()
            got.append((_k(_check_id(item.get("id"), "effective assignment")), _k(item.get("scope", "")), role))
        # IDs too (pre-review 4): a duplicate grant with the same scope and role
        # but another ID would outlive teardown, which deletes planned IDs only.
        if len(got) != len(set(got)) or set(got) != want:
            extra = sorted(set(got) - want)
            raise Refused(f"Effective roles for {who} differ from the plan: extra {extra[:1]}")
    return {"result": "PASS", "check": "effective roles", "api": 4, "worker": 4}


# ---------------------------------------------------------------- teardown
def teardown_ready(plan, window_now):
    plan = _load_plan(plan)
    allowed = {_k(x) for x in plan["postApplyWindow"]["full"]}
    listed, _links = _listing(plan, window_now, "window inventory")
    seen = set(listed)
    extra = sorted(seen - allowed)
    if extra:
        raise Refused(f"Window group holds an unplanned resource; delete nothing: {extra[0]}")
    return {"result": "PASS", "check": "teardown-ready", "windowResources": len(seen),
            "deleteByExactId": [g["id"] for g in plan["outsideCreates"]["grants"].values()]
            + [plan["outsideCreates"]["syntheticQueue"]],
            "deleteGroup": plan["windowGroup"], "order": plan["teardownOrder"]}


# Exact not-found codes only. The queue's ARM code is pinned at the A18.3
# preview from one read-only GET of a name that does not exist (pre-review 7).
QUEUE_GONE_CODES = ("ResourceNotFound", "QueueNotFound")


def _gone(readback, rid, codes):
    codes = (codes,) if isinstance(codes, str) else codes
    if not isinstance(readback, dict):
        raise Refused("Read-back must be an object keyed by resource ID")
    entry = {_k(k): v for k, v in readback.items()}.get(_k(rid))
    if not isinstance(entry, dict) or entry.get("httpStatus") != 404 or entry.get("errorCode") not in codes:
        raise Refused(f"Not confirmed absent (need HTTP 404 {' or '.join(codes)}): {rid}")


def verify_gone(plan, groups, role_readback, queue_readback, pe_connections, protected_now):
    plan = _load_plan(plan)
    present = {_k(x) for x in _ids_of(groups, "group list")}
    for gid in (plan["windowGroup"], plan["platformGroup"]):
        if _k(gid) in present:
            raise Refused(f"Group still exists: {gid}")
    for grant in plan["outsideCreates"]["grants"].values():
        _gone(role_readback, grant["id"], "RoleAssignmentNotFound")
    _gone(queue_readback, plan["outsideCreates"]["syntheticQueue"], QUEUE_GONE_CODES)
    _verify_connections(plan, pe_connections, expect_window=False)
    now = set(_ids_of(protected_now, "protected inventory"))
    for name, rid in plan["protected"].items():
        if name != "sharedGroup" and _k(rid) not in now:
            raise Refused(f"Protected resource missing after teardown ({name}): {rid}")
    for rid in plan["rollbackTargets"]:
        if _k(rid) not in now:
            raise Refused(f"Rollback target missing after teardown: {rid}")
    if _k(plan["protected"]["sharedGroup"]) not in present:
        raise Refused("rg-textvideo-dev missing after teardown")
    watcher_now = _k(plan["networkWatcher"].split("/providers/")[0]) in present
    return {"result": "PASS", "check": "verify-gone", "networkWatcherGroupPresent": watcher_now,
            "next": "compare networkWatcherGroupPresent with preflight (Q-E); then evidence check 3:"
                    " full download, bytes and sha256 against the pinned manifest"}


# ---------------------------------------------------------------- CLI
def _sha(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def _load(path):
    with open(path, encoding="utf-8-sig") as handle:
        return json.load(handle)


COMMANDS = {
    "preflight": (4, preflight),
    "check-whatif": (3, check_whatif),
    "verify-effective": (4, verify_effective),
    "teardown-ready": (2, teardown_ready),
    "verify-gone": (6, verify_gone),
}


def main(argv):
    try:
        if len(argv) >= 4 and argv[1] == "plan" and len(argv) <= 5:
            rollback = _load(argv[4]) if len(argv) == 5 else []
            print(json.dumps(build_plan(argv[2], argv[3], rollback), indent=2, sort_keys=True))
            return 0
        if len(argv) == 10 and argv[1] == "verify-post":
            args = [_load(argv[2]), argv[3]] + [_load(p) for p in argv[4:]]
            print(json.dumps(dict(verify_post(*args), planSha256=_sha(argv[2]))))
            return 0
        if len(argv) >= 2 and argv[1] in COMMANDS and len(argv) == 2 + COMMANDS[argv[1]][0]:
            result = COMMANDS[argv[1]][1](*[_load(p) for p in argv[2:]])
            print(json.dumps(dict(result, planSha256=_sha(argv[2]))))
            return 0
        print(__doc__, file=sys.stderr)
        return 2
    except Refused as exc:
        print(json.dumps({"result": "REFUSED", "reason": str(exc)}))
        return 1
    except (KeyError, TypeError, ValueError, AttributeError, OSError) as exc:
        print(json.dumps({"result": "REFUSED", "reason": f"Malformed input: {type(exc).__name__}"}))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
