"""Writing-only acceptance cases: existing private Log Analytics table."""
from copy import deepcopy

import pytest

from v43_acr_login_retention import RetentionHeld, TABLE_NAME, plan_retention


WORKSPACE = ("/subscriptions/12345678-1234-1234-1234-1234567890ab/resourceGroups/example-rg"
             "/providers/Microsoft.OperationalInsights/workspaces/example-log")
TABLE = {
    "id": f"{WORKSPACE}/tables/{TABLE_NAME}",
    "name": TABLE_NAME,
    "type": "Microsoft.OperationalInsights/workspaces/tables",
    "properties": {"plan": "Analytics", "provisioningState": "Succeeded",
                   "retentionInDays": 14, "totalRetentionInDays": 60},
}


def test_preview_preserves_longer_existing_archive():
    out = plan_retention(TABLE, approved_workspace=WORKSPACE, minimum_days=30)
    assert out["status"] == "preview-only" and out["writeAuthorized"] is False
    assert out["patchBody"] == {"properties": {"retentionInDays": 30, "totalRetentionInDays": 60}}


def test_preview_increases_both_only_when_necessary():
    t = deepcopy(TABLE)
    t["properties"]["totalRetentionInDays"] = 14
    out = plan_retention(t, approved_workspace=WORKSPACE, minimum_days=30)
    assert out["patchBody"] == {"properties": {"retentionInDays": 30, "totalRetentionInDays": 30}}


def test_longer_existing_retention_is_untouched_and_verifiable():
    t = deepcopy(TABLE)
    t["properties"]["retentionInDays"] = 45
    assert plan_retention(t, approved_workspace=WORKSPACE, minimum_days=30)["patchBody"] is None
    assert plan_retention(t, approved_workspace=WORKSPACE, minimum_days=30, verify=True)["status"] == "verified"


def test_readback_below_minimum_holds():
    with pytest.raises(RetentionHeld, match="approved minimum"):
        plan_retention(TABLE, approved_workspace=WORKSPACE, minimum_days=30, verify=True)


@pytest.mark.parametrize("field,value", [
    ("retentionInDays", True), ("retentionInDays", -1), ("totalRetentionInDays", None),
    ("plan", "Basic"), ("provisioningState", "Updating"),
])
def test_unknown_or_other_table_mode_holds(field, value):
    t = deepcopy(TABLE)
    t["properties"][field] = value
    with pytest.raises(RetentionHeld):
        plan_retention(t, approved_workspace=WORKSPACE, minimum_days=30)


def test_wrong_workspace_holds():
    with pytest.raises(RetentionHeld, match="approved workspace"):
        plan_retention(TABLE, approved_workspace=WORKSPACE.replace("example-log", "other-log"), minimum_days=30)
