from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from v43_project_fixture import FixtureHeld, plan_fixture

P = "11111111-1111-4111-8111-111111111111"
U = "22222222-2222-4222-8222-222222222222"
M = "a" * 64
BASE = {
    "run_id": "0123456789ab", "destination_table": "R4w0123456789ab", "source_table": "VideoJobs",
    "project_id": P, "owner_id": U, "mapping_digest": M,
    "project": {"PartitionKey": "projects", "RowKey": P, "ownerId": U, "status": "active",
                "name": "Existing project", "unrelated": "must not copy"},
    "membership": {"PartitionKey": f"project-members:{P}", "RowKey": f"member:{U}", "role": "owner"},
    "mapping": {"PartitionKey": "project-oidc-users", "RowKey": M, "userId": U, "active": True,
                "sourceMetadata": "must not copy"},
    "existing": [None, None, None],
}


def test_minimal_seed_is_only_a_plan_for_current_owner():
    result = plan_fixture(**BASE)
    assert result["status"] == "awaiting_fixture_approval" and result["writes"] == 0
    assert len(result["rows"]) == 3
    assert all("unrelated" not in row and "sourceMetadata" not in row for row in result["rows"])
    assert plan_fixture(**(BASE | {"existing": result["rows"]}))["rows"] == []


@pytest.mark.parametrize("change", [
    {"destination_table": "VideoJobs"},
    {"source_table": "r4w0123456789ab"},
    {"project": BASE["project"] | {"status": "archived"}},
    {"membership": BASE["membership"] | {"role": "member"}},
    {"mapping": BASE["mapping"] | {"active": 1}},
])
def test_fixture_refuses_wrong_scope_or_unverified_identity(change):
    with pytest.raises(FixtureHeld):
        plan_fixture(**(BASE | change))


def test_partial_or_tampered_fixture_is_never_overwritten():
    rows = deepcopy(plan_fixture(**BASE)["rows"])
    for existing in ([rows[0], None, None], [rows[0], rows[1], rows[2] | {"name": "Other"}],
                     [rows[0] | {"active": 1}, rows[1], rows[2]]):
        with pytest.raises(FixtureHeld):
            plan_fixture(**(BASE | {"existing": existing}))
