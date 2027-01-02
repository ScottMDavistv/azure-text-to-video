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
    doc["properties"]["template"]["containers"][0]["resources"] = {"cpu": 2.0, "memory": "4Gi"}
    doc["runs"] = [a_run(NAME, 1, start=iso(hours=30), end=iso(hours=29, minutes=59)), a_run(NAME, 2, start=iso(hours=2), end=iso(hours=1, minutes=59))]
    w.edit(lambda x: x.update(parts={NAME: doc}, logs={f"{NAME}-00000002": ["said something"]}))

    def go(*args):
        done = subprocess.run(["pwsh", "-NoProfile", "-NoLogo", "-File", str(ROOT / "deploy/r55/voice_job.ps1"), "-Subscription", "s", "-Pace", "0.005", "-Python", sys.executable, *args], capture_output=True, text=True, timeout=120,
                              env={"PATH": f"{base.BIN}:{os.environ['PATH']}", "HOME": str(tmp_path), "ROLLOUT_WORLD": str(w.file)})
        w.said = done.stdout + done.stderr
        return done.returncode
    w.go, w.every = go, lambda: w.load()["parts"][NAME]["properties"]["configuration"]["eventTriggerConfig"]["scale"]["pollingInterval"]
    w.looks = tmp_path / "looks"
    w.look = lambda *more: go("-Look", "-Folder", str(w.looks), "-LogWorkspace", "w", *(more or ("-Approved", sha(w))))
    return w


def test_a_look_is_kept_and_judged_and_changes_nothing(v):
    assert v.look() == 0 and '"verdict": "OK"' in v.said, v.said
    kept, = (v.tmp / "looks").glob("look-*.json")
    doc = json.loads(kept.read_text())
    assert doc["job"].endswith("/jobs/" + NAME) and doc["size"]["limit"] == 900 and doc["back"]["approved"] is True and len(doc["rest"]) == 64
    assert doc["every"] == 60 and len(doc["runs"]) == 2 and doc["logged"] == [f"{NAME}-00000002-x1"] and v.changes == []
    assert v.look() == 0 and len(list((v.tmp / "looks").glob("look-*.json"))) == 2


def test_a_run_that_azures_list_hides_is_found_and_counted(v):
    v.edit(lambda x: x.update(list_stands_still=f"{NAME}-00000001"))
    assert v.look() == 0 and '"verdict": "OK"' in v.said and "is missing in Azure's list" in v.said, v.said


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


def patches(v):
    return sum("--method patch" in c[1] for c in v.load()["calls"])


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
    assert v.go("-Back", "-Approved", key, "-NobodyElse") == 2 and "What counts is its own log" in v.said and v.every() == 60 and sum("--method patch" in c[1] for c in v.load()["calls"]) == 1 and "another attempt needs a new approval" in v.said.lower()


# ------------------------------------------------------------------ review V12, round 3, HIGH 2: one approval, one attempt
def again(v, *more):
    return v.go("-Back", *more, "-NobodyElse")


def test_an_unclear_attempt_is_never_repeated_whatever_is_approved(v):
    key = sha(v)
    v.fault("--method patch", "refuse", error="ERROR: connection was reset")
    assert again(v, "-Approved", key) == 2 and "did not arrive in time" in v.said and v.every() == 60
    for args in (("-Approved", key), ("-Approved", "0" * 64), ()):
        assert again(v, *args) == 2 and "nobody knows what became of it" in v.said and patches(v) == 1, v.said
    assert v.look("-Approved", key) == 2 and "earlier attempt is open" in v.said                 # the watching says it too


def test_cut_off_right_after_the_note_nothing_is_sent_afterwards(v):
    """The PC dies between writing the attempt down and sending it."""
    key = sha(v)
    v.edit(lambda x: x["faults"].append({"match": "--method patch", "how": "refuse", "times": 1, "skip": 0, "error": "ERROR: connection was reset"}))
    assert again(v, "-Approved", key) == 2
    v.edit(lambda x: x["calls"].clear())
    assert again(v, "-Approved", key) == 2 and patches(v) == 0 and v.every() == 60


def test_an_attempt_that_arrived_after_all_is_closed_by_what_azure_shows(v):
    key = sha(v)
    v.fault("--method patch", "lose")
    v.edit(lambda x: x.update(took=10**6))
    assert again(v, "-Approved", key) == 2 and "did not arrive in time" in v.said
    v.edit(lambda x: x["parts"][NAME]["pending"].update(at=0))
    v.go("-Back")
    assert v.go("-Back") == 0 and v.every() == 300 and patches(v) == 1 and not [n for n in (v.tmp / ".r55-rollout/notes").glob("ask-*") if not (n.parent / n.name.replace("ask-", "run-")).exists()], v.said


def test_after_a_refusal_the_next_attempt_has_an_approval_of_its_own(v):
    key = sha(v)
    v.fault("--method patch", "refuse", error="ERROR: connection was reset", logged="Conflict")          # the answer is lost, Azure's log has it
    assert again(v, "-Approved", key) == 2
    assert again(v, "-Approved", key) == 2 and "was refused (Conflict)" in v.said and "its one attempt was used" in v.said and patches(v) == 1, v.said
    new = sha(v)
    assert new != key and again(v, "-Approved", new) == 0 and v.every() == 300


def test_admins_evidence_closes_an_attempt_and_a_new_approval_is_still_needed(v):
    key = sha(v)
    v.fault("--method patch", "refuse", error="ERROR: connection was reset")
    assert again(v, "-Approved", key) == 2
    ask, = (v.tmp / ".r55-rollout/notes").glob("ask-*.json")
    found = ask.with_name(ask.name.replace("ask-", "evidence-"))
    found.write_text(json.dumps({**base.EVIDENCE, "note": base.sha(ask.read_text()), "number": json.loads(ask.read_text())["number"], "seen_at": iso(minutes=-1)}))
    assert again(v, "-Approved", key) == 2 and "needs ADMIN's approval" in v.said
    assert again(v, "-Approved", key, "-Evidence", base.sha(found.read_text())) == 2 and "its one attempt was used" in v.said and patches(v) == 1, v.said
    assert again(v, "-Approved", sha(v)) == 0 and v.every() == 300


def test_the_way_back_can_be_approved_before_the_job_looks_every_minute(v):
    v.edit(lambda x: x["parts"][NAME]["properties"]["configuration"]["eventTriggerConfig"]["scale"].update(pollingInterval=300))
    before = sha(v)
    v.edit(lambda x: x["parts"][NAME]["properties"]["configuration"]["eventTriggerConfig"]["scale"].update(pollingInterval=60))
    assert sha(v) == before


def test_a_look_without_the_approved_way_back_is_hold_and_leaves_a_word_to_read(v):
    assert v.look("-Approved", "0" * 64) == 2 and "way back is not approved" in v.said
    alert, = v.looks.glob("ALERT-*.txt")
    assert "HOLD" in alert.read_text()


def test_looks_that_stopped_are_noticed_without_asking_azure(v):
    assert v.look() == 0, v.said
    calls = len(v.load()["calls"])
    assert v.go("-Late", "-Folder", str(v.looks)) == 0 and not list(v.looks.glob("ALERT-*"))
    for f in v.looks.glob("look-*.json"):
        f.write_text(json.dumps({**json.loads(f.read_text()), "at": iso(hours=2)}))
    assert v.go("-Late", "-Folder", str(v.looks)) == 2 and "have stopped" in next(iter(v.looks.glob("ALERT-*.txt"))).read_text() and len(v.load()["calls"]) == calls


def test_nothing_goes_back_without_admins_word_or_beside_another_script(v):
    key = sha(v)
    assert v.go("-Back", "-Approved", key) != 0 and "-NobodyElse" in v.said and patches(v) == 0
    other = subprocess.Popen(["pwsh", "-NoProfile", "-NoLogo", "-Command", base.THEIRS + "; Write-Host 'HELD'; Start-Sleep 60"], stdout=subprocess.PIPE, text=True, env={"PATH": os.environ["PATH"], "HOME": str(v.tmp)})
    try:
        assert "HELD" in other.stdout.readline() and again(v, "-Approved", key) == 2 and "another script of this release" in v.said and patches(v) == 0
    finally:
        other.kill()
        other.wait()


# ------------------------------------------------------------------ the fresh look at V12b, January 1, 2027
GROUP = "rg-textvideo-r4-window"


def scale(v, **to):
    v.edit(lambda x: x["parts"][NAME]["properties"]["configuration"]["eventTriggerConfig"]["scale"].update(to))


def state(v, word):
    v.edit(lambda x: x["parts"][NAME]["properties"].update(provisioningState=word))


def open_notes(v):
    return [n.name for n in (v.tmp / ".r55-rollout/notes").glob("ask-*") if not (n.parent / n.name.replace("ask-", "run-")).exists()]


def test_2_other_capitals_hide_no_open_attempt_and_count_no_attempt_anew(v):
    key = sha(v)
    v.fault("--method patch", "refuse", error="ERROR: connection was reset")
    assert again(v, "-Approved", key, "-Group", GROUP.upper()) == 2 and patches(v) == 1 and "did not arrive in time" in v.said, v.said        # one approval, however it is typed
    for group in (GROUP, GROUP.upper(), GROUP.title()):
        assert again(v, "-Group", group) == 2 and "nobody knows what became of it" in v.said and patches(v) == 1, v.said


def test_4_a_look_says_when_the_list_had_been_read_and_for_which_job(v):
    assert v.look() == 0, v.said
    kept, = v.looks.glob("look-*.json")
    doc, calls = json.loads(kept.read_text()), v.load()["calls"]
    listed = [t for t, line in calls if "execution list" in line][-1]
    assert doc["at"] < listed[:23] + "Z" < doc["seen"] and len(doc["face"]) == 64


def test_4_the_proof_that_a_failed_run_is_over_has_a_time_of_its_own_after_azures_last_answer_about_it(v):
    """WorkSpace, V12b round 7: the list is read first, and only then is Azure asked whether a copy is left."""
    v.edit(lambda x: x["parts"][NAME]["runs"].append(a_run(NAME, 3, status="Failed", start=iso(hours=1), end=None)))
    v.look()
    kept, = v.looks.glob("look-*.json")
    doc, calls = json.loads(kept.read_text()), v.load()["calls"]
    asked = [t for t, line in calls if "replica list" in line]
    assert asked and [r for r in doc["runs"] if r.get("over") is True], v.said
    assert doc["seen"] < asked[-1][:23] + "Z" < doc["proven"], (doc["seen"], asked, doc["proven"])


@pytest.mark.parametrize("reply,over", [("[]", True), (" [ ] ", True), ("", False), ("null", False), ('[{"name": "copy"}]', False),
                                        ("[null]", False), ('[""]', False), ("[0]", False), ("[false]", False), ("[[]]", False), ("[{}]", False), ("{}", False), ('{"value": []}', False), ('""', False), ("0", False), ("false", False)])
def test_4_only_an_empty_list_says_that_no_copy_of_a_failed_run_is_left(v, tmp_path, monkeypatch, reply, over):
    """A fresh reviewer and WorkSpace, V12b round 8: no answer at all, and a list with an empty entry, counted as an empty list."""
    bin_ = tmp_path / "reply-bin"
    bin_.mkdir()
    (tmp_path / "reply").write_text(reply)
    az = bin_ / "az"
    az.write_text(f'#!/bin/bash\ncase " $* " in *" job replica list "*) cat {tmp_path}/reply; exit 0;; esac\nexec {base.BIN}/az "$@"\n')
    az.chmod(0o755)
    monkeypatch.setattr(base, "BIN", f"{bin_}:{base.BIN}")
    v.edit(lambda x: x["parts"][NAME]["runs"].append(a_run(NAME, 3, status="Failed", start=iso(hours=1), end=None)))
    assert v.look() == (0 if over else 2), v.said
    kept, = v.looks.glob("look-*.json")
    assert any(r.get("over") is True for r in json.loads(kept.read_text())["runs"]) is over, v.said


@pytest.mark.parametrize("word", ["InProgress", "Failed", None])
def test_5_an_attempt_has_arrived_only_when_azure_says_succeeded(v, word):
    key = sha(v)
    v.fault("--method patch", "refuse", error="ERROR: connection was reset")
    assert again(v, "-Approved", key) == 2
    scale(v, pollingInterval=300)
    state(v, word)
    assert v.go("-Back") == 2 and "counts as open until Azure says Succeeded" in v.said and len(open_notes(v)) == 1, v.said
    state(v, "Succeeded")
    assert v.go("-Back") == 0 and "arrived" in v.said and open_notes(v) == [] and patches(v) == 1, v.said


def test_7_the_job_is_read_again_right_before_sending(v):
    key = sha(v)
    v.edit(lambda x: x["parts"][NAME].update(pending={"at": 2, "body": {"properties": {"configuration": {"eventTriggerConfig": {"scale": {"maxExecutions": 2}}}}}}))
    assert again(v, "-Approved", key) == 2 and "Nothing was sent" in v.said and patches(v) == 0 and open_notes(v) == [], v.said
    scale(v, maxExecutions=1)
    assert again(v, "-Approved", key) == 2 and "its one attempt was used" in v.said and patches(v) == 0
    assert again(v, "-Approved", sha(v)) == 0 and v.every() == 300


def test_7_a_last_look_without_an_answer_sends_nothing_and_leaves_nothing_open(v):
    key = sha(v)
    v.edit(lambda x: x["faults"].append({"match": "--method get", "how": "refuse", "times": 99, "skip": 1, "error": "ERROR: (AuthorizationFailed)"}))
    assert again(v, "-Approved", key) == 2 and patches(v) == 0 and open_notes(v) == [], v.said
    assert len(list((v.tmp / ".r55-rollout/notes").glob("ask-*"))) == 1


@pytest.mark.parametrize("over,code", [({}, 0), ({"alive": True}, 2), ({"start": 10}, 2)])
def test_3_a_failed_run_without_an_end_is_over_by_the_rollouts_own_rule_or_hold_and_never_back(v, over, code):
    if "start" in over:                                              # minutes ago, counted now: on GitHub half an hour can lie between reading this file and this test
        over = {"start": iso(minutes=over["start"])}
    v.edit(lambda x: x["parts"][NAME]["runs"].append(a_run(NAME, 3, status="Failed", **{"start": iso(hours=1), **over})))
    assert v.look() == code and ('"verdict": "OK"' if code == 0 else '"verdict": "HOLD"') in v.said, v.said


# ------------------------------------------------------------------ WorkSpace, V12b round 5, HIGH 2: what is missing or damaged restores no approval
def used_up(v):
    """One attempt that Azure refused, and that is closed. Its approval."""
    key = sha(v)
    v.fault("--method patch", "refuse", error="ERROR: connection was reset", logged="Conflict")
    assert again(v, "-Approved", key) == 2 and again(v, "-Approved", key) == 2 and "was refused (Conflict)" in v.said and patches(v) == 1 and open_notes(v) == [], v.said
    return key


def test_an_intact_closure_needs_a_new_approval(v):
    key = used_up(v)
    assert again(v, "-Approved", key) == 2 and "its one attempt was used" in v.said and patches(v) == 1
    assert again(v, "-Approved", sha(v)) == 0 and patches(v) == 2 and v.every() == 300


@pytest.mark.parametrize("gone", ["note", "chain", "both words of it", "note changed", "chain changed", "all notes", "the whole chain"])
def test_a_missing_or_changed_attempt_sends_nothing_whatever_is_approved(v, gone):
    key = used_up(v)
    notes, chain = v.tmp / ".r55-rollout/notes", v.tmp / ".r55-voice-back"
    ask, = notes.glob("ask-*.json")
    link, = chain.glob("attempt-*.json")
    if gone in ("note", "both words of it", "all notes"):
        ask.unlink()
    if gone in ("both words of it", "all notes"):
        for f in notes.glob("run-*.json"):
            f.unlink()
    if gone == "note changed":
        ask.write_text(ask.read_text().replace("voice-job-back", "voice-job-b"))
    if gone in ("chain", "the whole chain"):
        link.unlink()
    if gone == "chain changed":
        link.write_text(link.read_text()[:-20])
    for args in (("-Approved", key), ("-Approved", "0" * 64), ()):
        assert again(v, *args) == 2 and "not whole" in v.said and patches(v) == 1 and v.every() == 60, v.said
    assert v.look("-Approved", key) == 2 and "HOLD" in v.said and patches(v) == 1


@pytest.mark.parametrize("damage", [lambda t, d: "", lambda t, d: t[:-9], lambda t, d: json.dumps({**d, "number": "another"}), lambda t, d: json.dumps({k: x for k, x in d.items() if k != "refused"}), lambda t, d: json.dumps({**d, "at": "2020-01-01T00:00:00.000Z"}), lambda t, d: json.dumps({**d, "done": True})],
                         ids=["empty", "cut off", "another attempt", "no word", "older than the question", "two words"])
def test_a_damaged_closure_counts_as_open_and_sends_nothing(v, damage):
    key = used_up(v)
    run, = (v.tmp / ".r55-rollout/notes").glob("run-*.json")
    run.write_text(damage(run.read_text(), json.loads(run.read_text())))
    v.edit(lambda x: [x.pop(k, None) for k in ("activity",)])
    assert v.look("-Approved", key) == 2 and "HOLD" in v.said
    assert again(v, "-Approved", key) == 2 and patches(v) == 1 and v.every() == 60, v.said


def test_a_gap_in_the_notes_is_seen_before_anything_is_written(v):
    key = sha(v)
    notes = v.tmp / ".r55-rollout/notes"
    (notes / "ask-0002.json").write_text(json.dumps({"step": "another", "number": "n", "asked": iso(hours=1)}))
    assert again(v, "-Approved", key) == 2 and "not whole" in v.said and patches(v) == 0 and not list((v.tmp / ".r55-voice-back").glob("*")), v.said
