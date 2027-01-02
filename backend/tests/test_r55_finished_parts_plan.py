"""Release 5.5 (offline): plan 8 switches on the finished parts that no other plan touches: R242, R188, R168.08, R204 and, as a stage of its
own, R248. ``test_r55_rollout_plans`` and the rehearsal run it too, as every file in ``plans/``."""
import json
from datetime import datetime, timedelta, timezone

import pytest

import test_r55_rollout_checks as checks
from test_r55_rollout_plans import ROOT, sealed, sp, steps, values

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
