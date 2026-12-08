import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from v43_private_entrypoint import FILES, verify_package


HERE = Path(__file__).resolve().parents[2]


def packaged(root):
    for name in FILES:
        source = HERE / "v43_private_probe" / name
        shutil.copyfile(source, root / name)
    manifest = "".join(
        f"{hashlib.sha256((root / name).read_bytes()).hexdigest()}  {name}\n"
        for name in sorted(FILES)
    ).encode("ascii")
    (root / "SHA256SUMS").write_bytes(manifest)
    return hashlib.sha256(manifest).hexdigest()


class EntrypointTests(unittest.TestCase):
    def test_exact_manifest_and_payload_are_required(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            digest = packaged(root)
            self.assertTrue(verify_package(digest, root))
            self.assertFalse(verify_package("1" * 64, root))
            (root / "extra.py").touch()
            self.assertFalse(verify_package(digest, root))
            (root / "extra.py").unlink()
            (root / "v43_private_native.py").write_bytes(b"tampered")
            self.assertFalse(verify_package(digest, root))

    def test_real_command_holds_without_an_approved_named_job(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            digest = packaged(root)
            for env in ({}, {"V43_CAPTURE_ENABLED": "true", "V43_CAPTURE_PACKAGE_SHA256": digest}):
                result = subprocess.run(
                    [sys.executable, "-I", "-B", str(root / "v43_private_entrypoint.py")],
                    env=env, capture_output=True, timeout=8, text=True,
                )
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertEqual(result.stderr.strip(), "HOLD: approved private-path capture did not complete")
