#!/usr/bin/env bash
# R4 B7 (v5): the custom role "R4 B7 pilot blob writer" and Scott's deadline-bound grant of it on the
# oneclip-pilot container ONLY. Called only by 0024-r4-b7-blob-role.ps1.
#   b7-role.sh <show|define|grant|remove> <evidence-dir> [hours 1-4]
# define: creates the custom role once (data actions blob read/write/add only; no control-plane
#         actions; assignable in rg-textvideo-dev only), or verifies it exactly.
# grant:  refuses if the owner has ANY assignment at the container scope. Chooses the assignment
#         GUID and saves it in the receipt BEFORE creating, then reconciles only that exact ID.
#         The assignment's condition refuses all three data actions after the deadline.
# remove: deletes only the receipt's exact ID after re-verifying it field by field; closes the
#         receipt only after a clean read shows that ID absent. Any failed read keeps it open.
set -euo pipefail
if [ "${B7_CLEAN:-}" != 1 ]; then  # B7-02: start from an empty environment
  exec /usr/bin/env -i HOME="$HOME" PATH=/usr/bin:/bin LANG=C.UTF-8 B7_CLEAN=1 /bin/bash "$0" "$@"
fi
. "$(dirname "$0")/b7-common.sh"
[ $# -ge 2 ] && [ $# -le 3 ] || stop "usage: show|define|grant|remove evidence-dir [hours]"
MODE=$1; EVID=$2; HOURS=${3:-2}
case "$MODE" in show|define|grant|remove) ;; *) stop "mode must be show, define, grant or remove";; esac
[[ "$HOURS" =~ ^[1-4]$ ]] || stop "hours must be 1 to 4"
mkdir -p "$EVID"
b7_lock
b7_native_az
b7_sign_in
pyfield() { "$PY" -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get(sys.argv[2],""))' "$1" "$2"; }
close_receipt() { mv "$RECEIPT" "$STATE/role-receipt-closed-$(date -u +%Y%m%dT%H%M%SZ).json"; }
LIVE=$(mktemp); trap 'rm -f "$LIVE"' EXIT

case "$MODE" in
  show)
    say "receipt: $( [ -f "$RECEIPT" ] && cat "$RECEIPT" || echo none )"
    say "window grant: $(b7_check_receipt)" ;;

  define)
    if roleid=$(b7_role_def_id 2>/dev/null); then say "custom role already defined exactly as reviewed: $roleid"
    else
      existing=$("$AZ" role definition list --name "$ROLE_NAME" --custom-role-only true --query "length(@)" -o tsv) \
        || stop "role definition read failed"
      [ "$existing" = 0 ] || stop "a custom role named '$ROLE_NAME' exists but differs; not changing it"
      def=$(mktemp)
      "$PY" -I - "$def" "$ROLE_NAME" "$RG_ID" "$BLOB_ACTIONS" <<'P'
import json, sys
json.dump({"Name": sys.argv[2], "IsCustom": True,
           "Description": "R4 B7: read, write and add blobs only (A10 owner-copy collect). No delete, no move, no container or control-plane actions.",
           "Actions": [], "NotActions": [], "DataActions": sys.argv[4].split(), "NotDataActions": [],
           "AssignableScopes": [sys.argv[3]]}, open(sys.argv[1], "w"))
P
      "$AZ" role definition create --role-definition "@$def" -o none || { rm -f "$def"; stop "role definition create failed"; }
      rm -f "$def"
      roleid=$(b7_role_def_id) || stop "created role does not read back exactly as reviewed"
      say "custom role defined: $roleid"
    fi
    printf '%s\n' "mode=define" "role=$roleid" "utc=$(date -u +%FT%TZ)" > "$EVID/b7-role-define.txt" ;;

  grant)
    roleid=$(b7_role_def_id) || stop "custom role missing or not exactly as reviewed (run -Mode define first)"
    [ ! -f "$RECEIPT" ] || stop "a receipt already exists ($(pyfield "$RECEIPT" state)); run remove first"
    b7_read_assignments "$CONTAINER_SCOPE" "$LIVE" || stop "assignment read failed"
    n=$("$PY" -I -c 'import json,sys; print(sum(1 for r in json.load(open(sys.argv[1])) if r.get("principalId")==sys.argv[2]))' "$LIVE" "$OWNER")
    [ "$n" = 0 ] || stop "the owner already has $n assignment(s) at the container scope; B7 will not open a window over existing access"
    guid=$("$PY" -I -c 'import uuid; print(uuid.uuid4())')
    id=$CONTAINER_SCOPE/providers/Microsoft.Authorization/roleAssignments/$guid
    deadline=$(date -u -d "+$HOURS hours" +%Y-%m-%dT%H:%M:%SZ)
    printf '{"state": "planned", "id": "%s", "deadline": "%s", "role": "%s"}\n' "$id" "$deadline" "$roleid" > "$RECEIPT"
    set +e
    "$AZ" role assignment create --name "$guid" --assignee-object-id "$OWNER" --assignee-principal-type User \
      --role "$roleid" --scope "$CONTAINER_SCOPE" --condition "$(b7_condition "$deadline")" --condition-version 2.0 \
      --description "R4 B7 window $guid; blob data actions refused after $deadline" -o none
    rc=$?
    set -e
    b7_read_assignments "$CONTAINER_SCOPE" "$LIVE" || stop "read-back failed after create (exit $rc); receipt kept as planned; run remove"
    present=$("$PY" -I -c 'import json,sys; print(sum(1 for r in json.load(open(sys.argv[1])) if r.get("id")==sys.argv[2]))' "$LIVE" "$id")
    if [ "$present" = 0 ]; then close_receipt; stop "create failed (exit $rc); the chosen assignment does not exist; nothing granted"; fi
    "$PY" -I -c 'import json,sys; r=json.load(open(sys.argv[1])); r["state"]="active"; json.dump(r,open(sys.argv[1],"w"))' "$RECEIPT"
    check=$(b7_check_receipt)
    case "$check" in ok*) say "granted until $deadline: $id" ;; *) stop "granted but not verified: $check (run remove)";; esac ;;

  remove)
    [ -f "$RECEIPT" ] || { say "no window-owned grant recorded; nothing removed"; exit 0; }
    id=$(pyfield "$RECEIPT" id); roleid=$(pyfield "$RECEIPT" role)
    case "$id" in "$CONTAINER_SCOPE"/providers/Microsoft.Authorization/roleAssignments/*) ;; *) stop "receipt ID is not at the container scope; receipt kept";; esac
    b7_read_assignments "$CONTAINER_SCOPE" "$LIVE" || stop "assignment read failed; receipt kept"
    verdict=$("$PY" -I - "$LIVE" "$id" "$OWNER" "$roleid" "$CONTAINER_SCOPE" <<'P'
import json, sys
live = json.load(open(sys.argv[1])); i, owner, roleid, scope = sys.argv[2:6]
rows = [r for r in live if r.get("id") == i]
if not rows: print("absent")
elif (rows[0].get("principalId") == owner and str(rows[0].get("roleDefinitionId", "")).endswith("/" + roleid)
      and rows[0].get("scope") == scope and rows[0].get("name") == i.rsplit("/", 1)[-1]): print("ours")
else: print("foreign")
P
)
    case "$verdict" in
      absent) close_receipt; say "recorded grant is already absent; receipt closed" ;;
      foreign) stop "the recorded ID does not match the window grant; not deleting; receipt kept" ;;
      ours)
        "$AZ" role assignment delete --ids "$id" || stop "delete failed; receipt kept"
        b7_read_assignments "$CONTAINER_SCOPE" "$LIVE" || stop "read-back after delete failed; receipt kept"
        if "$PY" -I -c 'import json,sys; sys.exit(0 if any(r.get("id")==sys.argv[2] for r in json.load(open(sys.argv[1]))) else 1)' "$LIVE" "$id"; then
          stop "assignment still present after delete; receipt kept"
        fi
        close_receipt; say "removed: $id" ;;
    esac ;;
esac
printf '%s\n' "mode=$MODE" "utc=$(date -u +%FT%TZ)" > "$EVID/b7-role-$MODE.txt"
[ -f "$RECEIPT" ] && cp "$RECEIPT" "$EVID/b7-role-receipt.json" || true
exit 0
