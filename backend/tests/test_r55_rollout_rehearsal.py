"""Release 5.5 (R219, offline): the three real release plans, run from the first read to the receipt by the real engine against a
stand-in for Azure. Every value is invented; the plan, the engine, the order of the steps and every guard are the real ones."""
import json
import shutil

import pytest

import test_r55_rollout as base
from test_r55_rollout import World, a_run, app, job, page  # noqa: F401
from test_r55_rollout_plans import BACK, JOB, PLANS, ROOT, sp, values

pytestmark = pytest.mark.skipif(not shutil.which("pwsh"), reason="needs PowerShell 7")
SCHEDULED = {"settlement": {"job": "settlement", "report": {"payloadCleanup": {"kept": 3, "deleted": 0}}}, "clip": {"job": "adopter", "shots": []}, "render": {"lane": "long-video", "idle": "stopped"}}
SINGLE = ("studio", "writer")


def nested(flat):
    out = {}
    for path, v in flat.items():
        at, *names = out, *path.split(".")
        for n in names[:-1]:
            at = at.setdefault(n, {})
        at[names[-1]] = v
    return out


class Real(World):
    def __init__(self, tmp, path, url, *, leave_out=()):
        super().__init__(tmp)
        raw = json.loads(path.read_text())
        v = values(raw)
        if "STUDIO_URL" in v:
            v["STUDIO_URL"] = url
        if "PAGE_SHA256" in v:
            v["PAGE_SHA256"] = base.sha256(b"page").hexdigest()
        self.sealed = sp.seal(raw, v, root=ROOT / "deploy/r55", leave_out=leave_out)
        self.plan = json.loads(self.sealed)
        parts = {}
        for k, p in self.plan["parts"].items():
            doc = app(p["name"]) if p["kind"] == "containerApps" else job(p["name"])
            box = doc["properties"]["template"]["containers"][0]
            box["image"] = p["image_now"]
            for r in p["start"].get("activeRevisions", []):                           # older ones that are still active
                doc["revisions"] = {r.split("--")[1]: {"active": True, "template": json.loads(json.dumps(doc["properties"]["template"]))}, **{x: y for x, y in doc["revisions"].items() if x != r.split("--")[1]}} if r.split("--")[1] not in doc["revisions"] else doc["revisions"]
            box["resources"] = {"cpu": 2.0, "memory": "4Gi"}
            if k in SINGLE:
                doc["properties"]["configuration"]["activeRevisionsMode"] = "Single"
            if path == BACK and k in ("reader", "writer"):
                box["env"].append({"name": "LEDGER_COVERAGE", "value": {"reader": "only", "writer": "enforce"}[k]})
            if k == "voice":
                doc["properties"]["configuration"] = json.loads(json.dumps(JOB["properties"]["configuration"]))
                box["env"] = [dict(e) for e in p["start"]["properties"]["template"]["containers"][0]["env"]] + box["env"]
            if k in SCHEDULED:
                doc.update(every=40, report=SCHEDULED[k])
            if k == "reader":
                doc.update(every=40, report={"generation": 0})
            parts[p["name"]] = doc
            p["start"] = base.as_it_is(doc, p, self.plan["subscription"])
        reports = {"'check': 'starts'": {"pass": True}}
        for name, q in self.plan["probes"].items():
            said = {**{k: 5 for k in q["keep"]}, **nested(q["equals"])}                # a field that is asked for and kept has the asked value
            reports[q["command"][3] if name.startswith("api") else f"rehearsal-{name}"] = said
            if not name.startswith("api"):
                q["command"].append(f"rehearsal-{name}")                       # so that the stand-in knows which check it is asked for
        lines = []
        for g in self.plan["stages"]:
            for s in g["steps"]:
                w = s.get("watch", {})
                if w:
                    w["minutes"] = 900                                            # minutes are milliseconds here, but each call still takes its time
                for alias, where in w.get("lines", {}).items():
                    lines.append({**where, **{k.split(".", 1)[1]: x for k, x in w["equals"].items() if k.startswith(alias + ".")}, "event": "r184.collector_tick", "epoch": 9, "claim": 4, "requests": 3, "bills": 2, "recorded": 4})      # one request failed and was never billed
        others = {"acrv437adb5497afca": nested(self.plan["guards"]["the registry"]["equals"])}
        self.save({"parts": parts, "logs": {}, "reports": reports, "others": others, "faults": [], "calls": [], "changes": [], "n": 100, "generation": 500, "took": 3, "run_calls": 3, "prefix": "R55CHECK", **({"lines": lines} if lines else {})})


@pytest.fixture
def real(tmp_path, page):  # noqa: F811
    return lambda path, **kw: Real(tmp_path, path, page, **kw)


@pytest.mark.parametrize("path", [*PLANS, BACK], ids=lambda p: p.stem)
def test_the_real_plan_runs_stage_by_stage_from_the_first_read_to_the_receipt(real, path):
    w = real(path)
    before = w.load()["parts"]
    assert w.run("-CheckOnly") == 0 and w.changes == [], w.said
    stages = len(w.plan["stages"])
    for n in range(1, stages + 1):
        assert (w.run("-Stage", str(n)) if n == 1 else w.go_on("-Stage", str(n))) == 0, w.said[-3000:]
    assert w.receipt["result"] == "PASS"
    want = [w.plan["parts"][s["part"]]["name"] for g in w.plan["stages"] for s in g["steps"]]
    assert w.changes == want                                                          # each step once, in the plan's order, nothing else
    after = w.load()["parts"]
    for name, p in w.plan["parts"].items():
        if p["name"] not in want:
            assert after[p["name"]]["properties"] == before[p["name"]]["properties"]
    for g in w.plan["stages"]:
        for s in g["steps"]:
            have = {e["name"]: e["value"] for e in after[w.plan["parts"][s["part"]]["name"]]["properties"]["template"]["containers"][0]["env"]}
            if path != BACK:                                                          # there one setting is changed twice
                assert all(have[k] == v for k, v in s.get("env", {}).items())
    if path == BACK:
        assert "LEDGER_COVERAGE" not in json.dumps({k: after[k]["properties"]["template"] for k in ("job-r184-collector", "ca-vr-prod-ledger-writer")})
    print(json.dumps({"plan": path.stem, "calls": len(w.load()["calls"]), "phases": [[p["name"], p["az_calls"]] for p in w.receipt["phases"]]}))


@pytest.mark.parametrize("path", PLANS, ids=lambda p: p.stem)
@pytest.mark.parametrize("nth", range(9) if base.FULL else (1, 3))
def test_the_answer_to_any_change_is_lost_and_nothing_is_done_twice(real, path, nth):
    w = real(path)
    total = sum(len(g["steps"]) for g in w.plan["stages"])
    if nth >= total:
        pytest.skip("this plan has fewer changes")
    order = [s for g in w.plan["stages"] for s in g["steps"]]
    kind = "deactivate" if "stop_revision" in order[nth] else "--method patch"
    w.fault(kind, "lose", skip=sum(("stop_revision" in s) == (kind == "deactivate") for s in order[:nth]))
    assert w.run() == 0 and "Nothing is sent again" in w.said, w.said[-3000:]
    assert w.changes == [w.plan["parts"][s["part"]]["name"] for s in order]
