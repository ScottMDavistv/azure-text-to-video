from copy import deepcopy
from datetime import datetime, timezone
import unittest

from test_v43_publisher_access import raw
import test_v43_publisher_rehearsal
from v43_publisher_readback import expected_execution_args, verify_publisher_readback
from v43_restore_gate import RestoreHeld

NOW = datetime(2026, 12, 6, 15, 2, tzinfo=timezone.utc)
CLIENT = "11111111-1111-4111-8111-111111111111"
CUTOFF = "2026-12-06T15:10:00Z"


class TestPublisherReadback(unittest.TestCase):
    def setUp(self):
        fixture = test_v43_publisher_rehearsal.TestPublisherRehearsal()
        fixture.setUp()
        self.fixture = fixture
        target, access, release = fixture.target, fixture.access, fixture.release
        startup = fixture.startup
        execution = startup["jobId"] + "/executions/publisher-fixture01"
        args = expected_execution_args(target, access, release, CUTOFF)
        receipt = {"releaseSha256": startup["releaseSha256"], "terminal": "completed",
                   "retryAuthorized": False, "intakeAuthorized": False,
                   "attempts": [dict(row, copyAttempted=True) for row in fixture.scenario()["copyAttempts"]]}
        self.capture = {
            "releaseSha256": startup["releaseSha256"], "inventoryComplete": True,
            "observedAtUtc": "2026-12-06T15:01:55Z",
            "dispatch": {"jobId": startup["jobId"], "executionId": execution,
                         "sentAtUtc": "2026-12-06T15:01:00Z", "overrides": [], "startCount": 1},
            "executions": [{"id": execution, "name": "publisher-fixture01", "status": "Succeeded",
                            "startTime": "2026-12-06T15:01:03Z", "endTime": "2026-12-06T15:01:30Z",
                            "containers": [{"name": "publisher", "image": startup["bootstrapImage"],
                                            "command": [], "args": args,
                                            "env": [{"name": "AZURE_CLIENT_ID", "value": CLIENT}]}]}],
            "receiptRows": [{"executionId": execution, "atUtc": "2026-12-06T15:01:28Z",
                             "container": "publisher", "replica": "publisher-fixture01-a", "record": receipt}],
        }

    def verify(self, packet):
        return verify_publisher_readback(target_raw=self.fixture.target, access_raw=self.fixture.access,
                                         release_raw=self.fixture.release, capture_raw=raw(packet),
                                         stop_forward_at_utc=CUTOFF, publisher_client_id=CLIENT, now=NOW)

    def test_exact_record_yields_copy_evidence_only(self):
        result = self.verify(self.capture)
        self.assertFalse(result["privatePullProven"])
        self.assertFalse(result["retryAuthorized"])
        self.assertFalse(result["intakeAuthorized"])

    def test_rejects_unrelated_or_partial_receipts_and_extra_execution(self):
        for mutate in (
            lambda d: d.update(inventoryComplete=False),
            lambda d: d["dispatch"].update(overrides=["substitution"]),
            lambda d: d["executions"].append(deepcopy(d["executions"][0])),
            lambda d: d["executions"][0].update(status="Unknown"),
            lambda d: d["executions"][0]["containers"][0]["args"].append("--extra"),
            lambda d: d["executions"][0]["containers"][0]["env"][0].update(value="someone-else"),
            lambda d: d["receiptRows"][0].update(executionId="wrong"),
            lambda d: d["receiptRows"][0].update(atUtc="2026-12-06T15:00:55Z"),
            lambda d: d["receiptRows"][0]["record"]["attempts"][1].update(destinationManifestDigest=None),
            lambda d: d["receiptRows"][0]["record"].update(retryAuthorized=0),
        ):
            packet = deepcopy(self.capture)
            mutate(packet)
            with self.assertRaises(RestoreHeld):
                self.verify(packet)
