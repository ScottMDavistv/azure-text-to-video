"""Dormant replacement acceptance; no Azure, provider calls or paid actions."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from threading import Barrier

from azure.core.exceptions import ServiceResponseError
import pytest

from deadline_send import emulate_dispatch
from finance_controls import scope_key
from long_video_plan import QuoteLimits
import long_video_replacement as replacement
from paid_admission import duration_key
from test_long_video_billing import NOW
from test_long_video_quote import BRIEF, LIMITS, OTHER_OWNER, OWNER, PROJECT
from test_long_video_settlement import finance, settle, terminal, world


LATER = NOW + timedelta(seconds=5)


def prepared(*, failed=True, settled=True):
    table, parent = world()
    evidence = terminal(table, parent, outcome="failed" if failed else "completed")
    if settled:
        settle(table, parent, evidence)
    table.calls.clear()
    return table, parent


def identity(parent):
    return dict(project=PROJECT, owner=OWNER, quote_id=parent.quote_id, position=1,
                active_owner=lambda *_: True)


def propose(table, parent, **kw):
    opts = {**identity(parent), "limits": LIMITS, "parent_available": lambda *_: True,
            "clock": lambda: LATER, **kw}
    return replacement.propose(table, **opts)


def reserve(table, parent, proposal, **kw):
    opts = {**identity(parent), "proposal": proposal["proposal_id"], "offer_digest": proposal["offer_digest"],
            "limits": LIMITS, "parent_available": lambda *_: True, "clock": lambda: LATER + timedelta(seconds=2),
            **kw}
    return replacement.reserve(table, **opts)


def read(table, parent, proposal):
    return replacement.read_reservation(table, **identity(parent), proposal=proposal["proposal_id"],
                                        offer_digest=proposal["offer_digest"])


def test_separate_quote_approval_reserves_once_and_preserves_original_ledger():
    table, parent = prepared()
    saved = deepcopy(table.records)
    assert finance(table) == (0, 200, 10, 20)
    q = propose(table, parent)
    assert q["state"] == "replacement_proposed" and q["attempt_id"] is None
    assert finance(table) == (0, 200, 10, 20)
    assert BRIEF not in str(q)
    h = reserve(table, parent, q)
    assert (h["state"], h["maximum_cents"], h["duration_s"]) == ("replacement_reserved", 100, 10)
    assert h["attempt_id"] and not h["submission_authorized"] and not h["automatic_retry_allowed"]
    assert finance(table) == (0, 300, 10, 30)
    for key, row in saved.items():
        if key not in {scope_key(PROJECT), scope_key(), duration_key(PROJECT)}:
            assert table.records[key] == row
    assert read(table, parent, q) == h == reserve(table, parent, q, clock=lambda: LATER + timedelta(hours=1))
    assert [len(batch) for batch in table.calls] == [2, 1, 16]


@pytest.mark.parametrize("rule", ["successful", "unsettled", "wrong_owner", "parent_closed",
                                  "limited", "no_policy", "misbound_settlement"])
def test_unsafe_source_or_missing_authority_never_even_creates_a_proposal(rule):
    table, parent = prepared(failed=rule != "successful", settled=rule != "unsettled")
    overrides = {}
    if rule == "wrong_owner":
        overrides["owner"] = OTHER_OWNER
    elif rule == "parent_closed":
        overrides["parent_available"] = lambda *_: False
    elif rule == "limited":
        overrides["limits"] = QuoteLimits(5, 1, 1, 50)
    elif rule == "no_policy":
        overrides["limits"] = None
    elif rule == "misbound_settlement":
        table.records[f"long-settle-intent:{parent.quote_id}:1"]["providerRequestId"] = "changed"
    before = deepcopy(table.records)
    with pytest.raises(replacement.ReplacementHeld):
        propose(table, parent, **overrides)
    assert table.records == before and not table.calls


@pytest.mark.parametrize("rule", ["changed_digest", "expired", "no_funds", "no_seconds", "lower_cap", "intake"])
def test_approval_fails_closed_before_claiming_when_terms_or_limits_have_changed(rule):
    table, parent = prepared()
    q = propose(table, parent)
    overrides = {}
    if rule == "changed_digest":
        overrides["offer_digest"] = "a" * 64
    elif rule == "expired":
        overrides["clock"] = lambda: LATER + timedelta(minutes=10)
    elif rule == "no_funds":
        table.records[scope_key()]["ceilingCents"] = 250
    elif rule == "no_seconds":
        table.records[duration_key(PROJECT)]["ceilingSeconds"] = 35
    elif rule == "lower_cap":
        overrides["limits"] = QuoteLimits(5, 1, 1, 50)
    elif rule == "intake":
        overrides["parent_available"] = lambda *_: False
    before = deepcopy(table.records)
    with pytest.raises(replacement.ReplacementHeld):
        reserve(table, parent, q, **overrides)
    assert table.records == before
    assert [len(batch) for batch in table.calls] == [2]


def test_two_proposals_for_the_same_position_cannot_both_reserve():
    table, parent = prepared()
    proposals = [propose(table, parent), propose(table, parent)]
    table.calls.clear()
    table.await_both = Barrier(2)

    def run(q):
        try:
            return reserve(table, parent, q)["state"]
        except replacement.ReplacementHeld as error:
            return str(error)

    with ThreadPoolExecutor(2) as workers:
        results = list(workers.map(run, proposals))
    assert sorted(results) == ["replacement_claim_unconfirmed", "replacement_reserved"]
    assert finance(table) == (0, 300, 10, 30)
    assert sorted(len(batch) for batch in table.calls) == [1, 1, 16]


@pytest.mark.parametrize("committed", [True, False])
def test_lost_final_ack_preserves_latch_and_allows_only_exact_durable_readback(monkeypatch, committed):
    table, parent = prepared()
    q = propose(table, parent)
    actual = table.submit_transaction
    sent = []

    def wire(ops, **options):
        sent.append(len(ops))
        if len(ops) == 1 or committed:
            actual(ops, **options)
        else:
            emulate_dispatch(options)
        if len(ops) > 1:
            raise ServiceResponseError("never public")

    monkeypatch.setattr(table, "submit_transaction", wire)
    with pytest.raises(replacement.ReplacementHeld, match="^replacement_reservation_unconfirmed$"):
        reserve(table, parent, q)
    if committed:
        assert reserve(table, parent, q) == read(table, parent, q)
        assert finance(table) == (0, 300, 10, 30)
    else:
        with pytest.raises(replacement.ReplacementHeld, match="^replacement_reservation_unconfirmed$"):
            reserve(table, parent, q)
        assert finance(table) == (0, 200, 10, 20)
    assert sent == [1, 16]


@pytest.mark.parametrize("row_kind", [
    "long-active-attempt", "long-reservation", "global", "project", "duration",
    "journal_binding", "journal_acceptance", "journal_terminal", "long-settle-intent",
    "provider-request", "receipt", "audit",
])
def test_version_change_after_claim_aborts_all_budget_updates(monkeypatch, row_kind):
    table, parent = prepared()
    q = propose(table, parent)
    actual = table.submit_transaction

    def wire(ops, **options):
        if len(ops) > 1:
            scope_rows = {"long-active-attempt": f"long-active-attempt:{parent.quote_id}:1",
                          "long-reservation": f"long-reservation:{parent.quote_id}",
                          "global": scope_key(), "project": scope_key(PROJECT),
                          "duration": duration_key(PROJECT),
                          "journal_acceptance": f"long-original-observation:{parent.quote_id}:1:acceptance",
                          "journal_terminal": f"long-original-observation:{parent.quote_id}:1:terminal",
                          "audit": "audit:" + table.records[
                              f"long-settle-intent:{parent.quote_id}:1"]["operationId"],
                          "journal_binding": next(k for k in table.records if k.startswith("long-original-request:"))}
            row = scope_rows.get(row_kind) or next(k for k in table.records if k.startswith(row_kind + ":"))
            table.versions[row] += 1
        actual(ops, **options)

    monkeypatch.setattr(table, "submit_transaction", wire)
    with pytest.raises(replacement.ReplacementHeld):
        reserve(table, parent, q)
    assert finance(table) == (0, 200, 10, 20)
    assert [len(batch) for batch in table.calls] == [2, 1, 16]


@pytest.mark.parametrize("check", ["owner", "parent", "deadline"])
def test_revocation_or_cutoff_after_claim_never_applies_a_hold(monkeypatch, check):
    table, parent = prepared()
    q = propose(table, parent)
    actual = table.submit_transaction
    current = [LATER + timedelta(seconds=2)]
    eligible = [True]

    def wire(ops, **options):
        actual(ops, **options)
        if len(ops) == 1:
            if check == "deadline":
                current[0] += timedelta(minutes=10)
            else:
                eligible[0] = False

    monkeypatch.setattr(table, "submit_transaction", wire)
    opts = {"clock": lambda: current[0]}
    if check == "owner":
        opts["active_owner"] = lambda *_: eligible[0]
    elif check == "parent":
        opts["parent_available"] = lambda *_: eligible[0]
    with pytest.raises(replacement.ReplacementHeld):
        reserve(table, parent, q, **opts)
    assert finance(table) == (0, 200, 10, 20)
    assert [len(batch) for batch in table.calls] == [2, 1]
    with pytest.raises(replacement.ReplacementHeld):
        read(table, parent, q)

def test_partial_replacement_receipt_is_not_usable():
    table, parent = prepared()
    q = propose(table, parent)
    reserve(table, parent, q)
    key = next(k for k in table.records if k.startswith("long-replacement-reservation:"))
    table.records[key]["reservedCents"] = 0
    with pytest.raises(replacement.ReplacementHeld):
        read(table, parent, q)
    assert [len(batch) for batch in table.calls] == [2, 1, 16]


@pytest.mark.parametrize("phase", ["acceptance", "terminal", "binding"])
@pytest.mark.parametrize("reserved", [False, True])
def test_replacement_cannot_propose_approve_or_verify_without_original_journal(phase, reserved):
    table, parent = prepared()
    q = propose(table, parent)
    if reserved:
        reserve(table, parent, q)
    counts = [len(batch) for batch in table.calls]
    # The old attempt was settled, but its authoritative evidence is now missing.
    key = (next(k for k in table.records if k.startswith("long-original-request:"))
           if phase == "binding" else f"long-original-observation:{parent.quote_id}:1:{phase}")
    del table.records[key]
    prior = deepcopy(table.records)
    for call in (lambda: propose(table, parent), lambda: reserve(table, parent, q),
                 lambda: read(table, parent, q)):
        with pytest.raises(replacement.ReplacementHeld, match="verified_settled_failure_required"):
            call()
    assert prior == table.records and [len(batch) for batch in table.calls] == counts
