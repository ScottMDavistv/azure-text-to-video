# R4 B7 shared settings and checks (v5). Sourced by b7-wsl.sh and b7-role.sh; all three are
# hash-pinned by the PowerShell wrappers. Production paths only: no test overrides.
TENANT=773e9051-c546-4b75-9432-90f4f8242660
OWNER=d707e5a8-c225-40f3-a3c2-978ab90114b7
SUB=41fbffdc-1793-44f9-b70f-220ea8a9bc6c
RG_ID=/subscriptions/$SUB/resourceGroups/rg-textvideo-dev
ACCOUNT_ID=$RG_ID/providers/Microsoft.Storage/storageAccounts/sttextvideo1794671698
CONTAINER_SCOPE=$ACCOUNT_ID/blobServices/default/containers/oneclip-pilot
TABLE_SCOPE=$ACCOUNT_ID/tableServices/default/tables/VideoJobs
TABLE_ROLE_ID=0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3    # Storage Table Data Contributor (built-in)
ROLE_NAME="R4 B7 pilot blob writer"                    # custom role: blob read/write/add only
BLOB_ACTIONS="Microsoft.Storage/storageAccounts/blobServices/containers/blobs/read Microsoft.Storage/storageAccounts/blobServices/containers/blobs/write Microsoft.Storage/storageAccounts/blobServices/containers/blobs/add/action"
STATE=$HOME/r4-b7
RECEIPT=$STATE/role-receipt.json
AZ=/usr/bin/az
PY=/usr/bin/python3.12
say() { printf '%s\n' "$*"; }
stop() { say "STOPPED: $*"; exit 78; }

b7_lock() {  # one B7 operation at a time on this PC (collect, preflight, define, grant, remove)
  mkdir -p "$STATE"; chmod 700 "$STATE"
  exec 9>"$STATE/b7.lock"
  flock -n 9 || stop "another B7 run is in progress"
}

b7_native_az() {
  [ -x "$AZ" ] || stop "native Linux Azure CLI not found at $AZ"
  case "$(readlink -f "$AZ")" in /mnt/*) stop "az resolves to a Windows path; native Linux az required";; esac
}

b7_sign_in() {  # the device code is shown on screen; the PS wrappers keep it out of saved logs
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

# The exact condition text for a deadline (yyyy-mm-ddThh:mm:ssZ); the grant submits it and every
# check compares the live assignment to it as a whole (whitespace-normalized), with version 2.0.
b7_condition() {
  local dl=${1%Z}.0Z A=Microsoft.Storage/storageAccounts/blobServices/containers/blobs
  printf '%s' "((!(ActionMatches{'$A/read'}) AND !(ActionMatches{'$A/write'}) AND !(ActionMatches{'$A/add/action'})) OR (@Environment[UtcNow] DateTimeLessThan '$dl'))"
}

# Writes the owner's assignments at exactly $1 (full JSON) to $2. Exit 0 only on a clean read.
b7_read_assignments() {
  "$AZ" role assignment list --assignee "$OWNER" --scope "$1" -o json > "$2" 2>/dev/null || return 1
  "$PY" -I -c 'import json,sys; v=json.load(open(sys.argv[1])); sys.exit(0 if isinstance(v,list) else 1)' "$2"
}

# Verifies the custom role definition exactly; prints its GUID (role name) or stops.
b7_role_def_id() {
  local f; f=$(mktemp)
  "$AZ" role definition list --name "$ROLE_NAME" --custom-role-only true -o json > "$f" 2>/dev/null || { rm -f "$f"; stop "role definition read failed"; }
  "$PY" -I - "$f" "$RG_ID" "$BLOB_ACTIONS" <<'P' || { rm -f "$f"; stop "custom role missing or not exactly as reviewed"; }
import json, sys
rows = json.load(open(sys.argv[1])); rg = sys.argv[2]; want = sorted(sys.argv[3].split())
if len(rows) != 1: sys.exit(1)
r = rows[0]; perms = r.get("permissions") or []
if len(perms) != 1: sys.exit(1)
p = perms[0]
ok = (sorted(p.get("dataActions") or []) == want and not (p.get("actions") or []) and not (p.get("notActions") or [])
      and not (p.get("notDataActions") or []) and (r.get("assignableScopes") or []) == [rg]
      and r.get("roleType") == "CustomRole")
if not ok: sys.exit(1)
print(r["name"])
P
  rm -f "$f"
}

# The window-owned grant, re-read from Azure and checked field by field against the receipt.
# Prints "ok <deadline> <minutes-left>" or a reason. Never trusts the receipt alone.
b7_check_receipt() {
  [ -f "$RECEIPT" ] || { say "no window-owned grant recorded"; return 0; }
  local roleid live
  roleid=$(b7_role_def_id) || { say "custom role missing or not exactly as reviewed"; return 0; }
  live=$(mktemp)
  b7_read_assignments "$CONTAINER_SCOPE" "$live" || { rm -f "$live"; say "assignment read failed"; return 0; }
  "$PY" -I - "$RECEIPT" "$live" "$OWNER" "$roleid" "$CONTAINER_SCOPE" "$(b7_condition "$("$PY" -I -c 'import json,sys;print(json.load(open(sys.argv[1])).get("deadline",""))' "$RECEIPT")")" <<'P'
import json, sys, datetime
rec = json.load(open(sys.argv[1])); live = json.load(open(sys.argv[2])); owner, roleid, scope, want = sys.argv[3:7]
norm = lambda s: " ".join(str(s or "").split())
if rec.get("state") != "active":
    print("receipt is not active"); sys.exit(0)
rows = [r for r in live if r.get("id") == rec.get("id")]
if len(rows) != 1:
    print("recorded grant not found in Azure"); sys.exit(0)
r = rows[0]
if not (r.get("principalId") == owner and str(r.get("roleDefinitionId", "")).endswith("/" + roleid)
        and r.get("scope") == scope and norm(r.get("condition")) == norm(want)
        and str(r.get("conditionVersion")) == "2.0" and r.get("name") == rec["id"].rsplit("/", 1)[-1]):
    print("recorded grant does not match principal, role, scope, condition and version"); sys.exit(0)
deadline = datetime.datetime.strptime(rec["deadline"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
left = (deadline - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
print(f"ok {rec['deadline']} {int(left // 60)}" if left > 0 else "recorded grant has expired")
P
  rm -f "$live"
}

# Field-by-field table role check: an unconditional Storage Table Data Contributor for the
# owner at exactly the VideoJobs scope. Prints yes or no.
b7_table_role_ok() {
  local live; live=$(mktemp)
  b7_read_assignments "$TABLE_SCOPE" "$live" || { rm -f "$live"; say no; return 0; }
  "$PY" -I -c '
import json,sys
rows=json.load(open(sys.argv[1])); owner,role,scope=sys.argv[2:5]
print("yes" if any(r.get("principalId")==owner and str(r.get("roleDefinitionId","")).endswith("/"+role)
                   and r.get("scope")==scope and not r.get("condition") for r in rows) else "no")' "$live" "$OWNER" "$TABLE_ROLE_ID" "$TABLE_SCOPE"
  rm -f "$live"
}
