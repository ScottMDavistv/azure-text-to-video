from copy import deepcopy
import unittest
from unittest.mock import Mock

from test_v43_publisher_access import raw
import test_v43_publisher_access
from v43_publisher_rehearsal import publisher_startup_expectations, verify_publisher_rehearsal
from v43_restore_gate import RestoreHeld
import hashlib


class TestPublisherRehearsal(unittest.TestCase):
    def setUp(self):
        data = test_v43_publisher_access.TestPublisherAccess()
        data.setUp()
        self.target, self.access = data.target, raw(data.plan)
        self.pins = {"api": "sha256:" + "a"*64, "worker": "sha256:" + "b"*64}
        pins = self.pins | {"publisher": "sha256:" + "c" * 64}
        records = {r: {"archiveSha256": str(i + 1) * 64, "smokeSha256": "a" * 64,
                       "testedImageId": digest,
                       "oci": {"status": "local_oci_verified_not_pushed", "sourceCommit": "a" * 40,
                               "imageIndexDigest": None, "archiveIndexSha256": "sha256:" + "1" * 64,
                               "manifestDigest": digest, "configDigest": "sha256:" + "2" * 64,
                               "compressedLayerDigests": ["sha256:" + "3" * 64],
                               "diffIds": ["sha256:" + "4" * 64]}}
                   for i, (r, digest) in enumerate(pins.items())}
        self.release = raw({"accessSha256": hashlib.sha256(self.access).hexdigest(),
                            "publisherImageDigest": "sha256:" + "c"*64, "workloadDigests": self.pins, "imageArtifacts": records})
        self.startup = publisher_startup_expectations(self.target, self.access, self.release)

    def scenario(self, failure=None):
        copy = Mock()
        for role in ("api", "worker"):
            copy(role)
            if role == failure:
                break
        attempts = []
        for call in copy.call_args_list:
            role = call.args[0]
            attempts.append({"role": role, "sourceManifestDigest": self.pins[role],
                             "destinationManifestDigest": None if role == failure else self.pins[role],
                             "outcome": "uncertain" if role == failure else "verified"})
        return {"startup": deepcopy(self.startup), "copyAttempts": attempts,
                "terminal": "held" if failure else "completed"}

    def verify(self, report):
        return verify_publisher_rehearsal(self.target, self.access, self.release, raw(report))

    def test_startup_uses_only_scoped_nonsecret_references_and_two_matching_images(self):
        self.assertNotEqual(self.startup["bootstrapCredential"]["secretRef"],
                            self.startup["sourceCredential"]["secretRef"])
        self.assertTrue(self.startup["bootstrapImage"].startswith("devstaging.azurecr.io/"))
        result = self.verify(self.scenario())
        self.assertEqual(result["verified"], ["api", "worker"])
        self.assertFalse(result["intakeAuthorized"])

    def test_each_copy_failure_stops_without_authorizing_retry(self):
        for failed, expected in (("api", []), ("worker", ["api"])):
            with self.subTest(failed=failed):
                result = self.verify(self.scenario(failed))
                self.assertEqual(result["status"], "copy_rehearsal_held")
                self.assertEqual(result["verified"], expected)
                self.assertEqual(result["failedRole"], failed)
                self.assertFalse(result["retryAuthorized"])

    def test_rejects_startup_overrides_public_access_inline_or_shared_secrets(self):
        for change in ({"parallelism": True}, {"replicaRetryLimit": 1}, {"startOverrides": True},
                       {"publicIngress": True}, {"inlineSecrets": True},
                       {"sourceCredential": self.startup["sourceCredential"] | {"secretRef": "staging-tool-pull"}},
                       {"bootstrapCredential": self.startup["bootstrapCredential"] | {"mountedInRunner": True}},
                       {"destinationCredential": self.startup["destinationCredential"] | {"mode": "legacy-key"}}):
            with self.subTest(change=change), self.assertRaises(RestoreHeld):
                report = self.scenario()
                report["startup"].update(change)
                self.verify(report)

    def test_rejects_duplicate_attempt_and_mismatched_digest_claimed_completed(self):
        report = self.scenario("api")
        report["copyAttempts"].append(self.scenario()["copyAttempts"][1])
        with self.assertRaises(RestoreHeld):
            self.verify(report)
        report = self.scenario()
        report["copyAttempts"][1]["destinationManifestDigest"] = self.pins["api"]
        with self.assertRaises(RestoreHeld):
            self.verify(report)
