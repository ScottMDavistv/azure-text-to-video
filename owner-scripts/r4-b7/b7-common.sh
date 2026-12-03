# R4 B7 shared settings and checks. Sourced by b7-wsl.sh and b7-role.sh (both hash-pinned by the PS wrappers).
TENANT=773e9051-c546-4b75-9432-90f4f8242660
OWNER=d707e5a8-c225-40f3-a3c2-978ab90114b7
SUB=41fbffdc-1793-44f9-b70f-220ea8a9bc6c
ACCOUNT_ID=/subscriptions/$SUB/resourceGroups/rg-textvideo-dev/providers/Microsoft.Storage/storageAccounts/sttextvideo1794671698
CONTAINER_SCOPE=$ACCOUNT_ID/blobServices/default/containers/oneclip-pilot
TABLE_SCOPE=$ACCOUNT_ID/tableServices/default/tables/VideoJobs
BLOB_ROLE_ID=ba92f5b4-2d11-453d-a403-e96b0029c9fe     # Storage Blob Data Contributor
TABLE_ROLE_ID=0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3    # Storage Table Data Contributor
STATE=$HOME/r4-b7
RECEIPT=$STATE/role-receipt.json
AZ=${B7_AZ:-/usr/bin/az}
say() { printf '%s\n' "$*"; }
stop() { say "STOPPED: $*"; exit 78; }

b7_lock() {  # one B7 operation at a time on this PC (collect, preflight, grant, remove)
  mkdir -p "$STATE"; chmod 700 "$STATE"
  exec 9>"$STATE/b7.lock"
  flock -n 9 || stop "another B7 run is in progress"
}

b7_native_az() {
  [ -x "$AZ" ] || stop "native Linux Azure CLI not found at $AZ"
  case "$(readlink -f "$AZ")" in /mnt/*) stop "az resolves to a Windows path; native Linux az required";; esac
}

b7_sign_in() {  # device code is shown on screen; the PS wrapper keeps it out of the saved log
  if ! "$AZ" account show --query tenantId -o tsv 2>/dev/null | grep -qx "$TENANT"; then
    "$AZ" login --tenant "$TENANT" --use-device-code --allow-no-subscriptions >/dev/null || stop "az login failed"
  fi
  "$AZ" account set --subscription "$SUB" || stop "subscription $SUB not available to this sign-in"
  local tid oid
  tid=$("$AZ" account show --query tenantId -o tsv); oid=$("$AZ" ad signed-in-user show --query id -o tsv)
  [ "$tid" = "$TENANT" ] || stop "signed-in tenant is $tid, not the approved tenant"
  [ "$oid" = "$OWNER" ] || stop "signed-in object ID is $oid, not the approved owner"
  say "tenant: $tid"; say "object id: $oid"
}

# Prints JSON of the owner's assignments at exactly SCOPE (any role), or stops.
b7_assignments_at() {
  "$AZ" role assignment list --assignee "$OWNER" --scope "$1" \
    --query "[?scope=='$1'].{id:id, principalId:principalId, roleDefinitionId:roleDefinitionId, scope:scope, condition:condition}" \
    -o json || stop "role assignment read failed for $1"
}

# The window-owned blob grant, re-verified against Azure. Prints "ok <deadline>" or a reason.
b7_check_receipt() {
  [ -f "$RECEIPT" ] || { say "no window-owned grant recorded"; return 0; }
  local live; live=$(b7_assignments_at "$CONTAINER_SCOPE")
  python3 - "$RECEIPT" "$OWNER" "$BLOB_ROLE_ID" "$CONTAINER_SCOPE" "$live" <<'P'
import json, sys, datetime
rec = json.load(open(sys.argv[1])); owner, role, scope, live = sys.argv[2:6]
rows = [r for r in json.loads(live) if r.get("id") == rec.get("id")]
now = datetime.datetime.now(datetime.timezone.utc)
try:
    deadline = datetime.datetime.strptime(rec["deadline"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
except Exception:
    print("receipt deadline malformed"); sys.exit(0)
if rec.get("state") != "active" or len(rows) != 1:
    print("recorded grant not found in Azure"); sys.exit(0)
r = rows[0]
if (r.get("principalId") != owner or not str(r.get("roleDefinitionId", "")).endswith("/" + role)
        or r.get("scope") != scope or rec["deadline"].replace("Z", ".0Z") not in (r.get("condition") or "")):
    print("recorded grant does not match principal, role, scope and deadline"); sys.exit(0)
left = (deadline - now).total_seconds()
print(f"ok {rec['deadline']} {int(left // 60)}" if left > 0 else "recorded grant has expired")
P
}
