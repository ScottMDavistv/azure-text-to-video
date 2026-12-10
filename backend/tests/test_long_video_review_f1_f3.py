"""Only the three Release 5.0 independent-review corrections. Offline fakes only."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from datetime import timedelta

from azure.core.exceptions import ResourceModifiedError
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

import long_video_plan as rating
import long_video_routes as routes
from duration_policy import PROFILES, WAN26_PROFILE
from finance_controls import scope_key
from long_video_plan import QuoteLimits
from long_video_publisher import PublicationHeld
from project_access import Actor
from project_models import ProjectRole
from test_long_video_attempt_journal import observed, claim, record
from test_long_video_cancel import cancel
from test_long_video_publisher import (
    options, put, read_verified, setup as publisher_fixture, pure_store_calls,
)
from test_long_video_quote import AUTH, OWNER, OTHER_OWNER, plan
from test_long_video_replacement import prepared, propose, reserve, read as read_replacement
from test_long_video_reservations import URL, approve, frozen, web
from test_long_video_settlement import NOW, finance, read, settle, terminal, world


def test_f1_actual_unrelated_approval_between_settlement_preflight_and_send(monkeypatch):
    table, parent = world()
    evidence = terminal(table, parent)
    unrelated = frozen(table, plan(1))
    actual = table.submit_transaction
    raced = []

    def wire(ops, **options):
        if not raced:
            raced.append(True)
            assert approve(table, unrelated)["reserved_cents"] == 100
        return actual(ops, **options)

    monkeypatch.setattr(table, "submit_transaction", wire)
    got = settle(table, parent, evidence)
    assert got["actual_cents"] == 100
    assert finance(table) == (100, 300, 10, 30)
    assert read(table, parent) == settle(table, parent, evidence) == got
    assert [len(x) for x in table.calls] == [6, 12, 12]


def test_f1_pipelined_second_claim_does_not_strand_first_settlement(monkeypatch):
    table, parent = world()
    evidence = terminal(table, parent)
    actual = table.submit_transaction
    raced = []

    def wire(ops, **options):
        if not raced:
            raced.append(True)
            assert claim(table, parent, position=2, clock=lambda: NOW,
                         deadline=NOW + timedelta(seconds=20))["state"] == "intent_unconfirmed"
        return actual(ops, **options)

    monkeypatch.setattr(table, "submit_transaction", wire)
    assert settle(table, parent, evidence)["actual_cents"] == 100
    assert finance(table) == (100, 200, 10, 20)
    assert [len(x) for x in table.calls] == [6, 12, 12]
    assert cancel(table, parent, clock=lambda: NOW,
                  deadline=NOW + timedelta(seconds=45))["released_cents"] == 100
    assert finance(table) == (100, 100, 10, 10)


def test_f1_observation_conflict_rereads_and_records_once(monkeypatch):
    table, parent = world()
    start = claim(table, parent)
    obs = observed(parent, start)
    table.calls.clear()
    actual = table.submit_transaction
    raced = []

    def wire(ops, **options):
        if not raced:
            raced.append(True)
            key = f"long-active-attempt:{parent.quote_id}:1"
            table.versions[key] += 1
        return actual(ops, **options)

    monkeypatch.setattr(table, "submit_transaction", wire)
    assert record(table, obs)["state"] == "accepted"
    assert record(table, obs)["state"] == "accepted"
    assert [len(x) for x in table.calls] == [3, 3]


def test_f1_256_shot_conflict_recovers_one_small_refund_batch(monkeypatch):
    table, parent = world(256, policy=QuoteLimits(2560, 256, 1, 25_600))
    actual = table.submit_transaction
    raced = []

    def wire(ops, **options):
        if not raced:
            raced.append(True)
            table.versions[scope_key()] += 1
        return actual(ops, **options)

    monkeypatch.setattr(table, "submit_transaction", wire)
    result = cancel(table, parent)
    assert (result["released_shots"], result["released_cents"], result["released_seconds"]) == (256, 25_600, 2560)
    assert cancel(table, parent) == result and finance(table) == (0, 0, 0, 0)
    assert [len(batch) for batch in table.calls] == [6, 6]


def test_f1_lost_staging_claim_ack_recovers_without_a_second_final_write(publisher_fixture):
    table, container, p, _ = publisher_fixture
    table.ambiguous_create = True
    with pytest.raises(PublicationHeld, match="publication_outcome_unknown"):
        put(*publisher_fixture)
    assert container.blob.stage_calls == container.blob.commits == 0
    table.ambiguous_create = False
    assert put(*publisher_fixture, resume=True) == read_verified(table, p, **options())
    assert container.blob.commits == 1


def test_f1_rejected_seal_leaves_staging_recoverable(publisher_fixture, monkeypatch):
    table, container, p, _ = publisher_fixture
    original = table.update_entity
    raced = []

    def wire(entity, **kwargs):
        if entity["state"] == "publishing" and not raced:
            raced.append(True)
            raise ResourceModifiedError()
        return original(entity, **kwargs)

    monkeypatch.setattr(table, "update_entity", wire)
    with pytest.raises(PublicationHeld, match="publication_outcome_unknown"):
        put(*publisher_fixture)
    assert container.blob.stage_calls == 2 and container.blob.commits == 0
    assert put(*publisher_fixture, resume=True) == read_verified(table, p, **options())
    assert container.blob.commits == 1


def test_f1_explicit_staging_recovery_fences_a_delayed_old_writer(publisher_fixture, monkeypatch):
    table, container, p, _ = publisher_fixture
    original = table.update_entity
    old_waiting, release = Event(), Event()

    def wire(entity, **kwargs):
        if entity["state"] == "publishing" and not old_waiting.is_set():
            old_waiting.set()
            assert release.wait(timeout=4)
        return original(entity, **kwargs)

    monkeypatch.setattr(table, "update_entity", wire)
    with ThreadPoolExecutor(max_workers=1) as worker:
        older = worker.submit(put, *publisher_fixture)
        try:
            assert old_waiting.wait(timeout=4)
            assert put(*publisher_fixture, resume=True) == read_verified(table, p, **options())
        finally:
            release.set()
        with pytest.raises(PublicationHeld, match="publication_outcome_unknown"):
            older.result(timeout=4)
    assert container.blob.commits == 1


@pytest.mark.parametrize("did_commit", [False, True])
def test_f1_sealed_publication_cannot_be_reopened_by_recovery(publisher_fixture, did_commit):
    _, container, _, _ = publisher_fixture
    container.blob.lost_commit_ack = did_commit
    container.blob.fail_commit = not did_commit
    with pytest.raises(PublicationHeld, match="publication_outcome_unknown"):
        put(*publisher_fixture)
    with pytest.raises(PublicationHeld, match="publication_recovery_requires_unsealed_claim"):
        put(*publisher_fixture, resume=True)
    assert container.blob.commits == 1 and container.blob.stage_calls == 2


def test_f2_concurrency_two_rejected_before_storage_in_both_quote_routes(web, monkeypatch):
    client, table = web
    monkeypatch.setenv("V50_LONG_VIDEO_MAX_CONCURRENCY", "2")
    for url in (URL.removesuffix("quotes") + "quote", URL):
        response = client.post(url, json={**plan(3), "concurrency": 2}, headers=AUTH)
        assert (response.status_code, response.json()["detail"]["code"]) == (422, "concurrency_limit")
    assert not table.created and not table.calls


def test_f2_missing_cancel_endpoint_disables_mint_and_approval_before_table(web, monkeypatch):
    _, table = web
    broken = FastAPI()
    broken.add_api_route("/projects/{project_id}/long-video/quotes", routes.create_quote, methods=["POST"])
    broken.add_api_route("/projects/{project_id}/long-video/quotes/{quote_id}/approve",
                         routes.approve_quote, methods=["POST"])
    with TestClient(broken) as client:
        for path, body in ((URL, plan(3)), (URL + "/" + OTHER_OWNER + "/approve", {"quote_digest": "a" * 64})):
            response = client.post(path, json=body, headers=AUTH)
            assert (response.status_code, response.json()["detail"]["code"]) == (
                503, "reservation_cancellation_unavailable")
    assert not table.created and not table.calls


def test_f2_mounted_owner_cancel_returns_budget_and_cannot_be_reused(web):
    client, table = web
    payload = client.post(URL, json=plan(3), headers=AUTH).json()
    exact = URL + "/" + payload["quote_id"]
    approved = client.post(exact + "/approve", json={"quote_digest": payload["quote_digest"]}, headers=AUTH)
    assert approved.status_code == 200 and finance(table) == (0, 300, 0, 30)
    assert client.post(exact + "/cancel").status_code == 401
    routes.get_membership_role.return_value = ProjectRole.MEMBER
    assert client.post(exact + "/cancel", headers=AUTH).status_code == 403
    routes.get_membership_role.return_value = ProjectRole.OWNER
    routes.verified_actor.return_value = Actor(OTHER_OWNER, True)
    assert client.post(exact + "/cancel", headers=AUTH).status_code != 200
    assert finance(table) == (0, 300, 0, 30)
    routes.verified_actor.return_value = Actor(OWNER, True)
    cancelled = client.post(exact + "/cancel", headers=AUTH)
    assert cancelled.status_code == 200
    result = cancelled.json()
    assert (result["released_cents"], result["released_seconds"]) == (300, 30)
    assert client.get(exact + "/cancel", headers=AUTH).json() == result
    assert client.post(exact + "/cancel", headers=AUTH).json() == result
    assert finance(table) == (0, 0, 0, 0)
    assert [len(x) for x in table.calls] == [6, 6]


@pytest.mark.parametrize("legacy_row", [False, True])
def test_f3_old_approved_prices_survive_current_rate_and_duration_changes(monkeypatch, legacy_row):
    table, parent = world()
    if legacy_row:
        row = table.records["long-quote:" + parent.quote_id]
        del row["pricingVersion"], row["shotCents"]
    new_policy = replace(PROFILES[WAN26_PROFILE], cents_per_second=12)
    monkeypatch.setitem(PROFILES, WAN26_PROFILE, new_policy)
    monkeypatch.setattr(rating, "STUDIO_DURATIONS", (5, 15))
    updated = frozen(table, {"shots": [{"prompt": "Fixture five", "duration_s": 5}]})
    assert updated.estimated_cents == 60 and updated.pricing_version != parent.pricing_version
    first = claim(table, parent)
    assert first["state"] == "intent_unconfirmed"
    evidence = terminal(table, parent)
    assert settle(table, parent, evidence)["actual_cents"] == 100
    assert cancel(table, parent, clock=lambda: NOW, deadline=NOW + timedelta(seconds=40))["released_cents"] == 200
    assert finance(table) == (100, 0, 10, 0)


def test_f3_replacement_approval_keeps_its_own_frozen_price(monkeypatch):
    table, parent = prepared()
    monkeypatch.setitem(PROFILES, WAN26_PROFILE, replace(PROFILES[WAN26_PROFILE], cents_per_second=12))
    offer = propose(table, parent)
    assert offer["maximum_cents"] == 120
    monkeypatch.setitem(PROFILES, WAN26_PROFILE, replace(PROFILES[WAN26_PROFILE], cents_per_second=13))
    assert reserve(table, parent, offer) == read_replacement(table, parent, offer)
    assert finance(table) == (0, 320, 10, 30)


@pytest.mark.parametrize("corrupt", ["price_version", "amounts", "partial"])
def test_f3_stored_pricing_tamper_prevents_claim_and_refund(corrupt):
    table, parent = world()
    row = table.records["long-quote:" + parent.quote_id]
    if corrupt == "price_version":
        row["pricingVersion"] = "r50-wan26-linear-v1:12:5,10,15"
    elif corrupt == "amounts":
        row["shotCents"] = "[120,100,100]"
    else:
        del row["shotCents"]
    from long_video_attempt_journal import AttemptHeld
    from long_video_cancel import CancellationHeld
    with pytest.raises(AttemptHeld, match="attempt_parent_unverified"):
        claim(table, parent)
    with pytest.raises(CancellationHeld, match="original_cancel_parent_unverified"):
        cancel(table, parent)
    assert not table.calls and finance(table) == (0, 300, 0, 30)
