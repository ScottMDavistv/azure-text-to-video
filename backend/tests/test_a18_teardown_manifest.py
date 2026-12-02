"""ChatGPT re-review R4-01: teardown deletes only what this window created."""
import importlib.util
import json
import pathlib
import subprocess
import sys

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "a18_teardown_manifest.py"
spec = importlib.util.spec_from_file_location("a18_teardown_manifest", SCRIPT)
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

RG = "/subscriptions/41fbffdc-1793-44f9-b70f-220ea8a9bc6c/resourceGroups/rg-textvideo-dev/providers"
END = "2026-12-03T23:00:00Z"
STORAGE = f"{RG}/Microsoft.Storage/storageAccounts/sttextvideo1794671698"
VAULT = f"{RG}/Microsoft.KeyVault/vaults/kv-textvideo-1794671698"
REGISTRY = f"{RG}/Microsoft.ContainerRegistry/registries/acrtextvideo1794671698"
OLD_API = f"{RG}/Microsoft.App/containerApps/ca-textvideo-api-dev"
OLD_ENV = f"{RG}/Microsoft.App/managedEnvironments/cae-textvideo-dev"
OLD_PILOT_JOB = f"{RG}/Microsoft.App/jobs/job-textvideo-one-clip-pilot"
VNET = f"{RG}/Microsoft.Network/virtualNetworks/vnet-textvideo-dev"
NEW_ENV = f"{RG}/Microsoft.App/managedEnvironments/cae-textvideo-priv"
BLOB_ZONE = f"{RG}/Microsoft.Network/privateDnsZones/privatelink.blob.core.windows.net"
BLOB_LINK = f"{BLOB_ZONE}/virtualNetworkLinks/link-vnet-textvideo-dev"

OWNED = {"release": "r4-a18", "windowEndUtc": END}


def resources(*ids, tags=None):
    return [{"id": rid, "tags": tags or {}} for rid in ids]


def outputs(**overrides):
    base = {"windowEndUtc": {"value": END},
            "createdResourceIds": {"value": [VNET, NEW_ENV]},
            "createdPrivateEndpointIds": {"value": []},
            "createdPrivateDnsZoneIds": {"value": [BLOB_ZONE]},
            "createdDnsZoneLinkIds": {"value": [BLOB_LINK]},
            "protectedResourceIds": {"value": [STORAGE, VAULT, REGISTRY]}}
    base.update({k: {"value": v} for k, v in overrides.items()})
    return base


PRE = resources(STORAGE, VAULT, REGISTRY, OLD_API, OLD_ENV, OLD_PILOT_JOB)
POST = PRE + resources(VNET, NEW_ENV, BLOB_ZONE, tags=OWNED)


def test_clean_window_produces_three_disjoint_allowlists():
    manifest = tool.build_manifest(PRE, outputs(), POST, [OLD_API, OLD_ENV], [OLD_PILOT_JOB])
    assert BLOB_ZONE.lower() in manifest["windowCreated"]
    assert OLD_API.lower() in manifest["protected"] and STORAGE.lower() in manifest["protected"]
    assert manifest["retirement"] == [OLD_PILOT_JOB.lower()]
    assert not set(manifest["windowCreated"]) & set(manifest["protected"])


def test_a_preexisting_dns_zone_is_never_treated_as_created():
    pre = PRE + resources(BLOB_ZONE)          # shared zone already there before apply
    with pytest.raises(tool.ManifestRefused, match="Existed before apply"):
        tool.build_manifest(pre, outputs(), pre + resources(VNET, NEW_ENV, tags=OWNED),
                            [OLD_API, OLD_ENV], [])
    # Declared correctly via preexistingDnsZones, the template no longer lists it.
    manifest = tool.build_manifest(pre, outputs(createdPrivateDnsZoneIds=[]),
                                   pre + resources(VNET, NEW_ENV, tags=OWNED), [OLD_API, OLD_ENV], [])
    assert BLOB_ZONE.lower() not in manifest["windowCreated"]


def test_the_old_api_can_never_be_proposed_for_retirement():
    with pytest.raises(tool.ManifestRefused, match="overlap"):
        tool.build_manifest(PRE, outputs(), POST, [OLD_API, OLD_ENV], [OLD_API])


def test_a_protected_resource_can_never_be_window_created_or_retired():
    with pytest.raises(tool.ManifestRefused, match="overlap"):
        tool.build_manifest(PRE, outputs(createdResourceIds=[VNET, NEW_ENV, STORAGE]), POST,
                            [OLD_API], [])
    with pytest.raises(tool.ManifestRefused, match="overlap"):
        tool.build_manifest(PRE, outputs(), POST, [OLD_API], [VAULT])


def test_created_resources_must_carry_this_windows_ownership_tags():
    post = PRE + resources(VNET, NEW_ENV, tags=OWNED) + resources(BLOB_ZONE, tags={"release": "other"})
    with pytest.raises(tool.ManifestRefused, match="ownership tags"):
        tool.build_manifest(PRE, outputs(), post, [OLD_API], [])
    stale = PRE + resources(VNET, NEW_ENV, BLOB_ZONE, tags={"release": "r4-a18",
                                                           "windowEndUtc": "2026-12-01T00:00:00Z"})
    with pytest.raises(tool.ManifestRefused, match="ownership tags"):
        tool.build_manifest(PRE, outputs(), stale, [OLD_API], [])


def test_retirement_candidates_must_have_existed_before_the_window():
    with pytest.raises(tool.ManifestRefused, match="did not exist"):
        tool.build_manifest(PRE, outputs(), POST, [OLD_API], [f"{RG}/Microsoft.App/jobs/never-existed"])


def test_ids_are_compared_case_insensitively():
    post = PRE + resources(VNET.upper().replace("/SUBSCRIPTIONS/", "/subscriptions/"), NEW_ENV,
                           BLOB_ZONE, tags=OWNED)
    tool.build_manifest(PRE, outputs(), post, [OLD_API], [])


def test_cli_refuses_with_one_json_line(tmp_path):
    files = []
    for name, data in (("pre", PRE + resources(BLOB_ZONE)), ("out", outputs()), ("post", POST),
                       ("rollback", [OLD_API]), ("retire", [])):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(data))
        files.append(str(path))
    result = subprocess.run([sys.executable, str(SCRIPT), *files], capture_output=True, text=True, timeout=60)
    assert result.returncode == 1
    assert json.loads(result.stdout)["result"] == "REFUSED"


# --- pre-review M-3 and the pre-apply zone check ---------------------------------
NEW_API = f"{RG}/Microsoft.App/containerApps/ca-textvideo-api-priv"
NEW_JOB = f"{RG}/Microsoft.App/jobs/caj-textvideo-synthetic-priv"


def app_outputs(*ids, end=END):
    return {"createdResourceIds": {"value": list(ids)}, "windowEndUtc": {"value": end}}


def test_window_apps_join_window_created_with_the_same_checks():
    post = POST + resources(NEW_API, NEW_JOB, tags=OWNED)
    manifest = tool.build_manifest(PRE, outputs(), post, [OLD_API, OLD_ENV], [],
                                   app_outputs=[app_outputs(NEW_API), app_outputs(NEW_JOB)])
    assert NEW_API.lower() in manifest["windowCreated"] and NEW_JOB.lower() in manifest["windowCreated"]
    with pytest.raises(tool.ManifestRefused, match="ownership tags"):
        tool.build_manifest(PRE, outputs(), POST + resources(NEW_API), [OLD_API], [],
                            app_outputs=[app_outputs(NEW_API)])
    with pytest.raises(tool.ManifestRefused, match="different window"):
        tool.build_manifest(PRE, outputs(), post, [OLD_API], [],
                            app_outputs=[app_outputs(NEW_API, end="2026-12-09T00:00:00Z")])
    with pytest.raises(tool.ManifestRefused, match="overlap"):
        tool.build_manifest(PRE, outputs(), POST, [OLD_API], [], app_outputs=[app_outputs(OLD_API)])


def test_preflight_refuses_an_unlisted_existing_zone_and_a_stray_listing():
    pre = PRE + resources(BLOB_ZONE)
    with pytest.raises(tool.ManifestRefused, match="not in preexistingDnsZones"):
        tool.preflight(pre, [])
    assert tool.preflight(pre, ["privatelink.blob.core.windows.net"])["result"] == "PASS"
    with pytest.raises(tool.ManifestRefused, match="not found"):
        tool.preflight(PRE, ["privatelink.blob.core.windows.net"])


def test_zone_links_must_be_named_for_this_windows_vnet():
    foreign = f"{BLOB_ZONE}/virtualNetworkLinks/link-someone-else"
    with pytest.raises(tool.ManifestRefused, match="Zone link"):
        tool.build_manifest(PRE, outputs(createdDnsZoneLinkIds=[foreign]), POST, [OLD_API], [])
