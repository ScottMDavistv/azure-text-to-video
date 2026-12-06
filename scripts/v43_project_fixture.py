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
