#!/usr/bin/env python3
"""Build the start-time template for the ONE paid one-clip pilot execution. Offline.

Azure Container Apps replaces a job's *entire* template when an execution is started
with an override, so a hand-written override can silently drop FAL_KEY, the storage
settings or the safety switches. This tool reads the deployed job (the JSON of
``az containerapp job show -o json``), checks that it is exactly the reviewed pilot
template, and prints a template for ``az containerapp job start --yaml <file>`` that
differs from the deployed one in exactly two ways:

- args become ``one_clip_pilot_cli.py --run --enable-paid-run --job-id J
  --project-id P --owner-id O``;
- the four paid/readiness switches become "true".

Before anything is produced, the whole approved job is bound: its exact ARM ID,
location, environment and workload profile; identity type UserAssigned with only the
pilot identity; the Manual 1800 s / 0 retries / 1x1 configuration; the one secret and the
one registry with no extra fields set. Image digest, secret reference, identity,
storage, resources and the two hard-off switches are copied unchanged and verified. Anything unexpected prints HOLD and
exits 2 with no output template. It never calls Azure; starting the execution is
the owner's separately approved A10 step.

    python scripts/one_clip_start_template.py --job-json job.json --expected-image IMG \
        --job-id J --project-id P --owner-id O > start.json
"""
import argparse
import copy
import json
import sys
from uuid import UUID

JOB_NAME = "job-vr-oneclip-pilot01"
CONTAINER = "one-clip-pilot"
REGISTRY = "acrtextvideo1794671698.azurecr.io"
SWITCHES = ("ENABLE_FAL_ONE_CLIP", "ENABLE_PAID_FAL_WORKER",
            "ENABLE_ONE_CLIP_PILOT_READINESS", "ACKNOWLEDGE_PROVIDER_BILLING_RISK")
FIXED = {"ENABLE_WORKER_CONSUMPTION": "false", "ENABLE_LIVE_VIDEO_RENDERING": "false",
         "AZURE_JOBS_TABLE": "VideoJobs", "AZURE_BLOB_CONTAINER": "oneclip-pilot",
         "AZURE_STORAGE_ACCOUNT": "sttextvideo1794671698"}
ENV_NAMES = set(SWITCHES) | set(FIXED) | {"FAL_KEY", "AZURE_CLIENT_ID"}
PILOT_CLIENT_ID = "193eb049-ff71-4d54-9afc-44aa098f2ffc"
PILOT_IDENTITY_ID = ("/subscriptions/41fbffdc-1793-44f9-b70f-220ea8a9bc6c/resourceGroups/rg-textvideo-dev"
                     "/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-textvideo-oneclip-pilot-dev")
FAL_SECRET_URI = "https://kv-textvideo-1794671698.vault.azure.net/secrets/fal-api-key"
RG_ID = "/subscriptions/41fbffdc-1793-44f9-b70f-220ea8a9bc6c/resourceGroups/rg-textvideo-dev"
JOB_ID = RG_ID + "/providers/Microsoft.App/jobs/" + JOB_NAME
ENVIRONMENT_ID = RG_ID + "/providers/Microsoft.App/managedEnvironments/cae-textvideo-dev"
WORKLOAD_PROFILE = "Consumption"
LOCATIONS = ("eastus", "East US")   # the two spellings ARM returns; nothing else
# Fields Azure may return for these objects; anything else, or any of the "empty" ones
# carrying a value, is a HOLD.
CONFIG_KEYS = {"triggerType", "replicaTimeout", "replicaRetryLimit", "manualTriggerConfig", "secrets", "registries"}
CONFIG_EMPTY = {"scheduleTriggerConfig", "eventTriggerConfig", "identitySettings"}
SECRET_KEYS = {"name", "keyVaultUrl", "identity"}
SECRET_EMPTY = {"value"}
REGISTRY_KEYS = {"server", "identity"}
REGISTRY_EMPTY = {"username", "passwordSecretRef"}
HEX = set("0123456789abcdef")
TEMPLATE_KEYS = {"containers", "initContainers", "volumes"}
CONTAINER_KEYS = {"name", "image", "command", "args", "env", "resources", "probes", "volumeMounts"}


class Hold(ValueError):
    pass


def canonical(value, label):
    try:
        if str(UUID(value)) == value:
            return value
    except (TypeError, ValueError, AttributeError):
        pass
    raise Hold(f"{label} must be a canonical lowercase UUID")


def require(condition, reason):
    if not condition:
        raise Hold(reason)


def same_id(a, b):
    """ARM resource IDs compare case-insensitively."""
    return isinstance(a, str) and a.lower() == b.lower()


def exact_fields(obj, required, may_be_empty):
    """obj is a dict with every required key, and any other key is one Azure may return
    empty (None, '', [] or {}) and is empty."""
    if not isinstance(obj, dict) or not required <= set(obj):
        return False
    return all(key in required or (key in may_be_empty and obj[key] in (None, "", [], {})) for key in obj)


def valid_image(image):
    prefix = REGISTRY + "/textvideo-worker@sha256:"
    return (isinstance(image, str) and image.startswith(prefix)
            and len(image) == len(prefix) + 64 and set(image[len(prefix):]) <= HEX)


def build(job, *, expected_image, job_id, project_id, owner_id):
    ids = [canonical(v, n) for v, n in ((job_id, "job ID"), (project_id, "project ID"),
                                         (owner_id, "owner ID"))]
    require(valid_image(expected_image), "expected image is not the registry + 64 lowercase hex digest form")
    require(isinstance(job, dict) and job.get("name") == JOB_NAME, "not the pilot job")
    require(same_id(job.get("id"), JOB_ID), "job ARM ID is not the approved pilot job")
    require(job.get("location") in LOCATIONS, "job location is not East US")
    identity = job.get("identity")
    require(isinstance(identity, dict) and identity.get("type") == "UserAssigned",
            "identity type is not exactly UserAssigned")
    identities = identity.get("userAssignedIdentities")
    require(isinstance(identities, dict) and len(identities) == 1 and same_id(next(iter(identities)), PILOT_IDENTITY_ID),
            "job identity is not exactly the pilot identity")
    entry = next(iter(identities.values()))
    # The client ID may be omitted; when the field is present it must be exactly the pilot client.
    require(entry is None or (isinstance(entry, dict)
                              and ("clientId" not in entry or entry["clientId"] == PILOT_CLIENT_ID)),
            "pilot identity client ID differs")
    props = job.get("properties")
    require(isinstance(props, dict), "job properties missing")
    require(same_id(props.get("environmentId"), ENVIRONMENT_ID), "job environment is not cae-textvideo-dev")
    require(props.get("workloadProfileName") == WORKLOAD_PROFILE, "workload profile is not Consumption")
    config = props.get("configuration")
    require(isinstance(config, dict), "unexpected job configuration fields")
    # The live API returns configuration.dapr = null for this job; only exactly null is accepted.
    require(exact_fields({k: v for k, v in config.items() if not (k == "dapr" and v is None)}, CONFIG_KEYS, CONFIG_EMPTY),
            "unexpected job configuration fields")
    require(config.get("triggerType") == "Manual", "trigger is not Manual")
    require(config.get("replicaRetryLimit") == 0, "retry limit is not 0")
    require(config.get("replicaTimeout") == 1800, "replica timeout is not 1800")
    manual = config.get("manualTriggerConfig")
    require(exact_fields(manual, {"parallelism", "replicaCompletionCount"}, set())
            and manual.get("parallelism") == 1 and manual.get("replicaCompletionCount") == 1,
            "parallelism/completions are not 1/1")
    secrets = config.get("secrets")
    require(isinstance(secrets, list) and len(secrets) == 1 and exact_fields(secrets[0], SECRET_KEYS, SECRET_EMPTY)
            and secrets[0].get("name") == "fal-api-key"
            and secrets[0].get("keyVaultUrl") == FAL_SECRET_URI
            and same_id(secrets[0].get("identity"), PILOT_IDENTITY_ID),
            "secret is not exactly fal-api-key from the approved URI via the pilot identity")
    registries = config.get("registries")
    require(isinstance(registries, list) and len(registries) == 1
            and exact_fields(registries[0], REGISTRY_KEYS, REGISTRY_EMPTY)
            and registries[0].get("server") == REGISTRY
            and same_id(registries[0].get("identity"), PILOT_IDENTITY_ID),
            "registry is not exactly the approved ACR via the pilot identity")

    template = props.get("template")
    require(isinstance(template, dict) and set(template) <= TEMPLATE_KEYS, "unexpected template fields")
    require(not template.get("initContainers") and not template.get("volumes"),
            "init containers or volumes present")
    containers = template.get("containers")
    require(isinstance(containers, list) and len(containers) == 1, "not exactly one container")
    c = containers[0]
    require(isinstance(c, dict) and set(c) <= CONTAINER_KEYS, "unexpected container fields")
    require(not c.get("probes") and not c.get("volumeMounts"), "probes or mounts present")
    require(c.get("name") == CONTAINER, "container name differs")
    require(c.get("image") == expected_image, "image is not the expected digest")
    require(c.get("command") == ["python"], "command differs")
    require(c.get("args") == ["one_clip_pilot_cli.py", "--check"], "deployed args are not the --check default")
    res = c.get("resources")
    require(isinstance(res, dict) and set(res) <= {"cpu", "memory", "ephemeralStorage"}
            and res.get("cpu") == 0.5 and res.get("memory") == "1Gi"
            and res.get("ephemeralStorage") in (None, "", "2Gi"), "resources are not 0.5 vCPU / 1Gi")   # '' = unset (live API)

    env = c.get("env")
    require(isinstance(env, list) and all(isinstance(e, dict) for e in env), "env malformed")
    names = [e.get("name") for e in env]
    require(len(names) == len(set(names)) and set(names) == ENV_NAMES, "env names differ from the reviewed set")
    by_name = {e["name"]: e for e in env}
    require(by_name["FAL_KEY"] == {"name": "FAL_KEY", "secretRef": "fal-api-key"}, "FAL_KEY is not the secret reference")
    for name, value in FIXED.items():
        require(by_name[name] == {"name": name, "value": value}, f"{name} differs")
    for name in SWITCHES:
        require(by_name[name] == {"name": name, "value": "false"}, f"{name} is not deployed false")
    require(by_name["AZURE_CLIENT_ID"] == {"name": "AZURE_CLIENT_ID", "value": PILOT_CLIENT_ID},
            "AZURE_CLIENT_ID is not the pilot identity's client ID")

    out = copy.deepcopy(template)          # whole template: every field carried over
    run = out["containers"][0]
    run["args"] = ["one_clip_pilot_cli.py", "--run", "--enable-paid-run",
                   "--job-id", ids[0], "--project-id", ids[1], "--owner-id", ids[2]]
    for e in run["env"]:
        if e["name"] in SWITCHES:
            e["value"] = "true"
    return out


def changed_paths(a, b, path=""):
    """Every leaf path where a and b differ (deep, order-sensitive for lists)."""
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
    paths = ["containers[0].args"]
    paths += [f"containers[0].env[{i}].value" for i, e in enumerate(env) if e.get("name") in SWITCHES]
    return sorted(paths)


def main(argv=None):
    parser = argparse.ArgumentParser(description="One-clip paid-run start template (offline)")
    parser.add_argument("--job-json", required=True, help="az containerapp job show -o json output")
    parser.add_argument("--expected-image", required=True)
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--owner-id", required=True)
    args = parser.parse_args(argv)
    try:
        with open(args.job_json, encoding="utf-8-sig") as stream:
            job = json.load(stream)
        start = build(job, expected_image=args.expected_image, job_id=args.job_id,
                      project_id=args.project_id, owner_id=args.owner_id)
    except (OSError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, Hold) else "job JSON unreadable"
        print(f"HOLD: {reason}; no template written", file=sys.stderr)
        return 2
    deployed = job["properties"]["template"]
    changes = sorted(changed_paths(deployed, start))
    if changes != expected_paths(deployed):
        print("HOLD: unexpected template difference; no template written", file=sys.stderr)
        return 2
    print(json.dumps(start, indent=2, sort_keys=True))
    print("Changed from deployed: " + ", ".join(changes), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
