"""Release 5.4.1: the collector keeps working after the 102nd request, and with more shapes than today.

Offline. The same tests run against real Azure Tables semantics with the r184_azurite_plugin."""
import json
import uuid

import pytest

import test_r184_capacity_ledger as base
from test_r184_capacity_ledger import ACCOUNT, ENV
from test_r184_protocol_v3 import V3World, code
from fal_capacity_ledger import (EVIDENCE_SCHEMA, MAX_EVIDENCE_STR, MAX_EVIDENCE_STR_BY_FIELD, Ledger, LedgerRefused,
                                 spec_digest)
from ledger_collector import batches

TABLES_TEXT = 32_768            # characters Azure Tables holds in one text property (64 KiB of UTF-16)


@pytest.fixture
def w():
    return V3World()


def ids(n):
    return sorted(str(uuid.uuid4()) for _ in range(n))


def tick(w, requests, bills=None, prices=None):
    """One collector run as it travels: balance, reconciliation and the closing row in one batch."""
    w.clock.step(minutes=1)
    w.ledger.collector_claim(w.collector, expected=w.claim)
    w.gen += 1
    prices = prices if prices is not None else {base.SHAPE: {
        "unit": "second", "unitPrice": "0.1", "specDigest": base.SPEC_DIGEST, "estimateNano": 1_500_000_000}}
    now = w.clock().isoformat()
    common = {"accountFp": ACCOUNT, "env": ENV}
    rows = [{"kind": "obs", "key": f"e{w.epoch:010d}-g{w.gen:012d}", "gen": w.gen, "ok": True, "currency": "USD",
             "balanceNano": str(w.current_balance() * base.USD), "receivedAt": now,
             "prices": json.dumps(prices, sort_keys=True), **common},
            {"kind": "recon", "key": f"r-{w.epoch}-g{w.gen}", "epoch": w.epoch, "gen": w.gen,
             "windowStart": w.acct()["baselineAt"], "windowEnd": now, "readStatus": "read",
             "requestIds": json.dumps(requests), "billedIds": json.dumps(requests if bills is None else bills), **common},
            {"kind": "tick", "key": f"d-{w.epoch}-g{w.gen}", "epoch": w.epoch, "gen": w.gen, "tagsRead": True,
             "tagWindowStart": w.acct()["baselineAt"], "tagWindowEnd": now, **common}]
    assert len(batches(rows, epoch=w.epoch)) == 1                 # the real collector's own splitting
    try:
        return w.ledger.publish_evidence(w.collector, epoch=w.epoch, rows=rows, claim=w.claim)
    except LedgerRefused:
        w.gen -= 1
        raise


@pytest.mark.parametrize("n", [0, 21, 102, 103, 500, 800])
def test_a_run_with_this_many_requests_is_recorded_whole(w, n):
    want = ids(n)
    before = int(w.acct()["lastObsGeneration"])
    assert tick(w, want) == {"recorded": 3, "faults": []}
    acct, row = w.acct(), w.row(f"ev:recon:r-{w.epoch}-g{w.gen}")
    assert int(acct["lastObsGeneration"]) == before + 1 and acct["lastObsReceivedAt"] == w.clock().isoformat()
    assert json.loads(row["requestIds"]) == want == json.loads(row["billedIds"])          # nothing cut off
    assert w.row(f"ev:tick:d-{w.epoch}-g{w.gen}")["committedAt"]


@pytest.mark.parametrize("requests,bills", [(801, 0), (0, 801)])
def test_one_id_too_many_is_still_refused_whole_and_never_cut(w, requests, bills):
    before = dict(w.acct())
    with pytest.raises(LedgerRefused) as e:
        tick(w, ids(requests), ids(bills))
    assert code(e) == "evidence_invalid"
    after = w.acct()
    assert (after["lastObsGeneration"], after["lastObsReceivedAt"]) == (before["lastObsGeneration"], before["lastObsReceivedAt"])
    assert not [r for r in w.ledger._rows("ev:recon:") if int(r["gen"]) == w.gen + 1 and int(r["epoch"]) == w.epoch]
    assert tick(w, ids(800)) == {"recorded": 3, "faults": []}                             # the next good run is accepted


@pytest.mark.parametrize("unknown", [0, 1, 500])
def test_the_ledger_still_judges_every_id_of_a_long_list(w, unknown):
    """More room changes no gate: one unknown request in a list blocks Resume, and an empty list does not."""
    w.stop()
    ch = w.challenge("reverify")
    w.attest(ch)
    snap = w.ledger.challenge_snapshot(w.acct(), ch["challengeId"])
    assert tick(w, ids(unknown)) == {"recorded": 3, "faults": []}
    acct = w.acct()
    values = {"stopVersion": int(acct["stopVersion"]), "activationId": w.ledger._activation(acct)["RowKey"],
              "challengeId": ch["challengeId"], "evidenceDigest": snap["evidenceDigest"]}
    if not unknown:
        w.owner("resume", "resume", ["account"], values, challenge_id=ch["challengeId"])
        assert w.acct()["admissionStopped"] is False
        return
    with pytest.raises(LedgerRefused) as e:
        w.owner("resume", "resume", ["account"], values, challenge_id=ch["challengeId"])
    assert code(e) == "evidence_incomplete"


def shapes_and_prices(n):
    shapes, prices = dict(base.SPEC), {}
    one = base.SPEC[base.SHAPE]
    for i in range(n):
        shapes[f"happywan-ref-1080p-{i:03d}s"] = one
    for name in shapes:
        prices[name] = {"unit": "second", "unitPrice": "0.123456", "specDigest": spec_digest(one), "estimateNano": 1_500_000_000}
    return shapes, prices


@pytest.mark.parametrize("n", [21, 22, 23, 24, 60, 84])
def test_more_shapes_than_today_are_priced(w, n):
    shapes, prices = shapes_and_prices(n)
    w.ledger = Ledger(w.table, account=ACCOUNT, environment=ENV, clock=w.clock, shapes=shapes, owner_oids=[base.OWNER],
                      tag_secret=b"k")
    assert tick(w, ids(3), prices=prices)["recorded"] == 3
    stored = w.acct()["prices"]
    assert set(json.loads(stored)) >= set(prices) and len(stored) < TABLES_TEXT


def test_the_shapes_this_release_configures_leave_room():
    from ledger_studio import happywan_shapes, pilot_shapes
    shapes = {**happywan_shapes("https://studio.example"), **pilot_shapes()}
    row = {"unit": "second", "unitPrice": "0.123456", "specDigest": "f" * 64, "estimateNano": 15_000_000_000}
    used = len(json.dumps({k: row for k in shapes}, sort_keys=True))
    assert len(shapes) == 22 and used * 2 < MAX_EVIDENCE_STR_BY_FIELD["obs"]["prices"]


def test_only_those_three_fields_have_more_room(w):
    assert {(k, f) for k, v in MAX_EVIDENCE_STR_BY_FIELD.items() for f in v} == \
        {("recon", "requestIds"), ("recon", "billedIds"), ("obs", "prices")}
    for kind, fields in MAX_EVIDENCE_STR_BY_FIELD.items():
        for f, limit in fields.items():
            assert EVIDENCE_SCHEMA[kind][f] is str and MAX_EVIDENCE_STR < limit < TABLES_TEXT
    long = "x" * (MAX_EVIDENCE_STR + 1)
    for field in ("windowStart", "windowEnd"):
        row = {"kind": "recon", "key": f"r-{w.epoch}-g{w.gen + 1}", "epoch": w.epoch, "gen": w.gen + 1, "windowStart": "a",
               "windowEnd": "b", "readStatus": "read", "requestIds": "[]", "billedIds": "[]", "accountFp": ACCOUNT, "env": ENV}
        with pytest.raises(LedgerRefused) as e:
            w.ledger.publish_evidence(w.collector, epoch=w.epoch, rows=[{**row, field: long}], claim=w.claim)
        assert code(e) == "evidence_invalid"
