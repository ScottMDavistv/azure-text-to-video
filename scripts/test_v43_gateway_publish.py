"""Offline tests for the Release 4.3 gateway-only publish. Synthetic values; no network."""
import argparse
import base64
import hashlib
import io
import json
from datetime import datetime, timezone
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
import unittest
from unittest import mock

import v43_gateway_publish_plan as gp
from v43_publisher_worker import classify_absence, publish_gateway

NOW = datetime(2026, 12, 8, 3, tzinfo=timezone.utc)
RUN = "0123456789ab"
SRC = gp.PINNED["stagingRegistry"] + ".azurecr.io"
DST = gp.PINNED["destinationRegistry"] + ".azurecr.io"
REPO = gp.PINNED["repository"]
TAG = gp.PINNED["tag"]
BOGUS = "masked-fixture-only"
JOB = f"job-v43-gwpub-{RUN}"
EXECUTION = f"{JOB}-x7k2p9q"
MANIFEST = json.dumps({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
                       "config": {"digest": "sha256:" + "c" * 64}, "layers": [{"fixture": "gateway"}]}).encode()
DIGEST = "sha256:" + hashlib.sha256(MANIFEST).hexdigest()
OTHER = MANIFEST.replace(b"gateway", b"other-image")
# Fixtures for a missing tag or repository, written the way skopeo reports registry errors.
ABSENT_TAG = (f'time="2026-12-08T03:00:01Z" level=fatal msg="Error parsing image name \\"docker://{DST}/{REPO}:'
              f'{TAG}\\": reading manifest {TAG} in {DST}/{REPO}: manifest unknown: manifest tagged by '
              f'\\"{TAG}\\" is not found"\n').encode()
ABSENT_REPO = (f'time="2026-12-08T03:00:01Z" level=fatal msg="Error parsing image name \\"docker://{DST}/{REPO}:'
               f'{TAG}\\": reading manifest {TAG} in {DST}/{REPO}: name unknown: repository '
               f'\\"{REPO}\\" not found"\n').encode()


class GatewayWorker(unittest.TestCase):
    def setUp(self):
        self.args = argparse.Namespace(
            run_id=RUN, plan_sha256="d" * 64, source_server=SRC, destination_server=DST,
            source_authfile="/run/publisher/source", repository=REPO, tag=TAG, manifest_digest=DIGEST,
            job_name=JOB, stop_forward_at_utc="2026-12-08T03:10:00Z")
        self.auth = json.dumps({"auths": {SRC: {"auth": base64.b64encode(
            f"v43gw-{RUN}-read:{BOGUS}".encode()).decode()}}}).encode()
        self.env = {"CONTAINER_APP_JOB_NAME": JOB, "CONTAINER_APP_JOB_EXECUTION_NAME": EXECUTION,
                    "AZURE_CLIENT_ID": "11111111-1111-4111-8111-111111111111"}
        self.calls, self.copied = [], False
        self.source_digest, self.source_tag = MANIFEST, MANIFEST
        self.dest_before = ("absent", ABSENT_TAG)
        self.readback, self.readback_tag, self.copy_fails = MANIFEST, MANIFEST, False

    def fake(self, argv, **kw):
        self.calls.append(argv)
        self.assertEqual(argv[0], "/usr/bin/skopeo")
        self.assertEqual(argv[argv.index("--retry-times") + 1], "0")
        self.assertEqual(kw["stdin"], subprocess.DEVNULL)
        self.assertNotIn(BOGUS, repr(argv) + repr(kw))
        ref = argv[-1]
        if argv[1] == "copy":
            self.assertIn("--preserve-digests", argv)
            self.assertEqual(argv[-2], f"docker://{SRC}/{REPO}@{DIGEST}")
            self.assertEqual(ref, f"docker://{DST}/{REPO}:{TAG}")
            self.assertTrue(kw["check"])
            if self.copy_fails:
                raise subprocess.CalledProcessError(1, argv, stderr=BOGUS)
            self.copied = True
            return subprocess.CompletedProcess(argv, 0)
        if ref == f"docker://{SRC}/{REPO}@{DIGEST}":
            return subprocess.CompletedProcess(argv, 0, stdout=self.source_digest)
        if ref == f"docker://{SRC}/{REPO}:{TAG}":
            return subprocess.CompletedProcess(argv, 0, stdout=self.source_tag)
        if ref == f"docker://{DST}/{REPO}@{DIGEST}":
            return subprocess.CompletedProcess(argv, 0, stdout=self.readback)
        if ref == f"docker://{DST}/{REPO}:{TAG}":
            if self.copied:
                return subprocess.CompletedProcess(argv, 0, stdout=self.readback_tag)
            self.assertFalse(kw["check"])   # the lookup must classify, not raise
            kind, payload = self.dest_before
            if kind == "absent":
                return subprocess.CompletedProcess(argv, 1, stdout=b"", stderr=payload)
            return subprocess.CompletedProcess(argv, 0, stdout=payload, stderr=b"")
        raise AssertionError(f"unexpected reference {ref}")

    def run_it(self, **over):
        opts = {"run": self.fake, "exchange": lambda *a: BOGUS + "-refresh", "read_auth": lambda _: self.auth,
                "private_peers": lambda _: True, "clock": lambda: NOW, "environ": self.env} | over
        return publish_gateway(self.args, **opts)

    def ops(self):
        return [(argv[1], argv[-1].rsplit("/", 1)[-1]) for argv in self.calls]

    def copies(self):
        return sum(argv[1] == "copy" for argv in self.calls)

    # --- happy path
    def test_happy_path_copies_once_and_verifies_by_digest_and_tag(self):
        r = self.run_it()
        self.assertEqual((r["terminal"], r["outcome"], r["destinationBefore"]), ("completed", "copied_verified", "absent"))
        self.assertEqual(r["destinationManifestDigest"], DIGEST)
        self.assertEqual((r["jobName"], r["executionName"]), (JOB, EXECUTION))
        self.assertEqual(self.copies(), 1)
        self.assertEqual([op for op, _ in self.ops()], ["inspect", "inspect", "inspect", "copy", "inspect", "inspect"])
        self.assertFalse(r["retryAuthorized"] or r["overwriteAuthorized"])
        self.assertNotIn(BOGUS, json.dumps(r))

    def test_absent_repository_is_also_proof_of_absence(self):
        self.dest_before = ("absent", ABSENT_REPO)
        self.assertEqual(self.run_it()["outcome"], "copied_verified")

    def test_already_present_and_matching_is_verified_without_writing(self):
        self.dest_before = ("present", MANIFEST)
        r = self.run_it()
        self.assertEqual((r["terminal"], r["outcome"]), ("completed", "already_present_verified_no_write"))
        self.assertEqual(self.copies(), 0)
        self.assertFalse(r["copyAttempted"])

    def test_previous_gateway_tag_holds_before_credentials_or_transport(self):
        self.args.tag = "05c6c74"
        forbidden = mock.Mock(side_effect=AssertionError("must not access credentials or transport"))
        r = self.run_it(run=forbidden, exchange=forbidden, read_auth=forbidden, private_peers=forbidden)
        self.assertEqual((r["terminal"], r["reason"]), ("held", "invalid_pinned_run_configuration"))
        self.assertFalse(r["copyAttempted"])
        forbidden.assert_not_called()

    # --- wrong source digest
    def test_wrong_source_digest_holds_before_any_destination_access(self):
        self.source_digest = OTHER
        r = self.run_it()
        self.assertEqual((r["terminal"], r["reason"]), ("held", "manifest_digest_mismatch"))
        self.assertEqual(self.copies(), 0)
        self.assertNotIn(DST, " ".join(argv[-1] for argv in self.calls))

    def test_source_tag_moved_holds(self):
        self.source_tag = OTHER
        r = self.run_it()
        self.assertEqual(r["reason"], "source_tag_does_not_point_at_the_pinned_manifest")
        self.assertEqual(self.copies(), 0)

    # --- existing mismatched destination tag
    def test_existing_destination_tag_pointing_elsewhere_holds_and_never_overwrites(self):
        self.dest_before = ("present", OTHER)
        r = self.run_it()
        self.assertEqual((r["terminal"], r["reason"], r["destinationBefore"]),
                         ("held", "destination_tag_points_elsewhere", "present_different"))
        self.assertEqual(self.copies(), 0)
        self.assertFalse(r["copyAttempted"])

    # --- ambiguous lookup
    def test_ambiguous_destination_lookup_holds(self):
        cases = [b"", b"\n", b'level=fatal msg="unauthorized: authentication required"',
                 b'level=fatal msg="reading manifest 05c6c74: denied: requested access to the resource is denied"',
                 b'level=fatal msg="pinging container registry: Get https://x: dial tcp: i/o timeout"',
                 b'level=fatal msg="manifest unknown" after 503 Service Unavailable',
                 b'level=fatal msg="manifest unknown: name unknown"',
                 b'level=fatal msg="x509: certificate signed by unknown authority"',
                 b'level=fatal msg="something unexpected happened"', b"x" * 5000 + b" manifest unknown"]
        for stderr in cases:
            with self.subTest(stderr=stderr[:60]):
                self.calls.clear()
                self.dest_before = ("absent", stderr)
                r = self.run_it()
                self.assertEqual((r["terminal"], r["reason"], r["destinationBefore"]),
                                 ("held", "destination_absence_not_proven", "unknown"))
                self.assertEqual(self.copies(), 0)

    def test_absence_classifier_exact_cases(self):
        self.assertTrue(classify_absence(ABSENT_TAG))
        self.assertTrue(classify_absence(ABSENT_REPO))
        self.assertFalse(classify_absence(None))
        self.assertFalse(classify_absence(ABSENT_TAG + b'level=fatal msg="unauthorized"\n'))
        # An existing tag reported through an Accept-header mismatch is not absence.
        self.assertFalse(classify_absence(b'level=fatal msg="reading manifest 05c6c74: manifest unknown: '
                                          b'OCI index found, but accept header does not support OCI indexes"'))

    def test_lookup_raising_holds_without_copy(self):
        def boom(argv, **kw):
            if argv[-1] == f"docker://{DST}/{REPO}:{TAG}":
                raise subprocess.TimeoutExpired(argv, 30)
            return self.fake(argv, **kw)
        r = self.run_it(run=boom)
        self.assertEqual((r["terminal"], r["reason"]), ("held", "publisher_transport_or_runtime_hold"))
        self.assertFalse(r["copyAttempted"])

    # --- changed scope
    def test_changed_scope_in_runtime_arguments_holds_before_any_call(self):
        base = vars(self.args).copy()
        for change in ({"repository": "v43/other"}, {"destination_server": "acrother12345.azurecr.io"},
                       {"source_server": DST}, {"tag": "latest"}, {"manifest_digest": "sha256:" + "A" * 64},
                       {"job_name": "job-v43-gwpub-ffffffffffff"}, {"source_authfile": "/tmp/auth"},
                       {"run_id": "XYZ"}, {"plan_sha256": "short"}):
            with self.subTest(change=change):
                self.calls.clear()
                self.args = argparse.Namespace(**(base | change))
                r = self.run_it()
                self.assertEqual(r["reason"], "invalid_pinned_run_configuration")
                self.assertEqual(self.calls, [])

    def test_helper_and_planner_pin_the_same_transfer(self):
        import v43_publisher_worker as w
        self.assertEqual((w.GATEWAY_SOURCE, w.GATEWAY_DESTINATION, w.GATEWAY_REPOSITORY, w.GATEWAY_TAG),
                         (SRC, DST, REPO, TAG))

    def test_wrong_source_token_or_missing_execution_identity_holds(self):
        r = self.run_it(read_auth=lambda _: self.auth.replace(b"djQzZ3", b"YTE4LT"))
        self.assertEqual(r["reason"], "source_credential_reference_invalid")
        for env in ({}, {"CONTAINER_APP_JOB_NAME": "job-other", "CONTAINER_APP_JOB_EXECUTION_NAME": EXECUTION},
                    {"CONTAINER_APP_JOB_NAME": JOB, "CONTAINER_APP_JOB_EXECUTION_NAME": "job-other-abc"}):
            with self.subTest(env=env):
                self.calls.clear()
                r = self.run_it(environ=env)
                self.assertEqual(r["reason"], "job_or_execution_identity_unavailable")
                self.assertEqual(self.calls, [])

    def test_dns_rechecked_right_before_the_destination_lookup(self):
        answers = iter([True, False])
        r = self.run_it(private_peers=lambda _: next(answers))
        self.assertEqual((r["terminal"], r["reason"]), ("held", "destination_dns_is_not_private"))
        self.assertNotIn(f"docker://{DST}/{REPO}:{TAG}", [argv[-1] for argv in self.calls])
        self.assertEqual(self.copies(), 0)

    def test_public_destination_dns_or_expired_cutoff_holds(self):
        for over in ({"private_peers": lambda _: False}, {"clock": lambda: NOW.replace(hour=4)}):
            with self.subTest(over=list(over)):
                self.calls.clear()
                r = self.run_it(**over)
                self.assertEqual(r["terminal"], "held")
                self.assertEqual(self.copies(), 0)

    # --- wrong read-back digest
    def test_wrong_read_back_holds_and_is_not_a_pass(self):
        for field in ("readback", "readback_tag"):
            with self.subTest(field=field):
                self.setUp()
                setattr(self, field, OTHER)
                r = self.run_it()
                self.assertEqual(r["terminal"], "held")
                self.assertIn(r["reason"], ("manifest_digest_mismatch", "destination_read_back_differs"))
                self.assertEqual((r["copyAttempted"], r["outcome"]), (True, "uncertain"))
                self.assertIsNone(r["destinationManifestDigest"])
                self.assertEqual(self.copies(), 1)

    # --- no automatic retry
    def test_failed_copy_is_never_retried(self):
        self.copy_fails = True
        r = self.run_it()
        self.assertEqual((r["terminal"], r["outcome"], r["copyAttempted"]), ("held", "uncertain", True))
        self.assertEqual(self.copies(), 1)
        self.assertFalse(r["retryAuthorized"])
        self.assertNotIn(BOGUS, json.dumps(r))


# ---------------------------------------------------------------- planner

def plan(**over):
    return {"schema": gp.SCHEMA, "subscriptionId": "99999999-9999-4999-8999-999999999999", "runId": RUN,
            "helperDigest": "sha256:" + "e" * 64, "writerAssignmentName": "22222222-2222-4222-8222-222222222222",
            "stopForwardAtUtc": "2026-12-08T03:10:00Z", "approvedBy": "synthetic approver",
            "soleWriter": "synthetic sole writer", **gp.PINNED} | over


PSHA = "f" * 64


def job_readback(p=None, **over):
    want = gp.check_plan(p or plan(), PSHA)
    params = want["jobParameters"]
    job = {"id": want["resources"]["job"], "location": "East US",
           "identity": {"type": "UserAssigned", "userAssignedIdentities": {want["resources"]["identity"]: {}}},
           "properties": {"environmentId": want["resources"]["environment"], "workloadProfileName": "Consumption",
                          "configuration": {"triggerType": "Manual", "replicaTimeout": 900, "replicaRetryLimit": 0,
                                            "manualTriggerConfig": {"parallelism": 1, "replicaCompletionCount": 1},
                                            "registries": [{"server": SRC, "username": f"v43gw-{RUN}-tool-pull",
                                                            "passwordSecretRef": "gw-tool-pull"}],
                                            "identitySettings": [{"identity": want["resources"]["identity"],
                                                                  "lifecycle": "Main"}],
                                            "secrets": [{"name": "gw-tool-pull"}, {"name": "gw-source-read"}]},
                          "template": {"volumes": [{"name": "source-auth", "storageType": "Secret",
                                                    "secrets": [{"secretRef": "gw-source-read", "path": "source"}]}],
                                       "containers": [{
                              "env": [{"name": "AZURE_CLIENT_ID", "value": "33333333-3333-4333-8333-333333333333"}],
                              "volumeMounts": [{"volumeName": "source-auth", "mountPath": "/run/publisher"}],
                              "image": want["transfer"]["helper"],
                              "args": ["gateway", "--run-id", RUN, "--plan-sha256", PSHA, "--stop-forward-at-utc",
                                       params["stopForwardAtUtc"], "--source-server", SRC, "--destination-server", DST,
                                       "--source-authfile", "/run/publisher/source", "--repository", REPO, "--tag",
                                       TAG, "--manifest-digest", gp.PINNED["manifestDigest"], "--job-name", JOB],
                              "resources": {"cpu": 0.5, "memory": "1Gi"}}]}}}
    for path, value in over.items():
        node = job
        keys = path.split(".")
        for k in keys[:-1]:
            node = node[int(k)] if isinstance(node, list) else node[k]
        node[keys[-1]] = value
    return job


class GatewayPlan(unittest.TestCase):
    def test_new_transfer_has_exact_pins_and_refuses_each_previous_pin(self):
        new_digest = "sha256:23b5149181baa460b817fdb24f9d417962a37ad0ee060d3793e5e05e666da1d7"
        new_archive = "3139fcec8a82360617c4bb9fc669953c1d93f35514e8faa0f2b2706b8833f81c"
        p = plan(tag="a721aa4", manifestDigest=new_digest, archiveSha256=new_archive)
        transfer = gp.check_plan(p, PSHA)["transfer"]
        self.assertEqual(transfer["stagedTag"], f"{SRC}/{REPO}:a721aa4")
        self.assertEqual(transfer["source"], f"{SRC}/{REPO}@{new_digest}")
        self.assertEqual(transfer["destination"], f"{DST}/{REPO}:a721aa4")
        previous = {
            "tag": "05c6c74",
            "manifestDigest": "sha256:7ba699b66c5f6ba6f3c754cef8f92902f66e755c3865408b22a8e65033886195",
            "archiveSha256": "ba46818f73d3ff6ca1b386419b4bb4183c2e6437f326a1a9a8a6d23a3eb19fcd",
        }
        for key, value in previous.items():
            with self.subTest(key=key), self.assertRaisesRegex(gp.Hold, key):
                gp.check_plan(p | {key: value}, PSHA)

    def test_happy_plan_lists_exact_scope_and_stays_under_the_cost_cap(self):
        out = gp.check_plan(plan(), PSHA)
        self.assertFalse(out["writesAuthorized"])
        self.assertEqual(out["transfer"]["destination"], f"{DST}/{REPO}:{TAG}")
        self.assertEqual(out["transfer"]["source"], f"{SRC}/{REPO}@{gp.PINNED['manifestDigest']}")
        self.assertEqual([t["actions"] for t in out["stagingTokens"]], [
            [f"repositories/{REPO}/content/read", f"repositories/{REPO}/content/write"],
            [f"repositories/{REPO}/content/read"],
            ["repositories/v43/gateway-publisher/content/read", "repositories/v43/gateway-publisher/content/write"],
            ["repositories/v43/gateway-publisher/content/read"]])
        self.assertEqual(out["destinationGrant"]["conditionRepositories"], [REPO])
        self.assertLess(out["costBoundUsd"]["total"], 0.20)

    def test_start_request_is_exact_json_not_bodyless_or_a_template_override(self):
        scope = plan()
        out = gp.check_plan(scope, PSHA)
        request = out["startRequest"]
        # The ARM start returned 415 when the media type was left implicit.
        # Inspect the plan only: this test has no operator transport.
        self.assertEqual(request, {
            "method": "POST",
            "url": f"https://management.azure.com/subscriptions/{scope['subscriptionId']}"
                   f"/resourceGroups/rg-textvideo-r4-window/providers/Microsoft.App/jobs/"
                   f"job-v43-gwpub-{scope['runId']}/start?api-version=2025-01-01",
            "headers": {"Content-Type": "application/json"},
            "bodyUtf8": "{}",
        })
        self.assertEqual(request["bodyUtf8"].encode("utf-8"), b"{}")
        self.assertIs(out["writesAuthorized"], False)

    def test_changed_scope_in_the_plan_holds(self):
        for change in ({"destinationRegistry": "acrother12345"}, {"stagingRegistry": "acrother12345"},
                       {"repository": "v43/other"}, {"tag": "latest"},
                       {"manifestDigest": "sha256:" + "4253c649" + "0" * 56}, {"archiveSha256": "0" * 64},
                       {"environment": "cae-other"}, {"windowResourceGroup": "rg-other"}, {"location": "westus"},
                       {"helperDigest": None}, {"helperDigest": gp.PINNED["manifestDigest"]}, {"soleWriter": " "},
                       {"extra": 1}):
            with self.subTest(change=change):
                with self.assertRaises(gp.Hold):
                    gp.check_plan(plan(**change), PSHA)

    def test_deployed_job_must_be_exactly_the_planned_job(self):
        self.assertEqual(gp.verify_job(plan(), PSHA, job_readback())["status"], "job_matches_plan")
        bad = {"properties.configuration.replicaRetryLimit": 1, "properties.configuration.replicaTimeout": 1800,
               "properties.configuration.manualTriggerConfig.parallelism": 2,
               "properties.configuration.triggerType": "Schedule",
               "properties.template.containers.0.image": f"{SRC}/v43/gateway-publisher:latest",
               "properties.template.containers.0.command": ["/bin/sh"],
               "properties.template.containers.0.resources.memory": "2Gi",
               "properties.environmentId": "/subscriptions/x/resourceGroups/y/providers/Microsoft.App/managedEnvironments/z",
               # access-bearing configuration
               "properties.configuration.registries.0.username": f"v43gw-{RUN}-upload",
               "properties.configuration.registries.0.server": "acrother12345.azurecr.io",
               "properties.configuration.registries.0.passwordSecretRef": "gw-source-read",
               "properties.configuration.registries.0.identity": "system",
               "properties.configuration.identitySettings.0.lifecycle": "All",
               "properties.configuration.identitySettings.0.identity": "/other",
               "properties.configuration.secrets": [{"name": "gw-tool-pull"}, {"name": "gw-source-read"},
                                                    {"name": "extra"}],
               "properties.template.volumes.0.secrets": [{"secretRef": "gw-tool-pull", "path": "source"}],
               "properties.template.volumes.0.storageType": "AzureFile",
               "properties.template.containers.0.volumeMounts": [{"volumeName": "source-auth", "mountPath": "/"}],
               "properties.template.containers.0.env": [{"name": "AZURE_CLIENT_ID", "secretRef": "gw-source-read"}],
               "properties.template.initContainers": [{"image": "x"}],
               "properties.workloadProfileName": "D4",
               "location": "westus"}
        for path, value in bad.items():
            with self.subTest(path=path):
                with self.assertRaises(gp.Hold):
                    gp.verify_job(plan(), PSHA, job_readback(**{path: value}))
        args = job_readback()["properties"]["template"]["containers"][0]["args"]
        for i in range(len(args)):
            with self.subTest(arg=i):
                changed = list(args)
                changed[i] = changed[i] + "x"
                with self.assertRaises(gp.Hold):
                    gp.verify_job(plan(), PSHA, job_readback(**{"properties.template.containers.0.args": changed}))


class GatewayReceipt(unittest.TestCase):
    def receipt(self, **over):
        return {"schema": "v43-gateway-publish-receipt/1", "planSha256": PSHA, "jobName": JOB,
                "executionName": EXECUTION, "repository": REPO, "tag": TAG,
                "manifestDigest": gp.PINNED["manifestDigest"], "sourceManifestDigest": gp.PINNED["manifestDigest"],
                "destinationBefore": "absent", "destinationManifestDigest": gp.PINNED["manifestDigest"],
                "copyAttempted": True, "outcome": "copied_verified", "retryAuthorized": False,
                "overwriteAuthorized": False, "terminal": "completed"} | over

    def executions(self, *names, status="Succeeded"):
        job = gp.check_plan(plan(), PSHA)["resources"]["job"]
        return {"value": [{"id": f"{job}/executions/{n}", "name": n, "properties": {"status": status}}
                          for n in names]}

    def test_receipt_ties_the_manifest_to_the_one_execution(self):
        out = gp.verify_receipt(plan(), PSHA, self.receipt(), self.executions(EXECUTION))
        self.assertEqual((out["status"], out["executionName"]), ("verified", EXECUTION))

    def test_receipt_mismatches_and_second_executions_hold(self):
        for receipt, executions in (
                (self.receipt(), self.executions(EXECUTION, EXECUTION + "b")),   # a retry or a second start
                (self.receipt(), self.executions()),
                (self.receipt(), {**self.executions(EXECUTION), "nextLink": "https://next"}),
                (self.receipt(executionName=JOB + "-other"), self.executions(EXECUTION)),
                (self.receipt(planSha256="0" * 64), self.executions(EXECUTION)),
                (self.receipt(destinationManifestDigest="sha256:" + "0" * 64), self.executions(EXECUTION)),
                (self.receipt(retryAuthorized=True), self.executions(EXECUTION)),
                (self.receipt(), self.executions(EXECUTION, status="Failed"))):
            with self.subTest(receipt=receipt.get("executionName"), n=len(executions.get("value", []))):
                with self.assertRaises(gp.Hold):
                    gp.verify_receipt(plan(), PSHA, receipt, executions)

    def test_a_held_publisher_is_reported_as_held_not_verified(self):
        r = self.receipt(terminal="held", outcome="held", reason="destination_absence_not_proven",
                         destinationManifestDigest=None, copyAttempted=False)
        out = gp.verify_receipt(plan(), PSHA, r, self.executions(EXECUTION, status="Failed"))
        self.assertEqual((out["status"], out["copyAttempted"]), ("held_by_publisher", False))

    def closeout(self, tag=gp.PINNED["manifestDigest"]):
        want = gp.check_plan(plan(), PSHA)
        return {"tokens": {t["id"]: {"status": "disabled"} for t in want["stagingTokens"]},
                "destinationGrant": {"id": want["destinationGrant"]["id"], "status": 404,
                                     "code": "RoleAssignmentNotFound"},
                "destinationTagDigest": tag}

    def test_closeout_after_success(self):
        good = self.closeout()
        out = gp.verify_closeout(plan(), PSHA, self.receipt(), good)
        self.assertEqual((out["status"], out["stagingArtifactsDeleted"]), ("closed", False))
        first = next(iter(good["tokens"]))
        for bad in ({**good, "tokens": {**good["tokens"], first: {"status": "enabled"}}},
                    {**good, "tokens": {first: {"status": "disabled"}}},
                    {**good, "destinationGrant": {**good["destinationGrant"], "status": 200}},
                    {**good, "destinationTagDigest": None}, {**good, "destinationTagDigest": "absent"}):
            with self.subTest():
                with self.assertRaises(gp.Hold):
                    gp.verify_closeout(plan(), PSHA, self.receipt(), bad)
        with self.assertRaises(gp.Hold):
            gp.verify_closeout(plan(), PSHA, self.receipt(planSha256="0" * 64), good)

    def test_closeout_after_failure_records_the_observed_tag(self):
        held = self.receipt(terminal="held", outcome="uncertain", reason="destination_read_back_differs",
                            destinationManifestDigest=None)
        for tag in ("absent", "unknown", "sha256:" + "0" * 64, gp.PINNED["manifestDigest"]):
            with self.subTest(tag=tag):
                out = gp.verify_closeout(plan(), PSHA, held, self.closeout(tag))
                self.assertEqual((out["status"], out["destinationTagObserved"], out["publishVerified"]),
                                 ("closed_after_hold", tag, False))
        with self.assertRaises(gp.Hold):
            gp.verify_closeout(plan(), PSHA, held, self.closeout(None))

    def test_closeout_when_the_run_printed_no_receipt(self):
        marker = {"schema": "v43-gateway-publish-no-receipt/1", "planSha256": PSHA, "noReceipt": True}
        out = gp.verify_closeout(plan(), PSHA, marker, self.closeout("unknown"))
        self.assertEqual((out["status"], out["publishVerified"]), ("closed_after_hold", False))
        for bad in ({**marker, "planSha256": "0" * 64}, {**marker, "outcome": "copied_verified"},
                    {**self.receipt(), "noReceipt": True}):
            with self.subTest(bad=sorted(bad)):
                with self.assertRaises(gp.Hold):
                    gp.verify_closeout(plan(), PSHA, bad, self.closeout())

    def test_receipt_fields_must_agree_with_its_outcome(self):
        for r in (self.receipt(copyAttempted=False), self.receipt(destinationBefore="present_matching"),
                  self.receipt(outcome="already_present_verified_no_write"),
                  self.receipt(outcome="already_present_verified_no_write", copyAttempted=True,
                               destinationBefore="present_matching")):
            with self.subTest(r=(r["outcome"], r["copyAttempted"], r["destinationBefore"])):
                with self.assertRaises(gp.Hold):
                    gp.verify_receipt(plan(), PSHA, r, self.executions(EXECUTION))
        ok = self.receipt(outcome="already_present_verified_no_write", copyAttempted=False,
                          destinationBefore="present_matching")
        self.assertEqual(gp.verify_receipt(plan(), PSHA, ok, self.executions(EXECUTION))["status"], "verified")
        held = self.receipt(terminal="held", outcome="held", reason="x", destinationManifestDigest=None)
        with self.assertRaises(gp.Hold):   # held receipt but execution says Succeeded
            gp.verify_receipt(plan(), PSHA, held, self.executions(EXECUTION))

    def test_destination_registry_must_be_abac_private_and_closed(self):
        want = gp.check_plan(plan(), PSHA)
        good = {"id": want["resources"]["destinationRegistry"], "properties": dict(gp.REGISTRY_PROPERTIES)}
        self.assertEqual(gp.verify_registry(plan(), PSHA, good)["status"], "registry_settings_match")
        for key, value in (("roleAssignmentMode", "LegacyRegistryPermissions"), ("publicNetworkAccess", "Enabled"),
                           ("adminUserEnabled", True), ("anonymousPullEnabled", True),
                           ("networkRuleBypassOptions", "AzureServices"), ("adminUserEnabled", "false")):
            with self.subTest(key=key, value=value):
                with self.assertRaises(gp.Hold):
                    gp.verify_registry(plan(), PSHA, {**good, "properties": {**good["properties"], key: value}})
        with self.assertRaises(gp.Hold):
            gp.verify_registry(plan(), PSHA, {**good, "id": good["id"].replace("acrv437", "acrxxxx")})


class GatewayLayout(unittest.TestCase):
    def archive(self, directory, tamper=False, wrong_size=False):
        layers = [b"layer-one", b"layer-two"]
        config = json.dumps({"architecture": "amd64", "os": "linux"}).encode()
        desc = lambda data, mt: {"mediaType": mt, "digest": "sha256:" + hashlib.sha256(data).hexdigest(),  # noqa: E731
                                 "size": len(data)}
        manifest = json.dumps({"schemaVersion": 2, "mediaType": gp.MANIFEST,
                               "config": desc(config, "application/vnd.oci.image.config.v1+json"),
                               "layers": [desc(x, "application/vnd.oci.image.layer.v1.tar+gzip") for x in layers]
                               })
        if wrong_size:
            manifest = manifest.replace('"size": 9}', '"size": 10}', 1)
        manifest = manifest.encode()
        attestation = b'{"attestation": true}'
        path = Path(directory) / "image.docker.tar"
        with tarfile.open(path, "w") as tar:
            for data in [manifest, config, attestation, *layers]:
                info = tarfile.TarInfo("blobs/sha256/" + hashlib.sha256(data).hexdigest())
                body = b"layer-XXX" if tamper and data == layers[1] else data   # same length, wrong bytes
                info.size = len(body)
                tar.addfile(info, io.BytesIO(body))
        return path, "sha256:" + hashlib.sha256(manifest).hexdigest(), manifest

    def test_layout_copies_the_manifest_bytes_exactly_and_nothing_else(self):
        with tempfile.TemporaryDirectory() as d:
            path, digest, manifest = self.archive(d)
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            with mock.patch.dict(gp.PINNED, {"archiveSha256": sha, "manifestDigest": digest}):
                out = gp.stage_layout(str(path), sha, digest, str(Path(d) / "layout"))
                blobs = sorted(p.name for p in (Path(d) / "layout/blobs/sha256").iterdir())
                self.assertEqual(out["blobs"], 4)
                self.assertEqual((Path(d) / "layout/blobs/sha256" / digest[7:]).read_bytes(), manifest)
                self.assertNotIn(hashlib.sha256(b'{"attestation": true}').hexdigest(), blobs)
                index = json.loads((Path(d) / "layout/index.json").read_text())
                self.assertEqual([m["digest"] for m in index["manifests"]], [digest])
                with self.assertRaises(gp.Hold):   # never into an existing directory
                    gp.stage_layout(str(path), sha, digest, str(Path(d) / "layout"))

    def test_layout_holds_on_wrong_archive_digest_or_corrupt_blob(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(gp.Hold):
                gp.stage_layout(str(Path(d) / "x.tar"), "0" * 64, gp.PINNED["manifestDigest"], str(Path(d) / "o"))
            for n, kind in enumerate(({"tamper": True}, {"wrong_size": True})):
                sub = Path(d) / f"case{n}"
                sub.mkdir()
                path, digest, _ = self.archive(sub, **kind)
                sha = hashlib.sha256(path.read_bytes()).hexdigest()
                with mock.patch.dict(gp.PINNED, {"archiveSha256": sha, "manifestDigest": digest}):
                    with self.assertRaisesRegex(gp.Hold, "corrupt" if "tamper" in kind else "size"):
                        gp.stage_layout(str(path), sha, digest, str(sub / "o"))


class GatewayTemplates(unittest.TestCase):
    INFRA = Path(__file__).resolve().parents[1] / "infra"

    def code(self, name):
        return "\n".join(l for l in (self.INFRA / name).read_text().splitlines() if not l.lstrip().startswith("//"))

    def test_job_template_is_one_bounded_manual_run_with_no_retry(self):
        job = self.code("v43-gateway-publisher-job.bicep")
        for needle in ("triggerType: 'Manual'", "manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }",
                       "replicaTimeout: 900", "replicaRetryLimit: 0", "resources: { cpu: json('0.5'), memory: '1Gi' }",
                       "name: 'cae-textvideo-priv'", "existing = {", "'gateway'",
                       "image: '${sourceServer}/v43/gateway-publisher@sha256:${helperDigestHex}'",
                       "var jobName = 'job-v43-gwpub-${runId}'", "param stagePublisher bool = false"):
            self.assertIn(needle, job)
        for banned in ("scheduleTriggerConfig", "eventTriggerConfig", ":latest", "adminUser", "publicNetworkAccess",
                       "roleAssignments", "Microsoft.App/managedEnvironments@2024-03-01' = "):
            self.assertNotIn(banned, job)

    def test_destination_grant_is_one_repository_and_changes_no_registry_setting(self):
        access = self.code("v43-gateway-publisher-access.bicep")
        cond = re.search(r"var condition = '(.*)'\n", access).group(1).replace("\\'", "'")
        self.assertEqual(cond.replace("${gatewayRepo}", REPO), re.sub(r"\s+", " ", (
            "((!(ActionMatches{'Microsoft.ContainerRegistry/registries/repositories/content/read'}) AND "
            "!(ActionMatches{'Microsoft.ContainerRegistry/registries/repositories/metadata/read'}) AND "
            "!(ActionMatches{'Microsoft.ContainerRegistry/registries/repositories/content/write'}) AND "
            "!(ActionMatches{'Microsoft.ContainerRegistry/registries/repositories/metadata/write'})) OR "
            f"(@Request[Microsoft.ContainerRegistry/registries/repositories:name] StringEqualsIgnoreCase '{REPO}'))")))
        self.assertIn("var gatewayRepo = 'v43/studio-owner-gateway'", access)
        self.assertIn(f"var writerRole = '{gp.WRITER_ROLE}'", access)
        self.assertIn("scope: registry", access)
        self.assertEqual(access.count("Microsoft.Authorization/roleAssignments"), 1)
        for banned in ("publicNetworkAccess", "adminUserEnabled", "anonymousPull", "networkRuleSet",
                       "AcrPush", "8311e382-0749-4cb8-b61a-304f252e45ec", "registries@2025-11-01' = "):
            self.assertNotIn(banned, access)

    def test_staging_tokens_match_the_planner_and_start_disabled(self):
        tokens = self.code("v43-gateway-staging-tokens.bicep")
        self.assertIn("status: 'disabled'", tokens)
        self.assertIn("resourceGroup().name == 'rg-textvideo-dev'", tokens)
        found = re.findall(r"suffix: '([a-z-]+)'\n\s+actions: \[([^\]]*)\]", tokens)
        expand = {"${gateway}": "repositories/v43/studio-owner-gateway",
                  "${helper}": "repositories/v43/gateway-publisher"}
        got = {}
        for suffix, actions in found:
            items = [a.strip().strip("'") for a in actions.split(",")]
            for k, v in expand.items():
                items = [i.replace(k, v) for i in items]
            got[suffix] = items
        self.assertEqual(got, {k: [f"repositories/{repo}/{a}" for a in acts] for k, (repo, acts) in gp.TOKENS.items()})


if __name__ == "__main__":
    unittest.main()
