from copy import deepcopy
import hashlib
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


def staged_packet():
    import hashlib
    import json

    from test_v43_private_paths import NOW, checkpoint_packet

    original = checkpoint_packet()
    spec = {k: BASE[k] for k in ("run_id", "destination_table", "source_table", "project_id", "owner_id",
                                 "mapping_digest")}
    spec.update(sourceAccount="sourcestorage", destinationAccount="windowstorage")
    window_raw = json.dumps(dict(json.loads(original["plan_raw"]), projectFixture=spec)).encode()
    window_sha = hashlib.sha256(window_raw).hexdigest()
    events = [dict(row, planSha256=window_sha) for row in original["events"][:5]]
    partition = f"project-members:{P}"
    capture = {k: BASE[k] for k in ("project", "membership", "mapping")}
    capture.update(scope=spec, windowPlanSha256=window_sha, observedAtUtc="2026-12-06T15:00:06Z",
                   existing=plan_fixture(**BASE)["rows"], memberPartition=partition, memberListingComplete=True,
                   memberKeys=[{"PartitionKey": partition, "RowKey": f"member:{U}"}])
    args = dict(window_plan_raw=window_raw, private_plan_raw=original["private_plan_raw"],
                table_capture_raw=json.dumps(capture).encode(), events=events, now=NOW)
    return args, capture, original["evidence_raw"]


def test_fixture_receipt_feeds_private_gate_without_approving_cutover():
    from v43_project_fixture import verify_staged_fixture
    from v43_window_order import verify_private_checkpoint

    from test_v43_private_paths import image_receipt

    args, _, evidence_raw = staged_packet()
    images_raw = image_receipt(args["events"], hashlib.sha256(args["window_plan_raw"]).hexdigest())
    checked = verify_staged_fixture(**args)
    assert checked["nextGate"] == "private_dependencies_verified"
    later = verify_private_checkpoint(plan_raw=args["window_plan_raw"], images_receipt_raw=images_raw, fixture_receipt_raw=checked["receiptRaw"],
                                      private_plan_raw=args["private_plan_raw"], evidence_raw=evidence_raw,
                                      events=[*args["events"], checked["event"]], now=args["now"])
    assert later["nextGate"] == "rollback_rehearsal_verified"
    assert not later["liveAuthorized"]


@pytest.mark.parametrize("problem", ["extra-member", "incomplete", "same-account", "old", "absent", "scope"])
def test_fixture_receipt_holds_on_mixed_or_incomplete_evidence(problem):
    import json

    from v43_project_fixture import verify_staged_fixture

    args, capture, _ = staged_packet()
    if problem == "extra-member":
        capture["memberKeys"].append({"PartitionKey": capture["memberPartition"], "RowKey": "member:other"})
    elif problem == "incomplete":
        capture["memberListingComplete"] = False
    elif problem == "old":
        capture["observedAtUtc"] = "2026-12-06T15:00:05Z"
    elif problem == "absent":
        capture["existing"] = [None, None, None]
    elif problem == "same-account":
        capture["scope"]["destinationAccount"] = capture["scope"]["sourceAccount"]
    else:
        capture["scope"]["destination_table"] = "OtherTable"
    args["table_capture_raw"] = json.dumps(capture).encode()
    with pytest.raises(FixtureHeld):
        verify_staged_fixture(**args)
