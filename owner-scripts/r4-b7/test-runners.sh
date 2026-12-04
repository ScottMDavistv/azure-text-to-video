#!/usr/bin/env bash
# Offline regression suite for b7-role.sh / b7-wsl.sh v5 against a stateful fake az at /usr/bin/az.
# Sandbox only. Each case resets state. Prints PASS/FAIL per case.
set -u
D=/tmp/b7w; H=$D/home; B=/home/claude/b7/r4-b7-backend-e83bade.tar.gz; S=$(sha256sum $B | cut -d' ' -f1)
B3=/home/claude/b7/r4-b7-backend-40b8e94.tar.gz; S3=3f40a28240fbf7aff6bc0f2cd1810e176ead6543100af45ae3f7b783a2233e05   # A12 playback bundle (pinned, 0026 round)
[ "$(sha256sum $B3 | cut -d' ' -f1)" = "$S3" ] || { echo "FAIL playback bundle is not the pinned 40b8e94 bundle"; exit 1; }
B2=/home/claude/b7/r4-b7-backend-a68c1fb.tar.gz; S2=a3d6c98ec26a751adcf127d5781f1915b2c17e5ba4487de9b2b6eb46a75a1f84   # A20.5 settle bundle (pinned)
[ "$(sha256sum $B2 | cut -d' ' -f1)" = "$S2" ] || { echo "FAIL settle bundle is not the pinned a68c1fb bundle"; exit 1; }
A=/subscriptions/41fbffdc-1793-44f9-b70f-220ea8a9bc6c/resourceGroups/rg-textvideo-dev/providers/Microsoft.Storage/storageAccounts/sttextvideo1794671698
C=$A/blobServices/default/containers/oneclip-pilot
pass=0; fail=0
# Sandbox setup is (re)created here, so a restarted machine needs nothing by hand.
mkdir -p $D; chmod 777 $D
cp /tmp/b7tls/ca.crt /usr/local/share/ca-certificates/b7-test-ca.crt 2>/dev/null && update-ca-certificates >/dev/null 2>&1
reset() {
  rm -rf "$H/r4-b7" "$H/r4-b7-reader" "$H/r4-ev" "$D/container.json" "$D/blobs" "$D/uploads" "$D/blob-deleted" "$H/.r4-b7-window.lock" "$D/state.json" "$D/roles.json" "$D/faults" "$D/loggedin" "$D/e" "$D/calls" "$D/deleted-marker" "$D/warn" "$D/arm-calls" "$D/after-delete"; mkdir -p "$H" "$D/e"; chown b7test "$H" "$D/e"; touch "$D/loggedin"
  /usr/bin/python3 - "$A" <<'P'
import json,sys
A=sys.argv[1]
json.dump([{"id":"/subscriptions/41fbffdc-1793-44f9-b70f-220ea8a9bc6c/providers/Microsoft.Authorization/roleAssignments/own1","name":"own1","principalId":"d707e5a8-c225-40f3-a3c2-978ab90114b7","roleDefinitionId":"/subscriptions/41fbffdc-1793-44f9-b70f-220ea8a9bc6c/providers/Microsoft.Authorization/roleDefinitions/8e3af657-a8ff-443c-a75c-2fe8c4bcb635","scope":"/subscriptions/41fbffdc-1793-44f9-b70f-220ea8a9bc6c","condition":None,"roleDefinitionName":"Owner"},{"id":A+"/tableServices/default/tables/VideoJobs/providers/Microsoft.Authorization/roleAssignments/t1","name":"t1","principalId":"d707e5a8-c225-40f3-a3c2-978ab90114b7","roleDefinitionId":"/x/roleDefinitions/0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3","scope":A+"/tableServices/default/tables/VideoJobs","condition":None,"roleDefinitionName":"Storage Table Data Contributor"}],open("/tmp/b7w/state.json","w"))
P
  echo '[{"name":"8e3af657-a8ff-443c-a75c-2fe8c4bcb635","roleName":"Owner","roleType":"BuiltInRole","assignableScopes":["/"],"permissions":[{"actions":["*"],"notActions":[],"dataActions":[],"notDataActions":[]}]}]' > "$D/roles.json"; touch "$D/faults" "$D/calls"; chmod 666 "$D/state.json" "$D/roles.json" "$D/faults" "$D/calls" "$D/loggedin"
}
U="runuser -u b7test --"
role() { $U env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-role.sh "$@" $D/e 2>&1; }
roleh() { $U env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-role.sh "$1" $D/e "$2" 2>&1; }
wsl() { timeout 600 $U env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-wsl.sh "$1" $B $S $D/a10.mp4 $D/e 2>&1; }
faults() { echo "$*" > $D/faults; chmod 666 $D/faults; }
n_assign() { /usr/bin/python3 -c "import json;print(sum(1 for r in json.load(open('$D/state.json')) if r['scope']=='$C'))"; }
check() { if eval "$2"; then pass=$((pass+1)); echo "PASS $1"; else fail=$((fail+1)); echo "FAIL $1"; echo "$out" | tail -5 | sed 's/^/    /'; fi; }
cp /home/claude/a10clip/r3-a10-paid-bedab896.mp4 $D/a10.mp4
# Sandbox fake ARM (HTTPS on 127.0.0.1:443 as management.azure.com, test CA in system trust).
grep -q " management.azure.com$" /etc/hosts || echo "127.0.0.1 management.azure.com" >> /etc/hosts
pkill -f fake-arm-for-tests.py; pkill -f /tmp/b7w/fake-arm.py; sleep 1
(setsid nohup /usr/bin/python3 /home/claude/b7/fake-arm-for-tests.py > $D/arm.log 2>&1 &); sleep 2

# --- mandatory regression 1: exact-ID ownership --------------------------------
reset; role define >/dev/null
/usr/bin/python3 - "$C" <<'P'
import json,sys
C=sys.argv[1]; st=json.load(open("/tmp/b7w/state.json"))
json.dump(st,open("/tmp/b7w/state.json","w"))
P
faults create-fail
# another writer creates a matching assignment while our create fails
/usr/bin/python3 - "$C" <<'P' &
import json,sys,time
P
out=$( (sleep 0; role grant) ); 
/usr/bin/python3 - "$C" <<'P'
import json,sys
C=sys.argv[1]; st=json.load(open("/tmp/b7w/state.json"))
st.append({"id":C+"/providers/Microsoft.Authorization/roleAssignments/other","name":"other","principalId":"d707e5a8-c225-40f3-a3c2-978ab90114b7","roleDefinitionId":"/x/roleDefinitions/11111111-aaaa-4bbb-8ccc-000000000001","scope":C,"condition":None,"conditionVersion":None})
json.dump(st,open("/tmp/b7w/state.json","w"))
P
wait
check "R1 failed create never adopts another writer's assignment" '[[ "$out" == *"Receipt kept as planned"* ]]'
out=$(role remove); check "R1 remove keeps the planned receipt (RECONCILE-REQUIRED) and leaves the other assignment" '[[ "$out" == *"RECONCILE-REQUIRED"* ]] && [ "$(n_assign)" = 1 ]'

reset; role define >/dev/null; faults create-fail-other
out=$(role grant); check "R1 another writer's matching assignment (same role, condition) appearing during a failed create is not adopted" '[[ "$out" == *"Receipt kept as planned"* ]]'
out=$(role remove); check "R1 and is never deleted by remove" '[[ "$out" == *"RECONCILE-REQUIRED"* ]] && [ "$(n_assign)" = 1 ]'

# --- mandatory regression 2: failed-removal read-back --------------------------
reset; role define >/dev/null; role grant >/dev/null
faults delete-noop
out=$(role remove); check "R2 delete that did nothing keeps the receipt open (exit 78)" '[[ "$out" == *"after delete the grant is present"* ]] && [ -f $H/r4-b7/role-receipt.json ]'
faults get-unknown get-unknown get-unknown
out=$(role remove); check "R2 failed read keeps the receipt open" '[[ "$out" == *"could not be read definitively"* ]] && [ -f $H/r4-b7/role-receipt.json ]'
out=$(role remove); check "R2 clean remove closes the receipt only when absent" '[[ "$out" == *"removed (confirmed"* ]] && [ ! -f $H/r4-b7/role-receipt.json ] && [ "$(n_assign)" = 0 ]'
reset; role define >/dev/null; role grant >/dev/null; faults delete-fail
out=$(role remove); check "R2 delete failure keeps the receipt" '[[ "$out" == *"delete failed; receipt kept"* ]] && [ -f $H/r4-b7/role-receipt.json ]'

# --- round 3: the two reproduced receipt-loss cases --------------------------------
reset; role define >/dev/null; faults create-lostack get-absent-once
out=$(role grant); check "R3a lost ack + a read that misses the new grant: receipt KEPT as planned" '[[ "$out" == *"Receipt kept as planned"* ]] && grep -q planned $H/r4-b7/role-receipt.json'
out=$(role remove); check "R3a remove then finds the grant by exact ID, deletes it, confirms absence, closes" '[[ "$out" == *"removed (confirmed RoleAssignmentNotFound)"* ]] && [ ! -f $H/r4-b7/role-receipt.json ] && [ "$(n_assign)" = 0 ]'
reset; role define >/dev/null; role grant >/dev/null; faults post-delete-garbage
out=$(role remove); check "R3b unparseable read after delete keeps the receipt (no false 'removed')" '[[ "$out" == *"after delete the grant is unknown"* ]] && [ -f $H/r4-b7/role-receipt.json ]'
reset; role define >/dev/null; role grant >/dev/null; faults get-unknown get-unknown get-unknown
out=$(role remove); check "R3c transient read errors before delete keep the receipt and delete nothing" '[[ "$out" == *"could not be read definitively"* ]] && [ -f $H/r4-b7/role-receipt.json ] && [ "$(n_assign)" = 1 ]'
out=$(role remove); check "R3c later remove succeeds" '[[ "$out" == *"removed (confirmed"* ]] && [ "$(n_assign)" = 0 ]'
reset; role define >/dev/null; faults create-fail
out=$(role grant); check "R3d failed create keeps a planned receipt (not closed by grant)" '[[ "$out" == *"Receipt kept as planned"* ]]'
out=$(role remove); check "R3d remove of a never-confirmed planned grant is RECONCILE-REQUIRED before its deadline" '[[ "$out" == *"RECONCILE-REQUIRED"* ]] && [ -f $H/r4-b7/role-receipt.json ]'

# --- round 4: the two remaining closure cases -----------------------------------
reset; role define >/dev/null; faults create-lostack get-absent-once get-absent-once
out=$(role grant); out2=$(role remove; echo "rc=$?")
check "R4a planned grant + reads that miss it: remove says RECONCILE-REQUIRED (exit 75), keeps receipt" '[[ "$out2" == *"RECONCILE-REQUIRED"* ]] && [[ "$out2" == *"rc=75"* ]] && grep -q planned $H/r4-b7/role-receipt.json'
out=$(role grant); check "R4a and a new grant stays blocked" '[[ "$out" == *"receipt already exists (planned)"* ]]'
out=$(role remove); check "R4a once reads see it, remove deletes it and closes" '[[ "$out" == *"removed (confirmed RoleAssignmentNotFound)"* ]] && [ "$(n_assign)" = 0 ] && [ ! -f $H/r4-b7/role-receipt.json ]'
reset; role define >/dev/null; faults create-fail
role grant >/dev/null
/usr/bin/python3 - <<'P'
import json; p="/tmp/b7w/home/r4-b7/role-receipt.json"; r=json.load(open(p)); r["deadline"]="2020-01-01T00:00:00Z"; json.dump(r,open(p,"w"))
P
out=$(role remove); check "R4a planned + absent after its deadline closes (late assignment would be inert)" '[[ "$out" == *"confirmed absent after its deadline"* ]] && [ ! -f $H/r4-b7/role-receipt.json ]'
# --- round 5: strict receipt parsing and structured absence (HTTP status + strict body) ---
for f in get-dup-code get-dup-error get-404-extra get-404-other get-400-mention get-404-nan; do
  reset; role define >/dev/null; role grant >/dev/null; rec=$(cat $H/r4-b7/role-receipt.json)
  faults arm-after-delete=$f
  # the assignment is deleted by az, but every exact-ID read returns the ambiguous/foreign response
  out=$(role remove)
  check "R5b after delete, '$f' is not proof of absence: same receipt kept" '[[ "$out" == *"after delete the grant is unknown"* ]] && [ "$(cat $H/r4-b7/role-receipt.json)" = "$rec" ]'
  out=$(role grant); check "R5b ... and a new grant stays blocked ($f)" '[[ "$out" == *"receipt already exists"* ]]'
done
reset; role define >/dev/null; faults create-fail; role grant >/dev/null; rec0=$(cat $H/r4-b7/role-receipt.json)
for bad in "2026-13-45T99:99:99Z" "tomorrow" "" "2026-12-03 10:00:00"; do
  /usr/bin/python3 - "$bad" <<'P'
import json,sys; p="/tmp/b7w/home/r4-b7/role-receipt.json"; r=json.load(open(p)); r["deadline"]=sys.argv[1]; json.dump(r,open(p,"w"))
P
  rec=$(cat $H/r4-b7/role-receipt.json)
  out=$(role remove; echo "rc=$?")
  check "R5a malformed deadline '$bad': receipt kept unchanged, exit 78" '[[ "$out" == *"receipt or clock could not be validated"* ]] && [[ "$out" == *"rc=78"* ]] && [ "$(cat $H/r4-b7/role-receipt.json)" = "$rec" ]'
done
out=$(role grant); check "R5a ... and a new grant stays blocked" '[[ "$out" == *"receipt already exists"* ]]'
/usr/bin/python3 - <<'P'
import json; p="/tmp/b7w/home/r4-b7/role-receipt.json"; r=json.load(open(p)); r["state"]="weird"; r["deadline"]="2020-01-01T00:00:00Z"; json.dump(r,open(p,"w"))
P
out=$(role remove; echo "rc=$?"); check "R5a unknown receipt state: kept, exit 78" '[[ "$out" == *"could not be validated"* ]] && [[ "$out" == *"rc=78"* ]] && [ -f $H/r4-b7/role-receipt.json ]'
reset; role define >/dev/null; role grant >/dev/null; out=$(role remove)
check "R5 control: a clean 404 RoleAssignmentNotFound after delete closes; every ARM read carried the exact token" '[[ "$out" == *"removed (confirmed RoleAssignmentNotFound)"* ]] && grep -q "auth=exact" $D/arm-calls && ! grep -q "auth=WRONG" $D/arm-calls && ! grep -q "eyJ" $D/calls'

# --- round 6: authenticated readback, redirect refusal, strict receipt JSON ---
reset; role define >/dev/null; faults token-empty; out=$(role grant; echo "rc=$?")
check "R6a empty ARM token: grant cannot verify (unknown), receipt kept as planned, no ARM call made" '[[ "$out" != *"granted until"* ]] && [ "$(/usr/bin/python3 -c "import json;print(json.load(open(\"$H/r4-b7/role-receipt.json\"))[\"state\"])")" = planned ] && [ ! -s $D/arm-calls ]'
reset; role define >/dev/null; faults token-other; out=$(role grant; echo "rc=$?")
check "R6a wrong ARM token: server answers 401, grant not verified, receipt kept as planned" '[[ "$out" != *"granted until"* ]] && grep -q "auth=WRONG" $D/arm-calls && [ -f $H/r4-b7/role-receipt.json ]'
reset; role define >/dev/null; role grant >/dev/null; rec=$(cat $H/r4-b7/role-receipt.json); faults arm-after-delete=get-redirect
out=$(role remove)
check "R6b after delete, a redirect to a 404 is not followed and not proof: same receipt kept" '[[ "$out" == *"after delete the grant is unknown"* ]] && [ "$(cat $H/r4-b7/role-receipt.json)" = "$rec" ] && ! grep -q "redirected-elsewhere" $D/arm-calls'
out=$(role grant); check "R6b ... and a new grant stays blocked" '[[ "$out" == *"receipt already exists"* ]]'
reset; role define >/dev/null; faults create-fail; role grant >/dev/null
/usr/bin/python3 - <<'P'
p="/tmp/b7w/home/r4-b7/role-receipt.json"; t=open(p).read().rstrip()
open(p,"w").write(t[:-1] + ', "state": "active"}')
P
rec=$(cat $H/r4-b7/role-receipt.json); out=$(role remove; echo "rc=$?")
check "R6c receipt with duplicate state keys: kept unchanged, exit 78 (never read as active)" '[[ "$out" == *"could not be validated"* ]] && [[ "$out" == *"rc=78"* ]] && [ "$(cat $H/r4-b7/role-receipt.json)" = "$rec" ]'
out=$(role grant; echo "rc=$?"); check "R6c ... and a new grant stays blocked" '[[ "$out" == *"receipt already exists"* ]] || [[ "$out" == *"rc=78"* ]]'
# --- window-1 review Low: closure record in evidence ---
reset; role define >/dev/null; role grant >/dev/null; id=$(/usr/bin/python3 -c "import json;print(json.load(open('$H/r4-b7/role-receipt.json'))['id'])"); out=$(role remove)
check "W1 remove writes a closed receipt (same ID, state closed, final readback) to evidence and state; active receipt gone" '[ ! -f $H/r4-b7/role-receipt.json ] && /usr/bin/python3 -c "import json,sys;r=json.load(open(\"$D/e/b7-role-receipt-closed.json\"));sys.exit(0 if r[\"id\"]==\"$id\" and r[\"state\"]==\"closed\" and r[\"prior_state\"]==\"active\" and \"RoleAssignmentNotFound\" in r[\"final_readback\"] else 1)" && ls $H/r4-b7/role-receipt-closed-*.json >/dev/null'
# --- round 7 Lows: non-UUID receipt suffix stops before any ARM read ---
for g in "zzzzzzzz-zzzz-zzzz-zzzz-zzzzzzzzzzzz" "ABCDEF01-2345-6789-ABCD-EF0123456789" "{abcdef01-2345-6789-abcd-ef0123456789}"; do
  reset; role define >/dev/null; role grant >/dev/null
  /usr/bin/python3 - "$g" <<'P'
import json,sys; p="/tmp/b7w/home/r4-b7/role-receipt.json"; r=json.load(open(p)); r["id"]=r["id"].rsplit("/",1)[0]+"/"+sys.argv[1]; json.dump(r,open(p,"w"))
P
  rec=$(cat $H/r4-b7/role-receipt.json); rm -f $D/arm-calls
  out=$(role remove; echo "rc=$?")
  check "R7 non-canonical receipt GUID '$g': kept, exit 78, no ARM read" '[[ "$out" == *"could not be validated"* ]] && [[ "$out" == *"rc=78"* ]] && [ "$(cat $H/r4-b7/role-receipt.json)" = "$rec" ] && [ ! -s $D/arm-calls ]'
done


# --- B7-01 condition and role ---------------------------------------------------
reset; out=$(role define); check "define creates the custom role" '[[ "$out" == *"custom role defined"* ]]'
out=$(role define); check "define again verifies, no change" '[[ "$out" == *"already defined exactly"* ]]'
reset; faults define-wrong; out=$(role define); check "define stops if the created role reads back with extra actions" '[[ "$out" == *"does not read back exactly"* ]]'
out=$(role define); check "define refuses to touch a differing existing role" '[[ "$out" == *"exists but differs"* ]]'
reset; out=$(role grant); check "grant refuses without the custom role" '[[ "$out" == *"run -Mode define first"* ]]'
reset; role define >/dev/null; faults reverse-condition; out=$(role grant)
check "reversed time comparison is rejected" '[[ "$out" == *"granted but not verified"* ]]'
reset; role define >/dev/null; out=$(roleh grant 3); check "grant creates exact condition (3 h)" '[[ "$out" == *"granted until"* ]] && grep -q "DateTimeLessThan" $D/state.json'
out=$(role grant); check "second grant refused while a receipt exists" '[[ "$out" == *"receipt already exists"* ]]'

# --- B7-03 baseline and lost ack -------------------------------------------------
reset; role define >/dev/null
/usr/bin/python3 - "$C" <<'P'
import json,sys
C=sys.argv[1]; st=json.load(open("/tmp/b7w/state.json"))
st.append({"id":C+"/providers/Microsoft.Authorization/roleAssignments/base","name":"base","principalId":"d707e5a8-c225-40f3-a3c2-978ab90114b7","roleDefinitionId":"/x/roleDefinitions/ba92f5b4-2d11-453d-a403-e96b0029c9fe","scope":C,"condition":None})
json.dump(st,open("/tmp/b7w/state.json","w"))
P
out=$(role grant); check "existing access at the container refuses grant" '[[ "$out" == *"will not open a window over existing access"* ]]'
out=$(role remove); check "remove never touches baseline" '[ "$(n_assign)" = 1 ]'
reset; role define >/dev/null; faults create-lostack; out=$(role grant)
check "lost acknowledgement reconciled by the chosen ID" '[[ "$out" == *"granted until"* ]]'
out=$(role remove); check "then removed cleanly" '[[ "$out" == *"removed (confirmed"* ]] && [ "$(n_assign)" = 0 ]'

# --- B7-04 collect gate ----------------------------------------------------------
reset; role define >/dev/null
out=$(wsl collect); check "collect refused without a grant" '[[ "$out" == *"needs the active window grant"* ]]'
role grant >/dev/null
/usr/bin/python3 - <<'P'
import json; p="/tmp/b7w/state.json"; st=json.load(open(p))
st=[r for r in st if not r["scope"].endswith("VideoJobs")]; json.dump(st,open(p,"w"))
P
out=$(wsl collect); check "collect refused without the table role" '[[ "$out" == *"no unconditional Storage Table Data Contributor"* ]]'
reset; role define >/dev/null; role grant >/dev/null
/usr/bin/python3 - <<'P'
import json; p="/tmp/b7w/state.json"; st=json.load(open(p))
for r in st:
    if r["scope"].endswith("VideoJobs"): r["principalId"]="00000000-0000-0000-0000-000000000099"
json.dump(st,open(p,"w"))
P
out=$(wsl collect); check "table role for another principal does not count" '[[ "$out" == *"no unconditional Storage Table Data Contributor"* ]]'
reset; role define >/dev/null; role grant >/dev/null
out=$(wsl collect); check "collect gate passes with grant + table role (Python step then has no Azure here)" '[[ "$out" == *"window grant on oneclip-pilot (R4 B7 pilot blob writer; exact ID, role, scope, condition, version): ok"* ]] && [[ "$out" != *STOPPED* ]]'
check "fresh venv is hash-locked (20 wheels) and the run dir is removed" '[[ "$out" == *"hash-locked (20 wheels)"* ]] && [ -z "$(ls -d $H/r4-b7/run.* 2>/dev/null)" ]'

# --- B7-02 clean environment ----------------------------------------------------
reset; out=$($U env -i PATH=/usr/bin:/bin LANG=C.UTF-8 PIP_INDEX_URL=http://127.0.0.1:9/ /bin/bash --noprofile --norc /home/claude/b7/b7-wsl.sh preflight $B $S $D/a10.mp4 $D/e 2>&1)
check "an inherited variable (PIP_INDEX_URL) is refused before anything runs" '[[ "$out" == *"unexpected environment variable PIP_INDEX_URL"* ]]'
out=$($U env -i PATH=/usr/bin:/bin LANG=C.UTF-8 B7_CLEAN=1 /bin/bash --noprofile --norc /home/claude/b7/b7-role.sh show $D/e 2>&1)
check "an inherited B7_CLEAN marker is refused, not trusted" '[[ "$out" == *"unexpected environment variable B7_CLEAN"* ]]'
out=$($U env -i PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-role.sh show $D/e 2>&1)
check "a different PATH is refused" '[[ "$out" == *"unexpected PATH"* ]]'

# --- misc ------------------------------------------------------------------------
reset; $U bash -c "mkdir -p $H/r4-b7; exec 9>$H/.r4-b7-window.lock; flock 9; sleep 6" & sleep 1
out=$(role show); wait; check "concurrent B7 run refused" '[[ "$out" == *"another B7 run is in progress"* ]]'
reset; out=$($U env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-wsl.sh preflight $B $(printf 'c%.0s' {1..64}) $D/a10.mp4 $D/e 2>&1)
check "bundle hash mismatch stops" '[[ "$out" == *"bundle hash differs"* ]]'
# --- v12: read-only role kind (A20.5 settlement / A12) ---
reset; out=$(role define-reader)
rd=$(/usr/bin/python3 -c "import json;print([r for r in json.load(open('$D/roles.json')) if r['roleName']=='R4 B7 pilot blob reader'][0]['permissions'][0]['dataActions'])")
check "K1 define-reader creates 'R4 B7 pilot blob reader' with blob READ only" '[[ "$out" == *"custom role defined"* ]] && [ "$rd" = "['"'"'Microsoft.Storage/storageAccounts/blobServices/containers/blobs/read'"'"']" ]'
out=$(role define-reader); check "K1 define-reader again only verifies" '[[ "$out" == *"already defined exactly as reviewed"* ]]'
out=$(roleh grant-reader 1)
cond=$(/usr/bin/python3 -c "import json;print([r for r in json.load(open('$D/state.json')) if r['scope']=='$C'][0]['condition'])")
check "K2 grant-reader: receipt in ~/r4-b7-reader, condition names blob read only, writer state untouched" '[[ "$out" == *"granted until"* ]] && [ -f $H/r4-b7-reader/role-receipt.json ] && [ ! -f $H/r4-b7/role-receipt.json ] && [[ "$cond" == *"blobs/read"* ]] && [[ "$cond" != *"blobs/write"* ]] && [[ "$cond" != *"add/action"* ]]'
rrole=$(/usr/bin/python3 -c "import json;print(json.load(open('$H/r4-b7-reader/role-receipt.json'))['role'])")
wrole=$(/usr/bin/python3 -c "import json;print([r['name'] for r in json.load(open('$D/roles.json')) if r['roleName']=='R4 B7 pilot blob writer'] or ['none'])")
check "K2 the reader grant uses the reader role, never the writer" '[ "$rrole" = "$(/usr/bin/python3 -c "import json;print([r for r in json.load(open(\"$D/roles.json\")) if r[\"roleName\"]==\"R4 B7 pilot blob reader\"][0][\"name\"])")" ] && [[ "$wrole" == *none* ]]'
role define >/dev/null
out=$(role grant; echo "rc=$?"); check "K3 a writer grant (writer role defined) is refused while the reader window is open" '[[ "$out" == *"rc=78"* ]] && [[ "$out" == *"unresolved window receipt exists"* ]] && [ ! -f $H/r4-b7/role-receipt.json ]'
out=$(role remove-reader)
check "K4 remove-reader deletes the exact reader ID and writes its closure record" '[[ "$out" == *"removed (confirmed RoleAssignmentNotFound)"* ]] && [ ! -f $H/r4-b7-reader/role-receipt.json ] && [ -f $D/e/b7-role-receipt-closed.json ] && [ "$(n_assign)" = 0 ]'
out=$(role remove; echo "rc=$?"); check "K4 plain remove does not see reader state" '[[ "$out" == *"no window-owned grant recorded"* ]]'
out=$(role bogus-reader; echo "rc=$?"); check "K5 unknown reader mode refused" '[[ "$out" == *"rc=78"* ]]'

# --- v12: A20.5 settle mode (needs a terminal; keys typed at hidden prompts; never logged) ---
RID=0a1b2c3d
prep_settle() { timeout 600 $U env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-wsl.sh prepare-settle $B2 $S2 $D/a10.mp4 $D/e ${1:-$RID} </dev/null 2>&1; echo "rc=$?"; }
settle_tty() {   # types the keys only once the hidden prompt is reached (as Scott would)
  rm -f $D/settle-done
  ( for _ in $(seq 1 600); do
      [ -f $D/settle-done ] && exit 0
      if grep -q "== settle (A20.5" $D/e/b7-run-log.txt 2>/dev/null && pgrep -f one_clip_settle_cli.py >/dev/null; then
        sleep 4; printf '%s\n' 'kbill-id:BILLSECRETxyz'; sleep 1; printf '%s\n' 'kreq-id:REQSECRETxyz'; sleep 2; exit 0; fi
      sleep 1; done ) | timeout 900 script -qec "runuser -u b7test -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-wsl.sh settle $B2 $S2 $D/a10.mp4 $D/e ${1:-00000000-0000-4000-8000-000000000000} ${2:-$RID}; echo rc=\$?; touch $D/settle-done" /dev/null 2>&1
}
reset; out=$(timeout 300 $U env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-wsl.sh settle $B2 $S2 $D/a10.mp4 $D/e 00000000-0000-4000-8000-000000000000 $RID </dev/null 2>&1; echo "rc=$?")
check "S1 settle without a terminal stops before anything" '[[ "$out" == *"needs an interactive console"* ]] && [[ "$out" == *"rc=78"* ]]'
reset; prep_settle >/dev/null; out=$(settle_tty)
check "S2 settle with no reader window stops before the Python step" '[[ "$out" == *"settle needs the active window grant"* ]] && [[ "$out" != *"== settle (A20.5"* ]]'
reset; prep_settle >/dev/null; role define >/dev/null; role grant >/dev/null; role define-reader >/dev/null; out=$(settle_tty)
check "S3 a WRITER window does not satisfy settle" '[[ "$out" == *"settle needs the active window grant"* ]]'
reset; pout=$(prep_settle); role define-reader >/dev/null; roleh grant-reader 1 >/dev/null; pg=$(cat $D/e/b7-role-planned.txt); out=$(settle_tty $pg)
res=$(cat $D/e/b7-settle-result.json 2>/dev/null)
check "S4 with the reader window: settle runs the pinned CLI and holds offline (storage unreachable)" '[[ "$out" == *"== settle (A20.5"* ]] && [[ "$res" == *"\"status\": \"held\""* ]] && [[ "$out" == *"rc=78"* ]]'
check "S4 the typed keys appear nowhere: screen, run log, result" '[[ "$out" != *BILLSECRET* ]] && [[ "$out" != *REQSECRET* ]] && ! grep -rq "BILLSECRET\|REQSECRET" $D/e'
check "S4 prepare ran before the grant: install and sign-in in prepare, none after the grant" '[[ "$pout" == *"venv: fresh, hash-locked"* ]] && [[ "$pout" == *"prepared: run $RID"* ]] && [[ "$out" == *"prepared directory verified (run $RID)"* ]] && [[ "$out" != *"venv: fresh"* ]] && [[ "$out" != *"== sign-in"* ]] && [ ! -d $H/r4-b7-reader/prep-settle ]'
check "S4 the run log exists and holds no device-code line" '[ -s $D/e/b7-run-log.txt ] && ! grep -qi "devicelogin\|enter the code" $D/e/b7-run-log.txt'
role remove-reader >/dev/null

# --- v13 (A20.5 review 1 Mediums): serialized windows, cleanup bound to the planned assignment ---
reset; role define >/dev/null; role define-reader >/dev/null; role grant >/dev/null
out=$(roleh grant-reader 1; echo "rc=$?")
check "L1 a reader grant is refused while a WRITER receipt exists" '[[ "$out" == *"unresolved window receipt exists"* ]] && [[ "$out" == *"rc=78"* ]] && [ ! -f $H/r4-b7-reader/role-receipt.json ]'
reset; role define-reader >/dev/null; out=$(roleh grant-reader 1)
g=$(cat $D/e/b7-role-planned.txt); rid=$(/usr/bin/python3 -c "import json;print(json.load(open('$H/r4-b7-reader/role-receipt.json'))['id'])")
check "L2 grant writes the planned GUID before create, equal to the receipt ID" '[ -n "$g" ] && [ "${rid##*/}" = "$g" ]'
rec=$(cat $H/r4-b7-reader/role-receipt.json)
out=$(runuser -u b7test -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-role.sh remove-reader $D/e 00000000-0000-4000-8000-000000000000 2>&1; echo "rc=$?")
check "L3 remove bound to ANOTHER planned GUID never touches the open receipt" '[[ "$out" == *"not the planned assignment"* ]] && [[ "$out" == *"rc=78"* ]] && [ "$(cat $H/r4-b7-reader/role-receipt.json)" = "$rec" ] && [ "$(n_assign)" = 1 ]'
out=$(runuser -u b7test -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-role.sh remove-reader $D/e $g 2>&1; echo "rc=$?")
check "L4 remove bound to the planned GUID removes it and writes the matching closure record" '[[ "$out" == *"removed (confirmed RoleAssignmentNotFound)"* ]] && [[ "$out" == *"rc=0"* ]] && grep -q "$g" $D/e/b7-role-receipt-closed.json && [ "$(n_assign)" = 0 ]'
rm -f $D/e/b7-role-receipt-closed.json
out=$(runuser -u b7test -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-role.sh remove-reader $D/e $g 2>&1; echo "rc=$?")
check "L5 the same planned GUID again: already closed, closure record re-supplied, exit 0" '[[ "$out" == *"already closed"* ]] && [[ "$out" == *"rc=0"* ]] && grep -q "$g" $D/e/b7-role-receipt-closed.json'
out=$(runuser -u b7test -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-role.sh remove-reader $D/e 11111111-2222-4333-8444-555555555555 2>&1; echo "rc=$?")
check "L6 a planned GUID never recorded is proven absent by exact ID and closed as never_created" '[[ "$out" == *"was never created (confirmed RoleAssignmentNotFound)"* ]] && [[ "$out" == *"rc=0"* ]] && grep -q "never_created" $D/e/b7-role-receipt-closed.json && grep -q "11111111-2222-4333-8444-555555555555" $D/e/b7-role-receipt-closed.json'
out=$(runuser -u b7test -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-role.sh remove-reader $D/e NOT-A-GUID 2>&1; echo "rc=$?")
check "L7 a malformed planned GUID is refused" '[[ "$out" == *"lowercase GUID"* ]] && [[ "$out" == *"rc=78"* ]]'
reset; role define >/dev/null
( runuser -u b7test -- /usr/bin/flock $H/.r4-b7-window.lock sleep 20 & ); sleep 2
out=$(role define-reader; echo "rc=$?")
check "L8 one lock for both kinds: a reader step waits out (refuses) while any B7 step holds it" '[[ "$out" == *"another B7 run is in progress"* ]] && [[ "$out" == *"rc=78"* ]]'
sleep 19
check "L9 settle carries the window deadline into the CLI (--not-after)" 'grep -q -- "--not-after \"\$WINDOW_DEADLINE\"" /home/claude/b7/b7-wsl.sh'

# --- v14 (A20.5 review 2 Mediums): caller-chosen GUID recorded before grant; settle bound to it ---
reset; prep_settle >/dev/null; role define-reader >/dev/null
G=abcdef01-2345-4678-89ab-cdef01234567
out=$(runuser -u b7test -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-role.sh grant-reader $D/e 1 $G 2>&1; echo "rc=$?")
rid=$(/usr/bin/python3 -c "import json;print(json.load(open('$H/r4-b7-reader/role-receipt.json'))['id'])" 2>/dev/null)
check "G1 grant uses the caller's planned GUID (receipt, planned file and Azure ID all equal it)" '[[ "$out" == *"rc=0"* ]] && [ "${rid##*/}" = "$G" ] && [ "$(cat $D/e/b7-role-planned.txt)" = "$G" ] && [ "$(n_assign)" = 1 ]'
out=$(settle_tty 00000000-0000-4000-8000-000000000000)
check "G2 settle refuses a reader grant that is not the one this window planned" '[[ "$out" == *"not the one this window planned"* ]] && [[ "$out" != *"== settle (A20.5"* ]]'
runuser -u b7test -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-role.sh remove-reader $D/e $G >/dev/null 2>&1
out=$(runuser -u b7test -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-role.sh grant-reader $D/e 1 NOT-A-GUID 2>&1; echo "rc=$?")
check "G3 a malformed planned GUID is refused before anything" '[[ "$out" == *"planned assignment must be a lowercase GUID"* ]] && [[ "$out" == *"rc=78"* ]] && [ ! -f $H/r4-b7-reader/role-receipt.json ]'
out=$(runuser -u b7test -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-role.sh remove-reader $D/e $G extra 2>&1; echo "rc=$?")
check "G4 remove takes at most one expected GUID" '[[ "$out" == *"at most one expected assignment GUID"* ]] && [[ "$out" == *"rc=78"* ]]'
out=$(timeout 300 $U env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-wsl.sh preflight $B $S $D/a10.mp4 $D/e $G </dev/null 2>&1; echo "rc=$?")
check "G5 a planned GUID is refused for preflight/collect" '[[ "$out" == *"only for settle"* ]] && [[ "$out" == *"rc=78"* ]]'

# --- v15 (A20.5 review 3 Medium): recovery winning the race against a delayed grant ---
reset; role define-reader >/dev/null
R=fedcba98-7654-4321-8fed-cba987654321
out=$(runuser -u b7test -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-role.sh remove-reader $D/e $R 2>&1; echo "rc=$?")
check "R1 recovery first: the never-created GUID is closed and cancelled" '[[ "$out" == *"GUID cancelled"* ]] && [[ "$out" == *"rc=0"* ]] && [ -e $H/r4-b7-reader/cancelled-$R ]'
out=$(runuser -u b7test -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-role.sh grant-reader $D/e 1 $R 2>&1; echo "rc=$?")
check "R2 the delayed grant of that GUID is then refused and creates nothing" '[[ "$out" == *"cancelled by recovery"* ]] && [[ "$out" == *"rc=78"* ]] && [ "$(n_assign)" = 0 ] && [ ! -f $H/r4-b7-reader/role-receipt.json ]'
reset; role define-reader >/dev/null; roleh grant-reader 1 >/dev/null; g=$(cat $D/e/b7-role-planned.txt); role remove-reader >/dev/null
out=$(runuser -u b7test -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-role.sh grant-reader $D/e 1 $g 2>&1; echo "rc=$?")
check "R3 a GUID that already has a closure record is never granted again" '[[ "$out" == *"already closed"* ]] && [[ "$out" == *"rc=78"* ]] && [ "$(n_assign)" = 0 ]'

# --- A12 (v1): b7-playback.sh, read-only playback check on the reader window this run planned ---
pbp() { timeout 600 runuser -u b7test -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-playback.sh prepare $B3 $S3 $D/e ${1:-$RID} </dev/null 2>&1; echo "rc=$?"; }
pbr() { timeout 600 runuser -u b7test -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-playback.sh run $B3 $S3 $D/e "$1" ${2:-$RID} </dev/null 2>&1; echo "rc=$?"; }
pb() { timeout 600 runuser -u b7test -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/b7-playback.sh "$@" </dev/null 2>&1; echo "rc=$?"; }
reset; out=$(pb run $B3 $S3 $D/e)
check "P1 playback usage: mode and arguments required" '[[ "$out" == *"usage: run bundle sha evidence-dir planned-guid run-id"* ]] && [[ "$out" == *"rc=78"* ]]'
reset; out=$(pbr not-a-guid)
check "P2 playback refuses a malformed planned GUID" '[[ "$out" == *"needs this window"* ]] && [[ "$out" == *"rc=78"* ]]'
reset; out=$(pb prepare $B3 $(printf 'c%.0s' {1..64}) $D/e $RID)
check "P3 playback prepare refuses a bundle whose hash differs and leaves no prepared directory" '[[ "$out" == *"bundle hash differs inside Linux"* ]] && [[ "$out" == *"rc=78"* ]] && [ ! -e $H/r4-b7-reader/prep-playback ]'
reset; pbp >/dev/null; out=$(pbr 00000000-0000-4000-8000-000000000000)
check "P4 playback with no reader window stops before the Python step" '[[ "$out" == *"playback needs the active window grant"* ]] && [[ "$out" != *"== playback check"* ]]'
reset; pbp >/dev/null; role define-reader >/dev/null; roleh grant-reader 1 >/dev/null; out=$(pbr 11111111-1111-4111-8111-111111111111)
check "P5 playback refuses a reader grant this window did not plan" '[[ "$out" == *"not the one this window planned"* ]] && [[ "$out" != *"== playback check"* ]]'
role remove-reader >/dev/null
reset; pout=$(pbp); role define-reader >/dev/null; roleh grant-reader 1 >/dev/null; pg=$(cat $D/e/b7-role-planned.txt); out=$(pbr $pg)
res=$(cat $D/e/b7-playback-result.json 2>/dev/null)
check "P6 with the planned reader window: the pinned CLI runs and is not a PASS offline (storage unreachable)" '[[ "$out" == *"== playback check (A12"* ]] && [[ "$res" == *"\"result\": \"UNVERIFIED\""* ]] && [[ "$out" == *"rc=78"* ]]'
check "P6 no write by the playback step: the reader receipt is unchanged and no writer state exists" '[ -f $H/r4-b7-reader/role-receipt.json ] && [ ! -f $H/r4-b7/role-receipt.json ]'
role remove-reader >/dev/null

# --- v18 (A20.5 review 7): container-read and table-read prerequisites, A12 deadline -------------------
reset; faults no-owner-read; out=$(pbp)
check "P7 playback prepare refuses when no existing role gives containers/read (no grant is widened, none made)" '[[ "$out" == *"containers/read on oneclip-pilot"* ]] && [[ "$out" == *"rc=78"* ]] && ! grep -q "role assignment create" $D/calls && [ ! -e $H/r4-b7-reader/prep-playback ]'
reset; out=$(pbp)
check "P8 playback reports the owner's existing containers/read role and passes the window deadline to Python" '[[ "$out" == *"container metadata read on oneclip-pilot"*"yes Owner"* ]] && grep -q -- "--not-after \"\$WINDOW_DEADLINE\"" /home/claude/b7/b7-playback.sh'
role remove-reader >/dev/null
check "L10 settle also requires the existing containers/read role" 'grep -q "b7_container_read_ok" /home/claude/b7/b7-wsl.sh && grep -q "containers/read on oneclip-pilot" /home/claude/b7/b7-wsl.sh'

# --- v19 (A20.5 review 8, Medium): prepare before the grant; nothing slow after it ---------------------
reset; out=$(settle_tty 00000000-0000-4000-8000-000000000000)
check "Q1 settle without a prepared directory stops before any Azure call or Python step" '[[ "$out" == *"not prepared before the grant"* ]] && [[ "$out" != *"== settle (A20.5"* ]] && [ ! -s $D/calls ]'
reset; prep_settle 99999999 >/dev/null; out=$(settle_tty 00000000-0000-4000-8000-000000000000)
check "Q2 a prepared directory from another run is refused (and consumed)" '[[ "$out" == *"belongs to another run"* ]] && [ ! -e $H/r4-b7-reader/prep-settle ]'
reset; prep_settle >/dev/null; echo "# tampered" >> $H/r4-b7-reader/prep-settle/src/backend/one_clip_settle_cli.py; out=$(settle_tty 00000000-0000-4000-8000-000000000000)
check "Q3 a prepared directory changed after sealing is refused" '[[ "$out" == *"changed after it was sealed"* ]] && [[ "$out" != *"== settle (A20.5"* ]]'
reset; prep_settle >/dev/null; sed -i "s/^at=.*/at=$(( $(date -u +%s) - 4000 ))/" $H/r4-b7-reader/prep-settle/READY; out=$(settle_tty 00000000-0000-4000-8000-000000000000)
check "Q4 a prepared directory older than an hour is refused" '[[ "$out" == *"older than an hour"* ]]'
reset; role define-reader >/dev/null; roleh grant-reader 1 >/dev/null; out=$(prep_settle)
check "Q5 prepare refuses while a reader grant is already recorded (it must run before the grant)" '[[ "$out" == *"prepare runs before the grant"* ]] && [[ "$out" == *"rc=78"* ]] && [ ! -e $H/r4-b7-reader/prep-settle ]'
role remove-reader >/dev/null
reset; out=$(prep_settle zz)
check "Q6 a malformed run id is refused" '[[ "$out" == *"run id must be 8 lowercase hex"* ]] && [[ "$out" == *"rc=78"* ]]'
reset; mkdir -p $H/r4-b7-reader; chown b7test $H/r4-b7-reader; faults az-hang
t0=$(date +%s)
out=$($U env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc -c '. /home/claude/b7/b7-common.sh; RUN=$(mktemp -d); B7_POST_GRANT_SECONDS=3; b7_bound_az_after_grant; "$AZ" account show; echo "rc=$?"; "$AZ" account show; echo "rc2=$?"; rm -rf "$RUN"' 2>&1)
t1=$(date +%s)
check "Q7 after the grant a hanging Azure CLI call is cut off by the post-grant budget (and later calls refused)" '[[ "$out" == *"rc=124"* ]] && [[ "$out" == *"rc2=124"* ]] && [ $((t1 - t0)) -le 12 ]'
faults
order_ok() { local f=$1 u b g; u=$(grep -n "b7_use_prepared" $f | head -1 | cut -d: -f1); b=$(grep -n "b7_bound_az_after_grant" $f | head -1 | cut -d: -f1); g=$(grep -nF 'grant=$(b7_check_receipt)' $f | head -1 | cut -d: -f1); [ -n "$u" ] && [ -n "$b" ] && [ -n "$g" ] && [ "$b" -gt "$u" ] && [ "$g" -gt "$b" ]; }
check "Q8 settle and playback bound every post-grant Azure CLI call before the grant lookup" 'order_ok /home/claude/b7/b7-wsl.sh && order_ok /home/claude/b7/b7-playback.sh'
reset; mkdir -p $H/r4-b7-reader; chown b7test $H/r4-b7-reader; faults arm-hang
t0=$(date +%s)
out=$($U env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc -c '. /home/claude/b7/b7-common.sh; RUN=$(mktemp -d); B7_POST_GRANT_SECONDS=3; b7_bound_az_after_grant; f=$(mktemp); echo "state=$(b7_get_assignment "$CONTAINER_SCOPE/providers/Microsoft.Authorization/roleAssignments/00000000-0000-4000-8000-000000000000" "$f")"; rm -rf "$RUN" "$f"' 2>&1)
t1=$(date +%s); faults; sleep 14
check "Q10 after the grant a stalled direct ARM read is cut off by the same budget and reads as unknown" '[[ "$out" == *"state=unknown"* ]] && [ $((t1 - t0)) -le 12 ]'
reset; faults deny-container-read; out=$(pbp)
check "Q11 (L-22) prepare refuses when the role says yes but the effective containers/read is refused (deny assignment)" '[[ "$out" == *"effective containers/read was refused"* ]] && [[ "$out" == *"rc=78"* ]] && [ ! -e $H/r4-b7-reader/prep-playback ] && ! grep -q "role assignment create" $D/calls'
faults
reset; /usr/bin/python3 - "$A" <<'P'
import json,sys
st=json.load(open("/tmp/b7w/state.json"))
for r in st:
    if r["name"]=="own1": r["scope"]=r["scope"].upper().replace("SUBSCRIPTIONS","subscriptions")
json.dump(st,open("/tmp/b7w/state.json","w"))
P
out=$(pbp)
check "Q12 (L-22) scope IDs compare case-insensitively (an Owner assignment with upper-case scope still qualifies)" '[[ "$out" == *"yes Owner (effective read confirmed)"* ]] && [[ "$out" == *"rc=0"* ]]'
reset; pbp >/dev/null; out=$(pbr 00000000-0000-4000-8000-000000000000 abcdef01)
check "Q9 playback run with another run id is refused" '[[ "$out" == *"belongs to another run"* ]] && [[ "$out" != *"== playback check"* ]]'
# --- 0026 round: M-03 / D88 Q2 (grant and cleanup budgets) and L-34 (seal owner/mode, discard) ---------
M=/tmp/b7m; rm -rf $M; mkdir -p $M; cp /home/claude/b7/b7-*.sh $M/; chmod 755 $M $M/*.sh
sed -i 's/^B7_GRANT_SECONDS=150$/B7_GRANT_SECONDS=6/; s/^B7_CLEANUP_SECONDS=300$/B7_CLEANUP_SECONDS=20/; s/^B7_LOGIN_SECONDS=900 /B7_LOGIN_SECONDS=5 /; s/^B7_LOGIN_CHECK_SECONDS=60 /B7_LOGIN_CHECK_SECONDS=3 /' $M/b7-common.sh
mrole() { timeout 120 $U env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc $M/b7-role.sh "$@" 2>&1; echo "rc=$?"; }
GM=bbbbbbbb-1111-4222-8333-444444444444
reset; role define-reader >/dev/null; faults create-hang; t0=$(date +%s); out=$(mrole grant-reader $D/e 1 $GM); t1=$(date +%s); faults
st=$(/usr/bin/python3 -c "import json;print(json.load(open('$H/r4-b7-reader/role-receipt.json'))['state'])" 2>/dev/null)
check "M1 (M-03) a stalled grant create ends within the grant budget, leaves the receipt planned and releases the lock" '[[ "$out" == *"rc=78"* ]] && [ $((t1 - t0)) -le 40 ] && [ "$st" = planned ] && ( exec 9>$H/.r4-b7-window.lock; flock -n 9 )'
t0=$(date +%s); out=$(mrole remove-reader $D/e $GM); t1=$(date +%s)
check "M2 (D88 Q2) after a grant used up its budget, cleanup runs on its own fresh budget and settles the planned GUID" '[[ "$out" != *"cleanup time budget used up"* ]] && { [[ "$out" == *"rc=0"* ]] || [[ "$out" == *"rc=75"* ]]; } && [[ "$out" != *"grant time budget"* ]]'
reset; role define-reader >/dev/null; roleh grant-reader 1 >/dev/null; faults az-hang; t0=$(date +%s); out=$(mrole remove-reader $D/e); t1=$(date +%s); faults
check "M3 (Q2) a stalled cleanup ends within the cleanup budget with the receipt kept (never closed on a guess)" '[[ "$out" != *"rc=0"* ]] && [[ "$out" != *"rc=124"* ]] && [ $((t1 - t0)) -le 60 ] && [ -f $H/r4-b7-reader/role-receipt.json ]'
role remove-reader >/dev/null
reset; role define-reader >/dev/null; roleh grant-reader 1 >/dev/null; rm -f $D/loggedin; out=$(mrole remove-reader $D/e)
check "M5 (pre-review M2) a sign-in needed at cleanup happens before the cleanup budget starts; cleanup then completes" '[[ "$out" == *"rc=0"* ]] && [[ "$out" != *"cleanup time budget used up"* ]] && [ ! -f $H/r4-b7-reader/role-receipt.json ]'
check "M4 grant and remove are bounded from their first Azure call after the interactive sign-in (bound before b7_sign_in, after b7_login_if_needed)" 'b=$(grep -n "remove) b7_bound_az" /home/claude/b7/b7-role.sh | cut -d: -f1); g=$(grep -n "grant)  b7_bound_az" /home/claude/b7/b7-role.sh | cut -d: -f1); si=$(grep -n "^b7_sign_in" /home/claude/b7/b7-role.sh | cut -d: -f1); [ -n "$b" ] && [ -n "$g" ] && [ "$si" -gt "$b" ] && [ "$si" -gt "$g" ] && l=$(grep -n "^b7_login_if_needed" /home/claude/b7/b7-role.sh | cut -d: -f1) && [ -n "$l" ] && [ "$l" -lt "$g" ]'
reset; pbp >/dev/null; chmod 0705 $H/r4-b7-reader/prep-playback/src; out=$(pbr 00000000-0000-4000-8000-000000000000)
check "L34a a mode change inside the sealed preparation is detected" '[[ "$out" == *"changed after it was sealed"* ]] && [[ "$out" != *"== playback check"* ]]'
reset; pbp >/dev/null; chmod 0750 $H/r4-b7-reader/prep-playback; out=$(pbr 00000000-0000-4000-8000-000000000000)
check "L34b a permission change on the prepared directory itself is refused" '[[ "$out" == *"owner or permissions changed"* ]]'
reset; pbp >/dev/null; out=$(pb discard abcdef01)
check "L34c discard leaves the preparation of another run in place" '[[ "$out" == *"belongs to another run; left in place"* ]] && [ -d $H/r4-b7-reader/prep-playback ]'
out=$(pb discard $RID)
check "L34d discard removes the preparation of this run" '[[ "$out" == *"discarded"* ]] && [[ "$out" == *"rc=0"* ]] && [ ! -e $H/r4-b7-reader/prep-playback ]'
check "L34e the bounded az path is quoted in the wrapper" 'grep -qF "\"%s\" \"\$@\"" /home/claude/b7/b7-common.sh'

# --- D61 (v1): ev-role.sh / ev-upload.sh, the r3-evidence upload window -------------------------------
EVC=$A/blobServices/default/containers/r3-evidence
rm -rf $D/r3ev && cp -r /home/claude/r3ev $D/r3ev && chown -R b7test $D/r3ev
evrole() { timeout 300 runuser -u b7test -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/ev-role.sh "$@" 2>&1; echo "rc=$?"; }
ev() { timeout 600 runuser -u b7test -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc /home/claude/b7/ev-upload.sh "$@" </dev/null 2>&1; echo "rc=$?"; }
n_blobs() { ls $D/blobs 2>/dev/null | wc -l; }
n_up() { [ -f $D/uploads ] && wc -l < $D/uploads || echo 0; }
evgrant() { role define >/dev/null; evrole grant $D/e 1 "$1" >/dev/null; }
G1=aaaaaaaa-1111-4222-8333-444444444444
reset; out=$(ev container $D/e)
check "E1 container absent: created with public access off, verified by exact ID" '[[ "$out" == *"container created"* ]] && [[ "$out" == *"container: private, exact ID"* ]] && [[ "$out" == *"rc=0"* ]] && grep -q "container-rm create.*--public-access off" $D/calls'
out=$(ev container $D/e)
check "E2 container present: not changed (no create), still verified" '[[ "$out" == *"not changed"* ]] && [[ "$out" == *"rc=0"* ]] && [ "$(grep -c "container-rm create" $D/calls)" = 1 ]'
reset; faults container-public; out=$(ev container $D/e)
check "E3 a public container is refused" '[[ "$out" == *"not the private r3-evidence container"* ]] && [[ "$out" == *"rc=78"* ]]'
reset; ev container $D/e >/dev/null; role define >/dev/null; out=$(evrole grant $D/e 1 $G1)
rid=$(/usr/bin/python3 -c "import json;print(json.load(open('$H/r4-ev/role-receipt.json'))['id'])" 2>/dev/null)
check "E4 evidence grant: writer role on r3-evidence only, receipt in ~/r4-ev, planned GUID, B7 state untouched" '[[ "$out" == *"rc=0"* ]] && [ "$rid" = "$EVC/providers/Microsoft.Authorization/roleAssignments/$G1" ] && [ ! -f $H/r4-b7/role-receipt.json ] && [ ! -f $H/r4-b7-reader/role-receipt.json ]'
reset; role define-reader >/dev/null; roleh grant-reader 1 >/dev/null; ev container $D/e >/dev/null; role define >/dev/null; out=$(evrole grant $D/e 1 $G1)
check "E5 an evidence grant is refused while a B7 reader receipt is open" '[[ "$out" == *"unresolved window receipt exists"* ]] && [[ "$out" == *"rc=78"* ]] && [ ! -f $H/r4-ev/role-receipt.json ]'
role remove-reader >/dev/null
reset; ev container $D/e >/dev/null; out=$(ev upload $D/r3ev $D/e $G1)
check "E6 upload without the evidence grant stops before any blob call" '[[ "$out" == *"needs the active evidence window grant"* ]] && [ "$(n_blobs)" = 0 ] && ! grep -q "storage blob" $D/calls'
reset; ev container $D/e >/dev/null; evgrant $G1; out=$(ev upload $D/r3ev $D/e 11111111-1111-4111-8111-111111111111)
check "E7 upload refuses a grant this window did not plan" '[[ "$out" == *"not the one this window planned"* ]] && [ "$(n_blobs)" = 0 ]'
out=$(ev upload $D/r3ev $D/e $G1); res=$(cat $D/e/ev-upload-result.json 2>/dev/null)
check "E8 upload: 69 blobs uploaded with --overwrite false, all read back and matched, PASS" '[[ "$out" == *"rc=0"* ]] && [ "$(n_blobs)" = 69 ] && [ "$(n_up)" = 69 ] && [[ "$res" == *"\"result\": \"PASS\""* ]] && [ "$(grep -c "storage blob upload.*--overwrite false" $D/calls)" = 69 ] && [ ! -f $D/blob-deleted ]'
check "E8 blob names are the manifest paths with /, plus SHA256SUMS.txt" '[ -f "$D/blobs/claim%2Fa10-paid-attempt.json" ] && [ -f $D/blobs/SHA256SUMS.txt ] && [ -f $D/blobs/r3-a10-paid-bedab896.mp4 ]'
out=$(ev upload $D/r3ev $D/e $G1); res=$(cat $D/e/ev-upload-result.json)
check "E9 a rerun uploads nothing: 69 present and matching, PASS" '[[ "$out" == *"rc=0"* ]] && [ "$(n_up)" = 69 ] && [[ "$res" == *"\"presentMatching\": 69"* ]]'
printf 'x' >> "$D/blobs/table-job.json"; before=$(sha256sum "$D/blobs/table-job.json"); out=$(ev upload $D/r3ev $D/e $G1)
check "E10 an existing blob that differs stops the window and is never overwritten" '[[ "$out" == *"differs from the manifest; nothing overwritten"* ]] && [[ "$out" == *"rc=78"* ]] && [ "$(sha256sum "$D/blobs/table-job.json")" = "$before" ]'
reset; ev container $D/e >/dev/null; evgrant $G1; printf 'x' >> $D/r3ev/table-job.json; out=$(ev upload $D/r3ev $D/e $G1)
check "E11 a changed local file stops before any upload" '[[ "$out" == *"does not match the manifest"* ]] && [ "$(n_blobs)" = 0 ]'
rm -rf $D/r3ev && cp -r /home/claude/r3ev $D/r3ev && chown -R b7test $D/r3ev
reset; ev container $D/e >/dev/null; evgrant $G1; echo extra > $D/r3ev/extra.txt; chown b7test $D/r3ev/extra.txt; out=$(ev upload $D/r3ev $D/e $G1)
check "E12 an extra local file stops before any upload" '[[ "$out" == *"extra: ['"'"'extra.txt'"'"']"* ]] && [ "$(n_blobs)" = 0 ]'
rm -f $D/r3ev/extra.txt
reset; ev container $D/e >/dev/null; evgrant $G1; faults upload-corrupt; out=$(ev upload $D/r3ev $D/e $G1); res=$(cat $D/e/ev-upload-result.json 2>/dev/null)
check "E13 a blob that reads back differently is a FAIL (exit 78), never a PASS" '[[ "$out" == *"rc=78"* ]] && [[ "$res" == *"\"result\": \"FAIL\""* ]] && [[ "$res" == *"DIFFERS"* ]]'
reset; ev container $D/e >/dev/null; evgrant $G1; out=$(evrole remove $D/e $G1)
check "E14 remove deletes the exact evidence grant and writes its closure record; B7 state untouched" '[[ "$out" == *"rc=0"* ]] && [ ! -f $H/r4-ev/role-receipt.json ] && [ -f $D/e/b7-role-receipt-closed.json ] && [ ! -f $H/r4-b7-reader/role-receipt.json ]'
out=$(evrole define $D/e)
check "E15 ev-role has no define mode (the writer role must already exist)" '[[ "$out" == *"mode must be show, grant or remove"* ]] && [[ "$out" == *"rc=78"* ]]'

echo "TOTAL pass=$pass fail=$fail"
[ "$fail" = 0 ]   # Low (review 1): any failed assertion makes the suite exit nonzero
