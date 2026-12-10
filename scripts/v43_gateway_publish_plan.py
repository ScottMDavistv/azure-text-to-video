"""Offline plan and checks for the Release 4.3 gateway-only image publish.

Never calls Azure, a registry or Entra, never starts a job, never reads or prints a
credential. Exit 0 = proceed; exit 2 = HOLD (reason on stderr).

  check-plan <plan.json> <plan-sha256>
      Validates the approved plan against the pinned transfer and prints the exact
      resources, scoped access, job parameters (non-secret), start request and cost bound.
  stage-layout <docker.tar> <archive-sha256> <manifest-digest> <new-dir>
      From the verified archive, writes a minimal OCI layout holding only the pinned
      linux/amd64 manifest and its blobs, byte for byte, tagged with the plan tag.
      Upload it with `skopeo copy --preserve-digests` (see the runbook).
  verify-job <plan.json> <plan-sha256> <job.json>
      The deployed job read-back must be exactly the planned job: image, args,
      identity, environment, manual trigger, one replica, no retries, 900 s, 0.5/1Gi.
  verify-registry <plan.json> <plan-sha256> <registry.json>
      The destination registry read-back: ABAC repository permissions, public network
      access disabled, admin user and anonymous pull off, no trusted-services bypass.
  verify-receipt <plan.json> <plan-sha256> <receipt.json> <executions.json>
      Ties the one receipt line to the one execution of the one job.
  verify-closeout <plan.json> <plan-sha256> <receipt.json> <closeout.json>
      After success or failure: all four staging tokens disabled and the destination
      grant gone (404). After a verified receipt the tag must still be the pinned
      digest; after a hold the observed tag state is recorded. A run that printed no
      receipt is closed with {"schema":"v43-gateway-publish-no-receipt/1",
      "planSha256":"<sha>","noReceipt":true}. Staging artifacts are kept.
"""

import hashlib
import json
import re
import sys
import tarfile
from pathlib import Path

SCHEMA = "v43-gateway-publish-plan/1"
# The approved transfer (owner brief). A plan that says anything else is a changed scope.
PINNED = {
    "stagingRegistry": "acrtextvideo1794671698",
    "stagingResourceGroup": "rg-textvideo-dev",
    "destinationRegistry": "acrv437adb5497afca",
    "windowResourceGroup": "rg-textvideo-r4-window",
    "environment": "cae-textvideo-priv",
    "location": "eastus",
    "repository": "v43/studio-owner-gateway",
    "tag": "a721aa4",
    "manifestDigest": "sha256:23b5149181baa460b817fdb24f9d417962a37ad0ee060d3793e5e05e666da1d7",
    "archiveSha256": "3139fcec8a82360617c4bb9fc669953c1d93f35514e8faa0f2b2706b8833f81c",
}
HELPER_REPOSITORY = "v43/gateway-publisher"
IDENTITY = "id-textvideo-v43-gw-publisher"
WRITER_ROLE = "2a1e307c-b015-4ebd-883e-5b7698a07328"   # Container Registry Repository Writer (ABAC mode)
TOKENS = {
    "upload": ("v43/studio-owner-gateway", ("content/read", "content/write")),
    "read": ("v43/studio-owner-gateway", ("content/read",)),
    "tool-upload": (HELPER_REPOSITORY, ("content/read", "content/write")),
    "tool-pull": (HELPER_REPOSITORY, ("content/read",)),
}
VERIFIED = ("copied_verified", "already_present_verified_no_write")
REGISTRY_PROPERTIES = {"roleAssignmentMode": "AbacRepositoryPermissions", "publicNetworkAccess": "Disabled",
                       "adminUserEnabled": False, "anonymousPullEnabled": False,
                       "networkRuleBypassOptions": "None"}
MANIFEST = "application/vnd.oci.image.manifest.v1+json"
# Cost bound for the one run (USD). Rates are East US list prices to confirm before approval;
# the monthly free grant (180,000 vCPU-s, 360,000 GiB-s) usually covers this entirely.
RATES = {"vcpuSecond": 0.000024, "gibSecond": 0.000003, "privateEndpointPerGb": 0.01,
         "logIngestPerGb": 2.30}
CAP_USD = 0.20
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_RUN = re.compile(r"[0-9a-f]{12}\Z")
_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")


class Hold(ValueError):
    pass


def _obj(value, what):
    if not isinstance(value, dict):
        raise Hold(f"{what} malformed")
    return value


def _strict(raw):
    def unique(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise Hold("duplicate JSON key")
            out[key] = value
        return out
    return json.loads(raw, object_pairs_hook=unique)


def _digest_hex(value, what):
    if not isinstance(value, str) or not value.startswith("sha256:") or not _SHA.match(value[7:]):
        raise Hold(f"{what} must be sha256:<64 lowercase hex>")
    return value[7:]


def check_plan(plan, plan_sha):
    p = _obj(plan, "plan")
    expected = {"schema", "subscriptionId", "runId", "helperDigest", "writerAssignmentName", "stopForwardAtUtc",
                "approvedBy", "soleWriter", *PINNED}
    if set(p) != expected or p["schema"] != SCHEMA:
        raise Hold("unexpected or missing plan fields")
    for key, value in PINNED.items():
        if p[key] != value:
            raise Hold(f"changed scope: {key} differs from the approved transfer")
    if not _UUID.match(str(p["subscriptionId"])) or not _UUID.match(str(p["writerAssignmentName"])):
        raise Hold("subscription and assignment names must be canonical lowercase UUIDs")
    if not _RUN.match(str(p["runId"])):
        raise Hold("runId must be 12 lowercase hex")
    helper = _digest_hex(p["helperDigest"], "helperDigest")
    if helper == p["manifestDigest"][7:]:
        raise Hold("helper and gateway digests must differ")
    if not _UTC.match(str(p["stopForwardAtUtc"])):
        raise Hold("stopForwardAtUtc must be YYYY-MM-DDTHH:MM:SSZ")
    for key in ("approvedBy", "soleWriter"):
        if not isinstance(p[key], str) or not p[key].strip():
            raise Hold(f"{key} required")
    if not _SHA.match(str(plan_sha)):
        raise Hold("plan SHA-256 required")
    run, sub = p["runId"], p["subscriptionId"]
    staging = f"/subscriptions/{sub}/resourceGroups/{p['stagingResourceGroup']}/providers/" \
              f"Microsoft.ContainerRegistry/registries/{p['stagingRegistry']}"
    window = f"/subscriptions/{sub}/resourceGroups/{p['windowResourceGroup']}/providers/"
    destination = window + f"Microsoft.ContainerRegistry/registries/{p['destinationRegistry']}"
    job = f"job-v43-gwpub-{run}"
    job_id = window + f"Microsoft.App/jobs/{job}"
    src, dst = f"{p['stagingRegistry']}.azurecr.io", f"{p['destinationRegistry']}.azurecr.io"
    tokens = [{"id": f"{staging}/tokens/v43gw-{run}-{k}", "scopeMap": f"{staging}/scopeMaps/v43gw-{run}-{k}",
               "actions": [f"repositories/{repo}/{a}" for a in actions], "createdStatus": "disabled"}
              for k, (repo, actions) in TOKENS.items()]
    grant = {"id": f"{destination}/providers/Microsoft.Authorization/roleAssignments/{p['writerAssignmentName']}",
             "scope": destination, "principal": window + f"Microsoft.ManagedIdentity/userAssignedIdentities/{IDENTITY}",
             "roleDefinitionId": f"/subscriptions/{sub}/providers/Microsoft.Authorization/roleDefinitions/{WRITER_ROLE}",
             "conditionRepositories": [p["repository"]]}
    seconds, vcpu, gib, gb = 900, 0.5, 1.0, 0.25   # replica timeout; ~52 MB image + helper pull, rounded up
    compute = seconds * (vcpu * RATES["vcpuSecond"] + gib * RATES["gibSecond"])
    network = gb * RATES["privateEndpointPerGb"]
    logs = 0.001 * RATES["logIngestPerGb"]
    bound = round(compute + network + logs, 4)
    if bound > CAP_USD:
        raise Hold("cost bound exceeds the $0.20 cap")
    return {
        "status": "offline_gateway_publish_plan", "writesAuthorized": False, "planSha256": plan_sha,
        # Describe the exact no-overrides request only; this module cannot send it.
        "startRequest": {
            "method": "POST",
            "url": f"https://management.azure.com{job_id}/start?api-version=2025-01-01",
            "headers": {"Content-Type": "application/json"},
            "bodyUtf8": "{}",
        },
        "resources": {"job": job_id,
                      "environment": window + f"Microsoft.App/managedEnvironments/{p['environment']}",
                      "identity": grant["principal"], "stagingRegistry": staging, "destinationRegistry": destination},
        "transfer": {"source": f"{src}/{p['repository']}@{p['manifestDigest']}",
                     "stagedTag": f"{src}/{p['repository']}:{p['tag']}",
                     "destination": f"{dst}/{p['repository']}:{p['tag']}",
                     "helper": f"{src}/{HELPER_REPOSITORY}@{p['helperDigest']}"},
        "stagingTokens": tokens, "destinationGrant": grant,
        "jobParameters": {"runId": run, "planSha256": plan_sha, "stopForwardAtUtc": p["stopForwardAtUtc"],
                          "stagingRegistryName": p["stagingRegistry"],
                          "destinationRegistryName": p["destinationRegistry"],
                          "helperDigestHex": helper, "gatewayDigestHex": p["manifestDigest"][7:],
                          "gatewayTag": p["tag"], "stagePublisher": True,
                          "secureByOperator": ["toolPullPassword", "sourceReadAuthFile"]},
        "costBoundUsd": {"computeWorstCase": round(compute, 4), "privateEndpointData": round(network, 4),
                         "logIngestion": round(logs, 4), "total": bound, "cap": CAP_USD,
                         "freeGrantLikely": "180,000 vCPU-s and 360,000 GiB-s per month",
                         "unpriced": ["confirm East US list rates", "staging registry region/egress",
                                      "NAT or firewall data processing on the job's outbound path"]},
        "soleWriter": p["soleWriter"],
    }


def stage_layout(archive, archive_sha, manifest_digest, out_dir):
    """Copy the pinned manifest and its blobs out of the archive into a fresh OCI layout, byte for byte."""
    if archive_sha != PINNED["archiveSha256"] or manifest_digest != PINNED["manifestDigest"]:
        raise Hold("changed scope: archive or manifest digest is not the approved one")
    with open(archive, "rb") as handle:
        if hashlib.sha256(handle.read()).hexdigest() != archive_sha:
            raise Hold("archive SHA-256 mismatch")
    out = Path(out_dir)
    if out.exists() or out.is_symlink():
        raise Hold("output directory must not exist")
    with tarfile.open(archive) as tar:
        members = {m.name: m for m in tar.getmembers() if m.isfile()}

        def blob(digest):
            hexd = _digest_hex(digest, "blob digest")
            member = members.get(f"blobs/sha256/{hexd}")
            data = tar.extractfile(member).read() if member else None
            if data is None or hashlib.sha256(data).hexdigest() != hexd:
                raise Hold(f"blob sha256:{hexd[:12]} missing or corrupt")
            return data

        raw = blob(manifest_digest)
        manifest = _strict(raw)
        if manifest.get("schemaVersion") != 2 or manifest.get("mediaType") != MANIFEST or "manifests" in manifest:
            raise Hold("pinned digest is not a single-platform OCI image manifest")
        config = _strict(blob(manifest["config"]["digest"]))
        if config.get("architecture") != "amd64" or config.get("os") != "linux":
            raise Hold("pinned manifest is not linux/amd64")
        wanted = [manifest["config"]] + list(manifest["layers"])
        payload = {d["digest"]: blob(d["digest"]) for d in wanted}
        if any(len(payload[d["digest"]]) != d["size"] for d in wanted):
            raise Hold("blob size differs from the manifest")
    (out / "blobs" / "sha256").mkdir(parents=True)
    for digest, data in {manifest_digest: raw, **payload}.items():
        (out / "blobs" / "sha256" / digest[7:]).write_bytes(data)
    (out / "oci-layout").write_text('{"imageLayoutVersion":"1.0.0"}')
    index = {"schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json",
             "manifests": [{"mediaType": MANIFEST, "digest": manifest_digest, "size": len(raw),
                            "annotations": {"org.opencontainers.image.ref.name": PINNED["tag"]}}]}
    (out / "index.json").write_text(json.dumps(index, separators=(",", ":")))
    return {"status": "staged_layout_ready", "layout": str(out), "manifestDigest": manifest_digest,
            "blobs": len(payload) + 1, "uploadReference": f"oci:{out}:{PINNED['tag']}"}


def verify_job(plan, plan_sha, job):
    want = check_plan(plan, plan_sha)
    params = want["jobParameters"]
    j = _obj(job, "job read-back")
    if str(j.get("id", "")).lower() != want["resources"]["job"].lower():
        raise Hold("changed scope: job ID differs")
    ident = _obj(j.get("identity"), "job identity")
    if ident.get("type") != "UserAssigned" or [k.lower() for k in _obj(
            ident.get("userAssignedIdentities"), "identities")] != [want["resources"]["identity"].lower()]:
        raise Hold("changed scope: job identity differs")
    props = _obj(j.get("properties"), "job properties")
    conf = _obj(props.get("configuration"), "job configuration")
    if str(props.get("environmentId", "")).lower() != want["resources"]["environment"].lower():
        raise Hold("changed scope: environment differs")
    trigger = _obj(conf.get("manualTriggerConfig"), "manual trigger")
    if conf.get("triggerType") != "Manual" or trigger.get("parallelism") != 1 or \
            trigger.get("replicaCompletionCount") != 1 or conf.get("replicaRetryLimit") != 0 or \
            conf.get("replicaTimeout") != 900 or conf.get("scheduleTriggerConfig") or conf.get("eventTriggerConfig"):
        raise Hold("changed scope: trigger, replicas, retries or timeout differ")
    containers = _obj(props.get("template"), "job template").get("containers")
    if not isinstance(containers, list) or len(containers) != 1:
        raise Hold("changed scope: exactly one container required")
    c = _obj(containers[0], "container")
    src = f"{params['stagingRegistryName']}.azurecr.io"
    args = ["gateway", "--run-id", params["runId"], "--plan-sha256", plan_sha, "--stop-forward-at-utc",
            params["stopForwardAtUtc"], "--source-server", src, "--destination-server",
            f"{params['destinationRegistryName']}.azurecr.io", "--source-authfile", "/run/publisher/source",
            "--repository", PINNED["repository"], "--tag", params["gatewayTag"], "--manifest-digest",
            PINNED["manifestDigest"], "--job-name", f"job-v43-gwpub-{params['runId']}"]
    if c.get("image") != want["transfer"]["helper"] or c.get("args") != args or c.get("command") not in (None, []):
        raise Hold("changed scope: helper image, command or arguments differ")
    res = _obj(c.get("resources"), "resources")
    if float(res.get("cpu", 0)) != 0.5 or res.get("memory") != "1Gi":
        raise Hold("changed scope: resources differ")
    # Access-bearing configuration: which token pulls the helper, which identity, which secrets and mounts.
    if str(j.get("location", "")).replace(" ", "").lower() != PINNED["location"] or \
            props.get("workloadProfileName") != "Consumption":
        raise Hold("changed scope: location or workload profile differs")
    regs = conf.get("registries")
    if not isinstance(regs, list) or len(regs) != 1 or _obj(regs[0], "registry").get("server") != src or \
            regs[0].get("username") != f"v43gw-{params['runId']}-tool-pull" or \
            regs[0].get("passwordSecretRef") != "gw-tool-pull" or regs[0].get("identity"):
        raise Hold("changed scope: helper pull is not exactly the tool-pull token")
    settings = conf.get("identitySettings")
    if not isinstance(settings, list) or len(settings) != 1 or \
            str(_obj(settings[0], "identity setting").get("identity", "")).lower() != \
            want["resources"]["identity"].lower() or settings[0].get("lifecycle") != "Main":
        raise Hold("changed scope: identity settings differ")
    secrets = conf.get("secrets")
    if not isinstance(secrets, list) or sorted(_obj(x, "secret").get("name") for x in secrets) != \
            ["gw-source-read", "gw-tool-pull"] or any(x.get("keyVaultUrl") or x.get("identity") for x in secrets):
        raise Hold("changed scope: secrets differ")
    vols = _obj(props.get("template"), "job template").get("volumes")
    if not isinstance(vols, list) or len(vols) != 1 or _obj(vols[0], "volume").get("name") != "source-auth" or \
            vols[0].get("storageType") != "Secret" or \
            [(_obj(x, "volume secret").get("secretRef"), x.get("path")) for x in vols[0].get("secrets") or []] != \
            [("gw-source-read", "source")]:
        raise Hold("changed scope: secret volume differs")
    mounts = c.get("volumeMounts")
    if not isinstance(mounts, list) or [(_obj(m, "mount").get("volumeName"), m.get("mountPath")) for m in mounts] \
            != [("source-auth", "/run/publisher")]:
        raise Hold("changed scope: volume mount differs")
    env = c.get("env")
    if not isinstance(env, list) or len(env) != 1 or _obj(env[0], "env").get("name") != "AZURE_CLIENT_ID" or \
            env[0].get("secretRef") or not _UUID.match(str(env[0].get("value"))):
        raise Hold("changed scope: container environment differs")
    if (props.get("template") or {}).get("initContainers"):
        raise Hold("changed scope: init containers present")
    return {"status": "job_matches_plan", "writesAuthorized": False, "startAuthorized": False}


def verify_registry(plan, plan_sha, registry):
    want = check_plan(plan, plan_sha)
    r = _obj(registry, "registry read-back")
    if str(r.get("id", "")).lower() != want["resources"]["destinationRegistry"].lower():
        raise Hold("not the destination registry")
    props = _obj(r.get("properties"), "registry properties")
    for key, value in REGISTRY_PROPERTIES.items():
        if type(props.get(key)) is not type(value) or props.get(key) != value:
            raise Hold(f"destination registry {key} is not {value!r}; the repository condition would not hold")
    return {"status": "registry_settings_match", "writesAuthorized": False}


def verify_receipt(plan, plan_sha, receipt, executions):
    want = check_plan(plan, plan_sha)
    r = _obj(receipt, "receipt")
    job = f"job-v43-gwpub-{want['jobParameters']['runId']}"
    rows = executions.get("value") if isinstance(executions, dict) else executions
    if isinstance(executions, dict) and executions.get("nextLink"):
        raise Hold("execution history has a continuation page; not complete")
    if not isinstance(rows, list) or len(rows) != 1:
        raise Hold("the job must have exactly one execution (no retry, no second start)")
    ex = _obj(rows[0], "execution")
    if r.get("schema") != "v43-gateway-publish-receipt/1" or r.get("planSha256") != plan_sha or \
            r.get("jobName") != job or r.get("executionName") != ex.get("name") or \
            not str(ex.get("id", "")).lower().startswith(want["resources"]["job"].lower() + "/executions/"):
        raise Hold("receipt is not this plan's one execution of this job")
    if r.get("retryAuthorized") is not False or r.get("overwriteAuthorized") is not False:
        raise Hold("receipt claims retry or overwrite authority")
    status = _obj(ex.get("properties"), "execution properties").get("status")
    ok = r.get("terminal") == "completed" and r.get("outcome") in VERIFIED
    consistent = {
        "copied_verified": r.get("copyAttempted") is True and r.get("destinationBefore") == "absent",
        "already_present_verified_no_write": r.get("copyAttempted") is False and
        r.get("destinationBefore") == "present_matching",
    }
    if ok and not consistent[r["outcome"]]:
        raise Hold("receipt fields contradict its outcome")
    if not ok and (r.get("terminal") != "held" or status == "Succeeded" or r.get("outcome") in VERIFIED or
                   r.get("destinationManifestDigest") is not None and r.get("outcome") != "uncertain"):
        raise Hold("a held receipt and its execution disagree")
    if ok and (status != "Succeeded" or r.get("manifestDigest") != PINNED["manifestDigest"] or
               r.get("destinationManifestDigest") != PINNED["manifestDigest"] or
               r.get("repository") != PINNED["repository"] or r.get("tag") != PINNED["tag"]):
        raise Hold("receipt and execution disagree on the verified manifest")
    return {"status": "verified" if ok else "held_by_publisher", "executionName": ex.get("name"),
            "executionStatus": status, "outcome": r.get("outcome"), "reason": r.get("reason"),
            "copyAttempted": r.get("copyAttempted"), "manifestDigest": PINNED["manifestDigest"],
            "retryAuthorized": False}


def verify_closeout(plan, plan_sha, receipt, closeout):
    want = check_plan(plan, plan_sha)
    r = _obj(receipt, "receipt")
    # A run stopped before it printed a receipt (timeout, crash) is closed with an explicit marker.
    no_receipt = r == {"schema": "v43-gateway-publish-no-receipt/1", "planSha256": plan_sha, "noReceipt": True}
    if r.get("planSha256") != plan_sha or (r.get("noReceipt") and not no_receipt):
        raise Hold("receipt is not this plan's")
    c = _obj(closeout, "closeout")
    tokens = _obj(c.get("tokens"), "token read-backs")
    if sorted(tokens) != sorted(t["id"] for t in want["stagingTokens"]):
        raise Hold("closeout must read back exactly the four run tokens")
    if any(_obj(v, "token").get("status") != "disabled" for v in tokens.values()):
        raise Hold("a staging token is still enabled")
    grant = _obj(c.get("destinationGrant"), "grant read-back")
    if grant.get("id") != want["destinationGrant"]["id"] or grant.get("status") != 404 or \
            grant.get("code") != "RoleAssignmentNotFound":
        raise Hold("destination write grant is not proven removed")
    observed = c.get("destinationTagDigest")
    verified = not no_receipt and r.get("terminal") == "completed" and r.get("outcome") in VERIFIED
    if verified and observed != PINNED["manifestDigest"]:
        raise Hold("destination tag no longer the pinned digest")
    if not verified and observed not in ("absent", "unknown") and \
            not (isinstance(observed, str) and observed.startswith("sha256:") and _SHA.match(observed[7:])):
        raise Hold("record the destination tag as a digest, absent or unknown")
    return {"status": "closed" if verified else "closed_after_hold", "tokensDisabled": len(tokens),
            "grantRemoved": True, "destinationTagObserved": observed, "publishVerified": verified,
            "stagingArtifactsDeleted": False,
            "note": "A disabled token stops new sign-ins; it does not prove earlier sessions ended."}


def _load(path):
    with open(path, "rb") as handle:
        return _strict(handle.read())


def _anchored(path, digest):
    with open(path, "rb") as handle:
        raw = handle.read()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise Hold("plan does not match its recorded SHA-256")
    return _strict(raw)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    mode, a = (argv[0], argv[1:]) if argv else ("", [])
    arity = {"check-plan": 2, "stage-layout": 4, "verify-job": 3, "verify-registry": 3, "verify-receipt": 4,
             "verify-closeout": 4}
    if arity.get(mode) != len(a):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        if mode == "stage-layout":
            result = stage_layout(*a)
        else:
            plan = _anchored(a[0], a[1])
            if mode == "check-plan":
                result = check_plan(plan, a[1])
            elif mode == "verify-job":
                result = verify_job(plan, a[1], _load(a[2]))
            elif mode == "verify-registry":
                result = verify_registry(plan, a[1], _load(a[2]))
            elif mode == "verify-receipt":
                result = verify_receipt(plan, a[1], _load(a[2]), _load(a[3]))
            else:
                result = verify_closeout(plan, a[1], _load(a[2]), _load(a[3]))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, tarfile.TarError, Hold) as exc:
        print(json.dumps({"hold": str(exc) or type(exc).__name__}), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
