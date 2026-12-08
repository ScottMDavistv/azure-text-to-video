"""Pinned Storage and Key Vault request/response adapter; never invoked at import.

The enclosing named execution must supply its own Azure credential and a trusted
transport that measures TLS peers. Registry uses a separate observer because it
involves two hosts and repository-scoped authorization.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from email.utils import format_datetime
from datetime import datetime, timezone
import hashlib
import json
import re
from defusedxml import DefusedXmlException, ElementTree

from v43_private_collect import Connection, Fixture, Operation, Response, _route, _run_id
from v43_private_paths import _TABLE_CODES, _TABLE_MEDIA, _REQUEST_ID
from v43_restore_gate import RestoreHeld, _object, _unique


@dataclass(frozen=True, slots=True)
class NativeBearer:
    # Obtained in the named source; never serialize this object or pass it across hosts.
    principal_id: str
    source_id: str
    token: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class WireReply:
    connection: Connection
    status: int
    headers: tuple[tuple[str, str], ...] = field(repr=False)
    body: bytes = field(repr=False)


def _hold(text):
    raise RestoreHeld(text) from None


def _xml(body):
    if type(body) is not bytes or not 1 <= len(body) <= 64_000 or b"<!" in body:
        _hold("invalid bounded XML reply")
    try:
        return ElementTree.fromstring(body, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except (ElementTree.ParseError, DefusedXmlException):
        _hold("invalid service XML")


def _json(body):
    if len(body) > 64_000:
        _hold("oversized JSON reply")
    try:
        return _object(body)
    except (RestoreHeld, ValueError, TypeError):
        _hold("invalid service JSON")


def _one_header(headers, name):
    items = [value for key, value in headers if key.lower() == name]
    if len(items) > 1:
        _hold("ambiguous service header")
    return items[0] if items else None


def _table_json_constant(_):
    raise ValueError("invalid JSON constant")


def table_error_evidence(reply):
    """Return only bounded, typed response metadata; never copy service text."""
    def headers(name):
        return [value for key, value in reply.headers if key.lower() == name]

    codes = headers("x-ms-error-code")
    content_types = headers("content-type")
    ids = headers("x-ms-request-id")
    media = None
    if content_types:
        value = content_types[0]
        media = (value.split(";", 1)[0].strip().lower()
                 if len(content_types) == 1 and type(value) is str and
                 len(value) <= 256 and value.isascii() and "," not in value and
                 all(32 <= ord(c) < 127 for c in value) else "other")
        if media not in _TABLE_MEDIA:
            media = "other"
    request_id = (ids[0] if len(ids) == 1 and type(ids[0]) is str and
                  _REQUEST_ID.fullmatch(ids[0]) else None)
    header_code = (codes[0] if len(codes) == 1 and type(codes[0]) is str and
                   codes[0] in _TABLE_CODES else None)
    issue = ("duplicate_error_header" if len(codes) > 1 else
             "unknown_header_code" if codes and header_code is None else None)
    body_code = None
    if media not in (None, "application/json"):
        issue = issue or "unsupported_media_type"
    if type(reply.body) is not bytes:
        issue = issue or "invalid_body"
    elif len(reply.body) > 64_000:
        issue = issue or "oversized_body"
    elif reply.body:
        if media != "application/json":
            issue = issue or "unsupported_media_type"
        else:
            try:
                doc = json.loads(reply.body.decode("utf-8"), object_pairs_hook=_unique,
                                 parse_constant=_table_json_constant)
                fault = doc.get("odata.error") if type(doc) is dict else None
                # Do not accept a second ambiguous error envelope.
                code = (fault.get("code") if type(fault) is dict and "error" not in doc else None)
                if type(code) is not str or not code:
                    issue = issue or "invalid_body"
                elif code in _TABLE_CODES:
                    body_code = code
                else:
                    issue = issue or "unknown_body_code"
            except (RestoreHeld, UnicodeError, ValueError, RecursionError):
                issue = issue or "invalid_body"
    if header_code and body_code and header_code != body_code:
        issue = issue or "conflicting_codes"
    if not header_code and not body_code:
        issue = issue or "missing_code"
    return dict(headerPresent=bool(codes), headerCode=header_code, bodyCode=body_code,
                mediaType=media, requestId=request_id, formatIssue=issue)


def _storage_denial(reply):
    code = _one_header(reply.headers, "x-ms-error-code")
    reason = {"AuthorizationFailure": "public_network_denied",
              "AuthorizationPermissionMismatch": "operation_permission_denied"}.get(code)
    if reason is None:
        _hold("unrecognized Storage authorization response")
    return code, reason


def _vault_denial(reply):
    fault = _json(reply.body).get("error")
    inner = fault.get("innererror") if type(fault) is dict else None
    if (type(inner) is not dict or fault.get("code") != "Forbidden" or
            inner.get("code") not in ("ForbiddenByConnection", "ForbiddenByRbac")):
        _hold("unrecognized Vault authorization response")
    return "Forbidden", inner["code"]


def _fixture_request(operation, fixture):
    dep, workload, action, path = operation.key
    run = fixture.run_id
    explicit = fixture.foundation_run_id is not None
    foundation = fixture.foundation_run_id if explicit else run
    if not _run_id(run) or not _run_id(foundation):
        _hold("run ID is not an approved v4.3 window identifier")
    if fixture.account != "stv43" + foundation:
        _hold("refusing a storage account outside this window")
    canary = ("a18-proof-" if explicit else "v43-canary-") + run
    if fixture.vault != "kv-v43-" + foundation or fixture.canary != canary:
        _hold("refusing a vault or secret outside this window")
    name = "r4w-" + run
    marker = "v43-private-proof-" + run
    storage_headers = {"x-ms-version": "2023-11-03"}
    if dep == "vault":
        version = operation.version_id
        if (operation.host != fixture.vault + ".vault.azure.net" or
                not isinstance(version, str) or not re.fullmatch(r"[a-f0-9]{32}", version) or
                operation.fixture_id != fixture.canary):
            _hold("Vault request is not the pinned canary version")
        return "GET", "/secrets/" + fixture.canary + "/" + version + "?api-version=7.4", {}, None, None
    if dep not in ("blob", "table", "queue") or operation.host != fixture.account + f".{dep}.core.windows.net":
        _hold("Storage request is not pinned to an isolated service")
    if dep == "blob":
        key = "fixture-proof.bin"
        if operation.fixture_id != f"{name}/{key}":
            _hold("unexpected Blob fixture")
        route = "/" + operation.fixture_id
        data = marker.encode()
        if action == "write":
            headers = dict(storage_headers)
            headers.update({"If-None-Match": "*", "x-ms-blob-type": "BlockBlob",
                            "Content-Type": "application/octet-stream"})
            return "PUT", route, headers, data, data
        return "GET", route, storage_headers, None, data
    if dep == "table":
        table = "R4w" + run
        partition, row = "v43-private-proof", workload
        if workload not in ("api", "worker") or operation.fixture_id != f"{table}/{partition}/{row}":
            _hold("unexpected Table entity")
        entry = dict(PartitionKey=partition, RowKey=row, Proof=marker)
        headers = dict(storage_headers, Accept="application/json;odata=nometadata")
        if action == "write":
            headers.update({"Content-Type": "application/json", "Prefer": "return-no-content"})
            return "POST", "/" + table, headers, json.dumps(entry).encode(), entry
        return "GET", f"/{table}(PartitionKey='{partition}',RowKey='{row}')", headers, None, entry
    if operation.fixture_id != name + "/" + marker:
        _hold("unexpected Queue fixture")
    if action == "send":
        storage_headers["Content-Type"] = "application/xml"
        body = ("<QueueMessage><MessageText>" + marker + "</MessageText></QueueMessage>").encode()
        return "POST", "/" + name + "/messages?messagettl=600", storage_headers, body, marker
    return "GET", "/" + name + "/messages?numofmessages=1&visibilitytimeout=30", storage_headers, None, marker


def storage_vault_observe(
    operation: Operation, *, fixture: Fixture,
    native_bearer, request,
) -> Response:
    """Build one fixed, isolated request; perform it once through the trusted transport.

    native_bearer(audience, stop_at) uses that execution's native identity only;
    request(host, method, path, headers, body, private_ip, stop_at) must validate
    HTTPS and observe DNS and actual peer, with no redirects, retries or proxies.
    If Azure denies before the named request or returns an unfamiliar error, HOLD.
    """
    dep, _, action, phase = operation.key
    method, path, headers, body, expected = _fixture_request(operation, fixture)
    audience = "https://vault.azure.net" if dep == "vault" else "https://storage.azure.com"
    if dep != "vault":
        headers["x-ms-date"] = format_datetime(datetime.now(timezone.utc), usegmt=True)
    bearer = native_bearer(audience, operation.stop_at)
    if (not isinstance(bearer, NativeBearer) or bearer.principal_id != operation.principal_id or
            bearer.source_id != operation.source_id or not isinstance(bearer.token, str) or
            not re.fullmatch(r"[a-zA-Z0-9._~-]{1,16384}", bearer.token)):
        _hold("credential provenance did not match the named execution")
    private_peer = None if phase == "outside" else operation.private_ip
    reply = request(operation.host, method, path, dict(headers, Authorization="Bearer " + bearer.token),
                    body, private_peer, operation.stop_at)
    if not isinstance(reply, WireReply) or type(reply.status) is not int:
        _hold("missing direct service response")
    _route(reply.connection, private_peer)
    choice = dict(host=operation.host, fixture_id=operation.fixture_id,
                  principal_id=bearer.principal_id, source_id=bearer.source_id,
                  connection=reply.connection, status=reply.status,
                  requested_version=operation.version_id if dep == "vault" else None)
    if phase != "inside":
        if reply.status != 403:
            _hold("the expected live denial did not occur")
        if dep == "table":
            evidence = table_error_evidence(reply)
            if evidence["formatIssue"] is not None:
                _hold("unrecognized Table authorization response")
            code = evidence["headerCode"] or evidence["bodyCode"]
            reason = _TABLE_CODES[code]
            phase_code = ("AuthorizationFailure" if phase == "outside"
                          else "AuthorizationPermissionMismatch")
            expected = operation.expected_denial or (403, phase_code, _TABLE_CODES[phase_code])
            if code != phase_code or (reply.status, code, reason) != expected:
                _hold("denial did not match the specific service reason")
            return Response(**choice, service_code=code, service_reason=reason, table_denial=evidence)
        code, reason = _vault_denial(reply) if dep == "vault" else _storage_denial(reply)
        return Response(**choice, service_code=code, service_reason=reason)
    if dep == "vault":
        if reply.status != 200:
            _hold("Vault version read was not successful")
        payload = _json(reply.body)
        identifier = payload.get("id")
        version = operation.version_id
        if (type(identifier) is not str or
                identifier != "https://" + operation.host + "/secrets/" + fixture.canary + "/" + version or
                type(payload.get("value")) is not str):
            _hold("the exact canary version was not read")
        return Response(**choice, actual_version=version)
    if dep == "blob":
        if ((action == "write" and reply.status != 201) or
                (action == "read" and (reply.status != 200 or
                 hashlib.sha256(reply.body).digest() != hashlib.sha256(expected).digest()))):
            _hold("Blob fixture receipt does not match")
    elif dep == "table":
        if action == "write" and reply.status != 204:
            _hold("Table did not create the exact isolated entity")
        if action == "read":
            payload = _json(reply.body)
            if reply.status != 200 or not all(payload.get(k) == v for k, v in expected.items()):
                _hold("Table read did not match the exact fixture")
    elif action == "send":
        if reply.status != 201 or not _xml(reply.body).findtext("./QueueMessage/MessageId"):
            _hold("Queue did not return a send receipt")
    else:
        messages = list(_xml(reply.body))
        if (reply.status != 200 or len(messages) != 1 or messages[0].tag != "QueueMessage" or
                messages[0].findtext("MessageText") != expected or not messages[0].findtext("MessageId") or
                not messages[0].findtext("PopReceipt")):
            _hold("Queue did not return the isolated message")
    return Response(**choice)


def _acr_token(reply, expected_peer, key):
    _route(reply.connection, expected_peer)
    if reply.status != 200:
        _hold("registry stopped at token exchange, before the pinned manifest request")
    token = _json(reply.body).get(key)
    if not isinstance(token, str) or not re.fullmatch(r"[a-zA-Z0-9._~-]{1,16384}", token):
        _hold("invalid registry token response")
    return token


def _acr_scope_challenge(reply, host, fixture_id):
    """Return only a verified reason; never reuse or export the header."""
    value = _one_header(reply.headers, "www-authenticate")
    if type(value) is not str or len(value) > 2048 or not value.isascii():
        return None
    scheme = re.match(r"Bearer +", value, re.IGNORECASE | re.ASCII)
    if scheme is None:
        return None
    # Bound the grammar to one Bearer challenge with quoted, unescaped fields.
    # A comma inside a value is not a field separator.
    rest, fields = value[scheme.end():], {}
    parameter = re.compile(r' *([A-Za-z_]+) *= *"([\x20-\x21\x23-\x5b\x5d-\x7e]*)" *')
    for _ in range(5):
        match = parameter.match(rest)
        if match is None:
            return None
        name, field_value = match.groups()
        name = name.lower()
        if name in fields or name not in {"realm", "service", "scope", "error", "error_description"}:
            return None
        fields[name] = field_value
        rest = rest[match.end():]
        if not rest:
            break
        if not rest.startswith(","):
            return None
        rest = rest[1:]
        if not rest:
            return None
    if (rest or fields.get("realm") != "https://" + host + "/oauth2/token" or
            fields.get("service") != host or fields.get("scope") != "repository:" + fixture_id + ":pull" or
            fields.get("error") != "insufficient_scope"):
        return None
    return "insufficient_repository_scope"


def _acr_ip_denial_message(message):
    return type(message) is str and re.fullmatch(
        r"client with IP '[0-9.]{7,15}' is not allowed access\.?", message, re.IGNORECASE
    ) is not None


def _acr_denial(reply, phase, operation):
    faults = _json(reply.body).get("errors")
    if type(faults) is not list or len(faults) != 1 or type(faults[0]) is not dict:
        _hold("registry did not return one attributable denial")
    fault = faults[0]
    code, message = fault.get("code"), fault.get("message")
    if (reply.status, code, phase) == (401, "UNAUTHORIZED", "wrong-identity"):
        reason = _acr_scope_challenge(reply, operation.host, operation.fixture_id)
        if reason is not None:
            return code, reason
        _hold("registry 401 lacked a bound insufficient-scope challenge")
    if code != "DENIED" or not isinstance(message, str) or len(message) > 512:
        _hold("unrecognized registry denial")
    # These are narrow allowlist candidates, not claims about all ACR SKUs.
    # Unknown provider responses remain HOLD and never enter proof output.
    if phase == "outside" and _acr_ip_denial_message(message):
        # The IP in the response is the requesting client, not the registry peer.
        return code, "client_ip_not_allowed"
    if phase == "wrong-identity" and message in ("insufficient scope", "insufficient repository scope"):
        return code, "insufficient_repository_scope"
    _hold("unrecognized registry denial cause")


def acr_observe(operation: Operation, *, run_id, tenant_id, native_bearer,
                request, clock, foundation_run_id=None) -> Response:
    """Exact-repository, exact-manifest, single-layer observation.

    A network rejection at OAuth proves no manifest request happened. Hold it
    rather than exporting a token or claiming a failed exchange was a pull.
    """
    from urllib.parse import urlencode, urlsplit
    from v43_private_collect import Layer, _now

    dep, workload, action, phase = operation.key
    foundation = run_id if foundation_run_id is None else foundation_run_id
    if (not _run_id(run_id) or not _run_id(foundation) or
            not isinstance(tenant_id, str) or not re.fullmatch(r"[a-f0-9-]{36}", tenant_id) or
            operation.host != "acrv43" + foundation + ".azurecr.io" or dep != "acr" or
            workload not in ("api", "worker") or action != "pull-pinned-image" or
            operation.fixture_id != f"v43/{run_id}/{workload}" or
            not re.fullmatch(r"sha256:[0-9a-f]{64}", operation.image_digest or "") or
            not re.fullmatch(r"sha256:[0-9a-f]{64}", operation.sample_layer_digest or "")):
        _hold("registry operation is not bound to the isolated repository")
    expected_peer = None if phase == "outside" else operation.private_ip
    bearer = native_bearer("https://management.azure.com", operation.stop_at)
    if (not isinstance(bearer, NativeBearer) or bearer.principal_id != operation.principal_id or
            bearer.source_id != operation.source_id or not isinstance(bearer.token, str) or
            not re.fullmatch(r"[a-zA-Z0-9._~-]{1,16384}", bearer.token)):
        _hold("registry native credential did not match named execution")

    def call(method, path, headers, body=None):
        return request(operation.host, method, path, headers, body, expected_peer, operation.stop_at)

    form = {"Content-Type": "application/x-www-form-urlencoded"}
    refresh = _acr_token(call("POST", "/oauth2/exchange", form, urlencode({
        "grant_type": "access_token", "service": operation.host, "tenant": tenant_id,
        "access_token": bearer.token}).encode()), expected_peer, "refresh_token")
    access = _acr_token(call("POST", "/oauth2/token", form, urlencode({
        "grant_type": "refresh_token", "service": operation.host,
        "scope": "repository:" + operation.fixture_id + ":pull",
        "refresh_token": refresh}).encode()), expected_peer, "access_token")
    authorized = {"Authorization": "Bearer " + access,
                  "Accept": "application/vnd.oci.image.manifest.v1+json"}
    base = "/v2/" + operation.fixture_id
    result = call("GET", base + "/manifests/" + operation.image_digest, authorized)
    _route(result.connection, expected_peer)
    fields = dict(host=operation.host, fixture_id=operation.fixture_id,
                  principal_id=bearer.principal_id, source_id=bearer.source_id,
                  connection=result.connection, status=result.status,
                  requested_digest=operation.image_digest)
    if phase != "inside":
        contract = operation.expected_denial
        if result.status != (403 if contract is None else contract[0]):
            _hold("registry exact manifest request did not produce a verified denial")
        code, reason = _acr_denial(result, phase, operation)
        if contract is not None and (result.status, code, reason) != contract:
            _hold("denial did not match the specific service reason")
        return Response(**fields, service_code=code, service_reason=reason)
    if (result.status != 200 or "sha256:" + hashlib.sha256(result.body).hexdigest() != operation.image_digest or
            _one_header(result.headers, "docker-content-digest") != operation.image_digest):
        _hold("approved registry manifest did not match")
    # Do not dispatch a layer request unless the trusted manifest lists it once.
    # Registry manifests are bounded by the HTTPS client and re-hashed by the core.
    manifest = _object(result.body)
    descriptors = manifest.get("layers")
    matches = [item for item in descriptors if type(item) is dict and item.get("digest") == operation.sample_layer_digest] if type(descriptors) is list else []
    if len(matches) != 1 or type(matches[0].get("size")) is not int or not 1 <= matches[0]["size"] <= 16_777_216:
        _hold("registry manifest does not bind the approved sample layer")
    redirect = call("GET", base + "/blobs/" + operation.sample_layer_digest,
                    {"Authorization": "Bearer " + access})
    _route(redirect.connection, expected_peer)
    if redirect.status != 307:
        _hold("expected direct redirect to the named registry data endpoint")
    location = _one_header(redirect.headers, "location")
    if not location or len(location) > 8192 or any(not " " < ch < "\x7f" for ch in location):
        _hold("invalid registry data redirect")
    target = urlsplit(location)
    pins = dict(operation.data_endpoints)
    # HTTP origin-form uses "/" when the redirect URI has no path.
    request_path = target.path or "/"
    if (target.scheme != "https" or target.netloc not in pins or not request_path.startswith("/") or
            target.fragment or not target.query):
        _hold("registry data redirect is outside the approved endpoint")
    data_start = _now(clock)
    # Do not forward the registry bearer to the signed data URL. Neither value is logged.
    blob = request(target.netloc, "GET", request_path + "?" + target.query, {}, None,
                   pins[target.netloc], operation.stop_at)
    data_end = _now(clock)
    _route(blob.connection, pins[target.netloc])
    if (blob.status != 200 or len(blob.body) != matches[0]["size"] or
            "sha256:" + hashlib.sha256(blob.body).hexdigest() != operation.sample_layer_digest):
        _hold("actual registry data transfer did not match the pinned layer")
    return Response(**fields, manifest=result.body,
                    layer=Layer(host=target.netloc, connection=blob.connection, started_at=data_start,
                                finished_at=data_end, contents=blob.body))
