"""Compile and snapshot the ACR diagnostic guard. No Azure access or identity."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
PARENT = ROOT / "infra/v43-private-acr-login-diagnostics.bicep"
CHILD = ROOT / "infra/v43-private-acr-login-setting.bicep"
BICEP = os.getenv("BICEP", "bicep")
SUBSCRIPTION = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
GROUP = "rg-acr-fixture"
WORKSPACE_GROUP = "rg-logs-fixture"
REGISTRY = "acrdiagnosticfixture"
WORKSPACE = "log-diagnostic-fixture"
PREFIX = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/"
REGISTRY_ID = PREFIX + GROUP + f"/providers/Microsoft.ContainerRegistry/registries/{REGISTRY}"
WORKSPACE_ID = PREFIX + WORKSPACE_GROUP + f"/providers/Microsoft.OperationalInsights/workspaces/{WORKSPACE}"


def bicep(*args):
    return subprocess.run([BICEP, *map(str, args)], cwd=ROOT, capture_output=True,
                          text=True, timeout=90, check=True)


def snapshot(source, params):
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        for file in (PARENT, CHILD):
            (folder / file.name).write_bytes(file.read_bytes())
        parameter_file = folder / "fixture.bicepparam"
        assignments = [f"param {k} = {json.dumps(v).replace(chr(34), chr(39))}" for k, v in params.items()]
        parameter_file.write_text(f"using '{source.name}'\n" + "\n".join(assignments) + "\n", encoding="utf-8")
        bicep("snapshot", parameter_file, "--mode", "overwrite", "--subscription-id", SUBSCRIPTION,
              "--resource-group", GROUP, "--location", "eastus")
        return json.loads((folder / "fixture.snapshot.json").read_text())["predictedResources"]


class LoginDiagnosticsTests(unittest.TestCase):
    parent = {"privateRegistryName": REGISTRY, "approvedRegistryResourceId": REGISTRY_ID,
              "privateWorkspaceResourceGroup": WORKSPACE_GROUP, "privateWorkspaceName": WORKSPACE,
              "approvedWorkspaceResourceId": WORKSPACE_ID}
    child = {"registryName": REGISTRY, "approvedRegistryResourceId": REGISTRY_ID,
             "workspaceResourceGroup": WORKSPACE_GROUP, "workspaceName": WORKSPACE,
             "approvedWorkspaceResourceId": WORKSPACE_ID}

    def test_compiled_parent_passes_live_security_facts_into_one_incremental_child(self):
        compiled = json.loads(bicep("build", PARENT, "--stdout").stdout)
        self.assertFalse(compiled["parameters"]["enableLoginDiagnostics"]["defaultValue"])
        self.assertNotIn("securityReadbackPassed", compiled["parameters"])
        (module,) = compiled["resources"]
        self.assertEqual(module["type"], "Microsoft.Resources/deployments")
        self.assertEqual(module["condition"], "[variables('checkRequested')]")
        self.assertNotIn("reference(", json.dumps(compiled["variables"]))
        self.assertEqual(module["properties"]["mode"], "Incremental")
        gate = module["properties"]["parameters"]["securityReadbackPassed"]
        registry = ("reference(resourceId('Microsoft.ContainerRegistry/registries', "
                    "parameters('privateRegistryName')), '2025-11-01')")
        workspace = ("reference(extensionResourceId(format('/subscriptions/{0}/resourceGroups/{1}', "
                     "subscription().subscriptionId, parameters('privateWorkspaceResourceGroup')), "
                     "'Microsoft.OperationalInsights/workspaces', parameters('privateWorkspaceName')), '2023-09-01')")
        expected = (
            "[if(variables('checkRequested'), createObject('value', "
            f"and(and(equals({registry}.publicNetworkAccess, 'Disabled'), "
            f"equals({registry}.adminUserEnabled, false())), "
            f"equals({workspace}.publicNetworkAccessForQuery, 'Disabled'))), "
            "createObject('value', false()))]"
        )
        self.assertEqual(gate, expected)
        self.assertTrue(compiled["outputs"]["configurationAccepted"]["value"].startswith(
            "[if(variables('checkRequested'), reference("))
        child = module["properties"]["template"]
        (diagnostic,) = child["resources"]
        self.assertEqual((diagnostic["condition"], diagnostic["type"]),
                         ("[variables('configurationAccepted')]", "Microsoft.Insights/diagnosticSettings"))

    def test_parent_default_off_needs_no_resource_read_and_creates_nothing(self):
        self.assertEqual(snapshot(PARENT, self.parent), [])

    def test_parent_stops_on_either_wrong_id_before_any_resource_read(self):
        changes = [
            {"approvedRegistryResourceId": REGISTRY_ID + "-wrong"},
            {"approvedWorkspaceResourceId": WORKSPACE_ID.replace(WORKSPACE_GROUP, "rg-wrong")},
            {"approvedWorkspaceResourceId": WORKSPACE_ID.replace(SUBSCRIPTION, "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")},
        ]
        for change in changes:
            with self.subTest(change=change):
                self.assertEqual(snapshot(PARENT, self.parent | {"enableLoginDiagnostics": True} | change), [])

    def test_child_default_and_failed_policy_create_nothing(self):
        self.assertEqual(snapshot(CHILD, self.child), [])
        self.assertEqual(snapshot(CHILD, self.child | {"securityReadbackPassed": False}), [])

    def test_child_rechecks_exact_pins_even_with_true_security(self):
        for change in ({"approvedRegistryResourceId": REGISTRY_ID + "-wrong"},
                       {"approvedWorkspaceResourceId": WORKSPACE_ID + "-wrong"}):
            with self.subTest(change=change):
                self.assertEqual(snapshot(CHILD, self.child | {"securityReadbackPassed": True} | change), [])

    def test_child_true_creates_only_login_setting_on_registry(self):
        (setting,) = snapshot(CHILD, self.child | {"securityReadbackPassed": True})
        self.assertEqual(setting["type"], "Microsoft.Insights/diagnosticSettings")
        self.assertEqual(setting["id"].casefold(),
                         (REGISTRY_ID + "/providers/Microsoft.Insights/diagnosticSettings/video-render-private-acr-login").casefold())
        self.assertEqual(setting["properties"], {
            "workspaceId": WORKSPACE_ID,
            "logAnalyticsDestinationType": "Dedicated",
            "logs": [{"category": "ContainerRegistryLoginEvents", "enabled": True}],
        })


if __name__ == "__main__":
    unittest.main()
