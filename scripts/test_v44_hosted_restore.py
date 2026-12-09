import hashlib
import json
import unittest
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone

from v44_hosted_restore import (AppPin, Execution, ProjectJob, RestoreHeld, RoutePin,
                                Snapshot, Worker, coordinate_restore, read_plan)


SUB = "12345678-abcd-4123-a000-123456780000"
PROJECT = "12345678-abcd-4123-a000-123456780001"
JOB = "12345678-abcd-4123-a000-123456780002"
PREFIX = f"/subscriptions/{SUB}/resourceGroups/rg-test/providers/Microsoft.App/"
PAID = PREFIX + "jobs/paid-job"
SYNTH = PREFIX + "jobs/synthetic-job"
ROOT = datetime(2026, 12, 8, 21, 0, tzinfo=timezone.utc)


def route(label, gw_image, api_image, projection):
    gateway = AppPin(PREFIX + "containerApps/gateway", "gateway--" + label,
                     "test.azurecr.io/gateway@sha256:" + gw_image * 64)
    api = AppPin(PREFIX + "containerApps/api", "api--" + label,
                 "test.azurecr.io/api@sha256:" + api_image * 64)
    return RoutePin("https://gateway.test.eastus.azurecontainerapps.io", gateway, api, projection * 64)


FORWARD = route("current", "a", "b", "a")
QUIESCED = route("closed", "a", "b", "b")
PRIOR = route("prior-closed", "c", "d", "c")


def plan_dict():
    return {"version": 1, "forward": asdict(FORWARD), "quiesced": asdict(QUIESCED),
            "restored": asdict(PRIOR), "worker_ids": [PAID, SYNTH], "project_id": PROJECT,
            "not_before": "2026-12-08T20:30:00Z", "restore_until": "2026-12-08T21:30:00Z"}


def encoded(doc=None):
    raw = json.dumps(plan_dict() if doc is None else doc).encode()
    return raw, hashlib.sha256(raw).hexdigest()


class FakeOperator:
    def __init__(self):
        self.time = ROOT
        self.current = FORWARD
        self.calls = []
        self.mutations = {}
        self.raise_through = None
        self.workers = (Worker(PAID, True, True, True, (Execution(PAID + "/executions/run-a", "failed"),)),
                        Worker(SYNTH, True, True, True, ()))
        self.jobs = (ProjectJob(JOB, "pending_reconciliation", True),)

    def observe(self, plan, attempt):
        self.calls.append("observe")
        self.time += timedelta(milliseconds=20)
        closed = self.current != FORWARD
        result = Snapshot(plan.sha256, attempt, self.time, self.current, self.current.projection_sha256,
                          True, True, closed, closed, True, self.workers, True, PROJECT, self.jobs, 200,
                          503 if closed else None, "studio_intake_paused" if closed else None)
        return replace(result, **self.mutations.get(self.current, {}))

    def quiesce(self, plan, attempt, expected_version):
        self.calls.append("quiesce")
        assert expected_version == self.current.projection_sha256
        if self.raise_through == "quiesce":
            raise RestoreHeld("hidden sensitive text")
        self.current = QUIESCED

    def restore_closed(self, plan, attempt, expected_version):
        self.calls.append("restore_closed")
        assert expected_version == self.current.projection_sha256
        if self.raise_through == "restore_closed":
            raise RestoreHeld("hidden sensitive text")
        self.current = PRIOR


class HostedRestoreTests(unittest.TestCase):
    def run_restore(self, fake):
        return coordinate_restore(*encoded(), fake, clock=lambda: fake.time)

    def assert_hold(self, fake, stop_calls, *, closed=False):
        report = self.run_restore(fake)
        self.assertEqual(report.status, "hold")
        self.assertEqual(report.closed_verified, closed)
        self.assertFalse(report.reopen_authorized)
        self.assertEqual(fake.calls, stop_calls)
        return report

    def test_one_click_proves_restored_closed_without_reconciliation_writes(self):
        f = FakeOperator()
        result = self.run_restore(f)
        self.assertEqual(result.status, "restored_closed")
        self.assertTrue(result.closed_verified)
        self.assertFalse(result.reopen_authorized)
        self.assertEqual(f.calls, ["observe", "quiesce", "observe", "restore_closed", "observe"])

    def test_exact_already_restored_state_needs_no_writes(self):
        f = FakeOperator()
        f.current = PRIOR
        self.assertEqual(self.run_restore(f).status, "restored_closed")
        self.assertEqual(f.calls, ["observe"])

    def test_already_quiesced_state_skips_quiesce(self):
        f = FakeOperator()
        f.current = QUIESCED
        self.assertEqual(self.run_restore(f).status, "restored_closed")
        self.assertEqual(f.calls, ["observe", "restore_closed", "observe"])

    def test_wrong_approval_makes_no_tool_call(self):
        f = FakeOperator()
        with self.assertRaises(RestoreHeld):
            coordinate_restore(encoded()[0], "0"*64, f, clock=lambda: f.time)
        self.assertEqual(f.calls, [])

    def test_plan_rejects_invalid_route_or_workers(self):
        for key, value in (("origin", "https://user@gateway.test.eastus.azurecontainerapps.io"),
                           ("origin", "https://gateway.test.eastus.azurecontainerapps.io/?secret=x"),
                           ("projection_sha256", "not-a-digest")):
            with self.subTest(key=key, value=value):
                p = plan_dict()
                p["restored"][key] = value
                with self.assertRaises(RestoreHeld):
                    read_plan(*encoded(p))
        p = plan_dict()
        p["worker_ids"] = [PAID, PAID]
        with self.assertRaises(RestoreHeld):
            read_plan(*encoded(p))

    def test_bad_plan_rejects_boolean_version_and_duplicate_keys(self):
        p = plan_dict()
        p["version"] = True
        with self.assertRaises(RestoreHeld):
            read_plan(*encoded(p))
        raw = encoded()[0].replace(b'"version": 1', b'"version": 1, "version": 1')
        with self.assertRaises(RestoreHeld):
            read_plan(raw, hashlib.sha256(raw).hexdigest())

    def test_stale_misbound_drifted_or_exposed_observation_has_no_writes(self):
        for change in ({"observed_at": ROOT - timedelta(seconds=61)},
                       {"observed_at": ROOT + timedelta(seconds=20)},
                       {"attempt_id": PROJECT}, {"project_id": JOB},
                       {"plan_sha256": "0"*64}, {"lease_held": False}, {"api_internal": False},
                       {"route": replace(FORWARD, projection_sha256="f"*64)}, {"version_token": ""}):
            with self.subTest(change=change):
                f = FakeOperator()
                f.mutations[FORWARD] = change
                self.assert_hold(f, ["observe"])

    def test_must_prove_both_intake_fences_exactly_before_restore(self):
        for change in ({"paid_closed": False}, {"synthetic_closed": False}, {"health_status": 503},
                       {"refusal_status": 405}, {"refusal_code": "studio_paused"},
                       {"observed_at": ROOT - timedelta(milliseconds=1)}):
            with self.subTest(change=change):
                f = FakeOperator()
                f.mutations[QUIESCED] = change
                self.assert_hold(f, ["observe", "quiesce", "observe"])

    def test_running_or_startable_worker_holds_closed(self):
        for change in ({"manual": False}, {"starts_fenced": False}, {"inventory_complete": False},
                       {"executions": (Execution(PAID + "/executions/run-b", "running"),)},
                       {"executions": (Execution(SYNTH + "/executions/run-b", "failed"),)}):
            with self.subTest(change=change):
                f = FakeOperator()
                f.workers = (replace(f.workers[0], **change), f.workers[1])
                self.assert_hold(f, ["observe", "quiesce", "observe"], closed=True)

    def test_unaccounted_project_jobs_hold_closed(self):
        for change in ({"writers_complete": False}, {"workers": ()},
                       {"jobs_complete": False}, {"jobs": (ProjectJob(JOB, "queued"),)},
                       {"jobs": (ProjectJob(JOB, "pending_reconciliation"),)}):
            with self.subTest(change=change):
                f = FakeOperator()
                f.mutations[QUIESCED] = change
                self.assert_hold(f, ["observe", "quiesce", "observe"], closed=True)

    def test_restore_readback_missing_or_wrong_never_passes(self):
        for change in ({"synthetic_closed": False}, {"refusal_code": None},
                       {"route": replace(PRIOR, projection_sha256="0"*64)},
                       {"observed_at": ROOT - timedelta(milliseconds=1)}):
            with self.subTest(change=change):
                f = FakeOperator()
                f.mutations[PRIOR] = change
                self.assert_hold(f, ["observe", "quiesce", "observe", "restore_closed", "observe"])

    def test_job_drift_during_restore_is_hold_without_repeat(self):
        f = FakeOperator()
        f.mutations[PRIOR] = {"jobs": (ProjectJob(JOB, "completed"),)}
        self.assert_hold(f, ["observe", "quiesce", "observe", "restore_closed", "observe"], closed=True)

    def test_expired_plan_does_not_observe_or_mutate(self):
        f = FakeOperator()
        f.time = ROOT + timedelta(hours=1)
        self.assert_hold(f, [])

    def test_cutoff_during_quiesce_keeps_intake_closed(self):
        f = FakeOperator()
        f.time = ROOT + timedelta(minutes=30) - timedelta(milliseconds=30)
        self.assert_hold(f, ["observe", "quiesce", "observe"], closed=True)

    def test_ambiguous_mutation_is_redacted_and_never_retried(self):
        for step, calls in (("quiesce", ["observe", "quiesce"]),
                            ("restore_closed", ["observe", "quiesce", "observe", "restore_closed"])):
            with self.subTest(step=step):
                f = FakeOperator()
                f.raise_through = step
                self.assertEqual(self.assert_hold(f, calls).reason,
                                 "operator step uncertain; reconcile without replay")


if __name__ == "__main__":
    unittest.main()
