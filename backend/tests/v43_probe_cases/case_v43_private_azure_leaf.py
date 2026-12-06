from datetime import timedelta
from dataclasses import replace
import json
from types import SimpleNamespace
import unittest

from case_v43_private_named import Coordinator, START, workload_image
from case_v43_private_wire import RUN, ST, VAULT, SECRET, VERSION, CR, DATA, IMAGE, DIGEST, reply
from v43_private_azure_leaf import run_from_azure_environment
from v43_private_envelope import encode_envelope
from v43_restore_gate import RestoreHeld

TENANT = "11111111-1111-4111-8111-111111111111"


class LeafTest(unittest.TestCase):
    def setup_leaf(self):
        c = Coordinator()
        p = json.loads(c.raw)
        private = dict(blob="blob.core.windows.net", table="table.core.windows.net", queue="queue.core.windows.net")
        for r in p["operations"]:
            dep, who = r["dependency"], r["workload"]
            if dep in private:
                r["host"]=ST+"."+private[dep]
            if dep == "blob":
                r["fixtureId"]="r4w-"+RUN+"/fixture-proof.bin"
            if dep == "table":
                r["fixtureId"]="R4w"+RUN+"/v43-private-proof/"+who
            if dep == "queue":
                r["fixtureId"]="r4w-"+RUN+"/v43-private-proof-"+RUN
            if dep == "vault":
                r.update(host=VAULT+".vault.azure.net", fixtureId=SECRET, versionId=VERSION)
            if dep == "acr":
                r.update(host=CR, fixtureId="v43/"+RUN+"/"+who,imageDigest=IMAGE)
                if r["path"]=="inside":
                    r.update(dataEndpoints={DATA:"10.40.4.6"},sampleLayerDigest=DIGEST)
        old_plan=json.loads(c.raw)
        replacement={workload_image(old_plan, r):workload_image(p,r) for r in ("api","worker")}
        jobs=[replace(j,image=replacement[j.image]) if j.image in replacement else j for j in c.jobs]
        raw=json.dumps(p,separators=(",",":")).encode()
        run=next(r for r in c.runs if r.job.phase=="seed" and ("blob","worker","write","inside") in r.job.keys)
        run=replace(run,job=next(j for j in jobs if j.job_id == run.job.job_id))
        env=encode_envelope(plan=raw,jobs=jobs,job=run.job,tenant=TENANT,api_principal_id=c.api)
        env.update(CONTAINER_APP_JOB_NAME=run.job.job_id.rsplit("/",1)[-1],
                   CONTAINER_APP_JOB_EXECUTION_NAME=run.execution,
                   IDENTITY_ENDPOINT="mock-platform-endpoint", IDENTITY_HEADER="dummy-secret-header")
        return run,env

    def test_runnable_leaf_through_native_identity_and_exact_requests(self):
        run,env=self.setup_leaf()
        requests=[]
        identities=[]
        clock=START+timedelta(seconds=1)

        class FakeCredential:
            def get_token(self, scope):
                assert scope=="https://storage.azure.com/.default"
                return SimpleNamespace(token="mock.token",expires_on=int((clock+timedelta(minutes=5)).timestamp()))

        def constructor(**kwargs):
            self.assertEqual(kwargs["client_id"],run.job.client_id)
            identities.append(kwargs)
            return FakeCredential()

        def transport(stop_at,*,allow_hosts):
            self.assertEqual(set(allow_hosts),{ST+".blob.core.windows.net",ST+".table.core.windows.net"})
            def request(host,method,path,headers,body,peer,deadline):
                requests.append((host,method,path))
                self.assertEqual(stop_at,deadline)
                self.assertEqual(headers["Authorization"],"Bearer mock.token")
                return reply(201 if method=="PUT" else 204,ip=peer)
            return request

        marker=run_from_azure_environment(env,verify_package=lambda h:h==run.job.package_sha256,
                                          clock=lambda:clock,credential_factory=constructor,
                                          transport_factory=transport)
        self.assertTrue(marker.startswith("V43_PRIVATE_RECEIPT "))
        self.assertNotIn("mock.token",marker)
        self.assertNotIn("dummy-secret-header",marker)
        self.assertNotIn("replica",json.loads(marker.split(" ",1)[1]))
        self.assertEqual(len(requests),len(run.job.keys))
        self.assertEqual(len(identities),1)

    def test_plan_identifiers_launch_toggle_and_missing_native_identity_fail_closed(self):
        _,env=self.setup_leaf()
        clock=lambda:START+timedelta(seconds=1)
        for change in (
            {"V43_CAPTURE_ENABLED":"false"},
            {"V43_PRIVATE_PLAN_JSON":env["V43_PRIVATE_PLAN_JSON"]+" "},
            {"CONTAINER_APP_JOB_EXECUTION_NAME":"other-execution"},
            {"IDENTITY_ENDPOINT":""},
            {"V43_CAPTURE_PACKAGE_SHA256":"9"*64},
        ):
            with self.subTest(change=change), self.assertRaises(RestoreHeld):
                run_from_azure_environment({**env,**change},verify_package=lambda _:True,
                                           clock=clock,
                                           transport_factory=lambda *a,**k:self.fail("unexpected request setup"))

    def test_unverified_package_never_opens_native_credentials_or_https(self):
        _,env=self.setup_leaf()
        with self.assertRaisesRegex(RestoreHeld,"unverified runner"):
            run_from_azure_environment(env,verify_package=lambda _:False,
                clock=lambda:START+timedelta(seconds=1),
                credential_factory=lambda **k:self.fail("identity opened"),
                transport_factory=lambda *a,**k:self.fail("transport opened"))


if __name__ == "__main__":
    unittest.main()
