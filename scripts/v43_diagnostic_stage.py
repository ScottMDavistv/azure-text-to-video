"""Verify focused diagnostic staging from an approved definition and trusted ARM reads."""

from copy import deepcopy
import json
import re

from v43_restore_gate import RestoreHeld

_DIGEST = re.compile(r"[a-z0-9][a-z0-9./_-]*@sha256:[0-9a-f]{64}", re.ASCII)


def _template(template):
    """Normalize only ARM's representations of unset container storage."""
    template = deepcopy(template)
    if type(template) is not dict or type(template.get("containers")) is not list:
        raise RestoreHeld("diagnostic template is missing")
    for container in template["containers"]:
        if type(container) is not dict or type(container.get("resources")) is not dict:
            raise RestoreHeld("diagnostic container resources are missing")
        resources = container["resources"]
        if resources.get("ephemeralStorage") in (None, ""):
            resources.pop("ephemeralStorage", None)
    return template


def verify_diagnostic_stage(*, expected, job, history):
    """Pass only for the exact manual job and complete, empty execution history.

    The caller must supply the independently pinned preview projection and the
    direct, unmodified ARM execution-list response for that exact job ID. This
    performs no starts or writes and is not registry or private-path acceptance.
    """
    if (type(expected) is not dict or type(job) is not dict or
            set(expected) != {"id", "location", "environmentId", "identity", "configuration", "template"} or
            expected["location"] != "eastus" or not isinstance(expected["id"], str) or
            not expected["id"].startswith("/subscriptions/") or
            "/providers/Microsoft.App/jobs/job-v43-acr-verify-" not in expected["id"]):
        raise RestoreHeld("diagnostic stage inputs are not pinned")
    properties = job.get("properties")
    if (type(properties) is not dict or properties.get("provisioningState") != "Succeeded" or
            job.get("id") != expected["id"] or job.get("location") not in ("eastus", "East US")):
        raise RestoreHeld("diagnostic job, provisioning state or region differs")
    plan_template, observed_template = _template(expected["template"]), _template(properties.get("template"))
    config = expected["configuration"]
    if (len(plan_template["containers"]) != 1 or plan_template.get("initContainers") not in (None, []) or
            type(config) is not dict or config.get("triggerType") != "Manual" or
            config.get("manualTriggerConfig") != {"parallelism": 1, "replicaCompletionCount": 1} or
            type(config.get("replicaRetryLimit")) is not int or config["replicaRetryLimit"] != 0 or
            type(config.get("replicaTimeout")) is not int or config["replicaTimeout"] != 45):
        raise RestoreHeld("focused diagnostic is not a single manual execution with zero retries")
    image = plan_template["containers"][0].get("image")
    if not isinstance(image, str) or not _DIGEST.fullmatch(image):
        raise RestoreHeld("expected image is not digest-pinned")
    canonical = lambda value: json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    pairs = ((expected["environmentId"], properties.get("environmentId")),
             (expected["identity"], job.get("identity")),
             (config, properties.get("configuration")), (plan_template, observed_template))
    if any(canonical(left) != canonical(right) for left, right in pairs):
        raise RestoreHeld("diagnostic environment, identity, configuration or image drifted")
    if type(history) is not dict or history.get("value") != [] or history.get("nextLink") not in (None, ""):
        raise RestoreHeld("diagnostic execution history is not complete and empty")
    return {"jobId": expected["id"], "image": image, "executions": 0, "status": "staged_verified"}
