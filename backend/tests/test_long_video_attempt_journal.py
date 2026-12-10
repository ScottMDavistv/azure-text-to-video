"""Internal original-shot journal tests: no provider, network or spend."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from azure.core.exceptions import ServiceResponseError

from deadline_send import emulate_dispatch
from finance_controls import scope_key
import long_video_attempt_journal as journal
from paid_admission import duration_key
from test_long_video_billing import CREATED, proof
from test_long_video_quote import OTHER_OWNER, OTHER_PROJECT, OWNER, PROJECT
from test_long_video_replacement import propose, reserve
from test_long_video_replay import restore
from test_long_video_settlement import finance, settle, world


FIRST = CREATED + timedelta(seconds=1)
ACCEPTED = CREATED + timedelta(seconds=4)
TERMINAL = CREATED + timedelta(seconds=45)


def allow(*_):
    return True


def identity(q, position=1):
    return dict(project=PROJECT, owner=OWNER, quote_id=q.quote_id, position=position)


def claim(table, q, position=1, **over):
    return journal.claim_original(table, **{
        **identity(q, position), "may_claim": allow, "clock": lambda: FIRST,
        "deadline": FIRST + timedelta(seconds=20), **over,
    })


def read(table, q, position=1):
    return journal.read_original(table, **identity(q, position), may_read=allow)


def observed(q, attempt, req=None, *, position=1, outcome="accepted", at=None):
    return journal.ServerObservation(
        PROJECT, OWNER, q.quote_id, q.quote_digest, position, attempt["attempt_id"], req or str(uuid4()),
        (at or (ACCEPTED if outcome == "accepted" else TERMINAL)).isoformat(), outcome,
    )


def record(table, o, **over):
    now = ACCEPTED if getattr(o, "outcome", None) == "accepted" else TERMINAL
    return journal.record_observation(table, o, **{
        "clock": lambda: now, "deadline": now + timedelta(seconds=20),
        "may_record": allow, "attest": allow, **over,
    })


def bound(table, q, *, outcome="completed"):
    started = claim(table, q)
    a = observed(q, started)
    record(table, a)
    t = observed(q, started, a.request_id, outcome=outcome)
    return a, t


def key(q, position=1):
    return f"long-active-attempt:{q.quote_id}:{position}"


def test_exact_journal_feeds_accounting_without_second_reservation():
    table, q = world()
    a, t = bound(table, q)
    assert record(table, t) == read(table, q)
    assert read(table, q)["state"] == "terminal"
    assert not read(table, q)["submission_authorized"] and not read(table, q)["automatic_retry_allowed"]
    assert a.request_id not in str(read(table, q))
    assert [len(x) for x in table.calls] == [5, 1, 3, 1, 2]
    assert finance(table) == (0, 300, 0, 30)
    before = len(table.calls)
    assert record(table, a)["state"] == record(table, t)["state"] == "terminal"
    assert len(table.calls) == before
    _, req, billing = proof(q, attempt=a.attempt_id, req=a.request_id)
    assert settle(table, q, (req, billing))["actual_cents"] == 100
    assert read(table, q)["state"] == "settled"
    assert finance(table) == (100, 200, 10, 20)
    assert claim(table, q, position=2, clock=lambda: TERMINAL,
                 deadline=TERMINAL + timedelta(seconds=20))["state"] == "intent_unconfirmed"


def test_exact_failed_outcome_can_be_settled_and_separately_requoted():
    table, q = world()
    a, t = bound(table, q, outcome="failed")
    assert record(table, t)["outcome"] == "failed"
    with pytest.raises(journal.AttemptHeld, match="attempt_wait_for_previous"):
        claim(table, q, position=2)
    _, req, billing = proof(q, attempt=a.attempt_id, req=a.request_id, outcome="failed")
    assert settle(table, q, (req, billing))["actual_cents"] == 0
    assert finance(table) == (0, 200, 10, 20)
    offer = propose(table, q)
    assert reserve(table, q, offer)["state"] == "replacement_reserved"
    assert read(table, q)["attempt_id"] == a.attempt_id
    assert finance(table) == (0, 300, 10, 30)


@pytest.mark.parametrize("case", ["wrong_owner", "wrong_project", "order", "bool_position",
                                  "expired", "claim_denied", "future_approval", "lost_budget",
                                  "inconsistent_seconds", "unsafe_currency", "cancelled_parent"])
def test_unverified_original_slot_never_claims_or_writes(case):
    table, q = world()
    opt = {}
    if case == "wrong_owner":
        opt["owner"] = OTHER_OWNER
    elif case == "wrong_project":
        opt["project"] = OTHER_PROJECT
    elif case == "order":
        opt["position"] = 2
    elif case == "bool_position":
        opt["position"] = True
    elif case == "expired":
        opt["deadline"] = FIRST
    elif case == "claim_denied":
        opt["may_claim"] = lambda *_: False
    elif case == "future_approval":
        opt["clock"] = lambda: CREATED - timedelta(seconds=1)
        opt["deadline"] = CREATED + timedelta(seconds=20)
    elif case == "lost_budget":
        table.records[scope_key()]["reservedCents"] = 299
    elif case == "inconsistent_seconds":
        table.records[duration_key(PROJECT)]["reservedSeconds"] = 29
    elif case == "unsafe_currency":
        table.records[scope_key(PROJECT)]["currency"] = "EUR"
    elif case == "cancelled_parent":
        table.records[f"long-reservation:{q.quote_id}"]["state"] = "cancelled"
    with pytest.raises(journal.AttemptHeld):
        claim(table, q, **opt)
    assert not table.calls and key(q) not in table.records


def test_concurrent_claims_leave_only_one_attempt_and_neither_permits_sending():
    table, q = world()
    table.await_both = Barrier(2)

    def contender(_):
        try:
            return claim(table, q)
        except journal.AttemptHeld as e:
            return str(e)

    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(contender, range(2)))
    done = [item for item in outcomes if isinstance(item, dict)]
    assert done == [read(table, q)]
    assert not done[0]["submission_authorized"] and not done[0]["automatic_retry_allowed"]
    assert "attempt_write_unconfirmed" in outcomes
    assert finance(table) == (0, 300, 0, 30)


def test_parent_version_change_during_claim_leaves_no_attempt(monkeypatch):
    table, q = world()
    tx = table.submit_transaction

    def cancel(actions, **options):
        table.versions[f"long-reservation:{q.quote_id}"] += 1
        tx(actions, **options)

    monkeypatch.setattr(table, "submit_transaction", cancel)
    with pytest.raises(journal.AttemptHeld, match="attempt_write_unconfirmed"):
        claim(table, q)
    assert key(q) not in table.records and finance(table) == (0, 300, 0, 30)


def test_unknown_claim_cannot_create_another_attempt(tmp_path):
    table, q = world()
    table.lose_ack = True
    with pytest.raises(journal.AttemptHeld, match="attempt_write_unconfirmed"):
        claim(table, q)
    reopened = restore(table, tmp_path / "attempt-journal.json")
    with pytest.raises(journal.AttemptHeld, match="attempt_slot_already_claimed"):
        claim(reopened, q)
    assert read(reopened, q)["state"] == "intent_unconfirmed" and not reopened.calls


@pytest.mark.parametrize("case", ["wrong_digest", "wrong_attempt", "before_intent", "future_time",
                                  "bad_request", "before_acceptance", "record_denied", "not_attested",
                                  "wrong_owner", "invalid_type", "stale", "attest_exception"])
def test_foreign_stale_or_untrusted_observation_cannot_advance_or_leak(case):
    table, q = world()
    o = observed(q, claim(table, q))
    opt = {}
    if case == "wrong_digest":
        o = replace(o, quote_digest="f" * 64)
    elif case == "wrong_attempt":
        o = replace(o, attempt_id=str(uuid4()))
    elif case == "before_intent":
        o = replace(o, observed_at=CREATED.isoformat())
    elif case == "future_time":
        o = replace(o, observed_at=(ACCEPTED + timedelta(seconds=1)).isoformat())
    elif case == "bad_request":
        o = replace(o, request_id="diagnostic body = secret")
    elif case == "before_acceptance":
        o = replace(o, outcome="failed")
    elif case == "record_denied":
        opt["may_record"] = lambda *_: False
    elif case == "not_attested":
        opt["attest"] = lambda *_: 1
    elif case == "wrong_owner":
        o = replace(o, owner_id=OTHER_OWNER)
    elif case == "invalid_type":
        o = {"outcome": "accepted"}
    elif case == "stale":
        opt["clock"] = lambda: ACCEPTED + timedelta(minutes=6)
        opt["deadline"] = ACCEPTED + timedelta(minutes=6, seconds=20)
    elif case == "attest_exception":
        def fail(*_):
            raise RuntimeError("diagnostic body = secret")
        opt["attest"] = fail
    with pytest.raises(journal.AttemptHeld) as error:
        record(table, o, **opt)
    assert "diagnostic" not in str(error.value) and "secret" not in str(error.value)
    assert [len(x) for x in table.calls] == [5]
    assert read(table, q)["state"] == "intent_unconfirmed"


@pytest.mark.parametrize("phase", ["acceptance", "terminal"])
@pytest.mark.parametrize("did_commit", [True, False])
def test_unknown_final_write_latches_transition_or_reconciles_read_only(monkeypatch, tmp_path, phase, did_commit):
    table, q = world()
    a = observed(q, claim(table, q))
    if phase == "terminal":
        record(table, a)
        pending = replace(a, outcome="completed", observed_at=TERMINAL.isoformat())
    else:
        pending = a
    tx = table.submit_transaction
    sends = []

    def lose(actions, **options):
        sends.append(len(actions))
        if len(actions) == 1 or did_commit:
            tx(actions, **options)
        else:
            emulate_dispatch(options)
        if len(actions) > 1:
            raise ServiceResponseError("diagnostic body = secret")

    monkeypatch.setattr(table, "submit_transaction", lose)
    with pytest.raises(journal.AttemptHeld, match="attempt_write_unconfirmed"):
        record(table, pending)
    reopened = restore(table, tmp_path / "attempt-journal.json")
    if did_commit:
        assert record(reopened, pending) == read(reopened, q)
        assert read(reopened, q)["state"] == ("accepted" if phase == "acceptance" else "terminal")
    else:
        with pytest.raises(journal.AttemptHeld, match="attempt_write_unconfirmed"):
            record(reopened, pending)
        assert read(reopened, q)["state"] == ("intent_unconfirmed" if phase == "acceptance" else "accepted")
    assert not reopened.calls and sends == ([1, 3] if phase == "acceptance" else [1, 2])


def test_competing_acceptance_callbacks_have_one_transition_winner():
    table, q = world()
    a = observed(q, claim(table, q))
    table.calls.clear()
    table.await_both = Barrier(2)

    def contender(_):
        try:
            return record(table, a)["state"]
        except journal.AttemptHeld as e:
            return str(e)

    with ThreadPoolExecutor(2) as pool:
        outcomes = sorted(pool.map(contender, range(2)))
    assert outcomes == ["accepted", "attempt_write_unconfirmed"]
    assert read(table, q)["state"] == "accepted"
    assert [len(x) for x in table.calls] == [1, 1, 3]


def test_cutoff_after_latching_cannot_publish_an_acceptance(monkeypatch):
    table, q = world()
    a = observed(q, claim(table, q))
    present = [ACCEPTED]
    tx = table.submit_transaction

    def latched(actions, **options):
        tx(actions, **options)
        present[0] += timedelta(seconds=21)

    monkeypatch.setattr(table, "submit_transaction", latched)
    with pytest.raises(journal.AttemptHeld, match="attempt_write_unconfirmed"):
        record(table, a, clock=lambda: present[0])
    assert read(table, q)["state"] == "intent_unconfirmed"
    with pytest.raises(journal.AttemptHeld, match="attempt_write_unconfirmed"):
        record(table, a)
    assert [len(x) for x in table.calls] == [5, 1]


def test_terminal_request_must_match_and_clock_cannot_go_back_on_next_slot():
    table, q = world()
    _, t = bound(table, q)
    with pytest.raises(journal.AttemptHeld, match="attempt_acceptance_required"):
        record(table, replace(t, request_id=str(uuid4())))
    before = len(table.calls)
    record(table, t)
    with pytest.raises(journal.AttemptHeld, match="attempt_wait_for_previous"):
        claim(table, q, position=2)
    assert len(table.calls) == before + 2


def test_reserved_request_id_cannot_be_bound_to_a_second_attempt_case_insensitively():
    table, q = world()
    a, t = bound(table, q)
    record(table, t)
    two = claim(table, q, position=2, clock=lambda: TERMINAL, deadline=TERMINAL + timedelta(seconds=20))
    later = TERMINAL + timedelta(seconds=1)
    second = observed(q, two, a.request_id.upper(), position=2, at=later)
    with pytest.raises(journal.AttemptHeld, match="attempt_write_unconfirmed"):
        record(table, second, clock=lambda: later, deadline=later + timedelta(seconds=20))
    assert read(table, q)["state"] == "terminal" and read(table, q, position=2)["state"] == "intent_unconfirmed"
    assert sum(k.startswith("long-original-request:") for k in table.records) == 1


def test_cannot_rewrite_acceptance_or_invert_a_terminal_outcome():
    table, q = world()
    a, t = bound(table, q)
    with pytest.raises(journal.AttemptHeld, match="attempt_observation_conflict"):
        record(table, replace(a, request_id=str(uuid4())))
    assert record(table, t)["state"] == "terminal"
    with pytest.raises(journal.AttemptHeld, match="attempt_observation_conflict"):
        record(table, replace(t, outcome="failed"))
    assert read(table, q)["outcome"] == "completed"
    assert [len(x) for x in table.calls] == [5, 1, 3, 1, 2]


@pytest.mark.parametrize("tamper", ["request_map", "acceptance_latch", "terminal_latch", "unknown_field"])
def test_incomplete_journal_cannot_claim_a_terminal_attempt(tamper):
    table, q = world()
    _, t = bound(table, q)
    record(table, t)
    if tamper == "request_map":
        del table.records[next(k for k in table.records if k.startswith("long-original-request:"))]
    elif tamper.endswith("_latch"):
        phase = tamper.split("_")[0]
        table.records[f"long-original-observation:{q.quote_id}:1:{phase}"]["state"] = "claimed"
    else:
        table.records[key(q)]["rawBody"] = "never public"
    with pytest.raises(journal.AttemptHeld):
        read(table, q)
    with pytest.raises(journal.AttemptHeld):
        claim(table, q, position=2)
