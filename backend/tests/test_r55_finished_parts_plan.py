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


def ask(monkeypatch, cards, shapes=None):
    monkeypatch.setenv("LEDGER_SHAPES", json.dumps(shapes or {"a": shape(), "b": {**shape(), "units": 10}, "w": shape("wan/v2.6/text-to-video")}))
    return checks.ask("prices", cards if isinstance(cards, str) else json.dumps(cards))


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
                                   [card(days=13)], [card(checked=2)], [{k: v for k, v in card().items() if k != "source"}]])
def test_cards_that_would_stop_the_writer_or_every_video_are_a_no(monkeypatch, cards):
    got, code = ask(monkeypatch, cards)
    assert code == 1 and got["pass"] is False


def test_the_check_matches_the_ledgers_own_rule():
    """The same four words name a card here and in the ledger."""
    text = (ROOT / "backend/fal_capacity_ledger.py").read_text()
    assert 'key, now = (spec and spec["endpoint"], b.get("resolution"), b.get("aspect_ratio"), spec and spec["unit"]), self.clock()' in text


# ------------------------------------------------------------------ the renewal, at least every 30 days
RENEW = R55 / "renew/price-cards.json"


def renewal(day="0212"):
    plan = json.loads(RENEW.read_text())
    return plan, {**values(plan), "CARDS_DAY": day}


def test_a_renewal_changes_only_the_cards_and_only_after_the_first_ones():
    plan, v = renewal()
    got, eight = sealed(plan, v), json.loads(PLAN.read_text())
    step, = [s for g in got["stages"] for s in g["steps"]]
    assert (step["part"], list(step["env"]), step["before"], step["revision"]) == ("writer", ["LEDGER_PRICE_CARDS"], ["prices"], "r55-550-cards-0212") and got["name"] == "price-cards-0212"
    for k in ("parts", "guards", "gates", "ledger_probe", "ledger_fresh_seconds"):
        assert plan[k] == eight[k]
    assert plan["probes"] == {k: eight["probes"][k] for k in ("ledger", "services", "prices")} and plan["probes"]["ledger"]["equals"]["plan"] == "none"     # nothing is being made
    v["BUILT_ON"] = v["BUILT_ON"][:1]
    with pytest.raises(sp.NotWhole, match="parts-cards of 8-finished-parts, and no receipt"):
        sealed(plan, v)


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
