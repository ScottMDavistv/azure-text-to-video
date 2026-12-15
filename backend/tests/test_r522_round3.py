"""Release 5.2.2: fixes for the ChatGPT re-review of ed2dfea (backend, offline).

M6 only an absent or exactly "false" requirement means legacy; blanks refuse;
   the non-persisting preview answers from the same storage readiness.
M7 pilot quotes carry a storage fingerprint; the API (approve, export) and
   every role refuse a quote stamped for other storage before keys or dispatch.
"""

from hashlib import sha256

from fastapi import HTTPException
import pytest

import long_video_hosted as hosted
import long_video_routes as routes
import long_video_worker as worker
from hosted_lv_fakes import MemTable
from long_video_reservations import AdmissionRejected, exact_reserved_snapshot
from long_video_storage_names import (
    BINDING_FIELD, REQUIRE_SPLIT_ENV, SOURCE_TABLE_ENV, StorageNamesInvalid, split_required, storage_binding,
)
from test_long_video_hosted import ACCOUNT, OWNER, OWNER_H, PROJECT, approve, plan, world  # noqa: F401
from test_long_video_hosted import NEEDS_FFMPEG
from test_r522_ledger_split import JOBS, LEDGER, _role_env, restart, run_split, split  # noqa: F401
from test_r522_review_fixes import _api_env

SOURCES = "LongVideoSources"   # the hosted fixture's source table


def _quote_rows(table):
    return {k: r for k, r in table.rows.items() if k[1].startswith("long-quote:")}


@pytest.fixture
def pilot(split, monkeypatch):
    """The split world in pilot mode: requirement on, all three names on the API."""
    monkeypatch.setenv(REQUIRE_SPLIT_ENV, "true")
    monkeypatch.setenv(SOURCE_TABLE_ENV, SOURCES)
    # The storage settings mint checks before opening storage (the pinned account
    # and a managed identity), so the pilot preview's readiness check passes.
    monkeypatch.setattr(routes, "STORAGE_ACCOUNT", ACCOUNT)
    monkeypatch.setenv("AZURE_STORAGE_ACCOUNT", ACCOUNT)
    monkeypatch.setenv("AZURE_CLIENT_ID", "00000000-0000-4000-8000-0000000a5001")
    return split


def run_pilot(w, role, **more):
    return run_split(w, role, **{REQUIRE_SPLIT_ENV: "true", **more})


# --------------------------------------------------------------------------
# M6
# --------------------------------------------------------------------------

def test_a_blank_requirement_refuses_everywhere(monkeypatch):
    with pytest.raises(StorageNamesInvalid):
        split_required({REQUIRE_SPLIT_ENV: ""})
    assert split_required({}) is False and split_required({REQUIRE_SPLIT_ENV: "false"}) is False
    _api_env(monkeypatch, **{REQUIRE_SPLIT_ENV: ""})
    with pytest.raises(HTTPException) as caught:
        routes._ledger_table_name()
    assert caught.value.status_code == 503
    for role in hosted.ROLES:
        with pytest.raises(hosted.HostedHeld, match="^storage_configuration_invalid$"):
            hosted.role_config(role, _role_env(role, **{REQUIRE_SPLIT_ENV: ""}))
        with pytest.raises(hosted.HostedHeld, match="^storage_configuration_invalid$"):
            hosted.role_config(role, _role_env(role, **{REQUIRE_SPLIT_ENV: " "}))


@pytest.mark.parametrize("value", ["", "True", "1"])
def test_the_preview_refuses_on_a_misconfigured_pilot_api(world, monkeypatch, value):  # noqa: F811
    monkeypatch.setenv(REQUIRE_SPLIT_ENV, value)
    r = world.client.post(f"/projects/{PROJECT}/long-video/quote", json=plan(), headers=OWNER_H)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "reservation_storage_unavailable"


def test_the_preview_refuses_without_the_source_table_in_pilot_mode(split, monkeypatch):
    monkeypatch.setenv(REQUIRE_SPLIT_ENV, "true")
    monkeypatch.delenv(SOURCE_TABLE_ENV, raising=False)
    r = split.client.post(f"/projects/{PROJECT}/long-video/quote", json=plan(), headers=OWNER_H)
    assert r.status_code == 503


def test_the_preview_answers_on_a_ready_pilot_api_and_in_legacy_mode(pilot, monkeypatch):
    assert pilot.client.post(f"/projects/{PROJECT}/long-video/quote", json=plan(),
                             headers=OWNER_H).status_code == 200
    for key in (REQUIRE_SPLIT_ENV, SOURCE_TABLE_ENV, routes.LEDGER_TABLE_ENV):
        monkeypatch.delenv(key, raising=False)
    assert pilot.client.post(f"/projects/{PROJECT}/long-video/quote", json=plan(),
                             headers=OWNER_H).status_code == 200


# --------------------------------------------------------------------------
# M7: the fingerprint
# --------------------------------------------------------------------------

BASE = {"AZURE_STORAGE_ACCOUNT": "stvrfixture", "AZURE_JOBS_TABLE": JOBS, routes.LEDGER_TABLE_ENV: LEDGER,
        SOURCE_TABLE_ENV: SOURCES, REQUIRE_SPLIT_ENV: "true"}


def test_the_fingerprint_covers_the_account_and_each_canonical_name():
    one = storage_binding(BASE)
    assert len(one) == 64 and JOBS not in one and LEDGER not in one
    assert storage_binding({**BASE, routes.LEDGER_TABLE_ENV: LEDGER.upper()}) == one   # case-insensitive names
    for key, other in (("AZURE_STORAGE_ACCOUNT", "stvrother"), ("AZURE_JOBS_TABLE", "OtherJobs"),
                       (routes.LEDGER_TABLE_ENV, "LvLedgerOther01"), (SOURCE_TABLE_ENV, "LvSrcOther01")):
        assert storage_binding({**BASE, key: other}) != one
    assert storage_binding({k: v for k, v in BASE.items() if k != REQUIRE_SPLIT_ENV}) is None
    for account in ("", "Bad-Account", "st"):
        with pytest.raises(StorageNamesInvalid):
            storage_binding({**BASE, "AZURE_STORAGE_ACCOUNT": account})


def test_pilot_quotes_are_stamped_and_legacy_quotes_are_not(pilot, monkeypatch):
    w = pilot
    q = approve(w)
    ((_, row),) = _quote_rows(w.jobs).items()
    api_env = {**BASE, "AZURE_STORAGE_ACCOUNT": ACCOUNT}
    assert row[BINDING_FIELD] == storage_binding(api_env)
    assert q["quote_id"] in row["RowKey"]
    monkeypatch.delenv(REQUIRE_SPLIT_ENV)
    assert w.client.post(f"/projects/{PROJECT}/long-video/quotes", json=plan(), headers=OWNER_H).status_code == 201
    assert len(_quote_rows(w.jobs)) == 2
    assert sum(BINDING_FIELD in r for r in _quote_rows(w.jobs).values()) == 1


def test_a_pilot_worker_admits_its_own_stamped_quote(pilot):
    w = pilot
    approve(w)
    assert run_pilot(w, "worker")["state"] == "shots_complete" and len(w.sends()) == 6


def test_a_copied_reservation_in_another_ledger_holds_before_any_dispatch(pilot):
    """ChatGPT's scenario: the copy is complete and approved, but it was stamped for LEDGER."""
    w = pilot
    approve(w)
    copy = w.jobs.restore(w.jobs.snapshot())
    w.jobs = copy
    held = run_pilot(w, "worker", **{routes.LEDGER_TABLE_ENV: "LvLedgerOther01"})
    assert (held["state"], held["reason"]) == ("held", "storage_binding_mismatch")
    assert w.sends() == [] and w.container.objects == {}


@pytest.mark.parametrize("role", ["worker", "settlement", "assembly"])
def test_every_role_refuses_a_quote_stamped_for_another_account(pilot, role):
    w = pilot
    approve(w)
    held = run_pilot(w, role, AZURE_STORAGE_ACCOUNT="stvrotheraccount")
    assert (held["state"], held["reason"]) == ("held", "storage_binding_mismatch")
    assert w.sends() == []


def test_an_unstamped_quote_is_refused_once_pilot_mode_is_on(split, monkeypatch):
    w = split
    approve(w)                                            # minted and approved without the requirement
    held = run_pilot(w, "worker")
    assert (held["state"], held["reason"]) == ("held", "storage_binding_mismatch") and w.sends() == []


def test_the_api_refuses_to_approve_a_quote_stamped_for_other_storage(split, monkeypatch):
    w = split
    url = f"/projects/{PROJECT}/long-video/quotes"
    mint = w.client.post(url, json=plan(), headers=OWNER_H)
    assert mint.status_code == 201
    q = mint.json()
    monkeypatch.setenv(REQUIRE_SPLIT_ENV, "true")
    monkeypatch.setenv(SOURCE_TABLE_ENV, SOURCES)
    ok = w.client.post(f"{url}/{q['quote_id']}/approve", json={"quote_digest": q["quote_digest"]}, headers=OWNER_H)
    assert ok.status_code == 503 and ok.json()["detail"]["code"] == "storage_binding_mismatch"
    assert all(r["state"] == "quoted" for r in _quote_rows(w.jobs).values())


def test_the_snapshot_reader_checks_the_stamp(pilot):
    w = pilot
    q = approve(w)
    good = storage_binding({**BASE, "AZURE_STORAGE_ACCOUNT": ACCOUNT})
    assert exact_reserved_snapshot(w.jobs, project=PROJECT, owner=OWNER, quote_id=q["quote_id"],
                                   storage_binding=good).quote_digest == q["quote_digest"]
    with pytest.raises(AdmissionRejected, match="^storage_binding_mismatch$"):
        exact_reserved_snapshot(w.jobs, project=PROJECT, owner=OWNER, quote_id=q["quote_id"],
                                storage_binding="0" * 64)
    assert hosted.load_candidate(w.jobs, PROJECT, OWNER, q["quote_id"], storage_binding="0" * 64) is None


def test_role_config_carries_the_fingerprint_only_in_pilot_mode():
    cfg = hosted.role_config("worker", _role_env("worker", **{routes.LEDGER_TABLE_ENV: LEDGER,
                                                              REQUIRE_SPLIT_ENV: "true"}))
    assert cfg.storage_binding is not None and len(cfg.storage_binding) == 64
    legacy = hosted.role_config("worker", _role_env("worker", **{routes.LEDGER_TABLE_ENV: LEDGER}))
    assert legacy.storage_binding is None
    assert MemTable  # imported for fixtures' types


@NEEDS_FFMPEG
def test_full_pilot_run_with_the_stamp_publishes_and_exports(pilot):
    w = pilot
    q = approve(w)
    assert run_pilot(w, "worker")["state"] == "shots_complete"
    restart(w)
    assert run_pilot(w, "settlement")["state"] == "all_settled"
    restart(w)
    published = run_pilot(w, "assembly")
    assert published["state"] == "published", published
    url = f"/projects/{PROJECT}/long-video/quotes/{q['quote_id']}/export"
    full = w.client.get(url, headers=OWNER_H)
    assert full.status_code == 200 and sha256(full.content).hexdigest() == published["sha256"]


# --------------------------------------------------------------------------
# Pre-review of 90773c4: L-a (stamped quotes need pilot mode) and L-b (tests)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("role", ["worker", "settlement", "assembly"])
def test_a_role_outside_pilot_mode_refuses_a_stamped_quote(pilot, role):
    """ChatGPT's M7 copy, with the requirement also dropped on the job."""
    w = pilot
    approve(w)
    w.jobs = w.jobs.restore(w.jobs.snapshot())
    held = run_split(w, role, **{routes.LEDGER_TABLE_ENV: "LvLedgerOther01"})   # no requirement
    assert (held["state"], held["reason"]) == ("held", "storage_binding_mismatch") and w.sends() == []


def test_an_api_outside_pilot_mode_refuses_to_approve_a_stamped_quote(pilot, monkeypatch):
    w = pilot
    url = f"/projects/{PROJECT}/long-video/quotes"
    q = w.client.post(url, json=plan(), headers=OWNER_H).json()
    monkeypatch.delenv(REQUIRE_SPLIT_ENV)
    ok = w.client.post(f"{url}/{q['quote_id']}/approve", json={"quote_digest": q["quote_digest"]}, headers=OWNER_H)
    assert ok.status_code == 503 and ok.json()["detail"]["code"] == "storage_binding_mismatch"


def test_the_pilot_preview_refuses_an_invalid_storage_account(pilot, monkeypatch):
    monkeypatch.setenv("AZURE_STORAGE_ACCOUNT", "Bad-Account")
    r = pilot.client.post(f"/projects/{PROJECT}/long-video/quote", json=plan(), headers=OWNER_H)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "reservation_storage_unavailable"


def test_the_preview_refuses_a_blank_ledger_without_the_requirement(split, monkeypatch):
    monkeypatch.delenv(REQUIRE_SPLIT_ENV, raising=False)
    monkeypatch.setenv(routes.LEDGER_TABLE_ENV, "")
    r = split.client.post(f"/projects/{PROJECT}/long-video/quote", json=plan(), headers=OWNER_H)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "reservation_storage_unavailable"


@NEEDS_FFMPEG
def test_the_export_refuses_a_published_video_stamped_for_other_storage(pilot, monkeypatch):
    w = pilot
    q = approve(w)
    for role in ("worker", "settlement", "assembly"):
        assert run_pilot(w, role)["state"] in ("shots_complete", "all_settled", "published")
        restart(w)
    url = f"/projects/{PROJECT}/long-video/quotes/{q['quote_id']}/export"
    assert w.client.get(url, headers=OWNER_H).status_code == 200
    reads = len(w.container.reads)
    monkeypatch.setenv("AZURE_STORAGE_ACCOUNT", "stvrotheraccount")    # the API now names other storage
    refused = w.client.get(url, headers=OWNER_H)
    assert refused.status_code == 404 and len(w.container.reads) == reads


# --------------------------------------------------------------------------
# ChatGPT 1bd1ff2, M9: status, Stop status, the Stop write and its readback
# check the stamp; nothing skips it
# --------------------------------------------------------------------------

def _urls(q):
    base = f"/projects/{PROJECT}/long-video/quotes/{q['quote_id']}"
    return base, base + "/cancel"


def test_a_pilot_api_reads_status_and_stops_its_own_quote(pilot):
    w = pilot
    q = approve(w)
    status_url, stop_url = _urls(q)
    assert w.client.get(status_url, headers=OWNER_H).status_code == 200
    stop = w.client.post(stop_url, headers=OWNER_H)
    assert stop.status_code == 200, stop.text
    assert w.client.get(stop_url, headers=OWNER_H).json()["state"] == stop.json()["state"]


def test_an_api_outside_pilot_mode_refuses_status_and_stop_for_a_stamped_quote(pilot, monkeypatch):
    w = pilot
    q = approve(w)
    status_url, stop_url = _urls(q)
    before = w.jobs.snapshot()
    monkeypatch.setenv(REQUIRE_SPLIT_ENV, "false")
    status = w.client.get(status_url, headers=OWNER_H)
    assert status.status_code == 503 and status.json()["detail"]["code"] == "storage_binding_mismatch"
    assert w.client.get(stop_url, headers=OWNER_H).status_code == 503        # Stop status
    assert w.client.post(stop_url, headers=OWNER_H).status_code == 503       # Stop write
    assert w.jobs.snapshot() == before                                       # nothing released


def test_a_stop_on_a_stale_copy_of_the_ledger_is_refused_and_changes_nothing(pilot, monkeypatch):
    """ChatGPT's scenario: the API points at a copy; Stop must not release holds there."""
    w = pilot
    q = approve(w)
    from contextlib import nullcontext
    copy = w.jobs.restore(w.jobs.snapshot())            # the API now reads and writes a copy
    monkeypatch.setenv(routes.LEDGER_TABLE_ENV, "LvLedgerOther01")
    monkeypatch.setattr(routes, "_reservation_table", lambda ledger_name=None: nullcontext(
        copy if ledger_name == "LvLedgerOther01" else w.owners))
    w.jobs = copy
    before = copy.snapshot()
    status_url, stop_url = _urls(q)
    assert w.client.post(stop_url, headers=OWNER_H).status_code == 503
    assert w.client.get(stop_url, headers=OWNER_H).status_code == 503
    status = w.client.get(status_url, headers=OWNER_H)
    assert status.status_code == 503 and status.json()["detail"]["code"] == "storage_binding_mismatch"
    assert copy.snapshot() == before


def test_quote_reads_outside_any_scope_refuse_a_stamped_quote(pilot):
    from long_video_reservations import read_status, storage_binding_scope
    w = pilot
    q = approve(w)
    with pytest.raises(AdmissionRejected, match="^storage_binding_mismatch$"):
        read_status(w.jobs, project=PROJECT, owner=OWNER, quote_id=q["quote_id"])
    with pytest.raises(AdmissionRejected, match="^storage_binding_mismatch$"):
        exact_reserved_snapshot(w.jobs, project=PROJECT, owner=OWNER, quote_id=q["quote_id"])
    good = storage_binding({**BASE, "AZURE_STORAGE_ACCOUNT": ACCOUNT})
    with storage_binding_scope(good):
        assert read_status(w.jobs, project=PROJECT, owner=OWNER, quote_id=q["quote_id"])["state"] == "reserved"
        exact_reserved_snapshot(w.jobs, project=PROJECT, owner=OWNER, quote_id=q["quote_id"])
    with storage_binding_scope("1" * 64), pytest.raises(AdmissionRejected):
        read_status(w.jobs, project=PROJECT, owner=OWNER, quote_id=q["quote_id"])


def test_the_stop_path_inside_a_role_checks_the_stamp(pilot):
    """Internal re-reads (the worker's Stop view) use the role's own fingerprint."""
    import long_video_cancel as cancellation
    from long_video_reservations import storage_binding_scope
    w = pilot
    q = approve(w)
    allow = lambda *_a: True  # noqa: E731
    with storage_binding_scope("2" * 64), pytest.raises(Exception):
        cancellation.read_cancellation(w.jobs, project=PROJECT, owner=OWNER, quote_id=q["quote_id"],
                                       may_read=allow)
    good = storage_binding({**BASE, "AZURE_STORAGE_ACCOUNT": ACCOUNT})
    with storage_binding_scope(good):
        assert cancellation.read_cancellation(w.jobs, project=PROJECT, owner=OWNER, quote_id=q["quote_id"],
                                              may_read=allow)["state"]


# --------------------------------------------------------------------------
# ChatGPT 1bd1ff2, Low: the pilot preview refuses whenever mint would
# --------------------------------------------------------------------------

@pytest.mark.parametrize("change", [
    {"AZURE_CLIENT_ID": None},
    {"AZURE_CLIENT_ID": "not-a-uuid"},
    {"AZURE_CLIENT_ID": "00000000-0000-0000-0000-000000000000"},
    {"AZURE_STORAGE_ACCOUNT": "stvrotheraccount"},       # valid syntax, not the pinned account
    {"AZURE_JOBS_TABLE": "OtherJobs"},                  # not the pinned jobs table
])
def test_the_pilot_preview_refuses_whenever_mint_would(pilot, monkeypatch, change):
    for key, value in change.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    with pytest.raises(HTTPException) as mint_check:                 # mint opens both tables
        routes._reservation_settings()
        routes._reservation_settings(routes._ledger_table_name())
    r = pilot.client.post(f"/projects/{PROJECT}/long-video/quote", json=plan(), headers=OWNER_H)
    assert r.status_code == mint_check.value.status_code == 503
    assert r.json()["detail"]["code"] == "reservation_storage_unavailable"


def test_the_legacy_preview_keeps_its_5_2_1_behaviour_without_storage_settings(world, monkeypatch):  # noqa: F811
    for key in ("AZURE_CLIENT_ID", REQUIRE_SPLIT_ENV, routes.LEDGER_TABLE_ENV):
        monkeypatch.delenv(key, raising=False)
    assert world.client.post(f"/projects/{PROJECT}/long-video/quote", json=plan(),
                             headers=OWNER_H).status_code == 200


# --------------------------------------------------------------------------
# Pre-review of 4f13b35: approve's conflict readback and the Stop readback
# --------------------------------------------------------------------------

def test_approve_conflict_readback_checks_the_stamp(monkeypatch):
    import long_video_reservations as reservations
    from finance_controls import FinanceConflict
    from test_long_video_reservations import FakeTable, approve as approve_quote, frozen
    table = FakeTable()
    quote = frozen(table)
    key = next(k for k in table.records if k.startswith("long-quote:"))
    stamp = "4" * 64
    table.records[key]["storageBinding"] = stamp
    real_commit = reservations.commit

    def commit_then_conflict(*args, **kwargs):
        # The batch lands, then the answer is a conflict; meanwhile the row's
        # stamp is no longer this reader's (a stale copy answering the readback).
        real_commit(*args, **kwargs)
        table.records[key]["storageBinding"] = "5" * 64
        raise FinanceConflict("fixture conflict")

    monkeypatch.setattr(reservations, "commit", commit_then_conflict)
    with pytest.raises(AdmissionRejected, match="^storage_binding_mismatch$"):
        approve_quote(table, quote, storage_binding=stamp)


def test_the_stop_write_readback_checks_the_stamp(pilot, monkeypatch):
    """The Stop is written, then confirmed by reading it back; that readback must
    also check the stamp, so a binding change in between is never confirmed."""
    import long_video_cancel as cancellation
    import long_video_reservations as reservations
    w = pilot
    q = approve(w)
    real_send = cancellation._send

    def send_then_switch(*args, **kwargs):
        result = real_send(*args, **kwargs)
        reservations._ACTIVE_BINDING.set("3" * 64)      # the readback now runs under other storage
        return result

    monkeypatch.setattr(cancellation, "_send", send_then_switch)
    stop = w.client.post(_urls(q)[1], headers=OWNER_H)
    assert stop.status_code == 503 and stop.json()["detail"]["code"] == "original_cancel_parent_unverified"
