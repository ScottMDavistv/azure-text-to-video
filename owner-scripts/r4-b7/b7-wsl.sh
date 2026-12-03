#!/usr/bin/env bash
# R4 B7 (v5): owner-copy collect runner inside WSL Ubuntu-24.04 (decision section 8, 2026-12-02).
# Called only by 0023-r4-b7-collect.ps1. Usage:
#   b7-wsl.sh <mode: preflight|collect> <bundle.tar.gz> <bundle-sha256> <owner-file> <evidence-dir>
# Order: lock, runtime, bundle -> FRESH private extraction, FRESH venv from hash-locked wheels (no cache,
# no Fal client), owner file, then sign-in, role checks, then the Python step in a clean environment.
# --preflight writes nothing. --collect-only writes once and needs the active, unexpired window grant.
set -euo pipefail
if [ "${B7_CLEAN:-}" != 1 ]; then  # B7-02: start from an empty environment, before anything else runs
  exec /usr/bin/env -i HOME="$HOME" PATH=/usr/bin:/bin LANG=C.UTF-8 B7_CLEAN=1 /bin/bash "$0" "$@"
fi
. "$(dirname "$0")/b7-common.sh"
A10_SHA=a9ab75e4b8f2df079b2f1f05bb3f32da8f66e9454ef45027b305b721d3a9d88f
A10_BYTES=979963
[ $# -eq 5 ] || stop "usage: mode bundle sha owner-file evidence-dir"
MODE=$1; BUNDLE=$2; BUNDLE_SHA=$3; OWNER_FILE=$4; EVID=$5
case "$MODE" in preflight|collect) ;; *) stop "mode must be preflight or collect";; esac
[[ "$BUNDLE_SHA" =~ ^[0-9a-f]{64}$ ]] || stop "bundle sha256 malformed"
mkdir -p "$EVID"
b7_lock

say "== runtime"
. /etc/os-release; say "os: $PRETTY_NAME"
[ "${VERSION_ID:-}" = "24.04" ] || stop "Ubuntu 24.04 required (found ${VERSION_ID:-unknown})"
"$PY" -I -c 'import sys; sys.exit(0 if sys.version_info[:2]==(3,12) else 1)' || stop "Python 3.12 required at $PY"
say "python: $("$PY" --version 2>&1)"
b7_native_az
say "az: $("$AZ" --version 2>/dev/null | head -1)"
command -v ffmpeg >/dev/null && command -v ffprobe >/dev/null || stop "ffmpeg/ffprobe missing in Ubuntu-24.04"
say "ffmpeg: $(ffmpeg -version | head -1)"

say "== bundle (fresh private copy every run)"
RUN=$(mktemp -d "$STATE/run.XXXXXXXX"); chmod 700 "$RUN"
trap 'rm -rf "$RUN"' EXIT
cp "$BUNDLE" "$RUN/bundle.tar.gz"          # hash the private copy, then extract only that copy
got=$(sha256sum "$RUN/bundle.tar.gz" | cut -d' ' -f1)
[ "$got" = "$BUNDLE_SHA" ] || stop "bundle hash differs inside Linux ($got)"
mkdir "$RUN/src"; tar -xzf "$RUN/bundle.tar.gz" -C "$RUN/src" --no-same-owner --no-same-permissions
BACKEND=$RUN/src/backend
[ -f "$BACKEND/one_clip_collect_cli.py" ] && [ -f "$RUN/src/requirements-b7.lock" ] || stop "bundle layout unexpected"
"$PY" -I -m venv "$RUN/venv"
# No pip config files (global, user or site), no user site-packages, no cache.
PIP_CONFIG_FILE=/dev/null PYTHONNOUSERSITE=1 "$RUN/venv/bin/python" -I -m pip install --quiet \
  --disable-pip-version-check --no-cache-dir --no-input \
  --require-hashes --only-binary=:all: --no-deps -r "$RUN/src/requirements-b7.lock" \
  || stop "hash-locked install failed"
PIP_CONFIG_FILE=/dev/null "$RUN/venv/bin/python" -I -m pip check >/dev/null || stop "installed dependencies are inconsistent"
if "$RUN/venv/bin/python" -I -c 'import fal_client' 2>/dev/null; then stop "a Fal client is importable"; fi
say "venv: fresh, hash-locked ($(grep -c -- '--hash=' "$RUN/src/requirements-b7.lock") wheels)"

say "== owner file"
[ -f "$OWNER_FILE" ] && [ ! -L "$OWNER_FILE" ] || stop "owner file missing or a link"
fsha=$(sha256sum "$OWNER_FILE" | cut -d' ' -f1); fbytes=$(stat -c %s "$OWNER_FILE")
[ "$fsha" = "$A10_SHA" ] && [ "$fbytes" = "$A10_BYTES" ] || stop "owner file is not the A10 clip ($fsha, $fbytes bytes)"
say "owner file: $fsha $fbytes bytes"

say "== sign-in (native az, approved tenant)"
b7_sign_in

say "== roles (read-only; configuration evidence, not proof that a write will succeed)"
"$AZ" role assignment list --assignee "$OWNER" --scope "$ACCOUNT_ID" --include-inherited -o json \
  > "$EVID/b7-role-assignments.json" || stop "role assignment read failed"
"$AZ" role assignment list --assignee "$OWNER" --all \
  --query "[?starts_with(scope, '$ACCOUNT_ID/')]" -o json > "$EVID/b7-role-assignments-child-scopes.json" \
  || stop "child-scope role assignment read failed"
"$PY" -I -c '
import json,sys
for f in sys.argv[1:]:
    for r in json.load(open(f)):
        print(" ", r.get("roleDefinitionName"), "|", r.get("scope"), "| condition" if r.get("condition") else "")' \
  "$EVID/b7-role-assignments.json" "$EVID/b7-role-assignments-child-scopes.json"
table_ok=$(b7_table_role_ok)
grant=$(b7_check_receipt)
say "table write role on VideoJobs (owner, exact scope, unconditional): $table_ok"
say "window grant on oneclip-pilot (exact ID, role, scope, condition, version): $grant"
if [ "$MODE" = collect ]; then
  [ "$table_ok" = yes ] || stop "no unconditional Storage Table Data Contributor for the owner on VideoJobs"
  case "$grant" in
    ok*) left=${grant##* }; [ "$left" -ge 15 ] || stop "window grant has under 15 minutes left";;
    *) stop "collect needs the active window grant from 0024 ($grant)";;
  esac
fi

say "== collect ($MODE)"
FLAG=--preflight; [ "$MODE" = collect ] && FLAG=--collect-only
set +e
(cd "$BACKEND" && env -i HOME="$HOME" PATH=/usr/bin:/bin ENABLE_ONE_CLIP_COLLECT=true \
  "$RUN/venv/bin/python" -E -s one_clip_collect_cli.py "$FLAG" --source owner-collected \
  --owner-file "$OWNER_FILE" --principal-oid "$OWNER") > "$EVID/b7-$MODE-result.json"
code=$?
set -e
cat "$EVID/b7-$MODE-result.json"
say "exit: $code"
exit $code
