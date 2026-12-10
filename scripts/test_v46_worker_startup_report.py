"""R165 offline fixtures. No Azure, Fal, network, submission or retry."""
import io
import json
import unittest
from copy import deepcopy
from unittest.mock import patch

import v46_worker_startup_report as reporter
from v46_worker_startup_report import Held, main, startup_report


_EXEC = "job-fixture-fal-render-1-a1b2c3"
_JOB = "31430a25-1e13-4f27-87f4-c16fe409caaa"
_OTHER_JOB = "4d39aa19-5df1-4fc8-9415-f1111cf78d9e"
_REQUEST = "d98ea53d-a2a5-42d2-b62a-a7c9a93cbe54"
_REPLICA = _EXEC + "-x9k2p"


def full():
    """Fresh, exact evidence through durable provider acceptance."""
    return {
        "execution": _EXEC, "job": _JOB, "as_of_utc": "2026-01-01T00:02:00Z",
        "azure_start": {"source": "arm_job_start_response", "execution": _EXEC, "job": _JOB,
                        "accepted_utc": "2026-01-01T00:00:00Z"},
        "execution_status": {"source": "arm_execution_get", "execution": _EXEC, "status": "Running",
                             "observed_utc": "2026-01-01T00:01:50Z"},
        "replicas": {"source": "arm_replica_list", "execution": _EXEC, "complete": True,
                     "observed_utc": "2026-01-01T00:01:50Z",
                     "items": [{"name": _REPLICA, "container_state": "Running", "reason": None}]},
        "application": {"source": "worker_redacted_log", "execution": _EXEC, "job": _JOB,
                        "replica": _REPLICA, "started_utc": "2026-01-01T00:00:40Z",
                        "ready_utc": "2026-01-01T00:00:45Z", "observed_utc": "2026-01-01T00:01:50Z"},
        "provider": {"source": "durable_ledger_readback", "execution": _EXEC, "job": _JOB,
                     "replica": _REPLICA, "request_id": _REQUEST,
                     "accepted_utc": "2026-01-01T00:01:00Z", "observed_utc": "2026-01-01T00:01:55Z"},
    }


def upto(layer):
    data = full()
    order = ["azure_start", "execution_status", "replicas", "application", "provider"]
    for name in order[order.index(layer) + 1:]:
        data[name] = None
    return data


class LayeredStatus(unittest.TestCase):
    def test_r165_01_full_exact_sequence(self):
        report = startup_report(full())
        self.assertEqual(report["status"], "application_ready")
        self.assertEqual(report["provider_submission"], "durably_accepted")
        self.assertEqual(report["layers"]["provider"]["request_id"], _REQUEST)
        self.assertFalse(report["automatic_retry_allowed"])
        self.assertEqual(report["stale_layers"], [])

    def test_r165_02_azure_accepted_only(self):
        report = startup_report(upto("azure_start"))
        self.assertEqual(report["status"], "azure_accepted")
        self.assertEqual(report["provider_submission"], "unknown")
        for layer in ("execution", "replica", "application", "provider"):
            self.assertEqual(report["layers"][layer]["state"], "not_observed")

    def test_r165_03_azure_running_while_replica_waiting(self):
        data = upto("replicas")
        data["replicas"]["items"][0].update(container_state="Waiting", reason="ImagePullBackOff")
        report = startup_report(data)
        self.assertEqual(report["layers"]["execution"]["state"], "Running")
        self.assertEqual(report["layers"]["replica"]["state"], "waiting")
        self.assertEqual(report["layers"]["replica"]["reason"], "image_pull_backoff")
        self.assertEqual(report["status"], "replica_waiting")
        self.assertNotIn("running", report["status"])

    def test_r165_04_azure_running_without_replica_evidence_is_not_running(self):
        report = startup_report(upto("execution_status"))
        self.assertEqual(report["layers"]["execution"]["state"], "Running")
        self.assertEqual(report["status"], "azure_accepted")

    def test_r165_05_waiting_reason_is_mapped_never_echoed(self):
        data = upto("replicas")
        data["replicas"]["items"][0].update(container_state="Waiting", reason="token=sk-unsafe-fake")
        report = startup_report(data)
        self.assertEqual(report["layers"]["replica"]["reason"], "unknown")
        self.assertNotIn("unsafe", json.dumps(report))

    def test_r165_06_replica_running_app_not_started(self):
        report = startup_report(upto("replicas"))
        self.assertEqual(report["status"], "replica_running")

    def test_r165_07_started_not_ready(self):
        data = upto("application")
        data["application"]["ready_utc"] = None
        report = startup_report(data)
        self.assertEqual(report["status"], "application_started")
        self.assertEqual(report["provider_submission"], "unknown")

    def test_r165_08_ready_without_provider_is_unknown_not_retryable(self):
        report = startup_report(upto("application"))
        self.assertEqual(report["status"], "application_ready")
        self.assertEqual(report["provider_submission"], "unknown")
        self.assertFalse(report["automatic_retry_allowed"])

    def test_r165_09_crash_loop_after_start_reports_current_waiting(self):
        data = upto("application")
        data["replicas"]["items"][0].update(container_state="Waiting", reason="CrashLoopBackOff")
        report = startup_report(data)
        self.assertEqual(report["status"], "replica_waiting")
        self.assertEqual(report["layers"]["replica"]["reason"], "startup_retry_backoff")
        self.assertEqual(report["layers"]["application"]["state"], "ready")

    def test_r165_10_terminated_replica_is_not_live(self):
        data = full()
        data["replicas"]["items"][0].update(container_state="Terminated")
        report = startup_report(data)
        self.assertEqual(report["status"], "replica_terminated")
        self.assertEqual(report["provider_submission"], "durably_accepted")


class StaleEvidence(unittest.TestCase):
    def test_r165_11_stale_replica_stops_progress(self):
        data = upto("replicas")
        data["as_of_utc"] = "2026-01-01T00:20:00Z"
        data["execution_status"]["observed_utc"] = "2026-01-01T00:19:00Z"
        report = startup_report(data)
        self.assertEqual(report["layers"]["replica"]["state"], "stale")
        self.assertEqual(report["status"], "azure_accepted")
        self.assertEqual(report["stale_layers"], ["replica"])

    def test_r165_12_stale_provider_readback_is_unknown(self):
        data = full()
        data["as_of_utc"] = "2026-01-01T00:08:00Z"
        for name in ("execution_status", "replicas", "application"):
            data[name]["observed_utc"] = "2026-01-01T00:07:30Z"
        report = startup_report(data)
        self.assertEqual(report["layers"]["provider"]["state"], "stale")
        self.assertEqual(report["provider_submission"], "unknown")
        self.assertNotIn(_REQUEST, json.dumps(report))
        self.assertFalse(report["automatic_retry_allowed"])

    def test_r165_13_stale_application_does_not_claim_ready(self):
        data = upto("application")
        data["as_of_utc"] = "2026-01-01T00:08:00Z"
        for name in ("execution_status", "replicas"):
            data[name]["observed_utc"] = "2026-01-01T00:07:30Z"
        report = startup_report(data)
        self.assertEqual(report["layers"]["application"]["state"], "stale")
        self.assertEqual(report["status"], "replica_running")

    def test_r165_fresh_capture_does_not_refresh_started_or_ready(self):
        for has_ready, event_time, active_state in (
            (False, "2026-01-01T00:00:40Z", "application_started"),
            (True, "2026-01-01T00:00:45Z", "application_ready"),
        ):
            with self.subTest(ready=has_ready):
                data = upto("application")
                data["application"]["started_utc"] = "2026-01-01T00:00:40Z"
                data["application"]["ready_utc"] = event_time if has_ready else None
                boundary = event_time.replace("00:00:", "00:05:")
                for layer in ("execution_status", "replicas", "application"):
                    data[layer]["observed_utc"] = boundary
                data["as_of_utc"] = boundary
                self.assertEqual(startup_report(data)["status"], active_state)
                data["as_of_utc"] = boundary.replace("Z", ".000001Z")
                report = startup_report(data)
                self.assertEqual(report["status"], "replica_running")
                self.assertEqual(report["layers"]["application"]["state"], "stale")
                self.assertEqual(report["stale_layers"], ["application"])
                self.assertEqual(report["provider_submission"], "unknown")
                self.assertFalse(report["automatic_retry_allowed"])

    def test_r165_stale_application_cannot_bypass_provider_prerequisites(self):
        for ready, code in (
            (None, "missing_prerequisite_evidence"),
            ("2026-01-01T00:01:01Z", "contradictory_evidence"),
            ("2026-01-01T00:00:45Z", "stale_ready_event"),
        ):
            with self.subTest(ready=ready):
                data = full()
                data["as_of_utc"] = "2026-01-01T00:08:00Z"
                data["application"]["ready_utc"] = ready
                data["provider"]["observed_utc"] = "2026-01-01T00:07:30Z"
                with self.assertRaises(Held) as caught:
                    startup_report(data)
                self.assertEqual(caught.exception.code, code)

    def test_r165_ready_event_age_not_application_readback_age_controls_acceptance(self):
        data = full()
        for layer in ("execution_status", "replicas", "application", "provider"):
            data[layer]["observed_utc"] = "2026-01-01T00:05:40Z"
        data["as_of_utc"] = "2026-01-01T00:05:45Z"
        report = startup_report(data)
        self.assertEqual(report["provider_submission"], "durably_accepted")
        self.assertFalse(report["automatic_retry_allowed"])
        data["as_of_utc"] = "2026-01-01T00:05:45.000001Z"
        with self.assertRaises(Held) as caught:
            startup_report(data)
        self.assertEqual(caught.exception.code, "stale_ready_event")

    def test_r165_14_stale_execution_status_is_informational(self):
        data = upto("execution_status")
        data["as_of_utc"] = "2026-01-01T00:30:00Z"
        report = startup_report(data)
        self.assertEqual(report["layers"]["execution"]["state"], "stale")
        self.assertEqual(report["status"], "azure_accepted")

    def test_r165_15_boundary_age_is_fresh_one_second_more_is_stale(self):
        data = upto("replicas")
        data["as_of_utc"] = "2026-01-01T00:06:50Z"
        data["execution_status"]["observed_utc"] = "2026-01-01T00:06:50Z"
        self.assertEqual(startup_report(data)["layers"]["replica"]["state"], "running")
        data["as_of_utc"] = "2026-01-01T00:06:51Z"
        self.assertEqual(startup_report(data)["layers"]["replica"]["state"], "stale")


class HeldEvidence(unittest.TestCase):
    def assert_held(self, data, code):
        with self.assertRaises(Held) as caught:
            startup_report(data)
        self.assertEqual(caught.exception.code, code)

    def test_r165_16_missing_start_with_later_evidence_holds(self):
        data = full()
        data["azure_start"] = None
        self.assert_held(data, "missing_start_evidence")

    def test_r165_17_nothing_observed_is_not_started(self):
        data = upto("azure_start")
        data["azure_start"] = None
        self.assertEqual(startup_report(data)["status"], "not_started")

    def test_r165_18_application_without_replica_holds(self):
        data = full()
        data["replicas"] = None
        self.assert_held(data, "missing_replica_evidence")

    def test_r165_19_provider_without_ready_holds(self):
        data = full()
        data["application"]["ready_utc"] = None
        self.assert_held(data, "missing_prerequisite_evidence")

    def test_r165_20_foreign_scope_holds(self):
        cases = [
            ("azure_start", {"job": _OTHER_JOB}), ("azure_start", {"execution": "other-exec"}),
            ("execution_status", {"execution": "other-exec"}),
            ("replicas", {"execution": "other-exec"}),
            ("application", {"job": _OTHER_JOB}), ("application", {"replica": _EXEC + "-other"}),
            ("provider", {"job": _OTHER_JOB}), ("provider", {"execution": "other-exec"}),
            ("provider", {"replica": _EXEC + "-other"}),
        ]
        for layer, change in cases:
            with self.subTest(layer=layer, change=change):
                data = full()
                data[layer].update(change)
                self.assert_held(data, "foreign_evidence")

    def test_r165_21_replica_from_another_execution_holds(self):
        for name in ("job-fixture-fal-render-2-zzz-x9k2p", _EXEC + "-", "other-" + _EXEC):
            with self.subTest(name=name):
                data = upto("replicas")
                data["replicas"]["items"][0]["name"] = name
                self.assert_held(data, "foreign_evidence")

    def test_r165_22_ambiguous_replicas_hold(self):
        second = {"name": _EXEC + "-y7m3q", "container_state": "Running", "reason": None}
        data = upto("replicas")
        data["replicas"]["items"].append(second)
        self.assert_held(data, "ambiguous_replica")
        data = upto("replicas")
        data["replicas"]["complete"] = False
        self.assert_held(data, "ambiguous_replica")

    def test_r165_23_evidence_before_start_or_after_report_holds(self):
        data = upto("replicas")
        data["replicas"]["observed_utc"] = "2025-12-31T23:59:59Z"
        self.assert_held(data, "evidence_predates_start")
        data = upto("replicas")
        data["replicas"]["observed_utc"] = "2026-01-01T00:02:01Z"
        self.assert_held(data, "evidence_after_report_time")

    def test_r165_24_contradictory_times_hold(self):
        for layer, change in (
            ("application", {"ready_utc": "2026-01-01T00:00:30Z"}),
            ("application", {"started_utc": None}),
            ("application", {"ready_utc": "2026-01-01T00:01:59Z"}),
            ("provider", {"accepted_utc": "2026-01-01T00:00:44Z"}),
            ("provider", {"accepted_utc": "2026-01-01T00:01:56Z"}),
        ):
            with self.subTest(layer=layer, change=change):
                data = full()
                data[layer].update(change)
                self.assert_held(data, "contradictory_evidence")

    def test_r165_25_unbound_provider_evidence_holds(self):
        for change, code in (({"source": "bound_provider_request_readback"}, "unrecognized_source"),
                             ({"source": "azure_running"}, "unrecognized_source"),
                             ({"request_id": "invalid"}, "malformed_evidence"),
                             ({"request_id": "00000000-0000-0000-0000-000000000000"}, "malformed_evidence")):
            with self.subTest(change=change):
                data = full()
                data["provider"].update(change)
                self.assert_held(data, code)
        data = full()
        del data["provider"]["replica"]
        self.assert_held(data, "malformed_evidence")

    def test_r165_26_unknown_states_and_shapes_hold(self):
        for layer, key, value in (("execution_status", "status", "Starting"),
                                  ("replicas", "items", "not-a-list")):
            with self.subTest(layer=layer):
                data = full()
                data[layer][key] = value
                with self.assertRaises(Held):
                    startup_report(data)
        data = full()
        data["replicas"]["items"][0]["container_state"] = "Pending"
        self.assert_held(data, "malformed_evidence")
        data = full()
        data["extra"] = 1
        self.assert_held(data, "malformed_evidence")


class Cli(unittest.TestCase):
    def run_cli(self, blob):
        stdin = type("Stdin", (), {"buffer": io.BytesIO(blob)})()
        with patch("sys.stdin", stdin), patch("sys.stdout", io.StringIO()) as out:
            code = main()
        return code, out.getvalue()

    def test_r165_27_cli_success_and_held_output_never_echo_input(self):
        code, text = self.run_cli(json.dumps(full()).encode())
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text)["status"], "application_ready")
        for blob in (
            b'{"execution":"sensitive", "execution":"different"}',
            b'{"unexpected":"secret"}',
            b'{' + b'x' * 24_576,
            json.dumps(dict(full(), job="secret-not-a-uuid")).encode(),
        ):
            with self.subTest(length=len(blob)):
                code, text = self.run_cli(blob)
                self.assertEqual(code, 78)
                result = json.loads(text)
                self.assertEqual(result["status"], "held")
                self.assertEqual(result["provider_submission"], "unknown")
                self.assertFalse(result["automatic_retry_allowed"])
                self.assertNotIn("sensitive", text)
                self.assertNotIn("secret", text)

    def test_r165_28_reporter_has_no_network_or_submit_surface(self):
        source = open(reporter.__file__, encoding="utf-8").read()
        for forbidden in ("import requests", "urllib", "http.client", "socket", "subprocess",
                          "fal_client", "azure.", "submit(", "retry("):
            self.assertNotIn(forbidden, source)

    def test_r165_29_input_is_not_mutated(self):
        data = full()
        before = deepcopy(data)
        startup_report(data)
        self.assertEqual(data, before)


if __name__ == "__main__":
    unittest.main()
