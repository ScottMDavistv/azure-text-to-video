"""Plan or verify retention for one existing ACR login table from a saved GET.

No Azure client, credentials, network access or write command. The exact
workspace ID and minimum days must come from independent owner approval.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re

TABLE_NAME = "ContainerRegistryLoginEvents"
TABLE_API_VERSION = "2023-09-01"
_RESOURCE_ID = re.compile(
    r"/subscriptions/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
    r"/resourceGroups/[\w.()\-]{1,90}/providers/Microsoft\.OperationalInsights"
    r"/workspaces/[a-z0-9-]{4,63}", re.ASCII | re.IGNORECASE,
)


class RetentionHeld(ValueError):
    """Unexpected or unsafe scope; no PATCH may be issued from this plan."""


def _unique(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise RetentionHeld("duplicate field in table readback")
        obj[k] = v
    return obj


def plan_retention(row, *, approved_workspace, minimum_days, verify=False):
    if type(approved_workspace) is not str or not _RESOURCE_ID.fullmatch(approved_workspace):
        raise RetentionHeld("approved workspace ID is missing or invalid")
    if type(minimum_days) is not int or not 30 <= minimum_days <= 730:
        raise RetentionHeld("approved minimum analytics days must be between 30 and 730")
    table_id = f"{approved_workspace}/tables/{TABLE_NAME}"
    if (type(row) is not dict or type(row.get("id")) is not str
            or row["id"].casefold() != table_id.casefold()
            or row.get("name") != TABLE_NAME
            or str(row.get("type", "")).casefold() != "microsoft.operationalinsights/workspaces/tables"):
        raise RetentionHeld("table readback does not match the approved workspace and login table")
    p = row.get("properties")
    if type(p) is not dict or p.get("plan") != "Analytics" or p.get("provisioningState") != "Succeeded":
        raise RetentionHeld("an existing Succeeded Analytics log table is required")
    current, total = p.get("retentionInDays"), p.get("totalRetentionInDays")
    if type(current) is not int or type(total) is not int or not 4 <= current <= 730 or not current <= total <= 4383:
        raise RetentionHeld("effective analytics and total retention must both be known")
    if verify and current < minimum_days:
        raise RetentionHeld("readback does not meet the approved minimum")
    target = max(current, minimum_days)
    change = {}
    if target > current:
        change["retentionInDays"] = target
        # Send the existing total if already sufficient, rather than silently
        # shortening archive retention or assuming omitted-field semantics.
        change["totalRetentionInDays"] = max(total, target)
    return {
        "status": "verified" if verify else ("preview-only" if change else "no-change"),
        "tableResourceId": table_id, "apiVersion": TABLE_API_VERSION,
        "currentAnalyticsDays": current, "currentTotalDays": total,
        "approvedMinimumAnalyticsDays": minimum_days,
        "patchBody": {"properties": change} if change else None,
        "writeAuthorized": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("plan", "verify"))
    parser.add_argument("saved_table_get", type=Path)
    parser.add_argument("--approved-workspace", required=True)
    parser.add_argument("--minimum-days", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        with args.saved_table_get.open("rb") as stream:
            raw = stream.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            raise RetentionHeld("table readback exceeds the size limit")
        report = plan_retention(json.loads(raw, object_pairs_hook=_unique),
                                approved_workspace=args.approved_workspace,
                                minimum_days=args.minimum_days, verify=args.mode == "verify")
    except (ValueError, OSError, RecursionError) as exc:
        reason = str(exc) if isinstance(exc, RetentionHeld) else "invalid or unreadable table snapshot"
        print(json.dumps({"status": "HOLD", "reason": reason, "writeAuthorized": False}))
        return 2
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
