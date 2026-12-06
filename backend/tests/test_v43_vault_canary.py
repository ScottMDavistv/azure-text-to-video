from datetime import datetime, timezone, timedelta
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from v43_vault_canary import VaultCanaryHeld, verify_canary

NOW = datetime(2026, 12, 6, tzinfo=timezone.utc)
PLAN = {
    "run_id": "0123456789ab", "vault_name": "a18-demo-vault", "version": "e" * 32,
    "expected_client_id": "11111111-1111-4111-8111-111111111111",
    "active_client_id": "11111111-1111-4111-8111-111111111111",
    "api_client_id": "22222222-2222-4222-8222-222222222222",
    "worker_client_id": "33333333-3333-4333-8333-333333333333",
    "now": NOW,
}
HOST = "https://a18-demo-vault.vault.azure.net"
SECRET = HOST + "/secrets/a18-proof-0123456789ab/" + PLAN["version"]


def test_pinned_canary_read_receipt_contains_no_value():
    read = Mock(return_value=(SECRET, True, NOW + timedelta(hours=1)))
    result = verify_canary(**PLAN, read=read)
    assert result == {"status": "pinned_canary_read", "version": "e" * 32, "secretId": SECRET}
    read.assert_called_once_with(HOST, PLAN["active_client_id"], "a18-proof-0123456789ab", "e" * 32)


@pytest.mark.parametrize("change", [
    {"version": ""}, {"vault_name": "bad.vault.azure.net"},
    {"active_client_id": PLAN["api_client_id"]}, {"worker_client_id": PLAN["active_client_id"]},
])
def test_invalid_inputs_get_no_vault_call(change):
    read = Mock()
    with pytest.raises(VaultCanaryHeld):
        verify_canary(**(PLAN | change), read=read)
    read.assert_not_called()


@pytest.mark.parametrize("receipt", [
    (SECRET, True, NOW), (SECRET, False, NOW + timedelta(hours=1)),
    (SECRET.replace("vault.azure.net", "example.com"), True, NOW + timedelta(hours=1)),
])
def test_wrong_or_inactive_version_is_not_accepted(receipt):
    with pytest.raises(VaultCanaryHeld):
        verify_canary(**PLAN, read=Mock(return_value=receipt))
