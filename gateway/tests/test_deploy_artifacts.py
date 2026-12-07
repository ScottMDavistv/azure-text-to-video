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
    assert rp.verify_removed(plan, after)["removed"] is True


@pytest.mark.parametrize("spa,reason", [
    (["http://localhost:5173", CODESPACE], "not registered exactly once"),
    (["http://localhost:5173", CODESPACE, rp.NEW_REDIRECT + "/"], "variant"),
    (["http://localhost:5173", CODESPACE, rp.NEW_REDIRECT, rp.NEW_REDIRECT.upper()], "variant"),
    (["http://localhost:5173", rp.NEW_REDIRECT], "pre-window"),
    ([CODESPACE, rp.NEW_REDIRECT], "pre-window"),
    (["http://localhost:5173", CODESPACE, rp.NEW_REDIRECT, rp.NEW_REDIRECT], "duplicates"),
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
    for after in (now["spa"], ["http://localhost:5173"], ["http://localhost:5173", CODESPACE, ADDED_LATER],
                  [CODESPACE, "http://localhost:5173"]):
        with pytest.raises(rp.PreviewRefused, match="planned result"):
            rp.verify_removed(plan, _now(after))
    with pytest.raises(rp.PreviewRefused, match="intact"):
        rp.verify_removed({**plan, "result": ["http://localhost:5173"]}, _now(["http://localhost:5173"]))


def test_redirect_cli_stops_with_exit_2(tmp_path, capsys):
    add = tmp_path / "add.json"
    add.write_text(json.dumps(rp.preview(BASE)))
    now = tmp_path / "now.json"
    now.write_text(json.dumps(_now(["http://localhost:5173", CODESPACE])))
    assert rp.main(["plan-remove", str(add), str(now)]) == 2
    assert "stop" in capsys.readouterr().err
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
IMAGE = "acr.example/v43/studio-owner-gateway@sha256:" + "a" * 64
PARAMS = {"parameters": {"runId": {"value": RUN}, "windowEndUtc": {"value": "2026-12-08T05:00:00Z"},
                         "gatewayImage": {"value": IMAGE}}}
LIST = [{"id": APP_ID.replace(lc.APP_NAME, "ca-textvideo-api-priv"), "name": "ca-textvideo-api-priv"}]


def whatif(*extra, run=RUN, rid=APP_ID):
    return {"status": "Succeeded", "changes": [
        {"changeType": "Create", "resourceId": rid, "after": {"tags": {"gatewayRun": run}}}, *extra]}


def show(**over):
    base = {"id": APP_ID, "name": lc.APP_NAME, "type": "Microsoft.App/containerApps",
            "tags": {"gatewayRun": RUN, "windowEndUtc": "2026-12-08T05:00:00Z", "purpose": lc.PURPOSE},
            "systemData": {"createdAt": "2026-12-08T01:03:07.1234567+00:00"},
            "properties": {"template": {"containers": [{"image": IMAGE, "env": [
                {"name": "STUDIO_ENTRY_EXPIRES_UTC", "value": "2026-12-08T05:00:00Z"}]}]}}}
    base.update(over)
    return base


def test_preflight_requires_an_absent_target_and_a_single_create():
    record = lc.preflight(PARAMS, LIST, whatif({"changeType": "NoChange", "resourceId": "/x"}), NOW)
    assert record["resourceId"] == APP_ID and record["runId"] == RUN
    assert record["recordedAtUtc"] == "2026-12-08T01:00:00Z"
    assert record["closer"].startswith("Scott (owner)")
    assert lc.owned(record, show())["owned"] is True


@pytest.mark.parametrize("listing,plan,params,reason", [
    (LIST + [{"id": APP_ID, "name": lc.APP_NAME}], whatif(), PARAMS, "already exists"),
    (LIST + [{"id": "x", "name": lc.APP_NAME.upper()}], whatif(), PARAMS, "already exists"),
    (LIST, {"status": "Succeeded", "changes": [{"changeType": "Modify", "resourceId": APP_ID}]}, PARAMS, "Modify"),
    (LIST, whatif({"changeType": "Delete", "resourceId": "/y"}), PARAMS, "Delete"),
    (LIST, whatif({"changeType": "Create", "resourceId": "/z"}), PARAMS, "exactly one Create"),
    (LIST, whatif(rid=APP_ID.replace("rg-textvideo-r4-window", "rg-other")), PARAMS, "expected app"),
    (LIST, whatif(run="ffffffffffff"), PARAMS, "gatewayRun"),
    (LIST, {"status": "Failed", "changes": []}, PARAMS, "not succeeded"),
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


@pytest.mark.parametrize("over,reason", [
    ({"id": APP_ID.replace(SUB, "88888888-8888-4888-8888-888888888888")}, "resource ID"),
    ({"tags": {"gatewayRun": "ffffffffffff", "windowEndUtc": "2026-12-08T05:00:00Z", "purpose": lc.PURPOSE}}, "tags"),
    ({"tags": {}}, "tags"),
    ({"systemData": {"createdAt": "2026-12-07T23:00:00Z"}}, "before this run"),
    ({"systemData": {}}, "creation time"),
    ({"properties": {"template": {"containers": [{"image": IMAGE.replace("a" * 64, "b" * 64), "env": []}]}}}, "image"),
    ({"properties": {"template": {"containers": [{"image": IMAGE, "env": []}]}}}, "window-end"),
    ({"type": "Microsoft.App/jobs"}, "Container App"),
])
def test_predelete_refuses_anything_not_owned_by_this_run(over, reason):
    record = lc.preflight(PARAMS, LIST, whatif(), NOW)
    with pytest.raises(lc.Stop, match=reason):
        lc.owned(record, show(**over))


def test_record_tampering_and_postdelete():
    record = lc.preflight(PARAMS, LIST, whatif(), NOW)
    with pytest.raises(lc.Stop, match="altered"):
        lc.owned({**record, "runId": "ffffffffffff"}, show(tags={"gatewayRun": "ffffffffffff"}))
    assert lc.postdelete(record, LIST, "ERROR: (ResourceNotFound) The Resource ... was not found.")["deleted"]
    with pytest.raises(lc.Stop, match="still listed"):
        lc.postdelete(record, LIST + [{"id": APP_ID.upper(), "name": "renamed"}])
    with pytest.raises(lc.Stop, match="ResourceNotFound"):
        lc.postdelete(record, LIST, "ERROR: AuthorizationFailed")
