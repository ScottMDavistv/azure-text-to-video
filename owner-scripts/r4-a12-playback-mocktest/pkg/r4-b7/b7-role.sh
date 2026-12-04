#!/usr/bin/env bash
# R4 B7 (v15): the custom role "R4 B7 pilot blob writer" and Scott's deadline-bound grant of it on the
# oneclip-pilot container ONLY. Called only by 0024-r4-b7-blob-role.ps1.
#   b7-role.sh <show|define|grant|remove> <evidence-dir> [hours 1-4]
# define: creates the custom role once (data actions blob read/write/add only; no control-plane
#         actions; assignable in rg-textvideo-dev only), or verifies it exactly.
# grant:  refuses if the owner has ANY assignment at the container scope or any receipt exists.
#         Chooses the assignment GUID and writes the receipt atomically BEFORE creating; afterwards it
#         reads only that exact ID (Get By ID). It never closes the receipt: if the grant is not
#         confirmed present, the receipt stays "planned" and remove settles it.
# remove: reads the receipt's exact ID; deletes it only if present and ours; closes the receipt only
#         on a confirmed RoleAssignmentNotFound (exact HTTP 404 + top-level code). Any failed,
#         unparseable or ambiguous read keeps it. A PLANNED receipt (create never confirmed) is not
#         closed before its deadline: remove exits 75 "reconcile-required" and keeps it, which also
#         blocks a new grant. After the deadline the grant's condition makes any late assignment inert.
set -euo pipefail
# v12: "<mode>-reader" works on the read-only role kind (A20.5/A12); plain modes on the writer.
case "${1:-}" in *-reader) B7_KIND=reader;; *) B7_KIND=writer;; esac
. "$(dirname "$0")/b7-common.sh"   # refuses any inherited environment (B7-02)
[ $# -ge 2 ] && [ $# -le 4 ] || stop "usage: show|define|grant|remove evidence-dir [hours [planned-guid] | expected-assignment-guid]"
MODE=${1%-reader}; EVID=$2; HOURS=2; EXPECT=; PLANNED=
GUID_RE='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
case "$MODE" in show|define|grant|remove) ;; *) stop "mode must be show, define, grant or remove";; esac
if [ "$MODE" = remove ]; then
  # v13: remove may be bound to the assignment a particular grant PLANNED; it then never touches any other.
  [ $# -le 3 ] || stop "remove takes at most one expected assignment GUID"
  EXPECT=${3:-}
  [ -z "$EXPECT" ] || [[ "$EXPECT" =~ $GUID_RE ]] || stop "expected assignment must be a lowercase GUID"
else
  HOURS=${3:-2}
  # v14 (A20.5 review 2): the CALLER may choose the GUID and record it for recovery BEFORE this runs.
  PLANNED=${4:-}
  [ -z "$PLANNED" ] || { [ "$MODE" = grant ] && [[ "$PLANNED" =~ $GUID_RE ]]; } || stop "planned assignment must be a lowercase GUID (grant only)"
fi
[[ "$HOURS" =~ ^[1-4]$ ]] || stop "hours must be 1 to 4"
mkdir -p "$EVID"
b7_lock
b7_native_az
# M-03 / D88 Q2 (0026 round): grant and remove are bounded from their first Azure call after any interactive
# sign-in (done first, outside the budget), so neither can hold the shared lock past its budget. remove's
# budget is its own (reserved): nothing before remove starts can spend it.
BOUND=$(mktemp -d); trap 'rm -rf "$BOUND"' EXIT
b7_login_if_needed
case "$MODE" in
  grant)  b7_bound_az "$B7_GRANT_SECONDS" "$BOUND" grant ;;
  remove) b7_bound_az "$B7_CLEANUP_SECONDS" "$BOUND" cleanup ;;
esac
b7_sign_in
# Strict field read (duplicate keys anywhere stop with 78; the receipt is never changed here).
pyfield() { "$PY" -I -c "$B7_PY_STRICT"'
import sys
print(strict_file(sys.argv[1]).get(sys.argv[2], ""))' "$1" "$2" || { echo "STOPPED: $1 could not be parsed strictly; kept" >&2; exit 78; }; }
# Closes the receipt only after a confirmed absence: writes a closure record (the receipt's fields plus
# state=closed, the close time and the final exact-ID readback) to the state folder and the evidence
# folder, then removes the active receipt. If the record cannot be written, the receipt is kept (78).
close_receipt() {
  local closed="$STATE/role-receipt-closed-$(date -u +%Y%m%dT%H%M%SZ).json"
  "$PY" -I -c "$B7_PY_STRICT"'
import os, sys, datetime
r = strict_file(sys.argv[1])
r["prior_state"] = r.get("state"); r["state"] = "closed"
r["closed"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
r["final_readback"] = sys.argv[4]
for path in sys.argv[2:4]:
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(r, f); f.flush(); os.fsync(f.fileno())
    os.replace(tmp, path)' "$RECEIPT" "$closed" "$EVID/b7-role-receipt-closed.json" "${1:-HTTP 404 RoleAssignmentNotFound (exact ID)}" \
    || { echo "STOPPED: closure record could not be written; receipt kept" >&2; exit 78; }
  rm -f "$RECEIPT"
}
LIVE=$(mktemp); trap 'rm -f "$LIVE"; rm -rf "$BOUND"' EXIT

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
      "$PY" -I - "$def" "$ROLE_NAME" "$RG_ID" "$BLOB_ACTIONS" "$ROLE_DESC" <<'P'
import json, sys
json.dump({"Name": sys.argv[2], "IsCustom": True,
           "Description": sys.argv[5],
           "Actions": [], "NotActions": [], "DataActions": sys.argv[4].split(), "NotDataActions": [],
           "AssignableScopes": [sys.argv[3]]}, open(sys.argv[1], "w"))
P
      "$AZ" role definition create --role-definition "@$def" -o none || { rm -f "$def"; stop "role definition create failed"; }
      rm -f "$def"
      roleid=$(b7_role_def_id) || stop "created role does not read back exactly as reviewed"
      say "custom role defined: $roleid"
    fi
    printf '%s\n' "mode=define" "kind=$B7_KIND" "role=$roleid" "utc=$(date -u +%FT%TZ)" > "$EVID/b7-role-define.txt" ;;

  grant)
    roleid=$(b7_role_def_id) || stop "custom role missing or not exactly as reviewed (run -Mode define first)"
    [ ! -f "$RECEIPT" ] || stop "a receipt already exists ($(pyfield "$RECEIPT" state)); run remove first"
    for other in $B7_ALL_RECEIPTS; do                # v13: windows of either kind serialize
      [ ! -e "$other" ] || stop "an unresolved window receipt exists ($other); close it first"
    done
    b7_read_assignments "$CONTAINER_SCOPE" "$LIVE" || stop "assignment read failed"
    n=$("$PY" -I -c 'import json,sys; print(sum(1 for r in json.load(open(sys.argv[1])) if r.get("principalId")==sys.argv[2]))' "$LIVE" "$OWNER")
    [ "$n" = 0 ] || stop "the owner already has $n assignment(s) at the container scope; B7 will not open a window over existing access"
    guid=${PLANNED:-$("$PY" -I -c 'import uuid; print(uuid.uuid4())')}
    # v15: a GUID that recovery already cancelled or closed is never granted (recovery won the race).
    [ ! -e "$STATE/cancelled-$guid" ] || stop "planned assignment $guid was cancelled by recovery; not granting it"
    ! grep -qs "/roleAssignments/$guid\"" "$STATE"/role-receipt-closed-*.json || stop "planned assignment $guid is already closed; not granting it"
    id=$CONTAINER_SCOPE/providers/Microsoft.Authorization/roleAssignments/$guid
    deadline=$(date -u -d "+$HOURS hours" +%Y-%m-%dT%H:%M:%SZ)
    b7_write_receipt state planned id "$id" deadline "$deadline" role "$roleid"
    printf '%s\n' "$guid" > "$EVID/b7-role-planned.txt"   # v13: what THIS grant planned (cleanup binds to it)
    set +e
    "$AZ" role assignment create --name "$guid" --assignee-object-id "$OWNER" --assignee-principal-type User \
      --role "$roleid" --scope "$CONTAINER_SCOPE" --condition "$(b7_condition "$deadline")" --condition-version 2.0 \
      --description "R4 B7 window $guid; blob data actions refused after $deadline" -o none
    rc=$?
    set -e
    st=$(b7_get_assignment_settled "$id" "$LIVE")
    if [ "$st" != present ]; then
      stop "create exit $rc; the chosen assignment is $st by exact ID. Receipt kept as planned: run -Mode remove to settle it"
    fi
    b7_write_receipt state active id "$id" deadline "$deadline" role "$roleid" created "$(date -u +%FT%TZ)"
    check=$(b7_check_receipt)
    case "$check" in ok*) say "granted until $deadline: $id" ;; *) stop "granted but not verified: $check (run remove)";; esac ;;

  remove)
    if [ -n "$EXPECT" ]; then
      want=$CONTAINER_SCOPE/providers/Microsoft.Authorization/roleAssignments/$EXPECT
      if [ ! -f "$RECEIPT" ]; then
        # Already closed earlier? Only a closure record for exactly this ID counts.
        rec=$(grep -l "\"$want\"" "$STATE"/role-receipt-closed-*.json 2>/dev/null | tail -1 || true)
        if [ -n "$rec" ]; then
          cp "$rec" "$EVID/b7-role-receipt-closed.json"
          say "planned assignment $EXPECT was already closed: $(basename "$rec")"; exit 0
        fi
        # v14: never recorded. grant writes its receipt BEFORE create under the shared lock, so the
        # assignment can exist only if something else made it; prove absence by exact ID.
        st=$(b7_get_assignment_settled "$want" "$LIVE")
        [ "$st" = absent ] || stop "planned assignment $EXPECT has no receipt and reads $st by exact ID; reconcile by hand (do not re-run settlement)"
        "$PY" -I -c 'import json,sys,datetime
r={"state":"closed","prior_state":"never_created","id":sys.argv[2],
   "closed":datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
   "final_readback":"HTTP 404 RoleAssignmentNotFound (exact ID); no receipt was ever written"}
json.dump(r,open(sys.argv[1],"w"))' "$EVID/b7-role-receipt-closed.json" "$want"
        # v15 (A20.5 review 3): a tombstone, written under the shared lock, so a delayed grant can never
        # create this GUID after recovery has closed it.
        printf '%s\n' "cancelled $(date -u +%FT%TZ)" > "$STATE/cancelled-$EXPECT"
        say "planned assignment $EXPECT was never created (confirmed RoleAssignmentNotFound); GUID cancelled"; exit 0
      fi
      [ "$(pyfield "$RECEIPT" id)" = "$want" ] || stop "the open receipt is not the planned assignment $EXPECT; not touching it"
    fi
    [ -f "$RECEIPT" ] || { say "no window-owned grant recorded; nothing removed"; exit 0; }
    phase=$(b7_receipt_phase)            # stops (receipt kept) if the receipt or clock is not valid
    id=$(pyfield "$RECEIPT" id); roleid=$(pyfield "$RECEIPT" role)
    case "$id" in "$CONTAINER_SCOPE"/providers/Microsoft.Authorization/roleAssignments/*) ;; *) stop "receipt ID is not at the container scope; receipt kept";; esac
    st=$(b7_get_assignment_settled "$id" "$LIVE")
    case "$st" in
      absent)
        phase=$(b7_receipt_phase)
        dl=$(pyfield "$RECEIPT" deadline)
        if [ "${phase%% *}" = planned ]; then
          if [ "${phase##* }" != after ]; then
            say "RECONCILE-REQUIRED: the planned grant's create was never confirmed and it reads absent now,"
            say "but it could still appear before its deadline $dl. Receipt kept (new grants stay blocked)."
            say "Run -Mode remove again after $dl (or earlier: it deletes the grant if it has appeared)."
            exit 75
          fi
          close_receipt; say "planned grant confirmed absent after its deadline $dl (any late assignment is inert); receipt closed"
        else
          close_receipt; say "recorded grant is confirmed absent (RoleAssignmentNotFound); receipt closed"
        fi
        st=done ;;
      present) ;;
      *) stop "the recorded grant could not be read definitively ($st); receipt kept" ;;
    esac
    if [ "$st" = present ]; then
      owned=$("$PY" -I - "$LIVE" "$id" "$OWNER" "$roleid" "$CONTAINER_SCOPE" <<'P'
import json, sys
r = json.load(open(sys.argv[1])); i, owner, roleid, scope = sys.argv[2:6]; p = r.get("properties") or {}
print("ours" if (r.get("id", "").lower() == i.lower() and r.get("name") == i.rsplit("/", 1)[-1]
                 and p.get("principalId") == owner and str(p.get("roleDefinitionId", "")).endswith("/" + roleid)
                 and p.get("scope") == scope) else "foreign")
P
)
      [ "$owned" = ours ] || stop "the recorded ID does not match the window grant; not deleting; receipt kept"
      "$AZ" role assignment delete --ids "$id" || stop "delete failed; receipt kept"
      st=$(b7_get_assignment_settled "$id" "$LIVE")
      [ "$st" = absent ] || stop "after delete the grant is $st by exact ID; receipt kept"
      close_receipt; say "removed (confirmed RoleAssignmentNotFound): $id"
    fi ;;
esac
printf '%s\n' "mode=$MODE" "utc=$(date -u +%FT%TZ)" > "$EVID/b7-role-$MODE.txt"
[ -f "$RECEIPT" ] && cp "$RECEIPT" "$EVID/b7-role-receipt.json" || true
exit 0
