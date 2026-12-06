from copy import deepcopy
from datetime import timedelta
import unittest

from case_v43_private_named import Coordinator, START, ARM
from v43_private_arm_readback import RegistryStart, StartAnchor, make_named_reader, make_registry_reader, verify_named_batch
from v43_private_envelope import encode_envelope
from v43_private_entrypoint import PROBE_COMMAND
from v43_restore_gate import RestoreHeld

TENANT = "11111111-1111-4111-8111-111111111111"
REGISTRY_ID = ARM + "Microsoft.ContainerRegistry/registries/isolatedv43"
REGISTRY_HOST = "isolatedv43.azurecr.io"


def registry_metadata():
    return {"id":REGISTRY_ID, "properties":{"provisioningState":"Succeeded","loginServer":REGISTRY_HOST,
            "roleAssignmentMode":"AbacRepositoryPermissions",
            "policies":{"azureADAuthenticationAsArmPolicy":{"status":"enabled"}}}}


class FakeAzure:
    def __init__(self, coordinator):
        self.c = coordinator
        self.arm = {REGISTRY_ID:registry_metadata()}
        self.starts = {}
        self.replicas = {}
        self.log_calls = []
        self.read_calls = []
        for run in coordinator.runs:
            j = run.job
            seen = self.c.actual[run.execution]
            vals = encode_envelope(plan=self.c.raw,jobs=self.c.jobs,job=j,
                                   tenant=TENANT,api_principal_id=self.c.api)
            template = {"containers":[{"name": j.container, "image":j.image, "command":list(PROBE_COMMAND),
                "env":[dict(name=k,value=v) for k,v in vals.items()]}]}
            self.arm[j.job_id] = dict(id=j.job_id, identity=dict(type="UserAssigned",
                userAssignedIdentities={j.identity_resource_id:dict(clientId=j.client_id,principalId=j.principal_id)}),
                properties=dict(provisioningState="Succeeded", environmentId=j.environment_id,
                configuration=dict(triggerType="Manual",replicaRetryLimit=0,replicaTimeout=j.replica_timeout_seconds,
                    manualTriggerConfig=dict(parallelism=1, replicaCompletionCount=1)),template=deepcopy(template)))
            self.arm[j.environment_id] = dict(id=j.environment_id, properties=dict(provisioningState="Succeeded",
                vnetConfiguration=dict(infrastructureSubnetId=j.subnet_id)))
            self.arm[j.identity_resource_id] = dict(id=j.identity_resource_id,
                    properties=dict(tenantId=TENANT,clientId=j.client_id,principalId=j.principal_id))
            eid = j.job_id+"/executions/"+run.execution
            self.arm[eid] = dict(id=eid,name=run.execution,properties=dict(status="Succeeded",
                startTime=seen.started_at.isoformat().replace("+00:00","Z"),endTime=seen.finished_at.isoformat(),
                template=deepcopy(template)))
            self.replicas[run.execution] = [{"name":run.replica}]
            self.arm[j.job_id+"/executions"] = {"value":[deepcopy(self.arm[eid])]}
            self.starts[j.job_id] = StartAnchor(j.job_id,eid,self.c.sha,self.c.schedule,
                                                seen.started_at-timedelta(milliseconds=50),seen.started_at)

    def read(self,args,deadline):
        self.read_calls.append(args)
        if args[0]=="rest":
            url=args[args.index("--url")+1]
            assert args[args.index("--method")+1]=="get"
            assert url.startswith("https://management.azure.com/subscriptions/")
            return self.arm[url.removeprefix("https://management.azure.com").split("?")[0]]
        assert args[:4] == ("containerapp","job","replica","list")
        return self.replicas[args[args.index("--execution")+1]]

    def logs(self,args,deadline):
        self.log_calls.append(args)
        assert args[:4] == ("containerapp","job","logs","show")
        run=args[args.index("--execution")+1]
        observed=self.c.actual[run]
        assert args[args.index("--replica")+1] == observed.replica
        assert args[args.index("--container")+1] == observed.container
        return observed.stdout

    def reader(self,clock=None):
        return make_named_reader(expected_tenant_id=TENANT, api_principal_id=self.c.api, plan_sha256=self.c.sha, schedule_sha256=self.c.schedule,
                                 window_open_at=START,stop_at=START+timedelta(minutes=10),
                                 read_original_start=self.starts.get,call_json=self.read,call_text=self.logs,
                                 clock=clock or (lambda:START+timedelta(seconds=45)))


class ArmReadbackTests(unittest.TestCase):
    def test_concrete_readback_feeds_named_joiner(self):
        c=Coordinator()
        arm=FakeAzure(c)
        _, result=c.verify(reader=arm.reader())
        self.assertFalse(result["cutoverAuthorized"])
        self.assertEqual(len(arm.log_calls),len(c.runs))
        self.assertEqual(len(arm.read_calls),7*len(c.runs))

    def test_drift_stops_before_log_scope(self):
        changes = (
            lambda arm,j,r: arm.arm[j.job_id]["properties"]["configuration"].update(replicaRetryLimit=1),
            lambda arm,j,r: arm.arm[j.job_id]["properties"]["configuration"].update(triggerType="Schedule"),
            lambda arm,j,r: arm.arm[j.job_id]["identity"]["userAssignedIdentities"].update({"other":{}}),
            lambda arm,j,r: arm.arm[j.environment_id]["properties"]["vnetConfiguration"].update(infrastructureSubnetId="another"),
            lambda arm,j,r: arm.arm[j.identity_resource_id]["properties"].update(tenantId="another"),
            lambda arm,j,r: arm.arm[j.job_id+"/executions/"+r.execution]["properties"].update(status="Running"),
            lambda arm,j,r: arm.arm[j.job_id]["properties"]["template"]["containers"][0].update(command=[]),
            lambda arm,j,r: arm.arm[j.job_id+"/executions/"+r.execution]["properties"]["template"]["containers"][0].update(command=["python","worker_runtime.py","--run"]),
            lambda arm,j,r: arm.arm[j.job_id+"/executions/"+r.execution]["properties"]["template"]["containers"][0].update(args=["override"]),
            lambda arm,j,r: arm.arm[j.job_id+"/executions/"+r.execution]["properties"]["template"]["containers"][0]["env"][0].update(value="drift"),
            lambda arm,j,r: arm.replicas[r.execution].append({"name":"another"}),
            lambda arm,j,r: arm.replicas[r.execution][0].update(name="another"),
        )
        for change in changes:
            c=Coordinator(); arm=FakeAzure(c); run=c.runs[0]
            change(arm,run.job,run)
            with self.subTest(change=change), self.assertRaises(RestoreHeld):
                arm.reader()(run)
            self.assertFalse(arm.log_calls)

    def test_rerun_cannot_replace_original_failed_start(self):
        c=Coordinator(); arm=FakeAzure(c); run=c.runs[0]
        from dataclasses import replace
        arm.starts[run.job.job_id]=replace(arm.starts[run.job.job_id], execution_id=run.job.job_id+"/executions/first")
        with self.assertRaisesRegex(RestoreHeld,"original approved start"):
            arm.reader()(run)
        self.assertFalse(arm.read_calls)

    def test_additional_run_including_failed_or_running_holds_before_logs(self):
        for status in ("Failed","Running","Succeeded"):
            c=Coordinator(); arm=FakeAzure(c); run=c.runs[0]
            history=arm.arm[run.job.job_id+"/executions"]["value"]
            second=deepcopy(history[0])
            second["name"]=run.job.job_id.rsplit("/",1)[-1]+"-second"
            second["id"]=run.job.job_id+"/executions/"+second["name"]
            second["properties"]["status"]=status
            if status=="Running":
                second["properties"].pop("endTime")
            history.append(second)
            with self.subTest(status=status), self.assertRaisesRegex(RestoreHeld,"exactly one"):
                arm.reader()(run)
            self.assertFalse(arm.log_calls)

    def test_incomplete_census_holds(self):
        for mutate in (lambda h:h.update(nextLink="https://example.invalid/next"),
                       lambda h:h.update(value=[]),
                       lambda h:h["value"].append(deepcopy(h["value"][0]))):
            c=Coordinator(); arm=FakeAzure(c); run=c.runs[0]
            mutate(arm.arm[run.job.job_id+"/executions"])
            with self.subTest(mutate=mutate),self.assertRaises(RestoreHeld):
                arm.reader()(run)
            self.assertFalse(arm.log_calls)

    def test_failed_run_before_the_window_cannot_be_hidden_by_later_success(self):
        c = Coordinator()
        arm = FakeAzure(c)
        run = c.runs[0]
        history = arm.arm[run.job.job_id+"/executions"]["value"]
        old = deepcopy(history[0])
        old["name"] = run.job.job_id.rsplit("/",1)[-1]+"-failed-before-window"
        old["id"] = run.job.job_id+"/executions/"+old["name"]
        old["properties"].update(status="Failed",
            startTime=(START-timedelta(hours=1)).isoformat(),
            endTime=(START-timedelta(minutes=59)).isoformat())
        history.insert(0, old)
        with self.assertRaisesRegex(RestoreHeld, "complete job history"):
            arm.reader()(run)
        self.assertFalse(arm.log_calls)

    def test_detects_new_run_during_log_read(self):
        c=Coordinator(); arm=FakeAzure(c); run=c.runs[0]
        read_log=arm.logs
        def logs(args,deadline):
            result=read_log(args,deadline)
            history=arm.arm[run.job.job_id+"/executions"]["value"]
            other=deepcopy(history[0])
            other["name"]=run.job.job_id.rsplit("/",1)[-1]+"-late"
            other["id"]=run.job.job_id+"/executions/"+other["name"]
            history.append(other)
            return result
        arm.logs=logs
        with self.assertRaisesRegex(RestoreHeld,"exactly one"):
            arm.reader()(run)
        self.assertEqual(len(arm.log_calls),1)

    def _final(self, c, arm, clock=None, count=None, start=None):
        if clock is None:
            clock = lambda: START + timedelta(seconds=45)
        return verify_named_batch(c.raw, approved_plan_sha256=c.sha, jobs=c.jobs,
            approved_schedule_sha256=c.schedule, runs=c.runs, api_principal_id=c.api,
            read_named=arm.reader(clock), registry_id=REGISTRY_ID,
            read_registry_start=start or (lambda: RegistryStart(REGISTRY_ID, REGISTRY_HOST, "rbac-abac", True,
                c.sha,c.schedule,START+timedelta(milliseconds=1))),
            call_json=count or arm.read, clock=clock)

    def test_final_batch_checks_every_job_after_all_named_logs(self):
        c=Coordinator(); arm=FakeAzure(c)
        def read(args, deadline):
            self.assertEqual(len(arm.log_calls),len(c.runs))
            url=args[args.index("--url")+1]
            self.assertTrue("/executions?" in url or REGISTRY_ID in url)
            return arm.read(args, deadline)
        _,result = self._final(c,arm,count=read)
        self.assertFalse(result["cutoverAuthorized"])
        self.assertEqual(len(arm.read_calls),8*len(c.runs)+1)

    def test_final_batch_holds_if_job_reruns_after_its_logs_were_checked(self):
        c=Coordinator(); arm=FakeAzure(c)
        first = c.runs[0]
        logs = arm.logs
        def inject(args,deadline):
            out = logs(args,deadline)
            if len(arm.log_calls)==len(c.runs):
                history=arm.arm[first.job.job_id+"/executions"]["value"]
                other=deepcopy(history[0])
                other["name"]=first.job.job_id.rsplit("/",1)[-1]+"-later"
                other["id"]=first.job.job_id+"/executions/"+other["name"]
                history.append(other)
            return out
        arm.logs=inject
        with self.assertRaisesRegex(RestoreHeld,"complete job history"):
            self._final(c,arm)

    def test_final_batch_checks_freshness_again_after_census(self):
        c=Coordinator(); arm=FakeAzure(c)
        time = START + timedelta(seconds=45)
        def clock():
            return time
        def slow_read(args, deadline):
            nonlocal time
            if "/executions?" in args[args.index("--url")+1]:
                time = START + timedelta(seconds=130)
            return arm.read(args,deadline)
        with self.assertRaisesRegex(RestoreHeld,"became stale"):
            self._final(c,arm,clock,count=slow_read)

    def test_missing_registry_opening_record_rejects_before_log_read(self):
        c=Coordinator(); arm=FakeAzure(c)
        with self.assertRaisesRegex(RestoreHeld, "original registry authorization"):
            self._final(c,arm,start=lambda:None)
        self.assertFalse(arm.log_calls)

    def test_registry_change_between_waves_and_batch_end_rejects_evidence(self):
        for which in ("role","audience"):
            with self.subTest(which=which):
                c=Coordinator(); arm=FakeAzure(c)
                props=arm.arm[REGISTRY_ID]["properties"]
                if which=="role":
                    props["roleAssignmentMode"]="LegacyRegistryPermissions"
                else:
                    props["policies"]["azureADAuthenticationAsArmPolicy"]["status"]="disabled"
                with self.assertRaises(RestoreHeld):
                    self._final(c,arm)
                self.assertEqual(len(arm.log_calls),len(c.runs))

    def test_cutoff_no_read(self):
        c=Coordinator(); arm=FakeAzure(c)
        with self.assertRaisesRegex(RestoreHeld,"deadline"):
            arm.reader(clock=lambda:START+timedelta(minutes=10))(c.runs[0])
        self.assertFalse(arm.read_calls)


class RegistryReadbackTests(unittest.TestCase):
    ID="/subscriptions/"+TENANT+"/resourceGroups/isolated/providers/Microsoft.ContainerRegistry/registries/v43canary"
    HOST="v43canary.azurecr.io"

    def build(self, *, override=None, arm_id=None):
        calls=[]
        obj={"id":arm_id or self.ID,"properties":{"provisioningState":"Succeeded","loginServer":self.HOST,
            "roleAssignmentMode":"AbacRepositoryPermissions","policies":{"azureADAuthenticationAsArmPolicy":{"status":"enabled"}}}}
        if override:
            obj["properties"].update(override)
        def transport(args,deadline):
            calls.append(args)
            return obj
        return make_registry_reader(registry_id=self.ID,approved_host=self.HOST,
                 stop_at=START+timedelta(minutes=1),call_json=transport,clock=lambda:START),calls

    def test_exact_azure_get_when_settings_are_bound(self):
        f,calls=self.build()
        self.assertEqual(f(self.HOST),("rbac-abac",True))
        self.assertEqual(len(calls),1)
        self.assertIn("https://management.azure.com"+self.ID+"?api-version=2025-11-01",calls[0])
        self.assertEqual(calls[0][calls[0].index("--method")+1],"get")

    def test_mismatch_or_missing_authorization_holds(self):
        for changes in ({"roleAssignmentMode":"unknown"},
                        {"policies":{"azureADAuthenticationAsArmPolicy":{"status":"disabled"}}},
                        {"policies":{}},{"loginServer":"other.azurecr.io"}):
            with self.subTest(changes=changes),self.assertRaises(RestoreHeld):
                self.build(override=changes)[0](self.HOST)
        with self.assertRaises(RestoreHeld):
            self.build(arm_id=self.ID+"different")[0](self.HOST)
        f,calls=self.build()
        with self.assertRaises(RestoreHeld):
            f("other.azurecr.io")
        self.assertEqual(calls,[])


if __name__ == "__main__":
    unittest.main()
