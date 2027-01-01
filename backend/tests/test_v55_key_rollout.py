"""R213 to R218, the keys' part: its steps fit Lane 1's engine, and its check says "pass" only for what it is meant to."""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from test_r55_rollout import page  # noqa: F401
from test_r55_rollout_plans import JOB, ROOT, sp, values
from test_r55_rollout_rehearsal import Real

KEYS = ROOT / "deploy" / "r55" / "keys"
PWSH = os.environ.get("PWSH")


def whole():
    """One release plan as Lane 1 makes it: the frame of his second plan, with these parts, probes and stages."""
    frame, mine = json.loads((ROOT / "deploy/r55/plans/2-ledger-and-jobs.json").read_text()), json.loads((KEYS / "steps.json").read_text())
    return {**frame, "parts": {**frame["parts"], **mine["parts"]}, "probes": {**frame["probes"], **mine["probes"]}, "off_at_start": mine["off_at_start"], "stages": mine["stages"], "name": mine["name"], "after": mine["after"]}


def steps():
    return [s for g in whole()["stages"] for s in g["steps"]]


def test_the_steps_can_be_sealed_and_the_engine_accepts_their_form(tmp_path):
    plan = whole()
    v = {k: x for k, x in values(plan).items()}
    text = sp.seal(plan, v, root=ROOT / "deploy/r55", job=JOB)
    assert "@@" not in text and "@file:" not in text and "keys-" in text
    if not PWSH:
        pytest.skip("needs PowerShell 7")
    (tmp_path / "plan.json").write_text(text)
    (tmp_path / "bin").mkdir()
    az = tmp_path / "bin" / "az"
    az.write_text("#!/bin/sh\necho 'ERROR: (AuthorizationFailed) synthetic' >&2\nexit 1\n")
    az.chmod(0o755)
    line = f"Import-Module '{ROOT / 'deploy/r55/Rollout.psm1'}'; exit (Invoke-Rollout -PlanFile '{tmp_path / 'plan.json'}' -PlanSha256 {sha256(text.encode()).hexdigest()} -Folder '{tmp_path / 'run'}' -CheckOnly)"
    done = subprocess.run([PWSH, "-NoProfile", "-NoLogo", "-Command", line], capture_output=True, text=True, timeout=120, check=False,
                          env={"PATH": f"{tmp_path / 'bin'}:/usr/local/bin:/usr/bin:/bin", "HOME": str(tmp_path), "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1", "POWERSHELL_TELEMETRY_OPTOUT": "1"})
    assert done.returncode == 2 and "a read failed" in done.stdout, done.stdout + done.stderr


@pytest.mark.skipif(not shutil.which("pwsh"), reason="needs PowerShell 7 on the path, as Lane 1's rehearsal")
@pytest.mark.parametrize("lost", [None, 0, 1, 5])
def test_the_rehearsal_runs_both_stages_to_the_receipt_also_when_an_answer_is_lost(tmp_path, page, lost):  # noqa: F811
    """Lane 1's engine and his stand-in for Azure, with these steps."""
    (tmp_path / "keys.json").write_text(json.dumps(whole()))
    w = Real(tmp_path, tmp_path / "keys.json", page)
    assert w.run("-CheckOnly") == 0 and w.changes == [], w.said
    if lost is not None:
        order = steps()
        w.fault("--method patch", "lose", skip=sum("stop_revision" not in s for s in order[:lost]))
    assert w.run("-Stage", "1") == 0, w.said[-3000:]
    assert w.go_on("-Stage", "2") == 0, w.said[-3000:]                            # ADMIN's set-up lies between the two
    assert w.receipt["result"] == "PASS" and w.changes == [w.plan["parts"][s["part"]]["name"] for s in steps()]
    after = w.load()["parts"]
    for name in ("job-r184-collector", "job-r184-adopter", "job-r184-lane-long"):
        assert {e["name"]: e["value"] for e in after[name]["properties"]["template"]["containers"][0]["env"]}["LEDGER_KEY_VERSIONS"] == "1"


def test_the_keys_plan_has_its_own_name_and_is_sealed_only_after_the_steps_it_needs():
    plan, others = whole(), {p.stem: json.loads(p.read_text()) for p in (ROOT / "deploy/r55/plans").glob("*.json")}
    assert plan["name"] == "keys" and plan["name"] not in {o["name"] for o in others.values()}
    assert plan["after"] == {"1-mp4": ["api-old-off", "studio"], "2-ledger-and-jobs": ["writer", "reader", "clip", "render"]}
    good = values(plan)
    assert sp.seal(plan, good, root=ROOT / "deploy/r55", job=JOB)
    for name, ids in plan["after"].items():
        assert set(ids) <= {s["id"] for g in others[name]["stages"] for s in g["steps"]}           # steps that really exist
        for i in ids:                                                                             # without the receipt of any one of them: no plan
            short = [{**b, "done": {k: v for k, v in b["done"].items() if (b["name"], k) != (name, i)}} for b in good["BUILT_ON"]]
            with pytest.raises(sp.NotWhole, match=f"needs step {i} of {name}"):
                sp.seal(plan, {**good, "BUILT_ON": short}, root=ROOT / "deploy/r55", job=JOB)


def test_no_part_has_a_name_that_powershell_takes_for_something_else():
    """A part named "keys" or "values" would hide the list of all parts from the engine."""
    assert not {"keys", "values", "count", "item"} & {n.lower() for d in ("parts", "probes") for n in whole()[d]}


def test_the_order_is_safe_and_no_job_moves_before_admins_set_up():
    order, first = [s["id"] for s in steps()], [s["id"] for s in whole()["stages"][0]["steps"]]
    assert order == ["keys-writer", "keys-api", "keys-api-visitors", "keys-api-old-off", "keys-studio", "keys-reader", "keys-clip", "keys-render"]
    assert first == order[:5] and all(s["part"] in ("reader", "clip", "render") for s in whole()["stages"][1]["steps"])
    assert "image" not in str([list(s) for s in steps()])                            # settings only


def test_every_setting_is_read_by_a_program_and_none_holds_a_key():
    code = "".join(p.read_text(errors="ignore") for d in ("backend", "gateway/studio_durable_gateway") for p in (ROOT / d).glob("*.py"))
    for s in steps():
        for k, v in s.get("env", {}).items():
            assert re.search(rf"\b{k}\b", code), k
            assert v in ("1", "true") or re.fullmatch(r"@@[A-Z_]+@@", v)
    with pytest.raises(sp.NotWhole, match="does not belong"):
        plan = whole()
        sp.seal(plan, {**values(plan), "FAL_KEY": "x"}, root=ROOT / "deploy/r55", job=JOB)


def check(*args, **env):
    done = subprocess.run([sys.executable, "-c", (KEYS / "check.py").read_text(), *args], capture_output=True, text=True, timeout=60, check=False, cwd=ROOT,
                          env={"PATH": os.environ["PATH"], "PYTHONPATH": "backend", **env})
    assert done.stdout.startswith("R55CHECK "), done.stderr
    return done.returncode, json.loads(done.stdout[9:])


@pytest.mark.parametrize("answers, good", [({}, True), ({"/v1/open": 200}, False), ({"/v1/tidy": 422}, False), ({"/healthz": 503}, False), ({"/v1/save": 302}, False)])
def test_the_service_passes_only_when_it_is_alive_and_refuses_strangers(answers, good):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _go(self):
            self.rfile.read(int(self.headers.get("content-length") or 0))
            self.send_response(answers.get(self.path, 200 if self.path == "/healthz" else 403))
            self.send_header("location", "/healthz")
            self.send_header("content-length", "0")
            self.end_headers()
        do_GET = do_POST = _go
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        code, said = check("service", f"http://127.0.0.1:{server.server_address[1]}")
    finally:
        server.shutdown()
        server.server_close()
    assert (code == 0) is good is said["pass"], said


def test_the_recorded_versions_must_be_the_jobs_own(tmp_path):
    (tmp_path / "ledger_identity.py").write_text('''
from types import SimpleNamespace as N
def connect(env):
    def read(name, args):
        assert name == "key_version" and args["use"] == "work"
        return {"billing": N(kind="committed", code=None, result={"version": "a" * 32}), "requests": N(kind="refused", code="keys_not_started", result=None)}[args["purpose"]]
    return N(read=read)
''')
    env = {"PYTHONPATH": str(tmp_path), "STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION": "a" * 32}
    assert check("recorded", "billing", **env)[1]["pass"] is True
    assert check("recorded", "billing", **{**env, "STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION": "b" * 32})[1]["billing"] == "another"
    code, said = check("recorded", "billing", "requests", **env)
    assert code == 1 and said["requests"] == "keys_not_started"
    for args in (("recorded",), ("other",), ("recorded", "odd")):
        assert check(*args, **env)[0] == 1


STAND_IN = '''
import json, os
from types import SimpleNamespace as N
def connect(env):
    def read(name, args=None):
        got = json.loads(os.environ["SAYS"]).get(name + ":" + (args or {}).get("purpose", ""))
        return N(kind="unavailable", code=None, result=None) if got is None else N(kind="committed", code=None, result=got)
    return N(read=read)
'''


def test_the_ledgers_own_word_about_its_stops(tmp_path):
    (tmp_path / "ledger_identity.py").write_text(STAND_IN)
    good = {"asOf": "2027-01-01T00:00:00+00:00", "admissionStopped": True, "dispatchStopped": True, "stopVersion": 7, "planOpen": False, "idle": True, "keyFence": ""}
    env = {"PYTHONPATH": str(tmp_path), "CONTAINER_APP_JOB_EXECUTION_NAME": "job-1"}
    code, said = check("stops", **env, SAYS=json.dumps({"key_stop_state:": good}))
    assert code == 0 and said == {"check": "keys-stops", "run": "job-1", "pass": True, **good}
    for bad in ({"admissionStopped": False}, {"dispatchStopped": False}, {"planOpen": True}, {"idle": False}, {"keyFence": "retire"}):
        assert check("stops", **env, SAYS=json.dumps({"key_stop_state:": {**good, **bad}}))[0] == 1, bad
    assert check("stops", **env, SAYS="{}")[0] == 1


def test_used_needs_the_jobs_own_confirmed_use_of_every_key(tmp_path):
    (tmp_path / "ledger_identity.py").write_text(STAND_IN)
    use = {"version": "a" * 32, "confirmed": True, "execution": "job-9", "workedAt": None}
    env = {"PYTHONPATH": str(tmp_path)}
    code, said = check("used", "billing", "requests", **env, SAYS=json.dumps({"key_worked:billing": use, "key_worked:requests": use}))
    assert code == 0 and said["billingConfirmed"] is said["requestsConfirmed"] is True and said["billing"] == use
    for other in ({"key_worked:billing": use}, {"key_worked:billing": use, "key_worked:requests": {**use, "confirmed": False}}):
        assert check("used", "billing", "requests", **env, SAYS=json.dumps(other))[0] == 1
    assert check("used", **env, SAYS="{}")[0] == 1


@pytest.mark.parametrize("answer, may, good", [(200, ["tidy"], True), (200, ["open", "save", "tidy"], False), (200, [], False), (403, ["tidy"], False), (302, ["tidy"], False)])
def test_the_key_service_is_only_asked_who_this_job_is_whatever_the_ledger_says(tmp_path, answer, may, good):
    """V15, round 3, HIGH 5: a check that reads must not be able to change anything, whatever happens meanwhile."""
    (tmp_path / "ledger_identity.py").write_text("raise RuntimeError('the ledger is not asked')\n")
    (tmp_path / "fal_key_callers.py").write_text("def bearer(env):\n    return 'Bearer mine'\n")
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _go(self):
            seen.append((self.command, self.path, self.headers.get("Authorization")))
            body = json.dumps({"may": may}).encode()
            self.send_response(answer)
            self.send_header("location", "/v1/tidy")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        do_GET = do_POST = _go
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        code, said = check("service-used", PYTHONPATH=str(tmp_path), FAL_KEY_SERVICE_URL=f"http://127.0.0.1:{server.server_address[1]}")
    finally:
        server.shutdown()
        server.server_close()
    assert (code == 0) is good is said["pass"] and seen == [("GET", "/v1/who", "Bearer mine")]


def test_each_job_has_to_show_its_own_real_use_before_the_rollout_goes_on():
    by, probes = {s["id"]: s for s in steps()}, whole()["probes"]
    assert by["keys-reader"]["before"] == ["keys-recorded-reader", "keys-caller"] and by["keys-reader"]["watch"]["runs"] == 4     # one key a run is confirmed by Fal
    for job in ("reader", "clip", "render"):
        assert by["keys-" + job]["probes"] == ["keys-used-" + job] and "keys-recorded-" + job in by["keys-" + job]["before"]
    assert {k: v for k, v in probes["keys-used-reader"]["equals"].items() if k != "pass"} == {f"{p}{w}": True for p in ("billing", "requests") for w in ("Confirmed", "Worked")}


def test_the_keys_come_in_whatever_was_switched_on_before():
    """After Lane 1's plan 3 the saved clips answer otherwise, and with the lasting Fal record (R246) the reader has no list of its own."""
    assert whole()["probes"]["keys-api"]["equals"]["segments"] == "@@CLIPS_ANSWER@@"
    watch = next(s for s in steps() if s["id"] == "keys-reader")["watch"]
    assert "reconciliation" not in json.dumps(watch) and watch["least"] == {"over.recorded": 3}       # balance, rate and the last row
    off = whole()["off_at_start"]
    for s in steps():
        if "env" in s:
            assert set(off[s["part"]]) & set(s["env"]), s["id"]


def test_every_step_names_what_has_to_come_first(tmp_path):
    plan = whole()
    seen = set()
    for s in steps():
        assert set(s.get("needs", [])) <= seen and (s.get("needs") or s["id"] == "keys-writer")
        seen.add(s["id"])
    with pytest.raises(sp.NotWhole):
        sp.seal(plan, values(plan), root=ROOT / "deploy/r55", job=JOB, leave_out=["keys-writer"])
