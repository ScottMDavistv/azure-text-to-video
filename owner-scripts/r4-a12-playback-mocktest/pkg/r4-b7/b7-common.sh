# R4 B7 shared settings and checks (v15; v13 base). Sourced by b7-wsl.sh and b7-role.sh; all three are
# hash-pinned by the PowerShell wrappers. Production paths only: no test overrides.
TENANT=773e9051-c546-4b75-9432-90f4f8242660
OWNER=d707e5a8-c225-40f3-a3c2-978ab90114b7
SUB=41fbffdc-1793-44f9-b70f-220ea8a9bc6c
RG_ID=/subscriptions/$SUB/resourceGroups/rg-textvideo-dev
ACCOUNT_ID=$RG_ID/providers/Microsoft.Storage/storageAccounts/sttextvideo1794671698
CONTAINER_SCOPE=$ACCOUNT_ID/blobServices/default/containers/oneclip-pilot
TABLE_SCOPE=$ACCOUNT_ID/tableServices/default/tables/VideoJobs
TABLE_ROLE_ID=0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3    # Storage Table Data Contributor (built-in)
# v12 (A20.5): two role kinds, chosen by the CALLING SCRIPT (a shell variable, never the environment):
#   writer  "R4 B7 pilot blob writer": blob read/write/add (A20.2 collect). State in ~/r4-b7.
#   reader  "R4 B7 pilot blob reader": blob read ONLY (A20.5 settlement's stored-bytes check, A12).
#           State in ~/r4-b7-reader, so a reader window never touches a writer receipt.
B7_BLOB=Microsoft.Storage/storageAccounts/blobServices/containers/blobs
case "${B7_KIND:-writer}" in
  writer) ROLE_NAME="R4 B7 pilot blob writer"; STATE_DIR=r4-b7
          BLOB_ACTIONS="$B7_BLOB/read $B7_BLOB/write $B7_BLOB/add/action"
          ROLE_DESC="R4 B7: read, write and add blobs only (A10 owner-copy collect). No delete, no move, no container or control-plane actions." ;;
  reader) ROLE_NAME="R4 B7 pilot blob reader"; STATE_DIR=r4-b7-reader
          BLOB_ACTIONS="$B7_BLOB/read"
          ROLE_DESC="R4 A20.5/A12: read blobs only (pilot settlement check and owner playback). No write, delete, move, container or control-plane actions." ;;
  *) echo "STOPPED: unknown role kind"; exit 78 ;;
esac
# B7-02 (round 3): the PS wrappers start bash through `wsl --exec /usr/bin/env -i PATH=/usr/bin:/bin
# LANG=C.UTF-8 /bin/bash --noprofile --norc`, so nothing inherited reaches bash startup. Refuse anything else.
b7_require_clean_env() {
  local n
  for n in $(compgen -e); do
    case "$n" in PATH|LANG|PWD|OLDPWD|SHLVL|_) ;; *) printf 'STOPPED: unexpected environment variable %s (start through the 0023/0024 wrapper)\n' "$n"; exit 78;; esac
  done
  [ "$PATH" = /usr/bin:/bin ] || { echo "STOPPED: unexpected PATH"; exit 78; }
}
b7_require_clean_env
HOME=$(getent passwd "$(id -u)" | cut -d: -f6); export HOME
[ -n "$HOME" ] && [ -d "$HOME" ] || { echo "STOPPED: no home directory"; exit 78; }
STATE=$HOME/$STATE_DIR
RECEIPT=$STATE/role-receipt.json
AZ=/usr/bin/az
PY=/usr/bin/python3.12
say() { printf '%s\n' "$*"; }
stop() { say "STOPPED: $*"; exit 78; }

b7_lock() {  # one B7 operation at a time on this PC (collect, preflight, define, grant, remove)
  # v13 (A20.5 review 1): ONE lock for both role kinds, so a writer and a reader step can never
  # interleave (a grant not yet visible in the role listing cannot escape the cross-kind check).
  mkdir -p "$STATE"; chmod 700 "$STATE"
  exec 9>"$HOME/.r4-b7-window.lock"
  flock -n 9 || stop "another B7 run is in progress"
}
# v13: the receipt of EITHER kind; a grant of any kind is refused while one exists (windows serialize).
B7_ALL_RECEIPTS="$HOME/r4-b7/role-receipt.json $HOME/r4-b7-reader/role-receipt.json"

b7_native_az() {
  [ -x "$AZ" ] || stop "native Linux Azure CLI not found at $AZ"
  case "$(readlink -f "$AZ")" in /mnt/*) stop "az resolves to a Windows path; native Linux az required";; esac
}

# Pre-review M2 (0026 round): an interactive device-code sign-in happens BEFORE a step's time budget starts,
# so a budget (above all cleanup's) is never spent waiting for the owner. The check itself is bounded (60 s).
B7_LOGIN_CHECK_SECONDS=60   # the non-interactive sign-in check
B7_LOGIN_SECONDS=900   # a device code expires after 15 minutes; the login never holds the lock longer
b7_login_if_needed() {
  if ! /usr/bin/timeout -k 5 "$B7_LOGIN_CHECK_SECONDS" "$AZ" account show --query tenantId -o tsv 2>/dev/null | grep -qx "$TENANT"; then
    /usr/bin/timeout -k 5 "$B7_LOGIN_SECONDS" "$AZ" login --tenant "$TENANT" --use-device-code --allow-no-subscriptions >/dev/null \
      || stop "az login failed or timed out"
  fi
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
  # Refuses every data action of the role kind once the deadline passes (writer: unchanged text).
  local dl=${1%Z}.0Z a parts=()
  for a in $BLOB_ACTIONS; do parts+=("!(ActionMatches{'$a'})"); done
  local joined; joined=$(printf ' AND %s' "${parts[@]}"); joined=${joined# AND }
  printf '%s' "(($joined) OR (@Environment[UtcNow] DateTimeLessThan '$dl'))"
}

# Writes the owner's assignments at exactly $1 (full JSON) to $2. Exit 0 only on a clean read.
b7_read_assignments() {
  "$AZ" role assignment list --assignee "$OWNER" --scope "$1" -o json > "$2" 2>/dev/null || return 1
  "$PY" -I -c 'import json,sys; v=json.load(open(sys.argv[1])); sys.exit(0 if isinstance(v,list) else 1)' "$2"
}

# B7-03 (round 5): exact-ID read (Role Assignments - Get By ID) made DIRECTLY against Azure Resource
# Manager with Python's standard library, so the numeric HTTP status is known. The ARM token comes from
# the signed-in native az and is passed on stdin (never in argv or the environment). Writes the
# assignment JSON to $2 and prints:
#   present  HTTP 200, strictly parsed (no duplicate keys anywhere), same ID, populated principal/role/scope
#   absent   HTTP 404, strictly parsed body that is exactly {"error": {...}} with error.code exactly
#            "RoleAssignmentNotFound" (the key appearing once)
#   unknown  anything else: other status, network or TLS error, duplicate keys, extra keys, bad JSON
ARM=https://management.azure.com
# Strict JSON loader shared by every receipt and ARM parse: duplicate keys at any depth are an error.
B7_PY_STRICT='
import json
def _pairs(items):
    keys = [k for k, _ in items]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(items)
def _no_constant(name):
    raise ValueError("nonstandard JSON constant " + name)   # NaN, Infinity, -Infinity
def strict(text):
    return json.loads(text, object_pairs_hook=_pairs, parse_constant=_no_constant)
def strict_file(path):
    with open(path, encoding="utf-8") as f:
        return strict(f.read())
'
# B7-03 (round 6): the program is passed with -c, so stdin carries ONLY the token (round 6 found a
# heredoc had replaced the piped token). An empty token, any redirect, or a response from any URL
# other than the exact one requested is "unknown".
B7_ARM_READ=$B7_PY_STRICT'
import sys, urllib.request, urllib.error
url, out, want = sys.argv[1], sys.argv[2], sys.argv[3]
token = sys.stdin.read().strip()
if not token or any(c.isspace() for c in token) or not url.startswith("https://management.azure.com/"):
    print("unknown"); sys.exit(0)
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None                      # 3xx is surfaced as HTTPError -> unknown; never followed
opener = urllib.request.build_opener(NoRedirect)
req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
final = url
try:
    with opener.open(req, timeout=30) as resp:
        status, final, body = resp.status, resp.geturl(), resp.read().decode("utf-8")
except urllib.error.HTTPError as e:
    status, final, body = e.code, (e.geturl() or url), e.read().decode("utf-8", "replace")
except Exception:
    print("unknown"); sys.exit(0)
if final != url:
    print("unknown"); sys.exit(0)
try:
    doc = strict(body)
except Exception:
    print("unknown"); sys.exit(0)
if status == 200:
    p = doc.get("properties") if isinstance(doc, dict) else None
    if (isinstance(p, dict) and str(doc.get("id", "")).lower() == want.lower()
            and p.get("principalId") and p.get("roleDefinitionId") and p.get("scope")):
        with open(out, "w") as f:
            json.dump(doc, f)
        print("present")
    else:
        print("unknown")
elif status == 404:
    ok = (isinstance(doc, dict) and set(doc) == {"error"} and isinstance(doc["error"], dict)
          and doc["error"].get("code") == "RoleAssignmentNotFound")
    print("absent" if ok else "unknown")
else:
    print("unknown")
'
b7_get_assignment() {
  local token
  token=$("$AZ" account get-access-token --resource "$ARM/" --query accessToken -o tsv 2>/dev/null) || { echo unknown; return 0; }
  [ -n "$token" ] || { echo unknown; return 0; }
  # v15 (review 8 pre-review): after the grant this direct ARM read is bounded by the same post-grant
  # budget as the Azure CLI (name resolution included); a cut-off read is "unknown", never "present".
  local out left
  if [ -n "${B7_POST_GRANT_END:-}" ]; then
    left=$(( B7_POST_GRANT_END - $(date -u +%s) ))
    [ "$left" -gt 0 ] || { echo unknown; return 0; }
    out=$(printf '%s' "$token" | /usr/bin/timeout -k 5 "$left" "$PY" -I -c "$B7_ARM_READ" "$ARM$1?api-version=2022-04-01" "$2" "$1") || out=
  else
    out=$(printf '%s' "$token" | "$PY" -I -c "$B7_ARM_READ" "$ARM$1?api-version=2022-04-01" "$2" "$1") || out=
  fi
  case "$out" in present|absent|unknown) echo "$out";; *) echo unknown;; esac
}

# Exact-ID read with a few retries for a definite answer (present or absent). Prints the last state.
b7_get_assignment_settled() {
  local st i
  for i in 1 2 3; do
    st=$(b7_get_assignment "$1" "$2")
    [ "$st" != unknown ] && { echo "$st"; return 0; }
    # M-03: no retry wait past the step's budget
    if [ -n "${B7_POST_GRANT_END:-}" ] && [ $(( B7_POST_GRANT_END - $(date -u +%s) )) -le 5 ]; then break; fi
    sleep 5
  done
  echo unknown
}

# B7-03 (round 5): strict receipt check. Prints "<state> before|after" (relative to the receipt's
# deadline) or stops (exit 78) on any malformed state, ID, deadline or clock problem.
B7_RECEIPT_CHECK=$B7_PY_STRICT'
import datetime, re, sys
r = strict_file(sys.argv[1])
if not isinstance(r, dict): sys.exit(1)
state, i, dl = r.get("state"), r.get("id"), r.get("deadline")
if state not in ("planned", "active"): sys.exit(1)
prefix = sys.argv[2] + "/providers/Microsoft.Authorization/roleAssignments/"
if not isinstance(i, str) or not i.startswith(prefix): sys.exit(1)
import uuid
try:
    g = i[len(prefix):]
    if str(uuid.UUID(g)) != g: sys.exit(1)               # canonical lowercase 8-4-4-4-12 only
except ValueError:
    sys.exit(1)
if not isinstance(dl, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", dl): sys.exit(1)
deadline = datetime.datetime.strptime(dl, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
now = datetime.datetime.now(datetime.timezone.utc)
if now.year < 2026: sys.exit(1)          # clock obviously wrong
print(state, "after" if now >= deadline else "before")
'
b7_receipt_phase() {
  "$PY" -I -c "$B7_RECEIPT_CHECK" "$RECEIPT" "$CONTAINER_SCOPE" || { echo "STOPPED: receipt or clock could not be validated; receipt kept" >&2; exit 78; }
}
# Reads one field of an already validated receipt (strict parse; duplicate keys stop with 78).
b7_receipt_field() {
  "$PY" -I -c "$B7_PY_STRICT"'
import sys
print(strict_file(sys.argv[1]).get(sys.argv[2], ""))' "$RECEIPT" "$1" || { echo "STOPPED: receipt could not be parsed strictly; receipt kept" >&2; exit 78; }
}

# Atomic receipt write: JSON from argv pairs, written to a temp file then renamed.
b7_write_receipt() {
  "$PY" -I - "$RECEIPT" "$@" <<'P'
import json, os, sys
path = sys.argv[1]; kv = sys.argv[2:]
d = dict(zip(kv[0::2], kv[1::2]))
tmp = path + ".tmp"
with open(tmp, "w") as f:
    json.dump(d, f); f.flush(); os.fsync(f.fileno())
os.replace(tmp, path)
P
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

# The window-owned grant, re-read from Azure BY EXACT ID and checked field by field against the
# receipt. Prints "ok <deadline> <minutes-left>" or a reason. Never trusts the receipt alone.
b7_check_receipt() {
  [ -f "$RECEIPT" ] || { say "no window-owned grant recorded"; return 0; }
  local roleid one st id deadline
  roleid=$(b7_role_def_id) || { say "custom role missing or not exactly as reviewed"; return 0; }
  "$PY" -I -c "$B7_RECEIPT_CHECK" "$RECEIPT" "$CONTAINER_SCOPE" >/dev/null 2>&1 || { say "receipt could not be validated strictly"; return 0; }
  id=$(b7_receipt_field id) || { say "receipt could not be validated strictly"; return 0; }
  deadline=$(b7_receipt_field deadline) || { say "receipt could not be validated strictly"; return 0; }
  one=$(mktemp)
  st=$(b7_get_assignment "$id" "$one")
  [ "$st" = present ] || { rm -f "$one"; say "recorded grant is $st in Azure"; return 0; }
  "$PY" -I - "$RECEIPT" "$one" "$OWNER" "$roleid" "$CONTAINER_SCOPE" "$(b7_condition "$deadline")" <<'P'
import sys, datetime, json
def _pairs(items):
    keys = [k for k, _ in items]
    if len(keys) != len(set(keys)): raise ValueError("duplicate key")
    return dict(items)
def _no_constant(name): raise ValueError("nonstandard JSON constant")
strict_file = lambda path: json.loads(open(path, encoding="utf-8").read(), object_pairs_hook=_pairs, parse_constant=_no_constant)
rec = strict_file(sys.argv[1]); r = strict_file(sys.argv[2]); owner, roleid, scope, want = sys.argv[3:7]
p = r.get("properties") or {}
norm = lambda s: " ".join(str(s or "").split())
if rec.get("state") != "active":
    print("receipt is not active"); sys.exit(0)
if not (p.get("principalId") == owner and str(p.get("roleDefinitionId", "")).endswith("/" + roleid)
        and p.get("scope") == scope and norm(p.get("condition")) == norm(want)
        and str(p.get("conditionVersion")) == "2.0" and r.get("name") == rec["id"].rsplit("/", 1)[-1]):
    print("recorded grant does not match principal, role, scope, condition and version"); sys.exit(0)
deadline = datetime.datetime.strptime(rec["deadline"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
left = (deadline - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
print(f"ok {rec['deadline']} {int(left // 60)}" if left > 0 else "recorded grant has expired")
P
  rm -f "$one"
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

# v14 (A20.5 review 7): read access the playback and settle checks need besides the window grant.
TABLE_READER_ROLE_ID=76199698-9eea-4c19-bc75-cec21354c6b6   # Storage Table Data Reader (built-in)
# A12: an unconditional Storage Table Data Reader OR Contributor for the owner at exactly VideoJobs.
b7_table_read_ok() {
  local live; live=$(mktemp)
  b7_read_assignments "$TABLE_SCOPE" "$live" || { rm -f "$live"; say no; return 0; }
  "$PY" -I -c '
import json,sys
rows=json.load(open(sys.argv[1])); owner,scope=sys.argv[2:4]; roles=sys.argv[4:]
print("yes" if any(r.get("principalId")==owner and any(str(r.get("roleDefinitionId","")).endswith("/"+x) for x in roles)
                   and r.get("scope")==scope and not r.get("condition") for r in rows) else "no")' "$live" "$OWNER" "$TABLE_SCOPE" "$TABLE_ROLE_ID" "$TABLE_READER_ROLE_ID"
  rm -f "$live"
}
# Get Container Properties (the private-container check) needs .../blobServices/containers/read, which the
# blob-data-only window roles do not grant. It must come from an EXISTING unconditional assignment of the
# owner at or above the container (Scott: subscription Owner, action "*"). Nothing is granted here.
# Prints "yes <role name>" or "no".
b7_container_read_ok() {
  local inh defs; inh=$(mktemp); defs=$(mktemp)
  "$AZ" role assignment list --assignee "$OWNER" --scope "$CONTAINER_SCOPE" --include-inherited -o json > "$inh" 2>/dev/null \
    || { rm -f "$inh" "$defs"; say no; return 0; }
  : > "$defs"
  local id
  for id in $("$PY" -I -c '
import json,sys
for r in json.load(open(sys.argv[1])):
    sc=str(r.get("scope","")).rstrip("/").lower(); tgt=sys.argv[3].lower()+"/"
    # L-22: scope IDs compare case-insensitively; root and management-group assignments that
    # --include-inherited returns for this container are ancestors too.
    anc = sc=="" or sc.startswith("/providers/microsoft.management/managementgroups/") or tgt.startswith(sc+"/")
    if r.get("principalId")==sys.argv[2] and not r.get("condition") and anc:
        print(str(r.get("roleDefinitionId","")).rsplit("/",1)[-1])' "$inh" "$OWNER" "$CONTAINER_SCOPE" | sort -u); do
    [[ "$id" =~ ^[0-9a-fA-F-]{36}$ ]] || continue
    "$AZ" role definition list --name "$id" -o json >> "$defs" 2>/dev/null || true
    echo >> "$defs"
  done
  "$PY" -I -c '
import json,sys,fnmatch
want="microsoft.storage/storageaccounts/blobservices/containers/read"
text=open(sys.argv[1]).read(); dec=json.JSONDecoder(); i=0; ok=None
while i < len(text):
    while i < len(text) and text[i].isspace(): i+=1
    if i >= len(text): break
    try: obj, i = dec.raw_decode(text, i)
    except ValueError: break
    for d in (obj if isinstance(obj, list) else [obj]):
        for p in d.get("permissions") or []:
            acts=[a.lower() for a in p.get("actions") or []]; nots=[a.lower() for a in p.get("notActions") or []]
            if any(fnmatch.fnmatchcase(want,a) for a in acts) and not any(fnmatch.fnmatchcase(want,n) for n in nots):
                ok = ok or d.get("roleName")
print("yes "+ok if ok else "no")' "$defs" > "$inh.res"
  local res; res=$(cat "$inh.res"); rm -f "$inh" "$defs" "$inh.res"
  # L-22: role metadata can overstate effective access (deny assignments), so prove the effective read
  # itself, read-only: Get Container (ARM) needs exactly blobServices/containers/read. Runs in the prepare
  # step, before any grant (v15), so a "no" costs no window.
  case "$res" in
    yes*) if "$AZ" storage container-rm show --storage-account sttextvideo1794671698 --resource-group rg-textvideo-dev \
              --name oneclip-pilot -o json >/dev/null 2>&1; then say "$res (effective read confirmed)"
          else say "no (the role grants it, but the effective containers/read was refused)"; fi ;;
    *) say no ;;
  esac
}

# --- v15 (A20.5 review 8, Medium): nothing slow runs after the temporary grant ------------------------
# The window runners PREPARE before the grant (runtime, fresh private bundle extraction, fresh hash-locked
# venv, owner checks, sign-in, the existing-role checks) and seal the prepared directory with a digest of
# every file and link in it. After the grant they only verify the seal (local, no network), check the grant,
# and run the Python step. Every Azure CLI call after the grant is bounded by B7_POST_GRANT_SECONDS in total,
# so the wrapper always reaches its exact-ID cleanup well before the grant expires.
B7_PREP_MAX_AGE=3600          # a prepared directory is used within the hour, by the run it was made for
B7_POST_GRANT_SECONDS=180     # total budget for Azure CLI lookups after the grant
b7_runid_ok() { [[ "${1:-}" =~ ^[0-9a-f]{8}$ ]]; }
b7_prep_digest() {  # sha256 over every file (content), link (target) and directory under $1, except READY,
  # each with its owner and mode (L-34: owner or permission drift after the seal is detected too)
  "$PY" -I - "$1" <<'P'
import hashlib, os, stat, sys
root = sys.argv[1]; h = hashlib.sha256()
def meta(p):
    st = os.lstat(p)
    return ("%d:%o" % (st.st_uid, stat.S_IMODE(st.st_mode))).encode() + b"\0"
h.update(b"D.\0" + meta(root))
for d, ds, fs in os.walk(root, followlinks=False):
    ds.sort()
    for n in sorted(fs + ds):
        p = os.path.join(d, n); rel = os.path.relpath(p, root)
        if rel == "READY":
            continue
        if os.path.islink(p):
            h.update(b"L" + rel.encode() + b"\0" + os.readlink(p).encode() + b"\0" + meta(p))
        elif os.path.isdir(p):
            h.update(b"D" + rel.encode() + b"\0" + meta(p))
        elif os.path.isfile(p):
            with open(p, "rb") as f:
                h.update(b"F" + rel.encode() + b"\0" + hashlib.sha256(f.read()).digest() + meta(p))
        else:
            raise SystemExit("unexpected file type: " + rel)
print(h.hexdigest())
P
}
# b7_prepare_bundle <name> <bundle> <sha> <required file under backend/>...: a FRESH prepared directory
# (any older one of that name is removed first), deleted again if preparation stops. Sets RUN and BACKEND.
b7_prepare_bundle() {
  local name=$1 bundle=$2 sha=$3; shift 3
  RUN=$STATE/prep-$name
  rm -rf "$RUN"; mkdir -m 700 "$RUN"
  trap 'rm -rf "$RUN"' EXIT
  cp "$bundle" "$RUN/bundle.tar.gz"
  local got; got=$(sha256sum "$RUN/bundle.tar.gz" | cut -d' ' -f1)
  [ "$got" = "$sha" ] || stop "bundle hash differs inside Linux ($got)"
  mkdir "$RUN/src"; tar -xzf "$RUN/bundle.tar.gz" -C "$RUN/src" --no-same-owner --no-same-permissions
  BACKEND=$RUN/src/backend
  local f; for f in "$@"; do [ -f "$BACKEND/$f" ] || stop "bundle layout unexpected"; done
  [ -f "$RUN/src/requirements-b7.lock" ] || stop "bundle layout unexpected"
  "$PY" -I -m venv "$RUN/venv"
  PIP_CONFIG_FILE=/dev/null PYTHONNOUSERSITE=1 "$RUN/venv/bin/python" -I -m pip install --quiet \
    --disable-pip-version-check --no-cache-dir --no-input \
    --require-hashes --only-binary=:all: --no-deps -r "$RUN/src/requirements-b7.lock" \
    || stop "hash-locked install failed"
  PIP_CONFIG_FILE=/dev/null "$RUN/venv/bin/python" -I -m pip check >/dev/null || stop "installed dependencies are inconsistent"
  if "$RUN/venv/bin/python" -I -c 'import fal_client' 2>/dev/null; then stop "a Fal client is importable"; fi
  say "venv: fresh, hash-locked ($(grep -c -- '--hash=' "$RUN/src/requirements-b7.lock") wheels)"
}
# b7_seal_prepared <runid> <sha>: the last step of preparation; the directory is kept for the run.
b7_seal_prepared() {
  local digest; digest=$(b7_prep_digest "$RUN") || stop "prepared directory could not be sealed"
  printf 'runid=%s\nsha=%s\ndigest=%s\nat=%s\n' "$1" "$2" "$digest" "$(date -u +%s)" > "$RUN/READY"
  chmod 600 "$RUN/READY"
  trap - EXIT
  say "prepared: run $1, sealed $digest"
}
# b7_use_prepared <name> <runid> <sha>: local checks only. The directory is consumed (removed at exit).
b7_use_prepared() {
  RUN=$STATE/prep-$1; BACKEND=$RUN/src/backend
  [ -d "$RUN" ] && [ ! -L "$RUN" ] && [ -f "$RUN/READY" ] || stop "not prepared before the grant (run the prepare step first)"
  trap 'rm -rf "$RUN"' EXIT
  # L-34: the directory and its seal belong to this user and nobody else can write them
  [ -O "$RUN" ] && [ "$(stat -c %a "$RUN")" = 700 ] && [ -O "$RUN/READY" ] && [ ! -L "$RUN/READY" ] \
    && [ "$(stat -c %a "$RUN/READY")" = 600 ] || stop "the prepared directory's owner or permissions changed"
  local field; field() { sed -n "s/^$1=//p" "$RUN/READY" | head -1; }
  [ "$(field runid)" = "$2" ] || stop "the prepared directory belongs to another run"
  [ "$(field sha)" = "$3" ] || stop "the prepared directory holds another bundle"
  local at; at=$(field at); [[ "$at" =~ ^[0-9]+$ ]] || stop "prepared directory seal unreadable"
  [ $(( $(date -u +%s) - at )) -le "$B7_PREP_MAX_AGE" ] || stop "the prepared directory is older than an hour; prepare again"
  [ "$(b7_prep_digest "$RUN")" = "$(field digest)" ] || stop "the prepared directory changed after it was sealed"
  say "prepared directory verified (run $2)"
}
# L-34: b7_discard_prepared <name> <runid>: when a run stops after preparing but before using the directory
# (define or grant failed), it removes ITS OWN prepared directory -- only if the seal names that run ID.
b7_discard_prepared() {
  local dir=$STATE/prep-$1
  b7_runid_ok "$2" || stop "run ID must be 8 lowercase hex characters"
  [ -d "$dir" ] && [ ! -L "$dir" ] || { say "no prepared directory to discard"; return 0; }
  [ -O "$dir" ] || stop "the prepared directory is not ours; not removing it"
  if [ "$(sed -n 's/^runid=//p' "$dir/READY" 2>/dev/null | head -1)" = "$2" ]; then
    rm -rf "$dir"; say "prepared directory of run $2 discarded"
  else
    say "the prepared directory belongs to another run; left in place"
  fi
}
# After the grant: every "$AZ" call goes through a wrapper bounded by the remaining post-grant budget, and
# the direct ARM read in b7_get_assignment uses the same end time.
b7_bound_az_after_grant() { b7_bound_az "$B7_POST_GRANT_SECONDS" "$RUN" post-grant; }

# M-03 / D88 Q2 (0026 round): every Azure call of a step can be bounded by one total budget, through the same
# wrapper. b7-role.sh bounds grant (create + exact-ID readback) by B7_GRANT_SECONDS, so a stalled create or
# readback ends, releases the shared lock and leaves the receipt "planned" for cleanup. remove gets its own
# RESERVED budget, B7_CLEANUP_SECONDS, whose clock starts only when remove starts: nothing done during the
# grant or the check (their own budgets included) can use any of it.
B7_GRANT_SECONDS=150
B7_CLEANUP_SECONDS=300
b7_bound_az() {  # <seconds> <private dir for the wrapper> <label>
  local end=$(( $(date -u +%s) + $1 )) real=$AZ
  case "$real" in */az-bounded) stop "the Azure CLI is already bounded; not nesting budgets";; esac
  [ -d "$2" ] && [ -O "$2" ] || stop "no private directory for the bounded Azure CLI"
  B7_POST_GRANT_END=$end       # also bounds the direct ARM read in b7_get_assignment
  AZ=$2/az-bounded
  printf '#!/bin/bash\nleft=$(( %s - $(date -u +%%s) ))\n[ "$left" -gt 0 ] || { echo "%s time budget used up" >&2; exit 124; }\nexec /usr/bin/timeout -k 5 "$left" "%s" "$@"\n' "$end" "$3" "$real" > "$AZ"
  chmod 700 "$AZ"
}
