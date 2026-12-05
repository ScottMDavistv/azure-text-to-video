"""Azure Tables SDK finance security tests against local Azurite only.

Opt-in CI, isolated table; no production Azure account or FAL requests.
"""
import os
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from azure.core.exceptions import HttpResponseError, ServiceResponseError
from azure.data.tables import TableServiceClient

from finance_controls import (
    FinanceDenied, AmbiguousCommit, reserve, scope_key, settle, PARTITION,
)
from finance_recovery import settle_unique_receipt
from provider_submission_ledger import (
    claim_intent, create_intent, record_provider_request_id,
)

AZURITE_CONNECTION = (
    "DefaultEndpointsProtocol=http;"
    "AccountName=devstoreaccount1;"
    "AccountKey=Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw==;"
    "TableEndpoint=http://127.0.0.1:10002/devstoreaccount1;"
)

pytestmark = pytest.mark.skipif(
    os.getenv("AZURITE_TABLE_TEST") != "1",
    reason="Requires explicit local Azurite Table emulator opt-in",
)


def uid():
    return str(uuid.uuid4())


@pytest.fixture
def table():
    service = TableServiceClient.from_connection_string(AZURITE_CONNECTION)
    name = "FinanceTest" + uuid.uuid4().hex[:16]
    client = service.create_table(name)
    try:
        yield client
    finally:
        service.delete_table(name)
        service.close()


@pytest.fixture
def subs():
    """Separate durable submission-intent table, as wired in production."""
    service = TableServiceClient.from_connection_string(AZURITE_CONNECTION)
    name = "FinIntents" + uuid.uuid4().hex[:16]
    client = service.create_table(name)
    try:
        yield client
    finally:
        service.delete_table(name)
        service.close()


def submitted(subs, job, request_id):
    """Durable submitted intent via the real ledger API (L-2 binding)."""
    create_intent(subs, job)
    claim_intent(subs, job)
    record_provider_request_id(subs, job, request_id)


def seed(table, project_id, limit):
    for key in ("global:fal", scope_key(project_id)):
        table.create_entity({
            "PartitionKey": PARTITION, "RowKey": key,
            "ceilingCents": limit, "spentCents": 0,
            "reservedCents": 0, "schemaVersion": 1,
        })


def entity(table, row):
    return table.get_entity(partition_key=PARTITION, row_key=row)


def verified(job_id, request_id, receipt_id, actual, receipt):
    return (
        receipt.get("job_id") == job_id
        and receipt.get("amount_cents") == actual
        and receipt.get("request_id") == request_id
        and receipt.get("receipt_id") == receipt_id
        and receipt.get("verified") is True
    )


def settle_for_test(table, job_id, actual, receipt, subs):
    return settle_unique_receipt(
        table, submission_table=subs, job_id=job_id, actual_cents=actual,
        provider_request_id=receipt["request_id"],
        receipt_id=receipt["receipt_id"],
        provider_receipt=receipt, verify_provider_receipt=verified,
    )


def test_azurite_concurrent_reservations_and_limit_invariant(table):
    project = uid()
    seed(table, project, 100)
    jobs = [uid() for _ in range(8)]

    def submit(job_id):
        try:
            reserve(table, project, job_id, 40)
            return True
        except FinanceDenied:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(submit, jobs))
    successful = sum(outcomes)
    assert successful == 2
    for key in ("global:fal", scope_key(project)):
        limit = entity(table, key)
        assert limit["reservedCents"] == successful * 40
        assert limit["spentCents"] == 0
        assert limit["reservedCents"] <= limit["ceilingCents"]


def test_azurite_duplicate_job_reservation_is_atomic(table):
    project, job = uid(), uid()
    seed(table, project, 100)
    reserve(table, project, job, 40)
    with pytest.raises(FinanceDenied):
        reserve(table, project, job, 40)
    for key in ("global:fal", scope_key(project)):
        assert entity(table, key)["reservedCents"] == 40


def test_azurite_settlement_requires_verified_evidence(table, subs):
    project, job = uid(), uid()
    seed(table, project, 100)
    reserve(table, project, job, 60)
    with pytest.raises(FinanceDenied):
        settle(table, job, 45)
    assert entity(table, "reservation:" + job)["state"] == "reserved"
    receipt = {"job_id": job, "amount_cents": 45,
               "request_id": "req-45", "receipt_id": "rec-45", "verified": True}
    submitted(subs, job, "req-45")
    settle_for_test(table, job, 45, receipt, subs)
    assert entity(table, "reservation:" + job)["state"] == "settled"
    for key in ("global:fal", scope_key(project)):
        limit = entity(table, key)
        assert limit["reservedCents"] == 0
        assert limit["spentCents"] == 45


def test_azurite_double_settlement_never_double_charges(table, subs):
    project, job = uid(), uid()
    seed(table, project, 100)
    reserve(table, project, job, 50)
    receipt = {"job_id": job, "amount_cents": 38,
               "request_id": "req-38", "receipt_id": "rec-38", "verified": True}
    submitted(subs, job, "req-38")
    def attempt(_):
        try:
            settle_for_test(table, job, 38, receipt, subs)
            return True
        except FinanceDenied:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, range(2)))
    assert sum(results) == 1
    assert entity(table, scope_key(project))["spentCents"] == 38
    assert entity(table, "global:fal")["reservedCents"] == 0


def test_studio_history_uses_real_sdk_projection_and_pagination(table):
    from project_video_routes import job_history
    project, owner, other = uid(), uid(), uid()
    own_ids = sorted(uid() for _ in range(27))
    other_id = uid()
    def write(key, *, target=project, creator=owner, status="completed"):
        table.create_entity({"PartitionKey": "video", "RowKey": key,
                             "projectId": target, "createdBy": creator, "status": status,
                             "createdAt": "2026-12-05T15:35:00Z", "prompt": "fixture private prompt",
                             "estimatedCents": 50, "durationSeconds": 5})
    for key in own_ids:
        write(key)
    write(other_id, creator=other)
    write(uid(), target=uid())
    draft = uid()
    write(draft, status="draft")
    write("~dedupe:fixture")
    first = job_history(table, project, owner, None, studio_visible=False)
    following = job_history(table, project, owner, first["next_after"], studio_visible=False)
    assert [item["job_id"] for item in first["jobs"] + following["jobs"]] == own_ids
    assert first["next_after"] == own_ids[24] and following["next_after"] is None
    assert all(set(item) == {"job_id", "status", "created_at"} for item in first["jobs"] + following["jobs"])
    everyone = job_history(table, project, None, None, studio_visible=False)
    remainder = job_history(table, project, None, everyone["next_after"], studio_visible=False)
    assert [item["job_id"] for item in everyone["jobs"] + remainder["jobs"]] == sorted(own_ids + [other_id, draft])
    assert all("prompt" not in item and item["estimated_cents"] == 50 for item in everyone["jobs"])


def test_azurite_receipt_mismatch_refuses_settlement(table, subs):
    project, job = uid(), uid()
    seed(table, project, 100)
    reserve(table, project, job, 50)
    wrong = {"job_id": uid(), "amount_cents": 10,
             "request_id": "req-wrong", "receipt_id": "rec-wrong", "verified": True}
    submitted(subs, job, "req-wrong")
    with pytest.raises(FinanceDenied):
        settle_for_test(table, job, 10, wrong, subs)
    assert entity(table, "reservation:" + job)["state"] == "reserved"


class LostResponse:
    """Simulate successful Azure commit followed by lost client response."""
    def __init__(self, table):
        self.table = table
    def get_entity(self, **kwargs):
        return self.table.get_entity(**kwargs)
    def submit_transaction(self, actions, *, retry_total=0):
        assert retry_total == 0
        self.table.submit_transaction(actions, retry_total=retry_total)
        raise ServiceResponseError(message="commit succeeded but response lost")


def test_azurite_lost_reservation_response_requires_reconciliation(table):
    project, job = uid(), uid()
    seed(table, project, 100)
    with pytest.raises(AmbiguousCommit, match="reconcile before retry"):
        reserve(LostResponse(table), project, job, 30)
    assert entity(table, "reservation:" + job)["state"] == "reserved"
    with pytest.raises(FinanceDenied):
        reserve(table, project, job, 30)
    assert entity(table, "global:fal")["reservedCents"] == 30


def test_azurite_lost_settlement_response_requires_reconciliation(table, subs):
    project, job = uid(), uid()
    seed(table, project, 100)
    reserve(table, project, job, 45)
    receipt = {"job_id": job, "amount_cents": 35,
               "request_id": "req-35", "receipt_id": "rec-35", "verified": True}
    submitted(subs, job, "req-35")
    with pytest.raises(FinanceDenied, match="reconcile before retry"):
        settle_for_test(LostResponse(table), job, 35, receipt, subs)
    assert entity(table, "reservation:" + job)["state"] == "settled"
    with pytest.raises(FinanceDenied):
        settle_for_test(table, job, 35, receipt, subs)
    assert entity(table, "global:fal")["spentCents"] == 35


def test_azurite_all_jobs_succeed_under_contention_with_capacity(table):
    project = uid()
    n = 24
    seed(table, project, n * 100)
    jobs = [uid() for _ in range(n)]

    def submit(job):
        reserve(table, project, job, 100)
        return True

    with ThreadPoolExecutor(max_workers=12) as pool:
        outcomes = list(pool.map(submit, jobs))

    assert all(outcomes)
    assert entity(table, "global:fal")["reservedCents"] == n * 100
    assert entity(table, scope_key(project))["reservedCents"] == n * 100
    assert len([e for e in table.query_entities(
        "PartitionKey eq 'render-finance-v1' and RowKey ge 'reservation:' and RowKey lt 'reservation;'"
    )]) == n


def test_azurite_money_ceiling_is_sdk_compatible(table):
    from finance_controls import check_money, MAX_CENTS
    assert MAX_CENTS == 2**31 - 1
    project = uid()
    seed(table, project, MAX_CENTS)
    reserve(table, project, uid(), MAX_CENTS)
    assert entity(table, "global:fal")["reservedCents"] == MAX_CENTS
    with pytest.raises(FinanceDenied):
        check_money(MAX_CENTS + 1)


def test_legacy_settlement_is_disabled_even_with_permissive_verifier(table):
    project, job = uid(), uid()
    seed(table, project, 100)
    reserve(table, project, job, 60)
    with pytest.raises(FinanceDenied, match="Legacy settlement disabled"):
        settle(table, job, 0, provider_receipt={"verified": True},
               verify_provider_receipt=lambda *args: True)
    assert entity(table, "global:fal")["reservedCents"] == 60
