"""Release 5.5 (R213, R214, offline): the three release plans, filled with invented values, sealed, and read by the real engine."""
import json
import re
import shutil
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/rollout"))
import seal_plan as sp  # noqa: E402
import voice_job_schedule as vs  # noqa: E402

PLANS = sorted((ROOT / "deploy/r55/plans").glob("*.json"))
BACK = ROOT / "deploy/r55/back/r246.json"
MP4 = ROOT / "deploy/r55/plans/1-mp4.json"
JOB = {"properties": {"provisioningState": "Succeeded",
                      "configuration": {"triggerType": "Event", "replicaRetryLimit": 0, "replicaTimeout": 900, "secrets": None, "scheduleTriggerConfig": None, "eventTriggerConfig": {
                          "parallelism": 1, "replicaCompletionCount": 1, "scale": {"maxExecutions": 1, "minExecutions": 0, "pollingInterval": 300, "rules": [
                              {"identity": "id", "name": "finishing", "type": "azure-queue", "metadata": {"accountName": "synthetic", "queueLength": "1", "queueLengthStrategy": "visibleonly", "queueName": "q"}}]}}},
                      "environmentId": "/env", "template": {"containers": [{"name": "c", "image": "x", "resources": {"cpu": 2.0, "memory": "4Gi"}, "env": [{"name": "A", "value": "b"}]}]}}}


def image(name):
    return f"registry.example/{name}@sha256:{sha256(name.encode()).hexdigest()}"


def built(plan):
    """What earlier rollouts proved, as ``chain`` gives it: each step that this plan says it needs, and nothing about the state."""
    first = {"name": "5.4.4-I1", "receipt": "d41f7d2f" + "0" * 52 + "a74e", "result": "PASS", "done": {}, "end": None}
    return [first, *({"name": n, "receipt": sha256(n.encode()).hexdigest(), "result": "PASS", "done": {s: [] for s in ids}, "end": None} for n, ids in plan.get("after", {}).items())]


def receipt_of(plan, *ids):
    return {"name": plan["name"], "receipt": sha256(repr(ids).encode()).hexdigest(), "result": "STAGE DONE", "done": {s: [] for s in ids}, "end": None}


def values(plan):
    text = json.dumps(plan)
    out = {}
    for name in set(sp.MARK.findall(text)) - {"VOICE_EVENT", "SWITCHED"}:
        out[name] = image(name.lower()) if name.endswith(("_IS", "_IMAGE")) and name != "API_REVISION_IS" else f"https://{name.lower().replace('_', '-')}.example" if name.endswith("_URL") else "v-" + name.lower()
    out["START"] = {}
    out["BUILT_ON"] = built(plan)
    for k, p in plan["parts"].items():
        doc = json.loads(json.dumps(JOB)) if p["kind"] == "jobs" else {"revisions": {}, "activeRevisions": [p["name"] + "--old"] + ([p["name"] + "--r1", p["name"] + "--r2", p["name"] + "--r3"] if "stop_older" in text and k == "api" else []), "properties": {"provisioningState": "Succeeded", "template": {"revisionSuffix": "old", "containers": [{"name": "c", "env": []}]}, "configuration": {
            "activeRevisionsMode": "Multiple" if k == "api" else "Single", "ingress": {"traffic": [{"revisionName": p["name"] + "--old", "weight": 100}]}}}}
        doc["name"] = p["name"]
        doc["properties"]["template"]["containers"][0]["image"] = out[p["image_now"].strip("@")]
        if k == "voice" and '"voice-every-minute"' in text:                          # this plan begins after the switch of R221
            doc["properties"]["template"]["containers"][0]["env"].append({"name": vs.SWITCH, "value": "1"})
        out["START"][k] = doc
    for k, names in plan.get("on_at_start", {}).items():                             # what must be there already, with any value
        out["START"][k]["properties"]["template"]["containers"][0].setdefault("env", []).extend({"name": n, "value": "1"} for n in names)
    if "CARDS_DAY" in out:
        out["CARDS_DAY"] = "20270212-1"
    if "SAFETY_SINCE" in out:
        out.update(SAFETY_SINCE="2027-01-12T20:00:00+00:00", SAFETY_ADDRESS="https://synthetic.cognitiveservices.azure.com", SAFETY_PRICES_READ="2027-01-12", SAFETY_TEXT_MICRO="380000", SAFETY_IMAGE_MICRO="750000", SAFETY_SOUND_MICRO="1000000")
    if "API_REVISION_IS" in out:
        out["API_REVISION_IS"] = "ca-textvideo-api-v44-pilot--old"
    return out


@pytest.mark.parametrize("path", PLANS, ids=lambda p: p.stem)
def test_each_plan_can_be_sealed_and_the_engine_accepts_its_form(path, tmp_path):
    plan = json.loads(path.read_text())
    text = sp.seal(plan, values(plan), root=ROOT / "deploy/r55")
    assert "@@" not in text and "@file:" not in text and "R55CHECK" in text
    assert sp.seal(plan, values(plan), root=ROOT / "deploy/r55") == text        # the same words give the same seal
    if not shutil.which("pwsh"):
        pytest.skip("needs PowerShell 7")
    (tmp_path / "plan.json").write_text(text)
    line = f"Import-Module '{ROOT / 'deploy/r55/Rollout.psm1'}'; exit (Invoke-Rollout -PlanFile '{tmp_path / 'plan.json'}' -PlanSha256 {sha256(text.encode()).hexdigest()} -Folder '{tmp_path / 'run'}' -CheckOnly)"
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "az").write_text("#!/bin/sh\necho 'ERROR: (AuthorizationFailed) synthetic' >&2\nexit 1\n")
    (bin_ / "az").chmod(0o755)
    done = subprocess.run(["pwsh", "-NoProfile", "-NoLogo", "-Command", line], capture_output=True, text=True, timeout=120, env={"PATH": f"{bin_}:/usr/local/bin:/usr/bin:/bin", "HOME": str(tmp_path)})
    assert done.returncode == 2 and "a read failed" in done.stdout, done.stdout           # past every check of the plan, stopped at the first read


def steps(name):
    return {s["id"]: s for g in json.loads((ROOT / f"deploy/r55/plans/{name}.json").read_text())["stages"] for s in g["steps"]}


def test_the_first_part_touches_only_what_the_mp4_needs_and_opens_the_new_way_last():
    s = steps("1-mp4")
    assert {x["part"] for x in s.values()} == {"voice", "api", "studio"}
    order = list(s)
    assert order.index("voice") < order.index("api") < order.index("api-visitors") < order.index("studio") < order.index("voice-switches") < order.index("api-switches") and "voice-every-minute" not in order
    first = [s[k] for k in order[:order.index("voice-switches")]]
    # new programs first, every switch off. The API's first start gets the whole name of the approved table (R220, review V12a): without
    # it a saved clip could go into no new plan. It switches nothing on
    assert {k: x["env"] for k, x in zip(order, first) if "env" in x} == {"api": {"STUDIO_VERSIONS_TABLE_ID": "@@VERSIONS_TABLE_ID@@"}}
    for k in ("STUDIO_FILM_ONE_FILE", "STUDIO_SPEECH_HD_MICRO_PER_MILLION", "STUDIO_VOICE_TONES", "STUDIO_FINISHING_PRICES_READ"):
        assert s["voice-switches"]["env"][k] == s["api-switches"]["env"][k]
    assert all(s[k]["no_visitors"] and s[k]["probes"] for k in ("api", "api-switches"))


def test_the_second_part_starts_with_the_writer_and_ends_with_the_rendering_job():
    s = steps("2-ledger-and-jobs")
    assert list(s) == ["writer", "settlement", "reader", "clip", "render"] and s["reader"]["watch"]["runs"] == 3
    assert all("watch" in s[k] for k in ("settlement", "reader", "clip", "render"))


def test_only_known_switches_are_in_the_plans():
    """Every setting a plan changes is read by a program of this repository."""
    code = "".join(p.read_text(errors="ignore") for d in ("backend", "gateway/studio_durable_gateway") for p in (ROOT / d).glob("*.py"))
    for p in PLANS:
        for s in steps(p.stem).values():
            for k in s.get("env", {}):
                assert re.search(rf"\b{k}\b", code), k


@pytest.mark.parametrize("change,why", [
    (lambda v: v.pop("API_IMAGE"), "API_IMAGE has no value"), (lambda v: v.update(API_IMAGE="registry.example/api:latest"), "full digest"), (lambda v: v.update(OTHER="x"), "nothing in this plan uses OTHER"),
    (lambda v: v.update(FAL_KEY="x"), "does not belong"), (lambda v: v.update(API_IMAGE=v["API_IS"]), "would change nothing"), (lambda v: v.update(HD_SPEECH_MICRO=""), "has no value")])
def test_a_plan_that_is_not_whole_is_not_sealed(change, why):
    plan = json.loads(MP4.read_text())
    v = values(plan)
    change(v)
    with pytest.raises(sp.NotWhole, match=why):
        sp.seal(plan, v, root=ROOT / "deploy/r55")


def test_a_part_that_stays_off_is_left_out_and_a_wrong_name_is_refused(tmp_path, capsys, monkeypatch):
    plan = json.loads(MP4.read_text())
    v = values(plan)
    got = json.loads(sp.seal(plan, v, root=ROOT / "deploy/r55", leave_out=["studio-wakes-the-api"]))
    assert "studio-wakes-the-api" not in [s["id"] for g in got["stages"] for s in g["steps"]]
    with pytest.raises(sp.NotWhole, match="no such step"):
        sp.seal(plan, v, root=ROOT / "deploy/r55", leave_out=["studio-wakes-the-apy"])
    (tmp_path / "start.json").write_text(json.dumps(v.pop("START")))
    v.pop("BUILT_ON")
    (tmp_path / "v.json").write_text(json.dumps(v))
    monkeypatch.setattr(sp, "chain", lambda paths: built(plan))
    args = [str(MP4), str(tmp_path / "v.json"), str(tmp_path / "out.json"), "--start", str(tmp_path / "start.json"), "--receipts", "receipt.json"]
    assert sp.main(args) == 2 and "--way-back" in capsys.readouterr().out                # its second half needs Studio's prepared way back; what the receipt must say: test_r55_way_back_build.py
    args += ["--way-back", str(tmp_path / "v.json"), "--way-back-sha256", sha256((tmp_path / "v.json").read_bytes()).hexdigest()]
    monkeypatch.setattr(sp, "prepared", lambda *a: None)
    assert sp.main(args) == 0 and sha256((tmp_path / "out.json").read_bytes()).hexdigest() in capsys.readouterr().out
    assert sp.main(args) == 2 and "there already" in capsys.readouterr().out               # a sealed plan is never written over


def test_the_schedule_change_is_the_tools_own_and_a_job_that_is_not_as_expected_is_refused():
    with pytest.raises(sp.NotWhole, match="one at a time"):
        sp.voice_event(JOB)                                                              # the program does not hold to one at a time yet
    odd = json.loads(json.dumps(JOB))
    odd["properties"]["template"]["containers"][0]["env"].append({"name": vs.SWITCH, "value": "1"})
    assert sp.voice_event(odd)["scale"]["pollingInterval"] == vs.AFTER
    odd["properties"]["configuration"]["eventTriggerConfig"]["scale"]["maxExecutions"] = 2
    with pytest.raises(sp.NotWhole, match="runs at once"):
        sp.voice_event(odd)


# ------------------------------------------------------------------ review V14, numbers 1 and 7
def sealed(plan, v, **kw):
    return json.loads(sp.seal(plan, v, root=ROOT / "deploy/r55", **kw))


def put(v, part, **env):
    v["START"][part]["properties"]["template"]["containers"][0].setdefault("env", []).extend({"name": k, "value": x} for k, x in env.items())


def test_the_whole_start_is_sealed_and_a_wrong_one_refused():
    plan = json.loads(MP4.read_text())
    v = values(plan)
    got = sealed(plan, v)
    assert all(p["start"] == v["START"][k] for k, p in got["parts"].items())
    for change, why in ((lambda s: s.pop("writer"), "--start"), (lambda s: s["api"].update(name="other"), "another part"), (lambda s: s["api"]["properties"].update(provisioningState="InProgress"), "not finished"),
                        (lambda s: s["voice"]["properties"]["configuration"].update(secrets=[{"name": "a", "value": "b"}]), "shows a secret")):
        odd = json.loads(json.dumps(v))
        change(odd["START"])
        with pytest.raises(sp.NotWhole, match=why):
            sealed(plan, odd)


@pytest.mark.parametrize("path", PLANS, ids=lambda p: p.stem)
def test_every_new_switch_must_be_off_at_the_start(path):
    plan = json.loads(path.read_text())
    for part, names in plan["off_at_start"].items():
        for name in names:
            v = values(plan)
            put(v, part, **{name: "0"})                                                 # there at all is not off: 5.4.4 never had it
            with pytest.raises(sp.NotWhole, match=f"{part} has settings that must be off at the start: {name}"):
                sealed(plan, v)
    brought = {(s["part"], k) for g in plan["stages"] for s in g["steps"] for k in s.get("env", {})}
    assert brought - {(p, n) for p, names in plan["off_at_start"].items() for n in names} <= {("voice", "STUDIO_FINISHING_PRICES_READ"), ("api", "STUDIO_FINISHING_PRICES_READ"), ("render", "LEDGER_DEPLOYMENT_IMAGE_DIGEST")}


@pytest.mark.parametrize("path", PLANS, ids=lambda p: p.stem)
def test_needs_name_earlier_steps_and_no_switch_goes_without_its_programs(path):
    seen = []
    for g in json.loads(path.read_text())["stages"]:
        for s in g["steps"]:
            assert set(s.get("needs", [])) <= set(seen), s["id"]
            assert s.get("needs") or not seen, s["id"]                                   # only the first step needs nothing
            assert "env" not in s or "image" in s or s["part"] != "voice" or s["before"]
            seen.append(s["id"])


def test_a_step_that_others_need_is_left_out_only_when_the_start_shows_it():
    plan = json.loads(MP4.read_text())
    v = values(plan)
    with pytest.raises(sp.NotWhole, match="voice is left out, other steps need it"):
        sealed(plan, v, leave_out=["voice"])
    v["START"]["voice"]["properties"]["template"]["containers"][0]["image"] = v["VOICE_IS"] = v["VOICE_IMAGE"]
    with pytest.raises(sp.NotWhole, match="no receipt shows that it is done"):           # Azure looks as if it were done; that is not enough
        sealed(plan, v, leave_out=["voice"])
    v["BUILT_ON"].append(receipt_of(plan, "voice"))
    got = sealed(plan, v, leave_out=["voice"])
    assert got["done_before"] == ["voice"] and got["stages"][0]["steps"][0]["id"] == "api"


def test_the_voice_job_looks_every_minute_only_by_a_plan_of_its_own():
    """Review V12, round 2: five minutes until the watching and the way back are there."""
    assert [p.stem for p in PLANS if "VOICE_EVENT" in p.read_text()] == ["4-voice-every-minute"] and list(steps("4-voice-every-minute")) == ["voice-every-minute"]


def test_the_library_is_switched_on_only_over_an_api_of_5_5_that_is_alone():
    plan = json.loads((ROOT / "deploy/r55/plans/3-saved-clips.json").read_text())
    first = plan["stages"][0]["steps"][0]
    assert first["id"] == "api-library" and first["before"] == ["api-now"] and plan["probes"]["api-now"]["equals"]["segments"] == "404 segments_off"      # 5.4.4 does not know this answer
    v = values(plan)
    sealed(plan, v)
    v["START"]["api"]["activeRevisions"].append("ca-textvideo-api-v44-pilot--older")
    with pytest.raises(sp.NotWhole, match="other active revisions"):
        sealed(plan, v)


# ------------------------------------------------------------------ the content check
SAFETY = ROOT / "deploy/r55/plans/5-content-check.json"


def test_the_content_check_comes_first_into_the_job_then_into_the_api_with_the_same_words():
    s = steps("5-content-check")
    assert list(s) == ["voice-safety", "api-safety", "api-safety-visitors", "api-safety-old-off", "api-release", "api-release-visitors", "api-release-old-off"]
    assert s["voice-safety"]["env"] == s["api-safety"]["env"] and s["voice-safety"]["before"] == ["services", "safety"] and len(s["voice-safety"]["env"]) == 8
    assert set(s["api-release"]["env"]) == {"STUDIO_SAFETY_OVERRIDE", "STUDIO_SAFETY_ADMIN"} and not set(s["api-release"]["env"]) & set(s["api-safety"]["env"])
    plan = json.loads(SAFETY.read_text())
    v = values(plan)
    got = sealed(plan, {k: x for k, x in v.items() if k != "ADMIN_ACCOUNT"}, leave_out=["api-release", "api-release-visitors", "api-release-old-off"])       # the release stays off
    import content_safety as cs
    conf = cs.settings(got["stages"][0]["steps"][0]["env"])
    assert len(got["stages"]) == 1 and conf["daily"] == 3_000_000 and conf["override"] is False and "STUDIO_SAFETY_ADMIN" not in json.dumps(got["stages"])


def put_in(v, step, plan):
    """The start as it is after this step."""
    text = json.dumps(step["env"])
    for k, x in v.items():
        if type(x) is str:
            text = text.replace(f"@@{k}@@", x)
    put(v, step["part"], **json.loads(text))


def test_what_is_left_becomes_a_new_plan_from_what_is_installed():
    """Later, or after a stop: the steps that are done are left out, and their own settings may be there, exactly as they brought them."""
    plan, s = json.loads(SAFETY.read_text()), steps("5-content-check")
    done = ["voice-safety", "api-safety", "api-safety-visitors", "api-safety-old-off"]
    v = values(plan)
    v["BUILT_ON"].append(receipt_of(plan, *done))
    with pytest.raises(sp.NotWhole, match="is left out, other steps need it"):
        sealed(plan, v, leave_out=done)
    v = values(plan)
    v["BUILT_ON"].append(receipt_of(plan, *done))
    for k in done[:2]:
        put_in(v, s[k], plan)
    api = v["START"]["api"]
    api["properties"]["configuration"]["ingress"]["traffic"] = [{"revisionName": "ca-textvideo-api-v44-pilot--r55-550-safety", "weight": 100}]
    api["activeRevisions"] = ["ca-textvideo-api-v44-pilot--r55-550-safety"]
    got = sealed(plan, v, leave_out=done)
    assert got["done_before"] == ["api-safety-old-off"] and [x["id"] for x in got["stages"][0]["steps"]] == ["api-release", "api-release-visitors", "api-release-old-off"]
    for e in api["properties"]["template"]["containers"][0]["env"]:
        if e["name"] == "STUDIO_SAFETY_DAILY_MICRO":
            e["value"] = "9000000"                                                       # there, but not as the step brought it
    with pytest.raises(sp.NotWhole, match="must be off at the start: STUDIO_SAFETY_DAILY_MICRO"):
        sealed(plan, v, leave_out=done)


def test_older_revisions_are_switched_off_one_by_one_and_never_the_visited_one():
    plan = json.loads((ROOT / "deploy/r55/plans/0-older-revisions.json").read_text())
    v = values(plan)
    got = [s for g in sealed(plan, v)["stages"] for s in g["steps"]]
    name = "ca-textvideo-api-v44-pilot"
    assert [(s["id"], s["stop_revision"], s["quiet_seconds"]) for s in got] == [("api-older-off-1", name + "--r1", 1), ("api-older-off-2", name + "--r2", 1), ("api-older-off-3", name + "--r3", 300)]
    v["START"]["api"]["activeRevisions"] = [name + "--old"]
    with pytest.raises(sp.NotWhole, match="no older active revision"):
        sealed(plan, v)
    v["START"]["api"]["properties"]["configuration"]["ingress"]["traffic"] = [{"latestRevision": True, "weight": 100}]
    with pytest.raises(sp.NotWhole, match="not clear which revision"):
        sealed(plan, v)


# ------------------------------------------------------------------ the way back from R246
def test_the_way_back_from_the_lasting_record_proves_first_and_never_changes_a_program():
    plan = json.loads(BACK.read_text())
    s = [x for g in plan["stages"] for x in g["steps"]]
    assert [x["id"] for x in s] == ["reader-both", "reader-old-list", "writer-old-rule"] and not any("image" in x for x in s)       # switches only: the writer's program never goes back
    assert s[1]["before"] == ["coverage"] and s[1]["watch"]["runs"] == 3 and s[1]["watch"]["equals"]["matched.read_status"] == "read"     # the old rule reads everything by itself before the writer follows
    assert all(s[n]["needs"] == [s[n - 1]["id"]] for n in (1, 2)) and s[2]["quiet_seconds"] == 300
    want = plan["probes"]["coverage"]["equals"]
    assert all(want[k] is True for k in ("ok", "fits", "sameRequests", "sameBills", "booked", "tagsKnown", "nothingOpen", "explained", "idle")) and want["open"] == 0
    sealed(plan, values(plan))


# ------------------------------------------------------------------ review V14, round 3: the chain
def test_the_first_link_is_exactly_the_receipt_of_5_4_4_and_its_own_field_says_pass(tmp_path):
    assert sp.ANCHOR == "d41f7d2f25b789f1dfe67adfb7149730f53c70904491abb9fea87e410433a74e"
    file = tmp_path / "r.json"
    for text, good in (('{"result": "PASS", "step": "p26b-rollout"}', True), ('{"result": "STOPPED", "note": "no PASS"}', False), ('{"finalCheck": "PASS"}', False)):
        file.write_text(text)
        mark = sha256(text.encode()).hexdigest()
        with pytest.raises(sp.NotWhole, match="not the receipt"):
            sp.chain([file])                                                            # another file
        if good:
            assert sp.chain([file], anchor=mark)[0]["receipt"] == mark
        else:
            with pytest.raises(sp.NotWhole, match="not the receipt"):
                sp.chain([file], anchor=mark)


def test_a_part_that_moved_since_the_last_proven_state_is_not_sealed():
    plan = json.loads(MP4.read_text())
    v = values(plan)
    v["START"]["api"].update(face="f" * 64, revisions={"r": 1})
    end = {"who": {}, "face": "f" * 64, "revisions": {"r": 1}}
    v["BUILT_ON"][-1]["end"] = {"api": end}
    sealed(plan, v)
    for odd in ({**end, "face": "0" * 64}, {**end, "revisions": {"r": 2}}):
        v["BUILT_ON"][-1]["end"] = {"api": odd}
        with pytest.raises(sp.NotWhole, match="api is not as"):
            sealed(plan, v)


def test_only_the_ledgers_own_epoch_may_move_and_every_plan_says_so():
    """It rises by itself when a run of the balance reader is cut off. A Resume still shows in the stop number, which may not move."""
    seen = 0
    for f in sorted((ROOT / "deploy/r55").rglob("*.json")):
        for name, q in json.loads(f.read_text()).get("probes", {}).items():
            assert q.get("moves", []) == (["collectorEpoch"] if name == "ledger" else []), f"{f.name}: {name}"
            seen += name == "ledger"
            assert name != "ledger" or {"collectorEpoch", "stopVersion", "postedNano"} <= set(q["keep"]), f.name
    assert seen >= 16


@pytest.mark.parametrize("check,moves,good", [("ledger", ["collectorEpoch"], True), ("ledger", [], True), ("ledger", ["stopVersion"], False), ("ledger", ["collectorEpoch", "postedNano"], False), ("services", ["stops"], False),
                                              ("services", ["collectorEpoch"], False)])
def test_only_the_ledgers_own_epoch_may_move_in_a_sealed_plan(check, moves, good):
    """A fresh reviewer, V14 round 6: nothing but ADMIN's eyes kept another number out of it."""
    plan = json.loads((ROOT / "deploy/r55/plans/3-saved-clips.json").read_text())
    plan["probes"][check]["moves"] = moves
    if good:
        assert sealed(plan, values(plan))["probes"][check]["moves"] == moves
    else:
        with pytest.raises(sp.NotWhole, match=f"the check {check} lets something move"):
            sealed(plan, values(plan))
