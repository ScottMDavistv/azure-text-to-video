"""Source guards for the standalone dark-only foundation entry point."""
from pathlib import Path
import re
import unittest

SOURCE = (Path(__file__).resolve().parents[1] / "infra" / "a18-dark-foundation.bicep").read_text()


class TestDarkFoundation(unittest.TestCase):
    def test_only_initial_group_and_isolated_modules_in_subscription_template(self):
        self.assertIn("targetScope = 'subscription'", SOURCE)
        self.assertEqual(re.findall(r"^resource \S+ '([^']+)'", SOURCE, re.M),
                         ["Microsoft.Resources/resourceGroups@2024-03-01"])
        self.assertIn("name: 'rg-textvideo-r4-window'", SOURCE)
        self.assertEqual(re.findall(r"^module \S+ '([^']+)'", SOURCE, re.M),
                         ["a18-window-data.bicep", "private-network.bicep"])
        self.assertEqual(SOURCE.count("scope: window"), 2)
        self.assertIn("dependsOn: [ isolatedData ]", SOURCE)
        self.assertIn("empty(nonHex(runId))", SOURCE)

    def test_initial_preview_has_no_credentials_ingress_workloads_or_actions(self):
        self.assertIn("ownerIngressIp: ''", SOURCE)
        self.assertNotIn("param ownerIngressIp", SOURCE)
        self.assertNotIn("@secure", SOURCE)
        self.assertNotIn("rg-textvideo-dev", SOURCE)
        self.assertNotIn("Microsoft.Authorization/roleAssignments", SOURCE)
        self.assertNotIn("Microsoft.App/jobs", SOURCE)
