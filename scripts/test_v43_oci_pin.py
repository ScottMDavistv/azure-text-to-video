from copy import deepcopy
import gzip
import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v43_oci_pin import ImageHeld, inspect_archive

HEAD = "a" * 40

def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def make_image(path, *, variant=None, payload=b"deterministic test bytes"):
    files = {}
    def blob(data, media_type):
        if not isinstance(data, bytes):
            data = json.dumps(data, separators=(",", ":")).encode()
        sha = digest(data)
        files["blobs/sha256/" + sha[7:]] = data
        return {"digest": sha, "size": len(data), "mediaType": media_type}

    layer = payload
    packed = gzip.compress(layer, mtime=0)
    layer_desc = blob(packed, "application/vnd.oci.image.layer.v1.tar+gzip")
    cfg = blob({"architecture": "arm64" if variant == "arch" else "amd64", "os": "linux",
                "config": {"Labels": {"org.opencontainers.image.revision": HEAD}},
                "rootfs": {"type": "layers", "diff_ids": [digest(b"other" if variant == "diff-id" else layer)]}},
               "application/vnd.oci.image.config.v1+json")
    image = blob({"schemaVersion": 2, "config": cfg, "layers": [layer_desc]},
                 "application/vnd.oci.image.manifest.v1+json")
    if variant == "corrupt":
        files["blobs/sha256/" + layer_desc["digest"][7:]] = b"z" * len(packed)
    if variant == "size":
        image = deepcopy(image)
        image["size"] += 1
    top = [image, image] if variant == "duplicate-image" else [image]
    files.update({"index.json": json.dumps({"schemaVersion": 2, "manifests": top}).encode(),
                  "oci-layout": b'{"imageLayoutVersion":"1.0.0"}'})
    with tarfile.open(path, "w") as tar:
        for name, data in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            tar.addfile(entry, io.BytesIO(data))
    return image["digest"], cfg["digest"]


class TestImageArchive(unittest.TestCase):
    def test_single_archive_has_exact_runnable_manifest_config_and_layers(self):
        with tempfile.TemporaryDirectory() as d:
            tar = Path(d) / "image.tar"
            manifest, cfg = make_image(tar)
            report = inspect_archive(tar, commit=HEAD)
            self.assertEqual(report["manifestDigest"], manifest)
            self.assertEqual(report["configDigest"], cfg)
            self.assertEqual(report["status"], "local_oci_verified_not_pushed")
            self.assertEqual(len(report["diffIds"]), 1)
            with self.assertRaises(ImageHeld):
                inspect_archive(tar, commit="b" * 40)

    def test_disagreement_between_layers_and_config_or_descriptor_holds(self):
        with tempfile.TemporaryDirectory() as d:
            tar = Path(d) / "image.tar"
            for variant in ("arch", "diff-id", "corrupt", "size", "duplicate-image"):
                with self.subTest(variant=variant), self.assertRaises(ImageHeld):
                    make_image(tar, variant=variant)
                    inspect_archive(tar, commit=HEAD)
