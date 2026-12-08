from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sys
from uuid import UUID

import pytest

# CI puts only backend on PYTHONPATH; the offline checkers live in scripts.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from v43_grant_closeout import expected_window_grants, verify_grant_closeout_checkpoint
from v43_restore_gate import RestoreHeld
from v43_window_order import FORWARD


def raw(value):
    return json.dumps(value, sort_keys=True).encode()


def sha(value):
    return hashlib.sha256(value).hexdigest()


def ident(i):
    return str(UUID(int=i))


def stamp(s):
    return f"2026-12-06T15:00:{s:02d}Z"


def fixture():
    target = raw(dict(tenantId=ident(100), subscriptionId=ident(101), location="eastus",
                      baselineResourceGroup="rg-textvideo-dev", windowResourceGroup="rg-textvideo-r4-window",
                      baselineKind="local-wsl", windowEnvironment="cae-textvideo-priv", studioProjectId=ident(102),
                      baselineApiOrigin="http://127.0.0.1:8000", baselineStudioOrigin="http://localhost:5173",
                      baselineTree="b"*40))
    publisher = raw(dict(targetSha256=sha(target), runId="abcdef012345", sourceRegistry="devtest", destinationRegistry="a18test",
                         access={k: dict(principalId=ident(i), assignmentId=ident(i+100))
                                 for i, k in enumerate(("api", "worker", "publisher"), 1)}))
    purposes = ["apiTable", "apiQueueSend", "apiBlobRead", "workerQueue", "workerBlob", "workerTable", "vaultCanary"]
    roles = raw(dict(publisherPlanSha256=sha(publisher), storageAccount="a18storage", vaultName="vault-test",
                     vaultPrincipalId=ident(4), assignmentIds={k: ident(i+100) for i, k in enumerate(purposes, 4)}))
    window = raw(dict(targetSha256=sha(target), grantClosurePlanSha256=sha(roles), stopForwardAtUtc=stamp(42)))
    def event(name, at, digest="a"*64):
        return dict(name=name, atUtc=stamp(at), planSha256=sha(window), receiptSha256=digest)
    journal = [event(name, at) for name, at in zip(FORWARD[:7], (1, 2, 3, 9, 18, 27, 36))]
    journal += [event("restore_started", 44), event("a18_drained", 45), event("restore_fenced_verified", 48, "e"*64)]
    grants = expected_window_grants(target, publisher, roles)
    opening = dict(planSha256=sha(window), stageEvidenceSha256=journal[3]["receiptSha256"],
                   confirmedAssignments=[dict(id=k, absentAtUtc=stamp(7), createDispatchedAtUtc=stamp(13),
                                              createdObservedAtUtc=stamp(20), createdAssignment=deepcopy(v),
                                              beforeStatus=404, beforeCode="RoleAssignmentNotFound", createdStatus=200)
                                         for k, v in grants.items()])
    capture = dict(planSha256=sha(window), openingEvidenceSha256=sha(raw(opening)),
                   restoreEvidenceSha256=journal[-1]["receiptSha256"], observedAtUtc=stamp(55),
                   closures=[dict(id=k, ownership=deepcopy(v), ownershipStatus=200, ownershipAtUtc=stamp(49),
                                  removalDispatchedAtUtc=stamp(51), finalObservedAtUtc=stamp(53),
                                  finalStatus=404, finalCode="RoleAssignmentNotFound") for k,v in grants.items()])
    args = dict(target_raw=target, publisher_plan_raw=publisher, closure_plan_raw=roles, window_raw=window,
                events=journal, now=datetime(2026,12,6,15,0,56,tzinfo=timezone.utc))
    return args, opening, capture


def run(args, opening, capture, **kw):
    return verify_grant_closeout_checkpoint(**args, opening_raw=raw(opening), capture_raw=raw(capture),
                                            **({"verified_opening_sha": sha(raw(opening))} | kw))


def test_exact_closure_for_all_roles_is_only_a_partial_gate_receipt():
    args, opening, capture = fixture()
    result = run(args, opening, capture)
    assert result["assignmentCount"] == 10
    assert result["evidenceSha256"] == sha(raw(capture))
    assert result["status"] == "destination_role_assignments_closed"
    assert not (result["liveAuthorized"] or result["writesAuthorized"] or result["reopenAuthorized"])
    assert "event" not in result
    scope = [row["ownership"]["scope"] for row in capture["closures"]]
    assert len([p for p in scope if "/registries/" in p]) == 3
    assert len([p for p in scope if "/storageAccounts/" in p]) == 6
    assert len([p for p in scope if p.endswith("/secrets/a18-proof-abcdef012345")]) == 1
    assert all("/resourceGroups/rg-textvideo-r4-window/" in p for p in scope)


@pytest.mark.parametrize("fault", [
    "missing", "duplicate", "outside scope", "wrong condition", "wrong marker", "unrelated 404",
    "wrong restore", "wrong window", "too soon", "stale", "float status", "not created", "bad opening",
    "unverified opening", "bad stage", "ambiguous early rollback", "role before live approval",
    "wrong role", "wrong principal",
])
def test_incomplete_or_mismatched_evidence_holds(fault):
    args, opening, capture = fixture()
    row = capture["closures"][0]
    kwargs = {}
    if fault == "missing": capture["closures"].pop()
    elif fault == "duplicate": capture["closures"][-1] = deepcopy(row)
    elif fault == "outside scope": row["ownership"]["scope"] = "/unrelated"
    elif fault == "wrong condition": row["ownership"]["condition"] = None
    elif fault == "wrong marker": row["ownership"]["description"] = "foreign"
    elif fault == "wrong role": row["ownership"]["roleDefinitionId"] = "/unrelated"
    elif fault == "wrong principal": row["ownership"]["principalId"] = ident(900)
    elif fault == "unrelated 404": row["finalCode"] = "ResourceGroupNotFound"
    elif fault == "wrong restore": capture["restoreEvidenceSha256"] = "a"*64
    elif fault == "wrong window": capture["planSha256"] = "a"*64
    elif fault == "too soon": row["ownershipAtUtc"] = stamp(48)
    elif fault == "stale": args["now"] += timedelta(minutes=1)
    elif fault == "float status": row["finalStatus"] = 404.0
    elif fault == "not created": opening["confirmedAssignments"][0]["createdStatus"] = 404
    elif fault == "bad opening": opening["confirmedAssignments"][0]["beforeStatus"] = 200
    elif fault == "unverified opening": kwargs["verified_opening_sha"] = "c"*64
    elif fault == "bad stage": opening["stageEvidenceSha256"] = "c"*64
    elif fault == "ambiguous early rollback": args["events"].pop(6)
    else: opening["confirmedAssignments"][0]["absentAtUtc"] = stamp(3)
    capture["openingEvidenceSha256"] = sha(raw(opening))
    with pytest.raises(RestoreHeld):
        run(args, opening, capture, **kwargs)


@pytest.mark.skipif(not shutil.which("bicep"), reason="Bicep CLI unavailable")
def test_destination_closeout_matches_all_compiled_role_declarations(tmp_path):
    from test_v43_a18_data_iac import END, predict

    args, _, _ = fixture()
    publisher = json.loads(args["publisher_plan_raw"])
    plan = json.loads(args["closure_plan_raw"])
    target = raw(json.loads(args["target_raw"]) | {"subscriptionId": "33333333-3333-4333-8333-333333333333"})
    publisher["targetSha256"] = sha(target)
    plan["publisherPlanSha256"] = sha(raw(publisher))
    expected = expected_window_grants(target, raw(publisher), raw(plan))
    base = {"runId": publisher["runId"], "registryName": publisher["destinationRegistry"]}
    rows = predict(tmp_path, "roles-private.bicep", base | {
        "windowEndUtc": END, "storageAccountName": plan["storageAccount"],
        "assignmentNames": {k: v for k, v in plan["assignmentIds"].items() if k != "vaultCanary"} | {
            "apiAcrPull": publisher["access"]["api"]["assignmentId"],
            "workerAcrPull": publisher["access"]["worker"]["assignmentId"],
        },
    })
    rows += predict(tmp_path, "a18-publisher-access.bicep", base | {
        "publisherAssignmentName": publisher["access"]["publisher"]["assignmentId"],
    })
    rows += predict(tmp_path, "a18-vault-canary-access.bicep", {
        "runId": publisher["runId"], "vaultName": plan["vaultName"], "assignmentName": plan["assignmentIds"]["vaultCanary"],
    })
    roles = {row["id"]: row["properties"] for row in rows if row["type"].endswith("/roleAssignments")}
    assert set(roles) == set(expected)
    names = {ident(1): "id-textvideo-api-win", ident(2): "id-textvideo-synthetic-worker",
             ident(3): "id-textvideo-a18-publisher", ident(4): "id-textvideo-a18-vault-probe"}
    for rid, props in roles.items():
        grant = expected[rid]
        for k in ("roleDefinitionId", "description", "condition", "conditionVersion"):
            assert props.get(k) == grant[k]
        # ARM identity reference resolves to a concrete principal only in the live environment.
        assert names[grant["principalId"]] in props["principalId"]
