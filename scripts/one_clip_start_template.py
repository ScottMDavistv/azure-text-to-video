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

Image digest, secret reference, identity, storage, resources and the two hard-off
switches are copied unchanged and verified. Anything unexpected prints HOLD and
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


def build(job, *, expected_image, job_id, project_id, owner_id):
    ids = [canonical(v, n) for v, n in ((job_id, "job ID"), (project_id, "project ID"),
                                         (owner_id, "owner ID"))]
    require(isinstance(job, dict) and job.get("name") == JOB_NAME, "not the pilot job")
    props = job.get("properties")
    require(isinstance(props, dict), "job properties missing")
    config = props.get("configuration") or {}
    require(config.get("triggerType") == "Manual", "trigger is not Manual")
    require(config.get("replicaRetryLimit") == 0, "retry limit is not 0")
    require(config.get("replicaTimeout") == 1800, "replica timeout is not 1800")
    manual = config.get("manualTriggerConfig") or {}
    require(manual.get("parallelism") == 1 and manual.get("replicaCompletionCount") == 1,
            "parallelism/completions are not 1/1")
    secrets = config.get("secrets") or []
    require([s.get("name") for s in secrets] == ["fal-api-key"], "secrets are not exactly fal-api-key")
    require([r.get("server") for r in config.get("registries") or []] == [REGISTRY],
            "registry is not the approved ACR")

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
    require(c.get("image") == expected_image and expected_image.startswith(REGISTRY + "/textvideo-worker@sha256:")
            and len(expected_image.split("@sha256:")[1]) == 64, "image is not the expected digest")
    require(c.get("command") == ["python"], "command differs")
    require(c.get("args") == ["one_clip_pilot_cli.py", "--check"], "deployed args are not the --check default")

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
    client = by_name["AZURE_CLIENT_ID"]
    require(set(client) == {"name", "value"}, "AZURE_CLIENT_ID malformed")
    canonical(client["value"], "AZURE_CLIENT_ID")

    out = {"containers": [copy.deepcopy(c)]}
    run = out["containers"][0]
    run["args"] = ["one_clip_pilot_cli.py", "--run", "--enable-paid-run",
                   "--job-id", ids[0], "--project-id", ids[1], "--owner-id", ids[2]]
    for e in run["env"]:
        if e["name"] in SWITCHES:
            e["value"] = "true"
    return out


def diff_summary(deployed, start):
    a, b = deployed["containers"][0], start["containers"][0]
    changed = sorted(k for k in set(a) | set(b) if k != "env" and a.get(k) != b.get(k))
    env_a = {e["name"]: e for e in a["env"]}
    env_b = {e["name"]: e for e in b["env"]}
    changed += sorted("env." + n for n in env_a if env_a[n] != env_b.get(n))
    return changed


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
    changes = diff_summary(job["properties"]["template"], start)
    expected = ["args"] + sorted("env." + n for n in SWITCHES)
    if changes != expected:
        print("HOLD: unexpected template difference; no template written", file=sys.stderr)
        return 2
    print(json.dumps(start, indent=2, sort_keys=True))
    print("Changed from deployed: " + ", ".join(changes), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
