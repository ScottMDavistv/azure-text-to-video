"""Verify the fully staged window's temporary Azure role closure offline.

Inputs are from a trusted read-only capture, not typed attestations. This
module is deliberately unable to delete, dispatch, or authorize anything.
Early/partial staging and source-registry token closure are separate gates.
"""
import hashlib
import re
from datetime import timedelta

from v43_publisher_access import _id, plan_publisher_access
from v43_restore_gate import RestoreHeld, _object, _time
from v43_window_order import next_checkpoint
from v43_window_target import parse_target


_DATA = {
    "apiTable": ("api", "table", "0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3"),
    "apiQueueSend": ("api", "queue", "c6a89b2d-59bc-44d0-9896-0f6e12d7b80a"),
    "apiBlobRead": ("api", "blob", "2a2b9908-6ea1-4ae2-8e65-a410df84e7d1"),
    "workerQueue": ("worker", "queue", "974c5e8b-45b9-4653-ba55-5f855dd0fb88"),
    "workerBlob": ("worker", "blob", "ba92f5b4-2d11-453d-a403-e96b0029c9fe"),
    "workerTable": ("worker", "table", "0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3"),
    "vaultCanary": ("vault", "vault", "4633458b-17de-408a-b874-0445c86b69e6"),
}
_ASSIGNMENT = "/providers/Microsoft.Authorization/roleAssignments/"
_MINUTE = timedelta(seconds=60)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def expected_window_grants(target_raw, publisher_plan_raw, closure_plan_raw):
    target = parse_target(target_raw)
    registry = plan_publisher_access(target_raw, publisher_plan_raw)
    publisher = _object(publisher_plan_raw)
    plan = _object(closure_plan_raw)
    if (set(plan) != {"publisherPlanSha256", "storageAccount", "vaultName",
                      "vaultPrincipalId", "assignmentIds"} or
            plan["publisherPlanSha256"] != _sha(publisher_plan_raw) or
            target["windowResourceGroup"] != "rg-textvideo-r4-window"):
        raise RestoreHeld("grant plan does not match the isolated deployment scope")
    storage, vault = plan["storageAccount"], plan["vaultName"]
    if (type(storage) is not str or not re.fullmatch("[a-z0-9]{3,24}", storage) or
            type(vault) is not str or not re.fullmatch("[a-z][a-z0-9-]{1,22}[a-z0-9]", vault) or "--" in vault):
        raise RestoreHeld("invalid isolated storage or Vault name")
    principals = {k: publisher["access"][k]["principalId"] for k in ("api", "worker", "publisher")}
    principals["vault"] = _id(plan["vaultPrincipalId"])
    ids = plan["assignmentIds"]
    if type(ids) is not dict or set(ids) != set(_DATA) or len(set(principals.values())) != 4:
        raise RestoreHeld("exact distinct principals and every data assignment are required")
    run = publisher["runId"]
    subscription = "/subscriptions/" + target["subscriptionId"]
    root = subscription + "/resourceGroups/" + target["windowResourceGroup"] + "/providers/"
    account = root + "Microsoft.Storage/storageAccounts/" + storage
    scopes = {
        "blob": account + "/blobServices/default/containers/r4w-" + run,
        "table": account + "/tableServices/default/tables/R4w" + run,
        "queue": account + "/queueServices/default/queues/r4w-" + run,
        "vault": root + f"Microsoft.KeyVault/vaults/{vault}/secrets/a18-proof-{run}",
    }
    grants = list(registry["expectedAssignments"])
    for key, (who, kind, role) in _DATA.items():
        scope = scopes[kind]
        grants.append({"id": scope + _ASSIGNMENT + _id(ids[key]),
                       "scope": scope, "principalId": principals[who],
                       "roleDefinitionId": subscription + "/providers/Microsoft.Authorization/roleDefinitions/" + role,
                       "conditionVersion": None, "condition": None,
                       "description": (f"v4.3 A18 test credential read {run}" if kind == "vault"
                                       else f"R4 A18 run {run} {key}")})
    if len({g["id"].rsplit("/", 1)[1] for g in grants}) != len(grants):
        raise RestoreHeld("assignment names must be unique across resources")
    return {g["id"]: g for g in grants}


def verify_grant_closeout_checkpoint(*, target_raw, window_raw, publisher_plan_raw, closure_plan_raw,
                                     opening_raw, verified_opening_sha, capture_raw, events, now):
    """Produce the grant evidence receipt only, not a reopen or removal request."""
    plan = _object(window_raw)
    sha = _sha(window_raw)
    args = dict(plan_sha=sha, events=events, stop_forward_at_utc=plan.get("stopForwardAtUtc"), now=now)
    if (plan.get("targetSha256") != _sha(target_raw) or
            plan.get("grantClosurePlanSha256") != _sha(closure_plan_raw) or
            next_checkpoint(**args)["nextGate"] != "grants_gone"):
        raise RestoreHeld("grant closure is not pinned to this restored window")
    by_name = {row["name"]: row for row in events}
    if "private_dependencies_verified" not in by_name:
        raise RestoreHeld("fully staged grant inventory is required")
    restored = by_name["restore_fenced_verified"]
    staged = by_name["staged_dark"]
    expected = expected_window_grants(target_raw, publisher_plan_raw, closure_plan_raw)
    opening, capture = map(_object, (opening_raw, capture_raw))
    if (verified_opening_sha != _sha(opening_raw) or opening.get("planSha256") != sha or
            opening.get("stageEvidenceSha256") != staged["receiptSha256"] or
            capture.get("planSha256") != sha or
            capture.get("openingEvidenceSha256") != _sha(opening_raw) or
            capture.get("restoreEvidenceSha256") != restored["receiptSha256"]):
        raise RestoreHeld("grant inventory or closure evidence is from another attempt")
    checked = _time(capture.get("observedAtUtc"))
    opened = _time(by_name["private_dependencies_verified"]["atUtc"])
    if not _time(restored["atUtc"]) < checked <= now or now - checked > _MINUTE:
        raise RestoreHeld("grant closeout evidence is not fresh after restore")
    creation = _exact_rows(opening.get("confirmedAssignments"), expected)
    closing = _exact_rows(capture.get("closures"), expected)
    for rid, expected_grant in expected.items():
        created = creation[rid]
        closed = closing[rid]
        absent, approved, seen = (_time(created.get(k)) for k in
                                  ("absentAtUtc", "createDispatchedAtUtc", "createdObservedAtUtc"))
        owner_at, removed, final = (_time(closed.get(k)) for k in
                                    ("ownershipAtUtc", "removalDispatchedAtUtc", "finalObservedAtUtc"))
        statuses = (created.get("beforeStatus"), created.get("createdStatus"),
                    closed.get("ownershipStatus"), closed.get("finalStatus"))
        if (any(type(n) is not int for n in statuses) or statuses != (404, 200, 200, 404) or
                created.get("beforeCode") != "RoleAssignmentNotFound" or
                created.get("createdAssignment") != expected_grant or closed.get("ownership") != expected_grant or
                closed.get("finalCode") != "RoleAssignmentNotFound"):
            raise RestoreHeld("exact grant absence, ownership and closure were not demonstrated")
        if (not _time(by_name["live_plan_approved"]["atUtc"]) < absent < approved < seen <= opened or
                approved - absent > _MINUTE or
                not _time(restored["atUtc"]) < owner_at < removed < final <= checked or
                removed - owner_at > _MINUTE or now - final > _MINUTE):
            raise RestoreHeld("grant ownership and exact-ID read-backs are out of sequence or stale")
    # Source-registry tokens and any unproven partial-open state are outside
    # this receipt. Do not turn this into a grants_gone journal event.
    return {"status": "destination_role_assignments_closed", "assignmentCount": len(expected),
            "planSha256": sha, "restoreEvidenceSha256": restored["receiptSha256"],
            "openingEvidenceSha256": verified_opening_sha,
            "evidenceSha256": _sha(capture_raw), "observedAtUtc": capture["observedAtUtc"], "writesAuthorized": False,
            "liveAuthorized": False, "reopenAuthorized": False}


def _exact_rows(rows, expected):
    if (type(rows) is not list or len(rows) != len(expected) or
            any(type(row) is not dict or type(row.get("id")) is not str for row in rows)):
        raise RestoreHeld("every exact temporary assignment needs one observation")
    mapped = {row["id"]: row for row in rows}
    if set(mapped) != set(expected):
        raise RestoreHeld("temporary grant inventory is incomplete or has an unexpected ID")
    return mapped
