#!/usr/bin/env python3
"""Build the start-time template for the ONE A20.2 collect execution. Offline.

Container Apps replaces a job's whole template when an execution starts with an
override, so a hand-written override could drop the identity's client ID, the
storage settings or the media-URL secret, or add a render key. This tool reads
the deployed collect job (``az containerapp job show -o json``), checks that it
is exactly the reviewed ``infra/one-clip-collect-job.bicep`` deployment with the
media-URL secret mounted, and prints a template that differs from the deployed
one in exactly two places:

- args become ``one_clip_collect_cli.py --collect-only --source fal-cdn``;
- ENABLE_ONE_CLIP_COLLECT becomes "true".

The owner-collected source is not run in this job (it needs Scott's file); it
runs from an owner Codespace with the same CLI.

Anything unexpected prints HOLD and exits 2 with no template. It never calls
Azure; starting the execution is the owner's separately approved live run.

    python scripts/one_clip_collect_start_template.py --job-json job.json \
        --expected-image IMG --expected-client-id CLIENT > start.json
"""
import argparse
import copy
import json
import sys
from uuid import UUID

JOB_NAME = "job-vr-oneclip-collect01"
CONTAINER = "one-clip-collect"
REGISTRY = "acrtextvideo1794671698.azurecr.io"
RG_ID = "/subscriptions/41fbffdc-1793-44f9-b70f-220ea8a9bc6c/resourceGroups/rg-textvideo-dev"
JOB_ID = RG_ID + "/providers/Microsoft.App/jobs/" + JOB_NAME
ENVIRONMENT_ID = RG_ID + "/providers/Microsoft.App/managedEnvironments/cae-textvideo-dev"
IDENTITY_ID = RG_ID + "/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-textvideo-oneclip-collect"
MEDIA_SECRET = "collect-media-url"
MEDIA_SECRET_URI = "https://kv-textvideo-1794671698.vault.azure.net/secrets/one-clip-collect-media-url"
SWITCH = "ENABLE_ONE_CLIP_COLLECT"
FIXED = {"AZURE_STORAGE_ACCOUNT": "sttextvideo1794671698", "AZURE_JOBS_TABLE": "VideoJobs",
         "AZURE_BLOB_CONTAINER": "oneclip-pilot"}
ENV_NAMES = set(FIXED) | {SWITCH, "AZURE_CLIENT_ID", "ONE_CLIP_COLLECT_MEDIA_URL"}
LOCATIONS = ("eastus", "East US")
CONFIG_KEYS = {"triggerType", "replicaTimeout", "replicaRetryLimit", "manualTriggerConfig", "secrets", "registries"}
CONFIG_EMPTY = {"scheduleTriggerConfig", "eventTriggerConfig", "identitySettings"}
SECRET_KEYS = {"name", "keyVaultUrl", "identity"}
SECRET_EMPTY = {"value"}
REGISTRY_KEYS = {"server", "identity"}
REGISTRY_EMPTY = {"username", "passwordSecretRef"}
TEMPLATE_KEYS = {"containers", "initContainers", "volumes"}
CONTAINER_KEYS = {"name", "image", "command", "args", "env", "resources", "probes", "volumeMounts"}
HEX = set("0123456789abcdef")
RUN_ARGS = ["one_clip_collect_cli.py", "--collect-only", "--source", "fal-cdn"]


class Hold(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise Hold(reason)


def canonical(value, label):
    try:
        if str(UUID(value)) == value:
            return value
    except (TypeError, ValueError, AttributeError):
        pass
    raise Hold(f"{label} must be a canonical lowercase UUID")


def same_id(a, b):
    return isinstance(a, str) and a.lower() == b.lower()


def exact_fields(obj, required, may_be_empty):
    if not isinstance(obj, dict) or not required <= set(obj):
        return False
    return all(k in required or (k in may_be_empty and obj[k] in (None, "", [], {})) for k in obj)


def valid_image(image):
    prefix = REGISTRY + "/textvideo-worker@sha256:"
    return (isinstance(image, str) and image.startswith(prefix)
            and len(image) == len(prefix) + 64 and set(image[len(prefix):]) <= HEX)


def build(job, *, expected_image, expected_client_id):
    client_id = canonical(expected_client_id, "expected client ID")
    require(valid_image(expected_image), "expected image is not the registry + 64 lowercase hex digest form")
    require(isinstance(job, dict) and job.get("name") == JOB_NAME, "not the collect job")
    require(same_id(job.get("id"), JOB_ID), "job ARM ID is not the approved collect job")
    require(job.get("location") in LOCATIONS, "job location is not East US")
    identity = job.get("identity")
    require(isinstance(identity, dict) and identity.get("type") == "UserAssigned",
            "identity type is not exactly UserAssigned")
    identities = identity.get("userAssignedIdentities")
    require(isinstance(identities, dict) and len(identities) == 1 and same_id(next(iter(identities)), IDENTITY_ID),
            "job identity is not exactly the collect identity")
    entry = next(iter(identities.values()))
    require(entry is None or (isinstance(entry, dict)
                              and ("clientId" not in entry or entry["clientId"] == client_id)),
            "collect identity client ID differs")
    props = job.get("properties")
    require(isinstance(props, dict), "job properties missing")
    require(same_id(props.get("environmentId"), ENVIRONMENT_ID), "job environment is not cae-textvideo-dev")
    require(props.get("workloadProfileName") == "Consumption", "workload profile is not Consumption")
    config = props.get("configuration")
    require(isinstance(config, dict), "unexpected job configuration fields")
    require(exact_fields({k: v for k, v in config.items() if not (k == "dapr" and v is None)}, CONFIG_KEYS, CONFIG_EMPTY),
            "unexpected job configuration fields")
    require(config.get("triggerType") == "Manual", "trigger is not Manual")
    require(config.get("replicaRetryLimit") == 0, "retry limit is not 0")
    require(config.get("replicaTimeout") == 600, "replica timeout is not 600")
    manual = config.get("manualTriggerConfig")
    require(exact_fields(manual, {"parallelism", "replicaCompletionCount"}, set())
            and manual.get("parallelism") == 1 and manual.get("replicaCompletionCount") == 1,
            "parallelism/completions are not 1/1")
    secrets = config.get("secrets")
    require(isinstance(secrets, list) and len(secrets) == 1 and exact_fields(secrets[0], SECRET_KEYS, SECRET_EMPTY)
            and secrets[0].get("name") == MEDIA_SECRET
            and secrets[0].get("keyVaultUrl") == MEDIA_SECRET_URI
            and same_id(secrets[0].get("identity"), IDENTITY_ID),
            "secret is not exactly the one media-URL secret via the collect identity")
    registries = config.get("registries")
    require(isinstance(registries, list) and len(registries) == 1
            and exact_fields(registries[0], REGISTRY_KEYS, REGISTRY_EMPTY)
            and registries[0].get("server") == REGISTRY
            and same_id(registries[0].get("identity"), IDENTITY_ID),
            "registry is not exactly the approved ACR via the collect identity")

    template = props.get("template")
    require(isinstance(template, dict) and set(template) <= TEMPLATE_KEYS, "unexpected template fields")
    require(not template.get("initContainers") and not template.get("volumes"), "init containers or volumes present")
    containers = template.get("containers")
    require(isinstance(containers, list) and len(containers) == 1, "not exactly one container")
    c = containers[0]
    require(isinstance(c, dict) and set(c) <= CONTAINER_KEYS, "unexpected container fields")
    require(not c.get("probes") and not c.get("volumeMounts"), "probes or mounts present")
    require(c.get("name") == CONTAINER, "container name differs")
    require(c.get("image") == expected_image, "image is not the expected digest")
    require(c.get("command") == ["python"], "command differs")
    require(c.get("args") == ["one_clip_collect_cli.py", "--check"], "deployed args are not the --check default")
    res = c.get("resources")
    require(isinstance(res, dict) and set(res) <= {"cpu", "memory", "ephemeralStorage"}
            and res.get("cpu") == 0.5 and res.get("memory") == "1Gi"
            and res.get("ephemeralStorage") in (None, "", "2Gi"), "resources are not 0.5 vCPU / 1Gi")
    env = c.get("env")
    require(isinstance(env, list) and all(isinstance(e, dict) for e in env), "env malformed")
    names = [e.get("name") for e in env]
    require(len(names) == len(set(names)) and set(names) == ENV_NAMES, "env names differ from the reviewed set")
    by_name = {e["name"]: e for e in env}
    for name, value in FIXED.items():
        require(by_name[name] == {"name": name, "value": value}, f"{name} differs")
    require(by_name[SWITCH] == {"name": SWITCH, "value": "false"}, f"{SWITCH} is not deployed false")
    require(by_name["AZURE_CLIENT_ID"] == {"name": "AZURE_CLIENT_ID", "value": client_id},
            "AZURE_CLIENT_ID is not the collect identity's client ID")
    require(by_name["ONE_CLIP_COLLECT_MEDIA_URL"] == {"name": "ONE_CLIP_COLLECT_MEDIA_URL", "secretRef": MEDIA_SECRET},
            "media URL is not the secret reference")

    out = copy.deepcopy(template)
    run = out["containers"][0]
    run["args"] = list(RUN_ARGS)
    for e in run["env"]:
        if e["name"] == SWITCH:
            e["value"] = "true"
    return out


def changed_paths(a, b, path=""):
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for key in sorted(set(a) | set(b)):
            if key not in a or key not in b:
                out.append(f"{path}.{key}".lstrip("."))
            else:
                out += changed_paths(a[key], b[key], f"{path}.{key}")
        return out
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return [path.lstrip(".")]
        out = []
        for i, (x, y) in enumerate(zip(a, b)):
            out += changed_paths(x, y, f"{path}[{i}]")
        return out
    return [] if a == b and type(a) is type(b) else [path.lstrip(".")]


def expected_paths(template):
    env = template["containers"][0]["env"]
    return sorted(["containers[0].args"] + [f"containers[0].env[{i}].value"
                                            for i, e in enumerate(env) if e.get("name") == SWITCH])


def main(argv=None):
    parser = argparse.ArgumentParser(description="A20.2 collect start template (offline)")
    parser.add_argument("--job-json", required=True)
    parser.add_argument("--expected-image", required=True)
    parser.add_argument("--expected-client-id", required=True)
    args = parser.parse_args(argv)
    try:
        with open(args.job_json, encoding="utf-8-sig") as stream:
            job = json.load(stream)
        start = build(job, expected_image=args.expected_image, expected_client_id=args.expected_client_id)
    except (OSError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, Hold) else "job JSON unreadable"
        print(f"HOLD: {reason}; no template written", file=sys.stderr)
        return 2
    changes = sorted(changed_paths(job["properties"]["template"], start))
    if changes != expected_paths(job["properties"]["template"]):
        print("HOLD: unexpected template difference; no template written", file=sys.stderr)
        return 2
    print(json.dumps(start, indent=2, sort_keys=True))
    print("Changed from deployed: " + ", ".join(changes), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
