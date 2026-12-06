"""Bind freshly verified local archives to a read-only ARM image snapshot.

The input observations must come from the approved operator session. This
module does not authenticate captures, contact Azure, or prove a private pull.
"""
import argparse
from datetime import timedelta
import hashlib
import json
from pathlib import Path
import re
import tarfile

from v43_oci_pin import inspect_archive
from v43_restore_gate import RestoreHeld, _object, _time

ROLES = ("api", "worker", "publisher")
SHA = re.compile(r"[0-9a-f]{64}", re.ASCII)
COMMIT = re.compile(r"[0-9a-f]{40}", re.ASCII)
DIGEST = re.compile(r"sha256:[0-9a-f]{64}", re.ASCII)
OCI_DIGESTS = ("archiveIndexSha256", "manifestDigest", "configDigest")


def _file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _matches(pattern, value):
    return type(value) is str and pattern.fullmatch(value) is not None


def _artifact(row):
    if (type(row) is not dict or set(row) != {"archiveSha256", "oci", "testedImageId", "smokeSha256"} or
            not all(_matches(SHA, row[k]) for k in ("archiveSha256", "smokeSha256"))):
        raise RestoreHeld("missing or invalid tested archive receipt")
    oci = row["oci"]
    if (type(oci) is not dict or set(oci) != {"status", "sourceCommit", "imageIndexDigest",
                                              "compressedLayerDigests", "diffIds", *OCI_DIGESTS} or
            oci["status"] != "local_oci_verified_not_pushed" or not _matches(COMMIT, oci["sourceCommit"]) or
            not all(_matches(DIGEST, oci[k]) for k in OCI_DIGESTS) or
            (oci["imageIndexDigest"] is not None and not _matches(DIGEST, oci["imageIndexDigest"])) or
            not all(type(oci[k]) is list and len(oci[k]) and all(_matches(DIGEST, x) for x in oci[k])
                    for k in ("compressedLayerDigests", "diffIds")) or
            len(oci["compressedLayerDigests"]) != len(oci["diffIds"]) or
            row["testedImageId"] not in (oci["configDigest"], oci["manifestDigest"])):
        raise RestoreHeld("tested image, platform manifest, config or layer receipt is invalid")
    return oci["manifestDigest"]


def verify_artifact_pins(release):
    records = release.get("imageArtifacts")
    if type(records) is not dict or set(records) != set(ROLES):
        raise RestoreHeld("release needs exactly three tested archive records")
    pins = {role: _artifact(records[role]) for role in ROLES}
    if (release.get("workloadDigests") != {r: pins[r] for r in ("api", "worker")} or
            release.get("publisherImageDigest") != pins["publisher"] or len(set(pins.values())) != 3 or
            len({records[r]["archiveSha256"] for r in ROLES}) != 3):
        raise RestoreHeld("release digest differs from the tested archive")
    return pins


def assemble_release(access_raw, approved_raw):
    """Reinspect exact archive bytes and pair them with immutable-ID smoke records.

    The approved input lists each directory, original source commit and archive
    SHA-256, and hashes of the original tested-ID and smoke files. Never use
    reconstructed transcripts or a fresh smoke-file hash as approval evidence.
    """
    approved = _object(approved_raw)
    if set(approved) != set(ROLES):
        raise RestoreHeld("expected a complete, role-labelled archive input set")
    records = {}
    for role in ROLES:
        item = approved[role]
        if (type(item) is not dict or set(item) != {"directory", "sourceCommit", "archiveSha256",
                                                    "smokeSha256", "testedIdSha256"} or
                not _matches(COMMIT, item["sourceCommit"]) or
                not all(_matches(SHA, item[k]) for k in ("archiveSha256", "smokeSha256", "testedIdSha256")) or
                type(item["directory"]) is not str or not Path(item["directory"]).is_absolute()):
            raise RestoreHeld("archive, source and original smoke pins are required")
        base = Path(item["directory"])
        archive, receipt, tested, smoke = [base / (role + suffix) for suffix in
                                             (".oci.tar", ".oci.json", "-tested-id.txt", "-smoke.txt")]
        if _file_hash(archive) != item["archiveSha256"]:
            raise RestoreHeld("archive bytes differ from the approved pin")
        observed = inspect_archive(archive, commit=item["sourceCommit"])
        if (observed != _object(receipt.read_bytes()) or _file_hash(archive) != item["archiveSha256"]):
            raise RestoreHeld("OCI receipt or archive changed during verification")
        tested_raw, smoke_raw = tested.read_bytes(), smoke.read_bytes()
        # The API smoke is a silent assertion. Its tested-ID file is written
        # only after a successful exit by the reviewed build script.
        if ((role != "api" and not smoke_raw.strip()) or
                hashlib.sha256(smoke_raw).hexdigest() != item["smokeSha256"] or
                hashlib.sha256(tested_raw).hexdigest() != item["testedIdSha256"]):
            raise RestoreHeld("original smoke or tested-ID bytes did not match")
        records[role] = {"archiveSha256": item["archiveSha256"], "oci": observed,
                         "testedImageId": tested_raw.decode("ascii").rstrip("\n"),
                         "smokeSha256": item["smokeSha256"]}
    release = {"accessSha256": hashlib.sha256(access_raw).hexdigest(),
               "publisherImageDigest": records["publisher"]["oci"]["manifestDigest"],
               "workloadDigests": {r: records[r]["oci"]["manifestDigest"] for r in ("api", "worker")},
               "imageArtifacts": records}
    verify_artifact_pins(release)
    return release


def verify_workload_images(*, access_plan, release, capture, release_sha, window_sha,
                           copy_execution_id, copy_completed, now, cutoff):
    """Require exact latest active API revision and disabled-schedule worker job.

    Use freshly captured exact ARM GET response bodies, not portal text or an
    operator PASS flag. A job template is not evidence of a worker execution.
    """
    if (type(capture) is not dict or set(capture) != {"releaseSha256", "windowPlanSha256", "executionId",
                                                       "observedAtUtc", "api", "apiRevision", "worker"} or
            capture["releaseSha256"] != release_sha or capture["windowPlanSha256"] != window_sha or
            capture["executionId"] != copy_execution_id):
        raise RestoreHeld("image read-back is not bound to this release, window and publisher execution")
    observed = _time(capture["observedAtUtc"])
    if not copy_completed < observed <= now < cutoff or now - observed > timedelta(minutes=2):
        raise RestoreHeld("image read-back is stale or did not follow the verified copy")
    scope = access_plan["registryId"].split("/providers/", 1)[0] + "/providers/Microsoft.App"
    api_id = scope + "/containerApps/ca-textvideo-api-priv"
    worker_id = scope + "/jobs/caj-textvideo-synthetic-priv"
    environment_id = scope + "/managedEnvironments/cae-textvideo-priv"
    registry = access_plan["registryId"].rsplit("/", 1)[-1] + ".azurecr.io"
    pins = verify_artifact_pins(release)

    def obj(value):
        if type(value) is not dict:
            raise RestoreHeld("missing ARM image read-back object")
        return value

    def azure_id(value, expected):
        return type(value) is str and value.casefold() == expected.casefold()

    def properties(row, expected):
        row = obj(row)
        if not azure_id(row.get("id"), expected):
            raise RestoreHeld("ARM image read-back names a different resource")
        return obj(row.get("properties"))

    def require_image(props, role, name):
        expected = registry + "/" + access_plan["stagingRepositories"][role] + "@" + pins[role]
        template = obj(props.get("template"))
        containers = template.get("containers")
        if (type(containers) is not list or len(containers) != 1 or template.get("initContainers") not in (None, []) or
                obj(containers[0]).get("name") != name or containers[0].get("image") != expected):
            raise RestoreHeld("deployed " + role + " does not use the exact tested image")
        return containers[0]

    api_pid = next((a["principalId"] for a in access_plan["expectedAssignments"]
                    if a["description"].endswith(" apiAcrPull")), None)
    identity_id = scope.replace("/providers/Microsoft.App", "/providers/Microsoft.ManagedIdentity") + (
        "/userAssignedIdentities/id-textvideo-api-win")
    azure_identity = obj(obj(capture["api"]).get("identity"))
    assigned = obj(azure_identity.get("userAssignedIdentities"))
    if azure_identity.get("type") != "UserAssigned" or len(assigned) != 1:
        raise RestoreHeld("the staged API has no single assigned identity")
    key, value = next(iter(assigned.items()))
    client_id = obj(value).get("clientId")
    if (not azure_id(key, identity_id) or api_pid is None or value.get("principalId") != api_pid or
            not _matches(re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", re.ASCII), client_id) or
            client_id == "00000000-0000-0000-0000-000000000000"):
        raise RestoreHeld("the staged API identity does not match its approved principal")
    api = properties(capture["api"], api_id)
    name = api.get("latestRevisionName")
    if (not _matches(re.compile(r"ca-textvideo-api-priv--[a-z0-9][a-z0-9-]{0,119}", re.ASCII), name) or
            api.get("latestReadyRevisionName") != name or api.get("provisioningState") != "Succeeded" or
            not azure_id(api.get("environmentId", api.get("managedEnvironmentId")), environment_id)):
        raise RestoreHeld("the exact dark API has no converged latest ready revision")
    config = obj(api.get("configuration"))
    if config.get("activeRevisionsMode") != "Single" or obj(config.get("ingress")).get("external") is not False:
        raise RestoreHeld("API image read-back must be single-revision with external ingress closed")
    revision = properties(capture["apiRevision"], api_id + "/revisions/" + name)
    if revision.get("active") is not True or revision.get("provisioningState") != "Provisioned":
        raise RestoreHeld("latest ready API revision is not active and provisioned")
    for source in (api, revision):
        container = require_image(source, "api", "textvideo-api")
        env = container.get("env")
        if type(env) is not list or any(type(x) is not dict for x in env):
            raise RestoreHeld("API environment is not present in the read-back")
        for env_name, expected in (("STUDIO_INTAKE_PAUSED", "true"), ("AZURE_CLIENT_ID", client_id)):
            pins_for_name = [x for x in env if x.get("name") == env_name]
            if (len(pins_for_name) != 1 or pins_for_name[0].get("value") != expected or
                    pins_for_name[0].get("secretRef") is not None):
                raise RestoreHeld("API read-back did not show closed intake and the pinned client identity")
    worker = properties(capture["worker"], worker_id)
    if (worker.get("provisioningState") != "Succeeded" or not azure_id(worker.get("environmentId"), environment_id) or
            obj(worker.get("configuration")).get("triggerType") != "Manual"):
        raise RestoreHeld("the exact staged worker must be provisioned and manual-only")
    require_image(worker, "worker", "synthetic-worker")
    return {"observedAtUtc": capture["observedAtUtc"], "apiRevisionId": api_id + "/revisions/" + name,
            "workerJobId": worker_id, "apiPrincipalId": api_pid, "imageDigests": {r: pins[r] for r in ("api", "worker")},
            "privatePullProven": False, "workerExecutionProven": False}


def verify_synthetic_execution_image(*, access_plan, release, execution_raw, execution_id,
                                     dispatched_at, observed_at, now, cutoff):
    """Verify the named execution's actual template; jobs permit per-run overrides.

    The trusted dispatch record supplies the execution ID and time. This is a
    read-back for the already-approved one run; it never starts or retries a job.
    """
    scope = access_plan["registryId"].split("/providers/", 1)[0]
    job = scope + "/providers/Microsoft.App/jobs/caj-textvideo-synthetic-priv"
    prefix = job + "/executions/"
    row = _object(execution_raw)
    if (not isinstance(execution_id, str) or not execution_id.startswith(prefix) or
            not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,119}", execution_id[len(prefix):], re.ASCII) or
            row.get("id") != execution_id or type(row.get("properties")) is not dict):
        raise RestoreHeld("wrong synthetic worker execution")
    props = row["properties"]
    template = props.get("template")
    registry = access_plan["registryId"].rsplit("/", 1)[-1] + ".azurecr.io"
    expected = (registry + "/" + access_plan["stagingRepositories"]["worker"] +
                "@" + verify_artifact_pins(release)["worker"])
    containers = template.get("containers") if type(template) is dict else None
    if (type(containers) is not list or len(containers) != 1 or type(containers[0]) is not dict or
            template.get("initContainers") not in (None, []) or containers[0].get("name") != "synthetic-worker" or
            containers[0].get("image") != expected or props.get("status") != "Succeeded"):
        raise RestoreHeld("actual worker execution did not succeed with the exact tested image")
    started, ended = _time(props.get("startTime")), _time(props.get("endTime"))
    observed = _time(observed_at)
    if (now.utcoffset() != timedelta(0) or not
            _time(dispatched_at) <= started <= ended <= observed <= now < _time(cutoff) or
            now - observed > timedelta(minutes=2)):
        raise RestoreHeld("worker execution evidence is stale or not from the approved dispatch")
    return {"executionId": execution_id, "expectedImage": expected,
            "executionEvidenceSha256": hashlib.sha256(execution_raw).hexdigest(),
            "observedAtUtc": observed_at, "privatePullProven": False, "retryAuthorized": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("access", type=Path)
    parser.add_argument("approved_archives", type=Path)
    args = parser.parse_args(argv)
    try:
        packet = assemble_release(args.access.read_bytes(), args.approved_archives.read_bytes())
    except (OSError, ValueError, TypeError, AttributeError, tarfile.TarError):
        print("HOLD: tested image release evidence did not verify.")
        return 2
    print(json.dumps(packet, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
