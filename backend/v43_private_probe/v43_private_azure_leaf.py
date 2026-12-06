"""Callable runner binding for the approved named Azure Container Apps job.

Not a launch script. A reviewed image entrypoint must attest its packaged
files using an independent manifest, and the coordinator must preview/read
back the actual job and network before one explicitly approved start.
"""
from datetime import datetime, timezone

from v43_private_collect import _index
from v43_private_envelope import decode_envelope
from v43_private_https import direct_https
from v43_private_named import NamedRun, _schedule, capture_named_receipt
from v43_private_native import Binding, native_bearer_factory
from v43_private_wire import Fixture, acr_observe, storage_vault_observe
from v43_restore_gate import RestoreHeld


def run_from_azure_environment(env, *, verify_package,
                               clock=lambda: datetime.now(timezone.utc),
                               credential_factory=None, transport_factory=direct_https):
    """Produce a sanitized exact-source receipt without printing or sending it.

    env comes from the named process. verify_package reads an independent
    approved local manifest. The runner does not read registry management settings.
    """
    names, plan, jobs = decode_envelope(env)
    plan_sha = names["V43_PRIVATE_PLAN_SHA256"]
    schedule_sha = names["V43_WAVE_SCHEDULE_SHA256"]
    api_pid = names["V43_API_PRINCIPAL_ID"]
    index, opened, stop = _index(plan, plan_sha, api_pid)
    approved = _schedule(jobs, index, schedule_sha)
    matches = [j for j in approved if j.job_id == names["V43_CAPTURE_JOB_ID"]]
    if len(matches) != 1:
        raise RestoreHeld("named runtime does not map to one approved slot")
    job = matches[0]
    env_job = env.get("CONTAINER_APP_JOB_NAME")
    execution = env.get("CONTAINER_APP_JOB_EXECUTION_NAME")
    if (env_job != job.job_id.rsplit("/", 1)[-1] or not isinstance(execution, str) or
            not execution.startswith(env_job + "-") or
            job.package_sha256 != names["V43_CAPTURE_PACKAGE_SHA256"] or
            not opened < clock() < stop or verify_package(job.package_sha256) is not True):
        raise RestoreHeld("wrong platform execution or unverified runner bytes")
    # Replica is bound by the coordinator using exact ARM replica + log readback.
    run = NamedRun(job, execution, None)
    # This expects a Container Apps native credential environment, not arbitrary IMDS fallback.
    # Never print or forward IDENTITY_HEADER or any bearer material.
    if not env.get("IDENTITY_ENDPOINT") or not env.get("IDENTITY_HEADER"):
        raise RestoreHeld("Container Apps native identity endpoint not present")
    b = Binding(job.source_id, execution, job.client_id, job.principal_id, job.identity_resource_id)

    def same_named_process():
        if env.get("CONTAINER_APP_JOB_EXECUTION_NAME") != execution or env.get("CONTAINER_APP_JOB_NAME") != env_job:
            raise RestoreHeld("local platform execution changed")
        return b

    native = native_bearer_factory(b, verified_readback=same_named_process, expected_deadline=stop,
                                   clock=clock, credential_factory=credential_factory)
    all_hosts = {index[k]["host"] for k in job.keys}
    for k in job.keys:
        if k[0] == "acr":
            data = index[(*k[:3], "inside")].get("dataEndpoints", {})
            all_hosts.update(data)
    transport = transport_factory(stop, allow_hosts=tuple(sorted(all_hosts)))

    # The run ID must match all planned service names. No environment string chooses it.
    inside_blob = {p["host"] for k,p in index.items() if k[0] == "blob" and k[3] == "inside"}
    if len(inside_blob) != 1:
        raise RestoreHeld("ambiguous isolated Storage host")
    account = next(iter(inside_blob)).removesuffix(".blob.core.windows.net")
    run_id = account.removeprefix("stv43")
    fixture = Fixture(run_id, account, "kv-v43-" + run_id, "v43-canary-" + run_id)

    def observe(op):
        # The actual wire adapters perform the exact in-scope host/fixture checks.
        if op.key[0] == "acr":
            return acr_observe(op, run_id=run_id, tenant_id=names["V43_CAPTURE_TENANT_ID"], native_bearer=native,
                               request=transport, clock=clock)
        return storage_vault_observe(op, fixture=fixture, native_bearer=native, request=transport)

    return capture_named_receipt(plan, approved_plan_sha256=plan_sha, jobs=approved,
                                 approved_schedule_sha256=schedule_sha, run=run, api_principal_id=api_pid,
                                 observe=observe, attest_local_execution=lambda name: name == run and same_named_process() == b,
                                 clock=clock)
