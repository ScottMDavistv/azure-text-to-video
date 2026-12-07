from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta
from io import StringIO
from dataclasses import replace
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import patch
import unittest

from case_v43_private_named import Coordinator, START, workload_image
from case_v43_private_wire import RUN, ST, VAULT, SECRET, VERSION, CR, DATA, IMAGE, DIGEST, reply
from v43_private_azure_leaf import run_from_azure_environment
from v43_private_entrypoint import main
from v43_private_named import _extract
from v43_private_envelope import decode_envelope, encode_envelope
from v43_private_collect import _index, _split_fixture
from v43_private_wire import _fixture_request, acr_observe
from v43_restore_gate import RestoreHeld

TENANT = "11111111-1111-4111-8111-111111111111"
FOUNDATION = "7adb5497afca"
TEST_RUN = "7ba0f1e07b76"
TEST_VERSION = "57bc6ae5872e407c890d9bf3f2a8fc25"



class LeafTest(unittest.TestCase):
    def setup_leaf(self, *, split=False, wrong=False):
        c = Coordinator()
        p = json.loads(c.raw)
        test = TEST_RUN if split else RUN
        storage = "stv43" + FOUNDATION if split else ST
        vault = "kv-v43-" + FOUNDATION if split else VAULT
        secret = "a18-proof-" + test if split else SECRET
        version = TEST_VERSION if split else VERSION
        registry = "acrv43" + FOUNDATION + ".azurecr.io" if split else CR
        data_host = "acrv43" + FOUNDATION + ".eastus.data.azurecr.io" if split else DATA
        if split:
            p.update(foundationRunId=FOUNDATION, testRunId=test, canaryVersionId=version)
        private = dict(blob="blob.core.windows.net", table="table.core.windows.net", queue="queue.core.windows.net")
        for r in p["operations"]:
            dep, who = r["dependency"], r["workload"]
            if dep in private:
                r["host"]=storage+"."+private[dep]
            if dep == "blob":
                r["fixtureId"]="r4w-"+test+"/fixture-proof.bin"
            if dep == "table":
                r["fixtureId"]="R4w"+test+"/v43-private-proof/"+who
            if dep == "queue":
                r["fixtureId"]="r4w-"+test+"/v43-private-proof-"+test
            if dep == "vault":
                r.update(host=vault+".vault.azure.net", fixtureId=secret, versionId=version)
            if dep == "acr":
                r.update(host=registry, fixtureId="v43/"+test+"/"+who,imageDigest=IMAGE)
                if r["path"]=="inside":
                    r.update(dataEndpoints={data_host:"10.40.4.6"},sampleLayerDigest=DIGEST)
        old_plan=json.loads(c.raw)
        replacement={workload_image(old_plan, r):workload_image(p,r) for r in ("api","worker")}
        jobs=[replace(j,image=replacement[j.image]) if j.image in replacement else j for j in c.jobs]
        raw=json.dumps(p,separators=(",",":")).encode()
        if wrong:
            run = next(r for r in c.runs if r.job.phase == "wrong-identity"
                       and r.job.keys[0][0] == "acr" and len(r.job.keys) > 1)
        else:
            run=next(r for r in c.runs if r.job.phase=="seed" and ("blob","worker","write","inside") in r.job.keys)
        run=replace(run,job=next(j for j in jobs if j.job_id == run.job.job_id))
        env=encode_envelope(plan=raw,jobs=jobs,job=run.job,tenant=TENANT,api_principal_id=c.api)
        env.update(CONTAINER_APP_JOB_NAME=run.job.job_id.rsplit("/",1)[-1],
                   CONTAINER_APP_JOB_EXECUTION_NAME=run.execution,
                   IDENTITY_ENDPOINT="mock-platform-endpoint", IDENTITY_HEADER="dummy-secret-header")
        return run,env

    def _failure_entry(self, env, serve, *, fail_credentials=False):
        now = START + timedelta(seconds=20)
        calls = []
        class Credential:
            def get_token(self, scope):
                if fail_credentials:
                    raise RuntimeError("never-log-credential-exception")
                return SimpleNamespace(token="never-log-token",
                                       expires_on=int((now + timedelta(minutes=5)).timestamp()))

        def injected(source, **kwargs):
            def request(host, method, path, headers, body, private_ip, deadline):
                calls.append(path)
                return serve(path, private_ip)
            return run_from_azure_environment(source, **kwargs, clock=lambda: now,
                credential_factory=lambda **unused: Credential(),
                transport_factory=lambda *args, **unused: request)

        out, err = StringIO(), StringIO()
        with patch.dict("os.environ", env, clear=True), patch("sys.argv", ["runner"]), \
                patch("v43_private_entrypoint.verify_package", return_value=True), \
                patch("v43_private_azure_leaf.run_from_azure_environment", injected), \
                redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(main(), 2)
        line = out.getvalue()
        self.assertEqual(len(line.splitlines()), 1)
        self.assertTrue(line.startswith("V43_PRIVATE_PROBE_FAILURE "))
        self.assertNotIn("never-log", line + err.getvalue())
        self.assertEqual(err.getvalue(), "")
        with self.assertRaises(RestoreHeld):
            _extract(line)
        return json.loads(line.split(" ", 1)[1]), calls

    def test_named_runner_reports_early_registry_denial_without_manifest_or_retry(self):
        run, env = self.setup_leaf(split=True, wrong=True)
        def serve(path, ip):
            return reply(403, ip=ip,
                         body=b'{"errors":[{"code":"DENIED","message":"never-log-provider-body"}]}')
        got, calls = self._failure_entry(env, serve)
        self.assertEqual(calls, ["/oauth2/exchange"])
        self.assertEqual(got["execution"], run.execution)
        self.assertEqual(got["packageSha256"], run.job.package_sha256)
        self.assertEqual(got["probe"], dict(zip(("dependency", "workload", "operation", "path"),
                                                run.job.keys[0])))
        self.assertEqual(got["expectedProbe"]["status"], 403)
        self.assertEqual(got["expectedRequest"], {"status": 200})
        self.assertEqual(got["actual"], {"status": 403, "code": "DENIED"})
        self.assertEqual(got["reason"], "registry_oauth_denied")

    def test_named_runner_reports_registry_manifest_and_redacts_unknown_code(self):
        _, env = self.setup_leaf(split=True, wrong=True)
        def serve(path, ip):
            if path == "/oauth2/exchange":
                return reply(200, ip=ip, body=b'{"refresh_token":"never-log-refresh"}')
            if path == "/oauth2/token":
                return reply(200, ip=ip, body=b'{"access_token":"never-log-access"}')
            return reply(403, ip=ip, body=b'{"errors":[{"code":"never-log-unknown","message":"insufficient scope"}]}')
        got, calls = self._failure_entry(env, serve)
        self.assertEqual(len(calls), 3)
        self.assertIn("/manifests/", calls[-1])
        self.assertEqual(got["step"], "registry_manifest")
        self.assertEqual(got["expectedRequest"], got["expectedProbe"])
        self.assertEqual(got["actual"], {"status": 403})
        self.assertEqual(got["reason"], "unrecognized_registry_denial")

    def test_named_runner_does_not_invent_a_status_for_failed_credentials_or_transport(self):
        _, env = self.setup_leaf(split=True, wrong=True)
        def no_response(path, ip):
            raise TimeoutError("never-log-transport-url")
        got, calls = self._failure_entry(env, no_response, fail_credentials=True)
        self.assertEqual((got["step"], got["reason"], got["actual"], calls),
                         ("managed_identity", "credential_unavailable", {}, []))
        got, calls = self._failure_entry(env, no_response)
        self.assertEqual((got["step"], got["reason"], got["actual"], calls),
                         ("registry_oauth_exchange", "transport_timeout", {}, ["/oauth2/exchange"]))

    def test_named_runner_reports_storage_error_and_preserves_nonzero_exit(self):
        run, env = self.setup_leaf()
        def serve(path, ip):
            return reply(409, ip=ip, headers=(("x-ms-error-code", "BlobAlreadyExists"),),
                         body=b"never-log-storage-body")
        got, calls = self._failure_entry(env, serve)
        self.assertEqual(len(calls), 1)
        self.assertEqual(got["probe"]["dependency"], run.job.keys[0][0])
        self.assertEqual(got["expectedRequest"], {"status": 201})
        self.assertEqual(got["actual"], {"status": 409, "code": "BlobAlreadyExists"})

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


    def split_inputs(self):
        run, env = self.setup_leaf(split=True)
        named, raw, jobs = decode_envelope(env)
        idx, _, _ = _index(raw, named["V43_PRIVATE_PLAN_SHA256"], named["V43_API_PRINCIPAL_ID"])
        return run, env, json.loads(raw), jobs, idx

    def test_split_run_seed_requests_pin_foundation_and_new_scope(self):
        run, env, *_ = self.split_inputs()
        clock = START + timedelta(seconds=1)
        sent = []

        class Credential:
            def get_token(self, scope):
                return SimpleNamespace(token="mock.token", expires_on=int((clock+timedelta(minutes=3)).timestamp()))

        def transport(stop, *, allow_hosts):
            self.assertEqual(set(allow_hosts), {"stv43"+FOUNDATION+".blob.core.windows.net",
                                               "stv43"+FOUNDATION+".table.core.windows.net"})
            def send(host, method, path, headers, body, peer, deadline):
                sent.append((host, method, path, body))
                return reply(201 if method == "PUT" else 204, ip=peer)
            return send

        result = run_from_azure_environment(env, verify_package=lambda _: True, clock=lambda: clock,
                                            credential_factory=lambda **_: Credential(), transport_factory=transport)
        self.assertTrue(result.startswith("V43_PRIVATE_RECEIPT "))
        self.assertEqual(len(sent), len(run.job.keys))
        self.assertIn(("stv43"+FOUNDATION+".blob.core.windows.net", "PUT",
                       "/r4w-"+TEST_RUN+"/fixture-proof.bin", ("v43-private-proof-"+TEST_RUN).encode()), sent)
        self.assertTrue(any(path == "/R4w"+TEST_RUN for _, _, path, _ in sent))

    def test_split_run_exact_vault_and_registry_wire_bindings(self):
        _, _, doc, _, idx = self.split_inputs()
        fixture = _split_fixture(doc, idx)
        key = ("vault", "probe", "get-test-secret", "inside")
        row = idx[key]
        op = SimpleNamespace(key=key, host=row["host"], fixture_id=row["fixtureId"], version_id=row["versionId"])
        self.assertEqual(_fixture_request(op, fixture)[:2], (
            "GET", "/secrets/a18-proof-"+TEST_RUN+"/"+TEST_VERSION+"?api-version=7.4"))
        key = ("acr", "api", "pull-pinned-image", "inside")
        row = idx[key]
        op = SimpleNamespace(key=key, host=row["host"], fixture_id=row["fixtureId"], image_digest=row["imageDigest"],
                             sample_layer_digest=row["sampleLayerDigest"], private_ip=row["endpointIp"], stop_at=START)
        class ReachedMockCredential(Exception):
            pass
        def native(*args):
            raise ReachedMockCredential()
        with self.assertRaises(ReachedMockCredential):
            acr_observe(op, run_id=TEST_RUN, foundation_run_id=FOUNDATION, tenant_id=TENANT, native_bearer=native,
                        request=lambda *args:self.fail("unexpected request"), clock=lambda:START)

    def test_split_fields_required_as_a_group_and_strict(self):
        _, _, doc, _, idx = self.split_inputs()
        for changed in ({k:v for k,v in doc.items() if k != "testRunId"},
                        {**doc, "foundationRunId":"not-approved"},
                        {**doc, "testRunId":"../cross-resource"},
                        {**doc, "canaryVersionId":None}):
            with self.subTest(changed=changed.get("testRunId")), self.assertRaises(RestoreHeld):
                _split_fixture(changed, idx)

    def test_split_row_drift_holds_before_any_credential_or_transport(self):
        run, env, original, jobs, _ = self.split_inputs()
        for dep, field, drift in (
            ("blob", "fixtureId", "videos/fixture-proof.bin"),
            ("table", "fixtureId", "VideoJobs/v43-private-proof/worker"),
            ("queue", "fixtureId", "textvideo-jobs/v43-private-proof-"+TEST_RUN),
            ("vault", "versionId", "0"*32),
            ("vault", "fixtureId", "real-provider-key"),
            ("acr", "fixtureId", "v43/"+FOUNDATION+"/api"),
        ):
            p = json.loads(json.dumps(original))
            for row in p["operations"]:
                if row["dependency"] == dep and (dep not in ("table", "acr") or row["workload"] in
                                                   (("worker",) if dep=="table" else ("api",))):
                    row[field] = drift
            raw=json.dumps(p,separators=(",",":")).encode()
            changed={**env, **encode_envelope(plan=raw, jobs=jobs, job=run.job, tenant=TENANT,
                                               api_principal_id=env["V43_API_PRINCIPAL_ID"])}
            with self.subTest(dep=dep, field=field), self.assertRaises(RestoreHeld):
                run_from_azure_environment(changed, verify_package=lambda _:True,
                    clock=lambda:START+timedelta(seconds=1), credential_factory=lambda **_:self.fail("identity opened"),
                    transport_factory=lambda *a,**k:self.fail("transport opened"))

    def test_coordinator_index_rejects_split_drift_before_start(self):
        _, env, doc, _, _ = self.split_inputs()
        for row in doc["operations"]:
            if row["dependency"] == "vault":
                row["versionId"] = "9"*32
        raw = json.dumps(doc, separators=(",", ":")).encode()
        with self.assertRaisesRegex(RestoreHeld, "Vault version differs"):
            _index(raw, hashlib.sha256(raw).hexdigest(), env["V43_API_PRINCIPAL_ID"])

    def test_split_expected_foundation_must_match_hosts_and_no_legacy_downgrade(self):
        _, _, doc, _, idx = self.split_inputs()
        with self.assertRaises(RestoreHeld):
            _split_fixture({**doc, "foundationRunId":TEST_RUN}, idx)
        legacy = _split_fixture({k:v for k,v in doc.items() if k not in
                                ("foundationRunId","testRunId","canaryVersionId")}, idx)
        self.assertEqual(legacy.run_id, FOUNDATION)
        key=("blob","api","read","inside")
        row=idx[key]
        with self.assertRaises(RestoreHeld):
            _fixture_request(SimpleNamespace(key=key,host=row["host"],fixture_id=row["fixtureId"]),legacy)


if __name__ == "__main__":
    unittest.main()
