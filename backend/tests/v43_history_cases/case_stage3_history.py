"""Offline tests for the Stage 3 historical-proof / cutover-readiness split.

Synthetic data only. A PASS here is a fixture PASS, never live clearance.
"""
from dataclasses import asdict
from datetime import timedelta
import hashlib
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
for extra in (ROOT / "backend/tests/v43_probe_cases", ROOT / "scripts", ROOT / "backend/v43_private_probe"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from case_v43_private_collect import START  # noqa: E402
from case_v43_private_named import Coordinator  # noqa: E402
import v43_private_collect  # noqa: E402
from v43_private_collect import _stamp  # noqa: E402
from v43_restore_gate import RestoreHeld  # noqa: E402
import v43_stage3_history as h  # noqa: E402
import v43_stage3_sources as src  # noqa: E402

READER = (ROOT / "scripts/v43_private_arm_readback.py").read_bytes()

BATCH = "abcdef012345"
STALE = h.STALE_REASON


def _j(value):
    return json.dumps(value, sort_keys=True).encode()


def _key(job_id):
    return hashlib.sha256(job_id.casefold().encode("ascii")).hexdigest()


def arm_execution_get(exec_id, name, job, started, finished):
    """Shape of a real Microsoft.App job execution GET: no environment or identity fields."""
    return {"id": exec_id, "name": name, "type": "Microsoft.App/jobs/executions",
            "properties": {"status": "Succeeded",
                           "startTime": started.isoformat(),  # ARM uses +00:00
                           "endTime": finished.isoformat(),
                           "template": {"containers": [{"name": job.container, "image": job.image,
                                                        "env": [{"name": "V43_PLAN_SHA256", "value": "x"}],
                                                        "resources": {"cpu": 0.5, "memory": "1Gi"}}],
                                        "initContainers": None}}}


def activity(op, at, resource, status="Succeeded"):
    return {"operationName": {"value": op, "localizedValue": op}, "eventTimestamp": at.isoformat(),
            "status": {"value": status}, "resourceId": resource, "caller": "redacted@example.invalid",
            "claims": {"dropped": True}}


class Batch:
    """A synthetic completed batch built by the reviewed named-runner code."""

    def __init__(self):
        c = self.c = Coordinator()
        self.plan_sha, self.schedule_sha = c.sha, c.schedule
        self.schedule = _j([{**asdict(j), "keys": [list(k) for k in j.keys]} for j in c.jobs])
        mode, host = "rbac-abac", "isolatedv43.azurecr.io"
        reg_id = ("/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/window/providers/"
                  "Microsoft.ContainerRegistry/registries/isolatedv43")
        self.registry = {"registry_id": reg_id, "host": host, "mode": mode, "arm_audience": True,
                         "plan_sha256": c.sha, "schedule_sha256": c.schedule,
                         "observed_at": (START + timedelta(milliseconds=50)).isoformat()}
        self.journal = {"registry.start": _j(self.registry)}
        self.receipts, self.arm, self.execution_gets, self.execution_lists = {}, {}, {}, {}
        self.replica_lists, self.job_write_logs = {}, {}
        for run in c.runs:
            j, seen = run.job, c.actual[run.execution]
            sent = seen.started_at - timedelta(milliseconds=400)
            base = {"job_id": j.job_id, "plan_sha256": c.sha, "schedule_sha256": c.schedule,
                    "sent_at": sent.isoformat()}
            self.journal[_key(j.job_id) + ".intent"] = _j(base)
            self.journal[_key(j.job_id) + ".ack"] = _j(base | {
                "execution_id": j.job_id + "/executions/" + run.execution,
                "acknowledged_at": (sent + timedelta(milliseconds=100)).isoformat()})
            record = seen.stdout.split("V43_PRIVATE_RECEIPT ", 1)[1]
            self.receipts["receipt-" + j.job_id.rsplit("/", 1)[-1] + ".json"] = record.encode()
            short = j.job_id.rsplit("/", 1)[-1]
            exec_id = j.job_id + "/executions/" + run.execution
            self.arm[run.execution] = arm_execution_get(exec_id, run.execution, j, seen.started_at, seen.finished_at)
            self.execution_gets[run.execution] = _j(src.sanitize_execution_get(self.arm[run.execution]))
            self.execution_lists[short] = _j(src.sanitize_execution_list(
                {"value": [self.arm[run.execution]]}, job_id=j.job_id))
            self.replica_lists[run.execution] = _j(src.sanitize_replica_list(
                [{"name": run.replica, "properties": {"containers": []}}], execution_id=exec_id))
            self.job_write_logs[short] = _j(src.sanitize_activity_log(
                [activity("Microsoft.App/jobs/write", START - timedelta(minutes=5), j.job_id)],
                resource_id=j.job_id, from_utc=_stamp(START - timedelta(hours=1)),
                to_utc=_stamp(START + timedelta(hours=1))))
        self.staged = {"batch": BATCH, "executions": 0, "stopUtc": "x",
                       "jobs": [{"id": j.job_id, "image": j.image, "tokenBacked": False, "executions": 0}
                                for j in c.jobs]}
        stage = b"assert hashlib.sha256(runner.read_bytes()).hexdigest()=='%s'\n"
        once = b"assert hashlib.sha256(c.read_bytes()).hexdigest()=='" + \
            hashlib.sha256(READER).hexdigest().encode() + b"'\n"
        stage = stage % hashlib.sha256(once).hexdigest().encode()
        wrapper = b"assert sha(stage)=='" + hashlib.sha256(stage).hexdigest().encode() + b"'\n"
        self.code = {"stage3-34-owner-wrapper.py": wrapper, "stage3-34-stage-and-run.py": stage,
                     "stage3-34-run-once.py": once, "v43_private_arm_readback.py": READER}
        self.wrapper_sha = hashlib.sha256(wrapper).hexdigest()
        self.permit = {"planSha256": c.sha, "scheduleSha256": c.schedule, "approvedCapUSD": 1,
                       "jobCount": len(c.jobs), "approval": "fixture",
                       "noNewStartsAfter": (START + timedelta(minutes=5)).isoformat()}
        self.closeout = {"batch": BATCH, "phase": "final", "verifiedChecks": 34, "freshCompleteEvidence": False,
                         "startAcks": len(c.jobs), "startIntents": len(c.jobs), "readerDisabledPasswordless": True,
                         "reason": STALE, "failureDetails": [], "studioSwitched": False}
        self.reader = {"run": BATCH, "privateReadersRestored": True, "liveWrapperExit": 1}
        self.registry_close = dict(self.registry, observed_at=(START + timedelta(seconds=40)).isoformat())

    def kwargs(self, **override):
        kw = dict(plan_raw=self.c.raw, approved_plan_sha256=self.plan_sha, schedule_raw=self.schedule,
                  approved_schedule_sha256=self.schedule_sha, api_principal_id=self.c.api, batch=BATCH,
                  permit_raw=_j(self.permit), journal=dict(self.journal), receipts=dict(self.receipts),
                  closeout_raw=_j(self.closeout), reader_closeout_raw=_j(self.reader),
                  execution_gets=dict(self.execution_gets), execution_lists=dict(self.execution_lists),
                  replica_lists=dict(self.replica_lists), staged_verified_raw=_j(self.staged),
                  runner_code=dict(self.code), wrapper_sha256=self.wrapper_sha,
                  reviewed_reader_source=READER.decode(), job_write_logs=dict(self.job_write_logs),
                  registry_close_raw=_j(self.registry_close))
        kw.update(override)
        return kw

    def verify(self, **override):
        return h.verify_historical_batch(**self.kwargs(**override))


def _receipt(b, index):
    name = sorted(b.receipts)[index]
    return name, json.loads(b.receipts[name])


@pytest.fixture(scope="module")
def base():
    return Batch()


# ---------- historical proof ----------

def test_complete_history_verifies_with_original_timestamps_and_never_authorizes(base):
    out = base.verify()
    assert out["verdict"] == h.VERIFIED and out["missingEvidence"] == []
    assert out["rowCount"] == 34 and out["jobCount"] == len(base.c.jobs)
    assert out["cutoverAuthorized"] is False and out["dataPlaneProofFresh"] is False
    assert out["policy"]["freshnessEvaluated"] is False
    # The span is reported from the untouched saved timestamps, not judged.
    times = sorted(v43_private_collect._at(r["atUtc"]) for raw in base.receipts.values()
                   for r in json.loads(raw)["operations"])
    assert out["firstObservationUtc"] == _stamp(times[0]) and out["lastObservationUtc"] == _stamp(times[-1])
    assert float(out["spanSeconds"]) > 0


def test_history_longer_than_120_seconds_is_reported_not_rejected():
    # Same shape as the saved 146.726878 s run: the outside wave lands >120 s after seed.
    b = Batch()
    shift = timedelta(seconds=110)
    for run in b.c.runs:
        if run.job.phase != "outside":
            continue
        name = "receipt-" + run.job.job_id.rsplit("/", 1)[-1] + ".json"
        doc = json.loads(b.receipts[name])
        for row in doc["operations"]:
            row["atUtc"] = _stamp(v43_private_collect._at(row["atUtc"]) + shift)
        b.receipts[name] = _j(doc)
        k = _key(run.job.job_id)
        for suffix in (".intent", ".ack"):
            e = json.loads(b.journal[k + suffix])
            e["sent_at"] = (h._utc(e["sent_at"]) + shift).isoformat()
            if suffix == ".ack":
                e["acknowledged_at"] = (h._utc(e["acknowledged_at"]) + shift).isoformat()
            b.journal[k + suffix] = _j(e)
        ex = json.loads(b.execution_gets[run.execution])
        ex["startTime"] = _stamp(h._utc(ex["startTime"]) + shift)
        ex["endTime"] = _stamp(h._utc(ex["endTime"]) + shift)
        b.execution_gets[run.execution] = _j(ex)
    b.registry_close["observed_at"] = (START + timedelta(seconds=200)).isoformat()
    out = b.verify()
    assert out["verdict"] == h.VERIFIED and float(out["spanSeconds"]) > 120


NO_SOURCES = dict(execution_gets=None, execution_lists=None, replica_lists=None, staged_verified_raw=None,
                  runner_code=None, job_write_logs=None, registry_close_raw=None)


def test_history_only_saved_shape_holds_and_lists_missing_evidence_by_category(base):
    out = base.verify(**NO_SOURCES)
    assert out["verdict"] == h.HOLD
    cats = out["evidenceCategories"]
    n = len(base.c.jobs)
    assert [len(cats[k]["missing"]) for k in ("executionFacts", "oneStart", "replica")] == [n, n, n]
    assert len(cats["jobDefinition"]["missing"]) == n + 2
    assert cats["registryCloseout"]["missing"] == ["closing registry authorization read (checked live, not retained)"]


@pytest.mark.parametrize("drop,category", [
    ("execution_gets", "executionFacts"), ("execution_lists", "oneStart"), ("replica_lists", "replica"),
    ("job_write_logs", "jobDefinition"), ("staged_verified_raw", "jobDefinition"),
    ("runner_code", "jobDefinition"), ("registry_close_raw", "registryCloseout"),
])
def test_each_missing_source_holds_only_its_own_category(drop, category):
    out = Batch().verify(**{drop: None})
    assert out["verdict"] == h.HOLD
    held = {k for k, v in out["evidenceCategories"].items() if v["missing"]}
    assert held == {category}


def test_observed_azure_execution_shape_without_environment_or_identity_is_accepted(base):
    run = base.c.runs[0]
    raw = base.arm[run.execution]
    assert "environmentId" not in json.dumps(raw) and "identity" not in raw  # what ARM actually returns
    clean = src.sanitize_execution_get(raw)
    assert "env" not in json.dumps(clean) and clean["initContainerCount"] == 0
    seven = dict(raw, properties=dict(raw["properties"], startTime=raw["properties"]["startTime"][:26] + "1+00:00"))
    assert src.sanitize_execution_get(seven)["startTime"].endswith("1+00:00")  # 7-digit ARM fractions parse


def test_execution_fields_cannot_be_filled_from_schedule_or_job_definition(base):
    run = base.c.runs[0]
    forged = dict(json.loads(base.execution_gets[run.execution]),
                  environmentId=run.job.environment_id, identityResourceIds=[run.job.identity_resource_id])
    with pytest.raises(RestoreHeld, match="sanitized ARM execution GET"):
        base.verify(execution_gets={**base.execution_gets, run.execution: _j(forged)})


def test_registry_activity_log_is_supplementary_never_a_substitute(base):
    b = Batch()
    reg = b.registry["registry_id"]
    log = src.sanitize_activity_log(
        [activity("Microsoft.Authorization/roleAssignments/write", START + timedelta(seconds=20), reg + "/providers/x")],
        resource_id=reg, from_utc=_stamp(START), to_utc=_stamp(START + timedelta(minutes=10)))
    out = b.verify(registry_close_raw=None, registry_activity_raw=_j(log))
    assert out["verdict"] == h.HOLD
    rc = out["evidenceCategories"]["registryCloseout"]
    assert rc["supplementary"]["substitutesForClosingRead"] is False and rc["missing"]
    log["events"].append({"operationName": "Microsoft.ContainerRegistry/registries/write", "status": "Succeeded",
                          "eventTimestamp": _stamp(START + timedelta(seconds=30)), "resourceId": reg})
    with pytest.raises(RestoreHeld, match="control-plane change"):
        b.verify(registry_close_raw=None, registry_activity_raw=_j(log))


@pytest.mark.parametrize("mutate,match", [
    ("drop_row", "exact runner"),
    ("dup_receipt", "unexpected or duplicate receipt|receipt inventory"),
    ("missing_receipt", "receipt inventory"),
    ("plan_sub", "plan or API identity"),
    ("schedule_sub", "schedule drifted"),
    ("execution_sub", "exact runner, execution|bound to the exact job"),
    ("before_start", "precedes its start"),
    ("after_cutoff", "follows the plan cutoff|outside"),
    ("missing_ack", "launch journal"),
    ("extra_journal", "launch journal"),
    ("exec_failed", "did not succeed"),
    ("exec_other_image", "template differs"),
    ("exec_two_containers", "template differs"),
    ("exec_outside", "outside its historical execution"),
    ("exec_before_start_request", "timing is outside"),
    ("list_two_executions", "exactly the one approved execution"),
    ("list_paginated", "paginated"),
    ("list_other_job", "for this job"),
    ("replica_two", "exactly one named replica"),
    ("replica_none", "exactly one named replica"),
    ("job_written_in_window", "control-plane change"),
    ("job_log_short", "does not cover"),
    ("job_log_other_resource", "for this resource|another resource"),
    ("staged_other_image", "differs from the pinned job"),
    ("staged_had_execution", "differs from the pinned job|not for this batch"),
    ("wrapper_root", "approved root"),
    ("broken_link", "does not pin"),
    ("reader_modified", "differs from the reviewed reader"),
    ("closeout_other_reason", "other than evidence freshness"),
    ("closeout_switched", "unswitched"),
    ("reader_open", "reader access closeout"),
    ("wrong_batch", "approved test run|closeout"),
    ("permit_other", "permit"),
    ("registry_other_mode", "registry readback"),
    ("denial_reduced", "denial|unexpected fields|provenance"),
    ("identity_reduced", "verified identity"),
])
def test_history_negative_controls_raise(mutate, match):
    b = Batch()
    kw = {}
    name, doc = _receipt(b, 0)
    if mutate == "drop_row":
        doc["operations"].pop()
        b.receipts[name] = _j(doc)
    elif mutate == "dup_receipt":
        b.receipts["receipt-" + name[8:-5] + "x.json"] = b.receipts[name]
    elif mutate == "missing_receipt":
        b.receipts.pop(name)
    elif mutate == "plan_sub":
        kw["approved_plan_sha256"] = "0" * 64
    elif mutate == "schedule_sub":
        kw["approved_schedule_sha256"] = "1" * 64
    elif mutate == "execution_sub":
        run = b.c.runs[0]
        k = _key(run.job.job_id) + ".ack"
        e = json.loads(b.journal[k])
        e["execution_id"] = run.job.job_id + "/executions/" + run.job.job_id.rsplit("/", 1)[-1] + "-other"
        b.journal[k] = _j(e)
    elif mutate == "before_start":
        doc["operations"][0]["atUtc"] = _stamp(START - timedelta(seconds=1))
        b.receipts[name] = _j(doc)
    elif mutate == "after_cutoff":
        doc["operations"][0]["atUtc"] = _stamp(START + timedelta(hours=1))
        b.receipts[name] = _j(doc)
    elif mutate == "missing_ack":
        b.journal.pop(_key(b.c.runs[0].job.job_id) + ".ack")
    elif mutate == "extra_journal":
        b.journal["0" * 64 + ".intent"] = b.journal[_key(b.c.runs[0].job.job_id) + ".intent"]
    elif mutate.startswith("exec_"):
        run = b.c.runs[0]
        e = json.loads(b.execution_gets[run.execution])
        if mutate == "exec_failed":
            e["status"] = "Failed"
        elif mutate == "exec_other_image":
            e["containers"][0]["image"] = e["containers"][0]["image"][:-1] + "0"
            if e["containers"][0]["image"] == run.job.image:
                e["containers"][0]["image"] = e["containers"][0]["image"][:-1] + "1"
        elif mutate == "exec_two_containers":
            e["containers"].append({"name": "sidecar", "image": run.job.image})
        elif mutate == "exec_outside":
            e["endTime"] = e["startTime"]
        else:
            e["startTime"] = _stamp(START - timedelta(seconds=5))
        b.execution_gets[run.execution] = _j(e)
    elif mutate.startswith("list_"):
        run = b.c.runs[0]
        short = run.job.job_id.rsplit("/", 1)[-1]
        e = json.loads(b.execution_lists[short])
        if mutate == "list_two_executions":
            e["executions"].append({"name": run.execution + "x", "status": "Succeeded"})
        elif mutate == "list_paginated":
            e["complete"] = False
        else:
            e["jobId"] = e["jobId"] + "x"
        b.execution_lists[short] = _j(e)
    elif mutate.startswith("replica_"):
        run = b.c.runs[0]
        e = json.loads(b.replica_lists[run.execution])
        e["replicas"] = e["replicas"] * 2 if mutate == "replica_two" else []
        b.replica_lists[run.execution] = _j(e)
    elif mutate.startswith("job_"):
        run = b.c.runs[0]
        short = run.job.job_id.rsplit("/", 1)[-1]
        e = json.loads(b.job_write_logs[short])
        if mutate == "job_written_in_window":
            e["events"].append({"operationName": "Microsoft.App/jobs/write", "status": "Succeeded",
                                "eventTimestamp": _stamp(START + timedelta(seconds=40)), "resourceId": run.job.job_id})
        elif mutate == "job_log_short":
            e["toUtc"] = _stamp(START + timedelta(minutes=2))
        else:
            e["resourceId"] = e["resourceId"] + "x"
        b.job_write_logs[short] = _j(e)
    elif mutate.startswith("staged_"):
        if mutate == "staged_other_image":
            b.staged["jobs"][0]["image"] += "x"
        else:
            b.staged["jobs"][0]["executions"] = 1
    elif mutate == "wrapper_root":
        kw["wrapper_sha256"] = "0" * 64
    elif mutate == "broken_link":
        b.code["stage3-34-run-once.py"] += b"# edited after pinning\n"
    elif mutate == "reader_modified":
        b.code["v43_private_arm_readback.py"] = READER.replace(b'e.get("status") != "Succeeded"', b"False")
        assert b.code["v43_private_arm_readback.py"] != READER
        once = b"assert hashlib.sha256(c.read_bytes()).hexdigest()=='" + \
            hashlib.sha256(b.code["v43_private_arm_readback.py"]).hexdigest().encode() + b"'\n"
        stage = b"assert hashlib.sha256(runner.read_bytes()).hexdigest()=='" + \
            hashlib.sha256(once).hexdigest().encode() + b"'\n"
        wrapper = b"assert sha(stage)=='" + hashlib.sha256(stage).hexdigest().encode() + b"'\n"
        b.code.update({"stage3-34-run-once.py": once, "stage3-34-stage-and-run.py": stage,
                       "stage3-34-owner-wrapper.py": wrapper})
        kw["wrapper_sha256"] = hashlib.sha256(wrapper).hexdigest()
    elif mutate == "closeout_other_reason":
        b.closeout["reason"] = "one diagnostic job did not succeed"
    elif mutate == "closeout_switched":
        b.closeout["studioSwitched"] = True
    elif mutate == "reader_open":
        b.reader["privateReadersRestored"] = False
    elif mutate == "wrong_batch":
        kw["batch"] = "0" * 12
    elif mutate == "permit_other":
        b.permit["scheduleSha256"] = "2" * 64
    elif mutate == "registry_other_mode":
        r = json.loads(b.journal["registry.start"])
        r["mode"] = "rbac"
        b.journal["registry.start"] = _j(r)
    elif mutate in ("denial_reduced", "identity_reduced"):
        for fname, raw in b.receipts.items():
            d = json.loads(raw)
            row = next((r for r in d["operations"] if r["path"] != "inside"), None)
            if row is None:
                continue
            if mutate == "denial_reduced":
                row.pop("denialReasonCode")
            else:
                row["bearerPrincipalVerified"] = False
            b.receipts[fname] = _j(d)
            break
    with pytest.raises(RestoreHeld, match=match):
        b.verify(**kw)


def test_original_live_freshness_rule_is_unchanged():
    assert v43_private_collect._MAX_EVIDENCE_AGE == timedelta(minutes=2)
    c = Coordinator()
    with pytest.raises(RestoreHeld, match="stale"):
        c.verify(clock=lambda: START + timedelta(minutes=3))


# ---------- current readiness ----------

def _readiness(b, *, age=timedelta(seconds=30), reuse=timedelta(hours=2), state_edit=None, snap_edit=None,
               intended_edit=None, history_raw=None):
    history_raw = history_raw or _j(b.verify())
    history = json.loads(history_raw)
    hsha = hashlib.sha256(history_raw).hexdigest()
    now = START + timedelta(days=1)
    owner = {"permissions": {"roleAssignments": ["fixture-assignment-1"]},
             "network": {"storagePublicNetworkAccess": "Disabled"},
             "route": {"studioOrigin": "http://localhost:5173", "apiOrigin": "http://127.0.0.1:8000"}}
    intended = {"schema": h.INTENDED_SCHEMA, "historySha256": hsha,
                "historyReuseUntilUtc": _stamp(now + reuse), **owner}
    if intended_edit:
        intended_edit(intended)
    intended_raw = _j(intended)
    state = {**json.loads(json.dumps(history.get("boundState", {}))), **owner}
    if state_edit:
        state_edit(state)
    snap = {"schema": h.SNAPSHOT_SCHEMA, "source": "arm-readonly", "dataPlaneObserved": False,
            "sectionObservedAtUtc": {section: _stamp(now - age) for section in h._SECTIONS},
            "capturedAtUtc": _stamp(now - age), "historySha256": hsha,
            "intendedSha256": hashlib.sha256(intended_raw).hexdigest(), "planSha256": history.get("planSha256"),
            "scheduleSha256": history.get("scheduleSha256"), "batch": history.get("batch"), "state": state}
    if snap_edit:
        snap_edit(snap)
    return h.verify_cutover_readiness(history_raw, intended_raw, _j(snap), now=now)


def test_readiness_consistent_snapshot_is_never_new_data_plane_proof(base):
    out = _readiness(base)
    assert out["status"] == "cutover_readiness_snapshot_consistent"
    assert out["freshnessAppliesTo"] == "oldest-current-control-plane-read"
    assert out["dataPlaneProofRenewed"] is False and out["cutoverAuthorized"] is False


def test_readiness_120_second_boundary(base):
    assert _readiness(base, age=timedelta(seconds=120))["snapshotAgeSeconds"] == "120.000000"
    with pytest.raises(RestoreHeld, match="older than 120"):
        _readiness(base, age=timedelta(seconds=120, microseconds=1))
    with pytest.raises(RestoreHeld, match="future"):
        _readiness(base, age=timedelta(microseconds=-1))


@pytest.mark.parametrize("edit,match", [
    (lambda s: s["sectionObservedAtUtc"].update(route=_stamp(START + timedelta(hours=23))),
     "older than 120"),
    (lambda s: s["sectionObservedAtUtc"].update(route=_stamp(START + timedelta(days=1))),
     "after snapshot completion"),
    (lambda s: s["sectionObservedAtUtc"].update(route=_stamp(START)), "not newer than the historical batch"),
    (lambda s: s["sectionObservedAtUtc"].pop("route"), "missing a section observation timestamp"),
    (lambda s: s.pop("sectionObservedAtUtc"), "unexpected or missing"),
    (lambda s: s.update(schema="v43.stage3.readiness-snapshot/1"), "read-only control-plane"),
])
def test_readiness_does_not_renew_timings_at_file_write(base, edit, match):
    with pytest.raises(RestoreHeld, match=match):
        _readiness(base, snap_edit=edit)


@pytest.mark.parametrize("section", ["workloads", "endpoints", "fixtures", "registry",
                                     "permissions", "network", "route"])
def test_readiness_drift_in_any_security_section_holds(base, section):
    def edit(state):
        state[section] = {"drifted": True}
    with pytest.raises(RestoreHeld, match="drift could not be ruled out in: " + section):
        _readiness(base, state_edit=edit)


def test_readiness_single_field_drift_holds(base):
    def edit(state):
        host = next(iter(state["endpoints"]))
        state["endpoints"][host] = "10.99.99.99"
    with pytest.raises(RestoreHeld, match="endpoints"):
        _readiness(base, state_edit=edit)


@pytest.mark.parametrize("edit,match", [
    (lambda s: s.update(dataPlaneObserved=True), "read-only control-plane"),
    (lambda s: s.update(source="operator"), "read-only control-plane"),
    (lambda s: s.update(operations=[]), "unexpected or missing"),
    (lambda s: s.update(historySha256="0" * 64), "different proof"),
    (lambda s: s.update(planSha256="0" * 64), "different proof"),
    (lambda s: s.update(batch="000000000000"), "different proof"),
    (lambda s: s["state"].pop("network"), "missing a security-relevant section"),
])
def test_readiness_snapshot_binding_controls(base, edit, match):
    with pytest.raises(RestoreHeld, match=match):
        _readiness(base, snap_edit=edit)


def test_readiness_owner_state_and_reuse_controls(base):
    with pytest.raises(RestoreHeld, match="owner intended state is missing: permissions"):
        _readiness(base, intended_edit=lambda i: i.pop("permissions"))
    with pytest.raises(RestoreHeld, match="reuse period has ended"):
        _readiness(base, reuse=timedelta(0))


def test_readiness_refuses_history_only_hold_and_readback_only_inputs(base):
    held = _j(base.verify(**NO_SOURCES))
    with pytest.raises(RestoreHeld, match="not verified"):
        _readiness(base, history_raw=held)
    with pytest.raises(RestoreHeld, match="not verified"):
        _readiness(base, history_raw=_j({"schema": h.HISTORY_SCHEMA, "verdict": h.VERIFIED[:-1]}))
    tampered = json.loads(_j(base.verify()))
    tampered["boundState"]["endpoints"] = {}
    with pytest.raises(RestoreHeld, match="altered"):
        _readiness(base, history_raw=_j(tampered))


# ---------- supported invocation ----------

def _run(args, cwd, *, pythonpath="backend/v43_private_probe:scripts", **kwargs):
    import os
    import subprocess
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR") if key in os.environ}
    env["PYTHONPATH"] = pythonpath
    return subprocess.run([sys.executable, "-B", *args], cwd=cwd, env=env, capture_output=True, text=True,
                          timeout=60, **kwargs)


def _run_wrapper(args, cwd, *, pythonpath="", **kwargs):
    return _run(["-I", "-S", str(ROOT / "scripts/v43_stage3_verify.py"), *args],
                cwd, pythonpath=pythonpath, **kwargs)


def test_wrapper_ignores_shadowed_module_and_works_outside_repository(tmp_path):
    # A copy of either historical module in cwd or PYTHONPATH must not win.
    (tmp_path / "v43_private_paths.py").write_text("raise AssertionError('wrong local reducer')\n")
    (tmp_path / "v43_stage3_history.py").write_text("raise AssertionError('wrong local verifier')\n")
    r = _run_wrapper(["verify", "--help"], tmp_path, pythonpath=str(tmp_path))
    assert r.returncode == 0, r.stderr
    assert "--schedule-sha256" in r.stdout


def test_running_by_path_is_refused_with_the_supported_command():
    r = _run(["scripts/v43_stage3_history.py", "--help"], ROOT)
    assert r.returncode != 0
    assert h.SUPPORTED_COMMAND in r.stderr


def test_sanitize_subcommand_drops_raw_fields(tmp_path):
    run = Batch().c.runs[0]
    raw = arm_execution_get("/x/executions/" + run.execution, run.execution, run.job, START, START)
    r = _run_wrapper(["sanitize", "execution-get"], tmp_path, input=json.dumps(raw))
    assert r.returncode == 0, r.stderr
    assert "V43_PLAN_SHA256" not in r.stdout and json.loads(r.stdout)["source"] == "arm-execution-get"
