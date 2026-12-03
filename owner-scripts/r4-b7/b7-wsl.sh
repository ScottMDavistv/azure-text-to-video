#!/usr/bin/env bash
# R4 B7: owner-copy collect runner inside WSL Ubuntu-24.04 (decision §8, 2026-12-02).
# Called only by 0023-r4-b7-collect.ps1. Usage:
#   b7-wsl.sh <mode: preflight|collect> <bundle.tar.gz> <bundle-sha256> <owner-file> <evidence-dir>
# - Verifies the bundle hash again inside Linux, unpacks it under ~/r4-b7/<sha>.
# - Native Linux az only (/usr/bin/az); the Windows az reached through interop is never used.
# - Python venv from the bundle's pinned requirements.
# - Signs in with az login --tenant <approved> (device code), then checks tenant and object ID.
# - Records the owner's role assignments on the storage account (read-only).
# - Runs one_clip_collect_cli.py with a clean environment (env -i): --preflight (no writes)
#   or --collect-only (writes once; only with mode=collect).
set -euo pipefail
TENANT=773e9051-c546-4b75-9432-90f4f8242660
OWNER=d707e5a8-c225-40f3-a3c2-978ab90114b7
SUB=41fbffdc-1793-44f9-b70f-220ea8a9bc6c
STORAGE_ID=/subscriptions/$SUB/resourceGroups/rg-textvideo-dev/providers/Microsoft.Storage/storageAccounts/sttextvideo1794671698
A10_SHA=a9ab75e4b8f2df079b2f1f05bb3f32da8f66e9454ef45027b305b721d3a9d88f
A10_BYTES=979963
AZ=${B7_AZ:-/usr/bin/az}
say() { printf '%s\n' "$*"; }
stop() { say "STOPPED: $*"; exit 78; }

[ $# -eq 5 ] || stop "usage: mode bundle sha owner-file evidence-dir"
MODE=$1; BUNDLE=$2; BUNDLE_SHA=$3; OWNER_FILE=$4; EVID=$5
case "$MODE" in preflight|collect) ;; *) stop "mode must be preflight or collect";; esac
[[ "$BUNDLE_SHA" =~ ^[0-9a-f]{64}$ ]] || stop "bundle sha256 malformed"
mkdir -p "$EVID"

say "== runtime"
. /etc/os-release; say "os: $PRETTY_NAME"
[ "${VERSION_ID:-}" = "24.04" ] || stop "Ubuntu 24.04 required (found ${VERSION_ID:-unknown})"
say "python: $(python3 --version 2>&1)"
[ -x "$AZ" ] || stop "native Linux Azure CLI not found at $AZ"
case "$(readlink -f "$AZ")" in /mnt/*) stop "az resolves to a Windows path; native Linux az required";; esac
say "az: $("$AZ" --version 2>/dev/null | head -1)"
command -v ffmpeg >/dev/null && command -v ffprobe >/dev/null || stop "ffmpeg/ffprobe missing in Ubuntu-24.04"
say "ffmpeg: $(ffmpeg -version | head -1)"

say "== bundle"
got=$(sha256sum "$BUNDLE" | cut -d' ' -f1)
[ "$got" = "$BUNDLE_SHA" ] || stop "bundle hash differs inside Linux ($got)"
ROOT=$HOME/r4-b7/$BUNDLE_SHA
if [ ! -f "$ROOT/.unpacked" ]; then
  rm -rf "$ROOT.tmp"; mkdir -p "$ROOT.tmp"
  tar -xzf "$BUNDLE" -C "$ROOT.tmp" --no-same-owner
  rm -rf "$ROOT"; mv "$ROOT.tmp" "$ROOT"; touch "$ROOT/.unpacked"
fi
BACKEND=$ROOT/backend
[ -f "$BACKEND/one_clip_collect_cli.py" ] || stop "bundle has no backend/one_clip_collect_cli.py"
REQ_SHA=$(sha256sum "$BACKEND/requirements.txt" | cut -c1-16)
VENV=$HOME/r4-b7/venv-$REQ_SHA
if [ ! -x "$VENV/bin/python" ] || [ ! -f "$VENV/.installed" ]; then
  rm -rf "$VENV"; python3 -m venv "$VENV"
  "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check -r "$BACKEND/requirements.txt" \
    || stop "pip install of the pinned requirements failed"
  touch "$VENV/.installed"
fi
say "venv: $VENV"

say "== owner file"
[ -f "$OWNER_FILE" ] && [ ! -L "$OWNER_FILE" ] || stop "owner file missing or a link"
fsha=$(sha256sum "$OWNER_FILE" | cut -d' ' -f1); fbytes=$(stat -c %s "$OWNER_FILE")
[ "$fsha" = "$A10_SHA" ] && [ "$fbytes" = "$A10_BYTES" ] || stop "owner file is not the A10 clip ($fsha, $fbytes bytes)"
say "owner file: $fsha $fbytes bytes"

say "== sign-in (native az, approved tenant)"
if ! "$AZ" account show --query tenantId -o tsv 2>/dev/null | grep -qx "$TENANT"; then
  "$AZ" login --tenant "$TENANT" --use-device-code --allow-no-subscriptions >/dev/null || stop "az login failed"
fi
"$AZ" account set --subscription "$SUB" || stop "subscription $SUB not available to this sign-in"
tid=$("$AZ" account show --query tenantId -o tsv); oid=$("$AZ" ad signed-in-user show --query id -o tsv)
[ "$tid" = "$TENANT" ] || stop "signed-in tenant is $tid, not the approved tenant"
[ "$oid" = "$OWNER" ] || stop "signed-in object ID is $oid, not the approved owner"
say "tenant: $tid"; say "object id: $oid"

say "== role assignments (read-only record)"
# Inherited (account and above) AND child scopes (table, container): data-plane
# write scope on VideoJobs / oneclip-pilot normally sits at the child scope.
"$AZ" role assignment list --assignee "$OWNER" --scope "$STORAGE_ID" --include-inherited \
  --query "[].{role:roleDefinitionName, scope:scope}" -o json > "$EVID/b7-role-assignments.json" \
  || stop "role assignment read failed"
"$AZ" role assignment list --assignee "$OWNER" --all \
  --query "[?starts_with(scope, '$STORAGE_ID/')].{role:roleDefinitionName, scope:scope}" -o json \
  > "$EVID/b7-role-assignments-child-scopes.json" || stop "child-scope role assignment read failed"
say "inherited (account and above):"; cat "$EVID/b7-role-assignments.json"
say "child scopes (tables, containers):"; cat "$EVID/b7-role-assignments-child-scopes.json"
# Collect writes the blob with a data-plane action: control-plane Owner is not enough.
# It needs Storage Blob Data Contributor (or Owner) on the oneclip-pilot container or the account.
CONTAINER_ID=$STORAGE_ID/blobServices/default/containers/oneclip-pilot
blob_ok=$(python3 -c '
import json,sys
rows=[r for f in sys.argv[3:] for r in json.load(open(f))]
ok={"Storage Blob Data Contributor","Storage Blob Data Owner"}
scopes={sys.argv[1].lower(), sys.argv[2].lower()}
print("yes" if any(r.get("role") in ok and str(r.get("scope","")).lower() in scopes for r in rows) else "no")' \
  "$STORAGE_ID" "$CONTAINER_ID" "$EVID/b7-role-assignments.json" "$EVID/b7-role-assignments-child-scopes.json") \
  || stop "role check failed"
say "blob write role on oneclip-pilot: $blob_ok"
if [ "$blob_ok" != yes ]; then
  [ "$MODE" = collect ] && stop "no Storage Blob Data Contributor on oneclip-pilot; the collect write would fail"
  say "NOTE: collect will need a time-bounded Storage Blob Data Contributor on oneclip-pilot (its own approval)"
fi

say "== collect ($MODE)"
FLAG=--preflight; [ "$MODE" = collect ] && FLAG=--collect-only
set +e
(cd "$BACKEND" && env -i HOME="$HOME" PATH="$(dirname "$AZ"):/usr/bin:/bin" ENABLE_ONE_CLIP_COLLECT=true \
  AZURE_CONFIG_DIR="${AZURE_CONFIG_DIR:-$HOME/.azure}" \
  "$VENV/bin/python" -E -s one_clip_collect_cli.py "$FLAG" --source owner-collected \
  --owner-file "$OWNER_FILE" --principal-oid "$OWNER") > "$EVID/b7-$MODE-result.json"
code=$?
set -e
cat "$EVID/b7-$MODE-result.json"
say "exit: $code"
exit $code
