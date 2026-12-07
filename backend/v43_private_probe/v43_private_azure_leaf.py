"""Callable runner binding for the approved named Azure Container Apps job.

Not a launch script. A reviewed image entrypoint must attest its packaged
files using an independent manifest, and the coordinator must preview/read
back the actual job and network before one explicitly approved start.
"""
from datetime import datetime, timezone
import http.client
import re
import socket
import ssl

from v43_private_collect import _capture_row, _index, _now, _split_fixture
from v43_private_envelope import decode_envelope
from v43_private_https import DnsResolutionHeld, direct_https
from v43_private_named import NamedRun, _run_ids, _schedule, capture_named_receipt
from v43_private_native import Binding, native_bearer_factory
from v43_private_paths import denial_contract
from v43_private_wire import (
    WireReply, _acr_ip_denial_message, _vault_denial, acr_observe, storage_vault_observe, table_error_evidence,
)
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
_FOCUSED = {
    "acr-api-exchange": ("acr", "api", "pull-pinned-image", "outside"),
    "acr-worker-exchange": ("acr", "worker", "pull-pinned-image", "outside"),
    "vault-service-denial": ("vault", "probe", "get-test-secret", "outside"),
}
_FOCUSED_GROUPS = {
    "outside-api-missing": (
        ("acr", "api", "pull-pinned-image", "outside"),
        ("blob", "api", "read", "outside"),
        ("queue", "api", "send", "outside"),
        ("table", "api", "read", "outside"),
        ("table", "api", "write", "outside"),
    ),
    "outside-worker-missing": (
        ("acr", "worker", "pull-pinned-image", "outside"),
        ("blob", "worker", "read", "outside"),
        ("blob", "worker", "write", "outside"),
        ("queue", "worker", "receive", "outside"),
        ("table", "worker", "read", "outside"),
        ("table", "worker", "write", "outside"),
    ),
}
_FOCUSED_STOP = "focused observation captured; no acceptance receipt"
_REASON = {
    _FOCUSED_STOP: "focused_observation_only",
    "managed identity did not return a credential": "credential_unavailable",
    "native credential is missing or expired": "credential_invalid_or_expired",
    "credential provenance did not match the named execution": "credential_provenance_mismatch",
    "registry native credential did not match named execution": "credential_provenance_mismatch",
    "named A record missing or ambiguous": "dns_missing_or_ambiguous",
    "Vault outside DNS set is not bounded and all-public": "vault_dns_not_bounded_public",
    "Vault outside DNS set changed": "vault_dns_set_changed",
    "outside request did not reach a public peer": "dns_outside_peer_not_public",
    "request did not use the pinned private peer": "dns_private_peer_mismatch",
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


def _acr_exchange_reason(reply):
    """Classify one bounded JSON error without emitting any response text."""
    if type(reply.body) is not bytes or len(reply.body) > 64_000:
        return "unparseable"
    try:
        errors = _object(reply.body).get("errors")
    except (RestoreHeld, ValueError, TypeError, RecursionError):
        return "unparseable"
    if type(errors) is not list or len(errors) != 1 or type(errors[0]) is not dict:
        return "unparseable"
    fault = errors[0]
    message = fault.get("message")
    if message is None or message == "":
        return "absent"
    if type(message) is not str or len(message) > 512:
        return "unparseable"
    if (reply.status, fault.get("code")) == (403, "DENIED") and _acr_ip_denial_message(message):
        return "client_ip_not_allowed"
    return "other"


# Diagnostic phrases only, not a response-text allowlist or a PASS rule.
_ACR_REASON_PHRASES = (
    ("network_block", r"\b(?:firewall|network rules?|public network access|private endpoint|network access)\b"),
    ("ip_not_allowed", r"\b(?:client with ip|source ip|ip address)\b.{0,160}\b(?:not allowed|blocked|denied|restricted)\b"),
    ("scope_denial", r"\b(?:insufficient scope|repository scope|scope does not match)\b"),
    ("identity_denial", r"\b(?:authentication required|invalid token|expired token|invalid credentials|not authorized)\b"),
    ("disabled_public_access", r"\bpublic (?:network )?access(?: is)? disabled\b"),
)


def _acr_exchange_detail(reply):
    """Export fixed labels only: provider text, tokens, IPs, URLs and IDs never leave."""
    evidence = {"bodyShape": "unparseable", "hints": [], "requestIdPresent": False}
    matched = [v for k, v in reply.headers if k.lower() in ("x-ms-request-id", "x-ms-correlation-request-id")]
    evidence["requestIdPresent"] = len(matched) == 1 and type(matched[0]) is str and bool(re.fullmatch(r"[a-zA-Z0-9-]{8,128}", matched[0]))
    if type(reply.body) is not bytes or len(reply.body) > 64_000:
        return evidence
    try:
        doc = _object(reply.body)
    except (RestoreHeld, ValueError, TypeError, RecursionError):
        return evidence
    faults = doc.get("errors")
    if type(faults) is not list or len(faults) != 1 or type(faults[0]) is not dict:
        return evidence
    v = faults[0].get("message")
    if v is None or v == "":
        evidence["bodyShape"] = "message_absent"
    elif type(v) is str and len(v) <= 512:
        evidence["bodyShape"] = "message_present"
        # Bound work and suppress dynamic substrings. A match is a diagnostic clue only.
        msg = re.sub(r"https?://[^\s]+", " ", v, flags=re.IGNORECASE)
        evidence["hints"] = sorted(label for label, pattern in _ACR_REASON_PHRASES
                                   if re.search(pattern, msg, flags=re.IGNORECASE | re.ASCII))
    return evidence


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
    focus = env.get("V43_FOCUS_PROBE")
    focus_key = _FOCUSED.get(focus) if type(focus) is str else None
    group = _FOCUSED_GROUPS.get(focus) if type(focus) is str else None
    if focus is not None and (report_failure is None or job.phase != "outside" or
            (tuple(job.keys) != group if group is not None else focus_key is None or
             not job.keys or focus_key != job.keys[0])):
        raise RestoreHeld("focused probe must match the first pinned outside operation")
    all_hosts = {index[k]["host"] for k in job.keys}
    for k in job.keys:
        if k[0] == "acr":
            data = index[(*k[:3], "inside")].get("dataEndpoints", {})
            all_hosts.update(data)
    last = {}

    def capture_dns(summary):
        last["actual"]["dnsResolution"] = summary

    transport_options = {}
    vault_outside_key = ("vault", "probe", "get-test-secret", "outside")
    if vault_outside_key in job.keys:
        vault_host = index[vault_outside_key]["host"]
        vault_path = "/secrets/" + fixture.canary + "/" + index[vault_outside_key]["versionId"] + "?api-version=7.4"
        def verify_public_vault(reply):
            if reply.status != 403 or _vault_denial(reply) != ("Forbidden", "ForbiddenByConnection"):
                raise RestoreHeld("denial did not match the specific service reason")
            last["actual"]["verifiedVaultDenials"] = last["actual"].get("verifiedVaultDenials", 0) + 1
        transport_options = {"dns_observer": capture_dns,
                             "vault_all_public": (vault_host, vault_path, verify_public_vault)}
    transport = transport_factory(stop, allow_hosts=tuple(sorted(all_hosts)), **transport_options)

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
            if focus is not None:
                acr_exchange = dep == "acr" and method == "POST" and path == "/oauth2/exchange"
                vault_get = (dep == "vault" and method == "GET" and path.startswith("/secrets/")
                             and path.endswith("/" + op.version_id + "?api-version=7.4") and body is None)
                scoped_storage = group is not None and dep in ("blob", "table", "queue") and op.key in group
                if (host != op.host or
                    (op.key not in group if group is not None else focus_key != op.key) or
                    not (acr_exchange or vault_get or scoped_storage)):
                    raise RestoreHeld("focused probe attempted a request outside its one approved step")
            last.update(step=step, actual={})
            response = transport(host, method, path, headers, body, ip, deadline)
            if op.key == vault_outside_key:
                response, count = response
                if (type(count) is not int or not 1 <= count <= 8 or
                    last["actual"].get("dnsResolution") != {"answerCount": count, "addressClass": "public"}
                    or last["actual"].get("verifiedVaultDenials") != count):
                    raise RestoreHeld("denial did not match the specific service reason")
            if (report_failure is not None and isinstance(response, WireReply) and
                    type(response.status) is int and 100 <= response.status <= 599):
                last["actual"]["status"] = response.status
                try:
                    if dep == "acr" and op.key[3] == "outside" and step == "registry_oauth_exchange" and response.status >= 400:
                        last["actual"]["oauthDenialReason"] = _acr_exchange_reason(response)
                        last["actual"]["oauthDenialDetail"] = _acr_exchange_detail(response)
                    last["actual"].update(_safe_error(dep, response))
                    if dep == "table" or focus is not None:
                        last["actual"]["identityBound"] = last.get("identityBound") is True
                except Exception:
                    # Malformed telemetry never changes acceptance or hides the status.
                    pass
            if focus is not None and dep == "acr":
                raise RestoreHeld(_FOCUSED_STOP)
            return response

        try:
            if focus is not None:
                if (op.key not in group if group is not None else op.key != focus_key) or op.host != index[op.key]["host"]:
                    raise RestoreHeld("focused probe does not match the approved plan")
            if op.key[0] == "acr":
                return acr_observe(op, run_id=fixture.run_id, foundation_run_id=fixture.foundation_run_id,
                                   tenant_id=names["V43_CAPTURE_TENANT_ID"], native_bearer=bearer,
                                   request=request, clock=clock)
            answer = storage_vault_observe(op, fixture=fixture, native_bearer=bearer, request=request)
            if focus == "vault-service-denial":
                if (answer.status, answer.service_code, answer.service_reason) != op.expected_denial:
                    raise RestoreHeld("denial did not match the specific service reason")
                last["actual"]["exactVaultDenialVerified"] = True
                raise RestoreHeld(_FOCUSED_STOP)
            return answer
        except Exception as exc:
            if op.key[0] == "vault" and op.key[3] == "outside" and type(exc) is DnsResolutionHeld:
                last["actual"]["dnsResolution"] = exc.dns_evidence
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
            **({"diagnosticsOnly": True} if focus is not None else {}),
        })

    if group is not None:
        # Each row is isolated from the others. Do not emit a named batch
        # acceptance receipt, no matter how many checks verify.
        _run_ids(run, require_replica=False)
        if run.job not in approved or same_named_process() != b:
            raise RestoreHeld("local runtime has not been independently bound")
        start = _now(clock)
        if not opened < start < stop:
            raise RestoreHeld("named runner outside the approved window")
        previous = start
        for key in group:
            try:
                row, previous = _capture_row(index, key, opened, stop, previous, observe, clock)
            except Exception as exc:
                on_failure(key, exc)
            else:
                report_failure({
                    "schema": "v43.private.incremental/1", "diagnosticsOnly": True,
                    "jobId": job.job_id, "execution": execution, "planSha256": plan_sha,
                    "scheduleSha256": schedule_sha, "packageSha256": job.package_sha256,
                    "jobPhase": job.phase, "checkDisposition": "verified", "observation": row,
                })
        raise RestoreHeld(_FOCUSED_STOP)
    return capture_named_receipt(plan, approved_plan_sha256=plan_sha, jobs=approved,
                                 approved_schedule_sha256=schedule_sha, run=run, api_principal_id=api_pid,
                                 observe=observe, attest_local_execution=lambda name: name == run and same_named_process() == b,
                                 clock=clock, on_probe_failure=on_failure if report_failure is not None else None)
