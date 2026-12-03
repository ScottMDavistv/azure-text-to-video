#!/usr/bin/env bash
# Offline regression suite for b7-role.sh / b7-wsl.sh v5 against a stateful fake az at /usr/bin/az.
# Sandbox only. Each case resets state. Prints PASS/FAIL per case.
set -u
D=/tmp/b7w; H=$D/home; B=/home/claude/b7/r4-b7-backend-081e434.tar.gz; S=$(sha256sum $B | cut -d' ' -f1)
A=/subscriptions/41fbffdc-1793-44f9-b70f-220ea8a9bc6c/resourceGroups/rg-textvideo-dev/providers/Microsoft.Storage/storageAccounts/sttextvideo1794671698
C=$A/blobServices/default/containers/oneclip-pilot
pass=0; fail=0
reset() {
  rm -rf "$H" "$D/state.json" "$D/roles.json" "$D/faults" "$D/loggedin" "$D/e"; mkdir -p "$H"; touch "$D/loggedin"
  /usr/bin/python3 - "$A" <<'P'
import json,sys
A=sys.argv[1]
json.dump([{"id":A+"/tableServices/default/tables/VideoJobs/providers/Microsoft.Authorization/roleAssignments/t1","name":"t1","principalId":"d707e5a8-c225-40f3-a3c2-978ab90114b7","roleDefinitionId":"/x/roleDefinitions/0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3","scope":A+"/tableServices/default/tables/VideoJobs","condition":None,"roleDefinitionName":"Storage Table Data Contributor"}],open("/tmp/b7w/state.json","w"))
P
}
role() { HOME=$H bash /home/claude/b7/b7-role.sh "$@" $D/e 2>&1; }
roleh() { HOME=$H bash /home/claude/b7/b7-role.sh "$1" $D/e "$2" 2>&1; }
wsl() { HOME=$H timeout 600 bash /home/claude/b7/b7-wsl.sh "$1" $B $S $D/a10.mp4 $D/e 2>&1; }
faults() { echo "$*" > $D/faults; }
n_assign() { /usr/bin/python3 -c "import json;print(sum(1 for r in json.load(open('$D/state.json')) if r['scope']=='$C'))"; }
check() { if eval "$2"; then pass=$((pass+1)); echo "PASS $1"; else fail=$((fail+1)); echo "FAIL $1"; echo "$out" | tail -5 | sed 's/^/    /'; fi; }
cp /home/claude/a10clip/r3-a10-paid-bedab896.mp4 $D/a10.mp4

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
check "R1 failed create never adopts another writer's assignment" '[[ "$out" == *"chosen assignment does not exist"* ]] && [ ! -f $H/r4-b7/role-receipt.json ]'
out=$(role remove); check "R1 remove without receipt leaves the other assignment" '[[ "$out" == *"nothing removed"* ]] && [ "$(n_assign)" = 1 ]'

reset; role define >/dev/null; faults create-fail-other
out=$(role grant); check "R1 another writer's matching assignment (same role, condition) appearing during a failed create is not adopted" '[[ "$out" == *"chosen assignment does not exist"* ]] && [ ! -f $H/r4-b7/role-receipt.json ]'
out=$(role remove); check "R1 and is never deleted by remove" '[[ "$out" == *"nothing removed"* ]] && [ "$(n_assign)" = 1 ]'

# --- mandatory regression 2: failed-removal read-back --------------------------
reset; role define >/dev/null; role grant >/dev/null
faults delete-noop
out=$(role remove); check "R2 delete that did nothing keeps the receipt open (exit 78)" '[[ "$out" == *"still present after delete; receipt kept"* ]] && [ -f $H/r4-b7/role-receipt.json ]'
faults list-fail
out=$(role remove); check "R2 failed read keeps the receipt open" '[[ "$out" == *"read failed; receipt kept"* ]] && [ -f $H/r4-b7/role-receipt.json ]'
out=$(role remove); check "R2 clean remove closes the receipt only when absent" '[[ "$out" == *"removed:"* ]] && [ ! -f $H/r4-b7/role-receipt.json ] && [ "$(n_assign)" = 0 ]'
reset; role define >/dev/null; role grant >/dev/null; faults delete-fail
out=$(role remove); check "R2 delete failure keeps the receipt" '[[ "$out" == *"delete failed; receipt kept"* ]] && [ -f $H/r4-b7/role-receipt.json ]'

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
out=$(role remove); check "then removed cleanly" '[[ "$out" == *"removed:"* ]] && [ "$(n_assign)" = 0 ]'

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
out=$(wsl collect); check "collect gate passes with grant + table role (Python step then has no Azure here)" '[[ "$out" == *"window grant on oneclip-pilot (exact ID, role, scope, condition, version): ok"* ]] && [[ "$out" != *STOPPED* ]]'
check "fresh venv is hash-locked (20 wheels) and the run dir is removed" '[[ "$out" == *"hash-locked (20 wheels)"* ]] && [ -z "$(ls -d $H/r4-b7/run.* 2>/dev/null)" ]'

# --- B7-02 clean environment ----------------------------------------------------
reset; out=$(PIP_INDEX_URL=http://127.0.0.1:9/ PYTHONPATH=/nonexistent B7_AZ=/bin/false B7_PY=/bin/false HOME=$H timeout 600 bash /home/claude/b7/b7-wsl.sh preflight $B $S $D/a10.mp4 $D/e 2>&1)
check "hostile environment variables are ignored (env -i re-exec)" '[[ "$out" == *"hash-locked (20 wheels)"* ]]'

# --- misc ------------------------------------------------------------------------
reset; ( HOME=$H; mkdir -p $H/r4-b7; exec 9>$H/r4-b7/b7.lock; flock 9; sleep 6 ) & sleep 1
out=$(role show); wait; check "concurrent B7 run refused" '[[ "$out" == *"another B7 run is in progress"* ]]'
reset; out=$(HOME=$H bash /home/claude/b7/b7-wsl.sh preflight $B $(printf 'c%.0s' {1..64}) $D/a10.mp4 $D/e 2>&1)
check "bundle hash mismatch stops" '[[ "$out" == *"bundle hash differs"* ]]'
echo "TOTAL pass=$pass fail=$fail"
