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

    def test_arm_whole_second_start_can_overlap_precise_dispatch(self):
        self.capture["dispatch"]["sentAtUtc"] = "2026-12-06T15:01:03.116785Z"
        result = self.verify(self.capture)
        self.assertEqual(result["executionId"], self.capture["dispatch"]["executionId"])
        self.assertEqual(self.capture["executions"][0]["startTime"], "2026-12-06T15:01:03Z")

    def test_rounding_cannot_admit_an_earlier_start_or_receipt(self):
        for start, receipt, end in (
            ("02Z", "28Z", "30Z"),
            ("03.100000Z", "28Z", "30Z"),
            ("03Z", "03.100000Z", "30Z"),
            ("03Z", "03.100000Z", "03.110000Z"),
        ):
            with self.subTest(start=start, receipt=receipt, end=end):
                packet = deepcopy(self.capture)
                packet["dispatch"]["sentAtUtc"] = "2026-12-06T15:01:03.116785Z"
                packet["executions"][0].update(startTime="2026-12-06T15:01:" + start,
                                               endTime="2026-12-06T15:01:" + end)
                packet["receiptRows"][0]["atUtc"] = "2026-12-06T15:01:" + receipt
                with self.assertRaises(RestoreHeld):
                    self.verify(packet)

    def stage_fixture(self):
        published = self.verify(self.capture)
        self.assertFalse(published["intakeAuthorized"])
        scope = self.capture["dispatch"]["jobId"].rsplit("/", 1)[0]
        digest = self.capture["receiptRows"][0]["record"]["attempts"][0]["destinationManifestDigest"]
        expected = {
            "id": scope + "/job-v43-acr-verify-fixture", "location": "eastus",
            "environmentId": "/fixture/environment", "identity": {"type": "UserAssigned"},
            "configuration": {"triggerType": "Manual", "manualTriggerConfig": {
                "parallelism": 1, "replicaCompletionCount": 1}, "replicaTimeout": 45, "replicaRetryLimit": 0},
            "template": {"containers": [{"name": "diagnostic", "image": "fixture.azurecr.io/v43/api@" + digest,
                                         "resources": {"cpu": 0.5, "memory": "1Gi"}}]},
        }
        observed = {"id": expected["id"], "location": "East US", "identity": deepcopy(expected["identity"]),
                    "properties": dict(provisioningState="Succeeded", **{
                        k: deepcopy(expected[k]) for k in ("environmentId", "configuration", "template")})}
        return expected, observed

    def test_mocked_replay_to_staged_zero_executions(self):
        from v43_diagnostic_stage import verify_diagnostic_stage

        self.capture["dispatch"]["sentAtUtc"] = "2026-12-06T15:01:03.116785Z"
        expected, observed = self.stage_fixture()
        observed["properties"]["template"]["containers"][0]["resources"]["ephemeralStorage"] = ""
        result = verify_diagnostic_stage(expected=expected, job=observed, history={"value": []})
        self.assertEqual(result, {"jobId": expected["id"], "image": expected["template"]["containers"][0]["image"],
                                  "executions": 0, "status": "staged_verified"})

    def test_stage_holds_on_drift_or_incomplete_history(self):
        from v43_diagnostic_stage import verify_diagnostic_stage

        expected, observed = self.stage_fixture()
        for location, storage, image, history in (
            ("East US 2", "", None, {"value": []}),
            ("East US", "2Gi", None, {"value": []}),
            ("East US", "", "fixture.azurecr.io/v43/api:latest", {"value": []}),
            ("East US", "", None, {"value": [], "nextLink": "another-page"}),
            ("East US", "", None, {"value": [{"name": "spent"}]}),
            ("East US", "", None, {}),
        ):
            with self.subTest(location=location, storage=storage, image=image, history=history):
                job = deepcopy(observed)
                job["location"] = location
                container = job["properties"]["template"]["containers"][0]
                container["resources"]["ephemeralStorage"] = storage
                if image:
                    container["image"] = image
                with self.assertRaises(RestoreHeld):
                    verify_diagnostic_stage(expected=expected, job=job, history=history)

    def test_release_scoped_job_cannot_use_historical_job(self):
        from v43_publisher_rehearsal import publisher_startup_expectations

        fixture = self.fixture
        planned = fixture.startup
        prefix, _ = planned["jobId"].rsplit("/", 1)
        self.assertEqual(planned["jobId"], prefix + "/job-v43-pub-" + planned["releaseSha256"][:16])
        alternate = publisher_startup_expectations(fixture.target, fixture.access, fixture.release + b" ")
        self.assertNotEqual(alternate["jobId"], planned["jobId"])
        historical = deepcopy(self.capture)
        old_job = prefix + "/job-textvideo-a18-publisher"
        old_exec = old_job + "/executions/publisher-fixture01"
        historical["dispatch"].update(jobId=old_job, executionId=old_exec)
        historical["executions"][0]["id"] = old_exec
        historical["receiptRows"][0]["executionId"] = old_exec
        with self.assertRaisesRegex(RestoreHeld, "one override-free dispatch and one execution"):
            self.verify(historical)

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

    def checkpoint(self, *, change=None):
        import hashlib

        from v43_publisher_readback import verify_publisher_checkpoint
        from v43_window_order import FORWARD

        fixture = self.fixture
        digest = lambda x: hashlib.sha256(x).hexdigest()
        pins = {"targetSha256": digest(fixture.target), "publisherAccessSha256": digest(fixture.access),
                "publisherReleaseSha256": digest(fixture.release)}
        window = raw(pins | {"stopForwardAtUtc": CUTOFF})
        start = "2026-12-06T15:00:50Z"
        stage = {"windowPlanSha256": digest(window), "status": "staged_dark_verified",
                 "observedAtUtc": start, "publisherClientId": CLIENT, **pins}
        import json
        access = json.loads(fixture.access)
        target = json.loads(fixture.target)
        scope = f"/subscriptions/{target['subscriptionId']}/resourceGroups/{target['windowResourceGroup']}/providers/"
        api = scope + "Microsoft.App/containerApps/ca-textvideo-api-priv"
        worker = scope + "Microsoft.App/jobs/caj-textvideo-synthetic-priv"
        environment = scope + "Microsoft.App/managedEnvironments/cae-textvideo-priv"
        identity = scope + "Microsoft.ManagedIdentity/userAssignedIdentities/id-textvideo-api-win"
        revision = "ca-textvideo-api-priv--fixture"
        def template(role, name):
            return {"containers": [{"name": name, "image": (
                f"{access['destinationRegistry']}.azurecr.io/v43/{access['runId']}/{role}@{fixture.pins[role]}"),
                "env": [{"name": "STUDIO_INTAKE_PAUSED", "value": "true"}, {"name": "AZURE_CLIENT_ID", "value": CLIENT}]}]}
        workload = {"releaseSha256": digest(fixture.release), "windowPlanSha256": digest(window),
                    "executionId": self.capture["dispatch"]["executionId"], "observedAtUtc": "2026-12-06T15:01:58Z",
                    "api": {"id": api, "identity": {"type": "UserAssigned", "userAssignedIdentities": {
                                identity: {"principalId": access["access"]["api"]["principalId"], "clientId": CLIENT}}},
                            "properties": {"provisioningState": "Succeeded", "environmentId": environment,
                                           "latestRevisionName": revision, "latestReadyRevisionName": revision,
                                           "configuration": {"activeRevisionsMode": "Single", "ingress": {"external": False}},
                                           "template": template("api", "textvideo-api")}},
                    "apiRevision": {"id": f"{api}/revisions/{revision}",
                                    "properties": {"provisioningState": "Provisioned", "active": True,
                                                   "template": template("api", "textvideo-api")}},
                    "worker": {"id": worker, "properties": {"provisioningState": "Succeeded",
                               "environmentId": environment, "configuration": {"triggerType": "Manual"},
                               "template": template("worker", "synthetic-worker")}}}
        if change in ("apiRevision", "worker"):
            workload[change]["properties"]["template"]["containers"][0]["image"] = "unrelated:latest"
        elif change == "wrong-revision":
            workload["api"]["properties"]["latestReadyRevisionName"] = "other"
        elif change == "wrong-identity":
            workload["api"]["identity"]["userAssignedIdentities"][identity]["principalId"] = "eeeeeeee-0000-4000-8000-000000000001"
        elif change == "wrong-client":
            workload["apiRevision"]["properties"]["template"]["containers"][0]["env"][1]["value"] = (
                "eeeeeeee-0000-4000-8000-000000000001")
        elif change == "pre-copy":
            workload["observedAtUtc"] = "2026-12-06T15:01:30Z"
        elif change == "other-execution":
            workload["executionId"] += "x"
        elif change == "no-workload":
            workload = {}
        packet = deepcopy(self.capture)
        if change == "other-snapshot":
            stage["publisherReleaseSha256"] = "f" * 64
        elif change == "other-window":
            stage["windowPlanSha256"] = "e" * 64
        elif change == "old-start":
            packet["dispatch"]["sentAtUtc"] = start
        elif change == "live-stage":
            stage["status"] = "stage_live"
        journal = [{"name": name, "planSha256": digest(window), "receiptSha256": "a" * 64,
                    "atUtc": f"2026-12-06T15:00:{20+i:02d}Z"} for i, name in enumerate(FORWARD[:3])]
        journal.append({"name": "staged_dark", "planSha256": digest(window), "receiptSha256": digest(raw(stage)),
                        "atUtc": start})
        return verify_publisher_checkpoint(window_plan_raw=window, stage_evidence_raw=raw(stage),
                                           target_raw=fixture.target, access_raw=fixture.access,
                                           release_raw=fixture.release, capture_raw=raw(packet), workload_capture_raw=raw(workload),
                                           events=journal[:-1] if change == "no-stage" else journal, now=NOW)

    def test_checkpoint_advances_to_fixture_readback_not_to_intake(self):
        verified = self.checkpoint()
        self.assertEqual(verified["event"]["name"], "images_readback")
        self.assertEqual(verified["nextGate"], "fixtures_readback")
        self.assertFalse(verified["receipt"]["privatePullProven"])
        self.assertFalse(verified["liveAuthorized"])

    def test_checkpoint_holds_on_mixed_or_unstaged_start(self):
        for change in ("other-snapshot", "other-window", "old-start", "live-stage", "no-stage", "apiRevision", "worker", "wrong-revision",
                       "wrong-identity", "wrong-client", "pre-copy", "other-execution", "no-workload"):
            with self.subTest(change=change), self.assertRaises(RestoreHeld):
                self.checkpoint(change=change)
