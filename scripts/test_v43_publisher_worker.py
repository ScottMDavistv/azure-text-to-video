import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import unittest

from v43_publisher_worker import publish

NOW = datetime(2026, 12, 6, 15, tzinfo=timezone.utc)
RUN = "0123456789ab"
SRC = "devstaging.azurecr.io"
DST = "privatea18.azurecr.io"
BOGUS_SECRET = "masked-fixture-only"


class TestPublisherWorker(unittest.TestCase):
    def setUp(self):
        self.manifests = {
            role: json.dumps({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
                              "config": {"digest": "sha256:" + "c"*64}, "layers": [{"fixture": role}]}).encode()
            for role in ("api", "worker")
        }
        self.pins = {k: "sha256:" + hashlib.sha256(v).hexdigest() for k, v in self.manifests.items()}
        self.args = argparse.Namespace(run_id=RUN, release_sha256="d"*64, source_server=SRC,
                                       destination_server=DST, api_digest=self.pins["api"],
                                       worker_digest=self.pins["worker"], source_authfile="/run/publisher/source",
                                       stop_forward_at_utc="2026-12-06T15:06:00Z")
        self.auth = json.dumps({"auths": {SRC: {"auth": base64.b64encode(
            f"a18-{RUN}-workload-read:{BOGUS_SECRET}".encode()).decode()}}}).encode()
        self.calls = []
        self.fault = None
        self.exchanges = 0

    def swap(self, host, principal, cutoff, clock):
        self.exchanges += 1
        self.assertEqual(host, DST)
        return BOGUS_SECRET + "-refresh"

    def fake(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        self.assertEqual(argv[0], "/usr/bin/skopeo")
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertNotIn(BOGUS_SECRET, repr(argv) + repr(kwargs))
        self.assertLessEqual(kwargs["timeout"], 360)
        ref = argv[-1]
        role = ref.rsplit("/", 1)[-1].split("@")[0]
        self.assertTrue(ref.endswith("@" + self.pins[role]))
        if argv[1] == "copy":
            self.assertIn("--preserve-digests", argv)
            self.assertEqual(argv[argv.index("--retry-times") + 1], "0")
            self.assertIn(f"{SRC}/v43/{RUN}/{role}@", argv[-2])
            self.assertIn(f"{DST}/v43/{RUN}/{role}@", argv[-1])
            for flag in ("--src-authfile", "--dest-authfile"):
                authfile = Path(argv[argv.index(flag) + 1])
                self.assertEqual(authfile.stat().st_mode & 0o777, 0o600)
            if self.fault == f"{role}-copy":
                raise subprocess.CalledProcessError(1, argv, stderr=BOGUS_SECRET)
            return subprocess.CompletedProcess(argv, 0)
        if self.fault in {f"{role}-source", f"{role}-destination"} and (
                (SRC in ref) == self.fault.endswith("source")):
            return subprocess.CompletedProcess(argv, 0, stdout=b"Mismatched")
        return subprocess.CompletedProcess(argv, 0, stdout=self.manifests[role])

    def execute(self, **opts):
        return publish(self.args, **({"run": self.fake, "exchange": self.swap, "read_auth": lambda _: self.auth,
                                       "private_peers": lambda _: True, "clock": lambda: NOW} | opts))

    def test_raw_manifest_bytes_verified_on_both_sides_and_secrets_removed(self):
        result = self.execute()
        self.assertEqual(result["terminal"], "completed")
        self.assertEqual([row["outcome"] for row in result["attempts"]], ["verified", "verified"])
        self.assertEqual([argv[1] for argv, _ in self.calls], ["inspect", "copy", "inspect"] * 2)
        self.assertEqual(self.exchanges, 1)
        self.assertFalse(Path(self.calls[0][1]["env"]["HOME"]).exists())
        self.assertNotIn(BOGUS_SECRET, repr(result))
        self.assertFalse(result["intakeAuthorized"])

    def test_no_attempt_for_expired_public_or_unscoped_auth(self):
        for opts in ({"clock": lambda: NOW.replace(hour=16)}, {"private_peers": lambda _: False},
                     {"read_auth": lambda _: self.auth.replace(SRC.encode(), DST.encode())}):
            with self.subTest(opts=opts):
                result = self.execute(**opts)
                self.assertEqual(result["terminal"], "held")
                self.assertFalse(result["anyCopyAttempted"])
        self.assertEqual(self.exchanges, 0)
        self.assertEqual(self.calls, [])

    def test_partial_or_uncertain_never_repeated_and_is_not_a_pass(self):
        for fault, count, roles in (("api-source", 0, ["api"]), ("api-copy", 1, ["api"]),
                                    ("api-destination", 1, ["api"]), ("worker-copy", 2, ["api", "worker"]),
                                    ("worker-destination", 2, ["api", "worker"])):
            with self.subTest(fault=fault):
                self.calls.clear()
                self.fault = fault
                result = self.execute()
                self.assertEqual(result["terminal"], "held")
                self.assertFalse(result["retryAuthorized"])
                self.assertEqual([row["role"] for row in result["attempts"]], roles)
                self.assertEqual(sum(argv[1] == "copy" for argv, _ in self.calls), count)
                self.assertEqual(result["anyCopyAttempted"], count != 0)
                self.assertNotIn(BOGUS_SECRET, repr(result))
                if len(roles) == 2:
                    self.assertEqual(result["attempts"][0]["outcome"], "verified")

    def test_rejects_arbitrary_host_mutable_ref_and_nonmounted_secret(self):
        originals = vars(self.args).copy()
        for change in ({"source_server": "example.invalid"}, {"destination_server": SRC},
                       {"api_digest": "latest"}, {"source_authfile": "/tmp/key"}):
            with self.subTest(change=change):
                self.args = argparse.Namespace(**(originals | change))
                result = self.execute()
                self.assertEqual(result["reason"], "invalid_pinned_run_configuration")
        self.assertEqual(self.calls, [])
