"""Collect v4.3 private path proof from a reviewed, execution-bound observer.

No CLI, cloud credentials, network calls, or Azure changes in this module.
An observer is executable code in the trusted capture runtime, not a JSON input.
The exact-head reducer remains the acceptance gate; no capture approves cutover.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
import re
from typing import Callable

from v43_private_paths import REQUIRED, denial_contract, verify_private_paths
from v43_restore_gate import RestoreHeld, _object, _time

_KEY = ("dependency", "workload", "operation", "path")
_BOUND = ("host", "fixtureId", "principalId", "sourceId")
_SHA = re.compile(r"sha256:[0-9a-f]{64}", re.ASCII)
_LABEL = re.compile(r"[a-z0-9][a-z0-9-]*[a-z0-9]|[a-z0-9]", re.ASCII)
_MAX_EVIDENCE_AGE = timedelta(minutes=2)


def _key(row):
    if not isinstance(row, dict):
        raise RestoreHeld("operation is not an object")
    value = tuple(row.get(k) for k in _KEY)
    if any(type(x) is not str for x in value) or value not in REQUIRED:
        raise RestoreHeld("operation not in the release matrix")
    return value


def _ip(value):
    try:
        return ipaddress.IPv4Address(value) if type(value) is str else None
    except ValueError:
        return None


def _dict_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _now(clock):
    instant = clock()
    if not isinstance(instant, datetime) or instant.utcoffset() != timedelta(0):
        raise RestoreHeld("observer clock must be in UTC")
    return instant


def _stamp(instant):
    return instant.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _at(value):
    """Use the release parser; never emit its raw error with untrusted input."""
    try:
        if type(value) is not str:
            raise ValueError
        return _time(value)
    except (ValueError, TypeError, RestoreHeld):
        raise RestoreHeld("invalid observation timestamp") from None


def _safe_string(value):
    return type(value) is str and 1 <= len(value) <= 768 and value.isascii() and all(
        " " < ch < "\x7f" for ch in value
    )


def _host_identity(host, dep):
    suffix = {"blob": ".blob.core.windows.net", "table": ".table.core.windows.net",
              "queue": ".queue.core.windows.net", "vault": ".vault.azure.net",
              "acr": ".azurecr.io"}[dep]
    if type(host) is not str or not host.endswith(suffix):
        raise RestoreHeld("host is not canonical for the planned Azure service")
    label = host.removesuffix(suffix)
    if not 2 <= len(label) <= 63 or _LABEL.fullmatch(label) is None:
        raise RestoreHeld("invalid Azure service label")
    return label


def _private(addr):
    return addr is not None and any(addr in net for net in (
        ipaddress.IPv4Network("10.0.0.0/8"),
        ipaddress.IPv4Network("172.16.0.0/12"),
        ipaddress.IPv4Network("192.168.0.0/16"),
    ))


@dataclass(frozen=True, slots=True)
class Fixture:
    """Run-owned resources only; fixture ID carries the exact member selector."""
    run_id: str
    account: str
    vault: str
    canary: str
    foundation_run_id: str | None = None


def _hold_scope(message):
    raise RestoreHeld(message) from None


_RUN = re.compile(r"[a-f0-9]{12}", re.ASCII)
_SPLIT_FIELDS = frozenset(("foundationRunId", "testRunId", "canaryVersionId"))


def _run_id(value):
    return type(value) is str and _RUN.fullmatch(value) is not None


def _split_fixture(doc, index):
    """Map the already hash-checked plan to exactly one foundation and test.

    An explicit plan may reuse a different, still run-owned foundation. It
    cannot use caller-chosen host names or broaden the current data scopes.
    A legacy plan can only derive one run, with the original strict names.
    """
    present = _SPLIT_FIELDS.intersection(doc)
    if not present:
        hosts = {p["host"] for k, p in index.items() if k[0] == "blob" and k[3] == "inside"}
        if len(hosts) != 1:
            _hold_scope("ambiguous isolated Storage host")
        account = next(iter(hosts)).removesuffix(".blob.core.windows.net")
        run = account.removeprefix("stv43")
        if not _run_id(run) or account != "stv43" + run:
            _hold_scope("legacy plan did not name one isolated foundation")
        return Fixture(run, account, "kv-v43-" + run, "v43-canary-" + run)
    if present != _SPLIT_FIELDS:
        _hold_scope("split diagnostic scope requires both run IDs and a canary version")
    foundation, run, version = (doc["foundationRunId"], doc["testRunId"], doc["canaryVersionId"])
    if (not _run_id(foundation) or not _run_id(run) or type(version) is not str or
            not re.fullmatch(r"[a-f0-9]{32}", version, re.ASCII)):
        _hold_scope("invalid approved foundation, test run, or canary version")
    fixture = Fixture(run, "stv43" + foundation, "kv-v43-" + foundation,
                      "a18-proof-" + run, foundation)
    marker = "v43-private-proof-" + run
    registry = "acrv43" + foundation
    for (dep, workload, _action, _path), row in index.items():
        if dep == "acr":
            host, path = registry + ".azurecr.io", f"v43/{run}/{workload}"
        elif dep == "vault":
            host, path = fixture.vault + ".vault.azure.net", fixture.canary
            if row.get("versionId") != version:
                _hold_scope("diagnostic Vault version differs from the approved canary")
        else:
            host = fixture.account + f".{dep}.core.windows.net"
            path = {"blob": f"r4w-{run}/fixture-proof.bin",
                    "table": f"R4w{run}/v43-private-proof/{workload}",
                    "queue": f"r4w-{run}/{marker}"}[dep]
        if row.get("host") != host or row.get("fixtureId") != path:
            _hold_scope("diagnostic endpoint or fixture differs from the approved split scope")
    return fixture


def _index(plan_raw, expected_sha, api_pid):
    digest = hashlib.sha256(plan_raw).hexdigest()
    if digest != expected_sha or not _safe_string(api_pid):
        raise RestoreHeld("plan or API identity was not pinned")
    plan = _object(plan_raw)
    start, stop = _at(plan.get("stagedAtUtc")), _at(plan.get("stopForwardAtUtc"))
    rows = plan.get("operations")
    if stop <= start or type(rows) is not list or len(rows) != len(REQUIRED):
        raise RestoreHeld(f"plan does not contain all {len(REQUIRED)} operations")
    indexed = {}
    storage = {}
    for row in rows:
        dep, workload, action, path = key = _key(row)
        if key in indexed or any(not _safe_string(row.get(k)) for k in _BOUND):
            raise RestoreHeld("operation has missing or duplicate binding")
        account = _host_identity(row["host"], dep)
        if dep in ("blob", "table", "queue") and path == "inside":
            binding = (account, row.get("endpointIp"))
            if dep in storage and storage[dep] != binding:
                raise RestoreHeld("storage service route differs by operation")
            storage[dep] = binding
        if path == "inside":
            if not _private(_ip(row.get("endpointIp"))):
                raise RestoreHeld("expected exact private endpoint")
            if dep == "acr":
                endpoints = row.get("dataEndpoints")
                if (type(endpoints) is not dict or not endpoints or
                        row.get("authorizationMode") not in ("rbac", "rbac-abac") or
                        not _SHA.fullmatch(str(row.get("sampleLayerDigest")))):
                    raise RestoreHeld("registry needs pinned layer and data endpoints")
                for host, address in endpoints.items():
                    if not re.fullmatch(re.escape(account) + r"\.[a-z0-9]+\.data\.azurecr\.io", host) or not _private(_ip(address)):
                        raise RestoreHeld("registry data endpoint is not private")
        if dep == "acr" and not _SHA.fullmatch(str(row.get("imageDigest"))):
            raise RestoreHeld("registry needs an exact image digest")
        if dep == "vault" and not _safe_string(row.get("versionId")):
            raise RestoreHeld("Vault needs an exact disposable version")
        indexed[key] = row
    if len({x[0] for x in storage.values()}) != 1 or len({x[1] for x in storage.values()}) != 3:
        raise RestoreHeld("storage proof requires one account and three distinct endpoints")
    for (dep, workload, action, path), row in indexed.items():
        if path == "inside":
            continue
        good = indexed[(dep, workload, action, "inside")]
        fields = ["host", "fixtureId"]
        if dep == "acr":
            fields.append("imageDigest")
        if dep == "vault":
            fields.append("versionId")
        if any(row[k] != good[k] for k in fields):
            raise RestoreHeld("negative case is not pinned to the same request")
        if ((path == "outside") != (row["principalId"] == good["principalId"]) or
                (path == "outside") == (row["sourceId"] == good["sourceId"])):
            raise RestoreHeld("negative case does not isolate one variable")
        if dep == "vault" and path == "wrong-identity" and row["principalId"] != api_pid:
            raise RestoreHeld("Vault negative must use the staged API identity")
        denial_contract(dep, path, row)
    # Validate explicit scope pins before a launcher can use this plan.
    if _SPLIT_FIELDS.intersection(plan):
        _split_fixture(plan, indexed)
    return indexed, start, stop


@dataclass(frozen=True, slots=True)
class Connection:
    """Trusted observation of the DNS result and actual TLS peer for the request."""
    resolved_ip: str
    peer_ip: str


@dataclass(frozen=True, slots=True)
class Layer:
    host: str
    connection: Connection
    started_at: datetime
    finished_at: datetime
    # Real adapter must supply bytes from the connected response, not image cache.
    contents: bytes


@dataclass(frozen=True, slots=True)
class Response:
    """Return type of the reviewed executor. No service bodies or tokens here."""
    host: str
    fixture_id: str
    principal_id: str
    source_id: str
    connection: Connection
    status: int
    # Actual bounded service error code and independently classified cause.
    service_code: str | None = None
    service_reason: str | None = None
    requested_version: str | None = None
    actual_version: str | None = None
    requested_digest: str | None = None
    manifest: bytes | None = None
    layer: Layer | None = None
    table_denial: dict | None = None


@dataclass(frozen=True, slots=True)
class Operation:
    key: tuple[str, str, str, str]
    host: str
    fixture_id: str
    principal_id: str
    source_id: str
    private_ip: str
    image_digest: str | None
    version_id: str | None
    data_endpoints: tuple[tuple[str, str], ...]
    sample_layer_digest: str | None
    stop_at: datetime
    expected_denial: tuple[int, str, str] | None = None


def _route(connection, expected_private):
    if not isinstance(connection, Connection):
        raise RestoreHeld("missing direct TLS peer evidence")
    resolved, peer = _ip(connection.resolved_ip), _ip(connection.peer_ip)
    if resolved is None or resolved != peer:
        raise RestoreHeld("DNS and TLS peer do not match")
    if expected_private is None:
        if not peer.is_global or peer.is_multicast or peer.is_reserved:
            raise RestoreHeld("outside request did not reach a public peer")
    elif peer != _ip(expected_private):
        raise RestoreHeld("request did not use the pinned private peer")
    return {"resolvedIp": str(resolved), "peerIp": str(peer)}


def _positive_registry(result, plan, start, finish):
    manifest = result.manifest
    if (type(manifest) is not bytes or not 1 <= len(manifest) <= 128 * 1024 or
            "sha256:" + hashlib.sha256(manifest).hexdigest() != plan["imageDigest"]):
        raise RestoreHeld("registry manifest not verified")
    endpoints = plan["dataEndpoints"]
    layer = result.layer
    # Current staged registry has exactly one East US data endpoint. Multi-region
    # needs a separate capture contract instead of omitting additional hosts.
    if not isinstance(layer, Layer) or set(endpoints) != {layer.host}:
        raise RestoreHeld("named registry data endpoint transfer missing")
    if (not isinstance(layer.started_at, datetime) or not isinstance(layer.finished_at, datetime) or
            layer.started_at.utcoffset() != timedelta(0) or layer.finished_at.utcoffset() != timedelta(0) or
            not start <= layer.started_at <= layer.finished_at <= finish):
        raise RestoreHeld("layer transfer timestamp outside operation")
    try:
        parsed = _object(manifest)
        descriptors = parsed.get("layers")
        pinned = [item for item in descriptors if type(item) is dict and item.get("digest") == plan["sampleLayerDigest"]]
    except (TypeError, ValueError, RestoreHeld):
        raise RestoreHeld("invalid OCI manifest layers") from None
    size = len(layer.contents) if type(layer.contents) is bytes else 0
    if (len(pinned) != 1 or type(pinned[0].get("size")) is not int or pinned[0]["size"] != size or
            not 1 <= size <= 16_777_216 or "sha256:" + hashlib.sha256(layer.contents).hexdigest() != plan["sampleLayerDigest"]):
        raise RestoreHeld("transferred layer does not match the pinned manifest")
    return {"dataEndpoints": {layer.host: dict(_route(layer.connection, endpoints[layer.host]),
                                               atUtc=_stamp(layer.started_at))},
            "layerTransfer": {"host": layer.host, "layerDigest": plan["sampleLayerDigest"],
                              "bytesTransferred": size, "atUtc": _stamp(layer.finished_at)}}


def _capture_row(index, key, staged, stop, previous, observe, clock):
    dep, _, _, path = key
    planned = index[key]
    good = index[(*key[:3], "inside")]
    before = _now(clock)
    if not previous <= before < stop:
        raise RestoreHeld("cutoff reached before operation")
    op = Operation(key, *(planned[k] for k in _BOUND), good["endpointIp"],
                   planned.get("imageDigest"), planned.get("versionId"),
                   tuple(sorted(good.get("dataEndpoints", {}).items())), good.get("sampleLayerDigest"), stop,
                   denial_contract(dep, path, planned) if path != "inside" else None)
    try:
        result = observe(op)
    except Exception:
        # Do not include or retain intermediary exceptions, tokens, or bodies.
        raise RestoreHeld(f"no verified response for {'/'.join(key)}") from None
    after = _now(clock)
    if not before <= after < stop:
        raise RestoreHeld("operation crossed cutoff or clock regressed")
    if (not isinstance(result, Response) or
            (result.host, result.fixture_id, result.principal_id, result.source_id) !=
            tuple(planned[k] for k in _BOUND)):
        raise RestoreHeld("response did not bind to the exact target, identity and source")
    if type(result.status) is not int:
        raise RestoreHeld("missing service status")
    row = dict(zip(_KEY, key))
    row.update(zip(_BOUND, (result.host, result.fixture_id, result.principal_id, result.source_id)))
    row.update(atUtc=_stamp(after), status=result.status, bearerPrincipalVerified=True)
    row.update(_route(result.connection, None if path == "outside" else good["endpointIp"]))
    if dep == "acr":
        if result.requested_digest != op.image_digest:
            raise RestoreHeld("no proof that the requested digest was addressed")
        row["imageDigest"] = result.requested_digest
    if dep == "vault":
        if result.requested_version != op.version_id:
            raise RestoreHeld("no proof that the disposable version was addressed")
        row["requestedVersionId"] = result.requested_version
    if path == "inside":
        if not 200 <= result.status < 300:
            raise RestoreHeld("private operation did not pass")
        if dep == "vault":
            if result.actual_version != op.version_id:
                raise RestoreHeld("Vault returned a different version")
            row["versionId"] = result.actual_version
        elif dep == "acr":
            row.update(_positive_registry(result, planned, before, after))
    else:
        actual = result.service_code, result.service_reason
        if (result.status, *actual) != op.expected_denial:
            raise RestoreHeld("denial did not match the specific service reason")
        row.update(code=actual[0], denialReasonCode=actual[1])
        if dep == "table" and result.table_denial is not None:
            row["tableDenial"] = result.table_denial
    return row, after


def collect_private_paths(
    plan_raw: bytes, *, approved_sha256: str, api_principal_id: str,
    observe: Callable[[Operation], Response], clock: Callable[[], datetime],
    read_registry_authorization,
):
    """Run the exact matrix once through the observer; return evidence only if complete.

    The observer must bind the executing Azure source and the actual identity
    used by the request (including any ACR exchange), validate the synthetic
    fixture on success, and measure the TLS peer. Never derive these from plan
    strings. Review and approval of that executor are independent prerequisites.
    No production transport, untrusted logs, retry, checkpoint, or resume here.
    """
    index, staged, stop = _index(plan_raw, approved_sha256, api_principal_id)
    if any(len(p["dataEndpoints"]) != 1 for k, p in index.items() if k[0] == "acr" and k[3] == "inside"):
        raise RestoreHeld("this collector accepts one registry data endpoint only")
    previous = _now(clock)
    if not staged < previous < stop:
        raise RestoreHeld("outside the approved collection window")
    # Keep Blob write and Queue send ahead of reads; persist no partial proof.
    priority = {("blob", "worker", "write"): 0, ("table", "api", "write"): 0,
                ("table", "worker", "write"): 0, ("queue", "api", "send"): 0}
    paths = {"inside": 0, "wrong-identity": 1, "outside": 2}
    evidence = []
    for key in sorted(REQUIRED, key=lambda k: (paths[k[3]], priority.get(k[:3], 1), k)):
        row, after = _capture_row(index, key, staged, stop, previous, observe, clock)
        evidence.append(row)
        previous = after
    observed = _now(clock)
    if not previous <= observed < stop or observed - _at(evidence[0]["atUtc"]) > _MAX_EVIDENCE_AGE:
        raise RestoreHeld("collection crossed cutoff or proof expired")
    add_registry_authorization(evidence, index, read_registry_authorization)
    observed = _now(clock)
    if not previous <= observed < stop or observed - _at(evidence[0]["atUtc"]) > _MAX_EVIDENCE_AGE:
        raise RestoreHeld("registry metadata check exceeded the evidence window")
    raw = _dict_bytes({"operations": evidence, "observedAtUtc": _stamp(observed),
                       "planSha256": approved_sha256})
    receipt = verify_private_paths(plan_raw, raw, now=observed, api_principal_id=api_principal_id)
    return raw, receipt


def add_registry_authorization(rows, index, read_registry_authorization):
    """Coordinator only. Never allow runner-provided access configuration."""
    expected = {p["host"] for k, p in index.items() if k[0] == "acr" and k[3] == "inside"}
    if len(expected) != 1:
        raise RestoreHeld("expected exactly one approved registry")
    host = next(iter(expected))
    try:
        observed = read_registry_authorization(host)
    except Exception:
        raise RestoreHeld("independent registry authorization readback failed") from None
    if type(observed) is not tuple or len(observed) != 2 or observed[1] is not True:
        raise RestoreHeld("registry ARM audience was not verified")
    for row in rows:
        key = _key(row)
        if key[0] == "acr" and key[3] == "inside":
            if "authorizationMode" in row or "armAudienceEnabled" in row:
                raise RestoreHeld("runner cannot report registry control-plane authorization")
            if observed[0] != index[key]["authorizationMode"]:
                raise RestoreHeld("coordinator registry authorization mode differed")
            row["authorizationMode"], row["armAudienceEnabled"] = observed
