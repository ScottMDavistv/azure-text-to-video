from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from v43_private_native import Binding, native_bearer_factory
from v43_restore_gate import RestoreHeld

NOW = datetime(2026, 12, 6, 21, tzinfo=timezone.utc)
STOP = NOW + timedelta(minutes=1)
PIN = Binding("named-inside", "job-execution-and-replica",
              "11111111-1111-4111-8111-111111111111",
              "22222222-2222-4222-8222-222222222222",
              "/subscriptions/33333333-3333-4333-8333-333333333333/resourceGroups/isolated-group/"
              "providers/Microsoft.ManagedIdentity/userAssignedIdentities/staged-worker")


class NativeTests(unittest.TestCase):
    def test_only_exact_managed_identity_and_azure_audience(self):
        instance = Mock()
        instance.get_token.return_value = SimpleNamespace(token="fixture.opaque", expires_on=int(STOP.timestamp()))
        constructor = Mock(return_value=instance)
        f = native_bearer_factory(PIN, verified_readback=lambda: PIN, expected_deadline=STOP,
                                  clock=lambda: NOW, credential_factory=constructor)
        b = f("https://storage.azure.com", STOP)
        constructor.assert_called_once_with(client_id=PIN.client_id, retry_total=0, connection_timeout=5, read_timeout=5)
        instance.get_token.assert_called_once_with("https://storage.azure.com/.default")
        self.assertEqual(b.principal_id, PIN.principal_id)
        self.assertNotIn("fixture.opaque", repr(b))
        with self.assertRaisesRegex(RestoreHeld, "audience"):
            f("https://not-authorized.example", STOP)

    def test_drift_refuses_before_creating_provider(self):
        constructor = Mock()
        f = native_bearer_factory(PIN, verified_readback=lambda: replace(PIN, source_id="outside"),
                                  expected_deadline=STOP, clock=lambda: NOW, credential_factory=constructor)
        with self.assertRaisesRegex(RestoreHeld, "differs"):
            f("https://storage.azure.com", STOP)
        constructor.assert_not_called()

    def test_expired_or_late_token_cannot_be_returned(self):
        instance = Mock()
        instance.get_token.return_value = SimpleNamespace(token="mock", expires_on=int(NOW.timestamp()))
        f = native_bearer_factory(PIN, verified_readback=lambda: PIN, expected_deadline=STOP,
                                  clock=lambda: NOW, credential_factory=lambda **k: instance)
        with self.assertRaisesRegex(RestoreHeld, "expired"):
            f("https://vault.azure.net", STOP)
        f = native_bearer_factory(PIN, verified_readback=lambda: PIN, expected_deadline=STOP,
                                  clock=lambda: STOP, credential_factory=lambda **k: self.fail("late credential"))
        with self.assertRaisesRegex(RestoreHeld, "deadline"):
            f("https://vault.azure.net", STOP)
