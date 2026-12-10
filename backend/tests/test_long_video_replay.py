"""LV-03: sequential, durable synthetic restart/unknown/cancel controls."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
import json
from threading import Barrier
from uuid import uuid4

import pytest

import long_video_replay as replay
from test_long_video_quote import plan
from test_long_video_reservations import FakeTable, approve, frozen


class SimulatedCrash(RuntimeError):
    pass


def crash():
    raise SimulatedCrash("discard all caller state")


def allow():
    return None


def restore(table, path):
    """Rebuild a fresh storage handle solely from saved persisted fixture rows."""
    path.write_text(json.dumps([table.records, table.versions]), encoding="ascii")
    reopened = FakeTable()
    reopened.records, reopened.versions = json.loads(path.read_text(encoding="ascii"))
    return reopened


def ready(count=3):
    table = FakeTable()
    quote = frozen(table, plan(count))
    approve(table, quote)
    replay.create_rehearsal(table, quote)
    return table, quote, replay.SyntheticProvider()


def tick(table, quote, provider, **more):
    return replay.advance(table, quote, provider, reauthorize=allow, **more)


def test_three_shots_restart_after_recorded_acceptance_never_resubmits(tmp_path):
    table, quote, provider = ready()
    journal = tmp_path / "dummy-table.json"
    accepted = []
    for index in range(3):
        assert tick(table, quote, provider)["state"] == "running"
        table = restore(table, journal)
        request = list(provider.observations)[-1]
        accepted.append(request)
        assert tick(table, quote, provider)["completed_shots"] == index
        assert provider.lookups[-1] == request
        assert len(provider.submissions) == index + 1
        provider.finish(request)
        terminal = tick(table, quote, provider)
        assert terminal["completed_shots"] == index + 1
        table = restore(table, journal)
    assert terminal["state"] == "completed"
    assert tick(table, quote, provider)["state"] == "completed"
    assert len(set(provider.submissions)) == len(provider.submissions) == len(set(accepted)) == 3
    assert sum(key.startswith("long-sim-request:") for key in table.records) == 3


@pytest.mark.parametrize(("seam", "expected"), [("after_intent", 0), ("after_submit", 1)])
def test_inconclusive_restart_holds_without_automatic_post_or_request_guess(seam, expected, tmp_path):
    table, quote, provider = ready()
    with pytest.raises(SimulatedCrash):
        tick(table, quote, provider, **{seam: crash})
    table = restore(table, tmp_path / "dummy-table.json")
    for _ in range(3):
        assert tick(table, quote, provider) == {
            "state": "held_unknown", "completed_shots": 0, "automatic_retry_allowed": False}
    assert len(provider.submissions) == expected
    assert not provider.lookups
    assert not any(key.startswith("long-sim-request:") for key in table.records)


def test_lost_intent_commit_ack_cannot_issue_a_submit(tmp_path):
    table, quote, provider = ready()
    table.lose_ack = True
    with pytest.raises(replay.ReplayHold, match="journal_commit_unconfirmed"):
        tick(table, quote, provider)
    table = restore(table, tmp_path / "dummy-table.json")
    assert replay.status(table, quote)["state"] == "held_unknown"
    assert tick(table, quote, provider)["state"] == "held_unknown"
    assert not provider.submissions


def test_lost_acceptance_commit_is_read_back_by_restarted_worker(tmp_path):
    table, quote, provider = ready()
    with pytest.raises(replay.ReplayHold, match="journal_commit_unconfirmed"):
        tick(table, quote, provider, after_submit=lambda: setattr(table, "lose_ack", True))
    table = restore(table, tmp_path / "dummy-table.json")
    assert replay.status(table, quote)["state"] == "running"
    tick(table, quote, provider)
    assert len(provider.submissions) == len(provider.lookups) == 1


def test_racing_executors_cannot_both_claim_one_shot():
    table, quote, provider = ready()
    table.calls.clear()
    table.await_both = Barrier(2)

    def contender():
        try:
            return tick(table, quote, provider)["state"]
        except replay.ReplayHold as error:
            return str(error)

    with ThreadPoolExecutor(2) as workers:
        results = list(workers.map(lambda _: contender(), range(2)))
    assert sorted(results) == ["journal_contention", "running"]
    assert len(provider.submissions) == 1


def test_cancel_before_admission_refuses_submits_and_is_durable(tmp_path):
    table, quote, provider = ready()
    assert replay.cancel(table, quote, reauthorize=allow)["state"] == "cancelled"
    table = restore(table, tmp_path / "dummy-table.json")
    assert tick(table, quote, provider)["state"] == "cancelled"
    assert not (provider.submissions or provider.lookups)


def test_cancel_after_intent_is_visible_before_simulated_send():
    table, quote, provider = ready()
    result = tick(table, quote, provider, after_intent=lambda: replay.cancel(table, quote, reauthorize=allow))
    assert result["state"] == "cancel_requested_in_flight"
    assert not provider.submissions


def test_cancel_after_known_acceptance_can_record_result_but_never_admit_another_shot(tmp_path):
    table, quote, provider = ready()
    tick(table, quote, provider)
    request = next(iter(provider.observations))
    provider.finish(request)
    assert replay.cancel(table, quote, reauthorize=allow)["state"] == "cancel_requested_in_flight"
    table = restore(table, tmp_path / "dummy-table.json")
    assert tick(table, quote, provider)["state"] == "cancelled"
    assert tick(table, quote, provider)["completed_shots"] == 1
    assert len(provider.submissions) == 1


def test_confirmed_failure_holds_without_replacement_or_automatic_retry(tmp_path):
    table, quote, provider = ready()
    tick(table, quote, provider)
    request = next(iter(provider.observations))
    provider.finish(request, succeed=False)
    assert tick(table, quote, provider)["state"] == "held_failed"
    table = restore(table, tmp_path / "dummy-table.json")
    assert tick(table, quote, provider)["state"] == "held_failed"
    assert len(provider.submissions) == 1


def test_unapproved_or_corrupted_allocation_cannot_start():
    table = FakeTable()
    quote = frozen(table, plan(3))
    with pytest.raises(replay.ReplayHold, match="parent_reservation_unverified"):
        replay.create_rehearsal(table, quote)
    approve(table, quote)
    replay.create_rehearsal(table, quote)
    record = table.records["long-sim-replay:" + quote.quote_id]
    before = deepcopy(record)
    record["state0"] = record["state0"].replace('"ceiling_cents":100', '"ceiling_cents":1', 1)
    provider = replay.SyntheticProvider()
    with pytest.raises(replay.ReplayHold, match="invalid_replay_journal"):
        tick(table, quote, provider)
    assert not provider.submissions
    table.records[record["RowKey"]] = before
    table.records["long-reservation:" + quote.quote_id]["reservedSeconds"] += 5
    with pytest.raises(replay.ReplayHold, match="parent_reservation_unverified"):
        tick(table, quote, provider)
    assert not provider.submissions


def test_altered_bound_receipt_cannot_poll_another_attempt():
    table, quote, provider = ready()
    tick(table, quote, provider)
    request = next(iter(provider.observations))
    table.records["long-sim-request:" + request]["attempt"] = str(uuid4())
    with pytest.raises(replay.ReplayHold, match="synthetic_request_binding_unverified"):
        tick(table, quote, provider)
    assert len(provider.submissions) == 1 and not provider.lookups


def test_wrong_adapter_or_revoked_post_intent_cannot_mutate_provider():
    table, quote, provider = ready()
    with pytest.raises(replay.ReplayHold, match="offline_simulator_required"):
        tick(table, quote, object())
    checks = iter((None, replay.ReplayHold("owner_changed")))

    def required_owner():
        error = next(checks)
        if error is not None:
            raise error

    with pytest.raises(replay.ReplayHold, match="owner_changed"):
        replay.advance(table, quote, provider, reauthorize=required_owner)
    assert replay.status(table, quote)["state"] == "held_unknown"
    assert not provider.submissions


def test_same_digest_cannot_be_reused_with_a_different_ordered_plan():
    table, quote, provider = ready()
    altered = replace(quote, shots=tuple(reversed(quote.shots)))
    assert altered.quote_digest == quote.quote_digest and altered.shots != quote.shots
    with pytest.raises(replay.ReplayHold, match="parent_reservation_unverified"):
        tick(table, altered, provider)
    assert not provider.submissions


def test_new_hold_drift_between_intent_and_send_is_refused():
    table, quote, provider = ready()
    def undo_parent_proof():
        del table.records["long-reservation:" + quote.quote_id]

    with pytest.raises(replay.ReplayHold, match="parent_reservation_unverified"):
        tick(table, quote, provider, after_intent=undo_parent_proof)
    assert not provider.submissions
