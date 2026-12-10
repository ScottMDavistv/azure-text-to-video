"""Offline LV-08 accounting. No Azure, provider, credentials, or network."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
from threading import Barrier
from uuid import uuid4

from azure.core.exceptions import ServiceResponseError
import pytest

from deadline_send import DeadlineSend, emulate_dispatch, guarded_table_client
from finance_controls import AmbiguousCommit, PARTITION, commit, scope_key
from finance_recovery import provider_request_key
from long_video_plan import QuoteLimits
import long_video_settlement as settlement
from paid_admission import duration_key
from test_long_video_billing import CREATED, NOW, proof
from test_long_video_publisher_wire import FakeIdentity, Wire
from test_long_video_quote import OTHER_OWNER, OWNER, PROJECT, plan
from test_long_video_reservations import FakeTable, approve, frozen


def world(count=3, policy=None):
    table = FakeTable(cents=30_000, seconds=3000)
    if policy is None:
        q = frozen(table, plan(count))
        approve(table, q, clock=lambda: CREATED)
    else:
        q = frozen(table, plan(count), limits=policy)
        approve(table, q, limits=policy, clock=lambda: CREATED)
    table.calls.clear()
    return table, q


def terminal(table, q, position=1, **evidence_options):
    binding, requests, billing = proof(q, position, **evidence_options)
    key = f"long-active-attempt:{q.quote_id}:{position}"
    # Test fixture for already persisted observations, including accounting
    # out-of-order experiments. The journal suite also drives the real writer.
    scope = {"projectId": q.project_id, "ownerId": q.owner_id, "quoteId": q.quote_id,
             "quoteDigest": q.quote_digest, "planDigest": q.plan_digest, "position": position}
    accepted = (CREATED + timedelta(seconds=4)).isoformat()
    result = (CREATED + timedelta(seconds=45)).isoformat()
    base = {**scope, "PartitionKey": PARTITION, "schemaVersion": 1,
            "attemptId": binding.attempt_id, "providerRequestId": binding.request_id}
    rows = [{**base, "RowKey": key, "state": "terminal",
             "kind": "long-video-original-attempt-v1", "submittedIntentAt": binding.created_at,
             "acceptedObservedAt": accepted, "terminalObservedAt": result,
             "outcome": binding.terminal_state}]
    req = "long-original-request:" + sha256(binding.request_id.lower().encode("ascii")).hexdigest()
    rows.append({**base, "RowKey": req, "kind": "long-video-original-request-v1",
                 "acceptedObservedAt": accepted})
    for stage, at, outcome in (("acceptance", accepted, "accepted"),
                                ("terminal", result, binding.terminal_state)):
        rows.append({**base, "RowKey": f"long-original-observation:{q.quote_id}:{position}:{stage}",
                     "kind": "long-video-original-observation-v1", "state": "recorded",
                     "observedAt": at, "outcome": outcome})
    for row in rows:
        table.records[row["RowKey"]] = row
        table.versions[row["RowKey"]] = 1
    return requests, billing


def settle(table, q, evidence, position=1, **override):
    return settlement.settle_original(table, **{
        "project": PROJECT, "owner": OWNER, "quote_id": q.quote_id, "position": position,
        "request_capture": evidence[0], "billing_capture": evidence[1],
        "deadline": NOW + timedelta(seconds=30), "clock": lambda: NOW, **override,
    })


def read(table, q, position=1):
    return settlement.read_settlement(table, project=PROJECT, owner=OWNER,
                                      quote_id=q.quote_id, position=position)


def finance(table):
    p = table.records[scope_key(PROJECT)]
    g = table.records[scope_key()]
    d = table.records[duration_key(PROJECT)]
    assert (p["spentCents"], p["reservedCents"]) == (g["spentCents"], g["reservedCents"])
    return p["spentCents"], p["reservedCents"], d["usedSeconds"], d["reservedSeconds"]


def test_one_terminal_shot_changes_three_limits_once_and_keeps_other_holds():
    table, q = world()
    evidence = terminal(table, q)
    assert finance(table) == (0, 300, 0, 30)
    result = settle(table, q, evidence)
    assert result == read(table, q) == settle(table, q, (None, None))
    assert finance(table) == (100, 200, 10, 20)
    assert result["actual_cents"] == 100 and result["billed_seconds"] == 10
    assert not result["all_original_shots_settled"]
    assert result["automatic_retry_allowed"] is False and result["submission_authorized"] is False
    assert [len(batch) for batch in table.calls] == [1, 12]
    assert all(row[1]["PartitionKey"] == PARTITION for row in table.calls[1])
    assert all(op[2]["etag"] != "*" for op in table.calls[1] if op[0] == "update")


def test_all_originals_settle_in_any_order_and_zero_is_not_missing():
    table, q = world()
    for position in (2, 1, 3):
        outcome = "failed" if position == 2 else "completed"
        result = settle(table, q, terminal(table, q, position, outcome=outcome), position)
        assert result["all_original_shots_settled"] is (position == 3)
        assert result["actual_cents"] == (0 if position == 2 else 100)
    assert finance(table) == (200, 0, 30, 0)
    assert read(table, q, 2)["billed_seconds"] == 0
    assert read(table, q, 2)["all_original_shots_settled"] is True


@pytest.mark.parametrize("alter", ["missing", "foreign", "wrong_digest", "unresolved", "no_event",
                                    "duplicate_request", "inconsistent_reservation", "quote_owner",
                                    "bad_deadline", "invalid_position", "bad_etag", "preapproval_attempt",
                                    "missing_parent_accounting"])
def test_unverified_inputs_never_claim_or_write(alter):
    table, q = world()
    rid = str(uuid4())
    evidence = terminal(table, q, req=rid, **({"events": []} if alter == "no_event" else {}))
    key = f"long-active-attempt:{q.quote_id}:1"
    overrides = {}
    if alter == "missing":
        del table.records[key]
    elif alter == "foreign":
        table.records[key]["ownerId"] = OTHER_OWNER
    elif alter == "wrong_digest":
        table.records[key]["quoteDigest"] = "e" * 64
    elif alter == "unresolved":
        table.records[key]["state"] = "intent"
    elif alter == "duplicate_request":
        legacy_key = provider_request_key("fal", rid.upper())
        table.records[legacy_key] = {"PartitionKey": PARTITION, "RowKey": legacy_key, "jobId": str(uuid4())}
        table.versions[legacy_key] = 1
    elif alter == "inconsistent_reservation":
        table.records[scope_key(PROJECT)]["reservedCents"] = 200
    elif alter == "quote_owner":
        overrides["owner"] = OTHER_OWNER
    elif alter == "bad_deadline":
        overrides["deadline"] = NOW + timedelta(minutes=5)
    elif alter == "invalid_position":
        overrides["position"] = True
    elif alter == "bad_etag":
        table.versions[key] = "*"
    elif alter == "preapproval_attempt":
        table.records[key]["submittedIntentAt"] = (CREATED - timedelta(seconds=1)).isoformat()
    elif alter == "missing_parent_accounting":
        del table.records[f"long-reservation:{q.quote_id}"]["settledPositions"]
    before = deepcopy(table.records)
    with pytest.raises(settlement.SettlementHeld):
        settle(table, q, evidence, **overrides)
    assert table.records == before and not table.calls


@pytest.mark.parametrize(("batch", "did_commit"), [(1, True), (2, True), (2, False)])
def test_lost_receipt_never_confers_a_second_send(monkeypatch, batch, did_commit):
    table, q = world()
    evidence = terminal(table, q)
    actual = table.submit_transaction
    count = 0

    def wire(ops, **options):
        nonlocal count
        count += 1
        if count != batch or did_commit:
            actual(ops, **options)
        else:
            emulate_dispatch(options)
        if count == batch:
            raise ServiceResponseError("private failure text")

    monkeypatch.setattr(table, "submit_transaction", wire)
    with pytest.raises(settlement.SettlementHeld) as held:
        settle(table, q, evidence)
    assert "private failure" not in str(held.value)
    if batch == 2 and did_commit:
        assert read(table, q) == settle(table, q, evidence)
        assert finance(table) == (100, 200, 10, 20)
    else:
        with pytest.raises(settlement.SettlementHeld, match="settlement_unconfirmed"):
            settle(table, q, evidence)
        assert finance(table) == (0, 300, 0, 30)
    assert count == batch


def test_two_claimants_can_only_send_one_accounting_batch():
    table, q = world()
    evidence = terminal(table, q)
    table.await_both = Barrier(2)

    def contender():
        try:
            return settle(table, q, evidence)["state"]
        except settlement.SettlementHeld as error:
            return str(error)

    with ThreadPoolExecutor(2) as workers:
        got = list(workers.map(lambda _: contender(), range(2)))
    assert sorted(got) == ["settled", "settlement_claim_unconfirmed"]
    assert sorted(len(batch) for batch in table.calls) == [1, 1, 12]
    assert finance(table) == (100, 200, 10, 20)


def _receipt_key(table, q, name):
    if name == "journal_binding":
        return next(key for key in table.records if key.startswith("long-original-request:"))
    stage = name.removeprefix("journal_")
    return f"long-original-observation:{q.quote_id}:1:{stage}"


@pytest.mark.parametrize("contender", ["shared_limit", "attempt_version", "legacy_request",
                                      "journal_binding", "journal_acceptance", "journal_terminal"])
def test_competing_mutation_rejects_entire_batch_and_keeps_the_latch(monkeypatch, contender):
    table, q = world()
    rid = str(uuid4())
    evidence = terminal(table, q, req=rid)
    actual = table.submit_transaction

    def wire(ops, **options):
        if len(ops) > 1:
            # These mutations land after preflight, before the settling batch reaches storage.
            if contender == "shared_limit":
                table.versions[scope_key()] += 1
            elif contender == "attempt_version":
                table.versions[f"long-active-attempt:{q.quote_id}:1"] += 1
            elif contender == "legacy_request":
                key = provider_request_key("fal", rid)
                table.records[key] = {"PartitionKey": PARTITION, "RowKey": key}
                table.versions[key] = 1
            else:
                row_key = _receipt_key(table, q, contender)
                table.versions[row_key] += 1
        actual(ops, **options)

    monkeypatch.setattr(table, "submit_transaction", wire)
    with pytest.raises(settlement.SettlementHeld, match="settlement_(contention|rejected)_held"):
        settle(table, q, evidence)
    assert finance(table) == (0, 300, 0, 30)
    with pytest.raises(settlement.SettlementHeld, match="settlement_unconfirmed"):
        settle(table, q, evidence)
    assert [len(batch) for batch in table.calls] == [1, 12]


@pytest.mark.parametrize(("part", "change"), [
    ("journal_binding", "missing"), ("journal_binding", "foreign"),
    ("journal_acceptance", "missing"), ("journal_acceptance", "uncommitted"),
    ("journal_terminal", "missing"), ("journal_terminal", "uncommitted"),
    ("journal_terminal", "different_outcome"),
])
def test_terminal_row_alone_cannot_authorize_any_finance_write(part, change):
    table, q = world()
    evidence = terminal(table, q)
    key = _receipt_key(table, q, part)
    if change == "missing":
        del table.records[key]
    elif change == "foreign":
        table.records[key]["ownerId"] = OTHER_OWNER
    elif change == "uncommitted":
        table.records[key]["state"] = "claimed"
    else:
        table.records[key]["outcome"] = "failed"
    before = deepcopy(table.records)
    with pytest.raises(settlement.SettlementHeld, match="terminal_journal_unverified"):
        settle(table, q, evidence)
    assert not table.calls and table.records == before
    assert finance(table) == (0, 300, 0, 30)


@pytest.mark.parametrize("target", ["attempt", "parent", "request", "receipt", "audit",
                                    "journal_binding", "journal_acceptance", "journal_terminal"])
def test_partial_or_wrong_readback_is_not_proof(target):
    table, q = world()
    settle(table, q, terminal(table, q))
    if target.startswith("journal_"):
        del table.records[_receipt_key(table, q, target)]
    elif target == "attempt":
        table.records[f"long-active-attempt:{q.quote_id}:1"]["operationId"] = str(uuid4())
    elif target == "parent":
        table.records[f"long-reservation:{q.quote_id}"]["settledPositions"] = "0" * 64
    elif target == "audit":
        operation = table.records[f"long-settle-intent:{q.quote_id}:1"]["operationId"]
        table.records["audit:" + operation]["eventType"] = "unrelated"
    else:
        key = next(k for k in table.records if k.startswith("provider-request:" if target == "request" else "receipt:"))
        table.records[key]["ownerId"] = OTHER_OWNER
    with pytest.raises(settlement.SettlementHeld):
        read(table, q)
    assert len(table.calls) == 2


def test_transaction_size_does_not_grow_with_a_256_shot_plan():
    table, q = world(256, policy=QuoteLimits(2560, 256, 1, 25_600))
    result = settle(table, q, terminal(table, q, 256), 256)
    assert result["position"] == 256 and [len(batch) for batch in table.calls] == [1, 12]
    assert finance(table) == (100, 25_500, 10, 2550)


def test_evidence_must_remain_fresh_through_cutoff():
    table, q = world()
    evidence = terminal(table, q)
    almost_stale = CREATED + timedelta(seconds=70, hours=2) - timedelta(seconds=5)
    with pytest.raises(settlement.SettlementHeld, match="verified_charge_required"):
        settle(table, q, evidence, clock=lambda: almost_stale, deadline=almost_stale + timedelta(seconds=30))
    assert not table.calls
    assert finance(table) == (0, 300, 0, 30)


def test_crossing_the_cutoff_after_the_claim_cannot_apply_the_charge(monkeypatch):
    table, q = world()
    evidence = terminal(table, q)
    actual = table.submit_transaction
    instant = [NOW]
    deadline = NOW + timedelta(seconds=30)

    def wire(ops, **options):
        actual(ops, **options)
        if len(ops) == 1:
            instant[0] = deadline

    monkeypatch.setattr(table, "submit_transaction", wire)
    with pytest.raises(settlement.SettlementHeld, match="settlement_rejected_held"):
        settle(table, q, evidence, clock=lambda: instant[0], deadline=deadline)
    assert [len(batch) for batch in table.calls] == [1]
    assert finance(table) == (0, 300, 0, 30)
    with pytest.raises(settlement.SettlementHeld, match="settlement_unconfirmed"):
        settle(table, q, evidence)
    assert [len(batch) for batch in table.calls] == [1]


@pytest.mark.parametrize(("status", "headers"), [(503, {}), (307, {"Location": "https://other.invalid/"})])
def test_real_table_sdk_serializes_one_guarded_conditional_batch(status, headers):
    table, q = world()
    settle(table, q, terminal(table, q))
    batch = table.calls[1]
    wire = Wire(status, headers)
    with guarded_table_client(endpoint="https://fixture.table.core.windows.net", table_name="VideoJobs",
                              credential=FakeIdentity(), inner_transport=wire) as client:
        guard = DeadlineSend(NOW + timedelta(seconds=8), clock=lambda: NOW)
        with pytest.raises(AmbiguousCommit):
            commit(client, batch, send_guard=guard)
    assert len(wire.sent) == 1
    method, url, _, data = wire.sent[0]
    assert (method, url) == ("POST", "https://fixture.table.core.windows.net/$batch")
    parts = data.lower().split(b"content-type: application/http")[1:]
    assert len(parts) == 12
    assert sum(b"if-match:" in part for part in parts) == 9
    assert not any(b"if-match: *" in part for part in parts)
    assert sum(b"\r\npost " in part for part in parts) == 3  # shared request, receipt, audit
