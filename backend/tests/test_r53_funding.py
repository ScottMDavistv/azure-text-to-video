"""Release 5.3 funding checkpoint (P1, 2026-12-28), ledger level, offline and synthetic.

Production refused a $2 Build with $11, and then $36, on the Fal team. Two causes: nothing could raise the limit
after the baseline, and a finished shot is posted at its full maximum (list price), not at Fal's discounted bill.
``Money`` replays the exact production history: $20 baseline; list-price maxima of $0.50, $12, $4 and $1; bills of
half that. Every shape here is $0.50 at list and $0.25 billed per 5 seconds."""
import json
import uuid
from datetime import timedelta

import pytest

import test_r184_capacity_ledger as base
from fal_capacity_ledger import FUNDING_FIELDS, LedgerConflict, LedgerRefused
from ledger_client import CONTRACT, wire_schema
from test_r184_protocol_v3 import ENDPOINT, H, V3World

USD, SHAPE = base.USD, base.SHAPE


OWNER_OID = base.OWNER


def refused(code, fn, *a, **kw):
    with pytest.raises(LedgerRefused) as e:
        fn(*a, **kw)
    assert str(e.value) == code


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
        got = self.ledger.approve_preview(self.api, **q, viewer=OWNER_OID)
        assert wire_schema.read_ok("approve_preview", got)
        reg = dict(approval_id=aid, project="p1", owner_ref=H("o"), quote_digest=q["quote_digest"],
                   quote_expires_at=q["quote_expires_at"])
        self.ledger.prepare_build(self.api, **reg, funding=got["values"].get("funding"),
                                  max_charge_nano=got["values"]["maxChargeNano"])
        return q, reg, got

    def press(self, shown, op=None):
        q, reg, got = shown
        self.ledger.open_build(self.api, **reg)
        tok = self.token("approve", got["objects"], got["values"])
        assert tok.confirm == got["confirm"]
        return self.ledger.approve(self.api, tok, operation_id=op or self.op(), **q)

    def build(self, aid, n):
        shown = self.show(aid, n)
        return self.press(shown), shown[2]["values"].get("funding")

    def capacity(self):
        return self.ledger._capacity(self.ledger._state(self.acct())[0])

    def rows(self, prefix):
        return {k[1]: dict(v) for k, v in self.table.rows.items() if k[1].startswith(prefix)}


@pytest.fixture
def spent():
    """The production state before the deposit, in $1.50 shots: $20 baseline, 11 shots posted at $16.50 list and
    billed $8.25. Fal shows $11.75; the ledger's limit leaves $3.50, less the $2 reserve: $1.50."""
    w = Money()
    w.film("f1", 8)
    w.film("f2", 3)
    assert (w.nano, w.acct()["postedNano"], w.capacity()) == (11_750_000_000, "16500000000", 1_500_000_000)
    return w


def a_day_later(w):
    """A day passes; the collector starts a new epoch."""
    w.clock.step(hours=24)
    w.new_epoch()
    w.run(minutes=7)


def deposit(w, usd=25, minutes=6):
    w.nano += int(usd * USD)
    w.run(minutes=minutes)


# ------------------------------------------------------------------ the incident
def test_the_refusal_with_and_without_the_deposit_is_reproduced_and_the_deposit_now_counts_once(spent):
    w = spent
    refused("funding_limit_reached", w.build, "r1", 2)                 # $3 wanted, $11.75 on Fal: no new money, still refused
    w.ledger.decline_build(w.api, approval_id="r1")
    before = {k: v for k, v in w.table.rows.items() if k[1] != "account"}
    snapshot = json.dumps([[k[1], dict(v)] for k, v in sorted(before.items())], default=str)
    deposit(w)
    assert w.nano == 36_750_000_000 and w.capacity() == 1_500_000_000   # the old rule alone: the deposit changes nothing
    got, funding = w.build("r2", 2)
    assert got["maxChargeNano"] == 3 * USD and funding["creditNano"] == str(16_750_000_000)   # above the $20 mark
    a = w.acct()
    assert (a["baselineNano"], a["postedNano"], a["exposureNano"]) == (str(20 * USD), "16500000000", str(3 * USD))
    assert w.capacity() == 28_500_000_000 - 3 * USD - 2 * USD             # $36.75 less every bill
    rows = w.rows("funding:")
    assert len(rows) == 1 and next(iter(rows.values()))["approval"] == "r2"
    now = json.dumps([[k[1], dict(w.table.rows[k])] for k in sorted(before)], default=str)
    assert now == snapshot                                              # no older row was touched


def test_the_exact_production_amounts():
    """$0.50 + $12 + $4 + $1 posted at list, $9 billed: $11 on Fal, $0.50 usable, a $2 plan refused either way."""
    w = Money()
    key = (w.ledger.pk, "account")
    w.table.rows[key].update(postedNano=str(17_500_000_000), providerLowNano=str(11 * USD))
    assert w.capacity() == 500_000_000 < 2 * USD
    w.table.rows[key].update(providerLowNano=str(11 * USD), balanceHistory=json.dumps([[w.clock().isoformat(), str(36 * USD), w.epoch]]))
    assert w.capacity() == 500_000_000


def test_after_the_checkpoint_charges_count_from_it_and_a_second_deposit_counts_again(spent):
    w = spent
    deposit(w)
    w.film("r1", 2)
    assert w.capacity() == 28_500_000_000 - 3 * USD - 2 * USD           # posted at list since the checkpoint
    assert w.show("r2", 2)[2]["values"].get("funding") is None          # fits: nothing to count
    w.ledger.decline_build(w.api, approval_id="r2")
    w.film("r3", 14)
    assert w.nano == 24_750_000_000 and w.capacity() == 2_500_000_000
    refused("funding_limit_reached", w.build, "r4", 2)
    need = int(summary(w)["quoteDepositNano"])                          # $36.75 is counted; past it by $1
    assert need == 37_750_000_000 - 24_750_000_000
    w.ledger.decline_build(w.api, approval_id="r4")
    deposit(w, 10)                                                      # real money, but below the mark: not provable
    refused("funding_limit_reached", w.build, "r5", 2)
    assert summary(w)["quoteDepositNano"] == str(3 * USD) and summary(w)["newMoney"] == "none"
    w.ledger.decline_build(w.api, approval_id="r5")
    deposit(w, 3)                                                       # exactly what the summary asked for
    _, funding = w.build("r6", 2)
    assert funding["creditNano"] == str(1 * USD) and len(w.rows("funding:")) == 2
    assert w.capacity() == 37_750_000_000 - 20_250_000_000 - 5 * USD


@pytest.mark.parametrize("shots", [2, 9, 24])
def test_the_deposit_the_summary_asks_for_is_exactly_enough(spent, shots):
    w = spent
    w.show("r1", shots)
    need = int(summary(w)["quoteDepositNano"])
    w.ledger.decline_build(w.api, approval_id="r1")
    if need > 9_250_000_000:                                            # a cent less is not enough, unless $1 of new money is the reason
        w.nano += need - 10_000_000
        w.run(minutes=7)
        with pytest.raises(LedgerRefused):
            w.build("r2", shots)
        w.ledger.decline_build(w.api, approval_id="r2")
        need = 10_000_000
    w.nano += need
    w.run(minutes=7)
    w.build("r3", shots)
    assert w.capacity() >= 0


def test_a_plan_that_fits_without_new_money_counts_nothing(spent):
    w = spent
    deposit(w)
    _, funding = w.build("r1", 1)                                       # $1.50 fits the old limit
    assert funding is None and w.rows("funding:") == {} and "fundingPoint" not in w.acct()


# ------------------------------------------------------------------ nothing is counted twice
def test_a_replayed_checkpoint_is_refused(spent):
    w = spent
    deposit(w)
    old = w.show("r1", 2)
    w.press(old)
    funding = old[2]["values"]["funding"]
    w.ledger.cancel(w.api, approval_id="r1")
    for i in range(2):
        w.ledger.sweep(w.settle, item_key=f"item:r1:{i:03d}")
    w.run()
    w.ledger.release_fence(w.settle)
    low = w.capacity()
    q, reg, _ = w.show("r2", 2)                                         # someone re-registers the first checkpoint
    w.ledger.prepare_build(w.api, **reg, funding=funding)
    w.ledger.open_build(w.api, **reg)
    v = w.ledger._approve_terms(w.ledger._state(w.acct())[0], fresh_render=(), funding=funding, **q)
    refused("funding_unproven", w.ledger.approve, w.api, w.token("approve", v[3], v[2]), operation_id=w.op(), **q)
    assert w.capacity() == low and len(w.rows("funding:")) == 1


def test_the_same_build_sent_again_is_answered_from_its_receipt(spent):
    w = spent
    deposit(w)
    shown = w.show("r1", 2)
    first = w.press(shown, op="op-x")
    q, _, got = shown
    again = w.ledger.approve(w.api, w.token("approve", got["objects"], got["values"]), operation_id="op-x", **q)
    assert again == first and len(w.rows("funding:")) == 1 and w.acct()["exposureNano"] == str(3 * USD)


def test_two_builds_for_the_same_money_only_one_is_approved(spent):
    w = spent
    deposit(w)
    one = w.show("r1", 2)
    two = w.show("r2", 2)                                               # another tab; it closes the first quote
    refused("approval_exists", w.press, one)
    w.press(two)
    assert len(w.rows("funding:")) == 1 and w.acct()["exposureNano"] == str(3 * USD)
    refused("build_unconfirmed" if w.acct().get("pendingBuild") else "lane_fenced", w.build, "r3", 1)


def test_a_collector_write_between_the_proof_and_the_commit_loses_the_etag_race(spent):
    w = spent
    deposit(w)
    q, reg, got = w.show("r1", 2)
    w.ledger.open_build(w.api, **reg)
    real, seen = w.ledger._prove_funding, []

    def raced(acct, cur, *, gen=None):
        out = real(acct, cur, gen=gen)
        if not seen:
            seen.append(1)
            w.run()                                                     # a whole run commits in between
        return out
    w.ledger._prove_funding = raced
    with pytest.raises(LedgerConflict):
        w.ledger.approve(w.api, w.token("approve", got["objects"], got["values"]), operation_id="op-r", **q)
    assert w.rows("funding:") == {} and w.acct()["exposureNano"] == "0"
    w.ledger.approve(w.api, w.token("approve", got["objects"], got["values"]), operation_id="op-r", **q)   # nothing was written
    assert len(w.rows("funding:")) == 1 and w.acct()["exposureNano"] == str(3 * USD)


# ------------------------------------------------------------------ the owner's confirmation
def test_the_confirmation_names_the_exact_checkpoint(spent):
    w = spent
    deposit(w)
    q, reg, got = w.show("r1", 2)
    funding = got["values"]["funding"]
    assert set(funding) == set(FUNDING_FIELDS)
    w.ledger.open_build(w.api, **reg)
    plain = {k: v for k, v in got["values"].items() if k != "funding"}
    for values in (plain, {**plain, "funding": {**funding, "creditNano": "1"}}, {**plain, "funding": {**funding, "obsGen": funding["obsGen"] - 1}}):
        refused("confirm_mismatch", w.ledger.approve, w.api, w.token("approve", got["objects"], values),
                operation_id=w.op(), **q)
    assert w.rows("funding:") == {} and w.acct()["exposureNano"] == "0"


@pytest.mark.parametrize("bad", [{}, {"obsGen": 0}, {"obsGen": True}, {"balanceNano": "-1"}, {"evidenceDigest": "x"}, {"extra": 1}])
def test_a_malformed_checkpoint_is_never_registered(spent, bad):
    w = spent
    deposit(w)
    q, reg, got = w.show("r1", 2)
    refused("invalid_request", w.ledger.prepare_build, w.api, **reg,
            funding={**got["values"]["funding"], **bad} if bad else {"obsGen": 1})


def test_a_forged_amount_is_refused_even_if_the_owner_signed_it(spent):
    w = spent
    deposit(w)
    q, reg, got = w.show("r1", 2)
    forged = {**got["values"]["funding"], "balanceNano": str(900 * USD), "creditNano": str(889 * USD)}
    w.ledger.prepare_build(w.api, **reg, funding=forged)
    w.ledger.open_build(w.api, **reg)
    values = {**got["values"], "funding": forged}
    refused("funding_changed", w.ledger.approve, w.api, w.token("approve", got["objects"], values), operation_id=w.op(), **q)
    assert w.rows("funding:") == {}


def test_the_confirmed_reading_may_be_a_few_runs_old_but_not_more(spent):
    w = spent
    deposit(w)
    shown = w.show("r1", 2)
    w.run(minutes=4)
    w.press(shown)
    assert len(w.rows("funding:")) == 1
    v = Money()
    v.film("f1", 8)
    v.film("f2", 3)
    deposit(v)
    late = v.show("r1", 2, expires=(v.clock() + timedelta(minutes=30)).isoformat())
    v.run(minutes=12)
    refused("funding_unproven", v.press, late)


# ------------------------------------------------------------------ evidence that is not good enough
def shown_funding(w, aid="z", n=2):
    f = w.show(aid, n)[2]["values"].get("funding")
    w.ledger.decline_build(w.api, approval_id=aid)
    return f


def test_the_balance_must_be_steady_for_five_minutes(spent):
    w = spent
    w.nano += 25 * USD
    for minute in range(1, 6):
        w.run()
        assert shown_funding(w, f"z{minute}") is None, minute
    w.run()
    assert shown_funding(w)["creditNano"] == str(16_750_000_000)


FAULTS = {
    "stale": lambda w: w.clock.step(minutes=3),
    "a failed reading": lambda w: w.run(ok=False),
    "another team": lambda w: w.run(accountFp="fal-other"),
    "another environment": lambda w: w.run(env="dev"),
    "another currency": lambda w: w.run(currency="EUR"),
    "a balance that is not a number": lambda w: w.run(balance="12.5"),
    "a changed balance": lambda w: w.run(balance=w.nano + USD),
    "a lower balance": lambda w: w.run(balance=w.nano - 1),
    "an unread request list": lambda w: w.run(status="unread"),
    "an unverified key": lambda w: w.run(status="key_unverified"),
    "no lists, two runs": lambda w: w.run(minutes=2, recon=False, tick=False),
    "an unfinished run twice": lambda w: w.run(minutes=2, tick=False),
    "a request missing from the list": lambda w: w.run(requests=w.requests[1:]),
    "a bill missing from the list": lambda w: w.run(billed=w.billed[1:]),
    "a request nobody knows": lambda w: w.run(requests=w.requests + [str(uuid.uuid4())]),
    "a bill nobody knows": lambda w: w.run(billed=w.billed + [str(uuid.uuid4())]),
    "a generation gap": lambda w: (w.clock.step(seconds=60), w.publish(w.obs_row(str(w.nano), w.prices(), gen=w.gen + 2))),
    "a new collector epoch": lambda w: (w.new_epoch(), w.run()),
}


@pytest.mark.parametrize("fault", FAULTS)
def test_faulty_evidence_counts_nothing_before_or_after_the_owner_saw_it(spent, fault):
    w = spent
    deposit(w)
    shown = w.show("r1", 2)
    assert shown[2]["values"].get("funding") is not None
    FAULTS[fault](w)
    with pytest.raises(LedgerRefused) as e:
        w.press(shown)
    assert str(e.value) in ("funding_unproven", "not_ready"), e.value
    assert w.rows("funding:") == {} and w.acct()["exposureNano"] == "0"
    w.ledger.decline_build(w.api, approval_id="r1")
    try:
        assert shown_funding(w) is None
    except LedgerRefused as again:
        assert str(again) == "price_unavailable"


def test_the_run_still_going_is_tolerated_once(spent):
    w = spent
    deposit(w)
    w.run(recon=False, tick=False)                                      # its balance is in, its lists are not
    assert w.build("r1", 2)[1]["obsGen"] == w.gen - 1


NEWER = {
    "its list was not read": lambda w: w.run(status="unread", tick=False),
    "its key was not verified": lambda w: w.run(status="key_unverified", tick=False),
    "a request nobody knows": lambda w: w.run(requests=w.requests + [str(uuid.uuid4())], tick=False),
    "a bill nobody knows": lambda w: w.run(billed=w.billed + [str(uuid.uuid4())], tick=False),
    "a request missing": lambda w: w.run(requests=w.requests[1:], tick=False),
    "a bill missing": lambda w: w.run(billed=w.billed[1:], tick=False),
    "another balance": lambda w: w.run(balance=w.nano + USD, tick=False),
    "a newly ended request": lambda w: (w.run(recon=False, tick=False), w.terminal(str(uuid.uuid4()), code=200)),
}


@pytest.mark.parametrize("what", NEWER)
def test_a_newer_unfinished_run_that_disagrees_blocks_the_older_proof(spent, what):     # review round 1, H2
    w = spent
    deposit(w)
    shown = w.show("r1", 2)
    assert shown[2]["values"].get("funding")
    NEWER[what](w)
    with pytest.raises(LedgerRefused):
        w.press(shown)
    assert w.rows("funding:") == {} and w.acct()["exposureNano"] == "0"


@pytest.mark.parametrize("seconds,good", [(60, True), (150, True), (151, False), (360, False)])
def test_the_steady_readings_must_be_close_together(spent, seconds, good):              # review round 1, H2
    w = spent
    w.nano += 25 * USD
    for _ in range(max(2, 420 // seconds + 1)):
        w.clock.step(seconds=seconds - 60)
        w.run()
    assert (shown_funding(w) is not None) is good


def test_reordered_or_repeated_rows_change_nothing(spent):
    w = spent
    deposit(w)
    first = shown_funding(w, "z1")
    old = dict(w.table.rows[(w.ledger.pk, f"ev:obs:e{w.epoch:010d}-g{w.gen - 2:012d}")])
    row = {k: old[k] for k in ("gen", "ok", "accountFp", "env", "currency", "balanceNano", "receivedAt", "prices")}
    assert w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=[
        {"kind": "obs", "key": f"e{w.epoch:010d}-g{w.gen - 2:012d}", **row}])["recorded"] == 0
    assert shown_funding(w, "z2") == first


def test_a_conflicting_repeat_of_a_reading_stops_everything(spent):
    w = spent
    deposit(w)
    shown = w.show("r1", 2)
    w.publish(w.obs_row(str(999 * USD), w.prices(), gen=w.gen))
    with pytest.raises(LedgerRefused) as e:
        w.press(shown)
    assert str(e.value) in ("not_ready", "admission_stopped") and w.rows("funding:") == {}


# ------------------------------------------------------------------ money that is not a deposit
def test_a_bill_that_arrives_after_the_reading_restarts_the_wait_and_is_not_counted_as_money(spent):
    w = spent
    w.nano += 25 * USD
    w.run(minutes=4)
    rid = w.requests[0]
    w.bill(rid, 0, row="r2", cost=250_000_000)                          # a late extra row for an old request
    w.nano -= 250_000_000
    w.run(minutes=2)
    assert shown_funding(w, "z1") is None
    w.run(minutes=4)
    f = shown_funding(w, "z2")
    assert (f["creditNano"], f["countedNano"]) == (str(16_500_000_000), str(36_500_000_000 - 8_500_000_000))


@pytest.mark.parametrize("lag", [0.75, 1, 2, 5.25, 8.25])
@pytest.mark.parametrize("seen_before", [False, True])
def test_a_balance_that_lags_its_bills_is_never_new_money(lag, seen_before):
    """Review round 1, H1. Bills are on record, Fal's balance does not show them for a long while, no deposit."""
    w = Money()
    if not seen_before:                                                 # the balance never showed those bills at all
        w.hidden = int(lag * USD)
    w.film("f1", 8)
    w.film("f2", 3)
    if seen_before:                                                     # it did once, then an older balance came back
        w.hidden = int(lag * USD)
    w.run(minutes=9)
    assert shown_funding(w) is None
    with pytest.raises(LedgerRefused) as e:
        w.build("r1", 2)
    assert str(e.value) in ("funding_limit_reached", "funding_unproven")
    assert w.rows("funding:") == {} and w.acct()["exposureNano"] == "0" and w.capacity() == 1_500_000_000


def test_a_deposit_beside_a_lagging_balance_counts_only_what_is_certain():
    w = Money()
    w.hidden = 3 * USD                                                  # $3 of the $8.25 billed is not in the balance yet
    w.film("f1", 8)
    w.film("f2", 3)
    w.nano += 25 * USD
    w.run(minutes=7)
    f = shown_funding(w, "z1")
    assert f["balanceNano"] == str(39_750_000_000) and int(f["countedNano"]) <= w.nano == 36_750_000_000
    w.build("r1", 2)
    w.hidden = 0                                                        # the bills arrive in the balance
    w.run()
    assert w.capacity() <= w.nano - 5 * USD


@pytest.mark.parametrize("seed", range(40))
def test_whatever_lags_the_limit_never_passes_the_money_that_is_really_there(seed):
    """Random deposits, films, balances that miss any bills however old, and checkpoints. ``w.nano`` is the truth."""
    import random
    rnd, w, plans, counted = random.Random(seed), Money(40), 0, 0
    for step in range(14):
        act = rnd.choice(["film", "deposit", "lag", "settle", "day", "build"])
        if act == "film" and w.capacity() >= 3 * USD:
            plans += 1
            w.film(f"f{plans}", rnd.choice([1, 2]))
        elif act == "deposit":
            w.nano += rnd.choice([1, 5, 25]) * USD
        elif act == "lag":
            w.hidden = min(rnd.choice([1, 2, 4]) * USD, 750_000_000 * len(w.billed))    # any bill, however old
        elif act in ("settle", "day"):
            w.hidden = 0
            if act == "day":
                a_day_later(w)
        w.run(minutes=7)
        plans += 1
        want = max(1, int((w.capacity() // 1_500_000_000) + 1))
        if want <= 24:
            q, reg, got = w.show(f"p{plans}", want)
            f = got["values"].get("funding")
            if f:
                counted += 1
                assert int(f["countedNano"]) <= w.nano, (step, act, f, w.nano)
                assert w.ledger._capacity(w.ledger._funded(w.ledger._state(w.acct())[0], f)) <= w.nano - 2 * USD
                w.press((q, reg, got))
                w.ledger.cancel(w.api, approval_id=f"p{plans}")
                for i in range(want):
                    w.ledger.sweep(w.settle, item_key=f"item:p{plans}:{i:03d}")
                w.run()
                w.ledger.release_fence(w.settle)
            else:
                w.ledger.decline_build(w.api, approval_id=f"p{plans}")
        assert w.capacity() <= w.nano - 2 * USD, (step, act)
    if any(True for _ in w.rows("funding:")):
        assert counted == len(w.rows("funding:"))


@pytest.mark.parametrize("deposit_usd", [0, 1, 5])
@pytest.mark.parametrize("days", [0, 1, 3])
def test_an_older_higher_balance_that_comes_back_days_later_is_never_new_money(spent, deposit_usd, days):
    """Review round 2, H1. A bill was in the balance, days pass, then Fal shows an older balance again, steadily,
    with and without a small real deposit."""
    w = spent
    for _ in range(days):
        a_day_later(w)
    w.nano += deposit_usd * USD
    w.hidden = 8_250_000_000                                            # every bill is missing from the balance
    w.run(minutes=9)
    f = shown_funding(w, n=2)
    if deposit_usd == 0:
        assert f is None
    if f:                                                               # above the mark: real money, and never too much
        assert int(f["creditNano"]) == deposit_usd * USD and int(f["countedNano"]) <= w.nano


def test_the_same_money_is_never_counted_twice():
    w = Money()
    w.film("f1", 8)
    w.film("f2", 3)
    deposit(w)
    w.build("r1", 2)
    w.ledger.cancel(w.api, approval_id="r1")
    for i in range(2):
        w.ledger.sweep(w.settle, item_key=f"item:r1:{i:03d}")
    w.run()
    w.ledger.release_fence(w.settle)
    for aid in ("z1", "z2", "z3"):
        a_day_later(w)
        assert shown_funding(w, aid, 24) is None


def test_the_incidents_own_history():
    """The incident as whole shots: $18 at list, $9 billed, $20 baseline, $25 deposited. $25 becomes usable, now
    and a day later: time proves nothing."""
    w = Money()
    w.film("f1", 11)
    w.film("f2", 1)
    assert w.capacity() == 0 and w.nano == 11 * USD
    deposit(w)
    for aid in ("z1", "z2"):
        f = shown_funding(w, aid)
        assert (f["creditNano"], f["countedNano"]) == (str(16 * USD), str(27 * USD))
        a_day_later(w)


@pytest.mark.parametrize("usd", [0, 0.5, 0.999999999])
def test_less_than_a_dollar_more_is_not_new_money(spent, usd):
    w = spent
    deposit(w, usd)
    refused("funding_limit_reached", w.build, "r1", 2)


def test_expired_credit_and_unexplained_spending_reduce_what_a_deposit_adds(spent):
    w = spent
    w.nano -= 4 * USD                                                   # credit expired, or someone else spent it
    w.run(minutes=2)
    deposit(w, 25)
    _, f = w.build("r1", 2)
    assert f["creditNano"] == str(12_750_000_000) and w.capacity() == 32_750_000_000 - 8_250_000_000 - 5 * USD


def test_a_drop_after_the_checkpoint_lowers_the_limit_at_once(spent):
    w = spent
    deposit(w)
    w.build("r1", 2)
    w.run(balance=6 * USD)
    assert w.capacity() == 6 * USD - 5 * USD
    w.run()                                                             # a rise alone gives nothing back
    assert w.capacity() == 6 * USD - 5 * USD


def test_a_balance_that_is_really_too_low_says_so(spent):
    w = spent
    w.film("r0", 1)
    w.nano = 4 * USD
    w.run(minutes=6)
    refused("insufficient_capacity", w.build, "r1", 2)
    w.ledger.decline_build(w.api, approval_id="r1")
    deposit(w, 12)                                                      # $16 now; the plan would need $27
    refused("insufficient_capacity", w.build, "r2", 18)


# ------------------------------------------------------------------ open work
def test_no_checkpoint_while_anything_is_open(spent):
    w = spent
    deposit(w)
    cur = lambda: w.ledger._state(w.acct())[0]
    good = w.ledger._prove_funding(w.acct(), cur())
    assert good is not None
    key = (w.ledger.pk, "account")
    for change in ({"unmatchedNano": "1"}, {"exposureNano": "1"}, {"freezeId": "f"},
                   {"lvFence": json.dumps({"approvalId": "x", "since": "t"})}):
        keep = dict(w.table.rows[key])
        w.table.rows[key].update(change)
        assert w.ledger._prove_funding(w.acct(), cur()) is None, change
        w.table.rows[key].clear()
        w.table.rows[key].update(keep)
    pk = w.ledger.pk
    for row in ({"RowKey": "tagamb:t"}, {"RowKey": "billanomaly:b", "resolved": False},
                {"RowKey": "approval:x", "state": "active"},
                {"RowKey": "attempt:x:000:1", "state": "unknown", "item": "item:x:000"},
                {"RowKey": "attempt:x:000:1", "state": "created", "item": "item:x:000"},
                {"RowKey": "attempt:x:000:1", "state": "sending", "item": "item:x:000", "absenceProvenAt": "t"},
                {"RowKey": "item:x:000", "state": "final", "conflict": True, "conflictVersion": 1}):
        w.table.create_entity({"PartitionKey": pk, **row})
        assert w.ledger._prove_funding(w.acct(), cur()) is None, row
        del w.table.rows[(pk, row["RowKey"])]
    assert w.ledger._prove_funding(w.acct(), cur()) == good


def test_an_unfinished_plan_blocks_and_a_failed_unbilled_shot_does_not(spent):
    w = spent
    w.build("r0", 1)
    lane = w.worker()
    deposit(w)
    assert w.ledger._prove_funding(w.acct(), w.ledger._state(w.acct())[0]) is None      # fence and hold
    w.shot(lane, "item:r0:000", cost=0, code=500)
    w.ledger.close_stalled(w.settle, approval_id="r0")
    w.run()
    w.ledger.release_fence(w.settle)
    w.run(minutes=5)
    _, f = w.build("r1", 2)
    assert f["creditNano"] == str(16_750_000_000)


def test_a_finished_request_with_no_bill_blocks(spent):
    w = spent
    deposit(w)
    key = next(k for k in w.table.rows if k[1].startswith("ev:bill:"))
    del w.table.rows[key]
    w.billed.remove(key[1].split(":")[2])
    w.run()
    assert shown_funding(w) is None


# ------------------------------------------------------------------ stop, resume and roles
def test_resume_is_not_locked_out_while_new_money_waits_for_its_build(spent):
    w = spent
    w.film("r0", 1)                                                     # usable is now $0: below the reserve
    w.stop()
    w.run(minutes=6)
    kept = json.loads(w.ledger._activation(w.acct())["effective"])
    refused("insufficient_capacity", w.resume, effective=kept)          # unchanged without new money
    deposit(w)
    w.resume(effective=kept)
    a = w.acct()
    assert a["admissionStopped"] is False and "fundingPoint" not in a and w.rows("funding:") == {}
    assert w.capacity() == 0                                            # Resume counted nothing
    w.run(minutes=1)
    assert w.build("r1", 2)[1] is not None


def test_a_stop_an_ended_activation_or_a_missing_quote_still_refuse(spent):
    w = spent
    deposit(w)
    shown = w.show("r1", 2)
    w.stop()
    refused("admission_stopped", w.press, shown)
    assert w.rows("funding:") == {}


# ------------------------------------------------------------------ the account summary (read account, view summary)
def summary(w, project="p1"):
    got = w.ledger.account_summary(w.api, project=project, viewer=OWNER_OID)
    assert wire_schema.shape_ok(CONTRACT["accountSummary"], got), got
    return got


def test_the_summary_explains_the_refusal_and_the_replenishment(spent):
    w = spent
    expires = w.show("r1", 2)[1]["quote_expires_at"]
    s = summary(w)
    assert (s["evidence"], s["balanceNano"], s["baselineNano"], s["checkpointNano"], s["lowestNano"]) == (
        "fresh", str(11_750_000_000), str(20 * USD), None, str(11_750_000_000))
    assert (s["postedNano"], s["billedNano"], s["heldNano"], s["unmatchedNano"], s["reserveNano"]) == (
        str(16_500_000_000), str(8_250_000_000), "0", "0", str(2 * USD))
    assert (s["capacityNano"], s["limitedBy"], s["newMoney"]) == (str(1_500_000_000), "funding", "none")
    assert (s["quoteId"], s["quoteMaxNano"], s["quoteShortNano"], s["quoteReason"]) == (
        "r1", str(3 * USD), str(1_500_000_000), "funding_limit_reached")
    deposit(w, minutes=1)
    s = summary(w)
    assert (s["newMoney"], s["newMoneyNano"], s["capacityNano"], s["quoteReason"]) == (
        "waiting", str(16_750_000_000), str(1_500_000_000), "funding_unproven")
    w.run(minutes=5)
    s = summary(w)                                                      # proven, but this quote was shown without it
    assert (s["newMoney"], s["capacityNano"], s["quoteReason"]) == ("proven", str(26_500_000_000), "funding_unproven")
    shown = w.show("r1", 2, expires)                                    # Studio reads the maximum again by itself
    s = summary(w)
    assert (s["quoteReason"], s["quoteShortNano"]) == (None, "0")
    w.press(shown)
    s = summary(w)
    assert (s["checkpointNano"], s["postedSinceNano"], s["heldNano"], s["capacityNano"], s["planOpen"], s["quoteId"]) == (
        str(28_500_000_000), "0", str(3 * USD), str(23_500_000_000), True, None)
    assert s["postedNano"] == str(16_500_000_000) and s["baselineNano"] == str(20 * USD)


@pytest.mark.parametrize("shots", [1, 2, 22, 23, 24])
@pytest.mark.parametrize("money", [False, True])
def test_the_summary_and_the_approval_always_agree(spent, shots, money):
    w = spent
    if money:
        deposit(w)
    shown = w.show("r1", shots)
    s = summary(w)
    if s["quoteReason"] is None:
        w.press(shown)
    else:
        refused(s["quoteReason"], w.press, shown)
    assert (s["quoteReason"] is None) == (int(s["capacityNano"]) >= shots * 1_500_000_000)


def test_the_summary_is_for_the_api_and_the_quote_only_for_its_own_project(spent):
    w = spent
    for caller in (w.collector, w.settle, w.lane, w.adopter):
        refused("role_denied", w.ledger.account_summary, caller, project="p1", viewer=OWNER_OID)
    for viewer in (str(uuid.uuid4()), "", None):                        # review round 1, H3: a project owner is not enough
        refused("owner_required", w.ledger.account_summary, w.api, project="p1", viewer=viewer)
    deposit(w)
    q, _, got = w.show("r1", 2)
    assert got["values"].get("funding")
    for viewer in (str(uuid.uuid4()), None):
        assert "funding" not in w.ledger.approve_preview(w.api, **q, viewer=viewer)["values"]
    other = summary(w, "p2")
    assert [other[k] for k in ("quoteId", "quoteMaxNano", "quoteShortNano", "quoteReason")] == [None] * 4


def test_the_summary_never_mixes_two_snapshots(spent):
    w = spent
    deposit(w, minutes=3)
    real, calls = w.ledger._bills, []

    def slow():
        calls.append(1)
        if len(calls) == 1:                                             # a whole collector run commits half-way
            w.nano += 5 * USD
            w.run()
        return real()
    w.ledger._bills = slow
    s = summary(w)
    assert s["balanceNano"] == str(w.nano) and s["collectorGeneration"] == w.gen and s["newMoneyNano"] == str(21_750_000_000)

    def never():
        w.run()
        return real()
    w.ledger._bills = never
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
    deposit(w)
    w.show("r1", 2)
    before, versions = json.dumps([[k, dict(v)] for k, v in sorted(w.table.rows.items())], default=str), dict(w.table.versions)

    def boom(*a, **k):
        raise AssertionError("a read wrote")
    for name in ("submit_transaction", "create_entity", "update_entity", "upsert_entity", "delete_entity"):
        setattr(w.table, name, boom)
    for _ in range(3):
        summary(w)
    q = dict(approval_id="r9", lane="long-video", project="p1", cutoff=w.cutoff(), shots=w.shots(2, prefix="r9"),
             quote_digest=H("q"), endpoint=ENDPOINT, quote_expires_at=w.quote_expiry())
    assert w.ledger.approve_preview(w.api, **q, viewer=OWNER_OID)["values"]["funding"]
    assert json.dumps([[k, dict(v)] for k, v in sorted(w.table.rows.items())], default=str) == before
    assert dict(w.table.versions) == versions


def test_an_older_writer_that_ignores_the_checkpoint_is_only_stricter(spent):
    w = spent
    deposit(w)
    w.build("r1", 2)
    a = w.acct()
    old = min(int(a["baselineNano"]) - int(a["postedNano"]), int(a["providerLowNano"])) - int(a["exposureNano"]) - 2 * USD
    assert old < w.capacity()
