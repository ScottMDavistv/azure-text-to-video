"""Offline checks of the redirect plans, the lifecycle gates and the deployment template text.

Every Azure and Entra read-back here is a synthetic fixture shaped after the documented
responses. Passing these tests shows the gates' logic, not that Azure returns these exact
fields, status codes or time formats; the pre-live read-back capture settles that.
"""

import copy
import importlib.util
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("redirect_preview", ROOT / "scripts" / "v43_studio_redirect_preview.py")
rp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rp)

LOCAL = "http://localhost:5173"
CODESPACE = "https://synthetic-codespace-5173.app.github.dev"   # fixture; real value is read back
OTHER = "https://synthetic-other-redirect.example/auth"          # an unrelated entry that must survive
BASE = {"appId": rp.STUDIO_SPA_CLIENT_ID, "signInAudience": "AzureADMyOrg", "spa": [LOCAL, CODESPACE, OTHER]}
WRITER = "synthetic-sole-writer"
ADDED_LATER = "https://synthetic-added-during-window.example"
SHA = "d" * 64   # stands in for a recorded plan digest in direct calls


def _now(spa):
    return {**BASE, "spa": spa}


def _lines(diff, sign):
    return [line for line in diff.splitlines() if line.startswith(sign) and not line.startswith(sign * 3)]


# ---------------------------------------------------------------- redirect: add

def test_plan_add_appends_one_entry_and_keeps_every_other_entry_in_order():
    out = rp.plan_add(copy.deepcopy(BASE), WRITER)
    assert out["result"] == [LOCAL, CODESPACE, OTHER, rp.NEW_REDIRECT]
    assert out["added"] == [rp.NEW_REDIRECT] and out["removed"] == [] and out["applied"] is False
    assert out["patchBody"] == {"spa": {"redirectUris": out["result"]}} and out["soleWriter"] == WRITER
    assert "rollbackPatchBody" not in out        # never replay an old full list
    assert _lines(out["diff"], "+") == ["+" + rp.NEW_REDIRECT] and _lines(out["diff"], "-") == []


@pytest.mark.parametrize("change", [
    {"appId": "a5a09b74-aead-455f-9de7-9b844c8a8465"},
    {"signInAudience": "AzureADMultipleOrgs"},
    {"spa": [CODESPACE]},
    {"spa": [LOCAL, rp.NEW_REDIRECT]},
    {"spa": [LOCAL, rp.NEW_REDIRECT + "/"]},
    {"spa": [LOCAL, LOCAL]},
    {"spa": None},
])
def test_plan_add_refuses_unexpected_registrations(change):
    with pytest.raises(rp.PreviewRefused):
        rp.plan_add({**BASE, **change}, WRITER)


def test_plans_require_a_named_sole_writer():
    for writer in ("", "   ", None):
        with pytest.raises(rp.PreviewRefused, match="sole writer"):
            rp.plan_add(BASE, writer)
    add = rp.plan_add(BASE, WRITER)
    with pytest.raises(rp.PreviewRefused, match="sole writer"):
        rp.plan_remove(add, SHA, _now(add["result"]), "")


def test_add_cycle_fresh_read_recheck_and_verify():
    add = rp.plan_add(BASE, WRITER)
    assert rp.check_unchanged(add, BASE)["unchanged"] is True
    out = rp.verify_added(add, _now(add["result"]))
    assert out["matchesPlan"] is True and out["entryPresentOnce"] is True
    assert out["orderMatchesPlan"] is True and out["observedOrderSha256"] == out["resultSha256"]
    assert out["exclusivityProven"] is False and "sole writer" in out["exclusivity"]


@pytest.mark.parametrize("spa", [
    [LOCAL, CODESPACE, OTHER, ADDED_LATER],    # someone added an entry after our read
    [LOCAL, CODESPACE],                        # someone removed one
    [CODESPACE, LOCAL, OTHER],                 # reordered
])
def test_add_stops_on_pre_write_drift(spa):
    add = rp.plan_add(BASE, WRITER)
    with pytest.raises(rp.PreviewRefused, match="changed since the plan"):
        rp.check_unchanged(add, _now(spa))


@pytest.mark.parametrize("spa", [
    [LOCAL, CODESPACE, OTHER],                                  # entry not there
    [LOCAL, CODESPACE, rp.NEW_REDIRECT],                        # unrelated entry lost
    [LOCAL, CODESPACE, OTHER, rp.NEW_REDIRECT, ADDED_LATER],    # extra entry
    [LOCAL, CODESPACE, OTHER, rp.NEW_REDIRECT + "/"],           # host variant, not the exact entry
])
def test_add_stops_on_post_write_mismatch(spa):
    add = rp.plan_add(BASE, WRITER)
    with pytest.raises(rp.PreviewRefused, match="does not equal the planned result"):
        rp.verify_added(add, _now(spa))


def test_post_patch_order_only_can_differ_in_both_directions():
    add = rp.plan_add(BASE, WRITER)
    graph_add = _now([rp.NEW_REDIRECT, LOCAL, CODESPACE, OTHER])
    added = rp.verify_added(add, graph_add)
    assert added["matchesPlan"] and added["entryPresentOnce"] and not added["orderMatchesPlan"]
    assert added["resultSha256"] == add["resultSha256"]
    assert added["observedOrderSha256"] == rp._list_digest(graph_add["spa"]) != added["resultSha256"]
    removed_plan = rp.plan_remove(add, SHA, _now(graph_add["spa"] + [ADDED_LATER]), WRITER)
    assert removed_plan["patchBody"]["spa"]["redirectUris"] == BASE["spa"] + [ADDED_LATER]
    removed = rp.verify_removed(add, SHA, removed_plan, _now([ADDED_LATER, *BASE["spa"]]))
    assert removed["matchesPlan"] and removed["entryAbsent"] and not removed["orderMatchesPlan"]
    assert not removed["exclusivityProven"]
    # Duplicate URLs, a different registration and URI spelling changes still stop.
    with pytest.raises(rp.PreviewRefused, match="duplicates"):
        rp.verify_added(add, _now(graph_add["spa"] + [OTHER]))
    with pytest.raises(rp.PreviewRefused, match="not the Studio SPA"):
        rp.verify_added(add, {**graph_add, "appId": "another-app"})
    with pytest.raises(rp.PreviewRefused, match="does not equal"):
        rp.verify_removed(add, SHA, removed_plan, _now([*BASE["spa"], ADDED_LATER + "/"]))


def test_a_matching_post_write_read_cannot_establish_exclusivity():
    """Last-writer-wins: an edit between our recheck and our PATCH is overwritten, and verify still passes."""
    add = rp.plan_add(BASE, WRITER)
    assert rp.check_unchanged(add, BASE)["unchanged"] is True
    concurrent = BASE["spa"] + [ADDED_LATER]           # another editor writes here ...
    assert concurrent != add["current"]
    after_our_patch = add["patchBody"]["spa"]["redirectUris"]   # ... then our full-list PATCH replaces it
    out = rp.verify_added(add, _now(after_our_patch))
    assert out["matchesPlan"] is True and ADDED_LATER not in after_our_patch
    assert out["exclusivityProven"] is False
    # The same holds for removal: the check proves equality with what we sent, nothing more.
    remove = rp.plan_remove(add, SHA, _now(after_our_patch), WRITER)
    out = rp.verify_removed(add, SHA, remove, _now(remove["result"]))
    assert out["matchesPlan"] is True and out["exclusivityProven"] is False


# ---------------------------------------------------------------- redirect: remove

def test_removal_reads_the_current_list_and_keeps_entries_added_during_the_window():
    add = rp.plan_add(BASE, WRITER)
    now = _now([LOCAL, CODESPACE, OTHER, rp.NEW_REDIRECT, ADDED_LATER])
    plan = rp.plan_remove(add, SHA, now, WRITER)
    assert plan["result"] == [LOCAL, CODESPACE, OTHER, ADDED_LATER]
    assert plan["addedDuringWindow"] == [ADDED_LATER] and plan["removed"] == [rp.NEW_REDIRECT]
    assert plan["patchBody"] == {"spa": {"redirectUris": plan["result"]}} and plan["addPlanSha256"] == SHA
    assert _lines(plan["diff"], "-") == ["-" + rp.NEW_REDIRECT] and _lines(plan["diff"], "+") == []
    assert rp.check_unchanged(plan, now)["unchanged"] is True
    out = rp.verify_removed(add, SHA, plan, _now([LOCAL, CODESPACE, OTHER, ADDED_LATER]))
    assert out["matchesPlan"] is True and out["entryAbsent"] is True and out["exclusivityProven"] is False


@pytest.mark.parametrize("spa,reason", [
    ([LOCAL, CODESPACE, OTHER], "not registered exactly once"),
    ([LOCAL, CODESPACE, OTHER, rp.NEW_REDIRECT + "/"], "variant"),
    ([LOCAL, CODESPACE, OTHER, rp.NEW_REDIRECT, rp.NEW_REDIRECT.upper()], "variant"),
    ([LOCAL, OTHER, rp.NEW_REDIRECT], "pre-window"),
    ([CODESPACE, OTHER, rp.NEW_REDIRECT], "localhost"),
    ([LOCAL, CODESPACE, OTHER, rp.NEW_REDIRECT, rp.NEW_REDIRECT], "duplicates"),
    ([LOCAL, CODESPACE, OTHER, rp.NEW_REDIRECT, rp.NEW_REDIRECT + ":443"], "variant"),
    ([LOCAL, CODESPACE, OTHER, rp.NEW_REDIRECT, rp.NEW_REDIRECT + "/cb"], "variant"),
    ([LOCAL, CODESPACE, OTHER, rp.NEW_REDIRECT, rp.NEW_REDIRECT + "?x=1"], "variant"),
    ([LOCAL, CODESPACE, OTHER, rp.NEW_REDIRECT, rp.NEW_REDIRECT.replace("https:", "http:")], "variant"),
    ([LOCAL, CODESPACE, OTHER, rp.NEW_REDIRECT, rp.NEW_REDIRECT + "./"], "variant"),
])
def test_removal_stops_on_ambiguous_drift(spa, reason):
    with pytest.raises(rp.PreviewRefused, match=reason):
        rp.plan_remove(rp.plan_add(BASE, WRITER), SHA, _now(spa), WRITER)


def test_removal_stops_on_pre_write_drift_and_post_write_mismatch():
    add = rp.plan_add(BASE, WRITER)
    tampered = {**add, "current": [LOCAL]}
    with pytest.raises(rp.PreviewRefused, match="intact"):
        rp.plan_remove(tampered, SHA, _now([LOCAL, rp.NEW_REDIRECT]), WRITER)
    now = _now(add["result"])
    plan = rp.plan_remove(add, SHA, now, WRITER)
    with pytest.raises(rp.PreviewRefused, match="changed since the plan"):
        rp.check_unchanged(plan, _now(now["spa"] + [ADDED_LATER]))
    for after in (now["spa"], [LOCAL, CODESPACE, OTHER, ADDED_LATER]):
        with pytest.raises(rp.PreviewRefused, match="planned result"):
            rp.verify_removed(add, SHA, plan, _now(after))
    with pytest.raises(rp.PreviewRefused, match="pre-window"):
        rp.verify_removed(add, SHA, plan, _now([LOCAL, OTHER]))
    with pytest.raises(rp.PreviewRefused, match="not the removal plan"):
        rp.verify_removed(add, "e" * 64, plan, _now(plan["result"]))
    with pytest.raises(rp.PreviewRefused, match="not the removal plan"):
        rp.verify_removed(add, SHA, add, _now(add["result"]))


def test_a_forged_plan_with_recomputed_hashes_is_still_refused():
    add = rp.plan_add(BASE, WRITER)
    now = _now(add["result"])
    plan = rp.plan_remove(add, SHA, now, WRITER)
    for forged_from, results in ((plan, ([], [LOCAL], add["result"])),
                                 (add, ([LOCAL, rp.NEW_REDIRECT], BASE["spa"], add["result"] + [OTHER]))):
        for result in results:
            forged = {**forged_from, "result": result, "resultSha256": rp._list_digest(result),
                      "patchBody": {"spa": {"redirectUris": result}}}
            with pytest.raises(rp.PreviewRefused, match="one-entry change|duplicates"):
                rp.check_unchanged(forged, _now(forged_from["current"]))
    with pytest.raises(rp.PreviewRefused, match="intact"):
        rp.check_unchanged({**add, "patchBody": {"spa": {"redirectUris": BASE["spa"]}}}, BASE)


def test_redirect_cli_binds_every_plan_by_file_digest(tmp_path, capsys):
    def write(name, value):
        path = tmp_path / name
        path.write_text(json.dumps(value))
        return str(path)
    before = write("before.json", BASE)
    assert rp.main(["plan-add", before, WRITER]) == 0
    add = write("add.json", json.loads(capsys.readouterr().out))
    add_sha = rp.file_sha256(add)
    assert rp.main(["check-unchanged", add, add_sha, before]) == 0
    added = write("added.json", _now(json.loads(open(add).read())["result"]))
    assert rp.main(["verify-added", add, add_sha, added]) == 0
    assert '"exclusivityProven": false' in capsys.readouterr().out
    assert rp.main(["plan-remove", add, add_sha, added, WRITER]) == 0
    remove = write("remove.json", json.loads(capsys.readouterr().out))
    remove_sha = rp.file_sha256(remove)
    assert rp.main(["check-unchanged", remove, remove_sha, added]) == 0
    removed = write("removed.json", BASE)
    assert rp.main(["verify-removed", add, add_sha, remove, remove_sha, removed]) == 0
    capsys.readouterr()
    # A plan edited and re-hashed internally no longer matches its anchored file digest.
    write("add.json", rp.plan_add(_now([LOCAL]), WRITER))
    for argv in (["check-unchanged", add, add_sha, before], ["verify-added", add, add_sha, added],
                 ["plan-remove", add, add_sha, added, WRITER]):
        assert rp.main(argv) == 2
        assert "recorded SHA-256" in capsys.readouterr().err
    assert rp.main(["apply", add]) == 2 and rp.main(["add", before]) == 2


def _v44_studio_origin():
    """Production Studio is the 4.4 app; the 4.3 owner app and its tooling are retired."""
    text = (ROOT / "infra" / "v44-pilot-gateway.bicep").read_text()
    app_name = re.search(r"^var appName = '([a-z0-9-]+)'$", text, re.M).group(1)
    return "https://" + app_name + "." + DOMAIN


def test_preview_redirect_matches_frontend_and_gateway_pins():
    from studio_owner_gateway import pins
    core = (ROOT / "frontend" / "src" / "entraAuthCore.ts").read_text()
    assert pins.STUDIO_ORIGIN == _v44_studio_origin()
    assert f"'{pins.STUDIO_ORIGIN}'" in core
    assert f"'{rp.NEW_REDIRECT}'" not in core   # the retired 4.3 origin is no longer a redirect
    assert rp.STUDIO_SPA_CLIENT_ID == pins.STUDIO_SPA_CLIENT_ID


def test_template_is_one_owner_only_read_entry():
    text = (ROOT / "infra" / "v43-studio-owner-gateway.bicep").read_text()
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("//"))
    assert re.findall(r"^resource (\w+) '([^']+)'(?: existing)?", code, re.M) == [
        ("runtimeEnvironment", "Microsoft.App/managedEnvironments@2025-07-01"),
        ("pullIdentity", "Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31"),
        ("gateway", "Microsoft.App/containerApps@2025-07-01"),
    ]
    assert code.count(" existing = {") == 2
    assert "var appName = 'ca-textvideo-studio-owner-v43'" in code
    assert "var environmentName = 'cae-textvideo-priv'" in code
    assert "resourceGroup().name == 'rg-textvideo-r4-window'" in code
    assert "lifecycle: 'None'" in code and "allowInsecure: false" in code
    assert "ipAddressRange: '${ownerIngressIp}/32'" in code
    assert "secrets: []" in code and "corsPolicy" not in code
    for forbidden in ("roleAssignments", "Microsoft.Storage", "Microsoft.ContainerRegistry/registries'",
                      "ca-textvideo-api-priv", "Microsoft.Graph", "ALLOW_WRITE", "ENABLE_WRITE"):
        assert forbidden not in code
    env_names = re.findall(r"\{ name: '([A-Z_]+)', value", code)
    assert env_names == ["STUDIO_OWNER_ENTRA_OBJECT_ID", "STUDIO_OWNER_PROJECT_ID", "STUDIO_ENTRY_EXPIRES_UTC"]
    assert "{ name: 'STUDIO_ENTRY_EXPIRES_UTC', value: windowEndUtc }" in code
    assert "gatewayRun: runId" in code and "windowEndUtc: windowEndUtc" in code
    assert "purpose: 'temporary-owner-studio-read-only'" in code
    assert "&& windowOk && runOk &&" in code
    assert "ownerProjectId != '00000000-0000-0000-0000-000000000000'" in code


# ---------------------------------------------------------------- lifecycle (approval, create-only, ownership)

spec2 = importlib.util.spec_from_file_location("lifecycle", ROOT / "scripts" / "v43_studio_gateway_lifecycle.py")
lc = importlib.util.module_from_spec(spec2)
spec2.loader.exec_module(lc)

# All synthetic. None of these is a real tenant, subscription, owner, project, identity or digest.
TENANT = "77777777-7777-4777-8777-777777777777"
SUB = "99999999-9999-4999-8999-999999999999"
OTHER_SUB = "88888888-8888-4888-8888-888888888888"
RG = f"/subscriptions/{SUB}/resourceGroups/rg-textvideo-r4-window/providers/"
APP_ID = RG + f"Microsoft.App/containerApps/{lc.APP_NAME}"
ENV_ID = RG + "Microsoft.App/managedEnvironments/cae-textvideo-priv"
PULL_ID = RG + "Microsoft.ManagedIdentity/userAssignedIdentities/id-synthetic-acrpull"
NOW = datetime(2026, 12, 8, 1, 0, 0, tzinfo=timezone.utc)
RUN = "0123456789ab"
END = "2026-12-08T05:00:00Z"
OWNER = "aaaaaaaa-1111-4111-8111-111111111111"
PROJECT = "22222222-2222-4222-8222-222222222222"
IP = "198.51.100.23"
ACR = "synthacr.azurecr.io"
DIGEST = "sha256:" + "a" * 64
IMAGE = f"{ACR}/v43/studio-owner-gateway@{DIGEST}"
TEMPLATE_SHA = "c" * 64
# The environment's public default domain, as pinned in the frontend, gateway and redirect planner.
DOMAIN = "livelystone-efc4330f.eastus.azurecontainerapps.io"
ORIGIN = f"https://{lc.APP_NAME}.{DOMAIN}"
FQDN = f"{lc.APP_NAME}.{DOMAIN}"
DEL_WRITER = "synthetic-deletion-writer"
APPROVAL_SHA = "1" * 64
APPROVAL = {
    "schema": "v43-studio-owner-gateway-approval/2", "tenantId": TENANT, "subscriptionId": SUB,
    "location": "eastus", "resourceGroup": "rg-textvideo-r4-window", "appResourceId": APP_ID,
    "managedEnvironmentId": ENV_ID, "pullIdentityId": PULL_ID, "registryServer": ACR,
    "repository": "v43/studio-owner-gateway", "imageDigest": DIGEST, "ownerEntraObjectId": OWNER,
    "ownerProjectId": PROJECT, "ownerIngressIp": IP, "runId": RUN, "windowEndUtc": END,
    "deploymentName": "vr43-gw-" + RUN, "templateSha256": TEMPLATE_SHA,
    "environmentDefaultDomain": DOMAIN,
    "approvedBy": "synthetic approver", "sources": "synthetic fixture values",
}
PARAMS = lc.check_approval(APPROVAL)
ACCOUNT = {"id": SUB, "tenantId": TENANT, "state": "Enabled", "name": "synthetic"}
API_ROW = {"id": RG + "Microsoft.App/containerApps/ca-textvideo-api-priv", "name": "ca-textvideo-api-priv"}
LIST = [API_ROW]
NOT_FOUND = "ERROR: (ResourceNotFound) The Resource ... was not found."


def app(**over):
    """Full app payload as the template declares it (what-if 'after' or show)."""
    base = {
        "id": APP_ID, "name": lc.APP_NAME, "type": "Microsoft.App/containerApps", "location": "eastus",
        "tags": {"release": "v4.3", "purpose": lc.PURPOSE, "gatewayRun": RUN, "windowEndUtc": END},
        "identity": {"type": "UserAssigned", "userAssignedIdentities": {PULL_ID: {}}},
        "properties": {
            "environmentId": ENV_ID, "workloadProfileName": "Consumption",
            "configuration": {
                "activeRevisionsMode": "Single", "secrets": [],
                "identitySettings": [{"identity": PULL_ID, "lifecycle": "None"}],
                "registries": [{"server": ACR, "identity": PULL_ID}],
                "ingress": {"external": True, "allowInsecure": False, "targetPort": 8080, "transport": "http",
                            "ipSecurityRestrictions": [{"name": "owner-only", "action": "Allow",
                                                        "ipAddressRange": IP + "/32"}]}},
            "template": {"containers": [{"name": "studio-owner-gateway", "image": IMAGE, "env": [
                {"name": "STUDIO_OWNER_ENTRA_OBJECT_ID", "value": OWNER},
                {"name": "STUDIO_OWNER_PROJECT_ID", "value": PROJECT},
                {"name": "STUDIO_ENTRY_EXPIRES_UTC", "value": END}]}],
                "scale": {"minReplicas": 0, "maxReplicas": 1}}}}
    base.update(over)
    return base


def show(**over):
    # az may spell the location "East US" and repeat the environment as managedEnvironmentId.
    out = app(location="East US", systemData={"createdAt": "2026-12-08T01:03:07.1234567+00:00"})
    out["properties"]["managedEnvironmentId"] = ENV_ID
    out["properties"]["configuration"]["ingress"]["fqdn"] = FQDN   # computed by Azure; only on read-backs
    out.update(over)
    return out


def whatif(*extra, after=None, rid=APP_ID):
    return {"status": "Succeeded", "changes": [
        {"changeType": "Create", "resourceId": rid, "after": app() if after is None else after}, *extra]}


def deployment(params=None, outputs=None, **over):
    values = PARAMS["parameters"] if params is None else params
    props = {"provisioningState": "Succeeded", "mode": "Incremental", "outputResources": [{"id": APP_ID}],
             "timestamp": "2026-12-08T01:04:00.5Z", "duration": "PT1M30.2S",
             "parameters": {k: {"type": "String", **v} for k, v in values.items()},
             "outputs": outputs or {"appInPlan": {"type": "Bool", "value": True},
                                    "appResourceId": {"type": "String", "value": APP_ID},
                                    "studioOrigin": {"type": "String", "value": ORIGIN}}}
    props.update(over)
    name = APPROVAL["deploymentName"]
    return {"id": RG + f"Microsoft.Resources/deployments/{name}", "name": name, "properties": props}


def operations(kind="Create", state="Succeeded", count=1, code="Created"):
    ops = [{"properties": {"targetResource": {"id": APP_ID}, "provisioningOperation": kind,
                           "provisioningState": state, "statusCode": code}} for _ in range(count)]
    return ops + [{"properties": {"provisioningOperation": "EvaluateDeploymentOutput"}}]


def preflight(approval=APPROVAL, template=TEMPLATE_SHA, params=PARAMS, account=ACCOUNT, listing=LIST,
              error=NOT_FOUND, plan=None):
    return lc.preflight(approval, APPROVAL_SHA, template, params, account, listing, error,
                        whatif() if plan is None else plan, NOW)


def verify(record, template=TEMPLATE_SHA, params=PARAMS, account=ACCOUNT, dep=None, ops=None, shown=None,
           accepted_ok=None):
    return lc.verify_created(APPROVAL, APPROVAL_SHA, record, template, params, account,
                             deployment() if dep is None else dep, operations() if ops is None else ops,
                             show() if shown is None else shown, accepted_ok=accepted_ok)


def predelete_(approval_sha, record, receipt, account, shown, writer=DEL_WRITER):
    return lc.predelete(APPROVAL, approval_sha, record, receipt, account, shown, writer, NOW)


def postdelete_(record, listing, error, writer=DEL_WRITER, check=None):
    if check is None:
        check = predelete_(APPROVAL_SHA, record, verify(record), ACCOUNT, show())
    return lc.postdelete(APPROVAL, APPROVAL_SHA, record, check, listing, error, writer)


def mutate(obj, path, value):
    out = copy.deepcopy(obj)
    node = out
    *head, last = path
    for key in head:
        node = node[key]
    if value is DROP:
        del node[last]
    else:
        node[last] = value
    return out


DROP = object()
C = ("properties", "configuration")
T = ("properties", "template", "containers", 0)


def test_lifecycle_happy_path():
    record = preflight()
    assert record["resourceId"] == APP_ID and record["subscriptionId"] == SUB and record["tenantId"] == TENANT
    assert record["approvalSha256"] == APPROVAL_SHA and record["deploymentName"] == APPROVAL["deploymentName"]
    assert record["recordedAtUtc"] == "2026-12-08T01:00:00Z" and record["closer"].startswith("Scott (owner)")
    receipt = verify(record)
    assert receipt["createdAt"] == "2026-12-08T01:03:07.1234567+00:00" and "cannot reverse" in receipt["note"]
    assert predelete_(APPROVAL_SHA, record, receipt, ACCOUNT, show())["owned"] is True
    assert postdelete_(record, LIST, NOT_FOUND)["deleted"] is True


def test_check_approval_prints_exactly_the_template_parameters():
    names = re.findall(r"^param (\w+) ", (ROOT / "infra" / "v43-studio-owner-gateway.bicep").read_text(), re.M)
    assert sorted(PARAMS["parameters"]) == sorted(n for n in names if n != "location")
    assert PARAMS["parameters"]["gatewayImage"] == {"value": IMAGE}
    assert PARAMS["parameters"]["pullIdentityName"] == {"value": "id-synthetic-acrpull"}


@pytest.mark.parametrize("key,value,reason", [
    ("subscriptionId", "not-a-uuid", "subscriptionId"),
    ("tenantId", "00000000-0000-0000-0000-000000000000", "tenantId"),
    ("ownerEntraObjectId", OWNER.upper(), "ownerEntraObjectId"),
    ("ownerProjectId", "00000000-0000-0000-0000-000000000000", "ownerProjectId"),
    ("location", "westus", "location"),
    ("resourceGroup", "rg-other", "resource group"),
    ("appResourceId", APP_ID.replace(SUB, OTHER_SUB), "appResourceId"),
    ("appResourceId", APP_ID.replace("rg-textvideo-r4-window", "rg-other"), "appResourceId"),
    ("appResourceId", APP_ID.replace(lc.APP_NAME, "ca-other"), "appResourceId"),
    ("managedEnvironmentId", ENV_ID.replace(SUB, OTHER_SUB), "managedEnvironmentId"),
    ("managedEnvironmentId", ENV_ID.replace("cae-textvideo-priv", "cae-other"), "managedEnvironmentId"),
    ("pullIdentityId", PULL_ID.replace(SUB, OTHER_SUB), "pullIdentityId"),
    ("pullIdentityId", "id-synthetic-acrpull", "pullIdentityId"),
    ("registryServer", "https://synthacr.azurecr.io", "registryServer"),
    ("repository", "v43/other", "repository"),
    ("imageDigest", "sha256:" + "A" * 64, "imageDigest"),
    ("imageDigest", "latest", "imageDigest"),
    ("ownerIngressIp", "198.51.100.023", "ownerIngressIp"),
    ("ownerIngressIp", "198.51.100.0/24", "ownerIngressIp"),
    ("ownerIngressIp", "2001:db8::1", "ownerIngressIp"),
    ("ownerIngressIp", "0.0.0.0", "ownerIngressIp"),
    ("runId", "XYZ", "runId"),
    ("windowEndUtc", "2026-12-08T05:00:00", "windowEndUtc"),
    ("deploymentName", "", "deploymentName"),
    ("deploymentName", None, "deploymentName"),
    ("templateSha256", None, "templateSha256"),
    ("approvedBy", " ", "approvedBy"),
    ("sources", None, "sources"),
    ("schema", "v43-studio-owner-gateway-approval/0", "not an approval"),
])
def test_approval_record_is_strict(key, value, reason):
    with pytest.raises(lc.Stop, match=reason):
        lc.check_approval({**APPROVAL, key: value})


@pytest.mark.parametrize("kwargs,reason", [
    # Account context captured independently of the preview.
    ({"account": {**ACCOUNT, "id": OTHER_SUB}}, "tenant and subscription"),
    ({"account": {**ACCOUNT, "tenantId": "66666666-6666-4666-8666-666666666666"}}, "tenant and subscription"),
    ({"account": {**ACCOUNT, "state": "Disabled"}}, "not enabled"),
    ({"account": []}, "malformed"),
    # Template and parameters must be the approved ones.
    ({"template": "b" * 64}, "approved template"),
    ({"params": mutate(PARAMS, ("parameters", "ownerIngressIp", "value"), "203.0.113.9")}, "differs from the approval"),
    ({"params": mutate(PARAMS, ("parameters", "ownerProjectId", "value"),
                       "33333333-3333-4333-8333-333333333333")}, "differs from the approval"),
    ({"params": mutate(PARAMS, ("parameters", "location"), {"value": "westus"})}, "differs from the approval"),
    ({"params": mutate(PARAMS, ("parameters", "pullIdentityName"), DROP)}, "differs from the approval"),
    ({"params": mutate(PARAMS, ("parameters", "gatewayImage"), {"reference": {"keyVault": {}}})}, "plain value"),
    # Wrong subscription or resource ID in the preview: the approval decides, not what the preview returned.
    ({"plan": whatif(rid=APP_ID.replace(SUB, OTHER_SUB),
                     after=app(id=APP_ID.replace(SUB, OTHER_SUB)))}, "not the approved target"),
    ({"plan": whatif(rid=APP_ID.replace("rg-textvideo-r4-window", "rg-other"))}, "not the approved target"),
    ({"plan": whatif(after=app(id=APP_ID.replace(SUB, OTHER_SUB)))}, "resource ID or name"),
    # Existing target or a non-Create preview.
    ({"listing": LIST + [{"id": APP_ID, "name": lc.APP_NAME}]}, "already exists"),
    ({"listing": LIST + [{"id": RG + "Microsoft.App/containerApps/x", "name": lc.APP_NAME.upper()}]},
     "already exists"),
    ({"error": "ERROR: (AuthorizationFailed) ..."}, "ResourceNotFound"),
    ({"error": ""}, "ResourceNotFound"),
    ({"listing": []}, "empty or not from"),
    ({"listing": [{"id": API_ROW["id"].replace(SUB, OTHER_SUB), "name": "x"}]}, "empty or not from"),
    ({"plan": {"status": "Succeeded", "changes": [{"changeType": "Modify", "resourceId": APP_ID}]}}, "Modify"),
    ({"plan": {"status": "Succeeded", "changes": [{"changeType": "Deploy", "resourceId": APP_ID}]}}, "Deploy"),
    ({"plan": whatif({"changeType": "Delete", "resourceId": "/y"})}, "Delete"),
    ({"plan": whatif({"changeType": "Unsupported", "resourceId": "/y"})}, "Unsupported"),
    ({"plan": whatif({"changeType": "Create", "resourceId": "/z"})}, "exactly one Create"),
    ({"plan": {"status": "Succeeded", "changes": [{"changeType": "NoChange", "resourceId": APP_ID}]}},
     "exactly one Create"),
    ({"plan": {"status": "Failed", "changes": []}}, "not succeeded"),
    ({"plan": []}, "malformed"),
    ({"plan": whatif(after=[])}, "malformed"),
    ({"plan": whatif(after={})}, "resource ID or name"),
    # Window end relative to the machine clock.
    ({"approval": {**APPROVAL, "windowEndUtc": "2026-12-08T01:05:00Z"}}, "from now"),
    ({"approval": {**APPROVAL, "windowEndUtc": "2026-12-08T09:00:01Z"}}, "from now"),
])
def test_preflight_stops(kwargs, reason):
    if "approval" in kwargs and "params" not in kwargs:
        kwargs["params"] = lc.check_approval(kwargs["approval"])
    with pytest.raises(lc.Stop, match=reason):
        preflight(**kwargs)


# Drift in any essential field of the app, whether in the preview or in the created app.
DRIFT = [
    (T + ("env", 0, "value"), "33333333-3333-4333-8333-333333333333", "owner or project"),
    (T + ("env", 1, "value"), "33333333-3333-4333-8333-333333333333", "owner or project"),
    (T + ("env", 2, "value"), "2026-12-08T06:00:00Z", "window-end"),
    (T + ("env",), [{"name": "STUDIO_OWNER_ENTRA_OBJECT_ID", "value": OWNER},
                    {"name": "STUDIO_OWNER_PROJECT_ID", "value": PROJECT}], "exactly owner, project"),
    (T + ("env", 3), None, None),   # placeholder replaced below
    (T + ("image",), IMAGE.replace("a" * 64, "b" * 64), "image"),
    (T + ("image",), IMAGE.replace(ACR, "other.azurecr.io"), "image"),
    (("properties", "template", "containers"), [], "containers"),
    (("properties", "template", "scale", "maxReplicas"), 2, "scale"),
    (C + ("ingress", "ipSecurityRestrictions", 0, "ipAddressRange"), "203.0.113.9/32", "owner /32"),
    (C + ("ingress", "ipSecurityRestrictions", 0, "ipAddressRange"), IP + "/24", "owner /32"),
    (C + ("ingress", "ipSecurityRestrictions", 0, "action"), "Deny", "owner /32"),
    (C + ("ingress", "ipSecurityRestrictions"), [], "allow rules"),
    (C + ("ingress", "ipSecurityRestrictions"),
     [{"action": "Allow", "ipAddressRange": IP + "/32"}, {"action": "Allow", "ipAddressRange": "0.0.0.0/0"}],
     "allow rules"),
    (C + ("ingress", "allowInsecure"), True, "HTTPS-only"),
    (C + ("ingress", "external"), False, "HTTPS-only"),
    (C + ("ingress", "corsPolicy"), {"allowedOrigins": ["*"]}, "HTTPS-only"),
    (("properties", "environmentId"), ENV_ID.replace("cae-textvideo-priv", "cae-other"), "environment"),
    (("identity", "userAssignedIdentities"), {PULL_ID.replace("acrpull", "other"): {}}, "pull identity"),
    (("identity", "userAssignedIdentities"), {PULL_ID: {}, PULL_ID + "2": {}}, "pull identity"),
    (("identity", "type"), "SystemAssigned,UserAssigned", "pull identity"),
    (C + ("identitySettings", 0, "lifecycle"), "Main", "lifecycle"),
    (C + ("identitySettings", 0, "lifecycle"), DROP, "lifecycle"),
    (C + ("identitySettings", 0, "identity"), PULL_ID.replace("acrpull", "other"), "lifecycle"),
    (C + ("registries", 0, "identity"), PULL_ID.replace("acrpull", "other"), "registry"),
    (C + ("registries", 0, "server"), "other.azurecr.io", "registry"),
    (C + ("secrets",), [{"name": "s", "value": "x"}], "secrets"),
    (("tags", "windowEndUtc"), "2026-12-08T06:00:00Z", "tags"),
    (("tags", "gatewayRun"), "ffffffffffff", "tags"),
    (("tags",), {}, "tags"),
    (("location",), "westus", "location"),
    (("type",), "Microsoft.App/jobs", "Container App"),
    (("properties",), [], "malformed"),
    (("properties", "template", "initContainers"), [{"name": "i", "image": "other.example/x"}], "init containers"),
    (("properties", "template", "volumes"), [{"name": "v", "storageType": "AzureFile"}], "volumes"),
    (C + ("ingress", "additionalPortMappings"), [{"external": True, "targetPort": 22}], "extra ports"),
    (C + ("ingress", "exposedPort"), 22, "extra ports"),
    # Revision mode: exactly "Single"; any other value, spelling or absence stops.
    (C + ("activeRevisionsMode",), "Multiple", "activeRevisionsMode"),
    (C + ("activeRevisionsMode",), "Labels", "activeRevisionsMode"),
    (C + ("activeRevisionsMode",), "single", "activeRevisionsMode"),
    (C + ("activeRevisionsMode",), DROP, "activeRevisionsMode"),
    # Startup overrides, each on its own: only absent, null or [] count as "none".
    (T + ("command",), ["/bin/sh", "-c", "x"], "command"),
    (T + ("command",), "/bin/sh", "command"),
    (T + ("command",), [""], "command"),
    (T + ("args",), ["--reload"], "args"),
    (T + ("args",), "--reload", "args"),
    (T + ("args",), "", "args"),
    # An ingress host, wherever it appears, must be the approved origin's host.
    (C + ("ingress", "fqdn"), "ca-textvideo-studio-owner-v43.other.eastus.azurecontainerapps.io", "ingress host"),
    (C + ("ingress", "fqdn"), FQDN.upper(), "ingress host"),
]
DRIFT[4] = (T + ("env",), app()["properties"]["template"]["containers"][0]["env"] +
            [{"name": "ALLOW_WRITE", "value": "1"}], "exactly owner, project")


@pytest.mark.parametrize("path,value,reason", DRIFT)
def test_payload_drift_stops_preview_apply_and_delete(path, value, reason):
    with pytest.raises(lc.Stop, match=reason):
        preflight(plan=whatif(after=mutate(app(), path, value)))
    record = preflight()
    with pytest.raises(lc.Stop, match=reason):
        verify(record, shown=mutate(show(), path, value))
    receipt = verify(record)
    with pytest.raises(lc.Stop, match=reason):
        predelete_(APPROVAL_SHA, record, receipt, ACCOUNT, mutate(show(), path, value))


@pytest.mark.parametrize("kwargs,reason", [
    # An app created after preflight but before this deployment started, then overwritten by it.
    ({"shown": show(systemData={"createdAt": "2026-12-08T01:01:00Z"})}, "not created by this"),
    ({"ops": operations(kind="Read")}, "exactly one successful Create"),
    ({"ops": operations(count=2)}, "exactly one successful Create"),
    ({"ops": operations(state="Failed")}, "exactly one successful Create"),
    # A PUT that updated an app someone else created inside the deployment run: ARM still says "Create".
    ({"ops": operations(code="OK")}, "exactly one successful Create"),
    ({"ops": operations(code=None)}, "exactly one successful Create"),
    ({"ops": []}, "exactly one successful Create"),
    ({"shown": show(systemData={})}, "creation time"),
    ({"dep": deployment(provisioningState="Failed")}, "did not succeed"),
    ({"dep": deployment(duration="1 minute")}, "duration"),
    ({"dep": deployment(duration="PT99999999999999H")}, "implausibly long"),
    # The deployment that actually ran: Incremental, touching only the approved app.
    ({"dep": deployment(mode="Complete")}, "not Incremental"),
    ({"dep": deployment(mode=None)}, "not Incremental"),
    ({"dep": deployment(outputResources=[{"id": APP_ID}, {"id": RG + "Microsoft.Authorization/roleAssignments/x"}])},
     "other than exactly"),
    ({"dep": deployment(outputResources=[])}, "other than exactly"),
    ({"dep": deployment(outputResources=None)}, "other than exactly"),
    ({"ops": operations() + [{"properties": {"targetResource": {"id": RG + "Microsoft.Authorization/roleAssignments/x"},
                                             "provisioningOperation": "Create", "provisioningState": "Succeeded",
                                             "statusCode": "Created"}}]}, "other than the approved app"),
    ({"ops": operations() + [{"properties": {"targetResource": {"id": API_ROW["id"]},
                                             "provisioningOperation": "Delete"}}]}, "other than the approved app"),
    ({"ops": operations() + [{"properties": {"targetResource": "x"}}]}, "other than the approved app"),
    # Mismatched post-apply evidence: deployment identity, parameters and outputs.
    ({"dep": {**deployment(), "name": "vr43-gw-other"}}, "approved deployment"),
    ({"dep": {**deployment(), "id": deployment()["id"].replace(SUB, OTHER_SUB)}}, "approved deployment"),
    ({"dep": {k: v for k, v in deployment().items() if k != "id"}}, "approved deployment"),
    ({"dep": deployment(params=mutate(PARAMS["parameters"], ("ownerIngressIp", "value"), "203.0.113.9"))},
     "parameters differ"),
    ({"dep": deployment(params=mutate(PARAMS["parameters"], ("gatewayImage", "value"),
                                      IMAGE.replace("a" * 64, "b" * 64)))}, "parameters differ"),
    ({"dep": deployment(params={**PARAMS["parameters"], "extra": {"value": "x"}})}, "parameters differ"),
    ({"dep": deployment(params={**PARAMS["parameters"], "location": {"value": "westus"}})}, "parameters differ"),
    ({"dep": deployment(outputs={"appInPlan": {"value": False}, "appResourceId": {"value": ""}})}, "outputs"),
    ({"dep": deployment(outputs={"appInPlan": {"value": True},
                                 "appResourceId": {"value": APP_ID.replace(SUB, OTHER_SUB)}})}, "outputs"),
    ({"account": {**ACCOUNT, "id": OTHER_SUB}}, "tenant and subscription"),
    # The files used for the apply must be the preflight ones.
    ({"template": "b" * 64}, "changed since preflight"),
    ({"params": mutate(PARAMS, ("parameters", "ownerIngressIp", "value"), "203.0.113.9")}, "changed since preflight"),
])
def test_verify_created_needs_the_approved_deployment_to_have_created_the_app(kwargs, reason):
    record = preflight()
    with pytest.raises(lc.Stop, match=reason):
        verify(record, **kwargs)


def _environment_operation(kind="Read", state="Succeeded", code="OK", environment=ENV_ID):
    return {"properties": {"targetResource": {"id": environment}, "provisioningOperation": kind,
                           "provisioningState": state, "statusCode": code}}


def test_scoped_environment_read_can_be_observed_without_allowing_any_other_operation():
    record = preflight()
    receipt = verify(record, ops=[_environment_operation(), *operations()])
    assert receipt["creationEvidence"] == "arm-created-201"
    assert receipt["approvedEnvironmentReads"] == 1
    for operation in (_environment_operation("Create"), _environment_operation(state="Failed"),
                      _environment_operation(code="Created"), _environment_operation(environment=APP_ID + "/other"),
                      {"properties": {"provisioningOperation": "Delete", "provisioningState": "Succeeded"}}):
        with pytest.raises(lc.Stop, match="other than the approved app"):
            verify(record, ops=operations() + [operation])
    with pytest.raises(lc.Stop, match="more than one approved environment read"):
        verify(record, ops=operations() + [_environment_operation(), _environment_operation()])


def test_ambiguous_create_ok_can_only_be_accepted_with_a_bound_separate_owner_decision():
    record = preflight()
    dep, ops, shown = deployment(), [_environment_operation(), *operations(code="OK")], show()
    binding = lc._acceptance_binding(APPROVAL_SHA, record, dep, ops, shown)
    with pytest.raises(lc.Stop, match="200 is ambiguous"):
        verify(record, dep=dep, ops=ops, shown=shown)
    accepted = {**binding, "soleWriter": WRITER, "continuousExclusivity": True, "ownerDecisionRef": "synthetic-record"}
    receipt = verify(record, dep=dep, ops=ops, shown=shown, accepted_ok=accepted)
    assert receipt["creationEvidence"] == "owner-accepted-200"
    assert receipt["armStatusCode"] == "OK" and receipt["acceptedOkCanonicalSha256"] == lc._digest(accepted)
    for key in binding:
        with pytest.raises(lc.Stop, match="exact 200 captures"):
            verify(record, dep=dep, ops=ops, shown=shown, accepted_ok={**accepted, key: "different"})
    with pytest.raises(lc.Stop, match="decision reference"):
        verify(record, dep=dep, ops=ops, shown=shown, accepted_ok={**accepted, "ownerDecisionRef": " "})
    with pytest.raises(lc.Stop, match="continuous"):
        verify(record, dep=dep, ops=ops, shown=shown, accepted_ok={**accepted, "continuousExclusivity": False})
    with pytest.raises(lc.Stop, match="sole writer"):
        verify(record, dep=dep, ops=ops, shown=shown, accepted_ok={**accepted, "soleWriter": ""})
    with pytest.raises(lc.Stop, match="restricted to the observed"):
        verify(record, dep=dep, shown=shown, accepted_ok=accepted)
    changed = show(systemData={"createdAt": "2026-12-08T01:02:28Z"})
    accepted_early = {**accepted, "showSha256": lc._digest(changed)}
    with pytest.raises(lc.Stop, match="strictly within"):
        verify(record, dep=dep, ops=ops, shown=changed, accepted_ok=accepted_early)


@pytest.mark.parametrize("dep,shown", [
    (deployment(), show(systemData={"createdAt": "2026-12-08T01:03:07"})),                     # no zone = UTC
    (deployment(params={**PARAMS["parameters"], "location": {"value": "eastus"}}), show()),   # defaulted location
    (deployment(), show(location="eastus", id=APP_ID.lower())),                                # ID case differs
])
def test_verify_created_accepts_equivalent_spellings(dep, shown):
    assert verify(preflight(), dep=dep, shown=shown)["runId"] == RUN


def test_records_and_receipts_are_bound_and_delete_checks_are_strict():
    record = preflight()
    receipt = verify(record)
    with pytest.raises(lc.Stop, match="altered"):
        predelete_(APPROVAL_SHA, {**record, "runId": "ffffffffffff"}, receipt, ACCOUNT, show())
    with pytest.raises(lc.Stop, match="different approval"):
        predelete_("2" * 64, record, receipt, ACCOUNT, show())
    with pytest.raises(lc.Stop, match="different approval"):
        lc.verify_created(APPROVAL, "2" * 64, record, TEMPLATE_SHA, PARAMS, ACCOUNT, deployment(), operations(),
                          show())
    other = {**APPROVAL, "runId": "ba9876543210", "deploymentName": "vr43-gw-ba9876543210"}
    other_record = lc.preflight(other, APPROVAL_SHA, TEMPLATE_SHA, lc.check_approval(other), ACCOUNT, LIST,
                                NOT_FOUND, whatif(after=app(tags={**app()["tags"], "gatewayRun": "ba9876543210"})),
                                NOW)
    with pytest.raises(lc.Stop, match="not this run"):
        predelete_(APPROVAL_SHA, other_record, receipt, ACCOUNT, show())
    with pytest.raises(lc.Stop, match="not this run"):
        predelete_(APPROVAL_SHA, record, {**receipt, "createdAt": "2026-12-08T02:00:00Z"}, ACCOUNT,
                     show())
    with pytest.raises(lc.Stop, match="replaced"):
        predelete_(APPROVAL_SHA, record, receipt, ACCOUNT,
                     show(systemData={"createdAt": "2026-12-08T02:30:00Z"}))
    with pytest.raises(lc.Stop, match="before this run"):
        predelete_(APPROVAL_SHA, record, receipt, ACCOUNT,
                     show(systemData={"createdAt": "2026-12-07T23:00:00Z"}))
    with pytest.raises(lc.Stop, match="tenant and subscription"):
        predelete_(APPROVAL_SHA, record, receipt, {**ACCOUNT, "id": OTHER_SUB}, show())
    with pytest.raises(lc.Stop, match="still listed"):
        postdelete_(record, LIST + [{"id": APP_ID.upper(), "name": "renamed"}],
                      NOT_FOUND)
    for error in ("ERROR: AuthorizationFailed", None):
        with pytest.raises(lc.Stop, match="ResourceNotFound"):
            postdelete_(record, LIST, error)
    for listing in ([], [{"id": API_ROW["id"].replace(SUB, OTHER_SUB), "name": "x"}]):
        with pytest.raises(lc.Stop, match="empty or not from"):
            postdelete_(record, listing, NOT_FOUND)


def test_lifecycle_cli_anchors_every_input_and_never_crashes(tmp_path, capsys):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    stamp = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    template = tmp_path / "template.json"
    template.write_text('{"synthetic": "compiled template"}')
    approval = {**APPROVAL, "windowEndUtc": stamp(now + timedelta(hours=4)),
                "templateSha256": lc._file_sha256(str(template))}
    files = {}

    def write(name, value, raw=False):
        files[name] = tmp_path / name
        files[name].write_text(value if raw else json.dumps(value))
        return str(files[name])
    a = write("approval.json", approval)
    a_sha = lc._file_sha256(a)
    assert lc.main(["check-approval", a, a_sha]) == 0
    p = write("params.json", capsys.readouterr().out, raw=True)
    end = approval["windowEndUtc"]
    payload = app(tags={**app()["tags"], "windowEndUtc": end})
    payload["properties"]["template"]["containers"][0]["env"][2]["value"] = end
    acct, lst, err = write("account.json", ACCOUNT), write("list.json", LIST), write("err.txt", NOT_FOUND, raw=True)
    wi = write("whatif.json", whatif(after=payload))
    assert lc.main(["preflight", a, a_sha, str(template), p, acct, lst, err, wi]) == 0
    rec = write("record.json", json.loads(capsys.readouterr().out))
    r_sha = lc._file_sha256(rec)
    shown = {**copy.deepcopy(payload), "systemData": {"createdAt": stamp(now + timedelta(seconds=30))}}
    shown["properties"]["configuration"]["ingress"]["fqdn"] = FQDN
    params = {k: v for k, v in lc.approved_parameters(approval).items()}
    dep = deployment(params={k: {"value": v} for k, v in params.items()},
                     timestamp=stamp(now + timedelta(minutes=1)), duration="PT1M")
    d, o, s = write("dep.json", dep), write("ops.json", operations()), write("show.json", shown)
    assert lc.main(["verify-created", a, a_sha, rec, r_sha, str(template), p, acct, d, o, s]) == 0
    rcp = write("receipt.json", json.loads(capsys.readouterr().out))
    ok_ops = [_environment_operation(), *operations(code="OK")]
    ok_ops_path = write("ok-ops.json", ok_ops)
    ok_inputs = [a, a_sha, rec, r_sha, str(template), p, acct, d, ok_ops_path, s]
    assert lc.main(["verify-created", *ok_inputs]) == 2
    assert "200 is ambiguous" in capsys.readouterr().err
    binding = lc._acceptance_binding(a_sha, json.loads(Path(rec).read_text()), dep, ok_ops, shown)
    decision = write("accepted-ok.json", {**binding, "soleWriter": WRITER, "continuousExclusivity": True,
                                         "ownerDecisionRef": "synthetic approval"})
    decision_sha = lc._file_sha256(decision)
    assert lc.main(["verify-created-accepted-ok", *ok_inputs, decision, "0" * 64]) == 2
    assert "owner acceptance does not match its recorded SHA-256" in capsys.readouterr().err
    assert lc.main(["verify-created-accepted-ok", *ok_inputs, decision, decision_sha]) == 0
    assert json.loads(capsys.readouterr().out)["creationEvidence"] == "owner-accepted-200"
    plan = write("addplan.json", rp.plan_add(BASE, WRITER))
    assert lc.main(["check-origin", a, a_sha, rec, r_sha, rcp, lc._file_sha256(rcp), plan, lc._file_sha256(plan),
                    acct, s]) == 0
    assert '"originAgrees": true' in capsys.readouterr().out
    assert lc.main(["check-origin", a, a_sha, rec, r_sha, rcp, lc._file_sha256(rcp), plan, "0" * 64, acct, s]) == 2
    capsys.readouterr()
    assert lc.main(["predelete", a, a_sha, rec, r_sha, rcp, lc._file_sha256(rcp), acct, s, DEL_WRITER]) == 0
    chk = write("check.json", json.loads(capsys.readouterr().out))
    c_sha = lc._file_sha256(chk)
    assert lc.main(["postdelete", a, a_sha, rec, r_sha, chk, c_sha, lst, err, DEL_WRITER]) == 0
    assert lc.main(["postdelete", a, a_sha, rec, r_sha, chk, c_sha, lst, err, "someone-else"]) == 2
    assert lc.main(["postdelete", a, a_sha, rec, r_sha, chk, "0" * 64, lst, err, DEL_WRITER]) == 2
    assert lc.main(["predelete", a, a_sha, rec, r_sha, rcp, lc._file_sha256(rcp), acct, s, ""]) == 2
    capsys.readouterr()
    # Every anchor is enforced: approval, record and receipt.
    assert lc.main(["preflight", a, "0" * 64, str(template), p, acct, lst, err, wi]) == 2
    assert "approval record does not match its recorded SHA-256" in capsys.readouterr().err
    assert lc.main(["verify-created", a, a_sha, rec, "0" * 64, str(template), p, acct, d, o, s]) == 2
    assert lc.main(["predelete", a, a_sha, rec, r_sha, rcp, "0" * 64, acct, s, DEL_WRITER]) == 2
    # A local template file swapped after preflight is caught (ARM's own read-back is checked separately).
    template.write_text('{"synthetic": "a different template"}')
    assert lc.main(["verify-created", a, a_sha, rec, r_sha, str(template), p, acct, d, o, s]) == 2
    assert "changed since preflight" in capsys.readouterr().err
    template.write_text('{"synthetic": "compiled template"}')
    huge = write("huge.json", {**dep, "properties": {**dep["properties"], "duration": "PT99999999999999H"}})
    assert lc.main(["verify-created", a, a_sha, rec, r_sha, str(template), p, acct, huge, o, s]) == 2
    assert "implausibly long" in capsys.readouterr().err
    bad = write("bad.json", [1, 2])
    assert lc.main(["preflight", a, a_sha, bad, bad, bad, bad, bad, bad]) == 2
    assert lc.main(["preflight", "a", "b", "c"]) == 2
    assert lc.main(["preflight", a, a_sha, str(template), p, acct, lst, err, wi, "--now", "2020-01-01T00:00:00Z"]) == 2


# ---------------------------------------------------------------- origin, revision mode, startup (finding 1)

def test_origin_pins_agree():
    from studio_owner_gateway import pins
    assert lc.PINNED_ORIGIN == ORIGIN == rp.NEW_REDIRECT   # retired 4.3 tooling stays self-consistent
    assert pins.STUDIO_ORIGIN == _v44_studio_origin() != ORIGIN
    assert pins.UPSTREAM_HOST == "ca-textvideo-api-v44-pilot.internal." + DOMAIN


@pytest.mark.parametrize("value", [None, "", DOMAIN.upper(), "other-env.eastus.azurecontainerapps.io",
                                   "https://" + DOMAIN, DOMAIN + "/"])
def test_origin_comes_from_the_approval_and_must_equal_the_pin(value):
    with pytest.raises(lc.Stop, match="environmentDefaultDomain|pinned"):
        lc.check_approval({**APPROVAL, "environmentDefaultDomain": value})


@pytest.mark.parametrize("command,args", [(None, None), ([], []), ("absent", "absent")])
def test_no_startup_override_exact_valid_representations(command, args):
    container = app()["properties"]["template"]["containers"][0]
    for key, value in (("command", command), ("args", args)):
        if value != "absent":
            container[key] = value
    after = mutate(app(), T, container)
    shown = mutate(show(), T, container)
    record = preflight(plan=whatif(after=after))
    assert verify(record, shown=shown)["studioOrigin"] == ORIGIN


@pytest.mark.parametrize("outputs,reason", [
    ({"appInPlan": {"value": True}, "appResourceId": {"value": APP_ID}}, "studioOrigin"),
    ({"appInPlan": {"value": True}, "appResourceId": {"value": APP_ID}, "studioOrigin": {"value": ""}}, "studioOrigin"),
    ({"appInPlan": {"value": True}, "appResourceId": {"value": APP_ID},
      "studioOrigin": {"value": ORIGIN.replace("https:", "http:")}}, "studioOrigin"),
    ({"appInPlan": {"value": True}, "appResourceId": {"value": APP_ID},
      "studioOrigin": {"value": ORIGIN + "/"}}, "studioOrigin"),
    ({"appInPlan": {"value": True}, "appResourceId": {"value": APP_ID},
      "studioOrigin": {"value": ORIGIN.replace("livelystone", "otherstone")}}, "studioOrigin"),
])
def test_verify_created_holds_on_missing_or_different_deployment_origin(outputs, reason):
    with pytest.raises(lc.Stop, match=reason):
        verify(preflight(), dep=deployment(outputs=outputs))


def test_the_read_back_must_carry_the_ingress_host():
    record = preflight()
    no_host = mutate(show(), C + ("ingress", "fqdn"), DROP)
    with pytest.raises(lc.Stop, match="ingress host"):
        verify(record, shown=no_host)
    receipt = verify(record)
    with pytest.raises(lc.Stop, match="ingress host"):
        predelete_(APPROVAL_SHA, record, receipt, ACCOUNT, no_host)


def _origin_inputs():
    record = preflight()
    return record, verify(record), rp.plan_add(BASE, WRITER)


def test_check_origin_exact_valid_case():
    record, receipt, plan = _origin_inputs()
    out = lc.check_origin(APPROVAL, APPROVAL_SHA, record, receipt, plan, SHA, ACCOUNT, show())
    assert out["originAgrees"] is True
    assert out["origin"] == out["deploymentStudioOrigin"] == out["plannedRedirect"] == ORIGIN
    assert out["ingressFqdn"] == FQDN and out["addPlanSha256"] == SHA


def _rehashed(receipt, **over):
    changed = {k: v for k, v in {**receipt, **over}.items() if k != "receiptSha256"}
    return {**changed, "receiptSha256": lc._digest(changed)}


@pytest.mark.parametrize("case,reason", [
    ("receipt-origin-missing", "studioOrigin differs"),
    ("receipt-origin-other", "studioOrigin differs"),
    ("receipt-tampered", "not this run"),
    ("fqdn-missing", "ingress host"),
    ("fqdn-other", "ingress host"),
    ("app-replaced", "replaced"),
    ("revision-multiple", "activeRevisionsMode"),
    ("plan-other-entry", "planned Entra redirect"),
    ("plan-trailing-slash", "planned Entra redirect"),
    ("plan-removal", "planned Entra redirect"),
    ("plan-body-differs", "planned Entra redirect"),
    ("plan-twice", "planned Entra redirect"),
    ("plan-missing", "malformed"),
    ("wrong-account", "tenant and subscription"),
])
def test_check_origin_holds_when_any_view_is_missing_or_differs(case, reason):
    record, receipt, plan = _origin_inputs()
    shown, account = show(), ACCOUNT
    if case == "receipt-origin-missing":
        receipt = _rehashed({k: v for k, v in receipt.items() if k != "studioOrigin"})
    elif case == "receipt-origin-other":
        receipt = _rehashed(receipt, studioOrigin=ORIGIN.replace("livelystone", "otherstone"))
    elif case == "receipt-tampered":
        receipt = {**receipt, "studioOrigin": "https://x.example"}
    elif case == "fqdn-missing":
        shown = mutate(shown, C + ("ingress", "fqdn"), DROP)
    elif case == "fqdn-other":
        shown = mutate(shown, C + ("ingress", "fqdn"), "other.example")
    elif case == "app-replaced":
        shown = show(systemData={"createdAt": "2026-12-08T02:30:00Z"})
    elif case == "revision-multiple":
        shown = mutate(shown, C + ("activeRevisionsMode",), "Multiple")
    elif case == "plan-other-entry":
        plan = {**plan, "added": ["https://other.example"]}
    elif case == "plan-trailing-slash":
        result = plan["current"] + [ORIGIN + "/"]
        plan = {**plan, "added": [ORIGIN + "/"], "result": result, "patchBody": {"spa": {"redirectUris": result}}}
    elif case == "plan-removal":
        plan = rp.plan_remove(plan, SHA, _now(plan["result"]), WRITER)
    elif case == "plan-body-differs":
        plan = {**plan, "patchBody": {"spa": {"redirectUris": [ORIGIN]}}}
    elif case == "plan-twice":
        result = plan["result"] + [ORIGIN]
        plan = {**plan, "result": result, "patchBody": {"spa": {"redirectUris": result}}}
    elif case == "plan-missing":
        plan = None
    elif case == "wrong-account":
        account = {**ACCOUNT, "id": OTHER_SUB}
    with pytest.raises(lc.Stop, match=reason):
        lc.check_origin(APPROVAL, APPROVAL_SHA, record, receipt, plan, SHA, account, shown)


# ---------------------------------------------------------------- one writer through deletion (finding 2)

def test_predelete_names_the_sole_writer_and_says_it_is_not_a_lock():
    record = preflight()
    check = predelete_(APPROVAL_SHA, record, verify(record), ACCOUNT, show())
    assert check["soleWriter"] == DEL_WRITER and check["exclusivityProven"] is False
    assert check["deleteCommand"] == (f"az containerapp delete --subscription {SUB} -g rg-textvideo-r4-window "
                                      f"-n {lc.APP_NAME} --yes")
    assert check["createdAt"] == verify(record)["createdAt"] and check["holdIf"] == lc.DELETE_HOLDS
    assert "Not a lock" in check["exclusivity"]
    for writer in ("", "  ", None):
        with pytest.raises(lc.Stop, match="sole writer"):
            predelete_(APPROVAL_SHA, record, verify(record), ACCOUNT, show(), writer=writer)


def test_postdelete_is_bound_to_the_deletion_check_and_its_writer():
    record = preflight()
    check = predelete_(APPROVAL_SHA, record, verify(record), ACCOUNT, show())
    out = postdelete_(record, LIST, NOT_FOUND, check=check)
    assert out["deleted"] is True and out["provesInstance"] is False and out["soleWriter"] == DEL_WRITER
    with pytest.raises(lc.Stop, match="sole writer named"):
        postdelete_(record, LIST, NOT_FOUND, writer="someone-else", check=check)
    with pytest.raises(lc.Stop, match="sole writer"):
        postdelete_(record, LIST, NOT_FOUND, writer="", check=check)
    with pytest.raises(lc.Stop, match="not this run"):
        postdelete_(record, LIST, NOT_FOUND, check={**check, "soleWriter": "someone-else"})
    other = lc.preflight({**APPROVAL, "runId": "ba9876543210", "deploymentName": "vr43-gw-ba9876543210"},
                         APPROVAL_SHA, TEMPLATE_SHA,
                         lc.check_approval({**APPROVAL, "runId": "ba9876543210",
                                            "deploymentName": "vr43-gw-ba9876543210"}),
                         ACCOUNT, LIST, NOT_FOUND,
                         whatif(after=app(tags={**app()["tags"], "gatewayRun": "ba9876543210"})), NOW)
    with pytest.raises(lc.Stop, match="not this run"):
        lc.postdelete(APPROVAL, APPROVAL_SHA, other, check, LIST, NOT_FOUND, DEL_WRITER)


def test_a_replacement_between_check_and_delete_is_not_caught_by_postdelete():
    """Why the sole-writer rule is needed: delete-by-name removes whatever holds the name at that moment."""
    record = preflight()
    receipt = verify(record)
    check = predelete_(APPROVAL_SHA, record, receipt, ACCOUNT, show())     # our app, checked
    replacement = show(systemData={"createdAt": "2026-12-08T02:30:00Z"})  # someone recreates it by name
    with pytest.raises(lc.Stop, match="replaced"):                         # a fresh predelete would catch it ...
        predelete_(APPROVAL_SHA, record, receipt, ACCOUNT, replacement)
    out = postdelete_(record, LIST, NOT_FOUND, check=check)                 # ... but after the delete, nothing can
    assert out["deleted"] is True and out["provesInstance"] is False
