"""Exact non-secret settings supplied to a manually approved capture job."""
from dataclasses import asdict, fields
import hashlib
import re

from v43_private_collect import _dict_bytes
from v43_private_named import JobPin
from v43_restore_gate import RestoreHeld, _object

_ENV_PUBLIC = {
    "V43_CAPTURE_PACKAGE_SHA256", "V43_PRIVATE_PLAN_SHA256", "V43_WAVE_SCHEDULE_SHA256",
    "V43_PRIVATE_PLAN_JSON", "V43_WAVE_SCHEDULE_JSON", "V43_CAPTURE_JOB_ID",
    "V43_CAPTURE_TENANT_ID", "V43_API_PRINCIPAL_ID", "V43_CAPTURE_ENABLED",
}
_SHA = re.compile(r"[a-f0-9]{64}")
_ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")


def decode_envelope(env):
    """No raw keys, commands, access tokens, paths or dynamic Azure target inputs."""
    try:
        values = {k: env[k] for k in _ENV_PUBLIC}
    except (KeyError, TypeError):
        raise RestoreHeld("capture runner environment incomplete") from None
    if (any(type(v) is not str or not v or not v.isascii() for v in values.values()) or
            values["V43_CAPTURE_ENABLED"] != "true" or
            any(not _SHA.fullmatch(values[k]) for k in
                ("V43_CAPTURE_PACKAGE_SHA256", "V43_PRIVATE_PLAN_SHA256", "V43_WAVE_SCHEDULE_SHA256")) or
            any(not _ID.fullmatch(values[k]) for k in ("V43_CAPTURE_TENANT_ID", "V43_API_PRINCIPAL_ID"))):
        raise RestoreHeld("capture launch bindings invalid or disabled")
    p = values["V43_PRIVATE_PLAN_JSON"].encode()
    w = values["V43_WAVE_SCHEDULE_JSON"].encode()
    if (not 1 <= len(p) <= 32768 or not 1 <= len(w) <= 32768 or
            hashlib.sha256(p).hexdigest() != values["V43_PRIVATE_PLAN_SHA256"] or
            hashlib.sha256(w).hexdigest() != values["V43_WAVE_SCHEDULE_SHA256"]):
        raise RestoreHeld("capture plan or schedule bytes do not match the exact hashes")
    # Reuse the strict, duplicate-rejecting release JSON decoder, including on
    # each nested object. The schedule hash binds the exact canonical JSON list.
    data = _object(b'{"jobs":' + w + b'}')["jobs"]
    schema = {f.name for f in fields(JobPin)}
    if not isinstance(data, list) or not 1 <= len(data) <= 36:
        raise RestoreHeld("schedule is not a bounded list")
    jobs = []
    for job in data:
        if type(job) is not dict or set(job) != schema or not isinstance(job.get("keys"), list):
            raise RestoreHeld("runner slot shape does not match the schema")
        keys = job["keys"]
        if any(not isinstance(k, list) or any(type(x) is not str for x in k) for k in keys):
            raise RestoreHeld("runner slot keys are not exact")
        jobs.append(JobPin(**{**job, "keys": tuple(tuple(k) for k in keys)}))
    return values, p, tuple(jobs)


def encode_envelope(*, plan, jobs, job, tenant, api_principal_id):
    """Build the exact non-secret env schema for preview, with no Azure writes."""
    schedule = _dict_bytes([asdict(j) for j in jobs])
    env = {"V43_CAPTURE_ENABLED": "true", "V43_CAPTURE_JOB_ID": job.job_id,
           "V43_CAPTURE_TENANT_ID": tenant, "V43_API_PRINCIPAL_ID": api_principal_id,
           "V43_CAPTURE_PACKAGE_SHA256": job.package_sha256,
           "V43_PRIVATE_PLAN_JSON": plan.decode("ascii"),
           "V43_PRIVATE_PLAN_SHA256": hashlib.sha256(plan).hexdigest(),
           "V43_WAVE_SCHEDULE_JSON": schedule.decode("ascii"),
           "V43_WAVE_SCHEDULE_SHA256": hashlib.sha256(schedule).hexdigest()}
    decode_envelope(env)
    return env
