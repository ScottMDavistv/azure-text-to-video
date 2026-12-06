"""A18's bounded, digest-only publisher entry point. Never starts Azure jobs."""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

_SOURCE_AUTH = "/run/publisher/source"
_SKOPEO = "/usr/bin/skopeo"
_AAD_USER = "00000000-0000-0000-0000-000000000000"
_SHA = re.compile(r"[a-f0-9]{64}", re.ASCII)
_ACR = re.compile(r"[a-z0-9]{5,50}\.azurecr\.io", re.ASCII)
_UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", re.ASCII)
_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", re.ASCII)
_LIMIT = 64 * 1024
_MANIFEST_TYPES = {"application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json"}


class Held(ValueError):
    """Operational failure with a public, non-secret reason."""


def strict_json(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate")
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=unique)


def verify_source_auth(raw, host, run_id):
    try:
        doc = strict_json(raw)
        if type(doc) is not dict or set(doc) != {"auths"} or set(doc["auths"]) != {host}:
            raise ValueError
        entry = doc["auths"][host]
        if type(entry) is not dict or set(entry) != {"auth"}:
            raise ValueError
        user, password = base64.b64decode(entry["auth"], validate=True).split(b":", 1)
        if user != f"a18-{run_id}-workload-read".encode() or not password or b"\n" in password or b"\r" in password:
            raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError):
        raise Held("source_credential_reference_invalid") from None


def verify_manifest(raw, digest):
    if not raw or len(raw) > 4 * 1024 * 1024 or "sha256:" + hashlib.sha256(raw).hexdigest() != digest:
        raise Held("manifest_digest_mismatch")
    try:
        data = strict_json(raw)
        if (data["schemaVersion"] != 2 or data["mediaType"] not in _MANIFEST_TYPES or
                type(data["config"]) is not dict or type(data["layers"]) is not list or
                not data["layers"] or "manifests" in data):
            raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError):
        raise Held("not_a_single_platform_image_manifest") from None


def _check_plan(args):
    if (not re.fullmatch(r"[a-f0-9]{12}", args.run_id) or
            not _SHA.fullmatch(args.release_sha256) or
            not _ACR.fullmatch(args.source_server) or not _ACR.fullmatch(args.destination_server) or
            args.source_server == args.destination_server or args.source_authfile != _SOURCE_AUTH or
            not all(args.__dict__[k].startswith("sha256:") and _SHA.fullmatch(args.__dict__[k][7:])
                    for k in ("api_digest", "worker_digest")) or args.api_digest == args.worker_digest or
            not _UTC.fullmatch(args.stop_forward_at_utc)):
        raise Held("invalid_pinned_run_configuration")
    try:
        return datetime.strptime(args.stop_forward_at_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        raise Held("invalid_forward_cutoff") from None


def _budget(cutoff, clock, limit):
    remaining = (cutoff - clock()).total_seconds()
    if remaining <= 0:
        raise Held("forward_cutoff_reached")
    return min(limit, remaining)


def _private_peers(host):
    # A fresh destination registry lookup must not point at a public IPv4/IPv6 address.
    # This is an admission check, not proof of the actual peer used by Skopeo.
    import ipaddress
    import socket

    allowed = tuple(ipaddress.ip_network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
    ips = {ipaddress.ip_address(item[4][0]) for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
    return bool(ips) and all(any(ip in network for network in allowed) for ip in ips)


def _exchange(host, client_id, cutoff, clock):
    # Import only on the real ACA path. Do not use a chained credential or developer login.
    from azure.core.pipeline.transport import RequestsTransport
    from azure.identity import ManagedIdentityCredential
    import requests

    endpoint, header = os.environ.get("IDENTITY_ENDPOINT"), os.environ.get("IDENTITY_HEADER")
    if not endpoint or not header or not _UUID.fullmatch(client_id):
        raise Held("publisher_managed_identity_unavailable")
    seconds = _budget(cutoff, clock, 8)
    with RequestsTransport(use_env_settings=False, connection_timeout=seconds, read_timeout=seconds) as transport:
        with ManagedIdentityCredential(client_id=client_id, transport=transport, retry_total=0) as identity:
            aad = identity.get_token("https://management.azure.com/.default").token
    with requests.Session() as session:
        session.trust_env = False
        seconds = _budget(cutoff, clock, 8)
        with session.post(f"https://{host}/oauth2/exchange",
                          data={"grant_type": "access_token", "service": host, "access_token": aad},
                          allow_redirects=False, stream=True, timeout=(seconds, seconds)) as response:
            if response.status_code != 200:
                raise Held("destination_credential_exchange_failed")
            body = response.raw.read(_LIMIT + 1)
            refresh = strict_json(body).get("refresh_token") if len(body) <= _LIMIT else None
            if type(refresh) is not str or not refresh or any(c.isspace() for c in refresh):
                raise Held("destination_credential_exchange_failed")
            return refresh


def _read_auth(path):
    # Kubernetes projection may legitimately use internal symlinks. Do not follow
    # any path outside the single approved mount, and cap the bytes read.
    candidate = Path(path).resolve(strict=True)
    if not candidate.is_relative_to("/run/publisher") or not stat.S_ISREG(candidate.stat().st_mode):
        raise Held("source_credential_reference_invalid")
    with candidate.open("rb") as stream:
        raw = stream.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise Held("source_credential_reference_invalid")
    return raw


def _write_auth(path, document):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
        stream.write(document)


def publish(args, *, run=subprocess.run, exchange=_exchange, read_auth=_read_auth,
            private_peers=_private_peers, clock=lambda: datetime.now(timezone.utc)):
    """Run the approved job once. Return only sanitized evidence; no retries."""
    rows = []
    receipt = {"releaseSha256": args.release_sha256 if _SHA.fullmatch(args.release_sha256) else None,
               "attempts": rows, "retryAuthorized": False, "intakeAuthorized": False}
    sent = False
    try:
        cutoff = _check_plan(args)
        _budget(cutoff, clock, 1)
        if not private_peers(args.destination_server):
            raise Held("destination_dns_is_not_private")
        raw = read_auth(args.source_authfile)
        verify_source_auth(raw, args.source_server, args.run_id)
        refresh = exchange(args.destination_server, os.environ.get("AZURE_CLIENT_ID", ""), cutoff, clock)
        encoded = base64.b64encode(f"{_AAD_USER}:{refresh}".encode()).decode("ascii")
        with tempfile.TemporaryDirectory(prefix="a18-publisher-") as directory:
            src_auth, dest_auth = Path(directory) / "source.json", Path(directory) / "destination.json"
            _write_auth(src_auth, raw)
            _write_auth(dest_auth, json.dumps({"auths": {args.destination_server: {"auth": encoded}}}).encode())
            env = {"PATH": "/usr/bin:/bin", "HOME": directory, "XDG_RUNTIME_DIR": directory, "LC_ALL": "C"}

            def invoke(command, *tail, capture=False, limit=30):
                item = run([_SKOPEO, command, *map(str, tail)], timeout=_budget(cutoff, clock, limit),
                           check=True, env=env, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           stdout=subprocess.PIPE if capture else subprocess.DEVNULL)
                return item.stdout if capture else None

            def raw_manifest(auth, ref):
                return invoke("inspect", "--raw", "--tls-verify=true", "--authfile", auth, ref, capture=True)

            for name, digest in (("api", args.api_digest), ("worker", args.worker_digest)):
                src = f"docker://{args.source_server}/v43/{args.run_id}/{name}@{digest}"
                dest = f"docker://{args.destination_server}/v43/{args.run_id}/{name}@{digest}"
                row = {"role": name, "sourceManifestDigest": None, "destinationManifestDigest": None,
                       "outcome": "held", "copyAttempted": False}
                rows.append(row)
                source = raw_manifest(src_auth, src)
                verify_manifest(source, digest)
                row["sourceManifestDigest"] = digest
                if not private_peers(args.destination_server):
                    raise Held("destination_dns_is_not_private")
                _budget(cutoff, clock, 1)
                sent = row["copyAttempted"] = True
                row["outcome"] = "uncertain"
                invoke("copy", "--preserve-digests", "--retry-times", "0", "--src-tls-verify=true",
                       "--dest-tls-verify=true", "--src-authfile", src_auth, "--dest-authfile", dest_auth,
                       src, dest, limit=600)
                destination = raw_manifest(dest_auth, dest)
                verify_manifest(destination, digest)
                if source != destination:
                    raise Held("destination_manifest_bytes_changed")
                row.update(outcome="verified", destinationManifestDigest=digest)
        return receipt | {"terminal": "completed"}
    except Held as exc:
        return receipt | {"terminal": "held", "reason": str(exc), "anyCopyAttempted": sent}
    except (OSError, ValueError, subprocess.SubprocessError, ImportError, RuntimeError, KeyboardInterrupt):
        return receipt | {"terminal": "held", "reason": "publisher_transport_or_runtime_hold", "anyCopyAttempted": sent}
    except Exception:
        # SDK and HTTP exceptions can include sensitive context. Never serialize them.
        return receipt | {"terminal": "held", "reason": "publisher_transport_or_runtime_hold", "anyCopyAttempted": sent}


def main():
    if sys.argv[1:] == ["--self-test"]:
        try:
            from azure.identity import ManagedIdentityCredential  # noqa: F401
            version = subprocess.run([_SKOPEO, "--version"], check=True, timeout=5, text=True,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}).stdout.strip()
        except (OSError, ImportError, subprocess.SubprocessError):
            print("HOLD: publisher dependencies unavailable")
            return 1
        if version != "skopeo version 1.9.3":
            print("HOLD: unexpected publisher Skopeo version")
            return 1
        print("PASS: publisher dependencies available; no network or secret read")
        return 0
    parser = argparse.ArgumentParser(description="Submit the two pinned A18 image copies from the isolated publisher.")
    for flag in ("run-id", "release-sha256", "source-server", "destination-server", "source-authfile",
                 "api-digest", "worker-digest", "stop-forward-at-utc"):
        parser.add_argument("--" + flag, required=True)
    receipt = publish(parser.parse_args())
    print(json.dumps(receipt, sort_keys=True), flush=True)
    return 0 if receipt["terminal"] == "completed" else 1


if __name__ == "__main__":
    sys.exit(main())
