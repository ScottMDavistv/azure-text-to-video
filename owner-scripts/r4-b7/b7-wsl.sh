#!/usr/bin/env bash
# R4 B7 (v10): owner-copy collect and A20.5 settlement runner inside WSL Ubuntu-24.04 (decision section 8, 2026-12-02).
# Called by the PowerShell window wrappers. Usage:
#   b7-wsl.sh <preflight|collect> <bundle.tar.gz> <bundle-sha256> <owner-file> <evidence-dir>
#   b7-wsl.sh prepare-settle <bundle.tar.gz> <bundle-sha256> <owner-file> <evidence-dir> <run-id>
#   b7-wsl.sh settle <bundle.tar.gz> <bundle-sha256> <owner-file> <evidence-dir> <planned-guid> <run-id>
# v10 (A20.5 review 8): settlement is split around the temporary grant. prepare-settle runs BEFORE the
#   grant: runtime, FRESH private bundle extraction, FRESH venv from hash-locked wheels (no cache, no Fal
#   client), owner file, sign-in and the existing-role checks; it seals the prepared directory. settle runs
#   AFTER the grant: it verifies the seal locally, checks the grant with every Azure CLI call bounded
#   (B7_POST_GRANT_SECONDS in total), then runs one_clip_settle_cli.py for the pinned A10 pilot with
#   settlement enabled, every render/paid switch absent, storage pinned to the owner-collected target, and
#   the two read-only Fal keys typed at a hidden prompt (never stored, never in the environment or the logs).
# --preflight writes nothing. --collect-only writes once and needs the active, unexpired window grant.
set -euo pipefail
case "${1:-}" in settle|prepare-settle) B7_KIND=reader;; *) B7_KIND=writer;; esac
. "$(dirname "$0")/b7-common.sh"   # refuses any inherited environment (B7-02)
A10_SHA=a9ab75e4b8f2df079b2f1f05bb3f32da8f66e9454ef45027b305b721d3a9d88f
A10_BYTES=979963
PILOT_JOB=bedab896-f256-52ca-a017-7231c9c48009          # the A10 pilot (one_clip_collect.PILOT)
PILOT_PROJECT=05b384c7-aa3f-5954-80fb-0398e3bc0aa8
PILOT_OWNER=ab8fe50e-915b-523f-b883-e409d87c0ce6
MODE=${1:-}
case "$MODE" in
  preflight|collect) [ $# -eq 5 ] || stop "usage: mode bundle sha owner-file evidence-dir (a planned GUID is only for settle)"; RUNID=; PLANNED= ;;
  prepare-settle) [ $# -eq 6 ] || stop "usage: prepare-settle bundle sha owner-file evidence-dir run-id"; RUNID=$6; PLANNED= ;;
  settle) [ $# -eq 7 ] || stop "usage: settle bundle sha owner-file evidence-dir planned-guid run-id"; PLANNED=$6; RUNID=$7 ;;
  *) stop "mode must be preflight, collect, prepare-settle or settle";;
esac
BUNDLE=$2; BUNDLE_SHA=$3; OWNER_FILE=$4; EVID=$5
# v9 (A20.5 review 2): settle runs only on the reader grant THIS window planned.
if [ "$MODE" = settle ]; then
  [[ "$PLANNED" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] || stop "settle needs this window's planned assignment GUID"
fi
case "$MODE" in prepare-settle|settle) b7_runid_ok "$RUNID" || stop "run id must be 8 lowercase hex characters";; esac
[[ "$BUNDLE_SHA" =~ ^[0-9a-f]{64}$ ]] || stop "bundle sha256 malformed"
mkdir -p "$EVID"
if [ "$MODE" = settle ]; then
  # settle runs attached to the console (the key prompts need a terminal), so this script keeps its own
  # log; device-code lines are shown on screen but never written (B7-08).
  ( : < /dev/tty ) 2>/dev/null || stop "settle needs an interactive console for the hidden key prompts"
  exec > >(tee >(grep --line-buffered -v -i -E 'devicelogin|enter the code' > "$EVID/b7-run-log.txt")) 2>&1
fi
b7_lock

owner_file_check() {
  [ -f "$OWNER_FILE" ] && [ ! -L "$OWNER_FILE" ] || stop "owner file missing or a link"
  local fsha fbytes; fsha=$(sha256sum "$OWNER_FILE" | cut -d' ' -f1); fbytes=$(stat -c %s "$OWNER_FILE")
  [ "$fsha" = "$A10_SHA" ] && [ "$fbytes" = "$A10_BYTES" ] || stop "owner file is not the A10 clip ($fsha, $fbytes bytes)"
  say "owner file: $fsha $fbytes bytes"
}

if [ "$MODE" = settle ]; then
  say "== prepared before the grant (local seal check; nothing is installed or signed in now)"
  b7_use_prepared settle "$RUNID" "$BUNDLE_SHA"
  owner_file_check
  b7_bound_az_after_grant
  say "== window grant (every Azure CLI call bounded to ${B7_POST_GRANT_SECONDS}s in total)"
  grant=$(b7_check_receipt)
  say "window grant on oneclip-pilot ($ROLE_NAME; exact ID, role, scope, condition, version): $grant"
  case "$grant" in
    ok*) left=${grant##* }; [ "$left" -ge 15 ] || stop "window grant has under 15 minutes left"
         WINDOW_DEADLINE=$(set -- $grant; echo "$2")     # v8: carried into settle (--not-after)
         [ "$(b7_receipt_field id)" = "$CONTAINER_SCOPE/providers/Microsoft.Authorization/roleAssignments/$PLANNED" ] \
           || stop "the active reader grant is not the one this window planned"
         [[ "$WINDOW_DEADLINE" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] || stop "window deadline unreadable";;
    *) stop "settle needs the active window grant ($grant)";;
  esac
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
if [ "$MODE" = prepare-settle ]; then
  b7_prepare_bundle settle "$BUNDLE" "$BUNDLE_SHA" one_clip_collect_cli.py one_clip_settle_cli.py
else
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
fi

say "== owner file"
owner_file_check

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
if [ "$MODE" = prepare-settle ]; then
  [ "$table_ok" = yes ] || stop "no unconditional Storage Table Data Contributor for the owner on VideoJobs"
  case "$cread" in yes*) ;; *) stop "the owner has no effective containers/read on oneclip-pilot from an existing role ($cread; needed for the private-container check)";; esac
  case "$grant" in
    "no window-owned grant recorded") ;;
    *) stop "prepare runs before the grant, but a reader window grant is already recorded ($grant)";;
  esac
  b7_seal_prepared "$RUNID" "$BUNDLE_SHA"
  say "exit: 0"
  exit 0
fi
if [ "$MODE" = collect ]; then
  [ "$table_ok" = yes ] || stop "no unconditional Storage Table Data Contributor for the owner on VideoJobs"
  case "$cread" in yes*) ;; *) stop "the owner has no effective containers/read on oneclip-pilot from an existing role ($cread; needed for the private-container check)";; esac
  case "$grant" in
    ok*) left=${grant##* }; [ "$left" -ge 15 ] || stop "window grant has under 15 minutes left";;
    *) stop "$MODE needs the active window grant ($grant)";;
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
