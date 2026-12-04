#!/usr/bin/env bash
# R4 A12 (v3, review 8): owner playback check of the settled A10 pilot inside WSL Ubuntu-24.04. READ-ONLY.
# Called only by 0026-r4-a12-playback-window.ps1. Usage:
#   b7-playback.sh prepare <bundle.tar.gz> <bundle-sha256> <evidence-dir> <run-id>
#   b7-playback.sh run <bundle.tar.gz> <bundle-sha256> <evidence-dir> <planned-guid> <run-id>
#   b7-playback.sh discard <run-id>   (L-34: after a failed define/grant, removes only that run's preparation)
# prepare runs BEFORE the temporary grant: runtime, FRESH private bundle extraction, FRESH venv from
#   hash-locked wheels (no cache, no Fal client), sign-in and the existing-role checks (table read on
#   VideoJobs, containers/read on oneclip-pilot); it seals the prepared directory.
# run runs AFTER the grant: it verifies the seal locally, checks that the active READ-ONLY window grant
#   ("R4 B7 pilot blob reader", >=10 min left) is the one THIS window planned -- every Azure CLI call bounded
#   (B7_POST_GRANT_SECONDS in total) -- and runs one_clip_playback_check.py --check-pilot: job row, intent,
#   settlement receipt, private download + hash + one-clip validation, anonymous refusal.
# No Fal key, no render or paid switch, no write call (the storage clients are wrapped read-only).
set -euo pipefail
B7_KIND=reader
. "$(dirname "$0")/b7-common.sh"   # refuses any inherited environment (B7-02)
MODE=${1:-}
if [ "$MODE" = discard ]; then
  [ $# -eq 2 ] || stop "usage: discard run-id"
  b7_lock
  b7_discard_prepared playback "$2"
  exit 0
fi
case "$MODE" in
  prepare) [ $# -eq 5 ] || stop "usage: prepare bundle sha evidence-dir run-id"; RUNID=$5; PLANNED= ;;
  run) [ $# -eq 6 ] || stop "usage: run bundle sha evidence-dir planned-guid run-id"; PLANNED=$5; RUNID=$6
       [[ "$PLANNED" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] || stop "playback needs this window's planned assignment GUID" ;;
  *) stop "usage: prepare bundle sha evidence-dir run-id | run bundle sha evidence-dir planned-guid run-id | discard run-id" ;;
esac
BUNDLE=$2; BUNDLE_SHA=$3; EVID=$4
b7_runid_ok "$RUNID" || stop "run id must be 8 lowercase hex characters"
[[ "$BUNDLE_SHA" =~ ^[0-9a-f]{64}$ ]] || stop "bundle sha256 malformed"
mkdir -p "$EVID"
b7_lock

if [ "$MODE" = run ]; then
  say "== prepared before the grant (local seal check; nothing is installed or signed in now)"
  b7_use_prepared playback "$RUNID" "$BUNDLE_SHA"
  b7_bound_az_after_grant
  say "== window grant (every Azure CLI call bounded to ${B7_POST_GRANT_SECONDS}s in total)"
  grant=$(b7_check_receipt)
  say "window grant on oneclip-pilot ($ROLE_NAME; exact ID, role, scope, condition, version): $grant"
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

say "== bundle (fresh private copy, prepared before the grant)"
b7_prepare_bundle playback "$BUNDLE" "$BUNDLE_SHA" one_clip_playback_check.py

say "== sign-in (native az, approved tenant)"
b7_sign_in

say "== roles (read-only; existing roles only, nothing is granted here)"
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
say "window grant on oneclip-pilot before the grant step: $grant"
[ "$table_ok" = yes ] || stop "no unconditional Storage Table Data Reader or Contributor for the owner on VideoJobs"
case "$cread" in yes*) ;; *) stop "the owner has no effective containers/read on oneclip-pilot from an existing role ($cread; needed for the private-container check)";; esac
[ "$grant" = "no window-owned grant recorded" ] || stop "prepare runs before the grant, but a reader window grant is already recorded ($grant)"
b7_seal_prepared "$RUNID" "$BUNDLE_SHA"
say "exit: 0"
exit 0
