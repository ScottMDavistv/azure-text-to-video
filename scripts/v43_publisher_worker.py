"""A18's bounded, digest-only publisher entry point. Never starts Azure jobs.

Two modes share one helper image:
  (default)  A18: copies the pinned API and worker digests.
  gateway    Release 4.3: copies exactly one pinned gateway manifest to one fixed tag.
"""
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


def verify_source_auth(raw, host, run_id, user=None):
    try:
        doc = strict_json(raw)
        if type(doc) is not dict or set(doc) != {"auths"} or set(doc["auths"]) != {host}:
            raise ValueError
        entry = doc["auths"][host]
        if type(entry) is not dict or set(entry) != {"auth"}:
            raise ValueError
        expected = (user or f"a18-{run_id}-workload-read").encode()
        name, password = base64.b64decode(entry["auth"], validate=True).split(b":", 1)
        if name != expected or not password or b"\n" in password or b"\r" in password:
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


# ---------------------------------------------------------------- Release 4.3 gateway-only mode

# The one approved transfer. The helper refuses any other source, destination, repository or tag.
GATEWAY_SOURCE = "acrtextvideo1794671698.azurecr.io"
GATEWAY_DESTINATION = "acrv437adb5497afca.azurecr.io"
GATEWAY_REPOSITORY = "v43/studio-owner-gateway"
GATEWAY_TAG = "a721aa4"
_JOB = re.compile(r"job-v43-gwpub-[0-9a-f]{12}", re.ASCII)
_EXECUTION = re.compile(r"job-v43-gwpub-[0-9a-f]{12}-[a-z0-9]{1,16}", re.ASCII)
# A destination tag is "absent" only when skopeo reports exactly one of these registry
# error codes and nothing that suggests the lookup itself failed. Anything else: HOLD.
_ABSENT = re.compile(r"(?:^|[\s:\"])(manifest unknown|name unknown)(?:[:\s\"]|$)", re.ASCII)
_NOT_PROOF = re.compile(r"unauthori|denied|forbidden|authenticat|timeout|timed out|tls|x509|certificate|"
                        r"connection|refused|reset|eof|no such host|lookup|toomanyrequests|unavailable|"
                        r"internal|500|502|503|504|index found|accept header", re.ASCII | re.IGNORECASE)


def gateway_source_user(run_id):
    return f"v43gw-{run_id}-read"


def _check_gateway_plan(args):
    if (not re.fullmatch(r"[a-f0-9]{12}", args.run_id) or not _SHA.fullmatch(args.plan_sha256) or
            args.source_server != GATEWAY_SOURCE or args.destination_server != GATEWAY_DESTINATION or
            args.source_authfile != _SOURCE_AUTH or args.repository != GATEWAY_REPOSITORY or args.tag != GATEWAY_TAG or
            not args.manifest_digest.startswith("sha256:") or not _SHA.fullmatch(args.manifest_digest[7:]) or
            args.job_name != f"job-v43-gwpub-{args.run_id}" or not _UTC.fullmatch(args.stop_forward_at_utc)):
        raise Held("invalid_pinned_run_configuration")
    try:
        return datetime.strptime(args.stop_forward_at_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        raise Held("invalid_forward_cutoff") from None


def _execution(job_name, environ):
    """The platform-injected job and execution names; both are required to tie the receipt."""
    job, execution = environ.get("CONTAINER_APP_JOB_NAME"), environ.get("CONTAINER_APP_JOB_EXECUTION_NAME")
    if job != job_name or type(execution) is not str or not _EXECUTION.fullmatch(execution) or \
            not execution.startswith(job_name + "-"):
        raise Held("job_or_execution_identity_unavailable")
    return execution


def classify_absence(stderr):
    """True only for a clear MANIFEST_UNKNOWN/NAME_UNKNOWN; False means absence is not proven."""
    text = stderr.decode("utf-8", "replace") if isinstance(stderr, bytes) else str(stderr or "")
    lines = [line for line in text.strip().splitlines() if line.strip()]
    if not lines or len(text) > 4096 or _NOT_PROOF.search(text):
        return False
    return len(_ABSENT.findall(lines[-1].lower())) == 1


def publish_gateway(args, *, run=subprocess.run, exchange=_exchange, read_auth=_read_auth,
                    private_peers=_private_peers, clock=lambda: datetime.now(timezone.utc), environ=os.environ):
    """One pinned manifest, one fixed tag, one attempt. Never overwrites; never retries."""
    receipt = {"schema": "v43-gateway-publish-receipt/1",
               "planSha256": args.plan_sha256 if _SHA.fullmatch(str(args.plan_sha256)) else None,
               "jobName": None, "executionName": None, "repository": GATEWAY_REPOSITORY, "tag": None,
               "manifestDigest": None, "sourceManifestDigest": None, "destinationBefore": None,
               "destinationManifestDigest": None, "copyAttempted": False, "outcome": "held",
               "retryAuthorized": False, "overwriteAuthorized": False}
    try:
        cutoff = _check_gateway_plan(args)
        receipt.update(jobName=args.job_name, tag=args.tag, manifestDigest=args.manifest_digest)
        receipt["executionName"] = _execution(args.job_name, environ)
        _budget(cutoff, clock, 1)
        if not private_peers(args.destination_server):
            raise Held("destination_dns_is_not_private")
        raw = read_auth(args.source_authfile)
        verify_source_auth(raw, args.source_server, args.run_id, user=gateway_source_user(args.run_id))
        refresh = exchange(args.destination_server, environ.get("AZURE_CLIENT_ID", ""), cutoff, clock)
        encoded = base64.b64encode(f"{_AAD_USER}:{refresh}".encode()).decode("ascii")
        digest = args.manifest_digest
        src_digest = f"docker://{args.source_server}/{GATEWAY_REPOSITORY}@{digest}"
        src_tag = f"docker://{args.source_server}/{GATEWAY_REPOSITORY}:{args.tag}"
        dest_tag = f"docker://{args.destination_server}/{GATEWAY_REPOSITORY}:{args.tag}"
        dest_digest = f"docker://{args.destination_server}/{GATEWAY_REPOSITORY}@{digest}"
        with tempfile.TemporaryDirectory(prefix="v43gw-publisher-") as directory:
            src_auth, dest_auth = Path(directory) / "source.json", Path(directory) / "destination.json"
            _write_auth(src_auth, raw)
            _write_auth(dest_auth, json.dumps({"auths": {args.destination_server: {"auth": encoded}}}).encode())
            env = {"PATH": "/usr/bin:/bin", "HOME": directory, "XDG_RUNTIME_DIR": directory, "LC_ALL": "C"}

            def inspect(auth, ref):
                return run([_SKOPEO, "inspect", "--raw", "--tls-verify=true", "--retry-times", "0",
                            "--authfile", str(auth), ref], timeout=_budget(cutoff, clock, 30), check=True, env=env,
                           stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdout=subprocess.PIPE).stdout

            # 1. Source: the pinned digest's bytes, and the staged tag must point at exactly those bytes.
            source = inspect(src_auth, src_digest)
            verify_manifest(source, digest)
            if inspect(src_auth, src_tag) != source:
                raise Held("source_tag_does_not_point_at_the_pinned_manifest")
            receipt["sourceManifestDigest"] = digest
            # 2. Destination tag, read through the private path. Present-and-equal: done, no write.
            if not private_peers(args.destination_server):
                raise Held("destination_dns_is_not_private")
            lookup = run([_SKOPEO, "inspect", "--raw", "--tls-verify=true", "--retry-times", "0",
                          "--authfile", str(dest_auth), dest_tag], timeout=_budget(cutoff, clock, 30), check=False,
                         env=env, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, stdout=subprocess.PIPE)
            if lookup.returncode == 0:
                if lookup.stdout == source:
                    receipt.update(destinationBefore="present_matching", destinationManifestDigest=digest,
                                   outcome="already_present_verified_no_write")
                    return receipt | {"terminal": "completed"}
                receipt["destinationBefore"] = "present_different"
                raise Held("destination_tag_points_elsewhere")
            if not classify_absence(lookup.stderr[:4097] if lookup.stderr else b""):
                receipt["destinationBefore"] = "unknown"
                raise Held("destination_absence_not_proven")
            receipt["destinationBefore"] = "absent"
            # 3. One copy, exact bytes, no retries. From here the outcome is uncertain until read back.
            _budget(cutoff, clock, 1)
            receipt.update(copyAttempted=True, outcome="uncertain")
            run([_SKOPEO, "copy", "--preserve-digests", "--retry-times", "0", "--src-tls-verify=true",
                 "--dest-tls-verify=true", "--src-authfile", str(src_auth), "--dest-authfile", str(dest_auth),
                 src_digest, dest_tag], timeout=_budget(cutoff, clock, 600), check=True, env=env,
                stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
            # 4. Read back by digest and by tag; both must be the source bytes exactly.
            by_digest = inspect(dest_auth, dest_digest)
            verify_manifest(by_digest, digest)
            if by_digest != source or inspect(dest_auth, dest_tag) != source:
                raise Held("destination_read_back_differs")
            receipt.update(destinationManifestDigest=digest, outcome="copied_verified")
        return receipt | {"terminal": "completed"}
    except Held as exc:
        return receipt | {"terminal": "held", "reason": str(exc)}
    except Exception:
        # SDK, HTTP and subprocess errors can carry sensitive context. Never serialize them.
        return receipt | {"terminal": "held", "reason": "publisher_transport_or_runtime_hold"}


def _gateway_main(argv):
    parser = argparse.ArgumentParser(description="Copy the one pinned Release 4.3 gateway manifest.")
    for flag in ("run-id", "plan-sha256", "source-server", "destination-server", "source-authfile",
                 "repository", "tag", "manifest-digest", "job-name", "stop-forward-at-utc"):
        parser.add_argument("--" + flag, required=True)
    receipt = publish_gateway(parser.parse_args(argv))
    print(json.dumps(receipt, sort_keys=True), flush=True)
    return 0 if receipt["terminal"] == "completed" else 1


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
    if sys.argv[1:2] == ["gateway"]:
        return _gateway_main(sys.argv[2:])
    parser = argparse.ArgumentParser(description="Submit the two pinned A18 image copies from the isolated publisher.")
    for flag in ("run-id", "release-sha256", "source-server", "destination-server", "source-authfile",
                 "api-digest", "worker-digest", "stop-forward-at-utc"):
        parser.add_argument("--" + flag, required=True)
    receipt = publish(parser.parse_args())
    print(json.dumps(receipt, sort_keys=True), flush=True)
    return 0 if receipt["terminal"] == "completed" else 1


if __name__ == "__main__":
    sys.exit(main())
