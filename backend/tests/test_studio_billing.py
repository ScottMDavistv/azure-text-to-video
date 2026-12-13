"""Offline fixture contracts. No Azure, Fal or Key Vault requests."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from types import SimpleNamespace

from azure.core import MatchConditions
from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from project_access import AccessDenied, Actor
import studio_billing_routes as routes
from studio_billing_collect import __main__ as collector
from studio_billing_snapshot import decode, encode, snapshot


TENANT = "33333333-3333-4333-8333-333333333333"
PROJECT = "72300000-1234-4abc-8abc-01234567890a"
OWNER = "82300000-1234-4abc-8abc-01234567890a"
SUBSCRIPTION = "92300000-1234-4abc-8abc-01234567890a"
OTHER = "92300000-1234-4abc-8abc-01234567890b"
TIME = datetime(2026, 12, 12, 20, 0, 0, tzinfo=timezone.utc)
CURRENCY = "USD"
FAL = "example-dev"
ENDPOINT = f"/projects/{PROJECT}/studio-billing"
AUTH = {"Authorization": "Bearer local-fake-identity"}
FAL_ENV = {"STUDIO_BILLING_FAL_VAULT": "fixture-billing-vault", "STUDIO_BILLING_FAL_SECRET_VERSION": "a" * 32}
SETTINGS = {
    "ENABLE_STUDIO_BILLING_READS": "true", "STUDIO_BILLING_ENV": "dev",
    "STUDIO_BILLING_PROJECT_ID": PROJECT, "STUDIO_BILLING_FAL_ACCOUNT": FAL,
    "STUDIO_BILLING_AZURE_SUBSCRIPTION": SUBSCRIPTION, "STUDIO_BILLING_STORAGE_ACCOUNT": "fixturebilling",
    "STUDIO_BILLING_READER_OBJECT_ID": OWNER, "STUDIO_BILLING_READER_TENANT_ID": TENANT,
    "STUDIO_BILLING_READER_CLIENT_ID": OTHER, "AZURE_CLIENT_ID": OWNER,
}


def fixture_azure(cents=Decimal("24.545"), sub=SUBSCRIPTION):
    return {"id": f"/subscriptions/{sub}/providers/Microsoft.CostManagement/Query/{OTHER}", "properties": {
        "nextLink": None, "columns": [{"name": "Currency", "type": "String"}, {"name": "PreTaxCost", "type": "Number"}],
        "rows": [["USD", cents]],
    }}


def test_fixed_provider_targets_and_cents_preserve_zero_and_round_decimals():
    calls = []

    def send(*args, **kwargs):
        calls.append((args[:3], kwargs))
        if args[0] == "GET":
            return {"username": FAL, "credits": {"current_balance": 0, "currency": "USD"}}
        return fixture_azure()

    assert collector.fal_read(FAL, "fixture-only", send=send) == (0, "USD")
    assert collector.azure_read(SUBSCRIPTION, "fixture-only", send=send) == (2455, "USD")
    assert calls == [(("GET", "api.fal.ai", "/v1/account/billing?expand=credits"), {}),
                     (("POST", "management.azure.com",
                       f"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.CostManagement/query?api-version=2025-03-01"),
                      {"body": collector.AZURE_QUERY})]
    assert collector.AZURE_QUERY["timeframe"] == "MonthToDate"
    assert collector.AZURE_QUERY["type"] == "ActualCost"
    assert collector.azure_read(SUBSCRIPTION, "fixture-only",
                                send=lambda *a, **kw: fixture_azure(0)) == (0, "USD")


@pytest.mark.parametrize("case", ["wrong sub", "partial", "empty", "multi", "non-usd", "forecast", "bool"])
def test_wrong_partial_or_unreliable_azure_results_are_unavailable(case):
    doc = fixture_azure(0, sub=OTHER if case == "wrong sub" else SUBSCRIPTION)
    p = doc["properties"]
    if case == "partial":
        p["nextLink"] = "https://example.invalid/more"
    elif case == "empty":
        p["rows"] = []
    elif case == "multi":
        p["rows"] *= 2
    elif case == "non-usd":
        p["rows"][0][0] = "EUR"
    elif case == "forecast":
        p["columns"][1]["name"] = "Forecast"
    elif case == "bool":
        p["rows"][0][1] = False
    with pytest.raises(collector.Unavailable):
        collector.azure_read(SUBSCRIPTION, "fixture-only", send=lambda *a, **kw: doc)


@pytest.mark.parametrize("status,error", [(204, collector.Unavailable), (302, collector.Unavailable),
                                         (403, collector.Unavailable), (404, collector.Unavailable),
                                         (429, collector.TryLater), (503, collector.TryLater)])
def test_transport_never_treats_no_data_as_zero_and_never_follows_redirect(status, error, monkeypatch):
    calls = []

    class Connection:
        def __init__(self, host, timeout):
            calls.append((host, timeout))

        def request(self, method, path, **kwargs):
            calls.append((method, path))

        def getresponse(self):
            @contextmanager
            def response():
                yield SimpleNamespace(status=status)
            return response()

        def close(self):
            calls.append("closed")

    monkeypatch.setattr(collector.http.client, "HTTPSConnection", Connection)
    with pytest.raises(error):
        collector.request_json("GET", collector.FAL_HOST, collector.FAL_PATH, "Key fixture-only")
    assert calls == [(collector.FAL_HOST, 7), ("GET", collector.FAL_PATH), "closed"]


def test_fal_and_key_vault_cannot_substitute_account_or_secret_version():
    with pytest.raises(collector.Unavailable):
        collector.fal_read(FAL, "fixture-only", send=lambda *a: {
            "username": "production", "credits": {"currency": "USD", "current_balance": 2200},
        })
    version = "a" * 32
    path = f"/secrets/studio-fal-credit-reader-dev/{version}"

    def vault(method, host, target, authorization):
        assert (method, host, target) == ("GET", "fixture-billing-vault.vault.azure.net", path + "?api-version=7.4")
        return {"id": "https://" + host + path, "value": "fixture-only"}

    assert collector.vault_read("fixture-billing-vault", version, "dev", "fixture-only", send=vault) == "fixture-only"
    with pytest.raises(collector.Unavailable):
        collector.vault_read("fixture-billing-vault", version, "dev", "fixture-only",
                             send=lambda *a: {"id": "https://wrong" + path, "value": "fixture-only"})


def raw(source, epoch=TIME, cents=2200, environment="dev", scope=None):
    scope = scope or (FAL if source == "fal" else SUBSCRIPTION)
    return encode(source, environment, scope, epoch, snapshot(source, environment, scope, epoch, cents, CURRENCY))


def test_absent_stale_and_prior_month_snapshots_never_display_as_current():
    assert decode(raw("azure", cents=None), "azure", "dev", SUBSCRIPTION, TIME) is None
    assert decode(raw("azure", cents=0), "azure", "dev", SUBSCRIPTION, TIME)["amount_cents"] == 0
    assert decode(raw("fal"), "fal", "dev", FAL, TIME + timedelta(hours=25)) is None
    prev = datetime(2026, 11, 30, 23, 55, tzinfo=timezone.utc)
    assert decode(raw("azure", epoch=prev), "azure", "dev", SUBSCRIPTION, prev + timedelta(minutes=10)) is None
    assert decode(raw("fal", epoch=TIME + timedelta(minutes=10)), "fal", "dev", FAL, TIME) is None
    with pytest.raises(ValueError):
        decode(raw("azure", scope=OTHER), "azure", "dev", SUBSCRIPTION, TIME)
    with pytest.raises(ValueError):
        decode(raw("fal", environment="production"), "fal", "dev", FAL, TIME)


def test_definite_unavailable_clears_one_card_but_transient_leaves_previous_timestamp():
    def no_data():
        raise collector.Unavailable("fixture")

    def retry_later():
        raise collector.TryLater("fixture")

    encoded, available = collector.observe("fal", "dev", FAL, TIME, no_data)
    assert not available and decode(encoded, "fal", "dev", FAL, TIME) is None
    with pytest.raises(collector.TryLater):
        collector.observe("fal", "dev", FAL, TIME, retry_later)


def test_old_writer_does_not_replace_later_observation_and_update_is_conditional():
    writes = []
    client = SimpleNamespace(
        get_blob_properties=lambda **_: SimpleNamespace(etag='"mock-2"', metadata={"checked": "2026-12-12T20:00:01.000Z"}),
        upload_blob=lambda payload, **opts: writes.append((payload, opts)),
    )
    assert not collector.publish(client, b"old", TIME)
    assert not writes
    assert collector.publish(client, b"new", TIME + timedelta(seconds=2))
    assert writes[0][0] == b"new"
    assert writes[0][1]["etag"] == '"mock-2"'
    assert writes[0][1]["match_condition"] is MatchConditions.IfNotModified


def test_same_slot_is_not_dispatched_again(monkeypatch):
    writes, outbound = [], []

    class Blob:
        def upload_blob(self, contents, *, overwrite, **_):
            assert not overwrite
            writes.append(contents)
            raise ResourceExistsError("fixture slot already fenced")

    @contextmanager
    def open_blob(name):
        assert name == "slots/azure/2026-12-12"
        yield Blob()

    @contextmanager
    def container(*args):
        yield SimpleNamespace(get_blob_client=open_blob)

    monkeypatch.setattr(collector, "open_billing_container", container)
    monkeypatch.setattr(collector, "ManagedIdentityCredential", lambda **_: outbound.append("unexpected"))
    monkeypatch.setattr(collector, "utc_now", lambda: TIME)
    assert collector.run(collector.config(SETTINGS, "azure")) == "already_checked"
    assert writes == [b"1"] and not outbound


@pytest.fixture
def api(monkeypatch):
    for name, value in SETTINGS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(routes, "get_jobs_table_client", lambda: object())
    monkeypatch.setattr(routes, "verified_actor", lambda *_: Actor(OWNER, True,
                        entra_tenant_id=TENANT, entra_object_id=OWNER))
    monkeypatch.setattr(routes, "require_project_role", lambda *_: True)
    monkeypatch.setattr(routes, "utc_now", lambda: TIME)
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app)


def mount_values(monkeypatch, values, calls):
    @contextmanager
    def blob(name):
        calls.append(name)
        if name not in values:
            raise ResourceNotFoundError("fixture missing")
        data = values[name]
        yield SimpleNamespace(download_blob=lambda **kw: SimpleNamespace(readall=lambda: data))

    @contextmanager
    def open_container(account, environment, identity):
        assert (account, environment, identity) == ("fixturebilling", "dev", OTHER)
        yield SimpleNamespace(get_blob_client=blob)

    monkeypatch.setattr(routes, "open_billing_container", open_container)


@pytest.mark.parametrize("missing", ["fal", "azure", None])
def test_api_sends_only_valid_independent_snapshots_even_with_intake_closed(api, monkeypatch, missing):
    values = {f"{s}.json": raw(s, cents=0 if s == "fal" else 2455) for s in ("fal", "azure") if s != missing}
    calls = []
    mount_values(monkeypatch, values, calls)
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    result = api.get(ENDPOINT, headers=AUTH)
    assert result.status_code == 200 and result.headers["cache-control"] == "private, no-store"
    payload = result.json()
    assert set(payload) == {"project_id", "environment", "fal", "azure"}
    for source, expected in (("fal", 0), ("azure", 2455)):
        card = payload[source]
        if missing == source:
            assert card is None
        else:
            assert card["binding"]["environment"] == "dev" and card["snapshot"]["amount_cents"] == expected
    assert calls == ["fal.json", "azure.json"]


def test_api_never_reads_billing_storage_for_no_auth_nonmember_or_wrong_project(api, monkeypatch):
    calls = []
    mount_values(monkeypatch, {}, calls)
    assert api.get(ENDPOINT).status_code == 401
    assert api.get(ENDPOINT + "?sub=" + OTHER, headers=AUTH).status_code == 400
    assert api.get(ENDPOINT.replace(PROJECT, OTHER), headers=AUTH).status_code == 403
    assert api.post(ENDPOINT, headers=AUTH).status_code == 405
    monkeypatch.setattr(routes, "verified_actor", lambda *_: Actor(OTHER, True,
                        entra_tenant_id=TENANT, entra_object_id=OTHER))
    assert api.get(ENDPOINT, headers=AUTH).status_code == 403
    monkeypatch.setattr(routes, "verified_actor", lambda *_: Actor(OWNER, True,
                        entra_tenant_id=TENANT, entra_object_id=OWNER))
    def deny(*_):
        raise AccessDenied("fixture nonmember")
    monkeypatch.setattr(routes, "require_project_role", deny)
    assert api.get(ENDPOINT, headers=AUTH).status_code == 403
    assert not calls


def test_api_default_off_and_corrupt_row_does_not_poison_other_card(api, monkeypatch):
    calls = []
    mount_values(monkeypatch, {"azure.json": raw("azure"), "fal.json": b'{"bad":"private fixture"}'}, calls)
    monkeypatch.delenv("ENABLE_STUDIO_BILLING_READS")
    assert api.get(ENDPOINT, headers=AUTH).status_code == 404 and not calls
    monkeypatch.setenv("ENABLE_STUDIO_BILLING_READS", "true")
    res = api.get(ENDPOINT, headers=AUTH)
    assert res.status_code == 200 and res.json()["fal"] is None and res.json()["azure"] is not None
    assert "private fixture" not in res.text


def test_collector_to_studio_with_fake_services(api, monkeypatch):
    blobs, calls, outbound = {}, [], []

    class LocalBlob:
        def __init__(self, name):
            self.name = name

        def upload_blob(self, contents, *, overwrite, **options):
            if self.name in blobs and not overwrite:
                raise ResourceExistsError("fixture slot already fenced")
            blobs[self.name] = contents

        def get_blob_properties(self, **_):
            raise ResourceNotFoundError("fixture missing first version")

    @contextmanager
    def local_blob(name):
        yield LocalBlob(name)

    @contextmanager
    def container(*_):
        yield SimpleNamespace(get_blob_client=local_blob)

    @contextmanager
    def local_identity(*, client_id):
        assert client_id == OWNER
        yield SimpleNamespace(get_token=lambda scope: SimpleNamespace(token="fixture-only"))

    class LocalHTTP:
        def __init__(self, host, timeout):
            self.host = host

        def request(self, method, path, *, body, headers):
            self.path = path
            outbound.append((method, self.host, path))
            assert headers["Authorization"].endswith(" fixture-only")
            if self.host == collector.ARM_HOST:
                assert json.loads(body) == collector.AZURE_QUERY
            else:
                assert body is None

        @contextmanager
        def getresponse(self):
            if self.host == collector.FAL_HOST:
                payload = {"username": FAL, "credits": {"current_balance": 22.24, "currency": "USD"},
                           "not_for_studio": "provider-fixture-raw"}
            elif self.host == collector.ARM_HOST:
                payload = fixture_azure(0)
                payload["not_for_studio"] = "provider-fixture-raw"
            else:
                payload = {"id": "https://" + self.host + self.path.split("?")[0], "value": "fixture-only"}
            body = json.dumps(payload).encode()
            yield SimpleNamespace(status=200, getheader=lambda name: "application/json" if name == "content-type" else None,
                                  read=lambda length: body[:length])

        def close(self):
            pass

    monkeypatch.setattr(collector, "open_billing_container", container)
    monkeypatch.setattr(collector, "ManagedIdentityCredential", local_identity)
    monkeypatch.setattr(collector.http.client, "HTTPSConnection", LocalHTTP)
    monkeypatch.setattr(collector, "utc_now", lambda: TIME)
    env = SETTINGS | FAL_ENV
    assert collector.run(collector.config(env, "fal")) == "available"
    assert collector.run(collector.config(env, "azure")) == "available"
    assert collector.run(collector.config(env, "azure")) == "already_checked"
    expected_hosts = ["fixture-billing-vault.vault.azure.net", collector.FAL_HOST, collector.ARM_HOST]
    assert [host for _, host, _ in outbound] == expected_hosts
    mount_values(monkeypatch, blobs, calls)
    article = api.get(ENDPOINT, headers=AUTH)
    content = article.json()
    assert article.status_code == 200
    assert content["fal"]["snapshot"]["amount_cents"] == 2224
    assert content["azure"]["snapshot"]["amount_cents"] == 0
    assert not any(b"fixture-only" in value or b"provider-fixture-raw" in value for value in blobs.values())
    assert "fixture-only" not in article.text and "provider-fixture-raw" not in article.text
    assert [host for _, host, _ in outbound] == expected_hosts  # no provider/Key Vault call from API
