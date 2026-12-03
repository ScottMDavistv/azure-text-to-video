#!/usr/bin/env bash
# R4 B7: Scott's time-bounded blob data role for the A10 collect write and A12 playback read.
# Called only by 0024-r4-b7-blob-role.ps1. Usage: b7-role.sh <show|grant|remove> <evidence-dir>
# - Native Linux az only; approved tenant and object ID checked first.
# - Exactly one role (Storage Blob Data Contributor), one principal (Scott), one scope (the
#   oneclip-pilot container). Nothing at any other scope is created or removed.
# - grant is idempotent; remove deletes only assignments matching all three, by ID.
set -euo pipefail
TENANT=773e9051-c546-4b75-9432-90f4f8242660
OWNER=d707e5a8-c225-40f3-a3c2-978ab90114b7
SUB=41fbffdc-1793-44f9-b70f-220ea8a9bc6c
ROLE_ID=ba92f5b4-2d11-453d-a403-e96b0029c9fe   # Storage Blob Data Contributor (built-in)
SCOPE=/subscriptions/$SUB/resourceGroups/rg-textvideo-dev/providers/Microsoft.Storage/storageAccounts/sttextvideo1794671698/blobServices/default/containers/oneclip-pilot
AZ=${B7_AZ:-/usr/bin/az}
say() { printf '%s\n' "$*"; }
stop() { say "STOPPED: $*"; exit 78; }
[ $# -eq 2 ] || stop "usage: show|grant|remove evidence-dir"
MODE=$1; EVID=$2
case "$MODE" in show|grant|remove) ;; *) stop "mode must be show, grant or remove";; esac
mkdir -p "$EVID"
[ -x "$AZ" ] || stop "native Linux Azure CLI not found at $AZ"
case "$(readlink -f "$AZ")" in /mnt/*) stop "az resolves to a Windows path; native Linux az required";; esac

if ! "$AZ" account show --query tenantId -o tsv 2>/dev/null | grep -qx "$TENANT"; then
  "$AZ" login --tenant "$TENANT" --use-device-code --allow-no-subscriptions >/dev/null || stop "az login failed"
fi
"$AZ" account set --subscription "$SUB" || stop "subscription not available"
[ "$("$AZ" account show --query tenantId -o tsv)" = "$TENANT" ] || stop "wrong tenant"
[ "$("$AZ" ad signed-in-user show --query id -o tsv)" = "$OWNER" ] || stop "signed in as someone other than the approved owner"

list() {  # IDs of assignments matching role + principal + exact scope
  "$AZ" role assignment list --assignee "$OWNER" --scope "$SCOPE" \
    --query "[?scope=='$SCOPE' && ends_with(roleDefinitionId, '$ROLE_ID')].id" -o tsv
}
before=$(list) || stop "role assignment read failed"
say "matching assignments before: ${before:-none}"
case "$MODE" in
  show) ;;
  grant)
    if [ -n "$before" ]; then say "already granted; nothing created"
    else
      "$AZ" role assignment create --assignee-object-id "$OWNER" --assignee-principal-type User \
        --role "$ROLE_ID" --scope "$SCOPE" --query id -o tsv > "$EVID/b7-role-created-id.txt" || stop "create failed"
      say "created: $(cat "$EVID/b7-role-created-id.txt")"
    fi ;;
  remove)
    if [ -z "$before" ]; then say "nothing to remove"
    else
      while read -r id; do
        [ -n "$id" ] || continue
        case "$id" in "$SCOPE"/providers/Microsoft.Authorization/roleAssignments/*) ;; *) stop "refusing to delete $id (not at the container scope)";; esac
        "$AZ" role assignment delete --ids "$id" || stop "delete failed for $id"
        say "removed: $id"
      done <<< "$before"
    fi ;;
esac
after=$(list) || stop "role assignment read-back failed"
say "matching assignments after: ${after:-none}"
printf '%s\n' "mode=$MODE" "before=${before:-none}" "after=${after:-none}" "utc=$(date -u +%FT%TZ)" > "$EVID/b7-role-$MODE.txt"
if [ "$MODE" = grant ] && [ -z "$after" ]; then stop "grant not visible on read-back"; fi
if [ "$MODE" = remove ] && [ -n "$after" ]; then stop "assignment still present after remove"; fi
exit 0
