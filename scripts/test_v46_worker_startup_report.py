import io
import json
import unittest
from copy import deepcopy
from unittest.mock import patch

from v46_worker_startup_report import main, startup_report


_EXEC = "job-fixture-fal-render-1"
_JOB = "31430a25-1e13-4f27-87f4-c16fe409caaa"
_REQUEST = "d98ea53d-a2a5-42d2-b62a-a7c9a93cbe54"
_REPLICA = "job-fixture-fal-render-1-replica-a"


def evidence():
    phases = ["azure_accepted", "container_waiting", "worker_started", "worker_ready", "provider_accepted"]
    events = [{"phase": phase, "execution": _EXEC, "job": _JOB,
               "at_utc": f"2026-01-01T00:00:0{i}Z"} for i, phase in enumerate(phases)]
    for event in events[1:]:
        event["replica"] = _REPLICA
    events[1]["azure_reason"] = "ImagePullBackOff"
    events[-1].update(request_id=_REQUEST, evidence_kind="bound_provider_request_readback")
    return {"execution": _EXEC, "job": _JOB, "events": events}


class StartupReportTests(unittest.TestCase):
    def test_exact_sequence(self):
        report = startup_report(evidence())
        self.assertEqual(report["status"], "provider_accepted")
        self.assertEqual(report["milestones"][1]["reason"], "image_pull_backoff")
        self.assertEqual(report["milestones"][-1]["request_id"], _REQUEST)

    def test_waiting_never_implies_provider_acceptance_or_echoes_reason(self):
        payload = evidence()
        payload["events"] = payload["events"][:2]
        payload["events"][1]["azure_reason"] = "unsafe fake evidence"
        report = startup_report(payload)
        self.assertEqual(report["status"], "container_waiting")
        self.assertEqual(report["milestones"][-1]["reason"], "unknown")
        self.assertNotIn("unsafe", json.dumps(report))
        self.assertNotIn("request_id", json.dumps(report))

    def test_missing_or_unbound_provider_evidence_holds(self):
        for event_mutation in (
            {"evidence_kind": "azure_running"}, {"execution": "different-execution"},
            {"job": "4d39aa19-5df1-4fc8-9415-f1111cf78d9e"},
            {"replica": "different-replica"}, {"request_id": "invalid"},
        ):
            with self.subTest(event_mutation=event_mutation):
                payload = evidence()
                payload["events"][-1].update(event_mutation)
                with self.assertRaises(ValueError):
                    startup_report(payload)
        payload = evidence()
        del payload["events"][-2]
        with self.assertRaises(ValueError):
            startup_report(payload)

    def test_nonmonotonic_or_duplicate_milestone_holds(self):
        for mode in ("backwards-time", "repeat"):
            payload = deepcopy(evidence())
            if mode == "backwards-time":
                payload["events"][2]["at_utc"] = "2025-12-31T23:59:59Z"
            else:
                payload["events"][2] = deepcopy(payload["events"][1])
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                startup_report(payload)

    def test_cli_rejects_duplicate_keys_and_does_not_echo_contents(self):
        for blob in (
            b'{"execution":"sensitive", "execution":"different"}',
            b'{"unexpected":"secret"}',
            b'{' + b'x' * 24_576,
        ):
            with self.subTest(length=len(blob)), patch("sys.stdin", type("Stdin", (), {
                    "buffer": io.BytesIO(blob)})()), patch("sys.stdout", io.StringIO()) as out:
                self.assertEqual(main(), 78)
                result = json.loads(out.getvalue())
                self.assertEqual(result["status"], "held")
                self.assertNotIn("sensitive", out.getvalue())
                self.assertNotIn("secret", out.getvalue())


if __name__ == "__main__":
    unittest.main()
