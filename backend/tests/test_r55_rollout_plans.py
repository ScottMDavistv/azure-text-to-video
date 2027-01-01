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
JOB = {"properties": {"provisioningState": "Succeeded",
                      "configuration": {"triggerType": "Event", "replicaRetryLimit": 0, "replicaTimeout": 900, "secrets": None, "scheduleTriggerConfig": None, "eventTriggerConfig": {
                          "parallelism": 1, "replicaCompletionCount": 1, "scale": {"maxExecutions": 1, "minExecutions": 0, "pollingInterval": 300, "rules": [
                              {"identity": "id", "name": "finishing", "type": "azure-queue", "metadata": {"accountName": "synthetic", "queueLength": "1", "queueLengthStrategy": "visibleonly", "queueName": "q"}}]}}},
                      "template": {"containers": [{"name": "c", "image": "x", "resources": {"cpu": 2.0, "memory": "4Gi"}, "env": [{"name": "A", "value": "b"}]}]}}}


def image(name):
    return f"registry.example/{name}@sha256:{sha256(name.encode()).hexdigest()}"


def values(plan):
    text = json.dumps(plan)
    out = {}
    for name in set(sp.MARK.findall(text)) - {"VOICE_EVENT"}:
        out[name] = image(name.lower()) if name.endswith(("_IS", "_IMAGE")) and name != "API_REVISION_IS" else f"https://{name.lower().replace('_', '-')}.example" if name.endswith("_URL") else "v-" + name.lower()
    return out


@pytest.mark.parametrize("path", PLANS, ids=lambda p: p.stem)
def test_each_plan_can_be_sealed_and_the_engine_accepts_its_form(path, tmp_path):
    plan = json.loads(path.read_text())
    text = sp.seal(plan, values(plan), root=ROOT / "deploy/r55", job=JOB)
    assert "@@" not in text and "@file:" not in text and "R55CHECK" in text
    assert sp.seal(plan, values(plan), root=ROOT / "deploy/r55", job=JOB) == text        # the same words give the same seal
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
    assert order.index("voice") < order.index("api") < order.index("api-visitors") < order.index("studio") < order.index("voice-switches") < order.index("voice-every-minute") < order.index("api-switches")
    first = [s[k] for k in order[:order.index("voice-switches")]]
    assert all("env" not in x for x in first)                                              # new programs first, every switch off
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
    plan = json.loads(PLANS[0].read_text())
    v = values(plan)
    change(v)
    with pytest.raises(sp.NotWhole, match=why):
        sp.seal(plan, v, root=ROOT / "deploy/r55", job=JOB)


def test_a_part_that_stays_off_is_left_out_and_a_wrong_name_is_refused(tmp_path, capsys):
    plan = json.loads(PLANS[0].read_text())
    v = values(plan)
    got = json.loads(sp.seal(plan, v, root=ROOT / "deploy/r55", job=JOB, leave_out=["voice-every-minute"]))
    assert "voice-every-minute" not in [s["id"] for g in got["stages"] for s in g["steps"]]
    with pytest.raises(sp.NotWhole, match="no such step"):
        sp.seal(plan, v, root=ROOT / "deploy/r55", job=JOB, leave_out=["voice-evry-minute"])
    (tmp_path / "v.json").write_text(json.dumps(v))
    (tmp_path / "job.json").write_text(json.dumps(JOB))
    args = [str(PLANS[0]), str(tmp_path / "v.json"), str(tmp_path / "out.json"), "--job", str(tmp_path / "job.json")]
    assert sp.main(args) == 0 and sha256((tmp_path / "out.json").read_bytes()).hexdigest() in capsys.readouterr().out
    assert sp.main(args) == 2 and "there already" in capsys.readouterr().out               # a sealed plan is never written over


def test_the_schedule_change_is_the_tools_own_and_a_job_that_is_not_as_expected_is_refused():
    assert sp.voice_event(JOB)["scale"]["pollingInterval"] == vs.AFTER
    odd = json.loads(json.dumps(JOB))
    odd["properties"]["configuration"]["eventTriggerConfig"]["scale"]["maxExecutions"] = 2
    with pytest.raises(sp.NotWhole, match="runs at once"):
        sp.voice_event(odd)
