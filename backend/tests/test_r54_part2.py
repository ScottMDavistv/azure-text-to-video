"""Release 5.4 part 2 (offline, synthetic only): versions, their approval and money, the finishing job, and the logo."""
import dataclasses
import io
import json
import re
import subprocess
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import pytest
from PIL import Image, ImageDraw

import film_logo as fl
import film_versions as fv
import finishing_media as fm
from azure.core.exceptions import ServiceRequestError
from hosted_lv_fakes import MemTable

NOW = datetime(2026, 12, 29, 23, 30, tzinfo=timezone.utc)
P1, OWNER_ID = str(uuid.UUID(int=0x51)), str(uuid.UUID(int=0x52))
ENV = {"STUDIO_FINISHING_PROJECT": P1, "STUDIO_FINISHING_DAILY_MICRO": "3000000", "STUDIO_FINISHING_VERSION_MICRO": "1000000", "STUDIO_FINISHING_HELD_BACK_MICRO": "200000",
       "STUDIO_FINISHING_RUN_MICRO": "100000", "STUDIO_FINISHING_PREVIEW_MICRO": "250000", "STUDIO_FINISHING_STORAGE_BYTES": str(50 * 1024**3), "STUDIO_FINISHING_PRICES_READ": "2026-12-20"}
BASE = {"quote_id": str(uuid.UUID(int=9)), "blob_key": f"long-videos/{P1}/{uuid.UUID(int=9)}/final.mp4", "blob_etag": '"1"', "size_bytes": 1, "sha256": "a" * 64, "seconds": 4, "shots": [4]}


class Clock:
    def __init__(self, at=NOW):
        self.at = at

    def __call__(self):
        return self.at

    def go(self, **kw):
        self.at += timedelta(**kw)


class Table(MemTable):
    """With the table service's own time on every row, as Azure keeps it."""
    clock, stamps, during = None, None, None

    def submit_transaction(self, operations, **options):
        if self.during:
            hook, self.during = self.during, None
            hook()                                                              # time passes while the request is on its way
        super().submit_transaction(operations, **options)
        self.stamps = {**(self.stamps or {}), **{(o[1]["PartitionKey"], o[1]["RowKey"]): self.clock() for o in operations if self.clock}}

    def get_entity(self, **kw):
        row = super().get_entity(**kw)
        row.metadata = {**row.metadata, "timestamp": (self.stamps or {}).get((kw["partition_key"], kw["row_key"]))}
        return row

    def query_entities(self, flt, *, parameters=None):
        """Only the two filters the store uses: one project's rows of a kind, or every row."""
        every = parameters is None and flt == f"PartitionKey eq '{fv.PARTITION}'"
        assert every or flt == "PartitionKey eq @p and project eq @j and RowKey ge @a and RowKey lt @b"
        return [self.get_entity(partition_key=p, row_key=r) for (p, r), v in sorted(self.rows.items())
                if every and p == fv.PARTITION or not every and (p == parameters["p"] and (v["project"] == parameters["j"] and parameters["a"] <= r < parameters["b"]))]


@pytest.fixture
def world():
    clock = Clock()
    table = Table()
    table.clock = clock
    return fv.Store(table, clock=clock), fv.Limits(ENV), clock, table


def vid(n):
    return str(uuid.UUID(int=0x1000 + n))


def film_of(n, project=P1):
    """A finished film of its own for each version: one film has one version in the making at a time."""
    q = str(uuid.UUID(int=8 + n))
    return {**BASE, "quote_id": q, "blob_key": f"long-videos/{project}/{q}/final.mp4"}


def begun(store, limits, n=1, **kw):
    return store.begin(vid(n), **{**dict(project=P1, owner=OWNER_ID, kind="film", base=film_of(n, kw.get("project", P1)), settings={"logo": n}, limits=limits), **kw})


def approved(store, limits, n=1, **kw):
    begun(store, limits, n, **kw)
    return store.approve(vid(n), limits)


def gave(n=1, tag="x"):
    """A receipt with one file in this version's own place."""
    return {"files": [{"key": fv.prefix(P1, vid(n)) + tag}]}


def budget(store, project=P1):
    return store._budget(project)[0]


def reason(call, *a, **k):
    with pytest.raises((fv.VersionRefused, fl.LogoRefused, fm.MediaRefused)) as e:
        call(*a, **k)
    return str(e.value)


# ------------------------------------------------------------------ approval and expiry: only one can win
def test_an_approval_is_one_step_with_its_reservation_and_is_safe_to_repeat(world):
    store, limits, _, table = world
    begun(store, limits)
    assert budget(store) == {"project": P1, "day": "2026-12-29", "spent": 0, "reserved": 0, "previewSpent": 0, "previewReserved": 0, "stored": 0, "runs": 0, "stoppedAt": None, "stops": 0}
    got = store.approve(vid(1), limits)
    assert got["state"] == "approved" and budget(store)["reserved"] == limits.maximum("film", {}) == 500_000
    assert store.approve(vid(1), limits)["approvedAt"] == got["approvedAt"] and budget(store)["reserved"] == 500_000
    assert begun(store, limits)["state"] == "approved"                           # the same request again reads it
    assert reason(begun, store, limits, settings={"logo": 99}) == "version_id_used"
    begun(store, limits, 2)
    before = budget(store)
    table.drop_before = lambda ops: True
    with pytest.raises(fv.VersionUncertain):
        store.approve(vid(2), limits)
    assert budget(store) == before and store.get(vid(2))["state"] == "intent"    # neither half


def test_a_lost_answer_after_the_commit_is_found_again(world):
    store, limits, _, table = world
    begun(store, limits)
    table.lose_ack_after = lambda ops: True
    with pytest.raises(fv.VersionUncertain):
        store.approve(vid(1), limits)
    assert store.approve(vid(1), limits)["state"] == "approved" and budget(store)["reserved"] == 500_000


def test_approval_and_expiry_exclude_each_other_whatever_the_order(world):
    store, limits, clock, table = world
    begun(store, limits)
    assert store.claim(vid(1), limits) == ("later", 901)                         # the message waits for the decision
    clock.go(minutes=15)
    assert reason(store.approve, vid(1), limits) == "approval_too_late"
    assert store.claim(vid(1), limits) == ("drop", None) and store.get(vid(1))["state"] == "expired"
    assert reason(store.approve, vid(1), limits) == "approval_too_late" and budget(store)["reserved"] == 0
    # an answer that is late by seconds: the last minute belongs to nobody
    begun(store, limits, 3)
    clock.go(minutes=14, seconds=1)
    assert reason(store.approve, vid(3), limits) == "approval_too_late" and store.get(vid(3))["state"] == "intent"
    clock.go(minutes=-14, seconds=-1)
    # the race itself: the job expires the intent between the approval's read and its write
    begun(store, limits, 2)
    real = store._budget

    def late(project):
        store._budget = real
        clock.go(minutes=16)
        assert store.claim(vid(2), limits) == ("drop", None)
        clock.go(minutes=-16)
        return real(project)
    store._budget = late
    assert reason(store.approve, vid(2), limits) == "approval_too_late"
    assert store.get(vid(2))["state"] == "expired" and budget(store)["reserved"] == 0


# ------------------------------------------------------------------ money
def test_two_approvals_at_once_never_take_the_last_dollar_twice(world):
    store, limits, _, table = world
    for n in range(1, 11):
        begun(store, limits, n)
    results = []

    def one(n):
        try:
            results.append(fv.Store(table, clock=store.clock).approve(vid(n), limits)["state"])
        except (fv.VersionRefused, fv.VersionUncertain) as e:
            results.append(str(e))
    threads = [threading.Thread(target=one, args=(n,)) for n in range(1, 11)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count("approved") <= 5 and budget(store)["reserved"] == 500_000 * results.count("approved")
    for n in range(1, 11):
        try:
            store.approve(vid(n), limits)
        except fv.VersionRefused as e:
            assert str(e) == "daily_limit_reached"
    assert budget(store)["reserved"] == 2_500_000                               # 5 x $0.50; a sixth would pass $3.00 less the $0.20 held back


def test_yesterdays_open_version_still_counts_after_midnight(world):
    store, limits, clock, _ = world
    for n in range(1, 6):
        approved(store, limits, n)
    assert store.claim(vid(1), limits)[0] == "work"
    assert (budget(store)["spent"], budget(store)["reserved"]) == (100_000, 2_500_000)               # it stays reserved while the run works
    clock.go(hours=1)                                                            # 00:30 UTC
    assert (budget(store)["spent"], budget(store)["reserved"]) == (0, 2_500_000)
    begun(store, limits, 7)
    assert reason(store.approve, vid(7), limits) == "daily_limit_reached"
    assert store.claim(vid(2), limits)[0] == "work" and budget(store)["spent"] == 100_000    # a run is paid on the day it is made


def test_every_run_is_recorded_and_paid_before_it_starts_and_the_rest_is_given_back(world):
    store, limits, clock, table = world
    approved(store, limits)
    for n in range(1, fv.MAX_RUNS["film"] + 1):
        what, mine = store.claim(vid(1), limits)
        assert (what, mine["runs"], mine["claim"]) == ("work", n, n)
        assert (fv.PARTITION, f"run:{vid(1)}:{n:02d}") in table.rows
        assert budget(store)["spent"] == n * limits.run and budget(store)["reserved"] == (6 - n) * limits.run        # twice while it works
        assert store.claim(vid(1), limits)[0] == "later"                         # someone is on it
        clock.go(seconds=1)
        store.give_back(mine, "media_refused")
        assert budget(store)["spent"] == n * limits.run and budget(store)["reserved"] == (5 - n) * limits.run        # once when it ended
    what, (doc, why) = store.claim(vid(1), limits)
    assert (what, why) == ("close", "media_refused") and store.close(doc, why, used=0)
    b = budget(store)
    assert (b["spent"], b["reserved"], b["stored"]) == (500_000, 0, 0) and store.get(vid(1))["reason"] == "media_refused"
    approved(store, limits, 2)
    _, mine = store.claim(vid(2), limits)
    assert store.finish(mine, "ready", receipt={"x": 1}, used=123)
    assert (budget(store)["reserved"], budget(store)["stored"]) == (0, 123)


def test_a_run_that_lost_its_lease_can_write_nothing(world):
    store, limits, clock, _ = world
    approved(store, limits)
    _, old = store.claim(vid(1), limits)
    clock.go(seconds=fv.LEASE.total_seconds())
    _, new = store.claim(vid(1), limits)
    assert not store.finish(old, "ready", receipt=gave(1, "old"), used=1)
    store.give_back(old, "x")
    assert store.claim(vid(1), limits)[0] == "later"                             # the old run could not free the new lease
    assert store.finish(new, "ready", receipt=gave(1, "new"), used=1) and store.get(vid(1))["receipt"] == gave(1, "new")
    assert not store.finish(new, "failed", reason="x") and store.claim(vid(1), limits) == ("drop", None)


def test_an_old_price_a_changed_price_and_full_storage_stop_new_work_only(world):
    store, limits, clock, _ = world
    done = approved(store, limits)
    begun(store, limits, 2)
    small = fv.Limits({**ENV, "STUDIO_FINISHING_STORAGE_BYTES": str(fv.MAX_OUTPUT["film"] * 10 - 1)})
    assert reason(store.approve, vid(2), small) == "storage_full"
    assert store.claim(vid(2), limits) == ("drop", None) and reason(store.approve, vid(2), limits) == "storage_full"        # decided for good
    for n, over in ((3, {"STUDIO_FINISHING_RUN_MICRO": "100001"}), (4, {"STUDIO_FINISHING_VERSION_MICRO": "499999"})):
        begun(store, limits, n)
        assert reason(store.approve, vid(n), fv.Limits({**ENV, **over})) == "price_changed"
    clock.go(days=30)
    begun(store, limits, 5)
    assert reason(store.approve, vid(5), limits) == "price_too_old"
    assert store.owned(P1, OWNER_ID, done["id"]) and len(store.listed(P1, OWNER_ID)) == 5


@pytest.mark.parametrize("name", sorted(set(ENV) - {"STUDIO_FINISHING_PROJECT"}))       # its own tests are in test_r542_stop.py
def test_a_missing_or_odd_limit_turns_the_feature_off(name):
    for bad in (None, "", "-1", "1.5", "x", " 1"):
        env = {**ENV, name: bad} if bad is not None else {k: v for k, v in ENV.items() if k != name}
        assert reason(fv.Limits, env) == "versions_off"


def test_someone_elses_version_looks_like_a_missing_one(world):
    store, limits, _, _ = world
    approved(store, limits)
    other = str(uuid.UUID(int=0x99))
    for project, owner, version in ((other, OWNER_ID, vid(1)), (P1, other, vid(1)), (P1, OWNER_ID, vid(2)), (P1, OWNER_ID, "x"), (P1, OWNER_ID, None)):
        assert reason(store.owned, project, owner, version) == "version_missing"
    assert store.listed(P1, other) == [] and store.listed(other, OWNER_ID) == []
    assert reason(begun, store, limits, owner=other) == "version_missing"


# ------------------------------------------------------------------ review of 0bf8fea: H1 to H6
def test_time_that_passes_inside_the_approval_is_seen_before_the_write(world):
    """H6: the deadline is over while the budget is read, and no job has touched the row."""
    store, limits, clock, table = world
    begun(store, limits)
    real = store._budget

    def slow(project):
        out = real(project)
        clock.go(minutes=15)
        return out
    store._budget = slow
    assert reason(store.approve, vid(1), limits) == "approval_too_late"
    store._budget = real
    assert store.get(vid(1))["state"] == "intent" and budget(store)["reserved"] == 0


def held(store, limits, table, version=1):
    """Nothing about the version may move anyone's money, start a run or give a result."""
    before = {k: v["doc"] for k, v in table.rows.items()}
    assert store.claim(vid(version), limits) == ("held", None)
    assert {k: v["doc"] for k, v in table.rows.items()} == before
    return True


@pytest.mark.parametrize("stamp", [NOW + timedelta(minutes=15, seconds=1), None, "2026-12-29T23:31:00Z", NOW.replace(tzinfo=None)])
def test_an_approval_not_proven_in_time_by_the_tables_own_clock_starts_nothing(world, stamp):
    """H6: late, missing, not a time, or without a zone."""
    store, limits, clock, table = world
    approved(store, limits)
    table.stamps[(fv.PARTITION, "approval:" + vid(1))] = stamp
    clock.go(minutes=16)
    assert held(store, limits, table)


def test_previews_have_their_own_smaller_daily_limit_across_midnight(world):
    store, limits, clock, _ = world
    first = approved(store, limits, 1, kind="stills")
    assert first["maximum"] == 200_000 and budget(store)["previewReserved"] == 200_000
    begun(store, limits, 2, kind="stills")
    assert reason(store.approve, vid(2), limits) == "preview_limit_reached"
    assert approved(store, limits, 3)["state"] == "approved"                     # a film is not a preview
    clock.go(hours=1)                                                            # after midnight the open one still counts
    begun(store, limits, 4, kind="stills")
    assert reason(store.approve, vid(4), limits) == "preview_limit_reached"
    _, mine = store.claim(vid(1), limits)
    assert (budget(store)["previewSpent"], budget(store)["previewReserved"]) == (100_000, 200_000)
    assert store.finish(mine, "ready", receipt={}, used=1) and (budget(store)["previewSpent"], budget(store)["previewReserved"]) == (100_000, 0)
    begun(store, limits, 5, kind="stills")
    assert reason(store.approve, vid(5), limits) == "preview_limit_reached"      # 0.10 spent + 0.20 would pass 0.25
    clock.go(days=1)
    assert approved(store, limits, 6, kind="stills")["state"] == "approved"


@pytest.mark.parametrize("change,why", [("old", "price_too_old"), ("run price", "price_changed")])
def test_an_old_or_changed_price_starts_no_run_and_charges_nothing(world, change, why):
    store, limits, clock, table = world
    approved(store, limits)
    if change == "old":
        clock.go(days=29)
    else:
        limits = fv.Limits({**ENV, "STUDIO_FINISHING_RUN_MICRO": "90000"})
    what, (doc, said) = store.claim(vid(1), limits)
    assert (what, said) == ("close", why) and store.close(doc, said, used=0)
    assert (budget(store)["spent"], budget(store)["reserved"]) == (0, 0) and store.get(vid(1))["reason"] == why


@pytest.mark.parametrize("where,value", [("settings", {"logo": 2}), ("kind", "stills"), ("maximum", 1), ("id", vid(9)), ("project", str(uuid.UUID(int=0x77))),
                                         ("owner", str(uuid.UUID(int=0x78))), ("reserved", 900_000), ("heldBytes", 0), ("charging", 3), ("runDay", "2026-01-01"), ("runs", -1), ("lostRuns", 3), ("runPrice", 1),
                                         ("intentEndsAt", "2030-01-01T00:00:00+00:00"), ("base", {**BASE, "sha256": "b" * 64}), ("base", {**BASE, "blob_key": "long-videos/other/final.mp4"})])
def test_a_row_changed_after_the_approval_is_held_and_moves_nobodys_money(world, where, value):
    """H5: also with a digest made to fit the change, and also when the change comes while a run is working."""
    store, limits, _, table = world
    approved(store, limits)
    approved(store, limits, 9)                                                   # the version a changed ID would point at
    key = (fv.PARTITION, "version:" + vid(1))
    real = table.rows[key]["doc"]
    for fitted in (False, True):
        doc = {**json.loads(real), where: value}
        if fitted:
            doc["digest"] = fv.settings_digest(doc["kind"], doc["base"], doc["settings"])
        table.rows[key]["doc"] = json.dumps(doc)
        assert held(store, limits, table)
        assert where == "id" or not store.close(doc, "x", used=0)               # claim never hands out another ID than it was asked for
    table.rows[key]["doc"] = real
    _, mine = store.claim(vid(1), limits)
    good = table.rows[key]["doc"]
    table.rows[key]["doc"] = json.dumps({**json.loads(good), where: value})
    before = {k: v["doc"] for k, v in table.rows.items()}
    assert not store.finish(mine, "ready", receipt={}, used=1) and {k: v["doc"] for k, v in table.rows.items()} == before


def test_a_run_is_never_charged_to_a_day_that_is_over(world):
    """H2: midnight passes before the write, and inside it."""
    store, limits, clock, table = world
    approved(store, limits, 1, kind="stills")
    clock.go(minutes=29, seconds=30)                                             # 23:59:30
    assert store.claim(vid(1), limits) == ("later", 31) and budget(store)["spent"] == 0
    clock.go(seconds=-60)                                                        # 23:58:30, and the write takes two minutes
    table.during = lambda: clock.go(minutes=2)
    what, mine = store.claim(vid(1), limits)
    b = budget(store)
    assert what == "work" and (b["day"], b["spent"], b["previewSpent"], b["reserved"], b["previewReserved"]) == ("2026-12-30", 0, 0, 200_000, 200_000)
    assert store.finish(mine, "ready", receipt=gave(), used=1)                   # the day it worked on has paid for it
    b = budget(store)
    assert (b["spent"], b["previewSpent"], b["reserved"], b["previewReserved"]) == (100_000, 100_000, 0, 0)


@pytest.mark.parametrize("when", ["inside the claim", "while it works", "inside the end"])
@pytest.mark.parametrize("end", ["finish", "give back", "lost"])
@pytest.mark.parametrize("kind,why,fill", [("stills", "preview_limit_reached", 0), ("film", "daily_limit_reached", 4)])
def test_no_approval_slips_in_wherever_midnight_falls(world, kind, why, fill, end, when):
    """H2, second and third review: a run's amount is held against everyone until the run has ended."""
    store, limits, clock, table = world
    limits = fv.Limits({**ENV, "STUDIO_FINISHING_DAILY_MICRO": "2700000"})
    approved(store, limits, 1, kind=kind)
    for _ in range(fv.MAX_RUNS[kind] - 1):
        _, mine = store.claim(vid(1), limits)
        store.give_back(mine, "storage_unavailable")
    for n in range(20, 20 + fill):
        approved(store, limits, n)
    tries = iter(range(30, 60))

    def nobody_gets_in():
        n = next(tries)
        begun(store, limits, n, kind=kind)
        assert reason(store.approve, vid(n), limits) == why
        b = budget(store)
        extra = limits.run if store.get(vid(1))["charging"] and b["spent"] else 0             # counted twice on its own day
        assert b["previewSpent"] + b["previewReserved"] - extra * (kind == "stills") <= limits.previews
        assert b["spent"] + b["reserved"] + limits.held_back - extra <= limits.daily
    clock.go(minutes=28, seconds=30)
    if when == "inside the claim":
        table.during = lambda: clock.go(minutes=2)
    what, mine = store.claim(vid(1), limits)
    assert what == "work"
    nobody_gets_in()
    if when == "while it works":
        clock.go(minutes=2)
        nobody_gets_in()
    if when == "inside the end":
        table.during = lambda: clock.go(minutes=2)
    if end == "finish":
        assert store.finish(mine, "ready", receipt=gave(), used=1)
    elif end == "give back":
        store.give_back(mine, "storage_unavailable")
    else:
        clock.go(seconds=fv.LEASE.total_seconds() + 1)
        assert store.claim(vid(1), limits)[0] == "close"
    b = budget(store)
    paid = when != "inside the end" or end == "lost"                             # in the other case it had ended before midnight
    assert b["day"] == "2026-12-30" and b["spent"] == limits.run * paid and b["reserved"] == 500_000 * fill


@pytest.mark.parametrize("step", ["claim", "finish", "give back"])
@pytest.mark.parametrize("lost", ["before", "after"])
def test_a_lost_answer_in_either_step_of_paying_never_gives_the_amount_away(world, step, lost):
    store, limits, clock, table = world
    approved(store, limits)
    mine = None if step == "claim" else store.claim(vid(1), limits)[1]
    real = table.submit_transaction

    def flaky(ops, **kw):
        if lost == "after":
            real(ops, **kw)
        raise ServiceRequestError("synthetic")
    table.submit_transaction = flaky
    with pytest.raises(fv.VersionUncertain):
        store.claim(vid(1), limits) if step == "claim" else store.finish(mine, "failed", reason="media_refused", used=0) if step == "finish" else store.give_back(mine, "x")
    table.submit_transaction = real
    clock.go(seconds=fv.LEASE.total_seconds() + 1)
    what, now = store.claim(vid(1), limits)
    b, runs = budget(store), len([k for k in table.rows if k[1].startswith("run:")])
    if step == "finish" and lost == "after":
        assert what == "drop" and (b["spent"], b["reserved"], runs) == (100_000, 0, 1)
    else:
        first = 0 if (step, lost) == ("claim", "before") else 1
        assert what == "work" and now["runs"] == runs == 1 + first and (b["spent"], b["reserved"]) == (100_000 * runs, 600_000 - 100_000 * runs)


@pytest.mark.parametrize("change", [{"settings": {"logo": 2}}, {"owner": str(uuid.UUID(int=0x78))}, {"project": str(uuid.UUID(int=0x77))}, {"kind": "stills"}, {"maximum": 1}])
def test_a_draft_changed_before_the_approval_is_never_approved(world, change):
    """H5, third review: with a digest made to fit. No hold, no run, no close, nothing written."""
    store, limits, clock, table = world
    begun(store, limits)
    key = (fv.PARTITION, "version:" + vid(1))
    doc = {**json.loads(table.rows[key]["doc"]), **change}
    doc["base"] = {**doc["base"], "blob_key": fv.film_key(doc["project"], doc["base"]["quote_id"])}
    doc["digest"] = fv.settings_digest(doc["kind"], doc["base"], doc["settings"])
    table.rows[key]["doc"] = json.dumps(doc)
    before = {k: v["doc"] for k, v in table.rows.items()}
    assert reason(store.approve, vid(1), limits) == "approval_not_proven" and store.claim(vid(1), limits) == ("held", None)
    clock.go(minutes=20)
    assert store.claim(vid(1), limits) == ("held", None) and store.get(vid(1)) is None
    assert {k: v["doc"] for k, v in table.rows.items()} == before


def test_a_result_is_never_given_after_the_lease(world):
    """H4: the lease ends while the budget is read, and while the final write is on its way. Nobody else took over."""
    store, limits, clock, table = world
    approved(store, limits)
    _, mine = store.claim(vid(1), limits)
    real = store._budget

    def slow(project):
        out = real(project)
        clock.go(seconds=fv.LEASE.total_seconds())
        return out
    store._budget = slow
    assert store.finish(mine, "ready", receipt=gave(), used=1) is False and store.get(vid(1))["state"] == "approved"
    store._budget = real
    _, mine = store.claim(vid(1), limits)
    table.during = lambda: clock.go(seconds=fv.LEASE.total_seconds() + 1)
    store.finish(mine, "ready", receipt=gave(), used=1)
    for seen in (store.get(vid(1)), store.listed(P1, OWNER_ID)[0]):
        assert (seen["state"], seen["reason"], seen["receipt"]) == ("failed", "published_too_late", None)


def test_an_ended_lease_publishes_nothing_even_when_nobody_took_over(world):
    """H4: and the room of a run that never said how it ended stays counted for good."""
    store, limits, clock, _ = world
    approved(store, limits)
    _, old = store.claim(vid(1), limits)
    assert store.still_mine(old)
    clock.go(seconds=fv.LEASE.total_seconds())
    assert not store.still_mine(old) and not store.finish(old, "ready", receipt={"x": 1}, used=1) and store.get(vid(1))["state"] == "approved"
    _, new = store.claim(vid(1), limits)
    assert new["lostRuns"] == 1 and store.finish(new, "ready", receipt={"x": 2}, used=10)
    assert budget(store)["stored"] == 10 + fv.MAX_OUTPUT["film"]


def test_storage_is_held_for_every_run_an_approval_allows_and_for_every_upload_before_it_is_written(world):
    """H1: at the limit, with retries that all leave a file."""
    store, _, clock, _ = world
    room = fv.MAX_OUTPUT["film"]
    limits = fv.Limits({**ENV, "STUDIO_FINISHING_STORAGE_BYTES": str(5 * room + 100)})
    store.count_upload(P1, "a" * 64, 101, limits)
    begun(store, limits)
    assert reason(store.approve, vid(1), limits) == "storage_full"
    limits = fv.Limits({**ENV, "STUDIO_FINISHING_STORAGE_BYTES": str(5 * room + 101)})
    approved(store, limits, 2)
    assert budget(store)["stored"] == limits.storage and reason(store.count_upload, P1, "b" * 64, 1, limits) == "storage_full"
    store.count_upload(P1, "a" * 64, 101, limits)                                # the same file again takes nothing
    for _ in range(5):
        _, mine = store.claim(vid(2), limits)
        store.give_back(mine, "storage_unavailable", uncertain=True)
        assert budget(store)["stored"] <= limits.storage
    _, (doc, why) = store.claim(vid(2), limits)
    assert store.close(doc, why, used=5 * room) and budget(store)["stored"] == limits.storage


# ------------------------------------------------------------------ the logo file
def logo_file(kind="PNG", mode="RGBA", size=(400, 100), ink="blue", page=(0, 0, 0, 0)):
    im = Image.new("RGBA", size, page)
    ImageDraw.Draw(im).rectangle((size[0] // 8, size[1] // 4, size[0] * 7 // 8, size[1] * 3 // 4), fill=ink)
    out = io.BytesIO()
    im.convert(mode).save(out, kind, **({"exif": b"Exif\0\0secret-place"} if kind == "JPEG" else {}))
    return out.getvalue()


def test_a_logo_is_written_again_trimmed_and_can_lose_a_plain_background_or_turn_white():
    data, w, h, light = fl.clean(logo_file())
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and (w, h) == (301, 51) and light < 60
    flat = logo_file("JPEG", "RGB", page="white")
    kept, w0, h0, _ = fl.clean(flat)
    assert (w0, h0) == (400, 100) and b"secret-place" not in kept
    cut, w1, h1, _ = fl.clean(flat, remove_background=True)
    assert abs(w1 - 301) < 12 and abs(h1 - 51) < 12
    white, *_, light = fl.clean(flat, remove_background=True, white=True)
    im = Image.open(io.BytesIO(white))
    assert light == 255 and im.mode == "RGBA" and im.convert("RGB").getextrema() == ((255, 255),) * 3 and im.getpixel((w1 // 2, h1 // 2))[3] == 255
    assert fl.clean(logo_file(size=(4000, 3000)))[1] <= 1280


@pytest.mark.parametrize("raw,why", [(b"<svg xmlns='http://www.w3.org/2000/svg'/>", "logo_invalid"), (b"", "logo_invalid"), (b"%PDF-1.7", "logo_invalid"),
                                     (logo_file()[:200], "logo_invalid"), (b"x" * (fl.MAX_UPLOAD + 1), "logo_too_large"),
                                     (logo_file(ink=(0, 0, 0, 0)), "logo_empty"), (logo_file(size=(9000, 20)), "logo_too_large"), (logo_file(size=(15, 100)), "logo_too_small")])
def test_a_wrong_logo_file_is_refused(raw, why):
    assert reason(fl.clean, raw) == why


def test_a_busy_background_is_never_removed_by_guessing():
    im = Image.linear_gradient("L").convert("RGB")
    out = io.BytesIO()
    im.save(out, "PNG")
    assert reason(fl.clean, out.getvalue(), remove_background=True) == "logo_background_not_plain"


def show(**over):
    return {"start_ms": 0, "end_ms": 2000, "position": "bottom-right", "width_percent": 20, "fade_in_ms": 0, "fade_out_ms": 0, "black_from_ms": None, "black_to_ms": None, **over}


def logo(*rows, **over):
    return {"image": "a" * 64, "width": 400, "height": 100, "light": 255, "appearances": list(rows) or [show()], **over}


@pytest.mark.parametrize("doc,why", [
    (logo(show(position="middle")), "logo_settings_invalid"), (logo(show(width_percent=81)), "logo_settings_invalid"), (logo(show(width_percent=20.0)), "logo_settings_invalid"),
    (logo(show(start_ms=True)), "logo_settings_invalid"), (logo(show(end_ms=4001)), "logo_settings_invalid"), (logo(show(extra=1)), "logo_settings_invalid"),
    (logo(show(end_ms=499)), "logo_time_invalid"), (logo(show(fade_in_ms=1500, fade_out_ms=501)), "logo_time_invalid"),
    (logo(show(), show(start_ms=1999, end_ms=3000)), "logo_times_overlap"), (logo(*[show(start_ms=300 * i, end_ms=300 * i + 300) for i in range(13)]), "logo_settings_invalid"), (logo(appearances=[]), "logo_settings_invalid"),
    (logo(show(black_from_ms=100)), "logo_settings_invalid"), (logo(show(black_from_ms=500, black_to_ms=2001)), "logo_time_invalid"), (logo(show(black_from_ms=500, black_to_ms=500)), "logo_time_invalid"),
    (logo(show(width_percent=60), width=100, height=100), "logo_too_tall"), (logo(image="../x"), "logo_settings_invalid"), ([], "logo_settings_invalid"),
    (logo(show(position="0:enable=1")), "logo_settings_invalid")])
def test_settings_outside_the_ranges_are_refused_whoever_filled_them_in(doc, why):
    got = reason(fl.checked, doc, 4)
    assert got == why or (why, got) == ("logo_settings_invalid", "logo_time_invalid")


# ------------------------------------------------------------------ the picture itself
FF = "/usr/bin/ffmpeg"


@pytest.fixture(scope="module")
def film(tmp_path_factory):
    """Four seconds: grey, with a cut to lighter grey at 2.5 s, and a tone."""
    root = tmp_path_factory.mktemp("film")
    out = root / "film.mp4"
    subprocess.run([FF, "-v", "error", "-f", "lavfi", "-i", "color=c=0x303030:s=1280x720:r=24:d=2.5", "-f", "lavfi", "-i", "color=c=0xe0e0e0:s=1280x720:r=24:d=1.5",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=4", "-filter_complex", "[0][1]concat=n=2:v=1:a=0,format=yuv420p[v]",
                    "-map", "[v]", "-map", "2:a", "-c:v", "libx264", "-crf", "10", "-c:a", "aac", "-ac", "1", "-t", "4", str(out)], check=True)
    return out


def work(tmp_path, film, **over):
    import shutil
    shutil.copy(film, tmp_path / "film.mp4")
    data, w, h, light = fl.clean(logo_file(ink="white"), white=True)
    (tmp_path / "logo.png").write_bytes(data)
    return tmp_path / "film.mp4", dict(width=w, height=h, light=light, **over)


def pixels(path, x, y):
    raw = subprocess.run([FF, "-v", "error", "-i", str(path), "-vf", f"crop=8:8:{x}:{y},scale=1:1,format=gray", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    assert len(raw) == 96
    return list(raw)


def test_the_two_treatments_of_december_29_on_exact_frames_with_the_sound_untouched(tmp_path, film):
    path, extra = work(tmp_path, film)
    doc = fl.checked(logo(show(end_ms=1500, width_percent=18, fade_out_ms=500),
                          show(start_ms=2000, end_ms=4000, position="center", width_percent=48, fade_in_ms=500, black_from_ms=3000, black_to_ms=3500), **extra), 4)
    out, size, digest = fm.make_film(path, doc, 4, root=tmp_path, max_bytes=10**8, deadline=time.monotonic() + 120)
    assert size == out.stat().st_size and digest == sha256(out.read_bytes()).hexdigest()
    w, h, x, y = fl.placed(doc, doc["appearances"][0])
    corner = pixels(out, x + w // 2 - 4, y + h // 2 - 4)
    assert all(v > 225 for v in corner[:24]) and all(a >= b - 3 for a, b in zip(corner[24:36], corner[25:36])) and all(abs(v - 0x30) < 6 for v in corner[36:60])
    middle, edge = pixels(out, 636, 356), pixels(out, 20, 20)
    assert all(abs(v - 0x30) < 6 for v in middle[:48]) and all(v > 225 for v in middle[60:])     # fully there from 2.5 s and it stays
    assert all(abs(v - 0xE0) < 6 for v in edge[60:72]) and all(v < 20 for v in edge[84:])         # the picture behind it is black from 3.5 s
    sound = lambda p: subprocess.run([FF, "-v", "error", "-i", str(p), "-map", "0:a", "-c", "copy", "-f", "adts", "-"], capture_output=True, check=True).stdout  # noqa: E731
    assert sound(out) == sound(film)


@pytest.mark.parametrize("position", fl.POSITIONS)
def test_every_position_is_where_the_form_says(tmp_path, film, position):
    path, extra = work(tmp_path, film)
    doc = fl.checked(logo(show(position=position), **extra), 4)
    out, *_ = fm.make_film(path, doc, 4, root=tmp_path, max_bytes=10**8, deadline=time.monotonic() + 120)
    w, h, x, y = fl.placed(doc, doc["appearances"][0])
    assert pixels(out, x + w // 2 - 4, y + h // 2 - 4)[10] > 225 and pixels(out, x + w // 2 - 4, y + h // 2 - 4)[48] < 60
    for px, py in ((max(0, x - 20), max(0, y - 20)), (min(1272, x + w + 12), min(712, y + h + 12))):
        assert abs(pixels(out, px, py)[10] - 0x30) < 6


def test_stills_show_the_right_moments_and_warn_of_a_cut_and_of_a_hidden_logo(tmp_path, film):
    path, extra = work(tmp_path, film)
    doc = fl.checked(logo(show(end_ms=1000, position="top-left"), show(start_ms=2000, end_ms=4000, position="center"), **extra), 4)
    paths, notes = fm.make_stills(path, doc, 4, root=tmp_path, deadline=time.monotonic() + 120)
    assert len(paths) == 6 and all(Image.open(p).size == (640, 360) for p in paths)
    assert [c["appearance"] for c in notes["cuts"]] == [2] and abs(notes["cuts"][0]["at_ms"] - 2500) < 45
    assert {n["appearance"] for n in notes["hard_to_see"]} == {2} and all(n["at_ms"] >= 2500 for n in notes["hard_to_see"])


def test_no_step_ends_with_an_empty_output_when_the_film_has_no_cut(tmp_path, film, monkeypatch):
    """FFmpeg 8 calls an output without one frame an error; 5.1 and 6.1 do not. So count the frames of each."""
    path, extra = work(tmp_path, film)
    still = tmp_path / "still.mp4"
    subprocess.run([FF, "-v", "error", "-f", "lavfi", "-i", "color=c=gray:s=1280x720:r=24:d=4", "-f", "lavfi", "-i", "sine=duration=4:sample_rate=48000", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "1", "-t", "4", str(still)], check=True)
    path.write_bytes(still.read_bytes())
    runs, real = [], fm._run
    monkeypatch.setattr(fm, "_run", lambda args, **kw: runs.append(args) or real(args, **kw))
    paths, notes = fm.make_stills(path, fl.checked(logo(**extra), 4), 4, root=tmp_path, deadline=time.monotonic() + 120)
    assert notes["cuts"] == [] and len(paths) == 3
    chain = runs[-1][runs[-1].index("-filter_complex") + 1]
    labels = re.findall(r"\[(c\d)\]", chain)
    assert labels == ["c0", "c1"]
    for label in labels:
        others = [x for x in labels if x != label]
        done = subprocess.run([FF, "-v", "error", "-y", "-i", str(path), "-filter_complex", chain, "-map", f"[{label}]", "-f", "framecrc", "-",
                               *[a for o in others for a in ("-map", f"[{o}]", "-f", "null", "-")]], cwd=tmp_path, capture_output=True, text=True, check=True)
        assert [x for x in done.stdout.splitlines() if x and x[0] != "#"], label


def test_a_film_that_is_not_what_its_plan_says_is_refused(tmp_path, film):
    path, extra = work(tmp_path, film)
    doc = logo(**extra)
    late = time.monotonic() + 120
    assert reason(fm.make_film, path, doc, 5, root=tmp_path, max_bytes=10**8, deadline=late) == "film_unexpected"
    path.write_bytes(b"not a film")
    assert reason(fm.make_film, path, doc, 4, root=tmp_path, max_bytes=10**8, deadline=late) == "film_unreadable"


# ------------------------------------------------------------------ the whole path: API, queue, job, file
import film_version_routes as fvr  # noqa: E402
import finishing_job_main as job  # noqa: E402
import intake_scope  # noqa: E402
from hosted_lv_fakes import MemContainer  # noqa: E402
from r53_synthetic import OTHER_H, OWNER_H, PROJECT  # noqa: E402
from test_r53_acceptance import make, pytestmark as needs_ffmpeg, until  # noqa: E402, F401

CONTAINERS = {"STUDIO_FILMS_CONTAINER": "https://synthetic.blob.core.windows.net/videos", "STUDIO_VERSIONS_CONTAINER": "https://synthetic.blob.core.windows.net/versions",
              "STUDIO_FINISHING_QUEUE": "https://synthetic.queue.core.windows.net/finishing", "STUDIO_VERSIONS_TABLE_ACCOUNT": "synthetic", "STUDIO_VERSIONS_TABLE": "FilmVersions"}


class Queue:
    """At least once, with a hidden time, like Azure's."""

    def __init__(self, clock):
        self.clock, self.rows, self.down = clock, [], False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def send_message(self, content, *, time_to_live):
        assert time_to_live == -1
        if self.down:
            raise ServiceRequestError("synthetic")
        self.rows.append({"content": content, "at": self.clock(), "n": 0})

    def receive_messages(self, *, messages_per_page, max_messages, visibility_timeout):
        from types import SimpleNamespace
        assert messages_per_page == max_messages <= 32
        got = [r for r in self.rows if r["at"] <= self.clock()][:max_messages]
        for r in got:
            r["n"] += 1
            r["at"] = self.clock() + timedelta(seconds=visibility_timeout)
        return [SimpleNamespace(content=r["content"], dequeue_count=r["n"], row=r) for r in got]

    def update_message(self, m, *, visibility_timeout):
        m.row["at"] = self.clock() + timedelta(seconds=visibility_timeout)

    def delete_message(self, m):
        self.rows.remove(m.row)


class Outputs(MemContainer):
    def list_blobs(self, *, name_starts_with):
        return [{"name": k, "size": v["path"].stat().st_size} for k, v in self.objects.items() if k.startswith(name_starts_with)]


class Studio54:
    """The real API routes and the real job over the synthetic Studio's finished film."""

    def __init__(self, s, monkeypatch, tmp_path, *, film=True):
        self.s, self.table, self.queue = s, Table(), Queue(s.clock)
        self.table.clock = s.clock
        self.outputs = Outputs(CONTAINERS["STUDIO_VERSIONS_CONTAINER"], tmp_path / "versions")
        self.env = {**ENV, **CONTAINERS, "STUDIO_FINISHING_PROJECT": PROJECT, "STUDIO_FINISHING_PRICES_READ": s.clock().date().isoformat()}
        for k, v in self.env.items():
            monkeypatch.setenv(k, v)
        import os
        monkeypatch.setenv("STUDIO_INTAKE_SCOPES", ",".join(x for x in (os.environ.get("STUDIO_INTAKE_SCOPES"), intake_scope.VERSION_SCOPE) if x))
        monkeypatch.setattr(fvr, "_versions_table", lambda: self.table)
        monkeypatch.setattr(fvr, "_versions_container", lambda: _Open(self.outputs))
        monkeypatch.setattr(fvr, "_queue", lambda: self.queue)
        real = fv.Store.__init__
        monkeypatch.setattr(fv.Store, "__init__", lambda me, table, *, clock=s.clock: real(me, table, clock=clock))
        if not film:                                                   # the demo: the owner makes the first one
            return
        s.collector()
        q = s.quote()
        assert s.build(q, s.preview(q).json()).status_code == 200
        assert until(s, q["quote_id"], ("ready",), 60)["phase"] == "ready"
        self.quote_id = q["quote_id"]

    def url(self, tail):
        return f"/projects/{PROJECT}/{tail}"

    def upload(self, raw=None, headers=OWNER_H):
        return self.s.api.post(self.url("film-logos"), content=raw or logo_file(ink="white"), headers={**headers, "Content-Type": "image/png"})

    def ask(self, image, kind="film", **over):
        return {"kind": kind, "quote_id": self.quote_id, "logo": {"image": image, "appearances": [show(fade_out_ms=500)]}, "voice": None, "words": None, **over}

    def preview(self, doc, headers=OWNER_H):
        return self.s.api.post(self.url("film-versions/preview"), json=doc, headers=headers)

    def approve(self, doc, seen, n=1, headers=OWNER_H, **over):
        return self.s.api.post(self.url("film-versions"), headers=headers, json={
            **doc, "version_id": vid(n), "settings_digest": seen["settings_digest"], "maximum_micro": seen["maximum_micro"], "approve_before": seen.get("approve_before", "2099-01-01T00:00:00+00:00"), **over})

    def checked(self, name, answer, sent=None):
        """Every real answer must also pass the gateway's own field-by-field check."""
        from studio_durable_gateway import versions as gwv
        if sent is not None:
            assert name == gwv.LOGO or gwv.payload_ok(name, sent)
            return gwv.receipt(name, answer.json(), sent)
        return gwv.read(name, answer.json())

    def made(self, n=1, **kw):
        doc = self.ask(self.upload().json()["image"], **kw)
        got = self.approve(doc, self.preview(doc).json(), n)
        assert got.status_code == 202, got.text
        return got.json()

    def run(self, **containers):
        out = io.StringIO()
        env = {**self.env, "AZURE_CLIENT_ID": str(uuid.UUID(int=1)), "STUDIO_REFERENCE_CONTAINER": "https://synthetic.blob.core.windows.net/references"}
        code = job.main(env=env, out=out, deps=(self.queue, fv.Store(self.table), {"films": self.s.container, "uploads": self.s.images, "outputs": self.outputs, **containers}))
        self.lines = [json.loads(x) for x in out.getvalue().splitlines()]
        return code, self.lines[0]

    def get(self, tail, headers=OWNER_H, **kw):
        return self.s.api.get(self.url(tail), headers={**headers, **kw})


class _Open:
    def __init__(self, container):
        self.container = container

    def __enter__(self):
        return self.container

    def __exit__(self, *_):
        pass


@pytest.fixture
def studio(make, monkeypatch, tmp_path):  # noqa: F811
    return Studio54(make(), monkeypatch, tmp_path)


def test_a_logo_becomes_a_new_version_beside_an_unchanged_film_and_nothing_goes_to_fal(studio, capfd):
    st, s = studio, studio.s
    posts, money = s.fal.posts, s.money()
    before = {k: (v["etag"], v["path"].read_bytes()) for k, v in s.container.objects.items()}
    kept = st.upload()
    assert kept.status_code == 201, kept.text
    assert set(kept.json()) == {"image", "width", "height", "light"}
    white = s.api.post(st.url(f"film-logos/{kept.json()['image']}/treated"), json={"remove_background": False, "white": True}, headers=OWNER_H)
    assert white.status_code == 201 and white.json()["light"] == 255
    doc = st.ask(white.json()["image"])
    seen = st.preview(doc)
    assert seen.status_code == 200 and seen.json()["maximum_micro"] == 500_000 and not [k for k in st.table.rows if k[1].startswith("version:")] and not st.queue.rows        # a look writes nothing
    st.checked("lv-logo", kept, {})
    st.checked("lv-logo-treated", white, {"remove_background": False, "white": True})
    st.checked("lv-version-preview", seen, doc)
    got = st.approve(doc, seen.json())
    st.checked("lv-version", got, {**doc, "version_id": vid(1), "settings_digest": seen.json()["settings_digest"], "maximum_micro": 500_000, "approve_before": seen.json()["approve_before"]})
    assert got.status_code == 202 and got.json()["state"] == "approved" and [r["content"] for r in st.queue.rows] == [vid(1)]
    assert st.approve(doc, seen.json()).json() == got.json() and len(st.queue.rows) == 1                                          # sent twice, made once
    code, report = st.run()
    assert (code, report["state"], report["version"]) == (0, "ready", vid(1)) and st.queue.rows == []
    v = st.get(f"film-versions/{vid(1)}").json()
    assert v["state"] == "ready" and [f["name"] for f in v["files"]] == ["version.mp4"] and "etag" not in json.dumps(v) and "film-versions/" not in json.dumps(v)
    body = st.get(f"film-versions/{vid(1)}/file")
    assert body.status_code == 200 and sha256(body.content).hexdigest() == v["files"][0]["sha256"] and body.headers["content-type"] == "video/mp4"
    part = st.get(f"film-versions/{vid(1)}/file", Range="bytes=0-9")
    assert part.status_code == 206 and part.content == body.content[:10]
    assert (s.fal.posts, s.money()) == (posts, money) and {k: (v["etag"], v["path"].read_bytes()) for k, v in s.container.objects.items()} == before
    st.checked("lv-version-list", st.get("film-versions"))
    st.checked("lv-version-read", st.get(f"film-versions/{vid(1)}"))
    listed = st.get("film-versions").json()
    assert [x["version_id"] for x in listed["versions"]] == [vid(1)] and listed["money"]["reserved_micro"] == 0 and listed["money"]["spent_micro"] == 100_000
    assert listed["money"]["stored_bytes"] == len(body.content) + sum(len(v["path"].read_bytes()) for k, v in s.images.objects.items() if k.startswith("logos/"))
    logs = capfd.readouterr()
    assert white.json()["image"] not in logs.out + logs.err and "appearances" not in logs.out + logs.err


def test_stills_come_first_and_name_what_to_look_at(studio):
    st = studio
    st.made(kind="stills")
    assert st.run()[1]["state"] == "ready"
    v = st.get(f"film-versions/{vid(1)}").json()
    assert [f["name"] for f in v["files"]] == ["still-1.jpg", "still-2.jpg", "still-3.jpg"] and set(v["notes"]) == {"cuts", "hard_to_see"}
    import base64
    got = st.get(f"film-versions/{vid(1)}/stills")
    st.checked("lv-version-stills", got)
    st.checked("lv-version-read", st.get(f"film-versions/{vid(1)}"))
    pictures = [base64.b64decode(p["jpeg"]) for p in got.json()["stills"]]
    assert got.status_code == 200 and [Image.open(io.BytesIO(p)).size for p in pictures] == [(640, 360)] * 3 and len(got.content) < 1024 * 1024
    assert st.get(f"film-versions/{vid(1)}/file").status_code == 404


def test_another_person_is_refused_everywhere_and_learns_nothing(studio):
    st, s = studio, studio.s
    st.made()
    st.run()
    doc = st.ask("a" * 64)
    answers = [st.upload(headers=OTHER_H), st.preview(doc, headers=OTHER_H), st.approve(doc, {"settings_digest": "a" * 64, "maximum_micro": 1}, 2, headers=OTHER_H),
               s.api.post(st.url(f"film-logos/{'a' * 64}/treated"), json={"remove_background": True, "white": True}, headers=OTHER_H)]
    answers += [st.get(t, headers=OTHER_H) for t in ("film-versions", f"film-versions/{vid(1)}", f"film-versions/{vid(1)}/file", f"film-versions/{vid(1)}/stills")]
    assert {a.status_code for a in answers} == {403} and {s.api.get(st.url("film-versions")).status_code} == {401}


def test_a_changed_setting_price_or_film_needs_a_new_look(studio):
    st = studio
    image = st.upload().json()["image"]
    doc = st.ask(image)
    seen = st.preview(doc).json()
    other = {**doc, "logo": {"image": image, "appearances": [show(fade_out_ms=501)]}}
    for changed, over in ((other, {}), (doc, {"maximum_micro": 499_999}), (doc, {"maximum_micro": 500_000.0}), (doc, {"settings_digest": "b" * 64}), ({**doc, "kind": "stills"}, {})):
        assert st.approve(changed, seen, **over).status_code == 409, over
    for bad in ({**doc, "extra": 1}, {**doc, "kind": "voice"}, {**doc, "quote_id": "x"}, {**doc, "logo": {**doc["logo"], "width": 5}}, st.ask("f" * 64), st.ask("../../x")):
        assert st.preview(bad).status_code in (404, 422), bad
    assert not [k for k in st.table.rows if k[1].startswith("version:")] and not st.queue.rows


def test_without_a_message_there_is_no_approval_and_no_money_is_held(studio):
    st = studio
    doc = st.ask(st.upload().json()["image"])
    seen = st.preview(doc).json()
    st.queue.down = True
    assert st.approve(doc, seen).status_code == 503
    assert fv.Store(st.table).get(vid(1))["state"] == "intent" and budget(fv.Store(st.table), PROJECT)["reserved"] == 0
    st.queue.down = False
    assert st.approve(doc, seen).json()["state"] == "approved"                   # the same request again finishes it
    assert st.run()[1]["state"] == "ready"


@pytest.mark.parametrize("step", ["film read", "upload", "read back", "final write", "delete"])
def test_a_crash_at_any_step_leaves_no_false_result_and_the_next_run_finishes_once(studio, monkeypatch, step):
    st = studio
    st.made()
    armed = {"on": True}

    def once(real):
        def call(*a, **k):
            if armed.pop("on", None):
                raise ServiceRequestError("synthetic: the run died here")
            return real(*a, **k)
        return call
    if step == "film read":
        monkeypatch.setattr(job, "_film", once(job._film))
    elif step == "upload":
        monkeypatch.setattr(job, "_keep", once(job._keep))
    elif step == "read back":
        monkeypatch.setattr(job, "_read_back", once(job._read_back))
    elif step == "final write":
        monkeypatch.setattr(fv.Store, "_end", once(fv.Store._end))
    else:
        monkeypatch.setattr(st.queue, "delete_message", once(st.queue.delete_message))
    code, _ = st.run()
    v = st.get(f"film-versions/{vid(1)}").json()
    assert v["state"] == ("ready" if step == "delete" else "approved") and len(st.queue.rows) == 1 and (v["files"] != []) == (step == "delete")
    st.s.clock.t += timedelta(minutes=20)
    code, report = st.run()
    done = st.get(f"film-versions/{vid(1)}").json()
    assert (code, report["state"], st.queue.rows, done["state"]) == (0, "ready" if step != "delete" else "final", [], "ready")
    b = budget(fv.Store(st.table), PROJECT)
    assert b["reserved"] == 0 and b["spent"] == (100_000 if step == "delete" else 200_000)
    kept = sum(f["size"] for f in st.outputs.list_blobs(name_starts_with="film-versions/")) + sum(
        json.loads(r["doc"])["size"] for k, r in st.table.rows.items() if k[1].startswith("upload:"))
    unsure = step != "delete"                                                    # what a lost run may still write stays counted
    assert b["stored"] == kept + unsure * fv.MAX_OUTPUT["film"]


def test_a_repeated_and_a_reordered_message_make_nothing_twice(studio):
    st = studio
    st.made(1)
    st.queue.rows.append(dict(st.queue.rows[0]))
    st.queue.rows.insert(0, {"content": vid(77), "at": st.s.clock(), "n": 0})                    # no such version
    st.queue.rows.append({"content": "not an id", "at": st.s.clock(), "n": 0})
    code, _ = st.run()                                                                           # one start works through all of them
    assert [(r["kind"], r.get("state")) for r in st.lines] == [("unknown", "final"), ("film", "ready"), ("film", "final"), ("invalid", None)] and code == 2
    assert st.lines[3]["refused"] == "message_invalid" and st.run()[1]["idle"]
    assert st.queue.rows == [] and len(st.outputs.objects) == 1


def test_a_changed_film_or_logo_fails_with_its_reason_and_gives_the_money_back(studio):
    st = studio
    st.made(1)
    assert st.run()[1]["state"] == "ready"
    st.made(2, logo={"image": st.upload(logo_file(ink="red")).json()["image"], "appearances": [show()]})
    red = [k for k in st.s.images.objects if k.startswith("logos/")][-1]
    st.s.images.objects[red]["path"].write_bytes(b"other bytes")
    film_key = next(k for k in st.s.container.objects if k.endswith("final.mp4"))
    assert st.run()[1] | {"at": 0, "seconds": 0} == {"at": 0, "seconds": 0, "kind": "film", "job": "finishing", "version": vid(2), "state": "failed", "run": 1, "reason": "logo_changed"}
    st.made(3)
    st.s.container.objects[film_key]["etag"] = '"changed"'
    assert st.run()[1]["reason"] == "film_changed"
    assert budget(fv.Store(st.table), PROJECT)["reserved"] == 0
    assert st.get(f"film-versions/{vid(1)}/file").status_code == 200            # what was made stays


def test_five_runs_that_cannot_reach_storage_end_with_the_reason(studio, monkeypatch):
    st = studio
    st.made()

    def down(*_a, **_k):
        raise job.TryAgain("storage_unavailable")
    monkeypatch.setattr(job, "_film", down)
    states = []
    for _ in range(6):
        states.append(st.run()[1]["state"])
        st.s.clock.t += timedelta(minutes=20)
    assert states == ["approved"] * 5 + ["failed"] and st.queue.rows == []
    v = st.get(f"film-versions/{vid(1)}").json()
    st.checked("lv-version-list", st.get("film-versions"))
    assert (v["state"], v["reason"]) == ("failed", "storage_unavailable") and budget(fv.Store(st.table), PROJECT)["spent"] <= 500_000


def test_a_run_that_outlived_its_lease_stores_and_publishes_nothing(studio, monkeypatch):
    """H4: the old run comes back after another one finished, right before it would store its file."""
    st = studio
    st.made()
    real, held = fm.make_film, []

    def slow(*a, **k):
        out = real(*a, **k)
        if not held:
            held.append(1)
            st.s.clock.t += fv.LEASE + timedelta(seconds=1)
            assert st.run()[1]["state"] == "ready"                               # the next delivery does all of it meanwhile
        return out
    monkeypatch.setattr(fm, "make_film", slow)
    code, report = st.run()
    assert report["reason"] == "lease_lost" and len(st.outputs.objects) == 1
    v = st.get(f"film-versions/{vid(1)}").json()
    assert v["state"] == "ready" and v["files"][0]["sha256"] == st.outputs.sha(next(iter(st.outputs.objects)))


@pytest.mark.parametrize("where,value", [("project", str(uuid.UUID(int=0x77))), ("id", vid(9)), ("kind", "stills"), ("owner", str(uuid.UUID(int=0x78)))])
def test_the_job_leaves_a_changed_version_alone(studio, where, value):
    """H5, through the message: no run, no file, no close, and the message stays for a person to look at."""
    st = studio
    st.made()
    key = (fv.PARTITION, "version:" + vid(1))
    st.table.rows[key]["doc"] = json.dumps({**json.loads(st.table.rows[key]["doc"]), where: value})
    before = {k: v["doc"] for k, v in st.table.rows.items()}
    code, report = st.run()
    assert (code, report["state"], report["reason"]) == (2, "held", "approval_not_proven") and len(st.queue.rows) == 1
    assert {k: v["doc"] for k, v in st.table.rows.items()} == before and not st.outputs.objects


@pytest.mark.parametrize("kind", ["film", "stills"])
def test_a_finished_version_moved_to_another_owner_shows_that_owner_nothing(studio, monkeypatch, kind):
    """H5, second review: through the real signed-in routes, for a second person who owns a project of their own."""
    st = studio
    st.made(kind=kind)
    assert st.run()[1]["state"] == "ready"
    theirs, them = str(uuid.UUID(int=0x99)), str(uuid.UUID(int=0x98))
    monkeypatch.setattr(fvr, "_owner_of", lambda project, authorization: {PROJECT: json.loads(real)["owner"], theirs: them}[project])
    key = (fv.PARTITION, "version:" + vid(1))
    real = st.table.rows[key]["doc"]
    api = st.s.api
    get = lambda project, tail: api.get(f"/projects/{project}/{tail}", headers=OWNER_H)                 # noqa: E731
    tails = (f"film-versions/{vid(1)}", f"film-versions/{vid(1)}/file", f"film-versions/{vid(1)}/stills")
    assert get(PROJECT, tails[0]).status_code == 200
    reads = len(st.outputs.reads)
    for change in ({"project": theirs, "owner": them}, {"owner": them}, {"project": theirs, "owner": them, "digest": "f" * 64}):
        st.table.rows[key].update(doc=json.dumps({**json.loads(real), **change}), project=change.get("project", PROJECT))
        for project in (theirs, PROJECT):
            monkeypatch.setenv("STUDIO_FINISHING_PROJECT", project)                                  # 5.4.2: even if theirs were the one project
            assert {get(project, t).status_code for t in tails} == {404}
            assert get(project, "film-versions").json().get("versions", []) == []                       # theirs is not the installation's project: refused
    monkeypatch.setenv("STUDIO_FINISHING_PROJECT", PROJECT)
    st.table.rows[key].update(doc=real, project=PROJECT)
    moved = json.loads(real)
    moved["receipt"]["files"][0]["key"] = "film-versions/" + theirs + "/x/version.mp4"
    st.table.rows[key]["doc"] = json.dumps(moved)
    assert {get(PROJECT, t).status_code for t in tails} == {404} and len(st.outputs.reads) == reads
    st.table.rows[key]["doc"] = real
    assert get(PROJECT, tails[0]).json()["state"] == "ready"


def test_a_draft_changed_between_the_request_and_its_approval_reaches_no_job(studio, monkeypatch):
    """H5, third review, through the approval route and the message."""
    st = studio
    doc = st.ask(st.upload().json()["image"])
    seen = st.preview(doc).json()
    real = st.queue.send_message

    def send(content, **kw):                                                     # the row changes right before the approval
        real(content, **kw)
        key = (fv.PARTITION, "version:" + vid(1))
        row = json.loads(st.table.rows[key]["doc"])
        row["settings"]["logo"]["appearances"][0]["position"] = "center"
        row["digest"] = fv.settings_digest(row["kind"], row["base"], row["settings"])
        st.table.rows[key]["doc"] = json.dumps(row)
    st.queue.send_message = send
    before = budget(fv.Store(st.table), PROJECT)
    assert st.approve(doc, seen).status_code == 409
    code, report = st.run()
    assert (code, report["state"]) == (2, "held") and budget(fv.Store(st.table), PROJECT) == before and not st.outputs.objects
    assert not [k for k in st.table.rows if k[1].startswith(("run:", "approval:"))]


def test_no_picture_is_kept_without_the_storage_limits_settings(studio, monkeypatch):
    """H1: missing or malformed settings turn pictures off; nothing is written."""
    st = studio
    kept = len(st.s.images.objects)
    for name in set(ENV) - {"STUDIO_FINISHING_PROJECT"}:                                              # pictures need the limits, not the one project
        for bad in (None, "x"):
            with monkeypatch.context() as m:
                m.delenv(name) if bad is None else m.setenv(name, bad)
                got = st.s.image(logo_file())
                assert got.status_code == 422 and "reference_images_off" in got.text, name
    from film_versions import open_table
    for name in ("STUDIO_VERSIONS_TABLE", "STUDIO_VERSIONS_TABLE_ACCOUNT"):
        for bad in (None, "", "x/y"):
            with monkeypatch.context() as m:
                m.setattr(fvr, "_versions_table", lambda: open_table(__import__("os").environ, None))
                m.delenv(name) if bad is None else m.setenv(name, bad)
                assert st.s.image(logo_file()).status_code == 422, (name, bad)
    assert len(st.s.images.objects) == kept


def test_a_reference_picture_is_in_the_same_storage_limit(studio, monkeypatch):
    st = studio
    before = budget(fv.Store(st.table), PROJECT)["stored"]
    got = st.s.image(logo_file())
    assert got.status_code == 201 and budget(fv.Store(st.table), PROJECT)["stored"] == before + got.json()["size_bytes"]
    monkeypatch.setenv("STUDIO_FINISHING_STORAGE_BYTES", str(before + got.json()["size_bytes"]))
    kept = len(st.s.images.objects)
    for refused in (st.s.image(logo_file(ink="green")), st.upload(logo_file(ink="green"))):
        assert refused.status_code == 422 and "storage_full" in refused.text and len(st.s.images.objects) == kept


def test_it_is_off_until_every_setting_is_there_and_paused_with_the_intake(studio, monkeypatch):
    st = studio
    for name in (*ENV, "STUDIO_FINISHING_QUEUE", "STUDIO_VERSIONS_CONTAINER"):
        with monkeypatch.context() as m:
            m.delenv(name)
            assert st.get("film-versions").status_code == 404 and st.upload().status_code == 404, name
    with monkeypatch.context() as m:
        m.setenv("STUDIO_INTAKE_PAUSED", "true")
        m.setenv("STUDIO_INTAKE_SCOPES", "long-video-quotes")
        assert st.upload().status_code == 503 and st.get("film-versions").status_code == 200
        m.setenv("STUDIO_INTAKE_SCOPES", intake_scope.VERSION_SCOPE)
        assert st.upload().status_code == 201
        m.setenv("STUDIO_INTAKE_PAUSED", "all")
        assert st.upload().status_code == 503


def test_the_job_refuses_a_fal_key_a_ledger_address_and_shared_containers():
    env = {**ENV, **CONTAINERS, "AZURE_CLIENT_ID": str(uuid.UUID(int=1)), "STUDIO_REFERENCE_CONTAINER": "https://synthetic.blob.core.windows.net/references"}
    assert job.validate_settings(env)
    for over in ({k: "x"} for k in job.FORBIDDEN):
        with pytest.raises(ValueError, match="not allowed"):
            job.validate_settings({**env, **over})
    for over in ({k: ""} for k in job.SETTINGS):
        with pytest.raises(ValueError, match="missing"):
            job.validate_settings({**env, **over})
    for over in ({"STUDIO_VERSIONS_CONTAINER": env["STUDIO_FILMS_CONTAINER"]}, {"STUDIO_FINISHING_QUEUE": "https://evil.example/q"}):
        with pytest.raises(ValueError):
            job.validate_settings({**env, **over})


def test_every_reason_the_code_can_give_is_known_to_the_gateway():
    from pathlib import Path

    from studio_durable_gateway import versions as gwv
    root = Path(fv.__file__).parent
    text = "".join((root / n).read_text() for n in ("film_logo.py", "film_versions.py", "finishing_media.py", "finishing_job_main.py"))
    said = set(re.findall(r'(?:LogoRefused|MediaRefused|TryAgain|VersionRefused)\("([a-z_]+)"\)', text)) | set(re.findall(r'_need\(.*, "([a-z_]+)"\)', text))
    internal = {"unavailable", "approval_not_proven", "version_missing", "version_invalid", "versions_off"}                # a 404 or 503, never a reason
    assert said - internal <= gwv._ENDED, said - internal - gwv._ENDED
