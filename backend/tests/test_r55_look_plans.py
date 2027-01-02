"""Release 5.5 (R246, offline): two plans that only look. They run the check ``coverage`` alone and can change nothing."""
import json
import shutil

import pytest

from test_r55_rollout import page  # noqa: F401
from test_r55_rollout_plans import ROOT, sealed, sp, values
from test_r55_rollout_rehearsal import Real

R246 = ROOT / "deploy/r55/r246"
LOOKS = [R246 / "look-recording.json", R246 / "look-deciding.json"]
read = lambda p: json.loads(p.read_text())  # noqa: E731
ready = pytest.mark.skipif("look_only" not in (ROOT / "deploy/r55/Rollout.psm1").read_text() or "look_only" not in (ROOT / "tools/rollout/seal_plan.py").read_text(), reason="the lines for plans that only look are not in yet (v5.5-lane-1.md, For Lane 3)")
pwsh = pytest.mark.skipif(not shutil.which("pwsh"), reason="needs PowerShell 7")
both = pytest.mark.parametrize("path", LOOKS, ids=lambda p: p.stem)


@both
def test_it_changes_nothing_and_waits_like_the_other_plans(path, tmp_path, capsys):
    plan = read(path)
    assert plan["stages"] == [] and plan["look_only"] is True and plan["gates"] == ["coverage"]
    for n in ("v", "s"):
        (tmp_path / f"{n}.json").write_text("{}")
    assert sp.main([str(path), str(tmp_path / "v.json"), str(tmp_path / "o.json"), "--start", str(tmp_path / "s.json"), "--receipts", "r"]) == 2 and "WorkSpace's PASS for R246" in capsys.readouterr().out


def test_each_asks_what_the_plan_after_it_asks():
    seven, nine = read(R246 / "7-fal-record-decides.json"), read(R246 / "9-late-bills.json")
    first, second = (read(p)["probes"] for p in LOOKS)
    assert first["coverage"]["equals"] == seven["probes"]["coverage"]["equals"] and first["ledger"] == second["ledger"] == seven["probes"]["ledger"]
    assert second["coverage"]["command"] == nine["probes"]["only-late-bills"]["command"] and "residual" not in second["coverage"]["equals"] and "residual" in second["coverage"]["keep"]
    assert read(LOOKS[0])["after"] == {"6-fal-record": ["record-writer"]} and read(LOOKS[1])["after"] == {"7-fal-record-decides": ["decides-writer"]}


@ready
@both
def test_it_can_be_sealed_but_never_with_a_step(path):
    plan = read(path)
    assert json.loads(json.dumps(sealed(plan, values(plan))))["stages"] == []
    plan["stages"] = [{"name": "x", "steps": [{"id": "x", "part": "writer", "env": {"A": "b"}, "revision": "r"}]}]
    with pytest.raises(sp.NotWhole, match="only looks changes nothing"):
        sealed(plan, values(plan))
    with pytest.raises(sp.NotWhole, match="nothing is left"):
        sealed({**plan, "stages": [], "look_only": False}, values(plan))


@ready
@pwsh
@both
def test_it_looks_says_what_it_saw_and_does_nothing_else(path, tmp_path, page):  # noqa: F811
    w = Real(tmp_path, path, page)
    world = w.load()
    world["reports"]["rehearsal-coverage"].update(problem="residual_undecided" if "deciding" in path.stem else "none", residual="e" * 64)
    w.save(world)
    assert w.run() == 2 and "only looks" in w.receipt["why"] and not w.load()["calls"], w.said[-2000:]
    for _ in range(2):                                                                         # the same sealed plan before each Resume
        assert w.run("-CheckOnly") == 0 and w.receipt["result"] == "CHECKED" and w.changes == [], w.said[-3000:]
        assert "residual = " + "e" * 64 in w.said and "open = 0" in w.said
    assert not [c for c in w.load()["calls"] if "--method patch" in " ".join(map(str, c))]


@ready
@pwsh
def test_a_doubt_is_named_and_is_no_good_look(tmp_path, page):  # noqa: F811
    w = Real(tmp_path, LOOKS[0], page)
    world = w.load()
    world["reports"]["rehearsal-coverage"].update({"pass": False, "problem": "history_missing", "open": 2})
    w.save(world)
    assert w.run("-CheckOnly") == 2 and "problem = history_missing" in w.said and "open = 2" in w.said and "the check coverage" in w.receipt["why"] and w.changes == [], w.said[-3000:]
