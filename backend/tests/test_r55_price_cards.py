"""Release 5.5, R248: a fresh exact estimate from Fal AND a matching valid price card, before approval and before sending."""
import json
from datetime import timedelta
from decimal import Decimal

import pytest

import fal_capacity_ledger as L
import ledger_evidence_source as les
import test_r184_capacity_ledger as base
from fal_capacity_ledger import LedgerRefused, price_cards
from r53_synthetic import HAPPYWAN, SyntheticStudio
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
    assert gw._r184_receipt(spec, hold, {})["max_charge_nano"] == str(USD)        # the gateway of 5.4.4's rules take it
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
    ("no estimate", "admitted"), ("no card", "admitted"), ("expired", "admitted"), ("dearer estimate", "admitted"), ("another card", "paused_price")])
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
