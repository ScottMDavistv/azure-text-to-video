#!/usr/bin/env bash
# R4 B7: Scott's time-bounded Storage Blob Data Contributor on the oneclip-pilot container ONLY.
# Called only by 0024-r4-b7-blob-role.ps1. Usage: b7-role.sh <show|grant|remove> <evidence-dir> [hours 1-4]
# - grant: refuses if ANY matching assignment already exists (no baseline is ever touched). Creates one
#   assignment whose Azure condition refuses every blob data action after the deadline (UtcNow), so the
#   grant expires even if remove never runs. Records a durable receipt (~/r4-b7/role-receipt.json).
# - remove: deletes ONLY the receipt's assignment ID after re-checking principal, role, scope and
#   deadline; verifies it is gone. Without a receipt it removes nothing.
set -euo pipefail
. "$(dirname "$0")/b7-common.sh"
[ $# -ge 2 ] && [ $# -le 3 ] || stop "usage: show|grant|remove evidence-dir [hours]"
MODE=$1; EVID=$2; HOURS=${3:-2}
case "$MODE" in show|grant|remove) ;; *) stop "mode must be show, grant or remove";; esac
[[ "$HOURS" =~ ^[1-4]$ ]] || stop "hours must be 1 to 4"
mkdir -p "$EVID"
b7_lock
b7_native_az
b7_sign_in

matching() {  # IDs: Blob Data Contributor, this principal, exactly the container scope
  b7_assignments_at "$CONTAINER_SCOPE" | python3 -c '
import json,sys
role=sys.argv[1]
print("\n".join(r["id"] for r in json.load(sys.stdin) if str(r.get("roleDefinitionId","")).endswith("/"+role)))' "$BLOB_ROLE_ID"
}
before=$(matching)
say "matching assignments before: ${before:-none}"
say "receipt: $( [ -f "$RECEIPT" ] && cat "$RECEIPT" || echo none )"

case "$MODE" in
  show)
    say "window grant: $(b7_check_receipt)" ;;
  grant)
    [ -z "$before" ] || stop "a matching assignment already exists; B7 will not open a window over existing access"
    if [ -f "$RECEIPT" ] && grep -q '"state": "active"' "$RECEIPT"; then stop "an active receipt exists; run remove first"; fi
    deadline=$(date -u -d "+$HOURS hours" +%Y-%m-%dT%H:%M:%SZ)
    dl=${deadline%Z}.0Z
    A=Microsoft.Storage/storageAccounts/blobServices/containers/blobs
    cond="((!(ActionMatches{'$A/read'}) AND !(ActionMatches{'$A/write'}) AND !(ActionMatches{'$A/add/action'}) AND !(ActionMatches{'$A/delete'}) AND !(ActionMatches{'$A/move/action'})) OR (@Environment[UtcNow] DateTimeLessThan '$dl'))"
    printf '{"state": "creating", "deadline": "%s"}\n' "$deadline" > "$RECEIPT"
    set +e
    "$AZ" role assignment create --assignee-object-id "$OWNER" --assignee-principal-type User \
      --role "$BLOB_ROLE_ID" --scope "$CONTAINER_SCOPE" --condition "$cond" --condition-version 2.0 \
      --description "R4 B7 window; blob data actions refused after $deadline" -o none
    rc=$?
    set -e
    # Reconcile by read-back (covers a lost acknowledgement): the baseline was empty under the lock,
    # so exactly one matching assignment now is the window's own.
    after=$(matching)
    n=$(printf '%s' "$after" | grep -c . || true)
    if [ "$n" = 1 ]; then
      printf '{"state": "active", "id": "%s", "deadline": "%s", "created": "%s"}\n' "$after" "$deadline" "$(date -u +%FT%TZ)" > "$RECEIPT"
      check=$(b7_check_receipt)
      case "$check" in ok*) say "granted until $deadline: $after" ;; *) stop "granted but not verified: $check (run remove)";; esac
    elif [ "$n" = 0 ]; then
      rm -f "$RECEIPT"; stop "create failed (exit $rc); nothing granted"
    else
      stop "more than one matching assignment after grant; investigate before anything else"
    fi ;;
  remove)
    [ -f "$RECEIPT" ] || { say "no window-owned grant recorded; nothing removed"; exit 0; }
    id=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("id",""))' "$RECEIPT")
    if [ -z "$id" ]; then
      [ -z "$before" ] || stop "receipt has no ID but a matching assignment exists; not deleting it (could be baseline)"
      mv "$RECEIPT" "$STATE/role-receipt-closed-$(date -u +%Y%m%dT%H%M%SZ).json"; say "no grant was created; receipt closed"; exit 0
    fi
    case "$id" in "$CONTAINER_SCOPE"/providers/Microsoft.Authorization/roleAssignments/*) ;; *) stop "receipt ID is not at the container scope";; esac
    printf '%s\n' "$before" | grep -qxF "$id" || { mv "$RECEIPT" "$STATE/role-receipt-closed-$(date -u +%Y%m%dT%H%M%SZ).json"; say "recorded grant already gone; receipt closed"; exit 0; }
    "$AZ" role assignment delete --ids "$id" || stop "delete failed for $id"
    if matching | grep -qxF "$id"; then stop "assignment still present after remove: $id"; fi
    mv "$RECEIPT" "$STATE/role-receipt-closed-$(date -u +%Y%m%dT%H%M%SZ).json"
    say "removed: $id" ;;
esac
after=$(matching)
say "matching assignments after: ${after:-none}"
printf '%s\n' "mode=$MODE" "before=${before:-none}" "after=${after:-none}" "utc=$(date -u +%FT%TZ)" > "$EVID/b7-role-$MODE.txt"
[ -f "$RECEIPT" ] && cp "$RECEIPT" "$EVID/b7-role-receipt.json" || true
exit 0
