from collections import defaultdict
from dataclasses import replace
from datetime import timedelta
import hashlib
import json
import unittest
from uuid import NAMESPACE_DNS, uuid5

from case_v43_private_collect import Harness, MANIFEST, START, packet
from v43_private_collect import _KEY
from v43_private_named import (
    JobPin, NamedReadback, NamedRun, _phase, capture_named_receipt, named_log_args,
    schedule_sha256, validate_named_schedule, verify_named_receipts,
)
from v43_private_paths import REQUIRED
from v43_restore_gate import RestoreHeld

SUB = "11111111-1111-4111-8111-111111111111"
ARM = "/subscriptions/" + SUB + "/resourceGroups/window/providers/"
IMAGE = "acrv43fixture.azurecr.io/v43/collector@sha256:" + "5" * 64
PHASE = {"seed": 1, "inside": 10, "wrong-identity": 20, "outside": 30}


def guid(value):
    return str(uuid5(NAMESPACE_DNS, value))


def workload_image(plan, role):
    r = next(r for r in plan["operations"] if r["dependency"] == "acr" and
             r["workload"] == role and r["path"] == "inside")
    return f'{r["host"]}/{r["fixtureId"]}@{r["imageDigest"]}'


def fixture_manifest(role):
    doc = json.loads(MANIFEST)
    doc["annotations"] = {"org.opencontainers.image.title": role}
    return json.dumps(doc).encode()


class Coordinator:
    def __init__(self):
        plan = packet()
        cohorts = defaultdict(list)
        for row in plan["operations"]:
            row["principalId"] = guid(row["principalId"])
            key = tuple(row[k] for k in _KEY)
            if key[0] == "acr":
                row["fixtureId"] = f"v43/fixture/{key[1]}"
                row["imageDigest"] = "sha256:" + hashlib.sha256(fixture_manifest(key[1])).hexdigest()
            role = key[1] if key[3] == "inside" and key[1] in ("api", "worker") else ""
            cohorts[(_phase(key), row["sourceId"], row["principalId"], role)].append(key)
        from case_v43_private_collect import API
        self.api = guid(API)
        self.raw = json.dumps(plan).encode()
        self.sha = hashlib.sha256(self.raw).hexdigest()
        self.jobs, self.runs, self.actual = [], [], {}
        for n, ((phase, source, principal, role), keys) in enumerate(sorted(cohorts.items())):
            label = "outside" if phase == "outside" else "inside"
            name = f"v43-{phase}-{n}"
            job = JobPin(ARM+"Microsoft.App/jobs/"+name, ARM+"Microsoft.App/managedEnvironments/"+label,
                         ARM+f"Microsoft.Network/virtualNetworks/{label}/subnets/probe",
                         source, "probe", workload_image(plan, role) if role else IMAGE, "a"*64,
                         ARM+"Microsoft.ManagedIdentity/userAssignedIdentities/"+principal,
                         guid(principal+"/client"), principal, phase, 60, tuple(keys))
            self.jobs.append(job)
            self.runs.append(NamedRun(job,name+"-execution",name+"-execution-replica"))
        self.schedule = schedule_sha256(self.jobs)
        for run in self.runs:
            job = run.job
            harness = Harness(lambda op, response: replace(response, manifest=fixture_manifest(op.key[1]))
                              if op.key[0] == "acr" and op.key[3] == "inside" else response)
            harness.time = START + timedelta(seconds=PHASE[job.phase], milliseconds=100)
            began = harness.time
            line = capture_named_receipt(self.raw, approved_plan_sha256=self.sha, jobs=self.jobs,
                                         approved_schedule_sha256=self.schedule, run=run,
                                         api_principal_id=self.api, observe=harness.observe,
                                         attest_local_execution=lambda _: True, clock=harness.clock)
            self.actual[run.execution] = NamedReadback(
                job.job_id, job.environment_id, job.subnet_id, job.container, job.image, job.package_sha256,
                job.identity_resource_id, job.client_id, job.principal_id, run.execution, run.replica,
                True, True, began, harness.time + timedelta(milliseconds=50),
                "Waiting for exact container logs\n2026-12-06T15:00:01.1234567Z stdout F " + line)

    def verify(self, clock=None, reader=None, registry=None):
        return verify_named_receipts(self.raw, approved_plan_sha256=self.sha, jobs=self.jobs,
                                     approved_schedule_sha256=self.schedule, runs=self.runs,
                                     api_principal_id=self.api, read_named=reader or (lambda run: self.actual[run.execution]),
                                     read_registry_authorization=registry or (lambda _: ("rbac-abac", True)),
                                     clock=clock or (lambda: START+timedelta(seconds=45)))


class NamedTests(unittest.TestCase):
    def test_substitute_images_hold_before_dispatch_or_readback_even_with_new_schedule_hash(self):
        for role in ("api", "worker"):
            for field in ("registry", "repository", "digest", "diagnostic"):
                c = Coordinator()
                target = next(j for j in c.jobs if j.phase in ("seed", "inside") and
                              any(k[1] == role for k in j.keys))
                host, tail = target.image.split("/", 1)
                repo, digest = tail.split("@", 1)
                alternate = {"registry": f"other.azurecr.io/{repo}@{digest}",
                             "repository": f"{host}/{repo}-probe@{digest}",
                             "digest": f"{host}/{repo}@sha256:" + "4"*64,
                             "diagnostic": IMAGE}[field]
                c.jobs = [replace(j, image=alternate) if j == target else j for j in c.jobs]
                c.schedule = schedule_sha256(c.jobs)
                with self.subTest(role=role, field=field):
                    with self.assertRaisesRegex(RestoreHeld, "exact approved workload image"):
                        validate_named_schedule(c.raw, approved_plan_sha256=c.sha, jobs=c.jobs,
                            approved_schedule_sha256=c.schedule, api_principal_id=c.api)
                    with self.assertRaisesRegex(RestoreHeld, "exact approved workload image"):
                        c.verify(reader=lambda run: self.fail("unexpected cloud read"))

    def test_api_and_worker_positive_images_cannot_be_swapped(self):
        c = Coordinator()
        plan = json.loads(c.raw)
        images = {r: workload_image(plan, r) for r in ("api", "worker")}
        c.jobs = [replace(j, image=images["api"]) if j.image == images["worker"] else j for j in c.jobs]
        c.schedule = schedule_sha256(c.jobs)
        with self.assertRaisesRegex(RestoreHeld, "exact approved workload image"):
            c.verify(reader=lambda run: self.fail("unexpected cloud read"))

    def test_complete_named_log_pipeline(self):
        c = Coordinator()
        requests = []
        def read(run):
            requests.append(named_log_args(run))
            return c.actual[run.execution]
        evidence, receipt = c.verify(reader=read)
        self.assertFalse(receipt["cutoverAuthorized"])
        self.assertEqual(len(json.loads(evidence)["operations"]), 36)
        self.assertEqual(len(requests), len(c.jobs))
        for args in requests:
            for flag in ("--subscription","--resource-group","--execution","--replica","--container"):
                self.assertIn(flag, args)
            self.assertEqual(args[args.index("--format")+1], "text")
        self.assertNotIn(b"V43_PRIVATE_RECEIPT", evidence)
        self.assertNotIn(b"mock", evidence)

    def test_runner_fails_before_observe_without_local_runtime_binding(self):
        c = Coordinator()
        with self.assertRaisesRegex(RestoreHeld, "independently bound"):
            capture_named_receipt(c.raw, approved_plan_sha256=c.sha, jobs=c.jobs,
                                  approved_schedule_sha256=c.schedule, run=c.runs[0],
                                  api_principal_id=c.api, observe=lambda op: self.fail("unexpected dispatch"),
                                  attest_local_execution=lambda run: False,
                                  clock=lambda: START+timedelta(seconds=22))

    def test_wrong_execution_identity_replica_and_status_hold(self):
        cases = dict(execution="other-exec", replica="wrong-replica", image=IMAGE[:-1]+"6",
                     principal_id=guid("unapproved"), client_id=guid("not-the-same"),
                     replica_succeeded=False, execution_succeeded=False,
                     environment_id=ARM+"Microsoft.App/managedEnvironments/unapproved",
                     subnet_id=ARM+"Microsoft.Network/virtualNetworks/unapproved/subnets/probe",
                     package_sha256="0"*64)
        for field,value in cases.items():
            c = Coordinator()
            target = c.runs[0].execution
            c.actual[target] = replace(c.actual[target], **{field:value})
            with self.subTest(field=field), self.assertRaisesRegex(RestoreHeld,"launch pins"):
                c.verify()

    def test_duplicate_stale_and_wrong_log_are_rejected(self):
        for mode in ("duplicate", "wrong-log", "wrong-time", "secret"):
            c = Coordinator()
            run = c.runs[0].execution
            target = c.actual[run]
            if mode == "duplicate":
                c.actual[run] = replace(target, stdout=target.stdout+"\n"+target.stdout)
            elif mode == "wrong-log":
                c.actual[run] = replace(target, stdout=c.actual[c.runs[1].execution].stdout)
            else:
                framing, raw = target.stdout.split("V43_PRIVATE_RECEIPT ",1)
                doc = json.loads(raw)
                if mode == "wrong-time":
                    doc["operations"][0]["atUtc"]="2026-12-06T14:57:00Z"
                else:
                    doc["operations"][0]["credential"]="NEVER_RENDER_THIS"
                c.actual[run] = replace(target, stdout=framing+"V43_PRIVATE_RECEIPT "+json.dumps(doc))
            with self.subTest(mode=mode), self.assertRaises(RestoreHeld) as ctx:
                c.verify()
            self.assertNotIn("NEVER_RENDER_THIS", str(ctx.exception))

    def test_incomplete_or_unapproved_schedule_never_reads(self):
        c = Coordinator()
        c.schedule = "0"*64
        with self.assertRaisesRegex(RestoreHeld, "schedule drifted"):
            c.verify(reader=lambda run: self.fail("unexpected cloud read"))
        c = Coordinator()
        c.runs.pop()
        with self.assertRaisesRegex(RestoreHeld, "not every pinned runner"):
            c.verify(reader=lambda run: self.fail("unexpected cloud read"))

    def test_outside_runner_cannot_be_in_same_vnet(self):
        c = Coordinator()
        inside=next(j for j in c.jobs if j.phase=="inside")
        c.jobs = [replace(j,subnet_id=inside.subnet_id) if j.phase=="outside" else j for j in c.jobs]
        c.schedule=schedule_sha256(c.jobs)
        with self.assertRaisesRegex(RestoreHeld, "distinct environment and VNet"):
            c.verify(reader=lambda run: self.fail("unexpected cloud read"))

    def test_runner_cannot_supply_registry_control_plane_fields(self):
        c=Coordinator()
        execution=next(r.execution for r in c.runs if any(k[0]=="acr" and k[3]=="inside" for k in r.job.keys))
        target=c.actual[execution]
        framing, raw=target.stdout.split("V43_PRIVATE_RECEIPT ",1)
        doc=json.loads(raw)
        row=next(r for r in doc["operations"] if r["dependency"]=="acr")
        self.assertNotIn("armAudienceEnabled",row)
        self.assertNotIn("authorizationMode",row)
        row["armAudienceEnabled"],row["authorizationMode"]=True,"rbac-abac"
        c.actual[execution]=replace(target,stdout=framing+"V43_PRIVATE_RECEIPT "+json.dumps(doc))
        with self.assertRaisesRegex(RestoreHeld,"unexpected fields"):
            c.verify(registry=lambda h:self.fail("counterfeit reached coordinator registry read"))

    def test_only_independently_read_registry_fields_reach_release_reducer(self):
        c=Coordinator()
        seen=[]
        def read(host):
            seen.append(host)
            return "rbac-abac", True
        raw,_=c.verify(registry=read)
        self.assertEqual(seen,["isolatedv43.azurecr.io"])
        for row in json.loads(raw)["operations"]:
            if row["dependency"]=="acr" and row["path"]=="inside":
                self.assertEqual(row["authorizationMode"],"rbac-abac")
                self.assertIs(row["armAudienceEnabled"],True)
        for bad in (("rbac",True),("rbac-abac",False),None):
            with self.subTest(bad=bad),self.assertRaises(RestoreHeld):
                c.verify(registry=lambda h:bad)

    def test_live_time_order_and_freshness_held(self):
        c = Coordinator()
        seed = next(r for r in c.runs if r.job.phase=="seed").execution
        c.actual[seed] = replace(c.actual[seed], finished_at=START+timedelta(seconds=15))
        with self.assertRaisesRegex(RestoreHeld, "waves overlapped"):
            c.verify()
        c = Coordinator()
        with self.assertRaisesRegex(RestoreHeld, "stale"):
            c.verify(clock=lambda: START+timedelta(minutes=3))


if __name__ == "__main__":
    unittest.main()
