"""Offline publisher startup and copy-evidence rehearsal. No network or writes."""

import hashlib
import json
import re

from v43_image_chain import verify_artifact_pins
from v43_publisher_access import plan_publisher_access
from v43_restore_gate import RestoreHeld, _object

_ROLES = ("api", "worker")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}", re.ASCII)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _is_digest(value):
    return type(value) is str and bool(_DIGEST.fullmatch(value))


def publisher_startup_expectations(target_raw, access_raw, release_raw):
    """Pin a manual job, an independent bootstrap image and split credentials."""
    access = _object(access_raw)
    plan = plan_publisher_access(target_raw, access_raw)
    release = _object(release_raw)
    if (set(release) != {"accessSha256", "publisherImageDigest", "workloadDigests", "imageArtifacts"} or
            release.get("accessSha256") != _sha(access_raw) or
            not _is_digest(release.get("publisherImageDigest")) or
            type(release.get("workloadDigests")) is not dict or
            set(release["workloadDigests"]) != set(_ROLES) or
            not all(map(_is_digest, release["workloadDigests"].values())) or
            len({release["publisherImageDigest"], *release["workloadDigests"].values()}) != 3):
        raise RestoreHeld("publisher bootstrap and the two separate workload images must be pinned")
    verify_artifact_pins(release)
    source = access["sourceRegistry"] + ".azurecr.io"
    dest = access["destinationRegistry"] + ".azurecr.io"
    repos = plan["stagingRepositories"]
    release_sha = _sha(release_raw)
    job_name = f"job-v43-pub-{release_sha[:16]}"
    return {
        "releaseSha256": release_sha,
        "jobId": plan["registryId"].split("/providers/", 1)[0] + f"/providers/Microsoft.App/jobs/{job_name}",
        "triggerType": "Manual", "parallelism": 1, "replicaCompletionCount": 1,
        "replicaTimeout": 900, "replicaRetryLimit": 0, "startOverrides": False,
        "scheduled": False, "publicIngress": False,
        "publisherPrincipalId": access["access"]["publisher"]["principalId"],
        "bootstrapImage": f"{source}/{repos['publisher']}@{release['publisherImageDigest']}",
        "bootstrapCredential": {"server": source, "secretRef": "staging-tool-pull", "mountedInRunner": False},
        "sourceCredential": {"server": source, "secretRef": "staging-workload-read",
                             "path": "/run/publisher/source", "readOnly": True},
        "destinationCredential": {"server": dest, "mode": "publisher-managed-identity"},
        "inlineSecrets": False,
    }


def verify_publisher_rehearsal(target_raw, access_raw, release_raw, capture_raw):
    """Decide from simulated observations; never start, copy, retry or authorize."""
    startup = publisher_startup_expectations(target_raw, access_raw, release_raw)
    report = _object(capture_raw)
    if set(report) != {"startup", "copyAttempts", "terminal"} or type(report.get("startup")) is not dict:
        raise RestoreHeld("publisher rehearsal is incomplete")
    # Canonical JSON comparison preserves bool/int distinctions and rejects extras.
    if json.dumps(report["startup"], sort_keys=True) != json.dumps(startup, sort_keys=True):
        raise RestoreHeld("publisher startup, identity or credential boundary did not match")
    attempts = report["copyAttempts"]
    terminal = report["terminal"]
    if type(attempts) is not list or not 1 <= len(attempts) <= len(_ROLES):
        raise RestoreHeld("publisher may attempt each image only once")
    pins = _object(release_raw)["workloadDigests"]
    verified = []
    failed = None
    for index, row in enumerate(attempts):
        role = _ROLES[index]
        if failed is not None or type(row) is not dict or set(row) != {
                "role", "sourceManifestDigest", "destinationManifestDigest", "outcome"} or row["role"] != role:
            raise RestoreHeld("out-of-order, repeated or continued-after-failure copy")
        if (row["outcome"] == "verified" and row["sourceManifestDigest"] == pins[role] and
                row["destinationManifestDigest"] == pins[role]):
            verified.append(role)
        else:
            if type(row["outcome"]) is not str or row["outcome"] not in {"verified", "held", "uncertain"}:
                raise RestoreHeld("unexpected copy disposition")
            failed = role
    if terminal != ("completed" if verified == list(_ROLES) and failed is None else "held") or (
            terminal == "held" and failed is None):
        raise RestoreHeld("publisher completion did not match the evidence")
    return {"status": "copy_rehearsal_pass" if terminal == "completed" else "copy_rehearsal_held",
            "verified": verified, "failedRole": failed, "retryAuthorized": False,
            "intakeAuthorized": False}
