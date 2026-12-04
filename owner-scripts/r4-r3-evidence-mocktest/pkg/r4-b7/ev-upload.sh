#!/usr/bin/env bash
# R4 D61 / Q-C (v1): the R3 evidence set into the private r3-evidence container, inside WSL Ubuntu-24.04.
# Called only by 0027-r4-r3-evidence-upload-window.ps1. Usage:
#   ev-upload.sh container <evidence-dir>
#       Creates r3-evidence (ARM, public access off) only if it is absent; then verifies it exists with
#       public access None. Never changes or deletes an existing container.
#   ev-upload.sh upload <local-r3-evidence-dir> <evidence-dir> <planned-guid>
#       Needs the active evidence window grant whose ID THIS window planned (>= 10 min left). Verifies the
#       local set first: SHA256SUMS.txt hashes to the manifest pin the A18 checker uses, every listed file
#       (68) matches its line, and the folder holds nothing else. Then, per blob (the 68 files plus
#       SHA256SUMS.txt itself, names = manifest paths with '/'): an existing blob is downloaded and must
#       match (else STOP, nothing overwritten); an absent blob is uploaded with --overwrite false. Finally
#       EVERY blob is downloaded again and compared (sha256 and bytes). PASS only if all 69 match.
# The grant is the writer role (blob read/write/add; no delete), so nothing can be deleted in this window.
set -euo pipefail
B7_KIND=writer
. "$(dirname "$0")/b7-common.sh"   # refuses any inherited environment (B7-02)
CONTAINER_SCOPE=$ACCOUNT_ID/blobServices/default/containers/r3-evidence
STATE=$HOME/r4-ev
RECEIPT=$STATE/role-receipt.json
ACCOUNT=sttextvideo1794671698
RG=rg-textvideo-dev
CONTAINER=r3-evidence
MANIFEST_SHA=9143bb2da8911743cbf3aefec3bc6cc7c56317b7268f72555567badd18ff4e3e
MANIFEST_FILES=68
GUID_RE='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
MODE=${1:-}
case "$MODE" in
  container) [ $# -eq 2 ] || stop "usage: container evidence-dir"; EVID=$2 ;;
  upload) [ $# -eq 4 ] || stop "usage: upload local-dir evidence-dir planned-guid"; LOCAL=$2; EVID=$3; PLANNED=$4
          [[ "$PLANNED" =~ $GUID_RE ]] || stop "upload needs this window's planned assignment GUID" ;;
  *) stop "mode must be container or upload" ;;
esac
mkdir -p "$EVID"
b7_lock

# Verifies the local set (read-only). Writes the normalized manifest (sha  name) to $1.
local_set() {
  [ -d "$LOCAL" ] && [ ! -L "$LOCAL" ] || stop "local evidence folder missing or a link"
  [ -f "$LOCAL/SHA256SUMS.txt" ] && [ ! -L "$LOCAL/SHA256SUMS.txt" ] || stop "SHA256SUMS.txt missing or a link"
  local got; got=$(sha256sum "$LOCAL/SHA256SUMS.txt" | cut -d' ' -f1)
  [ "$got" = "$MANIFEST_SHA" ] || stop "SHA256SUMS.txt is not the pinned manifest ($got)"
  "$PY" -I - "$LOCAL" "$1" "$MANIFEST_FILES" <<'P' || stop "local evidence set does not match the manifest"
import hashlib, os, re, sys
root, out, want = sys.argv[1], sys.argv[2], int(sys.argv[3])
rows, names = [], set()
with open(os.path.join(root, 'SHA256SUMS.txt'), 'rb') as f:
    for raw in f.read().decode('utf-8').splitlines():
        if not raw.strip():
            continue
        m = re.fullmatch(r'([0-9a-f]{64})  ([A-Za-z0-9._\\/-]+)', raw)
        if not m: print('bad manifest line: %r' % raw); sys.exit(1)
        name = m.group(2).replace('\\', '/')
        if name.startswith('/') or '..' in name.split('/') or name in names or name == 'SHA256SUMS.txt':
            print('bad or duplicate name: %s' % name); sys.exit(1)
        names.add(name); rows.append((m.group(1), name))
if len(rows) != want: print('manifest lists %d files, expected %d' % (len(rows), want)); sys.exit(1)
found = set()
for d, _, files in os.walk(root):
    for fn in files:
        rel = os.path.relpath(os.path.join(d, fn), root).replace(os.sep, '/')
        if rel != 'SHA256SUMS.txt': found.add(rel)
if found != names:
    print('extra: %s; missing: %s' % (sorted(found - names), sorted(names - found))); sys.exit(1)
for sha, name in rows:
    p = os.path.join(root, *name.split('/'))
    if os.path.islink(p) or not os.path.isfile(p): print('not a regular file: %s' % name); sys.exit(1)
    if hashlib.sha256(open(p, 'rb').read()).hexdigest() != sha: print('hash differs: %s' % name); sys.exit(1)
with open(out, 'w') as f:
    for sha, name in rows: f.write('%s  %s\n' % (sha, name))
print('local set: %d files match the pinned manifest' % len(rows))
P
}

b7_native_az
b7_sign_in

if [ "$MODE" = container ]; then
  say "== container $CONTAINER (private; create only if absent)"
  if "$AZ" storage container-rm exists --storage-account "$ACCOUNT" --resource-group "$RG" --name "$CONTAINER" \
       --query exists -o tsv > "$EVID/ev-container-exists.txt"; then :; else stop "container existence read failed"; fi
  case "$(cat "$EVID/ev-container-exists.txt")" in
    true)  say "container already exists: not changed" ;;
    false) "$AZ" storage container-rm create --storage-account "$ACCOUNT" --resource-group "$RG" --name "$CONTAINER" \
             --public-access off -o json > "$EVID/ev-container-create.json" || stop "container create failed"
           say "container created" ;;
    *) stop "container existence unreadable" ;;
  esac
  "$AZ" storage container-rm show --storage-account "$ACCOUNT" --resource-group "$RG" --name "$CONTAINER" -o json \
    > "$EVID/ev-container.json" || stop "container read-back failed"
  "$PY" -I - "$EVID/ev-container.json" "$CONTAINER_SCOPE" <<'P' || stop "container is not the private r3-evidence container"
import json, sys
c = json.load(open(sys.argv[1]))
ok = (c.get('id', '').lower() == sys.argv[2].lower() and c.get('name') == 'r3-evidence'
      and c.get('publicAccess') in ('None', None) and (c.get('properties') or {}).get('publicAccess', 'None') in ('None', None))
print('container: %s publicAccess=%s' % (c.get('id'), c.get('publicAccess')))
sys.exit(0 if ok else 1)
P
  say "container: private, exact ID"
  exit 0
fi

# upload
grant=$(b7_check_receipt)
say "evidence window grant on $CONTAINER ($ROLE_NAME; exact ID, role, scope, condition, version): $grant"
case "$grant" in
  ok*) left=${grant##* }; [ "$left" -ge 10 ] || stop "evidence grant has under 10 minutes left"
       [ "$(b7_receipt_field id)" = "$CONTAINER_SCOPE/providers/Microsoft.Authorization/roleAssignments/$PLANNED" ] \
         || stop "the active evidence grant is not the one this window planned";;
  *) stop "upload needs the active evidence window grant ($grant)";;
esac
WORK=$(mktemp -d "$STATE/ev.XXXXXXXX"); chmod 700 "$WORK"
trap 'rm -rf "$WORK"' EXIT
say "== local set"
local_set "$WORK/manifest.txt"
printf '%s  %s\n' "$MANIFEST_SHA" "SHA256SUMS.txt" >> "$WORK/manifest.txt"     # the manifest itself is blob 69
blob() { "$AZ" storage blob "$@" --auth-mode login --account-name "$ACCOUNT" --container-name "$CONTAINER"; }
fetch() {  # fetch <name> <dest>: download one blob, nothing else
  rm -f "$2"; blob download --name "$1" --file "$2" --no-progress -o none >/dev/null 2>&1
}
say "== upload (never overwrite)"
: > "$WORK/actions.txt"
while read -r sha name; do
  src=$LOCAL/$name; [ "$name" = SHA256SUMS.txt ] && src=$LOCAL/SHA256SUMS.txt
  ex=$(blob exists --name "$name" --query exists -o tsv) || stop "exists read failed for $name"
  case "$ex" in
    true)  fetch "$name" "$WORK/cmp" || stop "download failed for existing $name"
           [ "$(sha256sum "$WORK/cmp" | cut -d' ' -f1)" = "$sha" ] || stop "existing blob $name differs from the manifest; nothing overwritten"
           echo "$name present-matching" >> "$WORK/actions.txt" ;;
    false) blob upload --name "$name" --file "$src" --overwrite false --no-progress -o none >/dev/null \
             || stop "upload failed for $name (nothing is ever overwritten)"
           echo "$name uploaded" >> "$WORK/actions.txt" ;;
    *) stop "exists unreadable for $name" ;;
  esac
done < "$WORK/manifest.txt"
say "== read-back (every blob, full download)"
: > "$WORK/readback.txt"
while read -r sha name; do
  fetch "$name" "$WORK/rb" || stop "read-back download failed for $name"
  printf '%s %s %s\n' "$(sha256sum "$WORK/rb" | cut -d' ' -f1)" "$(stat -c %s "$WORK/rb")" "$name" >> "$WORK/readback.txt"
done < "$WORK/manifest.txt"
"$PY" -I - "$WORK/manifest.txt" "$WORK/actions.txt" "$WORK/readback.txt" "$LOCAL" "$EVID/ev-upload-result.json" "$PLANNED" <<'P'
import json, os, sys
man = [l.split('  ', 1) for l in open(sys.argv[1]).read().splitlines()]
acts = dict(l.rsplit(' ', 1) for l in open(sys.argv[2]).read().splitlines())
rb = {}
for l in open(sys.argv[3]).read().splitlines():
    sha, size, name = l.split(' ', 2); rb[name] = (sha, int(size))
rows, ok = [], True
for sha, name in man:
    p = os.path.join(sys.argv[4], *name.split('/'))
    want = (sha, os.path.getsize(p))
    match = rb.get(name) == want
    ok = ok and match and name in acts
    rows.append({'name': name, 'sha256': sha, 'bytes': want[1], 'action': acts.get(name), 'readback': 'match' if match else 'DIFFERS'})
out = {'result': 'PASS' if ok and len(rows) == 69 else 'FAIL', 'container': 'r3-evidence', 'blobs': len(rows),
       'manifestSha256': '9143bb2da8911743cbf3aefec3bc6cc7c56317b7268f72555567badd18ff4e3e', 'grant': sys.argv[6],
       'uploaded': sum(1 for r in rows if r['action'] == 'uploaded'),
       'presentMatching': sum(1 for r in rows if r['action'] == 'present-matching'), 'rows': rows}
json.dump(out, open(sys.argv[5], 'w'), indent=1)
print('result: %s (%d blobs; uploaded %d, already present and matching %d)' % (out['result'], len(rows), out['uploaded'], out['presentMatching']))
sys.exit(0 if out['result'] == 'PASS' else 78)
P
