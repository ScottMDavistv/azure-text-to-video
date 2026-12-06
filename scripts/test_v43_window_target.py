import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v43_window_target import TargetError, parse_target, target_receipt, verify_account


VALID = {
    "tenantId": "11111111-1111-4111-8111-111111111111",
    "subscriptionId": "22222222-2222-4222-8222-222222222222",
    "location": "eastus",
    "baselineResourceGroup": "rg-old",
    "baselineKind": "azure-app",
    "windowResourceGroup": "rg-window",
    "baselineApi": "api-old",
    "baselineEnvironment": "env-old",
    "windowEnvironment": "env-window",
    "studioProjectId": "33333333-3333-4333-8333-333333333333",
}


class TestWindowTarget(unittest.TestCase):
    def test_receipt_pins_exact_bytes_and_distinct_paths(self):
        raw = json.dumps(VALID, indent=2).encode()
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "target.json"
            path.write_bytes(raw)
            receipt = target_receipt(path)
        self.assertEqual(receipt["targetSha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(receipt["status"], "offline_target_parsed")
        self.assertIn("/resourceGroups/rg-old/", receipt["baselineApiId"])
        self.assertIn("/resourceGroups/rg-window/", receipt["windowEnvironmentId"])

    def test_exact_account_match(self):
        target = parse_target(json.dumps(VALID).encode())
        verify_account(target, tenant_id=VALID["tenantId"], subscription_id=VALID["subscriptionId"])
        for tenant, sub in ((VALID["tenantId"], VALID["tenantId"]),
                            (VALID["subscriptionId"], VALID["subscriptionId"]),
                            ("", VALID["subscriptionId"])):
            with self.subTest(tenant=tenant, sub=sub), self.assertRaises(TargetError):
                verify_account(target, tenant_id=tenant, subscription_id=sub)

    def test_local_rollback_is_explicit_and_never_substitutes_an_azure_app(self):
        local = {k: v for k, v in VALID.items() if k not in {"baselineApi", "baselineEnvironment"}}
        local.update(baselineKind="local-wsl", baselineApiOrigin="http://127.0.0.1:8000",
                     baselineStudioOrigin="http://localhost:5173", baselineTree="a" * 40)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "target.json"
            path.write_text(json.dumps(local))
            receipt = target_receipt(path)
        self.assertNotIn("baselineApiId", receipt)
        self.assertEqual(receipt["baselineTree"], "a" * 40)
        for changes in ({"baselineApi": "old-azure-api"}, {"baselineApiOrigin": "http://localhost:8000"},
                        {"baselineTree": "main"}, {"baselineKind": "implicit"}):
            with self.assertRaises(TargetError):
                parse_target(json.dumps(local | changes).encode())

    def test_invalid_values_hold(self):
        for changes in (
            {"windowResourceGroup": "rg-old"},
            {"windowResourceGroup": "RG-OLD"},
            {"windowResourceGroup": "rg-window."},
            {"windowResourceGroup": "rg/../../old"},
            {"windowEnvironment": "env-old"},
            {"baselineApi": "api--old"},
            {"location": "east us"},
            {"tenantId": "00000000-0000-0000-0000-000000000000"},
            {"studioProjectId": "arbitrary"},
            {"location": False},
            {"token": "not permitted"},
        ):
            with self.subTest(changes=changes), self.assertRaises(TargetError):
                parse_target(json.dumps(VALID | changes).encode())

    def test_ambiguous_or_oversized_documents_hold(self):
        valid = json.dumps(VALID).encode()
        for raw in (b"{}", b"[]", b"\xff", valid + b" " * 8192,
                    valid[:-1] + b', "location": "eastus"}'):
            with self.subTest(prefix=raw[:20]), self.assertRaises(TargetError):
                parse_target(raw)


if __name__ == "__main__":
    unittest.main()
