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

ROOT = Path(__file__).resolve().parents[2]
for extra in (ROOT / "backend/tests/v43_probe_cases", ROOT / "scripts", ROOT / "backend/v43_private_probe"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from case_v43_private_collect import START  # noqa: E402
from case_v43_private_named import Coordinator  # noqa: E402
import v43_private_collect  # noqa: E402
from v43_private_collect import _stamp  # noqa: E402
from v43_restore_gate import RestoreHeld  # noqa: E402
import v43_stage3_history as h  # noqa: E402

BATCH = "abcdef012345"
STALE = h.STALE_REASON


def _j(value):
    return json.dumps(value, sort_keys=True).encode()


def _key(job_id):
    return hashlib.sha256(job_id.casefold().encode("ascii")).hexdigest()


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
        self.receipts, self.executions = {}, {}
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
            self.executions[run.execution] = _j({
                "source": "arm-readonly", "executionId": j.job_id + "/executions/" + run.execution,
                "status": "Succeeded", "startTime": _stamp(seen.started_at), "endTime": _stamp(seen.finished_at),
                "replicas": [run.replica], "image": j.image, "environmentId": j.environment_id,
                "identityResourceIds": [j.identity_resource_id],
                "capturedAtUtc": _stamp(START + timedelta(days=1))})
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
                  executions=dict(self.executions), registry_close_raw=_j(self.registry_close))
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
        ex = json.loads(b.executions[run.execution])
        ex["startTime"] = _stamp(h._utc(ex["startTime"]) + shift)
        ex["endTime"] = _stamp(h._utc(ex["endTime"]) + shift)
        b.executions[run.execution] = _j(ex)
    b.registry_close["observed_at"] = (START + timedelta(seconds=200)).isoformat()
    out = b.verify()
    assert out["verdict"] == h.VERIFIED and float(out["spanSeconds"]) > 120


def test_history_only_saved_shape_holds_and_lists_missing_evidence(base):
    out = base.verify(executions=None, registry_close_raw=None)
    assert out["verdict"] == h.HOLD
    assert len(out["missingEvidence"]) == len(base.c.jobs) + 1
    assert any("closing registry" in m for m in out["missingEvidence"])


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
    ("exec_outside", "outside its historical execution"),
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
    elif mutate in ("exec_failed", "exec_other_image", "exec_outside"):
        run = b.c.runs[0]
        e = json.loads(b.executions[run.execution])
        if mutate == "exec_failed":
            e["status"] = "Failed"
        elif mutate == "exec_other_image":
            e["image"] = e["image"][:-1] + ("0" if e["image"][-1] != "0" else "1")
        else:
            e["endTime"] = e["startTime"]
        b.executions[run.execution] = _j(e)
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
            "capturedAtUtc": _stamp(now - age), "historySha256": hsha,
            "intendedSha256": hashlib.sha256(intended_raw).hexdigest(), "planSha256": history.get("planSha256"),
            "scheduleSha256": history.get("scheduleSha256"), "batch": history.get("batch"), "state": state}
    if snap_edit:
        snap_edit(snap)
    return h.verify_cutover_readiness(history_raw, intended_raw, _j(snap), now=now)


def test_readiness_consistent_snapshot_is_never_new_data_plane_proof(base):
    out = _readiness(base)
    assert out["status"] == "cutover_readiness_snapshot_consistent"
    assert out["dataPlaneProofRenewed"] is False and out["cutoverAuthorized"] is False


def test_readiness_120_second_boundary(base):
    assert _readiness(base, age=timedelta(seconds=120))["snapshotAgeSeconds"] == "120.000000"
    with pytest.raises(RestoreHeld, match="older than 120"):
        _readiness(base, age=timedelta(seconds=120, microseconds=1))
    with pytest.raises(RestoreHeld, match="future"):
        _readiness(base, age=timedelta(microseconds=-1))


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
    held = _j(base.verify(executions=None))
    with pytest.raises(RestoreHeld, match="not verified"):
        _readiness(base, history_raw=held)
    with pytest.raises(RestoreHeld, match="not verified"):
        _readiness(base, history_raw=_j({"schema": h.HISTORY_SCHEMA, "verdict": h.VERIFIED[:-1]}))
    tampered = json.loads(_j(base.verify()))
    tampered["boundState"]["endpoints"] = {}
    with pytest.raises(RestoreHeld, match="altered"):
        _readiness(base, history_raw=_j(tampered))
