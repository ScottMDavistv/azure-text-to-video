import hashlib
import json
import unittest
from copy import deepcopy

from test_v43_window_target import VALID
from v43_publisher_access import plan_publisher_access, verify_publisher_access
from v43_restore_gate import RestoreHeld


def raw(value):
    return json.dumps(value).encode()


class TestPublisherAccess(unittest.TestCase):
    def setUp(self):
        self.target = raw(VALID)
        self.plan = {"targetSha256": hashlib.sha256(self.target).hexdigest(), "runId": "0123456789ab",
                     "sourceRegistry": "devstaging", "destinationRegistry": "isolatedacr", "access": {
            name: {"principalId": f"1111111{i}-1111-4111-8111-111111111111",
                   "assignmentId": f"2222222{i}-2222-4222-8222-222222222222"}
            for i, name in enumerate(("api", "worker", "publisher"), 1)
        }}
        self.planned = plan_publisher_access(self.target, raw(self.plan))
        self.capture = {"planSha256": hashlib.sha256(raw(self.plan)).hexdigest(),
                        "registryId": self.planned["registryId"], "effectiveRegistryGrantsComplete": True,
                        "registryProperties": self.planned["requiredRegistryProperties"],
                        "effectiveRegistryGrants": self.planned["expectedAssignments"]}

    def test_scopes_all_entra_actions_and_never_grants(self):
        a, w, pub = self.planned["expectedAssignments"]
        self.assertIn("v43/0123456789ab/api", a["condition"])
        self.assertNotIn("/worker'", a["condition"])
        self.assertIn("v43/0123456789ab/worker", w["condition"])
        self.assertNotIn("content/write", w["condition"])
        for value in ("api", "worker", "metadata/write", "content/write"):
            self.assertIn(value, pub["condition"])
        self.assertNotIn("publisher'", pub["condition"])
        self.assertIn("/resourceGroups/rg-window/", pub["scope"])
        self.assertFalse(verify_publisher_access(self.target, raw(self.plan), raw(self.capture))["writesAuthorized"])

    def test_invalid_targets_and_shared_identity_hold(self):
        for change in ({"destinationRegistry": "devstaging"}, {"runId": "x" * 12},
                       {"targetSha256": "a" * 64}, {"access": {
                           **self.plan["access"], "api": self.plan["access"]["worker"]}}):
            with self.subTest(change=change), self.assertRaises(RestoreHeld):
                plan_publisher_access(self.target, raw(self.plan | change))

    def test_legacy_inherited_and_wrong_registry_policy_hold(self):
        changes = [
            {"effectiveRegistryGrantsComplete": False},
            {"registryId": self.capture["registryId"].replace("rg-window", "rg-old")},
            {"registryProperties": self.capture["registryProperties"] | {"roleAssignmentMode": "LegacyRegistryPermissions"}},
            {"registryProperties": self.capture["registryProperties"] | {"armAudienceStatus": "disabled"}},
            {"registryProperties": self.capture["registryProperties"] | {"adminUserEnabled": 0}},
            {"registryProperties": self.capture["registryProperties"] | {"networkRuleBypassOptions": "AzureServices"}},
            {"effectiveRegistryGrants": self.capture["effectiveRegistryGrants"] + [{"scope": "/subscriptions/fixture", "role": "AcrPull"}]},
        ]
        missing_condition = deepcopy(self.capture["effectiveRegistryGrants"])
        missing_condition[-1]["condition"] = ""
        changes.append({"effectiveRegistryGrants": missing_condition})
        for change in changes:
            with self.subTest(change=change), self.assertRaises(RestoreHeld):
                verify_publisher_access(self.target, raw(self.plan), raw(self.capture | change))
