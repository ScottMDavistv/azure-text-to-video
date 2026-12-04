"""R4 A18 rebuild (D44): plan, what-if, post-apply, teardown and gone checks by exact ID.

Offline. Fixtures imitate the shapes of the read-only `az` commands named in
scripts/a18_teardown_manifest.py. Nothing here contacts Azure.
"""
import copy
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
API_PID = "aaaaaaaa-0000-0000-0000-000000000001"
WORKER_PID = "aaaaaaaa-0000-0000-0000-000000000002"
OLD_JOB = f"/subscriptions/{SUB}/resourceGroups/rg-textvideo-dev/providers/Microsoft.App/jobs/caj-textvideo-worker-dev"


@pytest.fixture()
def plan():
    return m.build_plan(SUB, END, [OLD_JOB])


def tagged(rid, end=END):
    return {"id": rid, "tags": {"release": "r4-a18", "windowEndUtc": end}}


def shared_inventory(plan):
    items = [{"id": rid} for name, rid in plan["protected"].items() if name != "sharedGroup"]
    return items + [{"id": OLD_JOB}, {"id": f"/subscriptions/{SUB}/resourceGroups/rg-textvideo-dev/providers/"
                                             "Microsoft.Web/sites/unrelated"}]


def network_whatif(plan):
    return {"status": "Succeeded", "changes": [{"changeType": "Create", "resourceId": rid}
                                               for rid in plan["whatIfNetworkCreates"]]}


def roles_whatif(plan):
    outside = [plan["outsideCreates"]["syntheticQueue"]] + \
        [g["id"] for g in plan["outsideCreates"]["grants"].values()]
    unrelated = {"changeType": "Ignore", "resourceId": OLD_JOB}
    return {"status": "Succeeded", "changes": [{"changeType": "Create", "resourceId": r} for r in outside]
            + [unrelated]}


def post_window(plan, stage="network"):
    return [({"id": rid} if "/networkInterfaces/" in rid else tagged(rid))
            for rid in plan["postApplyWindow"][stage]]


def links(plan):
    return [dict(tagged(rid), virtualNetwork={"id": plan["vnetId"]}, registrationEnabled=False)
            for rid in plan["links"].values()]


def zone_groups(plan):
    return [{"id": plan["zoneGroups"][g], "privateDnsZoneConfigs": [{"privateDnsZoneId": plan["zones"][g]}]}
            for g in plan["zoneGroups"]]


def grants(plan):
    pid = {"api": API_PID, "worker": WORKER_PID}
    return [{"id": g["id"], "scope": g["scope"], "principalId": pid[g["who"]],
             "roleDefinitionId": f"/subscriptions/{SUB}/providers/Microsoft.Authorization/roleDefinitions/"
                                 f"{g['roleDefinition']}"}
            for g in plan["outsideCreates"]["grants"].values()]


def connections(plan, include_window=True, state="Approved"):
    other = {"id": f"{plan['protected']['storage']}/privateEndpointConnections/other.1",
             "privateEndpoint": {"id": f"/subscriptions/{SUB}/resourceGroups/rg-other/providers/"
                                       "Microsoft.Network/privateEndpoints/pe-other"},
             "privateLinkServiceConnectionState": {"status": "Approved"}}
    mine = [{"id": f"{plan['endpointTargets'][g]}/privateEndpointConnections/pe-textvideo-{g}.abc",
             "privateEndpoint": {"id": plan["endpoints"][g]},
             "privateLinkServiceConnectionState": {"status": state}} for g in m.ENDPOINT_GROUPS]
    out = {t: [] for t in {plan["endpointTargets"][g] for g in m.ENDPOINT_GROUPS}}
    out[plan["protected"]["storage"]].append(other)
    if include_window:
        for g, conn in zip(m.ENDPOINT_GROUPS, mine):
            out[plan["endpointTargets"][g]].append(conn)
    return out


def outputs(plan):
    return {"windowEndUtc": {"value": END},
            "apiIdentityPrincipalId": {"value": API_PID},
            "workerIdentityPrincipalId": {"value": WORKER_PID},
            "environmentInfrastructureGroup": {"value": "rg-textvideo-r4-window-infra"},
            "privateEndpointTargets": {"value": dict(plan["endpointTargets"])}}


def post_args(plan, stage="network"):
    return [plan, stage, post_window(plan, stage), links(plan), zone_groups(plan), grants(plan),
            connections(plan), outputs(plan)]


def groups(*names):
    return [{"id": f"/subscriptions/{SUB}/resourceGroups/{n}"} for n in names]


# ------------------------------------------------------------------ plan
def test_plan_lists_every_create_by_exact_id_before_mutation(plan):
    assert len(plan["whatIfNetworkCreates"]) == 8 + 5 * 4  # 8 top-level + PE, zone, link, zone group per dep
    assert len(plan["postApplyWindow"]["network"]) == 8 + 5 * 3  # + NICs, no children
    assert len(plan["postApplyWindow"]["full"]) == len(plan["postApplyWindow"]["network"]) + 2
    window = plan["windowGroup"].lower() + "/"
    assert all(r.lower().startswith(window) for r in plan["postApplyWindow"]["full"])
    assert all("/networkInterfaces/nic-pe-textvideo-" in r for r in plan["postApplyWindow"]["network"]
               if "networkInterfaces" in r)
    assert len(plan["outsideCreates"]["grants"]) == 8
    assert plan["outsideCreates"]["syntheticQueue"].endswith("/queues/textvideo-synthetic")


def test_evidence_and_pilot_containers_are_explicitly_protected(plan):
    prot = plan["protected"]
    assert prot["evidenceContainer"].endswith("/blobServices/default/containers/r3-evidence")
    assert prot["pilotContainer"].endswith("/containers/oneclip-pilot")
    assert prot["oldApiIdentity"].endswith("/id-textvideo-api-dev")
    created = m._all_creates(plan)
    assert not created & {r.lower() for r in prot.values()}


def test_no_window_grant_touches_evidence_pilot_vault_or_old_identity(plan):
    for g in plan["outsideCreates"]["grants"].values():
        assert "/containers/videos/" in g["id"] or "/tables/VideoJobs/" in g["id"] \
            or "/queues/textvideo-synthetic/" in g["id"] or "/registries/acrtextvideo1794671698/" in g["id"]
        assert "vaults" not in g["scope"]


def test_plan_refuses_edits_and_bad_inputs(plan):
    edited = copy.deepcopy(plan)
    edited["postApplyWindow"]["network"].append(edited["protected"]["storage"])
    with pytest.raises(m.Refused, match="edited"):
        m.preflight(edited, [], shared_inventory(plan), [])
    with pytest.raises(m.Refused, match="Subscription"):
        m.build_plan("not-a-guid", END)
    with pytest.raises(m.Refused, match="windowEndUtc"):
        m.build_plan(SUB, "2026-12-04 23:00")
    dup = {k: "00000000-0000-0000-0000-000000000001" for k in m.ASSIGNMENTS}
    with pytest.raises(m.Refused, match="distinct"):
        m.build_plan(SUB, END, assignment_names=dup)
    inside = plan["postApplyWindow"]["network"][0]
    with pytest.raises(m.Refused, match="rollback"):
        m.build_plan(SUB, END, [inside])


# ------------------------------------------------------------------ preflight
def test_preflight_passes_on_a_clean_start(plan):
    assert m.preflight(plan, groups("rg-textvideo-dev"), shared_inventory(plan), [])["result"] == "PASS"


@pytest.mark.parametrize("group", ["rg-textvideo-r4-window", "rg-textvideo-r4-window-infra"])
def test_preflight_refuses_when_a_window_group_already_exists(plan, group):
    # Verdict R4-01 reproduction: an existing fixed-name VNet could be updated.
    # With D44 the whole group must be absent, so nothing pre-existing can be adopted.
    with pytest.raises(m.Refused, match="exists before"):
        m.preflight(plan, groups("rg-textvideo-dev", group), shared_inventory(plan), [])


def test_preflight_refuses_missing_evidence_container(plan):
    inv = [i for i in shared_inventory(plan) if "r3-evidence" not in i["id"]]
    with pytest.raises(m.Refused, match="evidenceContainer"):
        m.preflight(plan, groups("rg-textvideo-dev"), inv, [])


def test_preflight_refuses_existing_queue_or_grant(plan):
    inv = shared_inventory(plan) + [{"id": plan["outsideCreates"]["syntheticQueue"]}]
    with pytest.raises(m.Refused, match="synthetic queue"):
        m.preflight(plan, groups("rg-textvideo-dev"), inv, [])
    pre_roles = [{"id": plan["outsideCreates"]["grants"]["apiTable"]["id"]}]
    with pytest.raises(m.Refused, match="apiTable"):
        m.preflight(plan, groups("rg-textvideo-dev"), shared_inventory(plan), pre_roles)


def test_preflight_refuses_missing_rollback_target(plan):
    inv = [i for i in shared_inventory(plan) if i["id"] != OLD_JOB]
    with pytest.raises(m.Refused, match="Rollback target"):
        m.preflight(plan, groups("rg-textvideo-dev"), inv, [])


# ------------------------------------------------------------------ what-if
def test_whatif_passes_only_for_exact_planned_creates(plan):
    assert m.check_whatif(plan, network_whatif(plan), roles_whatif(plan))["networkCreates"] == 28


@pytest.mark.parametrize("change", ["Modify", "NoChange", "Ignore", "Delete", "Deploy", "Unsupported"])
def test_whatif_refuses_anything_but_create_in_the_window(plan, change):
    w = network_whatif(plan)
    w["changes"][0]["changeType"] = change
    with pytest.raises(m.Refused):
        m.check_whatif(plan, w, roles_whatif(plan))


def test_whatif_refuses_missing_or_unplanned_or_outside_creates(plan):
    w = network_whatif(plan)
    w["changes"].pop()  # a planned link or zone group never appears
    with pytest.raises(m.Refused, match="missing"):
        m.check_whatif(plan, w, roles_whatif(plan))
    w = network_whatif(plan)
    w["changes"].append({"changeType": "Create", "resourceId": plan["windowGroup"] +
                         "/providers/Microsoft.Network/virtualNetworks/vnet-extra"})
    with pytest.raises(m.Refused, match="unplanned"):
        m.check_whatif(plan, w, roles_whatif(plan))
    w = network_whatif(plan)
    w["changes"].append({"changeType": "Create", "resourceId": plan["protected"]["storage"]})
    with pytest.raises(m.Refused, match="outside the window"):
        m.check_whatif(plan, w, roles_whatif(plan))


def test_roles_whatif_refuses_modify_of_existing_and_unplanned_grant(plan):
    r = roles_whatif(plan)
    r["changes"].append({"changeType": "Modify", "resourceId": plan["protected"]["evidenceContainer"]})
    with pytest.raises(m.Refused, match="Modify"):
        m.check_whatif(plan, network_whatif(plan), r)
    r = roles_whatif(plan)
    r["changes"].append({"changeType": "Create", "resourceId": plan["protected"]["evidenceContainer"] +
                         "/providers/Microsoft.Authorization/roleAssignments/00000000-0000-0000-0000-00000000dead"})
    with pytest.raises(m.Refused, match="unplanned"):
        m.check_whatif(plan, network_whatif(plan), r)
    r = roles_whatif(plan)
    r["changes"][0]["changeType"] = "Ignore"  # the planned queue already exists
    with pytest.raises(m.Refused):
        m.check_whatif(plan, network_whatif(plan), r)


# ------------------------------------------------------------------ post-apply
def test_post_apply_passes_for_network_and_full_stage(plan):
    assert m.verify_post(*post_args(plan))["result"] == "PASS"
    assert m.verify_post(*post_args(plan, "full"))["windowResources"] == 25


def test_post_apply_refuses_unplanned_or_untagged_resource(plan):
    args = post_args(plan)
    args[2].append(tagged(plan["windowGroup"] + "/providers/Microsoft.Storage/storageAccounts/stray"))
    with pytest.raises(m.Refused, match="unplanned"):
        m.verify_post(*args)
    args = post_args(plan)
    args[2][-1]["tags"]["windowEndUtc"] = "2026-12-05T23:00:00Z"
    with pytest.raises(m.Refused, match="ownership tags"):
        m.verify_post(*args)


def test_post_apply_refuses_link_never_seen_or_bound_elsewhere(plan):
    # Verdict R4-01 reproduction: a DNS link accepted by name suffix alone.
    args = post_args(plan)
    args[3].pop()
    with pytest.raises(m.Refused, match="Zone links differ"):
        m.verify_post(*args)
    args = post_args(plan)
    args[3][0]["virtualNetwork"]["id"] = plan["vnetId"].replace("r4-window", "dev")
    with pytest.raises(m.Refused, match="VNet only"):
        m.verify_post(*args)
    args = post_args(plan)
    args[3][0]["registrationEnabled"] = True
    with pytest.raises(m.Refused, match="VNet only"):
        m.verify_post(*args)
    args = post_args(plan)
    args[3][0]["tags"] = {}
    with pytest.raises(m.Refused, match="ownership tags"):
        m.verify_post(*args)


def test_post_apply_refuses_zone_group_pointing_at_another_zone(plan):
    args = post_args(plan)
    args[4][0]["privateDnsZoneConfigs"][0]["privateDnsZoneId"] = plan["zones"]["vault"]
    with pytest.raises(m.Refused, match="planned zone"):
        m.verify_post(*args)


@pytest.mark.parametrize("field,value", [
    ("scope", "STORAGE"), ("principalId", "bbbbbbbb-0000-0000-0000-000000000009"),
    ("roleDefinitionId", "/x/roleDefinitions/8e3af657-a8ff-443c-a75c-2fe8c4bcb635"),
    ("condition", "@Environment[UtcNow] < '2026-12-05'")])
def test_post_apply_refuses_grant_that_drifts_from_its_plan(plan, field, value):
    args = post_args(plan)
    args[5][0][field] = plan["protected"]["storage"] if value == "STORAGE" else value
    with pytest.raises(m.Refused, match="does not match its plan"):
        m.verify_post(*args)


def test_post_apply_refuses_missing_or_pending_endpoint_connection(plan):
    args = post_args(plan)
    conns = connections(plan)
    conns[plan["protected"]["registry"]] = []
    args[6] = conns
    with pytest.raises(m.Refused, match="connections"):
        m.verify_post(*args)
    args = post_args(plan)
    conns = connections(plan)
    del conns[plan["protected"]["vault"]]
    args[6] = conns
    with pytest.raises(m.Refused, match="exactly storage, vault and registry"):
        m.verify_post(*args)
    args = post_args(plan)
    args[6] = connections(plan, state="Pending")
    with pytest.raises(m.Refused, match="connections"):
        m.verify_post(*args)


def test_post_apply_refuses_endpoint_target_drift(plan):  # R4-10
    args = post_args(plan)
    args[7]["privateEndpointTargets"]["value"]["blob"] = plan["protected"]["storage"].replace(
        "sttextvideo1794671698", "stother")
    with pytest.raises(m.Refused, match="R4-10"):
        m.verify_post(*args)


# ------------------------------------------------------------------ effective roles
def listing_with_links(plan, stage="full"):
    """`az resource list` also returns the zone links as their own entries (pre-review H1)."""
    return post_window(plan, stage) + [tagged(rid) for rid in plan["links"].values()]


def effective(plan, who):
    pid = API_PID if who == "api" else WORKER_PID
    return [g for g in grants(plan) if g["principalId"] == pid]


def test_effective_roles_must_equal_the_plan_exactly(plan):
    out = outputs(plan)
    assert m.verify_effective(plan, out, effective(plan, "api"), effective(plan, "worker"))["result"] == "PASS"
    inherited = effective(plan, "api") + [{
        "principalId": API_PID, "scope": f"/subscriptions/{SUB}/resourceGroups/rg-textvideo-dev",
        "id": f"/subscriptions/{SUB}/resourceGroups/rg-textvideo-dev/providers/Microsoft.Authorization/"
              "roleAssignments/00000000-0000-0000-0000-0000000000aa",
        "roleDefinitionId": "/x/roleDefinitions/b24988ac-6180-42a0-ab88-20f7382dd24c"}]
    with pytest.raises(m.Refused, match="extra"):
        m.verify_effective(plan, out, inherited, effective(plan, "worker"))
    with pytest.raises(m.Refused, match="differ"):
        m.verify_effective(plan, out, effective(plan, "api")[1:], effective(plan, "worker"))


# ------------------------------------------------------------------ teardown
def test_teardown_ready_lists_exact_ids_in_order(plan):
    out = m.teardown_ready(plan, post_window(plan, "full"))
    assert out["deleteGroup"] == plan["windowGroup"]
    assert len(out["deleteByExactId"]) == 9
    order = " ".join(out["order"])
    assert order.index("restore public access") < order.index("role assignments") \
        < order.index("synthetic queue") < order.index("delete the window group") < order.index("SKU")


def test_teardown_ready_refuses_unplanned_resource(plan):
    inv = post_window(plan, "full") + [{"id": plan["windowGroup"] +
                                        "/providers/Microsoft.Storage/storageAccounts/copy"}]
    with pytest.raises(m.Refused, match="delete nothing"):
        m.teardown_ready(plan, inv)


def gone_args(plan):
    roles = {g["id"]: {"httpStatus": 404, "errorCode": "RoleAssignmentNotFound"}
             for g in plan["outsideCreates"]["grants"].values()}
    queue = {plan["outsideCreates"]["syntheticQueue"]: {"httpStatus": 404, "errorCode": "ResourceNotFound"}}
    return [plan, groups("rg-textvideo-dev"), roles, queue, connections(plan, include_window=False),
            shared_inventory(plan)]


def test_verify_gone_passes_after_full_teardown(plan):
    assert m.verify_gone(*gone_args(plan))["result"] == "PASS"


def test_verify_gone_refuses_each_leftover(plan):
    args = gone_args(plan)
    args[1] = groups("rg-textvideo-dev", "rg-textvideo-r4-window-infra")
    with pytest.raises(m.Refused, match="still exists"):
        m.verify_gone(*args)
    args = gone_args(plan)
    first = next(iter(args[2]))
    args[2][first] = {"httpStatus": 404, "errorCode": "SomethingElse"}  # B7-03 lesson: exact code only
    with pytest.raises(m.Refused, match="RoleAssignmentNotFound"):
        m.verify_gone(*args)
    args = gone_args(plan)
    args[4] = connections(plan)
    with pytest.raises(m.Refused, match="still has a connection"):
        m.verify_gone(*args)
    args = gone_args(plan)
    args[5] = [i for i in args[5] if "r3-evidence" not in i["id"]]
    with pytest.raises(m.Refused, match="evidenceContainer"):
        m.verify_gone(*args)


# ------------------------------------------------------------------ CLI
def run(*args):
    return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], capture_output=True, text=True, timeout=60)


def test_cli_round_trip_and_refusal_exit_codes(tmp_path):
    rb = tmp_path / "rollback.json"
    rb.write_text(json.dumps([OLD_JOB]))
    done = run("plan", SUB, END, str(rb))
    assert done.returncode == 0
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(done.stdout)
    plan = json.loads(done.stdout)
    for name, data in {"g.json": groups("rg-textvideo-dev"), "s.json": shared_inventory(plan),
                       "r.json": [], "bad.json": {"not": "a list"}}.items():
        (tmp_path / name).write_text(json.dumps(data))
    ok = run("preflight", str(plan_file), str(tmp_path / "g.json"), str(tmp_path / "s.json"),
             str(tmp_path / "r.json"))
    assert ok.returncode == 0 and json.loads(ok.stdout)["result"] == "PASS"
    bad = run("preflight", str(plan_file), str(tmp_path / "bad.json"), str(tmp_path / "s.json"),
              str(tmp_path / "r.json"))
    assert bad.returncode == 1 and json.loads(bad.stdout)["result"] == "REFUSED"
    assert run("preflight", str(plan_file)).returncode == 2


# ------------------------------------------------------------------ pre-review fixes (cec7221)
def test_listing_that_includes_zone_links_passes_post_and_teardown(plan):  # H1
    args = post_args(plan, "full")
    args[2] = listing_with_links(plan)
    assert m.verify_post(*args)["result"] == "PASS"
    assert m.teardown_ready(plan, listing_with_links(plan))["result"] == "PASS"
    stray = listing_with_links(plan) + [tagged(plan["links"]["blob"].replace("link-vnet-textvideo-r4-window",
                                                                              "link-other"))]
    with pytest.raises(m.Refused, match="delete nothing"):
        m.teardown_ready(plan, stray)


def test_teardown_order_restores_before_gating_deletions(plan):  # 2
    order = plan["teardownOrder"]
    assert order[0].startswith("1 ALWAYS") and order[1].startswith("2 ALWAYS")
    assert "gates every deletion" in order[2] and "VITE_VIDEO_API_ORIGIN" in order[1]


def test_effective_refuses_duplicate_grant_with_another_id(plan):  # 4
    dup = dict(effective(plan, "api")[0])
    dup["id"] = dup["id"][:-36] + "00000000-0000-0000-0000-0000000000ff"
    with pytest.raises(m.Refused, match="differ"):
        m.verify_effective(plan, outputs(plan), effective(plan, "api") + [dup], effective(plan, "worker"))


def test_verify_gone_refuses_missing_rollback_target_or_shared_group(plan):  # 5, mutation survivor
    args = gone_args(plan)
    args[5] = [i for i in args[5] if i["id"] != OLD_JOB]
    with pytest.raises(m.Refused, match="Rollback target"):
        m.verify_gone(*args)
    args = gone_args(plan)
    args[1] = []
    with pytest.raises(m.Refused, match="rg-textvideo-dev"):
        m.verify_gone(*args)


def test_verify_post_refuses_an_unplanned_zone_group(plan):  # mutation survivor
    args = post_args(plan)
    args[4].append({"id": plan["endpoints"]["blob"] + "/privateDnsZoneGroups/extra",
                    "privateDnsZoneConfigs": [{"privateDnsZoneId": plan["zones"]["blob"]}]})
    with pytest.raises(m.Refused, match="Unplanned zone group"):
        m.verify_post(*args)


def test_verify_gone_needs_every_target_listed(plan):  # 8
    args = gone_args(plan)
    args[4] = {}
    with pytest.raises(m.Refused, match="exactly storage, vault and registry"):
        m.verify_gone(*args)


def test_queue_gone_codes_are_exact(plan):  # 7
    args = gone_args(plan)
    args[3] = {plan["outsideCreates"]["syntheticQueue"].upper(): {"httpStatus": 404, "errorCode": "QueueNotFound"}}
    assert m.verify_gone(*args)["result"] == "PASS"  # case-insensitive key, exact code
    args[3] = {plan["outsideCreates"]["syntheticQueue"]: {"httpStatus": 404, "errorCode": "NotFound"}}
    with pytest.raises(m.Refused, match="Not confirmed absent"):
        m.verify_gone(*args)


def test_network_watcher_is_recorded_not_owned(plan):  # 6
    out = m.preflight(plan, groups("rg-textvideo-dev", "NetworkWatcherRG"), shared_inventory(plan), [])
    assert out["networkWatcherGroupPresent"] is True
    assert plan["networkWatcher"].lower() not in m._all_creates(plan)


def test_cli_reports_plan_sha_and_refuses_missing_file(tmp_path):  # 9, 10
    import hashlib
    done = run("plan", SUB, END)
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(done.stdout)
    plan = json.loads(done.stdout)
    for name, data in {"g.json": groups("rg-textvideo-dev"), "s.json": shared_inventory(plan), "r.json": []}.items():
        (tmp_path / name).write_text(json.dumps(data))
    ok = run("preflight", str(plan_file), str(tmp_path / "g.json"), str(tmp_path / "s.json"), str(tmp_path / "r.json"))
    assert json.loads(ok.stdout)["planSha256"] == hashlib.sha256(plan_file.read_bytes()).hexdigest()
    gone = run("preflight", str(plan_file), str(tmp_path / "missing.json"), str(tmp_path / "s.json"),
               str(tmp_path / "r.json"))
    assert gone.returncode == 1 and json.loads(gone.stdout)["result"] == "REFUSED"
