"""Read and hash a single-platform OCI archive. Never extract archive members."""
import argparse
import gzip
import hashlib
import json
import re
import tarfile
from pathlib import Path


class ImageHeld(ValueError):
    pass


_DIGEST = re.compile(r"sha256:[0-9a-f]{64}", re.ASCII)
_INDEX_TYPES = {"application/vnd.oci.image.index.v1+json", "application/vnd.docker.distribution.manifest.list.v2+json"}
_MANIFEST_TYPES = {"application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json"}
_CONFIG_TYPES = {"application/vnd.oci.image.config.v1+json", "application/vnd.docker.container.image.v1+json"}
_LAYER_TYPES = {"application/vnd.oci.image.layer.v1.tar+gzip", "application/vnd.docker.image.rootfs.diff.tar.gzip"}


def _object(pairs):
    obj = {}
    for name, value in pairs:
        if name in obj:
            raise ImageHeld("ambiguous OCI JSON")
        obj[name] = value
    return obj


def inspect_archive(path, *, commit):
    if not re.fullmatch(r"[0-9a-f]{40}", commit, re.ASCII):
        raise ImageHeld("source commit is not pinned")
    with tarfile.open(path, "r:") as tar:
        members = {}
        for member in tar:
            # BuildKit may prefix members with ./.
            name = member.name.removeprefix("./")
            if member.isdir():
                continue
            if (name not in {"oci-layout", "index.json", "manifest.json"} and
                    not re.fullmatch(r"blobs/sha256/[0-9a-f]{64}", name, re.ASCII)):
                raise ImageHeld("unexpected archive member")
            if not member.isfile() or name in members:
                raise ImageHeld("ambiguous or non-file archive member")
            members[name] = member

        def read(name, descriptor=None, *, parse=True):
            member = members.get(name)
            if member is None or (parse and member.size > 4 * 1024 * 1024):
                raise ImageHeld("missing or oversized OCI document")
            if descriptor is not None and (type(descriptor.get("size")) is not int or descriptor["size"] != member.size):
                raise ImageHeld("OCI descriptor size does not match the file")
            sha = hashlib.sha256()
            with tar.extractfile(member) as stream:
                if parse:
                    raw = stream.read()
                    sha.update(raw)
                else:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        sha.update(chunk)
            seen = "sha256:" + sha.hexdigest()
            if descriptor is not None and seen != descriptor["digest"]:
                raise ImageHeld("OCI descriptor digest mismatch")
            if not parse:
                return seen, None
            data = json.loads(raw, object_pairs_hook=_object)
            if type(data) is not dict:
                raise ImageHeld("malformed OCI document")
            return seen, data

        def item(desc, *, parse=True):
            if type(desc) is not dict or not isinstance(desc.get("digest"), str) or not _DIGEST.fullmatch(desc["digest"]):
                raise ImageHeld("bad OCI descriptor")
            return read("blobs/sha256/" + desc["digest"][7:], desc, parse=parse)

        def one_manifest(doc):
            images = doc.get("manifests")
            if doc.get("schemaVersion") != 2 or type(images) is not list or len(images) != 1:
                raise ImageHeld("expected exactly one image descriptor")
            [desc] = images
            if type(desc) is not dict or desc.get("annotations", {}).get("vnd.docker.reference.type"):
                raise ImageHeld("unexpected descriptor type")
            return desc

        outer_sha, outer = read("index.json")
        _, layout = read("oci-layout")
        if layout.get("imageLayoutVersion") != "1.0.0":
            raise ImageHeld("unsupported OCI layout")
        desc = one_manifest(outer)
        nested_sha = None
        if desc.get("mediaType") in _INDEX_TYPES:
            nested_sha, index = item(desc)
            desc = one_manifest(index)
        if desc.get("mediaType") not in _MANIFEST_TYPES:
            raise ImageHeld("missing runnable manifest")
        if desc.get("platform", {"os": "linux", "architecture": "amd64"}) != {"os": "linux", "architecture": "amd64"}:
            raise ImageHeld("manifest is not the exact linux/amd64 platform")
        manifest_sha, manifest = item(desc)
        if manifest.get("schemaVersion") != 2 or "subject" in manifest or "artifactType" in manifest:
            raise ImageHeld("invalid image manifest")
        config = manifest.get("config")
        if type(config) is not dict or config.get("mediaType") not in _CONFIG_TYPES:
            raise ImageHeld("unexpected image config media type")
        config_sha, cfg = item(config)
        conf = cfg.get("config") or {}
        if ((cfg.get("os"), cfg.get("architecture")) != ("linux", "amd64") or
                ((conf.get("Labels") or {}).get("org.opencontainers.image.revision") != commit)):
            raise ImageHeld("image architecture or source does not match")
        rootfs = cfg.get("rootfs") or {}
        layers = manifest.get("layers")
        diff_ids = rootfs.get("diff_ids")
        if (rootfs.get("type") != "layers" or type(layers) is not list or not layers or type(diff_ids) is not list or
                len(layers) != len(diff_ids) or any(not isinstance(x, str) or not _DIGEST.fullmatch(x) for x in diff_ids)):
            raise ImageHeld("image has no consistent layer inventory")
        layer_digests = []
        for layer, diff_id in zip(layers, diff_ids):
            if type(layer) is not dict or layer.get("mediaType") not in _LAYER_TYPES:
                raise ImageHeld("image must use gzip layers")
            compressed, _ = item(layer, parse=False)
            layer_digests.append(compressed)
            with tar.extractfile(members["blobs/sha256/" + compressed[7:]]) as member, gzip.GzipFile(fileobj=member) as blob:
                uncompressed = hashlib.file_digest(blob, "sha256").hexdigest()
            if "sha256:" + uncompressed != diff_id:
                raise ImageHeld("uncompressed layer hash differs from config")
    return {"status": "local_oci_verified_not_pushed", "sourceCommit": commit,
            "archiveIndexSha256": outer_sha, "imageIndexDigest": nested_sha,
            "manifestDigest": manifest_sha, "configDigest": config_sha,
            "compressedLayerDigests": layer_digests, "diffIds": diff_ids}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("image", type=Path)
    p.add_argument("commit")
    args = p.parse_args(argv)
    try:
        print(json.dumps(inspect_archive(args.image, commit=args.commit), indent=2))
    except (OSError, ValueError, AttributeError, tarfile.TarError):
        print("HOLD: local OCI evidence did not verify.")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
