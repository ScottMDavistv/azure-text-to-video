import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from test_v43_oci_pin import HEAD, make_image
from v43_image_chain import ROLES, assemble_release, verify_artifact_pins
from v43_oci_pin import inspect_archive
from v43_restore_gate import RestoreHeld


def raw(obj):
    return json.dumps(obj).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


class TestReleaseArchives(unittest.TestCase):
    def fixture(self, folder):
        pins, expected = {}, {}
        for role in ROLES:
            root = Path(folder)
            archive = root / (role + ".oci.tar")
            manifest, config = make_image(archive, payload=role.encode())
            oci = raw(inspect_archive(archive, commit=HEAD))
            (root / (role + ".oci.json")).write_bytes(oci)
            smoke = b"" if role == "api" else b"PASS\n"
            tested = (config + "\n").encode()
            (root / (role + "-tested-id.txt")).write_bytes(tested)
            (root / (role + "-smoke.txt")).write_bytes(smoke)
            pins[role] = {"directory": folder, "sourceCommit": HEAD, "archiveSha256": sha(archive.read_bytes()),
                          "smokeSha256": sha(smoke), "testedIdSha256": sha(tested)}
            expected[role] = manifest
        return pins, expected

    def test_rehashes_all_archives_and_keeps_the_exact_full_receipts(self):
        with TemporaryDirectory() as folder:
            pins, expected = self.fixture(folder)
            release = assemble_release(b"{}", raw(pins))
            self.assertEqual(verify_artifact_pins(release), expected)
            self.assertEqual(release["accessSha256"], sha(b"{}"))
            self.assertEqual(release["imageArtifacts"]["api"]["oci"]["sourceCommit"], HEAD)
            for mutation in (
                lambda r: r["workloadDigests"].update(api=r["publisherImageDigest"]),
                lambda r: r["imageArtifacts"].pop("worker"),
                lambda r: r["imageArtifacts"]["api"].update(testedImageId=r["publisherImageDigest"]),
            ):
                clone = json.loads(raw(release))
                mutation(clone)
                with self.assertRaises(RestoreHeld):
                    verify_artifact_pins(clone)

    def test_assembler_refuses_changed_archive_receipt_or_smoke(self):
        for suffix, content in (
            (".oci.tar", b"other bytes"),
            (".oci.json", b"{}"),
            ("-tested-id.txt", b"not the tested ID\n"),
            ("-smoke.txt", b"not the saved smoke\n"),
        ):
            with self.subTest(suffix=suffix), TemporaryDirectory() as folder:
                pins, _ = self.fixture(folder)
                (Path(folder) / ("worker" + suffix)).write_bytes(content)
                with self.assertRaises(RestoreHeld):
                    assemble_release(b"{}", raw(pins))


class TestExecutionImage(unittest.TestCase):
    def test_exact_named_execution_and_template_image(self):
        from datetime import datetime, timezone

        from v43_image_chain import verify_synthetic_execution_image
        from test_v43_publisher_rehearsal import TestPublisherRehearsal
        from v43_publisher_access import plan_publisher_access

        fixture = TestPublisherRehearsal()
        fixture.setUp()
        access = plan_publisher_access(fixture.target, fixture.access)
        registry = access["registryId"].rsplit("/", 1)[-1] + ".azurecr.io"
        job = access["registryId"].split("/providers/", 1)[0] + "/providers/Microsoft.App/jobs/caj-textvideo-synthetic-priv"
        wanted = registry + "/" + access["stagingRepositories"]["worker"] + "@" + fixture.pins["worker"]
        eid = job + "/executions/test-once"
        captured = {"id": eid, "properties": {"status": "Succeeded", "startTime": "2026-12-06T15:00:20Z",
                    "endTime": "2026-12-06T15:00:30Z", "template": {
                        "containers": [{"name": "synthetic-worker", "image": wanted}]}}}
        kwargs = {"access_plan": access, "release": json.loads(fixture.release), "execution_id": eid,
                  "dispatched_at": "2026-12-06T15:00:19Z", "observed_at": "2026-12-06T15:00:32Z",
                  "now": datetime(2026, 12, 6, 15, 1, tzinfo=timezone.utc), "cutoff": "2026-12-06T15:02:00Z"}
        self.assertEqual(verify_synthetic_execution_image(execution_raw=raw(captured), **kwargs)["expectedImage"], wanted)
        captured["properties"]["template"]["containers"][0]["image"] = wanted.replace(
            fixture.pins["worker"], fixture.pins["api"])
        with self.assertRaisesRegex(RestoreHeld, "actual worker execution"):
            verify_synthetic_execution_image(execution_raw=raw(captured), **kwargs)
