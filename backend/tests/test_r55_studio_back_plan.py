"""Release 5.5 (R243, R256, R219, offline): the plan that takes Studio back to the prepared 5.4.4 once a video with the one file or an HD voice
exists. The program itself is on the branch ``claude/v5.4.4-gateway-way-back``; ``test_r55_way_back_gateway`` writes what it must read."""
import json
import re
import shutil

import pytest

import test_r55_rollout as base
from test_r55_rollout import page  # noqa: F401
from test_r55_rollout_plans import ROOT, sealed, sp, values
from test_r55_rollout_rehearsal import Real

R55 = ROOT / "deploy/r55"
PLAN, MP4 = R55 / "back/studio.json", R55 / "plans/1-mp4.json"
read = lambda p: json.loads(p.read_text())  # noqa: E731


def open_plan():
    """The plan without what only waits for the real build; ``test_r55_way_back_build`` is about that."""
    return {k: v for k, v in read(PLAN).items() if k not in ("held_for", "forms")}


steps = lambda p: {s["id"]: s for g in read(p)["stages"] for s in g["steps"]}  # noqa: E731


def test_it_closes_the_new_way_first_and_takes_studio_back_last():
    s = steps(PLAN)
    assert list(s) == ["back-api", "back-api-visitors", "back-api-old-off", "back-voice", "back-studio"]
    assert s["back-api"]["env"] == s["back-voice"]["env"] == {"STUDIO_FILM_ONE_FILE": None}         # nothing else is switched: the page of 5.4.4 never asks for the rest
    assert all(s[k]["before"] == ["services"] for k in ("back-api", "back-voice", "back-studio"))      # stopped and empty: nothing approved is open
    assert set(s["back-studio"]["needs"]) == {"back-api-old-off", "back-voice"}
    assert [k for k, x in s.items() if "image" in x] == ["back-studio"] and {x["part"] for x in s.values()} == {"api", "voice", "studio"}        # the API, the jobs and the ledger stay on 5.5


def test_it_stands_on_the_same_proofs_as_plan_1():
    plan, one = read(PLAN), read(MP4)
    for k in ("parts", "guards", "gates", "ledger_probe", "ledger_fresh_seconds"):
        assert plan[k] == one[k], k
    assert all(plan["probes"][k] == one["probes"][k] for k in ("ledger", "services"))
    mine, known = plan["probes"]["api-back"]["equals"], one["probes"]["api-switches"]["equals"]
    assert known.items() - mine.items() - {("segments", "404 segments_off"), ("keys", "404 not_found"), ("target", known["target"])} == set()       # later plans may have switched these two on


def test_it_needs_plan_1_and_an_image_with_its_digest():
    plan = open_plan()
    v = values(plan)
    assert sealed(plan, v)["built_on"][-1]["name"] == "1-mp4"
    for wrong in ("registry.example/studio:5.4.4", "none"):
        with pytest.raises(sp.NotWhole, match="needs its full digest"):
            sealed(plan, {**v, "STUDIO_BACK_IMAGE": wrong})
    v["BUILT_ON"] = v["BUILT_ON"][:1]
    with pytest.raises(sp.NotWhole, match="of 1-mp4, and no receipt"):
        sealed(plan, v)


def stood(tmp_path, page):  # noqa: F811
    """As plan 1 leaves it: the one file is on in the API and in the voice job."""
    (tmp_path / "studio.json").write_text(json.dumps(open_plan()))
    w = Real(tmp_path, tmp_path / "studio.json", page)
    world = w.load()
    for part in ("api", "voice"):
        p = w.plan["parts"][part]
        doc = world["parts"][p["name"]]
        doc["properties"]["template"]["containers"][0]["env"].append({"name": "STUDIO_FILM_ONE_FILE", "value": "1"})
        for r in doc.get("revisions", {}).values():
            r["template"] = json.loads(json.dumps(doc["properties"]["template"]))
        p["start"] = base.as_it_is(doc, p, w.plan["subscription"])
    w.save(world)
    return w


def box(w, part):
    return w.load()["parts"][w.plan["parts"][part]["name"]]["properties"]["template"]["containers"][0]


pwsh = pytest.mark.skipif(not shutil.which("pwsh"), reason="needs PowerShell 7")


@pwsh
def test_it_runs_from_the_first_read_to_the_receipt(tmp_path, page):  # noqa: F811
    w = stood(tmp_path, page)
    before = box(w, "studio")["env"]
    assert w.run("-CheckOnly") == 0 and w.changes == [], w.said[-3000:]
    assert w.run() == 0 and w.receipt["result"] == "PASS", w.said[-3000:]
    for part in ("api", "voice"):
        assert "STUDIO_FILM_ONE_FILE" not in [e["name"] for e in box(w, part)["env"]]
    assert box(w, "studio")["image"] == values(read(PLAN))["STUDIO_BACK_IMAGE"] and box(w, "studio")["env"] == before


@pwsh
def test_while_a_voice_over_is_open_nothing_goes_back(tmp_path, page):  # noqa: F811
    w = stood(tmp_path, page)
    world = w.load()
    world["reports"]["rehearsal-services"]["waiting"] = 1
    w.save(world)
    image = box(w, "studio")["image"]
    assert w.run() == 2 and w.changes == [] and box(w, "studio")["image"] == image, w.said[-3000:]


def test_the_words_here_are_the_programs_own():
    text = (ROOT / "backend/film_version_routes.py").read_text()
    assert re.search(r'os\.environ\.get\("STUDIO_FILM_ONE_FILE"\) == "1"', text)
