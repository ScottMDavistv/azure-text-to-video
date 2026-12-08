from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
import tempfile
import unittest

from case_v43_private_arm_readback import FakeAzure, REGISTRY_ID, TENANT, registry_metadata
from case_v43_private_named import Coordinator, START
from v43_private_launch import (DirectReply, LaunchJournal, LaunchPermit, Preflight,
    launch_once, make_preflight_reader)
from v43_restore_gate import RestoreHeld


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.journal = LaunchJournal(self.root)
        self.c = Coordinator()
        self.run = next(r for r in self.c.runs if r.job.phase == "seed")
        self.job = self.run.job
        self.now = START + timedelta(milliseconds=300)
        self.calls = []
        self.permit = self.make_permit(self.job)
        self.ok = DirectReply(200, json.dumps({"name": self.run.execution,
                              "id": self.job.job_id + "/executions/" + self.run.execution}).encode())

    def make_permit(self, job):
        return LaunchPermit(self.c.sha, self.c.schedule, job.job_id, TENANT,
                            START + timedelta(seconds=30), self.journal.identity, REGISTRY_ID)

    def start(self, **kwargs):
        values = dict(
            approved_plan_sha256=self.c.sha, jobs=self.c.jobs,
            approved_schedule_sha256=self.c.schedule, job=self.job,
            api_principal_id=self.c.api, expected_tenant_id=TENANT, permit=self.permit,
            journal=self.journal, read_preflight=lambda j, _: Preflight(j, TENANT, self.now),
            verified_completed=lambda *_: False, call_registry_json=lambda *_:registry_metadata(),
            send_start=self.send_start, clock=lambda: self.now)
        return launch_once(self.c.raw, **{**values, **kwargs})

    def send_start(self, url, headers, deadline):
        self.calls.append((url, headers, deadline))
        return self.ok

    def test_durable_original_ack_can_be_read_after_restarting(self):
        anchor = self.start()
        self.assertEqual(LaunchJournal(self.root).read_original_start(self.job.job_id), anchor)
        self.assertEqual(self.calls, [("https://management.azure.com" + self.job.job_id +
                        "/start?api-version=2025-01-01", {"Content-Type": "application/json"},
                        self.permit.not_after)])
        files = list(self.root.iterdir())
        self.assertEqual({p.suffix for p in files}, {".intent", ".ack", ".start"})
        self.assertTrue(all(p.stat().st_mode & 0o777 == 0o600 for p in files))
        arm = FakeAzure(self.c)
        arm.starts[self.job.job_id] = anchor
        self.assertTrue(arm.reader()(self.run).execution_succeeded)
        with self.assertRaisesRegex(RestoreHeld, "never resubmit"):
            self.start()
        self.assertEqual(len(self.calls), 1)

    def test_timeout_or_ack_loss_is_held_across_coordinator_restart(self):
        def timeout(*args):
            self.calls.append(args)
            raise TimeoutError("do not log this input")
        with self.assertRaisesRegex(RestoreHeld, "do not resubmit") as failure:
            self.start(send_start=timeout)
        self.assertNotIn("log this", str(failure.exception))
        self.assertEqual(len(self.calls), 1)
        self.assertIsNone(self.journal.read_original_start(self.job.job_id))
        with self.assertRaisesRegex(RestoreHeld, "never resubmit"):
            self.start(journal=LaunchJournal(self.root))
        self.assertEqual(len(self.calls), 1)

    def test_unbound_replies_are_not_acks_and_never_permit_retry(self):
        for response in (DirectReply(202, b""), DirectReply(200, b"{}"),
            DirectReply(200, b'{"id":"wrong","name":"wrong"}'),
            DirectReply(200, b'{"id":"a","id":"b","name":"n"}')):
            with self.subTest(response=response), tempfile.TemporaryDirectory() as directory:
                journal = LaunchJournal(Path(directory))
                permit = replace(self.permit, journal_identity=journal.identity)
                hits = []
                def send(*_):
                    hits.append(1)
                    return response
                with self.assertRaisesRegex(RestoreHeld, "do not resubmit"):
                    self.start(send_start=send, journal=journal, permit=permit)
                self.assertIsNone(journal.read_original_start(self.job.job_id))
                with self.assertRaisesRegex(RestoreHeld, "never resubmit"):
                    self.start(send_start=send, journal=journal, permit=permit)
                self.assertEqual(hits, [1])

    def test_concurrent_operators_dispatch_once(self):
        def run():
            try:
                return self.start()
            except RestoreHeld:
                return None
        with ThreadPoolExecutor(max_workers=2) as executor:
            a,b = executor.submit(run), executor.submit(run)
            self.assertEqual(sum(value is not None for value in (a.result(),b.result())),1)
        self.assertEqual(len(self.calls),1)

    def test_stale_changed_preflight_and_new_journal_never_dispatch(self):
        for observed in (
            Preflight(self.job, "wrong", self.now),
            Preflight(replace(self.job, image=self.job.image[:-1]+"4"), TENANT, self.now),
            Preflight(self.job, TENANT, START-timedelta(seconds=31)),
            Preflight(self.job, TENANT, self.now + timedelta(seconds=1)),
        ):
            with self.subTest(observed=observed), self.assertRaisesRegex(RestoreHeld, "preflight"):
                self.start(read_preflight=lambda *_: observed)
        with tempfile.TemporaryDirectory() as other:
            with self.assertRaisesRegex(RestoreHeld, "approval"):
                self.start(journal=LaunchJournal(Path(other)))
        self.assertFalse(self.calls)
        self.assertFalse(list(self.root.iterdir()))

    def test_unfinished_earlier_wave_and_deadline_never_dispatch(self):
        late = next(j for j in self.c.jobs if j.phase == "inside")
        with self.assertRaisesRegex(RestoreHeld, "earlier wave"):
            self.start(job=late, permit=self.make_permit(late))
        self.now = self.permit.not_after
        with self.assertRaisesRegex(RestoreHeld, "deadline"):
            self.start()
        self.assertFalse(self.calls)
        self.assertFalse(list(self.root.iterdir()))

    def test_late_direct_response_keeps_intent_not_ack(self):
        def late(*args):
            self.now = self.permit.not_after
            return self.send_start(*args)
        with self.assertRaisesRegex(RestoreHeld, "do not resubmit"):
            self.start(send_start=late)
        self.assertEqual(len(self.calls),1)
        self.assertIsNone(self.journal.read_original_start(self.job.job_id))
        self.assertEqual({p.suffix for p in self.root.iterdir()}, {".start",".intent"})

    def arm_preflight(self, arm, **overrides):
        args = dict(tenant=TENANT, api_principal_id=self.c.api, plan_sha256=self.c.sha,
                    schedule_sha256=self.c.schedule, opened=START, call_json=arm.read,
                    read_account=lambda sub, _: {"id":sub,"tenantId":TENANT},
                    prove_topology=lambda j,_:j==self.job, clock=lambda:self.now)
        return make_preflight_reader(**{**args,**overrides})

    def test_preflight_reads_exact_azure_shape_before_dispatch(self):
        arm = FakeAzure(self.c)
        arm.arm[self.job.job_id + "/executions"] = {"value":[]}
        def send(*args):
            self.assertEqual(len(arm.read_calls),4)
            self.assertFalse(arm.log_calls)
            return self.send_start(*args)
        anchor = self.start(send_start=send,read_preflight=self.arm_preflight(arm))
        self.assertEqual(anchor.execution_id.rsplit("/",1)[-1], self.run.execution)

    def test_actual_metadata_drift_or_existing_execution_blocks_before_claim(self):
        for which in ("digest", "command", "identity", "topology", "execution", "paged", "tenant"):
            with self.subTest(which=which):
                arm = FakeAzure(self.c)
                executions = self.job.job_id+"/executions"
                if which != "execution":
                    arm.arm[executions] = {"value":[]}
                else:
                    self.now = START+timedelta(seconds=6)
                job = arm.arm[self.job.job_id]
                container = job["properties"]["template"]["containers"][0]
                options = {}
                if which == "digest":
                    container["image"] = container["image"][:-1]+"3"
                if which == "command":
                    container["command"] = ["different-command"]
                if which == "identity":
                    job["identity"]["userAssignedIdentities"] = {}
                if which == "topology":
                    options["prove_topology"] = lambda *_:False
                if which == "paged":
                    arm.arm[executions]["nextLink"] = "unexpected"
                if which == "tenant":
                    options["read_account"] = lambda sub,_:{"id":sub,"tenantId":"wrong"}
                with self.assertRaises(RestoreHeld):
                    self.start(read_preflight=self.arm_preflight(arm,**options))
        self.assertFalse(self.calls)
        self.assertFalse(list(self.root.iterdir()))

    def test_failed_run_before_the_window_still_blocks_start(self):
        arm = FakeAzure(self.c)
        old = arm.arm[self.job.job_id+"/executions"]["value"][0]
        old["properties"].update(status="Failed",
             startTime=(START-timedelta(hours=1)).isoformat(),
             endTime=(START-timedelta(minutes=59)).isoformat())
        with self.assertRaisesRegex(RestoreHeld, "complete history"):
            self.start(read_preflight=self.arm_preflight(arm))
        self.assertFalse(self.calls)
        self.assertFalse(list(self.root.iterdir()))

    def test_opening_registry_readback_precedes_start_and_is_persisted(self):
        reads=[]
        def registry_read(args, deadline):
            self.assertIn(REGISTRY_ID, args[args.index("--url")+1])
            self.assertFalse(self.calls)
            reads.append(args)
            return registry_metadata()
        def start(*args):
            opening=self.journal.read_registry_start()
            self.assertEqual(opening.registry_id,REGISTRY_ID)
            self.assertEqual(opening.plan_sha256,self.c.sha)
            self.assertEqual(opening.schedule_sha256,self.c.schedule)
            return self.send_start(*args)
        self.start(send_start=start, call_registry_json=registry_read)
        with self.assertRaisesRegex(RestoreHeld, "never resubmit"):
            self.start(call_registry_json=registry_read)
        self.assertEqual(len(reads),1)

    def test_wrong_opening_registry_mode_never_dispatches(self):
        state=registry_metadata()
        state["properties"]["roleAssignmentMode"]="LegacyRegistryPermissions"
        with self.assertRaisesRegex(RestoreHeld, "opening registry authorization"):
            self.start(call_registry_json=lambda *_: state)
        self.assertFalse(self.calls)
        self.assertFalse(list(self.root.iterdir()))

    def test_missing_opening_snapshot_blocks_later_wave(self):
        job=next(j for j in self.c.jobs if j.phase=="inside")
        with self.assertRaisesRegex(RestoreHeld, "original registry authorization"):
            self.start(job=job, permit=self.make_permit(job), verified_completed=lambda *_:True,
                       call_registry_json=lambda *_:self.fail("later wave cannot replace missing observation"))
        self.assertFalse(self.calls)

    def operation_url(self, kind="containerappsjoboperationresults", op="test-id_1"):
        sub=self.job.job_id.split("/")[2]
        return f"https://management.azure.com/subscriptions/{sub}/providers/Microsoft.App/locations/eastus/{kind}/{op}?api-version=2025-01-01"

    def wait_for_operation(self, delay):
        self.now += timedelta(seconds=delay)

    def never_send_twice(self):
        with self.assertRaisesRegex(RestoreHeld, "never resubmit"):
            self.start()
        self.assertEqual(len(self.calls),1)

    def test_delayed_first_location_is_saved_before_get_and_never_reposted(self):
        url=self.operation_url()
        self.ok=DirectReply(202,b"",(("Location",url),("Retry-After","2")))
        expected_name = self.run.execution
        expected_id = self.job.job_id + "/executions/" + expected_name
        responses = iter((DirectReply(202,b""), DirectReply(200,json.dumps(
            {"id":expected_id,"name":expected_name}).encode())))
        requests=[]
        def get(target,until):
            self.assertEqual(target,url)
            self.assertEqual(until,self.permit.not_after)
            self.assertEqual(len(list(self.root.glob("*.operation"))),1)
            requests.append(target)
            return next(responses)
        anchor=self.start(get_operation=get,wait=self.wait_for_operation)
        self.assertEqual(anchor.execution_id,expected_id)
        self.assertEqual(anchor.acknowledged_at-anchor.sent_at,timedelta(seconds=3))
        self.assertEqual(requests,[url,url])
        self.never_send_twice()

    def test_matching_status_then_result_uses_original_two_urls(self):
        result=self.operation_url()
        status=self.operation_url("containerappsjoboperationstatuses")
        acknowledged=self.ok
        self.ok=DirectReply(202,b"",(("Location",result),("Azure-AsyncOperation",status)))
        requests=[]
        def get(target,_):
            requests.append(target)
            if target==status:
                return DirectReply(200,b'{"status":"Succeeded"}')
            return acknowledged
        self.start(get_operation=get,wait=self.wait_for_operation)
        self.assertEqual(requests,[status,result])

    def test_untrusted_or_ambiguous_operation_url_never_gets(self):
        url=self.operation_url()
        headers=(
            (("Location",url.replace("management.azure.com","other.invalid")),),
            (("Location",url.replace("/eastus/","/westus/")),),
            (("Location",url.replace(self.job.job_id.split("/")[2],"other")),),
            (("Location",url+"#fragment"),),
            (("Location",url),("location",url)),
            (("Location",url),("Azure-AsyncOperation",self.operation_url("containerappsjoboperationstatuses","different"))),
        )
        for fields in headers:
            with self.subTest(fields=fields), tempfile.TemporaryDirectory() as directory:
                journal=LaunchJournal(Path(directory))
                permit=replace(self.permit,journal_identity=journal.identity)
                self.ok=DirectReply(202,b"",fields)
                with self.assertRaisesRegex(RestoreHeld,"do not resubmit"):
                    self.start(journal=journal,permit=permit,wait=self.wait_for_operation,
                               get_operation=lambda *_:self.fail("untrusted URL reached read transport"))
                self.assertIsNone(journal.read_original_start(self.job.job_id))

    def test_changed_operation_header_during_poll_never_followed(self):
        url=self.operation_url()
        self.ok=DirectReply(202,b"",(("Location",url),))
        calls=[]
        def get(target, _):
            calls.append(target)
            return DirectReply(202,b"",(("Location",self.operation_url(op="replacement")),))
        with self.assertRaisesRegex(RestoreHeld,"do not resubmit"):
            self.start(get_operation=get,wait=self.wait_for_operation)
        self.assertEqual(calls,[url])
        self.assertIsNone(self.journal.read_original_start(self.job.job_id))
        self.never_send_twice()

    def test_generic_success_or_wrong_execution_does_not_confirm_start(self):
        url=self.operation_url()
        for body in (b'{"status":"Succeeded"}', b'{"name":"other","id":"/other/executions/other"}'):
            with self.subTest(body=body), tempfile.TemporaryDirectory() as directory:
                journal=LaunchJournal(Path(directory))
                permit=replace(self.permit,journal_identity=journal.identity)
                self.ok=DirectReply(202,b"",(("Location",url),))
                with self.assertRaisesRegex(RestoreHeld,"do not resubmit"):
                    self.start(journal=journal,permit=permit,wait=self.wait_for_operation,
                               get_operation=lambda *_:DirectReply(200,body))
                self.assertIsNone(journal.read_original_start(self.job.job_id))

    def test_delayed_202_poll_and_time_budget_hold_without_second_start(self):
        url=self.operation_url()
        self.ok=DirectReply(202,b"",(("Location",url),))
        requests=[]
        def endless(target,_):
            requests.append(target)
            return DirectReply(202,b"")
        with self.assertRaisesRegex(RestoreHeld,"do not resubmit"):
            self.start(wait=self.wait_for_operation,get_operation=endless)
        self.assertEqual(requests,[url]*6)
        self.assertIsNone(self.journal.read_original_start(self.job.job_id))
        self.never_send_twice()

    def test_retry_after_beyond_deadline_stops_before_get(self):
        self.ok=DirectReply(202,b"",(("Location",self.operation_url()),("Retry-After","999")))
        with self.assertRaisesRegex(RestoreHeld,"do not resubmit"):
            self.start(wait=self.wait_for_operation,get_operation=lambda *_:self.fail("past cutoff"))
        self.assertEqual(len(list(self.root.glob("*.operation"))),1)
        self.assertIsNone(self.journal.read_original_start(self.job.job_id))

    def test_missing_durable_claim_never_dispatches(self):
        class BrokenJournal(LaunchJournal):
            def claim(self, *_):
                raise OSError("disk full")
        with self.assertRaisesRegex(RestoreHeld, "could not durably reserve"):
            self.start(journal=BrokenJournal(self.root))
        self.assertFalse(self.calls)


if __name__ == "__main__":
    unittest.main()
