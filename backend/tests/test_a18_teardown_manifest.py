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
    return stamp(m.preflight(plan, SNAP_BYTES, pre_capture(plan)))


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


WS_CID = "dddddddd-0000-0000-0000-00000000000d"


def env_props(plan):
    return {"vnetConfiguration": {"infrastructureSubnetId": plan["subnets"]["cae"], "internal": False},
            "infrastructureResourceGroup": "rg-textvideo-r4-window-infra",
            "appLogsConfiguration": {"destination": "log-analytics", "logAnalyticsConfiguration": {"customerId": WS_CID}}}


def workspace(plan, cid=WS_CID):
    return arm(plan["protected"]["logAnalytics"], "Microsoft.OperationalInsights/workspaces", {"customerId": cid}, False)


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


def request(plan, name, tpl, par):
    return {"deploymentId": plan["deployments"][name], "mode": "Incremental",
            "templateSha256": hashlib.sha256(tpl).hexdigest(), "parametersSha256": hashlib.sha256(par).hexdigest()}


def network_whatif(plan, tpl=None, par=None):
    tpl, par = tpl if tpl is not None else TPL, par if par is not None else PAR
    changes = []
    for rid in plan["whatIfNetworkCreates"]:
        regional = "/privateDnsZones/" not in rid
        after = {"tags": tags(), "properties": {}, "location": "eastus" if regional else "global"}
        if rid == plan["vnetId"]:
            after["properties"] = {"addressSpace": {"addressPrefixes": [m.ADDRESS_SPACE]}, "subnets": subnets(plan)}
        elif rid == plan["top"]["environmentNsg"]:
            after["properties"] = {"securityRules": nsg_rules(m._env_nsg_rules(plan))}
        elif rid == plan["top"]["endpointNsg"]:
            after["properties"] = {"securityRules": nsg_rules(m._pe_nsg_rules())}
        elif rid == plan["top"]["environment"]:
            after["properties"] = dict(env_props(plan), workloadProfiles=[
                {"name": "Consumption", "workloadProfileType": "Consumption"}])
        elif rid == plan["top"]["nat"]:
            after.update(sku={"name": "Standard"}, properties={"publicIpAddresses": [{"id": plan["top"]["natIp"]}]})
        elif rid == plan["top"]["natIp"]:
            after.update(sku={"name": "Standard"}, properties={"publicIPAllocationMethod": "Static"})
        for g in m.ENDPOINT_GROUPS:
            if rid == plan["endpoints"][g]:
                after["properties"] = endpoint_props(plan, g, readback=False)
            if rid == plan["links"][g]:
                after["properties"] = {"virtualNetwork": {"id": plan["vnetId"]}, "registrationEnabled": False}
            if rid == plan["zoneGroups"][g]:
                after = {"properties": {"privateDnsZoneConfigs": [{"properties": {"privateDnsZoneId": plan["zones"][g]}}]}}
        changes.append({"changeType": "Create", "resourceId": rid, "after": after})
    return {"status": "Succeeded", "changes": changes, "request": request(plan, "network", tpl, par),
            "logAnalytics": workspace(plan)}


def ip(g):
    return f"10.40.4.{10 + m.ENDPOINT_GROUPS.index(g)}"


def record_ip(g, name):
    return ip(g)


def children(plan):
    out = {"parents": {}, "subnets": {}, "links": {}, "recordSets": {}, "zoneGroups": {}}
    out["parents"][plan["vnetId"]] = rb(200, body=arm(plan["vnetId"], "vnet", {"subnets": subnets(plan)}))
    out["subnets"][plan["vnetId"]] = [arm(s, "subnet", {}, False) for s in plan["subnets"].values()]
    for g in m.ENDPOINT_GROUPS:
        z, e = plan["zones"][g], plan["endpoints"][g]
        out["parents"][z] = rb(200, body=arm(z, "zone", {}))
        out["parents"][e] = rb(200, body=arm(e, "endpoint", {"networkInterfaces": [{"id": plan["nics"][g]}]}))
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
        props = {"metadata": tags()}
        if kind == "container":
            props["publicAccess"] = "None"
        if kind == "table":
            props = {"tableName": rid.rsplit("/", 1)[1]}
        out[rid] = rb(200, body=arm(rid, kind, props, False))
    return out


def network_capture(plan, stage="network"):
    return dict(_network_capture(plan, stage), **({"applyRequest": request(plan, "network", TPL, PAR)}
                                                  if stage == "network" else {}))


def _network_capture(plan, stage="network"):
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
           "endpoints": endpoints(plan), "nics": nics(plan), "connections": connections(plan),
           "logAnalytics": workspace(plan)}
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
                "external": True, "targetPort": 8000, "allowInsecure": False, "fqdn": FQDN, "transport": "Auto",
                "ipSecurityRestrictions": [{"name": "owner-only", "action": "Allow", "ipAddressRange": f"{OWNER_IP}/32"}],
                "corsPolicy": {"allowedOrigins": ["http://localhost:5173"], "allowCredentials": False,
                               "allowedMethods": ["GET", "POST", "PUT"],
                               "allowedHeaders": ["Authorization", "Content-Type"], "maxAge": 600}})
            props["template"]["scale"] = {"minReplicas": 0, "maxReplicas": 1}
            props.update(latestRevisionName="ca-textvideo-api-priv--r1", latestReadyRevisionName="ca-textvideo-api-priv--r1")
        else:
            config.update(triggerType="Manual", replicaRetryLimit=0, replicaTimeout=1200,
                          manualTriggerConfig={"parallelism": 1, "replicaCompletionCount": 1})
            props["template"]["containers"][0].update(command=["python"], args=["synthetic_worker_cli.py", "--once"])
        item = arm(plan["apps"][who], "containerApp" if who == "api" else "job", props)
        item["identity"] = {"type": "UserAssigned", "userAssignedIdentities": {ident: {}}}
        item["location"] = "eastus"
        out[plan["apps"][who]] = item
    return out


def probe_job(plan):
    ids = [plan["top"]["apiIdentity"], plan["top"]["workerIdentity"]]
    env = [e for e in env_vars(plan, "worker") if e["name"] != "AZURE_CLIENT_ID"]
    item = arm(plan["probeJob"], "job", {
        "environmentId": plan["top"]["environment"], "provisioningState": "Succeeded",
        "configuration": {"secrets": [], "triggerType": "Manual", "replicaRetryLimit": 0, "replicaTimeout": 1200,
                          "manualTriggerConfig": {"parallelism": 1, "replicaCompletionCount": 1},
                          "registries": [{"server": "acrtextvideo1794671698.azurecr.io", "identity": ids[1]}]},
        "template": {"containers": [{"image": IMG_PROBE, "env": env}]}})
    item["identity"] = {"type": "UserAssigned", "userAssignedIdentities": {i: {} for i in ids}}
    item["location"] = "eastus"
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


def roles_whatif(plan, tpl=None, par=None):
    tpl, par = tpl if tpl is not None else RTPL, par if par is not None else RPAR
    changes = [{"changeType": "Create", "resourceId": g["id"], "after": {"properties": {
        "principalId": PIDS[g["who"]], "principalType": "ServicePrincipal",
        "roleDefinitionId": f"/x/roleDefinitions/{g['roleDefinition']}",
        "description": f"R4 A18 run {RUN} {k}"}}} for k, g in plan["grants"].items()]
    for kind, rid in plan["dataScopes"].items():
        props = {"metadata": tags()} if kind != "table" else {}
        if kind == "container":
            props["publicAccess"] = "None"
        changes.append({"changeType": "Create", "resourceId": rid, "after": {"properties": props}})
    changes.append({"changeType": "Ignore", "resourceId": OLD_JOB})
    return {"status": "Succeeded", "changes": changes, "request": request(plan, "roles", tpl, par)}


def roles_capture(plan):
    return {"identities": identities(plan), "grants": {g["id"]: grant_get(plan, k) for k, g in plan["grants"].items()},
            "dataScopes": data_scope_reads(plan), "effective": {"api": flat(plan, "api"), "worker": flat(plan, "worker")},
            "applyRequest": request(plan, "roles", RTPL, RPAR)}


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
            row.update(jobId="job-1", projectId="project-1",
                       atUtc={"studio-job-create": "2026-12-04T10:00:00Z", "studio-job-complete": "2026-12-04T10:01:00Z",
                              "studio-download": "2026-12-04T10:02:00Z"}[name])
        rows.append(row)
    rows[[r["name"] for r in rows].index("studio-job-complete")]["jobState"] = "completed"
    rows[[r["name"] for r in rows].index("studio-download")].update(sha256="d" * 64, bytes=1234)
    return {"runId": RUN, "studioOrigin": f"https://{FQDN}", "rows": rows}


def r_smoke(plan):
    return stamp(m.verify_smoke(plan, r_full(plan), smoke(plan)))


OBSERVED = "2026-12-04T11:00:00Z"


MANUAL = {"triggerType": "Manual", "manualTriggerConfig": {"parallelism": 1, "replicaCompletionCount": 1}}


def raw(plan, proj):
    """Raw exact-ID ARM GETs that project to `proj` (the snapshot shape)."""
    prot = plan["protected"]
    reg = {k: v for k, v in proj["registry"].items() if k != "sku"}
    api_env = [{"name": f, "value": v} for f, v in proj["oldApi"]["routeFlags"].items() if v != "<absent>"]
    out = {"storage": arm(prot["storage"], "Microsoft.Storage/storageAccounts", dict(proj["storage"]), False),
           "vault": arm(prot["vault"], "Microsoft.KeyVault/vaults", dict(proj["vault"]), False),
           "registry": dict(arm(prot["registry"], "Microsoft.ContainerRegistry/registries",
                                dict(reg, privateEndpointConnections=[]), False),
                            sku={"name": proj["registry"]["sku"]}),
           "oldApi": arm(prot["oldApi"], "containerApp", {"configuration": {"ingress": proj["oldApi"]["ingress"]},
                                                          "template": {"containers": [{"env": api_env}]},
                                                          "runningStatus": "Running",  # round 11: converged runtime
                                                          "provisioningState": "Succeeded"}, False),
           "oldJobs": {rid: arm(rid, "job", {"configuration": copy.deepcopy(cfg), "provisioningState": "Succeeded"}, False)
                       for rid, cfg in proj["oldJobs"].items()},
           "studioOrigin": proj["studioOrigin"]}
    return out


def snapshot_now():
    now = copy.deepcopy(SNAPSHOT)
    del now["oldEnvironmentJobInventory"]
    return now


# ---------------------------------------------------------------- run journal
def journal(*steps, run=RUN):
    """steps: (kind, phase, atUtc[, outcome[, detail]]). Builds the hash chain the runner keeps."""
    prev, entries = hashlib.sha256(f"a18-journal:{run}".encode()).hexdigest(), []
    open_attempt, unknown_by_target = {}, {}
    for i, step in enumerate(steps, start=1):
        kind, phase, at = step[:3]
        detail = dict(step[4]) if len(step) > 4 else {}
        if kind in m.MUTATIONS and "target" not in detail:  # convenience: the default exact target (R4-01)
            detail["target"] = target(kind)
        if kind in m.MUTATIONS and "attemptId" not in detail:  # convenience: a unique attempt per dispatch (R5-01)
            detail["attemptId"] = f"attempt-{i:03d}" if phase == "intent" else open_attempt.get(kind, "none")
        if kind in m.MUTATIONS and phase == "intent":
            open_attempt[kind] = detail["attemptId"]
        if phase == "done" and len(step) > 3 and step[3] == "unknown" and "readSha256" not in detail:
            detail.update(readSha256="e" * 64, readAtUtc=at)
        if phase == "done" and len(step) > 3 and step[3] == "unknown" and kind in m.MUTATIONS:
            unknown_by_target[detail["target"]] = detail["attemptId"]
        if kind == "reconcile" and "attemptId" not in detail:
            detail["attemptId"] = unknown_by_target.get(detail.get("target"), "none")
        if kind == "reconcile" and detail.get("disposition") == "terminal" and "operationId" not in detail:
            detail["operationId"] = f"op-{detail['attemptId']}"
        if kind == "reconcile" and detail.get("disposition") == "terminal":
            ev = detail.get("activityLogEvent")
            detail.setdefault("operationStatus", ev.get("status") if isinstance(ev, dict) else "Succeeded")
        if kind == "reconcile" and detail.get("disposition") == "terminal" and "activityLogEvent" not in detail \
                and "activityLogSha256" not in detail:  # convenience: the matching terminal event (R6-01, R7-05)
            detail["activityLogEvent"] = {"clientRequestId": detail["attemptId"], "resourceId": detail["target"],
                                          "operationId": detail["operationId"], "status": detail["operationStatus"]}
            detail["activityLogSha256"] = m.canonical_sha(detail["activityLogEvent"])
        e = {"seq": i, "kind": kind, "phase": phase, "atUtc": at, "detail": detail, "prevSha256": prev}
        if phase == "done":
            e["outcome"] = step[3] if len(step) > 3 else "ok"
        prev = m.canonical_sha(e)
        entries.append(e)
    return {"runId": run, "entries": entries}


DEPLOYMENT_FOR = {"network-apply": "network", "roles-apply": "roles", "apps-apply": "api"}


def target(kind):
    """The exact dispatch target a mutation names (R4-01)."""
    if kind in DEPLOYMENT_FOR:
        return PLAN0()["deployments"][DEPLOYMENT_FOR[kind]]
    if kind == "old-reopen":  # R8-02: a reopen targets the old API (or an old job) only
        return PLAN0()["protected"]["oldApi"]
    return "studio-origin" if kind in ("studio-switch", "studio-restore") else f"/target/{kind}"


def resync(cap):
    """Re-point the journal's last gate and old-path-proof records at the capture's gate receipt and proof
    rows (after a test edits them), and re-chain the journal."""
    entries = [dict(e, detail=dict(e["detail"])) for e in cap["journal"]["entries"]]
    for kind, key, value in (("old-intake-gate", "gateReceiptSha256", cap.get("gateReceipt")),
                             ("old-path-proof", "rowsSha256", cap.get("oldPathProof"))):
        hits = [e for e in entries if e["kind"] == kind]
        if hits and value is not None:
            hits[-1]["detail"][key] = m.canonical_sha(value)
    prev = hashlib.sha256(f"a18-journal:{cap['journal']['runId']}".encode()).hexdigest()
    for e in entries:
        e["prevSha256"] = prev
        prev = m.canonical_sha(e)
    cap["journal"] = {"runId": cap["journal"]["runId"], "entries": entries}
    return cap


def mut(kind, at_intent, at_done, outcome="ok", detail=None):
    d = {"target": target(kind), **(detail or {})}
    done = dict(d)
    if outcome == "unknown" and "readSha256" not in done:
        done.update(readSha256="e" * 64, readAtUtc=at_done)
    return [(kind, "intent", at_intent, None, d), (kind, "done", at_done, outcome, done)]


_PLAN0 = {}


def PLAN0():
    if not _PLAN0:
        _PLAN0["p"] = m.build_plan(SUB, END, inputs(), run_id=RUN, now=NOW)
    return _PLAN0["p"]


def forward_steps(plan, upto="probe"):
    """The journal of a clean forward run, up to and including `upto`."""
    switch = {"from": SNAPSHOT["studioOrigin"], "to": f"https://{FQDN}"}
    seq = [("group-create", mut("group-create", "2026-12-04T08:05:00Z", "2026-12-04T08:06:00Z")),
           ("network-apply", mut("network-apply", "2026-12-04T08:10:00Z", "2026-12-04T08:30:00Z")),
           ("roles-apply", mut("roles-apply", "2026-12-04T08:40:00Z", "2026-12-04T08:45:00Z")),
           ("apps-apply", mut("apps-apply", "2026-12-04T09:00:00Z", "2026-12-04T09:20:00Z")),
           ("owner-seed", mut("owner-seed", "2026-12-04T09:35:00Z", "2026-12-04T09:36:00Z")),
           ("studio-switch", mut("studio-switch", "2026-12-04T09:40:00Z", "2026-12-04T09:41:00Z", detail=switch)),
           ("smoke", [("smoke", "done", "2026-12-04T10:05:00Z", "ok", {"receiptSha256": m.canonical_sha(r_smoke(plan))})]),
           ("old-close", mut("old-close", "2026-12-04T10:30:00Z", "2026-12-04T10:35:00Z")),
           ("public-off", mut("public-off", "2026-12-04T10:50:00Z", "2026-12-04T10:55:00Z")),
           ("probe", [("probe", "done", "2026-12-04T11:20:00Z", "ok")])]
    out = []
    for name, part in seq:
        out += part
        if name == upto:
            break
    return out


def rollback_steps(upto="studio-restore", quiesce=True, gate_sha=None, head=None):
    """head: the journal before rollback (default: the clean forward run). The gate record names the gate
    receipt taken on head + quiesce + public-restore (R4-02)."""
    if gate_sha is None and upto not in ("writer-quiesce", "public-restore"):
        base = (head if head is not None else forward_steps(PLAN0())) + rollback_steps("public-restore", quiesce)
        gate_sha = m.canonical_sha(r_gate(PLAN0(), r_restore(PLAN0(), "public-restored"), base))
    seq = [("rollback-start", [("rollback-start", "done", "2026-12-04T11:59:00Z", "ok", {})])]  # R6-02
    if quiesce:
        seq.append(("writer-quiesce", mut("writer-quiesce", "2026-12-04T12:00:00Z", "2026-12-04T12:01:00Z")))
    seq += [("public-restore", mut("public-restore", "2026-12-04T12:03:00Z", "2026-12-04T12:04:00Z")),
            ("old-intake-gate", [("old-intake-gate", "done", "2026-12-04T12:11:00Z", "ok",
                                  {"gateReceiptSha256": gate_sha})]),
            ("old-reopen", mut("old-reopen", "2026-12-04T12:12:00Z", "2026-12-04T12:13:00Z",
                               detail={"authorizationSha256": gate_sha})),
            ("old-path-proof", [("old-path-proof", "done", "2026-12-04T12:21:00Z", "ok",
                                 {"rowsSha256": m.canonical_sha(old_path_rows())})]),
            ("studio-restore", mut("studio-restore", "2026-12-04T12:30:00Z", "2026-12-04T12:31:00Z"))]
    out = []
    for name, part in seq:
        out += part
        if name == upto:
            break
    return out


def public_off_capture(plan):
    now = snapshot_now()
    now["storage"]["publicNetworkAccess"] = "Disabled"
    now["vault"]["publicNetworkAccess"] = "Disabled"
    now["registry"].update(publicNetworkAccess="Disabled", networkRuleBypassOptions="None", sku="Premium")
    now["oldApi"]["ingress"] = None
    now["oldJobs"] = {OLD_JOB: copy.deepcopy(MANUAL)}
    return {"observedAtUtc": OBSERVED, "readback": raw(plan, now),
            "journal": journal(*forward_steps(plan, "public-off")),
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
        m.preflight(edited, SNAP_BYTES, pre_capture(plan))
    # A changed INPUT (such as ownerIp) rebuilds consistently but is new plan bytes: every receipt from
    # the original plan then refuses on planSha256 (see the M4 CLI tests).


def test_plan_orders_prove_then_studio(plan):  # H3
    text = " ".join(plan["teardownOrder"])
    assert text.index("old-path-proven") < text.index("restore the Studio origin")
    assert "studio-restored" in plan["teardownOrder"][5] and "gate-old-intake" in plan["teardownOrder"][2]
    assert "BEFORE the first old-path close" in " ".join(plan["forwardOrder"])
    assert plan["stopNewWorkUtc"] == "2026-12-04T21:00:00Z"  # D74: 2 hours before windowEndUtc


# ================================================================ preflight
def test_preflight_records_codes_and_watchers(plan):
    out = m.preflight(plan, SNAP_BYTES, pre_capture(plan, watchers=["/subscriptions/x/resourceGroups/NetworkWatcherRG/"
                                                          "providers/Microsoft.Network/networkWatchers/NW_eastus"]))
    assert len(out["notFoundCodes"]) == 11 and len(out["watcherIds"]) == 1


def test_preflight_refuses_existing_group_or_outside_target(plan):
    cap = pre_capture(plan)
    cap["groups"] += groups("rg-textvideo-r4-window")
    with pytest.raises(m.Refused, match="exists before"):
        m.preflight(plan, SNAP_BYTES, cap)
    cap = pre_capture(plan)
    cap["absentReadback"][plan["dataScopes"]["container"]] = rb(200, body={})
    with pytest.raises(m.Refused, match="not confirmed absent"):
        m.preflight(plan, SNAP_BYTES, cap)


def test_preflight_grant_absence_uses_the_one_grant_rule(plan):  # L1
    cap = pre_capture(plan)
    cap["absentReadback"][plan["grants"]["apiTable"]["id"]] = rb(404, "TableNotFound")
    with pytest.raises(m.Refused, match="not confirmed absent"):
        m.preflight(plan, SNAP_BYTES, cap)


def test_preflight_refuses_missing_evidence_or_rollback_target(plan):
    cap = pre_capture(plan)
    cap["sharedInventory"] = [x for x in cap["sharedInventory"] if "r3-evidence" not in x]
    with pytest.raises(m.Refused, match="evidenceContainer"):
        m.preflight(plan, SNAP_BYTES, cap)
    cap = pre_capture(plan)
    cap["sharedInventory"].remove(OLD_JOB)
    with pytest.raises(m.Refused, match="Rollback target"):
        m.preflight(plan, SNAP_BYTES, cap)


def test_preflight_refuses_an_old_environment_job_missing_from_the_plan(plan):  # M3
    extra = arm(f"{RG_DEV}/providers/Microsoft.App/jobs/caj-forgotten", "job", {"environmentId": OLD_ENV}, False)
    cap = pre_capture(plan)
    cap["jobInventory"] = job_inventory([extra])
    with pytest.raises(m.Refused, match="complete job inventory"):
        m.preflight(plan, SNAP_BYTES, cap)


# ================================================================ what-if network (M1)
def test_whatif_network_passes_and_binds_template_bytes(plan):
    out = m.check_whatif_network(plan, network_whatif(plan, b"tpl", b"par"), b"tpl", b"par")
    assert out["templateSha256"] == hashlib.sha256(b"tpl").hexdigest()


def test_whatif_refuses_duplicate_rows(plan):
    w = network_whatif(plan)
    w["changes"].append(copy.deepcopy(w["changes"][0]))
    with pytest.raises(m.Refused, match="twice"):
        m.check_whatif_network(plan, w, TPL, PAR)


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
        m.check_whatif_network(plan, w, TPL, PAR)


# ================================================================ H1: stage sequence from zero grants (Q1)
def test_q1_one_transcript_from_zero_grants_through_full(plan):
    """Q1: the documented sequence passes stage by stage, with zero grants at the network stage."""
    pre = stamp(m.preflight(plan, SNAP_BYTES, pre_capture(plan)))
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
    for mutate in ("storage", "bypass", "classE", "ingress", "trigger", "running", "route-flag", "misfiled-body",
                   "smoke-journaled-late", "smoke-other-receipt", "public-off-in-flight"):
        cap = public_off_capture(plan)
        now = cap["readback"]
        if mutate == "storage":
            now["storage"]["properties"]["publicNetworkAccess"] = "Enabled"
        elif mutate == "bypass":
            now["registry"]["properties"]["networkRuleBypassOptions"] = "AzureServices"
        elif mutate == "classE":
            now["storage"]["properties"]["networkRuleSet"] = {"defaultAction": "Deny"}
        elif mutate == "ingress":
            now["oldApi"]["properties"]["configuration"]["ingress"] = {"external": True}
        elif mutate == "trigger":
            now["oldJobs"][OLD_JOB]["properties"]["configuration"] = copy.deepcopy(EVENT_TRIGGER)
        elif mutate == "running":
            cap["executions"][OLD_JOB][0]["properties"]["status"] = "Running"
        elif mutate == "route-flag":
            now["oldApi"]["properties"]["template"]["containers"][0]["env"] = []
        elif mutate == "misfiled-body":  # R3-10: a value read from another resource
            now["vault"]["id"] = plan["protected"]["storage"]
        else:
            steps = forward_steps(plan, "public-off")
            if mutate == "smoke-journaled-late":  # R3-08: smoke after the first close
                smoke_step = next(x for x in steps if x[0] == "smoke")
                steps.remove(smoke_step)
                steps.insert(steps.index(next(x for x in steps if x[0] == "old-close")) + 2,
                             ("smoke", "done", "2026-12-04T10:36:00Z", "ok", smoke_step[4]))
                steps = [x for x in steps]
                steps.sort(key=lambda x: x[2])
            elif mutate == "smoke-other-receipt":
                steps = [x if x[0] != "smoke" else x[:4] + ({"receiptSha256": "0" * 64},) for x in steps]
            else:
                steps = steps[:-1]
            cap["journal"] = journal(*steps)
        with pytest.raises(m.Refused):
            m.verify_public_off(plan, r_smoke(plan), SNAP_BYTES, cap)


def probe_launch(plan, exec_id):
    """R9-04: the journaled launch that produced the probe execution."""
    job = plan["probeJob"]
    return journal(("job-start", "intent", "2026-12-04T11:04:00Z", None, {"target": job, "attemptId": "probe-1"}),
                   ("job-start", "done", "2026-12-04T11:04:30Z", "ok",
                    {"target": job, "attemptId": "probe-1", "executionId": exec_id}))


def probe(plan):
    exec_id = plan["probeJob"] + "/executions/caj-textvideo-r4-probe-abc"
    full = r_full(plan)
    rows = []
    for g in m.ENDPOINT_GROUPS:
        for f in m.FQDNS[g]:
            rows.append({"kind": "dns", "dependency": g, "fqdn": f, "resolvedIp": ip(g), "execution": exec_id,
                         "atUtc": "2026-12-04T11:06:00Z"})

    def op(who, dep, opn, **extra):
        return dict({"kind": "op", "identity": who, "dependency": dep, "operation": opn,
                     "fqdn": m._probe_host(dep, opn), "resolvedIp": ip(dep), "peerIp": ip(dep), "execution": exec_id,
                     "atUtc": "2026-12-04T11:07:00Z", "principal": full["principals"].get(who),
                     "scope": m._inside_scope(plan, dep, opn)}, **extra)
    for who, dep, opn in m.REQUIRED_INSIDE:
        rows.append(op(who, dep, opn, outcome="ok", httpStatus=401 if dep == "vault" else 200))
    for who, dep, opn in m.REQUIRED_DENIED:
        rows.append(op(who, dep, opn, outcome="denied", httpStatus=403, errorCode="AuthorizationPermissionMismatch"))
    execution = arm(exec_id, "execution", {"status": "Succeeded", "startTime": "2026-12-04T11:05:00.123+00:00",
                                           "endTime": "2026-12-04T11:15:00Z"}, False)
    return {"runId": RUN, "results": rows, "execution": execution, "journal": probe_launch(plan, exec_id)}


def outside(plan):
    prot = plan["protected"]
    pins = {"blob": ("az storage blob download", "owner", f"{prot['evidenceContainer']}/SHA256SUMS.txt",
                     {"outcome": "ok", "httpStatus": 200}, {"httpStatus": 403, "errorCode": "AuthorizationFailure"}),
            "table": ("az storage entity show", "owner", f"{prot['jobsTable']}/pk/rk",
                      {"outcome": "ok", "httpStatus": 200}, {"httpStatus": 403, "errorCode": "AuthorizationFailure"}),
            "registry": ("az acr manifest list-metadata", "owner", f"{prot['registry']}/repositories/textvideo-api",
                         {"outcome": "ok", "httpStatus": 200},
                         {"httpStatus": 403, "errorCode": "DENIED",
                          "message": "client with IP '1.2.3.4' is not allowed access"}),
            "queue": ("GET queue service properties", "anonymous", f"{prot['storage']}/queueServices/default",
                      {"outcome": "reached", "httpStatus": 401, "errorCode": "NoAuthenticationInformation"},
                      {"httpStatus": 403, "errorCode": "AuthorizationFailure"}),
            "vault": ("GET vault secrets list", "anonymous", prot["vault"], {"outcome": "reached", "httpStatus": 401},
                      {"httpStatus": 403, "innerErrorCode": "ForbiddenByFirewall"})}
    before, after = [], []
    for dep in m.ENDPOINT_GROUPS:
        command, ident, fixture, b, a = pins[dep]
        base = {"dependency": dep, "command": command, "identity": ident, "fixture": fixture}
        before.append(dict(base, atUtc="2026-12-04T10:20:00Z", **b))
        after.append(dict(base, outcome="denied", atUtc="2026-12-04T11:10:00Z", **a))
    return {"runId": RUN, "before": before, "after": after}


def probe_args(plan):
    return r_full(plan), r_smoke(plan), r_public_off(plan)


def test_probe_passes_and_labels_reachability_only_pairs(plan):
    out = m.verify_probe(plan, *probe_args(plan), probe(plan), outside(plan))
    assert out["outsidePairs"]["queue"].startswith("reachability only")
    assert out["outsidePairs"]["blob"] == "authenticated network denial"


@pytest.mark.parametrize("mutate", ["401-baseline", "no-data-host", "data-host-on-login", "duplicate-row",
                                    "other-execution", "probe-before-step7", "probe-failed", "after-before-step7",
                                    "before-after-step7", "fixture-differs", "inside-401", "peer-other-nic",
                                    "missing-dns", "rbac-as-network", "registry-no-ip-text", "command-differs",
                                    "extra-inside"])
def test_probe_refuses(plan, mutate):
    p, o = probe(plan), outside(plan)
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
        p["execution"]["properties"]["startTime"] = "2026-12-04T10:55:00Z"
    elif mutate == "probe-failed":
        p["execution"]["properties"]["status"] = "Failed"
    elif mutate == "after-before-step7":
        o["after"][0]["atUtc"] = "2026-12-04T10:59:00Z"
    elif mutate == "before-after-step7":
        o["before"][0]["atUtc"] = "2026-12-04T11:01:00Z"
    elif mutate == "fixture-differs":
        o["after"][0]["fixture"] = o["before"][0]["fixture"] = plan["protected"]["pilotContainer"] + "/x"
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
        m.verify_probe(plan, r_network(plan), sm, off, probe(plan), outside(plan))
    with pytest.raises(m.Refused, match="verify-smoke"):
        m.verify_probe(plan, full, full, off, probe(plan), outside(plan))
    with pytest.raises(m.Refused, match="verify-public-off"):
        m.verify_probe(plan, full, sm, sm, probe(plan), outside(plan))


# ================================================================ H3: quiesce and restore chain
def quiesce_capture(plan, running=False, ingress=None, observed="2026-12-04T12:10:00Z", steps=None):
    api = arm(plan["apps"]["api"], "containerApp", {"configuration": {"ingress": ingress}, "runningStatus": "Stopped",
                                                    "provisioningState": "Succeeded"})
    jobs = {rid: arm(rid, "job", {"configuration": {"triggerType": "Manual"}, "provisioningState": "Succeeded"})
            for rid in (plan["apps"]["worker"], plan["probeJob"])}
    reads = {plan["apps"]["api"]: rb(200, body=api)}
    reads.update({rid: rb(200, body=body) for rid, body in jobs.items()})
    status = "Running" if running else "Succeeded"
    executions = {rid: [arm(f"{rid}/executions/e1", "execution", {"status": status, "startTime": "2026-12-04T08:00:00Z"},
                            False)] for rid in jobs}
    steps = steps if steps is not None else forward_steps(plan) + rollback_steps("public-restore")
    return {"observedAtUtc": observed, "apps": reads, "executions": executions,
            "executionPages": execution_pages(executions),
            "windowGroupReadback": rb(200, body=arm(plan["windowGroup"], "group", {})), "journal": journal(*steps)}


def execution_pages(executions):
    """R9-03: each window job's execution listing as one complete page from its exact list URL."""
    return {job: [{"requestUrl": f"{m.ARM}{job}/executions?api-version=2024-03-01", "count": len(items),
                   "ids": [x["id"] for x in items]}] for job, items in executions.items()}


def r_quiesce(plan):
    return stamp(m.verify_quiesce(plan, quiesce_capture(plan)))


OBSERVED_AT = {"public-restored": "2026-12-04T12:05:00Z", "old-path-proven": "2026-12-04T12:25:00Z",
               "studio-restored": "2026-12-04T12:35:00Z", "acr-sku-restored": "2026-12-04T13:30:00Z"}
JOURNAL_UPTO = {"public-restored": "public-restore", "old-path-proven": "old-path-proof",
                "studio-restored": "studio-restore", "acr-sku-restored": "studio-restore"}


def old_path_rows(host=None):
    host = host or SNAPSHOT["studioOrigin"].split("://", 1)[1]
    return [{"op": op, "outcome": "ok", "httpStatus": 200, "host": host, "fixture": f"fixture-{op}",
             "atUtc": f"2026-12-04T12:1{i + 5}:00Z"} for i, op in enumerate(m.OLD_PATH_OPS)]


def restore_capture(plan, stage, snap=None, steps=None, **receipts):
    now = copy.deepcopy(snap) if snap is not None else snapshot_now()
    now.pop("oldEnvironmentJobInventory", None)
    if stage in ("public-restored", "old-path-proven", "studio-restored"):
        now["registry"]["sku"] = "Premium"
    if stage == "public-restored":
        now["oldApi"]["ingress"] = None
        now["oldJobs"] = {OLD_JOB: copy.deepcopy(MANUAL)}
        now["studioOrigin"] = f"https://{FQDN}"
    if stage == "old-path-proven":
        now["studioOrigin"] = f"https://{FQDN}"
    if steps is None:
        steps = forward_steps(plan) + rollback_steps(JOURNAL_UPTO[stage]) + \
            (teardown_steps(plan) if stage == "acr-sku-restored" else [])
    cap = {"stage": stage, "readback": raw(plan, now), "observedAtUtc": OBSERVED_AT[stage],
           "journal": journal(*steps), "oldPathProof": old_path_rows()}
    if stage == "old-path-proven":
        cap["fullReceipt"] = r_full(plan)
    if stage == "acr-sku-restored":  # D126: the registry's own endpoint reads gone; the group stays
        out_extra = {"registryEndpointReadback": rb(404, "ResourceNotFound")}
    else:
        out_extra = {}
    if stage == "acr-sku-restored":
        cap["windowGroupReadback"] = rb(404, "ResourceGroupNotFound")
        cap.update(out_extra)
    cap.update(receipts)
    return cap


def gate_deps(plan):
    return {"deploymentsObservedAtUtc": "2026-12-04T12:06:00Z", "rolesDeployment": rb(200, body=deployment(plan, "roles")),
            "windowDeployments": rb(200, body={"value": [deployment(plan, n) for n in ("network", "api", "worker", "probe")]}),
            "windowDeploymentsRequestUrl": f"{m.ARM}{plan['windowGroup']}/providers/Microsoft.Resources/deployments?api-version=2024-03-01"}


def r_gate(plan, public, steps=None):
    steps = steps if steps is not None else forward_steps(plan) + rollback_steps("public-restore")
    return stamp(m.gate_old_intake(plan, public, {"journal": journal(*steps), "writer": quiesce_capture(plan, steps=steps),
                                                  **gate_deps(plan)}))


def old_path_kw(plan, public, steps=None):
    return {"publicReceipt": public, "gateReceipt": r_gate(plan, public, steps)}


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
        pre_r = stamp(m.preflight(plan, SNAP_BYTES, pre_capture(plan)))
        chain["teardownReceipt"] = stamp(m.teardown_ready(plan, pre_r, studio, tear_capture(plan)))
    return stamp(m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, stage, **chain)))


@pytest.mark.parametrize("stage", m.RESTORE_STAGES)
def test_restore_passes_per_stage_through_the_chain(plan, stage):
    assert r_restore(plan, stage)["check"] == f"restore ({stage})"


def test_q2a_quiesce_fails_after_public_access_closed(plan):
    """Q2 (a): a writer that can't be fenced never blocks restoring public access, keeps old intake fenced
    (no gate), and blocks teardown; once it is fenced, the gate opens and recovery reaches the old path."""
    with pytest.raises(m.Refused, match="still running"):
        m.verify_quiesce(plan, quiesce_capture(plan, running=True))
    with pytest.raises(m.Refused, match="ingress closed"):
        m.verify_quiesce(plan, quiesce_capture(plan, ingress={"external": True}))
    public = stamp(m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "public-restored")))
    assert public["result"] == "PASS"  # shared network restored independently of quiesce
    steps = forward_steps(plan) + rollback_steps("public-restore")
    with pytest.raises(m.Refused, match="still running"):  # no gate while the writer runs
        m.gate_old_intake(plan, public, {"journal": journal(*steps),
                                         "writer": quiesce_capture(plan, running=True, steps=steps)})
    with pytest.raises(m.Refused, match="gateReceipt"):  # and old-path-proven needs the gate
        m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "old-path-proven", publicReceipt=public))
    with pytest.raises(m.Refused, match="studio-restored"):  # teardown cannot start
        m.teardown_ready(plan, stamp(m.preflight(plan, SNAP_BYTES, pre_capture(plan))), public, tear_capture(plan))
    old = m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "old-path-proven", **old_path_kw(plan, public)))
    assert old["result"] == "PASS"


@pytest.mark.parametrize("mutate", ["updating", "no-config", "running-api", "older-than-last-mutation",
                                    "mutation-in-flight", "reopened-before-gate"])
def test_gate_needs_a_converged_fresh_fence(plan, mutate):  # R3-02
    public = stamp(m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "public-restored")))
    steps = forward_steps(plan) + rollback_steps("public-restore")
    writer = quiesce_capture(plan, steps=steps)
    api = writer["apps"][plan["apps"]["api"]]["body"]["properties"]
    if mutate == "updating":  # verdict R3-02 reproduction
        api["provisioningState"] = "Updating"
    elif mutate == "no-config":
        del api["configuration"]
    elif mutate == "running-api":
        api["runningStatus"] = "Running"
    elif mutate == "older-than-last-mutation":
        writer["observedAtUtc"] = "2026-12-04T12:02:00Z"  # public-restore finished at 12:04
    elif mutate == "mutation-in-flight":
        steps = steps + [("delete-group", "intent", "2026-12-04T12:06:00Z", None, {})]
    else:
        steps = steps + mut("old-reopen", "2026-12-04T12:06:00Z", "2026-12-04T12:07:00Z")
    with pytest.raises(m.Refused):
        m.gate_old_intake(plan, public, {"journal": journal(*steps), "writer": writer, **gate_deps(plan)})


@pytest.mark.parametrize("mutate", ["window-mutation-after-gate", "journal-rewritten", "no-reopen", "proof-before-gate",
                                    "proof-other-host", "stale-preflight-style-gate"])
def test_old_path_proven_is_bound_to_the_gate(plan, mutate):  # R3-02, R3-10
    public = stamp(m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "public-restored")))
    kw = old_path_kw(plan, public)
    steps = forward_steps(plan) + rollback_steps("old-path-proof")
    cap = restore_capture(plan, "old-path-proven", steps=steps, **kw)
    if mutate == "window-mutation-after-gate":
        cap["journal"] = journal(*steps[:-1] + mut("apps-apply", "2026-12-04T12:14:00Z", "2026-12-04T12:14:30Z") + steps[-1:])
    elif mutate == "journal-rewritten":
        tampered = [s if s[0] != "owner-seed" else s[:2] + ("2026-12-04T09:35:30Z",) + s[3:] for s in steps]
        cap["journal"] = journal(*tampered)
    elif mutate == "no-reopen":
        cap["journal"] = journal(*[s for s in steps if s[0] != "old-reopen"])
    elif mutate == "proof-before-gate":
        cap["oldPathProof"][0]["atUtc"] = "2026-12-04T12:09:00Z"
    elif mutate == "proof-other-host":
        cap["oldPathProof"][1]["host"] = FQDN
    else:
        cap["gateReceipt"] = stamp({"result": "PASS", "check": "preflight"})
    with pytest.raises(m.Refused):
        m.verify_restore(plan, SNAP_BYTES, cap)


@pytest.mark.parametrize("stop", ["before-switch", "switch-intent-only", "switch-done-smoke-failed"])
def test_r3_01_failed_first_smoke_does_not_strand_studio(plan, stop):
    """R3-01: the runner switched Studio (or only journaled the intent) and smoke failed or the runner
    stopped before saving its PASS. Rollback reconciles Studio from the journal and a fresh read."""
    full = forward_steps(plan, "apps-apply") + mut("owner-seed", "2026-12-04T09:35:00Z", "2026-12-04T09:36:00Z")
    switch = {"from": SNAPSHOT["studioOrigin"], "to": f"https://{FQDN}"}
    if stop == "switch-intent-only":
        full = full + [("studio-switch", "intent", "2026-12-04T09:40:00Z", None, switch),
                       ("studio-switch", "done", "2026-12-04T09:41:00Z", "unknown", switch),
                       ("reconcile", "done", "2026-12-04T11:59:00Z", "ok",  # R4-01: settled from a fresh read
                        {"target": "studio-origin", "readSha256": "f" * 64, "disposition": "terminal"})]
    elif stop == "switch-done-smoke-failed":
        full = full + mut("studio-switch", "2026-12-04T09:40:00Z", "2026-12-04T09:41:00Z", detail=switch)
    steps = full + rollback_steps("public-restore")
    public = stamp(m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "public-restored", steps=steps)))
    gate = r_gate(plan, public, steps)
    after = full + rollback_steps("old-path-proof", head=full)
    origins = {"before-switch": [SNAPSHOT["studioOrigin"]],
               "switch-intent-only": [SNAPSHOT["studioOrigin"], f"https://{FQDN}"],
               "switch-done-smoke-failed": [f"https://{FQDN}"]}[stop]
    for origin in origins:
        cap = restore_capture(plan, "old-path-proven", steps=after, publicReceipt=public, gateReceipt=gate)
        cap["readback"]["studioOrigin"] = origin
        assert m.verify_restore(plan, SNAP_BYTES, cap)["result"] == "PASS", (stop, origin)
    if stop == "switch-done-smoke-failed":  # Studio switched back early: still refused
        cap["readback"]["studioOrigin"] = SNAPSHOT["studioOrigin"]
        with pytest.raises(m.Refused, match="before the old path was proven"):
            m.verify_restore(plan, SNAP_BYTES, cap)


def test_studio_cannot_be_restored_before_the_old_path_is_proven(plan):  # H3
    public = stamp(m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "public-restored")))
    cap = restore_capture(plan, "old-path-proven", **old_path_kw(plan, public))
    cap["readback"]["studioOrigin"] = SNAPSHOT["studioOrigin"]  # switched back before the proof
    with pytest.raises(m.Refused, match="before the old path was proven"):
        m.verify_restore(plan, SNAP_BYTES, cap)
    steps = forward_steps(plan) + rollback_steps("old-path-proof")
    early = steps[:-1] + mut("studio-restore", "2026-12-04T12:19:00Z", "2026-12-04T12:19:30Z") + steps[-1:]
    cap = restore_capture(plan, "old-path-proven", steps=early, **old_path_kw(plan, public))
    with pytest.raises(m.Refused):
        m.verify_restore(plan, SNAP_BYTES, cap)
    with pytest.raises(m.Refused, match="oldPathReceipt"):
        m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "studio-restored"))


def test_recovery_finishes_when_the_window_group_was_never_created(plan):  # pre-review item 7
    gone = {rid: rb(404, "ResourceGroupNotFound") for rid in quiesce_capture(plan)["apps"]}
    cap = dict(quiesce_capture(plan), apps=gone, executions={}, executionPages={})
    with pytest.raises(m.Refused, match="state unknown"):  # the group still exists: not proof
        m.verify_quiesce(plan, cap)
    cap["windowGroupReadback"] = rb(404, "ResourceGroupNotFound")
    assert m.verify_quiesce(plan, cap)["result"] == "PASS"


def test_old_path_proof_and_route_flag(plan):  # M3, R3-04
    public = stamp(m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "public-restored")))
    kw = old_path_kw(plan, public)
    cap = restore_capture(plan, "old-path-proven", **kw)
    cap["oldPathProof"][2] = {"op": "ownerBlobRead", "outcome": "n/a-route-off"}  # the snapshot shows the route ON
    with pytest.raises(m.Refused, match="ownerBlobRead"):
        m.verify_restore(plan, SNAP_BYTES, resync(cap))
    off = copy.deepcopy(SNAPSHOT)
    off["oldApi"]["routeFlags"]["ENABLE_VIDEO_DOWNLOADS"] = "false"
    off_bytes = json.dumps(off).encode()
    p2 = m.build_plan(SUB, END, inputs(snapshot_bytes=off_bytes), run_id=RUN, now=NOW)
    p2_public = stamp(m.verify_restore(p2, off_bytes, restore_capture(p2, "public-restored", snap=off)))
    cap = restore_capture(p2, "old-path-proven", snap=off, **old_path_kw(p2, p2_public))
    cap["oldPathProof"][2] = {"op": "ownerBlobRead", "outcome": "n/a-route-off"}
    assert m.verify_restore(p2, off_bytes, resync(cap))["result"] == "PASS"
    cap = restore_capture(plan, "old-path-proven", **kw)
    cap["oldPathProof"][1]["outcome"] = "failed"
    with pytest.raises(m.Refused, match="signedInJobRead"):
        m.verify_restore(plan, SNAP_BYTES, resync(cap))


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
        cap["readback"]["oldJobs"][other] = arm(other, "job", {"configuration": copy.deepcopy(EVENT_TRIGGER)}, False)
    with pytest.raises(m.Refused):
        m.verify_restore(p, sb, cap)


def test_restore_refuses_tampered_snapshot(plan):
    with pytest.raises(m.Refused, match="digest"):
        m.verify_restore(plan, SNAP_BYTES + b" ", restore_capture(plan, "public-restored"))
    cap = restore_capture(plan, "public-restored")
    cap["readback"]["storage"]["properties"]["publicNetworkAccess"] = "Disabled"
    with pytest.raises(m.Refused, match="storage.publicNetworkAccess"):
        m.verify_restore(plan, SNAP_BYTES, cap)


# ================================================================ teardown (H2, M5)
def deployment(plan, name, state="Succeeded", timestamp="2026-12-04T11:59:00Z"):
    # round 11: the row's timestamp follows the latest dispatch of that deployment
    return arm(plan["deployments"][name], "Microsoft.Resources/deployments",
               {"provisioningState": state, "timestamp": timestamp}, False)


def teardown_steps(p=None):
    p = p or PLAN0()  # round-8 pre-review M-1: the deletes are ones the teardown receipt authorizes
    grant = next(g["id"] for g in p["grants"].values() if "/tables/" not in g["id"])  # table grants go with D73
    # D130: window one removes only the temporary grants; everything else is kept for A18.7
    return (mut("delete-grant", "2026-12-04T12:45:00Z", "2026-12-04T12:46:00Z", detail={"target": grant}) +
            mut("acr-restore", "2026-12-04T13:00:00Z", "2026-12-04T13:10:00Z"))


def tear_capture(plan):
    full = full_capture(plan)
    out = {"windowGroupReadback": rb(200, body=arm(plan["windowGroup"], "group", {})),
           "platformGroupReadback": rb(200, body=dict(arm(plan["platformGroup"], "group", {}, False),
                                                      managedBy=plan["top"]["environment"])),
           "identities": identities(plan),
           "groupResources": full["groupResources"] + [{"id": l, "tags": tags()} for l in plan["links"].values()],
           "nics": full["nics"], "children": full["children"],
           "principalInventory": {"api": flat(plan, "api"), "worker": flat(plan, "worker")},
           "journal": journal(*forward_steps(plan) + rollback_steps()),
           "rolesDeployment": rb(200, body=deployment(plan, "roles")),
           "windowDeployments": rb(200, body={"value": [deployment(plan, n) for n in ("network", "api", "worker", "probe")]}),
            "windowDeploymentsRequestUrl": f"{m.ARM}{plan['windowGroup']}/providers/Microsoft.Resources/deployments?api-version=2024-03-01",
           "outsideReadback": {}}
    for k, g in plan["grants"].items():
        out["outsideReadback"][g["id"]] = rb(200, body=grant_get(plan, k))
    out["outsideReadback"].update(data_scope_reads(plan))
    out["listingPages"] = listing_pages(out)  # R7-03: one complete page per listing
    return out


def listing_pages(cap, plan=None):
    """R7-03: one complete page per listing, bound to its exact ARM list URL and item count."""
    plan = plan or PLAN0()
    def one(url, items):
        ids = [x["id"] for x in items]
        return [{"requestUrl": url + "?api-version=2024-03-01", "count": len(ids), "ids": ids}]
    pages = {"groupResources": one(f"{m.ARM}{plan['windowGroup']}/resources", cap["groupResources"])}
    for key in ("subnets", "links", "recordSets", "zoneGroups"):
        pages[key] = {pid: one(f"{m.ARM}{pid}/{m.LIST_SEGMENT[key]}", items)
                      for pid, items in cap["children"][key].items()}
    return pages



def fresh_read(plan, rid, at="2026-12-04T12:44:30Z"):
    """R8-01: the runner's fresh exact-ID read of a delete target, as teardown-ready would see it owned."""
    tc = tear_capture(plan)
    reads = tc["outsideReadback"]
    hit = next((v for k, v in reads.items() if k.lower() == rid.lower()), None)
    grant = next((g for g in plan["grants"].values() if g["id"].lower() == rid.lower()), None)
    if grant is not None:  # D126: the grant's current principal, read fresh
        ident = plan["top"][f"{grant['who']}Identity"]
        return {"observedAtUtc": at, "readback": hit,
                "principalRead": rb(200, body=arm(ident, "identity", {"principalId": PIDS[grant["who"]]}))}
    g = next((x for x in m.ENDPOINT_GROUPS if plan["endpoints"][x].lower() == rid.lower()), None)
    if g is not None:  # D126: the endpoint and its zone-group children, read fresh
        parent = next(v for k, v in tc["children"]["parents"].items() if k.lower() == rid.lower())
        zg = plan["zoneGroups"][g]
        return {"observedAtUtc": at, "readback": parent,
                "listingPages": [{"requestUrl": f"{m.ARM}{rid}/privateDnsZoneGroups?api-version=2024-03-01",
                                  "count": 1, "ids": [zg]}]}
    if hit is None:
        if rid.lower() == plan["windowGroup"].lower():
            cap = tear_capture(plan)
            return {"observedAtUtc": at, "readback": rb(200, body=arm(plan["windowGroup"], "group", {})),
                    "listingPages": listing_pages(cap)["groupResources"]}
        else:
            hit = rb(404, "ResourceNotFound")
    return {"observedAtUtc": at, "readback": hit}


def pre_dispatch_auto(plan, cap):
    """Calls pre-dispatch as a contract-following runner would: the intent carries its receipt's digest, and a
    delete comes with a fresh read of its target (unless the test supplies its own)."""
    cap = dict(cap)
    intent = cap.get("intent")
    if isinstance(intent, dict) and intent.get("kind") in m.DESTRUCTIVE | {"old-reopen", "studio-restore"} and "authorization" in cap \
            and isinstance(intent.get("detail"), dict) and "authorizationSha256" not in intent["detail"]:
        cap["intent"] = dict(intent, detail=dict(intent["detail"], authorizationSha256=m.canonical_sha(cap["authorization"])))
    if isinstance(intent, dict) and intent.get("kind") in ("old-reopen", "studio-restore"):
        # round 11 (Q1): the runner carries the exact request the checker built, and the plan's snapshot
        cap.setdefault("snapshot", SNAP_BYTES.decode() if isinstance(SNAP_BYTES, bytes) else SNAP_BYTES)
        try:
            snap = m._snapshot(plan, cap["snapshot"].encode("utf-8"))[0]
            req = m._rollback_request(plan, snap, intent["kind"], cap["intent"]["detail"].get("target"))
        except m.Refused:
            req = None
        if req is not None and "request" not in cap["intent"]["detail"]:
            cap["intent"] = dict(cap["intent"], detail=dict(cap["intent"]["detail"], request=req))
    if isinstance(intent, dict) and intent.get("kind") == "studio-restore" and "freshOldRoute" not in cap:
        current = raw(plan, snapshot_now())
        if "oldApiRead" in cap:
            current["oldApi"]["properties"].update(cap["oldApiRead"]["body"]["properties"])
        cap["freshOldRoute"] = {"observedAtUtc": intent["atUtc"], "readback": current,
                                "oldPathProof": [dict(row, atUtc=intent["atUtc"]) for row in old_path_rows()]}
    if isinstance(intent, dict) and intent.get("kind") in m.DESTRUCTIVE and "targetRead" not in cap:
        last = cap["journal"]["entries"][-1]["atUtc"] if cap["journal"]["entries"] else "2026-12-04T00:00:00Z"
        import datetime as _dt
        t = _dt.datetime.strptime(max(last, "2026-12-04T12:44:29Z"), "%Y-%m-%dT%H:%M:%SZ") + _dt.timedelta(seconds=1)
        at = min(t.strftime("%Y-%m-%dT%H:%M:%SZ"), intent["atUtc"])
        cap["targetRead"] = fresh_read(plan, str(intent["detail"].get("target")), at)
    return m.pre_dispatch(plan, cap)


def exec_terminal(attempt, job, eid, status="Succeeded", end="2026-12-04T09:32:30Z", start="2026-12-04T09:30:10Z"):
    """R9-04: a launch settled on its own execution's exact terminal GET: started at or after the launch, ended."""
    read = {"id": eid, "status": status, "startTime": start, "endTime": end}
    return {"attemptId": attempt, "target": job, "disposition": "execution-terminal", "executionRead": read,
            "readSha256": m.canonical_sha(read)}


def launch_rejection(plan, attempt):
    ev = {"clientRequestId": attempt, "resourceId": plan["probeJob"], "status": "Failed",
          "operationName": "Microsoft.App/jobs/start/action"}
    return {"activityLogEvent": ev, "activityLogSha256": m.canonical_sha(ev)}

def repage(cap):
    """After a test edits a listing, re-record the runner's page chain for what it now captured."""
    cap["listingPages"] = listing_pages(cap)
    return cap


def studio_on(plan, head):
    """A studio-restored receipt and the full journal for a run whose forward part is `head` (R4-03: the
    teardown binds to the restore receipt's journal)."""
    public = r_restore(plan, "public-restored")
    gate = r_gate(plan, public, head + rollback_steps("public-restore", head=head, gate_sha=""))
    proven = head + rollback_steps("old-path-proof", head=head)
    cap = restore_capture(plan, "old-path-proven", steps=proven, publicReceipt=public, gateReceipt=gate)
    if not any(st[0] == "studio-switch" for st in head):
        cap["readback"]["studioOrigin"] = SNAPSHOT["studioOrigin"]
    old = stamp(m.verify_restore(plan, SNAP_BYTES, cap))
    full = head + rollback_steps(head=head)
    studio = stamp(m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "studio-restored", steps=full,
                                                                      oldPathReceipt=old)))
    return studio, full


@pytest.fixture()
def studio(plan):
    return r_restore(plan, "studio-restored")


def tear_receipt(plan, pre, studio, cap=None):
    return stamp(m.teardown_ready(plan, pre, studio, cap or tear_capture(plan)))


def test_teardown_ready_orders_owned_deletions(plan, pre, studio):
    out = m.teardown_ready(plan, pre, studio, tear_capture(plan))
    order = out["deleteInOrder"]
    # D130: only the 8 grants are removed; the container, queue, five endpoints and the group are kept
    assert len(order) == 8 and out["keptForLater"] == [plan["dataScopes"]["container"], plan["dataScopes"]["queue"]] + \
        [plan["endpoints"][g] for g in m.ENDPOINT_GROUPS] + [plan["dataScopes"]["table"].lower(), plan["windowGroup"]]
    assert all("/roleAssignments/" in x for x in order[:8])
    assert out["identityStatus"] == PIDS
    assert out["heldForOwner"] == [plan["dataScopes"]["table"].lower()]  # D73: never deleted on its own authority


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
    cap["groupResources"], cap["nics"] = [], {}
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
                                    "grant-type", "container-code", "table-no-name",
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
    elif mutate == "container-code":
        o[plan["dataScopes"]["container"]] = rb(404, "ResourceNotFound")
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


def test_d69_the_runs_table_is_held_for_scott(plan, pre, studio):
    """D73 / R3-03: Azure can't tell a recreated table from the original, so it is never deleted on the run's
    authority. D130: window one keeps every data scope (and the held table) for the A18.7 cleanup."""
    out = stamp(m.teardown_ready(plan, pre, studio, tear_capture(plan)))
    table = plan["dataScopes"]["table"]
    assert out["heldForOwner"] == [table.lower()] and table not in out["deleteInOrder"]
    assert table.lower() in out["keptForLater"]
    gone = gone_capture(plan)
    gone["outsideReadback"][table] = rb(200, body=arm(table, "table", {"tableName": table.rsplit("/", 1)[1]}, False))
    assert table.lower() in m.verify_gone(plan, pre, out, gone)["keptForLater"]


@pytest.mark.parametrize("mutate", ["other-run", "other-release", "other-end", "no-metadata"])
def test_r4_03_container_without_the_full_marker_is_held_not_deleted(plan, pre, studio, mutate):
    """R4-03 / D87 Q3: a readable container or queue whose ownership marker is incomplete or conflicting is
    held for Scott, never deleted; the rest of the teardown proceeds."""
    cap = tear_capture(plan)
    rid = plan["dataScopes"]["container"]
    meta = cap["outsideReadback"][rid]["body"]["properties"]["metadata"]
    if mutate == "other-run":
        meta["a18Run"] = "ffffffffffff"
    elif mutate == "other-release":
        meta["release"] = "r4-other"
    elif mutate == "other-end":
        meta["windowEndUtc"] = "2026-12-05T23:00:00Z"
    else:
        cap["outsideReadback"][rid]["body"]["properties"].pop("metadata")
    out = m.teardown_ready(plan, pre, studio, cap)
    assert rid.lower() in out["heldForOwner"] and rid not in out["deleteInOrder"]
    assert plan["windowGroup"] in out["keptForLater"] and plan["windowGroup"] not in out["deleteInOrder"]  # D126


def empty_window(plan, cap):
    cap["groupResources"] = []
    cap["nics"] = {}
    cap["children"] = {"parents": {p: rb(404, "ResourceNotFound") for p in m._parents(plan)},
                       "subnets": {}, "links": {}, "recordSets": {}, "zoneGroups": {}}
    cap["principalInventory"] = {"api": [], "worker": []}
    cap["identities"] = identities(plan, "absent")
    cap["platformGroupReadback"] = rb(404, "ResourceGroupNotFound")
    cap["outsideReadback"] = {rid: rb(404, code_for(rid)) for rid in outside_ids(plan)}
    return repage(cap)


def test_partial_apply_without_identities_needs_proof_they_were_never_created(plan, pre, studio):  # M5, R3-05
    cap = empty_window(plan, tear_capture(plan))
    with pytest.raises(m.Refused, match="neither its principal nor its absence is proven"):
        m.teardown_ready(plan, pre, studio, cap)  # the api/worker/probe deployments ran: identities existed
    # Pre-review M5: an empty listing contradicting a journal that applied the network and apps is not proof.
    cap["windowDeployments"] = rb(200, body={"value": []})
    with pytest.raises(m.Refused, match="neither its principal"):
        m.teardown_ready(plan, pre, studio, cap)
    # Proof 1: the run created the group and stopped; the group holds no deployment at all (a complete listing).
    studio, full = studio_on(plan, mut("group-create", "2026-12-04T08:05:00Z", "2026-12-04T08:06:00Z"))
    cap["journal"] = journal(*full)
    out = m.teardown_ready(plan, pre, studio, cap)
    assert out["deleteInOrder"] == [] and out["keptForLater"] == [plan["windowGroup"]] and out["identityStatus"] == {
        "api": "never-created", "worker": "never-created"}
    # A lone DeploymentNotFound, an incomplete listing, or a deployment under another name is not proof.
    for listing in (rb(404, "DeploymentNotFound"), rb(200, body={"value": [], "nextLink": "https://more"}),
                    rb(200, body={"value": [arm(f"{plan['windowGroup']}/providers/Microsoft.Resources/deployments/"
                                                "private-network", "Microsoft.Resources/deployments",
                                                {"provisioningState": "Succeeded"}, False)]})):
        cap["windowDeployments"] = listing
        with pytest.raises(m.Refused, match="HOLD"):
            m.teardown_ready(plan, pre, studio, cap)
    # Proof 2: only the pinned network deployment, terminal, whose complete, typed operations never target it.
    studio, full = studio_on(plan, forward_steps(plan, "network-apply"))
    cap["journal"] = journal(*full)
    net = plan["deployments"]["network"]
    cap["windowDeployments"] = rb(200, body={"value": [deployment(plan, "network", "Failed")]})
    good = arm(f"{net}/operations/1", "operation", {"provisioningOperation": "Create", "targetResource": {
        "id": plan["top"]["nat"], "resourceType": "Microsoft.Network/natGateways"}}, False)
    cap["networkDeploymentOperations"] = rb(200, body={"value": [good]})
    assert m.teardown_ready(plan, pre, studio, cap)["identityStatus"]["api"] == "never-created"
    # R3-05 reproduction: a row with only a correctly prefixed ID is not proof.
    cap["networkDeploymentOperations"] = rb(200, body={"value": [{"id": f"{net}/operations/1"}]})
    with pytest.raises(m.Refused, match="api: absent"):
        m.teardown_ready(plan, pre, studio, cap)
    cap["networkDeploymentOperations"] = rb(200, body={"value": [good, copy.deepcopy(good)]})  # duplicate rows
    with pytest.raises(m.Refused):
        m.teardown_ready(plan, pre, studio, cap)
    cap["networkDeploymentOperations"] = rb(200, body={"value": [good, arm(
        f"{net}/operations/2", "operation", {"provisioningOperation": "Create", "targetResource": {
            "id": plan["top"]["apiIdentity"], "resourceType": "Microsoft.ManagedIdentity/userAssignedIdentities"}},
        False)]})
    with pytest.raises(m.Refused, match="api: absent"):
        m.teardown_ready(plan, pre, studio, cap)
    cap["networkDeploymentOperations"] = rb(200, body={"value": [good]})
    cap["windowDeployments"]["body"]["value"][0]["properties"]["provisioningState"] = "Running"
    with pytest.raises(m.Refused, match="still Running"):  # R3-03: an apply still in flight
        m.teardown_ready(plan, pre, studio, cap)


def test_r3_05_a_run_that_never_created_its_group_finishes_cleanup(plan, pre, studio):
    """R3-05: the runner stopped before the window group was created. The journal has no group-create, the
    group and identities read ResourceGroupNotFound, and teardown-ready classifies both identities."""
    cap = empty_window(plan, tear_capture(plan))
    cap["windowGroupReadback"] = rb(404, "ResourceGroupNotFound")
    cap["identities"] = identities(plan, "absent", code="ResourceGroupNotFound")
    cap["children"]["parents"] = {p: rb(404, "ResourceGroupNotFound") for p in m._parents(plan)}
    cap["rolesDeployment"] = rb(404, "DeploymentNotFound")
    studio, full = studio_on(plan, [])
    cap["journal"] = journal(*full)
    out = m.teardown_ready(plan, pre, studio, cap)
    assert out["identityStatus"] == {"api": "never-created", "worker": "never-created"} and out["deleteInOrder"] == []
    # Round-5 pre-review: a group created (or whose create failed) and now gone, with no apply, never held them.
    studio, full = studio_on(plan, mut("group-create", "2026-12-04T08:05:00Z", "2026-12-04T08:06:00Z", outcome="failed"))
    cap["journal"] = journal(*full)
    assert m.teardown_ready(plan, pre, studio, cap)["identityStatus"]["api"] == "never-created"
    studio, full = studio_on(plan, mut("network-apply", "2026-12-04T08:10:00Z", "2026-12-04T08:30:00Z"))
    cap["journal"] = journal(*full)  # R4-06: an apply ran, so the identities may have existed
    with pytest.raises(m.Refused, match="neither its principal"):
        m.teardown_ready(plan, pre, studio, cap)


@pytest.mark.parametrize("mutate", ["link-only-in-list", "link-only-in-zone", "roles-running", "mutation-in-flight",
                                    "unpinned-deployment"])
def test_r3_03_teardown_needs_agreeing_listings_and_finished_applies(plan, pre, studio, mutate):
    cap = tear_capture(plan)
    zone = plan["zones"]["blob"]
    if mutate == "link-only-in-list":  # verdict R3-03 reproduction: link in the group list, empty zone list
        cap["children"]["links"][zone] = []
    elif mutate == "link-only-in-zone":
        cap["groupResources"] = [r for r in cap["groupResources"] if r["id"] != plan["links"]["blob"]]
    elif mutate == "roles-running":
        cap["rolesDeployment"] = rb(200, body=deployment(plan, "roles", "Running"))
    elif mutate == "mutation-in-flight":
        cap["journal"] = journal(*forward_steps(plan) + rollback_steps() +
                                 [("delete-grant", "intent", "2026-12-04T12:40:00Z", None, {})])
    else:
        cap["windowDeployments"]["body"]["value"].append(arm(
            f"{plan['windowGroup']}/providers/Microsoft.Resources/deployments/manual", "Microsoft.Resources/deployments",
            {"provisioningState": "Succeeded"}, False))
    with pytest.raises(m.Refused, match="HOLD"):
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
    cap["groupResources"], cap["nics"] = [], {}
    cap["children"] = {"parents": {p: rb(404, "ResourceGroupNotFound") for p in m._parents(plan)},
                       "subnets": {}, "links": {}, "recordSets": {}, "zoneGroups": {}}
    cap["outsideReadback"] = {rid: rb(404, code_for(rid)) for rid in outside_ids(plan)}
    cap["principalInventory"] = {"api": [], "worker": []}
    with pytest.raises(m.Refused, match="neither its principal nor its absence"):  # no record: unknown
        m.teardown_ready(plan, pre, studio, cap)
    cap["principalRecord"] = first
    second = stamp(m.teardown_ready(plan, pre, studio, cap))
    assert second["deleteInOrder"] == [] and second["identityStatus"] == PIDS
    gone = gone_capture(plan)
    with pytest.raises(m.Refused, match="differ from the plan"):  # pre-review H2: nothing kept, none expected
        m.verify_gone(plan, pre, second, gone)
    gone["connections"] = connections(plan, include_window=False)
    assert m.verify_gone(plan, pre, second, gone)["result"] == "PASS"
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
    return {"observedAtUtc": "2026-12-04T13:40:00Z",
            "journal": journal(*forward_steps(plan) + rollback_steps() + teardown_steps(plan)),
            "windowGroupReadback": rb(404, "ResourceGroupNotFound"),
            "platformGroupReadback": rb(404, "ResourceGroupNotFound"),
            "groups": groups("rg-textvideo-dev"), "identities": identities(plan, "absent", "ResourceGroupNotFound"),
            "outsideReadback": {rid: rb(404, code_for(rid)) for rid in outside_ids(plan)},
            "principalInventory": {"api": [], "worker": []},
            "connections": connections(plan), "protectedInventory": shared,  # D130: endpoints are kept
            "watchers": [{"id": w, "location": "eastus"} for w in watchers],
            "endpointReadbacks": {plan["endpoints"][g]: rb(404, "ResourceNotFound") for g in m.ENDPOINT_GROUPS}}


def test_verify_gone_passes_and_reports_new_watchers(plan, pre, studio):
    w = "/subscriptions/x/resourceGroups/NetworkWatcherRG/providers/Microsoft.Network/networkWatchers/NW_eastus"
    out = m.verify_gone(plan, pre, tear_receipt(plan, pre, studio), gone_capture(plan, watchers=[w]))
    assert out["networkWatchersCreatedDuringWindow"] == [w.lower()]


@pytest.mark.parametrize("mutate", ["grant-code", "inventory", "connection", "protected", "rollback", "shared"])  # D130
def test_verify_gone_refuses_each_leftover(plan, pre, studio, mutate):
    cap = gone_capture(plan)
    if mutate == "endpoint":
        cap["endpointReadbacks"][plan["endpoints"]["blob"]] = rb(200, body=arm(plan["endpoints"]["blob"], "endpoint", {}))
    elif mutate == "code":  # data scopes keep their exact preflight code
        cap["outsideReadback"][plan["dataScopes"]["queue"]] = rb(404, "ResourceNotFound")
    elif mutate == "grant-code":  # L1: the one grant rule, not any 404
        cap["outsideReadback"][plan["grants"]["apiTable"]["id"]] = rb(404, "TableNotFound")
    elif mutate == "inventory":
        cap["principalInventory"]["api"] = flat(plan, "api")[:1]
    elif mutate == "connection":  # D130: the kept endpoints' connections must still be there
        cap["connections"] = connections(plan, include_window=False)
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


def final_receipts(plan_sha=None):
    extra = {"planSha256": plan_sha} if plan_sha else {}
    restore = stamp({"result": "PASS", "check": "restore (studio-restored)", "observedAtUtc": "2026-12-04T13:30:00Z",
                     **extra})
    gone = stamp({"result": "PASS", "check": "verify-gone", "observedAtUtc": "2026-12-04T13:40:00Z", **extra})
    evidence = {"result": "PASS", "runId": RUN, "stage": "after-teardown", "filesMatched": 68,
                "manifestSha256": m.EVIDENCE_MANIFEST, "observedAtUtc": "2026-12-04T13:50:00Z",
                "afterReceiptSha256": m.canonical_sha(gone)}
    return restore, gone, evidence


def test_complete_needs_restore_gone_and_full_evidence(plan):
    restore, gone, evidence = final_receipts()
    assert m.complete(plan, restore, gone, evidence)["clear"] == "CLEANUP-PENDING.txt"
    with pytest.raises(m.Refused, match="R3-10"):  # names another verify-gone receipt
        m.complete(plan, restore, gone, dict(evidence, afterReceiptSha256="0" * 64))
    with pytest.raises(m.Refused, match="out of order"):  # evidence read before verify-gone
        m.complete(plan, restore, gone, dict(evidence, observedAtUtc="2026-12-04T13:35:00Z"))
    with pytest.raises(m.Refused, match="Evidence"):
        m.complete(plan, restore, gone, dict(evidence, filesMatched=67))
    with pytest.raises(m.Refused, match="restore"):
        m.complete(plan, dict(restore, check="restore (acr-sku-restored)"), gone, evidence)  # D130: ACR stays Premium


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
    snap = write(tmp_path, "snapshot.json", SNAP_BYTES)
    ok = run("preflight", plan_file, snap, cap)
    out = json.loads(ok.stdout)
    assert ok.returncode == 0 and out["planSha256"] == hashlib.sha256(pathlib.Path(plan_file).read_bytes()).hexdigest()
    assert out["inputSha256"] == [hashlib.sha256(SNAP_BYTES).hexdigest(),
                                  hashlib.sha256(pathlib.Path(cap).read_bytes()).hexdigest()] and out["runId"] == RUN
    missing = run("preflight", plan_file, snap, str(tmp_path / "missing.json"))
    assert missing.returncode == 1 and json.loads(missing.stdout)["result"] == "REFUSED"
    assert run("preflight", plan_file).returncode == 2
    inp = write(tmp_path, "inputs.json", inputs())
    soon = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fresh = run("plan", SUB, soon, inp)
    early = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=2, minutes=30)
             ).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert run("plan", SUB, early, inp).returncode == 1  # D74: shorter than reserve + 1 h of work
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
    pre = dict(stamp(m.preflight(plan, SNAP_BYTES, pre_capture(plan))), planSha256=sha)
    studio = dict(r_restore(plan, "studio-restored"), planSha256=sha)
    cap = tear_capture(plan)
    if case == "missing":  # verdict M4 reproduction: a receipt without planSha256
        del pre["planSha256"]
    elif case == "mismatched":
        studio["planSha256"] = "0" * 64
    elif case == "nested-missing":  # verdict M4: a nested principalRecord was outside the check
        cap["principalRecord"] = r_network(plan)
    else:
        cap["principalRecord"] = dict(r_network(plan), planSha256="f" * 64)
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
    r, g, evidence = final_receipts(sha)
    restore, gone = write(tmp_path, "r.json", r), write(tmp_path, "g.json", g)
    assert run("complete", plan_file, restore, gone, write(tmp_path, "e.json", evidence)).returncode == 1
    assert run("complete", plan_file, restore, gone, write(tmp_path, "e.json", dict(evidence, planSha256=sha))
               ).returncode == 0


# ================================================================ pre-review of 138fe5e (round 3) regressions
@pytest.mark.parametrize("mutate", ["smoke-after-step7", "smoke-before-full", "bad-source-ip"])
def test_smoke_is_bounded_by_full_and_precedes_closing_the_old_route(plan, mutate):  # item 3
    if mutate == "smoke-after-step7":
        s = smoke(plan)
        for row in s["rows"]:  # after the 11:00 step-7 read-back, still in journey order
            row["atUtc"] = row["atUtc"].replace("T10:", "T13:")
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
    cap["readback"]["registry"]["properties"]["networkRuleSet"] = premium_default
    assert m.verify_public_off(plan, r_smoke(plan), SNAP_BYTES, cap)["result"] == "PASS"
    cap = restore_capture(plan, "public-restored")
    cap["readback"]["registry"]["properties"]["networkRuleSet"] = premium_default
    assert m.verify_restore(plan, SNAP_BYTES, cap)["result"] == "PASS"
    cap["readback"]["registry"]["properties"]["networkRuleSet"] = {"defaultAction": "Deny", "ipRules": []}
    with pytest.raises(m.Refused, match="networkRuleSet"):
        m.verify_restore(plan, SNAP_BYTES, cap)


# ================================================================ round 4: one offline transcript (R3-01/02/03/05)
def test_transcript_failed_smoke_interrupted_apply_and_restart_during_teardown(plan, pre):
    """The crash-recovery transcript (D87 Q1), one run, offline. Studio is switched and the first smoke
    fails; a retried apps apply crashes after its intent; the runner restarts, journals the unknown outcome
    with its read digest, reconciles it once ARM shows the deployment terminal, restores public access and
    takes a gate; a reopen is interrupted, so it re-fences and takes a fresh gate (D87 Q2); the old path is
    proven, Studio restored, teardown-ready passes, the runner restarts after the group is deleted, the ACR
    downgrade and verify-gone complete."""
    api_dep = plan["deployments"]["api"]
    switch = {"from": SNAPSHOT["studioOrigin"], "to": f"https://{FQDN}"}
    head = forward_steps(plan, "studio-switch")  # smoke never journaled a PASS
    crashed = head + [("apps-apply", "intent", "2026-12-04T09:50:00Z", None, {"target": api_dep})]
    # 1. Restart with an apply in flight: no other mutation may start, and no gate opens.
    with pytest.raises(m.Refused, match="in flight"):
        m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "public-restored",
                                                           steps=crashed + rollback_steps("public-restore")))
    # 2. The runner closes the journal transaction as unknown, with the fresh read's digest (R4-01) ...
    unknown = crashed + [("apps-apply", "done", "2026-12-04T11:57:00Z", "unknown",
                          {"target": api_dep, "readSha256": "a" * 64, "readAtUtc": "2026-12-04T11:56:30Z",
                           "sendState": "sent"})]  # after a crash the runner can't prove the request unwritten
    steps = unknown + rollback_steps("public-restore")
    public = stamp(m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "public-restored", steps=steps)))
    with pytest.raises(m.Refused, match="not reconciled"):  # ... but unknown is not terminal: no gate
        m.gate_old_intake(plan, public, {"journal": journal(*steps), "writer": quiesce_capture(plan, steps=steps),
                                         **gate_deps(plan)})
    # 3. ARM shows the deployment terminal: the runner journals a reconcile, then rolls back.
    healed = unknown + [("reconcile", "done", "2026-12-04T11:58:00Z", "ok",
                         {"target": api_dep, "readSha256": "b" * 64, "disposition": "terminal"})]
    steps = healed + rollback_steps("public-restore")
    gate1 = r_gate(plan, public, steps)
    # 4. The first reopen is interrupted (unknown, then reconciled): the old path can't be proven on gate 1.
    partial = steps + [("old-intake-gate", "done", "2026-12-04T12:11:00Z", "ok", {"gateReceiptSha256": m.canonical_sha(gate1)})] + \
        mut("old-reopen", "2026-12-04T12:12:00Z", "2026-12-04T12:13:00Z", outcome="unknown",
            detail={"authorizationSha256": m.canonical_sha(gate1), "sendState": "sent"}) + \
        [("reconcile", "done", "2026-12-04T12:14:00Z", "ok",
          {"target": target("old-reopen"), "readSha256": "c" * 64, "disposition": "terminal"})]
    cap = restore_capture(plan, "old-path-proven", steps=partial + [("old-path-proof", "done", "2026-12-04T12:21:00Z", "ok",
                                                                     {"rowsSha256": m.canonical_sha(old_path_rows())})],
                          publicReceipt=public, gateReceipt=gate1)
    cap["readback"]["studioOrigin"] = switch["to"]
    with pytest.raises(m.Refused, match="re-fence and take a new gate"):
        m.verify_restore(plan, SNAP_BYTES, cap)
    # 5. Re-fence (a fresh quiesce), then a fresh gate on the current journal head (D87 Q2).
    refenced = partial + mut("writer-quiesce", "2026-12-04T12:15:00Z", "2026-12-04T12:16:00Z")
    gate2 = stamp(m.gate_old_intake(plan, public, {
        "journal": journal(*refenced), "writer": quiesce_capture(plan, observed="2026-12-04T12:18:00Z", steps=refenced),
        **dict(gate_deps(plan), deploymentsObservedAtUtc="2026-12-04T12:17:00Z")}))
    rows = [dict(r, atUtc=f"2026-12-04T12:2{i + 2}:00Z") for i, r in enumerate(old_path_rows())]
    gated = refenced + [("old-intake-gate", "done", "2026-12-04T12:19:00Z", "ok",
                         {"gateReceiptSha256": m.canonical_sha(gate2)})]
    # D107 Q1 / R7-02: the runner's pre-dispatch for the reopen consumes the current gate receipt.
    reopen = {"kind": "old-reopen", "atUtc": "2026-12-04T12:20:00Z",
              "detail": {"target": target("old-reopen"), "attemptId": "reopen-2"}}
    with pytest.raises(m.Refused, match="R7-02|changed before"):  # gate 1 is stale
        pre_dispatch_auto(plan, {"journal": journal(*gated), "intent": reopen, "authorization": gate1})
    assert pre_dispatch_auto(plan, {"journal": journal(*gated), "intent": reopen,
                                 "authorization": gate2})["result"] == "PASS"
    proven = refenced + [("old-intake-gate", "done", "2026-12-04T12:19:00Z", "ok",
                          {"gateReceiptSha256": m.canonical_sha(gate2)})] + \
        mut("old-reopen", "2026-12-04T12:20:00Z", "2026-12-04T12:21:00Z", detail={"authorizationSha256": m.canonical_sha(gate2)}) + \
        [("old-path-proof", "done", "2026-12-04T12:25:00Z", "ok", {"rowsSha256": m.canonical_sha(rows)})]
    cap = restore_capture(plan, "old-path-proven", steps=proven, publicReceipt=public, gateReceipt=gate2)
    cap.update(oldPathProof=rows, observedAtUtc="2026-12-04T12:26:00Z")
    cap["readback"]["studioOrigin"] = switch["to"]  # still where the journal left it
    with pytest.raises(m.Refused, match="superseded"):  # gate 1 is spent
        m.verify_restore(plan, SNAP_BYTES, dict(cap, gateReceipt=gate1))
    old = stamp(m.verify_restore(plan, SNAP_BYTES, cap))
    full = proven + mut("studio-restore", "2026-12-04T12:30:00Z", "2026-12-04T12:31:00Z")
    studio = stamp(m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "studio-restored", steps=full,
                                                                      oldPathReceipt=old)))
    # 6. Teardown-ready, then a restart after the group was deleted: principals from the persisted receipt.
    tear = tear_capture(plan)
    tear["journal"] = journal(*full)
    first = tear_receipt(plan, pre, studio, tear)
    assert first["identityStatus"] == PIDS and first["heldForOwner"]
    # D107 Q1 / R7-01: each delete's pre-dispatch consumes the teardown receipt: authorized targets pass, the
    # table held for Scott and the protected shared group are refused before anything is sent.
    def delete(kind, rid):
        return {"kind": kind, "atUtc": "2026-12-04T12:45:00Z", "detail": {"target": rid, "attemptId": "del-1"}}
    assert pre_dispatch_auto(plan, {"journal": journal(*full), "authorization": first,
                                 "intent": delete("delete-grant", first["deleteInOrder"][0])})["result"] == "PASS"
    for kind, rid in (("delete-scope", plan["dataScopes"]["table"]),
                      ("delete-group", m.protected_ids(SUB)["sharedGroup"])):
        with pytest.raises(m.Refused, match="R7-01|D126|D130"):
            pre_dispatch_auto(plan, {"journal": journal(*full), "authorization": first, "intent": delete(kind, rid)})
    again = empty_window(plan, tear_capture(plan))
    again.update(journal=journal(*full), principalRecord=first, windowGroupReadback=rb(404, "ResourceGroupNotFound"),
                 identities=identities(plan, "absent", code="ResourceGroupNotFound"))
    again["children"]["parents"] = {p: rb(404, "ResourceGroupNotFound") for p in m._parents(plan)}
    second = stamp(m.teardown_ready(plan, pre, studio, again))
    assert second["deleteInOrder"] == [] and second["identityStatus"] == PIDS
    # 7. The ACR downgrade and verify-gone follow the same teardown lineage (R4-09).
    done = full + teardown_steps(plan)
    acr = restore_capture(plan, "acr-sku-restored", steps=done, studioReceipt=studio, teardownReceipt=second)
    assert m.verify_restore(plan, SNAP_BYTES, acr)["result"] == "PASS"
    gone = gone_capture(plan)
    gone["journal"] = journal(*done)
    gone["connections"] = connections(plan, include_window=False)  # pre-review H2: the group is gone, none kept
    assert m.verify_gone(plan, pre, second, gone)["result"] == "PASS"


# ================================================================ round 4: one mutation per R3 Medium
def _network_case(plan, mutate):
    w = network_whatif(plan)
    rows = {c["resourceId"]: c for c in w["changes"]}
    if mutate == "region":
        rows[plan["top"]["nat"]]["after"]["location"] = "westus"
    elif mutate == "dns-zone-regional":
        rows[plan["zones"]["blob"]]["after"]["location"] = "eastus"
    elif mutate == "dedicated-profile":
        rows[plan["top"]["environment"]]["after"]["properties"]["workloadProfiles"].append(
            {"name": "D4", "workloadProfileType": "D4"})
    elif mutate == "logs-elsewhere":
        rows[plan["top"]["environment"]]["after"]["properties"]["appLogsConfiguration"] = {"destination": "azure-monitor"}
    elif mutate == "nat-other-ip":
        rows[plan["top"]["nat"]]["after"]["properties"]["publicIpAddresses"] = [{"id": plan["top"]["natIp"] + "x"}]
    elif mutate == "ip-dynamic":
        rows[plan["top"]["natIp"]]["after"]["properties"]["publicIPAllocationMethod"] = "Dynamic"
    elif mutate == "complete-mode":
        w["request"]["mode"] = "Complete"
    elif mutate == "other-deployment":
        w["request"]["deploymentId"] = w["request"]["deploymentId"] + "-2"
    elif mutate == "no-request":
        del w["request"]
    return w


@pytest.mark.parametrize("mutate", ["region", "dns-zone-regional", "dedicated-profile", "logs-elsewhere",
                                    "nat-other-ip", "ip-dynamic", "complete-mode", "other-deployment", "no-request"])
def test_r3_06_network_preview_pins_and_provenance(plan, mutate):
    with pytest.raises(m.Refused):
        m.check_whatif_network(plan, _network_case(plan, mutate), TPL, PAR)


@pytest.mark.parametrize("mutate", ["scope-elsewhere", "other-bytes", "apply-other-request"])
def test_r3_06_roles_preview_scope_and_apply_request(plan, mutate):
    w = roles_whatif(plan)
    if mutate == "scope-elsewhere":
        w["changes"][0]["after"]["properties"]["scope"] = f"/subscriptions/{SUB}/resourceGroups/rg-other"
    elif mutate == "other-bytes":
        w["request"]["templateSha256"] = "0" * 64
    if mutate != "apply-other-request":
        with pytest.raises(m.Refused):
            m.check_whatif_roles(plan, r_network(plan), w, RTPL, RPAR)
        return
    cap = roles_capture(plan)
    cap["applyRequest"] = dict(cap["applyRequest"], mode="Complete")
    with pytest.raises(m.Refused):
        m.verify_roles(plan, r_network(plan), r_whatif_roles(plan), RTPL, RPAR, cap)


@pytest.mark.parametrize("mutate", ["transport-http2", "cors-methods", "cors-max-age", "min-replicas", "max-replicas",
                                    "job-timeout", "after-stop-time"])
def test_r3_07_r3_11_full_stage_profile_and_stop_time(plan, mutate):
    cap = full_capture(plan)
    api = cap["apps"][plan["apps"]["api"]]["properties"]
    job = cap["apps"][plan["apps"]["worker"]]["properties"]
    ingress = api["configuration"]["ingress"]
    if mutate == "transport-http2":
        ingress["transport"] = "http2"
    elif mutate == "cors-methods":
        ingress["corsPolicy"]["allowedMethods"].append("DELETE")
    elif mutate == "cors-max-age":
        ingress["corsPolicy"]["maxAge"] = 86400
    elif mutate == "min-replicas":
        api["template"]["scale"]["minReplicas"] = 1  # always-on spend under D32
    elif mutate == "max-replicas":
        api["template"]["scale"]["maxReplicas"] = 5
    elif mutate == "job-timeout":
        job["configuration"]["replicaTimeout"] = 7200
    else:
        cap["observedAtUtc"] = "2026-12-04T21:30:00Z"  # D74: after stopNewWorkUtc (21:00)
    with pytest.raises(m.Refused):
        m.verify_full(plan, r_roles(plan), cap)


@pytest.mark.parametrize("mutate", ["download-before-complete", "complete-before-create", "two-projects"])
def test_r3_08_smoke_journey_is_ordered(plan, mutate):
    s = smoke(plan)
    by = {r["name"]: r for r in s["rows"]}
    if mutate == "download-before-complete":
        by["studio-download"]["atUtc"] = "2026-12-04T10:00:30Z"
    elif mutate == "complete-before-create":
        by["studio-job-complete"]["atUtc"] = "2026-12-04T09:59:00Z"
    else:
        by["studio-download"]["projectId"] = "project-2"
    with pytest.raises(m.Refused):
        m.verify_smoke(plan, r_full(plan), s)


@pytest.mark.parametrize("mutate", ["row-outside-execution", "execution-running", "wrong-principal", "wrong-scope",
                                    "vault-404", "acr-200-with-denial-text", "outside-other-fixture",
                                    "outside-other-identity"])
def test_r3_09_probe_binding(plan, mutate):
    p, o = probe(plan), outside(plan)
    inside = next(r for r in p["results"] if r["kind"] == "op" and r["outcome"] == "ok" and r["dependency"] != "vault")
    if mutate == "row-outside-execution":
        inside["atUtc"] = "2026-12-04T11:20:00Z"
    elif mutate == "execution-running":
        p["execution"]["properties"]["status"] = "Running"
    elif mutate == "wrong-principal":
        inside["principal"] = "bbbbbbbb-0000-0000-0000-000000000009"
    elif mutate == "wrong-scope":
        inside["scope"] = plan["protected"]["storage"]
    elif mutate == "vault-404":
        next(r for r in o["before"] if r["dependency"] == "vault")["httpStatus"] = 404
    elif mutate == "acr-200-with-denial-text":
        next(r for r in o["after"] if r["dependency"] == "registry")["httpStatus"] = 200
    elif mutate == "outside-other-fixture":
        next(r for r in o["after"] if r["dependency"] == "blob")["fixture"] = "other/blob.txt"
    else:
        next(r for r in o["before"] if r["dependency"] == "table")["identity"] = "anonymous"
    with pytest.raises(m.Refused):
        m.verify_probe(plan, *probe_args(plan), p, o)


@pytest.mark.parametrize("mutate", ["non-json", "route-flag-yes", "ingress-not-dict", "pna-odd", "sku-missing"])
def test_r3_04_preflight_validates_the_snapshot(plan, mutate):
    snap = copy.deepcopy(SNAPSHOT)
    if mutate == "non-json":
        data = b"not json"
    else:
        if mutate == "route-flag-yes":
            snap["oldApi"]["routeFlags"]["ENABLE_VIDEO_DOWNLOADS"] = "yes"
        elif mutate == "ingress-not-dict":
            snap["oldApi"]["ingress"] = "external"
        elif mutate == "pna-odd":
            snap["storage"]["publicNetworkAccess"] = "SecuredByPerimeter"
        else:
            del snap["registry"]["sku"]
        data = json.dumps(snap).encode()
    with pytest.raises(m.Refused):
        p = m.build_plan(SUB, END, inputs(snapshot_bytes=data), run_id=RUN, now=NOW)
        m.preflight(p, data, pre_capture(p))



# ================================================================ round 4 Lows marked Fix (D69 of 12-04: L-16, L-17, L-19)
@pytest.mark.parametrize("where", ["capture", "snapshot", "nested"])
def test_l16_duplicate_json_keys_refuse(tmp_path, plan, where):
    plan_file = write(tmp_path, "plan.json", plan)
    snap = write(tmp_path, "snapshot.json", SNAP_BYTES)
    cap = json.dumps(pre_capture(plan))
    if where == "capture":
        cap = cap[:-1] + ', "groups": []}'
    elif where == "nested":
        cap = cap.replace('"watchers": []', '"watchers": [{"id": "a", "id": "b"}]')
    else:
        dup = SNAP_BYTES[:-1] + b', "studioOrigin": "https://elsewhere"}'
        snap = write(tmp_path, "snapshot.json", dup)
        with pytest.raises(m.Refused, match="L-16"):
            m.strict_json(dup)
    cap_file = tmp_path / "cap.json"
    cap_file.write_text(cap)
    out = run("preflight", plan_file, snap, str(cap_file))
    assert out.returncode == 1 and json.loads(out.stdout)["result"] == "REFUSED"


def test_l17_full_stage_refuses_the_shared_jobs_queue(plan):
    cap = full_capture(plan)
    env = cap["apps"][plan["apps"]["api"]]["properties"]["template"]["containers"][0]["env"]
    env.append({"name": "AZURE_JOBS_QUEUE", "value": "textvideo-jobs"})
    with pytest.raises(m.Refused, match="AZURE_JOBS_QUEUE"):
        m.verify_full(plan, r_roles(plan), cap)


def test_l19_outside_baseline_must_follow_the_full_stage(plan):
    o = outside(plan)
    o["before"][0]["atUtc"] = "2026-12-04T09:00:00Z"  # before the 09:30 full-stage read-back
    with pytest.raises(m.Refused, match="older than the full-stage read-back"):
        m.verify_probe(plan, *probe_args(plan), probe(plan), o)


# ================================================================ fresh pre-review of round 4 (e778d38): Highs and Mediums
def test_prereview_h1_gate_waits_for_arm_after_an_unknown_apply(plan):
    """An apps apply journaled `done unknown` (the runner timed out) is settled only when ARM shows every
    pinned deployment terminal; until then old intake stays fenced."""
    public = r_restore(plan, "public-restored")
    unsettled = forward_steps(plan, "apps-apply")[:-1] + [("apps-apply", "done", "2026-12-04T11:41:00Z", "unknown", {})]
    steps = unsettled + rollback_steps("public-restore")
    cap = {"journal": journal(*steps), "writer": quiesce_capture(plan, steps=steps), **gate_deps(plan)}
    with pytest.raises(m.Refused, match="not reconciled"):  # round 5, R4-01: unknown needs a reconcile
        m.gate_old_intake(plan, public, cap)
    steps = unsettled + [("reconcile", "done", "2026-12-04T11:45:00Z", "ok", {
        "target": plan["deployments"]["api"], "readSha256": "f" * 64, "disposition": "terminal"})] + \
        rollback_steps("public-restore")
    cap = {"journal": journal(*steps), "writer": quiesce_capture(plan, steps=steps), **gate_deps(plan)}
    cap["windowDeployments"]["body"]["value"][1]["properties"]["provisioningState"] = "Running"
    with pytest.raises(m.Refused, match="still Running"):
        m.gate_old_intake(plan, public, cap)
    cap["rolesDeployment"] = rb(200, body=deployment(plan, "roles", "Accepted"))
    cap["windowDeployments"] = gate_deps(plan)["windowDeployments"]
    with pytest.raises(m.Refused, match="roles deployment is still Accepted"):
        m.gate_old_intake(plan, public, cap)
    cap["rolesDeployment"] = gate_deps(plan)["rolesDeployment"]
    assert m.gate_old_intake(plan, public, cap)["result"] == "PASS"


@pytest.mark.parametrize("steps", ["overlapping-applies", "record-intent"])
def test_prereview_h2_m3_one_mutation_in_flight_and_no_record_intents(plan, steps):
    if steps == "overlapping-applies":  # two applies in flight, one done: the second would be hidden
        entries = [("apps-apply", "intent", "2026-12-04T09:00:00Z", None, {}),
                   ("apps-apply", "intent", "2026-12-04T09:01:00Z", None, {}),
                   ("apps-apply", "done", "2026-12-04T09:20:00Z", "ok", {})]
    else:  # an intent on a record kind could never close and would strand recovery
        entries = [("smoke", "intent", "2026-12-04T10:00:00Z", None, {"receiptSha256": "f" * 64}),
                   ("smoke", "done", "2026-12-04T10:05:00Z", "ok", {"receiptSha256": "f" * 64})]
    with pytest.raises(m.Refused, match="in flight|record"):
        m._journal(plan, journal(*entries))


@pytest.mark.parametrize("mutate", ["other-host", "intent-done-disagree", "no-full-receipt"])
def test_prereview_m4_studio_switch_is_bound_to_the_verified_api(plan, mutate):
    public = r_restore(plan, "public-restored")
    switch = {"from": SNAPSHOT["studioOrigin"], "to": f"https://{FQDN}"}
    full = forward_steps(plan, "owner-seed")
    if mutate == "other-host":
        bad = dict(switch, to="https://ca-textvideo-api-priv.attacker.example")
        full = full + mut("studio-switch", "2026-12-04T09:40:00Z", "2026-12-04T09:41:00Z", detail=bad)
    elif mutate == "intent-done-disagree":
        full = full + [("studio-switch", "intent", "2026-12-04T09:40:00Z", None, switch),
                       ("studio-switch", "done", "2026-12-04T09:41:00Z", "ok",
                        dict(switch, to="https://ca-textvideo-api-priv.attacker.example"))]
    else:
        full = full + mut("studio-switch", "2026-12-04T09:40:00Z", "2026-12-04T09:41:00Z", detail=switch)
    steps = full + rollback_steps("public-restore")
    gate = r_gate(plan, public, steps)
    cap = restore_capture(plan, "old-path-proven", steps=full + rollback_steps("old-path-proof"),
                          publicReceipt=public, gateReceipt=gate)
    if mutate == "other-host":
        cap["readback"]["studioOrigin"] = "https://ca-textvideo-api-priv.attacker.example"
    if mutate == "no-full-receipt":
        del cap["fullReceipt"]
    with pytest.raises(m.Refused):
        m.verify_restore(plan, SNAP_BYTES, cap)


def test_prereview_m5_owned_group_contradicts_a_journal_without_group_create(plan, pre, studio):
    cap = empty_window(plan, tear_capture(plan))
    studio, full = studio_on(plan, [])
    cap["journal"] = journal(*full)  # the journal says the group was never created, yet it reads back owned
    with pytest.raises(m.Refused, match="neither its principal"):
        m.teardown_ready(plan, pre, studio, cap)


# ================================================================ round 5: one regression per R4 finding
def journal_refuses(plan, steps, match):
    with pytest.raises(m.Refused, match=match):
        m._journal(plan, journal(*steps))


def test_r4_01_journal_binds_each_dispatch_to_its_exact_target(plan):
    api = plan["deployments"]["api"]
    journal_refuses(plan, [("apps-apply", "intent", "2026-12-04T09:00:00Z", None, {"target": None})], "exact target")
    journal_refuses(plan, [("apps-apply", "intent", "2026-12-04T09:00:00Z", None,
                            {"target": f"{plan['windowGroup']}/providers/Microsoft.Resources/deployments/manual"})],
                    "unpinned deployment")
    journal_refuses(plan, [("apps-apply", "intent", "2026-12-04T09:00:00Z", None, {"target": api}),
                           ("apps-apply", "done", "2026-12-04T09:20:00Z", "ok", {"target": plan["deployments"]["worker"]})],
                    "different target")
    journal_refuses(plan, [("apps-apply", "intent", "2026-12-04T09:00:00Z", None, {"target": api}),
                           ("apps-apply", "done", "2026-12-04T09:20:00Z", "unknown", {"target": api, "readSha256": None})],
                    "fresh read")
    journal_refuses(plan, [("reconcile", "done", "2026-12-04T09:30:00Z", "ok", {"target": api, "disposition": "maybe",
                                                                                 "readSha256": "f" * 64})], "reconcile")


@pytest.mark.parametrize("mutate", ["group-403", "dispatched-missing", "reads-before-journal", "writer-before-reads"])
def test_r4_01_gate_proves_every_journaled_dispatch_settled(plan, mutate):
    public = r_restore(plan, "public-restored")
    steps = forward_steps(plan) + rollback_steps("public-restore")
    cap = {"journal": journal(*steps), "writer": quiesce_capture(plan, steps=steps), **gate_deps(plan)}
    if mutate == "group-403":  # verdict R4-01 reproduction: 403 group, 404 apps, no listing
        cap["writer"]["windowGroupReadback"] = rb(403, "AuthorizationFailed")
        cap["writer"]["apps"] = {rid: rb(404, "ResourceNotFound") for rid in cap["writer"]["apps"]}
        cap.pop("windowDeployments")
    elif mutate == "dispatched-missing":  # the journaled apps deployment is not in the listing
        cap["windowDeployments"]["body"]["value"] = [deployment(plan, "network")]
    elif mutate == "reads-before-journal":
        cap["deploymentsObservedAtUtc"] = "2026-12-04T12:03:30Z"
    else:
        cap["deploymentsObservedAtUtc"] = "2026-12-04T12:10:30Z"
    with pytest.raises(m.Refused):
        m.gate_old_intake(plan, public, cap)


@pytest.mark.parametrize("mutate", ["reopen-before-gate-record", "no-gate-record", "no-proof-record",
                                    "proof-names-other-rows", "rows-before-reopen-done"])
def test_r4_02_r4_04_old_path_is_bound_to_the_journaled_gate_and_reopen(plan, mutate):
    public = r_restore(plan, "public-restored")
    cap = restore_capture(plan, "old-path-proven", **old_path_kw(plan, public))
    steps = forward_steps(plan) + rollback_steps("old-path-proof")
    gate_at = next(i for i, st in enumerate(steps) if st[0] == "old-intake-gate")
    if mutate == "reopen-before-gate-record":  # verdict R4-02 reproduction
        reopen = [st for st in steps if st[0] == "old-reopen"]
        rest = [st for st in steps[gate_at:] if st[0] != "old-reopen"]
        steps = steps[:gate_at] + [(r[0], r[1], "2026-12-04T12:10:30Z") + r[3:] for r in reopen] + \
            [(rest[0][0], rest[0][1], "2026-12-04T12:11:00Z") + rest[0][3:]] + rest[1:]
    elif mutate == "no-gate-record":
        steps = [st for st in steps if st[0] != "old-intake-gate"]
    elif mutate == "no-proof-record":
        steps = [st for st in steps if st[0] != "old-path-proof"]
    elif mutate == "proof-names-other-rows":
        steps = steps[:-1] + [steps[-1][:4] + ({"rowsSha256": "0" * 64},)]
    cap["journal"] = journal(*steps)
    if mutate == "rows-before-reopen-done":
        cap["oldPathProof"][0]["atUtc"] = "2026-12-04T12:12:30Z"  # after the gate, before the reopen finished
        resync(cap)
    with pytest.raises(m.Refused):
        m.verify_restore(plan, SNAP_BYTES, cap)


def test_r4_04_gate_refuses_a_public_receipt_older_than_the_last_shared_change(plan):
    public = r_restore(plan, "public-restored")  # observed 12:05
    steps = forward_steps(plan) + rollback_steps("public-restore") + \
        mut("public-restore", "2026-12-04T12:05:45Z", "2026-12-04T12:05:50Z")  # a second restore after the receipt
    with pytest.raises(m.Refused, match="R4-04"):
        m.gate_old_intake(plan, public, {"journal": journal(*steps), "writer": quiesce_capture(plan, steps=steps),
                                         **gate_deps(plan)})


def test_r4_03_r4_04_teardown_and_studio_restore_bind_to_the_journal(plan, pre, studio):
    cap = tear_capture(plan)
    cap["journal"] = journal(*forward_steps(plan) + rollback_steps("old-path-proof"))  # no Studio restore in it
    with pytest.raises(m.Refused):
        m.teardown_ready(plan, pre, studio, cap)
    old = r_restore(plan, "old-path-proven")
    with pytest.raises(m.Refused, match="R4-04"):  # studio-restored without a journaled studio restore
        m.verify_restore(plan, SNAP_BYTES, restore_capture(plan, "studio-restored",
                                                           steps=forward_steps(plan) + rollback_steps("old-path-proof"),
                                                           oldPathReceipt=old))


def test_r4_03_vnet_get_and_subnet_listing_must_agree(plan, pre, studio):
    cap = tear_capture(plan)
    vnet = cap["children"]["parents"][plan["vnetId"]]["body"]["properties"]
    vnet["subnets"] = vnet["subnets"] + [{"id": f"{plan['vnetId']}/subnets/snet-extra", "name": "snet-extra"}]
    with pytest.raises(m.Refused, match="HOLD"):  # verdict R4-03 reproduction
        m.teardown_ready(plan, pre, studio, cap)


@pytest.mark.parametrize("mutate", ["cron-words", "cron-range", "port-bool", "port-range", "bypass-null",
                                    "storage-rules-null", "premium-null-rules"])
def test_r4_05_preflight_snapshot_values_are_restorable(plan, mutate):
    snap = copy.deepcopy(SNAPSHOT)
    if mutate.startswith("cron"):
        snap["oldJobs"] = {OLD_JOB: {"triggerType": "Schedule", "scheduleTriggerConfig": {
            "cronExpression": "every day at noon please" if mutate == "cron-words" else "0 25 * * *"}}}
    elif mutate == "port-bool":
        snap["oldApi"]["ingress"]["targetPort"] = True
    elif mutate == "port-range":
        snap["oldApi"]["ingress"]["targetPort"] = 70000
    elif mutate == "bypass-null":
        snap["registry"]["networkRuleBypassOptions"] = None
    elif mutate == "storage-rules-null":
        snap["storage"]["networkRuleSet"] = None
    else:
        snap["registry"]["sku"] = "Premium"
    data = json.dumps(snap).encode()
    p = m.build_plan(SUB, END, inputs(snapshot_bytes=data), run_id=RUN, now=NOW)
    with pytest.raises(m.Refused, match="R4-05"):
        m.preflight(p, data, pre_capture(p))


def test_r4_05_a_real_cron_passes(plan):
    assert m._cron_ok("*/15 0-6,22 * 1-12 1-5") and not m._cron_ok("60 * * * *") and not m._cron_ok("* * * *")


@pytest.mark.parametrize("where", ["whatif", "readback"])
def test_r4_07_logs_go_to_the_planned_workspace(plan, where):
    other = "dddddddd-0000-0000-0000-0000000000ff"
    if where == "whatif":
        w = network_whatif(plan)
        w["logAnalytics"] = workspace(plan, other)
        with pytest.raises(m.Refused, match="R4-07"):
            m.check_whatif_network(plan, w, TPL, PAR)
    else:
        cap = network_capture(plan)
        cap["logAnalytics"] = arm(plan["protected"]["logAnalytics"].replace("log-textvideo-dev", "log-other"),
                                  "Microsoft.OperationalInsights/workspaces", {"customerId": WS_CID}, False)
        with pytest.raises(m.Refused):
            m.verify_network(plan, r_whatif_network(plan), TPL, PAR, cap)


@pytest.mark.parametrize("mutate", ["region", "dedicated-profile"])
def test_r4_07_jobs_are_placed_in_eastus_consumption(plan, mutate):
    cap = full_capture(plan)
    job = cap["apps"][plan["apps"]["worker"]]
    if mutate == "region":
        job["location"] = "westus"
    else:
        job["properties"]["workloadProfileName"] = "D4"
    with pytest.raises(m.Refused, match="R4-07"):
        m.verify_full(plan, r_roles(plan), cap)


@pytest.mark.parametrize("mutate", ["failed-smoke-record", "close-before-record", "record-before-smoke-finished"])
def test_r4_08_only_a_successful_timely_smoke_record_authorizes_cutover(plan, mutate):
    cap = public_off_capture(plan)
    steps = forward_steps(plan, "public-off")
    i = next(n for n, st in enumerate(steps) if st[0] == "smoke")
    if mutate == "failed-smoke-record":  # verdict R4-08 reproduction
        steps[i] = steps[i][:3] + ("failed",) + steps[i][4:]
    elif mutate == "close-before-record":
        steps[i] = steps[i][:2] + ("2026-12-04T10:30:00Z",) + steps[i][3:]  # same time as the close intent
    else:
        steps[i] = steps[i][:2] + ("2026-12-04T09:59:00Z",) + steps[i][3:]
        steps = sorted(steps, key=lambda st: st[2])
    cap["journal"] = journal(*steps)
    with pytest.raises(m.Refused):
        m.verify_public_off(plan, r_smoke(plan), SNAP_BYTES, cap)


@pytest.mark.parametrize("mutate", ["endpoint-still-there", "no-acr-restore", "connection-left", "other-teardown"])
def test_r4_09_acr_downgrade_follows_the_teardown_lineage(plan, pre, studio, mutate):
    teardown = tear_receipt(plan, pre, studio)
    steps = forward_steps(plan) + rollback_steps() + teardown_steps(plan)
    if mutate == "no-acr-restore":
        steps = [st for st in steps if st[0] != "acr-restore"]
    cap = restore_capture(plan, "acr-sku-restored", steps=steps, studioReceipt=studio, teardownReceipt=teardown)
    if mutate == "endpoint-still-there":  # D126: the registry's endpoint, not the group
        cap["registryEndpointReadback"] = rb(200, body=arm(plan["endpoints"]["registry"], "endpoint", {}))
    elif mutate == "connection-left":
        cap["readback"]["registry"]["properties"]["privateEndpointConnections"] = [{"id": "x"}]
    elif mutate == "other-teardown":
        cap["teardownReceipt"] = stamp(dict(teardown, journalSeq=teardown["journalSeq"] + 1))
    with pytest.raises(m.Refused):
        m.verify_restore(plan, SNAP_BYTES, cap)


def test_r4_10_the_stop_time_gates_dispatch(plan):
    journal_refuses(plan, [("apps-apply", "intent", "2026-12-04T21:00:00Z", None, {})], "R4-10")  # exactly at stop
    m._journal(plan, journal(("rollback-start", "done", "2026-12-04T21:29:00Z", "ok", {}),
                             *mut("public-restore", "2026-12-04T21:30:00Z", "2026-12-04T21:31:00Z")))  # rollback is fine
    cap = full_capture(plan)
    cap["observedAtUtc"] = "2026-12-04T21:00:00Z"  # verdict R4-10 reproduction: exactly at the stop time
    with pytest.raises(m.Refused, match="D74"):
        m.verify_full(plan, r_roles(plan), cap)


# ================================================================ D87 Q1: the frozen journal schema
SCHEMA = json.loads((ROOT / "docs" / "a18-run-journal.schema.json").read_text())


def test_frozen_schema_names_exactly_the_checkers_kinds():
    defs = SCHEMA["$defs"]
    assert set(defs["mutationKind"]["enum"]) == m.MUTATIONS
    assert set(defs["recordKind"]["enum"]) == m.JOURNAL_KINDS - m.MUTATIONS


def test_frozen_schema_accepts_the_transcript_journal_and_refuses_bad_shapes(plan):
    jsonschema = pytest.importorskip("jsonschema")
    good = journal(*forward_steps(plan) + rollback_steps() + teardown_steps(plan) +
                   mut("delete-scope", "2026-12-04T13:15:00Z", "2026-12-04T13:16:00Z", outcome="unknown",
                       detail={"sendState": "unsent"}) + [
        ("reconcile", "done", "2026-12-04T13:20:00Z", "ok", {"target": target("delete-scope"), "readSha256": "f" * 64,
                                                            "disposition": "not-sent"})])
    jsonschema.validate(good, SCHEMA)
    m._journal(plan, good)  # and the checker accepts the same journal
    bad = copy.deepcopy(good)
    bad["entries"][0]["detail"].pop("target")  # an intent without its exact target
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad, SCHEMA)
    bad = copy.deepcopy(good)
    bad["entries"][1]["outcome"] = "unknown"  # unknown without the read digest
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad, SCHEMA)
    bad = copy.deepcopy(good)
    bad["entries"].append(dict(bad["entries"][-1], seq=len(bad["entries"]) + 1, phase="intent"))  # record intent
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad, SCHEMA)


# ================================================================ fresh pre-review of round 5 (22082cf): Mediums
def test_prereview5_f1_no_window_change_between_smoke_and_cutover(plan):
    cap = public_off_capture(plan)
    steps = forward_steps(plan, "public-off")
    i = next(n for n, st in enumerate(steps) if st[0] == "old-close")
    steps = steps[:i] + mut("apps-apply", "2026-12-04T10:10:00Z", "2026-12-04T10:20:00Z") + steps[i:]
    cap["journal"] = journal(*steps)
    with pytest.raises(m.Refused, match="after the smoke record"):
        m.verify_public_off(plan, r_smoke(plan), SNAP_BYTES, cap)


def test_prereview5_f2_f8_reconcile_rules(plan):
    api = plan["deployments"]["api"]
    unknown = mut("apps-apply", "2026-12-04T09:00:00Z", "2026-12-04T09:20:00Z", outcome="unknown")
    rec = ("reconcile", "done", "2026-12-04T09:30:00Z", "failed", {"target": api, "readSha256": "f" * 64,
                                                                    "disposition": "terminal"})
    journal_refuses(plan, unknown + [rec], "R5-01")  # a failed reconcile settles nothing
    journal_refuses(plan, [rec[:3] + ("ok",) + rec[4:]], "no unknown outcome pending")
    retried = unknown + mut("apps-apply", "2026-12-04T09:25:00Z", "2026-12-04T09:26:00Z", outcome="failed")
    entries, _, _ = m._journal(plan, journal(*retried))
    assert m._unresolved(entries)  # a fast failed retry does not settle the earlier unknown


def test_prereview5_f3_regate_without_a_second_reopen_and_a_superseding_proof(plan):
    public = r_restore(plan, "public-restored")
    steps = forward_steps(plan) + rollback_steps("public-restore")
    gate1 = r_gate(plan, public, steps)
    reopened = steps + [("old-intake-gate", "done", "2026-12-04T12:11:00Z", "ok", {"gateReceiptSha256": m.canonical_sha(gate1)})] + \
        mut("old-reopen", "2026-12-04T12:12:00Z", "2026-12-04T12:13:00Z", outcome="unknown") + \
        [("reconcile", "done", "2026-12-04T12:14:00Z", "ok",
          {"target": target("old-reopen"), "readSha256": "c" * 64, "disposition": "terminal"})] + \
        mut("writer-quiesce", "2026-12-04T12:15:00Z", "2026-12-04T12:16:00Z")
    gate2 = stamp(m.gate_old_intake(plan, public, {
        "journal": journal(*reopened), "writer": quiesce_capture(plan, observed="2026-12-04T12:18:00Z", steps=reopened),
        **dict(gate_deps(plan), deploymentsObservedAtUtc="2026-12-04T12:17:00Z")}))
    first_rows = [dict(r, atUtc="2026-12-04T12:20:00Z", outcome="failed", httpStatus=503) for r in old_path_rows()]
    rows = [dict(r, atUtc=f"2026-12-04T12:2{i + 2}:00Z") for i, r in enumerate(old_path_rows())]
    proven = reopened + [("old-intake-gate", "done", "2026-12-04T12:19:00Z", "ok", {"gateReceiptSha256": m.canonical_sha(gate2)}),
                         ("old-route-verified", "done", "2026-12-04T12:19:30Z", "ok", {"readSha256": "d" * 64}),
                         ("old-path-proof", "done", "2026-12-04T12:21:00Z", "ok", {"rowsSha256": m.canonical_sha(first_rows)}),
                         ("old-path-proof", "done", "2026-12-04T12:25:00Z", "ok", {"rowsSha256": m.canonical_sha(rows)})]
    cap = restore_capture(plan, "old-path-proven", steps=proven, publicReceipt=public, gateReceipt=gate2)
    cap.update(oldPathProof=rows, observedAtUtc="2026-12-04T12:26:00Z")
    assert m.verify_restore(plan, SNAP_BYTES, cap)["result"] == "PASS"


def test_prereview5_f4_acr_after_a_restarted_teardown(plan, pre, studio):
    full = forward_steps(plan) + rollback_steps()
    deleted = full + teardown_steps(plan)[:6]  # grants, scope and group deleted; the runner restarts
    again = empty_window(plan, tear_capture(plan))
    again.update(journal=journal(*deleted), windowGroupReadback=rb(404, "ResourceGroupNotFound"),
                 identities=identities(plan, "absent", code="ResourceGroupNotFound"),
                 principalRecord=tear_receipt(plan, pre, studio))
    again["children"]["parents"] = {p: rb(404, "ResourceGroupNotFound") for p in m._parents(plan)}
    second = stamp(m.teardown_ready(plan, pre, studio, again))
    done = deleted + teardown_steps(plan)[6:]
    cap = restore_capture(plan, "acr-sku-restored", steps=done, studioReceipt=studio, teardownReceipt=second)
    assert m.verify_restore(plan, SNAP_BYTES, cap)["result"] == "PASS"


# ================================================================ round 6: one regression per R5 High, L-44
STORAGE_ID = "/subscriptions/x/resourceGroups/rg-textvideo-dev/providers/Microsoft.Storage/storageAccounts/s"


@pytest.mark.parametrize("case", ["public-off-hidden-by-restore", "apply-hidden-by-retry"])
def test_r5_01_a_later_success_does_not_settle_an_earlier_attempt(plan, case):
    public = r_restore(plan, "public-restored")
    head = forward_steps(plan)
    if case == "public-off-hidden-by-restore":  # verdict R5-01 reproduction: same storage ID, different operation
        extra = mut("public-off", "2026-12-04T11:30:00Z", "2026-12-04T11:31:00Z", outcome="unknown",
                    detail={"target": STORAGE_ID}) + \
            mut("public-restore", "2026-12-04T12:03:00Z", "2026-12-04T12:04:00Z", detail={"target": STORAGE_ID})
        steps = head + extra[:2] + [("rollback-start", "done", "2026-12-04T11:59:00Z", "ok", {})] + \
            mut("writer-quiesce", "2026-12-04T12:00:00Z", "2026-12-04T12:01:00Z") + extra[2:]
    else:  # an unknown apply, then a successful retry of the same deployment
        dep = plan["deployments"]["api"]
        steps = head + mut("apps-apply", "2026-12-04T11:30:00Z", "2026-12-04T11:40:00Z", outcome="unknown",
                           detail={"target": dep}) + \
            mut("apps-apply", "2026-12-04T11:41:00Z", "2026-12-04T11:50:00Z", detail={"target": dep}) + \
            rollback_steps("public-restore")
    cap = {"journal": journal(*steps), "writer": quiesce_capture(plan, steps=steps), **gate_deps(plan)}
    with pytest.raises(m.Refused, match="not reconciled"):
        m.gate_old_intake(plan, public, cap)


def test_r5_01_reconcile_binds_to_the_attempt_and_its_operation(plan):
    dep = plan["deployments"]["api"]
    unknown = [("apps-apply", "intent", "2026-12-04T09:00:00Z", None, {"target": dep, "attemptId": "a1"}),
               ("apps-apply", "done", "2026-12-04T09:20:00Z", "unknown",
                {"target": dep, "attemptId": "a1", "readSha256": "e" * 64, "readAtUtc": "2026-12-04T09:19:00Z"})]
    rec = {"attemptId": "a1", "target": dep, "readSha256": "f" * 64, "disposition": "terminal"}
    journal_refuses(plan, unknown + [("reconcile", "done", "2026-12-04T09:30:00Z", "ok", dict(rec, operationId=""))],
                    "operationId")
    journal_refuses(plan, unknown + [("reconcile", "done", "2026-12-04T09:30:00Z", "ok",
                                      dict(rec, attemptId="a2", operationId="op"))], "no unknown outcome pending")
    journal_refuses(plan, unknown[:1] + [unknown[1][:4] + (dict(unknown[1][4], attemptId="a9"),)], "different target or attempt")
    journal_refuses(plan, unknown + [("apps-apply", "intent", "2026-12-04T09:40:00Z", None, {"target": dep, "attemptId": "a1"})],
                    "unique attemptId")
    ok = m._journal(plan, journal(*unknown + [("reconcile", "done", "2026-12-04T09:30:00Z", "ok", dict(rec, operationId="op-1"))]))
    assert not m._unresolved(ok[0])


def test_r5_01_gate_needs_the_public_receipt_after_a_shared_reconcile(plan):
    public = r_restore(plan, "public-restored")  # observed 12:05
    steps = forward_steps(plan) + rollback_steps("public-restore")
    i = next(n for n, st in enumerate(steps) if st[0] == "public-restore" and st[1] == "done")
    steps = steps[:i] + [steps[i][:3] + ("unknown",) + steps[i][4:]] + \
        [("reconcile", "done", "2026-12-04T12:05:30Z", "ok", {"target": target("public-restore"), "readSha256": "f" * 64,
                                                             "disposition": "terminal"})] + steps[i + 1:]
    with pytest.raises(m.Refused, match="R4-04"):
        m.gate_old_intake(plan, public, {"journal": journal(*steps), "writer": quiesce_capture(plan, steps=steps),
                                         **dict(gate_deps(plan), deploymentsObservedAtUtc="2026-12-04T12:06:00Z")})


@pytest.mark.parametrize("verified", [True, False])
def test_r5_02_an_already_restored_old_route_is_proven_read_only(plan, verified):
    """Verdict R5-02 reproduction: Studio on the stopped window API, an earlier reopen failed, a re-fence and a
    fresh gate, and the old route already matches the snapshot. With an old-route-verified record (fresh
    read-only proof) and the old-path rows, the old path is proven without a redundant write."""
    public = r_restore(plan, "public-restored")
    steps = forward_steps(plan) + rollback_steps("public-restore")
    gate1 = r_gate(plan, public, steps)
    failed = steps + [("old-intake-gate", "done", "2026-12-04T12:11:00Z", "ok", {"gateReceiptSha256": m.canonical_sha(gate1)})] + \
        mut("old-reopen", "2026-12-04T12:12:00Z", "2026-12-04T12:13:00Z", outcome="failed") + \
        mut("writer-quiesce", "2026-12-04T12:15:00Z", "2026-12-04T12:16:00Z")
    gate2 = stamp(m.gate_old_intake(plan, public, {
        "journal": journal(*failed), "writer": quiesce_capture(plan, observed="2026-12-04T12:18:00Z", steps=failed),
        **dict(gate_deps(plan), deploymentsObservedAtUtc="2026-12-04T12:17:00Z")}))
    rows = [dict(r, atUtc=f"2026-12-04T12:2{i + 2}:00Z") for i, r in enumerate(old_path_rows())]
    tail = [("old-intake-gate", "done", "2026-12-04T12:19:00Z", "ok", {"gateReceiptSha256": m.canonical_sha(gate2)})]
    if verified:
        tail.append(("old-route-verified", "done", "2026-12-04T12:20:00Z", "ok", {"readSha256": "d" * 64}))
    tail.append(("old-path-proof", "done", "2026-12-04T12:25:00Z", "ok", {"rowsSha256": m.canonical_sha(rows)}))
    cap = restore_capture(plan, "old-path-proven", steps=failed + tail, publicReceipt=public, gateReceipt=gate2)
    cap.update(oldPathProof=rows, observedAtUtc="2026-12-04T12:26:00Z")
    if verified:
        assert m.verify_restore(plan, SNAP_BYTES, cap)["result"] == "PASS"
    else:
        with pytest.raises(m.Refused, match="R5-02"):
            m.verify_restore(plan, SNAP_BYTES, cap)


@pytest.mark.parametrize("mutate", ["nic-read-not-listed", "unplanned-nic-read", "endpoint-other-nic"])
def test_r5_03_every_group_member_is_reconciled_before_the_group_delete(plan, pre, studio, mutate):
    cap = tear_capture(plan)
    nic = plan["nics"]["blob"]
    if mutate == "nic-read-not-listed":  # verdict R5-03 reproduction
        cap["groupResources"] = [r for r in cap["groupResources"] if r["id"] != nic]
        cap["nics"][nic]["properties"]["privateEndpoint"] = {"id": plan["endpoints"]["blob"] + "-other"}
    elif mutate == "unplanned-nic-read":
        other = nic + "-2"
        cap["nics"][other] = arm(other, "nic", {"privateEndpoint": {"id": plan["endpoints"]["blob"]}}, False)
    else:
        ep = cap["children"]["parents"][plan["endpoints"]["blob"]]["body"]["properties"]
        ep["networkInterfaces"] = [{"id": nic}, {"id": nic + "-2"}]
    with pytest.raises(m.Refused, match="HOLD"):
        m.teardown_ready(plan, pre, studio, cap)


def test_r5_03_receipt_lists_the_reconciled_group_members(plan, pre, studio):
    out = m.teardown_ready(plan, pre, studio, tear_capture(plan))
    assert plan["nics"]["blob"].lower() in out["groupMembersReconciled"] and \
        plan["vnetId"].lower() in out["groupMembersReconciled"]


@pytest.mark.parametrize("bad", ["intent-with-outcome", "extra-top-key", "no-detail", "keep-without-id",
                                 "gate-record-without-digest"])
def test_l44_journal_shape_matches_the_frozen_schema(plan, bad):
    j = journal(*forward_steps(plan, "group-create") + [
        ("owner-table-decision", "done", "2026-12-04T08:07:00Z", "ok",
         {"decision": "keep", "resourceId": plan["dataScopes"]["table"]})])
    m._journal(plan, j)
    e = j["entries"]
    if bad == "intent-with-outcome":
        e[0]["outcome"] = "ok"
    elif bad == "extra-top-key":
        j["note"] = "x"
    elif bad == "no-detail":
        del e[0]["detail"]
    elif bad == "keep-without-id":
        e[2]["detail"]["resourceId"] = "table"
    else:
        e[2].update(kind="old-intake-gate", detail={})
    with pytest.raises(m.Refused):
        m._journal(plan, j)


def test_r5_07_verify_gone_refuses_an_unresolved_delete(plan, pre, studio):
    out = tear_receipt(plan, pre, studio)
    gone = gone_capture(plan)
    gone["journal"] = journal(*forward_steps(plan) + rollback_steps() + teardown_steps(plan) +
                              mut("delete-scope", "2026-12-04T13:12:00Z", "2026-12-04T13:13:00Z", outcome="unknown"))
    with pytest.raises(m.Refused, match="unresolved"):
        m.verify_gone(plan, pre, out, gone)


def test_frozen_schema_accepts_every_round6_fixture_journal(plan):
    jsonschema = pytest.importorskip("jsonschema")
    for steps in (forward_steps(plan) + rollback_steps() + teardown_steps(plan),
                  forward_steps(plan) + mut("apps-apply", "2026-12-04T11:30:00Z", "2026-12-04T11:40:00Z", outcome="unknown") +
                  [("reconcile", "done", "2026-12-04T11:45:00Z", "ok", {"target": target("apps-apply"),
                                                                       "readSha256": "f" * 64, "disposition": "terminal"})] +
                  [("old-route-verified", "done", "2026-12-04T11:50:00Z", "ok", {"readSha256": "d" * 64})]):
        j = journal(*steps)
        jsonschema.validate(j, SCHEMA)
        m._journal(plan, j)


# --- Round-6 pre-review (fresh agent on b2a9cb9): H-1, H-2, M-1, M-2 -------------------------------------------

def test_prereview6_h1_a_reopen_before_any_gate_is_refused(plan):
    """H-1: an old-intake reopen journaled before the quiesce and gate (two live writers) can't be accepted."""
    steps = forward_steps(plan) + mut("old-reopen", "2026-12-04T11:30:00Z", "2026-12-04T11:31:00Z") + \
        rollback_steps("public-restore")
    with pytest.raises(m.Refused, match="H-1|R6-02"):
        m.gate_old_intake(plan, r_restore(plan, "public-restored"),
                          {"journal": journal(*steps), "writer": quiesce_capture(plan, steps=steps), **gate_deps(plan)})


def test_prereview6_h1_a_reopen_after_other_work_since_the_gate_is_refused(plan):
    steps = forward_steps(plan) + rollback_steps("old-intake-gate") + \
        mut("writer-quiesce", "2026-12-04T12:12:00Z", "2026-12-04T12:12:30Z") + \
        mut("old-reopen", "2026-12-04T12:13:00Z", "2026-12-04T12:14:00Z")
    with pytest.raises(m.Refused, match="H-1"):
        m._journal(plan, journal(*steps))


def test_prereview6_h2_no_forward_work_after_the_rollback_began(plan):
    """H-2: a window apply after the old path is proven (window writer redeployed) is refused at ingress, and
    studio-restored refuses any other work since the old-path proof."""
    steps = forward_steps(plan) + rollback_steps("old-path-proof") + \
        mut("apps-apply", "2026-12-04T12:26:00Z", "2026-12-04T12:28:00Z")
    with pytest.raises(m.Refused, match="H-2"):
        m._journal(plan, journal(*steps))
    steps = forward_steps(plan) + rollback_steps("old-path-proof") + \
        mut("writer-quiesce", "2026-12-04T12:26:00Z", "2026-12-04T12:27:00Z") + rollback_steps()[-2:]
    cap = restore_capture(plan, "studio-restored", steps=steps, oldPathReceipt=r_restore(plan, "old-path-proven"))
    with pytest.raises(m.Refused, match="H-2"):
        m.verify_restore(plan, SNAP_BYTES, cap)


def test_prereview6_m1_terminal_reconcile_binds_to_the_attempts_operation(plan):
    dep = plan["deployments"]["api"]
    j = [("apps-apply", "intent", "2026-12-04T09:00:00Z", None, {"target": dep, "attemptId": "a1"}),
         ("apps-apply", "done", "2026-12-04T09:20:00Z", "unknown",
          {"target": dep, "attemptId": "a1", "operationId": "op-A", "readSha256": "e" * 64,
           "readAtUtc": "2026-12-04T09:19:00Z"})]
    bad = j + [("reconcile", "done", "2026-12-04T09:30:00Z", "ok", {"attemptId": "a1", "target": dep,
                "readSha256": "f" * 64, "disposition": "terminal", "operationId": "op-B"})]
    with pytest.raises(m.Refused, match="M-1"):
        m._journal(plan, journal(*bad))
    good = j + [("reconcile", "done", "2026-12-04T09:30:00Z", "ok", {"attemptId": "a1", "target": dep,
                 "readSha256": "f" * 64, "disposition": "terminal", "operationId": "op-A"})]
    assert not m._unresolved(m._journal(plan, journal(*good))[0])


def test_prereview6_m2_not_sent_deployment_that_exists_holds_the_gate(plan):
    roles = plan["deployments"]["roles"]
    steps = forward_steps(plan)
    # replace nothing: add an unknown roles attempt reconciled not-sent, while the roles deployment reads 200
    extra = [("roles-apply", "intent", "2026-12-04T11:25:00Z", None, {"target": roles, "attemptId": "r-ns"}),
             ("roles-apply", "done", "2026-12-04T11:26:00Z", "unknown",
              {"target": roles, "attemptId": "r-ns", "readSha256": "e" * 64, "readAtUtc": "2026-12-04T11:25:30Z",
               "sendState": "unsent"}),
             ("reconcile", "done", "2026-12-04T11:27:00Z", "ok",
              {"attemptId": "r-ns", "target": roles, "readSha256": "f" * 64, "disposition": "not-sent"})]
    js = m._journal(plan, journal(*steps + extra))[0]
    assert m._k(roles) in m._not_sent_deployments(js)


# --- Round 7 (verdict on beaf43e, review 6): R6-01..R6-04 and the pre-dispatch stage (Scott: Q1-Q3 yes) ----------

def _unknown_then(plan, done_detail, reconcile_detail):
    dep = plan["deployments"]["api"]
    return [("apps-apply", "intent", "2026-12-04T09:00:00Z", None, {"target": dep, "attemptId": "a1"}),
            ("apps-apply", "done", "2026-12-04T09:20:00Z", "unknown",
             {"target": dep, "attemptId": "a1", "readSha256": "e" * 64, "readAtUtc": "2026-12-04T09:19:00Z",
              **done_detail}),
            ("reconcile", "done", "2026-12-04T09:30:00Z", "ok",
             {"attemptId": "a1", "target": dep, "readSha256": "f" * 64, **reconcile_detail})]


def test_r6_01_not_sent_needs_an_unwritten_request_and_no_operation(plan):
    """Verdict R6-01: an attempt Azure accepted (it has an operation ID, or the request was written) can't be
    cleared as not-sent; a missing activity-log row is not proof."""
    journal_refuses(plan, _unknown_then(plan, {"operationId": "op-A", "sendState": "sent"},
                                        {"disposition": "not-sent"}), "R6-01")
    journal_refuses(plan, _unknown_then(plan, {"sendState": "sent"}, {"disposition": "not-sent"}), "R6-01")
    journal_refuses(plan, _unknown_then(plan, {"operationId": "op-A", "sendState": "unsent"},
                                        {"disposition": "not-sent"}), "R6-01")
    ok = m._journal(plan, journal(*_unknown_then(plan, {"sendState": "unsent"}, {"disposition": "not-sent"})))[0]
    assert not m._unresolved(ok)


def test_r6_01_terminal_evidence_is_bound_to_the_exact_attempt(plan):
    """Verdict R6-01 second case: an unknown apply borrowing a previous attempt's operation ID."""
    dep = plan["deployments"]["api"]
    first = [("apps-apply", "intent", "2026-12-04T08:50:00Z", None, {"target": dep, "attemptId": "a0"}),
             ("apps-apply", "done", "2026-12-04T08:55:00Z", "ok", {"target": dep, "attemptId": "a0", "operationId": "op-0"})]
    journal_refuses(plan, first + _unknown_then(plan, {"sendState": "sent"},
                                                {"disposition": "terminal", "operationId": "op-0"}), "another attempt")
    # a lost response: the recovered operation needs a positive activity-log match
    journal_refuses(plan, _unknown_then(plan, {"sendState": "sent"},
                                        {"disposition": "terminal", "operationId": "op-1", "activityLogSha256": None}),
                    "activity-log")
    ok = m._journal(plan, journal(*first + _unknown_then(plan, {"sendState": "sent"}, {
        "disposition": "terminal", "operationId": "op-1"})))[0]
    assert not m._unresolved(ok)


def test_r6_02_rollback_start_is_one_way_and_comes_first(plan):
    """Verdict R6-02: a gate on an already-converged writer with no quiesce intent left the forward phase open.
    Now the gate, every rollback mutation and the gate record need rollback-start, and forward work is refused
    after it, quiesce or not."""
    public = r_restore(plan, "public-restored")
    no_quiesce = forward_steps(plan) + rollback_steps("public-restore", quiesce=False)
    assert no_quiesce[0 - 3][0] == "rollback-start"
    journal_refuses(plan, no_quiesce + mut("apps-apply", "2026-12-04T12:05:00Z", "2026-12-04T12:06:00Z"), "R6-02")
    journal_refuses(plan, forward_steps(plan) + mut("public-restore", "2026-12-04T12:03:00Z", "2026-12-04T12:04:00Z"),
                    "R6-02")
    journal_refuses(plan, forward_steps(plan) + [("old-intake-gate", "done", "2026-12-04T12:11:00Z", "ok",
                                                  {"gateReceiptSha256": "b" * 64})], "R6-02")
    twice = forward_steps(plan) + [("rollback-start", "done", "2026-12-04T11:58:00Z", "ok", {})] + \
        rollback_steps("public-restore")
    journal_refuses(plan, twice, "once")
    gate = m.gate_old_intake(plan, public, {"journal": journal(*no_quiesce),
                                            "writer": quiesce_capture(plan, steps=no_quiesce), **gate_deps(plan)})
    assert gate["result"] == "PASS"


def test_r6_03_an_endpoint_nic_the_checker_never_saw_holds_the_group(plan, pre, studio):
    """Verdict R6-03 reproduction: the endpoint references its planned NIC, but the NIC is in neither the group
    listing nor the exact NIC reads."""
    cap = tear_capture(plan)
    nic = plan["nics"]["blob"]
    cap["groupResources"] = [r for r in cap["groupResources"] if r["id"] != nic]
    cap["nics"].pop(nic)
    with pytest.raises(m.Refused, match="HOLD"):
        m.teardown_ready(plan, pre, studio, cap)
    out = m.teardown_ready(plan, pre, studio, tear_capture(plan))
    assert nic.lower() in out["groupMembersReconciled"] and plan["windowGroup"] in out["keptForLater"]  # D126


def test_r6_04_the_gate_record_follows_the_gate_observation(plan):
    public = r_restore(plan, "public-restored")
    steps = forward_steps(plan) + rollback_steps("public-restore")
    gate = r_gate(plan, public, steps)  # observed after 12:04
    early = steps + [("old-intake-gate", "done", "2026-12-04T12:04:30Z", "ok", {"gateReceiptSha256": m.canonical_sha(gate)}),
                     ("old-route-verified", "done", "2026-12-04T12:12:00Z", "ok", {"readSha256": "d" * 64}),
                     ("old-path-proof", "done", "2026-12-04T12:21:00Z", "ok",
                      {"rowsSha256": m.canonical_sha(old_path_rows())})]
    if m._utc(gate["gateAtUtc"], "g") <= m._utc("2026-12-04T12:04:30Z", "g"):
        pytest.skip("fixture gate observed before the early record")
    cap = restore_capture(plan, "old-path-proven", steps=early, publicReceipt=public, gateReceipt=gate)
    with pytest.raises(m.Refused, match="R6-04"):
        m.verify_restore(plan, SNAP_BYTES, cap)


def test_pre_dispatch_refuses_before_send_and_returns_the_entry_to_persist(plan):
    """ChatGPT round-6 Q1 (Scott: ship it): the runner calls pre-dispatch before every Azure change."""
    head = journal(*forward_steps(plan) + rollback_steps("public-restore"))
    apply = {"kind": "apps-apply", "atUtc": "2026-12-04T12:05:00Z",
             "detail": {"target": plan["deployments"]["api"], "attemptId": "late-1"}}
    with pytest.raises(m.Refused, match="R6-02"):  # forward work after rollback-start, refused before it is sent
        pre_dispatch_auto(plan, {"journal": head, "intent": apply})
    fwd = journal(*forward_steps(plan, "owner-seed"))
    ok = pre_dispatch_auto(plan, {"journal": fwd, "intent": {
        "kind": "studio-switch", "atUtc": "2026-12-04T09:40:00Z",
        "detail": {"target": "studio-origin", "attemptId": "sw-1", "from": SNAPSHOT["studioOrigin"],
                   "to": f"https://{FQDN}"}}})
    assert ok["entry"]["seq"] == len(fwd["entries"]) + 1 and \
        ok["entry"]["prevSha256"] == m.canonical_sha(fwd["entries"][-1])
    pending = journal(*forward_steps(plan, "owner-seed")[:-1] + [
        ("owner-seed", "done", "2026-12-04T09:36:00Z", "unknown")])
    with pytest.raises(m.Refused, match="R6-01"):  # forward work waits for every unknown attempt
        pre_dispatch_auto(plan, {"journal": pending, "intent": {
            "kind": "studio-switch", "atUtc": "2026-12-04T09:40:00Z",
            "detail": {"target": "studio-origin", "attemptId": "sw-1", "from": SNAPSHOT["studioOrigin"],
                       "to": f"https://{FQDN}"}}})
    with pytest.raises(m.Refused, match="exactly"):
        pre_dispatch_auto(plan, {"journal": fwd, "intent": dict(apply, seq=9)})


def test_frozen_schema_accepts_every_round7_fixture_journal(plan):
    jsonschema = pytest.importorskip("jsonschema")
    v = jsonschema.Draft202012Validator(SCHEMA)
    for steps in (forward_steps(plan) + rollback_steps(), _unknown_then(plan, {"sendState": "unsent"},
                                                                         {"disposition": "not-sent"})):
        v.validate(journal(*steps))


# --- Round-7 pre-review (fresh agent on 15c8c4c): H-1 owner-configuration attempts, M-1 honest send state ------

def test_prereview7_h1_an_unknown_studio_switch_is_settled_by_a_fresh_read(plan):
    """H-1: an unknown Studio switch (owner configuration, no ARM operation, request written) can't be not-sent or
    terminal; without `observed` the gate would hold forever. A fresh read after the attempt settles it."""
    sw = {"from": SNAPSHOT["studioOrigin"], "to": f"https://{FQDN}"}
    head = forward_steps(plan, "owner-seed") + [
        ("studio-switch", "intent", "2026-12-04T09:40:00Z", None, dict(sw, attemptId="sw-1")),
        ("studio-switch", "done", "2026-12-04T09:45:00Z", "unknown",
         dict(sw, attemptId="sw-1", sendState="sent", readSha256="e" * 64, readAtUtc="2026-12-04T09:44:00Z"))]
    rec = {"attemptId": "sw-1", "target": "studio-origin", "readSha256": "f" * 64, "disposition": "observed",
           "observedState": "applied", "readAtUtc": "2026-12-04T09:50:00Z"}
    for bad in ({"disposition": "not-sent"}, {"observedState": "maybe"},
                {"readAtUtc": "2026-12-04T09:44:00Z"}):  # read not after the attempt
        journal_refuses(plan, head + [("reconcile", "done", "2026-12-04T09:51:00Z", "ok", dict(rec, **bad))],
                        "R6-01|H-1")
    settled = head + [("reconcile", "done", "2026-12-04T09:51:00Z", "ok", rec)]
    assert not m._unresolved(m._journal(plan, journal(*settled))[0])
    steps = settled + rollback_steps("public-restore")
    gate = m.gate_old_intake(plan, r_restore(plan, "public-restored"),
                             {"journal": journal(*steps), "writer": quiesce_capture(plan, steps=steps), **gate_deps(plan)})
    assert gate["result"] == "PASS"
    # ARM kinds can't use observed: their delayed operation could still land
    dep = plan["deployments"]["api"]
    arm_unknown = [("apps-apply", "intent", "2026-12-04T09:00:00Z", None, {"target": dep, "attemptId": "a1"}),
                   ("apps-apply", "done", "2026-12-04T09:20:00Z", "unknown",
                    {"target": dep, "attemptId": "a1", "sendState": "sent", "readSha256": "e" * 64,
                     "readAtUtc": "2026-12-04T09:19:00Z"}),
                   ("reconcile", "done", "2026-12-04T09:30:00Z", "ok",
                    {"attemptId": "a1", "target": dep, "readSha256": "f" * 64, "disposition": "observed",
                     "observedState": "applied", "readAtUtc": "2026-12-04T09:29:00Z"})]
    journal_refuses(plan, arm_unknown, "H-1")


def test_prereview7_m1_an_unknown_done_without_send_state_cannot_be_not_sent(plan):
    """M-1: the helper no longer assumes `unsent`; a done that doesn't say so can't be reconciled not-sent."""
    journal_refuses(plan, _unknown_then(plan, {}, {"disposition": "not-sent"}), "R6-01")


# --- Round 8 (verdict on 38c1901, review 7; D107: Q1-Q3 yes) -------------------------------------------------------

def test_r7_01_a_delete_needs_a_current_teardown_receipt(plan, pre, studio):
    full = forward_steps(plan) + rollback_steps()
    tear = tear_capture(plan)
    receipt = tear_receipt(plan, pre, studio, tear)
    grant = receipt["deleteInOrder"][0]
    intent = {"kind": "delete-grant", "atUtc": "2026-12-04T12:45:00Z", "detail": {"target": grant, "attemptId": "d1"}}
    with pytest.raises(m.Refused, match="R7-01"):  # no receipt
        pre_dispatch_auto(plan, {"journal": journal(*full), "intent": intent})
    with pytest.raises(m.Refused, match="R7-01|changed before"):  # the journal moved on: a stale receipt
        moved = full + [("evidence-check", "done", "2026-12-04T12:40:00Z", "ok", {})]
        pre_dispatch_auto(plan, {"journal": journal(*moved), "intent": intent, "authorization": receipt})
    with pytest.raises(m.Refused, match="R7-01"):  # not in deleteInOrder
        pre_dispatch_auto(plan, {"journal": journal(*full), "authorization": receipt,
                              "intent": dict(intent, detail={"target": grant + "x", "attemptId": "d1"})})


def test_r7_02_a_reopen_needs_the_current_gate_and_follows_its_observation(plan):
    public = r_restore(plan, "public-restored")
    steps = forward_steps(plan) + rollback_steps("public-restore")
    gate = r_gate(plan, public, steps)
    gated = steps + [("old-intake-gate", "done", "2026-12-04T12:11:00Z", "ok", {"gateReceiptSha256": m.canonical_sha(gate)})]
    reopen = {"kind": "old-reopen", "atUtc": "2026-12-04T12:12:00Z",
              "detail": {"target": target("old-reopen"), "attemptId": "r1"}}
    assert pre_dispatch_auto(plan, {"journal": journal(*gated), "intent": reopen, "authorization": gate})["result"] == "PASS"
    with pytest.raises(m.Refused, match="R7-02"):  # no receipt
        pre_dispatch_auto(plan, {"journal": journal(*gated), "intent": reopen})
    early = steps + [("old-intake-gate", "done", "2026-12-04T12:04:30Z", "ok", {"gateReceiptSha256": m.canonical_sha(gate)})]
    with pytest.raises(m.Refused, match="R7-02"):  # verdict: a reopen before the gate's observation
        pre_dispatch_auto(plan, {"journal": journal(*early), "authorization": gate,
                              "intent": dict(reopen, atUtc="2026-12-04T12:04:40Z")})
    stale = gated + mut("public-restore", "2026-12-04T12:11:30Z", "2026-12-04T12:11:40Z")
    with pytest.raises(m.Refused, match="R7-02|R6-04|gate"):  # verdict: a shared-network change after the gate
        pre_dispatch_auto(plan, {"journal": journal(*stale), "intent": reopen, "authorization": gate})


@pytest.mark.parametrize("where", ["group", "child"])
def test_r7_03_a_truncated_listing_holds_the_group(plan, pre, studio, where):
    cap = tear_capture(plan)
    if where == "group":  # verdict: the first page read still points at a continuation page
        cap["listingPages"]["groupResources"][0]["nextLink"] = "https://management.azure.com/group/resources?page=2"
    else:
        vnet = next(iter(cap["listingPages"]["subnets"]))
        cap["listingPages"]["subnets"][vnet] = []
    with pytest.raises(m.Refused, match="HOLD"):
        m.teardown_ready(plan, pre, studio, cap)
    chained = tear_capture(plan)
    url, n = f"{m.ARM}{plan['windowGroup']}/resources", len(chained["groupResources"])
    chained["listingPages"]["groupResources"] = [
        {"requestUrl": url + "?api-version=2024-03-01", "count": n - 1, "nextLink": url + "?$skiptoken=2",
         "ids": [x["id"] for x in chained["groupResources"][:-1]]},
        {"requestUrl": url + "?$skiptoken=2", "count": 1, "ids": [chained["groupResources"][-1]["id"]]}]
    out = m.teardown_ready(plan, pre, studio, chained)
    assert out["cascadingMembers"] == [] and plan["windowGroup"] in out["keptForLater"]  # D126: no group delete


def test_r7_04_a_probe_launch_is_its_own_attempt_settled_by_its_execution(plan):
    job = plan["probeJob"]
    launch = [("job-start", "intent", "2026-12-04T09:30:00Z", None, {"target": job, "attemptId": "j1"}),
              ("job-start", "done", "2026-12-04T09:31:00Z", "unknown",
               {"target": job, "attemptId": "j1", "sendState": "sent", "readSha256": "e" * 64,
                "readAtUtc": "2026-12-04T09:30:50Z"})]
    head = forward_steps(plan, "apps-apply")
    observed = {"attemptId": "j1", "target": job, "readSha256": "f" * 64, "disposition": "observed",
                "observedState": "not-applied", "readAtUtc": "2026-12-04T09:32:00Z"}
    journal_refuses(plan, head + launch + [("reconcile", "done", "2026-12-04T09:33:00Z", "ok", observed)], "H-1|R9-04")
    term = {"attemptId": "j1", "target": job, "readSha256": "f" * 64, "disposition": "terminal", "operationId": "op-j1"}
    journal_refuses(plan, head + launch + [("reconcile", "done", "2026-12-04T09:33:00Z", "ok", term)], "R9-04")
    good = head + launch + [("reconcile", "done", "2026-12-04T09:33:00Z", "ok",
                             exec_terminal("j1", job, job + "/executions/e1"))]
    assert not m._unresolved(m._journal(plan, journal(*good))[0])
    journal_refuses(plan, head + [("job-start", "intent", "2026-12-04T09:30:00Z", None,
                                   {"target": job + "-other", "attemptId": "j2"})], "R7-04")
    journal_refuses(plan, head + [("job-start", "intent", "2026-12-04T09:30:00Z", None, {"target": job, "attemptId": "j3"}),
                                  ("job-start", "done", "2026-12-04T09:31:00Z", "ok", {"target": job, "attemptId": "j3"})],
                    "R7-04")
    after = forward_steps(plan) + rollback_steps("public-restore")
    journal_refuses(plan, after + [("job-start", "intent", "2026-12-04T12:05:00Z", None,
                                    {"target": job, "attemptId": "j4"})], "R6-02")


def test_r7_05_recovered_operation_evidence_is_the_matching_terminal_event(plan):
    def case(event):
        return _unknown_then(plan, {"sendState": "sent"}, {
            "disposition": "terminal", "operationId": "op-1", "activityLogEvent": event,
            "activityLogSha256": m.canonical_sha(event)})
    for bad in ({"clientRequestId": "other", "operationId": "op-1", "status": "Succeeded"},
                {"clientRequestId": "a1", "operationId": "op-2", "status": "Succeeded"},
                {"clientRequestId": "a1", "operationId": "op-1", "status": "Accepted"}):
        journal_refuses(plan, case(bad), "R7-05|M-2|H-1")
    ev = {"clientRequestId": "a1", "resourceId": plan["deployments"]["api"], "operationId": "op-1", "status": "Failed"}
    tampered = case(ev)
    tampered[-1][4]["activityLogSha256"] = "0" * 64
    journal_refuses(plan, tampered, "R7-05|M-2")
    assert not m._unresolved(m._journal(plan, journal(*case(ev)))[0])


def test_frozen_schema_accepts_every_round8_fixture_journal(plan):
    jsonschema = pytest.importorskip("jsonschema")
    job = plan["probeJob"]
    steps = forward_steps(plan, "apps-apply") + [
        ("job-start", "intent", "2026-12-04T09:30:00Z", None, {"target": job, "attemptId": "j1"}),
        ("job-start", "done", "2026-12-04T09:31:00Z", "ok", {"target": job, "attemptId": "j1",
                                                             "executionId": job + "/executions/e1"})]
    j = journal(*steps)
    jsonschema.validate(j, SCHEMA)
    m._journal(plan, j)


# --- Round-8 pre-review (fresh agent on bb3e226): H-1 the chain is bound to its listing; M-1, M-2, M-4 ------------

@pytest.mark.parametrize("bad", ["extra-page", "wrong-url", "filtered"])
def test_prereview8_h1_the_page_chain_describes_this_listing(plan, pre, studio, bad):
    cap = tear_capture(plan)
    url, n = f"{m.ARM}{plan['windowGroup']}/resources", len(cap["groupResources"])
    if bad == "extra-page":  # reproduction: 5 members on a page 2 that were never captured
        cap["listingPages"]["groupResources"] = [{"requestUrl": url, "count": n, "nextLink": url + "?p=2"},
                                                 {"requestUrl": url + "?p=2", "count": 5}]
    elif bad == "wrong-url":
        cap["listingPages"]["groupResources"] = [{"requestUrl": "https://example.invalid/anything", "count": n}]
    else:
        cap["listingPages"]["groupResources"] = [{"requestUrl": url + "?$top=1", "count": n}]
    with pytest.raises(m.Refused, match="HOLD"):
        m.teardown_ready(plan, pre, studio, cap)


def test_prereview8_m1_verify_gone_refuses_an_unauthorized_delete(plan, pre, studio):
    second = m.teardown_ready(plan, pre, studio, tear_capture(plan))
    full = forward_steps(plan) + rollback_steps()
    rogue = full + mut("delete-scope", "2026-12-04T12:47:00Z", "2026-12-04T12:48:00Z",
                       detail={"target": plan["dataScopes"]["table"]})
    gone = gone_capture(plan)
    gone["journal"] = journal(*rogue)
    with pytest.raises(m.Refused, match="R7-01"):
        m.verify_gone(plan, pre, stamp(second), gone)


def test_prereview8_m2_an_execution_belongs_to_one_launch(plan):
    job = plan["probeJob"]
    e1 = job + "/executions/e1"
    steps = forward_steps(plan, "apps-apply") + [
        ("job-start", "intent", "2026-12-04T09:30:00Z", None, {"target": job, "attemptId": "j1"}),
        ("job-start", "done", "2026-12-04T09:31:00Z", "ok", {"target": job, "attemptId": "j1", "executionId": e1}),
        ("job-start", "intent", "2026-12-04T09:32:00Z", None, {"target": job, "attemptId": "j2"}),
        ("job-start", "done", "2026-12-04T09:33:00Z", "unknown", {"target": job, "attemptId": "j2", "sendState": "sent",
                                                                 "readSha256": "e" * 64, "readAtUtc": "2026-12-04T09:32:30Z"}),
        ("reconcile", "done", "2026-12-04T09:34:00Z", "ok", exec_terminal("j2", job, e1, end="2026-12-04T09:33:30Z"))]
    journal_refuses(plan, steps, "M-2|R9-04")


def test_prereview8_m4_no_delete_while_unresolved_and_no_second_delete(plan, pre, studio):
    full = forward_steps(plan) + rollback_steps()
    tear = tear_capture(plan)
    tear["journal"] = journal(*full)
    receipt = tear_receipt(plan, pre, studio, tear)
    group = {"kind": "delete-endpoint", "atUtc": "2026-12-04T12:58:00Z",  # D126: per-resource
             "detail": {"target": plan["endpoints"]["registry"], "attemptId": "g2"}}
    done = full + mut("delete-endpoint", "2026-12-04T12:50:00Z", "2026-12-04T12:55:00Z",
                      detail={"target": plan["endpoints"]["registry"]})
    with pytest.raises(m.Refused, match="already deleted|D130"):
        pre_dispatch_auto(plan, {"journal": journal(*done), "intent": group, "authorization": receipt})
    pending = full + mut("delete-grant", "2026-12-04T12:45:00Z", "2026-12-04T12:46:00Z", outcome="unknown",
                         detail={"target": receipt["deleteInOrder"][0], "sendState": "sent"})
    with pytest.raises(m.Refused, match="unknown attempt|D130"):
        pre_dispatch_auto(plan, {"journal": journal(*pending), "intent": group, "authorization": receipt})


def test_prereview8b_a_rejected_launch_settles_on_arms_rejection(plan):
    """Second round-8 pre-review: ARM rejected the start (activity log Failed) and the response was lost; no
    execution exists, so the launch settles on the attempt's own terminal rejection event."""
    job = plan["probeJob"]
    head = forward_steps(plan, "apps-apply") + [
        ("job-start", "intent", "2026-12-04T09:30:00Z", None, {"target": job, "attemptId": "j1"}),
        ("job-start", "done", "2026-12-04T09:31:00Z", "unknown", {"target": job, "attemptId": "j1", "sendState": "sent",
                                                                 "readSha256": "e" * 64, "readAtUtc": "2026-12-04T09:30:50Z"})]
    def rec(status):
        ev = dict(launch_rejection(plan, "j1")["activityLogEvent"], status=status)
        return [("reconcile", "done", "2026-12-04T09:33:00Z", "ok", {
            "attemptId": "j1", "target": job, "readSha256": "f" * 64, "disposition": "rejected",
            "activityLogEvent": ev, "activityLogSha256": m.canonical_sha(ev)})]
    assert not m._unresolved(m._journal(plan, journal(*head + rec("Failed")))[0])
    journal_refuses(plan, head + rec("Succeeded"), "R9-04")  # a started job still needs its execution


def test_prereview8b_a_chain_cannot_start_mid_listing(plan, pre, studio):
    cap = tear_capture(plan)
    page = cap["listingPages"]["groupResources"][0]
    page["requestUrl"] = page["requestUrl"] + "&$skiptoken=abc"
    with pytest.raises(m.Refused, match="HOLD"):
        m.teardown_ready(plan, pre, studio, cap)


# --- Round 9 (verdict on 2cc5c55, review 8; Scott: Q1-Q3 yes) ---------------------------------------------------

def test_transcript_round8_reproductions_are_refused_end_to_end(plan, pre, studio):
    """ChatGPT round-8 Q3 (Scott: yes): each round-8 reproduction runs through pre-dispatch and the final proof
    stage and is refused."""
    public = r_restore(plan, "public-restored")
    steps = forward_steps(plan) + rollback_steps("public-restore")
    gate = r_gate(plan, public, steps)
    gated = steps + [("old-intake-gate", "done", "2026-12-04T12:11:00Z", "ok", {"gateReceiptSha256": m.canonical_sha(gate)})]
    window_api = f"{plan['windowGroup']}/providers/{m.API_APP}"
    # R8-02: a reopen aimed at the window API, before sending and in the old-path proof.
    with pytest.raises(m.Refused, match="R8-02"):
        pre_dispatch_auto(plan, {"journal": journal(*gated), "authorization": gate, "intent": {
            "kind": "old-reopen", "atUtc": "2026-12-04T12:12:00Z",
            "detail": {"target": window_api, "attemptId": "r-win"}}})
    rogue = gated + mut("old-reopen", "2026-12-04T12:12:00Z", "2026-12-04T12:13:00Z",
                        detail={"target": window_api, "authorizationSha256": m.canonical_sha(gate)}) + \
        [("old-path-proof", "done", "2026-12-04T12:21:00Z", "ok", {"rowsSha256": m.canonical_sha(old_path_rows())})]
    cap = restore_capture(plan, "old-path-proven", steps=rogue, publicReceipt=public, gateReceipt=gate)
    with pytest.raises(m.Refused, match="R8-02"):
        m.verify_restore(plan, SNAP_BYTES, cap)
    # R8-02: a second reopen under the same gate after a failed one needs a re-fence and a new gate.
    failed = gated + mut("old-reopen", "2026-12-04T12:12:00Z", "2026-12-04T12:13:00Z", outcome="failed",
                         detail={"authorizationSha256": m.canonical_sha(gate)})
    with pytest.raises(m.Refused, match="R8-02"):
        pre_dispatch_auto(plan, {"journal": journal(*failed), "authorization": gate, "intent": {
            "kind": "old-reopen", "atUtc": "2026-12-04T12:14:00Z",
            "detail": {"target": target("old-reopen"), "attemptId": "r-2"}}})
    # R8-01: a replacement container (no run marker) under an older receipt; a repeat delete after a
    # reconciled success.
    full = forward_steps(plan) + rollback_steps()
    tear = tear_capture(plan)
    tear["journal"] = journal(*full)
    receipt = tear_receipt(plan, pre, studio, tear)
    container = plan["dataScopes"]["container"]
    replacement = fresh_read(plan, container)
    replacement["readback"] = rb(200, body=arm(container, "container", {"metadata": {}}, False))
    intent = {"kind": "delete-scope", "atUtc": "2026-12-04T12:47:00Z", "detail": {"target": container, "attemptId": "c1"}}
    with pytest.raises(m.Refused, match="R8-01|D130"):
        pre_dispatch_auto(plan, {"journal": journal(*full), "authorization": receipt, "intent": intent,
                                 "targetRead": replacement})
    healed = full + mut("delete-scope", "2026-12-04T12:47:00Z", "2026-12-04T12:48:00Z", outcome="unknown",
                        detail={"target": container, "sendState": "sent",
                                "authorizationSha256": m.canonical_sha(receipt)}) + \
        [("reconcile", "done", "2026-12-04T12:49:00Z", "ok",
          {"target": container, "readSha256": "c" * 64, "disposition": "terminal"})]
    with pytest.raises(m.Refused, match="R8-01|D130"):
        pre_dispatch_auto(plan, {"journal": journal(*healed), "authorization": receipt,
                                 "intent": dict(intent, atUtc="2026-12-04T12:50:00Z",
                                                detail={"target": container, "attemptId": "c2"})})
    # R8-03: an encoded filter on page 1, and a page whose IDs aren't what was captured -> HOLD.
    for bad in ("filter", "ids"):
        cap = tear_capture(plan)
        page = cap["listingPages"]["groupResources"][0]
        if bad == "filter":
            page["requestUrl"] += "&%24filter=resourceType%20eq%20%27x%27"
        else:
            page["ids"] = page["ids"][:-1] + [page["ids"][-1] + "-other"]
        with pytest.raises(m.Refused, match="HOLD"):
            m.teardown_ready(plan, pre, studio, cap)
    # R8-04: a launch with a recorded execution can't settle on another execution or on a rejection.
    job, e1 = plan["probeJob"], plan["probeJob"] + "/executions/e1"
    launch = forward_steps(plan, "apps-apply") + [
        ("job-start", "intent", "2026-12-04T09:30:00Z", None, {"target": job, "attemptId": "j1"}),
        ("job-start", "done", "2026-12-04T09:31:00Z", "unknown",
         {"target": job, "attemptId": "j1", "sendState": "sent", "executionId": e1, "readSha256": "e" * 64,
          "readAtUtc": "2026-12-04T09:30:50Z"})]
    for rec in (exec_terminal("j1", job, job + "/executions/e2"),
                dict({"attemptId": "j1", "target": job, "readSha256": "f" * 64, "disposition": "rejected"},
                     **launch_rejection(plan, "j1"))):
        journal_refuses(plan, launch + [("reconcile", "done", "2026-12-04T09:33:00Z", "ok", rec)], "R9-04")
    ok = launch + [("reconcile", "done", "2026-12-04T09:33:00Z", "ok", exec_terminal("j1", job, e1))]
    assert not m._unresolved(m._journal(plan, journal(*ok))[0])


def test_r9_intents_carry_their_authorizing_receipt_digest(plan, pre, studio):
    """ChatGPT's answer to Lane 2's round-8 question: reopen and delete intents carry the digest of the receipt
    that authorized them, checked at pre-dispatch (and for reopens again at old-path-proven)."""
    full = forward_steps(plan) + rollback_steps()
    tear = tear_capture(plan)
    tear["journal"] = journal(*full)
    receipt = tear_receipt(plan, pre, studio, tear)
    grant = receipt["deleteInOrder"][0]
    intent = {"kind": "delete-grant", "atUtc": "2026-12-04T12:45:00Z", "detail": {"target": grant, "attemptId": "g1"}}
    with pytest.raises(m.Refused, match="digest"):
        m.pre_dispatch(plan, {"journal": journal(*full), "authorization": receipt, "intent": intent,
                              "targetRead": fresh_read(plan, grant)})
    with pytest.raises(m.Refused, match="R8-01"):  # no fresh read
        m.pre_dispatch(plan, {"journal": journal(*full), "authorization": receipt, "intent": dict(
            intent, detail=dict(intent["detail"], authorizationSha256=m.canonical_sha(receipt)))})
    assert pre_dispatch_auto(plan, {"journal": journal(*full), "authorization": receipt, "intent": intent})["result"] == "PASS"


# --- Round-9 pre-review (fresh agent on aebfb36): H-1, M-1, M-2, M-3 ---------------------------------------------

def test_prereview9_h1_a_failed_delete_can_be_retried(plan, pre, studio):
    full = forward_steps(plan) + rollback_steps()
    tear = tear_capture(plan)
    tear["journal"] = journal(*full)
    receipt = tear_receipt(plan, pre, studio, tear)
    grant = receipt["deleteInOrder"][0]
    def after(status):
        return full + mut("delete-grant", "2026-12-04T12:45:00Z", "2026-12-04T12:46:00Z", outcome="unknown",
                          detail={"target": grant, "sendState": "sent", "operationId": "op-g1",
                                  "authorizationSha256": m.canonical_sha(receipt)}) + \
            [("reconcile", "done", "2026-12-04T12:47:00Z", "ok", {"target": grant, "readSha256": "c" * 64,
              "disposition": "terminal", "operationId": "op-g1", "operationStatus": status})]
    retry = {"kind": "delete-grant", "atUtc": "2026-12-04T12:49:00Z", "detail": {"target": grant, "attemptId": "g2"}}
    assert pre_dispatch_auto(plan, {"journal": journal(*after("Failed")), "authorization": receipt,
                                    "intent": retry})["result"] == "PASS"
    with pytest.raises(m.Refused, match="R8-01"):
        pre_dispatch_auto(plan, {"journal": journal(*after("Succeeded")), "authorization": receipt, "intent": retry})
    journal_refuses(plan, after(None), "H-1")


def test_prereview9_m1_a_group_delete_relists_the_group(plan, pre, studio):
    """D126 supersedes: window one never deletes the window group, whatever the fresh read shows."""
    full = forward_steps(plan) + rollback_steps()
    tear = tear_capture(plan)
    tear["journal"] = journal(*full)
    receipt = tear_receipt(plan, pre, studio, tear)
    intent = {"kind": "delete-group", "atUtc": "2026-12-04T12:55:00Z",
              "detail": {"target": plan["windowGroup"], "attemptId": "grp"}}
    with pytest.raises(m.Refused, match="D126|D130"):
        pre_dispatch_auto(plan, {"journal": journal(*full), "authorization": receipt, "intent": intent})

def test_prereview9_m3_no_reopen_after_a_reopen_that_did_not_end_ok(plan):
    public = r_restore(plan, "public-restored")
    steps = forward_steps(plan) + rollback_steps("public-restore")
    gate = r_gate(plan, public, steps)
    gated = steps + [("old-intake-gate", "done", "2026-12-04T12:11:00Z", "ok", {"gateReceiptSha256": m.canonical_sha(gate)})] + \
        mut("old-reopen", "2026-12-04T12:12:00Z", "2026-12-04T12:13:00Z", outcome="unknown",
            detail={"authorizationSha256": m.canonical_sha(gate), "sendState": "sent"}) + \
        [("reconcile", "done", "2026-12-04T12:14:00Z", "ok",
          {"target": target("old-reopen"), "readSha256": "c" * 64, "disposition": "terminal"})]
    with pytest.raises(m.Refused, match="R8-02"):
        pre_dispatch_auto(plan, {"journal": journal(*gated), "authorization": gate, "intent": {
            "kind": "old-reopen", "atUtc": "2026-12-04T12:15:00Z",
            "detail": {"target": plan["rollback"]["oldJobs"][0], "attemptId": "r-2"}}})


# --- Round 10 (D126 narrow scope; verdict on e4c72b2) ------------------------------------------------------------

def _gate_with(plan, steps, **extra):
    public = r_restore(plan, "public-restored")
    cap = {"journal": journal(*steps), "writer": quiesce_capture(plan, steps=steps), **gate_deps(plan)}
    cap.update(extra)
    return lambda: m.gate_old_intake(plan, public, cap), cap


def test_r10_drain_gate_reads_every_launched_execution(plan):
    """R9-04: an acknowledged launch's execution is read by exact ID at the gate: terminal, with an end time.
    A missing read, a Running read, or a Degraded one keeps old intake fenced."""
    job, e1 = plan["probeJob"], plan["probeJob"] + "/executions/e1"
    steps = forward_steps(plan, "apps-apply") + [
        ("job-start", "intent", "2026-12-04T09:30:00Z", None, {"target": job, "attemptId": "j1"}),
        ("job-start", "done", "2026-12-04T09:31:00Z", "ok", {"target": job, "attemptId": "j1", "executionId": e1})]
    steps = steps + [st for st in forward_steps(plan) if st not in forward_steps(plan, "apps-apply")] + \
        rollback_steps("public-restore")
    def read(status, end="2026-12-04T09:40:00Z"):
        props = {"status": status, "startTime": "2026-12-04T09:30:30Z"}
        if end:
            props["endTime"] = end
        return {e1: rb(200, body=arm(e1, "execution", props, False))}
    for bad in ({}, read("Running", None), read("Degraded"), read("Succeeded", None)):
        gate, _ = _gate_with(plan, steps, executionReads=bad)
        with pytest.raises(m.Refused, match="R9-04|executionReads"):
            gate()
    gate, _ = _gate_with(plan, steps, executionReads=read("Succeeded"))
    assert gate()["result"] == "PASS"


def test_r10_failed_or_rejected_launch_needs_attempt_bound_proof(plan):
    job = plan["probeJob"]
    head = forward_steps(plan, "apps-apply")
    intent = ("job-start", "intent", "2026-12-04T09:30:00Z", None, {"target": job, "attemptId": "j1"})
    # done failed, sent, no rejection proof; done failed with an execution ID
    journal_refuses(plan, head + [intent, ("job-start", "done", "2026-12-04T09:31:00Z", "failed",
                                           {"target": job, "attemptId": "j1", "sendState": "sent"})], "R9-04")
    journal_refuses(plan, head + [intent, ("job-start", "done", "2026-12-04T09:31:00Z", "failed",
                                           {"target": job, "attemptId": "j1", "executionId": job + "/executions/e1",
                                            **launch_rejection(plan, "j1")})], "R9-04")
    m._journal(plan, journal(*head + [intent, ("job-start", "done", "2026-12-04T09:31:00Z", "failed",
                                               {"target": job, "attemptId": "j1", **launch_rejection(plan, "j1")})]))
    # a rejection event naming another resource doesn't settle an unknown launch
    unknown = head + [intent, ("job-start", "done", "2026-12-04T09:31:00Z", "unknown",
                               {"target": job, "attemptId": "j1", "sendState": "sent", "readSha256": "e" * 64,
                                "readAtUtc": "2026-12-04T09:30:50Z"})]
    other = launch_rejection(plan, "j1")
    other["activityLogEvent"] = dict(other["activityLogEvent"], resourceId=plan["apps"]["api"])
    other["activityLogSha256"] = m.canonical_sha(other["activityLogEvent"])
    journal_refuses(plan, unknown + [("reconcile", "done", "2026-12-04T09:33:00Z", "ok",
                                      {"attemptId": "j1", "target": job, "readSha256": "f" * 64,
                                       "disposition": "rejected", **other})], "R9-04")
    # an execution that ended before the launch is not this launch's
    journal_refuses(plan, unknown + [("reconcile", "done", "2026-12-04T09:33:00Z", "ok",
                                      exec_terminal("j1", job, job + "/executions/old", end="2026-12-04T09:00:00Z"))],
                    "R9-04")


def test_r10_execution_and_deployment_listings_are_complete(plan):
    steps = forward_steps(plan) + rollback_steps("public-restore")
    gate, cap = _gate_with(plan, steps)
    cap["writer"]["executionPages"][plan["probeJob"]][0]["nextLink"] = "https://management.azure.com/next"
    with pytest.raises(m.Refused, match="R7-03|truncated"):
        gate()
    gate, cap = _gate_with(plan, steps)
    cap["writer"]["executionPages"][plan["probeJob"]][0]["requestUrl"] += "&$filter=status%20eq%20'x'"
    with pytest.raises(m.Refused, match="unfiltered"):
        gate()
    gate, cap = _gate_with(plan, steps)
    cap["windowDeploymentsRequestUrl"] += "&$top=1"
    with pytest.raises(m.Refused, match="R9-03"):
        gate()


def test_r10_studio_restore_needs_the_old_path_proof_and_the_snapshot_origin(plan):
    steps = forward_steps(plan) + rollback_steps("old-path-proof")
    proven = r_restore(plan, "old-path-proven")  # pre-review H1: the receipt itself carries its journal head
    intent = {"kind": "studio-restore", "atUtc": "2026-12-04T12:31:00Z",
              "detail": {"target": "studio-origin", "attemptId": "s1", "to": plan["rollback"]["studioOrigin"]}}
    early = forward_steps(plan) + rollback_steps("public-restore")
    with pytest.raises(m.Refused, match="R9-02"):  # verdict: a Studio restore before the gate and proof
        pre_dispatch_auto(plan, {"journal": journal(*early), "intent": dict(intent, atUtc="2026-12-04T12:05:00Z")})
    with pytest.raises(m.Refused, match="R9-02"):  # the wrong origin
        pre_dispatch_auto(plan, {"journal": journal(*steps), "authorization": proven, "intent": dict(
            intent, detail=dict(intent["detail"], to="https://elsewhere.example"))})
    assert pre_dispatch_auto(plan, {"journal": journal(*steps), "authorization": proven, "intent": intent})["result"] == "PASS"
    # A partial restore (unknown, then read back as applied) recovers without rewriting history.
    partial = steps + mut("studio-restore", "2026-12-04T12:31:00Z", "2026-12-04T12:32:00Z", outcome="unknown",
                          detail={"sendState": "sent", "to": plan["rollback"]["studioOrigin"]}) + \
        [("reconcile", "done", "2026-12-04T12:33:00Z", "ok",
          {"target": "studio-origin", "readSha256": "c" * 64, "disposition": "observed", "observedState": "applied",
           "readAtUtc": "2026-12-04T12:32:30Z"})]
    cap = restore_capture(plan, "studio-restored", steps=partial, oldPathReceipt=r_restore(plan, "old-path-proven"))
    assert m.verify_restore(plan, SNAP_BYTES, cap)["result"] == "PASS"


def test_r10_reopen_payload_is_the_snapshots_exact_old_route(plan):
    """Round 11 (Q1): the reopen carries exactly the snapshot-derived request the checker built."""
    public = r_restore(plan, "public-restored")
    steps = forward_steps(plan) + rollback_steps("public-restore")
    gate = r_gate(plan, public, steps)
    gated = steps + [("old-intake-gate", "done", "2026-12-04T12:11:00Z", "ok", {"gateReceiptSha256": m.canonical_sha(gate)})]
    snap = m._snapshot(plan, SNAP_BYTES)[0]
    good = m._rollback_request(plan, snap, "old-reopen", target("old-reopen"))
    def intent(req):
        return {"kind": "old-reopen", "atUtc": "2026-12-04T12:12:00Z",
                "detail": {"target": target("old-reopen"), "attemptId": "r1", "request": req}}
    assert pre_dispatch_auto(plan, {"journal": journal(*gated), "authorization": gate, "intent": intent(good)})["result"] == "PASS"
    for bad in (dict(good, url=good["url"].replace("ca-textvideo-api-dev", "ca-textvideo-api-priv")),
                dict(good, body=dict(good["body"], ingress=None))):  # verdict: another target or a closed-ingress body
        with pytest.raises(m.Refused, match="exact snapshot-derived request"):
            pre_dispatch_auto(plan, {"journal": journal(*gated), "authorization": gate, "intent": intent(bad)})
    with pytest.raises(m.Refused, match="Snapshot"):
        pre_dispatch_auto(plan, {"journal": journal(*gated), "authorization": gate, "snapshot": "{}", "intent": intent(good)})

def test_r10_probe_evidence_joins_the_launch_journal(plan):
    data = probe(plan)
    data["journal"] = journal()  # no launch produced this execution
    with pytest.raises(m.Refused, match="R9-04"):
        m.verify_probe(plan, *probe_args(plan), data, outside(plan))


def test_r10_per_resource_delete_proves_current_ownership(plan, pre, studio):
    """D126: each delete re-proves ownership: a grant's current principal; an endpoint's children."""
    full = forward_steps(plan) + rollback_steps()
    tear = tear_capture(plan)
    tear["journal"] = journal(*full)
    receipt = tear_receipt(plan, pre, studio, tear)
    grant = next(x for x in receipt["deleteInOrder"] if "roleAssignments" in x)
    g_intent = {"kind": "delete-grant", "atUtc": "2026-12-04T12:45:00Z", "detail": {"target": grant, "attemptId": "g1"}}
    moved = fresh_read(plan, grant)
    moved["principalRead"]["body"]["properties"]["principalId"] = "eeeeeeee-0000-0000-0000-000000000009"
    with pytest.raises(m.Refused, match="R8-01|D130"):
        pre_dispatch_auto(plan, {"journal": journal(*full), "authorization": receipt, "intent": g_intent, "targetRead": moved})
    ep = plan["endpoints"]["blob"]
    e_intent = {"kind": "delete-endpoint", "atUtc": "2026-12-04T12:45:00Z", "detail": {"target": ep, "attemptId": "e1"}}
    with pytest.raises(m.Refused, match="D130"):  # D130: window one keeps the endpoints
        pre_dispatch_auto(plan, {"journal": journal(*full), "authorization": receipt, "intent": e_intent})
    foreign = fresh_read(plan, ep)
    foreign["listingPages"][0]["ids"].append(ep + "/privateDnsZoneGroups/foreign")
    foreign["listingPages"][0]["count"] += 1
    with pytest.raises(m.Refused, match="R8-01|D130"):
        pre_dispatch_auto(plan, {"journal": journal(*full), "authorization": receipt, "intent": e_intent, "targetRead": foreign})
    # the grant marker must be exact, not a substring
    p = plan["grants"]["apiTable"]
    body = grant_get(plan, "apiTable")
    body["properties"]["description"] = "x " + body["properties"]["description"]
    assert not m._grant_owned(plan, p, body, PIDS)


def test_prereview10_h2_a_launch_journaled_late_still_settles_on_its_execution(plan):
    """Round-10 pre-review H2: crash between intent and done; the execution ended before the late unknown done."""
    job = plan["probeJob"]
    steps = forward_steps(plan, "apps-apply") + [
        ("job-start", "intent", "2026-12-04T09:30:00Z", None, {"target": job, "attemptId": "j1"}),
        ("job-start", "done", "2026-12-04T09:50:00Z", "unknown", {"target": job, "attemptId": "j1", "sendState": "sent",
                                                                 "readSha256": "e" * 64, "readAtUtc": "2026-12-04T09:49:00Z"}),
        ("reconcile", "done", "2026-12-04T09:51:00Z", "ok",
         exec_terminal("j1", job, job + "/executions/e1", end="2026-12-04T09:45:00Z"))]
    assert not m._unresolved(m._journal(plan, journal(*steps))[0])
    early = steps[:-1] + [("reconcile", "done", "2026-12-04T09:51:00Z", "ok",
                           exec_terminal("j1", job, job + "/executions/e0", start="2026-12-04T09:20:00Z",
                                         end="2026-12-04T09:25:00Z"))]
    journal_refuses(plan, early, "R9-04")  # pre-review M1: started before this launch, so not its execution


def test_prereview10_m3_an_endpoint_without_its_zone_group_is_not_owned(plan, pre, studio):
    full = forward_steps(plan) + rollback_steps()
    tear = tear_capture(plan)
    tear["journal"] = journal(*full)
    receipt = tear_receipt(plan, pre, studio, tear)
    ep = plan["endpoints"]["blob"]
    empty = fresh_read(plan, ep)
    empty["listingPages"] = [dict(empty["listingPages"][0], count=0, ids=[])]
    with pytest.raises(m.Refused, match="R8-01|D130"):
        pre_dispatch_auto(plan, {"journal": journal(*full), "authorization": receipt, "targetRead": empty, "intent": {
            "kind": "delete-endpoint", "atUtc": "2026-12-04T12:45:00Z", "detail": {"target": ep, "attemptId": "e1"}}})


# --- Round 11 (D130: zero-delete window one; drain gate and exact restore) ---------------------------------------

def _launched_steps(plan, done=("ok", None)):
    job, e1 = plan["probeJob"], plan["probeJob"] + "/executions/e9"
    outcome, extra = done
    detail = {"target": job, "attemptId": "j1", "executionId": e1}
    detail.update(extra or {})
    steps = forward_steps(plan, "apps-apply") + [
        ("job-start", "intent", "2026-12-04T09:30:00Z", None, {"target": job, "attemptId": "j1"}),
        ("job-start", "done", "2026-12-04T09:31:00Z", outcome, detail)]
    return steps + [st for st in forward_steps(plan) if st not in forward_steps(plan, "apps-apply")] + \
        rollback_steps("public-restore"), e1


def _exec(e1, status="Succeeded", start="2026-12-04T09:30:30Z", end="2026-12-04T09:40:00Z"):
    return rb(200, body=arm(e1, "execution", {"status": status, "startTime": start, "endTime": end}, False))


def test_r11_drain_gate_correlates_executions_to_launches(plan):
    steps, e1 = _launched_steps(plan)
    gate, cap = _gate_with(plan, steps, executionReads={e1: _exec(e1)})
    assert gate()["result"] == "PASS"
    for bad in (_exec(e1, start="2026-12-04T09:00:00Z"),            # started before its launch
                _exec(e1, start="2026-12-04T09:41:00Z"),            # end before start
                _exec(e1, end="2026-12-04T12:30:00Z")):             # ended after the gate's observation
        gate, _ = _gate_with(plan, steps, executionReads={e1: bad})
        with pytest.raises(m.Refused, match="R9-04"):
            gate()
    # an unclaimed probe execution started after the run's first launch (a lost launch's execution)
    gate, cap = _gate_with(plan, steps, executionReads={e1: _exec(e1)})
    stray = arm(plan["probeJob"] + "/executions/lost", "execution",
                {"status": "Succeeded", "startTime": "2026-12-04T09:35:00Z"}, False)
    cap["writer"]["executions"][plan["probeJob"]].append(stray)
    cap["writer"]["executionPages"] = execution_pages(cap["writer"]["executions"])
    with pytest.raises(m.Refused, match="not claimed"):
        gate()


def test_r11_failed_launch_and_rejection_are_attempt_bound(plan):
    job = plan["probeJob"]
    head = forward_steps(plan, "apps-apply")
    intent = ("job-start", "intent", "2026-12-04T09:30:00Z", None, {"target": job, "attemptId": "j1"})
    journal_refuses(plan, head + [intent, ("job-start", "done", "2026-12-04T09:31:00Z", "failed",
                                           {"target": job, "attemptId": "j1", "sendState": "unsent",
                                            "operationId": "op-1"})], "R9-04")  # contradictory transport record
    rej = launch_rejection(plan, "j1")
    for ev in (dict(rej["activityLogEvent"], operationName="Microsoft.App/jobs/stop/action/Microsoft.App/jobs/start/action"),
               dict(rej["activityLogEvent"], operationId="op-other")):
        bad = {"activityLogEvent": ev, "activityLogSha256": m.canonical_sha(ev)}
        journal_refuses(plan, head + [intent, ("job-start", "done", "2026-12-04T09:31:00Z", "failed",
                                               {"target": job, "attemptId": "j1", "operationId": "op-1", **bad})], "R9-04")


def test_r11_listings_are_bound_to_their_collection(plan):
    steps = forward_steps(plan) + rollback_steps("public-restore")
    gate, cap = _gate_with(plan, steps)
    job = plan["probeJob"]
    page = cap["writer"]["executionPages"][job][0]
    cap["writer"]["executionPages"][job] = [dict(page, nextLink=page["requestUrl"], count=1), dict(page, count=0, ids=[])]
    with pytest.raises(m.Refused, match="repeats|another listing|R7-03"):
        gate()
    gate, cap = _gate_with(plan, steps)
    other = cap["writer"]["executionPages"][plan["apps"]["worker"]][0]
    page = cap["writer"]["executionPages"][job][0]
    cap["writer"]["executionPages"][job] = [dict(page, nextLink=other["requestUrl"], count=1),
                                            dict(other, count=0, ids=[])]
    with pytest.raises(m.Refused, match="repeats|another listing"):
        gate()
    gate, cap = _gate_with(plan, steps)
    cap["writer"]["apps"][plan["apps"]["worker"]] = rb(404, "ResourceNotFound")
    cap["writer"]["executions"].pop(plan["apps"]["worker"])
    with pytest.raises(m.Refused, match="cover exactly"):  # paging evidence for a job that reads absent
        gate()


def test_r11_deployments_terminal_for_the_latest_dispatch_and_pre_send_rejection(plan):
    steps = forward_steps(plan) + rollback_steps("public-restore")
    gate, cap = _gate_with(plan, steps)
    cap["windowDeployments"]["body"]["value"] = [
        deployment(plan, n, timestamp="2026-12-04T07:00:00Z") if n == "api" else deployment(plan, n)
        for n in ("network", "api", "worker", "probe")]
    with pytest.raises(m.Refused, match="predates its latest dispatch"):
        gate()
    prior = forward_steps(plan, "apps-apply")[:-1]
    aid = "v43-template-rejection"
    prior[-1] = (*prior[-1][:4], dict(prior[-1][4], attemptId=aid))
    journal_ = m._journal(plan, journal(*prior + [
        ("apps-apply", "done", "2026-12-04T09:30:00Z", "failed",
         {"target": target("apps-apply"), "attemptId": aid, "sendState": "sent",
          "rejection": {"httpStatus": 400, "errorCode": "InvalidTemplate",
                        "resourceId": target("apps-apply"), "clientRequestId": aid}})]))[0]
    assert m._k(target("apps-apply")) not in m._dispatched_deployments(journal_)


def test_r11_window_one_deletes_no_resource(plan, pre, studio):
    full = forward_steps(plan) + rollback_steps()
    tear = tear_capture(plan)
    tear["journal"] = journal(*full)
    receipt = tear_receipt(plan, pre, studio, tear)
    assert all("/roleAssignments/" in x for x in receipt["deleteInOrder"]) and receipt["keptForLater"]
    for kind, rid in (("delete-scope", plan["dataScopes"]["container"]), ("delete-endpoint", plan["endpoints"]["blob"]),
                      ("delete-group", plan["windowGroup"]), ("acr-restore", plan["protected"]["registry"])):
        with pytest.raises(m.Refused, match="D130"):
            pre_dispatch_auto(plan, {"journal": journal(*full), "authorization": receipt, "intent": {
                "kind": kind, "atUtc": "2026-12-04T12:45:00Z", "detail": {"target": rid, "attemptId": "x1"}}})
    grant = receipt["deleteInOrder"][0]
    assert pre_dispatch_auto(plan, {"journal": journal(*full), "authorization": receipt, "intent": {
        "kind": "delete-grant", "atUtc": "2026-12-04T12:45:00Z",
        "detail": {"target": grant, "attemptId": "g1"}}})["result"] == "PASS"


def test_transcript_round11_strand_cases(plan):
    """ChatGPT round-10 Q3 (D130: yes): a same-tick Studio dispatch, an execution record that becomes unavailable
    after its terminal proof, and a snapshot with a BOM."""
    # 1. Same-tick Studio dispatch: refused before it is sent, so it can't strand the later proof.
    steps = forward_steps(plan) + rollback_steps("old-path-proof")
    proven = r_restore(plan, "old-path-proven")
    intent = {"kind": "studio-restore", "atUtc": proven["observedAtUtc"],
              "detail": {"target": "studio-origin", "attemptId": "s1", "to": plan["rollback"]["studioOrigin"]}}
    with pytest.raises(m.Refused, match="strictly later|R9-02"):
        pre_dispatch_auto(plan, {"journal": journal(*steps), "authorization": proven, "intent": intent})
    # ...and a fresh read showing the old API stopped also refuses the switch.
    later = dict(intent, atUtc="2026-12-04T12:31:00Z")
    stopped = {"observedAtUtc": "2026-12-04T12:30:59Z", "body": arm(plan["protected"]["oldApi"], "containerApp",
                                                                    {"runningStatus": "Stopped", "provisioningState": "Succeeded"})}
    with pytest.raises(m.Refused, match="running"):
        pre_dispatch_auto(plan, {"journal": journal(*steps), "authorization": proven, "intent": later, "oldApiRead": stopped})
    with pytest.raises(m.Refused, match="studio-origin"):  # the request must target studio-origin
        pre_dispatch_auto(plan, {"journal": journal(*steps), "authorization": proven,
                                 "intent": dict(later, detail=dict(later["detail"], target="other"))})
    # 2. Execution record gone after its terminal proof: the kept proof stands when it is no longer listed.
    job = plan["probeJob"]
    e1 = job + "/executions/e9"
    lost = forward_steps(plan, "apps-apply") + [
        ("job-start", "intent", "2026-12-04T09:30:00Z", None, {"target": job, "attemptId": "j1"}),
        ("job-start", "done", "2026-12-04T09:31:00Z", "unknown", {"target": job, "attemptId": "j1", "sendState": "sent",
                                                                 "readSha256": "e" * 64, "readAtUtc": "2026-12-04T09:30:50Z"}),
        ("reconcile", "done", "2026-12-04T09:31:40Z", "ok",
         exec_terminal("j1", job, e1, start="2026-12-04T09:30:30Z", end="2026-12-04T09:31:30Z"))]
    lost = lost + [st for st in forward_steps(plan) if st not in forward_steps(plan, "apps-apply")] + \
        rollback_steps("public-restore")
    gate, _ = _gate_with(plan, lost, executionReads={e1: rb(404, "ResourceNotFound")})
    assert gate()["result"] == "PASS"
    # 3. A BOM-bearing snapshot: preflight and rollback load it with the same byte-level loader and digest.
    bom = b"\xef\xbb\xbf" + (SNAP_BYTES if isinstance(SNAP_BYTES, bytes) else SNAP_BYTES.encode())
    bom_plan = dict(plan, snapshotSha256=hashlib.sha256(bom).hexdigest())
    assert m._snapshot(bom_plan, bom)[0] == m._snapshot_from_capture(bom_plan, {"snapshot": bom.decode("utf-8")})


# ================================================================ round 11 pre-review (H1, H2, M1)
def _retry_gate(plan, kind, idx_kind, retry_done, rows):
    fs = forward_steps(plan)
    i = next(n for n, s in enumerate(fs) if s[0] == idx_kind and s[1] == "done")
    if kind == "failed-first":
        fs[i] = (idx_kind, "done", fs[i][2], "failed", dict(fs[i][4]))
    at = "2026-12-04T09:25:00Z" if idx_kind == "apps-apply" else "2026-12-04T08:35:00Z"
    retry = [(idx_kind, "intent", at, None, {"target": target(idx_kind), "attemptId": "retry-1"}),
             (idx_kind, "done", at[:-3] + "30Z", "failed", dict({"target": target(idx_kind), "attemptId": "retry-1"},
                                                                 **retry_done))]
    gate, cap = _gate_with(plan, fs[:i + 1] + retry + fs[i + 1:] + rollback_steps("public-restore"))
    cap["windowDeployments"]["body"]["value"] = [deployment(plan, n, timestamp=rows.get(n, "2026-12-04T09:20:00Z"))
                                                 for n in ("network", "api", "worker", "probe")]
    cap["rolesDeployment"] = rb(200, body=deployment(plan, "roles", timestamp="2026-12-04T08:45:00Z"))
    return gate


def test_r11_pre_h1_rejected_or_unsent_retry_does_not_strand_the_gate(plan):
    gate = _retry_gate(plan, "failed-first", "apps-apply",
                       {"sendState": "sent", "rejection": {
                           "httpStatus": 400, "errorCode": "InvalidTemplate", "clientRequestId": "retry-1",
                           "resourceId": target("apps-apply")}},
                       {"network": "2026-12-04T08:30:00Z"})
    assert gate()["result"] == "PASS"
    gate = _retry_gate(plan, "ok-first", "network-apply", {"sendState": "unsent"}, {"network": "2026-12-04T08:30:00Z"})
    assert gate()["result"] == "PASS"


def test_r11_pre_h2_verify_gone_expects_only_kept_endpoints(plan, pre):
    cap = empty_window(plan, tear_capture(plan))
    cap["windowGroupReadback"] = rb(404, "ResourceGroupNotFound")
    cap["identities"] = identities(plan, "absent", code="ResourceGroupNotFound")
    cap["children"]["parents"] = {p: rb(404, "ResourceGroupNotFound") for p in m._parents(plan)}
    cap["rolesDeployment"] = rb(404, "DeploymentNotFound")
    studio, full = studio_on(plan, [])
    cap["journal"] = journal(*full)
    tr = stamp(m.teardown_ready(plan, pre, studio, cap))
    assert tr["deleteInOrder"] == [] and tr["keptForLater"] == []
    g = gone_capture(plan)
    g["journal"] = journal(*full)
    with pytest.raises(m.Refused, match="differ from the plan"):  # a window connection with nothing kept
        m.verify_gone(plan, pre, tr, g)
    g["connections"] = connections(plan, include_window=False)
    assert m.verify_gone(plan, pre, tr, g)["result"] == "PASS"


def test_r11_pre_m1_probe_listing_lookup_ignores_case(plan):
    steps, e1 = _launched_steps(plan)
    gate, cap = _gate_with(plan, steps, executionReads={e1: _exec(e1)})
    stray = arm(plan["probeJob"] + "/executions/lost", "execution",
                {"status": "Succeeded", "startTime": "2026-12-04T09:35:00Z"}, False)
    ex = cap["writer"]["executions"]
    ex[plan["probeJob"]].append(stray)
    cap["writer"]["executions"] = {k.lower(): v for k, v in ex.items()}
    cap["writer"]["executionPages"] = {k.lower(): v for k, v in execution_pages(ex).items()}
    with pytest.raises(m.Refused, match="not claimed by a launch"):
        gate()


@pytest.mark.parametrize("detail", [
    {"sendState": "unsent", "operationId": "op-in-flight"},
    {"sendState": "unsent", "rejection": {"httpStatus": 409, "errorCode": "DeploymentActive"}},
])
def test_v43_deployment_refuses_conflicting_no_send_evidence(plan, detail):
    prior = forward_steps(plan, "apps-apply")[:-1]
    reject = dict(prior[-1][4], **detail)
    steps = prior + [("apps-apply", "done", "2026-12-04T09:30:00Z", "failed", reject)]
    journal_refuses(plan, steps, "contradictory dispatch evidence")


@pytest.mark.parametrize("mutate", [
    {"httpStatus": 409, "errorCode": "DeploymentActive"},
    {"clientRequestId": "another-attempt"},
    {"resourceId": "another-deployment"},
])
def test_v43_unbound_deployment_rejection_does_not_clear_dispatch(plan, mutate):
    gate = _retry_gate(plan, "failed-first", "apps-apply",
                       {"sendState": "sent", "rejection": {
                           "httpStatus": 400, "errorCode": "InvalidTemplate", "clientRequestId": "retry-1",
                           "resourceId": target("apps-apply"), **mutate}},
                       {"network": "2026-12-04T08:30:00Z"})
    with pytest.raises(m.Refused, match="predates its latest dispatch"):
        gate()


@pytest.mark.parametrize("read_code,terminal_binding,ok", [
    ("ResourceNotFound", True, True),
    ("SubscriptionNotFound", True, False),
    ("ResourceNotFound", False, False),
])
def test_v43_acknowledged_launch_aged_out_needs_exact_terminal_proof(plan, read_code, terminal_binding, ok):
    job = plan["probeJob"]
    execution = job + "/executions/e9"
    steps = forward_steps(plan, "apps-apply") + [
        ("job-start", "intent", "2026-12-04T09:30:00Z", None, {"target": job, "attemptId": "j1"}),
        ("job-start", "done", "2026-12-04T09:31:00Z", "ok",
         {"target": job, "attemptId": "j1", "executionId": execution})]
    if terminal_binding:
        steps += [("reconcile", "done", "2026-12-04T09:31:40Z", "ok",
                   exec_terminal("j1", job, execution, start="2026-12-04T09:30:30Z",
                                 end="2026-12-04T09:31:30Z"))]
    steps += [st for st in forward_steps(plan) if st not in forward_steps(plan, "apps-apply")] + \
        rollback_steps("public-restore")
    gate, _ = _gate_with(plan, steps, executionReads={execution: rb(404, read_code)})
    if ok:
        assert gate()["result"] == "PASS"
    else:
        with pytest.raises(m.Refused, match="no exact terminal read"):
            gate()


@pytest.mark.parametrize("drift,reason", [
    ("ingress", "ingress or route flags"),
    ("flags", "ingress or route flags"),
    ("job", "Old job trigger"),
    ("host", "does not match the restored origin"),
    ("stale-operation", "stale"),
    ("missing-operation", "does not cover"),
])
def test_v43_restore_requires_fresh_live_shape_before_switch(plan, drift, reason):
    steps = forward_steps(plan) + rollback_steps("old-path-proof")
    proven = r_restore(plan, "old-path-proven")
    at = "2026-12-04T12:31:00Z"
    current = raw(plan, snapshot_now())
    rows = [dict(row, atUtc=at) for row in old_path_rows()]
    if drift == "ingress":
        current["oldApi"]["properties"]["configuration"]["ingress"] = None
    elif drift == "flags":
        current["oldApi"]["properties"]["template"]["containers"][0]["env"] = []
    elif drift == "job":
        current["oldJobs"][OLD_JOB]["properties"]["configuration"] = MANUAL
    elif drift == "host":
        rows[0]["host"] = FQDN
    elif drift == "stale-operation":
        rows[0]["atUtc"] = proven["observedAtUtc"]
    else:
        rows.pop()
    with pytest.raises(m.Refused, match=reason):
        pre_dispatch_auto(plan, {"journal": journal(*steps), "authorization": proven,
                                 "freshOldRoute": {"observedAtUtc": at, "readback": current,
                                                   "oldPathProof": rows},
                                 "intent": {"kind": "studio-restore", "atUtc": at, "detail": {
                                     "target": "studio-origin", "attemptId": "s1",
                                     "to": plan["rollback"]["studioOrigin"]}}})
