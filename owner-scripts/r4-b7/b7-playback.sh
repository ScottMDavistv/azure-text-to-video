#!/usr/bin/env bash
# R4 A12 (v2, review 7): owner playback check of the settled A10 pilot inside WSL Ubuntu-24.04. READ-ONLY.
# Called only by 0026-r4-a12-playback-window.ps1. Usage:
#   b7-playback.sh <bundle.tar.gz> <bundle-sha256> <evidence-dir> <planned-guid>
# Needs the active READ-ONLY window grant ("R4 B7 pilot blob reader", >=10 min left) whose ID is the one
# THIS window planned, and the owner's table role (read). Runs one_clip_playback_check.py --check-pilot:
# job row, intent, settlement receipt, private download + hash + one-clip validation, anonymous refusal.
# No Fal key, no render or paid switch, no write call (the storage clients are wrapped read-only).
# Order: lock, runtime, bundle -> FRESH private extraction, FRESH venv from hash-locked wheels (no cache,
# no Fal client), sign-in, role checks, then the Python step in a clean environment.
set -euo pipefail
B7_KIND=reader
. "$(dirname "$0")/b7-common.sh"   # refuses any inherited environment (B7-02)
[ $# -eq 4 ] || stop "usage: bundle sha evidence-dir planned-guid"
BUNDLE=$1; BUNDLE_SHA=$2; EVID=$3; PLANNED=$4
[[ "$PLANNED" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] || stop "playback needs this window's planned assignment GUID"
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
[ -f "$BACKEND/one_clip_playback_check.py" ] && [ -f "$RUN/src/requirements-b7.lock" ] || stop "bundle layout unexpected"
"$PY" -I -m venv "$RUN/venv"
PIP_CONFIG_FILE=/dev/null PYTHONNOUSERSITE=1 "$RUN/venv/bin/python" -I -m pip install --quiet \
  --disable-pip-version-check --no-cache-dir --no-input \
  --require-hashes --only-binary=:all: --no-deps -r "$RUN/src/requirements-b7.lock" \
  || stop "hash-locked install failed"
PIP_CONFIG_FILE=/dev/null "$RUN/venv/bin/python" -I -m pip check >/dev/null || stop "installed dependencies are inconsistent"
if "$RUN/venv/bin/python" -I -c 'import fal_client' 2>/dev/null; then stop "a Fal client is importable"; fi
say "venv: fresh, hash-locked ($(grep -c -- '--hash=' "$RUN/src/requirements-b7.lock") wheels)"

say "== sign-in (native az, approved tenant)"
b7_sign_in

say "== roles (read-only)"
"$AZ" role assignment list --assignee "$OWNER" --scope "$ACCOUNT_ID" --include-inherited -o json \
  > "$EVID/b7-role-assignments.json" || stop "role assignment read failed"
"$AZ" role assignment list --assignee "$OWNER" --all \
  --query "[?starts_with(scope, '$ACCOUNT_ID/')]" -o json > "$EVID/b7-role-assignments-child-scopes.json" \
  || stop "child-scope role assignment read failed"
table_ok=$(b7_table_read_ok)
cread=$(b7_container_read_ok)
grant=$(b7_check_receipt)
say "table read role on VideoJobs (owner, exact scope, unconditional; Reader or Contributor): $table_ok"
say "container metadata read on oneclip-pilot (existing unconditional role, not the window grant): $cread"
say "window grant on oneclip-pilot ($ROLE_NAME; exact ID, role, scope, condition, version): $grant"
[ "$table_ok" = yes ] || stop "no unconditional Storage Table Data Reader or Contributor for the owner on VideoJobs"
case "$cread" in yes*) ;; *) stop "no existing role gives the owner containers/read on oneclip-pilot (needed for the private-container check)";; esac
case "$grant" in
  ok*) left=${grant##* }; [ "$left" -ge 10 ] || stop "window grant has under 10 minutes left"
       WINDOW_DEADLINE=$(set -- $grant; echo "$2")
       [[ "$WINDOW_DEADLINE" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] || stop "window deadline unreadable"
       [ "$(b7_receipt_field id)" = "$CONTAINER_SCOPE/providers/Microsoft.Authorization/roleAssignments/$PLANNED" ] \
         || stop "the active reader grant is not the one this window planned";;
  *) stop "playback needs the active window grant ($grant)";;
esac

say "== playback check (A12, read-only, pinned A10 pilot)"
set +e
(cd "$BACKEND" && env -i HOME="$HOME" PATH=/usr/bin:/bin AZURE_STORAGE_ACCOUNT=sttextvideo1794671698 \
  "$RUN/venv/bin/python" -E -s one_clip_playback_check.py --check-pilot --not-after "$WINDOW_DEADLINE") > "$EVID/b7-playback-result.json"
code=$?
set -e
cat "$EVID/b7-playback-result.json"
say "exit: $code"
exit $code
