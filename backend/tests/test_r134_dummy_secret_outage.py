"""R134 offline proof: vault isolation, denied reads, rotation/revocation,
outage holds and output redaction. Dummy secrets and mocked Vault/Fal only;
no Azure, Entra, Fal or network call is possible from these tests."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import logging
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest
import requests
from azure.core.exceptions import (
    ClientAuthenticationError, HttpResponseError, ResourceNotFoundError, ServiceRequestError,
    ServiceResponseError,
)

import studio_runtime_readiness as readiness
from studio_vault_credentials import (
    VaultCredentialUnavailable, credential_expiration, read_render_key, read_settlement_keys,
)

NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)
URL = "https://offline-vault.vault.azure.net"
RENDER, SETTLEMENT = (str(UUID(int=i)) for i in (11, 12))
PROJECT = "c7e6a845-cb0c-468c-9a18-1e9df0b20545"
V1 = {"fal-render": "1" * 32, "fal-billing-read": "2" * 32, "fal-requests-read": "3" * 32}
V2_RENDER = "4" * 32
# Dummy values carrying a sentinel. A real key never appears in these tests.
SENTINEL = "R134DUMMYSENTINEL"
DUMMY = {name: f"dummy-{name}:{SENTINEL}-{version[:4]}" for name, version in V1.items()}
DUMMY[("fal-render", V2_RENDER)] = f"dummy-render-v2:{SENTINEL}-v2"
ENV = {
    "STUDIO_FAL_VAULT_NAME": "offline-vault",
    "STUDIO_FAL_RENDER_CLIENT_ID": RENDER,
    "STUDIO_FAL_SETTLEMENT_CLIENT_ID": SETTLEMENT,
    "STUDIO_FAL_RENDER_SECRET_VERSION": V1["fal-render"],
    "STUDIO_FAL_BILLING_SECRET_VERSION": V1["fal-billing-read"],
    "STUDIO_FAL_REQUESTS_SECRET_VERSION": V1["fal-requests-read"],
}


def http_error(status):
    error = HttpResponseError(message=f"status {status}; body echoes {SENTINEL}")
    error.status_code = status
    return error


class DummyVault:
    """Holds versioned dummy secrets and enforces per-identity RBAC like Azure."""

    def __init__(self, *, fail=None, disabled=(), expired=()):
        self.grants = {RENDER: {"fal-render"}, SETTLEMENT: {"fal-billing-read", "fal-requests-read"}}
        self.fail, self.disabled, self.expired = fail or {}, set(disabled), set(expired)
        self.trace = []

    @contextmanager
    def client(self, url, client_id):
        self.trace.append(("open", client_id))
        self.identity = client_id
        try:
            yield self
        finally:
            self.trace.append(("closed",))

    def get_secret(self, name, version, **kwargs):
        self.trace.append(("get", name, version))
        if name in self.fail:
            raise self.fail[name]
        if name not in self.grants.get(self.identity, set()):
            raise http_error(403)
        value = DUMMY.get((name, version)) or (DUMMY[name] if V1.get(name) == version else None)
        if value is None:
            raise ResourceNotFoundError(message=f"no version; {SENTINEL}")
        expires = NOW - timedelta(seconds=1) if (name, version) in self.expired else NOW + timedelta(days=30)
        return SimpleNamespace(id=f"{URL}/secrets/{name}/{version}", value=value,
                               properties=SimpleNamespace(enabled=(name, version) not in self.disabled,
                                                          expires_on=expires, not_before=None))


def read(reader, vault, identity, **env):
    return reader(env={**ENV, "AZURE_CLIENT_ID": identity, **env}, client_factory=vault.client, clock=lambda: NOW)


def assert_redacted(caught, capsys, caplog):
    assert str(caught.value) == "Worker credential unavailable"
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    out, err = capsys.readouterr()
    for surface in (str(caught.value), repr(caught.value), out, err, caplog.text):
        assert SENTINEL not in surface


# ---- isolation -------------------------------------------------------------

def test_r134_iso_01_render_identity_reads_only_its_pinned_render_secret():
    vault = DummyVault()
    assert read(read_render_key, vault, RENDER) == DUMMY["fal-render"]
    assert [t for t in vault.trace if t[0] == "get"] == [("get", "fal-render", V1["fal-render"])]


def test_r134_iso_02_settlement_identity_never_requests_the_render_secret():
    vault = DummyVault()
    assert read(read_settlement_keys, vault, SETTLEMENT) == (DUMMY["fal-billing-read"], DUMMY["fal-requests-read"])
    assert {t[1] for t in vault.trace if t[0] == "get"} == {"fal-billing-read", "fal-requests-read"}


# ---- denied reads ----------------------------------------------------------

@pytest.mark.parametrize("error", [http_error(401), http_error(403), ResourceNotFoundError(message=SENTINEL),
                                   ClientAuthenticationError(message=SENTINEL)])
def test_r134_deny_01_denied_render_read_holds_redacted_with_one_attempt(error, capsys, caplog):
    vault = DummyVault(fail={"fal-render": error})
    caplog.set_level(logging.DEBUG)
    with pytest.raises(VaultCredentialUnavailable) as caught:
        read(read_render_key, vault, RENDER)
    assert vault.trace == [("open", RENDER), ("get", "fal-render", V1["fal-render"]), ("closed",)]
    assert_redacted(caught, capsys, caplog)


def test_r134_deny_02_second_settlement_denial_returns_no_partial_key(capsys, caplog):
    vault = DummyVault(fail={"fal-requests-read": http_error(403)})
    with pytest.raises(VaultCredentialUnavailable) as caught:
        read(read_settlement_keys, vault, SETTLEMENT)
    assert [t[1] for t in vault.trace if t[0] == "get"] == ["fal-billing-read", "fal-requests-read"]
    assert_redacted(caught, capsys, caplog)


def test_r134_deny_03_render_identity_cannot_obtain_settlement_keys_even_if_misconfigured():
    vault = DummyVault()
    swapped = {"STUDIO_FAL_SETTLEMENT_CLIENT_ID": RENDER, "STUDIO_FAL_RENDER_CLIENT_ID": SETTLEMENT}
    with pytest.raises(VaultCredentialUnavailable):
        read(read_settlement_keys, vault, RENDER, **swapped)
    # The swapped config is accepted locally but the vault's RBAC denies the read.
    assert ("get", "fal-billing-read", V1["fal-billing-read"]) in vault.trace
    assert not any(t[0] == "get" and t[1] == "fal-requests-read" for t in vault.trace)


# ---- rotation and revocation -----------------------------------------------

def test_r134_rot_01_rotation_reads_exactly_the_new_pinned_version():
    vault = DummyVault(disabled={("fal-render", V1["fal-render"])})
    assert read(read_render_key, vault, RENDER, STUDIO_FAL_RENDER_SECRET_VERSION=V2_RENDER) == \
        DUMMY[("fal-render", V2_RENDER)]
    assert [t for t in vault.trace if t[0] == "get"] == [("get", "fal-render", V2_RENDER)]


def test_r134_rot_02_old_pin_after_revocation_holds_and_never_falls_back_to_new():
    vault = DummyVault(disabled={("fal-render", V1["fal-render"])})
    with pytest.raises(VaultCredentialUnavailable):
        read(read_render_key, vault, RENDER)
    assert [t for t in vault.trace if t[0] == "get"] == [("get", "fal-render", V1["fal-render"])]


def test_r134_rot_03_expired_version_holds_and_probe_reports_no_expiry():
    vault = DummyVault(expired={("fal-billing-read", V1["fal-billing-read"])})
    with pytest.raises(VaultCredentialUnavailable):
        credential_expiration("settlement", env={**ENV, "AZURE_CLIENT_ID": SETTLEMENT},
                              client_factory=vault.client, clock=lambda: NOW)


def test_r134_rot_04_readiness_from_old_pin_is_not_shown_after_rotation():
    class Table:
        def __init__(self):
            self.rows = {}

        def get_entity(self, partition_key, row_key):
            if row_key not in self.rows:
                raise ResourceNotFoundError(message="missing")
            return self.rows[row_key]

        def create_entity(self, entity, **_):
            self.rows[entity["RowKey"]] = entity

    table, env = Table(), dict(ENV)
    checked = NOW - timedelta(minutes=1)
    readiness.publish(table, project=PROJECT, role="render", client_id=RENDER,
                      config=readiness.config_hash(env, "render"), checked=checked,
                      expires=NOW + timedelta(days=30))
    assert readiness.read_public(table, PROJECT, env=env, now=NOW)["render"]["state"] == "verified"
    env["STUDIO_FAL_RENDER_SECRET_VERSION"] = V2_RENDER
    assert readiness.read_public(table, PROJECT, env=env, now=NOW)["render"]["state"] == "unverified"


# ---- outages ---------------------------------------------------------------

@pytest.mark.parametrize("error", [ServiceRequestError(message=SENTINEL), ServiceResponseError(message=SENTINEL),
                                   http_error(429), http_error(500), http_error(503), TimeoutError(SENTINEL)])
def test_r134_out_01_vault_outage_holds_once_without_retry_or_fallback(error, capsys, caplog, monkeypatch):
    monkeypatch.setenv("FAL_KEY", "dummy-env-fallback:" + SENTINEL)  # must never be used
    vault = DummyVault(fail={"fal-render": error})
    with pytest.raises(VaultCredentialUnavailable) as caught:
        read(read_render_key, vault, RENDER)
    assert vault.trace.count(("get", "fal-render", V1["fal-render"])) == 1
    assert vault.trace[-1] == ("closed",)
    assert_redacted(caught, capsys, caplog)


def test_r134_out_02_outage_during_probe_publishes_unavailable_not_verified():
    vault = DummyVault(fail={"fal-render": http_error(503)})
    with pytest.raises(VaultCredentialUnavailable):
        credential_expiration("render", env={**ENV, "AZURE_CLIENT_ID": RENDER},
                              client_factory=vault.client, clock=lambda: NOW)

    class Table:
        rows = {}

        def get_entity(self, partition_key, row_key):
            raise ResourceNotFoundError(message="missing")

        def create_entity(self, entity, **_):
            self.rows[entity["RowKey"]] = entity

    table = Table()
    readiness.publish(table, project=PROJECT, role="render", client_id=RENDER,
                      config=readiness.config_hash(ENV, "render"), checked=NOW, expires=None)
    row = table.rows[f"{PROJECT}:render"]
    assert row["state"] == "unavailable" and row["expiresAt"] == ""
    assert SENTINEL not in repr(row)


def test_r134_out_03_mocked_fal_outage_holds_and_redacts(monkeypatch, capsys, caplog):
    import json
    import fal_auth_diagnostic
    import worker_runtime

    key = f"dummy-fal-id:{SENTINEL}"
    fake_get = Mock(side_effect=requests.Timeout(f"Authorization: Key {key}"))
    worker = Mock(side_effect=AssertionError("diagnostic must not start the worker"))
    monkeypatch.setenv("FAL_KEY", key)
    monkeypatch.setenv("FAL_MODEL_ID", "fal-ai/fixture-model")
    monkeypatch.setattr(fal_auth_diagnostic.requests, "get", fake_get)
    monkeypatch.setattr(worker_runtime, "run_worker", worker)
    assert worker_runtime.main(["--verify-fal"]) == 4
    fake_get.assert_called_once()
    worker.assert_not_called()
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert report["request_submitted"] is False and report["billable_generation_requested"] is False
    for surface in (out, err, caplog.text):
        assert SENTINEL not in surface
