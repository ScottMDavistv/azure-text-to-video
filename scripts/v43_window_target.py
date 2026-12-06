"""Offline target binding for the v4.3 A18 acceptance window.

The target document is not an approval or an Azure observation. It pins the
non-secret values an approved live preflight will have to corroborate. This
module cannot contact Azure or dispatch changes.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from uuid import UUID


class TargetError(ValueError):
    """An incomplete, ambiguous or mismatched target must hold the window."""


_COMMON_FIELDS = {
    "tenantId", "subscriptionId", "location", "baselineResourceGroup",
    "windowResourceGroup", "baselineKind", "windowEnvironment", "studioProjectId",
}
_BASELINE_FIELDS = {
    "azure-app": {"baselineApi", "baselineEnvironment"},
    "local-wsl": {"baselineApiOrigin", "baselineStudioOrigin", "baselineTree"},
}
_RG = re.compile(r"[a-z0-9][a-z0-9_.()-]{0,89}", re.ASCII)
_APP = re.compile(r"[a-z][a-z0-9-]{0,30}[a-z0-9]", re.ASCII)
_REGION = re.compile(r"[a-z][a-z0-9]{0,31}", re.ASCII)
_MAX_BYTES = 8192


def _object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for name, value in pairs:
        if name in result:
            raise TargetError("duplicate target field")
        result[name] = value
    return result


def _uuid(text: str) -> bool:
    try:
        value = UUID(text)
        return value.int != 0 and str(value) == text
    except ValueError:
        return False


def parse_target(raw: bytes) -> dict[str, str]:
    if len(raw) > _MAX_BYTES:
        raise TargetError("target record too large")
    try:
        target = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise TargetError("invalid target JSON") from exc
    if type(target) is not dict or type(target.get("baselineKind")) is not str:
        raise TargetError("explicit rollback target is required")
    baseline = _BASELINE_FIELDS.get(target["baselineKind"])
    if baseline is None or set(target) != _COMMON_FIELDS | baseline:
        raise TargetError("unexpected or missing target fields")
    if not all(type(value) is str for value in target.values()):
        raise TargetError("target fields must be strings")
    for field in ("tenantId", "subscriptionId", "studioProjectId"):
        if not _uuid(target[field]):
            raise TargetError("target IDs must be canonical, nonzero UUIDs")
    if not _REGION.fullmatch(target["location"]):
        raise TargetError("invalid Azure location")
    for field in ("baselineResourceGroup", "windowResourceGroup"):
        value = target[field]
        if not _RG.fullmatch(value) or value.endswith("."):
            raise TargetError("invalid resource group")
    if target["baselineResourceGroup"] == target["windowResourceGroup"]:
        raise TargetError("baseline and window resource groups must differ")
    app_fields = ("baselineApi", "baselineEnvironment", "windowEnvironment") if target["baselineKind"] == "azure-app" else ("windowEnvironment",)
    for field in app_fields:
        value = target[field]
        if not _APP.fullmatch(value) or "--" in value:
            raise TargetError("invalid workload or environment name")
    if target["baselineKind"] == "azure-app":
        if target["baselineEnvironment"] == target["windowEnvironment"]:
            raise TargetError("baseline and window environments must differ")
    elif (target["baselineApiOrigin"] != "http://127.0.0.1:8000" or
          target["baselineStudioOrigin"] != "http://localhost:5173" or
          not re.fullmatch(r"[0-9a-f]{40}", target["baselineTree"], re.ASCII)):
        raise TargetError("local rollback route or source tree is not pinned")
    return target


def verify_account(target: dict[str, str], *, tenant_id: str, subscription_id: str) -> None:
    if (tenant_id, subscription_id) != (target["tenantId"], target["subscriptionId"]):
        raise TargetError("selected Azure account does not match the approved target")


def target_receipt(path: Path) -> dict[str, str]:
    with path.open("rb") as stream:
        raw = stream.read(_MAX_BYTES + 1)
    target = parse_target(raw)
    scope = "/subscriptions/" + target["subscriptionId"] + "/resourceGroups/"
    old = scope + target["baselineResourceGroup"] + "/providers/Microsoft.App/"
    new = scope + target["windowResourceGroup"] + "/providers/Microsoft.App/"
    receipt = {
        "status": "offline_target_parsed",
        "targetSha256": hashlib.sha256(raw).hexdigest(),
        "baselineKind": target["baselineKind"],
        "windowEnvironmentId": new + "managedEnvironments/" + target["windowEnvironment"],
    }
    if target["baselineKind"] == "azure-app":
        receipt["baselineApiId"] = old + "containerApps/" + target["baselineApi"]
        receipt["baselineEnvironmentId"] = old + "managedEnvironments/" + target["baselineEnvironment"]
    else:
        receipt.update({field: target[field] for field in _BASELINE_FIELDS["local-wsl"]})
    return receipt
