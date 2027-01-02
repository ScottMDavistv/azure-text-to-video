"""Release 5.5 (R213 to R219, offline): the rollout engine in a real PowerShell against a stand-in for Azure's command line.

Nothing here can reach Azure: ``az`` is tools/rollout/rehearsal/az, the world is one file, and time is the number of calls.
Without PowerShell 7 on this computer the tests are skipped; GitHub's runners have it."""
import copy
import http.server
import json
import os
import re
import shutil
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ENGINE, BIN = ROOT / "deploy/r55/Rollout.psm1", ROOT / "tools/rollout/rehearsal"
FULL = os.environ.get("R55_REHEARSAL") == "full"        # every moment; otherwise a few, because each run takes its time
pytestmark = pytest.mark.skipif(not shutil.which("pwsh"), reason="needs PowerShell 7")
OLD, NEW = "registry.example/app@sha256:" + "a" * 64, "registry.example/app@sha256:" + "b" * 64
FACTS = {"pass": True, "admissionStopped": True, "dispatchStopped": True, "plan": "none", "postedNano": "20500000000", "private": "never kept"}
DATED = "2027-01-13T20:00:00+00:00"


def iso(**ago):
    return (datetime.now(timezone.utc) - timedelta(**ago)).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def container(image=OLD, **env):
    return {"name": "c", "image": image, "command": ["python", "main.py"], "env": [{"name": k, "value": v} for k, v in {"SINCE": DATED, **env}.items()], "resources": {"cpu": 0.5, "memory": "1Gi"}}


def a_run(job, n, status="Succeeded", **over):
    r = {"name": f"{job}-{n:08d}", "status": status, "start": iso(hours=5, minutes=n), "end": iso(hours=5, minutes=n - 1), "template": {"containers": [container()]}}
    if status == "Failed":
        r["end"] = None
    return {**r, **over}


def job(name, **over):
    return {"name": name, "location": "East US", "identity": {"type": "UserAssigned"}, "properties": {"provisioningState": "Succeeded", "environmentId": "/env", "workloadProfileName": "small", "template": {"containers": [container()]},
            "configuration": {"replicaTimeout": 240, "replicaRetryLimit": 0, "triggerType": "Event", "eventTriggerConfig": {"scale": {"pollingInterval": 300}}}}, "runs": [a_run(name, n) for n in (1, 2, 3)], **over}


def app(name):
    t = {"containers": [container()], "revisionSuffix": "old"}
    ingress = {"external": False, "traffic": [{"revisionName": f"{name}--old", "weight": 100}, {"revisionName": f"{name}--older", "weight": 0}]}
    return {"name": name, "location": "East US", "properties": {"provisioningState": "Succeeded", "managedEnvironmentId": "/env", "workloadProfileName": None, "template": t, "configuration": {"activeRevisionsMode": "Multiple", "ingress": ingress}}, "revisions": {"old": {"active": True, "template": t}}}


def canon(x):
    """As the engine writes it: names in order, whole numbers without a point."""
    if isinstance(x, dict):
        return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + canon(x[k]) for k in sorted(x)) + "}"
    if isinstance(x, list):
        return "[" + ",".join(canon(v) for v in x) + "]"
    return str(int(x)) if isinstance(x, float) and x == int(x) else json.dumps(x, ensure_ascii=False)


def sha(x):
    return sha256(x.encode()).hexdigest()


def path_of(p, subscription="s"):
    return f"/subscriptions/{subscription}/resourceGroups/{p['group']}/providers/Microsoft.App/{p['kind']}/{p['name']}"


def as_it_is(doc, p, subscription="s"):
    """What read_start.ps1 would write about this part."""
    at, on = path_of(p, subscription), {f"{doc['name']}--{k}": v for k, v in doc.get("revisions", {}).items() if v["active"]}
    revisions = {n: {"id": f"{at}/revisions/{n}".lower(), "made": v.get("created", "2026-12-31T00:00:00+00:00").replace("+00:00", ".000Z"), "image": v["template"]["containers"][0]["image"], "template": sha(canon(v["template"]))} for n, v in on.items()}
    return copy.deepcopy({"id": at, "type": "Microsoft.App/" + p["kind"], **({"revisions": revisions} if "revisions" in doc else {}), **{k: doc[k] for k in ("name", "location", "identity", "properties") if k in doc}, **({"activeRevisions": [f"{doc['name']}--{k}" for k, v in doc["revisions"].items() if v["active"]]} if "revisions" in doc else {})})


ANCHOR = {"name": "5.4.4-I1", "receipt": "d41f7d2f" + "0" * 52 + "a74e", "result": "PASS", "done": {}, "end": None}
WATCH = {"marker": "R55", "equals": {"pass": True}, "keep": ["epoch", "generation"], "in_order": "generation", "runs": 3, "minutes": 900}


def plan(**over):
    parts = {"voice": {"kind": "jobs", "group": "g", "name": "job-voice", "image_now": OLD}, "reader": {"kind": "jobs", "group": "g", "name": "job-reader", "image_now": OLD},
             "api": {"kind": "containerApps", "group": "g", "name": "ca-api", "image_now": OLD}}
    for p in parts.values():
        p["start"] = as_it_is((job if p["kind"] == "jobs" else app)(p["name"]), p)
    return {"name": "a-plan", "built_on": [ANCHOR], "release": "5.5.0", "subscription": "s", "api_version": "2024-03-01", "log_workspace": "w", "ledger_probe": "ledger", "ledger_fresh_seconds": 600, "parts": parts,
            "probes": {"ledger": {"part": "reader", "command": ["python", "-c", "read-ledger"], "seconds": 300, "marker": "R55", "equals": {"pass": True, "admissionStopped": True, "dispatchStopped": True, "plan": "none"}, "keep": ["postedNano"]},
                       "quiet": {"part": "voice", "command": ["python", "-c", "read-services"], "seconds": 300, "marker": "R55", "equals": {"stopped": True, "waiting": 0}, "keep": ["stops"]},
                       "api-new": {"part": "reader", "command": ["python", "-c", "ask-api"], "seconds": 300, "marker": "R55", "equals": {"pass": True}, "keep": [], "settings": False}},
            "gates": ["quiet"], "guards": {"the registry": {"path": "/subscriptions/s/providers/Microsoft.ContainerRegistry/registries/reg?api-version=2023-07-01", "equals": {"properties.publicNetworkAccess": "Disabled"}}},
            "stages": [{"name": "for the MP4", "steps": [{"id": "voice-job", "part": "voice", "image": NEW, "env": {"ONE": "1", "SINCE": DATED}},
                                                         {"id": "api", "part": "api", "image": NEW, "revision": "r550", "no_visitors": True, "probes": ["api-new"]}, {"id": "api-visitors", "part": "api", "traffic": "ca-api--r550"},
                                                         {"id": "api-old-off", "part": "api", "stop_revision": "ca-api--old", "quiet_seconds": 300}]},
                       {"name": "the rest", "steps": [{"id": "reader", "part": "reader", "image": NEW, "watch": WATCH}]}], **over}


class World:
    def __init__(self, tmp):
        self.tmp, self.file, self.folder = tmp, tmp / "world.json", tmp / "run"
        self.plan, self.pace = plan(), 0.003
        reader = job("job-reader", every=25, report={"pass": True, "epoch": 9, "generation": 0})
        self.again = 0
        self.save({"parts": {"job-voice": job("job-voice"), "job-reader": reader, "ca-api": app("ca-api")}, "logs": {}, "reports": {"read-ledger": FACTS, "read-services": {"stopped": True, "waiting": 0, "stops": 4}, "ask-api": {"pass": True}, "'check': 'starts'": {"pass": True}},
                   "others": {"reg": {"properties": {"publicNetworkAccess": "Disabled"}}}, "faults": [], "calls": [], "changes": [], "n": 100,
                   "generation": 500, "took": 3, "run_calls": 3, "prefix": "R55CHECK"})

    def load(self):
        return json.loads(self.file.read_text())

    def save(self, doc):
        self.file.write_text(json.dumps(doc))

    def edit(self, change):
        w = self.load()
        change(w)
        self.save(w)

    def fault(self, match, how, times=1, skip=0, **more):
        self.edit(lambda w: w["faults"].append({"match": match, "how": how, "times": times, "skip": skip, **more}))

    def run(self, *args, plan_sha=None, timeout=300, alone=True):
        text = json.dumps(self.plan)
        (self.tmp / "plan.json").write_text(text)
        sha = plan_sha or sha256(text.encode()).hexdigest()
        line = f"Import-Module '{ENGINE}'; exit (Invoke-Rollout -PlanFile '{self.tmp / 'plan.json'}' -PlanSha256 {sha} -Folder '{self.folder}' -Pace {self.pace} -BeatSeconds 0 {'-NobodyElse' if alone else ''} {' '.join(args)})"
        done = subprocess.run(["pwsh", "-NoProfile", "-NoLogo", "-Command", line], capture_output=True, text=True, timeout=timeout,
                              env={"PATH": f"{BIN}:{os.environ['PATH']}", "HOME": str(self.tmp), "ROLLOUT_WORLD": str(self.file), "ROLLOUT_DEBUG": "1"})
        self.said = done.stdout + done.stderr
        if "another script of this release" in self.said:
            return done.returncode
        self.receipt = json.loads(sorted(self.folder.glob("receipt-*.json"))[-1].read_text())
        return done.returncode

    def finish(self):
        """The evidence, as before every new plan."""
        if list(self.folder.glob("activity-open.json")):
            assert self.go_on("-Settle") == 0 and self.receipt["result"] == "SETTLED", self.said

    def new_plan(self):
        """What is left, as a new plan from a new look: its own start, its own folder."""
        self.finish()
        done = {d["step"] for d in (json.loads(f.read_text()) for f in self.folder.glob("cp-*.json")) if d["state"] == "done"}
        now = self.load()["parts"]
        for p in self.plan["parts"].values():
            p["start"] = as_it_is(now[p["name"]], p, self.plan["subscription"])
            p["image_now"] = p["start"]["properties"]["template"]["containers"][0]["image"]
        for g in self.plan["stages"]:
            g["steps"] = [s for s in g["steps"] if s["id"] not in done]
        import test_r55_rollout_plans as tp
        self.plan["built_on"] = [*self.plan["built_on"], tp.sp.link(self.folder, self.plan["built_on"], pace=self.pace)]
        self.plan.update(stages=[g for g in self.plan["stages"] if g["steps"]], done_before=sorted(done))
        self.again += 1
        self.folder = self.tmp / f"run-{self.again}"

    def go_on(self, *args):
        return self.run("-Continue", self.receipt["last_checkpoint"], *args)

    @property
    def changes(self):
        return [c[0] for c in self.load()["changes"]]

    def image(self, name):
        return self.load()["parts"][name]["properties"]["template"]["containers"][0]["image"]


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


ALL = ["job-voice", "ca-api", "ca-api", "ca-api", "job-reader"]
FIRST = ALL[:4]


def test_a_whole_rollout_changes_each_part_once_in_order_and_says_where_the_time_went(w):
    before = w.load()["parts"]
    assert w.run() == 0, w.said
    assert w.receipt["result"] == "PASS" and w.changes == ALL and all(w.image(n) == NEW for n in ALL)
    env = {e["name"]: e["value"] for e in w.load()["parts"]["job-voice"]["properties"]["template"]["containers"][0]["env"]}
    assert env == {"SINCE": DATED, "ONE": "1"}                                   # a time in a setting is a text and stays one
    for n in set(ALL):                                                            # nothing but the plan's own words changed
        a, b = before[n]["properties"], w.load()["parts"][n]["properties"]
        if n == "ca-api":
            a["configuration"]["ingress"]["traffic"] = [{"weight": 100, "revisionName": "ca-api--r550"}]
        assert a["configuration"] == b["configuration"] and {**a["template"]["containers"][0], "image": 0, "env": 0} == {**b["template"]["containers"][0], "image": 0, "env": 0}
    r = w.receipt
    assert [p["name"] for p in r["phases"]][1:3] == ["Stage 1: for the MP4", "Stage 2: the rest"] and sum(p["az_calls"] for p in r["phases"]) == len(w.load()["calls"])
    assert abs(r["seconds"] - r["waited_seconds"] - r["az_seconds"] - r["own_seconds"]) < 1 and r["az_seconds"] > 0 and all(set(p["waits"]) <= {"run", "proof", "retry", "outage"} for p in r["phases"])
    kept = "".join(p.read_text() for p in w.folder.rglob("*") if p.is_file())
    assert "never kept" not in kept and "never kept" not in w.said
    back = json.loads((w.folder / "back-voice-job.json").read_text())
    assert back["template"] == before["job-voice"]["properties"]["template"]


def test_looking_only_changes_nothing(w):
    assert w.run("-CheckOnly") == 0, w.said
    assert w.receipt["result"] == "CHECKED" and w.changes == [] and not list(w.folder.glob("cp-*")) and not list(w.folder.glob("back-*"))
    assert w.run() == 0, w.said


@pytest.mark.parametrize("change,why", [
    (lambda p: p["stages"][0]["steps"][0].update(image="registry.example/app:latest"), "full digest"), (lambda p: p["stages"][0]["steps"][0]["env"].update(FAL_KEY="x"), "does not belong"),
    (lambda p: p["stages"][0]["steps"][1].pop("revision"), "new revision"), (lambda p: p["stages"][0]["steps"][1].update(id="voice-job"), "name of its own"), (lambda p: p.update(ledger_probe="x"), "check x"),
    (lambda p: p["parts"]["voice"].update(image_now=NEW), "starts from"), (lambda p: p["stages"][0]["steps"][0]["env"].update(X="@@VALUE@@"), "does not belong")])
def test_a_plan_that_is_not_whole_changes_nothing(w, change, why):
    change(w.plan)
    assert w.run() == 2 and why in w.receipt["why"] and w.changes == []


def test_another_plan_than_the_approved_one_changes_nothing(w):
    assert w.run(plan_sha="0" * 64) == 2 and "approved" in w.receipt["why"] and w.load()["calls"] == []


@pytest.mark.parametrize("facts", [{"dispatchStopped": False}, {"plan": "a1"}, {"pass": False}, {"postedNano": None}])
def test_a_ledger_that_is_not_stopped_and_idle_changes_nothing(w, facts):
    w.edit(lambda x: x["reports"].update({"read-ledger": {**FACTS, **facts}}))
    assert w.run() == 2 and "the check ledger" in w.receipt["why"] and w.changes == []


def test_a_ledger_that_moves_during_the_rollout_stops_it(w):
    assert w.run("-Stage", "1") == 0, w.said
    w.edit(lambda x: x["reports"].update({"read-ledger": {**FACTS, "postedNano": "1"}}))
    assert w.go_on() == 2 and "are not as they were" in w.receipt["why"] and w.changes == FIRST


# ------------------------------------------------------------------ R214: stops and going on
def test_going_on_after_a_stage_repeats_nothing_and_needs_the_owners_word(w):
    assert w.run("-Stage", "1") == 0 and w.receipt["result"] == "STAGE DONE"
    assert w.run() == 2 and "-Continue" in w.receipt["why"] and w.run("-Continue", "0" * 64) == 2 and w.changes == FIRST
    assert w.go_on() == 0, w.said
    assert w.receipt["result"] == "PASS" and w.changes == ALL


def test_a_lost_answer_to_a_change_is_looked_up_and_never_sent_again(w):
    w.fault("--method patch", "lose")
    assert w.run() == 0, w.said
    assert w.changes == ALL and "Nothing is sent again" in w.said


def test_a_change_that_never_arrived_stops_and_is_not_repeated_by_going_on(w):
    w.fault("--method patch", "refuse", error="ERROR: Conflict")
    w.pace = 0.00001
    assert w.run() == 2 and "did not arrive" in w.receipt["why"] and w.changes == []
    assert w.go_on() == 2 and "did not arrive" in w.receipt["why"] and w.changes == []


@pytest.mark.parametrize("at", range(0, 330, 9) if FULL else (30, 90, 200, 290))
def test_cut_off_at_any_moment_it_goes_on_without_sending_anything_twice(w, at):
    """The program dies hard at the n-th call to Azure; a new one goes on."""
    w.edit(lambda x: x["faults"].append({"match": "", "how": "refuse", "times": 10**6, "skip": at, "error": "ERROR: gone"}))
    first = w.run()
    w.edit(lambda x: x["faults"].clear())
    last = w.receipt["last_checkpoint"]
    again = ["-Continue", last] if last else []
    code = first and w.run(*again)
    if code and "nobody knows" in w.receipt["why"]:
        # cut off in the very moment in which something was asked for: only ADMIN can say that Azure never took it
        last, changes = w.receipt["last_checkpoint"], w.changes
        again = ["-Continue", last] if last else []
        code = w.run(*again, "-Evidence", evidence(w))
        assert w.changes[:len(changes)] == changes and "closed by ADMIN's evidence" in w.said, w.said
    if code:
        # it was a change. This plan never sends it again; what is left is a new plan, once everything is settled
        assert "Azure never took it" in w.receipt["why"], w.said
        assert w.go_on("-Settle") == 0 and w.receipt["result"] == "SETTLED", w.said
        w.new_plan()
        assert w.run() == 0, w.said
    assert w.receipt["result"] == "PASS" and w.changes == ALL and w.load()['parts']['ca-api']['revisions']['old']['active'] is False


def test_a_part_that_moved_while_the_rollout_was_stopped_stops_it(w):
    assert w.run("-Stage", "1") == 0
    w.edit(lambda x: x["parts"]["job-voice"]["properties"]["template"]["containers"][0]["env"].append({"name": "X", "value": "y"}))
    assert w.go_on() == 2 and "voice is not as" in w.receipt["why"] and w.changes == FIRST


@pytest.mark.parametrize("how", ["changed", "removed", "foreign"])
def test_a_checkpoint_that_was_touched_is_no_authority(w, how):
    assert w.run("-Stage", "1") == 0
    last, files = w.receipt["last_checkpoint"], sorted(w.folder.glob("cp-*.json"))
    if how == "changed":
        files[1].write_text(files[1].read_text().replace('"voice-job"', '"voice-jub"'))
    if how == "removed":
        files[1].unlink()
    if how == "foreign":
        w.plan["release"] = "5.5.1"
    assert w.run("-Continue", last) == 2 and ("checkpoint" in w.receipt["why"] or "belongs to another plan" in w.receipt["why"]) and w.changes == FIRST


def test_something_else_changing_a_part_right_before_its_step_stops_it(w):
    """After the last careful look, and before the change would be sent."""
    def later(x):
        x["parts"]["job-voice"]["pending"] = {"at": 40, "body": {"properties": {"template": {"containers": [container(OTHER="x")]}}}}
    w.edit(later)
    assert w.run() == 2 and w.changes == [] and re.search("voice (changed|is not as)", w.receipt["why"]), w.receipt


# ------------------------------------------------------------------ R215: old proofs
def shows(w, name):
    return sum("execution show" in c[1] and name in c[1] for c in w.load()["calls"])


def test_old_runs_are_proven_once_and_a_changed_or_new_one_always(w):
    assert w.run("-CheckOnly") == 0
    first = shows(w, "job-voice-0")
    assert first == 3 and w.run("-CheckOnly") == 0 and shows(w, "job-voice-0") == first
    w.edit(lambda x: x["parts"]["job-voice"]["runs"].append(a_run("job-voice", 4)))
    assert w.run("-CheckOnly") == 0 and shows(w, "job-voice-0") == first + 1
    w.edit(lambda x: x["parts"]["job-voice"].update(runs=[r for r in x["parts"]["job-voice"]["runs"] if r["name"] != "job-voice-00000004"]))                       # Azure drops the oldest: its proof goes too
    assert w.run("-CheckOnly") == 0
    w.edit(lambda x: x["parts"]["job-voice"]["runs"][0].update(end=iso(hours=1)))
    assert w.run("-CheckOnly") == 2 and "changed after it was proven" in w.receipt["why"]


def test_a_failed_run_without_an_end_needs_age_and_nothing_left_of_it(w):
    w.edit(lambda x: x["parts"]["job-voice"]["runs"].append(a_run("job-voice", 9, "Failed")))
    assert w.run("-CheckOnly") == 0 and "5 proven now" in w.said                    # with our own check's run
    w.edit(lambda x: x["parts"]["job-voice"]["runs"].append(a_run("job-voice", 8, "Failed", alive=True)))
    assert w.run("-CheckOnly") == 2 and "is not over" in w.receipt["why"] and w.receipt["result"] != "CHECKED"      # an open run is never "checked"
    assert w.run() == 2 and "is not over" in w.receipt["why"] and w.changes == []


def test_a_run_listed_twice_is_read_again_and_never_repaired(w):
    w.fault("execution list", "twice", times=2)
    assert w.run("-CheckOnly") == 0 and "listed twice" in w.said
    w.fault("execution list", "twice", times=99)
    assert w.run("-CheckOnly") == 2 and "twice" in w.receipt["why"]


# ------------------------------------------------------------------ R216: reads
def test_too_many_requests_is_waited_for_and_a_real_refusal_is_not(w):
    w.fault("--method get", "refuse", times=3, error="ERROR: (TooManyRequests) 429")
    assert w.run("-CheckOnly") == 0 and "retry" in w.receipt["phases"][0]["waits"], w.said
    n = len(w.load()["calls"])
    w.fault("--method get", "refuse", times=1, error="ERROR: (AuthorizationFailed)")
    assert w.run("-CheckOnly") == 2 and "a read failed" in w.receipt["why"] and "AuthorizationFailed" in w.receipt["why"] and len(w.load()["calls"]) - n == 3
    w.fault("--method get", "refuse", times=999, error="ERROR: timed out")
    assert w.run("-CheckOnly") == 2 and "did not answer in 6 tries" in w.receipt["why"] and "Azure does not answer" in w.said


# ------------------------------------------------------------------ R217: reports
def test_three_runs_in_a_row_with_numbers_that_follow(w):
    assert w.run() == 0, w.said
    kept = [json.loads(p.read_text()) for p in w.folder.glob("evidence-job-reader-0*.json")]
    numbers = sorted(k["report"]["generation"] for k in kept)[-3:]
    assert numbers == list(range(numbers[0], numbers[0] + 3)) and all(set(k["report"]) == {"epoch", "generation"} for k in kept)


def reader(w, **over):
    def change(x):
        x["parts"]["job-reader"].update(**over)
    w.edit(change)


@pytest.mark.parametrize("report,why", [(None, "has no report"), ({"pass": False, "epoch": 9, "generation": 0}, "were not seen in"), ({"pass": True, "generation": 0}, "were not seen in")])
def test_no_report_or_a_bad_one_is_never_three_good_runs(w, report, why):
    reader(w, report=report)
    w.plan["stages"][1]["steps"][0]["watch"] = {**WATCH, "minutes": 1}
    w.pace = 0.02 if report else 0.001
    if report is None:
        w.plan["stages"][1]["steps"][0]["watch"]["minutes"] = 10**5
    assert w.run() == 2 and why in w.receipt["why"], w.receipt["why"]


def test_two_different_reports_of_one_run_prove_nothing(w):
    def doubled(x):
        x["logs"] = {}
        x["reports"]["read-ledger"] = FACTS
    w.edit(doubled)
    assert w.run("-Stage", "1") == 0
    w.fault("loganalytics", "refuse", times=0, error="")
    text = BIN.joinpath("az").read_text()
    other = w.tmp / "bin"
    other.mkdir()
    (other / "az").write_text(text.replace('["noise", world.get("prefix", "R55") + " " + json.dumps(doc)]', '["R55 " + json.dumps(doc), "R55 " + json.dumps({**doc, "epoch": 10})]'))
    (other / "az").chmod(0o755)
    import test_r55_rollout as me
    keep, me.BIN = me.BIN, other
    try:
        assert w.go_on() == 2 and "different reports" in w.receipt["why"], w.receipt["why"]
    finally:
        me.BIN = keep


def test_a_report_that_only_the_lasting_log_has_does_not_count(w):
    """Review V14, round 3: two reports, obtained one independently of the other."""
    w.edit(lambda x: x.update(own_logs_gone=True))
    for look in (["-CheckOnly"], []):
        assert w.run(*look) == 2 and "one alone does not count" in w.receipt["why"] and w.changes == [], w.receipt["why"]


def test_scheduled_runs_whose_own_log_is_gone_are_no_good_runs(w):
    w.plan["stages"][1]["steps"][0]["watch"]["minutes"] = 300
    assert w.run("-Stage", "1") == 0
    w.edit(lambda x: x["faults"].append({"match": "job logs show -g g -n job-reader --execution job-reader-0", "how": "refuse", "error": "ERROR: (ResourceNotFound)", "times": 10**6, "skip": 0}))
    assert w.go_on() == 2 and "only one of the two logs has it" in w.said and "were not seen in" in w.receipt["why"], w.said[-1500:]


def test_the_same_report_twice_is_one_report(w):
    w.pace = 0.005                                                            # a slow machine needs longer than 18 s for three runs in a row
    w.edit(lambda x: x.update(double_logs=True))
    assert w.run() == 0, w.said


def test_a_run_that_fails_during_the_watch_or_runs_something_else_stops_it(w):
    assert w.run("-Stage", "1") == 0
    saved = copy.deepcopy(w.load())
    w.edit(lambda x: x["parts"]["job-reader"]["runs"].append({**a_run("job-reader", 77, "Failed"), "start": iso(minutes=-1), "alive": True}))
    assert w.go_on() == 2 and w.changes == FIRST or "ended as Failed" in w.receipt["why"]
    w.save(saved)


def test_an_unhealthy_new_revision_stops_before_the_next_part(w):
    w.edit(lambda x: x.update(health="Unhealthy"))
    assert w.run() == 2 and "Unhealthy" in w.receipt["why"] and w.changes == ALL[:2]


def test_a_new_api_that_fails_its_check_gets_no_visitors(w):
    w.edit(lambda x: x["reports"].update({"ask-api": {"pass": False}}))
    assert w.run() == 2 and "check api-new" in w.receipt["why"] and w.changes == ALL[:2]
    assert w.load()["parts"]["ca-api"]["properties"]["configuration"]["ingress"]["traffic"][0] == {"revisionName": "ca-api--old", "weight": 100}


def test_a_revision_that_runs_something_else_than_the_app_says_stops_it(w):
    w.edit(lambda x: x.update(revision_differs={"containers": [container(OTHER="x")]}))
    assert w.run() == 2 and "does not run the approved" in w.receipt["why"] and w.changes == ALL[:2]


def test_an_old_revision_that_lingers_is_not_called_stopped(w):
    w.edit(lambda x: x["parts"]["ca-api"]["revisions"]["old"].update(lingers=True))
    assert w.run() == 2 and "did not arrive" in w.receipt["why"] and w.changes == FIRST


@pytest.mark.parametrize("change", [{"stopped": False}, {"waiting": 1}])
def test_voice_services_that_are_not_stopped_and_empty_change_nothing(w, change):
    w.edit(lambda x: x["reports"]["read-services"].update(change))
    assert w.run() == 2 and "check quiet" in w.receipt["why"] and w.changes == []


def test_a_stop_that_was_lifted_and_pressed_again_meanwhile_is_noticed(w):
    assert w.run("-Stage", "1") == 0
    w.edit(lambda x: x["reports"]["read-services"].update(stops=5))
    assert w.go_on() == 2 and "services are not as they were" in w.receipt["why"] and w.changes == FIRST


def test_a_registry_that_is_open_changes_nothing(w):
    w.edit(lambda x: x["others"]["reg"]["properties"].update(publicNetworkAccess="Enabled"))
    assert w.run() == 2 and "the registry" in w.receipt["why"] and w.changes == []


def test_a_change_to_another_part_is_noticed_before_the_next_change(w):
    def later(x):
        x["parts"]["job-reader"]["pending"] = {"at": 60, "body": {"properties": {"template": {"containers": [container(OTHER="x")]}}}}
    w.edit(later)
    assert w.run() == 2 and re.search("reader (is not as|changed while)", w.receipt["why"]) and "job-reader" not in w.changes


@pytest.fixture
def page():
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(401 if self.path == "/closed" or self.path.startswith("/projects/") else 200)
            self.send_header("X-Video-Trace-Id", self.headers.get("X-Video-Trace-Id", ""))
            self.end_headers()
            self.wfile.write(b"page")

        def log_message(self, *a):
            pass
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_port}"
    s.shutdown()


@pytest.mark.parametrize("good", [True, False])
def test_the_page_is_looked_at_from_outside(w, page, good):
    w.plan["stages"][0]["steps"][2]["web"] = [{"name": "the page", "url": page + "/", "status": 200, "sha256": sha256(b"page" if good else b"other").hexdigest(), "echo": "X-Video-Trace-Id"}, {"name": "closed", "url": page + "/closed", "status": 401}]
    assert w.run("-Stage", "1") == (0 if good else 2), w.said
    assert good or ("another page" in w.receipt["why"] and w.changes == ALL[:3])


# ------------------------------------------------------------------ R218: what is said
def test_every_wait_says_what_it_waits_for_and_no_private_word(w):
    assert w.run() == 0
    assert "waiting for a scheduled run: job-reader (" in w.said and "a job is working" in w.said and "min more" in w.said and "time left unknown" in w.said
    assert not re.search(r"20500000000|never kept", w.said)


def test_the_script_has_one_place_that_changes_azure_and_it_never_repeats():
    text = ENGINE.read_text()
    assert len(re.findall(r"Send-Azure '(?:patch|put|delete)'", text)) == 1 and len(re.findall(r"Send-Azure '", text)) == 3
    assert len(re.findall(r"= Send-Step ", text)) == 1 and "SendAgain" not in text + (ENGINE.parent / "rollout.ps1").read_text()
    assert not re.search(r"--method',? '?(?:put|delete)|az (?:containerapp|keyvault|role)[^\n]*(?:update|delete|create|set)", text)


def test_a_run_in_progress_is_waited_for_before_its_job_is_changed(w):
    w.edit(lambda x: x["parts"]["job-voice"]["runs"].append(a_run("job-voice", 9, "Running", start=iso(seconds=20), end=None, ends_after=25, report=None)))
    assert w.run() == 0, w.said
    assert "so that every run has a proven end" in w.said and w.changes == ALL


def test_a_run_that_never_ends_changes_nothing(w):
    w.edit(lambda x: x["parts"]["job-voice"]["runs"].append(a_run("job-voice", 9, "Running", start=iso(seconds=20), end=None)))
    assert w.run() == 2 and "is not over, or its end is not proven" in w.receipt["why"] and w.changes == []


# ------------------------------------------------------------------ R217: a report of several lines, as the balance reader writes it
LINES = {"seen": {"stage": "observation"}, "matched": {"stage": "reconciliation"}, "over": {"stage": "completed_tick"}}
SEVERAL = {"marker": "R55", "lines": LINES, "equals": {"seen.ok": True, "over.ok": True}, "same": [["seen.generation", "matched.generation", "over.generation"], ["matched.requests", "matched.bills"]],
           "least": {"over.recorded": 4}, "keep": ["over.generation"], "in_order": "over.generation", "runs": 3, "minutes": 60}


def several(w, **over):
    """Every run writes three lines. ``over``: what is different in which of them; None: that line is missing."""
    def change(x):
        x["lines"] = [{"stage": "observation", "ok": True}, {"stage": "reconciliation", "requests": 2, "bills": 2}, {"stage": "completed_tick", "ok": True, "recorded": 4}]
        x["lines"] = [{**d, **(over.get(d["stage"]) or {})} for d in x["lines"] if d["stage"] not in over or over[d["stage"]] is not None]
    w.edit(change)
    w.plan["stages"][1]["steps"][0]["watch"] = {**SEVERAL, "minutes": 900 if not over else 60}


def test_a_report_of_several_lines_counts_only_whole(w):
    several(w)
    assert w.run() == 0, w.said
    kept = [json.loads(p.read_text())["report"] for p in w.folder.glob("evidence-job-reader-0*")]
    assert len(kept) == 3 and all(set(k) == {"over.generation"} for k in kept)


@pytest.mark.parametrize("over,why", [({"reconciliation": None}, "its report is not complete"), ({"reconciliation": {"bills": 1}}, "are not the same"), ({"observation": {"ok": False}}, "seen.ok is not what"),
                                      ({"completed_tick": {"recorded": 3}}, "is less than 4"), ({"observation": {"generation": 7}}, "are not the same")])
def test_a_report_of_several_lines_that_is_not_right_does_not_count(w, over, why):
    several(w, **over)
    w.pace = 0.003
    w.plan["stages"][1]["steps"][0]["watch"]["minutes"] = 200 if None in over.values() else 60      # a missing line is asked for twelve times first
    assert w.run() == 2 and why in w.said and "were not seen" in w.receipt["why"], w.said[-1500:]


def test_names_that_powershell_has_a_meaning_of_its_own_for_are_ordinary_names(w):
    """``keys``, ``values`` and ``count`` may be the name of a part, and may stand in what Azure answers."""
    w.plan["parts"] = {"keys": w.plan["parts"].pop("voice"), "values": w.plan["parts"].pop("reader"), **w.plan["parts"]}
    for g in w.plan["stages"]:
        for s in g["steps"]:
            s["part"] = {"voice": "keys", "reader": "values"}.get(s["part"], s["part"])
    for q in w.plan["probes"].values():
        q["part"] = {"voice": "keys", "reader": "values"}[q["part"]]
    w.edit(lambda x: x["parts"]["job-voice"]["properties"]["template"]["containers"][0].update(probes=[{"keys": "a", "values": "b", "count": 1}]))
    w.plan["parts"]["keys"]["start"] = as_it_is(w.load()["parts"]["job-voice"], w.plan["parts"]["keys"])
    assert w.run() == 0 and w.changes == ALL, w.said
    assert w.load()["parts"]["job-voice"]["properties"]["template"]["containers"][0]["probes"] == [{"keys": "a", "values": "b", "count": 1}]


def test_a_change_beside_such_a_name_is_noticed(w):
    w.edit(lambda x: x["parts"]["job-reader"]["properties"]["template"]["containers"][0].update(odd={"keys": ["same"], "other": 1}))
    w.plan["parts"]["reader"]["start"] = as_it_is(w.load()["parts"]["job-reader"], w.plan["parts"]["reader"])
    assert w.run("-Stage", "1") == 0
    w.edit(lambda x: x["parts"]["job-reader"]["properties"]["template"]["containers"][0]["odd"].update(other=2))
    assert w.go_on() == 2 and "reader is not as" in w.receipt["why"]


# ------------------------------------------------------------------ review V14
@pytest.mark.parametrize("name,change,where", [
    ("job-voice", lambda p: p["properties"].update(workloadProfileName="big"), "workloadProfileName"), ("job-voice", lambda p: p["identity"].update(type="None"), "identity.type"),
    ("ca-api", lambda p: p["properties"].update(managedEnvironmentId="/other"), "managedEnvironmentId"), ("job-reader", lambda p: p["properties"]["template"]["containers"][0]["env"].append({"name": "X", "value": "private-value"}), "template.containers[0].env"),
    ("ca-api", lambda p: p["revisions"].update(older={"active": True, "template": {"containers": [container()]}}), "other revisions are active"), ("ca-api", lambda p: p["properties"]["configuration"]["ingress"].update(external=True), "ingress.external")])
def test_number_1_only_the_approved_state_is_a_beginning(w, name, change, where):
    """The image is the approved one in every case; that alone is not enough."""
    w.edit(lambda x: change(x["parts"][name]))
    for look in (["-CheckOnly"], []):
        assert w.run(*look) == 2 and "is not as it was approved" in w.receipt["why"] and where in w.receipt["why"], w.receipt["why"]
    assert "private-value" not in w.said and w.changes == []


def test_number_1_a_plan_without_the_start_is_refused(w):
    del w.plan["parts"]["api"]["start"]
    assert w.run() == 2 and "how api is at the start" in w.receipt["why"] and w.load()["calls"] == []


def test_number_1_a_revision_that_wakes_up_meanwhile_is_noticed(w):
    assert w.run("-Stage", "1") == 0
    w.edit(lambda x: x["parts"]["ca-api"]["revisions"]["old"].update(active=True))
    assert w.go_on() == 2 and "api is not as" in w.receipt["why"] and w.changes == FIRST


def test_number_2_nothing_is_sent_on_an_old_proof(w):
    """Every proof is too old at once: nothing is ever sent, and the engine says why."""
    w.plan["ledger_fresh_seconds"] = 0
    assert w.run() == 2 and "too old" in w.receipt["why"] and w.changes == []


def test_number_2_a_slow_checkpoint_withdraws_the_change_and_looks_again(w):
    """The disk takes its time between the last look and the sending."""
    slow = w.tmp / "slow.psm1"
    text = ENGINE.read_text()
    line = "    $t = Canon $d; $b = [Text.Encoding]::UTF8.GetBytes($t)\n    $f = [IO.File]::Open((Join-Path $script:S.dir"
    assert text.count(line) == 1
    slow.write_text(text.replace(line, "    if ($State -ceq 'intent' -and $d.n -eq 2) { $script:S.rest.at = $script:S.rest.at.AddSeconds(-61) }\n" + line))
    import test_r55_rollout as me
    keep, me.ENGINE = me.ENGINE, slow
    try:
        assert w.run() == 0, w.said
    finally:
        me.ENGINE = keep
    states = [(d["step"], d["state"]) for d in (json.loads(f.read_text()) for f in sorted(w.folder.glob("cp-*.json")))]
    assert states[1:5] == [("voice-job", "intent"), ("voice-job", "not-sent"), ("voice-job", "intent"), ("voice-job", "arrived")] and w.changes == ALL


def test_number_3_nothing_follows_before_the_old_revision_is_proven_stopped_twice(w):
    w.plan["stages"][0]["steps"][3]["quiet_seconds"] = 3000
    w.pace = 0.002
    assert w.run() == 0, w.said
    calls = [c for c in w.load()["calls"]]
    off = next(i for i, c in enumerate(calls) if "deactivate" in c[1])
    proofs = [c for c in calls[off:] if "replica list" in c[1] and "--revision ca-api--old" in c[1]]
    change = next(c for c in calls[off:] if "--method patch" in c[1])
    first, last = datetime.fromisoformat(proofs[0][0]), datetime.fromisoformat(proofs[-1][0])
    assert (last - first).total_seconds() >= 6 and proofs[-1][0] < change[0] and "proven twice, 3000 s apart" in w.said


def test_number_3_a_revision_that_comes_back_in_the_quiet_time_stops_it(w):
    w.plan["stages"][0]["steps"][3]["quiet_seconds"] = 4000
    w.pace = 0.002
    t = threading.Thread(target=w.run)
    t.start()
    while "proven" not in getattr(w, "said", "") and t.is_alive():
        if "deactivate" in w.file.read_text():
            threading.Event().wait(3)
            (w.tmp / "world.json.lock").touch()
            import fcntl
            with open(w.tmp / "world.json.lock", "w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                w.edit(lambda x: x["parts"]["ca-api"]["revisions"]["old"].update(lingers=True))
            break
        threading.Event().wait(0.1)
    t.join()
    assert w.receipt["result"] == "STOPPED" and "a copy of it still runs" in w.receipt["why"] and w.changes == FIRST, w.receipt


def test_number_5_each_check_is_written_down_before_it_is_asked_for(w):
    w.fault("/start", "lose")
    assert w.run("-CheckOnly") == 2 and "gave no name" in w.receipt["why"]
    notes = sorted(p.name for p in (w.tmp / ".r55-rollout/notes").iterdir())
    assert notes == ["ask-0001.json"] and w.run("-CheckOnly") == 0 and "it ran as job-reader-h" in w.said, w.said


def test_number_6_an_answer_about_another_job_or_another_run_is_no_evidence(w):
    w.edit(lambda x: x.update(odd_job="job-other"))
    assert w.run("-CheckOnly") == 2 and "not about this run of this job" in w.receipt["why"]
    w.edit(lambda x: (x.pop("odd_job"), x["reports"]["read-ledger"].update(run="job-reader-h0001")))
    assert w.run("-CheckOnly") == 2 and "not about its own run" in w.receipt["why"]


def test_number_6_a_list_of_runs_that_stands_still_proves_nothing(w):
    """Azure's own fault of June 2026: new runs are not in the list, and a job at work looks idle."""
    w.edit(lambda x: x.update(list_stands_still="job-reader-00000003"))
    assert w.run() == 2 and "does not show run" in w.receipt["why"] and w.changes == []


def test_number_6_the_evidence_names_everything_it_stands_on(w):
    assert w.run() == 0, w.said
    kept = [json.loads(p.read_text()) for p in w.folder.glob("evidence-*.json")]
    assert kept and all({"id", "run", "part", "status", "start", "end", "shape", "face", "plan", "report"} <= set(k) and k["id"].endswith("/executions/" + k["run"]) for k in kept)


def test_number_7_a_step_without_what_it_needs_is_refused(w):
    w.plan["stages"][0]["steps"][2]["needs"] = ["voice-job", "something-else"]
    assert w.run() == 2 and "needs something-else first" in w.receipt["why"] and w.load()["calls"] == []


def test_number_7_the_new_settings_are_tried_before_the_job_gets_them(w):
    """The check runs with the new image and settings. When it fails, the job itself was never touched."""
    w.plan["stages"][0]["steps"][0]["before"] = ["quiet"]
    assert w.run("-Stage", "1") == 0, w.said
    runs = [r for r in w.load()["parts"]["job-voice"]["runs"] if "-h" in r["name"]]
    first = next(r for r in runs if r["template"]["containers"][0]["image"] == NEW)
    change = next(c for c in w.load()["calls"] if "--method patch" in c[1])
    assert {e["name"]: e["value"] for e in first["template"]["containers"][0]["env"]}["ONE"] == "1" and first["start"] <= change[0]


def test_number_7_a_new_program_that_does_not_start_is_never_installed(w):
    w.edit(lambda x: x["reports"].update({"'check': 'starts'": {"pass": False}}))
    assert w.run() == 2 and "the check starts" in w.receipt["why"] and w.changes == []


def test_a_way_back_that_was_touched_stops_it(w):
    assert w.run("-Stage", "1") == 0
    f = w.folder / "back-voice-job.json"
    f.write_text(f.read_text().replace("small", "large"))
    assert w.go_on() == 2 and "the way back of voice-job" in w.receipt["why"] and w.changes == FIRST


def test_how_everything_is_now_is_read_and_only_read(w):
    (w.tmp / "raw.json").write_text(json.dumps(w.plan))

    def read(out):
        line = f"Import-Module '{ENGINE}'; exit (Read-Start -PlanFile '{w.tmp / 'raw.json'}' -Subscription s -OutFile '{w.tmp / out}')"
        return subprocess.run(["pwsh", "-NoProfile", "-NoLogo", "-Command", line], capture_output=True, text=True, timeout=120, env={"PATH": f"{BIN}:{os.environ['PATH']}", "HOME": str(w.tmp), "ROLLOUT_WORLD": str(w.file)})
    done = read("start.json")
    assert done.returncode == 0, done.stdout + done.stderr
    got = json.loads((w.tmp / "start.json").read_text())
    for k, p in w.plan["parts"].items():
        assert got[k]["properties"] == p["start"]["properties"] and got[k].get("activeRevisions") == p["start"].get("activeRevisions")
        p["start"] = got[k]
    assert w.changes == [] and w.run("-CheckOnly") == 0, w.said
    w.edit(lambda x: x["parts"]["job-voice"]["properties"]["configuration"].update(secrets=[{"name": "a", "value": "private-value"}]))
    done = read("again.json")
    assert done.returncode == 2 and not (w.tmp / "again.json").exists() and "private-value" not in done.stdout + done.stderr


# ------------------------------------------------------------------ review V14, round 3: the six points of the agreed plan
HOME = ".r55-rollout"
def evidence(w, **over):
    """What ADMIN writes about the newest open question, and its SHA-256."""
    ask = [f for f in sorted(notes(w).glob("ask-*.json")) if not f.with_name(f.name.replace("ask-", "run-")).exists()][-1]
    file = ask.with_name(ask.name.replace("ask-", "evidence-"))
    file.write_text(json.dumps({**EVIDENCE, "note": sha(ask.read_text()), "number": json.loads(ask.read_text())["number"], "seen_at": iso(minutes=-1), **over}))
    return sha(file.read_text())


EVIDENCE = {"outcome": "not accepted", "seen_where": "Azure portal, job-reader, execution history", "what_it_says": "The request with this number ended with 409 before a run was made", "seen_by": "ADMIN", "reviewed_by": "WorkSpace"}


def notes(w):
    return w.tmp / HOME / "notes"


@pytest.mark.parametrize("change,where", [
    (lambda x: x.update(odd_resource={"ca-api": "/subscriptions/s/resourceGroups/other/providers/Microsoft.App/containerApps/ca-api"}), "about another resource"),
    (lambda x: x["parts"]["ca-api"].update(name="ca-other"), "about another resource"),
    (lambda x: x["parts"]["ca-api"]["revisions"]["old"].update(created="2027-01-01T00:00:00+00:00"), "another one under the same name"),
    (lambda x: x["parts"]["ca-api"]["revisions"]["old"].update(template={"containers": [container(OTHER="x")]}), "another one under the same name"),
    (lambda x: x["parts"]["ca-api"]["revisions"]["old"].update(created=None), "does not say which revision"),
    (lambda x: x["parts"]["ca-api"]["properties"]["configuration"]["ingress"]["traffic"][1].update(label="blue"), "ingress.traffic"),
    (lambda x: x["parts"]["ca-api"]["properties"]["configuration"]["ingress"]["traffic"].pop(1), "ingress.traffic"),
    (lambda x: x["parts"]["ca-api"]["properties"]["configuration"]["ingress"]["traffic"][1].pop("weight"), "not readable")])
def test_point_1_the_same_name_is_not_enough(w, change, where):
    w.edit(change)
    assert w.run() == 2 and where in w.receipt["why"] and w.changes == [], w.receipt["why"]


def test_point_1_a_label_stays_where_it_is_and_its_move_is_noticed(w):
    """Labels can hang on a revision without visitors."""
    def labels(x):
        x["parts"]["ca-api"]["properties"]["configuration"]["ingress"]["traffic"] = [{"revisionName": "ca-api--old", "weight": 100, "label": "green"}, {"revisionName": "ca-api--older", "weight": 0, "label": "blue"}]
    w.edit(labels)
    w.plan["parts"]["api"]["start"] = as_it_is(w.load()["parts"]["ca-api"], w.plan["parts"]["api"])
    assert w.run("-Stage", "1") == 0, w.said
    now = w.load()["parts"]["ca-api"]["properties"]["configuration"]["ingress"]["traffic"]
    assert sorted((t["revisionName"], t["weight"], t.get("label")) for t in now) == [("ca-api--old", 0, "green"), ("ca-api--older", 0, "blue"), ("ca-api--r550", 100, None)]

    def moved(x):
        for t in x["parts"]["ca-api"]["properties"]["configuration"]["ingress"]["traffic"]:
            if t.get("label") == "blue":
                t["revisionName"] = "ca-api--r999"
    w.edit(moved)
    assert w.go_on() == 2 and "api is not as" in w.receipt["why"] and w.changes == FIRST


THEIRS = "$x = [System.IO.FileStream]::new((Join-Path ([Environment]::GetFolderPath('UserProfile')) '.azure-text-to-video-maintenance.lock'), 'OpenOrCreate', 'ReadWrite', 'None')"      # the line of Lane 3's old_entries.ps1


@pytest.mark.parametrize("take", [f"Import-Module '{ENGINE}'; $x = Enter-OnlyOne 'another'; if (-not $x) {{ exit 9 }}", THEIRS], ids=["ours", "the old keys' script"])
def test_point_2_two_scripts_never_run_at_once(w, take):
    line = take + "; Write-Host 'HELD'; Start-Sleep 60"
    other = subprocess.Popen(["pwsh", "-NoProfile", "-NoLogo", "-Command", line], stdout=subprocess.PIPE, text=True, env={"PATH": os.environ["PATH"], "HOME": str(w.tmp)})
    try:
        assert "HELD" in other.stdout.readline()
        assert w.run() == 2 and "another script of this release is at work" in w.said and w.load()["calls"] == [] and not w.folder.exists()
    finally:
        other.kill()                                                     # dies without a word; the system gives the lock back
        other.wait()
    assert w.run("-CheckOnly") == 0, w.said


def test_point_2_nothing_is_changed_without_admins_word(w):
    assert w.run(alone=False) == 2 and "-NobodyElse" in w.receipt["why"] and w.load()["calls"] == []
    assert w.run("-CheckOnly", alone=False) == 0 and w.changes == []


def event(w, **over):
    e = {"from": 0, "category": {"value": "Administrative"}, "operationName": {"value": "Microsoft.App/containerApps/write"}, "resourceId": path_of(w.plan["parts"]["api"]), "correlationId": "11111111-2222-4333-8444-555555555555",
         "operationId": "x", "eventTimestamp": iso(hours=-1), "status": {"value": "Succeeded"}, "subStatus": {"value": "OK"}}
    return {**e, **over}


@pytest.mark.parametrize("over,why", [
    ({}, "no script of ours sent"), ({"operationName": {"value": "Microsoft.App/jobs/start/action"}}, "no script of ours sent"), ({"operationName": {"value": "Microsoft.Storage/storageAccounts/listKeys/action"}}, "no script of ours sent"),
    ({"correlationId": None}, "not readable"), ({"category": None}, "not readable"), ({"category": {"value": "Something"}}, "no script of ours sent")])
def test_point_2_what_nobody_of_us_sent_stops_it(w, over, why):
    """Also a change that was undone again between two of our looks: the state is the same, the log is not."""
    w.edit(lambda x: x.update(activity=[event(w, **over)]))
    assert w.run() == 2 and why in w.receipt["why"] and w.changes == [], w.receipt["why"]


def test_point_2_reading_and_azures_own_remarks_and_the_time_before_are_no_changes(w):
    w.edit(lambda x: x.update(activity=[event(w, operationName={"value": "Microsoft.App/jobs/getAuthToken/action"}), event(w, category={"value": "Policy"}), event(w, eventTimestamp=iso(hours=2))]))
    assert w.run("-Stage", "1") == 0, w.said
    w.finish()
    assert w.receipt["activity_confirmed"] is True and w.receipt["nobody_else"] is True


@pytest.mark.parametrize("fault,why", [({"how": "refuse", "error": "ERROR: (AuthorizationFailed)", "times": 10**6}, "a read failed: activity log"), ({"how": "lose", "error": "ERROR: (Gone)", "times": 10**6}, "a read failed: activity log")])
def test_point_2_a_log_that_does_not_answer_is_no_empty_log(w, fault, why):
    w.edit(lambda x: x["faults"].append({"match": "activity-log", "skip": 0, **fault}))
    assert w.run() == 2 and why in w.receipt["why"] and w.changes == []


def test_point_2_without_our_own_last_change_in_the_log_there_is_no_pass(w):
    w.edit(lambda x: x.update(activity_late=10**6))
    w.pace = 0.00001
    assert w.run("-Stage", "1") == 2 and "does not show our" in w.receipt["why"] and w.receipt["activity_confirmed"] is False
    assert list(w.folder.glob("activity-open.json"))                       # the next run looks again from the same moment
    w.edit(lambda x: [e.update({"from": 0}) for e in x["activity"]] and x.update(activity_late=2))
    w.pace = 0.001
    changes = w.changes
    assert w.go_on("-Stage", "1") == 0 and w.changes == changes, w.said
    w.finish()
    assert w.receipt["activity_confirmed"] is True


def test_point_2_a_look_that_failed_does_not_hold_what_admin_did_before_the_rollout_against_it(w):
    w.edit(lambda x: x["reports"]["read-services"].update(stopped=False))
    assert w.run("-CheckOnly") == 2 and list(w.folder.glob("activity-open.json"))
    w.edit(lambda x: (x["reports"]["read-services"].update(stopped=True), x.update(activity=[*x["activity"], event(w, eventTimestamp=iso())])))
    import time
    time.sleep(1.1)
    assert w.run("-Stage", "1") == 0, w.said


def test_point_2_our_own_number_on_something_else_or_twice_stops_it(w):
    assert w.run("-Stage", "1") == 0
    ours = next(e for e in w.load()["activity"] if e["operationName"]["value"].endswith("jobs/write"))
    open_ = w.folder / "activity-open.json"
    open_.write_text(json.dumps({"since": iso(hours=1)}))
    for more, why in (({"operationId": "again"}, "twice"), ({"resourceId": path_of(w.plan["parts"]["api"])}, "under the number of our")):
        w.edit(lambda x, more=more: x["activity"].append({**ours, **more}))
        assert w.go_on() == 2 and why in w.receipt["why"] and w.changes == FIRST, w.receipt["why"]
        w.edit(lambda x, more=more: x["activity"].remove({**ours, **more}))


@pytest.mark.parametrize("change,why", [
    (lambda x: x.update(revision_says={"ca-api--old": {"active": None}}), "does not say whether"), (lambda x: x.update(revision_says={"ca-api--old": {"trafficWeight": None}}), "does not say whether"),
    (lambda x: x.update(revision_says={"ca-api--old": {"active": "false"}}), "does not say whether"), (lambda x: x.update(revision_says={"ca-api--old": {"trafficWeight": "0"}}), "does not say whether"),
    (lambda x: x.update(revision_says={"ca-api--old": {"createdTime": iso()}}), "another revision under the same name"), (lambda x: x.update(revision_says={"ca-api--old": {"template": {"containers": [container(NEW)]}}}), "another revision under the same name"),
    (lambda x: x.update(no_copies_list=True), "no list of the copies")])
def test_point_3_what_is_missing_is_no_zero_and_no_empty_list(w, change, why):
    w.edit(change)
    assert w.run() == 2 and why in w.receipt["why"] and w.changes == FIRST, w.receipt["why"]


def test_point_3_both_proofs_stand_in_the_checkpoint(w):
    assert w.run("-Stage", "1") == 0, w.said
    cp = [json.loads(f.read_text()) for f in sorted(w.folder.glob("cp-*.json"))][-1]
    proof, = cp["stopped"]
    assert cp["step"] == "api-old-off" and proof["revision"] == "ca-api--old" and proof["who"]["image"] == OLD and proof["first"] < proof["second"] and proof["quiet"] == 300


def test_point_3_an_old_program_needs_its_five_minutes_in_every_part(w):
    w.plan["stages"][0]["steps"][3]["quiet_seconds"] = 60
    assert w.run() == 2 and "300 s apart" in w.receipt["why"] and w.load()["calls"] == []


def test_point_3_a_run_of_the_old_program_that_outlives_the_change_stops_it(w):
    """It began with the old program right before the change, and nobody saw it then."""
    late = a_run("job-voice", 9, status="Running", start=iso(), end=None)
    slow = w.tmp / "late.psm1"
    text = ENGINE.read_text()
    line = "    $script:S.base[$part] = $after\n"
    assert text.count(line) == 1
    (w.tmp / "late.json").write_text(json.dumps(late))
    slow.write_text(text.replace(line, f"    $x = Get-Content -Raw '{w.file}' | ConvertFrom-Json -AsHashtable -Depth 60 -DateKind String; $x.parts.'job-voice'.runs += (Get-Content -Raw '{w.tmp / 'late.json'}' | ConvertFrom-Json -AsHashtable -Depth 60 -DateKind String); if ($step.id -ceq 'voice-job') {{ [IO.File]::WriteAllText('{w.file}', ($x | ConvertTo-Json -Depth 60)) }}\n" + line))
    import test_r55_rollout as me
    keep, me.ENGINE = me.ENGINE, slow
    w.pace = 0.0005
    try:
        assert w.run() == 2 and "job-voice-00000009 is not over" in w.receipt["why"] and w.changes == ["job-voice"], w.receipt["why"]
    finally:
        me.ENGINE = keep


def lost_check(w, **more):
    w.fault("/start", "refuse", error=more.pop("error", "ERROR: connection was reset"), **more)
    assert w.run("-CheckOnly") == 2
    return w.receipt["why"]


def test_point_4_an_open_question_stays_open_whatever_comes_later(w):
    """The list shows no run with its number, and the log shows later starts of ours. Neither says that it never ran."""
    assert "gave no name" in lost_check(w)
    w.edit(lambda x: x.update(activity=[event(w, operationName={"value": "Microsoft.App/jobs/start/action"}, eventTimestamp=iso(hours=3))]))
    starts = sum("/start" in c[1] for c in w.load()["calls"])
    for _ in range(2):
        assert w.run("-CheckOnly") == 2 and "nobody knows what became of the check" in w.receipt["why"], w.receipt["why"]
    assert sum("/start" in c[1] for c in w.load()["calls"]) == starts and not list(notes(w).glob("run-*.json"))
    w.folder = w.tmp / "another-plan"                                       # another rollout of this computer stops at it too
    w.plan["release"] = "5.5.0, another"
    assert w.run() == 2 and "nobody knows" in w.receipt["why"] and w.changes == []


def test_point_4_azures_own_refusal_closes_it_and_nothing_less(w):
    assert "What counts is its own log" in lost_check(w, error="ERROR: (Conflict) busy", logged="Conflict")          # a clear answer alone closes nothing
    assert not list(notes(w).glob("run-0001.json")) and w.run("-CheckOnly") == 0 and "says that it was refused" in w.said, w.said
    assert json.loads((notes(w) / "run-0001.json").read_text())["refused"] == "Conflict"
    assert "gave no name" in lost_check(w, logged="Conflict")                                     # the answer was lost; the log has it
    assert w.run("-CheckOnly") == 0 and "says that it was refused" in w.said, w.said
    assert "gave no name" in lost_check(w, logged="GatewayTimeout")                                # failed, but not refused
    assert w.run("-CheckOnly") == 2 and "nobody knows" in w.receipt["why"]


@pytest.mark.parametrize("more", [{"operationId": "another"}, {"operationName": {"value": "Microsoft.App/jobs/write"}}, {"resourceId": "/subscriptions/s/resourceGroups/g/providers/Microsoft.App/jobs/job-voice"},
                                  {"status": {"value": "Succeeded"}}, {"status": {"value": "Accepted"}}, {"subStatus": {"value": "InternalServerError"}}, {"category": {"value": "Policy"}}])
def test_point_4_a_refusal_with_anything_beside_it_is_none(w, more):
    """Same number, but another record, operation or resource, or a word against it: the note stays open and nothing is asked again."""
    lost_check(w, logged="Conflict")
    failed = next(e for e in w.load()["activity"] if e["status"]["value"] == "Failed")
    w.edit(lambda x: x["activity"].append({**failed, **more}))
    starts = sum("/start" in c[1] for c in w.load()["calls"])
    assert w.run("-CheckOnly") == 2 and not list(notes(w).glob("run-*.json")) and sum("/start" in c[1] for c in w.load()["calls"]) == starts, w.receipt["why"]
    assert "nobody knows" in w.receipt["why"], w.receipt["why"]


def test_point_4_a_run_is_known_by_its_number_and_only_one_may_have_it(w):
    w.fault("/start", "lose")
    assert w.run("-CheckOnly") == 2
    w.edit(lambda x: x["parts"]["job-reader"]["runs"].append({**x["parts"]["job-reader"]["runs"][-1], "name": "job-reader-h9999", "status": "Succeeded", "end": iso()}))
    assert w.run("-CheckOnly") == 2 and "ran 2 times" in w.receipt["why"], w.receipt["why"]
    w.edit(lambda x: x["parts"]["job-reader"]["runs"].pop())
    assert w.run("-CheckOnly") == 0 and "it ran as job-reader-h" in w.said
    kept = json.loads((notes(w) / "run-0001.json").read_text())
    assert kept["status"] == "Succeeded" and kept["end"] and kept["id"].endswith(kept["run"])


def test_point_4_admins_evidence_is_whole_reviewed_and_approved(w):
    lost_check(w)
    ask = (notes(w) / "ask-0001.json").read_text()
    run = json.loads(ask)["path"] + "/executions/job-reader-h0555"
    ended = {"outcome": "ended", "run": run, "status": "Succeeded", "start": iso(minutes=-0.2), "end": iso(minutes=-0.5)}
    bad = (({"note": "0" * 64}, "not about"), ({"number": "0"}, "not about"), ({"outcome": "probably not"}, "neither"), ({"what_it_says": "it never ran"}, "statement alone"), ({"seen_at": iso(hours=9)}, "not seen after"),
           ({"reviewed_by": "ADMIN"}, "second reader"), ({"reviewed_by": " admin "}, "second reader"), ({"seen_by": ""}, "second reader"), ({"seen_by": None}, "second reader"), ({"reviewed_by": None}, "second reader"), ({"outcome": "ended"}, "does not name the run"),
           ({**ended, "start": None}, "does not name the run"), ({**ended, "run": run.replace("job-reader/", "job-voice/")}, "does not name the run"), ({**ended, "status": "Running"}, "does not name the run"),
           ({**ended, "start": iso(hours=3)}, "do not fit"), ({**ended, "end": iso(hours=3)}, "do not fit"), ({**ended, "end": iso(minutes=-3)}, "do not fit"))
    for over, why in bad:
        assert w.run("-CheckOnly", "-Evidence", evidence(w, **over)) == 2 and why in w.receipt["why"], (over, w.receipt["why"])
    assert not list(notes(w).glob("run-*.json"))
    good = evidence(w)
    assert w.run("-CheckOnly") == 2 and "needs ADMIN's approval" in w.receipt["why"]
    assert w.run("-CheckOnly", "-Evidence", good) == 0 and "closed by ADMIN's evidence" in w.said, w.said
    assert w.run("-CheckOnly") == 0


def test_point_4_evidence_against_azures_own_word_closes_nothing(w):
    """ADMIN's file says that Azure did not take it; Azure's log says that it did. Then: he names a run that Azure describes otherwise."""
    lost_check(w, logged="Conflict")
    w.edit(lambda x: [e.update(status={"value": "Accepted"}) for e in x["activity"] if e["status"]["value"] == "Failed"])
    assert w.run("-CheckOnly", "-Evidence", evidence(w)) == 2 and "says that it did" in w.receipt["why"], w.receipt["why"]
    path = json.loads(sorted(notes(w).glob("ask-*.json"))[-1].read_text())["path"]
    over = {"outcome": "ended", "run": path + "/executions/job-reader-00000003", "status": "Succeeded", "start": iso(), "end": iso(minutes=-0.5)}
    assert w.run("-CheckOnly", "-Evidence", evidence(w, **over)) == 2 and "something else about job-reader-00000003 than Azure" in w.receipt["why"], w.receipt["why"]
    assert not list(notes(w).glob("run-*.json"))


def hidden(x, **over):
    """A run that Azure's list does not show; only the lasting log knows its name."""
    x["parts"]["job-reader"]["runs"].append({**a_run("job-reader", 50), "start": iso(minutes=2), "end": iso(minutes=1), **over})
    x["logs"]["job-reader-00000050"] = ["it said something"]
    x["hide"] = ["job-reader-00000050"]


def test_point_5_a_list_that_lacks_a_run_is_refused_however_short_it_is(w):
    """Three runs in the list, and the log names a fourth, ended long ago."""
    w.edit(hidden)
    for look in (["-CheckOnly"], []):
        assert w.run(*look) == 2 and "is not whole: job-reader-00000050 is missing" in w.receipt["why"] and w.changes == [], w.receipt["why"]
    w.edit(lambda x: x.update(hide=[]))
    assert w.run("-CheckOnly") == 0, w.said


def test_point_5_a_list_that_lost_what_it_had_or_what_we_started_is_refused(w):
    assert w.run("-CheckOnly") == 0, w.said
    w.edit(lambda x: x.update(hide=["job-reader-00000002"]))                       # proven the last time; an older one is still there
    assert w.run("-CheckOnly") == 2 and "is not whole" in w.receipt["why"] and "older ones are still in it" in w.receipt["why"], w.receipt["why"]
    ours = next(r["name"] for r in w.load()["parts"]["job-reader"]["runs"] if "-h" in r["name"])
    w.edit(lambda x: (x.update(hide=[ours]), x["logs"].pop(ours)))                 # the log lost it too; our own note still knows it
    assert w.run("-CheckOnly") == 2 and f"is not whole: {ours} is missing" in w.receipt["why"], w.receipt["why"]


@pytest.mark.parametrize("over", [{"status": "Running", "end": None}, {"status": "Unknown", "end": None}])
def test_point_5_a_hidden_run_without_a_proven_end_stops_it_although_everything_is_stopped(w, over):
    w.edit(lambda x: hidden(x, start=iso(hours=2), **over))
    assert w.run() == 2 and "job-reader-00000050 is missing" in w.receipt["why"] and w.changes == [], w.receipt["why"]


def test_point_5_an_inventory_that_is_not_whole_stops_it(w):
    w.edit(lambda x: x["logs"].update({"job-reader-00000077": ["I was here"]}))
    assert w.run() == 2 and "job-reader-00000077 is missing" in w.receipt["why"] and w.changes == []
    w.edit(lambda x: (x["logs"].pop("job-reader-00000077"), x.update(lasting_cut=True)))
    assert w.run() == 2 and "no whole answer" in w.receipt["why"] and w.changes == []
    w.edit(lambda x: (x.pop("lasting_cut"), x["parts"]["job-reader"].update(runs=[a_run("job-reader", n, start=iso(minutes=5), end=iso(minutes=4)) for n in range(1, 101)])))
    assert w.run() == 2 and "is cut off" in w.receipt["why"] and w.changes == []


def test_point_5_an_unknown_record_is_never_dropped_silently(w):
    """It could be a run of this job. Only another job that the plan knows by its longer name is another job."""
    w.edit(lambda x: x["logs"].update({"job-reader-two-00000001": ["something"]}))
    assert w.run("-CheckOnly") == 2 and "nobody knows what it is: job-reader-two-00000001" in w.receipt["why"], w.receipt["why"]
    w.plan["other_jobs"] = ["job-reader-two"]
    w.folder = w.tmp / "knows-it"
    assert w.run("-CheckOnly") == 0, w.said


def test_point_5_both_logs_say_the_same_or_there_is_no_pass(w):
    w.edit(lambda x: x.update(lasting={"job-reader-h0101": ['R55CHECK {"pass": true, "run": "job-reader-h0101", "admissionStopped": false}']}))
    assert w.run("-CheckOnly") == 2 and "says something else about run job-reader-h0101" in w.receipt["why"], w.receipt["why"]


def test_point_5_a_report_that_the_lasting_log_never_shows_is_no_pass(w):
    w.edit(lambda x: x.update(lasting={"job-reader-h0101": []}))
    w.pace = 0.00001
    assert w.run("-CheckOnly") == 2 and "has no report of run job-reader-h0101" in w.receipt["why"]
    w.edit(lambda x: x.pop("lasting"))
    w.pace = 0.001
    assert w.run("-CheckOnly") == 0 and not list(w.folder.glob("twice-*.json")), w.said


def test_point_6_the_rollout_begins_only_where_the_last_one_ended(w):
    import test_r55_rollout_plans as tp
    assert w.run("-Stage", "1") == 0, w.said
    w.new_plan()
    assert w.plan["built_on"][-1]["done"]["api-old-off"] == ["ca-api--old"] and w.plan["built_on"][-1]["result"] == "SETTLED"
    for change, why in ((lambda e: e["voice"].update(face="0" * 64), "voice is not as the last rollout left it"), (lambda e: e["api"]["revisions"]["ca-api--r550"].update(made="2026-01-01T00:00:00.000Z"), "api is not as the last rollout left it")):
        keep = copy.deepcopy(w.plan)
        change(w.plan["built_on"][-1]["end"])
        w.folder = w.tmp / f"odd-{why[:3]}"
        assert w.run() == 2 and why in w.receipt["why"] and w.changes == FIRST, w.receipt["why"]
        w.plan = keep
    w.folder = w.tmp / "next"
    assert w.run() == 0 and w.changes == ALL, w.said
    w.finish()
    first, second = w.tmp / "run", w.tmp / "next"
    anchor = w.tmp / "544.json"
    anchor.write_text('{"result": "PASS"}')
    mark = sha('{"result": "PASS"}')
    with pytest.raises(tp.sp.NotWhole, match="other receipts"):                     # the test's plans name another first receipt
        tp.sp.chain([anchor, first], pace=w.pace, anchor=mark)
    links = tp.sp.link(first, [ANCHOR], pace=w.pace)
    assert tp.sp.link(second, [ANCHOR, links], pace=w.pace)["done"] == {"reader": []}


@pytest.mark.parametrize("how,why", [("gone", "is not in its place"), ("changed", "is not in its place"), ("no receipt", "has no receipt"), ("look only", "has no receipt"), ("receipt of something else", "does not belong to its checkpoints"),
                                     ("plan changed", "is not in its place"), ("one proof", "is not proven stopped twice"), ("too close", "is not proven stopped twice"), ("another before", "other receipts")])
def test_point_6_each_link_of_the_chain_is_read(w, how, why):
    import test_r55_rollout_plans as tp
    assert w.run("-Stage", "1") == 0, w.said
    w.finish()
    cps, before = sorted(w.folder.glob("cp-*.json")), [ANCHOR]
    *older, receipt = sorted(w.folder.glob("receipt-*.json"))
    for f in older:
        f.unlink()
    said = json.loads(receipt.read_text())

    def last(change):
        doc = json.loads(cps[-1].read_text())
        change(doc)
        cps[-1].write_text(canon(doc))
        receipt.write_text(json.dumps({**said, "last_checkpoint": sha(cps[-1].read_text())}))
    {"gone": lambda: cps[2].unlink(), "changed": lambda: cps[1].write_text(cps[1].read_text().replace("voice-job", "voice-jub")), "no receipt": receipt.unlink, "look only": lambda: receipt.write_text(json.dumps({**said, "check_only": True})),
     "receipt of something else": lambda: receipt.write_text(json.dumps({**said, "last_checkpoint": "0" * 64})), "plan changed": lambda: (w.folder / "plan.json").write_text((w.folder / "plan.json").read_text() + " "),
     "one proof": lambda: last(lambda d: d.update(stopped=[])), "too close": lambda: last(lambda d: d["stopped"][0].update(second=d["stopped"][0]["first"])), "another before": lambda: before.append(ANCHOR)}[how]()
    with pytest.raises(tp.sp.NotWhole, match=why):
        tp.sp.link(w.folder, before, pace=w.pace)


# ------------------------------------------------------------------ review V14, round 3
def patched(w, old, new, times=1):
    """The engine with one more line, as if the computer were slow or something happened at exactly this moment."""
    text = ENGINE.read_text()
    assert text.count(old) == times, text.count(old)
    file = w.tmp / "patched.psm1"
    file.write_text(text.replace(old, new))
    return file


def run_with(w, engine, *args):
    import test_r55_rollout as me
    keep, me.ENGINE = me.ENGINE, engine
    try:
        return w.run(*args)
    finally:
        me.ENGINE = keep


def states(w):
    return [(d["step"], d["state"]) for d in (json.loads(f.read_text()) for f in sorted(w.folder.glob("cp-*.json")))]


@pytest.mark.parametrize("what", ["ledger", "rest"])
def test_round_3_the_clock_moves_on_while_the_note_is_written(w, what):
    """The note is there, then the proofs are too old: nothing is sent, and both papers say so. Then everything is looked at again."""
    line = "    $script:S.asked[$Doc.number] = @{ file = $f; ask = $Doc; closed = $null }\n"
    slow = patched(w, line, line + f"    if ($Doc.Contains('step') -and -not $script:S.Contains('slow')) {{ $script:S.slow = 1; $script:S.{what}.at = $script:S.{what}.at.AddSeconds(-900) }}\n")
    assert run_with(w, slow) == 0, w.said
    assert states(w)[1:5] == [("voice-job", "intent"), ("voice-job", "not-sent"), ("voice-job", "intent"), ("voice-job", "arrived")] and w.changes == ALL
    kept = [json.loads(f.read_text()) for f in sorted(notes(w).glob("run-*.json"))]
    assert sum("withdrawn" in k for k in kept) == 1 and sum("done" in k for k in kept) == len(ALL)


def test_round_3_when_every_note_takes_too_long_nothing_is_ever_sent(w):
    line = "    $script:S.asked[$Doc.number] = @{ file = $f; ask = $Doc; closed = $null }\n"
    slow = patched(w, line, line + "    if ($Doc.Contains('step')) { $script:S.ledger.at = $script:S.ledger.at.AddSeconds(-900) }\n")
    assert run_with(w, slow) == 2 and "no quiet moment" in w.receipt["why"] and w.changes == [], w.receipt["why"]


LOOKED = "    Say \"  Azure's activity log shows every change and start of ours"


def last_look_open(w):
    """The first stage ends well, and its very last proof is newer than both logs."""
    slow = patched(w, LOOKED, "    $script:S.ledger.at = $script:S.ledger.at.AddSeconds(-900)\n" + LOOKED)
    assert run_with(w, slow, "-Stage", "1", "-ScriptSha", sha(ENGINE.read_text())) == 0, w.said                 # the same rollout goes on with the real engine


def test_round_3_the_clock_moves_on_during_the_last_wait_for_the_log(w):
    """The proof from before the wait is too old at the end: a new one is made, and it is named in the receipt."""
    last_look_open(w)
    assert w.receipt["last_look"] and {f.name[6:-5] for f in w.folder.glob("twice-*.json")} == set(w.receipt["last_look"])
    assert w.run("-Stage", "1") == 2                                             # (without its last checkpoint)


def test_round_3_what_was_resumed_during_the_last_wait_is_no_pass(w):
    """ADMIN pressed Resume while the script waited for Azure's log. The proof from before the wait would still have been good."""
    change = f"    $x = Get-Content -Raw '{w.file}' | ConvertFrom-Json -AsHashtable -Depth 60 -DateKind String; $x.reports.'read-ledger'.admissionStopped = $false; [IO.File]::WriteAllText('{w.file}', ($x | ConvertTo-Json -Depth 60)); $script:S.ledger.at = $script:S.ledger.at.AddSeconds(-900)\n"
    assert run_with(w, patched(w, LOOKED, change + LOOKED)) == 2 and "admissionStopped" in w.receipt["why"] and w.receipt["result"] == "STOPPED", w.receipt["why"]


@pytest.mark.parametrize("over", [{"end": iso(hours=7)}, {"start": iso(hours=-3), "end": iso(hours=-4)}, {"end": iso(hours=-2)}, {"end": "yesterday"}, {"start": None}, {"start": "x"}, {"status": "Succeeded", "end": None}, {"status": "Stopped", "end": None}])
def test_round_3_impossible_or_missing_times_of_an_ended_run_hold_everything(w, over):
    w.edit(lambda x: x["parts"]["job-voice"]["runs"][1].update(over))
    assert w.run() == 2 and "times are missing or impossible" in w.receipt["why"] and w.changes == [], w.receipt["why"]


def test_round_3_a_run_that_came_and_went_right_before_the_change_needs_its_end_too(w):
    """It is first seen in the very last look: ended, but without an end."""
    line = "            # written down first, then the age is asked once more;"
    late = json.dumps(a_run("job-voice", 9, start=iso(minutes=2), end=None))
    (w.tmp / "late.json").write_text(late)
    hook = "            Confirm-Now; if ($job -and (Confirm-OldRuns"
    add = f"            if ($job -and -not $script:S.Contains('hooked')) {{ $script:S.hooked = 1; $x = Get-Content -Raw '{w.file}' | ConvertFrom-Json -AsHashtable -Depth 60 -DateKind String; $x.parts.'job-voice'.runs += (Get-Content -Raw '{w.tmp / 'late.json'}' | ConvertFrom-Json -AsHashtable -Depth 60 -DateKind String); [IO.File]::WriteAllText('{w.file}', ($x | ConvertTo-Json -Depth 60)) }}\n"
    assert ENGINE.read_text().count(line) == 1
    assert run_with(w, patched(w, hook, add + hook)) == 2 and "run job-voice-00000009 says Succeeded, but its times" in w.receipt["why"] and w.changes == [], w.receipt["why"]


def lost_change(w):
    """The first change was asked for, and nobody knows whether Azure took it."""
    w.fault("--method patch", "refuse", error="ERROR: connection was reset")
    w.pace = 0.00001
    assert w.run() == 2 and "nobody knows whether Azure took it" in w.receipt["why"] and w.changes == [], w.receipt["why"]
    w.pace = 0.001


def test_round_3_while_a_change_is_open_no_other_plan_can_be_sealed_or_run(w):
    import test_r55_rollout_plans as tp
    lost_change(w)
    with pytest.raises(tp.sp.NotWhole, match="has not finished its evidence"):
        tp.sp.link(w.folder, [ANCHOR], pace=0.00001)
    for f in (*w.folder.glob("twice-*.json"), *w.folder.glob("activity-open.json")):      # and with all other evidence there, the open change itself
        f.rename(f.with_name("aside-" + f.name))
    with pytest.raises(tp.sp.NotWhole, match="nobody knows yet what became of voice-job"):
        tp.sp.link(w.folder, [ANCHOR], pace=0.00001)
    for f in w.folder.glob("aside-*"):
        f.rename(f.with_name(f.name[6:]))
    first, w.folder, w.plan["release"] = w.folder, w.tmp / "another", "5.5.0, another"
    for look in (["-CheckOnly"], []):
        assert w.run(*look) == 2 and "which another rollout or script sent" in w.receipt["why"] and w.changes == [], w.receipt["why"]
    w.folder, w.plan["release"] = first, "5.5.0"
    w.run("-CheckOnly")                                                           # only so that the next line has its last checkpoint
    w.pace = 0.00001
    assert w.go_on("-Settle") == 2 and "nobody knows whether Azure took it" in w.receipt["why"]
    w.pace = 0.001
    found = evidence(w)
    assert w.go_on("-Settle", "-Evidence", found) == 0 and w.receipt["result"] == "SETTLED" and states(w)[-1] == ("voice-job", "never"), w.said
    got = tp.sp.link(w.folder, [ANCHOR], pace=w.pace)
    assert got["done"] == {} and w.changes == []
    assert w.go_on() == 2 and "Azure never took this change" in w.receipt["why"] and w.changes == []          # this plan never sends it again


def test_round_3_a_change_that_azure_refused_by_its_own_word_is_settled_by_it(w):
    w.fault("--method patch", "refuse", error="ERROR: connection was reset", logged="Conflict")
    w.pace = 0.00001
    assert w.run() == 2 and "Azure never took it; that is proven" in w.receipt["why"] and states(w)[-1] == ("voice-job", "never"), w.receipt["why"]
    w.pace = 0.001
    assert w.go_on("-Settle") == 0 and w.changes == [], w.said


def test_round_3_evidence_against_what_azure_shows_settles_nothing(w):
    """ADMIN wrote that Azure never took it, but the part is already as the change would have made it."""
    lost_change(w)
    found = evidence(w)
    w.edit(lambda x: x["parts"]["job-voice"]["properties"]["template"]["containers"][0].update(image=NEW))
    assert w.go_on("-Settle", "-Evidence", found) == 2 and "voice is neither as before nor as after" in w.receipt["why"] and ("voice-job", "never") not in states(w), w.receipt["why"]


def test_round_3_a_step_that_arrived_but_is_not_good_can_be_left_by_a_new_plan_and_is_not_called_done(w):
    import test_r55_rollout_plans as tp
    w.edit(lambda x: x.update(health="Unhealthy"))
    assert w.run() == 2 and "Unhealthy" in w.receipt["why"] and w.changes == ["job-voice", "ca-api"]
    assert w.go_on("-Settle") == 0, w.said
    got = tp.sp.link(w.folder, [ANCHOR], pace=w.pace)
    assert list(got["done"]) == ["voice-job"] and got["not_good"] == ["api"] and got["end"]["api"]["revisions"] is None


def test_round_3_the_chain_remembers_a_part_that_a_plan_in_between_does_not_name(w):
    """First plan: voice job and API. Second: only the reader. The API is changed by hand before the second or before the third."""
    import test_r55_rollout_plans as tp
    assert w.run("-Stage", "1") == 0, w.said
    w.new_plan()
    del w.plan["parts"]["api"]
    del w.plan["probes"]["api-new"]
    by_hand = lambda x: x["parts"]["ca-api"]["properties"]["template"]["containers"][0]["env"].append({"name": "X", "value": "by hand"})  # noqa: E731
    before = w.load()["parts"]["ca-api"]
    w.edit(by_hand)
    assert w.run() == 2 and "api is not as the last rollout left it" in w.receipt["why"] and w.changes == FIRST, w.receipt["why"]
    w.edit(lambda x: x["parts"].update({"ca-api": before}))
    w.folder = w.tmp / "second"
    assert w.run() == 0 and w.changes == ALL, w.said
    w.finish()
    links = [*w.plan["built_on"], tp.sp.link(w.folder, w.plan["built_on"], pace=w.pace)]
    assert links[-1]["end"]["api"] == links[-2]["end"]["api"] and links[-1]["end"]["api"]["who"]["name"] == "ca-api"          # the last proven state goes on
    w.edit(by_hand)
    w.plan = {**plan(), "built_on": links}
    for p in w.plan["parts"].values():
        p["start"] = as_it_is(w.load()["parts"][p["name"]], p)
        p["image_now"] = p["start"]["properties"]["template"]["containers"][0]["image"]
    w.folder = w.tmp / "third"
    assert w.run() == 2 and "api is not as the last rollout left it" in w.receipt["why"] and w.changes == ALL, w.receipt["why"]


# ------------------------------------------------------------------ review V14, round 4
def world_edit(w, change, once="hooked"):
    """One line of PowerShell for ``patched``: the world changes at exactly this moment, once. ``change`` works on ``$x``."""
    return f"    if (-not $script:S.Contains('{once}')) {{ $script:S.{once} = 1; $x = Get-Content -Raw '{w.file}' | ConvertFrom-Json -AsHashtable -Depth 60 -DateKind String; {change}; [IO.File]::WriteAllText('{w.file}', ($x | ConvertTo-Json -Depth 60)) }}\n"


def sealable(w, pace=None):
    import test_r55_rollout_plans as tp
    try:
        return tp.sp.link(w.folder, [ANCHOR], pace=pace or w.pace)
    except tp.sp.NotWhole as no:
        return str(no)


def test_round_4_a_foreign_action_near_the_end_is_never_forgotten(w):
    """It appears after the first long look at Azure's log, and before the end."""
    (w.tmp / "foreign.json").write_text(json.dumps(event(w, operationName={"value": "Microsoft.App/jobs/start/action"}, eventTimestamp=iso(minutes=-1))))
    hook = world_edit(w, f"$x.activity += (Get-Content -Raw '{w.tmp / 'foreign.json'}' | ConvertFrom-Json -AsHashtable -Depth 20 -DateKind String)")
    assert run_with(w, patched(w, LOOKED, hook + LOOKED), "-ScriptSha", sha(ENGINE.read_text())) == 2 and "no script of ours sent" in w.receipt["why"] and w.changes == ALL, w.receipt["why"]
    assert w.receipt["activity_confirmed"] is False and list(w.folder.glob("activity-open.json")) and "not finished its evidence" in sealable(w)
    assert w.go_on("-Settle") == 2 and "no script of ours sent" in w.receipt["why"], w.receipt["why"]                 # looked at from the same moment
    assert "not finished its evidence" in sealable(w)


@pytest.mark.parametrize("left", [0, 1])
def test_round_4_a_list_that_loses_its_runs_in_the_last_look_sends_nothing(w, left):
    """Empty, or only the newest is left. The lasting log does not name the lost ones yet."""
    hook = "            Confirm-Now; if ($job -and (Confirm-OldRuns"
    lose = world_edit(w, f"$r = @($x.parts.'job-voice'.runs | ForEach-Object {{ $_.name }}); $x.hide = @($r | Select-Object -SkipLast {left}); foreach ($k in $x.hide) {{ $x.logs.Remove($k) }}")
    assert run_with(w, patched(w, hook, "            if ($job) {" + lose.strip() + "}\n" + hook)) == 2 and "is not whole: job-voice-h" in w.receipt["why"] and w.changes == [], w.receipt["why"]


def test_round_4_a_young_run_that_was_proven_may_not_be_gone(w):
    """It is not ours, and nothing older is left in the list."""
    w.edit(lambda x: x["parts"]["job-voice"].update(runs=[a_run("job-voice", 1, start=iso(minutes=30), end=iso(minutes=29))]))
    assert w.run("-CheckOnly") == 0, w.said
    w.edit(lambda x: x.update(hide=["job-voice-00000001"]))
    assert w.run("-CheckOnly") == 2 and "job-voice-00000001 is gone, and it is too young for that" in w.receipt["why"], w.receipt["why"]


def test_round_4_an_empty_list_is_not_whole_when_runs_were_proven_before(w):
    """A job in which we start nothing; its runs are hours old."""
    w.edit(lambda x: x["parts"].update({"job-extra": job("job-extra")}))
    w.plan["parts"]["extra"] = {"kind": "jobs", "group": "g", "name": "job-extra", "image_now": OLD}
    w.plan["parts"]["extra"]["start"] = as_it_is(w.load()["parts"]["job-extra"], w.plan["parts"]["extra"])
    assert w.run("-CheckOnly") == 0, w.said
    w.edit(lambda x: x.update(hide=[r["name"] for r in x["parts"]["job-extra"]["runs"]]))
    assert w.run("-CheckOnly") == 2 and "runs of extra is empty, and 3 runs of it were proven before" in w.receipt["why"], w.receipt["why"]


def test_round_4_the_next_plan_waits_until_the_last_look_stands_in_both_logs(w):
    last_look_open(w)
    assert w.receipt["result"] == "STAGE DONE" and w.receipt["evidence"] == "open" and w.receipt["activity_confirmed"] is False
    assert f"-Settle -Continue {w.receipt['last_checkpoint']}" in w.said and list(w.folder.glob("activity-open.json"))
    assert "not finished its evidence" in sealable(w)
    one = w.receipt["last_look"][0]
    w.edit(lambda x: x.update(lasting={one: [f'R55CHECK {{"pass": false, "run": "{one}"}}']}))                       # later the lasting log says something else
    assert w.go_on("-Settle") == 2 and f"says something else about run {one}" in w.receipt["why"], w.receipt["why"]
    assert "not finished its evidence" in sealable(w)
    w.edit(lambda x: x.pop("lasting"))
    assert w.go_on("-Settle") == 0 and w.receipt["evidence"] == "finished" and w.receipt["last_look"] == [], w.said
    assert list(sealable(w)["done"]) == ["voice-job", "api", "api-visitors", "api-old-off"] and w.changes == FIRST


def test_round_4_going_on_with_the_next_stage_finishes_the_last_look_too(w):
    last_look_open(w)
    assert w.go_on() == 0 and w.changes == ALL and w.receipt["last_look"] == [], w.said
    w.finish()
    assert set(sealable(w)["done"]) == {"voice-job", "api", "api-visitors", "api-old-off", "reader"}


def test_round_4_after_a_pass_and_a_look_only_settle_comes_before_sealing(w):
    last_look_open(w)
    last = w.receipt["last_checkpoint"]
    assert w.run("-CheckOnly") == 0, w.said
    assert "not finished its evidence" in sealable(w)
    assert w.run("-Settle", "-Continue", last) == 0 and sealable(w)["result"] == "SETTLED", w.said


def test_round_4_what_was_closed_as_never_taken_is_still_looked_at(w):
    """ADMIN's evidence closed it. Azure's log was late, and says afterwards that it was taken."""
    lost_check(w)
    f = notes(w) / "ask-0001.json"
    ask = {**json.loads(f.read_text()), "asked": iso(hours=3)}
    f.write_text(canon(ask))
    late = event(w, operationName={"value": "Microsoft.App/jobs/start/action"}, correlationId=ask["number"], resourceId=ask["path"], eventTimestamp=iso(hours=3))
    w.edit(lambda x: x.setdefault("activity", []).append({**late, "from": len(x["calls"]) + 25}))
    assert w.run("-CheckOnly", "-Evidence", evidence(w)) == 2 and "closed by ADMIN's evidence" in w.said and "was said that Azure never took our check" in w.receipt["why"], w.receipt["why"]
    asked = [c[1].split("--start-time ")[1].split(" ")[0] for c in w.load()["calls"] if "--start-time" in c[1]][-1]
    assert asked < iso(hours=3)                                               # the log is read from before that question, although this rollout began later
    assert w.run() == 2 and "never took our check" in w.receipt["why"] and w.changes == []


def test_round_4_two_reports_that_differ_only_in_capitals_are_two(w):
    w.edit(lambda x: x["logs"].update({"job-reader-h0101": []}))
    line = 'R55CHECK {{"pass": true, "admissionStopped": true, "dispatchStopped": true, "plan": "none", "postedNano": "1", "run": "job-reader-h0101", "note": "{}"}}'
    w.edit(lambda x: x.update(lasting={"job-reader-h0101": [line.format("Yes"), line.format("yes")]}))
    assert w.run("-CheckOnly") == 2 and "2 different reports" in w.receipt["why"], w.receipt["why"]


# ------------------------------------------------------------------ review V14, round 5
def resumed(w):
    """ADMIN pressed Resume, worked, pressed Stop again: the ledger's numbers are others for good, and Azure's log names him."""
    w.edit(lambda x: (x["reports"].update({"read-ledger": {**FACTS, "postedNano": "20600000000"}, "read-services": {"stopped": True, "waiting": 0, "stops": 6}}),
                      x["activity"].append(event(w, operationName={"value": "Microsoft.App/jobs/start/action"}, eventTimestamp=iso(seconds=-2)))))


def asked_for(w):
    return sum("/start" in c[1] for c in w.load()["calls"])


@pytest.mark.parametrize("looked", [False, True])
def test_round_5_settle_works_after_resume(w, looked):
    """Also if somebody looked with -CheckOnly in between, which has to stop."""
    last_look_open(w)
    last = w.receipt["last_checkpoint"]
    resumed(w)
    assert "not finished its evidence" in sealable(w)
    if looked:
        w.edit(lambda x: x["activity"].pop())
        assert w.run("-CheckOnly") == 2 and "are not as they were" in w.receipt["why"], w.receipt["why"]
        resumed(w)
    starts = asked_for(w)
    assert w.run("-Settle", "-Continue", last) == 0 and w.receipt["result"] == "SETTLED" and w.receipt["counts"] is True, w.said
    assert asked_for(w) == starts and w.changes == FIRST and [c for c in w.load()["calls"] if "--end-time" in c[1]]       # no new check; the log is asked only up to that end
    assert list(sealable(w)["done"]) == ["voice-job", "api", "api-visitors", "api-old-off"]


def test_round_5_settle_works_after_a_next_stage_that_had_to_stop(w):
    """The next stage is refused after a Resume, before it changed anything. The stage before it is not lost."""
    last_look_open(w)
    last = w.receipt["last_checkpoint"]
    resumed(w)
    w.edit(lambda x: x["activity"].pop())
    assert w.go_on() == 2 and "are not as they were" in w.receipt["why"] and w.receipt["counts"] is False and w.changes == FIRST, w.receipt["why"]
    assert w.run("-Settle", "-Continue", last) == 0 and len(sealable(w)["done"]) == 4, w.said


def test_round_5_a_foreign_action_before_the_end_still_stops_settle_every_time(w):
    last_look_open(w)
    ended = w.receipt["ended"]
    before = (datetime.fromisoformat(ended.replace("Z", "+00:00")) - timedelta(seconds=1)).isoformat()
    w.edit(lambda x: x["activity"].append(event(w, operationName={"value": "Microsoft.App/jobs/start/action"}, eventTimestamp=before)))
    for _ in range(2):
        assert w.go_on("-Settle") == 2 and "no script of ours sent" in w.receipt["why"] and w.receipt["counts"] is False, w.receipt["why"]
        assert "not finished its evidence" in sealable(w)


def test_round_5_settle_gives_azures_log_its_20_minutes(w):
    """What is foreign and comes late is still found."""
    last_look_open(w)
    ended = datetime.fromisoformat(w.receipt["ended"].replace("Z", "+00:00"))
    w.pace = 0.01
    assert w.go_on("-Settle") == 0, w.said
    assert (datetime.now(timezone.utc) - ended).total_seconds() >= 12 and datetime.fromisoformat(w.receipt["ended"].replace("Z", "+00:00")) >= ended + timedelta(seconds=12)


@pytest.mark.parametrize("then,why", [
    (lambda x: x["reports"].update({"read-ledger": {**FACTS, "postedNano": "2"}, "read-services": {"stopped": True, "waiting": 0, "stops": 6}}), None),
    (lambda x: x["reports"].update({"read-ledger": {**FACTS, "dispatchStopped": False}}), "dispatchStopped is not what the plan says"),
    (lambda x: x["reports"].update({"read-services": {"stopped": False, "waiting": 0, "stops": 4}}), "stopped is not what the plan says"),
    (lambda x: x["reports"].update({"read-ledger": {**FACTS, "plan": "a1"}}), "plan is not what the plan says"),
    (lambda x: x["parts"]["job-voice"]["properties"]["template"]["containers"][0]["env"].append({"name": "X", "value": "by hand"}), "voice is not as the last run left it")])
def test_round_6_settle_after_a_stop_asks_for_both_stops_and_every_part_but_not_for_the_old_amounts(w, then, why):
    """ADMIN pressed Resume after the stop, and then both Stops again."""
    w.edit(lambda x: x.update(health="Unhealthy"))
    assert w.run() == 2 and w.receipt["counts"] is True, w.said
    assert f"Do not press Resume yet, and start or change nothing in Azure. First:  -Settle -Continue {w.receipt['last_checkpoint']}" in w.said
    w.edit(then)
    changes = w.changes
    if why:
        assert w.go_on("-Settle") == 2 and why in w.receipt["why"] and "not finished its evidence" in sealable(w), w.receipt["why"]
    else:
        assert w.go_on("-Settle") == 0 and list(sealable(w)["done"]) == ["voice-job"], w.said
        assert w.go_on() == 2 and "are not as they were" in w.receipt["why"]             # this plan itself does not go on after a Resume
    assert w.changes == changes


def test_round_5_a_later_run_cannot_spoil_a_finished_rollout(w):
    last_look_open(w)
    last = w.receipt["last_checkpoint"]
    assert w.go_on("-Settle") == 0, w.said
    was, files = sealable(w), lambda: sorted(f.name for f in w.folder.glob("*.json") if not f.name.startswith(("receipt-", "evidence-")))
    mine = files()

    def same(code, why, *args, **more):
        assert w.run(*args, **more) == code and why in w.receipt["why"] and (w.receipt["check_only"] or w.receipt["counts"] is False), w.said
        assert sealable(w) == was and files() == mine and w.changes == FIRST
    same(0, "", "-CheckOnly")
    same(2, "needs -Continue", "-Continue", "0" * 64)
    same(2, "-NobodyElse", "-Continue", last, alone=False)
    same(2, "not the approved one", "-Continue", last, plan_sha="0" * 64)
    same(0, "", "-Settle", "-Continue", last)
    resumed(w)
    same(2, "are not as they were", "-CheckOnly")
    same(2, "are not as they were", "-Continue", last)                          # the next stage, asked for after a Resume
    w.edit(lambda x: x["parts"]["ca-api"]["properties"]["template"]["containers"][0]["env"].append({"name": "X", "value": "a later plan"}))
    same(2, "api is not as the last run left it", "-CheckOnly")


def test_round_5_a_stage_that_goes_on_from_a_finished_one_counts_again(w):
    last_look_open(w)
    assert w.go_on("-Settle") == 0, w.said
    was = sealable(w)
    assert w.go_on() == 0 and w.changes == ALL and w.receipt["counts"] is True, w.said
    w.finish()
    now = sealable(w)
    assert now["receipt"] != was["receipt"] and set(now["done"]) == set(was["done"]) | {"reader"}


def test_round_5_cut_off_in_such_a_stage_its_evidence_is_open_in_the_rollout_itself(w):
    """From its first checkpoint on, what it has open lies where sealing looks."""
    last_look_open(w)
    assert w.go_on("-Settle") == 0, w.said
    w.fault("--method patch", "refuse", error="ERROR: connection was reset")
    w.pace = 0.00001
    assert w.go_on() == 2 and w.receipt["counts"] is True and list(w.folder.glob("activity-open.json")) and list(w.folder.glob("twice-*.json")), w.said
    assert "belong" in sealable(w) or "not finished its evidence" in sealable(w)


def test_round_5_what_azure_logs_only_after_the_end_is_still_found(w):
    """Lane 1's example: the stage ends well, then an entry from its time appears. Both ways on find it."""
    assert w.run("-Stage", "1") == 0 and w.receipt["evidence"] == "open", w.said
    during = (datetime.fromisoformat(w.receipt["ended"].replace("Z", "+00:00")) - timedelta(seconds=2)).isoformat()
    w.edit(lambda x: x["activity"].append(event(w, eventTimestamp=during)))
    assert w.go_on() == 2 and "no script of ours sent" in w.receipt["why"] and w.changes == FIRST, w.receipt["why"]
    assert w.go_on("-Settle") == 2 and "no script of ours sent" in w.receipt["why"] and "not finished its evidence" in sealable(w), w.receipt["why"]


@pytest.mark.parametrize("step", [False, True])
def test_round_5_not_accepted_does_not_stand_against_an_entry_that_says_started(w, step):
    (lost_change if step else lost_check)(w)
    f = sorted(notes(w).glob("ask-*.json"))[-1]
    ask = json.loads(f.read_text())
    started = event(w, operationName={"value": ask["does"]}, correlationId=ask["number"], resourceId=ask["path"], eventTimestamp=iso(), status={"value": "Started"}, subStatus={"value": ""})
    w.edit(lambda x: x.update(activity=[*x.get("activity", []), started]))
    how = ["-Settle", "-Continue", w.receipt["last_checkpoint"]] if step else ["-CheckOnly"]
    assert w.run(*how, "-Evidence", evidence(w)) == 2 and "or at least that it was begun" in w.receipt["why"] and not f.with_name(f.name.replace("ask-", "run-")).exists(), w.receipt["why"]


def test_round_5_started_that_comes_after_the_evidence_stops_it_until_the_refusal_is_there(w):
    lost_check(w)
    ask = json.loads((notes(w) / "ask-0001.json").read_text())
    assert w.run("-CheckOnly", "-Evidence", evidence(w)) == 0, w.said
    started = event(w, operationName={"value": ask["does"]}, correlationId=ask["number"], resourceId=ask["path"], eventTimestamp=iso(), status={"value": "Started"}, subStatus={"value": ""})
    w.edit(lambda x: x["activity"].append(started))
    assert w.run() == 2 and "or at least that it was begun" in w.receipt["why"] and w.changes == [], w.receipt["why"]
    w.edit(lambda x: x["activity"].append({**started, "status": {"value": "Failed"}, "subStatus": {"value": "Conflict"}}))
    assert w.run("-Stage", "1") == 0, w.said


WHO = {"eventDataId": "e-1", "caller": "admin@example.test"}


def harmless(w, file, **over):
    """What ADMIN writes about one entry of somebody else, and its SHA-256."""
    d = json.loads(file.read_text())
    out = file.with_name("evidence-" + file.name)
    out.write_text(json.dumps({"note": sha(file.read_text()), **{k: d[k] for k in ("id", "operation", "resource", "who", "at")}, "outcome": "harmless", "why_harmless": "ADMIN saved the same settings once more; nothing changed",
                               "seen_where": "Azure portal, activity log of the group", "what_it_says": "Create or update container app, succeeded", "seen_at": iso(minutes=-1), "seen_by": "ADMIN", "reviewed_by": "WorkSpace", **over}))
    return sha(out.read_text())


def foreign_click(w, n=1, **over):
    at = (datetime.fromisoformat(w.receipt["ended"].replace("Z", "+00:00")) - timedelta(seconds=2)).isoformat()
    w.edit(lambda x: x["activity"].extend(event(w, **{**WHO, "eventDataId": f"e-{k}", "eventTimestamp": at, **over}) for k in range(1, n + 1)))


def entries(w):
    return sorted(w.folder.glob("foreign-*.json"))


def test_round_5_one_foreign_entry_can_be_called_harmless_by_approved_evidence(w):
    assert w.run("-Stage", "1") == 0, w.said
    foreign_click(w, 2)
    assert w.go_on("-Settle") == 2 and "and 1 more" in w.receipt["why"] and len(entries(w)) == 2, w.receipt["why"]
    one = harmless(w, entries(w)[0])
    assert w.go_on("-Settle") == 2 and f"-Evidence {one}" in w.receipt["why"], w.receipt["why"]                         # not without ADMIN's approval of this file
    assert w.go_on("-Settle", "-Evidence", one) == 2 and "no script of ours sent" in w.receipt["why"]                  # one file is good for one entry
    two = harmless(w, entries(w)[1])
    assert w.go_on("-Evidence", f"{one},{two}") == 2 and "no script of ours sent" in w.receipt["why"] and w.changes == FIRST      # only -Settle takes it
    starts = asked_for(w)
    assert w.go_on("-Settle", "-Evidence", f"{one},{two}") == 0 and asked_for(w) == starts, w.said
    kept = w.receipt["excused"]
    assert {k["sha"] for k in kept.values()} == {one, two} and all(k["entry"]["who"] == WHO["caller"] and k["evidence"]["reviewed_by"] == "WorkSpace" for k in kept.values())
    assert len(sealable(w)["done"]) == 4
    assert w.go_on() == 0 and w.changes == ALL, w.said                            # and the same plan goes on


@pytest.mark.parametrize("over,why", [({"id": "e-2"}, "exactly this entry (id)"), ({"who": "somebody"}, "exactly this entry (who)"), ({"operation": "x"}, "exactly this entry (operation)"), ({"resource": "x"}, "exactly this entry (resource)"),
                                      ({"at": iso()}, "exactly this entry (at)"), ({"note": "0" * 64}, "is not about"), ({"outcome": "not accepted"}, "does not say"), ({"why_harmless": "fine"}, "has no why_harmless"), ({"what_it_says": None}, "has no what_it_says"),
                                      ({"reviewed_by": "admin"}, "second reader"), ({"seen_at": iso(hours=2)}, "was not seen after")])
def test_round_5_evidence_about_a_foreign_entry_has_to_be_whole(w, over, why):
    assert w.run("-Stage", "1") == 0, w.said
    foreign_click(w)
    assert w.go_on("-Settle") == 2
    assert w.go_on("-Settle", "-Evidence", harmless(w, entries(w)[0], **over)) == 2 and why in w.receipt["why"] and "not finished its evidence" in sealable(w), w.receipt["why"]


def test_round_5_an_entry_that_does_not_say_who_did_it_cannot_be_excused(w):
    assert w.run("-Stage", "1") == 0, w.said
    foreign_click(w, caller=None)
    assert w.go_on("-Settle") == 2
    assert w.go_on("-Settle", "-Evidence", harmless(w, entries(w)[0])) == 2 and "exactly this entry (who)" in w.receipt["why"], w.receipt["why"]


def test_round_5_no_entry_is_harmless_while_a_part_is_not_as_it_was_left(w):
    assert w.run("-Stage", "1") == 0, w.said
    foreign_click(w)
    assert w.go_on("-Settle") == 2
    w.edit(lambda x: x["parts"]["ca-api"]["properties"]["template"]["containers"][0]["env"].append({"name": "X", "value": "by hand"}))
    assert w.go_on("-Settle", "-Evidence", harmless(w, entries(w)[0])) == 2 and "api is not as the last run left it" in w.receipt["why"] and "not finished its evidence" in sealable(w), w.receipt["why"]


def test_round_5_after_a_stop_a_foreign_entry_can_be_excused_too(w):
    """The entry itself stopped the stage."""
    foreign = json.dumps(event(w, **{**WHO, "eventTimestamp": iso(minutes=-1)}))
    (w.tmp / "foreign.json").write_text(foreign)
    hook = world_edit(w, f"$x.activity += (Get-Content -Raw '{w.tmp / 'foreign.json'}' | ConvertFrom-Json -AsHashtable -Depth 20 -DateKind String)")
    assert run_with(w, patched(w, LOOKED, hook + LOOKED), "-ScriptSha", sha(ENGINE.read_text())) == 2 and "no script of ours sent" in w.receipt["why"], w.receipt["why"]
    assert w.go_on("-Settle") == 2
    assert w.go_on("-Settle", "-Evidence", harmless(w, entries(w)[0], seen_at=iso(minutes=-2))) == 0 and len(w.receipt["excused"]) == 1, w.said
    assert set(sealable(w)["done"]) == {"voice-job", "api", "api-visitors", "api-old-off", "reader"}


def test_round_5_two_approvals_arrive_through_the_script_that_admin_starts(w):
    """"pwsh -File" hands over "a,b" as one text. The second of the two closes the open question."""
    lost_check(w)
    found = evidence(w)
    w.edit(lambda x: x["reports"]["read-services"].update(stopped=False))         # so that it ends soon after
    plan_file = w.tmp / "plan.json"
    done = subprocess.run(["pwsh", "-NoProfile", "-NoLogo", "-File", str(ROOT / "deploy/r55/rollout.ps1"), "-Plan", str(plan_file), "-PlanSha256", sha(plan_file.read_text()), "-EngineSha256", sha256(ENGINE.read_bytes()).hexdigest(), "-CheckOnly", "-Evidence", "0" * 64 + "," + found],
                          capture_output=True, text=True, timeout=300, env={"PATH": f"{BIN}:{os.environ['PATH']}", "HOME": str(w.tmp), "ROLLOUT_WORLD": str(w.file), "ROLLOUT_DEBUG": "1"})
    assert "closed by ADMIN's evidence" in done.stdout and "the check quiet: stopped is not what the plan says" in done.stdout, done.stdout + done.stderr


def answers(w, monkeypatch, command, reply):
    """Azure's command line answers this one question with exactly these words, and with code 0."""
    bin_ = w.tmp / "reply-bin"
    bin_.mkdir()
    (w.tmp / "reply").write_text(reply)
    az = bin_ / "az"
    az.write_text(f'#!/bin/bash\ncase " $* " in *" {command} "*) cat {w.tmp}/reply; exit 0;; esac\nexec {BIN}/az "$@"\n')
    az.chmod(0o755)
    monkeypatch.setitem(globals(), "BIN", f"{bin_}:{BIN}")


@pytest.mark.parametrize("reply,over", [("[]", True), ("", False), ("null", False), ("[null]", False), ('[{"name": "r"}]', False)])
def test_round_5_only_an_empty_list_says_that_no_copy_of_a_failed_run_is_left(w, monkeypatch, reply, over):
    w.edit(lambda x: x["parts"]["job-voice"]["runs"].append(a_run("job-voice", 9, "Failed")))
    answers(w, monkeypatch, "job replica list", reply)
    w.pace = 0.0005
    assert w.run("-CheckOnly") == (0 if over else 2), w.said
    assert over or "job-voice-00000009 is not over, or its end is not proven" in w.receipt["why"], w.receipt["why"]


@pytest.mark.parametrize("reply", ["", "null", "{}"])
def test_round_5_no_answer_is_no_empty_list_of_runs(w, monkeypatch, reply):
    answers(w, monkeypatch, "job execution list", reply)
    assert w.run() == 2 and "Azure gave no list of the runs of" in w.receipt["why"] and w.changes == [], w.receipt["why"]


# ------------------------------------------------------------------ review V14, round 6
CLOSED = "$script:S.until = When $end.ended; Close-Activity; "


def test_round_6_the_power_fails_at_the_end_of_settle(w):
    """The window is closed, and no receipt says so yet."""
    assert w.run("-Stage", "1") == 0, w.said
    last = w.receipt["last_checkpoint"]
    dead = patched(w, CLOSED, CLOSED + "[Environment]::Exit(9); ")
    assert run_with(w, dead, "-Settle", "-Continue", last, "-ScriptSha", sha(ENGINE.read_text())) == 9 and not list(w.folder.glob("activity-open.json"))
    assert w.receipt["result"] == "STAGE DONE"
    assert w.run("-Settle", "-Continue", last) == 0 and w.receipt["counts"] is True and "nothing to settle" not in w.said, w.said
    assert len(sealable(w)["done"]) == 4


def test_round_6_the_clock_was_set_back_before_settle(w):
    """The receipt of -Settle began earlier than the one before it, by this computer's clock."""
    assert w.run("-Stage", "1") == 0, w.said
    old = sorted(w.folder.glob("receipt-*.json"))[-1]
    later = old.with_name(f"receipt-{(datetime.now(timezone.utc) + timedelta(hours=1)).strftime('%Y%m%dT%H%M%S')}000Z.json")
    old.rename(later)
    assert w.go_on("-Settle") == 0 and w.receipt["result"] == "SETTLED", w.said
    assert sorted(w.folder.glob("receipt-*.json"))[-1].name == later.name.replace("000Z", "001Z") and len(sealable(w)["done"]) == 4


def test_round_6_a_later_run_cannot_spoil_a_settled_rollout_with_a_step_that_was_not_good(w):
    w.edit(lambda x: x.update(health="Unhealthy"))
    assert w.run() == 2, w.said
    last = w.receipt["last_checkpoint"]
    assert w.go_on("-Settle") == 0, w.said
    last, was = w.receipt["last_checkpoint"], sealable(w)
    assert was["not_good"] == ["api"]
    w.edit(lambda x: x.update(health="Healthy"))
    for args in (["-CheckOnly"], ["-Settle", "-Continue", last]):
        assert w.run(*args) == 0 and sealable(w) == was, w.said
    w.edit(lambda x: x["reports"].update({"read-services": {"stopped": True, "waiting": 0, "stops": 6}}))
    for args in (["-CheckOnly"], ["-Settle", "-Continue", last], ["-Continue", last]):
        w.run(*args)
        assert sealable(w) == was, w.said


def test_round_6_nothing_is_harmless_while_a_step_of_an_app_is_open(w):
    """Somebody switched on a third revision of the app that our step left in between."""
    w.edit(lambda x: x.update(health="Unhealthy"))
    assert w.run() == 2, w.said
    w.edit(lambda x: x["parts"]["ca-api"]["revisions"].update(older={"active": True, "template": {"containers": [container()]}}))
    w.edit(lambda x: x["activity"].append(event(w, **{**WHO, "operationName": {"value": "Microsoft.App/containerApps/revisions/activate/action"}, "eventTimestamp": iso(seconds=1)})))
    assert w.go_on("-Settle") == 2 and len(entries(w)) == 1, w.receipt["why"]
    assert w.go_on("-Settle", "-Evidence", harmless(w, entries(w)[0])) == 2 and "while a step of api is open" in w.receipt["why"] and "not finished its evidence" in sealable(w), w.receipt["why"]


def test_round_6_after_a_crash_settle_gives_the_log_its_20_minutes_from_its_own_start(w):
    """The program died in the last look, long after its last checkpoint; no receipt."""
    dead = patched(w, LOOKED, "    [Environment]::Exit(9)\n" + LOOKED)
    w.pace = 0.03
    cps = lambda: sorted(w.folder.glob("cp-*.json"))  # noqa: E731
    try:
        run_with(w, dead, "-Stage", "1", "-ScriptSha", sha(ENGINE.read_text()))
    except IndexError:                                                             # there is no receipt to read
        pass
    last = sha(cps()[-1].read_text())
    import time
    time.sleep(3)
    began = datetime.now(timezone.utc)
    assert w.run("-Settle", "-Continue", last) == 0 and (datetime.now(timezone.utc) - began).total_seconds() >= 36, w.said
    assert len(sealable(w)["done"]) == 4


def epoch(w, n):
    w.edit(lambda x: x["reports"].update({"read-ledger": {**FACTS, "collectorEpoch": n}}))


@pytest.mark.parametrize("named", [True, False])
def test_round_6_the_ledgers_own_epoch_may_rise_if_the_plan_says_so(w, named):
    """A run of the balance reader was cut off between two steps: the ledger begins a new epoch by itself."""
    w.plan["probes"]["ledger"]["keep"].append("collectorEpoch")
    if named:
        w.plan["probes"]["ledger"]["moves"] = ["collectorEpoch"]
    epoch(w, 2)
    assert w.run("-Stage", "1") == 0, w.said
    epoch(w, 3)
    if not named:
        assert w.go_on() == 2 and "are not as they were" in w.receipt["why"] and w.changes == FIRST
        return
    assert w.go_on() == 0 and w.changes == ALL, w.said
    kept = [json.loads(f.read_text()) for f in w.folder.glob("evidence-*.json")]
    assert {k["report"]["collectorEpoch"] for k in kept if k.get("check") == "ledger"} == {2, 3}                          # both stay in the evidence


def test_round_6_a_check_may_let_nothing_move_that_it_does_not_keep(w):
    w.plan["probes"]["ledger"]["moves"] = ["stopVersion"]
    assert w.run() == 2 and "does not keep" in w.receipt["why"] and w.load()["calls"] == []


# ------------------------------------------------------------------ WorkSpace's answer to V14, round 6
@pytest.mark.parametrize("then,why", [(2, "went back from 3 to 2"), ("3", "is no whole number"), (-1, "is no whole number"), (True, "is no whole number"), (3.5, "is no whole number"), (3, None), (9, None)])
def test_round_7_the_epoch_stays_or_rises_and_the_last_proven_one_is_kept(w, then, why):
    """3 was proven after the last checkpoint, in a run that stopped. The next run still knows it."""
    w.plan["probes"]["ledger"]["keep"].append("collectorEpoch")
    w.plan["probes"]["ledger"]["moves"] = ["collectorEpoch"]
    epoch(w, 2)
    assert w.run("-Stage", "1") == 0, w.said
    w.edit(lambda x: x["reports"].update({"read-ledger": {**FACTS, "collectorEpoch": 3}, "read-services": {"stopped": True, "waiting": 0, "stops": 9}}))
    assert w.go_on() == 2 and "are not as they were" in w.receipt["why"], w.receipt["why"]
    w.edit(lambda x: x["reports"].update({"read-services": {"stopped": True, "waiting": 0, "stops": 4}}))
    epoch(w, then)
    code = w.go_on()
    assert code == (2 if why else 0) and (w.changes == (FIRST if why else ALL)) and (not why or why in w.receipt["why"]), w.receipt["why"]


READ = "            $y = Read-Run $Part $x.name; if (-not (Test-SameRun $x $y)) { $tries"


@pytest.mark.parametrize("odd,why", [
    ("$y.properties.status = 'Failed'", "is not the same in the list and by itself"), ("$y.properties.endTime = $null", "is not the same in the list and by itself"), ("$y.properties.startTime = '2026-01-01T00:00:00+00:00'", "is not the same in the list and by itself"),
    ("$x.end = '2026-01-01T00:00:00+00:00'; $y.properties.endTime = $x.end", "times are missing or impossible"), ("$x.end = (Stamp (Now).AddHours(2)); $y.properties.endTime = $x.end", "times are missing or impossible")])
def test_round_7_a_watched_run_counts_only_if_both_reads_say_the_same_and_its_times_are_possible(w, odd, why):
    w.pace = 0.001
    assert run_with(w, patched(w, READ, READ.replace("; if", f"; {odd}; if"))) == 2 and why in w.receipt["why"], w.receipt["why"]
    assert states(w)[-1] == ("reader", "arrived") and "counts (1 of 3)" not in w.said


def test_round_7_a_contradiction_that_goes_away_is_looked_at_again(w):
    once = READ.replace("; if", "; if (-not $script:S.Contains('odd')) { $script:S.odd = 1; $y.properties.status = 'Running' }; if")
    assert run_with(w, patched(w, READ, once)) == 0 and w.changes == ALL, w.said


@pytest.mark.parametrize("late", [False, True])
def test_round_7_a_run_that_only_the_lasting_log_names_between_two_counted_ones_holds(w, late):
    """Azure's list never shows it. The lasting log names it at once, or only after the last counted run ended."""
    w.plan["stages"][1]["steps"][0]["watch"] = {k: v for k, v in WATCH.items() if k != "in_order"}
    w.pace = 0.001
    look, end = "        $all = Read-AllRuns $Part          # both lists", "    Confirm-Reports; $all = Read-AllRuns $Part; $a = When"
    shown = world_edit(w, "$x.logs['job-reader-00009999'] = @('noise')")
    hook = (end, shown + end) if late else (look, "        if ($row.Count -ge 1) {" + shown.strip() + "}\n" + look)
    assert run_with(w, patched(w, *hook)) == 2 and "Azure's list of runs of reader is not whole: job-reader-00009999 is missing" in w.receipt["why"], w.receipt["why"]
    assert states(w)[-1] == ("reader", "arrived") and ("counts (3 of 3)" in w.said) is late


@pytest.mark.parametrize("stopped", [False, True])
def test_round_7_that_a_marker_is_gone_proves_nothing(w, stopped):
    """The program dies between closing the window and saving its receipt. Then a foreign entry from the rollout's own time appears."""
    if stopped:
        w.edit(lambda x: x.update(health="Unhealthy"))
    assert w.run("-Stage", "1") == (2 if stopped else 0), w.said
    last, ended = w.receipt["last_checkpoint"], w.receipt["ended"]
    close = "Close-Activity; $result = 'SETTLED';"
    dead = patched(w, close, "Close-Activity; [Environment]::Exit(9); $result = 'SETTLED';", times=2)
    assert run_with(w, dead, "-Settle", "-Continue", last, "-ScriptSha", sha(ENGINE.read_text())) == 9
    assert not list(w.folder.glob("activity-open.json")) and not list(w.folder.glob("twice-*.json")) and "no receipt of -Settle" in sealable(w)
    during = (datetime.fromisoformat(ended.replace("Z", "+00:00")) - timedelta(seconds=2)).isoformat()
    w.edit(lambda x: x["activity"].append(event(w, eventTimestamp=during)))
    assert w.run("-Settle", "-Continue", last) == 2 and "no script of ours sent" in w.receipt["why"], w.receipt["why"]                 # looked at from where the window began, not from now
    w.edit(lambda x: x.update(activity=[e for e in x["activity"] if e["operationId"] != "x"]))
    assert w.run("-Settle", "-Continue", last) == 0 and w.receipt["window"]["since"] < ended, w.said
    assert list(sealable(w)["done"]) == (["voice-job"] if stopped else ["voice-job", "api", "api-visitors", "api-old-off"])


@pytest.mark.parametrize("change,why", [({"activity_confirmed": False}, "no receipt of -Settle"), ({"result": "STAGE DONE"}, "no receipt of -Settle"), ({"window": None}, "covers every checkpoint"),
                                        ({"window": {"since": "2100-01-01T00:00:00Z", "until": "2100-01-02T00:00:00Z"}}, "covers every checkpoint")])
def test_round_7_every_link_needs_its_own_receipt_of_settle(w, change, why):
    assert w.run("-Stage", "1") == 0, w.said
    w.finish()
    f = sorted(w.folder.glob("receipt-*.json"))[-1]
    f.write_text(json.dumps({**json.loads(f.read_text()), **change}))
    assert why in sealable(w)


MOVED = "[IO.File]::Move($new, $Path, $true)"


def test_round_7_the_power_fails_while_the_receipt_is_being_saved(w):
    """A fresh reviewer: a file that was cut off blocked every later run. Now it has its own name only once it is whole."""
    assert w.run("-Stage", "1") == 0, w.said
    last, before = w.receipt["last_checkpoint"], sorted(f.name for f in w.folder.glob("receipt-*.json"))
    dead = patched(w, MOVED, "if ($Path -like '*receipt-*') { [IO.File]::WriteAllText($new, '{\"resu'); [Environment]::Exit(9) }; " + MOVED)
    assert run_with(w, dead, "-Settle", "-Continue", last, "-ScriptSha", sha(ENGINE.read_text())) == 9
    assert sorted(f.name for f in w.folder.glob("receipt-*.json")) == before and list(w.folder.glob("new-receipt-*.tmp")) and "has not finished its evidence" in sealable(w)
    assert w.run("-Settle", "-Continue", last) == 0 and w.receipt["counts"] is True, w.said
    assert len(sealable(w)["done"]) == 4


def test_round_7_a_file_that_cannot_be_read_is_named(w):
    assert w.run("-Stage", "1") == 0, w.said
    (w.folder / "evidence-x.json").write_text("")
    assert w.run("-CheckOnly") == 2 and "the file evidence-x.json cannot be read" in w.receipt["why"], w.receipt["why"]


def test_round_7_admins_own_evidence_with_a_mistake_stops_only_what_asks_for_it(w):
    assert w.run("-Stage", "1") == 0, w.said
    (w.folder / "evidence-foreign-0123456789abcdef.json").write_text("{ not finished")
    assert w.run("-CheckOnly") == 0, w.said


def test_round_7_the_window_names_no_moment_for_which_the_log_had_no_time(w):
    w.edit(lambda x: x.update(health="Unhealthy"))
    assert w.run("-Stage", "1") == 2, w.said
    w.pace = 0.01                                                                             # 20 minutes are 12 seconds
    assert w.run("-Settle", "-Continue", w.receipt["last_checkpoint"]) == 0, w.said
    at = lambda t: datetime.fromisoformat(t.replace("Z", "+00:00"))  # noqa: E731
    r, newest = w.receipt, json.loads(sorted(w.folder.glob("cp-*.json"))[-1].read_text())["at"]
    assert at(newest) <= at(r["window"]["until"]) and (at(r["ended"]) - at(r["window"]["until"])).total_seconds() >= 11.9, r["window"]



@pytest.mark.parametrize("late,why", [([], "has no report of run"), (['R55CHECK {{"pass": false, "run": "{}"}}'], "says something else about run")])
def test_round_8_going_on_changes_nothing_before_the_reports_of_the_stage_before_it_are_confirmed(w, late, why):
    last_look_open(w)
    one, last, pace = w.receipt["last_look"][0], w.receipt["last_checkpoint"], w.pace
    runs = len([c for c in w.load()["calls"] if "job start" in c[1] or "/start" in c[1]])
    w.edit(lambda x: x.update(lasting={one: [n.format(one) for n in late]}))
    w.pace = 0.00001
    assert w.go_on() == 2 and f"{why} {one}" in w.receipt["why"] and w.changes == FIRST, w.receipt["why"]
    assert len([c for c in w.load()["calls"] if "job start" in c[1] or "/start" in c[1]]) == runs and (w.folder / f"twice-{one}.json").exists()          # not even a check was started
    w.edit(lambda x: x.pop("lasting"))
    w.pace = pace
    assert w.run("-Continue", last) == 0 and w.changes == ALL and (w.folder / f"same-{one}.json").exists(), w.said


@pytest.mark.parametrize("late,why", [([], "has no report of run"), (['R55CHECK {{"pass": false, "run": "{}"}}'], "says something else about run")])
def test_round_8_in_one_call_stage_2_changes_nothing_before_the_reports_of_stage_1_are_confirmed(w, late, why):
    w.edit(lambda x: x.update(lasting={"job-reader-h0101": [n.format("job-reader-h0101") for n in late]}))
    assert w.run() == 2 and f"{why} job-reader-h0101" in w.receipt["why"] and w.changes == FIRST, w.receipt["why"]
    assert json.loads(sorted(w.folder.glob("cp-*.json"))[-1].read_text())["step"] == "api-old-off"                       # stage 1 is done, and stage 2 never began
    w.edit(lambda x: x.pop("lasting"))
    assert w.go_on() == 0 and w.changes == ALL and not list(w.folder.glob("twice-job-reader-h0101.json")), w.said


def test_round_8_what_a_look_at_the_finished_stage_found_is_confirmed_before_going_on(w):
    """The look is no part of the rollout and spoils nothing, but its contradiction still holds the next change."""
    last_look_open(w)
    last = w.receipt["last_checkpoint"]
    assert w.go_on("-Settle") == 0, w.said
    was, one = sealable(w), f"job-reader-h{w.load()['n'] + 1:04d}"
    w.edit(lambda x: x.update(lasting={one: [f'R55CHECK {{"pass": false, "run": "{one}"}}']}))
    assert w.run("-CheckOnly") == 2 and f"something else about run {one}" in w.receipt["why"], w.receipt["why"]
    assert w.run("-Continue", last) == 2 and f"something else about run {one}" in w.receipt["why"] and w.changes == FIRST, w.receipt["why"]
    assert sealable(w) == was
    w.edit(lambda x: x.pop("lasting"))
    assert w.run("-Continue", last) == 0 and w.changes == ALL and not list(w.folder.glob("look-*/twice-*.json")), w.said


def test_round_8_in_one_call_the_ledger_is_read_again_after_the_reports_of_stage_1(w):
    assert w.run() == 0, w.said
    after = w.said.split("Stage 2: the rest")[1]
    assert after.index("reports are the same") < after.index("the ledger was read") < after.index("  reader: sent to"), after[:1500]
