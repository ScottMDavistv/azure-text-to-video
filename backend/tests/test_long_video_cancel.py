"""Offline original-cancellation tests. No provider, network, or real funds."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from threading import Barrier

from azure.core.exceptions import ServiceResponseError
import pytest

from deadline_send import DeadlineSend, emulate_dispatch, guarded_table_client
from finance_controls import AmbiguousCommit, commit, scope_key
import long_video_attempt_journal as journal
import long_video_cancel as cancellation
from long_video_cancel_proof import cancel_key
from long_video_plan import QuoteLimits
import long_video_replacement as replacement
import long_video_settlement as settlement
from paid_admission import duration_key
from test_long_video_attempt_journal import claim, identity, key, observed, record
from test_long_video_billing import CREATED, proof
from test_long_video_publisher_wire import FakeIdentity, Wire
from test_long_video_quote import OTHER_OWNER, OTHER_PROJECT, OWNER, PROJECT
from test_long_video_replacement import propose, reserve
from test_long_video_replay import restore
from test_long_video_settlement import finance, settle, terminal, world


CANCEL_AT = CREATED + timedelta(seconds=50)


def allow(*_):
    return True


def cancel(table, q, **over):
    return cancellation.cancel_original(table, **{
        "project": PROJECT, "owner": OWNER, "quote_id": q.quote_id,
        "may_cancel": allow, "clock": lambda: CANCEL_AT,
        "deadline": CANCEL_AT + timedelta(seconds=45), **over,
    })


def read(table, q):
    return cancellation.read_cancellation(table, project=PROJECT, owner=OWNER,
                                          quote_id=q.quote_id, may_read=allow)


def test_cancel_unattempted_plan_releases_exact_hold_and_fences_new_work():
    table, q = world()
    assert read(table, q)["state"] == "not_cancelled"
    assert finance(table) == (0, 300, 0, 30)
    result = cancel(table, q)
    assert result == {
        "state": "cancelled", "released_cents": 300, "released_seconds": 30, "released_shots": 3,
        "running_attempts_stopped": False, "submission_authorized": False,
        "automatic_retry_allowed": False,
    }
    assert result == read(table, q) == cancel(table, q, deadline=CANCEL_AT)
    assert finance(table) == (0, 0, 0, 0)
    with pytest.raises(journal.AttemptHeld, match="attempt_parent_cancelled"):
        claim(table, q, 1)
    assert [len(batch) for batch in table.calls] == [6]
    assert table.records[f"long-reservation:{q.quote_id}"]["reservedCents"] == 300


def test_unknown_attempt_remains_held_and_can_record_late_result_after_cancellation():
    table, q = world()
    claimed = claim(table, q)
    saved = deepcopy(table.records[key(q)])
    result = cancel(table, q)
    assert (result["released_cents"], result["released_seconds"]) == (200, 20)
    assert not result["running_attempts_stopped"]
    assert table.records[key(q)] == saved and finance(table) == (0, 100, 0, 10)
    with pytest.raises(journal.AttemptHeld, match="attempt_parent_cancelled"):
        claim(table, q, 2)
    with pytest.raises(journal.AttemptHeld, match="attempt_slot_released"):
        journal.read_original(table, **identity(q, 2), may_read=allow)

    # A previously admitted request can be reconciled without re-opening intake.
    after = CANCEL_AT + timedelta(seconds=1)
    options = {"clock": lambda: after, "deadline": after + timedelta(seconds=20)}
    a = observed(q, claimed)
    assert record(table, a, **options)["state"] == "accepted"
    t = observed(q, claimed, a.request_id, outcome="completed")
    assert record(table, t, **options)["state"] == "terminal"
    _, requests, billing = proof(q, attempt=a.attempt_id, req=a.request_id)
    assert settle(table, q, (requests, billing))["actual_cents"] == 100
    assert finance(table) == (100, 0, 10, 0)
    assert read(table, q) == result
    held = terminal(table, q, 2)
    with pytest.raises(settlement.SettlementHeld, match="released_shot_cannot_settle"):
        settle(table, q, held, 2)
    assert finance(table) == (100, 0, 10, 0)


def test_cancel_preserves_already_settled_success_and_other_budget_holds():
    table, q = world()
    settle(table, q, terminal(table, q), 1)
    other = 70
    table.records[scope_key(PROJECT)]["reservedCents"] += other
    table.records[scope_key()]["reservedCents"] += other
    table.records[duration_key(PROJECT)]["reservedSeconds"] += 7
    result = cancel(table, q)
    assert (result["released_cents"], result["released_seconds"]) == (200, 20)
    assert finance(table) == (100, 70, 10, 7)
    assert settlement.read_settlement(table, **identity(q))["actual_cents"] == 100


def test_all_attempted_closes_intake_but_releases_nothing():
    table, q = world()
    for pos in range(1, 4):
        terminal(table, q, pos)
    result = cancel(table, q)
    assert result["state"] == "cancelled"
    assert result["released_cents"] == result["released_seconds"] == result["released_shots"] == 0
    assert finance(table) == (0, 300, 0, 30)


@pytest.mark.parametrize("already_reserved", [False, True])
def test_cancellation_does_not_release_or_enable_separate_replacement(already_reserved):
    table, q = world()
    settle(table, q, terminal(table, q, outcome="failed"), 1)
    quote = propose(table, q)
    if already_reserved:
        saved = reserve(table, q, quote)
    assert cancel(table, q)["released_cents"] == 200
    assert finance(table) == (0, 100 if already_reserved else 0, 10, 10 if already_reserved else 0)
    with pytest.raises(replacement.ReplacementHeld, match="replacement_parent_not_eligible"):
        propose(table, q)
    if already_reserved:
        assert reserve(table, q, quote) == saved
    else:
        with pytest.raises(replacement.ReplacementHeld, match="replacement_parent_not_eligible"):
            reserve(table, q, quote)


def test_new_intent_during_cancel_is_retained_after_revalidation(monkeypatch):
    table, q = world()
    tx = table.submit_transaction
    raced = []

    def wire(ops, **options):
        if not raced and len(ops) == 6:
            raced.append(True)
            claim(table, q)
        tx(ops, **options)

    monkeypatch.setattr(table, "submit_transaction", wire)
    assert cancel(table, q)["released_cents"] == 200
    assert read(table, q)["state"] == "cancelled"
    assert finance(table) == (0, 100, 0, 10)
    assert table.records[key(q)]["state"] == "intent"


def test_cancellation_commit_excludes_later_claim(monkeypatch):
    table, q = world()
    tx = table.submit_transaction
    observed = []

    def wire(ops, **options):
        tx(ops, **options)
        if len(ops) == 6:
            assert read(table, q)["state"] == "cancelled"
            with pytest.raises(journal.AttemptHeld, match="attempt_parent_cancelled"):
                claim(table, q)
            observed.append(True)

    monkeypatch.setattr(table, "submit_transaction", wire)
    assert cancel(table, q)["released_cents"] == 300
    assert observed == [True] and key(q) not in table.records


def test_two_concurrent_cancellations_have_only_one_release():
    table, q = world()
    table.await_both = Barrier(2)

    def attempt(_):
        try:
            return cancel(table, q)["state"]
        except cancellation.CancellationHeld as e:
            return str(e)

    with ThreadPoolExecutor(2) as pool:
        outcomes = sorted(pool.map(attempt, range(2)))
    assert outcomes == ["cancelled", "cancelled"]
    assert sorted(len(batch) for batch in table.calls) == [6, 6]
    assert finance(table) == (0, 0, 0, 0)


@pytest.mark.parametrize("commits", [True, False])
def test_lost_cancellation_ack_requires_only_readback(monkeypatch, tmp_path, commits):
    table, q = world()
    tx = table.submit_transaction
    wire_lengths = []

    def wire(ops, **options):
        wire_lengths.append(len(ops))
        if commits:
            tx(ops, **options)
        else:
            emulate_dispatch(options)
        raise ServiceResponseError("never echo private transport failure")

    monkeypatch.setattr(table, "submit_transaction", wire)
    with pytest.raises(cancellation.CancellationHeld, match="^original_cancel_write_unconfirmed$"):
        cancel(table, q)
    reopened = restore(table, tmp_path / "cancel-table.json")
    got = read(reopened, q)
    assert not reopened.calls and wire_lengths == [6]
    if commits:
        assert got["state"] == "cancelled" and got["released_cents"] == 300
        assert finance(reopened) == (0, 0, 0, 0)
    else:
        assert got["state"] == "not_cancelled" and got["released_cents"] is None
        assert finance(reopened) == (0, 300, 0, 30)


@pytest.mark.parametrize("version_of", ["parent", "project", "global", "duration"])
def test_release_rechecks_after_etag_race_and_refunds_once(monkeypatch, version_of):
    table, q = world()
    tx = table.submit_transaction
    row = {"parent": f"long-reservation:{q.quote_id}", "project": scope_key(PROJECT),
           "global": scope_key(), "duration": duration_key(PROJECT)}[version_of]
    raced = []

    def wire(ops, **options):
        if not raced:
            raced.append(True)
            table.versions[row] += 1
        tx(ops, **options)

    monkeypatch.setattr(table, "submit_transaction", wire)
    assert cancel(table, q)["released_cents"] == 300
    assert read(table, q) == cancel(table, q)
    assert finance(table) == (0, 0, 0, 0)
    assert [len(batch) for batch in table.calls] == [6, 6]


def test_incomplete_inventory_cannot_release(monkeypatch):
    table, q = world()
    get = table.get_entity

    def deny(partition_key, row_key, **options):
        if row_key == key(q, 2):
            raise ServiceResponseError("private provider detail")
        return get(partition_key=partition_key, row_key=row_key, **options)

    monkeypatch.setattr(table, "get_entity", deny)
    with pytest.raises(cancellation.CancellationHeld, match="^original_cancel_inventory_unverified$"):
        cancel(table, q)
    assert read(table, q)["state"] == "not_cancelled"
    assert finance(table) == (0, 300, 0, 30)
    assert not table.calls


def test_deadline_before_atomic_release_leaves_no_fence(monkeypatch):
    table, q = world()
    now = [CANCEL_AT]
    deadline = CANCEL_AT + timedelta(seconds=12)
    original = table.get_entity

    def expire(partition_key, row_key, **options):
        if row_key == key(q, 3):
            now[0] = deadline
        return original(partition_key=partition_key, row_key=row_key, **options)

    monkeypatch.setattr(table, "get_entity", expire)
    with pytest.raises(cancellation.CancellationHeld, match="original_cancel_window_closed"):
        cancel(table, q, clock=lambda: now[0], deadline=deadline)
    assert read(table, q)["state"] == "not_cancelled"
    assert finance(table) == (0, 300, 0, 30) and not table.calls


@pytest.mark.parametrize("field", ["orphan_marker", "marker", "audit", "mask", "total"])
def test_corrupt_cancellation_cannot_be_read_or_unlock_claim(field):
    table, q = world()
    cancel(table, q)
    parent = table.records[f"long-reservation:{q.quote_id}"]
    pin = table.records[cancel_key(q.quote_id)]
    if field == "orphan_marker":
        for name in ("cancelState", "cancelOperationId", "cancelRequestedAt", "releasedPositions"):
            del parent[name]
    elif field == "marker":
        pin["state"] = "requested"
    elif field == "audit":
        del table.records["audit:" + pin["operationId"]]
    elif field == "mask":
        parent["releasedPositions"] = "x" * 64
    elif field == "total":
        pin["releasedCents"] = 299
    with pytest.raises(cancellation.CancellationHeld):
        read(table, q)
    with pytest.raises(journal.AttemptHeld):
        claim(table, q)


@pytest.mark.parametrize("case", ["owner", "project", "gate", "deadline", "future_approval"])
def test_unapproved_or_expired_cancel_never_fences_or_releases(case):
    table, q = world()
    d = {
        "owner": {"owner": OTHER_OWNER}, "project": {"project": OTHER_PROJECT},
        "gate": {"may_cancel": lambda *_: False}, "deadline": {"deadline": CANCEL_AT},
        "future_approval": {"clock": lambda: CREATED - timedelta(seconds=1), "deadline": CREATED + timedelta(seconds=30)},
    }
    with pytest.raises(cancellation.CancellationHeld):
        cancel(table, q, **d[case])
    assert not table.calls and read(table, q)["state"] == "not_cancelled"
    assert finance(table) == (0, 300, 0, 30)


def test_full_256_shot_release_still_has_a_fixed_transaction_size():
    table, q = world(256, policy=QuoteLimits(2560, 256, 1, 25_600))
    result = cancel(table, q)
    assert (result["released_shots"], result["released_cents"], result["released_seconds"]) == (256, 25_600, 2560)
    assert [len(batch) for batch in table.calls] == [6]


def test_concurrent_known_settlement_does_not_let_cancel_release_stale_budget(monkeypatch):
    table, q = world()
    evidence = terminal(table, q)
    tx = table.submit_transaction
    once = []

    def wire(ops, **options):
        if len(ops) == 6 and not once:
            once.append(True)
            assert settle(table, q, evidence)["actual_cents"] == 100
        tx(ops, **options)

    monkeypatch.setattr(table, "submit_transaction", wire)
    assert cancel(table, q)["released_cents"] == 200
    assert finance(table) == (100, 0, 10, 0)
    assert read(table, q)["state"] == "cancelled"
    assert [len(batch) for batch in table.calls] == [12, 6, 6]


def test_owner_revocation_before_atomic_release_cannot_release():
    table, q = world()
    authorized = iter((True, False))

    with pytest.raises(cancellation.CancellationHeld, match="original_cancel_denied"):
        cancel(table, q, may_cancel=lambda *_: next(authorized))
    assert not table.calls
    assert read(table, q)["state"] == "not_cancelled"
    assert finance(table) == (0, 300, 0, 30)


def test_real_table_client_emits_one_release_batch_with_exact_conditions():
    table, q = world()
    cancel(table, q)
    wire = Wire(503, {})
    with guarded_table_client(endpoint="https://fixture.table.core.windows.net", table_name="VideoJobs",
                              credential=FakeIdentity(), inner_transport=wire) as client:
        guard = DeadlineSend(CANCEL_AT + timedelta(seconds=8), clock=lambda: CANCEL_AT)
        with pytest.raises(AmbiguousCommit):
            commit(client, table.calls[0], send_guard=guard)
    assert len(wire.sent) == 1
    method, url, _, data = wire.sent[0]
    assert (method, url) == ("POST", "https://fixture.table.core.windows.net/$batch")
    parts = data.lower().split(b"content-type: application/http")[1:]
    assert len(parts) == 6 and sum(b"if-match:" in part for part in parts) == 4
    assert not any(b"if-match: *" in part for part in parts)


@pytest.mark.parametrize("commits", [True, False])
def test_second_stop_after_a_lost_ack_writes_at_most_once(monkeypatch, tmp_path, commits):
    # 5.2.1: Studio lets the owner press Stop again after an unconfirmed stop.
    # Whether or not the first batch committed, the second stop ends with
    # exactly one release and never a second batch on top of a committed one.
    table, q = world()
    tx = table.submit_transaction

    def wire(ops, **options):
        if commits:
            tx(ops, **options)
        else:
            emulate_dispatch(options)
        raise ServiceResponseError("never echo private transport failure")

    monkeypatch.setattr(table, "submit_transaction", wire)
    with pytest.raises(cancellation.CancellationHeld, match="^original_cancel_write_unconfirmed$"):
        cancel(table, q)
    reopened = restore(table, tmp_path / "cancel-table.json")
    again = cancel(reopened, q)
    assert again["state"] == "cancelled" and again["released_cents"] == 300
    assert len(reopened.calls) == (0 if commits else 1)   # no second batch over a committed one
    assert finance(reopened) == (0, 0, 0, 0)
    assert cancel(reopened, q) == again and len(reopened.calls) == (0 if commits else 1)
