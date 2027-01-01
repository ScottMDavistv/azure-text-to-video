"""Release 5.5, R248: a fresh exact estimate from Fal AND a matching valid price card, before approval and before sending."""
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

import fal_capacity_ledger as L
import ledger_evidence_source as les
import test_r184_capacity_ledger as base
from fal_capacity_ledger import LedgerRefused, price_cards
from r53_synthetic import OWNER_H
from test_r53_acceptance import make, pytestmark, settled, start, until  # noqa: F401

USD = base.USD


def card(clock, usd="0.10", endpoint="alibaba/happy-wan/text-to-video", resolution="720p", checked=-1, days=20, **over):
    at = clock() + timedelta(hours=checked)
    return {"endpoint": endpoint, "resolution": resolution, "aspectRatio": "16:9", "unit": "second", "usdPerUnit": usd,
            "source": "https://fal.ai/models (read by ADMIN)", "checkedAt": at.isoformat(), "expiresAt": (at + timedelta(days=days)).isoformat(), **over}


def cards(*c):
    return price_cards(json.dumps(list(c)))


def switched_on(make, *c, exact=True, estimate=0.10, **kw):
    s = make(shots=2, seconds=5, **kw)
    s.w.ledger.cards = cards(*(c or (card(s.clock),)))
    s.exact, s.estimate = exact, estimate
    shapes, w = s.shapes, s.w

    def observe(balance_usd=None, **_):
        prices = {n: {"unit": "second", "unitPrice": s.price, "specDigest": L.spec_digest(x), "estimateNano": int(Decimal(str(s.estimate)) * x["units"] * USD),
                      **({"exact": True} if s.exact else {})} for n, x in shapes.items()}
        return w.publish(w.obs_row(str(s.balance_nano), json.dumps(prices)))
    w.observe = observe
    s.collector()
    return s


def refused(s, q=None):
    got = s.preview(q or s.quote())
    assert got.status_code == 422 and got.json()["detail"]["code"] == "price_unavailable", got.text
    assert s.money()[1] == 0 and s.fal.posts == 0


def test_both_are_there_the_plan_names_them_and_the_video_is_made(make):
    from studio_durable_gateway import app as gw
    s = switched_on(make)
    q = s.quote()
    hold = s.preview(q).json()
    basis = hold["values"]["prices"]["happywan-720p-5s"]
    assert basis["card"] == next(iter(s.w.ledger.cards.values()))["digest"] and basis["cardUsdPerUnit"] == "0.10"
    assert basis["cardSource"] and basis["cardCheckedAt"] and basis["estimateNano"] == str(USD // 2)
    spec = gw._mutation("POST", s.url(f"quotes/{q['quote_id']}/ledger-preview"), long_video=True, ledger=True)
    got = gw._r184_receipt(spec, hold, {})                             # what ADMIN's page gets, in plain values
    assert got["max_charge_nano"] == str(USD) and got["price_basis"] == [{
        "shots": 2, "endpoint": "alibaba/happy-wan/text-to-video", "resolution": "720p", "unit": "second", "units": 5, "usd_per_unit": "0.10",
        "source": basis["cardSource"], "checked_at": basis["cardCheckedAt"], "expires_at": basis["cardExpiresAt"],
        "estimate_nano": str(USD // 2), "shot_max_nano": str(USD // 2)}]
    for bad in ({"shotMaxNano": "1"}, {"resolution": ""}, {"endpoint": "another/model"}, {"extra": "x"}, {"units": "5"}):
        prices = {k: {**v, **bad} for k, v in hold["values"]["prices"].items()}
        with pytest.raises(ValueError):
            gw._r184_receipt(spec, {**hold, "values": {**hold["values"], "prices": prices}}, {})
    changed = {**hold["values"], "prices": {k: {**v, "shotMaxNano": "1"} for k, v in hold["values"]["prices"].items()}}
    assert L.confirm_hash("approve", s.w.ledger.account, s.w.ledger.env, hold["objects"], changed) != hold["confirm"]
    s.collector()                                                      # a newer reading of the same price changes nothing
    assert s.build(q, hold).json()["state"] == "approved"
    item = s.w.row(f"item:{q['quote_id']}:000")
    assert item["priceCard"] == basis["card"] and item["estimateNano"] == str(USD // 2) and item["estimateAt"]
    assert until(s, q["quote_id"], ("ready", "failed", "stopped"), 240)["phase"] == "ready"


def test_a_dearer_720p_with_the_same_endpoint_rate_is_refused(make):
    s = switched_on(make, estimate=0.12)                               # the audit's case, seen by the estimate
    refused(s)
    s.exact, s.estimate = False, 0.10                                  # and without an estimate nothing is guessed
    s.collector()
    refused(s)


@pytest.mark.parametrize("bad", [
    dict(resolution="1080p"), dict(endpoint="wan/v2.6/text-to-video"), dict(aspectRatio="9:16"), dict(unit="video"), dict(usd="0.09"),
    dict(checked=2), dict(checked=-50, days=2)])
def test_a_card_that_does_not_fit_or_is_not_valid_now_prices_nothing(make, bad):
    s = make(shots=2, seconds=5)
    refused(switched_on(lambda **_: s, card(s.clock, **bad)))


def test_a_higher_rate_in_fals_list_is_refused(make):
    s = switched_on(make)
    s.price = "0.12"
    s.collector()
    refused(s)


def approved(make):
    s = switched_on(make)
    q = s.quote()
    assert s.build(q, s.preview(q).json()).json()["state"] == "approved"
    return s, q


@pytest.mark.parametrize("change, left", [
    ("no estimate", "admitted"), ("no card", "admitted"), ("expired", "admitted"), ("dearer estimate", "admitted"), ("another card", "admitted")])
def test_what_changes_before_the_send_stops_it(make, change, left):
    s, q = approved(make)
    if change == "no estimate":
        s.exact = False
    elif change == "dearer estimate":
        s.estimate = 0.12
    elif change == "no card":
        s.w.ledger.cards = cards(card(s.clock, resolution="480p"))
    elif change == "expired":
        s.w.ledger.cards = {k: {**v, "expiresAt": s.clock().isoformat()} for k, v in s.w.ledger.cards.items()}
    else:
        s.w.ledger.cards = cards(card(s.clock, usd="0.11"))
    s.collector()
    s.lane()
    assert s.fal.posts == 0 and s.w.row(f"item:{q['quote_id']}:000")["state"] == left


def test_a_card_that_changes_between_attempt_and_send_gives_price_changed(make):
    s, q = approved(make)
    real = s.w.ledger.create_intent

    def then_another_card(*a, **k):
        out = real(*a, **k)
        s.w.ledger.cards = cards(card(s.clock, usd="0.11"))
        return out
    s.w.ledger.create_intent = then_another_card
    s.lane()
    assert s.fal.posts == 0 and s.w.row(f"item:{q['quote_id']}:000")["state"] == "paused_price"


def test_a_bill_above_the_approved_maximum_stops_the_shape_until_a_newer_card_covers_it(make):
    s, q = approved(make)
    s.fal.price = 120_000_000
    until(s, q["quote_id"], ("failed", "stopped"), 60)
    a = s.w.acct()
    stop = json.loads(a["stoppedShapes"])["happywan-720p-5s"]
    assert a["dispatchStopped"] and a["admissionStopped"] and stop["billedNano"] == str(600_000_000) and stop["maxChargeNano"] == str(USD // 2)
    assert int(a["postedNano"]) >= 600_000_000                         # posted in full, never approved afterwards
    led = s.w.ledger

    def priced():
        cur, _ = led._state(led.account_row())
        return led._price(cur, "happywan-720p-5s", L.PRICE_FRESH_INTENT) is not None
    s.collector()
    assert not priced()
    led.cards = cards(card(s.clock, checked=-1, usd="0.12"))           # checked before the bill: lifts nothing
    assert not priced()
    s.w.clock.step(seconds=30)
    led.cards = cards(card(s.clock, checked=0))                        # newer, but below what was billed
    assert not priced()
    led.cards = None                                                   # the way back takes the cards away, never the stop
    assert not priced() and led._price(led._state(led.account_row())[0], "happywan-720p-10s", L.PRICE_FRESH_INTENT) is not None
    led.cards = cards(card(s.clock, checked=0, usd="0.12"))
    assert priced()


def test_switched_off_nothing_differs_from_5_4_4(make):
    s = switched_on(make)
    s.w.ledger.cards = None
    s.collector()
    prices = json.loads(s.w.acct()["prices"])
    assert set(prices["happywan-720p-5s"]) == {"unit", "unitPrice", "estimateNano", "receivedAt", "epoch", "specDigest"}
    q = s.quote()
    hold = s.preview(q).json()
    assert sorted(hold["values"]) == L.OWNER_CONFIRM["approve"]["values"]
    from studio_durable_gateway import app as gw
    spec = gw._mutation("POST", s.url(f"quotes/{q['quote_id']}/ledger-preview"), long_video=True, ledger=True)
    assert "price_basis" not in gw._r184_receipt(spec, hold, {})
    s.build(q, hold)
    assert not {"priceCard", "estimateNano", "estimateAt"} & set(s.w.row(f"item:{q['quote_id']}:000"))
    s.fal.price = 120_000_000
    until(s, q["quote_id"], ("failed", "stopped"), 60)
    assert "stoppedShapes" not in s.w.acct()


@pytest.mark.parametrize("value, starts", [(None, True), ("", False), ("[]", False)])
def test_cards_that_are_set_but_empty_stop_the_writer_and_are_never_off(monkeypatch, value, starts):
    import ledger_writer_main as main
    seen = {}

    class Stop(Exception):
        pass

    def ledger(*_a, **kw):
        seen.update(kw)
        raise Stop
    monkeypatch.setattr(main, "Ledger", ledger)
    monkeypatch.setattr(main, "WriterConfig", type("C", (), {"from_env": staticmethod(lambda **_kw: type("E", (), {
        "entry": {"identity": "i", "storageAccount": "a", "table": "t"}, "account": "a", "environment": "e", "owner_oids": []})())}))
    monkeypatch.setattr(main, "TableServiceClient", lambda **kw: type("T", (), {"get_table_client": lambda self, n: None})())
    monkeypatch.setattr(main, "ManagedIdentityCredential", lambda **kw: None)
    for k, v in {"AZURE_CLIENT_ID": "i", "LEDGER_TAG_SECRET": "x" * 32, "LEDGER_SHAPES": "{}"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("LEDGER_PRICE_CARDS", raising=False)
    if value is not None:
        monkeypatch.setenv("LEDGER_PRICE_CARDS", value)
    with pytest.raises(Stop if starts else ValueError):
        main.build_app()
    assert (seen["cards"] is None) if starts else not seen


@pytest.mark.parametrize("text", [
    "[]", "{}", "nope", '[{"endpoint": "x"}]'])
def test_a_malformed_list_stops_the_writer_at_its_start(text):
    with pytest.raises(ValueError):
        price_cards(text)


@pytest.mark.parametrize("over", [dict(usdPerUnit="0"), dict(usdPerUnit="1e-1"), dict(usdPerUnit=0.1), dict(days=31), dict(days=0), dict(unit="hour"),
                                  dict(source=""), dict(checkedAt="2026-12-31"), dict(extra="x")])
def test_a_malformed_card_is_refused(over):
    with pytest.raises((ValueError, LedgerRefused)):
        cards(card(base.Clock(), **over))
    c = card(base.Clock())
    with pytest.raises(ValueError):
        cards(c, c)


# ------------------------------------------------------------------ review V8, HIGH 1: a policy that outlives the switch
def expired(s):
    s.w.ledger.cards = {k: {**v, "expiresAt": s.clock().isoformat()} for k, v in s.w.ledger.cards.items()}


CARDS_LATER = {"switched off": lambda s: setattr(s.w.ledger, "cards", None), "missing": lambda s: setattr(s.w.ledger, "cards", cards(card(s.clock, resolution="480p"))),
               "expired": expired, "replaced": lambda s: setattr(s.w.ledger, "cards", cards(card(s.clock, checked=0)))}


@pytest.mark.parametrize("change", sorted(CARDS_LATER))
@pytest.mark.parametrize("when", ["before the attempt", "between attempt and send"])
def test_work_bound_to_a_card_is_never_sent_without_that_card(make, change, when):
    s, q = approved(make)
    mine = s.w.ledger.cards
    if when == "before the attempt":
        CARDS_LATER[change](s)
    else:
        real = s.w.ledger.create_intent

        def then(*a, **k):
            out = real(*a, **k)
            CARDS_LATER[change](s)
            return out
        s.w.ledger.create_intent = then
    for _ in range(3):
        s.collector()
        s.lane()
    item = s.w.row(f"item:{q['quote_id']}:000")
    assert s.fal.posts == 0 and item["holdNano"] == item["maxChargeNano"] == str(USD // 2)        # what was approved stays as it was
    paused = change == "replaced" and when != "before the attempt"   # before it, no attempt is made at all and the shot waits
    assert item["state"] == ("paused_price" if paused else "admitted")
    if not paused:                                                   # its own card again: the video is finished
        if when != "before the attempt":
            del s.w.ledger.create_intent
        s.w.ledger.cards = mine
        assert until(s, q["quote_id"], ("ready", "failed", "stopped"), 240)["phase"] == "ready" and s.fal.posts == 2


@pytest.mark.parametrize("approved_with, billed_with", [(False, True), (True, False), (True, True)])
def test_a_bill_above_the_maximum_stops_its_shape_for_older_work_too(make, approved_with, billed_with):
    s = switched_on(make)
    mine = s.w.ledger.cards
    s.w.ledger.cards = mine if approved_with else None
    s.collector()
    q = s.quote()
    assert s.build(q, s.preview(q).json()).json()["state"] == "approved"
    s.w.ledger.cards = mine
    s.fal.price = 120_000_000
    for _ in range(20):
        if s.fal.posts:
            break
        s.minutes(1)
    assert s.fal.posts
    s.w.ledger.cards = mine if billed_with else None
    until(s, q["quote_id"], ("failed", "stopped"), 60)
    a = s.w.acct()
    assert json.loads(a["stoppedShapes"])["happywan-720p-5s"]["billedNano"] == str(600_000_000) and a["dispatchStopped"] and a["admissionStopped"]


@pytest.mark.parametrize("used", [False, True])
def test_once_cards_were_used_the_stop_is_written_for_work_without_a_card_as_well(make, used):
    s = switched_on(make)
    if used:                                                         # one approval with cards, called off, then the way back
        q = s.quote()
        s.build(q, s.preview(q).json())
        assert s.api.post(s.url(f"quotes/{q['quote_id']}/cancel"), headers=OWNER_H).status_code == 200
        s.minutes(10)
        assert s.w.acct()["priceCardsUsed"] is True
    s.w.ledger.cards = None
    s.collector()
    q = s.quote()
    got = s.build(q, s.preview(q).json())
    assert got.json()["state"] == "approved", got.text
    s.fal.price = 120_000_000
    until(s, q["quote_id"], ("failed", "stopped"), 60)
    a = s.w.acct()
    assert a["dispatchStopped"] and ("stoppedShapes" in a) is used and ("priceCardsUsed" in a) is used


# ------------------------------------------------------------------ review V8, HIGH 2: nothing outlasts what its price rests on
def ending(s, **later):
    """The one card of this world now ends ``later``; its digest stays, so only time decides."""
    s.w.ledger.cards = {k: {**v, "expiresAt": (s.clock() + timedelta(**later)).isoformat()} for k, v in s.w.ledger.cards.items()}


@pytest.mark.parametrize("seconds, code", [(8, "price_unavailable"), (60, None)])
def test_an_approval_is_not_written_when_the_card_could_end_during_the_write(make, seconds, code):
    s = switched_on(make)
    ending(s, seconds=seconds)
    q = s.quote()
    got = s.build(q, s.preview(q).json())
    assert (got.json().get("detail") or {}).get("code") == code, got.text
    assert (s.money()[1] == 0) is (code is not None)


@pytest.mark.parametrize("what", ["card", "estimate", "quote"])
def test_time_that_passes_in_the_reads_of_an_approval_ends_it(make, what):
    s = switched_on(make)
    if what == "estimate":                                           # a minute old when the quote is made
        s.w.clock.step(seconds=60)
    q = s.quote()
    if what == "card":
        ending(s, minutes=2)
    hold = s.preview(q).json()
    led, real = s.w.ledger, s.w.ledger._capacity

    def slow(cur):                                                   # the last check before the write; the clock runs in it
        s.w.clock.step(seconds={"card": 111, "estimate": 532, "quote": 592}[what])
        return real(cur)
    if what == "quote":
        led._basis_ends = lambda *_a: s.clock() + timedelta(days=1)
    led._capacity = slow
    got = s.build(q, hold)
    del led._capacity
    assert got.status_code == 422 and got.json()["detail"]["code"] == ("quote_expired" if what == "quote" else "price_unavailable"), got.text
    assert s.money()[1] == 0 and s.w.row("approval:" + q["quote_id"])["state"] == "cancelled"        # "nothing was approved", for good


@pytest.mark.parametrize("seconds, sent", [(24, 0), (26, 1)])
def test_a_send_right_is_given_only_if_its_whole_length_fits_before_the_card_ends(make, seconds, sent):
    s, q = approved(make)
    s.collector()
    ending(s, seconds=seconds)
    s.lane()
    assert s.fal.posts == sent
    if not sent:
        attempt = [a for a in s.w.ledger._rows("attempt:")][-1]
        assert (attempt["state"], attempt["reason"]) == ("aborted_unsent", "price_stale") and s.w.row(f"item:{q['quote_id']}:000")["state"] == "admitted"


@pytest.mark.parametrize("seconds, sent", [(97, 0), (80, 1)])
def test_and_before_fals_estimate_is_too_old(make, seconds, sent):
    s, _ = approved(make)
    s.collector()
    s.w.clock.step(seconds=seconds)
    s.lane()
    assert s.fal.posts == sent


@pytest.mark.parametrize("where, slow, sent", [("the ledger's write", 19, 0), ("the key", 19, 0), ("the ledger's write", 60, 0), ("the key", 60, 0), ("the ledger's write", 5, 1), ("the key", 5, 1)])
def test_a_send_right_is_never_used_after_the_card_ended(make, where, slow, sent):
    """One clock for the ledger and the worker. It runs while the right is being stored or the request prepared."""
    s, q = approved(make)
    s.collector()
    ending(s, seconds=26)
    ends = s.clock() + timedelta(seconds=26)
    led, real, at, seen = s.w.ledger, s.w.ledger._finish, [], {}

    def finish(acct, ops, **kw):
        out = real(acct, ops, **kw)
        if where == "the ledger's write" and any(o[1].get("state") == "sending" for o in ops if type(o[1]) is dict):
            s.w.clock.step(seconds=slow)
        return out

    def key():
        if where == "the key":
            s.w.clock.step(seconds=slow)
        return "synthetic-key-not-real"

    def post(url, headers, body, deadline):
        at.append(s.clock())
        seen["deadline"] = deadline
        return s.fal.post(url, headers, body, deadline)
    led._finish = finish
    monotonic = lambda: s.clock().timestamp()  # noqa: E731
    import ledger_worker_main as lwm
    kept = lwm.run_shot
    lwm.run_shot = lambda *a, **k: kept(*a, **{**k, "clock": monotonic, "post": post, "fal_key": key})
    try:
        s.lane()
    finally:
        lwm.run_shot = kept
    assert len(at) == sent == s.fal.posts and all(t < ends for t in at)
    if sent:
        assert seen["deadline"] < ends.timestamp()                   # the last byte too


def test_switched_off_the_times_are_those_of_5_4_4(make):
    s = make(shots=2, seconds=5)
    start(s)
    s.collector()
    s.w.clock.step(seconds=115)                                      # five seconds before the estimate is too old
    s.lane()
    assert s.fal.posts == 1


# ------------------------------------------------------------------ second look, 8 and 9: a renewed card, and work from before cards
def first(s):
    (c,) = s.w.ledger.cards.values()
    return {k: v for k, v in c.items() if k != "digest"}


@pytest.mark.parametrize("usd", ["0.10", "0.12"])
def test_a_card_renewed_beside_the_old_one_lets_a_video_finish_and_prices_the_next(make, usd):
    s, q = approved(make)
    old = first(s)
    s.w.ledger.cards = cards(old, card(s.clock, usd=usd, checked=0))
    mine, new = s.w.ledger._card("happywan-720p-5s", s.w.row(f"item:{q['quote_id']}:000")["priceCard"]), s.w.ledger._card("happywan-720p-5s")
    assert mine is not None and mine["digest"] != new["digest"] and new["usdPerUnit"] == usd
    assert until(s, q["quote_id"], ("ready", "failed", "stopped"), 240)["phase"] == "ready" and s.fal.posts == 2
    s.minutes(10)
    nxt = s.quote()
    got = s.preview(nxt)
    if usd == "0.10":
        assert got.json()["values"]["prices"]["happywan-720p-5s"]["card"] == new["digest"]
    else:                                                            # dearer than the quote says: not even shown
        assert (got.status_code, got.json()["detail"]["code"]) == (409, "confirm_mismatch")


def test_the_order_of_two_cards_does_not_matter_and_a_third_or_a_twin_is_refused(make):
    clock = make(shots=2, seconds=5).clock
    a, b, c = card(clock, checked=-3), card(clock, checked=-2), card(clock, checked=-1)
    assert cards(a, b) == cards(b, a)
    for bad in ((a, b, c), (a, c, b), (a, a), (a, {**a, "usdPerUnit": "0.11"})):
        with pytest.raises(ValueError, match="doubled"):
            cards(*bad)


def test_when_its_own_card_has_ended_a_newer_one_does_not_take_its_place(make):
    s, q = approved(make)
    both = cards(first(s), card(s.clock, checked=0))
    own = s.w.row(f"item:{q['quote_id']}:000")["priceCard"]
    s.w.ledger.cards = {k: {**v, "expiresAt": s.clock().isoformat()} if v["digest"] == own else v for k, v in both.items()}
    for _ in range(2):
        s.collector()
        s.lane()
    assert s.fal.posts == 0 and s.w.row(f"item:{q['quote_id']}:000")["state"] == "admitted" and not s.w.ledger._rows("attempt:")


@pytest.mark.parametrize("usd, estimate, sent", [("0.15", 0.10, 2), ("0.15", 0.12, 0)])
def test_work_from_before_cards_is_measured_by_fals_own_figures(make, usd, estimate, sent):
    s = switched_on(make)
    new = s.w.ledger.cards
    s.w.ledger.cards = None
    s.collector()
    q = s.quote()
    assert s.build(q, s.preview(q).json()).json()["state"] == "approved"
    assert "priceCard" not in s.w.row(f"item:{q['quote_id']}:000") and new
    s.w.ledger.cards, s.estimate = cards(card(s.clock, usd=usd)), estimate
    s.minutes(20)
    assert s.fal.posts == sent


# ------------------------------------------------------------------ review V8 round 2, HIGH 1: one maximum, from the quote to the hold
def test_the_ledgers_maximum_has_to_be_the_quotes_own(make):
    s = switched_on(make)
    q = s.quote()
    hold = s.preview(q).json()
    assert hold["values"]["maxChargeNano"] == str(q["estimated_cents"] * 10**7) == s.w.row("build:" + q["quote_id"])["maxChargeNano"]
    s.w.ledger.cards = cards(card(s.clock, usd="0.12"))              # the price rises between the quote and the preview
    other = s.quote()
    got = s.preview(other)
    assert (got.status_code, got.json()["detail"]["code"]) == (409, "confirm_mismatch")
    assert s.money()[1] == 0 and not s.w.ledger._rows("approval:")


def test_the_writer_takes_only_the_maximum_that_was_checked_and_shown(make):
    """Also against a caller that leaves the API's own check out."""
    s = switched_on(make)
    q = s.quote()
    hold = s.preview(q).json()
    key = next(k for k in s.w.table.rows if k[1] == "build:" + q["quote_id"])
    s.w.table.rows[key]["maxChargeNano"] = str(USD - 1)
    got = s.build(q, hold)
    assert (got.status_code, got.json()["detail"]["code"]) == (409, "confirm_mismatch") and s.money()[1] == 0


# ------------------------------------------------------------------ HIGH 2: the time of the real commit decides
@pytest.mark.parametrize("seconds, sent", [(5, 2), (60, 0)])
@pytest.mark.parametrize("answer", ["arrives", "is lost"])
def test_an_approval_that_was_stored_too_late_is_never_sent(make, seconds, sent, answer):
    """The write itself takes longer than the margin; the storage's own clock says so."""
    s = switched_on(make)
    ending(s, seconds=30)
    mine = s.w.ledger.cards
    q = s.quote()
    hold = s.preview(q).json()
    real = s.w.table.submit_transaction

    def slow(operations, **kw):
        if any(o[1]["RowKey"].startswith("basis:") for o in operations):
            s.w.clock.step(seconds=seconds)
            real(operations, **kw)
            if answer == "is lost":
                from azure.core.exceptions import ServiceResponseError
                raise ServiceResponseError("lost")
            return None
        return real(operations, **kw)
    s.w.table.submit_transaction = slow
    s.build(q, hold)
    s.w.table.submit_transaction = real
    s.w.ledger.cards = {k: {**v, "expiresAt": (s.clock() + timedelta(days=9)).isoformat()} for k, v in mine.items()}      # the card itself is fine again
    row = s.w.row("approval:" + q["quote_id"])
    assert row["state"] == "active" and s.money()[1] == USD
    s.minutes(25)
    assert s.fal.posts == sent
    if not sent:                                                     # held, for ADMIN to stop or the cutoff to end
        assert s.money()[1] == USD and all(s.w.row(f"item:{q['quote_id']}:{n:03d}")["state"] == "admitted" for n in range(2))
        assert s.api.post(s.url(f"quotes/{q['quote_id']}/cancel"), headers=OWNER_H).status_code == 200
        s.minutes(15)
        assert s.money() == (0, 0) and s.fal.posts == 0


def test_an_unknown_storage_time_counts_as_late(make):
    s, q = approved(make)
    s.w.table.times.clear()
    s.w.table.now = None
    s.minutes(10)
    assert s.fal.posts == 0


def test_build_pressed_again_on_a_stopped_video_does_not_say_approved(make):
    s = switched_on(make)
    q = s.quote()
    hold = s.preview(q).json()
    assert s.build(q, hold).json()["state"] == "approved" == s.build(q, hold).json()["state"]
    assert s.api.post(s.url(f"quotes/{q['quote_id']}/cancel"), headers=OWNER_H).status_code == 200
    again = s.build(q, hold)
    assert (again.status_code, again.json()["detail"]["code"]) == (409, "approval_exists")


# ------------------------------------------------------------------ review V8 round 3, HIGH 1: the shot's own card by itself
@pytest.mark.parametrize("when", ["before the attempt", "between attempt and send"])
@pytest.mark.parametrize("why", ["Fal is dearer than it", "its shape was stopped after it"])
def test_a_newer_card_that_qualifies_never_speaks_for_a_shots_own_card_that_does_not(make, why, when):
    """The own card is still valid by its dates, and so would be found; it only no longer covers what it has to cover."""
    s, q = approved(make)
    own = s.w.row(f"item:{q['quote_id']}:000")["priceCard"]

    def change():
        s.w.ledger.cards = cards(first(s), card(s.clock, usd="0.10" if why.startswith("its") else "0.12", checked=0))
        assert s.w.ledger._card("happywan-720p-5s", own) is not None and s.w.ledger._card("happywan-720p-5s")["digest"] != own
        key = next(k for k in s.w.table.rows if k[1] == "account")
        row = s.w.table.rows[key]
        if why.startswith("its"):
            row["stoppedShapes"] = json.dumps({"happywan-720p-5s": {"at": (s.clock() - timedelta(hours=1)).isoformat(), "billedNano": str(USD // 2)}})
        else:
            prices = json.loads(row["prices"])
            prices["happywan-720p-5s"]["estimateNano"] = str(USD // 2 + 1)       # above the own card, below the new one
            row["prices"] = json.dumps(prices)
        s.w.table.versions[key] += 1
        assert s.w.ledger._price(s.w.acct(), "happywan-720p-5s", L.PRICE_FRESH_SEND) is not None       # the new card alone would do
        assert s.w.ledger._price(s.w.acct(), "happywan-720p-5s", L.PRICE_FRESH_SEND, card=own) is None
    s.collector()
    if when == "before the attempt":
        change()
    else:
        real = s.w.ledger.create_intent

        def then(*a, **k):
            out = real(*a, **k)
            change()
            return out
        s.w.ledger.create_intent = then
    s.lane()
    item = s.w.row(f"item:{q['quote_id']}:000")
    assert s.fal.posts == 0 and not item["sent"] and item["holdNano"] == str(USD // 2)
    assert item["state"] == ("admitted" if when == "before the attempt" else "paused_price")


# ------------------------------------------------------------------ HIGH 2: one selection from the confirmation to the witness
def test_one_selection_is_in_the_confirmation_the_shots_and_the_witness(make):
    s, q = approved(make)
    item, basis = s.w.row(f"item:{q['quote_id']}:001"), s.w.row("basis:" + q["quote_id"])
    assert json.loads(basis["selection"]) == {"happywan-720p-5s": [item["priceCard"], item["maxChargeNano"]]}
    assert s.w.ledger._committed_in_time(item)
    for bad in ({"priceCard": "0" * 64}, {"maxChargeNano": str(USD)}, {"shape": "another"}):
        assert not s.w.ledger._committed_in_time({**item, **bad})


@pytest.mark.parametrize("what", ["a newer card begins", "the card ends", "the card is replaced", "a dearer estimate"])
@pytest.mark.parametrize("where", ["while the confirmation is checked", "in the last read"])
def test_a_selection_that_changes_during_an_approval_holds_nothing(make, what, where):
    s = switched_on(make)
    if what == "a newer card begins":
        later = card(s.clock, checked=0)
        later["checkedAt"] = (s.clock() + timedelta(seconds=30)).isoformat()
        s.w.ledger.cards = cards(first(s), later)
    q = s.quote()
    hold = s.preview(q).json()
    led = s.w.ledger

    def change(cur):
        if what == "a newer card begins":
            s.w.clock.step(seconds=40)
        elif what == "the card ends":
            led.cards = {k: {**v, "expiresAt": s.clock().isoformat()} for k, v in led.cards.items()}
        elif what == "the card is replaced":
            led.cards = cards(card(s.clock, checked=0))
        else:
            prices = json.loads(cur["prices"])
            prices["happywan-720p-5s"]["estimateNano"] = str(USD // 2 - 1)
            cur["prices"] = json.dumps(prices)
    name = "_owner" if where.startswith("while") else "_capacity"
    real, seen = getattr(led, name), []
    terms = led._approve_terms
    led._approve_terms = lambda cur, **k: (seen.append(cur), terms(cur, **k))[1]

    def slow(*a, **k):
        if seen:
            change(seen[-1])
            seen.clear()
        return real(*a, **k)
    setattr(led, name, slow)
    got = s.build(q, hold)
    delattr(led, name)
    del led._approve_terms
    assert got.status_code in (409, 422) and got.json()["detail"]["code"] in ("price_unavailable", "confirm_mismatch"), got.text
    assert s.money()[1] == 0 and not [r for r in led._rows("basis:")] and not [r for r in led._rows("item:")]


# ------------------------------------------------------------------ MEDIUM: the storage's time is read strictly
@pytest.mark.parametrize("at, why", [
    (None, "approval_time_unknown"), ("2026-12-31T00:00:00Z", "approval_time_unknown"), (0, "approval_time_unknown"),
    (datetime(2020, 1, 1), "approval_time_unknown"), (datetime(2099, 1, 1, tzinfo=timezone.utc), "approval_stored_late"),
    (datetime(2020, 1, 1, tzinfo=timezone.utc), "approval_time_unknown"),      # from before the approval was decided: not its time
    ("decided", None), ("decided - 5 s", None), ("decided - 6 s", "approval_time_unknown"), ("end - 1 us", None), ("end", "approval_stored_late")])
def test_only_a_whole_time_with_its_zone_counts_and_the_log_says_which(make, monkeypatch, at, why):
    s, q = approved(make)
    item, key = s.w.row(f"item:{q['quote_id']}:000"), next(k for k in s.w.table.rows if k[1].startswith("basis:"))
    said, row = [], s.w.table.rows[key]
    decided, end = L._utc(row["decidedAt"]), L._utc(row["validUntil"])
    at = {"decided": decided, "decided - 5 s": decided - timedelta(seconds=5), "decided - 6 s": decided - timedelta(seconds=6),
          "end - 1 us": end - timedelta(microseconds=1), "end": end}.get(at, at)
    monkeypatch.setattr(L, "_diag", lambda event, **f: said.append(f))
    s.w.table.times[key] = at
    assert s.w.ledger._committed_in_time(item) is (why is None)
    assert [f["reason"] for f in said] == ([why] if why else [])
    import r184_observability as obs
    assert why is None or why in obs._SAFE_REASON


# ------------------------------------------------------------------ what the collector says
@pytest.mark.parametrize("say", [False, True])
@pytest.mark.parametrize("supported", [False, True])
def test_the_collector_marks_only_fals_own_exact_estimate(say, supported):
    import ledger_studio as st
    shapes = {k: v for k, v in st.happywan_shapes().items() if k == "happywan-720p-10s"}
    src = les.FalEvidenceSource(None, account="synthetic", environment="t", shapes=shapes, say_exact=say)
    src._requests_key_bound = lambda: True
    src._unit_price = lambda e: ("seconds", Decimal("0.05"))
    src._estimates = lambda e, specs: [Decimal("0.50") if supported else None for _ in specs]
    row = src._prices()["happywan-720p-10s"]
    assert row["unitPrice"] == "0.1" and row["estimateNano"] == USD      # the floor never goes away
    assert row.get("exact") is (True if say and supported else None)
