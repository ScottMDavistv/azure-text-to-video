"""Plan the minimum, create-only A18 project fixture. Never writes to Azure."""
from __future__ import annotations

import re
from uuid import UUID


class FixtureHeld(ValueError):
    pass


def canonical_uuid(text):
    try:
        uid = UUID(text)
        return uid.int != 0 and str(uid) == text
    except (TypeError, ValueError, AttributeError):
        return False


def plan_fixture(*, run_id, destination_table, source_table, project_id, owner_id,
                 mapping_digest, project, membership, mapping, existing):
    if (not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{12}", run_id, re.ASCII) or
            destination_table != f"R4w{run_id}" or
            not isinstance(source_table, str) or source_table.lower() == destination_table.lower() or
            not canonical_uuid(project_id) or not canonical_uuid(owner_id) or
            not isinstance(mapping_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", mapping_digest, re.ASCII)):
        raise FixtureHeld("fixture is not pinned to the isolated A18 table")
    if not all(isinstance(row, dict) for row in (project, membership, mapping)):
        raise FixtureHeld("verified project, membership and owner mapping are required")
    if (project.get("PartitionKey"), project.get("RowKey"), project.get("ownerId"),
            project.get("status")) != ("projects", project_id, owner_id, "active"):
        raise FixtureHeld("project is not active for the pinned owner")
    name = project.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 120:
        raise FixtureHeld("project name is not usable")
    if (membership.get("PartitionKey"), membership.get("RowKey"),
            membership.get("role")) != (f"project-members:{project_id}", f"member:{owner_id}", "owner"):
        raise FixtureHeld("project membership is not the pinned owner")
    if ((mapping.get("PartitionKey"), mapping.get("RowKey"), mapping.get("userId")) !=
            ("project-oidc-users", mapping_digest, owner_id) or mapping.get("active") is not True):
        raise FixtureHeld("the existing active owner mapping is not bound")
    rows = [
        {"PartitionKey": "project-oidc-users", "RowKey": mapping_digest, "userId": owner_id, "active": True},
        {"PartitionKey": f"project-members:{project_id}", "RowKey": f"member:{owner_id}",
         "role": "owner", "schemaVersion": 1},
        {"PartitionKey": "projects", "RowKey": project_id, "name": name, "ownerId": owner_id,
         "status": "active", "schemaVersion": 1},
    ]
    if type(existing) is not list or len(existing) != len(rows):
        raise FixtureHeld("need a read-back for each exact target row")
    if all(row is None for row in existing):
        return {"status": "awaiting_fixture_approval", "table": destination_table,
                "rows": rows, "writes": 0}
    def exact(row, old):
        if not isinstance(old, dict):
            return False
        actual = {k: v for k, v in old.items() if k not in {"Timestamp", "etag"}}
        return set(actual) == set(row) and all(type(actual[k]) is type(v) and actual[k] == v for k, v in row.items())

    if all(exact(row, old) for row, old in zip(rows, existing)):
        return {"status": "exact_fixture_already_present", "table": destination_table,
                "rows": [], "writes": 0}
    raise FixtureHeld("partial or differing fixture must be investigated; never overwrite")


def verify_staged_fixture(*, window_plan_raw, private_plan_raw, table_capture_raw, events, now):
    """Derive a durable receipt for the exact, already-created isolated fixture.

    The read-only collector must acquire the supplied rows and exhaust the
    destination membership listing. This reducer does not create any rows.
    """
    import hashlib
    import json

    from v43_restore_gate import _object, _time
    from v43_window_order import next_checkpoint

    plan, private, capture = map(_object, (window_plan_raw, private_plan_raw, table_capture_raw))
    plan_sha = hashlib.sha256(window_plan_raw).hexdigest()
    spec = plan.get("projectFixture")
    keys = {"run_id", "destination_table", "source_table", "project_id", "owner_id", "mapping_digest",
            "sourceAccount", "destinationAccount"}
    if type(spec) is not dict or set(spec) != keys:
        raise FixtureHeld("fixture target is not pinned to the window plan")
    for key in ("sourceAccount", "destinationAccount"):
        if not isinstance(spec[key], str) or not re.fullmatch(r"[a-z0-9]{3,24}", spec[key], re.ASCII):
            raise FixtureHeld("invalid pinned Azure Storage account")
    if spec["sourceAccount"] == spec["destinationAccount"] or capture.get("scope") != spec:
        raise FixtureHeld("fixture source and isolated destination did not match")
    args = dict(plan_sha=plan_sha, stop_forward_at_utc=plan.get("stopForwardAtUtc"), now=now)
    if next_checkpoint(events=events, **args)["nextGate"] != "fixtures_readback":
        raise FixtureHeld("fixture check is not the next window step")
    by_name = {event["name"]: event for event in events}
    image = by_name["images_readback"]
    stage = by_name["staged_dark"]
    at = capture.get("observedAtUtc")
    if (capture.get("windowPlanSha256") != plan_sha or
            _time(private.get("stagedAtUtc")) != _time(stage["atUtc"]) or
            _time(private.get("stopForwardAtUtc")) != _time(args["stop_forward_at_utc"]) or
            not _time(image["atUtc"]) < _time(at) <= now):
        raise FixtureHeld("fixture evidence is not from this staged window after its image read-back")
    result = plan_fixture(**{k: spec[k] for k in keys - {"sourceAccount", "destinationAccount"}},
                          **{k: capture.get(k) for k in ("project", "membership", "mapping", "existing")})
    if result["status"] != "exact_fixture_already_present":
        raise FixtureHeld("isolated fixture has not been read back")
    partition = f"project-members:{spec['project_id']}"
    expected_members = [{"PartitionKey": partition, "RowKey": f"member:{spec['owner_id']}"}]
    if (capture.get("memberPartition") != partition or capture.get("memberListingComplete") is not True or
            capture.get("memberKeys") != expected_members):
        raise FixtureHeld("membership listing is incomplete or contains an unexpected member")
    receipt = {
        "status": "isolated_fixture_verified", "observedAtUtc": at, "windowPlanSha256": plan_sha,
        "stageReceiptSha256": stage["receiptSha256"], "imagesReceiptSha256": image["receiptSha256"],
        "privateProofPlanSha256": hashlib.sha256(private_plan_raw).hexdigest(),
        "tableCaptureSha256": hashlib.sha256(table_capture_raw).hexdigest(),
    }
    raw = json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()
    event = {"name": "fixtures_readback", "planSha256": plan_sha,
             "receiptSha256": hashlib.sha256(raw).hexdigest(), "atUtc": at}
    return {"event": event, "receiptRaw": raw, **next_checkpoint(events=[*events, event], **args)}
