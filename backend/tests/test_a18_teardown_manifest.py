"""R4 A18 rebuild round 2: plan, preflight, what-if, post-apply, probes, restore, teardown, gone, complete.

Offline. Fixtures imitate the pinned ARM GET shapes (properties nested) and the
flattened `az role assignment list` shape named in scripts/a18_teardown_manifest.py.
Nothing here contacts Azure.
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
API_PID = "aaaaaaaa-0000-0000-0000-000000000001"
WORKER_PID = "aaaaaaaa-0000-0000-0000-000000000002"
RG_DEV = f"/subscriptions/{SUB}/resourceGroups/rg-textvideo-dev"
OLD_JOB = f"{RG_DEV}/providers/Microsoft.App/jobs/caj-textvideo-worker-dev"
IMG_API = "acrtextvideo1794671698.azurecr.io/textvideo-api@sha256:" + "a" * 64
IMG_WORKER = "acrtextvideo1794671698.azurecr.io/textvideo-worker@sha256:" + "b" * 64
SNAPSHOT = {
    "storage": {"publicNetworkAccess": "Enabled", "networkRuleSet": {"defaultAction": "Allow"}},
    "vault": {"publicNetworkAccess": "Enabled", "networkAcls": None},
    "registry": {"publicNetworkAccess": "Enabled", "networkRuleBypassOptions": "AzureServices",
                 "anonymousPullEnabled": False, "sku": "Basic", "networkRuleSet": None,
                 "dataEndpointEnabled": False},
    "oldApi": {"ingress": {"external": True, "targetPort": 8000}},
    "oldJobs": {OLD_JOB: {"triggerType": "Event"}},
    "studioOrigin": "https://ca-textvideo-api-dev.example.eastus.azurecontainerapps.io",
}
SNAP_BYTES = json.dumps(SNAPSHOT).encode()


def inputs(images=True):
    out = {"snapshotSha256": hashlib.sha256(SNAP_BYTES).hexdigest(),
           "rollback": {"oldApi": f"{RG_DEV}/providers/Microsoft.App/containerApps/ca-textvideo-api-dev",
                        "oldEnvironment": f"{RG_DEV}/providers/Microsoft.App/managedEnvironments/cae-textvideo-dev",
                        "oldJobs": [OLD_JOB], "studioOrigin": SNAPSHOT["studioOrigin"]}}
    if images:
        out["images"] = {"api": IMG_API, "worker": IMG_WORKER}
    return out


@pytest.fixture()
def plan():
    return m.build_plan(SUB, END, inputs(), run_id=RUN, now=NOW)


def tags(end=END, run=RUN):
    return {"release": "r4-a18", "windowEndUtc": end, "a18Run": run}


def arm(rid, props, with_tags=True):
    item = {"id": rid, "name": rid.rsplit("/", 1)[-1], "type": "x", "properties": props}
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


def pre_capture(plan, watchers=()):
    shared = [rid for name, rid in plan["protected"].items() if name != "sharedGroup"] + [OLD_JOB]
    return {"groups": groups("rg-textvideo-dev", "NetworkWatcherRG"), "sharedInventory": shared,
            "absentReadback": {rid: rb(404, code_for(rid)) for rid in outside_ids(plan)},
            "watchers": [{"id": w, "location": "eastus"} for w in watchers]}


@pytest.fixture()
def pre(plan):
    out = m.preflight(plan, pre_capture(plan))
    out["runId"] = RUN
    return out


def network_whatif(plan):
    changes = []
    for rid in plan["whatIfNetworkCreates"]:
        after = {"tags": tags(), "properties": {}}
        for g in m.ENDPOINT_GROUPS:
            if rid == plan["endpoints"][g]:
                after["properties"] = {"privateLinkServiceConnections": [{"properties": {
                    "privateLinkServiceId": plan["endpointTargets"][g], "groupIds": [g]}}]}
            if rid == plan["links"][g]:
                after["properties"] = {"virtualNetwork": {"id": plan["vnetId"]}, "registrationEnabled": False}
            if rid == plan["zoneGroups"][g]:
                after = {"properties": {}}
        changes.append({"changeType": "Create", "resourceId": rid, "after": after})
    return {"status": "Succeeded", "changes": changes}


def net_outputs(plan):
    return {"windowEndUtc": {"value": END}, "runId": {"value": RUN},
            "apiIdentityPrincipalId": {"value": API_PID}, "workerIdentityPrincipalId": {"value": WORKER_PID},
            "environmentInfrastructureGroup": {"value": "rg-textvideo-r4-window-infra"},
            "privateEndpointTargets": {"value": dict(plan["endpointTargets"])}}


def roles_whatif(plan):
    pid = {"api": API_PID, "worker": WORKER_PID}
    changes = [{"changeType": "Create", "resourceId": g["id"], "after": {"properties": {
        "principalId": pid[g["who"]], "roleDefinitionId": f"/x/roleDefinitions/{g['roleDefinition']}",
        "description": f"R4 A18 run {RUN} {k}"}}} for k, g in plan["grants"].items()]
    for kind, rid in plan["dataScopes"].items():
        props = {"metadata": {"a18Run": RUN}} if kind != "table" else {}
        changes.append({"changeType": "Create", "resourceId": rid, "after": {"properties": props}})
    changes.append({"changeType": "Ignore", "resourceId": OLD_JOB})
    return {"status": "Succeeded", "changes": changes}


def grant_get(plan, key):
    g = plan["grants"][key]
    pid = {"api": API_PID, "worker": WORKER_PID}[g["who"]]
    return arm(g["id"], {"principalId": pid, "scope": g["scope"], "description": f"R4 A18 run {RUN} {key}",
                         "roleDefinitionId": f"/subscriptions/{SUB}/providers/Microsoft.Authorization/"
                                             f"roleDefinitions/{g['roleDefinition']}"}, with_tags=False)


def ip(g):
    return f"10.40.4.{10 + m.ENDPOINT_GROUPS.index(g)}"


def endpoints(plan):
    out = {}
    for g in m.ENDPOINT_GROUPS:
        out[plan["endpoints"][g]] = arm(plan["endpoints"][g], {
            "privateLinkServiceConnections": [{"properties": {
                "privateLinkServiceId": plan["endpointTargets"][g], "groupIds": [g],
                "privateLinkServiceConnectionState": {"status": "Approved"}}}],
            "subnet": {"id": plan["subnets"]["pe"]},
            "networkInterfaces": [{"id": plan["nics"][g]}], "customDnsConfigs": []})
    return out


def nics(plan):
    return {plan["nics"][g]: arm(plan["nics"][g], {
        "privateEndpoint": {"id": plan["endpoints"][g]},
        "ipConfigurations": [{"properties": {"privateIPAddress": ip(g),
                                             "privateLinkConnectionProperties": {"fqdns": list(m.FQDNS[g])}}}]},
        with_tags=False) for g in m.ENDPOINT_GROUPS}


def identities(plan, state="owned"):
    out = {}
    for who, key, pid in (("api", "apiIdentity", API_PID), ("worker", "workerIdentity", WORKER_PID)):
        rid = plan["top"][key]
        out[rid] = rb(404, "ResourceNotFound") if state == "absent" else \
            rb(200, body=arm(rid, {"principalId": pid}))
    return out


def children(plan):
    records = [{"id": f"{plan['zones'][g]}/SOA/@"} for g in m.ENDPOINT_GROUPS]
    for g in m.ENDPOINT_GROUPS:
        records += [{"id": f"{plan['zones'][g]}/A/{n}"} for n in m.RECORD_NAMES[g]]
    return {"subnets": [{"id": s} for s in plan["subnets"].values()],
            "links": [arm(plan["links"][g], {"virtualNetwork": {"id": plan["vnetId"]}, "registrationEnabled": False})
                      for g in m.ENDPOINT_GROUPS],
            "zoneGroups": [arm(plan["zoneGroups"][g], {"privateDnsZoneConfigs": [
                {"properties": {"privateDnsZoneId": plan["zones"][g]}}]}, with_tags=False) for g in m.ENDPOINT_GROUPS],
            "recordSets": records}


def connections(plan, include_window=True, state="Approved"):
    out = {t: [] for t in set(plan["endpointTargets"].values())}
    out[plan["protected"]["storage"]].append(arm(plan["protected"]["storage"] + "/privateEndpointConnections/o.1", {
        "privateEndpoint": {"id": f"/subscriptions/{SUB}/resourceGroups/rg-o/providers/Microsoft.Network/"
                                  "privateEndpoints/pe-o"},
        "privateLinkServiceConnectionState": {"status": "Approved"}}, with_tags=False))
    if include_window:
        for g in m.ENDPOINT_GROUPS:
            t = plan["endpointTargets"][g]
            out[t].append(arm(f"{t}/privateEndpointConnections/pe-textvideo-{g}.x", {
                "privateEndpoint": {"id": plan["endpoints"][g]},
                "privateLinkServiceConnectionState": {"status": state}}, with_tags=False))
    return out


def env_vars(plan):
    d = plan["dataScopes"]
    return [{"name": "AZURE_STORAGE_ACCOUNT", "value": "sttextvideo1794671698"},
            {"name": "AZURE_BLOB_CONTAINER", "value": d["container"].rsplit("/", 1)[1]},
            {"name": "AZURE_JOBS_TABLE", "value": d["table"].rsplit("/", 1)[1]},
            {"name": "AZURE_SYNTHETIC_JOBS_QUEUE", "value": d["queue"].rsplit("/", 1)[1]},
            {"name": "ENABLE_PAID_STUDIO_REQUESTS", "value": "false"},
            {"name": "VIDEO_PROVIDER", "value": "disabled"}]


def apps(plan):
    out = {}
    for kind, image in (("api", IMG_API), ("worker", IMG_WORKER)):
        ident = plan["top"]["apiIdentity" if kind == "api" else "workerIdentity"]
        props = {"environmentId": plan["top"]["environment"],
                 "template": {"containers": [{"image": image, "env": env_vars(plan)}]}}
        if kind == "worker":
            props["configuration"] = {"triggerType": "Manual"}
        item = arm(plan["apps"][kind], props)
        item["identity"] = {"userAssignedIdentities": {ident: {}}}
        out[plan["apps"][kind]] = item
    return out


def post_capture(plan, stage="network"):
    resources = [({"id": r} if "/networkInterfaces/" in r else {"id": r, "tags": tags()})
                 for r in plan["postApplyWindow"][stage]]
    cap = {"windowGroup": {"id": plan["windowGroup"], "location": "eastus", "tags": tags()},
           "groupResources": resources, "networkOutputs": net_outputs(plan), "children": children(plan),
           "endpoints": endpoints(plan), "nics": nics(plan),
           "grants": {plan["grants"][k]["id"]: grant_get(plan, k) for k in plan["grants"]},
           "connections": connections(plan), "identities": identities(plan)}
    if stage == "full":
        cap["apps"] = apps(plan)
    return cap


def flat(plan, who):
    pid = {"api": API_PID, "worker": WORKER_PID}[who]
    return [{"id": g["id"], "principalId": pid, "scope": g["scope"]}
            for g in plan["grants"].values() if g["who"] == who]


def tear_capture(plan):
    cap = post_capture(plan, "full")
    out = {"windowGroupReadback": rb(200, body={"id": plan["windowGroup"], "tags": tags()}),
           "platformGroupReadback": rb(200, body={"id": "/subscriptions/x/resourceGroups/rg-textvideo-r4-window-infra",
                                                  "managedBy": plan["top"]["environment"]}),
           "identities": identities(plan),
           "groupResources": cap["groupResources"] + [{"id": l, "tags": tags()} for l in plan["links"].values()],
           "nics": cap["nics"], "children": cap["children"], "networkOutputs": net_outputs(plan),
           "principalInventory": {"api": flat(plan, "api"), "worker": flat(plan, "worker")},
           "outsideReadback": {}}
    for k, g in plan["grants"].items():
        out["outsideReadback"][g["id"]] = rb(200, body=grant_get(plan, k))
    for kind, rid in plan["dataScopes"].items():
        props = {"metadata": {"a18Run": RUN}} if kind != "table" else {"tableName": rid.rsplit("/", 1)[1]}
        out["outsideReadback"][rid] = rb(200, body={"id": rid, "properties": props})
    return out


def tear_receipt(plan, pre):
    return dict(m.teardown_ready(plan, pre, tear_capture(plan)), runId=RUN)


def gone_capture(plan, watchers=()):
    shared = [rid for name, rid in plan["protected"].items() if name != "sharedGroup"] + [OLD_JOB]
    return {"groups": groups("rg-textvideo-dev"), "identities": identities(plan, "absent"),
            "outsideReadback": {rid: rb(404, code_for(rid)) for rid in outside_ids(plan)},
            "principalInventory": {"api": [], "worker": []},
            "connections": connections(plan, include_window=False), "protectedInventory": shared,
            "watchers": [{"id": w, "location": "eastus"} for w in watchers]}


# ================================================================ plan
def test_plan_has_run_receipt_and_exact_ids(plan):
    assert plan["runId"] == RUN and len(plan["whatIfNetworkCreates"]) == 28
    assert len(plan["postApplyWindow"]["network"]) == 23 and len(plan["postApplyWindow"]["full"]) == 25
    assert plan["dataScopes"]["container"].endswith(f"/containers/r4w-{RUN}")
    assert plan["dataScopes"]["table"].endswith(f"/tables/R4w{RUN}")
    for g in plan["grants"].values():  # Q3: never videos / VideoJobs
        assert "/containers/videos/" not in g["id"] and "/tables/VideoJobs/" not in g["id"]
        assert RUN in g["scope"] or g["scope"].endswith("/registries/acrtextvideo1794671698")


@pytest.mark.parametrize("end", ["2026-02-30T10:00:00Z", "2026-12-04T08:10:00Z", "2026-12-05T09:00:00Z",
                                 "2026-12-04 23:00:00"])
def test_plan_refuses_impossible_or_out_of_bounds_window_end(end):
    with pytest.raises(m.Refused):
        m.build_plan(SUB, end, inputs(), run_id=RUN, now=NOW)


def test_plan_requires_typed_rollback_with_every_old_job():
    bad = inputs()
    bad["rollback"]["oldJobs"] = []
    with pytest.raises(m.Refused, match="oldJobs"):
        m.build_plan(SUB, END, bad, run_id=RUN, now=NOW)
    bad = inputs()
    del bad["rollback"]["studioOrigin"]
    with pytest.raises(m.Refused, match="rollback"):
        m.build_plan(SUB, END, bad, run_id=RUN, now=NOW)
    bad = inputs()
    bad["images"]["api"] = "acrtextvideo1794671698.azurecr.io/textvideo-api:latest"
    with pytest.raises(m.Refused, match="digest"):
        m.build_plan(SUB, END, bad, run_id=RUN, now=NOW)


def test_plan_tamper_is_refused(plan):
    edited = copy.deepcopy(plan)
    edited["rollback"]["oldJobs"] = []
    with pytest.raises(m.Refused):
        m.preflight(edited, pre_capture(plan))


# ================================================================ preflight
def test_preflight_records_not_found_codes_and_watchers(plan):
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


def test_preflight_refuses_missing_evidence_or_rollback_target(plan):
    cap = pre_capture(plan)
    cap["sharedInventory"] = [x for x in cap["sharedInventory"] if "r3-evidence" not in x]
    with pytest.raises(m.Refused, match="evidenceContainer"):
        m.preflight(plan, cap)
    cap = pre_capture(plan)
    cap["sharedInventory"].remove(OLD_JOB)
    with pytest.raises(m.Refused, match="Rollback target"):
        m.preflight(plan, cap)


# ================================================================ what-if
def test_whatif_network_passes_and_binds_template_bytes(plan):
    out = m.check_whatif_network(plan, network_whatif(plan), b"tpl", b"par")
    assert out["templateSha256"] == hashlib.sha256(b"tpl").hexdigest()


def test_whatif_refuses_duplicate_rows(plan):  # verdict: duplicate Create rows accepted
    w = network_whatif(plan)
    w["changes"].append(copy.deepcopy(w["changes"][0]))
    with pytest.raises(m.Refused, match="twice"):
        m.check_whatif_network(plan, w, b"", b"")


@pytest.mark.parametrize("mutate", ["target", "group", "vnet", "tags", "modify"])
def test_whatif_network_checks_material_after_properties(plan, mutate):
    w = network_whatif(plan)
    by = {c["resourceId"]: c for c in w["changes"]}
    if mutate == "target":
        by[plan["endpoints"]["blob"]]["after"]["properties"]["privateLinkServiceConnections"][0]["properties"][
            "privateLinkServiceId"] = plan["protected"]["vault"]
    elif mutate == "group":
        by[plan["endpoints"]["table"]]["after"]["properties"]["privateLinkServiceConnections"][0]["properties"][
            "groupIds"] = ["blob"]
    elif mutate == "vnet":
        by[plan["links"]["vault"]]["after"]["properties"]["virtualNetwork"]["id"] = "/subscriptions/x/other"
    elif mutate == "tags":
        by[plan["top"]["nat"]]["after"]["tags"]["a18Run"] = "ffffffffffff"
    else:
        by[plan["top"]["vnet"]]["changeType"] = "Modify"
    with pytest.raises(m.Refused):
        m.check_whatif_network(plan, w, b"", b"")


def test_whatif_roles_binds_principals_after_identities_exist(plan):
    out = m.check_whatif_roles(plan, roles_whatif(plan), b"", b"", net_outputs(plan))
    assert out["creates"] == 11 and out["principals"]["api"] == API_PID
    w = roles_whatif(plan)
    w["changes"][0]["after"]["properties"]["principalId"] = WORKER_PID
    with pytest.raises(m.Refused, match="grant differs"):
        m.check_whatif_roles(plan, w, b"", b"", net_outputs(plan))
    w = roles_whatif(plan)
    w["changes"].append({"changeType": "Modify", "resourceId": plan["protected"]["videosContainer"]})
    with pytest.raises(m.Refused, match="Modify"):
        m.check_whatif_roles(plan, w, b"", b"", net_outputs(plan))


# ================================================================ post-apply
def test_post_apply_passes_and_returns_dns_binding(plan):
    out = m.verify_post(plan, "network", post_capture(plan))
    assert out["dnsBinding"]["acrtextvideo1794671698.eastus.data.azurecr.io"]["ip"] == ip("registry")
    assert m.verify_post(plan, "full", post_capture(plan, "full"))["result"] == "PASS"


def test_role_get_with_nested_properties_is_accepted_and_flat_refused(plan):  # verdict schema finding
    cap = post_capture(plan)
    rid = plan["grants"]["apiTable"]["id"]
    flat_row = dict(cap["grants"][rid]["properties"], id=rid)
    cap["grants"][rid] = flat_row
    with pytest.raises(m.Refused, match="nested properties"):
        m.verify_post(plan, "network", cap)


def test_connection_without_private_endpoint_field_refuses(plan):  # verdict: nested ARM survived as PASS
    cap = post_capture(plan)
    t = plan["protected"]["vault"]
    del cap["connections"][t][0]["properties"]["privateEndpoint"]
    with pytest.raises(m.Refused, match="missing privateEndpoint"):
        m.verify_post(plan, "network", cap)
    gone = gone_capture(plan)
    gone["connections"] = connections(plan)
    del gone["connections"][t][0]["properties"]["privateEndpoint"]
    pre = dict(m.preflight(plan, pre_capture(plan)), runId=RUN)
    with pytest.raises(m.Refused, match="missing privateEndpoint"):
        m.verify_gone(plan, pre, tear_receipt(plan, pre), gone)


@pytest.mark.parametrize("child", ["subnet", "zoneGroup", "record", "link"])
def test_post_apply_refuses_unplanned_children(plan, child):  # verdict: listing can't see children
    cap = post_capture(plan)
    ch = cap["children"]
    if child == "subnet":
        ch["subnets"].append({"id": plan["vnetId"] + "/subnets/snet-extra"})
    elif child == "zoneGroup":
        ch["zoneGroups"].append(arm(plan["endpoints"]["blob"] + "/privateDnsZoneGroups/extra", {}, False))
    elif child == "record":
        ch["recordSets"].append({"id": plan["zones"]["blob"] + "/A/someoneelse"})
    else:
        ch["links"][0]["properties"]["virtualNetwork"]["id"] = "/subscriptions/x/vnet-other"
    with pytest.raises(m.Refused):
        m.verify_post(plan, "network", cap)


def test_post_apply_refuses_wrong_subresource_or_nic(plan):  # R4-10 network side
    cap = post_capture(plan)
    pe = cap["endpoints"][plan["endpoints"]["queue"]]["properties"]
    pe["privateLinkServiceConnections"][0]["properties"]["groupIds"] = ["table"]
    with pytest.raises(m.Refused, match="subresource"):
        m.verify_post(plan, "network", cap)
    cap = post_capture(plan)
    cap["nics"][plan["nics"]["vault"]]["properties"]["ipConfigurations"][0]["properties"][
        "privateLinkConnectionProperties"]["fqdns"] = []
    with pytest.raises(m.Refused, match="exactly one address"):
        m.verify_post(plan, "network", cap)


@pytest.mark.parametrize("mutate", ["identity", "image", "container", "paid", "fal", "env", "trigger"])
def test_full_stage_verifies_app_identity_image_and_config(plan, mutate):  # verdict: apps unverified
    cap = post_capture(plan, "full")
    api = cap["apps"][plan["apps"]["api"]]
    worker = cap["apps"][plan["apps"]["worker"]]
    env = api["properties"]["template"]["containers"][0]["env"]
    if mutate == "identity":
        api["identity"]["userAssignedIdentities"] = {plan["protected"]["oldApiIdentity"]: {}}
    elif mutate == "image":
        api["properties"]["template"]["containers"][0]["image"] = IMG_WORKER
    elif mutate == "container":
        env[1]["value"] = "videos"
    elif mutate == "paid":
        env.append({"name": "ENABLE_PAID_FAL_WORKER", "value": "true"})
    elif mutate == "fal":
        env.append({"name": "FAL_KEY", "secretRef": "fal"})
    elif mutate == "env":
        api["properties"]["environmentId"] = plan["protected"]["oldEnvironment"]
    else:
        worker["properties"]["configuration"]["triggerType"] = "Event"
    with pytest.raises(m.Refused):
        m.verify_post(plan, "full", cap)


def test_full_stage_refuses_without_approved_images():
    p = m.build_plan(SUB, END, inputs(images=False), run_id=RUN, now=NOW)
    with pytest.raises(m.Refused, match="approved app digests"):
        m.verify_post(p, "full", post_capture(p, "full"))


def test_effective_inventory_must_equal_planned_ids(plan):
    cap = {"identities": identities(plan), "effective": {"api": flat(plan, "api"), "worker": flat(plan, "worker")}}
    assert m.verify_effective(plan, cap)["result"] == "PASS"
    cap["effective"]["api"].append({"id": plan["protected"]["videosContainer"] +
                                    "/providers/Microsoft.Authorization/roleAssignments/x", "principalId": API_PID})
    with pytest.raises(m.Refused, match="extra"):
        m.verify_effective(plan, cap)


# ================================================================ probes
def post_receipt(plan):
    return dict(m.verify_post(plan, "full", post_capture(plan, "full")), runId=RUN)


def probe(plan):
    rows = []
    for g in m.ENDPOINT_GROUPS:
        for f in m.FQDNS[g]:
            rows.append({"kind": "dns", "dependency": g, "fqdn": f, "resolvedIp": ip(g)})
    fqdn = {g: m.FQDNS[g][0] for g in m.ENDPOINT_GROUPS}
    for who, dep, op in m.REQUIRED_INSIDE:
        rows.append({"kind": "op", "outcome": "ok", "identity": who, "dependency": dep, "operation": op,
                     "fqdn": fqdn[dep], "resolvedIp": ip(dep), "peerIp": ip(dep),
                     "httpStatus": 401 if dep == "vault" else 200})
    for who, dep, op in m.REQUIRED_DENIED:
        rows.append({"kind": "op", "outcome": "denied", "identity": who, "dependency": dep, "operation": op,
                     "fqdn": fqdn[dep], "resolvedIp": ip(dep), "peerIp": ip(dep), "httpStatus": 403,
                     "errorCode": "AuthorizationPermissionMismatch"})
    return {"runId": RUN, "results": rows}


def outside():
    deny = {"blob": {"httpStatus": 403, "errorCode": "AuthorizationFailure"},
            "table": {"httpStatus": 403, "errorCode": "AuthorizationFailure"},
            "queue": {"httpStatus": 403, "errorCode": "AuthorizationFailure"},
            "vault": {"httpStatus": 403, "innerErrorCode": "ForbiddenByFirewall"},
            "registry": {"errorCode": "DENIED", "message": "client with IP '1.2.3.4' is not allowed access"}}
    before, after = [], []
    for dep in m.ENDPOINT_GROUPS:
        ident = "anonymous" if dep in ("queue", "vault") else "scott"
        base = {"dependency": dep, "command": f"cmd-{dep}", "identity": ident}
        before.append(dict(base, outcome="reached" if ident == "anonymous" else "ok", httpStatus=401))
        after.append(dict(base, outcome="denied", **deny[dep]))
    return {"runId": RUN, "before": before, "after": after}


def test_probe_passes_and_labels_reachability_only_pairs(plan):
    out = m.verify_probe(plan, post_receipt(plan), probe(plan), outside())
    assert out["outsidePairs"]["queue"].startswith("reachability only")
    assert out["outsidePairs"]["blob"] == "authenticated network denial"


def test_probe_refuses_connection_through_another_nic(plan):  # verdict: any 10.40.4.x accepted
    p = probe(plan)
    row = next(r for r in p["results"] if r["kind"] == "op" and r["dependency"] == "blob")
    row["peerIp"] = ip("table")
    with pytest.raises(m.Refused, match="own endpoint NIC"):
        m.verify_probe(plan, post_receipt(plan), p, outside())
    p = probe(plan)
    p["results"] = [r for r in p["results"] if r["fqdn"] != "acrtextvideo1794671698.eastus.data.azurecr.io"]
    with pytest.raises(m.Refused, match="DNS not probed"):
        m.verify_probe(plan, post_receipt(plan), p, outside())


def test_probe_refuses_generic_or_rbac_error_as_network_denial(plan):
    o = outside()
    o["after"][0] = dict(o["after"][0], errorCode="AuthorizationPermissionMismatch")
    with pytest.raises(m.Refused, match="network denial"):
        m.verify_probe(plan, post_receipt(plan), probe(plan), o)
    o = outside()
    o["after"][4] = dict(o["after"][4], message="denied: requested access to the resource is denied")
    with pytest.raises(m.Refused, match="network denial"):
        m.verify_probe(plan, post_receipt(plan), probe(plan), o)
    o = outside()
    o["after"][0]["command"] = "a different command"
    with pytest.raises(m.Refused, match="identical"):
        m.verify_probe(plan, post_receipt(plan), probe(plan), o)


# ================================================================ restore
def restore_capture(stage):
    now = copy.deepcopy(SNAPSHOT)
    cap = {"stage": stage, "readback": now,
           "oldPathProof": {"health": "ok", "signedInJobRead": "ok", "ownerBlobRead": "ok"}}
    if stage == "public-restored":
        now["registry"]["sku"] = "Premium"
    return cap


@pytest.mark.parametrize("stage", ["public-restored", "old-path-restored", "acr-sku-restored"])
def test_restore_passes_per_stage(plan, stage):
    assert m.verify_restore(plan, SNAP_BYTES, restore_capture(stage))["result"] == "PASS"


def test_restore_refuses_tampered_snapshot_and_missing_old_path(plan):
    with pytest.raises(m.Refused, match="digest"):
        m.verify_restore(plan, SNAP_BYTES + b" ", restore_capture("old-path-restored"))
    cap = restore_capture("old-path-restored")
    cap["readback"]["oldJobs"][OLD_JOB] = {"triggerType": "Manual"}
    with pytest.raises(m.Refused, match="Old job"):
        m.verify_restore(plan, SNAP_BYTES, cap)
    cap = restore_capture("old-path-restored")
    cap["readback"]["studioOrigin"] = "https://ca-textvideo-api-priv.example"
    with pytest.raises(m.Refused, match="Studio origin"):
        m.verify_restore(plan, SNAP_BYTES, cap)
    cap = restore_capture("old-path-restored")
    cap["oldPathProof"]["signedInJobRead"] = "failed"
    with pytest.raises(m.Refused, match="signedInJobRead"):
        m.verify_restore(plan, SNAP_BYTES, cap)
    cap = restore_capture("public-restored")
    cap["readback"]["storage"]["publicNetworkAccess"] = "Disabled"
    with pytest.raises(m.Refused, match="storage.publicNetworkAccess"):
        m.verify_restore(plan, SNAP_BYTES, cap)


# ================================================================ teardown
def test_teardown_ready_orders_owned_deletions(plan, pre):
    out = m.teardown_ready(plan, pre, tear_capture(plan))
    order = out["deleteInOrder"]
    assert order[-1] == plan["windowGroup"] and len(order) == 12
    assert all("/roleAssignments/" in x for x in order[:8])


def test_teardown_refuses_untagged_resource_at_a_planned_id(plan, pre):  # verdict High 1 reproduction
    cap = tear_capture(plan)
    cap["groupResources"][0]["tags"] = {}
    with pytest.raises(m.Refused, match="HOLD, delete nothing"):
        m.teardown_ready(plan, pre, cap)


def test_teardown_refuses_unowned_group_even_when_empty(plan, pre):  # verdict High 1 reproduction
    cap = tear_capture(plan)
    cap["groupResources"] = []
    cap["windowGroupReadback"] = rb(200, body={"id": plan["windowGroup"], "tags": {"release": "r4-a18"}})
    with pytest.raises(m.Refused, match="HOLD"):
        m.teardown_ready(plan, pre, cap)


def test_teardown_deletes_empty_owned_group_after_partial_apply(plan, pre):  # recovery: owned partial
    cap = tear_capture(plan)
    cap["groupResources"], cap["children"] = [], {"subnets": [], "links": [], "zoneGroups": [], "recordSets": []}
    cap["principalInventory"] = {"api": [], "worker": []}
    cap["identities"] = identities(plan, "absent")  # failed apply: no identities, no deployment outputs
    cap["platformGroupReadback"] = rb(404, "ResourceGroupNotFound")
    del cap["networkOutputs"]
    for rid in outside_ids(plan):
        cap["outsideReadback"][rid] = rb(404, code_for(rid))
    out = m.teardown_ready(plan, pre, cap)
    assert out["deleteInOrder"] == [plan["windowGroup"]] and len(out["alreadyAbsent"]) == 11


def test_teardown_treats_foreign_same_name_targets_as_unknown(plan, pre):
    cap = tear_capture(plan)
    cap["outsideReadback"][plan["dataScopes"]["queue"]] = rb(
        200, body={"id": plan["dataScopes"]["queue"], "properties": {"metadata": {"a18Run": "ffffffffffff"}}})
    with pytest.raises(m.Refused, match="HOLD"):
        m.teardown_ready(plan, pre, cap)
    cap = tear_capture(plan)
    cap["outsideReadback"][plan["grants"]["apiTable"]["id"]] = rb(500, "InternalServerError")
    with pytest.raises(m.Refused, match="HOLD"):
        m.teardown_ready(plan, pre, cap)
    cap = tear_capture(plan)
    cap["windowGroupReadback"] = rb(403, "AuthorizationFailed")
    with pytest.raises(m.Refused, match="HOLD"):
        m.teardown_ready(plan, pre, cap)


def test_teardown_holds_on_unplanned_grant_held_by_window_identity(plan, pre):  # verdict: extra grants
    cap = tear_capture(plan)
    cap["principalInventory"]["worker"].append({"id": plan["protected"]["jobsTable"] +
                                                "/providers/Microsoft.Authorization/roleAssignments/late",
                                                "principalId": WORKER_PID})
    with pytest.raises(m.Refused, match="unplanned grant"):
        m.teardown_ready(plan, pre, cap)


def test_teardown_refuses_nic_not_owned_by_its_endpoint(plan, pre):
    cap = tear_capture(plan)
    cap["nics"][plan["nics"]["blob"]]["properties"]["privateEndpoint"]["id"] = "/subscriptions/x/pe-other"
    with pytest.raises(m.Refused, match="HOLD"):
        m.teardown_ready(plan, pre, cap)


# ================================================================ gone / complete
def test_verify_gone_passes_and_reports_new_watchers(plan, pre):
    w = "/subscriptions/x/resourceGroups/NetworkWatcherRG/providers/Microsoft.Network/networkWatchers/NW_eastus"
    out = m.verify_gone(plan, pre, tear_receipt(plan, pre), gone_capture(plan, watchers=[w]))
    assert out["networkWatchersCreatedDuringWindow"] == [w.lower()]


@pytest.mark.parametrize("mutate", ["group", "code", "inventory", "connection", "protected", "rollback", "shared"])
def test_verify_gone_refuses_each_leftover(plan, pre, mutate):
    cap = gone_capture(plan)
    if mutate == "group":
        cap["groups"] += groups("rg-textvideo-r4-window-infra")
    elif mutate == "code":  # queue code must be the one pinned at preflight
        cap["outsideReadback"][plan["dataScopes"]["queue"]] = rb(404, "ResourceNotFound")
    elif mutate == "inventory":
        cap["principalInventory"]["api"] = flat(plan, "api")[:1]
    elif mutate == "connection":
        cap["connections"] = connections(plan)
    elif mutate == "protected":
        cap["protectedInventory"] = [x for x in cap["protectedInventory"] if "r3-evidence" not in x]
    elif mutate == "rollback":
        cap["protectedInventory"].remove(OLD_JOB)
    else:
        cap["groups"] = []
    with pytest.raises(m.Refused):
        m.verify_gone(plan, pre, tear_receipt(plan, pre), cap)


def test_complete_needs_restore_gone_and_full_evidence(plan):
    restore = {"result": "PASS", "check": "restore (acr-sku-restored)", "runId": RUN}
    gone = {"result": "PASS", "check": "verify-gone", "runId": RUN}
    evidence = {"result": "PASS", "runId": RUN, "stage": "after-teardown", "filesMatched": 68,
                "manifestSha256": "9143bb2da8911743cbf3aefec3bc6cc7c56317b7268f72555567badd18ff4e3e"}
    assert m.complete(plan, restore, gone, evidence)["clear"] == "CLEANUP-PENDING.txt"
    with pytest.raises(m.Refused, match="Evidence"):
        m.complete(plan, restore, gone, dict(evidence, filesMatched=67))
    with pytest.raises(m.Refused, match="restore"):
        m.complete(plan, dict(restore, check="restore (public-restored)"), gone, evidence)


# ================================================================ CLI
def run(*args):
    return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], capture_output=True, text=True, timeout=60)


def test_cli_hashes_the_bytes_it_parsed_and_refuses_cleanly(tmp_path, plan):
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps(plan))
    cap = tmp_path / "cap.json"
    cap.write_text(json.dumps(pre_capture(plan)))
    ok = run("preflight", str(plan_file), str(cap))
    out = json.loads(ok.stdout)
    assert ok.returncode == 0 and out["planSha256"] == hashlib.sha256(plan_file.read_bytes()).hexdigest()
    assert out["inputSha256"] == [hashlib.sha256(cap.read_bytes()).hexdigest()] and out["runId"] == RUN
    missing = run("preflight", str(plan_file), str(tmp_path / "missing.json"))
    assert missing.returncode == 1 and json.loads(missing.stdout)["result"] == "REFUSED"
    assert run("preflight", str(plan_file)).returncode == 2
    inp = tmp_path / "inputs.json"
    inp.write_text(json.dumps(inputs()))
    soon = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fresh = run("plan", SUB, soon, str(inp))
    assert fresh.returncode == 0 and len(json.loads(fresh.stdout)["runId"]) == 12


# ================================================================ pre-review round 2 (27dbf3f) regressions
def test_teardown_holds_on_grant_without_this_run_in_description(plan, pre):  # mutation survivor
    cap = tear_capture(plan)
    body = cap["outsideReadback"][plan["grants"]["apiTable"]["id"]]["body"]
    body["properties"]["description"] = "someone else's grant"
    with pytest.raises(m.Refused, match="HOLD"):
        m.teardown_ready(plan, pre, cap)


def test_teardown_holds_on_data_scope_404_with_other_code(plan, pre):  # mutation survivor
    cap = tear_capture(plan)
    cap["outsideReadback"][plan["dataScopes"]["container"]] = rb(404, "ResourceNotFound")
    with pytest.raises(m.Refused, match="HOLD"):
        m.teardown_ready(plan, pre, cap)


def test_teardown_holds_on_group_body_with_another_id(plan, pre):  # mutation survivor
    cap = tear_capture(plan)
    cap["windowGroupReadback"]["body"]["id"] = "/subscriptions/x/resourceGroups/rg-textvideo-r4-window-copy"
    with pytest.raises(m.Refused, match="HOLD"):
        m.teardown_ready(plan, pre, cap)


def test_post_refuses_zone_group_pointing_at_another_zone(plan):  # mutation survivor
    cap = post_capture(plan)
    cap["children"]["zoneGroups"][0]["properties"]["privateDnsZoneConfigs"][0]["properties"][
        "privateDnsZoneId"] = plan["zones"]["vault"]
    with pytest.raises(m.Refused, match="planned zone"):
        m.verify_post(plan, "network", cap)


def test_post_refuses_pending_endpoint_connection(plan):  # mutation survivor
    cap = post_capture(plan)
    cap["connections"] = connections(plan, state="Pending")
    with pytest.raises(m.Refused, match="connections"):
        m.verify_post(plan, "network", cap)


def test_roles_whatif_refuses_grant_without_run_in_description(plan):  # mutation survivor
    w = roles_whatif(plan)
    w["changes"][0]["after"]["properties"]["description"] = "R4 A18"
    with pytest.raises(m.Refused, match="grant differs"):
        m.check_whatif_roles(plan, w, b"", b"", net_outputs(plan))
    with pytest.raises(m.Refused, match="another run"):
        m.check_whatif_roles(plan, roles_whatif(plan), b"", b"", {**net_outputs(plan), "runId": {"value": None}})


def test_teardown_holds_on_table_readback_without_name(plan, pre):  # mutation survivor
    cap = tear_capture(plan)
    cap["outsideReadback"][plan["dataScopes"]["table"]]["body"]["properties"] = {}
    with pytest.raises(m.Refused, match="HOLD"):
        m.teardown_ready(plan, pre, cap)


def test_principals_come_from_planned_identities_not_outputs(plan, pre):  # High
    cap = post_capture(plan)
    cap["networkOutputs"]["apiIdentityPrincipalId"] = {"value": "bbbbbbbb-0000-0000-0000-000000000009"}
    with pytest.raises(m.Refused, match="other principals"):
        m.verify_post(plan, "network", cap)
    cap = tear_capture(plan)
    rid = plan["top"]["apiIdentity"]
    cap["identities"][rid]["body"]["tags"] = tags(run="ffffffffffff")
    with pytest.raises(m.Refused, match="HOLD"):
        m.teardown_ready(plan, pre, cap)


def test_recovery_after_identities_gone_uses_post_apply_record(plan, pre):  # item 2
    cap = tear_capture(plan)
    cap["identities"] = identities(plan, "absent")
    with pytest.raises(m.Refused, match="principal is unknown"):  # grants exist, no principal: HOLD
        m.teardown_ready(plan, pre, cap)
    cap["principalRecord"] = dict(m.verify_post(plan, "network", post_capture(plan)), runId=RUN)
    out = m.teardown_ready(plan, pre, cap)
    assert out["principals"] == {"api": API_PID, "worker": WORKER_PID}


def test_grant_gone_under_missing_parent_is_absent(plan, pre):  # item 4
    cap = tear_capture(plan)
    rid = plan["grants"]["apiTable"]["id"]
    cap["outsideReadback"][rid] = rb(404, "ParentResourceNotFound")
    cap["principalInventory"]["api"] = [x for x in cap["principalInventory"]["api"] if x["id"] != rid]
    out = m.teardown_ready(plan, pre, cap)
    assert plan["grants"]["apiTable"]["id"].lower() in out["alreadyAbsent"]


def test_receipt_without_pinned_codes_refuses(plan, pre):  # item 8
    bad = dict(pre)
    bad["notFoundCodes"] = {k: v for k, v in list(pre["notFoundCodes"].items())[1:]}
    with pytest.raises(m.Refused, match="pinned not-found code"):
        m.teardown_ready(plan, bad, tear_capture(plan))


def test_probe_needs_full_stage_receipt_and_vault_401(plan):  # item 6
    network_receipt = dict(m.verify_post(plan, "network", post_capture(plan)), runId=RUN)
    with pytest.raises(m.Refused, match="full-stage"):
        m.verify_probe(plan, network_receipt, probe(plan), outside())
    p = probe(plan)
    next(r for r in p["results"] if r.get("operation") == "reach")["httpStatus"] = 200
    with pytest.raises(m.Refused, match="401"):
        m.verify_probe(plan, post_receipt(plan), p, outside())


def test_a_record_cross_check(plan):  # item 3
    cap = post_capture(plan)
    rec = next(r for r in cap["children"]["recordSets"] if r["id"].endswith("/A/kv-textvideo-1794671698"))
    rec["properties"] = {"aRecords": [{"ipv4Address": ip("blob")}]}
    with pytest.raises(m.Refused, match="A record"):
        m.verify_post(plan, "network", cap)
    rec["properties"] = {"aRecords": [{"ipv4Address": ip("vault")}]}
    assert m.verify_post(plan, "network", cap)["result"] == "PASS"


def test_platform_group_managed_by_another_environment_holds(plan, pre):  # item 9
    cap = tear_capture(plan)
    cap["platformGroupReadback"]["body"]["managedBy"] = "/subscriptions/x/other-env"
    with pytest.raises(m.Refused, match="HOLD"):
        m.teardown_ready(plan, pre, cap)


def test_cli_refuses_receipt_from_other_plan_bytes(tmp_path, plan, pre):  # item 6
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps(plan))
    receipt = tmp_path / "pre.json"
    receipt.write_text(json.dumps(dict(pre, planSha256="0" * 64)))
    cap = tmp_path / "cap.json"
    cap.write_text(json.dumps(tear_capture(plan)))
    out = run("teardown-ready", str(plan_file), str(receipt), str(cap))
    assert out.returncode == 1 and "different plan bytes" in out.stdout
