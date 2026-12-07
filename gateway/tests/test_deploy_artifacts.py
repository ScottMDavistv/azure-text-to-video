"""Offline checks of the redirect preview and the deployment template text."""

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("redirect_preview", ROOT / "scripts" / "v43_studio_redirect_preview.py")
rp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rp)

CODESPACE = "https://synthetic-codespace-5173.app.github.dev"   # fixture; real value is read back
BASE = {"appId": rp.STUDIO_SPA_CLIENT_ID, "signInAudience": "AzureADMyOrg",
        "spa": ["http://localhost:5173", CODESPACE]}


def test_preview_adds_exactly_one_redirect_and_preserves_the_rest():
    out = rp.preview(json.loads(json.dumps(BASE)))
    assert out["proposed"] == ["http://localhost:5173", CODESPACE, rp.NEW_REDIRECT]
    assert out["added"] == [rp.NEW_REDIRECT] and out["removed"] == [] and out["applied"] is False
    assert "rollbackPatchBody" not in out        # never replay an old full list
    plus = [line for line in out["diff"].splitlines() if line.startswith("+") and not line.startswith("+++")]
    minus = [line for line in out["diff"].splitlines() if line.startswith("-") and not line.startswith("---")]
    assert plus == ["+" + rp.NEW_REDIRECT] and minus == []


@pytest.mark.parametrize("change", [
    {"appId": "a5a09b74-aead-455f-9de7-9b844c8a8465"},
    {"signInAudience": "AzureADMultipleOrgs"},
    {"spa": [CODESPACE]},
    {"spa": ["http://localhost:5173", rp.NEW_REDIRECT]},
    {"spa": ["http://localhost:5173", rp.NEW_REDIRECT + "/"]},
    {"spa": ["http://localhost:5173", "http://localhost:5173"]},
    {"spa": None},
])
def test_preview_refuses_unexpected_registrations(change):
    with pytest.raises(rp.PreviewRefused):
        rp.preview({**BASE, **change})


def _now(spa):
    return {**BASE, "spa": spa}


ADDED_LATER = "https://synthetic-added-during-window.example"


def test_removal_reads_the_current_list_and_keeps_entries_added_during_the_window():
    add = rp.preview(BASE)
    now = _now(["http://localhost:5173", CODESPACE, rp.NEW_REDIRECT, ADDED_LATER])
    plan = rp.plan_remove(add, now)
    assert plan["result"] == ["http://localhost:5173", CODESPACE, ADDED_LATER]
    assert plan["addedDuringWindow"] == [ADDED_LATER] and plan["removed"] == [rp.NEW_REDIRECT]
    assert plan["removePatchBody"] == {"spa": {"redirectUris": plan["result"]}}
    minus = [line for line in plan["diff"].splitlines() if line.startswith("-") and not line.startswith("---")]
    plus = [line for line in plan["diff"].splitlines() if line.startswith("+") and not line.startswith("+++")]
    assert minus == ["-" + rp.NEW_REDIRECT] and plus == []
    assert rp.check_unchanged(plan, now)["unchanged"] is True
    after = _now(["http://localhost:5173", CODESPACE, ADDED_LATER])
    assert rp.verify_removed(plan, after, add)["removed"] is True


@pytest.mark.parametrize("spa,reason", [
    (["http://localhost:5173", CODESPACE], "not registered exactly once"),
    (["http://localhost:5173", CODESPACE, rp.NEW_REDIRECT + "/"], "variant"),
    (["http://localhost:5173", CODESPACE, rp.NEW_REDIRECT, rp.NEW_REDIRECT.upper()], "variant"),
    (["http://localhost:5173", rp.NEW_REDIRECT], "pre-window"),
    ([CODESPACE, rp.NEW_REDIRECT], "pre-window"),
    (["http://localhost:5173", CODESPACE, rp.NEW_REDIRECT, rp.NEW_REDIRECT], "duplicates"),
    (["http://localhost:5173", CODESPACE, rp.NEW_REDIRECT, rp.NEW_REDIRECT + ":443"], "variant"),
    (["http://localhost:5173", CODESPACE, rp.NEW_REDIRECT, rp.NEW_REDIRECT + "/cb"], "variant"),
    (["http://localhost:5173", CODESPACE, rp.NEW_REDIRECT, rp.NEW_REDIRECT + "?x=1"], "variant"),
    (["http://localhost:5173", CODESPACE, rp.NEW_REDIRECT, rp.NEW_REDIRECT.replace("https:", "http:")], "variant"),
    (["http://localhost:5173", CODESPACE, rp.NEW_REDIRECT, rp.NEW_REDIRECT + "./"], "variant"),
])
def test_removal_stops_on_ambiguous_drift(spa, reason):
    with pytest.raises(rp.PreviewRefused, match=reason):
        rp.plan_remove(rp.preview(BASE), _now(spa))


def test_removal_refuses_altered_records_and_a_list_that_moved_before_or_after_the_patch():
    add = rp.preview(BASE)
    tampered = {**add, "current": ["http://localhost:5173"]}
    with pytest.raises(rp.PreviewRefused, match="altered"):
        rp.plan_remove(tampered, _now(["http://localhost:5173", rp.NEW_REDIRECT]))
    now = _now(["http://localhost:5173", CODESPACE, rp.NEW_REDIRECT])
    plan = rp.plan_remove(add, now)
    with pytest.raises(rp.PreviewRefused, match="changed since the plan"):
        rp.check_unchanged(plan, _now(now["spa"] + [ADDED_LATER]))
    for after in (now["spa"], ["http://localhost:5173", CODESPACE, ADDED_LATER],
                  [CODESPACE, "http://localhost:5173"]):
        with pytest.raises(rp.PreviewRefused, match="planned result"):
            rp.verify_removed(plan, _now(after), add)
    with pytest.raises(rp.PreviewRefused, match="pre-window"):
        rp.verify_removed(plan, _now(["http://localhost:5173"]), add)
    with pytest.raises(rp.PreviewRefused, match="intact"):
        rp.verify_removed({**plan, "result": ["http://localhost:5173"]}, _now(["http://localhost:5173"]))


def test_a_forged_plan_with_recomputed_hashes_is_still_refused():
    add = rp.preview(BASE)
    now = _now(["http://localhost:5173", CODESPACE, rp.NEW_REDIRECT])
    plan = rp.plan_remove(add, now)
    for result in ([], ["http://localhost:5173"], ["http://localhost:5173", CODESPACE, rp.NEW_REDIRECT]):
        forged = {**plan, "result": result, "resultSha256": rp._list_digest(result)}
        with pytest.raises(rp.PreviewRefused, match="current list minus"):
            rp.check_unchanged(forged, now)
        with pytest.raises(rp.PreviewRefused, match="current list minus"):
            rp.verify_removed(forged, _now(result or ["http://localhost:5173"]), add)


def test_redirect_cli_requires_the_anchored_add_record(tmp_path, capsys):
    add = tmp_path / "add.json"
    add.write_text(json.dumps(rp.preview(BASE)))
    digest = rp.file_sha256(str(add))
    now = tmp_path / "now.json"
    now.write_text(json.dumps(_now(["http://localhost:5173", CODESPACE, rp.NEW_REDIRECT])))
    assert rp.main(["plan-remove", str(add), digest, str(now)]) == 0
    capsys.readouterr()
    # A record edited and re-hashed internally no longer matches the anchored file digest.
    forged = rp.preview({**BASE, "spa": ["http://localhost:5173"]})
    add.write_text(json.dumps(forged))
    assert rp.main(["plan-remove", str(add), digest, str(now)]) == 2
    assert "recorded SHA-256" in capsys.readouterr().err
    gone = tmp_path / "gone.json"
    gone.write_text(json.dumps(_now(["http://localhost:5173", CODESPACE])))
    assert rp.main(["plan-remove", str(add), rp.file_sha256(str(add)), str(gone)]) == 2
    assert rp.main(["apply", str(add)]) == 2


def test_preview_redirect_matches_frontend_and_gateway_pins():
    from studio_owner_gateway import pins
    core = (ROOT / "frontend" / "src" / "entraAuthCore.ts").read_text()
    assert f"'{rp.NEW_REDIRECT}'" in core
    assert rp.NEW_REDIRECT == pins.STUDIO_ORIGIN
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


# ---------------------------------------------------------------- lifecycle (create-only, ownership)

spec2 = importlib.util.spec_from_file_location("lifecycle", ROOT / "scripts" / "v43_studio_gateway_lifecycle.py")
lc = importlib.util.module_from_spec(spec2)
spec2.loader.exec_module(lc)

from datetime import datetime, timezone  # noqa: E402

SUB = "99999999-9999-4999-8999-999999999999"   # synthetic subscription
APP_ID = (f"/subscriptions/{SUB}/resourceGroups/rg-textvideo-r4-window"
          f"/providers/Microsoft.App/containerApps/{lc.APP_NAME}")
NOW = datetime(2026, 12, 8, 1, 0, 0, tzinfo=timezone.utc)
RUN = "0123456789ab"
END = "2026-12-08T05:00:00Z"
IMAGE = "acr.example/v43/studio-owner-gateway@sha256:" + "a" * 64
PARAMS = {"parameters": {"runId": {"value": RUN}, "windowEndUtc": {"value": END},
                         "gatewayImage": {"value": IMAGE}}}
API_ROW = {"id": APP_ID.replace(lc.APP_NAME, "ca-textvideo-api-priv"), "name": "ca-textvideo-api-priv"}
LIST = [API_ROW]


def payload(image=IMAGE, end=END):
    return {"properties": {"template": {"containers": [
        {"image": image, "env": [{"name": "STUDIO_ENTRY_EXPIRES_UTC", "value": end}]}]}}}


def whatif(*extra, run=RUN, rid=APP_ID, image=IMAGE, end=END):
    return {"status": "Succeeded", "changes": [
        {"changeType": "Create", "resourceId": rid,
         "after": {"tags": {"gatewayRun": run}, **payload(image, end)}}, *extra]}


def show(**over):
    base = {"id": APP_ID, "name": lc.APP_NAME, "type": "Microsoft.App/containerApps",
            "tags": {"gatewayRun": RUN, "windowEndUtc": END, "purpose": lc.PURPOSE},
            "systemData": {"createdAt": "2026-12-08T01:03:07.1234567+00:00"}, **payload()}
    base.update(over)
    return base


def deployment(**over):
    props = {"provisioningState": "Succeeded", "timestamp": "2026-12-08T01:04:00.5Z", "duration": "PT1M30.2S",
             "parameters": {"runId": {"value": RUN}, "gatewayImage": {"value": IMAGE}, "windowEndUtc": {"value": END}}}
    props.update(over)
    return {"name": "vr43-gw-" + RUN, "properties": props}


def operations(kind="Create", state="Succeeded", count=1, code="Created"):
    ops = [{"properties": {"targetResource": {"id": APP_ID}, "provisioningOperation": kind,
                           "provisioningState": state, "statusCode": code}} for _ in range(count)]
    return ops + [{"properties": {"provisioningOperation": "EvaluateDeploymentOutput"}}]


def test_lifecycle_happy_path():
    record = lc.preflight(PARAMS, LIST, whatif({"changeType": "NoChange", "resourceId": "/x"}), NOW)
    assert record["resourceId"] == APP_ID and record["runId"] == RUN
    assert record["recordedAtUtc"] == "2026-12-08T01:00:00Z" and record["closer"].startswith("Scott (owner)")
    receipt = lc.verify_created(record, deployment(), operations(), show())
    assert receipt["createdAt"] == "2026-12-08T01:03:07.1234567+00:00"
    assert lc.predelete(record, receipt, show())["owned"] is True
    gone = lc.postdelete(record, LIST, "ERROR: (ResourceNotFound) The Resource ... was not found.")
    assert gone["deleted"] is True


@pytest.mark.parametrize("listing,plan,params,reason", [
    (LIST + [{"id": APP_ID, "name": lc.APP_NAME}], whatif(), PARAMS, "already exists"),
    (LIST + [{"id": "x", "name": lc.APP_NAME.upper()}], whatif(), PARAMS, "already exists"),
    (LIST, {"status": "Succeeded", "changes": [{"changeType": "Modify", "resourceId": APP_ID}]}, PARAMS, "Modify"),
    (LIST, whatif({"changeType": "Delete", "resourceId": "/y"}), PARAMS, "Delete"),
    (LIST, whatif({"changeType": "Unsupported", "resourceId": "/y"}), PARAMS, "Unsupported"),
    (LIST, whatif({"changeType": "Create", "resourceId": "/z"}), PARAMS, "exactly one Create"),
    (LIST, whatif(rid=APP_ID.replace("rg-textvideo-r4-window", "rg-other")), PARAMS, "expected app"),
    (LIST, whatif(run="ffffffffffff"), PARAMS, "gatewayRun"),
    (LIST, whatif(image=IMAGE.replace("a" * 64, "b" * 64)), PARAMS, "differs from the parameters"),
    (LIST, whatif(end="2026-12-08T06:00:00Z"), PARAMS, "differs from the parameters"),
    (LIST, {"status": "Failed", "changes": []}, PARAMS, "not succeeded"),
    (LIST, [], PARAMS, "malformed"),
    (LIST, {"status": "Succeeded", "changes": [{"changeType": "Create", "resourceId": APP_ID, "after": []}]},
     PARAMS, "malformed"),
    (LIST, whatif(), {"parameters": {**PARAMS["parameters"], "runId": {"value": "XYZ"}}}, "runId"),
    (LIST, whatif(), {"parameters": {**PARAMS["parameters"], "windowEndUtc": {"value": "2026-12-08T01:05:00Z"}}},
     "from now"),
    (LIST, whatif(), {"parameters": {**PARAMS["parameters"], "windowEndUtc": {"value": "2026-12-08T09:00:01Z"}}},
     "from now"),
    (LIST, whatif(), {"parameters": {**PARAMS["parameters"], "gatewayImage": {"value": "acr.example/x:latest"}}},
     "digest"),
])
def test_preflight_stops(listing, plan, params, reason):
    with pytest.raises(lc.Stop, match=reason):
        lc.preflight(params, listing, plan, NOW)


@pytest.mark.parametrize("dep,ops,app,reason", [
    # An app created after preflight but before this deployment started, then overwritten by it.
    (deployment(), operations(), show(systemData={"createdAt": "2026-12-08T01:01:00Z"}), "not created by this"),
    (deployment(), operations(kind="Read"), show(), "exactly one successful Create"),
    (deployment(), operations(count=2), show(), "exactly one successful Create"),
    (deployment(), operations(state="Failed"), show(), "exactly one successful Create"),
    # A PUT that updated an app someone else created inside the deployment run: ARM still says "Create".
    (deployment(), operations(code="OK"), show(), "exactly one successful Create"),
    (deployment(), operations(code=None), show(), "exactly one successful Create"),
    (deployment(), [], show(), "exactly one successful Create"),
    (deployment(provisioningState="Failed"), operations(), show(), "did not succeed"),
    (deployment(parameters={"runId": {"value": "ffffffffffff"}}), operations(), show(), "parameters"),
    (deployment(duration="1 minute"), operations(), show(), "duration"),
    (deployment(), operations(), show(systemData={"createdAt": "2026-12-08T01:03:07"}), None),   # no zone = UTC
])
def test_verify_created_needs_the_deployment_to_have_created_the_app(dep, ops, app, reason):
    record = lc.preflight(PARAMS, LIST, whatif(), NOW)
    if reason is None:
        assert lc.verify_created(record, dep, ops, app)["runId"] == RUN
        return
    with pytest.raises(lc.Stop, match=reason):
        lc.verify_created(record, dep, ops, app)


@pytest.mark.parametrize("over,reason", [
    ({"id": APP_ID.replace(SUB, "88888888-8888-4888-8888-888888888888")}, "resource ID"),
    ({"tags": {"gatewayRun": "ffffffffffff", "windowEndUtc": END, "purpose": lc.PURPOSE}}, "tags"),
    ({"tags": {}}, "tags"),
    ({"systemData": {"createdAt": "2026-12-07T23:00:00Z"}}, "before this run"),
    ({"systemData": {"createdAt": "2026-12-08T02:30:00Z"}}, "replaced"),
    ({"systemData": {}}, "creation time"),
    (payload(image=IMAGE.replace("a" * 64, "b" * 64)), "image"),
    (payload(end="2026-12-08T06:00:00Z"), "window-end"),
    ({"type": "Microsoft.App/jobs"}, "Container App"),
    ({"properties": []}, "malformed"),
])
def test_predelete_refuses_anything_not_owned_by_this_run(over, reason):
    record = lc.preflight(PARAMS, LIST, whatif(), NOW)
    receipt = lc.verify_created(record, deployment(), operations(), show())
    with pytest.raises(lc.Stop, match=reason):
        lc.predelete(record, receipt, show(**over))


def test_records_and_receipts_are_bound_and_postdelete_is_strict():
    record = lc.preflight(PARAMS, LIST, whatif(), NOW)
    receipt = lc.verify_created(record, deployment(), operations(), show())
    with pytest.raises(lc.Stop, match="altered"):
        lc.predelete({**record, "runId": "ffffffffffff"}, receipt, show())
    other = lc.preflight({"parameters": {**PARAMS["parameters"], "runId": {"value": "ba9876543210"}}},
                         LIST, whatif(run="ba9876543210"), NOW)
    with pytest.raises(lc.Stop, match="not this run"):
        lc.predelete(other, receipt, show())
    with pytest.raises(lc.Stop, match="not this run"):
        lc.predelete(record, {**receipt, "createdAt": "2026-12-08T02:00:00Z"}, show())
    with pytest.raises(lc.Stop, match="still listed"):
        lc.postdelete(record, LIST + [{"id": APP_ID.upper(), "name": "renamed"}], "ResourceNotFound")
    with pytest.raises(lc.Stop, match="ResourceNotFound"):
        lc.postdelete(record, LIST, "ERROR: AuthorizationFailed")
    with pytest.raises(lc.Stop, match="ResourceNotFound"):
        lc.postdelete(record, LIST, None)
    with pytest.raises(lc.Stop, match="empty or not from"):
        lc.postdelete(record, [], "ResourceNotFound")
    elsewhere = [{"id": API_ROW["id"].replace(SUB, "88888888-8888-4888-8888-888888888888"), "name": "x"}]
    with pytest.raises(lc.Stop, match="empty or not from"):
        lc.postdelete(record, elsewhere, "ResourceNotFound")


def test_lifecycle_cli_anchors_records_and_never_crashes(tmp_path, capsys):
    rec = tmp_path / "record.json"
    rec.write_text(json.dumps(lc.preflight(PARAMS, LIST, whatif(), NOW)))
    digest = lc._file_sha256(str(rec))
    files = {}
    for name, value in (("dep", deployment()), ("ops", operations()), ("show", show()), ("list", LIST),
                        ("bad", [1, 2])):
        files[name] = tmp_path / f"{name}.json"
        files[name].write_text(json.dumps(value))
    assert lc.main(["verify-created", str(rec), digest, str(files["dep"]), str(files["ops"]), str(files["show"])]) == 0
    capsys.readouterr()
    assert lc.main(["verify-created", str(rec), "0" * 64, str(files["dep"]), str(files["ops"]),
                    str(files["show"])]) == 2
    assert "recorded SHA-256" in capsys.readouterr().err
    assert lc.main(["verify-created", str(rec), digest, str(files["bad"]), str(files["bad"]), str(files["bad"])]) == 2
    assert lc.main(["preflight", str(files["bad"]), str(files["bad"]), str(files["bad"])]) == 2
    assert lc.main(["preflight", "a", "b", "c", "--now", "2020-01-01T00:00:00Z"]) == 2   # no clock override
