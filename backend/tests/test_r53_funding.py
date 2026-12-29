"""Release 5.3.1: confirmed deposits (P1, 2026-12-28), ledger level, offline and synthetic.

Production refused a $2 Build with $11, and then $36, on the Fal team. Two causes: nothing could raise the limit
after the baseline, and a finished shot is posted at its full maximum (list price), not at Fal's discounted bill.
Now the owner confirms a deposit once, and it counts only if Fal's settled balance shows exactly that deposit.
Every shape here is $1.50 at list and $0.75 billed."""
import json
import uuid
from datetime import timedelta

import pytest

import test_r184_capacity_ledger as base
from fal_capacity_ledger import LedgerConflict, LedgerRefused, OWNER_CONFIRM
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

    # Studio's own order for a deposit: preview the amount, show it, sign, send with the reading it showed
    def look(self, usd, gen=None, viewer=OWNER_OID):
        args = {"deposit_nano": int(usd * USD), **({"obs_gen": gen} if gen else {})}
        got = self.ledger.owner_preview(self.api, command="record_deposit", args=args, viewer=viewer)
        assert wire_schema.read_ok("owner_preview", got)
        return got

    def confirm(self, usd, got=None, op=None, token=None):
        got = got or self.look(usd)
        token = token or self.token("recordDeposit", got["objects"], got["values"])
        return self.ledger.record_deposit(self.api, token, operation_id=op or self.op(), deposit_nano=int(usd * USD),
                                          obs_gen=got["values"]["obsGen"])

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


def untouched(w):
    """Nothing about money or work was written."""
    a = w.acct()
    return w.rows("deposit:") == {} and "fundingPoint" not in a and a["exposureNano"] == "0"


# ------------------------------------------------------------------ the incident
def test_the_refusal_with_and_without_the_deposit_is_reproduced_and_one_confirmation_ends_it(spent):
    w = spent
    refused("funding_limit_reached", w.build, "r1", 2)                 # $3 wanted, $11.75 on Fal
    w.ledger.decline_build(w.api, approval_id="r1")
    deposit(w)
    refused("deposit_unconfirmed", w.build, "r2", 2)                   # the deposit alone raises nothing
    w.ledger.decline_build(w.api, approval_id="r2")
    assert w.nano == 36_750_000_000 and w.capacity() == 1_500_000_000
    before = {k for k in w.table.rows if k[1] != "account"}
    snapshot = json.dumps([[k[1], dict(w.table.rows[k])] for k in sorted(before)], default=str)
    assert w.confirm(25) is None
    assert w.capacity() == 34_750_000_000                              # all of Fal's balance less the reserve
    a = w.acct()
    assert (a["baselineNano"], a["postedNano"], a["exposureNano"]) == (str(20 * USD), "16500000000", "0")
    assert json.dumps([[k[1], dict(w.table.rows[k])] for k in sorted(before)], default=str) == snapshot   # no older row touched
    row, = w.rows("deposit:").values()
    assert (row["depositNano"], row["countedNano"], row["billedNano"], row["lowestNano"], row["ownerOid"]) == (
        str(25 * USD), str(36_750_000_000), str(8_250_000_000), str(11_750_000_000), OWNER_OID)
    for aid, n in (("r3", 2), ("r4", 20)):                             # every later Build is one click as before
        w.film(aid, n)
    assert w.capacity() == 34_750_000_000 - 22 * 1_500_000_000 and len(w.rows("deposit:")) == 1


def test_the_exact_production_amounts():
    """$0.50 + $12 + $4 + $1 posted at list, $9 billed: $11 on Fal, $0.50 usable, a $2 plan refused either way."""
    w = Money()
    key = (w.ledger.pk, "account")
    w.table.rows[key].update(postedNano=str(17_500_000_000), providerLowNano=str(11 * USD),
                             balanceHistory=json.dumps([[w.clock().isoformat(), str(36 * USD), w.epoch]]))
    assert w.capacity() == 500_000_000 < 2 * USD
    bills = {"b": ("r", 9 * USD, None)}
    assert w.ledger._explained(w.acct(), bills) == 11 * USD and w.ledger._unconfirmed(w.acct(), 36 * USD, bills) == 25 * USD


def test_deposits_add_up_and_every_one_counts_in_full(spent):
    w = spent
    deposit(w)
    w.confirm(25)
    w.film("r1", 20)
    assert w.nano == 21_750_000_000 and w.capacity() == 4_750_000_000
    deposit(w, 5)                                                       # smaller than what was spent: it still counts
    w.confirm(5)
    assert w.capacity() == 26_750_000_000 - 2 * USD and len(w.rows("deposit:")) == 2
    deposit(w, 10)
    deposit(w, 2.5)
    w.confirm(12.5)                                                     # two deposits, confirmed together
    assert w.capacity() == 39_250_000_000 - 2 * USD


# ------------------------------------------------------------------ once, for this account, as the owner saw it
def test_a_deposit_is_never_counted_twice(spent):
    w = spent
    deposit(w)
    got = w.look(25)
    w.confirm(25, got, op="dep-1")
    limit = w.capacity()
    w.confirm(25, got, op="dep-1")                                       # the same operation: its receipt
    refused("deposit_mismatch", w.confirm, 25, got, op="dep-2")          # the same confirmation, another operation
    for minutes in (1, 7):
        w.run(minutes=minutes)
        for usd in (25, 1, 24.96):
            refused("deposit_mismatch", w.look, usd)
    a_day_later(w)
    refused("deposit_mismatch", w.look, 25)
    assert w.capacity() == limit and len(w.rows("deposit:")) == 1


def test_a_used_token_an_old_token_another_person_and_changed_values_are_refused(spent):
    w = spent
    deposit(w)
    got = w.look(25)
    values = got["values"]
    assert sorted(values) == OWNER_CONFIRM["recordDeposit"]["values"]
    for change in ({"depositNano": str(30 * USD)}, {"balanceNano": "1"}, {"countedNano": str(900 * USD)}, {"obsGen": values["obsGen"] - 1}):
        refused("confirm_mismatch", w.confirm, 25, got, token=w.token("recordDeposit", got["objects"], {**values, **change}))
    refused("confirm_mismatch", w.confirm, 25, got, token=w.token("recordDeposit", ["another"], values))
    refused("owner_required", w.confirm, 25, got, token=w.token("recordDeposit", got["objects"], values, oid=str(uuid.uuid4())))
    refused("role_denied", w.ledger.record_deposit, w.collector, w.token("recordDeposit", got["objects"], values),
            operation_id=w.op(), deposit_nano=25 * USD, obs_gen=values["obsGen"])
    refused("invalid_request", w.ledger.record_deposit, w.api, w.token("recordDeposit", got["objects"], values),
            operation_id=w.op(), deposit_nano=25 * USD)                 # it must name the reading the owner saw
    assert untouched(w)


def test_only_an_owner_of_the_ledger_is_shown_the_terms(spent):
    w = spent
    deposit(w)
    for viewer in (None, "", str(uuid.uuid4())):
        refused("owner_required", w.look, 25, viewer=viewer)


@pytest.mark.parametrize("nano,code", [(0, "invalid_request"), (-5, "invalid_request"), (True, "invalid_request"), ("25", "invalid_request"),
                                       (10 ** 18, "invalid_request"), (999_999_999, "deposit_too_small")])
def test_a_malformed_amount_is_refused(spent, nano, code):
    w = spent
    deposit(w)
    refused(code, w.ledger.owner_preview, w.api, command="record_deposit", args={"deposit_nano": nano}, viewer=OWNER_OID)


def test_a_collector_write_between_the_check_and_the_commit_loses_the_etag_race(spent):
    w = spent
    deposit(w)
    got, real, seen = w.look(25), w.ledger._settled_evidence, []

    def raced(acct, cur, *, gen=None):
        out = real(acct, cur, gen=gen)
        if not seen:
            seen.append(1)
            w.run()                                                     # a whole run commits in between
        return out
    w.ledger._settled_evidence = raced
    with pytest.raises(LedgerConflict):
        w.confirm(25, got, op="op-r")
    assert untouched(w)
    w.confirm(25, got, op="op-r")                                       # nothing was written: the same step again
    assert len(w.rows("deposit:")) == 1 and w.capacity() == 34_750_000_000


def test_the_reading_the_owner_saw_may_be_a_few_runs_old_but_not_more(spent):
    w = spent
    deposit(w)
    got = w.look(25)
    w.run(minutes=11)
    refused("deposit_unproven", w.confirm, 25, got)
    got = w.look(25)
    w.run(minutes=5)
    w.confirm(25, got)


# ------------------------------------------------------------------ the balance must show exactly that deposit
def test_the_balance_must_be_steady_for_five_minutes(spent):
    w = spent
    w.nano += 25 * USD
    for minute in range(1, 6):
        w.run()
        refused("deposit_unproven", w.look, 25)
    w.run()
    w.confirm(25)


@pytest.mark.parametrize("usd,good", [(25, True), (24.96, True), (25.04, True), (24.9, False), (25.1, False), (20, False), (30, False), (250, False)])
def test_the_amount_must_match_and_never_counts_more_than_is_there(spent, usd, good):
    w = spent
    deposit(w)
    if not good:
        refused("deposit_mismatch", w.look, usd)
        return
    w.confirm(usd)
    assert w.capacity() == min(36_750_000_000, 11_750_000_000 + int(usd * USD)) - 2 * USD


def test_a_deposit_that_is_not_there_yet_is_refused(spent):
    w = spent
    w.run(minutes=6)
    refused("deposit_mismatch", w.look, 25)


@pytest.mark.parametrize("after", [False, True])
def test_credit_that_was_reversed_and_then_an_old_balance_shown_again_raises_nothing(spent, after):
    """Review round 3, H1: a deposit, seen and reversed; then Fal shows the old higher balance again, steadily.
    ``after``: the same after an earlier deposit was confirmed."""
    w = spent
    if after:
        deposit(w)
        w.confirm(25)
    limit = w.capacity()
    deposit(w, 25)                                                      # seen for six minutes, never confirmed
    w.nano -= 25 * USD
    w.run(minutes=3)                                                    # reversed; the lowest balance is the true one
    w.run(minutes=9, balance=w.nano + 25 * USD)                         # the old balance again
    refused("deposit_unconfirmed", w.build, "r1", 24 if after else 22)
    assert w.capacity() == limit and len(w.rows("deposit:")) == int(after)


def test_a_confirmed_deposit_that_is_reversed_lowers_the_limit_at_once_and_for_good(spent):
    w = spent
    deposit(w)
    w.confirm(25)
    w.nano -= 25 * USD
    w.run()
    assert w.capacity() == w.nano - 2 * USD
    w.run(minutes=9, balance=w.nano + 25 * USD)                         # the old balance again changes nothing
    assert w.capacity() == w.nano - 2 * USD
    w.run(minutes=1)
    deposit(w, 5)                                                       # the next real deposit starts from what is there
    refused("deposit_mismatch", w.look, 30)
    w.confirm(5)
    assert w.capacity() == w.nano - 2 * USD == 14_750_000_000


@pytest.mark.parametrize("lag", [0.75, 1, 2, 5.25, 8.25])
def test_a_balance_that_lags_its_bills_is_no_deposit(lag):
    """Review rounds 1 and 2, H1. Bills are on record, Fal's balance does not show them, however long."""
    w = Money()
    w.hidden = int(lag * USD)
    w.film("f1", 8)
    w.film("f2", 3)
    for _ in range(2):
        w.run(minutes=9)
        for usd in {lag, 25} - {0.75}:
            refused("deposit_mismatch", w.look, usd)                    # even if the owner is mistaken
        a_day_later(w)
    assert summary(w)["unconfirmedNano"] == "0" and untouched(w)


def test_a_deposit_beside_a_lagging_balance_waits_until_every_bill_is_in_it():
    w = Money()
    w.hidden = 3 * USD                                                  # $3 of the $8.25 billed is not in the balance yet
    w.film("f1", 8)
    w.film("f2", 3)
    deposit(w)
    refused("deposit_mismatch", w.look, 25)
    w.hidden = 0                                                        # the lowest reading never saw those bills
    w.run(minutes=7)
    w.confirm(25)
    assert w.capacity() == w.nano - 2 * USD == 34_750_000_000


@pytest.mark.parametrize("seed", range(60))
def test_the_limit_never_passes_the_money_that_is_really_there(seed):
    """Random deposits, reversals, films, and balances that miss bills of any age. ``w.nano`` is the truth. The owner
    confirms what was really added, and also tries again with amounts already confirmed or reversed."""
    import random
    rnd, w, films, added, past = random.Random(seed), Money(40), 0, 0, []
    for step in range(16):
        act = rnd.choice(["film", "deposit", "deposit", "reverse", "lag", "settle", "day"])
        if act == "film" and w.capacity() >= 3 * USD:
            films += 1
            w.film(f"f{films}", rnd.choice([1, 2]))
        elif act == "deposit":
            usd = rnd.choice([1, 5, 25])
            w.nano += usd * USD
            added += usd
        elif act == "reverse" and added:
            w.run(minutes=2)
            w.nano -= added * USD
            past.append(added)
            added = 0
            w.run(minutes=2)
        elif act == "lag":                                              # an amount no deposit has
            w.hidden = min(rnd.choice([0.75, 1.5, 3.75]) * USD, 750_000_000 * len(w.billed))
            w.hidden = int(w.hidden)
        elif act in ("settle", "day"):
            w.hidden = 0
            if act == "day":
                a_day_later(w)
        w.run(minutes=7)
        for usd in past[-2:] + ([added] if added else []):
            if usd != added and added:
                continue                                                # a wrong statement about real money is covered above
            try:
                w.confirm(usd)
            except LedgerRefused as e:
                assert str(e) in ("deposit_mismatch", "deposit_unproven")
            else:
                assert usd == added, (step, act, usd, added)
                past.append(added)
                added = 0
        assert w.capacity() <= w.nano - 2 * USD, (step, act)


def test_expired_credit_and_other_spending_are_not_given_back(spent):
    w = spent
    w.nano -= 4 * USD                                                   # credit expired, or someone else spent it
    w.run(minutes=2)
    deposit(w, 25)
    refused("deposit_mismatch", w.look, 29)
    w.confirm(25)
    assert w.capacity() == w.nano - 2 * USD == 30_750_000_000


def test_a_late_bill_restarts_the_wait(spent):
    w = spent
    w.nano += 25 * USD
    w.run(minutes=4)
    w.bill(w.requests[0], 0, row="r2", cost=250_000_000)                # an extra row for an old request
    w.nano -= 250_000_000
    w.run(minutes=2)
    refused("deposit_unproven", w.look, 25)
    w.run(minutes=4)
    w.confirm(25)
    assert w.capacity() == w.nano - 2 * USD == 34_500_000_000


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
    got = w.look(25)
    FAULTS[fault](w)
    with pytest.raises(LedgerRefused) as e:
        w.confirm(25, got)
    assert str(e.value) == "deposit_unproven" and untouched(w)
    refused("deposit_unproven", w.look, 25)


def test_the_run_still_going_is_tolerated_once(spent):
    w = spent
    deposit(w)
    w.run(recon=False, tick=False)                                      # its balance is in, its lists are not
    got = w.look(25)
    assert got["values"]["obsGen"] == w.gen - 1
    w.confirm(25, got)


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
def test_a_newer_unfinished_run_that_disagrees_blocks_the_older_one(spent, what):      # review round 1, H2
    w = spent
    deposit(w)
    got = w.look(25)
    NEWER[what](w)
    refused("deposit_unproven", w.confirm, 25, got)
    assert untouched(w)


@pytest.mark.parametrize("seconds,good", [(60, True), (150, True), (151, False), (360, False)])
def test_the_steady_readings_must_be_close_together(spent, seconds, good):              # review round 1, H2
    w = spent
    w.nano += 25 * USD
    for _ in range(max(2, 420 // seconds + 1)):
        w.clock.step(seconds=seconds - 60)
        w.run()
    if good:
        w.confirm(25)
    else:
        refused("deposit_unproven", w.look, 25)


def test_reordered_or_repeated_rows_change_nothing(spent):
    w = spent
    deposit(w)
    first = w.look(25)
    old = dict(w.table.rows[(w.ledger.pk, f"ev:obs:e{w.epoch:010d}-g{w.gen - 2:012d}")])
    row = {k: old[k] for k in ("gen", "ok", "accountFp", "env", "currency", "balanceNano", "receivedAt", "prices")}
    assert w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=[
        {"kind": "obs", "key": f"e{w.epoch:010d}-g{w.gen - 2:012d}", **row}])["recorded"] == 0
    assert w.look(25) == first


def test_a_conflicting_repeat_of_a_reading_stops_everything(spent):
    w = spent
    deposit(w)
    got = w.look(25)
    w.publish(w.obs_row(str(999 * USD), w.prices(), gen=w.gen))
    refused("deposit_unproven", w.confirm, 25, got)
    assert untouched(w)


# ------------------------------------------------------------------ open work, stop and resume
def test_no_deposit_is_counted_while_anything_is_open(spent):
    w = spent
    deposit(w)
    ok = lambda: w.ledger._settled_evidence(w.acct(), w.ledger._state(w.acct())[0])
    good = ok()
    assert good is not None
    key = (w.ledger.pk, "account")
    for change in ({"unmatchedNano": "1"}, {"exposureNano": "1"}, {"freezeId": "f"},
                   {"lvFence": json.dumps({"approvalId": "x", "since": "t"})}):
        keep = dict(w.table.rows[key])
        w.table.rows[key].update(change)
        assert ok() is None, change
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
        assert ok() is None, row
        del w.table.rows[(pk, row["RowKey"])]
    assert ok() == good


def test_an_unfinished_plan_blocks_and_a_failed_unbilled_shot_does_not(spent):
    w = spent
    w.build("r0", 1)
    lane = w.worker()
    deposit(w)
    refused("deposit_unproven", w.look, 25)                             # fence and hold
    w.shot(lane, "item:r0:000", cost=0, code=500)
    w.ledger.close_stalled(w.settle, approval_id="r0")
    w.run()
    w.ledger.release_fence(w.settle)
    w.run(minutes=5)
    w.confirm(25)


def test_a_finished_request_with_no_bill_blocks(spent):
    w = spent
    deposit(w)
    key = next(k for k in w.table.rows if k[1].startswith("ev:bill:"))
    del w.table.rows[key]
    w.billed.remove(key[1].split(":")[2])
    w.run()
    refused("deposit_unproven", w.look, 25)


def test_a_stopped_ledger_takes_the_deposit_and_then_resumes_by_its_unchanged_rule(spent):
    w = spent
    w.film("r0", 1)                                                     # usable is now $0: below the reserve
    w.stop()
    w.run(minutes=6)
    kept = json.loads(w.ledger._activation(w.acct())["effective"])
    deposit(w)
    refused("insufficient_capacity", w.resume, effective=kept)          # the money alone does not resume it
    before = w.acct()["stopVersion"]
    w.run()
    w.confirm(25)
    a = w.acct()
    assert a["admissionStopped"] is True and a["dispatchStopped"] is True and a["stopVersion"] == before   # no stop moved
    shown = w.show("r1", 2)
    refused("admission_stopped", w.press, shown)
    w.ledger.decline_build(w.api, approval_id="r1")
    w.resume(effective=kept)
    w.run()
    w.build("r2", 2)


# ------------------------------------------------------------------ the account summary (read account, view summary)
def summary(w, project="p1"):
    got = w.ledger.account_summary(w.api, project=project, viewer=OWNER_OID)
    assert wire_schema.shape_ok(CONTRACT["accountSummary"], got), got
    return got


def test_the_summary_explains_the_refusal_and_the_deposit(spent):
    w = spent
    shown = w.show("r1", 2)
    s = summary(w)
    assert (s["evidence"], s["balanceNano"], s["baselineNano"], s["checkpointNano"], s["lowestNano"]) == (
        "fresh", str(11_750_000_000), str(20 * USD), None, str(11_750_000_000))
    assert (s["postedNano"], s["billedNano"], s["heldNano"], s["unmatchedNano"], s["reserveNano"]) == (
        str(16_500_000_000), str(8_250_000_000), "0", "0", str(2 * USD))
    assert (s["capacityNano"], s["limitedBy"], s["unconfirmedNano"], s["depositReady"]) == (str(1_500_000_000), "funding", "0", False)
    assert (s["quoteId"], s["quoteMaxNano"], s["quoteShortNano"], s["quoteReason"], s["quoteDepositNano"]) == (
        "r1", str(3 * USD), str(1_500_000_000), "funding_limit_reached", str(USD))
    deposit(w, minutes=1)
    s = summary(w)
    assert (s["unconfirmedNano"], s["depositReady"], s["capacityNano"], s["quoteReason"], s["quoteDepositNano"]) == (
        str(25 * USD), False, str(1_500_000_000), "deposit_unconfirmed", None)
    w.run(minutes=5)
    assert summary(w)["depositReady"] is True
    w.confirm(25)
    s = summary(w)                                                      # the same quote fits now, with no new preview
    assert (s["checkpointNano"], s["unconfirmedNano"], s["capacityNano"], s["quoteReason"], s["quoteShortNano"]) == (
        str(36_750_000_000), "0", str(34_750_000_000), None, "0")
    w.press(shown)
    s = summary(w)
    assert (s["postedSinceNano"], s["heldNano"], s["capacityNano"], s["planOpen"], s["quoteId"]) == (
        "0", str(3 * USD), str(31_750_000_000), True, None)
    assert s["postedNano"] == str(16_500_000_000) and s["baselineNano"] == str(20 * USD)


@pytest.mark.parametrize("shots", [2, 9, 24])
def test_the_deposit_the_summary_asks_for_is_exactly_enough(spent, shots):
    w = spent
    w.show("r1", shots)
    need = int(summary(w)["quoteDepositNano"])
    assert need == max(USD, shots * 1_500_000_000 + 2 * USD - 11_750_000_000)
    w.nano += need - (5 * USD if need > 6 * USD else 0)
    w.run(minutes=7)
    if need > 6 * USD:                                                  # part of it is there: only the rest is asked for
        s = summary(w)
        assert (s["quoteReason"], s["quoteDepositNano"]) == ("insufficient_capacity", str(5 * USD))
        w.nano += 5 * USD
        w.run(minutes=7)
    assert (summary(w)["quoteReason"], summary(w)["quoteDepositNano"]) == ("deposit_unconfirmed", None)
    w.confirm(need / USD)
    assert summary(w)["quoteReason"] is None
    w.ledger.decline_build(w.api, approval_id="r1")
    w.build("r3", shots)


def test_no_deposit_is_suggested_from_a_missing_or_old_balance(spent):                  # review round 3, Medium
    w = spent
    w.show("r1", 2)
    w.clock.step(minutes=11)
    s = summary(w)
    assert (s["evidence"], s["quoteReason"], s["quoteDepositNano"]) == ("stale", "funding_limit_reached", None)
    w.new_epoch()
    s = summary(w)
    assert (s["evidence"], s["quoteReason"], s["quoteDepositNano"], s["unconfirmedNano"]) == (
        "unavailable", "insufficient_capacity", None, "0")


@pytest.mark.parametrize("shots", [1, 2, 22, 23, 24])
@pytest.mark.parametrize("money", ["none", "added", "confirmed"])
def test_the_summary_and_the_approval_always_agree(spent, shots, money):
    w = spent
    if money != "none":
        deposit(w)
    if money == "confirmed":
        w.confirm(25)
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
    w.show("r1", 2)
    other = summary(w, "p2")
    assert [other[k] for k in ("quoteId", "quoteMaxNano", "quoteShortNano", "quoteReason", "quoteDepositNano")] == [None] * 5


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
    assert s["balanceNano"] == str(w.nano) and s["collectorGeneration"] == w.gen and s["unconfirmedNano"] == str(30 * USD)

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
        w.look(25)
    assert json.dumps([[k, dict(v)] for k, v in sorted(w.table.rows.items())], default=str) == before
    assert dict(w.table.versions) == versions


def test_an_older_writer_that_ignores_the_deposit_is_only_stricter(spent):
    w = spent
    deposit(w)
    w.confirm(25)
    w.build("r1", 2)
    a = w.acct()
    old = min(int(a["baselineNano"]) - int(a["postedNano"]), int(a["providerLowNano"])) - int(a["exposureNano"]) - 2 * USD
    assert old < w.capacity()
