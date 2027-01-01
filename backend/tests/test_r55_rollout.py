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


def as_it_is(doc):
    """What read_start.ps1 would write about this part."""
    return copy.deepcopy({**{k: doc[k] for k in ("name", "location", "identity", "properties") if k in doc}, **({"activeRevisions": [f"{doc['name']}--{k}" for k, v in doc["revisions"].items() if v["active"]]} if "revisions" in doc else {})})


WATCH = {"marker": "R55", "equals": {"pass": True}, "keep": ["epoch", "generation"], "in_order": "generation", "runs": 3, "minutes": 900}


def plan(**over):
    parts = {"voice": {"kind": "jobs", "group": "g", "name": "job-voice", "image_now": OLD}, "reader": {"kind": "jobs", "group": "g", "name": "job-reader", "image_now": OLD},
             "api": {"kind": "containerApps", "group": "g", "name": "ca-api", "image_now": OLD}}
    for p in parts.values():
        p["start"] = as_it_is((job if p["kind"] == "jobs" else app)(p["name"]))
    return {"release": "5.5.0", "subscription": "s", "api_version": "2024-03-01", "log_workspace": "w", "ledger_probe": "ledger", "ledger_fresh_seconds": 600, "parts": parts,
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
        self.plan, self.pace = plan(), 0.001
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

    def run(self, *args, plan_sha=None, timeout=300):
        text = json.dumps(self.plan)
        (self.tmp / "plan.json").write_text(text)
        sha = plan_sha or sha256(text.encode()).hexdigest()
        line = f"Import-Module '{ENGINE}'; exit (Invoke-Rollout -PlanFile '{self.tmp / 'plan.json'}' -PlanSha256 {sha} -Folder '{self.folder}' -Pace {self.pace} -BeatSeconds 0 {' '.join(args)})"
        done = subprocess.run(["pwsh", "-NoProfile", "-NoLogo", "-Command", line], capture_output=True, text=True, timeout=timeout,
                              env={"PATH": f"{BIN}:{os.environ['PATH']}", "HOME": str(self.tmp), "ROLLOUT_WORLD": str(self.file), "ROLLOUT_DEBUG": "1"})
        self.said = done.stdout + done.stderr
        self.receipt = json.loads(sorted(self.folder.glob("receipt-*.json"))[-1].read_text())
        return done.returncode

    def new_plan(self):
        """What is left, as a new plan from a new look: its own start, its own folder."""
        done = {d["step"] for d in (json.loads(f.read_text()) for f in self.folder.glob("cp-*.json")) if d["state"] == "done"}
        now = self.load()["parts"]
        for p in self.plan["parts"].values():
            p["start"] = as_it_is(now[p["name"]])
            p["image_now"] = p["start"]["properties"]["template"]["containers"][0]["image"]
        for g in self.plan["stages"]:
            g["steps"] = [s for s in g["steps"] if s["id"] not in done]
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
    if first and (w.run("-Continue", last) if last else w.run()):
        # cut off in the very moment of a change: Azure never got it. This plan never sends it again; what is left is a new plan
        assert "the change did not arrive" in w.receipt["why"], w.said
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
    assert w.run("-Continue", last) == 2 and "checkpoint" in w.receipt["why"] and w.changes == FIRST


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
    w.edit(lambda x: x["parts"]["job-voice"]["runs"].pop(0))                       # Azure drops the oldest: its proof goes too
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


def test_a_run_whose_own_log_is_gone_is_read_from_the_lasting_one(w):
    w.edit(lambda x: x.update(own_logs_gone=True))
    assert w.run() == 0 and any("loganalytics" in c[1] for c in w.load()["calls"]), w.said


def test_the_same_report_twice_is_one_report(w):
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
    w.plan["parts"]["keys"]["start"] = as_it_is(w.load()["parts"]["job-voice"])
    assert w.run() == 0 and w.changes == ALL, w.said
    assert w.load()["parts"]["job-voice"]["properties"]["template"]["containers"][0]["probes"] == [{"keys": "a", "values": "b", "count": 1}]


def test_a_change_beside_such_a_name_is_noticed(w):
    w.edit(lambda x: x["parts"]["job-reader"]["properties"]["template"]["containers"][0].update(odd={"keys": ["same"], "other": 1}))
    w.plan["parts"]["reader"]["start"] = as_it_is(w.load()["parts"]["job-reader"])
    assert w.run("-Stage", "1") == 0
    w.edit(lambda x: x["parts"]["job-reader"]["properties"]["template"]["containers"][0]["odd"].update(other=2))
    assert w.go_on() == 2 and "reader is not as" in w.receipt["why"]


# ------------------------------------------------------------------ review V14
@pytest.mark.parametrize("name,change,where", [
    ("job-voice", lambda p: p["properties"].update(workloadProfileName="big"), "workloadProfileName"), ("job-voice", lambda p: p["identity"].update(type="None"), "identity.type"),
    ("ca-api", lambda p: p["properties"].update(managedEnvironmentId="/other"), "managedEnvironmentId"), ("job-reader", lambda p: p["properties"]["template"]["containers"][0]["env"].append({"name": "X", "value": "private-value"}), "template.containers[0].env"),
    ("ca-api", lambda p: p["revisions"].update(older={"active": True, "template": {}}), "other revisions are active"), ("ca-api", lambda p: p["properties"]["configuration"]["ingress"].update(external=True), "ingress.external")])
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
    assert states[1:5] == [("voice-job", "intent"), ("voice-job", "not-sent"), ("voice-job", "intent"), ("voice-job", "done")] and w.changes == ALL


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
    notes = sorted(p.name for p in (w.folder / "notes").iterdir())
    assert notes == ["ask-0001.json"] and w.run("-CheckOnly") == 0 and "it ran as job-reader-h" in w.said, w.said
    w.fault("/start", "refuse", error="ERROR: (Conflict)")
    assert w.run("-CheckOnly") == 2 and w.run("-CheckOnly") == 0 and "no run of it is there" in w.said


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
