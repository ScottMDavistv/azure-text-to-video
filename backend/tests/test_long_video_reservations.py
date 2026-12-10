"""LV-02, synthetic only: production API entry and the shared one-clip ETag ledger."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from threading import Barrier
from unittest.mock import Mock

from azure.core.exceptions import ServiceResponseError
from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

import long_video_reservations as reservations
import long_video_routes as routes
from deadline_send import emulate_dispatch
from long_video_plan import QuoteLimits
from duration_policy import WAN26_PROFILE
from finance_controls import FinanceDenied, PARTITION, scope_key
from main import app
from paid_admission import _admit_reserved_request, duration_key
from project_access import Actor
from project_models import Project, ProjectRole
from test_finance_concurrency import SimulatedTable, initial
from test_long_video_quote import (AUTH, BRIEF, LIMITS, OTHER_OWNER, OTHER_PROJECT,
                                   OWNER, PROJECT, PROMPT, plan)

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
URL = f"/projects/{PROJECT}/long-video/quotes"


class FakeTable(SimulatedTable):
    def __init__(self, *, cents=600, seconds=60):
        records = initial(PROJECT, ceiling=cents)
        for row in records.values():
            row["currency"] = "USD"
        d = duration_key(PROJECT)
        records[d] = {"PartitionKey": PARTITION, "RowKey": d, "ceilingSeconds": seconds,
                      "usedSeconds": 0, "reservedSeconds": 0}
        super().__init__(records)
        self.calls = []
        self.created = []
        self.await_both = None
        self.before_dispatch = None
        self.lose_ack = False
        self.not_sent = False

    def create_entity(self, *, entity, retry_total):
        assert retry_total == 0
        assert entity["PartitionKey"] == PARTITION
        with self.mutex:
            key = entity["RowKey"]
            assert key not in self.records
            self.records[key] = dict(entity)
            self.versions[key] = 1
            self.created.append(key)

    def submit_transaction(self, operations, **options):
        with self.mutex:
            self.calls.append(operations)
            wait = self.await_both if len(self.calls) <= 2 else None
        if wait:
            wait.wait(timeout=4)
        if self.before_dispatch:
            self.before_dispatch()
        if self.not_sent:
            raise ServiceResponseError("private wire failure")
        if "deadline_guard" in options:
            assert options["permit_redirects"] is False
            emulate_dispatch(options)
        super().submit_transaction(operations, retry_total=options["retry_total"])
        if self.lose_ack:
            raise ServiceResponseError("private late network failure")


def frozen(table, body=None, **overrides):
    quote = reservations.make_quote(body or plan(), **{
        "project_id": PROJECT, "owner_id": OWNER, "now": NOW, "limits": LIMITS, **overrides
    })
    reservations.persist_quote(table, quote)
    return quote


def approve(table, quote, **overrides):
    return reservations.approve(table, **{
        "project": PROJECT, "owner": OWNER, "quote_id": quote.quote_id,
        "quote_digest": quote.quote_digest, "limits": LIMITS,
        "clock": lambda: NOW + timedelta(seconds=1), "reauthorize": lambda: None, **overrides
    })


def status(table, quote, **overrides):
    return reservations.read_status(table, **{
        "project": PROJECT, "owner": OWNER, "quote_id": quote.quote_id, **overrides
    })


def assert_hold(table, cents, seconds):
    assert table.records[scope_key(PROJECT)]["reservedCents"] == cents
    assert table.records["global:fal"]["reservedCents"] == cents
    assert table.records[duration_key(PROJECT)]["reservedSeconds"] == seconds
    assert not any(row.get("state") == "submitted" for row in table.records.values())


def test_exact_plan_updates_all_shared_rows_once_and_idempotent_replay_reads_only():
    table = FakeTable()
    quote = frozen(table)
    assert_hold(table, 0, 0)
    assert status(table, quote)["state"] == "quoted"
    receipt = approve(table, quote)
    assert receipt == status(table, quote)
    assert receipt["reserved_cents"] == 600 and receipt["reserved_seconds"] == 60
    assert receipt["submission_authorized"] is False
    assert PROMPT not in str(receipt) and BRIEF not in str(receipt)
    assert_hold(table, 600, 60)
    assert len(table.calls) == 1 and len(table.calls[0]) == 6
    assert approve(table, quote, clock=lambda: quote.expires_at) == receipt
    assert len(table.calls) == 1


@pytest.mark.parametrize(("changes", "reason"), [
    ({"owner": OTHER_OWNER}, "quote_not_found"),
    ({"project": OTHER_PROJECT}, "quote_not_found"),
    ({"quote_digest": "f" * 64}, "quote_binding_invalid"),
    ({"limits": QuoteLimits(59, 6, 1, 600)}, "quote_policy_or_snapshot_changed"),
    ({"clock": lambda: NOW + timedelta(minutes=10)}, "quote_not_current"),
])
def test_wrong_scope_digest_policy_or_expiry_never_reserves(changes, reason):
    table = FakeTable()
    quote = frozen(table)
    with pytest.raises(reservations.AdmissionRejected, match=reason):
        approve(table, quote, **changes)
    assert not table.calls
    assert_hold(table, 0, 0)


@pytest.mark.parametrize(("cents", "seconds", "reason"), [
    (599, 60, "insufficient_budget"), (600, 59, "insufficient_paid_seconds"),
])
def test_active_limits_are_checked_at_approval_not_quote_time(cents, seconds, reason):
    table = FakeTable(cents=cents, seconds=seconds)
    quote = frozen(table)
    with pytest.raises(reservations.AdmissionRejected, match=reason):
        approve(table, quote)
    assert not table.calls
    assert_hold(table, 0, 0)


def test_expiry_crossed_inside_transport_is_refused_before_batch_dispatch():
    table = FakeTable()
    quote = frozen(table)
    times = [NOW + timedelta(seconds=590)]
    table.before_dispatch = lambda: times.__setitem__(0, quote.expires_at)
    with pytest.raises(reservations.AdmissionRejected, match="reservation_unavailable"):
        approve(table, quote, clock=lambda: times[0])
    assert len(table.calls) == 1 and status(table, quote)["state"] == "quoted"
    assert_hold(table, 0, 0)


@pytest.mark.parametrize("corrupt", [
    lambda raw: raw.replace("Private scene", "Changed scene", 1),
    lambda raw: '{"concurrency":1,' + raw[1:],
    lambda raw: raw + " ",
])
def test_stored_snapshot_integrity_is_checked_before_touching_ledger(corrupt):
    table = FakeTable()
    quote = frozen(table)
    row = table.records["long-quote:" + quote.quote_id]
    row["plan0"] = corrupt(row["plan0"])
    with pytest.raises(reservations.AdmissionRejected, match="quote_policy_or_snapshot_changed"):
        approve(table, quote)
    assert not table.calls
    assert_hold(table, 0, 0)


def test_lost_ack_is_reported_uncertain_without_resend_then_exact_readback():
    table = FakeTable()
    table.lose_ack = True
    quote = frozen(table)
    with pytest.raises(reservations.AdmissionRejected, match="^reservation_unconfirmed$"):
        approve(table, quote)
    assert len(table.calls) == 1
    assert status(table, quote)["state"] == "reserved"
    assert_hold(table, 600, 60)
    assert len(table.calls) == 1


def test_missing_or_mismatched_commit_receipt_never_claims_reserved():
    table = FakeTable()
    quote = frozen(table)
    approve(table, quote)
    key = "long-reservation:" + quote.quote_id
    saved = table.records.pop(key)
    with pytest.raises(reservations.AdmissionRejected, match="reservation_unconfirmed"):
        status(table, quote)
    table.records[key] = {**saved, "reservedCents": 601}
    with pytest.raises(reservations.AdmissionRejected, match="reservation_unconfirmed"):
        status(table, quote)
    assert len(table.calls) == 1


@pytest.mark.parametrize("same_quote", [True, False])
def test_two_concurrent_approvals_use_snapshot_etags_and_no_overreservation(same_quote):
    table = FakeTable()
    first = frozen(table)
    second = first if same_quote else frozen(table)
    table.await_both = Barrier(2)

    def run(quote):
        try:
            return approve(table, quote)
        except reservations.AdmissionRejected as error:
            return str(error)

    with ThreadPoolExecutor(2) as pool:
        a, b = list(pool.map(run, [first, second]))
    assert len(table.calls) == 2
    if same_quote:
        assert a == b and a["state"] == "reserved"
    else:
        assert sum(x == "reservation_contention" for x in (a, b)) == 1
    assert len([key for key in table.records if key.startswith("long-reservation:")]) == 1
    assert len([key for key in table.records if key.startswith("audit:")]) == 1
    assert_hold(table, 600, 60)


@pytest.mark.parametrize(("cents", "seconds"), [(200, 20), (500, 20), (200, 60)])
def test_legacy_one_clip_and_long_video_race_for_same_cents_and_seconds(cents, seconds):
    table = FakeTable(cents=cents, seconds=seconds)
    quote = frozen(table, plan(2))
    table.await_both = Barrier(2)

    def long():
        try:
            return approve(table, quote)["reserved_seconds"]
        except reservations.AdmissionRejected as error:
            assert str(error) == "reservation_contention"
            return 0

    def legacy():
        try:
            return _admit_reserved_request(table, PROJECT, OTHER_PROJECT, WAN26_PROFILE,
                                           10, studio=True, confirmed_cents=100,
                                           sleep=lambda _: None)["reservation"]["reservedSeconds"]
        except FinanceDenied:
            return 0

    with ThreadPoolExecutor(2) as pool:
        a, b = pool.submit(long), pool.submit(legacy)
        long_seconds, legacy_seconds = a.result(), b.result()
    assert (long_seconds, legacy_seconds) in {(20, 0), (0, 10)}
    used = long_seconds + legacy_seconds
    assert_hold(table, used * 10, used)
    assert sum(k.startswith(("long-reservation:", "reservation:")) for k in table.records) == 1


@pytest.fixture
def web(monkeypatch):
    table = FakeTable()
    for k, v in {
        "ENABLE_V50_LONG_VIDEO_QUOTES": "true", "ENABLE_V50_LONG_VIDEO_RESERVATIONS": "true",
        "STUDIO_INTAKE_PAUSED": "false", "V50_LONG_VIDEO_MAX_TOTAL_SECONDS": "60",
        "V50_LONG_VIDEO_MAX_SHOTS": "6", "V50_LONG_VIDEO_MAX_CONCURRENCY": "1",
        "V50_LONG_VIDEO_MAX_CENTS": "600",
    }.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(routes, "_reservation_table", Mock(side_effect=lambda: nullcontext(table)))
    monkeypatch.setattr(routes, "verified_actor", Mock(return_value=Actor(OWNER, True)))
    monkeypatch.setattr(routes, "get_project", Mock(return_value=Project(PROJECT, "Fixture", OWNER)))
    monkeypatch.setattr(routes, "get_membership_role", Mock(return_value=ProjectRole.OWNER))
    with TestClient(app) as client:
        yield client, table


def test_production_route_mints_reserves_reads_and_never_dispatches(web):
    client, table = web
    created = client.post(URL, json=plan(), headers=AUTH)
    assert created.status_code == 201
    q = created.json()
    assert q["state"] == "quoted" and q["submission_authorized"] is False
    exact = URL + "/" + q["quote_id"]
    approval = client.post(exact + "/approve", json={"quote_digest": q["quote_digest"]}, headers=AUTH)
    result = client.get(exact, headers=AUTH)
    assert approval.status_code == result.status_code == 200
    assert result.json() == approval.json()
    assert result.json()["reserved_cents"] == 600
    assert len(table.calls) == 1
    for response in (created, approval, result):
        assert response.headers["cache-control"] == "private, no-store"
        assert all(value not in response.text for value in (PROMPT, BRIEF, OWNER))
    assert client.post(exact + "/submit", headers=AUTH).status_code == 404


@pytest.mark.parametrize("value", [None, "false", "True", "1"])
def test_literal_feature_gate_precedes_table_access(web, monkeypatch, value):
    client, table = web
    if value is None:
        monkeypatch.delenv("ENABLE_V50_LONG_VIDEO_RESERVATIONS")
    else:
        monkeypatch.setenv("ENABLE_V50_LONG_VIDEO_RESERVATIONS", value)
    assert client.post(URL, json=plan(), headers=AUTH).status_code == 404
    assert client.get(URL + "/" + OTHER_PROJECT, headers=AUTH).status_code == 404
    routes._reservation_table.assert_not_called()
    assert not table.created and not table.calls


def test_revoked_owner_between_initial_read_and_commit_never_reserves(web):
    client, table = web
    quote = client.post(URL, json=plan(), headers=AUTH).json()
    routes.get_membership_role.side_effect = [ProjectRole.OWNER, ProjectRole.MEMBER]
    exact = URL + "/" + quote["quote_id"]
    result = client.post(exact + "/approve", json={"quote_digest": quote["quote_digest"]}, headers=AUTH)
    assert result.status_code == 403
    assert result.json()["detail"]["code"] == "project_owner_required"
    assert not table.calls


def test_studio_pause_denies_approval_but_owner_can_read_without_writes(web, monkeypatch):
    client, table = web
    q = client.post(URL, json=plan(), headers=AUTH).json()
    exact = URL + "/" + q["quote_id"]
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    assert client.post(exact + "/approve", json={"quote_digest": q["quote_digest"]}, headers=AUTH).status_code == 503
    assert client.get(exact, headers=AUTH).json()["state"] == "quoted"
    assert not table.calls


def test_wrong_owner_cannot_read_a_guessable_quote_id_even_if_owner_of_project(web):
    client, table = web
    q = client.post(URL, json=plan(), headers=AUTH).json()
    routes.verified_actor.return_value = Actor(OTHER_OWNER, True)
    exact = URL + "/" + q["quote_id"]
    assert client.get(exact, headers=AUTH).status_code == 404
    assert client.post(exact + "/approve", json={"quote_digest": q["quote_digest"]}, headers=AUTH).status_code == 404
    assert not table.calls


def test_bad_owner_does_not_receive_upstream_error_text(web):
    client, table = web
    routes.verified_actor.side_effect = HTTPException(401, detail=PROMPT)
    response = client.post(URL, json=plan(), headers=AUTH)
    assert response.status_code == 401 and PROMPT not in response.text
    assert not table.created


def test_approval_payload_only_accepts_exact_server_digest_field(web):
    client, table = web
    q = client.post(URL, json=plan(), headers=AUTH).json()
    exact = URL + "/" + q["quote_id"]
    for body in [{}, {"quote_digest": q["quote_digest"], "reserved_cents": 1},
                 {"quote_digest": q["quote_digest"].upper()}]:
        assert client.post(exact + "/approve", json=body, headers=AUTH).status_code == 422
    assert not table.calls


def test_absent_storage_binding_cannot_fall_back_to_legacy_account(monkeypatch):
    monkeypatch.delenv("AZURE_STORAGE_ACCOUNT", raising=False)
    auth = Mock()
    monkeypatch.setattr(routes, "ManagedIdentityCredential", auth)
    with pytest.raises(HTTPException) as err, routes._reservation_table():
        pytest.fail("storage binding incorrectly defaulted")
    assert err.value.status_code == 503
    auth.assert_not_called()
