"""Reduce captured v4.3 private-path evidence without running any network calls.

The plan supplies exact expected hosts, scopes, principals and denial codes.
The reviewed capture tool must obtain the rows from those operations; the
reducer does not authenticate arbitrary operator-produced JSON or approve a run.
"""
from __future__ import annotations

from datetime import timedelta
import hashlib
import ipaddress
import re

from v43_restore_gate import _object, _time, RestoreHeld


# Positives are exercised by each workload that actually uses the dependency.
INSIDE = {
    ("blob", "api", "read"), ("blob", "worker", "write"), ("blob", "worker", "read"),
    ("table", "api", "write"), ("table", "api", "read"),
    ("table", "worker", "write"), ("table", "worker", "read"),
    ("queue", "api", "send"), ("queue", "worker", "receive"),
    ("vault", "probe", "get-test-secret"),
    ("acr", "api", "pull-pinned-image"), ("acr", "worker", "pull-pinned-image"),
}
# Owner decision (Scott Davis, 2026-12-07): retire only the two outside
# ACR pull probes. API execution ...03-77vuowu and worker ...05-ussz527
# each used its intended identity from the isolated outside network and got
# HTTP 403/DENIED at OAuth. The redacted reply indicated a client-IP block;
# Azure Monitor did not independently corroborate the cause. Neither job
# obtained registry access or reached a manifest request. Scott accepted the
# observed denial for both rows, not a proven firewall cause or manifest test.
# Keep the private successes, wrong-identity denials and all other rows.
OWNER_ACCEPTED_ACR_OUTSIDE = frozenset({
    ("acr", "api", "pull-pinned-image", "outside"),
    ("acr", "worker", "pull-pinned-image", "outside"),
})
REQUIRED = (
    {(*k, "inside") for k in INSIDE}
    | ({(*k, "outside") for k in INSIDE} - OWNER_ACCEPTED_ACR_OUTSIDE)
    | {(*k, "wrong-identity") for k in INSIDE}
)
_IMAGE_SHA = re.compile(r"sha256:[0-9a-f]{64}", re.ASCII)
_PRIVATE_NETWORKS = tuple(ipaddress.IPv4Network(x) for x in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


# Codes and bounded reason markers are captured by the service-specific
# collector, not invented from HTTP status. An unrecognized response holds.
def denial_evidence(dependency, path):
    network = path == "outside"
    if dependency in {"blob", "table", "queue"}:
        return (("AuthorizationFailure", "public_network_denied") if network else
                ("AuthorizationPermissionMismatch", "operation_permission_denied"))
    if dependency == "vault":
        return ("Forbidden", "ForbiddenByConnection" if network else "ForbiddenByRbac")
    return "DENIED", "client_ip_not_allowed" if network else "insufficient_repository_scope"


def denial_contract(dependency, path, planned):
    """Map the exact approved denial tuple to its wire status, without a fallback."""
    code, reason = denial_evidence(dependency, path)
    approved = planned.get("denyCode"), planned.get("denyReasonCode")
    if approved == (code, reason):
        return 403, code, reason
    if (dependency, path) == ("acr", "wrong-identity") and approved == ("UNAUTHORIZED", reason):
        return 401, "UNAUTHORIZED", reason
    raise RestoreHeld("negative case is missing its exact expected service response")


def _check_independent_storage_routes(expected):
    storage_account = None
    addresses = set()
    for dep in ("blob", "table", "queue"):
        rows = [r for k, r in expected.items() if k[0] == dep and k[-1] == "inside"]
        host, peer = rows[0].get("host"), rows[0].get("endpointIp")
        match = re.fullmatch(r"([a-z0-9]{3,24})\." + dep + r"\.core\.windows\.net", host, re.ASCII) if type(host) is str else None
        if (not match or (storage_account is not None and match[1] != storage_account) or
                any((r.get("host"), r.get("endpointIp")) != (host, peer) for r in rows)):
            raise RestoreHeld("Blob, Table and Queue each need their own canonical service route")
        storage_account = match[1]
        try:
            addresses.add(_private_ip(peer))
        except ValueError as exc:
            raise RestoreHeld("invalid planned storage private endpoint") from exc
    if len(addresses) != 3:
        raise RestoreHeld("Blob, Table and Queue require distinct private endpoints")


def _private_ip(value):
    if type(value) is not str:
        raise ValueError("expected an IPv4 address in dotted format")
    address = ipaddress.IPv4Address(value)
    if not any(address in x for x in _PRIVATE_NETWORKS):
        raise ValueError("expected an RFC 1918 address")
    return address


def _acr_pull(approved, row, *, staged, completed):
    digest = approved.get("imageDigest")
    mode = approved.get("authorizationMode")
    if (not isinstance(digest, str) or not _IMAGE_SHA.fullmatch(digest) or row.get("imageDigest") != digest or
            mode not in ("rbac", "rbac-abac") or row.get("authorizationMode") != mode or
            row.get("armAudienceEnabled") is not True):
        raise RestoreHeld("registry image or managed-identity authorization evidence is incomplete")
    registry = approved["host"]
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}\.azurecr\.io", registry, re.ASCII):
        raise RestoreHeld("registry hostname is not the approved ACR REST endpoint")
    data_pins, endpoints = approved.get("dataEndpoints"), row.get("dataEndpoints")
    if type(data_pins) is not dict or not data_pins or type(endpoints) is not dict or endpoints.keys() != data_pins.keys():
        raise RestoreHeld("dedicated registry endpoint evidence is missing")
    label = registry.removesuffix(".azurecr.io")
    data_host = re.compile(re.escape(label) + r"\.[a-z0-9]+\.data\.azurecr\.io", re.ASCII)
    for host, value in data_pins.items():
        actual = endpoints[host]
        try:
            peer = str(_private_ip(value))
        except ValueError as exc:
            raise RestoreHeld("registry data endpoint has no pinned private address") from exc
        if (not data_host.fullmatch(host) or type(actual) is not dict or
                set(actual) != {"resolvedIp", "peerIp", "atUtc"} or actual["resolvedIp"] != peer or
                actual["peerIp"] != peer or not staged < _time(actual["atUtc"]) <= completed):
            raise RestoreHeld("registry data endpoint did not match its pinned private route")
    transfer = row.get("layerTransfer")
    layer = approved.get("sampleLayerDigest")
    if (type(layer) is not str or not _IMAGE_SHA.fullmatch(layer) or type(transfer) is not dict or
            set(transfer) != {"host", "layerDigest", "bytesTransferred", "atUtc"} or
            not isinstance(transfer["host"], str) or transfer["host"] not in endpoints or
            transfer["layerDigest"] != layer or type(transfer["bytesTransferred"]) is not int or
            transfer["bytesTransferred"] <= 0 or
            not _time(endpoints[transfer["host"]]["atUtc"]) <= _time(transfer["atUtc"]) <= completed):
        raise RestoreHeld("registry login or manifest alone is not proof of a layer transfer")


def _key(row):
    if not isinstance(row, dict):
        raise RestoreHeld("invalid private dependency row")
    fields = tuple(row.get(k) for k in ("dependency", "workload", "operation", "path"))
    if not all(isinstance(item, str) for item in fields):
        raise RestoreHeld("invalid private dependency key")
    return fields


def _index(items):
    if not isinstance(items, list) or len(items) != len(REQUIRED):
        raise RestoreHeld("private proof needs every planned operation and denial")
    indexed = {}
    for row in items:
        key = _key(row)
        if key not in REQUIRED or key in indexed:
            raise RestoreHeld("duplicate or unexpected private dependency proof")
        indexed[key] = row
    return indexed


def verify_private_paths(plan_raw, evidence_raw, *, now, api_principal_id):
    plan, captured = _object(plan_raw), _object(evidence_raw)
    plan_sha = hashlib.sha256(plan_raw).hexdigest()
    if captured.get("planSha256") != plan_sha:
        raise RestoreHeld("private proof belongs to another plan")
    pin_at = _time(plan.get("stagedAtUtc"))
    stop = _time(plan.get("stopForwardAtUtc"))
    observed = _time(captured.get("observedAtUtc"))
    if now.utcoffset() != timedelta(0) or not pin_at < observed <= now < stop or now - observed > timedelta(minutes=2):
        raise RestoreHeld("private proof is stale or outside the window")
    want, rows = _index(plan.get("operations")), _index(captured.get("operations"))
    _check_independent_storage_routes(want)
    for dep, who, op, path in sorted(REQUIRED):
        key = (dep, who, op, path)
        approved, row = want[key], rows[key]
        bind = ("host", "fixtureId", "principalId", "sourceId")
        if not all(isinstance(approved.get(k), str) and approved[k] and approved[k] == row.get(k) for k in bind):
            raise RestoreHeld(f"wrong target, fixture or identity for {dep}/{who}/{op}/{path}")
        if row.get("bearerPrincipalVerified") is not True:
            raise RestoreHeld("the exact request principal was not verified")
        operation_time = _time(row.get("atUtc"))
        if not pin_at < operation_time <= observed:
            raise RestoreHeld(f"private proof operation is outside the capture window: {dep}")
        same_operation = want[(dep, who, op, "inside")]
        if path != "inside" and any(approved[k] != same_operation[k] for k in ("host", "fixtureId")):
            raise RestoreHeld("denial and success are not against the same fixture")
        if (path == "outside" and approved["principalId"] != same_operation["principalId"] or
                path == "wrong-identity" and approved["principalId"] == same_operation["principalId"]):
            raise RestoreHeld("denial is not paired with the correct identity")
        if dep == "vault" and path == "wrong-identity" and approved["principalId"] != api_principal_id:
            raise RestoreHeld("Vault wrong-identity denial must use the verified staged API principal")
        if (approved["sourceId"] == same_operation["sourceId"]) != (path != "outside"):
            raise RestoreHeld("inside and outside captures are not from the expected distinct sources")
        try:
            endpoint = _private_ip(same_operation.get("endpointIp"))
        except (TypeError, ValueError) as exc:
            raise RestoreHeld("invalid planned private endpoint") from exc
        if path in {"inside", "wrong-identity"} and (
                row.get("resolvedIp") != str(endpoint) or row.get("peerIp") != str(endpoint)):
            raise RestoreHeld(f"{dep} did not reach its pinned private endpoint")
        if path == "outside":
            try:
                peer = ipaddress.IPv4Address(row.get("peerIp"))
                if not peer.is_global or str(peer) == str(endpoint) or row.get("resolvedIp") != str(peer):
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise RestoreHeld("outside denial did not reach the public endpoint") from exc
        if dep == "acr" and (not isinstance(same_operation.get("imageDigest"), str) or
                             not _IMAGE_SHA.fullmatch(same_operation["imageDigest"]) or
                             approved.get("imageDigest") != same_operation["imageDigest"] or
                             row.get("imageDigest") != same_operation["imageDigest"]):
            raise RestoreHeld("registry image proof did not address the same pinned image")
        if dep == "vault" and (not isinstance(same_operation.get("versionId"), str) or
                               not same_operation["versionId"] or
                               approved.get("versionId") != same_operation["versionId"] or
                               row.get("requestedVersionId") != same_operation["versionId"]):
            raise RestoreHeld("Vault proof did not address the same pinned disposable version")
        status = row.get("status")
        if type(status) is not int:
            raise RestoreHeld(f"{dep} lacks an HTTP response")
        if path == "inside":
            if not 200 <= status < 300:
                raise RestoreHeld(f"{dep} private operation did not succeed")
            if dep == "acr":
                _acr_pull(approved, row, staged=pin_at, completed=operation_time)
            if dep == "vault" and row.get("versionId") != approved.get("versionId"):
                raise RestoreHeld("the expected disposable secret version was not proven")
            if dep == "vault" and (not isinstance(approved.get("versionId"), str) or not approved["versionId"]):
                raise RestoreHeld("the disposable secret version is not pinned")
        else:
            # Only the pinned wire contract with an independently classified cause can pass.
            if (status, row.get("code"), row.get("denialReasonCode")) != denial_contract(dep, path, approved):
                raise RestoreHeld(f"{dep} did not prove the specified {path} denial reason")
        if "secretValue" in row or "authorization" in row or "token" in row:
            raise RestoreHeld("private evidence must not contain a secret")
    return {"status": "private_path_proof_verified_offline", "planSha256": plan_sha,
            "evidenceSha256": hashlib.sha256(evidence_raw).hexdigest(), "cutoverAuthorized": False}


_TABLE_CODES = {
    "AuthorizationFailure": "public_network_denied",
    "AuthorizationPermissionMismatch": "operation_permission_denied",
}
_TABLE_MEDIA = frozenset(("application/json", "application/xml", "text/xml",
                          "application/atom+xml", "text/plain", "text/html",
                          "application/octet-stream", "other"))
_TABLE_ISSUES = frozenset(("duplicate_error_header", "unsupported_media_type",
                           "oversized_body", "invalid_body", "unknown_header_code",
                           "unknown_body_code", "conflicting_codes", "missing_code"))
_REQUEST_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def validate_table_error_evidence(record, *, accepted_code=None):
    """Allowlist the shapes saved by both the runner and its coordinator."""
    if type(record) is not dict or set(record) != {
        "headerPresent", "headerCode", "bodyCode", "mediaType", "requestId", "formatIssue",
    }:
        raise RestoreHeld("invalid Table denial telemetry")
    header, body = record["headerCode"], record["bodyCode"]
    media, rid, issue = (record[k] for k in ("mediaType", "requestId", "formatIssue"))
    if (type(record["headerPresent"]) is not bool or
            any(x is not None and (type(x) is not str or x not in _TABLE_CODES) for x in (header, body)) or
            (header is not None and not record["headerPresent"]) or
            (media is not None and (type(media) is not str or media not in _TABLE_MEDIA)) or
            (body is not None and media != "application/json") or
            (rid is not None and (type(rid) is not str or not _REQUEST_ID.fullmatch(rid))) or
            (issue is not None and (type(issue) is not str or issue not in _TABLE_ISSUES))):
        raise RestoreHeld("invalid Table denial telemetry")
    if accepted_code is not None and (
            issue is not None or media not in (None, "application/json") or
            record["headerPresent"] != (header is not None) or
            (header or body) != accepted_code or
            (header is not None and body is not None and header != body)):
        raise RestoreHeld("Table telemetry does not prove the accepted denial")
    return record
