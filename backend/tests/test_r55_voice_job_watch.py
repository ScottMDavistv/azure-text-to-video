"""Release 5.5 (R221, offline): the script that watches the voice job and is the way back to every five minutes, in a real PowerShell
against the stand-in for Azure."""
import json
import os
import re
import shutil
import subprocess
import sys

import pytest

import test_r55_rollout as base
from test_r55_rollout import World, a_run, iso, job
from test_r55_rollout_plans import JOB, ROOT

pytestmark = pytest.mark.skipif(not shutil.which("pwsh"), reason="needs PowerShell 7")
NAME = "job-vr-prod-finishing"


@pytest.fixture
def v(tmp_path):
    w = World(tmp_path)
    doc = job(NAME)
    doc["properties"]["configuration"] = json.loads(json.dumps(JOB["properties"]["configuration"]))
    doc["properties"]["configuration"]["eventTriggerConfig"]["scale"]["pollingInterval"] = 60
    doc["runs"] = [a_run(NAME, 1, start=iso(hours=30), end=iso(hours=29, minutes=59)), a_run(NAME, 2, start=iso(hours=2), end=iso(hours=1, minutes=59))]
    w.edit(lambda x: x.update(parts={NAME: doc}, logs={f"{NAME}-00000002": ["said something"]}))

    def go(*args):
        done = subprocess.run(["pwsh", "-NoProfile", "-NoLogo", "-File", str(ROOT / "deploy/r55/voice_job.ps1"), "-Subscription", "s", "-Pace", "0.005", "-Python", sys.executable, *args], capture_output=True, text=True, timeout=120,
                              env={"PATH": f"{base.BIN}:{os.environ['PATH']}", "HOME": str(tmp_path), "ROLLOUT_WORLD": str(w.file)})
        w.said = done.stdout + done.stderr
        return done.returncode
    w.go, w.every = go, lambda: w.load()["parts"][NAME]["properties"]["configuration"]["eventTriggerConfig"]["scale"]["pollingInterval"]
    w.look = lambda: go("-Look", "-Folder", str(tmp_path / "looks"), "-LogWorkspace", "w")
    return w


def test_a_look_is_kept_and_judged_and_changes_nothing(v):
    assert v.look() == 0 and '"verdict": "OK"' in v.said, v.said
    kept, = (v.tmp / "looks").glob("look-*.json")
    doc = json.loads(kept.read_text())
    assert doc["every"] == 60 and len(doc["runs"]) == 2 and doc["logged"] == [f"{NAME}-00000002-x1"] and v.changes == []
    assert v.look() == 0 and len(list((v.tmp / "looks").glob("look-*.json"))) == 2


def test_a_run_that_azures_list_hides_is_hold(v):
    v.edit(lambda x: x.update(list_stands_still=f"{NAME}-00000001"))
    assert v.look() == 2 and '"verdict": "HOLD"' in v.said and "in no list" in v.said, v.said


def test_two_runs_at_once_are_back(v):
    v.edit(lambda x: x["parts"][NAME]["runs"].append(a_run(NAME, 3, start=iso(hours=2), end=iso(hours=1))))
    assert v.look() == 3 and '"verdict": "BACK"' in v.said


@pytest.mark.parametrize("fault", ["loganalytics", "execution list"])
def test_a_look_without_an_answer_is_hold(v, fault):
    v.fault(fault, "refuse", error="ERROR: (AuthorizationFailed)")
    assert v.look() == 2 and "HOLD" in v.said and not list((v.tmp / "looks").glob("look-*.json"))


def sha(v):
    assert v.go("-Back") == 0 and v.changes == [], v.said
    return re.search(r"SHA-256 ([0-9a-f]{64})", v.said)[1]


@pytest.mark.parametrize("lost", [False, True])
def test_the_way_back_changes_how_often_it_looks_and_nothing_else(v, lost):
    before, key = v.load()["parts"][NAME]["properties"], sha(v)
    if lost:
        v.fault("--method patch", "lose")
    assert v.go("-Back", "-Approved", key, "-NobodyElse") == 0 and v.every() == 300 and v.changes == [NAME], v.said
    before["configuration"]["eventTriggerConfig"]["scale"]["pollingInterval"] = 300
    assert v.load()["parts"][NAME]["properties"] == before
    assert v.go("-Back", "-Approved", key, "-NobodyElse") == 0 and v.changes == [NAME]                        # once more: nothing to do


def test_the_approval_of_another_change_changes_nothing(v):
    key = sha(v)
    v.edit(lambda x: x["parts"][NAME]["properties"]["template"]["containers"][0]["env"].append({"name": "X", "value": "y"}))
    assert v.go("-Back", "-Approved", key, "-NobodyElse") == 2 and "not the approved change" in v.said and v.changes == []


def test_a_way_back_that_never_arrives_is_said_and_not_repeated(v):
    key = sha(v)
    v.fault("--method patch", "refuse", error="ERROR: (Conflict)")
    assert v.go("-Back", "-Approved", key, "-NobodyElse") == 2 and "did not arrive" in v.said and v.every() == 60 and sum("--method patch" in c[1] for c in v.load()["calls"]) == 1
