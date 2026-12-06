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
REQUIRED = (
    {(*k, "inside") for k in INSIDE}
    | {(*k, "outside") for k in INSIDE}
    | {(*k, "wrong-identity") for k in INSIDE}
)
_IMAGE_SHA = re.compile(r"sha256:[0-9a-f]{64}", re.ASCII)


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


def verify_private_paths(plan_raw, evidence_raw, *, now):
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
    for dep, who, op, path in sorted(REQUIRED):
        key = (dep, who, op, path)
        approved, row = want[key], rows[key]
        bind = ("host", "fixtureId", "principalId", "sourceId")
        if not all(isinstance(approved.get(k), str) and approved[k] and approved[k] == row.get(k) for k in bind):
            raise RestoreHeld(f"wrong target, fixture or identity for {dep}/{who}/{op}/{path}")
        if not pin_at < _time(row.get("atUtc")) <= observed:
            raise RestoreHeld(f"private proof operation is outside the capture window: {dep}")
        same_operation = want[(dep, who, op, "inside")]
        if path != "inside" and any(approved[k] != same_operation[k] for k in ("host", "fixtureId")):
            raise RestoreHeld("denial and success are not against the same fixture")
        if (path == "outside" and approved["principalId"] != same_operation["principalId"] or
                path == "wrong-identity" and approved["principalId"] == same_operation["principalId"]):
            raise RestoreHeld("denial is not paired with the correct identity")
        if (approved["sourceId"] == same_operation["sourceId"]) != (path != "outside"):
            raise RestoreHeld("inside and outside captures are not from the expected distinct sources")
        try:
            endpoint = ipaddress.IPv4Address(same_operation.get("endpointIp"))
            if not endpoint.is_private or endpoint.is_loopback or endpoint.is_link_local or endpoint.is_unspecified:
                raise ValueError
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
        status = row.get("status")
        if type(status) is not int:
            raise RestoreHeld(f"{dep} lacks an HTTP response")
        if path == "inside":
            if not 200 <= status < 300:
                raise RestoreHeld(f"{dep} private operation did not succeed")
            if dep == "acr":
                digest = approved.get("imageDigest")
                if not isinstance(digest, str) or not _IMAGE_SHA.fullmatch(digest) or row.get("imageDigest") != digest:
                    raise RestoreHeld("registry pull does not match the pinned image")
            if dep == "vault" and row.get("versionId") != approved.get("versionId"):
                raise RestoreHeld("the expected disposable secret version was not proven")
            if dep == "vault" and (not isinstance(approved.get("versionId"), str) or not approved["versionId"]):
                raise RestoreHeld("the disposable secret version is not pinned")
        else:
            # A DNS error, timeout, or authentication challenge is not an access denial result.
            if (status != 403 or row.get("code") != approved.get("denyCode") or
                    not isinstance(approved.get("denyCode"), str) or not approved["denyCode"]):
                raise RestoreHeld(f"{dep} did not prove the specified {path} denial")
        if "secretValue" in row or "authorization" in row or "token" in row:
            raise RestoreHeld("private evidence must not contain a secret")
    return {"status": "private_path_proof_verified_offline", "planSha256": plan_sha,
            "evidenceSha256": hashlib.sha256(evidence_raw).hexdigest(), "cutoverAuthorized": False}
