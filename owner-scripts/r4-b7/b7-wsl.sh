#!/usr/bin/env bash
# R4 B7 (v9): owner-copy collect and A20.5 settlement runner inside WSL Ubuntu-24.04 (decision section 8, 2026-12-02).
# Called only by 0023-r4-b7-collect.ps1. Usage:
#   b7-wsl.sh <mode: preflight|collect|settle> <bundle.tar.gz> <bundle-sha256> <owner-file> <evidence-dir>
# settle (A20.5): needs the active READ-ONLY window grant ("R4 B7 pilot blob reader", >=15 min left) and
#   the owner's table role; runs one_clip_settle_cli.py for the pinned A10 pilot with settlement enabled,
#   every render/paid switch absent, storage pinned to the owner-collected target, and the two read-only
#   Fal keys typed at a hidden prompt (never stored, never in the environment or the logs).
# Order: lock, runtime, bundle -> FRESH private extraction, FRESH venv from hash-locked wheels (no cache,
# no Fal client), owner file, then sign-in, role checks, then the Python step in a clean environment.
# --preflight writes nothing. --collect-only writes once and needs the active, unexpired window grant.
set -euo pipefail
case "${1:-}" in settle) B7_KIND=reader;; *) B7_KIND=writer;; esac
. "$(dirname "$0")/b7-common.sh"   # refuses any inherited environment (B7-02)
A10_SHA=a9ab75e4b8f2df079b2f1f05bb3f32da8f66e9454ef45027b305b721d3a9d88f
A10_BYTES=979963
PILOT_JOB=bedab896-f256-52ca-a017-7231c9c48009          # the A10 pilot (one_clip_collect.PILOT)
PILOT_PROJECT=05b384c7-aa3f-5954-80fb-0398e3bc0aa8
PILOT_OWNER=ab8fe50e-915b-523f-b883-e409d87c0ce6
[ $# -eq 5 ] || [ $# -eq 6 ] || stop "usage: mode bundle sha owner-file evidence-dir [planned-guid (settle)]"
MODE=$1; BUNDLE=$2; BUNDLE_SHA=$3; OWNER_FILE=$4; EVID=$5; PLANNED=${6:-}
case "$MODE" in preflight|collect|settle) ;; *) stop "mode must be preflight, collect or settle";; esac
# v9 (A20.5 review 2): settle runs only on the reader grant THIS window planned.
if [ "$MODE" = settle ]; then
  [[ "$PLANNED" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] || stop "settle needs this window's planned assignment GUID"
else
  [ -z "$PLANNED" ] || stop "a planned assignment GUID is only for settle"
fi
[[ "$BUNDLE_SHA" =~ ^[0-9a-f]{64}$ ]] || stop "bundle sha256 malformed"
mkdir -p "$EVID"
if [ "$MODE" = settle ]; then
  # settle runs attached to the console (the key prompts need a terminal), so this script keeps its own
  # log; device-code lines are shown on screen but never written (B7-08).
  ( : < /dev/tty ) 2>/dev/null || stop "settle needs an interactive console for the hidden key prompts"
  exec > >(tee >(grep --line-buffered -v -i -E 'devicelogin|enter the code' > "$EVID/b7-run-log.txt")) 2>&1
fi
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
[ -f "$BACKEND/one_clip_collect_cli.py" ] && [ -f "$BACKEND/one_clip_settle_cli.py" ] && [ -f "$RUN/src/requirements-b7.lock" ] || stop "bundle layout unexpected"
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
cread=$(b7_container_read_ok)
grant=$(b7_check_receipt)
say "container metadata read on oneclip-pilot (existing unconditional role, not the window grant): $cread"
say "table write role on VideoJobs (owner, exact scope, unconditional): $table_ok"
say "window grant on oneclip-pilot ($ROLE_NAME; exact ID, role, scope, condition, version): $grant"
if [ "$MODE" = collect ] || [ "$MODE" = settle ]; then
  [ "$table_ok" = yes ] || stop "no unconditional Storage Table Data Contributor for the owner on VideoJobs"
  case "$cread" in yes*) ;; *) stop "no existing role gives the owner containers/read on oneclip-pilot (needed for the private-container check)";; esac
  case "$grant" in
    ok*) left=${grant##* }; [ "$left" -ge 15 ] || stop "window grant has under 15 minutes left"
         WINDOW_DEADLINE=$(set -- $grant; echo "$2")     # v8: carried into settle (--not-after)
         if [ "$MODE" = settle ]; then
           [ "$(b7_receipt_field id)" = "$CONTAINER_SCOPE/providers/Microsoft.Authorization/roleAssignments/$PLANNED" ] \
             || stop "the active reader grant is not the one this window planned"
         fi
         [[ "$WINDOW_DEADLINE" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] || stop "window deadline unreadable";;
    *) stop "$MODE needs the active window grant ($grant)";;
  esac
fi

if [ "$MODE" = settle ]; then
  say "== settle (A20.5, pinned A10 pilot; type the two READ-ONLY Fal keys at the hidden prompts)"
  set +e
  (cd "$BACKEND" && env -i HOME="$HOME" PATH=/usr/bin:/bin ENABLE_ONE_CLIP_SETTLEMENT=true \
    AZURE_STORAGE_ACCOUNT=sttextvideo1794671698 \
    "$RUN/venv/bin/python" -E -s one_clip_settle_cli.py --job-id "$PILOT_JOB" --project-id "$PILOT_PROJECT" \
    --owner-id "$PILOT_OWNER" --enable-settlement --not-after "$WINDOW_DEADLINE") > "$EVID/b7-settle-result.json" </dev/tty
  code=$?
  set -e
  cat "$EVID/b7-settle-result.json"
  say "exit: $code"
  exit $code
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
