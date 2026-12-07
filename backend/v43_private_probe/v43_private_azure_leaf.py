"""Callable runner binding for the approved named Azure Container Apps job.

Not a launch script. A reviewed image entrypoint must attest its packaged
files using an independent manifest, and the coordinator must preview/read
back the actual job and network before one explicitly approved start.
"""
from datetime import datetime, timezone
import http.client
import socket
import ssl

from v43_private_collect import _index, _split_fixture
from v43_private_envelope import decode_envelope
from v43_private_https import direct_https
from v43_private_named import NamedRun, _schedule, capture_named_receipt
from v43_private_native import Binding, native_bearer_factory
from v43_private_paths import denial_contract
from v43_private_wire import WireReply, acr_observe, storage_vault_observe, table_error_evidence
from v43_restore_gate import RestoreHeld, _object


# Output only fixed labels, allowlisted Azure error codes, and numeric status.
# In particular, unknown provider codes and exception messages never leave the runner.
_STORAGE_CODES = frozenset((
    "AuthorizationFailure", "AuthorizationPermissionMismatch", "AuthenticationFailed",
    "AuthorizationResourceTypeMismatch", "AuthorizationServiceMismatch",
    "BlobNotFound", "ContainerNotFound", "QueueNotFound", "TableNotFound",
    "EntityAlreadyExists", "BlobAlreadyExists", "InvalidHeaderValue",
))
_VAULT_CODES = frozenset(("Forbidden", "Unauthorized", "SecretNotFound"))
_VAULT_REASONS = frozenset(("ForbiddenByConnection", "ForbiddenByRbac"))
_ACR_CODES = frozenset(("DENIED", "UNAUTHORIZED", "MANIFEST_UNKNOWN", "BLOB_UNKNOWN", "TOOMANYREQUESTS"))
_REASON = {
    "managed identity did not return a credential": "credential_unavailable",
    "native credential is missing or expired": "credential_invalid_or_expired",
    "credential provenance did not match the named execution": "credential_provenance_mismatch",
    "registry native credential did not match named execution": "credential_provenance_mismatch",
    "named A record missing or ambiguous": "dns_missing_or_ambiguous",
    "registry stopped at token exchange, before the pinned manifest request": "registry_oauth_denied",
    "registry exact manifest request did not produce a verified denial": "registry_manifest_denial_mismatch",
    "registry did not return one attributable denial": "registry_denial_not_attributable",
    "unrecognized registry denial": "unrecognized_registry_denial",
    "unrecognized registry denial cause": "unrecognized_registry_denial_reason",
    "registry 401 lacked a bound insufficient-scope challenge": "registry_scope_challenge_unverified",
    "unrecognized Storage authorization response": "unrecognized_storage_denial",
    "unrecognized Table authorization response": "unrecognized_table_denial",
    "unrecognized Vault authorization response": "unrecognized_vault_denial",
    "the expected live denial did not occur": "expected_denial_missing",
    "denial did not match the specific service reason": "denial_reason_mismatch",
    "response did not bind to the exact target, identity and source": "response_binding_mismatch",
    "cutoff reached before operation": "cutoff_before_probe",
    "operation crossed cutoff or clock regressed": "probe_time_invalid",
    "invalid service XML": "invalid_xml",
    "invalid service JSON": "invalid_json",
    "ambiguous service header": "ambiguous_response_header",
    "expected direct redirect to the named registry data endpoint": "registry_redirect_missing",
    "invalid registry data redirect": "registry_redirect_invalid",
    "registry data redirect is outside the approved endpoint": "registry_redirect_out_of_scope",
    "actual registry data transfer did not match the pinned layer": "registry_layer_mismatch",
}


def _safe_reason(exc):
    if isinstance(exc, RestoreHeld) and len(exc.args) == 1 and type(exc.args[0]) is str:
        return _REASON.get(exc.args[0], "validation_held")
    for kind, label in ((socket.gaierror, "dns_lookup_failed"), (TimeoutError, "transport_timeout"),
                        (ssl.SSLError, "tls_failed"), (ConnectionError, "connection_failed"),
                        (http.client.HTTPException, "http_transport_failed")):
        if isinstance(exc, kind):
            return label
    return "unexpected_failure"


def _expected_probe(key, planned):
    dep, _, action, route = key
    if route != "inside":
        status, code, reason = denial_contract(dep, route, planned)
        return {"status": status, "code": code, "reason": reason}
    return {"status": {("blob", "write"): 201, ("table", "write"): 204,
                       ("queue", "send"): 201}.get((dep, action), 200)}


def _safe_error(dep, reply):
    if reply.status < 400:
        return {}
    if dep == "table":
        return {"tableDenial": table_error_evidence(reply)}
    if dep in ("blob", "queue"):
        codes = [v for k, v in reply.headers if k.lower() == "x-ms-error-code"]
        if len(codes) == 1 and type(codes[0]) is str and codes[0] in _STORAGE_CODES:
            return {"code": codes[0]}
        return {}
    if type(reply.body) is not bytes or len(reply.body) > 64_000:
        return {}
    doc = _object(reply.body)
    if dep == "vault":
        obj = doc.get("error")
        if type(obj) is not dict:
            return {}
        code = obj.get("code")
        info = {"code": code} if type(code) is str and code in _VAULT_CODES else {}
        inner = obj.get("innererror")
        subcode = inner.get("code") if type(inner) is dict else None
        if code == "Forbidden" and type(subcode) is str and subcode in _VAULT_REASONS:
            info["reason"] = subcode
        return info
    errors = doc.get("errors")
    if type(errors) is list and len(errors) == 1 and type(errors[0]) is dict:
        code = errors[0].get("code")
        if type(code) is str and code in _ACR_CODES:
            return {"code": code}
    return {}


def run_from_azure_environment(env, *, verify_package,
                               clock=lambda: datetime.now(timezone.utc),
                               credential_factory=None, transport_factory=direct_https, report_failure=None):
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
    fixture = _split_fixture(_object(plan), index)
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

    last = {}

    def observe(op):
        # Diagnostics follow the same request, never retry or change its decision.
        last.clear()
        last.update(key=op.key, step="prepare_request", actual={})

        def bearer(audience, deadline):
            last["step"] = "managed_identity"
            credential = native(audience, deadline)
            last["identityBound"] = (credential.principal_id, credential.source_id) == (
                op.principal_id, op.source_id)
            return credential

        def request(host, method, path, headers, body, ip, deadline):
            dep = op.key[0]
            step = "service_request"
            if dep == "acr":
                if host != op.host:
                    step = "registry_layer_download"
                elif path == "/oauth2/exchange":
                    step = "registry_oauth_exchange"
                elif path == "/oauth2/token":
                    step = "registry_repository_token"
                elif "/manifests/" in path:
                    step = "registry_manifest"
                else:
                    step = "registry_layer_redirect"
            last.update(step=step, actual={})
            response = transport(host, method, path, headers, body, ip, deadline)
            if (report_failure is not None and isinstance(response, WireReply) and
                    type(response.status) is int and 100 <= response.status <= 599):
                last["actual"]["status"] = response.status
                try:
                    last["actual"].update(_safe_error(dep, response))
                    if dep == "table":
                        last["actual"]["identityBound"] = last.get("identityBound") is True
                except Exception:
                    # Malformed telemetry never changes acceptance or hides the status.
                    pass
            return response

        try:
            if op.key[0] == "acr":
                return acr_observe(op, run_id=fixture.run_id, foundation_run_id=fixture.foundation_run_id,
                                   tenant_id=names["V43_CAPTURE_TENANT_ID"], native_bearer=bearer,
                                   request=request, clock=clock)
            return storage_vault_observe(op, fixture=fixture, native_bearer=bearer, request=request)
        except Exception as exc:
            last["reason"] = _safe_reason(exc)
            raise

    def on_failure(key, exc):
        current = last if last.get("key") == key else {}
        step = current.get("step", "probe_not_sent")
        expected = _expected_probe(key, index[key])
        stage_expected = {
            "registry_oauth_exchange": 200, "registry_repository_token": 200,
            "registry_layer_redirect": 307, "registry_layer_download": 200,
        }.get(step)
        request_expected = ({"status": stage_expected} if stage_expected is not None else
                            expected if step in ("service_request", "registry_manifest") else None)
        actual = current.get("actual", {})
        report_failure({
            "schema": "v43.private.probe-failure/1", "jobId": job.job_id, "execution": execution,
            "planSha256": plan_sha, "scheduleSha256": schedule_sha, "packageSha256": job.package_sha256,
            "jobPhase": job.phase, "probe": dict(zip(("dependency", "workload", "operation", "path"), key)),
            "step": step, "expectedProbe": expected, "expectedRequest": request_expected,
            "actual": actual, "reason": current.get("reason", _safe_reason(exc)),
        })

    return capture_named_receipt(plan, approved_plan_sha256=plan_sha, jobs=approved,
                                 approved_schedule_sha256=schedule_sha, run=run, api_principal_id=api_pid,
                                 observe=observe, attest_local_execution=lambda name: name == run and same_named_process() == b,
                                 clock=clock, on_probe_failure=on_failure if report_failure is not None else None)
