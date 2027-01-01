"""R188, R168.08: held, booked and billed of every shot, apart, from approval to the last bill, and through the gateway's own shape."""
import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[2] / "gateway"))               # GitHub's run has only the backend on its path

import copy
import json

import pytest

import long_video_money as lvm
from studio_durable_gateway import app as gateway, money
from r53_synthetic import OTHER_H, OWNER_H, PROJECT
from test_r53_acceptance import make, pytestmark, seen, settled, start, until  # noqa: F401

USD = 10**9


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("STUDIO_MONEY_APART", "1")


def read(s, quote_id, headers=OWNER_H):
    got = s.api.get(s.url(f"quotes/{quote_id}/money"), headers=headers)
    if got.status_code != 200:
        return got.status_code
    assert got.headers["cache-control"] == "private, no-store"
    return money.read(got.json(), PROJECT)


def totals(d):
    return tuple(int(d[k]) for k in money.AMOUNTS)


def test_every_amount_stays_in_its_own_column_from_approval_to_the_last_bill(make, on):   # noqa: F811
    s = make(shots=3, seconds=5)
    quote_id, hold = start(s)
    most = int(hold["values"]["maxChargeNano"])
    d = read(s, quote_id)
    assert totals(d) == (most, 0, 0) and {x["state"] for x in d["shots"]} == {"held"} and d["max_nano"] == str(most)
    words = set()
    for _ in range(60):
        s.minutes(1)
        d, b = read(s, quote_id), seen(s, quote_id)
        held, booked, billed = totals(d)
        acct = s.w.acct()
        assert (held, booked) == (int(acct["exposureNano"]), int(acct["postedNano"])) and held + booked == most     # nothing lost, nothing twice
        assert (held, billed) == (int(b["held_nano"]), int(b["charged_nano"])) and billed <= booked
        for x in d["shots"]:
            words.add(x["state"])
            assert x["state"] != "settled" or (x["held_nano"] == "0" and int(x["billed_nano"]) > 0)
        if not b["settling"]:
            break
    settled(s, quote_id)
    d = read(s, quote_id)
    assert {"held", "pending", "settled"} <= words and {x["state"] for x in d["shots"]} == {"settled"}
    held, booked, billed = totals(d)
    assert held == 0 and booked == most and billed == sum(s.fal.cost(r) for r in s.fal.requests) < booked               # Fal billed less


def test_a_lost_answer_is_never_called_billed(make, on):                                    # noqa: F811
    s = make(shots=2, seconds=5)
    quote_id, _ = start(s)
    real = s.fal.post

    def lost(*a, **k):
        real(*a, **k)
        raise TimeoutError()
    s.fal.post = lost
    s.minutes(5)
    d = read(s, quote_id)
    assert d["shots"][0]["state"] == "pending" and d["shots"][0]["billed_nano"] == "0" and d["shots"][1]["state"] == "held"


def test_a_stopped_video_spends_nothing_for_what_was_never_sent(make, on):                  # noqa: F811
    s = make(shots=3)
    quote_id, _ = start(s)
    s.minutes(5)
    s.api.post(s.url(f"quotes/{quote_id}/cancel"), headers=OWNER_H)
    settled(s, quote_id, 45)
    assert [x["state"] for x in read(s, quote_id)["shots"]] == ["settled", "none", "none"]


@pytest.mark.parametrize("state,held,booked,billed,sent,conflict,want", [
    ("admitted", 5, 0, 0, False, False, "held"), ("admitted", 5, 0, 0, True, False, "pending"), ("admitted", 2, 3, 3, True, False, "pending"),
    ("admitted", 0, 5, 5, True, False, "pending"), ("paused_price", 0, 5, 5, True, False, "pending"),       # billed in full, and still open
    ("admitted", 0, 0, 0, False, False, "review"), ("final", 0, 5, 3, True, False, "settled"), ("final", 0, 5, 0, True, False, "booked"),
    ("unresolved", 0, 5, 3, True, False, "booked"), ("unresolved", 0, 0, 0, True, False, "none"), ("released", 0, 0, 0, False, False, "none"),
    ("final", 0, 5, 5, True, True, "review")])
def test_one_word_for_each_state(state, held, booked, billed, sent, conflict, want):
    assert lvm.word({"state": state, "holdNano": str(held), "postedNano": str(booked), "billedNano": str(billed), "sent": sent, "conflict": conflict}) == want


def test_settled_follows_the_ledgers_own_words():
    import fal_capacity_ledger as fcl
    assert (lvm.FINAL, lvm.UNRESOLVED, lvm.RELEASED) == (fcl.FINAL, fcl.UNRESOLVED, fcl.RELEASED)


def test_the_gateway_takes_only_the_video_that_was_asked_for(make, on):                     # noqa: F811
    s = make(shots=1)
    quote_id, _ = start(s)
    doc = read(s, quote_id)
    money.read(doc, PROJECT, quote_id)
    with pytest.raises(ValueError):
        money.read(doc, PROJECT, "00000000-0000-4000-8000-00000000dead")


def test_only_the_owner_only_after_an_approval_and_only_switched_on(make, monkeypatch):    # noqa: F811
    s = make(shots=1)
    s.collector()
    q = s.quote()["quote_id"]
    for value in (None, "0", "", "true"):
        monkeypatch.delenv("STUDIO_MONEY_APART", raising=False) if value is None else monkeypatch.setenv("STUDIO_MONEY_APART", value)
        assert read(s, q) == 404
    monkeypatch.setenv("STUDIO_MONEY_APART", "1")
    assert read(s, q) == 404                                                                 # priced, not approved
    quote_id, _ = start(s)
    assert read(s, quote_id, {}) == 401 and read(s, quote_id, OTHER_H) == 403
    assert read(s, "00000000-0000-4000-8000-00000000dead") in (404, 422)
    b = s.status(quote_id).json()
    assert set(b) == {"quote_id", "project_id", "as_of", "phase", "reason", "shot", "shots", "shot_count", "max_charge_nano", "charged_nano",
                      "held_nano", "approved_at", "closed_at", "cutoff", "settling", "stopped", "film", "sound", "finished_at"}   # unchanged


def document():
    row = {"held_nano": "1", "booked_nano": "2", "billed_nano": "1"}
    return {"quote_id": "00000000-0000-4000-8000-000000000001", "project_id": PROJECT, "as_of": "2027-01-01T00:00:00+00:00", "max_nano": "6",
            "held_nano": "2", "booked_nano": "4", "billed_nano": "2", "shots": [{"position": i, "state": "pending", **row} for i in (1, 2)]}


@pytest.mark.parametrize("path,value", [(("extra",), 1), (("held_nano",), "3"), (("held_nano",), 2), (("as_of",), "now"), (("as_of",), "2027-01-01T00:00:00"),
    (("project_id",), "x"), (("shots",), []), (("shots", 0, "position"), 2), (("shots", 0, "state"), "paid"), (("shots", 0, "prompt"), "x"), (("shots", 1, "billed_nano"), "-1")])
def test_the_gateway_lets_only_exact_amounts_through(path, value):
    assert money.read(document(), PROJECT)
    bad = at = copy.deepcopy(document())
    for k in path[:-1]:
        at = at[k]
    at[path[-1]] = value
    with pytest.raises((ValueError, KeyError, TypeError)):
        money.read(bad, PROJECT)


def test_the_words_agree_everywhere():
    from pathlib import Path
    studio = (Path(__file__).resolve().parents[2] / "frontend/src/moneyApart.mjs").read_text()
    block = studio.split("MONEY_WORDS = Object.freeze({")[1].split("})")[0]
    import re
    assert sorted(re.findall(r"(\w+): '", block)) == sorted(money.STATES)
    assert money.ROUTE.pattern.fullmatch(f"/projects/{PROJECT}/long-video/quotes/{document()['quote_id']}/money") and json.dumps(document())
    assert gateway.money is money
