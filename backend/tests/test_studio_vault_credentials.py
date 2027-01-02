"""Offline Vault tests: no Azure, Entra, Fal, or external network calls."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import sys
from types import SimpleNamespace
from uuid import UUID

import pytest

from studio_vault_credentials import (
    VaultCredentialUnavailable, credential_expiration, read_render_key, read_settlement_keys,
)

NOW = datetime(2026, 12, 5, tzinfo=timezone.utc)
URL = "https://offline-vault.vault.azure.net"
RENDER, SETTLEMENT = (str(UUID(int=i)) for i in (1, 2))
VERSIONS = {"fal-render": "a" * 32, "fal-billing-read": "b" * 32,
            "fal-requests-read": "c" * 32}
ENV = {
    "STUDIO_FAL_VAULT_NAME": "offline-vault",
    "STUDIO_FAL_RENDER_CLIENT_ID": RENDER,
    "STUDIO_FAL_SETTLEMENT_CLIENT_ID": SETTLEMENT,
    "STUDIO_FAL_RENDER_SECRET_VERSION": VERSIONS["fal-render"],
    "STUDIO_FAL_BILLING_SECRET_VERSION": VERSIONS["fal-billing-read"],
    "STUDIO_FAL_REQUESTS_SECRET_VERSION": VERSIONS["fal-requests-read"],
}


class FixtureVault:
    def __init__(self, **overrides):
        self.overrides = overrides
        self.trace = []

    @contextmanager
    def client(self, url, client_id):
        self.trace.append(("open", url, client_id))
        try:
            yield self
        finally:
            self.trace.append(("closed",))

    def get_secret(self, name, version, **kwargs):
        self.trace.append(("get", name, version))
        assert kwargs == {"logging_enable": False}
        changes = self.overrides.get(name, {})
        if isinstance(changes, Exception):
            raise changes
        return SimpleNamespace(
            id=changes.get("id", f"{URL}/secrets/{name}/{version}"),
            value=changes.get("value", f"{name}:fixture-only"),
            properties=SimpleNamespace(
                enabled=changes.get("enabled", True),
                expires_on=changes.get("expires_on", NOW + timedelta(days=1)),
                not_before=changes.get("not_before"),
            ),
        )


def run(reader, fixture, identity, **overrides):
    return reader(env={**ENV, "AZURE_CLIENT_ID": identity, **overrides},
                  client_factory=fixture.client, clock=lambda: NOW)


def test_render_reads_only_one_exact_version():
    f = FixtureVault()
    assert run(read_render_key, f, RENDER, STUDIO_FAL_BILLING_SECRET_VERSION="") == "fal-render:fixture-only"
    assert f.trace == [("open", URL, RENDER), ("get", "fal-render", VERSIONS["fal-render"]), ("closed",)]


def test_settlement_reads_the_two_exact_versions_in_order():
    f = FixtureVault()
    assert run(read_settlement_keys, f, SETTLEMENT, STUDIO_FAL_RENDER_SECRET_VERSION="") == (
        "fal-billing-read:fixture-only", "fal-requests-read:fixture-only")
    assert f.trace == [
        ("open", URL, SETTLEMENT),
        ("get", "fal-billing-read", VERSIONS["fal-billing-read"]),
        ("get", "fal-requests-read", VERSIONS["fal-requests-read"]),
        ("closed",),
    ]


def test_readiness_probe_releases_only_the_earliest_expiry():
    f = FixtureVault(**{"fal-billing-read": {"expires_on": NOW + timedelta(hours=2)}})
    result = credential_expiration("settlement", env={**ENV, "AZURE_CLIENT_ID": SETTLEMENT},
                                   client_factory=f.client, clock=lambda: NOW)
    assert result == NOW + timedelta(hours=2)
    assert f.trace[-1] == ("closed",)


@pytest.mark.parametrize("reader,identity,changes", [
    (read_render_key, SETTLEMENT, {}),
    (read_settlement_keys, RENDER, {}),
    (read_render_key, RENDER, {"STUDIO_FAL_SETTLEMENT_CLIENT_ID": RENDER}),
    (read_render_key, RENDER, {"STUDIO_FAL_SETTLEMENT_CLIENT_ID": ""}),
    (read_render_key, RENDER, {"STUDIO_FAL_VAULT_NAME": "example.invalid"}),
    (read_render_key, RENDER, {"STUDIO_FAL_VAULT_NAME": "https://offline-vault"}),
    (read_render_key, RENDER, {"STUDIO_FAL_VAULT_NAME": "offline-vault\n"}),
    (read_render_key, RENDER, {"STUDIO_FAL_RENDER_SECRET_VERSION": ""}),
    (read_render_key, RENDER, {"STUDIO_FAL_RENDER_SECRET_VERSION": "A" * 32}),
    (read_settlement_keys, SETTLEMENT, {"STUDIO_FAL_REQUESTS_SECRET_VERSION": "latest"}),
    (read_render_key, RENDER, {"FAL_API_KEY": ""}),
    (read_settlement_keys, SETTLEMENT, {"FAL_BILLING_KEY": "fixture-legacy-key"}),
])
def test_wrong_scope_or_unpinned_configuration_stops_before_open(reader, identity, changes):
    f = FixtureVault()
    with pytest.raises(VaultCredentialUnavailable, match="^Worker credential unavailable$"):
        run(reader, f, identity, **changes)
    assert f.trace == []


@pytest.mark.parametrize("drift", [
    {"enabled": False}, {"enabled": 1}, {"expires_on": None},
    {"expires_on": NOW}, {"expires_on": NOW.replace(tzinfo=None)},
    {"not_before": NOW + timedelta(milliseconds=1)},
    {"id": f"{URL}/secrets/fal-render/" + "9" * 32},
    {"id": f"{URL}/secrets/fal-requests-read/{VERSIONS['fal-render']}"},
    {"id": f"https://other-vault.vault.azure.net/secrets/fal-render/{VERSIONS['fal-render']}"},
    {"value": "not-a-key"}, {"value": "fixture:two:colons"},
    {"value": "a: secret"}, {"value": "a:secret\n"}, {"value": "a:" + "x" * 511},
])
def test_disabled_expired_wrong_or_malformed_version_holds(drift):
    f = FixtureVault(**{"fal-render": drift})
    with pytest.raises(VaultCredentialUnavailable):
        run(read_render_key, f, RENDER)
    assert f.trace[-1] == ("closed",)


@pytest.mark.parametrize("second", [
    RuntimeError("provider-body-with-fake-credential"),
    {"value": "fal-billing-read:another-value"},
])
def test_settlement_holds_without_returning_partial_keys_or_raw_errors(second, capsys, caplog):
    f = FixtureVault(**{"fal-requests-read": second})
    with pytest.raises(VaultCredentialUnavailable) as caught:
        run(read_settlement_keys, f, SETTLEMENT)
    assert str(caught.value) == "Worker credential unavailable"
    assert caught.value.__context__ is None
    frame = caught.value.__traceback__
    while frame is not None:
        assert frame.tb_frame.f_code.co_name != "_read_checked"
        frame = frame.tb_next
    assert f.trace[-1] == ("closed",)
    assert capsys.readouterr() == ("", "")
    assert not caplog.records


def test_production_factory_selects_managed_identity_and_disables_diagnostics(monkeypatch):
    trace = []
    identity = object()
    fixture = FixtureVault()

    @contextmanager
    def managed(**options):
        trace.append(("identity", options))
        yield identity
        trace.append(("identity closed",))

    @contextmanager
    def vault(**options):
        trace.append(("vault", options))
        yield fixture
        trace.append(("vault closed",))

    import azure.identity
    monkeypatch.setattr(azure.identity, "ManagedIdentityCredential", managed)
    monkeypatch.setitem(sys.modules, "azure.keyvault.secrets", SimpleNamespace(SecretClient=vault))
    result = read_render_key(env={**ENV, "AZURE_CLIENT_ID": RENDER}, clock=lambda: NOW)
    assert result == "fal-render:fixture-only"
    assert trace == [
        ("identity", {"client_id": RENDER, "retry_total": 0, "connection_timeout": 5, "read_timeout": 5}),
        ("vault", {"vault_url": URL, "credential": identity,
                   "verify_challenge_resource": True, "retry_total": 0,
                   "permit_redirects": False, "logging_enable": False,
                   "connection_timeout": 5, "read_timeout": 5}),
        ("vault closed",), ("identity closed",),
    ]
    assert fixture.trace == [("get", "fal-render", VERSIONS["fal-render"])]


# R184 P11d (12-22): the pilot team's render key has its own secret name; "fal-render" holds the owner's personal key.
def test_render_secret_name_setting_reads_only_that_secret():
    f = FixtureVault()
    assert run(read_render_key, f, RENDER, STUDIO_FAL_RENDER_SECRET_NAME="team-fal-render") == "team-fal-render:fixture-only"
    assert f.trace == [("open", URL, RENDER), ("get", "team-fal-render", VERSIONS["fal-render"]), ("closed",)]


@pytest.mark.parametrize("name", ["", "Team-fal-render", "team--render", "-team", "team-", "fal-billing-read",
                                  "fal-requests-read", "fal-adopter-read", "a" * 80, "team_fal", 7])
def test_a_bad_or_read_key_render_secret_name_stops_before_open(name):
    f = FixtureVault()
    with pytest.raises(VaultCredentialUnavailable):
        run(read_render_key, f, RENDER, STUDIO_FAL_RENDER_SECRET_NAME=name)
    assert f.trace == []


def test_the_render_secret_name_does_not_change_settlement_reads():
    f = FixtureVault()
    assert run(read_settlement_keys, f, SETTLEMENT, STUDIO_FAL_RENDER_SECRET_NAME="team-fal-render") == (
        "fal-billing-read:fixture-only", "fal-requests-read:fixture-only")


# R184 (12-23): the team READ keys have their own secrets; "fal-billing-read"/"fal-requests-read" hold personal keys.
def test_settlement_read_secret_name_settings_read_only_those_secrets():
    f = FixtureVault()
    out = run(read_settlement_keys, f, SETTLEMENT, STUDIO_FAL_BILLING_SECRET_NAME="team-fal-billing-read",
              STUDIO_FAL_REQUESTS_SECRET_NAME="team-fal-requests-read")
    assert out == ("team-fal-billing-read:fixture-only", "team-fal-requests-read:fixture-only")
    assert [t[1] for t in f.trace if t[0] == "get"] == ["team-fal-billing-read", "team-fal-requests-read"]


def test_unset_read_names_keep_the_historical_secrets():
    f = FixtureVault()
    assert run(read_settlement_keys, f, SETTLEMENT) == ("fal-billing-read:fixture-only", "fal-requests-read:fixture-only")


@pytest.mark.parametrize("names", [
    {"STUDIO_FAL_BILLING_SECRET_NAME": "Team-billing"},
    {"STUDIO_FAL_BILLING_SECRET_NAME": "team--billing"},
    {"STUDIO_FAL_BILLING_SECRET_NAME": "fal-render"},                       # never a render secret
    {"STUDIO_FAL_BILLING_SECRET_NAME": "same", "STUDIO_FAL_REQUESTS_SECRET_NAME": "same"},
    {"STUDIO_FAL_REQUESTS_SECRET_NAME": "fal-billing-read"},               # collides with the other read secret
    {"STUDIO_FAL_BILLING_SECRET_NAME": "team-render", "STUDIO_FAL_RENDER_SECRET_NAME": "team-render"},
    {"STUDIO_FAL_BILLING_SECRET_NAME": ""},
])
def test_bad_read_secret_names_stop_before_open(names):
    f = FixtureVault()
    with pytest.raises(VaultCredentialUnavailable):
        run(read_settlement_keys, f, SETTLEMENT, **names)
    assert f.trace == []


def test_a_render_name_equal_to_a_configured_read_name_is_refused():
    f = FixtureVault()
    with pytest.raises(VaultCredentialUnavailable):
        run(read_render_key, f, RENDER, STUDIO_FAL_RENDER_SECRET_NAME="team-fal-billing-read",
            STUDIO_FAL_BILLING_SECRET_NAME="team-fal-billing-read")
    assert f.trace == []


def test_the_vaults_own_end_dates_are_kept_by_name_and_version_and_never_a_value():
    from studio_vault_credentials import ENDS
    ENDS.clear()
    f = FixtureVault(**{"fal-billing-read": {"expires_on": NOW + timedelta(hours=2)}})
    keys = run(read_settlement_keys, f, SETTLEMENT)
    assert sorted(n for n, _ in ENDS) == ["fal-billing-read", "fal-requests-read"] and ENDS[next(k for k in ENDS if k[0] == "fal-billing-read")] == (NOW + timedelta(hours=2)).isoformat()
    assert not any(k in repr(ENDS) for k in keys)
