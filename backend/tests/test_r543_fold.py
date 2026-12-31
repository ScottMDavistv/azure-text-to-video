"""Release 5.4.3: a look at the money reads only the balance readings that are not folded yet.

Offline. ``old_fold`` is the rule of 5.4.2, word for word: every reading ever stored, of every epoch, sorted out here."""
import json
import random
import re
from datetime import timedelta

import pytest

import test_r184_capacity_ledger as base
from fal_capacity_ledger import Ledger


class Counting:
    """The table as the ledger sees it, with the rows that each query brings over the line, chosen by its own filter."""

    def __init__(self, table):
        self.table, self.asked = table, []

    def __getattr__(self, name):
        return getattr(self.table, name)

    def query_entities(self, query_filter):
        first, end = re.search(r"RowKey ge '([^']*)' and RowKey lt '([^']*)'", query_filter).groups()
        got = [r for r in self.table.query_entities(query_filter=query_filter) if first <= r["RowKey"] < end]
        self.asked.append((first, end, len(got)))
        return got


def reading(ledger, epoch, gen, at, **over):
    key = f"e{epoch:010d}-g{gen:012d}"
    return {"PartitionKey": ledger.pk, "RowKey": "ev:obs:" + key, "kind": "obs", "key": key, "gen": gen, "ok": True, "accountFp": base.ACCOUNT, "env": base.ENV,
            "currency": "USD", "balanceNano": str(20 * base.USD), "receivedAt": at.isoformat(), "prices": "{}", **over}


def store(w, row):
    w.table.rows[(row["PartitionKey"], row["RowKey"])] = row
    w.table.versions[(row["PartitionKey"], row["RowKey"])] = 1


def old_fold(ledger, acct, staged):
    """5.4.2 read everything. The rest of the function did not change, so it is given everything here."""
    epoch = int(acct.get("collectorEpoch", 0))
    everything = [r for r in ledger._rows("ev:obs:") + [r for r in staged if r["kind"] == "obs"] if r["key"].startswith(f"e{epoch:010d}-g")]
    whole = type("Whole", (Ledger,), {"_between": lambda self, first, end: everything})
    other = object.__new__(whole)
    other.__dict__.update(ledger.__dict__)
    return Ledger._fold(other, acct)


def test_the_same_result_as_reading_everything_on_random_ledgers():
    w = base.World(balance_usd=20)
    rnd, acct0, changed = random.Random(543), dict(w.ledger.account_row()), 0
    kept = {k: v for k, v in w.table.rows.items() if not k[1].startswith("ev:obs:")}, dict(w.table.versions)
    price = {base.SHAPE: {"unit": "second", "unitPrice": "0.10", "specDigest": base.SPEC_DIGEST, "estimateNano": 1_500_000_000}}
    for n in range(4000):
        w.table.rows, w.table.versions = dict(kept[0]), dict(kept[1])
        epoch, last, staged = rnd.randint(0, 12), rnd.choice([0, 0, 1, 9, 10, 99, 100, 999]), []
        for _ in range(rnd.randint(0, 9)):
            e = rnd.choice([epoch] * 4 + [epoch + 1, max(epoch - 1, 0), epoch * 10])
            row = reading(w.ledger, e, max(1, rnd.choice([last, last + 1, last + 1, last + 2, rnd.randint(1, 1200)])), w.clock() + timedelta(minutes=rnd.randint(-30, 3)),
                          ok=rnd.random() < 0.9, accountFp=rnd.choice([base.ACCOUNT] * 9 + ["another"]), currency=rnd.choice(["USD"] * 9 + ["EUR"]),
                          balanceNano=rnd.choice(["1", str(20 * base.USD), "bad", str(rnd.randint(0, 10**11))]), prices=rnd.choice(["{}", "no", json.dumps(price)]))
            if e == epoch and rnd.random() < 0.3:
                staged.append(row)
            else:
                store(w, row)
        acct = {**acct0, "collectorEpoch": epoch, "lastObsGeneration": last}
        new = w.ledger._fold(acct, staged)
        assert new == old_fold(w.ledger, acct, staged), n
        changed += bool(new)
    assert changed > 1500


@pytest.mark.parametrize("history", [0, 3000])
def test_what_a_publish_reads_does_not_grow_with_history(history):
    w = base.World(balance_usd=20)
    for g in range(1, history + 1):                               # an epoch before, and the folded part of this one
        store(w, reading(w.ledger, 0 if g % 2 else w.epoch + 7, g, w.clock()))
    seen = w.ledger.t = Counting(w.table)
    w.clock.step(minutes=1)
    w.observe(19)
    acct = w.ledger.account_row()
    assert int(acct["lastObsGeneration"]) == w.gen and json.loads(acct["balanceHistory"])[-1][1] == str(19 * base.USD)
    readings = [n for first, _, n in seen.asked if first.startswith("ev:obs:")]
    assert readings and sum(readings) <= 1                        # nothing that was folded before, however much there is
    seen.asked.clear()
    w.ledger._state(w.ledger.account_row())                       # the look that approve, create_intent, mark_sending and the money card take
    assert [n for first, _, n in seen.asked if first.startswith("ev:obs:")] == [0]


def test_the_range_ends_with_its_own_epoch_and_starts_after_the_last_folded_reading():
    w = base.World(balance_usd=20)
    e, g = w.epoch, w.gen
    for epoch, gen in ((e, g), (e, g + 1), (e, g + 2), (e, 10**11), (e + 1, 1), (e * 10, g + 1), (max(e - 1, 0), g + 1)):
        store(w, reading(w.ledger, epoch, gen, w.clock()))
    w.ledger.t = Counting(w.table)
    changes = w.ledger._fold(w.ledger.account_row())
    assert changes["lastObsGeneration"] == 10**11 and changes["obsGap"] is True
    assert w.ledger.t.asked == [(f"ev:obs:e{e:010d}-g{g + 1:012d}", f"ev:obs:e{e:010d}-h", 3)]
