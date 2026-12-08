"""Read-only v4.3 setup checks for an already approved baseline.

Use only after the approved candidate, images and targets are pinned. No
account switch, sign-in, secret lookup, resource apply, or job mutation.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

from v43_window_target import parse_target, verify_account, _uuid
from v43_restore_gate import _object


class SetupHeld(ValueError):
    pass


_SHA = re.compile(r"[0-9a-f]{64}", re.ASCII)
_IMAGE = re.compile(r"[a-z0-9][a-z0-9./_-]*@sha256:[0-9a-f]{64}", re.ASCII)
_FIELDS = {"targetSha256", "candidateCommit", "studioArtifactSha256", "apiImage", "workerImage",
           "studioClientId", "apiClientId", "storageAccount", "container", "jobsTable"}


def config(plan_raw, target_raw, expected_plan_sha):
    plan = _object(plan_raw)
    if (set(plan) != _FIELDS or not all(isinstance(value, str) for value in plan.values()) or
            hashlib.sha256(plan_raw).hexdigest() != expected_plan_sha or
            plan["targetSha256"] != hashlib.sha256(target_raw).hexdigest() or
            not re.fullmatch(r"[0-9a-f]{40}", plan["candidateCommit"], re.ASCII) or
            not _SHA.fullmatch(plan["studioArtifactSha256"]) or
            not all(_IMAGE.fullmatch(plan[k]) for k in ("apiImage", "workerImage")) or
            plan["studioClientId"] == plan["apiClientId"] or
            not all(_uuid(plan[k]) for k in ("studioClientId", "apiClientId")) or
            not re.fullmatch(r"[a-z0-9]{3,24}", plan["storageAccount"], re.ASCII) or
            not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", plan["container"], re.ASCII) or
            "--" in plan["container"] or
            not re.fullmatch(r"[A-Za-z][A-Za-z0-9]{2,62}", plan["jobsTable"], re.ASCII)):
        raise SetupHeld("target, candidate or scope is not pinned")
    return plan, parse_target(target_raw)


def azure_read(argv):
    try:
        result = subprocess.run(["az", *argv, "--only-show-errors", "--output", "json"],
                                check=True, capture_output=True, timeout=20)
        return _object(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SetupHeld("approved read did not verify") from exc


def check_setup(plan_raw, target_raw, expected_plan_sha, *, read=azure_read, data=None):
    plan, target = config(plan_raw, target_raw, expected_plan_sha)
    account = read(["account", "show", "--query", "{id:id,tenantId:tenantId,state:state}"])
    verify_account(target, tenant_id=account.get("tenantId"), subscription_id=account.get("id"))
    if account.get("state") != "Enabled":
        raise SetupHeld("approved Azure subscription is not enabled")

    def registration(key):
        client = plan[key]
        fields = ("appId:appId,signInAudience:signInAudience,spa:spa.redirectUris,"
                  "uris:identifierUris,scopes:api.oauth2PermissionScopes[].{id:id,value:value,isEnabled:isEnabled}")
        result = read(["ad", "app", "show", "--id", client,
                       "--query", "{" + fields + "}"])
        if result.get("appId") != client or result.get("signInAudience") != "AzureADMyOrg":
            raise SetupHeld("Entra registration did not match the approved application")
        return result

    spa, api = registration("studioClientId"), registration("apiClientId")
    if spa.get("spa") not in (["http://localhost:5173"], ["http://localhost:5173/"]):
        raise SetupHeld("Studio registration does not have the exact loopback redirect")
    if api.get("uris") != ["api://" + plan["apiClientId"]]:
        raise SetupHeld("API application URI did not match")
    scopes = api.get("scopes")
    if type(scopes) is not list or any(type(scope) is not dict for scope in scopes):
        raise SetupHeld("API delegated permission read-back is missing or malformed")
    matches = [scope for scope in scopes if scope.get("value") == "access_as_user"]
    if (len(matches) != 1 or matches[0].get("isEnabled") is not True or
            not isinstance(matches[0].get("id"), str) or not _uuid(matches[0]["id"])):
        raise SetupHeld("API delegated access_as_user permission is not uniquely enabled")

    scope = ("/subscriptions/" + target["subscriptionId"] + "/resourceGroups/" +
             target["baselineResourceGroup"] + "/providers/Microsoft.Storage/storageAccounts/" +
             plan["storageAccount"])
    observed = read(["storage", "account", "show", "--ids", scope,
                     "--query", "{id:id,location:location}"])
    location = observed.get("location")
    # Accept the one Azure display-name spelling confirmed for this target.
    # The pinned plan continues to require the canonical location.
    if location == "East US":
        location = "eastus"
    if observed.get("id") != scope or location != target["location"]:
        raise SetupHeld("storage account scope did not match")

    (data or read_data)(plan, target)
    # Recheck ambient CLI context so a simultaneous account switch cannot yield PASS.
    last = read(["account", "show", "--query", "{id:id,tenantId:tenantId,state:state}"])
    if last != account:
        raise SetupHeld("Azure account changed during the check")
    return {"status": "baseline_setup_readback", "planSha256": expected_plan_sha,
            "targetSha256": plan["targetSha256"], "writes": 0,
            "checks": ["account", "registrations", "delegated-scope-configured", "private-container", "table-read"],
            "effectiveAccessVerified": False, "interactiveSignInVerified": False,
            "liveAccepted": False}


def read_data(plan, target):
    # Entra credentials only. No keys, SAS, CLI account switching or automatic login.
    from azure.identity import AzureCliCredential
    from azure.storage.blob import BlobServiceClient
    from azure.data.tables import TableServiceClient

    host = plan["storageAccount"]
    with AzureCliCredential(tenant_id=target["tenantId"], process_timeout=10) as cred, \
            BlobServiceClient(f"https://{host}.blob.core.windows.net", cred, retry_total=0,
                              connection_timeout=5, read_timeout=5) as blob, \
            TableServiceClient(f"https://{host}.table.core.windows.net", cred, retry_total=0,
                               connection_timeout=5, read_timeout=5) as table:
        props = blob.get_container_client(plan["container"]).get_container_properties()
        if "public_access" not in props or props["public_access"] is not None:
            raise SetupHeld("container privacy could not be verified")
        # Check a read against only the pinned table, without retrieving job rows.
        rows = table.get_table_client(plan["jobsTable"]).query_entities(
            query_filter="PartitionKey eq 'v43-setup-readiness-only'",
            select=["PartitionKey"], results_per_page=1, timeout=5)
        iterator = iter(rows.by_page())
        first = next(iterator, None)
        if first is not None:
            next(iter(first), None)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("plan", type=Path)
    p.add_argument("target", type=Path)
    p.add_argument("--expect-plan-sha256", required=True)
    p.add_argument("--approved-readonly-preflight", action="store_true")
    args = p.parse_args(argv)

    def bounded(path):
        with path.open("rb") as stream:
            return stream.read(128 * 1024 + 1)

    try:
        plan_raw, target_raw = bounded(args.plan), bounded(args.target)
        config(plan_raw, target_raw, args.expect_plan_sha256)
        if not args.approved_readonly_preflight:
            print("Offline pins match. No Azure reads performed.")
            return 0
        print(json.dumps(check_setup(plan_raw, target_raw, args.expect_plan_sha256)))
        return 0
    except Exception:
        # Exception bodies from the CLI and SDK are never printed.
        print("HOLD: approved setup could not be verified.")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
