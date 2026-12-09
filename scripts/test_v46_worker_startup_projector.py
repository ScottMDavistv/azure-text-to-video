"""R165 projector: offline synthetic fixtures. No Azure, Fal, network, submission or retry."""
import ast
import io
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import v46_worker_startup_projector as projector
import v46_worker_startup_report as reporter
from v46_worker_startup_projector import Held

JOB = "31430a25-1e13-4f27-87f4-c16fe409caaa"
OTHER_JOB = "4d39aa19-5df1-4fc8-9415-f1111cf78d9e"
PROJECT = "22222222-2222-4222-8222-222222222222"
OWNER = "33333333-3333-4333-8333-333333333333"
SUB = "0b0b0b0b-1111-4222-8333-444444444444"
JOB_NAME = "job-fixture-fal-render-1"
JOB_RID = f"/subscriptions/{SUB}/resourceGroups/rg-textvideo-dev/providers/Microsoft.App/jobs/{JOB_NAME}"
# Same short names, different scope: must never be accepted.
MIS_RID = f"/subscriptions/{SUB}/resourceGroups/rg-someone-else/providers/Microsoft.App/jobs/{JOB_NAME}"
EXEC = JOB_NAME + "-a1b2c3"
EXEC_RID = JOB_RID + "/executions/" + EXEC
REPLICA = EXEC + "-x9k2p"
LEDGER = "https://sttextvideo.table.core.windows.net/VideoJobs"
IMAGE = "fixture.azurecr.io/v43/fixture/worker@sha256:" + "7" * 64
REQUEST = "d98ea53d-a2a5-42d2-b62a-a7c9a93cbe54"
LEAK = "LEAK-sentinel-value-0042"
RENDER_ARGS = [projector._ENTRY, "--run", "--enable-paid-run", "--job-id", JOB,
               "--project-id", PROJECT, "--owner-id", OWNER]
CHECK_ARGS = [projector._ENTRY, "--check", "--job-id", JOB]


def event(kind, utc, *, job=JOB, execution=EXEC, replica=REPLICA):
    return json.dumps({"event": kind, "execution": execution, "job": job, "replica": replica,
                       "utc": utc}, sort_keys=True, separators=(",", ":"))


def record(line, t="2026-01-01T00:00:50Z", *, stream="stderr", replica=REPLICA, rid=JOB_RID):
    return {"resource_id": rid, "time_generated": t, "stream": stream, "replica": replica, "line": line}


def timeline(**overrides):
    item = {"event": "video.job.timeline.v1", "event_id": OWNER, "service": "render",
            "stage": "worker", "outcome": "ready", "reason": None, "job_id": JOB,
            "request_id": None, "attempt_id": PROJECT, "provider_request_id": None,
            "utc": "2026-01-01T00:00:45.123456+00:00", "elapsed_ms": 5123}
    item.update(overrides)
    return json.dumps(item)


def env(**extra):
    values = {"STUDIO_HOSTED_FAL_JOB_ID": JOB, "STUDIO_HOSTED_FAL_WORKER": "true",
              "ENABLE_STUDIO_VAULT_RENDER": "true", "STUDIO_FAL_VAULT_NAME": LEAK}
    values.update(extra)
    return [{"name": k, "value": v} for k, v in values.items() if v is not None]


def approval(**over):
    manifest = {"schema": projector.MANIFEST_SCHEMA, "job": JOB, "job_resource_id": JOB_RID,
                "execution": EXEC, "ledger_scope": LEDGER, "worker_image": IMAGE}
    manifest.update(over)
    return manifest


def project(data):
    return projector.project(data, manifest=approval())


def bundle(**over):
    data = {
        "schema": projector.INPUT_SCHEMA, "as_of_utc": "2026-01-01T00:02:00Z",
        "approved": {"job": JOB, "job_resource_id": JOB_RID, "execution": EXEC, "ledger_scope": LEDGER},
        "arm_start": {"source": "arm_job_start_response", "received_utc": "2026-01-01T00:00:00Z",
                      "body": {"name": EXEC, "id": EXEC_RID}},
        "arm_execution": {"source": "arm_execution_get", "observed_utc": "2026-01-01T00:01:50Z",
                          "body": {"name": EXEC, "id": EXEC_RID, "properties": {
                              "status": "Running",
                              "template": {"containers": [{"image": IMAGE, "command": ["python"], "args": list(RENDER_ARGS),
                                                           "env": env()}]}}}},
        "arm_replicas": {"source": "arm_replica_list", "observed_utc": "2026-01-01T00:01:50Z",
                         "body": {"value": [{"name": REPLICA, "id": EXEC_RID + "/replicas/" + REPLICA,
                                             "properties": {"containers": [
                                                 {"runningState": "Running", "runningStateDetails": None}]}}]}},
        "worker_log": {"source": "log_analytics_console", "queried_utc": "2026-01-01T00:01:50Z",
                       "records": [
                           record(event("worker.started", "2026-01-01T00:00:40.000000Z"),
                                  "2026-01-01T00:00:41Z"),
                           record(event("worker.ready", "2026-01-01T00:00:45.123456Z"),
                                  "2026-01-01T00:00:46Z"),
                           record(json.dumps({"status": "completed"}), "2026-01-01T00:01:30Z",
                                  stream="stdout"),
                           record("unstructured stderr noise " + LEAK, "2026-01-01T00:00:47Z"),
                           record(json.dumps({"level": "info", "msg": LEAK}), "2026-01-01T00:00:48Z"),
                       ]},
        "ledger": {"source": "durable_ledger_readback", "observed_utc": "2026-01-01T00:01:55Z",
                   "scope": LEDGER,
                   "row": {"job": JOB, "state": "submitted", "request_id": REQUEST,
                           "submitted_utc": "2026-01-01T00:01:00Z",
                           "execution_resource_id": EXEC_RID, "replica": REPLICA}},
    }
    data.update(over)
    return data


def container(data):
    return data["arm_execution"]["body"]["properties"]["template"]["containers"][0]


def check_bundle(*, completed=True):
    data = bundle(ledger=None)
    container(data).update(args=list(CHECK_ARGS), env=env(STUDIO_HOSTED_FAL_WORKER="false",
                                                          ENABLE_STUDIO_VAULT_RENDER="false"))
    data["worker_log"]["records"] = [
        record(event("worker.started", "2026-01-01T00:00:40Z"), "2026-01-01T00:00:41Z")]
    if completed:
        data["worker_log"]["records"].append(
            record(event("worker.check_completed", "2026-01-01T00:00:42Z"), "2026-01-01T00:00:43Z"))
    return data


class Base(unittest.TestCase):
    def held(self, data, code):
        with self.assertRaises(Held) as caught:
            project(data)
        self.assertEqual(caught.exception.code, code)

    def mutate(self, fn, code, base=bundle):
        data = base()
        fn(data)
        self.held(data, code)


class RoundTrip(Base):
    def test_p01_render_worker_to_reporter(self):
        result = project(bundle())
        self.assertEqual((result["mode"], result["gaps"]), ("render", []))
        report = reporter.startup_report(result["report_input"])
        self.assertEqual(report["status"], "application_ready")
        self.assertEqual(report["provider_submission"], "durably_accepted")
        self.assertEqual(report["layers"]["application"]["ready_utc"], "2026-01-01T00:00:45.123456Z")
        self.assertFalse(report["automatic_retry_allowed"])
        self.assertFalse(result["automatic_retry_allowed"])
        self.assertNotIn(LEAK, json.dumps(result))

    def test_p02_check_mode_is_never_readiness(self):
        result = project(check_bundle())
        self.assertEqual(result["mode"], "check")
        self.assertEqual(result["history"]["check_completed_utc"], "2026-01-01T00:00:42.000000Z")
        self.assertIsNone(result["report_input"]["application"]["ready_utc"])
        report = reporter.startup_report(result["report_input"])
        self.assertEqual((report["status"], report["provider_submission"]), ("application_started", "unknown"))

    def test_p03_waiting_reason_mapped_never_echoed(self):
        data = bundle(worker_log=None, ledger=None)
        item = data["arm_replicas"]["body"]["value"][0]["properties"]["containers"][0]
        item.update(runningState="Waiting", runningStateDetails="ImagePullBackOff")
        report = reporter.startup_report(project(data)["report_input"])
        self.assertEqual((report["status"], report["layers"]["replica"]["reason"]),
                         ("replica_waiting", "image_pull_backoff"))
        item["runningStateDetails"] = "Back-off pulling image " + LEAK
        result = project(data)
        self.assertNotIn(LEAK, json.dumps(result))

    def test_p04_ledger_ids_missing_are_withheld_never_filled(self):
        for missing in ({"execution_resource_id": None}, {"replica": None},
                        {"execution_resource_id": None, "replica": None}):
            data = bundle()
            data["ledger"]["row"].update(missing)
            result = project(data)
            self.assertEqual(result["gaps"], ["ledger_row_not_bound_to_execution_replica"])
            self.assertIsNone(result["report_input"]["provider"])
            report = reporter.startup_report(result["report_input"])
            self.assertEqual(report["provider_submission"], "unknown")

    def test_p05_ledger_not_submitted_is_unknown(self):
        data = bundle()
        data["ledger"]["row"]["state"] = "submitting"
        result = project(data)
        self.assertEqual(result["gaps"], ["ledger_not_submitted"])
        self.assertIsNone(result["report_input"]["provider"])

    def test_p06_null_event_identity_uses_trusted_metadata_and_is_reported(self):
        data = bundle()
        for r in data["worker_log"]["records"][:2]:
            payload = json.loads(r["line"])
            r["line"] = event(payload["event"], payload["utc"], replica=None, execution=None)
        result = project(data)
        self.assertEqual(result["gaps"], ["event_execution_identity_null", "event_replica_identity_null"])
        self.assertEqual(reporter.startup_report(result["report_input"])["status"], "application_ready")


class Mode(Base):
    """Finding 1."""

    def test_m01_check_mode_rejects_ready_even_without_check_completed(self):
        def ready(d):
            d["worker_log"]["records"].append(record(event("worker.ready", "2026-01-01T00:00:44Z"),
                                                     "2026-01-01T00:00:45Z"))
        self.mutate(ready, "check_mode_render_evidence", base=lambda: check_bundle(completed=False))
        self.mutate(ready, "check_mode_render_evidence", base=check_bundle)

    def test_m02_check_mode_rejects_a_submitted_ledger_row(self):
        for completed in (True, False):
            data = check_bundle(completed=completed)
            data["ledger"] = deepcopy(bundle()["ledger"])
            data["ledger"]["row"]["submitted_utc"] = "2026-01-01T00:00:50Z"
            self.held(data, "check_mode_render_evidence")

    def test_m03_check_mode_without_completion_is_started_only(self):
        result = project(check_bundle(completed=False))
        self.assertEqual(result["mode"], "check")
        self.assertEqual(reporter.startup_report(result["report_input"])["status"], "application_started")

    def test_m04_render_mode_rejects_check_completed(self):
        self.mutate(lambda d: d["worker_log"]["records"].append(
            record(event("worker.check_completed", "2026-01-01T00:00:46Z"), "2026-01-01T00:00:47Z")),
            "contradictory_evidence")

    def test_m05_unsupported_entry_points_and_arguments(self):
        cases = [
            lambda c: c.update(args=["worker_runtime.py", "--check"]),
            lambda c: c.update(args=["studio_settlement_worker.py", "--run-once", "--job-id", JOB]),
            lambda c: c.update(args=RENDER_ARGS + ["--extra"]),
            lambda c: c.update(args=[projector._ENTRY, "--run", "--job-id", JOB, "--project-id", PROJECT,
                                     "--owner-id", OWNER, "--enable-paid-run"]),
            lambda c: c.update(args=[projector._ENTRY, "--check", "--run", "--job-id", JOB]),
            lambda c: c.update(args=[projector._ENTRY, "--check"]),
            lambda c: c.update(args=[projector._ENTRY, "--check", "--job-id", JOB.upper()]),
            lambda c: c.update(command=["sh", "-c"]),
            lambda c: c.update(command=None),
            lambda c: c.update(args=None),
        ]
        for fn in cases:
            self.mutate(lambda d: fn(container(d)), "unsupported_execution_mode")

    def test_m06_conflicting_configuration(self):
        cases = [
            lambda c: c.update(env=env(STUDIO_HOSTED_FAL_JOB_ID=OTHER_JOB)),
            lambda c: c.update(env=env(STUDIO_HOSTED_FAL_WORKER="false")),
            lambda c: c.update(env=env(ENABLE_STUDIO_VAULT_RENDER=None)),
            lambda c: c.update(env=env() + [{"name": "STUDIO_HOSTED_FAL_JOB_ID", "value": JOB}]),
        ]
        for fn in cases:
            self.mutate(lambda d: fn(container(d)), "conflicting_configuration")

    def test_m07_effective_job_must_be_the_approved_job(self):
        def other(d):
            container(d)["args"][4] = OTHER_JOB
            container(d)["env"] = env(STUDIO_HOSTED_FAL_JOB_ID=OTHER_JOB)
        self.mutate(other, "foreign_evidence")


class Binding(Base):
    """Finding 2: identical short names in another scope never bind."""

    def test_b01_mis_scoped_resources_with_identical_short_names(self):
        mis_exec = MIS_RID + "/executions/" + EXEC
        cases = [
            lambda d: d["arm_start"]["body"].update(id=mis_exec),
            lambda d: d["arm_execution"]["body"].update(id=mis_exec),
            lambda d: d["arm_execution"]["body"].pop("id"),
            lambda d: d["arm_replicas"]["body"]["value"][0].update(id=mis_exec + "/replicas/" + REPLICA),
            lambda d: d["arm_replicas"]["body"]["value"][0].pop("id"),
            lambda d: [r.update(resource_id=MIS_RID) for r in d["worker_log"]["records"]],
            lambda d: d["worker_log"]["records"][1].update(resource_id=None),
            lambda d: d["ledger"].update(scope="https://stother.table.core.windows.net/VideoJobs"),
            lambda d: d["ledger"]["row"].update(execution_resource_id=mis_exec),
            lambda d: d["ledger"]["row"].update(replica=EXEC + "-zz999"),
            lambda d: d["ledger"]["row"].update(job=OTHER_JOB),
        ]
        for fn in cases:
            self.mutate(fn, "foreign_evidence")

    def test_b02_self_declared_labels_are_not_proof(self):
        # Correct source label and short names, wrong full ID.
        data = bundle()
        data["arm_replicas"]["body"]["value"][0]["id"] = "/replicas/" + REPLICA
        self.held(data, "foreign_evidence")

    def test_b03_event_replica_without_trusted_log_metadata_is_not_attribution(self):
        def no_metadata(d):
            d["worker_log"]["records"][0]["replica"] = None
        self.mutate(no_metadata, "missing_replica_attribution")

    def test_b04_event_and_metadata_must_agree(self):
        self.mutate(lambda d: d["worker_log"]["records"][1].update(replica=EXEC + "-other"), "foreign_evidence")
        self.mutate(lambda d: d["worker_log"]["records"][1].update(
            line=event("worker.ready", "2026-01-01T00:00:45Z", replica=EXEC + "-other")), "contradictory_evidence")
        self.mutate(lambda d: d["worker_log"]["records"].append(record(
            event("worker.started", "2026-01-01T00:00:48Z", execution=JOB_NAME + "-zzzzzz"))), "foreign_evidence")
        self.mutate(lambda d: d["worker_log"]["records"].append(record(
            event("worker.started", "2026-01-01T00:00:48Z", job=OTHER_JOB))), "foreign_evidence")

    def test_b06_complete_foreign_bundle_cannot_approve_its_own_scope(self):
        manifest = approval()   # fixed, selected separately
        data = json.loads(json.dumps(bundle()).replace(JOB_RID, MIS_RID))
        with self.assertRaises(Held) as caught:
            projector.project(data, manifest=manifest)
        self.assertEqual(caught.exception.code, "foreign_evidence")
        # A matching (independently selected) scope is valid in this synthetic fixture.
        self.assertEqual(projector.project(data, manifest=approval(job_resource_id=MIS_RID))["status"],
                         "projected")

    def test_b07_manifest_is_required_and_image_digest_is_exact(self):
        with self.assertRaises(Held) as caught:
            projector.project(bundle())
        self.assertEqual(caught.exception.code, "missing_approval_manifest")
        for invalid_image in (None, IMAGE.replace("7" * 64, "8" * 64),
                              IMAGE.replace("fixture.azurecr.io", "somewhere.azurecr.io"),
                              "fixture.azurecr.io/v43/fixture/worker:latest"):
            with self.subTest(image=invalid_image):
                self.mutate(lambda d: container(d).update(image=invalid_image), "worker_image_not_approved")
        for invalid_pin in ("fixture.azurecr.io/v43/fixture/worker:latest", IMAGE[:-1], None):
            with self.assertRaises(Held) as caught:
                projector.project(bundle(), manifest=approval(worker_image=invalid_pin))
            self.assertEqual(caught.exception.code, "invalid_approval_manifest")

    def test_b05_approved_scope_is_validated(self):
        for change in ({"job_resource_id": "jobs/" + JOB_NAME}, {"execution": "other-job-a1b2c3"},
                       {"ledger_scope": "http://sttextvideo.table.core.windows.net/VideoJobs"},
                       {"job": "not-a-uuid"}):
            data = bundle()
            data["approved"].update(change)
            with self.assertRaises(Held):
                project(data)


class Time(Base):
    """Finding 3."""

    def test_t01_fresh_query_does_not_refresh_an_old_ready_event(self):
        data = bundle()
        data["as_of_utc"] = "2026-01-01T00:06:00Z"
        for key in ("arm_execution", "arm_replicas", "ledger"):
            data[key]["observed_utc"] = "2026-01-01T00:05:50Z"
        data["worker_log"]["queried_utc"] = "2026-01-01T00:05:50Z"     # fresh query
        # ready at 00:00:45 is 5 min 15 s old
        self.held(data, "stale_ready_event")
        data["ledger"] = None
        result = project(data)
        self.assertEqual(result["history"]["ready_utc"], "2026-01-01T00:00:45.123456Z")   # display only
        report = reporter.startup_report(result["report_input"])
        self.assertEqual(report["layers"]["application"]["state"], "stale")
        self.assertIn("application", report["stale_layers"])

    def test_t07_late_ingestion_does_not_refresh_worker_readiness_without_ledger(self):
        data = bundle(ledger=None)
        data["as_of_utc"] = "2026-01-01T00:06:00Z"
        for key in ("arm_execution", "arm_replicas"):
            data[key]["observed_utc"] = "2026-01-01T00:05:50Z"
        data["worker_log"]["queried_utc"] = "2026-01-01T00:05:50Z"
        data["worker_log"]["records"][1]["time_generated"] = "2026-01-01T00:05:20Z"
        result = project(data)
        self.assertEqual(result["history"]["ready_utc"], "2026-01-01T00:00:45.123456Z")
        report = reporter.startup_report(result["report_input"])
        self.assertEqual(report["status"], "replica_running")
        self.assertEqual(report["layers"]["application"]["state"], "stale")
        self.assertEqual(report["provider_submission"], "unknown")
        self.assertFalse(report["automatic_retry_allowed"])

    def test_t02_ready_at_the_age_limit_is_accepted(self):
        data = bundle()
        data["as_of_utc"] = "2026-01-01T00:05:45.123456Z"
        for key in ("arm_execution", "arm_replicas", "ledger"):
            data[key]["observed_utc"] = "2026-01-01T00:05:40Z"
        data["worker_log"]["queried_utc"] = "2026-01-01T00:05:40Z"
        self.assertEqual(project(data)["report_input"]["provider"]["request_id"], REQUEST)

    def test_t03_ledger_chronology(self):
        self.mutate(lambda d: d["ledger"]["row"].update(submitted_utc="2026-01-01T00:00:44Z"),
                    "contradictory_evidence")                                  # before ready
        self.mutate(lambda d: d["ledger"]["row"].update(submitted_utc="2026-01-01T00:01:56Z"),
                    "contradictory_evidence")                                  # after observation
        # Chronology is enforced even when the row is withheld for missing IDs.
        def unbound_and_late(d):
            d["ledger"]["row"].update(submitted_utc="2026-01-01T00:01:56Z", execution_resource_id=None)
        self.mutate(unbound_and_late, "contradictory_evidence")

    def test_t04_ledger_without_ready(self):
        self.mutate(lambda d: d["worker_log"]["records"].pop(1), "missing_ready_event")
        self.mutate(lambda d: d.update(worker_log=None), "missing_ready_event")

    def test_t05_stale_captures(self):
        paths = (("arm_execution", "observed_utc"), ("arm_replicas", "observed_utc"),
                 ("worker_log", "queried_utc"), ("ledger", "observed_utc"))
        for path in paths:
            data = bundle(ledger=None) if path[0] != "ledger" else bundle()
            data["as_of_utc"] = "2026-01-01T00:06:00Z"
            for other in paths:
                if data.get(other[0]) is not None:
                    data[other[0]][other[1]] = "2026-01-01T00:05:30Z"
            data[path[0]][path[1]] = "2026-01-01T00:00:59Z"
            if path[0] == "ledger":
                data["ledger"]["row"] = None
            self.held(data, "stale_evidence")

    def test_t06_time_window(self):
        self.mutate(lambda d: d["worker_log"]["records"][0].update(
            line=event("worker.started", "2025-12-31T23:59:59Z")), "evidence_predates_start")
        self.mutate(lambda d: d["arm_replicas"].update(observed_utc="2026-01-01T00:02:01Z"),
                    "evidence_after_report_time")
        self.mutate(lambda d: d["worker_log"]["records"][1].update(time_generated="2026-01-01T00:00:43Z"),
                    "contradictory_evidence")          # event later than its own log time
        self.mutate(lambda d: d["worker_log"]["records"][1].update(time_generated="2026-01-01T00:01:51Z"),
                    "contradictory_evidence")          # logged after the query


class Parsing(Base):
    """Finding 4."""

    def test_mixed_r165_and_r168_stderr_keeps_only_r165_evidence(self):
        data = bundle()
        before = project(data)
        data["worker_log"]["records"][1:1] = [
            record(timeline()),
            record(timeline(stage="provider", outcome="accepted", reason="", event_id=PROJECT,
                            provider_request_id=REQUEST, utc="2026-01-01T00:00:50Z")),
        ]
        self.assertEqual(project(data), before)

    def test_r168_readiness_and_provider_records_cannot_supply_r165_evidence(self):
        data = bundle(ledger=None)
        data["worker_log"]["records"][1:2] = [
            record(timeline()),
            record(timeline(stage="provider", outcome="accepted", provider_request_id=REQUEST)),
        ]
        result = project(data)
        report = reporter.startup_report(result["report_input"])
        self.assertEqual(report["status"], "application_started")
        self.assertEqual(report["provider_submission"], "unknown")
        self.assertFalse(report["automatic_retry_allowed"])

    def test_r168_exception_is_limited_to_well_formed_stderr_records(self):
        for line in (
            timeline()[:-1],
            '{"ev\\u0065nt":"video.job.timeline.v1",' + timeline()[1:],
            timeline(extra=LEAK),
            timeline(outcome="worker.ready"),
            timeline(reason=LEAK),
            timeline(utc="2026-02-30T00:00:50Z"),
            timeline(elapsed_ms=True),
        ):
            with self.subTest(line=line):
                data = bundle()
                data["worker_log"]["records"].append(record(line))
                self.held(data, "malformed_status_record")
        data = bundle()
        data["worker_log"]["records"].append(record(timeline(), stream="stdout"))
        self.held(data, "malformed_status_record")

    def test_s01_malformed_status_records_hold(self):
        lines = [
            '{"event":"worker.ready","job":"' + JOB + '"',                          # truncated
            '{"event":"worker.ready","event":"worker.ready","execution":"' + EXEC + '","job":"' + JOB
            + '","replica":"' + REPLICA + '","utc":"2026-01-01T00:00:45Z"}',         # duplicate key
            json.dumps({"event": "worker.ready", "job": JOB, "execution": EXEC, "replica": REPLICA,
                        "utc": "2026-01-01T00:00:45Z", "detail": LEAK}),             # extra key
            json.dumps({"event": "worker.ready_ish", "job": JOB, "execution": EXEC, "replica": REPLICA,
                        "utc": "2026-01-01T00:00:45Z"}),
            json.dumps({"event": "worker.ready", "job": JOB, "execution": "Bad Name", "replica": REPLICA,
                        "utc": "2026-01-01T00:00:45Z"}),
            json.dumps({"event": "worker.ready", "job": JOB, "execution": EXEC, "replica": REPLICA,
                        "utc": "2026-01-01 00:00:45"}),
            "worker.ready " + LEAK,                                                  # free text
            '["worker.started"]',
        ]
        for line in lines:
            data = bundle()
            data["worker_log"]["records"][1]["line"] = line
            self.held(data, "malformed_status_record")

    def test_s02_unrelated_lines_are_ignored(self):
        data = bundle()
        data["worker_log"]["records"] += [
            record("{not json at all " + LEAK, "2026-01-01T00:00:49Z"),
            record(json.dumps({"status": "held", "phase": "readiness"}), "2026-01-01T00:00:49Z"),
            record("", "2026-01-01T00:00:49Z"),
        ]
        self.assertEqual(project(data)["gaps"], [])

    def test_s03_status_record_on_stdout_never_qualifies(self):
        self.mutate(lambda d: d["worker_log"]["records"][1].update(stream="stdout"), "status_record_on_stdout")
        self.mutate(lambda d: d["worker_log"]["records"][0].update(stream="console"), "unexpected_event_stream")

    def test_s05_decoded_status_fields_obey_stream_and_duplicate_checks(self):
        data = bundle()
        row = data["worker_log"]["records"][1]
        row["line"] = row["line"].replace('"event"', r'"ev\u0065nt"').replace("worker.ready", r"worker.re\u0061dy")
        self.assertEqual(project(data)["history"]["ready_utc"], "2026-01-01T00:00:45.123456Z")
        row["stream"] = "stdout"
        self.held(data, "status_record_on_stdout")
        row["stream"] = "stderr"
        row["line"] = '{' + r'"even\u0074":"worker.re\u0061dy",' + row["line"][1:]
        self.held(data, "malformed_status_record")

    def test_s06_malformed_escaped_status_records_hold(self):
        data = bundle()
        records = data["worker_log"]["records"]
        status = records[1]["line"].replace('"event"', r'"ev\u0065nt"')
        status = status.replace("worker.ready", r"worker.re\u0061dy")
        records.append(record(status[:-1]))  # truncated object with both markers escaped
        self.held(data, "malformed_status_record")
        # A malformed unrelated record with an escaped string still gets ignored.
        records[-1]["line"] = r'{"message":"log\u0020noise"'
        self.assertEqual(project(data)["gaps"], [])

    def test_s04_duplicate_events_and_missing_started(self):
        self.mutate(lambda d: d["worker_log"]["records"].append(deepcopy(d["worker_log"]["records"][1])),
                    "ambiguous_events")
        self.mutate(lambda d: d["worker_log"]["records"].pop(0), "contradictory_evidence")
        self.mutate(lambda d: d["worker_log"]["records"].__setitem__(
            1, record(event("worker.ready", "2026-01-01T00:00:39Z"), "2026-01-01T00:00:46Z")),
            "contradictory_evidence")


class Structure(Base):
    def test_x01_missing(self):
        self.mutate(lambda d: d.update(arm_start=None), "missing_start_evidence")
        self.mutate(lambda d: d.update(arm_execution=None), "missing_execution_evidence")
        self.mutate(lambda d: d["arm_replicas"]["body"].update(value=[]), "missing_replica_evidence")
        self.mutate(lambda d: d.update(arm_replicas=None), "missing_replica_evidence")

    def test_x02_ambiguous(self):
        def two_replicas(d):
            second = deepcopy(d["arm_replicas"]["body"]["value"][0])
            second.update(name=EXEC + "-y7m3q", id=EXEC_RID + "/replicas/" + EXEC + "-y7m3q")
            d["arm_replicas"]["body"]["value"].append(second)

        def two_containers(d):
            c = d["arm_replicas"]["body"]["value"][0]["properties"]["containers"]
            c.append(deepcopy(c[0]))

        for fn in (two_replicas, two_containers,
                   lambda d: d["arm_replicas"]["body"].update(nextLink="https://x")):
            self.mutate(fn, "ambiguous_replica")
        self.mutate(lambda d: d["arm_execution"]["body"]["properties"]["template"]["containers"].append(
            deepcopy(container(d))), "unsupported_execution_mode")

    def test_x03_malformed_and_sources(self):
        for fn in (lambda d: d.update(extra=True),
                   lambda d: d.update(schema="worker-startup-evidence/v1"),
                   lambda d: d["arm_execution"]["body"]["properties"].update(status="Sideways"),
                   lambda d: d["arm_replicas"]["body"]["value"][0]["properties"]["containers"][0].update(
                       runningState="Paused"),
                   lambda d: d["ledger"]["row"].update(request_id="not-a-uuid"),
                   lambda d: d["ledger"]["row"].update(extra=1),
                   lambda d: d["worker_log"]["records"][0].pop("resource_id")):
            data = bundle()
            fn(data)
            with self.assertRaises(Held) as caught:
                project(data)
            self.assertIn(caught.exception.code, ("malformed_evidence", "unrecognized_source"))
        for key in ("arm_start", "arm_execution", "arm_replicas", "worker_log", "ledger"):
            data = bundle()
            data[key]["source"] = "something_else"
            self.held(data, "unrecognized_source")


class Cli(unittest.TestCase):
    def run_cli(self, data, argv=(), *, manifest_data=None, include_manifest=True):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "approved.json"
            path.write_bytes(manifest_data if manifest_data is not None else json.dumps(approval()).encode())
            args = ["--manifest", str(path)] if include_manifest else []
            with patch("sys.stdin", io.TextIOWrapper(io.BytesIO(raw))), patch("sys.stdout", out):
                code = projector.main(args + list(argv))
        return code, out.getvalue()

    def test_c06_mandatory_bounded_manifest_and_redacted_errors(self):
        code, out = self.run_cli(bundle(), include_manifest=False)
        self.assertEqual((code, json.loads(out)["reason"]), (64, "invalid_arguments"))
        for raw in (b" " * (projector._MAX_MANIFEST_BYTES + 1), b'{"job":"a","job":"b"}',
                    b"{not json " + LEAK.encode(), b"null"):
            code, out = self.run_cli(bundle(), manifest_data=raw)
            self.assertEqual((code, json.loads(out)["reason"]), (78, "invalid_approval_manifest"))
            self.assertNotIn(LEAK, out)

    def test_c01_report_mode_round_trip(self):
        code, out = self.run_cli(bundle(), ["--report"])
        result = json.loads(out)
        self.assertEqual((code, result["report"]["status"]), (0, "application_ready"))
        self.assertNotIn(LEAK, out)

    def test_c02_report_mode_enforces_the_same_chronology(self):
        data = bundle()
        data["ledger"]["row"]["submitted_utc"] = "2026-01-01T00:01:56Z"
        for argv in ([], ["--report"]):
            code, out = self.run_cli(data, argv)
            self.assertEqual((code, json.loads(out)["reason"]), (78, "contradictory_evidence"))

    def test_c03_held_output_never_echoes_input(self):
        data = bundle()
        data["worker_log"]["records"][1]["line"] = json.dumps({"event": "worker.ready", "detail": LEAK})
        for payload in (data, b"{not json " + LEAK.encode(), json.dumps({"x": LEAK}).encode()):
            code, out = self.run_cli(payload)
            self.assertEqual(code, 78)
            self.assertNotIn(LEAK, out)
            result = json.loads(out)
            self.assertEqual(set(result), {"schema", "status", "reason", "provider_submission",
                                           "automatic_retry_allowed"})
            self.assertFalse(result["automatic_retry_allowed"])

    def test_c04_duplicate_keys_oversize_and_arguments(self):
        code, out = self.run_cli(b'{"schema": "a", "schema": "b"}')
        self.assertEqual((code, json.loads(out)["reason"]), (78, "malformed_evidence"))
        code, out = self.run_cli(b" " * (projector._MAX_BYTES + 1))
        self.assertEqual((code, json.loads(out)["reason"]), (78, "evidence_too_large"))
        code, out = self.run_cli(bundle(), ["--submit"])
        self.assertEqual(code, 64)
        self.assertNotIn("--submit", out)

    def test_c05_input_not_mutated_and_no_network_surface(self):
        data = bundle()
        before = deepcopy(data)
        project(data)
        self.assertEqual(data, before)
        source = Path(projector.__file__).read_text()
        imported = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                imported |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])
        self.assertEqual(imported, {"json", "re", "sys", "datetime", "uuid", "v46_worker_startup_report"})
        for word in ("os.system", "submit(", "retry("):
            self.assertNotIn(word, source)
        opens = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Name) and n.func.id == "open"]
        self.assertEqual(len(opens), 1)
        self.assertEqual(ast.literal_eval(opens[0].args[1]), "rb")


if __name__ == "__main__":
    unittest.main()
