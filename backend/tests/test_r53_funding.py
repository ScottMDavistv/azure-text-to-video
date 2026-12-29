"""Release 5.3.1: the money at Fal is what Fal says it is (P1; Scott, 2026-12-29). Ledger level, offline, synthetic.

Production refused a $2 Build with $11, and then $36, on the Fal team, because the baseline less every finished shot at
list price was a second, historical limit. Now a hold may use Fal's current balance less open holds, unmatched and
recent charges, and the $2 reserve. Every shape here is $1.50 at list and $0.75 billed."""
import json
import uuid
from datetime import timedelta

import pytest

import test_r184_capacity_ledger as base
from fal_capacity_ledger import BALANCE_LAG, LedgerConflict, LedgerRefused
from ledger_client import CONTRACT, wire_schema
from test_r184_protocol_v3 import ENDPOINT, H, V3World

USD, SHAPE = base.USD, base.SHAPE
OWNER_OID = base.OWNER


def refused(code, fn, *a, **kw):
    with pytest.raises(LedgerRefused) as e:
        fn(*a, **kw)
    assert str(e.value) == code, str(e.value)


class Money(V3World):
    """Fal bills half of the list price, and every collector run is complete: balance, bills, lists, tick."""

    def __init__(self, balance_usd=20):
        super().__init__(balance_usd=balance_usd)
        self.requests, self.billed, self.nano, self.hidden = [], [], balance_usd * USD, 0   # hidden: billed, not in the balance yet

    def current_balance(self):
        return self.nano / USD if hasattr(self, "nano") else self.balance

    def recon_for_current(self):
        out = self.recon(getattr(self, "requests", ()), getattr(self, "billed", ()))
        self.end_tick()
        return out

    def run(self, *, minutes=1, balance=None, recon=True, tick=True, status="read", requests=None, billed=None, **obs):
        """One whole collector run, a minute after the last."""
        for _ in range(minutes):
            self.clock.step(seconds=60)
            self.ledger.collector_claim(self.collector, expected=self.claim)
            row = self.obs_row(str(self.nano + min(self.hidden, 750_000_000 * len(self.billed)) if balance is None else balance), self.prices())
            self.publish({**row, **obs})
            if recon:
                self.recon(self.requests if requests is None else requests, self.billed if billed is None else billed,
                           status=status)
            if tick:
                self.end_tick()

    def prices(self):
        return json.dumps({SHAPE: {"unit": "second", "unitPrice": "0.10", "specDigest": base.SPEC_DIGEST,
                                   "estimateNano": int(1.5 * USD)}})

    def film(self, aid, n):
        """Build ``n`` shots of $1.50 list price, each billed $0.75, and close the plan as the jobs do."""
        self.build(aid, n)
        lane = self.worker()
        for i in range(n):
            self.shot(lane, f"item:{aid}:{i:03d}")
        self.ledger.release_lane(lane, lane="long-video")
        self.run()
        assert self.ledger.release_fence(self.settle) == {"released": True}

    def shot(self, lane, item, *, cost=750_000_000, code=200):
        rid = str(uuid.uuid4())
        i, res = self.send(lane, item)
        assert res["state"] == "sending", res
        self.result(lane, i["attempt"], rid)
        self.requests.append(rid)
        ev = self.terminal(rid, code=code)
        self.ledger.record_provider_terminal(self.settle, attempt_key=i["attempt"], request_id=rid,
                                             status="COMPLETED" if code < 300 else "FAILED", evidence_key=ev)
        if cost:
            self.bill(rid, 0, cost=cost)
            self.billed.append(rid)
            self.nano -= cost
            base.release(self, rid)
        self.ledger.finalize_item(self.settle, item_key=item)
        if code < 300:
            self.archive(item)
        return rid

    # Studio's own order: read the maximum, register the quote with what it showed, sign, open, approve
    def show(self, aid, n, expires=None):
        shots = self.shots(n, prefix=aid)
        q = dict(approval_id=aid, lane="long-video", project="p1", cutoff=self.cutoff(), shots=shots, quote_digest=H("q" + aid),
                 endpoint=ENDPOINT, quote_expires_at=expires or self.quote_expiry())
        got = self.ledger.approve_preview(self.api, **q)
        assert wire_schema.read_ok("approve_preview", got)
        reg = dict(approval_id=aid, project="p1", owner_ref=H("o"), quote_digest=q["quote_digest"],
                   quote_expires_at=q["quote_expires_at"])
        self.ledger.prepare_build(self.api, **reg, max_charge_nano=got["values"]["maxChargeNano"])
        return q, reg, got

    def press(self, shown, op=None):
        q, reg, got = shown
        self.ledger.open_build(self.api, **reg)
        tok = self.token("approve", got["objects"], got["values"])
        assert tok.confirm == got["confirm"]
        return self.ledger.approve(self.api, tok, operation_id=op or self.op(), **q)

    def build(self, aid, n):
        return self.press(self.show(aid, n))

    def undo(self, aid, n):
        """Cancel a Build that sent nothing and give its hold back."""
        self.ledger.cancel(self.api, approval_id=aid)
        for i in range(n):
            self.ledger.sweep(self.settle, item_key=f"item:{aid}:{i:03d}")
        self.run()
        assert self.ledger.release_fence(self.settle) == {"released": True}

    def capacity(self):
        return self.ledger._capacity(self.ledger._state(self.acct())[0])

    def rows(self, prefix):
        return {k[1]: dict(v) for k, v in self.table.rows.items() if k[1].startswith(prefix)}


@pytest.fixture
def spent():
    """The production state before the deposit, in $1.50 shots: $20 baseline, 11 shots posted at $16.50 list and
    billed $8.25, an hour ago. Fal shows $11.75."""
    w = Money()
    w.film("f1", 8)
    w.film("f2", 3)
    w.run(minutes=60)
    assert (w.nano, w.acct()["postedNano"], w.acct()["baselineNano"]) == (11_750_000_000, "16500000000", str(20 * USD))
    return w


def deposit(w, usd=25, minutes=2):
    w.nano += int(usd * USD)
    w.run(minutes=minutes)


# ------------------------------------------------------------------ the incident
def test_the_incident_the_build_fits_before_and_after_the_deposit_with_nothing_to_confirm(spent):
    w = spent
    assert w.capacity() == 9_750_000_000                                # v5.3 said $1.50: baseline - posted - reserve
    kept = {k: w.acct()[k] for k in ("baselineNano", "postedNano", "stopVersion")}
    deposit(w)
    assert w.capacity() == 34_750_000_000
    w.build("r1", 2)
    assert w.capacity() == 31_750_000_000
    assert {k: w.acct()[k] for k in kept} == kept                       # history is kept, and limits nothing


def test_the_exact_production_amounts():
    """Inferred, not read from the live ledger: $20 baseline, $17.50 posted, $9.00 charged, $11.00 and then $36.00."""
    w = V3World()
    acct = w.acct()
    def state(balance):
        return {**acct, "postedNano": "17500000000", "providerLowNano": str(11 * USD),
                "balanceHistory": json.dumps([[f"2026-12-28T00:0{m}:00+00:00", str(balance), int(acct["collectorEpoch"])] for m in (0, 1)])}
    assert (w.ledger._capacity(state(11 * USD)), w.ledger._capacity(state(36 * USD))) == (9 * USD, 34 * USD)


def test_the_quoted_maximum_is_the_boundary(spent):
    w = spent
    assert w.capacity() == 9_750_000_000
    refused("insufficient_capacity", w.build, "r1", 7)                  # $10.50
    w.ledger.decline_build(w.api, approval_id="r1")
    w.build("r2", 6)                                                    # $9.00
    assert w.capacity() == 750_000_000


# ------------------------------------------------------------------ readings: rises, drops, blips, staleness
def test_a_rise_counts_once_it_is_read_twice_and_a_drop_at_once(spent):
    w = spent
    deposit(w, minutes=1)
    assert w.capacity() == 9_750_000_000
    w.run()
    assert w.capacity() == 34_750_000_000
    w.nano -= 25 * USD                                                  # the credit is reversed
    w.run()
    assert w.capacity() == 9_750_000_000


def test_one_wrong_high_reading_is_never_used(spent):
    w = spent
    w.run(balance=500 * USD)
    assert w.capacity() == 9_750_000_000
    w.run()
    assert w.capacity() == 9_750_000_000


def new_epoch_reads(w, usd):
    """The collector restarts; the first reading of its new epoch says ``usd``."""
    w.new_epoch()
    w.run(balance=int(usd * USD))


def test_the_first_reading_of_a_new_epoch_raises_nothing_for_a_build(spent):     # review round 4, H2
    w = spent
    new_epoch_reads(w, 50)                                              # wrong: $11.75 is there
    assert w.ledger._ready(w.ledger._state(w.acct())[0]) is True        # fresh, with prices
    assert w.capacity() == 9_750_000_000
    refused("insufficient_capacity", w.build, "r1", 7)
    w.ledger.decline_build(w.api, approval_id="r1")
    w.run()                                                             # the second reading is the true one
    assert w.capacity() == 9_750_000_000
    refused("insufficient_capacity", w.build, "r2", 7)
    assert w.acct()["exposureNano"] == "0"


def test_the_first_reading_of_a_new_epoch_raises_nothing_for_a_send(spent):
    w = spent
    w.build("r1", 6)                                                    # $9.00 held of $9.75
    lane = w.worker()
    w.nano -= 5 * USD
    w.run()
    refused("insufficient_capacity", w.ledger.create_intent, lane, item_key="item:r1:000")
    new_epoch_reads(w, 50)
    refused("insufficient_capacity", w.ledger.create_intent, lane, item_key="item:r1:000")
    w.run()
    refused("insufficient_capacity", w.ledger.create_intent, lane, item_key="item:r1:000")
    deposit(w, 10)                                                      # really there, and read twice
    w.shot(lane, "item:r1:000")


def test_a_new_epoch_counts_a_true_deposit_after_its_second_reading_and_a_drop_at_once(spent):
    w = spent
    deposit(w)
    new_epoch_reads(w, 36.75)
    assert w.capacity() == 9_750_000_000
    w.run()
    assert w.capacity() == 34_750_000_000
    new_epoch_reads(w, 4)
    assert w.capacity() == 2 * USD


def test_two_readings_far_apart_or_at_the_same_time_are_one(spent):
    w = spent
    deposit(w, minutes=0)
    w.run(minutes=1)
    w.publish(w.obs_row(str(w.nano), w.prices()))                       # the same moment again
    assert w.capacity() == 9_750_000_000
    w.publish(w.obs_row(str(5 * USD), w.prices()))                      # lower, then higher again, all in one moment
    w.publish(w.obs_row(str(w.nano), w.prices()))
    assert w.capacity() == 3 * USD
    w.clock.step(minutes=11)
    w.publish(w.obs_row(str(w.nano), w.prices()))
    assert w.capacity() == 3 * USD
    w.run()
    assert w.capacity() == 34_750_000_000


def test_a_newer_unfinished_run_counts_downwards_only(spent):
    w = spent
    deposit(w)
    shown = w.show("r1", 20)
    w.run(balance=5 * USD, recon=False, tick=False)                     # this run has not finished
    assert w.capacity() == 3 * USD
    refused("insufficient_capacity", w.press, shown)
    w.ledger.decline_build(w.api, approval_id="r1")
    w.run(balance=500 * USD, recon=False, tick=False)
    assert w.capacity() == 3 * USD


def test_a_newer_unfinished_run_that_shows_less_stops_a_send(spent):
    w = spent
    w.build("r1", 6)
    lane = w.worker()
    w.run(balance=5 * USD, recon=False, tick=False)
    refused("insufficient_capacity", w.ledger.create_intent, lane, item_key="item:r1:000")


def test_a_reading_that_contradicts_itself_stops_builds_and_sends(spent):
    w = spent
    w.build("r1", 1)
    lane = w.worker()
    w.publish(w.obs_row(str(999 * USD), w.prices(), gen=w.gen))         # the same reading with another balance
    a = w.acct()
    assert a["admissionStopped"] is True and a["dispatchStopped"] is True
    refused("stopped", w.ledger.create_intent, lane, item_key="item:r1:000")


FAULTS = {
    "a failed reading": dict(ok=False), "another team": dict(accountFp="fal-other"), "another environment": dict(env="dev"),
    "another currency": dict(currency="EUR"), "not a number": dict(balance="12.5"), "negative": dict(balance="-1"),
    "beyond any real balance": dict(balance=10 ** 20),
}


@pytest.mark.parametrize("fault", FAULTS)
def test_a_reading_that_is_not_this_accounts_valid_balance_is_ignored_and_then_blocks(spent, fault):
    w = spent
    before = w.capacity()
    w.run(**FAULTS[fault])
    assert w.capacity() == before
    w.run(minutes=10, **FAULTS[fault])                                  # nothing valid for more than ten minutes
    with pytest.raises(LedgerRefused):
        w.build("r1", 1)
    assert w.acct()["exposureNano"] == "0"


def test_an_old_reading_or_a_gap_or_a_new_collector_without_one_blocks_a_build(spent):
    w = spent
    shown = w.show("r1", 1)
    w.clock.step(minutes=11)
    with pytest.raises(LedgerRefused):
        w.press(shown)
    w.new_epoch()
    assert w.capacity() < 0                                             # no reading of its own: no money
    w.clock.step(seconds=60)
    w.publish(w.obs_row(str(w.nano), w.prices(), gen=w.gen + 2))        # a missing generation
    assert w.ledger._ready(w.ledger._state(w.acct())[0]) is False
    assert w.acct()["exposureNano"] == "0"


# ------------------------------------------------------------------ charges the balance may not show yet
def test_a_recent_charge_is_taken_off_until_the_balance_must_show_it(spent):
    w = spent
    w.hidden = 1_500_000_000                                            # Fal's balance misses both new bills
    w.film("r1", 2)
    assert w.capacity() == w.nano - 2 * USD                             # exactly the money really there
    w.run(minutes=6)
    assert w.capacity() == w.nano - 2 * USD
    w.hidden = 0
    w.run(minutes=2)
    assert w.capacity() == w.nano - 2 * USD - 1_500_000_000             # counted twice for a moment: stricter
    w.run(minutes=5)
    assert w.capacity() == w.nano - 2 * USD


def test_an_unmatched_charge_is_taken_off_once_and_for_as_long_as_it_is_unmatched(spent):
    w = spent
    w.bill("stranger-1", 0, cost=750_000_000)
    assert w.capacity() == 9_000_000_000
    w.run(minutes=30)
    assert w.capacity() == 9_000_000_000


def test_open_work_keeps_its_whole_maximum(spent):
    w = spent
    w.build("r1", 4)
    lane = w.worker()
    assert w.capacity() == 3_750_000_000
    w.shot(lane, "item:r1:000")
    w.run()
    assert int(w.acct()["exposureNano"]) == 4_500_000_000
    assert w.capacity() == w.nano - 4_500_000_000 - 750_000_000 - 2 * USD == 3_750_000_000


@pytest.mark.parametrize("seed", range(40))
def test_the_limit_never_passes_the_money_that_is_really_there(seed):
    """Random films, deposits, reversals, outside spending and charges missing from the balance for up to nine
    minutes. ``w.nano`` is the truth. After every collector run the limit is within it."""
    import random
    rnd, w, films = random.Random(seed), Money(40), 0
    for step in range(20):
        act = rnd.choice(["film", "film", "deposit", "reverse", "outside", "quiet", "restart"])
        if act == "restart":                                            # a new epoch, first told anything at all
            new_epoch_reads(w, rnd.choice([0, w.nano / USD, 500]))
            assert w.capacity() <= w.nano - 2 * USD, (step, act)
        if act == "film" and w.capacity() >= 3 * USD:
            films += 1
            n = rnd.choice([1, 2])
            w.hidden = rnd.choice([0, n]) * 750_000_000
            w.film(f"f{films}", n)
            assert w.capacity() <= w.nano - 2 * USD, (step, act)
            for _ in range(rnd.randint(0, 7)):
                w.run()
                assert w.capacity() <= w.nano - 2 * USD, (step, act)
            w.hidden = 0
        elif act == "deposit":
            w.nano += rnd.choice([1, 5, 25]) * USD
        elif act in ("reverse", "outside"):
            w.nano = max(w.nano - rnd.choice([1, 5, 25]) * USD, 0)
        for _ in range(rnd.randint(1, 12)):
            w.run()
            assert w.capacity() <= w.nano - 2 * USD, (step, act)


# ------------------------------------------------------------------ what this design cannot promise
def test_limit_a_charge_missing_for_longer_than_ten_minutes_is_counted_until_it_shows(spent):
    """Stated openly: Fal gives no promise, and Scott accepted this limit (2026-12-29). The excess is every such
    charge together, and it ends with the first true reading."""
    w = spent
    w.hidden = 750_000_000
    w.film("r1", 1)
    w.run(minutes=20)
    assert BALANCE_LAG == timedelta(minutes=10) and w.capacity() == w.nano - 2 * USD + 750_000_000
    w.hidden = 0
    w.run()
    assert w.capacity() == w.nano - 2 * USD


def test_limit_spending_outside_this_system_shows_with_the_next_reading_and_stops_the_next_shot(spent):
    w = spent
    w.build("r1", 6)
    lane = w.worker()
    w.nano -= 5 * USD                                                   # someone else spends on the same Fal team
    w.shot(lane, "item:r1:000")                                         # sent before the next reading
    w.run()
    assert w.capacity() < 0
    refused("insufficient_capacity", w.ledger.create_intent, lane, item_key="item:r1:001")
    deposit(w, 10)                                                      # it goes on by itself, with nothing sent twice
    w.shot(lane, "item:r1:001")
    assert len(w.requests) == len(set(w.requests)) == 13


def test_a_drop_between_the_intent_and_the_send_stops_that_send(spent):
    w = spent
    w.build("r1", 6)
    lane = w.worker()
    real = w.ledger.create_intent

    def then_the_balance_drops(*a, **k):
        out = real(*a, **k)
        w.nano -= 5 * USD
        w.run()
        return out
    w.ledger.create_intent = then_the_balance_drops
    _, res = w.send(lane, "item:r1:000")
    assert (res["state"], res["reason"]) == ("aborted_unsent", "insufficient_capacity")


# ------------------------------------------------------------------ one hold at a time; stops; resume
def test_two_builds_for_the_same_money_hold_it_once(spent):
    w = spent
    first = w.show("r1", 6)
    real, raced = w.ledger._capacity, []

    def race(acct):
        out = real(acct)
        if not raced:
            raced.append(1)
            w.run()                                                     # a collector run commits between check and hold
        return out
    w.ledger._capacity = race
    with pytest.raises(LedgerConflict):
        w.press(first)
    w.ledger._capacity = real
    assert w.acct()["exposureNano"] == "0"
    q, reg, got = first
    tok = w.token("approve", got["objects"], got["values"])
    w.ledger.approve(w.api, tok, operation_id="op-again", **q)
    refused("build_unconfirmed" if w.acct().get("pendingBuild") else "lane_fenced", w.build, "r2", 1)
    assert w.acct()["exposureNano"] == str(9 * USD)


def test_a_stopped_ledger_stays_stopped_whatever_the_balance_and_resumes_by_its_own_check(spent):
    w = spent
    w.nano = 3 * USD
    w.stop()
    w.run(minutes=2)
    kept, before = json.loads(w.ledger._activation(w.acct())["effective"]), w.acct()["stopVersion"]
    refused("insufficient_capacity", w.resume, effective=kept)          # $1 usable is below the $2 reserve
    deposit(w)
    a = w.acct()
    assert (a["admissionStopped"], a["dispatchStopped"], a["stopVersion"]) == (True, True, before)
    refused("admission_stopped", w.build, "r1", 2)
    w.ledger.decline_build(w.api, approval_id="r1")
    w.resume(effective=kept)
    w.run()
    w.build("r2", 2)


# ------------------------------------------------------------------ Fal refuses
@pytest.mark.parametrize("status,reason", [(402, "fal_refused"), (403, "fal_refused"), (401, "fal_refused"), (429, "no_response"), (500, "no_response"), (None, "no_response")])
def test_a_refusal_is_explained_and_changes_no_safeguard(spent, status, reason):
    w = spent
    w.build("r1", 2)
    lane = w.worker()
    i, _ = w.send(lane, "item:r1:000")
    w.ledger.record_unknown(lane, attempt_key=i["attempt"], **({"fal_status": status} if status else {}))
    att = w.rows("attempt:r1:")[i["attempt"]]
    assert (att["state"], att["reason"]) == ("unknown", reason)
    assert w.ledger.read_build(w.api, approval_id="r1")["shots"][0]["reason"] == reason
    assert w.acct()["exposureNano"] == str(3 * USD)                     # the hold stays until Fal's records decide
    with pytest.raises(LedgerRefused):
        w.ledger.create_intent(lane, item_key="item:r1:000")            # never the same shot again
    with pytest.raises(LedgerRefused):
        w.ledger.create_intent(lane, item_key="item:r1:001")            # and no further one


@pytest.mark.parametrize("bad", ["403", 403.0, True, 99, 600, -1])
def test_a_malformed_status_is_refused(spent, bad):
    w = spent
    w.build("r1", 1)
    lane = w.worker()
    i, _ = w.send(lane, "item:r1:000")
    refused("invalid_request", w.ledger.record_unknown, lane, attempt_key=i["attempt"], fal_status=bad)


# ------------------------------------------------------------------ the account summary (read account, view summary)
def summary(w, project="p1"):
    got = w.ledger.account_summary(w.api, project=project, viewer=OWNER_OID)
    assert wire_schema.shape_ok(CONTRACT["accountSummary"], got), got
    parts = [int(got[k]) for k in ("countedNano", "heldNano", "unmatchedNano", "recentNano", "reserveNano")]
    assert int(got["capacityNano"]) == parts[0] - sum(parts[1:]) == w.capacity()
    return got


def test_the_summary_shows_every_part_of_the_figure(spent):
    w = spent
    shown = w.show("r1", 7)
    s = summary(w)
    assert (s["evidence"], s["balanceNano"], s["countedNano"], s["reserveNano"], s["capacityNano"]) == (
        "fresh", str(11_750_000_000), str(11_750_000_000), str(2 * USD), str(9_750_000_000))
    assert (s["quoteId"], s["quoteMaxNano"], s["quoteShortNano"]) == ("r1", str(10_500_000_000), str(750_000_000))
    assert (s["baselineNano"], s["lowestNano"], s["postedNano"], s["billedNano"]) == (
        str(20 * USD), str(11_750_000_000), str(16_500_000_000), str(8_250_000_000))
    refused("insufficient_capacity", w.press, shown)
    w.ledger.decline_build(w.api, approval_id="r1")
    shown = w.show("r2", 7)
    deposit(w, 1, minutes=1)
    assert (summary(w)["balanceNano"], summary(w)["countedNano"], summary(w)["quoteShortNano"]) == (
        str(12_750_000_000), str(11_750_000_000), str(750_000_000))
    w.run()
    assert summary(w)["quoteShortNano"] == "0"                          # the same quote fits now, with no new preview
    w.press(shown)
    s = summary(w)
    assert (s["heldNano"], s["planOpen"], s["quoteId"]) == (str(10_500_000_000), True, None)


@pytest.mark.parametrize("shots", [1, 6, 7, 23, 24])
@pytest.mark.parametrize("added", [0, 25])
def test_the_summary_and_the_approval_always_agree(spent, shots, added):
    w = spent
    if added:
        deposit(w)
    shown = w.show("r1", shots)
    if summary(w)["quoteShortNano"] == "0":
        w.press(shown)
    else:
        refused("insufficient_capacity", w.press, shown)


def test_the_summary_is_for_the_api_and_the_quote_only_for_its_own_project(spent):
    w = spent
    for caller in (w.collector, w.settle, w.lane, w.adopter):
        refused("role_denied", w.ledger.account_summary, caller, project="p1", viewer=OWNER_OID)
    for viewer in (str(uuid.uuid4()), "", None):                        # review round 1, H3: a project owner is not enough
        refused("owner_required", w.ledger.account_summary, w.api, project="p1", viewer=viewer)
    w.show("r1", 2)
    assert [summary(w, "p2")[k] for k in ("quoteId", "quoteMaxNano", "quoteShortNano")] == [None] * 3


def test_the_summary_never_mixes_two_snapshots(spent):
    w = spent
    real, calls = w.ledger._recent, []

    def slow(cur):
        calls.append(1)
        if len(calls) == 1:                                             # a whole collector run commits half-way
            w.nano += 5 * USD
            w.run()
        return real(cur)
    w.ledger._recent = slow
    s = w.ledger.account_summary(w.api, project="p1", viewer=OWNER_OID)
    assert s["balanceNano"] == str(w.nano) and s["collectorGeneration"] == w.gen

    def never(cur):
        w.run()
        return real(cur)
    w.ledger._recent = never
    with pytest.raises(LedgerConflict):                                 # it never settles: no answer, not a mixed one
        w.ledger.account_summary(w.api, project="p1", viewer=OWNER_OID)


def test_the_summary_labels_stale_and_missing_evidence(spent):
    w = spent
    w.clock.step(minutes=11)
    s = summary(w)
    assert (s["evidence"], s["ready"], s["balanceNano"]) == ("stale", False, str(11_750_000_000))
    w.new_epoch()
    s = summary(w)
    assert (s["evidence"], s["ready"], s["balanceNano"], s["observedAt"]) == ("unavailable", False, None, None)


def test_reads_write_nothing(spent):
    w = spent
    w.show("r1", 2)
    before, versions = json.dumps([[k, dict(v)] for k, v in sorted(w.table.rows.items())], default=str), dict(w.table.versions)

    def boom(*a, **k):
        raise AssertionError("a read wrote")
    for name in ("submit_transaction", "create_entity", "update_entity", "upsert_entity", "delete_entity"):
        setattr(w.table, name, boom)
    for _ in range(3):
        summary(w)
    assert json.dumps([[k, dict(v)] for k, v in sorted(w.table.rows.items())], default=str) == before
    assert dict(w.table.versions) == versions


def test_an_older_writer_after_a_rollback_is_only_stricter(spent):
    w = spent
    deposit(w)
    w.build("r1", 2)
    a = w.acct()
    old = min(int(a["baselineNano"]) - int(a["postedNano"]), int(a["providerLowNano"])) - int(a["exposureNano"]) - 2 * USD
    assert old < w.capacity()
