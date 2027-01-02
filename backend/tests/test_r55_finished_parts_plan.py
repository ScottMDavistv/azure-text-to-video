"""Release 5.5 (offline): plan 8 switches on the finished parts that no other plan touches: R242, R188, R168.08, R204 and, as a stage of its
own, R248. ``test_r55_rollout_plans`` and the rehearsal run it too, as every file in ``plans/``."""
import json
import shutil
from datetime import datetime, timedelta, timezone

import pytest

import test_r55_rollout as base
import test_r55_rollout_checks as checks
from test_r55_rollout import page  # noqa: F401
from test_r55_rollout_plans import ROOT, sealed, sp, steps, values
from test_r55_rollout_rehearsal import Real

R55 = ROOT / "deploy/r55"
PLAN = R55 / "plans/8-finished-parts.json"
HAPPY = "alibaba/happy-wan/text-to-video"


def shape(endpoint=HAPPY):
    return {"endpoint": endpoint, "units": 5, "unit": "second", "billing": {"resolution": "720p", "aspect_ratio": "16:9"}}


def card(days=29, checked=-1, **over):
    at = datetime.now(timezone.utc) + timedelta(hours=checked)
    return {"endpoint": HAPPY, "resolution": "720p", "aspectRatio": "16:9", "unit": "second", "usdPerUnit": "0.10", "source": "Fal's page, read by ADMIN",
            "checkedAt": at.isoformat(), "expiresAt": (at + timedelta(days=days)).isoformat(), **over}


def ask(monkeypatch, cards, shapes=None, *more, exact="1"):
    monkeypatch.delenv("LEDGER_PRICE_EXACT", raising=False)
    if exact is not None:
        monkeypatch.setenv("LEDGER_PRICE_EXACT", exact)
    monkeypatch.setenv("LEDGER_SHAPES", json.dumps(shapes or {"a": shape(), "b": {**shape(), "units": 10}, "w": shape("wan/v2.6/text-to-video")}))
    return checks.ask("prices", cards if isinstance(cards, str) else json.dumps(cards), *more)


def test_no_switch_of_5_5_is_left_without_a_plan():
    """Every setting that plan 1 wants to be off at the start is switched on by some plan, or stays off by a decision."""
    brought = {k for f in [*(R55 / "plans").glob("*.json"), R55 / "keys/steps.json"] if f.stem != "5-content-check" for g in json.loads(f.read_text())["stages"] for s in g["steps"] for k in s.get("env", {})}
    off = {k for names in json.loads((R55 / "plans/1-mp4.json").read_text())["off_at_start"].values() for k in names}
    assert off - brought == {"STUDIO_CONTENT_SAFETY", "STUDIO_SAFETY_OVERRIDE", "STUDIO_FAL_EXPIRY_DAYS"}       # release 5.9, and only once Fal's own expiry is on


def test_the_price_cards_are_a_stage_of_their_own_that_can_stay_out():
    plan, s = json.loads(PLAN.read_text()), steps("8-finished-parts")
    assert [[x["id"] for x in g["steps"]] for g in plan["stages"]] == [["parts-api", "parts-api-visitors", "parts-api-old-off", "parts-studio"], ["parts-exact", "parts-cards"]]
    assert s["parts-cards"]["before"] == ["prices"] and "reconciliation" not in json.dumps(s["parts-exact"]["watch"])       # also good when R246 decides already
    v = values(plan)
    v["PRICE_CARDS"] = "none"                                                                 # the check that nobody runs then still has to be filled in
    got = sealed(plan, v, leave_out=["parts-exact", "parts-cards"])
    assert len(got["stages"]) == 1 and "LEDGER_PRICE" not in json.dumps(got["stages"])


def test_it_stands_on_both_plans_before_it():
    plan = json.loads(PLAN.read_text())
    for name in ("1-mp4", "2-ledger-and-jobs"):                                               # a program of 5.4.4 cannot read a price with its exact words
        v = values(plan)
        v["BUILT_ON"] = [b for b in v["BUILT_ON"] if b["name"] != name]
        with pytest.raises(sp.NotWhole, match=f"of {name}, and no receipt"):
            sealed(plan, v)


def test_good_cards_pass_and_the_models_without_one_are_named(monkeypatch):
    got, code = ask(monkeypatch, [card()])
    want = json.loads(PLAN.read_text())["probes"]["prices"]
    assert code == 0 and {k: got[k] for k in want["equals"]} == want["equals"] and got["without"] == "wan/v2.6/text-to-video"


@pytest.mark.parametrize("cards", ["", "[]", "v-price_cards", [card(usdPerUnit="free")], [card(days=31)], [card()] * 2, [card(resolution="1080p")], [card(endpoint="wan/v2.6/text-to-video")],
                                   [card(days=24)], [card(checked=2)], [{k: v for k, v in card().items() if k != "source"}]])
def test_cards_that_would_stop_the_writer_or_every_video_are_a_no(monkeypatch, cards):
    got, code = ask(monkeypatch, cards)
    assert code == 1 and got["pass"] is False


@pytest.mark.parametrize("usd,good", [("0.05", False), ("99", False), ("0.20", False), ("0.10", True), ("0.1", True), ("0.100", True)])
def test_a_card_has_to_say_the_published_price(monkeypatch, usd, good):
    """$0.05 is the launch offer: the balance reader never reports less than the list price, so every video would be refused."""
    got, code = ask(monkeypatch, [card(usdPerUnit=usd)])
    assert (code == 0) is good and got["readable"] is got["current"] is True and got["happywan"] == "covered"
    assert got["prices"] == ("as published" if good else f"not as published: {HAPPY} 720p")


def test_the_published_price_is_the_one_that_the_balance_reader_works_with(monkeypatch):
    """Each resolution has its own, and a model that is not in that list is only asked for a card, not for a price."""
    from ledger_evidence_source import TIERED_LIST
    for endpoint, tiers in TIERED_LIST.items():
        for resolution, usd in tiers.items():
            one = {**shape(endpoint), "billing": {"resolution": resolution, "aspect_ratio": "16:9"}}
            assert ask(monkeypatch, [card(endpoint=endpoint, resolution=resolution, usdPerUnit=str(usd))], {"a": one})[1] == 0
    assert ask(monkeypatch, [card(), card(endpoint="wan/v2.6/text-to-video", usdPerUnit="0.15")])[1] == 0
    assert ask(monkeypatch, [card(), card(resolution="4k")])[1] == 1                          # a resolution that nobody published


@pytest.mark.parametrize("days,good", [(24, False), (25, False), (26, True), (30, True)])
def test_a_card_has_to_be_good_for_25_more_days(monkeypatch, days, good):
    assert (ask(monkeypatch, [card(days=days)])[1] == 0) is good                              # it was read an hour ago: 25 days from then are not 25 days from now


def test_the_first_day_on_which_a_card_ends_is_found_by_time_and_not_by_text(monkeypatch):
    """WorkSpace, 5.5-V18. The ledger takes only UTC, but in more than one spelling, and then the smaller text can be the later time."""
    late = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=28)
    soon = late - timedelta(days=1)
    there = [late.isoformat(), soon.strftime("%Y%m%dT%H%M%SZ")]
    assert min(there) == there[0]                                                             # as a text
    got, code = ask(monkeypatch, [card(expiresAt=there[0]), card(endpoint="wan/v2.6/text-to-video", usdPerUnit="0.15", expiresAt=there[1])])
    assert code == 0 and got["ends"] == soon.isoformat(), got
    assert ask(monkeypatch, [card(expiresAt=late.astimezone(timezone(timedelta(hours=-7))).isoformat())])[1] == 1       # another time zone is refused


@pytest.mark.parametrize("odd", ["Fal's page\nread by ADMIN", "Fal's page,\u00a0read by ADMIN", "tab\tthere", "zero\u200bwidth"])
def test_a_text_that_studio_would_not_show_is_refused_by_the_ledger_and_the_check(monkeypatch, odd):
    import importlib.util
    from fal_capacity_ledger import price_cards
    where = importlib.util.spec_from_file_location("gateway_price_basis", ROOT / "gateway/studio_durable_gateway/price_basis.py")
    gateway = importlib.util.module_from_spec(where)
    where.loader.exec_module(gateway)
    assert gateway._text(odd) is False and gateway._text(card()["source"]) is True
    for field in ("source", "resolution"):
        with pytest.raises(ValueError, match="price card"):
            price_cards(json.dumps([card(**{field: odd})]))
    got, code = ask(monkeypatch, [card(source=odd)])
    assert code == 1 and got["readable"] is False
    assert price_cards(json.dumps([card(source="Fal\u2019s page, 25\u00a2 \u2013 r\u00e9sum\u00e9")]))                     # other letters and signs are fine in both


@pytest.mark.parametrize("value,good", [("1", True), (None, False), ("", False), ("0", False), ("true", False)])
def test_no_card_helps_when_the_reader_does_not_say_which_prices_are_exact(monkeypatch, value, good):
    got, code = ask(monkeypatch, [card()], exact=value)
    assert (code == 0) is got["exact"] is good


@pytest.mark.parametrize("day,good", [("20270125-1", True), ("20280229-9", True), ("0212", False), ("20270125", False), ("20270230-1", False), ("20270125-0", False), ("20270125-10", False), ("2027-01-25", False), ("", False)])
def test_the_day_of_a_renewal_is_whole_so_that_no_name_comes_twice(monkeypatch, day, good):
    assert (ask(monkeypatch, [card()], None, day)[1] == 0) is good


def test_the_check_matches_the_ledgers_own_rule():
    """The same four words name a card here and in the ledger."""
    text = (ROOT / "backend/fal_capacity_ledger.py").read_text()
    assert 'key, now = (spec and spec["endpoint"], b.get("resolution"), b.get("aspect_ratio"), spec and spec["unit"]), self.clock()' in text


# ------------------------------------------------------------------ the renewal, at least every 30 days
RENEW = R55 / "renew/price-cards.json"


def renewal(day="20270212-1"):
    plan = json.loads(RENEW.read_text())
    return plan, {**values(plan), "CARDS_DAY": day}


def test_a_renewal_changes_only_the_cards_and_only_after_the_first_ones():
    plan, v = renewal()
    got, eight = sealed(plan, v), json.loads(PLAN.read_text())
    step, = [s for g in got["stages"] for s in g["steps"]]
    assert (step["part"], list(step["env"]), step["before"], step["revision"]) == ("writer", ["LEDGER_PRICE_CARDS"], ["prices"], "r55-550-cards-20270212-1") and got["name"] == "price-cards-20270212-1"
    for k in ("parts", "guards", "gates", "ledger_probe", "ledger_fresh_seconds"):
        assert plan[k] == eight[k]
    mine, its = plan["probes"].pop("prices"), eight["probes"].pop("prices")
    assert mine["command"] == [*its["command"], "@@CARDS_DAY@@"] and mine["equals"] == {**its["equals"], "day": True} and {k: mine[k] for k in mine if k not in ("command", "equals")} == {k: its[k] for k in its if k not in ("command", "equals")}
    assert plan["probes"] == {k: eight["probes"][k] for k in ("ledger", "services")} and plan["probes"]["ledger"]["equals"]["plan"] == "none"     # nothing is being made
    v["BUILT_ON"] = v["BUILT_ON"][:1]
    with pytest.raises(sp.NotWhole, match="parts-cards of 8-finished-parts, and no receipt"):
        sealed(plan, v)


def test_a_renewal_names_what_must_be_there_and_the_form_of_its_day():
    import re
    plan = json.loads(RENEW.read_text())
    assert plan["on_at_start"] == {"reader": ["LEDGER_PRICE_EXACT"], "writer": ["LEDGER_PRICE_CARDS"]}
    form = plan["forms"]["CARDS_DAY"]
    assert re.fullmatch(form, "20270125-1") and not any(re.fullmatch(form, x) for x in ("0212", "20271325-1", "20270125", "20270125-0", "20270125-1\n"))
    name = f"{plan['parts']['writer']['name']}--{steps_of(plan)[0]['revision'].replace('@@CARDS_DAY@@', '20270125-1')}"
    assert len(name) <= 64 and re.fullmatch("[a-z][a-z0-9-]*[a-z0-9]", name)


def steps_of(plan):
    return [s for g in plan["stages"] for s in g["steps"]]


def without(v, part, name):
    box = v["START"][part]["properties"]["template"]["containers"][0]
    box["env"] = [e for e in box["env"] if e["name"] != name]
    return v


@pytest.mark.skipif("on_at_start" not in (ROOT / "tools/rollout/seal_plan.py").read_text(), reason="the lines for seal_plan.py are with Lane 3")
def test_sealing_refuses_a_renewal_without_cards_without_exact_prices_and_with_a_short_day():
    plan, v = renewal()
    assert sealed(plan, v)
    for part, name in (("reader", "LEDGER_PRICE_EXACT"), ("writer", "LEDGER_PRICE_CARDS")):
        plan, v = renewal()
        with pytest.raises(sp.NotWhole, match=f"{part} needs settings that are not there: {name}"):
            sealed(plan, without(v, part, name))
    plan, v = renewal("0212")
    with pytest.raises(sp.NotWhole, match="CARDS_DAY does not have its form"):
        sealed(plan, v)


def test_the_page_about_the_renewal_shows_a_card_that_the_ledger_takes():
    import re
    from fal_capacity_ledger import CARD_FIELDS, price_cards
    text = (R55 / "renew/README.md").read_text()
    one = json.loads(re.search(r"```json\n(.*?)```", text, re.S)[1])
    assert set(one) == CARD_FIELDS and price_cards(json.dumps([one])) and re.fullmatch(json.loads(RENEW.read_text())["forms"]["CARDS_DAY"], re.search(r"`(2027[0-9-]+)`", text)[1])
    for word in json.loads(RENEW.read_text())["probes"]["prices"]["equals"].keys() - {"pass"}:
        assert f"| `{word}` |" in text, word


@pytest.mark.skipif(not shutil.which("pwsh"), reason="needs PowerShell 7")
@pytest.mark.parametrize("good", [True, False])
def test_a_renewal_runs_to_its_receipt_and_bad_cards_never_reach_the_writer(tmp_path, page, good):  # noqa: F811
    w = Real(tmp_path, RENEW, page)
    world = w.load()
    p = w.plan["parts"]["writer"]
    doc = world["parts"][p["name"]]
    doc["properties"]["template"]["containers"][0]["env"].append({"name": "LEDGER_PRICE_CARDS", "value": "the old ones"})
    for r in doc["revisions"].values():
        r["template"] = json.loads(json.dumps(doc["properties"]["template"]))
    p["start"] = base.as_it_is(doc, p, w.plan["subscription"])
    if not good:
        world["reports"]["rehearsal-prices"]["current"] = False
    w.save(world)
    code = w.run()
    have = [e["value"] for e in w.load()["parts"][p["name"]]["properties"]["template"]["containers"][0]["env"] if e["name"] == "LEDGER_PRICE_CARDS"]
    if good:
        assert code == 0 and w.receipt["result"] == "PASS" and have == ["v-price_cards"] and w.changes == [p["name"]], w.said[-3000:]
    else:
        assert code == 2 and "the check prices" in w.receipt["why"] and have == ["the old ones"] and w.changes == [], w.receipt["why"]
