import hashlib
import json
import unittest
from unittest.mock import Mock

from test_v43_window_target import VALID
from v43_setup_readback import SetupHeld, check_setup


class TestSetupReadback(unittest.TestCase):
    def setUp(self):
        self.target = json.dumps(VALID).encode()
        self.plan = json.dumps({
            "targetSha256": hashlib.sha256(self.target).hexdigest(), "candidateCommit": "a" * 40,
            "studioArtifactSha256": "b" * 64, "apiImage": "demo.azurecr.io/api@sha256:" + "c" * 64,
            "workerImage": "demo.azurecr.io/worker@sha256:" + "d" * 64,
            "studioClientId": "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
            "apiClientId": "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
            "storageAccount": "demov43", "container": "studio-demo", "jobsTable": "DemoJobs",
        }).encode()
        parsed = json.loads(self.plan)
        self.digest = hashlib.sha256(self.plan).hexdigest()
        self.account = {"id": VALID["subscriptionId"], "tenantId": VALID["tenantId"], "state": "Enabled"}
        self.spa = {"appId": parsed["studioClientId"], "signInAudience": "AzureADMyOrg",
                    "spa": ["http://localhost:5173"]}
        self.api = {"appId": parsed["apiClientId"], "signInAudience": "AzureADMyOrg",
                    "uris": ["api://" + parsed["apiClientId"]],
                    "scopes": [{"id": "99999999-9999-4999-8999-999999999999",
                                "value": "access_as_user", "isEnabled": True}]}
        scope = "/subscriptions/" + VALID["subscriptionId"] + "/resourceGroups/" + VALID["baselineResourceGroup"]
        self.store = {"id": scope + "/providers/Microsoft.Storage/storageAccounts/demov43", "location": "eastus"}

    def check(self, *values, sha=None):
        reader, data = Mock(side_effect=values), Mock()
        try:
            return check_setup(self.plan, self.target, sha or self.digest, read=reader, data=data)
        finally:
            self.calls, self.data = reader.call_args_list, data

    def test_only_safe_inventory_calls(self):
        status = self.check(self.account, self.spa, self.api, self.store, self.account)
        self.assertEqual(status["writes"], 0)
        self.assertFalse(status["liveAccepted"])
        self.assertFalse(status["effectiveAccessVerified"])
        self.assertFalse(status["interactiveSignInVerified"])
        self.assertEqual([x.args[0][:2] for x in self.calls],
                         [["account", "show"], ["ad", "app"], ["ad", "app"],
                          ["storage", "account"], ["account", "show"]])
        self.data.assert_called_once()

    def test_accepts_east_us_display_name_but_not_east_us_two(self):
        display = dict(self.store, location="East US")
        self.assertEqual(self.check(self.account, self.spa, self.api, display, self.account)["writes"], 0)
        for location in ("East US 2", "eastus2", None):
            with self.subTest(location=location), self.assertRaises(SetupHeld):
                self.check(self.account, self.spa, self.api, dict(self.store, location=location))
            self.data.assert_not_called()

    def test_wrong_account_blocks_all_inventory(self):
        with self.assertRaises(ValueError):
            self.check(dict(self.account, tenantId=VALID["subscriptionId"]))
        self.assertEqual(len(self.calls), 1)
        self.data.assert_not_called()

    def test_unauthorized_origin_refused_before_data(self):
        with self.assertRaises(SetupHeld):
            self.check(self.account, dict(self.spa, spa=["https://other.example.test"]), self.api)
        self.data.assert_not_called()

    def test_pin_drift_blocks_all_reads(self):
        with self.assertRaises(SetupHeld):
            self.check(sha="0" * 64)
        self.assertEqual(self.calls, [])

    def test_malformed_disabled_or_ambiguous_scope_blocks_storage_reads(self):
        scope = self.api["scopes"][0]
        for observed in (None, [None], [], [dict(scope, id="not-a-uuid")],
                         [dict(scope, isEnabled=1)], [dict(scope, isEnabled=False)], [scope, scope]):
            with self.subTest(observed=observed), self.assertRaises(SetupHeld):
                self.check(self.account, self.spa, dict(self.api, scopes=observed))
            self.assertEqual(len(self.calls), 3)
            self.data.assert_not_called()
