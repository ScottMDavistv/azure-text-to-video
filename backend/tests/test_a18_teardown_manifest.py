"""R4 A18 round 3 (checker v4): every stage of the window, from zero grants to complete.

Offline. Fixtures imitate the pinned ARM GET shapes (properties nested, exact id and type)
and the flattened `az role assignment list` shape named in scripts/a18_teardown_manifest.py.
Nothing here contacts Azure. Answers ChatGPT verdict edf79a4 (H1-H4, M1-M6, L1, Q1-Q3).
"""
import copy
import datetime
import hashlib
import importlib.util
import json
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "a18_teardown_manifest.py"
spec = importlib.util.spec_from_file_location("a18_manifest", SCRIPT)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

SUB = "11111111-2222-3333-4444-555555555555"
END = "2026-12-04T23:00:00Z"
NOW = datetime.datetime(2026, 12, 4, 8, 0, tzinfo=datetime.timezone.utc)
RUN = "0123456789ab"
OWNER_IP = "203.0.113.7"
API_PID = "aaaaaaaa-0000-0000-0000-000000000001"
WORKER_PID = "aaaaaaaa-0000-0000-0000-000000000002"
API_CID = "cccccccc-0000-0000-0000-000000000001"
WORKER_CID = "cccccccc-0000-0000-0000-000000000002"
PIDS = {"api": API_PID, "worker": WORKER_PID}
CIDS = {"api": API_CID, "worker": WORKER_CID}
RG_DEV = f"/subscriptions/{SUB}/resourceGroups/rg-textvideo-dev"
OLD_ENV = f"{RG_DEV}/providers/Microsoft.App/managedEnvironments/cae-textvideo-dev"
OLD_JOB = f"{RG_DEV}/providers/Microsoft.App/jobs/caj-textvideo-worker-dev"
IMG_API = "acrtextvideo1794671698.azurecr.io/textvideo-api@sha256:" + "a" * 64
IMG_WORKER = "acrtextvideo1794671698.azurecr.io/textvideo-worker@sha256:" + "b" * 64
IMG_PROBE = "acrtextvideo1794671698.azurecr.io/textvideo-r4-probe@sha256:" + "c" * 64
FQDN = "ca-textvideo-api-priv.happyrock-1a2b3c4d.eastus.azurecontainerapps.io"
EVENT_TRIGGER = {"triggerType": "Event", "eventTriggerConfig": {"scale": {"rules": [{"name": "queue"}]}}}
SNAPSHOT = {
    "storage": {"publicNetworkAccess": "Enabled", "networkRuleSet": {"defaultAction": "Allow"}},
    "vault": {"publicNetworkAccess": "Enabled", "networkAcls": None},
    "registry": {"publicNetworkAccess": "Enabled", "networkRuleBypassOptions": "AzureServices",
                 "anonymousPullEnabled": False, "sku": "Basic", "networkRuleSet": None,
                 "dataEndpointEnabled": False},
    "oldApi": {"ingress": {"external": True, "targetPort": 8000}, "routeFlags": {"ENABLE_VIDEO_DOWNLOADS": "true"}},
    "oldEnvironmentJobInventory": [OLD_JOB.lower()],
    "oldJobs": {OLD_JOB: EVENT_TRIGGER},
    "studioOrigin": "https://ca-textvideo-api-dev.example.eastus.azurecontainerapps.io",
}
SNAP_BYTES = json.dumps(SNAPSHOT).encode()
T = m.TYPES


def inputs(images=True, snapshot_bytes=SNAP_BYTES):
    out = {"snapshotSha256": hashlib.sha256(snapshot_bytes).hexdigest(), "ownerIp": OWNER_IP,
           "rollback": {"oldApi": f"{RG_DEV}/providers/Microsoft.App/containerApps/ca-textvideo-api-dev",
                        "oldEnvironment": OLD_ENV, "oldJobs": [OLD_JOB], "studioOrigin": SNAPSHOT["studioOrigin"]}}
    if images:
        out["images"] = {"api": IMG_API, "worker": IMG_WORKER, "probe": IMG_PROBE}
    return out


@pytest.fixture()
def plan():
    return m.build_plan(SUB, END, inputs(), run_id=RUN, now=NOW)


def tags(end=END, run=RUN):
    return {"release": "r4-a18", "windowEndUtc": end, "a18Run": run}


def arm(rid, kind, props, with_tags=True):
    item = {"id": rid, "name": rid.rsplit("/", 1)[-1], "type": T.get(kind, kind), "properties": props}
    if with_tags:
        item["tags"] = tags()
    return item


def rb(status, code=None, body=None):
    return {"httpStatus": status, "errorCode": code, "body": body}


def outside_ids(plan):
    return [plan["dataScopes"][k] for k in ("container", "table", "queue")] + \
        [g["id"] for g in plan["grants"].values()]


def code_for(rid):
    if "/roleAssignments/" in rid:
        return "RoleAssignmentNotFound"
    return {"containers": "ContainerNotFound", "tables": "TableNotFound", "queues": "QueueNotFound"}[
        rid.split("/")[-2]]


def groups(*names):
    return [{"id": f"/subscriptions/{SUB}/resourceGroups/{n}"} for n in names]


def job_inventory(extra=()):
    items = [arm(OLD_JOB, "job", {"environmentId": OLD_ENV}, False)]
    items.append(arm(f"{RG_DEV}/providers/Microsoft.App/jobs/caj-elsewhere", "job",
                     {"environmentId": f"{RG_DEV}/providers/Microsoft.App/managedEnvironments/cae-other"}, False))
    return items + list(extra)


def pre_capture(plan, watchers=()):
    shared = [rid for name, rid in plan["protected"].items() if name != "sharedGroup"] + [OLD_JOB]
    return {"groups": groups("rg-textvideo-dev", "NetworkWatcherRG"), "sharedInventory": shared,
            "absentReadback": {rid: rb(404, code_for(rid)) for rid in outside_ids(plan)},
            "watchers": [{"id": w, "location": "eastus"} for w in watchers], "jobInventory": job_inventory()}


def stamp(receipt):
    return dict(receipt, runId=RUN)


@pytest.fixture()
def pre(plan):
    return stamp(m.preflight(plan, pre_capture(plan)))


# ---------------------------------------------------------------- network shape fixtures
def nsg_rules(expected):
    return [{"name": r["name"], "properties": {k: v for k, v in r.items() if k != "name"}} for r in expected]


def subnets(plan):
    return [{"name": "snet-cae", "id": plan["subnets"]["cae"], "properties": {
                "addressPrefix": m.CAE_PREFIX, "delegations": [{"properties": {"serviceName": "Microsoft.App/environments"}}],
                "natGateway": {"id": plan["top"]["nat"]}, "networkSecurityGroup": {"id": plan["top"]["environmentNsg"]}}},
            {"name": "snet-pe", "id": plan["subnets"]["pe"], "properties": {
                "addressPrefix": m.PE_PREFIX, "privateEndpointNetworkPolicies": "Enabled",
                "networkSecurityGroup": {"id": plan["top"]["endpointNsg"]}}}]


def env_props(plan):
    return {"vnetConfiguration": {"infrastructureSubnetId": plan["subnets"]["cae"], "internal": False},
            "infrastructureResourceGroup": "rg-textvideo-r4-window-infra"}


def endpoint_props(plan, g, readback):
    conn = {"privateLinkServiceId": plan["endpointTargets"][g], "groupIds": [g]}
    props = {"privateLinkServiceConnections": [{"properties": conn}], "subnet": {"id": plan["subnets"]["pe"]}}
    if readback:
        conn["privateLinkServiceConnectionState"] = {"status": "Approved"}
        props["networkInterfaces"] = [{"id": plan["nics"][g]}]
        props["customDnsConfigs"] = []
    else:
        props["customNetworkInterfaceName"] = plan["nics"][g].rsplit("/", 1)[-1]
    return props


def network_whatif(plan):
    changes = []
    for rid in plan["whatIfNetworkCreates"]:
        after = {"tags": tags(), "properties": {}}
        if rid == plan["vnetId"]:
            after["properties"] = {"addressSpace": {"addressPrefixes": [m.ADDRESS_SPACE]}, "subnets": subnets(plan)}
        elif rid == plan["top"]["environmentNsg"]:
            after["properties"] = {"securityRules": nsg_rules(m._env_nsg_rules(plan))}
        elif rid == plan["top"]["endpointNsg"]:
            after["properties"] = {"securityRules": nsg_rules(m._pe_nsg_rules())}
        elif rid == plan["top"]["environment"]:
            after["properties"] = env_props(plan)
        for g in m.ENDPOINT_GROUPS:
            if rid == plan["endpoints"][g]:
                after["properties"] = endpoint_props(plan, g, readback=False)
            if rid == plan["links"][g]:
                after["properties"] = {"virtualNetwork": {"id": plan["vnetId"]}, "registrationEnabled": False}
            if rid == plan["zoneGroups"][g]:
                after = {"properties": {"privateDnsZoneConfigs": [{"properties": {"privateDnsZoneId": plan["zones"][g]}}]}}
        changes.append({"changeType": "Create", "resourceId": rid, "after": after})
    return {"status": "Succeeded", "changes": changes}


def ip(g):
    return f"10.40.4.{10 + m.ENDPOINT_GROUPS.index(g)}"


def record_ip(g, name):
    return ip(g)


def children(plan):
    out = {"parents": {}, "subnets": {}, "links": {}, "recordSets": {}, "zoneGroups": {}}
    out["parents"][plan["vnetId"]] = rb(200, body=arm(plan["vnetId"], "vnet", {}))
    out["subnets"][plan["vnetId"]] = [arm(s, "subnet", {}, False) for s in plan["subnets"].values()]
    for g in m.ENDPOINT_GROUPS:
        z, e = plan["zones"][g], plan["endpoints"][g]
        out["parents"][z] = rb(200, body=arm(z, "zone", {}))
        out["parents"][e] = rb(200, body=arm(e, "endpoint", {}))
        out["links"][z] = [arm(plan["links"][g], "link", {"virtualNetwork": {"id": plan["vnetId"]},
                                                         "registrationEnabled": False})]
        out["recordSets"][z] = [arm(f"{z}/SOA/@", "recordSOA", {}, False)] + [
            arm(f"{z}/A/{n}", "recordA", {"aRecords": [{"ipv4Address": ip(g)}]}, False) for n in m.RECORD_NAMES[g]]
        out["zoneGroups"][e] = [arm(plan["zoneGroups"][g], "zoneGroup", {"privateDnsZoneConfigs": [
            {"properties": {"privateDnsZoneId": z}}]}, False)]
    return out


def endpoints(plan):
    return {plan["endpoints"][g]: arm(plan["endpoints"][g], "endpoint", endpoint_props(plan, g, True))
            for g in m.ENDPOINT_GROUPS}


def nics(plan):
    return {plan["nics"][g]: arm(plan["nics"][g], "nic", {
        "privateEndpoint": {"id": plan["endpoints"][g]},
        "ipConfigurations": [{"properties": {"privateIPAddress": ip(g),
                                             "privateLinkConnectionProperties": {"fqdns": list(m.FQDNS[g])}}}]},
        with_tags=False) for g in m.ENDPOINT_GROUPS}


def identities(plan, state="owned", code="ResourceNotFound"):
    out = {}
    for who, key in (("api", "apiIdentity"), ("worker", "workerIdentity")):
        rid = plan["top"][key]
        out[rid] = rb(404, code) if state == "absent" else \
            rb(200, body=arm(rid, "identity", {"principalId": PIDS[who], "clientId": CIDS[who]}))
    return out


def connection_type(plan, target):
    return {plan["protected"]["storage"]: "Microsoft.Storage/storageAccounts",
            plan["protected"]["vault"]: "Microsoft.KeyVault/vaults",
            plan["protected"]["registry"]: "Microsoft.ContainerRegistry/registries"}[target] + \
        "/privateEndpointConnections"


def connections(plan, include_window=True, state="Approved"):
    out = {t: [] for t in set(plan["endpointTargets"].values())}
    st = plan["protected"]["storage"]
    out[st].append(arm(st + "/privateEndpointConnections/o.1", connection_type(plan, st), {
        "privateEndpoint": {"id": f"/subscriptions/{SUB}/resourceGroups/rg-o/providers/Microsoft.Network/"
                                  "privateEndpoints/pe-o"},
        "privateLinkServiceConnectionState": {"status": "Approved"}}, with_tags=False))
    if include_window:
        for g in m.ENDPOINT_GROUPS:
            t = plan["endpointTargets"][g]
            out[t].append(arm(f"{t}/privateEndpointConnections/pe-textvideo-{g}.x", connection_type(plan, t), {
                "privateEndpoint": {"id": plan["endpoints"][g]},
                "privateLinkServiceConnectionState": {"status": state}}, with_tags=False))
    return out


def grant_get(plan, key, principal=None):
    g = plan["grants"][key]
    return arm(g["id"], "grant", {"principalId": principal or PIDS[g["who"]], "scope": g["scope"],
                                  "description": f"R4 A18 run {RUN} {key}",
                                  "roleDefinitionId": f"/subscriptions/{SUB}/providers/Microsoft.Authorization/"
                                                      f"roleDefinitions/{g['roleDefinition']}"}, with_tags=False)


def flat(plan, who):
    return [{"id": g["id"], "principalId": PIDS[who], "scope": g["scope"]}
            for g in plan["grants"].values() if g["who"] == who]


def data_scope_reads(plan):
    out = {}
    for kind, rid in plan["dataScopes"].items():
        props = {"metadata": {"a18Run": RUN}}
        if kind == "container":
            props["publicAccess"] = "None"
        if kind == "table":
            props = {"tableName": rid.rsplit("/", 1)[1]}
        out[rid] = rb(200, body=arm(rid, kind, props, False))
    return out


def network_capture(plan, stage="network"):
    resources = [({"id": r} if "/networkInterfaces/" in r else {"id": r, "tags": tags()})
                 for r in plan["postApplyWindow"][stage]]
    cap = {"windowGroup": arm(plan["windowGroup"], "group", {}) | {"location": "eastus"},
           "identities": identities(plan), "groupResources": resources, "children": children(plan),
           "vnet": arm(plan["vnetId"], "vnet", {"addressSpace": {"addressPrefixes": [m.ADDRESS_SPACE]},
                                                "subnets": subnets(plan)}),
           "nsgs": {plan["top"]["environmentNsg"]: arm(plan["top"]["environmentNsg"], "nsg",
                                                       {"securityRules": nsg_rules(m._env_nsg_rules(plan))}),
                    plan["top"]["endpointNsg"]: arm(plan["top"]["endpointNsg"], "nsg",
                                                    {"securityRules": nsg_rules(m._pe_nsg_rules())})},
           "environment": arm(plan["top"]["environment"], "environment", env_props(plan)),
           "endpoints": endpoints(plan), "nics": nics(plan), "connections": connections(plan)}
    if stage == "network":
        cap["grantReadback"] = {g["id"]: rb(404, "RoleAssignmentNotFound") for g in plan["grants"].values()}
        cap["principalInventory"] = {"api": [], "worker": []}
    return cap


def env_vars(plan, who):
    d = plan["dataScopes"]
    env = {"AZURE_CLIENT_ID": CIDS[who], "AZURE_STORAGE_ACCOUNT": "sttextvideo1794671698",
           "AZURE_BLOB_CONTAINER": d["container"].rsplit("/", 1)[1], "AZURE_JOBS_TABLE": d["table"].rsplit("/", 1)[1],
           "AZURE_SYNTHETIC_JOBS_QUEUE": d["queue"].rsplit("/", 1)[1], "ENABLE_PAID_STUDIO_REQUESTS": "false",
           "VIDEO_PROVIDER": "disabled"}
    if who == "api":
        env.update(m.ENTRA_ENV)
    return [{"name": k, "value": v} for k, v in env.items()]


def apps(plan):
    out = {}
    for who, image in (("api", IMG_API), ("worker", IMG_WORKER)):
        ident = plan["top"]["apiIdentity" if who == "api" else "workerIdentity"]
        config = {"secrets": [], "registries": [{"server": "acrtextvideo1794671698.azurecr.io", "identity": ident}]}
        props = {"environmentId": plan["top"]["environment"], "provisioningState": "Succeeded",
                 "configuration": config, "template": {"containers": [{"image": image, "env": env_vars(plan, who)}]}}
        if who == "api":
            config.update(activeRevisionsMode="Single", ingress={
                "external": True, "targetPort": 8000, "allowInsecure": False, "fqdn": FQDN,
                "ipSecurityRestrictions": [{"name": "owner-only", "action": "Allow", "ipAddressRange": f"{OWNER_IP}/32"}],
                "corsPolicy": {"allowedOrigins": ["http://localhost:5173"], "allowCredentials": False}})
            props.update(latestRevisionName="ca-textvideo-api-priv--r1", latestReadyRevisionName="ca-textvideo-api-priv--r1")
        else:
            config.update(triggerType="Manual", replicaRetryLimit=0,
                          manualTriggerConfig={"parallelism": 1, "replicaCompletionCount": 1})
            props["template"]["containers"][0].update(command=["python"], args=["synthetic_worker_cli.py", "--once"])
        item = arm(plan["apps"][who], "containerApp" if who == "api" else "job", props)
        item["identity"] = {"type": "UserAssigned", "userAssignedIdentities": {ident: {}}}
        out[plan["apps"][who]] = item
    return out


def probe_job(plan):
    ids = [plan["top"]["apiIdentity"], plan["top"]["workerIdentity"]]
    env = [e for e in env_vars(plan, "worker") if e["name"] != "AZURE_CLIENT_ID"]
    item = arm(plan["probeJob"], "job", {
        "environmentId": plan["top"]["environment"], "provisioningState": "Succeeded",
        "configuration": {"secrets": [], "triggerType": "Manual", "replicaRetryLimit": 0,
                          "manualTriggerConfig": {"parallelism": 1, "replicaCompletionCount": 1},
                          "registries": [{"server": "acrtextvideo1794671698.azurecr.io", "identity": ids[1]}]},
        "template": {"containers": [{"image": IMG_PROBE, "env": env}]}})
    item["identity"] = {"type": "UserAssigned", "userAssignedIdentities": {i: {} for i in ids}}
    return item


def revision(plan):
    rid = f"{plan['apps']['api']}/revisions/ca-textvideo-api-priv--r1"
    api = apps(plan)[plan["apps"]["api"]]
    return arm(rid, "revision", {"active": True, "trafficWeight": 100,
                                 "template": {"containers": copy.deepcopy(api["properties"]["template"]["containers"])}},
               False)


FULL_AT = "2026-12-04T09:30:00Z"


def full_capture(plan):
    cap = network_capture(plan, "full")
    cap["groupResources"].append({"id": plan["probeJob"], "tags": tags()})
    cap.update(grants={g["id"]: grant_get(plan, k) for k, g in plan["grants"].items()},
               effective={"api": flat(plan, "api"), "worker": flat(plan, "worker")},
               dataScopes=data_scope_reads(plan), apps=apps(plan), apiRevision=revision(plan),
               probeJob=probe_job(plan), observedAtUtc=FULL_AT)
    return cap


def roles_whatif(plan):
    changes = [{"changeType": "Create", "resourceId": g["id"], "after": {"properties": {
        "principalId": PIDS[g["who"]], "principalType": "ServicePrincipal",
        "roleDefinitionId": f"/x/roleDefinitions/{g['roleDefinition']}",
        "description": f"R4 A18 run {RUN} {k}"}}} for k, g in plan["grants"].items()]
    for kind, rid in plan["dataScopes"].items():
        props = {"metadata": {"a18Run": RUN}} if kind != "table" else {}
        if kind == "container":
            props["publicAccess"] = "None"
        changes.append({"changeType": "Create", "resourceId": rid, "after": {"properties": props}})
    changes.append({"changeType": "Ignore", "resourceId": OLD_JOB})
    return {"status": "Succeeded", "changes": changes}


def roles_capture(plan):
    return {"identities": identities(plan), "grants": {g["id"]: grant_get(plan, k) for k, g in plan["grants"].items()},
            "dataScopes": data_scope_reads(plan), "effective": {"api": flat(plan, "api"), "worker": flat(plan, "worker")}}


# ---------------------------------------------------------------- receipt chain helpers
TPL, PAR = b"network-template", b"network-params"
RTPL, RPAR = b"roles-template", b"roles-params"


def r_whatif_network(plan):
    return stamp(m.check_whatif_network(plan, network_whatif(plan), TPL, PAR))


def r_network(plan):
    return stamp(m.verify_network(plan, r_whatif_network(plan), TPL, PAR, network_capture(plan)))


def r_whatif_roles(plan):
    return stamp(m.check_whatif_roles(plan, r_network(plan), roles_whatif(plan), RTPL, RPAR))


def r_roles(plan):
    return stamp(m.verify_roles(plan, r_network(plan), r_whatif_roles(plan), RTPL, RPAR, roles_capture(plan)))


def r_full(plan):
    return stamp(m.verify_full(plan, r_roles(plan), full_capture(plan)))


def smoke(plan):
    rows = []
    for name, (from_owner, statuses, signed_in) in m.SMOKE_ROWS.items():
        row = {"name": name, "host": FQDN, "sourceIp": OWNER_IP if from_owner else "198.51.100.9",
               "httpStatus": min(statuses), "atUtc": "2026-12-04T10:00:00Z", "signedIn": signed_in}
        if name.startswith("studio-"):
            row["jobId"] = "job-1"
        rows.append(row)
    rows[[r["name"] for r in rows].index("studio-job-complete")]["jobState"] = "completed"
    rows[[r["name"] for r in rows].index("studio-download")].update(sha256="d" * 64, bytes=1234)
    return {"runId": RUN, "studioOrigin": f"https://{FQDN}", "rows": rows}


def r_smoke(plan):
    return stamp(m.verify_smoke(plan, r_full(plan), smoke(plan)))


OBSERVED = "2026-12-04T11:00:00Z"


def public_off_capture(plan):
    now = copy.deepcopy(SNAPSHOT)
    now["storage"]["publicNetworkAccess"] = "Disabled"
    now["vault"]["publicNetworkAccess"] = "Disabled"
    now["registry"].update(publicNetworkAccess="Disabled", networkRuleBypassOptions="None", sku="Premium")
    now["oldApi"]["ingress"] = None
    now["oldJobs"] = {OLD_JOB: {"triggerType": "Manual", "manualTriggerConfig": {}}}
    return {"observedAtUtc": OBSERVED, "readback": now,
            "executions": {OLD_JOB: [arm(f"{OLD_JOB}/executions/e1", "execution", {"status": "Succeeded"}, False)]}}


def r_public_off(plan):
    return stamp(m.verify_public_off(plan, r_smoke(plan), SNAP_BYTES, public_off_capture(plan)))


# ================================================================ plan
def test_plan_has_run_receipt_exact_ids_and_owner_ip(plan):
    assert plan["runId"] == RUN and plan["planVersion"] == 4 and plan["ownerIp"] == OWNER_IP
    assert len(plan["whatIfNetworkCreates"]) == 28
    assert len(plan["postApplyWindow"]["network"]) == 23 and len(plan["postApplyWindow"]["full"]) == 25
    assert plan["dataScopes"]["container"].endswith(f"/containers/r4w-{RUN}")
    assert plan["deployments"]["roles"].endswith(f"/deployments/a18-roles-{RUN}")
    for g in plan["grants"].values():  # Q3: never videos / VideoJobs
        assert "/containers/videos/" not in g["id"] and "/tables/VideoJobs/" not in g["id"]


@pytest.mark.parametrize("end", ["2026-02-30T10:00:00Z", "2026-12-04T08:10:00Z", "2026-12-05T09:00:00Z",
                                 "2026-12-04 23:00:00"])
def test_plan_refuses_impossible_or_out_of_bounds_window_end(end):
    with pytest.raises(m.Refused):
        m.build_plan(SUB, end, inputs(), run_id=RUN, now=NOW)


@pytest.mark.parametrize("owner", ["", "203.0.113.007", "203.0.113.7/32", "2001:db8::1", None])
def test_plan_requires_one_canonical_owner_ip(owner):  # D11 / H4
    bad = inputs()
    bad["ownerIp"] = owner
    with pytest.raises(m.Refused, match="ownerIp"):
        m.build_plan(SUB, END, bad, run_id=RUN, now=NOW)


def test_plan_requires_typed_rollback_with_every_old_job():
    bad = inputs()
    bad["rollback"]["oldJobs"] = []
    with pytest.raises(m.Refused, match="oldJobs"):
        m.build_plan(SUB, END, bad, run_id=RUN, now=NOW)
    bad = inputs()
    bad["images"]["api"] = "acrtextvideo1794671698.azurecr.io/textvideo-api:latest"
    with pytest.raises(m.Refused, match="digest"):
        m.build_plan(SUB, END, bad, run_id=RUN, now=NOW)


def test_plan_tamper_is_refused(plan):
    edited = copy.deepcopy(plan)
    edited["grants"]["apiTable"]["scope"] = plan["protected"]["jobsTable"]
    with pytest.raises(m.Refused, match="edited"):
        m.preflight(edited, pre_capture(plan))
    # A changed INPUT (such as ownerIp) rebuilds consistently but is new plan bytes: every receipt from
    # the original plan then refuses on planSha256 (see the M4 CLI tests).


def test_plan_orders_prove_then_studio(plan):  # H3
    text = " ".join(plan["teardownOrder"])
    assert text.index("old-path-proven") < text.index("restore the Studio origin")
    assert "studio-restored" in plan["teardownOrder"][4]
    assert "BEFORE the old route is closed" in " ".join(plan["forwardOrder"])


# ================================================================ preflight
def test_preflight_records_codes_and_watchers(plan):
    out = m.preflight(plan, pre_capture(plan, watchers=["/subscriptions/x/resourceGroups/NetworkWatcherRG/"
                                                          "providers/Microsoft.Network/networkWatchers/NW_eastus"]))
    assert len(out["notFoundCodes"]) == 11 and len(out["watcherIds"]) == 1


def test_preflight_refuses_existing_group_or_outside_target(plan):
    cap = pre_capture(plan)
    cap["groups"] += groups("rg-textvideo-r4-window")
    with pytest.raises(m.Refused, match="exists before"):
        m.preflight(plan, cap)
    cap = pre_capture(plan)
    cap["absentReadback"][plan["dataScopes"]["container"]] = rb(200, body={})
    with pytest.raises(m.Refused, match="not confirmed absent"):
        m.preflight(plan, cap)


def test_preflight_grant_absence_uses_the_one_grant_rule(plan):  # L1
    cap = pre_capture(plan)
    cap["absentReadback"][plan["grants"]["apiTable"]["id"]] = rb(404, "TableNotFound")
    with pytest.raises(m.Refused, match="not confirmed absent"):
        m.preflight(plan, cap)


def test_preflight_refuses_missing_evidence_or_rollback_target(plan):
    cap = pre_capture(plan)
    cap["sharedInventory"] = [x for x in cap["sharedInventory"] if "r3-evidence" not in x]
    with pytest.raises(m.Refused, match="evidenceContainer"):
        m.preflight(plan, cap)
    cap = pre_capture(plan)
    cap["sharedInventory"].remove(OLD_JOB)
    with pytest.raises(m.Refused, match="Rollback target"):
        m.preflight(plan, cap)


def test_preflight_refuses_an_old_environment_job_missing_from_the_plan(plan):  # M3
    extra = arm(f"{RG_DEV}/providers/Microsoft.App/jobs/caj-forgotten", "job", {"environmentId": OLD_ENV}, False)
    cap = pre_capture(plan)
    cap["jobInventory"] = job_inventory([extra])
    with pytest.raises(m.Refused, match="complete job inventory"):
        m.preflight(plan, cap)


# ================================================================ what-if network (M1)
def test_whatif_network_passes_and_binds_template_bytes(plan):
    out = m.check_whatif_network(plan, network_whatif(plan), b"tpl", b"par")
    assert out["templateSha256"] == hashlib.sha256(b"tpl").hexdigest()


def test_whatif_refuses_duplicate_rows(plan):
    w = network_whatif(plan)
    w["changes"].append(copy.deepcopy(w["changes"][0]))
    with pytest.raises(m.Refused, match="twice"):
        m.check_whatif_network(plan, w, b"", b"")


@pytest.mark.parametrize("mutate", ["target", "group", "vnet", "tags", "modify", "zone-group", "endpoint-subnet",
                                    "manual-connection", "nic-name", "subnet-nsg", "subnet-prefix", "nat",
                                    "owner-rule", "extra-allow", "pe-rule", "environment-internal",
                                    "platform-group", "address-space"])
def test_whatif_network_checks_material_after_properties(plan, mutate):
    w = network_whatif(plan)
    by = {c["resourceId"]: c for c in w["changes"]}
    p = lambda rid: by[rid]["after"]["properties"]  # noqa: E731
    sub = {s["name"]: s["properties"] for s in p(plan["vnetId"])["subnets"]}
    if mutate == "target":
        p(plan["endpoints"]["blob"])["privateLinkServiceConnections"][0]["properties"]["privateLinkServiceId"] = \
            plan["protected"]["vault"]
    elif mutate == "group":
        p(plan["endpoints"]["table"])["privateLinkServiceConnections"][0]["properties"]["groupIds"] = ["blob"]
    elif mutate == "vnet":
        p(plan["links"]["vault"])["virtualNetwork"]["id"] = "/subscriptions/x/other"
    elif mutate == "tags":
        by[plan["top"]["nat"]]["after"]["tags"]["a18Run"] = "ffffffffffff"
    elif mutate == "modify":
        by[plan["top"]["vnet"]]["changeType"] = "Modify"
    elif mutate == "zone-group":  # verdict M1 reproduction: Blob zone group pointing at the Queue zone
        p(plan["zoneGroups"]["blob"])["privateDnsZoneConfigs"][0]["properties"]["privateDnsZoneId"] = plan["zones"]["queue"]
    elif mutate == "endpoint-subnet":
        p(plan["endpoints"]["vault"])["subnet"]["id"] = plan["subnets"]["cae"]
    elif mutate == "manual-connection":
        p(plan["endpoints"]["queue"])["manualPrivateLinkServiceConnections"] = [{"properties": {}}]
    elif mutate == "nic-name":
        p(plan["endpoints"]["queue"])["customNetworkInterfaceName"] = "nic-other"
    elif mutate == "subnet-nsg":
        sub["snet-pe"]["networkSecurityGroup"]["id"] = plan["top"]["environmentNsg"]
    elif mutate == "subnet-prefix":
        sub["snet-cae"]["addressPrefix"] = "10.40.0.0/16"
    elif mutate == "nat":
        del sub["snet-cae"]["natGateway"]
    elif mutate == "owner-rule":
        p(plan["top"]["environmentNsg"])["securityRules"][0]["properties"]["sourceAddressPrefix"] = "*"
    elif mutate == "extra-allow":
        p(plan["top"]["environmentNsg"])["securityRules"].append(
            {"name": "allow-anything", "properties": {"priority": 150, "access": "Allow"}})
    elif mutate == "pe-rule":
        p(plan["top"]["endpointNsg"])["securityRules"][0]["properties"]["sourceAddressPrefix"] = "Internet"
    elif mutate == "environment-internal":
        p(plan["top"]["environment"])["vnetConfiguration"]["internal"] = True
    elif mutate == "platform-group":
        p(plan["top"]["environment"])["infrastructureResourceGroup"] = "rg-other"
    else:
        p(plan["vnetId"])["addressSpace"]["addressPrefixes"] = ["10.0.0.0/8"]
    with pytest.raises(m.Refused):
        m.check_whatif_network(plan, w, b"", b"")


# ================================================================ H1: stage sequence from zero grants (Q1)
def test_q1_one_transcript_from_zero_grants_through_full(plan):
    """Q1: the documented sequence passes stage by stage, with zero grants at the network stage."""
    pre = stamp(m.preflight(plan, pre_capture(plan)))
    wn = r_whatif_network(plan)
    net = stamp(m.verify_network(plan, wn, TPL, PAR, network_capture(plan)))
    assert net["principals"] == PIDS and net["clientIds"] == CIDS
    wr = stamp(m.check_whatif_roles(plan, net, roles_whatif(plan), RTPL, RPAR))
    roles = stamp(m.verify_roles(plan, net, wr, RTPL, RPAR, roles_capture(plan)))
    full = stamp(m.verify_full(plan, roles, full_capture(plan)))
    assert full["apiFqdn"] == FQDN and pre["result"] == "PASS"
    sm = stamp(m.verify_smoke(plan, full, smoke(plan)))
    assert sm["windowStudioOrigin"] == f"https://{FQDN}"


def test_network_stage_refuses_any_existing_grant(plan):  # H1: grants belong to the roles stage
    cap = network_capture(plan)
    cap["grantReadback"][plan["grants"]["apiTable"]["id"]] = rb(200, body=grant_get(plan, "apiTable"))
    with pytest.raises(m.Refused, match="before the roles stage"):
        m.verify_network(plan, r_whatif_network(plan), TPL, PAR, cap)
    cap = network_capture(plan)
    cap["principalInventory"]["worker"] = flat(plan, "worker")[:1]
    with pytest.raises(m.Refused, match="already holds a grant"):
        m.verify_network(plan, r_whatif_network(plan), TPL, PAR, cap)


def test_network_apply_must_use_the_approved_bytes(plan):  # M1
    with pytest.raises(m.Refused, match="differ from the approved preview"):
        m.verify_network(plan, r_whatif_network(plan), TPL + b" ", PAR, network_capture(plan))
    with pytest.raises(m.Refused, match="differ from the approved preview"):
        m.verify_roles(plan, r_network(plan), r_whatif_roles(plan), RTPL, RPAR + b"x", roles_capture(plan))


def test_roles_preview_needs_the_network_pass(plan):  # H1
    with pytest.raises(m.Refused, match="verify-network"):
        m.check_whatif_roles(plan, r_whatif_network(plan), roles_whatif(plan), RTPL, RPAR)


@pytest.mark.parametrize("mutate", ["principal", "principalType", "description", "condition", "public-container",
                                    "queue-metadata", "modify-shared"])
def test_roles_preview_checks_each_create(plan, mutate):
    w = roles_whatif(plan)
    by = {c["resourceId"]: c for c in w["changes"]}
    grant = by[plan["grants"]["apiTable"]["id"]]["after"]["properties"]
    if mutate == "principal":
        grant["principalId"] = WORKER_PID
    elif mutate == "principalType":
        grant["principalType"] = "User"
    elif mutate == "description":
        grant["description"] = "R4 A18"
    elif mutate == "condition":
        grant["condition"] = "@Resource[x]"
    elif mutate == "public-container":  # verdict M1 reproduction
        by[plan["dataScopes"]["container"]]["after"]["properties"]["publicAccess"] = "Blob"
    elif mutate == "queue-metadata":
        by[plan["dataScopes"]["queue"]]["after"]["properties"]["metadata"] = {}
    else:
        w["changes"].append({"changeType": "Modify", "resourceId": plan["protected"]["videosContainer"]})
    with pytest.raises(m.Refused):
        m.check_whatif_roles(plan, r_network(plan), w, RTPL, RPAR)


def test_roles_stage_reads_back_scopes_and_effective_inventory(plan):  # M1, H1
    cap = roles_capture(plan)
    cap["dataScopes"][plan["dataScopes"]["container"]]["body"]["properties"]["publicAccess"] = "Container"
    with pytest.raises(m.Refused, match="public"):
        m.verify_roles(plan, r_network(plan), r_whatif_roles(plan), RTPL, RPAR, cap)
    cap = roles_capture(plan)
    cap["effective"]["api"].append({"id": plan["protected"]["videosContainer"] +
                                    "/providers/Microsoft.Authorization/roleAssignments/x", "principalId": API_PID})
    with pytest.raises(m.Refused, match="Effective roles"):
        m.verify_roles(plan, r_network(plan), r_whatif_roles(plan), RTPL, RPAR, cap)
    cap = roles_capture(plan)
    cap["effective"]["worker"] = flat(plan, "worker")[1:]
    with pytest.raises(m.Refused, match="missing"):
        m.verify_roles(plan, r_network(plan), r_whatif_roles(plan), RTPL, RPAR, cap)


def test_roles_stage_refuses_changed_identity(plan):
    cap = roles_capture(plan)
    rid = plan["top"]["apiIdentity"]
    cap["identities"][rid]["body"]["properties"]["clientId"] = "dddddddd-0000-0000-0000-000000000001"
    with pytest.raises(m.Refused, match="changed since the network stage"):
        m.verify_roles(plan, r_network(plan), r_whatif_roles(plan), RTPL, RPAR, cap)


def test_full_stage_needs_the_roles_pass_and_approved_images(plan):
    with pytest.raises(m.Refused, match="verify-roles"):
        m.verify_full(plan, r_network(plan), full_capture(plan))
    p = m.build_plan(SUB, END, inputs(images=False), run_id=RUN, now=NOW)
    with pytest.raises(m.Refused, match="probe digests"):
        m.verify_full(p, r_roles(p), full_capture(p))


# ================================================================ network read-back details
def test_network_readback_returns_dns_binding(plan):
    out = r_network(plan)
    assert out["dnsBinding"]["acrtextvideo1794671698.eastus.data.azurecr.io"]["ip"] == ip("registry")


@pytest.mark.parametrize("mutate", ["flat-grant", "connection-no-pe", "pending", "subnet", "zone-group-target",
                                    "record", "link", "missing-record", "a-record-ip", "missing-a-addresses",
                                    "wrong-subresource", "nic-fqdns", "nsg", "environment"])
def test_network_readback_refuses(plan, mutate):
    cap = network_capture(plan)
    ch = cap["children"]
    if mutate == "flat-grant":
        cap["grantReadback"] = {g["id"]: rb(200, body=dict(grant_get(plan, k)["properties"], id=g["id"]))
                                for k, g in plan["grants"].items()}
    elif mutate == "connection-no-pe":
        del cap["connections"][plan["protected"]["vault"]][0]["properties"]["privateEndpoint"]
    elif mutate == "pending":
        cap["connections"] = connections(plan, state="Pending")
    elif mutate == "subnet":
        ch["subnets"][plan["vnetId"]].append(arm(plan["vnetId"] + "/subnets/snet-extra", "subnet", {}, False))
    elif mutate == "zone-group-target":
        ch["zoneGroups"][plan["endpoints"]["blob"]][0]["properties"]["privateDnsZoneConfigs"][0]["properties"][
            "privateDnsZoneId"] = plan["zones"]["vault"]
    elif mutate == "record":
        ch["recordSets"][plan["zones"]["blob"]].append(arm(plan["zones"]["blob"] + "/A/someoneelse", "recordA", {}, False))
    elif mutate == "link":
        ch["links"][plan["zones"]["blob"]][0]["properties"]["virtualNetwork"]["id"] = "/subscriptions/x/vnet-other"
    elif mutate == "missing-record":
        ch["recordSets"][plan["zones"]["registry"]].pop()
    elif mutate == "a-record-ip":
        rec = next(r for r in ch["recordSets"][plan["zones"]["vault"]] if "/A/" in r["id"])
        rec["properties"]["aRecords"] = [{"ipv4Address": ip("blob")}]
    elif mutate == "missing-a-addresses":
        rec = next(r for r in ch["recordSets"][plan["zones"]["vault"]] if "/A/" in r["id"])
        rec["properties"] = {}
    elif mutate == "wrong-subresource":
        cap["endpoints"][plan["endpoints"]["queue"]]["properties"]["privateLinkServiceConnections"][0]["properties"][
            "groupIds"] = ["table"]
    elif mutate == "nic-fqdns":
        cap["nics"][plan["nics"]["vault"]]["properties"]["ipConfigurations"][0]["properties"][
            "privateLinkConnectionProperties"]["fqdns"] = []
    elif mutate == "nsg":
        cap["nsgs"][plan["top"]["environmentNsg"]]["properties"]["securityRules"][0]["properties"][
            "sourceAddressPrefix"] = "198.51.100.1/32"
    else:
        cap["environment"]["properties"]["vnetConfiguration"]["internal"] = True
    with pytest.raises(m.Refused):
        m.verify_network(plan, r_whatif_network(plan), TPL, PAR, cap)


@pytest.mark.parametrize("where", ["endpoint", "nic", "identity", "group", "child-parent", "link"])
def test_body_ids_and_types_are_bound(plan, where):  # M6: a misfiled GET cannot pass
    cap = network_capture(plan)
    if where == "endpoint":
        cap["endpoints"][plan["endpoints"]["blob"]]["id"] = plan["endpoints"]["table"]
    elif where == "nic":
        cap["nics"][plan["nics"]["blob"]]["type"] = "Microsoft.Network/privateEndpoints"
    elif where == "identity":
        cap["identities"][plan["top"]["apiIdentity"]]["body"]["id"] = plan["top"]["workerIdentity"]
    elif where == "group":
        cap["windowGroup"]["type"] = "Microsoft.Resources/deployments"
    elif where == "child-parent":
        cap["children"]["parents"][plan["zones"]["blob"]]["body"]["id"] = plan["zones"]["queue"]
    else:
        cap["children"]["links"][plan["zones"]["blob"]][0]["type"] = "Microsoft.Network/privateDnsZones/A"
    with pytest.raises(m.Refused):
        m.verify_network(plan, r_whatif_network(plan), TPL, PAR, cap)


def test_duplicate_list_entries_refuse_before_mapping(plan):  # M6
    cap = network_capture(plan)
    cap["groupResources"].append(dict(cap["groupResources"][0]))
    with pytest.raises(m.Refused, match="twice"):
        m.verify_network(plan, r_whatif_network(plan), TPL, PAR, cap)


# ================================================================ H4: apps
@pytest.mark.parametrize("mutate", [
    "open-ingress", "no-restriction", "deny-rule-extra", "wrong-ip", "internal", "insecure", "system-identity",
    "two-identities", "client-id", "registry-identity", "registry-password", "secret", "secret-ref", "fal-key",
    "entra-off", "unauth-dev", "audience", "revision-not-ready", "revision-image", "revision-traffic",
    "multiple-revisions", "cors", "image", "container", "paid", "env", "worker-trigger", "worker-client-id",
    "worker-system-identity", "worker-retries", "not-provisioned"])
def test_full_stage_enforces_d11_runtime_identity_and_secrets(plan, mutate):
    cap = full_capture(plan)
    api = cap["apps"][plan["apps"]["api"]]
    worker = cap["apps"][plan["apps"]["worker"]]
    ap, wp = api["properties"], worker["properties"]
    ingress = ap["configuration"]["ingress"]
    env = ap["template"]["containers"][0]["env"]

    def set_env(name, value, target=env):
        next(e for e in target if e["name"] == name)["value"] = value
    if mutate == "open-ingress":  # verdict H4 reproduction
        ingress["ipSecurityRestrictions"] = [{"action": "Allow", "ipAddressRange": "0.0.0.0/0"}]
    elif mutate == "no-restriction":
        ingress["ipSecurityRestrictions"] = []
    elif mutate == "deny-rule-extra":
        ingress["ipSecurityRestrictions"].append({"action": "Deny", "ipAddressRange": "198.51.100.0/24"})
    elif mutate == "wrong-ip":
        ingress["ipSecurityRestrictions"][0]["ipAddressRange"] = "198.51.100.1/32"
    elif mutate == "internal":
        ingress["external"] = False
    elif mutate == "insecure":
        ingress["allowInsecure"] = True
    elif mutate == "system-identity":  # verdict H4 reproduction
        api["identity"]["type"] = "SystemAssigned, UserAssigned"
    elif mutate == "two-identities":
        api["identity"]["userAssignedIdentities"][plan["protected"]["oldApiIdentity"]] = {}
    elif mutate == "client-id":  # verdict H4 reproduction
        set_env("AZURE_CLIENT_ID", WORKER_CID)
    elif mutate == "registry-identity":
        ap["configuration"]["registries"][0]["identity"] = plan["top"]["workerIdentity"]
    elif mutate == "registry-password":
        ap["configuration"]["registries"][0]["passwordSecretRef"] = "acr-pass"
    elif mutate == "secret":  # verdict H4 reproduction
        ap["configuration"]["secrets"] = [{"name": "fal", "keyVaultUrl": "https://kv/secrets/fal"}]
    elif mutate == "secret-ref":
        env.append({"name": "SOMETHING", "secretRef": "x"})
    elif mutate == "fal-key":
        env.append({"name": "FAL_KEY", "value": "x"})
    elif mutate == "entra-off":
        set_env("REQUIRE_JOB_API_AUTH", "false")
    elif mutate == "unauth-dev":
        set_env("ALLOW_UNAUTHENTICATED_DEV", "true")
    elif mutate == "audience":
        set_env("PROJECT_OIDC_AUDIENCE", "api://other")
    elif mutate == "revision-not-ready":
        ap["latestRevisionName"] = "ca-textvideo-api-priv--r2"
    elif mutate == "revision-image":
        cap["apiRevision"]["properties"]["template"]["containers"][0]["image"] = IMG_WORKER
    elif mutate == "revision-traffic":
        cap["apiRevision"]["properties"]["trafficWeight"] = 50
    elif mutate == "multiple-revisions":
        ap["configuration"]["activeRevisionsMode"] = "Multiple"
    elif mutate == "cors":
        ingress["corsPolicy"]["allowedOrigins"].append("https://evil.example")
    elif mutate == "image":
        ap["template"]["containers"][0]["image"] = IMG_WORKER
    elif mutate == "container":
        set_env("AZURE_BLOB_CONTAINER", "videos")
    elif mutate == "paid":
        env.append({"name": "ENABLE_PAID_FAL_WORKER", "value": "true"})
    elif mutate == "env":
        ap["environmentId"] = plan["protected"]["oldEnvironment"]
    elif mutate == "worker-trigger":
        wp["configuration"]["triggerType"] = "Event"
    elif mutate == "worker-client-id":
        set_env("AZURE_CLIENT_ID", API_CID, wp["template"]["containers"][0]["env"])
    elif mutate == "worker-system-identity":
        worker["identity"]["type"] = "SystemAssigned"
    elif mutate == "worker-retries":
        wp["configuration"]["replicaRetryLimit"] = 3
    else:
        ap["provisioningState"] = "Failed"
    with pytest.raises(m.Refused):
        m.verify_full(plan, r_roles(plan), cap)


# ================================================================ smoke (Q3)
@pytest.mark.parametrize("mutate", ["off-ip-from-owner", "off-ip-allowed", "anonymous-200", "not-signed-in",
                                    "other-host", "job-not-complete", "download-other-job", "studio-old", "missing",
                                    "duplicate"])
def test_smoke_proves_private_journey_and_off_ip_denial(plan, mutate):
    s = smoke(plan)
    rows = {r["name"]: r for r in s["rows"]}
    if mutate == "off-ip-from-owner":
        rows["off-ip-denied"]["sourceIp"] = OWNER_IP
    elif mutate == "off-ip-allowed":
        rows["off-ip-denied"]["httpStatus"] = 200
    elif mutate == "anonymous-200":
        rows["anonymous-project-route"]["httpStatus"] = 200
    elif mutate == "not-signed-in":
        rows["owner-signed-in-read"]["signedIn"] = False
    elif mutate == "other-host":
        rows["health"]["host"] = "ca-textvideo-api-dev.example.eastus.azurecontainerapps.io"
    elif mutate == "job-not-complete":
        rows["studio-job-complete"]["jobState"] = "queued"
    elif mutate == "download-other-job":
        rows["studio-download"]["jobId"] = "job-2"
    elif mutate == "studio-old":
        s["studioOrigin"] = SNAPSHOT["studioOrigin"]
    elif mutate == "missing":
        s["rows"] = [r for r in s["rows"] if r["name"] != "off-ip-denied"]
    else:
        s["rows"].append(dict(rows["health"]))
    with pytest.raises(m.Refused):
        m.verify_smoke(plan, r_full(plan), s)


# ================================================================ public off and probes (M2)
def test_public_off_needs_disabled_access_and_a_closed_old_path(plan):
    assert r_public_off(plan)["observedAtUtc"] == OBSERVED
    for mutate in ("storage", "bypass", "classE", "ingress", "trigger", "running"):
        cap = public_off_capture(plan)
        now = cap["readback"]
        if mutate == "storage":
            now["storage"]["publicNetworkAccess"] = "Enabled"
        elif mutate == "bypass":
            now["registry"]["networkRuleBypassOptions"] = "AzureServices"
        elif mutate == "classE":
            now["storage"]["networkRuleSet"] = {"defaultAction": "Deny"}
        elif mutate == "ingress":
            now["oldApi"]["ingress"] = {"external": True}
        elif mutate == "trigger":
            now["oldJobs"][OLD_JOB] = EVENT_TRIGGER
        else:
            cap["executions"][OLD_JOB][0]["properties"]["status"] = "Running"
        with pytest.raises(m.Refused):
            m.verify_public_off(plan, r_smoke(plan), SNAP_BYTES, cap)


PROBE_EXEC = None


def probe(plan):
    exec_id = plan["probeJob"] + "/executions/caj-textvideo-r4-probe-abc"
    rows = []
    for g in m.ENDPOINT_GROUPS:
        for f in m.FQDNS[g]:
            rows.append({"kind": "dns", "dependency": g, "fqdn": f, "resolvedIp": ip(g), "execution": exec_id})
    for who, dep, op in m.REQUIRED_INSIDE:
        rows.append({"kind": "op", "outcome": "ok", "identity": who, "dependency": dep, "operation": op,
                     "fqdn": m._probe_host(dep, op), "resolvedIp": ip(dep), "peerIp": ip(dep),
                     "httpStatus": 401 if dep == "vault" else 200, "execution": exec_id})
    for who, dep, op in m.REQUIRED_DENIED:
        rows.append({"kind": "op", "outcome": "denied", "identity": who, "dependency": dep, "operation": op,
                     "fqdn": m._probe_host(dep, op), "resolvedIp": ip(dep), "peerIp": ip(dep), "httpStatus": 403,
                     "errorCode": "AuthorizationPermissionMismatch", "execution": exec_id})
    return {"runId": RUN, "results": rows, "execution": {"id": exec_id, "status": "Succeeded",
                                                         "startTimeUtc": "2026-12-04T11:05:00Z"}}


def outside():
    deny = {"blob": {"httpStatus": 403, "errorCode": "AuthorizationFailure"},
            "table": {"httpStatus": 403, "errorCode": "AuthorizationFailure"},
            "queue": {"httpStatus": 403, "errorCode": "AuthorizationFailure"},
            "vault": {"httpStatus": 403, "innerErrorCode": "ForbiddenByFirewall"},
            "registry": {"errorCode": "DENIED", "message": "client with IP '1.2.3.4' is not allowed access"}}
    before, after = [], []
    for dep in m.ENDPOINT_GROUPS:
        ident = "anonymous" if dep in ("queue", "vault") else "scott"
        base = {"dependency": dep, "command": f"cmd-{dep}", "identity": ident, "fixture": f"fixture-{dep}"}
        before.append(dict(base, outcome="reached" if ident == "anonymous" else "ok",
                           httpStatus=401 if ident == "anonymous" else 200, atUtc="2026-12-04T10:30:00Z"))
        after.append(dict(base, outcome="denied", atUtc="2026-12-04T11:10:00Z", **deny[dep]))
    return {"runId": RUN, "before": before, "after": after}


def probe_args(plan):
    return r_full(plan), r_smoke(plan), r_public_off(plan)


def test_probe_passes_and_labels_reachability_only_pairs(plan):
    out = m.verify_probe(plan, *probe_args(plan), probe(plan), outside())
    assert out["outsidePairs"]["queue"].startswith("reachability only")
    assert out["outsidePairs"]["blob"] == "authenticated network denial"


@pytest.mark.parametrize("mutate", ["401-baseline", "no-data-host", "data-host-on-login", "duplicate-row",
                                    "other-execution", "probe-before-step7", "probe-failed", "after-before-step7",
                                    "before-after-step7", "fixture-differs", "inside-401", "peer-other-nic",
                                    "missing-dns", "rbac-as-network", "registry-no-ip-text", "command-differs",
                                    "extra-inside"])
def test_probe_refuses(plan, mutate):
    p, o = probe(plan), outside()
    rows = p["results"]
    if mutate == "401-baseline":  # verdict M2 reproduction: an authenticated 401 is not a baseline success
        o["before"][0]["httpStatus"] = 401
    elif mutate == "no-data-host":  # verdict M2: the ACR data host was resolved but never connected to
        p["results"] = [r for r in rows if r.get("operation") != "pull-blob"]
    elif mutate == "data-host-on-login":
        r = next(r for r in rows if r.get("operation") == "pull-blob")
        r["fqdn"] = m.LOGIN_HOST
    elif mutate == "duplicate-row":
        rows.append(dict(next(r for r in rows if r.get("operation") == "send")))
    elif mutate == "other-execution":
        rows[-1]["execution"] = plan["probeJob"] + "/executions/other"
    elif mutate == "probe-before-step7":
        p["execution"]["startTimeUtc"] = "2026-12-04T10:55:00Z"
    elif mutate == "probe-failed":
        p["execution"]["status"] = "Failed"
    elif mutate == "after-before-step7":
        o["after"][0]["atUtc"] = "2026-12-04T10:59:00Z"
    elif mutate == "before-after-step7":
        o["before"][0]["atUtc"] = "2026-12-04T11:01:00Z"
    elif mutate == "fixture-differs":
        o["after"][0]["fixture"] = "another-blob"
    elif mutate == "inside-401":
        next(r for r in rows if r.get("operation") == "send")["httpStatus"] = 401
    elif mutate == "peer-other-nic":
        next(r for r in rows if r["kind"] == "op" and r["dependency"] == "blob")["peerIp"] = ip("table")
    elif mutate == "missing-dns":
        p["results"] = [r for r in rows if not (r["kind"] == "dns" and r["fqdn"] == m.DATA_HOST)]
    elif mutate == "rbac-as-network":
        o["after"][0] = dict(o["after"][0], errorCode="AuthorizationPermissionMismatch")
    elif mutate == "registry-no-ip-text":
        o["after"][4] = dict(o["after"][4], message="denied: requested access to the resource is denied")
    elif mutate == "command-differs":
        o["after"][0]["command"] = "a different command"
    else:
        rows.append(dict(next(r for r in rows if r.get("operation") == "send"), operation="send-extra"))
    with pytest.raises(m.Refused):
        m.verify_probe(plan, *probe_args(plan), p, o)


def test_probe_needs_full_smoke_and_step7_receipts(plan):
    full, sm, off = probe_args(plan)
    with pytest.raises(m.Refused, match="verify-full"):
        m.verify_probe(plan, r_network(plan), sm, off, probe(plan), outside())
    with pytest.raises(m.Refused, match="verify-smoke"):
        m.verify_probe(plan, full, full, off, probe(plan), outside())
    with pytest.raises(m.Refused, match="verify-public-off"):
        m.verify_probe(plan, full, sm, sm, probe(plan), outside())


# ================================================================ H3: quiesce and restore chain
def quiesce_capture(plan, running=False, ingress=None):
    api = arm(plan["apps"]["api"], "containerApp", {"configuration": {"ingress": ingress}})
    jobs = {rid: arm(rid, "job", {"configuration": {"triggerType": "Manual"}})
            for rid in (plan["apps"]["worker"], plan["probeJob"])}
    reads = {plan["apps"]["api"]: rb(200, body=api)}
    reads.update({rid: rb(200, body=body) for rid, body in jobs.items()})
    status = "Running" if running else "Succeeded"
    executions = {rid: [arm(f"{rid}/executions/e1", "execution", {"status": status}, False)] for rid in jobs}
    return {"observedAtUtc": "2026-12-04T12:00:00Z", "apps": reads, "executions": executions,
            "windowGroupReadback": rb(200, body=arm(plan["windowGroup"], "group", {}))}


def r_quiesce(plan):
    return stamp(m.verify_quiesce(plan, quiesce_capture(plan)))


def restore_capture(plan, stage, **receipts):
    now = copy.deepcopy(SNAPSHOT)
    del now["oldEnvironmentJobInventory"]
    if stage in ("public-restored", "old-path-proven", "studio-restored"):
        now["registry"]["sku"] = "Premium"
    cap = {"stage": stage, "readback": now,
           "oldPathProof": {"health": "ok", "signedInJobRead": "ok", "ownerBlobRead": "ok"}}
    if stage == "public-restored":
        now["oldApi"]["ingress"] = None
    if stage == "old-path-proven":
        now["studioOrigin"] = f"https://{FQDN}"
    cap.update(receipts)
    return cap


def old_path_kw(plan, public, forward=None):
    return {"writer": quiesce_capture(plan), "publicReceipt": public,
            "forwardReceipt": forward if forward is not None else r_public_off(plan)}


def r_restore(plan, stage):
    chain = {}
    if stage in ("old-path-proven", "studio-restored", "acr-sku-restored"):
        public = stamp(m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "public-restored")))
        old = stamp(m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "old-path-proven", **old_path_kw(plan, public))))
        if stage == "old-path-proven":
            return old
        studio = stamp(m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "studio-restored", oldPathReceipt=old)))
        if stage == "studio-restored":
            return studio
        chain["studioReceipt"] = studio
    return stamp(m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, stage, **chain)))


@pytest.mark.parametrize("stage", m.RESTORE_STAGES)
def test_restore_passes_per_stage_through_the_chain(plan, stage):
    assert r_restore(plan, stage)["check"] == f"restore ({stage})"


def test_q2a_quiesce_fails_after_public_access_closed(plan):
    """Q2 (a): a writer that can't be fenced never blocks restoring public access, keeps old intake fenced,
    and blocks teardown; once it is fenced, recovery continues to the old path."""
    with pytest.raises(m.Refused, match="still running"):
        m.verify_quiesce(plan, quiesce_capture(plan, running=True))
    with pytest.raises(m.Refused, match="ingress is not closed"):
        m.verify_quiesce(plan, quiesce_capture(plan, ingress={"external": True}))
    public = stamp(m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "public-restored")))
    assert public["result"] == "PASS"  # shared network restored independently of quiesce
    kw = old_path_kw(plan, public)
    kw["writer"] = quiesce_capture(plan, running=True)  # old intake stays fenced while the writer runs
    with pytest.raises(m.Refused, match="still running"):
        m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "old-path-proven", **kw))
    with pytest.raises(m.Refused, match="studio-restored"):  # teardown cannot start
        m.teardown_ready(plan, stamp(m.preflight(plan, pre_capture(plan))), public, tear_capture(plan))
    old = m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "old-path-proven", **old_path_kw(plan, public)))
    assert old["result"] == "PASS"


def test_old_path_rereads_the_writer_after_the_newest_forward_stage(plan):  # pre-review item 1
    """A quiesce read taken before the apps existed (all 404) can't stand in for a fence of the live writer."""
    public = stamp(m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "public-restored")))
    kw = old_path_kw(plan, public)
    kw["writer"] = dict(quiesce_capture(plan), observedAtUtc="2026-12-04T08:30:00Z",
                        apps={rid: rb(404, "ResourceNotFound") for rid in quiesce_capture(plan)["apps"]},
                        executions={})
    with pytest.raises(m.Refused, match="older than the newest forward stage"):
        m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "old-path-proven", **kw))
    kw = old_path_kw(plan, public)
    del kw["forwardReceipt"]  # the newest forward receipt is required (item 2)
    with pytest.raises(m.Refused, match="forwardReceipt"):
        m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "old-path-proven", **kw))


def test_studio_cannot_be_restored_before_the_old_path_is_proven(plan):  # H3, pre-review item 2
    public = stamp(m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "public-restored")))
    for forward in (r_smoke(plan), r_public_off(plan)):
        cap = restore_capture(plan, "old-path-proven", **old_path_kw(plan, public, forward))
        cap["readback"]["studioOrigin"] = SNAPSHOT["studioOrigin"]  # switched back before the proof
        with pytest.raises(m.Refused, match="before the old path was proven"):
            m.verify_restore(plan, SNAP_BYTES, cap)
    # A run that stopped before verify-smoke never switched Studio: the old origin is expected.
    cap = restore_capture(plan, "old-path-proven", **old_path_kw(plan, public, r_roles(plan)))
    cap["readback"]["studioOrigin"] = SNAPSHOT["studioOrigin"]
    assert m.verify_restore(plan, SNAP_BYTES, cap)["result"] == "PASS"
    with pytest.raises(m.Refused, match="oldPathReceipt"):
        m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "studio-restored"))


def test_recovery_finishes_when_the_window_group_was_never_created(plan):  # pre-review item 7
    gone = {rid: rb(404, "ResourceGroupNotFound") for rid in quiesce_capture(plan)["apps"]}
    cap = dict(quiesce_capture(plan), apps=gone, executions={})
    with pytest.raises(m.Refused, match="state unknown"):  # the group still exists: not proof
        m.verify_quiesce(plan, cap)
    cap["windowGroupReadback"] = rb(404, "ResourceGroupNotFound")
    assert m.verify_quiesce(plan, cap)["result"] == "PASS"


def test_old_path_proof_and_route_flag(plan):  # M3
    public = stamp(m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "public-restored")))
    kw = old_path_kw(plan, public)
    cap = restore_capture(plan, "old-path-proven", **kw)
    cap["oldPathProof"]["ownerBlobRead"] = "n/a-route-off"  # the snapshot shows the route ON
    with pytest.raises(m.Refused, match="ownerBlobRead"):
        m.verify_restore(plan, SNAP_BYTES, cap)
    off = copy.deepcopy(SNAPSHOT)
    off["oldApi"]["routeFlags"]["ENABLE_VIDEO_DOWNLOADS"] = "false"
    off_bytes = json.dumps(off).encode()
    p2 = m.build_plan(SUB, END, inputs(snapshot_bytes=off_bytes), run_id=RUN, now=NOW)
    p2_public = stamp(m.verify_restore(p2, off_bytes, restore_capture(p2, "public-restored")))
    cap = restore_capture(p2, "old-path-proven", **old_path_kw(p2, p2_public, r_smoke(p2)))
    cap["readback"]["oldApi"]["routeFlags"]["ENABLE_VIDEO_DOWNLOADS"] = "false"
    cap["oldPathProof"]["ownerBlobRead"] = "n/a-route-off"
    assert m.verify_restore(p2, off_bytes, cap)["result"] == "PASS"
    cap = restore_capture(plan, "old-path-proven", **kw)
    cap["oldPathProof"]["signedInJobRead"] = "failed"
    with pytest.raises(m.Refused, match="signedInJobRead"):
        m.verify_restore(plan, SNAP_BYTES, cap)


@pytest.mark.parametrize("mutate", ["missing-job", "extra-job", "null-config", "vague-trigger", "inventory-differs",
                                    "route-flags-missing"])
def test_restore_refuses_missing_or_unproven_state(plan, mutate):  # M3
    snap = copy.deepcopy(SNAPSHOT)
    other = f"{RG_DEV}/providers/Microsoft.App/jobs/caj-other"
    if mutate == "null-config":  # verdict M3 reproduction
        snap["oldJobs"][OLD_JOB] = None
    elif mutate == "vague-trigger":
        snap["oldJobs"][OLD_JOB] = {"triggerType": "Event"}
    elif mutate == "inventory-differs":
        snap["oldEnvironmentJobInventory"] = [OLD_JOB.lower(), other.lower()]
    elif mutate == "route-flags-missing":
        snap["oldApi"]["routeFlags"] = {}
    sb = json.dumps(snap).encode()
    p = m.build_plan(SUB, END, inputs(snapshot_bytes=sb), run_id=RUN, now=NOW)
    cap = restore_capture(p, "public-restored")
    if mutate == "missing-job":
        cap = restore_capture(p, "studio-restored", oldPathReceipt=stamp({"result": "PASS",
                                                                           "check": "restore (old-path-proven)"}))
        cap["readback"]["oldJobs"] = {}
    elif mutate == "extra-job":
        cap = restore_capture(p, "studio-restored", oldPathReceipt=stamp({"result": "PASS",
                                                                           "check": "restore (old-path-proven)"}))
        cap["readback"]["oldJobs"][other] = EVENT_TRIGGER
    with pytest.raises(m.Refused):
        m.verify_restore(p, sb, cap)


def test_restore_refuses_tampered_snapshot(plan):
    with pytest.raises(m.Refused, match="digest"):
        m.verify_restore(plan, SNAP_BYTES + b" ", restore_capture(plan, "public-restored"))
    cap = restore_capture(plan, "public-restored")
    cap["readback"]["storage"]["publicNetworkAccess"] = "Disabled"
    with pytest.raises(m.Refused, match="storage.publicNetworkAccess"):
        m.verify_restore(plan, SNAP_BYTES, cap)


# ================================================================ teardown (H2, M5)
def tear_capture(plan):
    full = full_capture(plan)
    out = {"windowGroupReadback": rb(200, body=arm(plan["windowGroup"], "group", {})),
           "platformGroupReadback": rb(200, body=dict(arm(plan["platformGroup"], "group", {}, False),
                                                      managedBy=plan["top"]["environment"])),
           "identities": identities(plan),
           "groupResources": full["groupResources"] + [{"id": l, "tags": tags()} for l in plan["links"].values()],
           "nics": full["nics"], "children": full["children"],
           "principalInventory": {"api": flat(plan, "api"), "worker": flat(plan, "worker")},
           "tableCreateRecord": r_roles(plan), "outsideReadback": {}}
    for k, g in plan["grants"].items():
        out["outsideReadback"][g["id"]] = rb(200, body=grant_get(plan, k))
    out["outsideReadback"].update(data_scope_reads(plan))
    return out


@pytest.fixture()
def studio(plan):
    return r_restore(plan, "studio-restored")


def tear_receipt(plan, pre, studio, cap=None):
    return stamp(m.teardown_ready(plan, pre, studio, cap or tear_capture(plan)))


def test_teardown_ready_orders_owned_deletions(plan, pre, studio):
    out = m.teardown_ready(plan, pre, studio, tear_capture(plan))
    order = out["deleteInOrder"]
    assert order[-1] == plan["windowGroup"] and len(order) == 12
    assert all("/roleAssignments/" in x for x in order[:8])
    assert out["identityStatus"] == PIDS


def test_teardown_holds_on_grant_assigned_to_another_principal(plan, pre, studio):
    """Verdict H2 reproduction: a planned grant's principal changed, run description kept, and the grant
    removed from the original principal's inventory."""
    cap = tear_capture(plan)
    rid = plan["grants"]["apiTable"]["id"]
    cap["outsideReadback"][rid] = rb(200, body=grant_get(plan, "apiTable", principal="eeeeeeee-0000-0000-0000-000000000009"))
    cap["principalInventory"]["api"] = [x for x in cap["principalInventory"]["api"] if x["id"] != rid]
    with pytest.raises(m.Refused, match="HOLD"):
        m.teardown_ready(plan, pre, studio, cap)


def test_teardown_holds_on_empty_lists_while_identities_are_present(plan, pre, studio):
    """Verdict H2 reproduction: empty resource and child lists despite exact GETs showing both identities."""
    cap = tear_capture(plan)
    cap["groupResources"] = []
    cap["children"] = {"parents": {p: rb(404, "ResourceNotFound") for p in m._parents(plan)},
                       "subnets": {}, "links": {}, "recordSets": {}, "zoneGroups": {}}
    with pytest.raises(m.Refused, match="listing disagree"):
        m.teardown_ready(plan, pre, studio, cap)


def test_teardown_holds_when_a_present_parent_has_no_complete_child_listing(plan, pre, studio):
    cap = tear_capture(plan)
    del cap["children"]["links"][plan["zones"]["blob"]]
    with pytest.raises(m.Refused, match="no complete links listing"):
        m.teardown_ready(plan, pre, studio, cap)


def test_teardown_holds_on_owned_grant_missing_from_inventory(plan, pre, studio):  # H2 equality
    cap = tear_capture(plan)
    cap["principalInventory"]["worker"] = flat(plan, "worker")[1:]
    with pytest.raises(m.Refused, match="missing from worker"):
        m.teardown_ready(plan, pre, studio, cap)


def test_teardown_holds_on_unplanned_grant_held_by_window_identity(plan, pre, studio):
    cap = tear_capture(plan)
    cap["principalInventory"]["worker"].append({"id": plan["protected"]["jobsTable"] +
                                                "/providers/Microsoft.Authorization/roleAssignments/late",
                                                "principalId": WORKER_PID})
    with pytest.raises(m.Refused, match="unplanned grant"):
        m.teardown_ready(plan, pre, studio, cap)


@pytest.mark.parametrize("mutate", ["grant-condition", "grant-role", "grant-scope", "grant-description",
                                    "grant-type", "queue-run", "container-code", "table-no-record", "table-no-name",
                                    "group-body-id", "group-type", "group-403", "platform-id", "platform-managed",
                                    "grant-500", "nic-owner", "untagged-resource", "identity-other-run"])
def test_teardown_holds_on_contradictory_ownership(plan, pre, studio, mutate):
    cap = tear_capture(plan)
    o = cap["outsideReadback"]
    gp = o[plan["grants"]["apiTable"]["id"]]["body"]["properties"]
    if mutate == "grant-condition":
        gp["condition"] = "@Resource[x]"
    elif mutate == "grant-role":
        gp["roleDefinitionId"] = gp["roleDefinitionId"].replace(m.TABLE_CONTRIBUTOR, m.BLOB_CONTRIBUTOR)
    elif mutate == "grant-scope":
        gp["scope"] = plan["protected"]["jobsTable"]
    elif mutate == "grant-description":
        gp["description"] = "someone else's grant"
    elif mutate == "grant-type":
        o[plan["grants"]["apiTable"]["id"]]["body"]["type"] = "Microsoft.Authorization/roleDefinitions"
    elif mutate == "queue-run":
        o[plan["dataScopes"]["queue"]]["body"]["properties"]["metadata"]["a18Run"] = "ffffffffffff"
    elif mutate == "container-code":
        o[plan["dataScopes"]["container"]] = rb(404, "ResourceNotFound")
    elif mutate == "table-no-record":  # verdict H2: the metadata-free table needs an exact-ID create record
        del cap["tableCreateRecord"]
    elif mutate == "table-no-name":
        o[plan["dataScopes"]["table"]]["body"]["properties"] = {}
    elif mutate == "group-body-id":
        cap["windowGroupReadback"]["body"]["id"] = "/subscriptions/x/resourceGroups/rg-textvideo-r4-window-copy"
    elif mutate == "group-type":
        cap["windowGroupReadback"]["body"]["type"] = "Microsoft.Resources/deployments"
    elif mutate == "group-403":
        cap["windowGroupReadback"] = rb(403, "AuthorizationFailed")
    elif mutate == "platform-id":  # verdict H2: the platform group body ID is checked
        cap["platformGroupReadback"]["body"]["id"] = f"/subscriptions/{SUB}/resourceGroups/rg-other"
    elif mutate == "platform-managed":
        cap["platformGroupReadback"]["body"]["managedBy"] = "/subscriptions/x/other-env"
    elif mutate == "grant-500":
        o[plan["grants"]["apiTable"]["id"]] = rb(500, "InternalServerError")
    elif mutate == "nic-owner":
        cap["nics"][plan["nics"]["blob"]]["properties"]["privateEndpoint"]["id"] = "/subscriptions/x/pe-other"
    elif mutate == "untagged-resource":
        next(r for r in cap["groupResources"] if "/networkInterfaces/" not in r["id"])["tags"] = {}
    else:
        cap["identities"][plan["top"]["apiIdentity"]]["body"]["tags"] = tags(run="ffffffffffff")
    with pytest.raises(m.Refused, match="HOLD"):
        m.teardown_ready(plan, pre, studio, cap)


def test_table_owned_by_the_roles_deployment_create_operation(plan, pre, studio):  # H2
    cap = tear_capture(plan)
    op = f"{plan['deployments']['roles']}/operations/0A1B"
    cap["tableCreateRecord"] = arm(op, "operation", {"provisioningOperation": "Create", "provisioningState": "Succeeded",
                                                     "targetResource": {"id": plan["dataScopes"]["table"]}}, False)
    assert m.teardown_ready(plan, pre, studio, cap)["result"] == "PASS"
    cap["tableCreateRecord"]["properties"]["targetResource"]["id"] = plan["protected"]["jobsTable"]
    with pytest.raises(m.Refused, match="HOLD"):
        m.teardown_ready(plan, pre, studio, cap)


def test_partial_apply_without_identities_needs_proof_they_were_never_created(plan, pre, studio):  # M5
    cap = tear_capture(plan)
    cap["groupResources"] = []
    cap["children"] = {"parents": {p: rb(404, "ResourceNotFound") for p in m._parents(plan)},
                       "subnets": {}, "links": {}, "recordSets": {}, "zoneGroups": {}}
    cap["principalInventory"] = {"api": [], "worker": []}
    cap["identities"] = identities(plan, "absent")
    cap["platformGroupReadback"] = rb(404, "ResourceGroupNotFound")
    cap["outsideReadback"] = {rid: rb(404, code_for(rid)) for rid in outside_ids(plan)}
    del cap["tableCreateRecord"]
    with pytest.raises(m.Refused, match="neither its principal nor its absence is proven"):
        m.teardown_ready(plan, pre, studio, cap)
    # Proof 1: the window group holds no deployment at all (a complete listing).
    cap["windowDeployments"] = rb(200, body={"value": []})
    out = m.teardown_ready(plan, pre, studio, cap)
    assert out["deleteInOrder"] == [plan["windowGroup"]] and out["identityStatus"] == {
        "api": "never-created", "worker": "never-created"}
    # Pre-review item 6: a lone DeploymentNotFound, an incomplete listing, or a deployment under
    # another name is not proof.
    for listing in (rb(404, "DeploymentNotFound"), rb(200, body={"value": [], "nextLink": "https://more"}),
                    rb(200, body={"value": [arm(f"{plan['windowGroup']}/providers/Microsoft.Resources/deployments/"
                                                "private-network", "Microsoft.Resources/deployments",
                                                {"provisioningState": "Succeeded"}, False)]})):
        cap["windowDeployments"] = listing
        with pytest.raises(m.Refused, match="HOLD"):
            m.teardown_ready(plan, pre, studio, cap)
    # Proof 2: only the pinned network deployment, terminal, whose complete operations never target it.
    net = plan["deployments"]["network"]
    cap["windowDeployments"] = rb(200, body={"value": [arm(net, "Microsoft.Resources/deployments",
                                                           {"provisioningState": "Failed"}, False)]})
    cap["networkDeploymentOperations"] = rb(200, body={"value": [arm(
        f"{net}/operations/1", "operation", {"targetResource": {"id": plan["top"]["nat"]}}, False)]})
    assert m.teardown_ready(plan, pre, studio, cap)["identityStatus"]["api"] == "never-created"
    cap["networkDeploymentOperations"]["body"]["value"].append(arm(
        f"{net}/operations/2", "operation", {"targetResource": {"id": plan["top"]["apiIdentity"]}}, False))
    with pytest.raises(m.Refused, match="api: absent"):
        m.teardown_ready(plan, pre, studio, cap)
    cap["windowDeployments"]["body"]["value"][0]["properties"]["provisioningState"] = "Running"
    cap["networkDeploymentOperations"]["body"]["value"].pop()
    with pytest.raises(m.Refused, match="HOLD"):  # still running: not proof
        m.teardown_ready(plan, pre, studio, cap)


def test_q2b_restart_after_identity_deletion(plan, pre, studio):
    """Q2 (b): the first teardown-ready persists the principals; grants, scopes and the group are deleted;
    a restart reads ResourceGroupNotFound for the identities (corroborated by the absent group), takes the
    principals from the persisted receipt, and verify-gone completes the reconciliation."""
    first = tear_receipt(plan, pre, studio)
    cap = tear_capture(plan)
    cap["windowGroupReadback"] = rb(404, "ResourceGroupNotFound")
    cap["platformGroupReadback"] = rb(404, "ResourceGroupNotFound")
    cap["identities"] = identities(plan, "absent", code="ResourceGroupNotFound")
    cap["groupResources"] = []
    cap["children"] = {"parents": {p: rb(404, "ResourceGroupNotFound") for p in m._parents(plan)},
                       "subnets": {}, "links": {}, "recordSets": {}, "zoneGroups": {}}
    cap["outsideReadback"] = {rid: rb(404, code_for(rid)) for rid in outside_ids(plan)}
    cap["principalInventory"] = {"api": [], "worker": []}
    with pytest.raises(m.Refused, match="neither its principal nor its absence"):  # no record: unknown
        m.teardown_ready(plan, pre, studio, cap)
    cap["principalRecord"] = first
    second = stamp(m.teardown_ready(plan, pre, studio, cap))
    assert second["deleteInOrder"] == [] and second["identityStatus"] == PIDS
    assert m.verify_gone(plan, pre, second, gone_capture(plan))["result"] == "PASS"
    cap["principalInventory"]["api"] = flat(plan, "api")[:1]  # a grant survived somewhere else: HOLD
    with pytest.raises(m.Refused, match="HOLD"):
        m.teardown_ready(plan, pre, studio, cap)


def test_resource_group_not_found_identity_needs_an_absent_group(plan, pre, studio):  # M5
    cap = tear_capture(plan)
    cap["identities"] = identities(plan, "absent", code="ResourceGroupNotFound")  # but the group exists
    with pytest.raises(m.Refused, match="state unknown"):
        m.teardown_ready(plan, pre, studio, cap)


def test_principal_record_that_disagrees_with_the_get_holds(plan, pre, studio):
    cap = tear_capture(plan)
    rec = r_network(plan)
    rec["principals"] = {"api": "bbbbbbbb-0000-0000-0000-000000000009", "worker": WORKER_PID}
    cap["principalRecord"] = rec
    with pytest.raises(m.Refused, match="differs from the persisted record"):
        m.teardown_ready(plan, pre, studio, cap)


def test_grant_gone_under_missing_parent_is_absent(plan, pre, studio):  # L1: one rule
    cap = tear_capture(plan)
    rid = plan["grants"]["apiTable"]["id"]
    cap["outsideReadback"][rid] = rb(404, "ParentResourceNotFound")
    cap["principalInventory"]["api"] = [x for x in cap["principalInventory"]["api"] if x["id"] != rid]
    out = m.teardown_ready(plan, pre, studio, cap)
    assert rid.lower() in out["alreadyAbsent"]


def test_teardown_needs_preflight_codes_and_the_studio_restored_receipt(plan, pre, studio):
    bad = dict(pre, notFoundCodes={k: v for k, v in list(pre["notFoundCodes"].items())[1:]})
    with pytest.raises(m.Refused, match="pinned not-found code"):
        m.teardown_ready(plan, bad, studio, tear_capture(plan))
    with pytest.raises(m.Refused, match="studio-restored"):
        m.teardown_ready(plan, pre, r_restore(plan, "old-path-proven"), tear_capture(plan))


# ================================================================ gone / complete
def gone_capture(plan, watchers=()):
    shared = [rid for name, rid in plan["protected"].items() if name != "sharedGroup"] + [OLD_JOB]
    return {"groups": groups("rg-textvideo-dev"), "identities": identities(plan, "absent", "ResourceGroupNotFound"),
            "outsideReadback": {rid: rb(404, code_for(rid)) for rid in outside_ids(plan)},
            "principalInventory": {"api": [], "worker": []},
            "connections": connections(plan, include_window=False), "protectedInventory": shared,
            "watchers": [{"id": w, "location": "eastus"} for w in watchers]}


def test_verify_gone_passes_and_reports_new_watchers(plan, pre, studio):
    w = "/subscriptions/x/resourceGroups/NetworkWatcherRG/providers/Microsoft.Network/networkWatchers/NW_eastus"
    out = m.verify_gone(plan, pre, tear_receipt(plan, pre, studio), gone_capture(plan, watchers=[w]))
    assert out["networkWatchersCreatedDuringWindow"] == [w.lower()]


@pytest.mark.parametrize("mutate", ["group", "code", "grant-code", "inventory", "connection", "protected", "rollback",
                                    "shared", "identity"])
def test_verify_gone_refuses_each_leftover(plan, pre, studio, mutate):
    cap = gone_capture(plan)
    if mutate == "group":
        cap["groups"] += groups("rg-textvideo-r4-window-infra")
    elif mutate == "code":  # data scopes keep their exact preflight code
        cap["outsideReadback"][plan["dataScopes"]["queue"]] = rb(404, "ResourceNotFound")
    elif mutate == "grant-code":  # L1: the one grant rule, not any 404
        cap["outsideReadback"][plan["grants"]["apiTable"]["id"]] = rb(404, "TableNotFound")
    elif mutate == "inventory":
        cap["principalInventory"]["api"] = flat(plan, "api")[:1]
    elif mutate == "connection":
        cap["connections"] = connections(plan)
    elif mutate == "protected":
        cap["protectedInventory"] = [x for x in cap["protectedInventory"] if "r3-evidence" not in x]
    elif mutate == "rollback":
        cap["protectedInventory"].remove(OLD_JOB)
    elif mutate == "shared":
        cap["groups"] = []
    else:
        cap["identities"] = identities(plan)
    with pytest.raises(m.Refused):
        m.verify_gone(plan, pre, tear_receipt(plan, pre, studio), cap)


def test_complete_needs_restore_gone_and_full_evidence(plan):
    restore = stamp({"result": "PASS", "check": "restore (acr-sku-restored)"})
    gone = stamp({"result": "PASS", "check": "verify-gone"})
    evidence = {"result": "PASS", "runId": RUN, "stage": "after-teardown", "filesMatched": 68,
                "manifestSha256": m.EVIDENCE_MANIFEST}
    assert m.complete(plan, restore, gone, evidence)["clear"] == "CLEANUP-PENDING.txt"
    with pytest.raises(m.Refused, match="Evidence"):
        m.complete(plan, restore, gone, dict(evidence, filesMatched=67))
    with pytest.raises(m.Refused, match="restore"):
        m.complete(plan, dict(restore, check="restore (studio-restored)"), gone, evidence)


# ================================================================ CLI (M4)
def run(*args):
    return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], capture_output=True, text=True, timeout=60)


def write(tmp_path, name, value):
    path = tmp_path / name
    path.write_bytes(value if isinstance(value, bytes) else json.dumps(value).encode())
    return str(path)


def test_cli_hashes_the_bytes_it_parsed_and_refuses_cleanly(tmp_path, plan):
    plan_file = write(tmp_path, "plan.json", plan)
    cap = write(tmp_path, "cap.json", pre_capture(plan))
    ok = run("preflight", plan_file, cap)
    out = json.loads(ok.stdout)
    assert ok.returncode == 0 and out["planSha256"] == hashlib.sha256(pathlib.Path(plan_file).read_bytes()).hexdigest()
    assert out["inputSha256"] == [hashlib.sha256(pathlib.Path(cap).read_bytes()).hexdigest()] and out["runId"] == RUN
    missing = run("preflight", plan_file, str(tmp_path / "missing.json"))
    assert missing.returncode == 1 and json.loads(missing.stdout)["result"] == "REFUSED"
    assert run("preflight", plan_file).returncode == 2
    inp = write(tmp_path, "inputs.json", inputs())
    soon = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fresh = run("plan", SUB, soon, inp)
    assert fresh.returncode == 0 and len(json.loads(fresh.stdout)["runId"]) == 12


def test_cli_walks_the_stages_and_chains_receipts(tmp_path, plan):
    """Q1 over the CLI: each stage consumes the previous stage's real receipt file."""
    plan_file = write(tmp_path, "plan.json", plan)
    tpl, par = write(tmp_path, "net.bicep", TPL), write(tmp_path, "net.json", PAR)
    rtpl, rpar = write(tmp_path, "roles.bicep", RTPL), write(tmp_path, "roles.json", RPAR)

    def step(name, *args):
        res = run(name, plan_file, *args)
        assert res.returncode == 0, res.stdout
        return write(tmp_path, f"{name}.receipt.json", json.loads(res.stdout))
    wn = step("check-whatif-network", write(tmp_path, "wn.json", network_whatif(plan)), tpl, par)
    net = step("verify-network", wn, tpl, par, write(tmp_path, "net-cap.json", network_capture(plan)))
    wr = step("check-whatif-roles", net, write(tmp_path, "wr.json", roles_whatif(plan)), rtpl, rpar)
    roles = step("verify-roles", net, wr, rtpl, rpar, write(tmp_path, "roles-cap.json", roles_capture(plan)))
    full = step("verify-full", roles, write(tmp_path, "full-cap.json", full_capture(plan)))
    step("verify-smoke", full, write(tmp_path, "smoke.json", smoke(plan)))


@pytest.mark.parametrize("case", ["missing", "mismatched", "nested-missing", "nested-mismatched"])
def test_cli_requires_plan_digest_on_every_receipt(tmp_path, plan, case):  # M4
    plan_file = write(tmp_path, "plan.json", plan)
    sha = hashlib.sha256(pathlib.Path(plan_file).read_bytes()).hexdigest()
    pre = dict(stamp(m.preflight(plan, pre_capture(plan))), planSha256=sha)
    studio = dict(r_restore(plan, "studio-restored"), planSha256=sha)
    cap = tear_capture(plan)
    cap["tableCreateRecord"] = dict(cap["tableCreateRecord"], planSha256=sha)
    if case == "missing":  # verdict M4 reproduction: a receipt without planSha256
        del pre["planSha256"]
    elif case == "mismatched":
        studio["planSha256"] = "0" * 64
    elif case == "nested-missing":  # verdict M4: a nested principalRecord was outside the check
        cap["principalRecord"] = r_network(plan)
    else:
        cap["tableCreateRecord"]["planSha256"] = "f" * 64
    out = run("teardown-ready", plan_file, write(tmp_path, "pre.json", pre), write(tmp_path, "studio.json", studio),
              write(tmp_path, "cap.json", cap))
    assert out.returncode == 1 and "planSha256" in out.stdout
    if case == "nested-missing":  # with the digest it passes
        cap["principalRecord"] = dict(r_network(plan), planSha256=sha)
        ok = run("teardown-ready", plan_file, write(tmp_path, "pre.json", dict(pre, planSha256=sha)),
                 write(tmp_path, "studio.json", studio), write(tmp_path, "cap.json", cap))
        assert ok.returncode == 0, ok.stdout


def test_cli_complete_needs_the_digest_on_the_evidence_receipt(tmp_path, plan):  # M4
    plan_file = write(tmp_path, "plan.json", plan)
    sha = hashlib.sha256(pathlib.Path(plan_file).read_bytes()).hexdigest()
    restore = write(tmp_path, "r.json", stamp({"result": "PASS", "check": "restore (acr-sku-restored)", "planSha256": sha}))
    gone = write(tmp_path, "g.json", stamp({"result": "PASS", "check": "verify-gone", "planSha256": sha}))
    evidence = {"result": "PASS", "runId": RUN, "stage": "after-teardown", "filesMatched": 68,
                "manifestSha256": m.EVIDENCE_MANIFEST}
    assert run("complete", plan_file, restore, gone, write(tmp_path, "e.json", evidence)).returncode == 1
    assert run("complete", plan_file, restore, gone, write(tmp_path, "e.json", dict(evidence, planSha256=sha))
               ).returncode == 0


# ================================================================ pre-review of 138fe5e (round 3) regressions
@pytest.mark.parametrize("mutate", ["smoke-after-step7", "smoke-before-full", "bad-source-ip"])
def test_smoke_is_bounded_by_full_and_precedes_closing_the_old_route(plan, mutate):  # item 3
    if mutate == "smoke-after-step7":
        s = smoke(plan)
        for row in s["rows"]:
            row["atUtc"] = "2026-12-04T13:00:00Z"  # after the 11:00 step-7 read-back
        late = stamp(m.verify_smoke(plan, r_full(plan), s))
        with pytest.raises(m.Refused, match="before the old route was closed"):
            m.verify_public_off(plan, late, SNAP_BYTES, public_off_capture(plan))
        return
    s = smoke(plan)
    row = next(r for r in s["rows"] if r["name"] == "off-ip-denied")
    if mutate == "smoke-before-full":
        row["atUtc"] = "2026-12-04T09:00:00Z"
    else:
        row["sourceIp"] = "not-an-ip"
    with pytest.raises(m.Refused):
        m.verify_smoke(plan, r_full(plan), s)


@pytest.mark.parametrize("mutate", ["init-container", "volumes", "volume-mount", "extra-port", "worker-command",
                                    "worker-schedule-left", "worker-parallelism", "env-no-name", "revision-env",
                                    "revision-init", "api-command"])
def test_full_stage_closes_app_config_gaps(plan, mutate):  # item 4
    cap = full_capture(plan)
    api, worker = cap["apps"][plan["apps"]["api"]]["properties"], cap["apps"][plan["apps"]["worker"]]["properties"]
    if mutate == "init-container":
        api["template"]["initContainers"] = [{"image": "docker.io/evil/x:latest", "env": [{"name": "FAL_KEY", "value": "x"}]}]
    elif mutate == "volumes":
        api["template"]["volumes"] = [{"name": "v", "storageType": "EmptyDir"}]
    elif mutate == "volume-mount":
        api["template"]["containers"][0]["volumeMounts"] = [{"volumeName": "v", "mountPath": "/x"}]
    elif mutate == "extra-port":
        api["configuration"]["ingress"]["additionalPortMappings"] = [{"external": True, "targetPort": 9000}]
    elif mutate == "worker-command":
        worker["template"]["containers"][0]["command"] = ["sh", "-c", "curl http://example"]
    elif mutate == "worker-schedule-left":
        worker["configuration"]["scheduleTriggerConfig"] = {"cronExpression": "* * * * *"}
    elif mutate == "worker-parallelism":
        worker["configuration"]["manualTriggerConfig"]["parallelism"] = 5
    elif mutate == "env-no-name":
        api["template"]["containers"][0]["env"].append({"name": None, "value": "x"})
    elif mutate == "revision-env":
        cap["apiRevision"]["properties"]["template"]["containers"][0]["env"].append({"name": "X", "value": "y"})
    elif mutate == "revision-init":
        cap["apiRevision"]["properties"]["template"]["initContainers"] = [{"image": IMG_WORKER}]
    else:
        api["template"]["containers"][0]["command"] = ["sh"]
    with pytest.raises(m.Refused):
        m.verify_full(plan, r_roles(plan), cap)


@pytest.mark.parametrize("mutate", ["missing", "image", "system-identity", "one-identity", "secret", "trigger",
                                    "foreign-registry-identity", "fal-key", "untagged"])
def test_full_stage_verifies_the_probe_job(plan, mutate):  # item 5
    cap = full_capture(plan)
    probe_item = cap["probeJob"]
    pp = probe_item["properties"]
    if mutate == "missing":
        cap["groupResources"] = [r for r in cap["groupResources"] if r["id"] != plan["probeJob"]]
    elif mutate == "image":
        pp["template"]["containers"][0]["image"] = IMG_WORKER
    elif mutate == "system-identity":
        probe_item["identity"]["type"] = "SystemAssigned, UserAssigned"
    elif mutate == "one-identity":
        probe_item["identity"]["userAssignedIdentities"] = {plan["top"]["apiIdentity"]: {}}
    elif mutate == "secret":
        pp["configuration"]["secrets"] = [{"name": "s"}]
    elif mutate == "trigger":
        pp["configuration"]["triggerType"] = "Schedule"
    elif mutate == "foreign-registry-identity":
        pp["configuration"]["registries"][0]["identity"] = plan["protected"]["oldApiIdentity"]
    elif mutate == "fal-key":
        pp["template"]["containers"][0]["env"].append({"name": "FAL_KEY", "value": "x"})
    else:
        probe_item["tags"] = {}
    with pytest.raises(m.Refused):
        m.verify_full(plan, r_roles(plan), cap)


def test_premium_registry_rule_set_equals_the_basic_null(plan):  # item 8 (shape to confirm live)
    premium_default = {"defaultAction": "Allow", "ipRules": []}
    cap = public_off_capture(plan)
    cap["readback"]["registry"]["networkRuleSet"] = premium_default
    assert m.verify_public_off(plan, r_smoke(plan), SNAP_BYTES, cap)["result"] == "PASS"
    cap = restore_capture(plan, "public-restored")
    cap["readback"]["registry"]["networkRuleSet"] = premium_default
    assert m.verify_restore(plan, SNAP_BYTES, cap)["result"] == "PASS"
    cap["readback"]["registry"]["networkRuleSet"] = {"defaultAction": "Deny", "ipRules": []}
    with pytest.raises(m.Refused, match="networkRuleSet"):
        m.verify_restore(plan, SNAP_BYTES, cap)
