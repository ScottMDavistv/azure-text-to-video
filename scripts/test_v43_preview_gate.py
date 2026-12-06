from datetime import datetime, timezone
import hashlib
import json
import unittest
from test_v43_window_target import VALID
from v43_preview_gate import RestoreHeld, verify_window_preview

NOW = datetime(2026, 12, 6, 15, 1, tzinfo=timezone.utc)
GROUP = f"/subscriptions/{VALID['subscriptionId']}/resourceGroups/{VALID['windowResourceGroup']}"
ENDPOINT = GROUP + "/providers/Microsoft.Network/privateEndpoints/window-blob"


class TestPreview(unittest.TestCase):
    def setUp(self):
        self.target = json.dumps(VALID).encode()
        self.rows = [{"resourceId": GROUP, "changeType": "Create", "after": {"location": "eastus"}},
                     {"resourceId": ENDPOINT, "changeType": "Create",
                      "after": {"location": "eastus", "properties": {"subnet": {"id": "expected-subnet"}}}}]
        self.plan = json.dumps({"targetSha256":hashlib.sha256(self.target).hexdigest(),
                                "templateSha256":"a"*64,"parametersSha256":"b"*64,
                                "expectedChanges":self.rows}).encode()
        self.report = {"planSha256":hashlib.sha256(self.plan).hexdigest(), "templateSha256":"a"*64,
                       "parametersSha256":"b"*64, "observedAtUtc":"2026-12-06T15:00:00Z",
                       "status":"Succeeded", "complete":True, "diagnostics":[], "mode":"Incremental",
                       "changes":self.rows}

    def check(self, **change):
        return verify_window_preview(self.plan, self.target, json.dumps(self.report|change).encode(), now=NOW)

    def test_exact_group_create_and_endpoint_do_not_authorize(self):
        self.assertEqual(self.check()["resourceCount"], 2)
        self.assertFalse(self.check()["deploymentAuthorized"])

    def test_partial_or_wrong_preview_held(self):
        for changed in ({"diagnostics":["short-circuit"]}, {"complete":False}, {"changes":self.rows[:1]},
                        {"observedAtUtc":"2026-12-06T14:30:00Z"}, {"parametersSha256":"c"*64},
                        {"mode":"Complete"}, {"changes":self.rows+[dict(self.rows[1])]}):
            with self.subTest(changed=changed), self.assertRaises(RestoreHeld):
                self.check(**changed)

    def test_create_payload_must_match_even_with_same_id_and_type(self):
        endpoint = self.rows[1]
        for after in (None, {}, {"location": "eastus"},
                      {"location": "eastus", "properties": {"subnet": {"id": "wrong-subnet"}}}):
            with self.subTest(after=after), self.assertRaises(RestoreHeld):
                self.check(changes=[self.rows[0], dict(endpoint, after=after)])

    def test_object_key_order_does_not_change_payload(self):
        endpoint = self.rows[1]
        reordered = dict(reversed(list(endpoint["after"].items())))
        self.assertEqual(self.check(changes=[self.rows[0], dict(endpoint, after=reordered)])["resourceCount"], 2)

    def test_delete_modify_ignore_and_cross_scope_held(self):
        for operation in ("Delete", "Modify", "Ignore", "Deploy", "Unsupported"):
            with self.subTest(operation=operation), self.assertRaises(RestoreHeld):
                self.check(changes=[self.rows[0],dict(self.rows[1],changeType=operation)])
        for rid in (ENDPOINT.replace(VALID["windowResourceGroup"], VALID["baselineResourceGroup"]),
                    GROUP+"/providers/Microsoft.Network/privateEndpoints/../providers"):
            with self.subTest(rid=rid), self.assertRaises(RestoreHeld):
                self.check(changes=[self.rows[0],dict(self.rows[1],resourceId=rid)])
