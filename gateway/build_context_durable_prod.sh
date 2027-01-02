#!/usr/bin/env bash
# Assemble the Production durable owner Studio build context (5.1) offline. Network: the npm registry for
# `npm ci` (lockfile-pinned, scripts ignored) and PyPI for `pip download` (hash-pinned wheels only).
# Does not build or publish an image.
#   usage: gateway/build_context_durable_prod.sh <output-dir> [pilot]   (run from the repository root; needs python3.12)
#   5.2.2: "pilot" builds the owner pilot Studio: server quotes and the long-video download ON
#   (the gateway still relays them only with STUDIO_ENABLE_LONG_VIDEO_QUOTES / _EXPORT=true on the app).
#   Without it the flags are exactly the 5.1 build's.
#   R184: "r184" is the pilot build plus VITE_ENABLE_R184_LEDGER=true (ledger preview and owner sign-in approve;
#   the gateway relays them only with STUDIO_ENABLE_R184_LEDGER=true on the app) and, since 12-22,
#   VITE_ENABLE_R184_SETUP=true (the owner's Ledger setup page; relayed only with STUDIO_ENABLE_R184_SETUP=true).
#   5.4: "r54" is the r184 build plus VITE_ENABLE_STUDIO_PAGES=true and VITE_ENABLE_FILM_VERSIONS=true (Studio's pages, and
#   versions of finished videos; the gateway relays those only with STUDIO_ENABLE_FILM_VERSIONS=true on the app).
#   5.5 (R205): "r55" is the r54 build plus VITE_ENABLE_FAL_KEYS=true (the Fal keys page; the gateway relays it only with
#   STUDIO_ENABLE_FAL_KEYS=true, and the API answers it only with STUDIO_FAL_KEYS=1), and plus
#   VITE_ENABLE_MONEY_APART=true (R188: held, booked and billed of each shot; STUDIO_ENABLE_MONEY_APART=true, STUDIO_MONEY_APART=1)
#   and VITE_ENABLE_WORK_IDS=true (R242: one lasting ID for each job; STUDIO_ENABLE_WORK_IDS=true, STUDIO_WORK_IDS=1).
set -euo pipefail
fal_keys=false
out=${1:?output directory required}
case "${2:-}" in
  "") quotes=false; export_video=false; ledger=false; setup=false; pages=false ;;
  pilot) quotes=true; export_video=true; ledger=false; setup=false; pages=false ;;
  r184) quotes=true; export_video=true; ledger=true; setup=true; pages=false ;;
  r54) quotes=true; export_video=true; ledger=true; setup=true; pages=true ;;
  r55) quotes=true; export_video=true; ledger=true; setup=true; pages=true; fal_keys=true ;;
  *) echo "refusing: second argument must be empty, 'pilot', 'r184', 'r54' or 'r55'" >&2; exit 2 ;;
esac
[ ! -e "$out" ] || { echo "refusing: $out exists" >&2; exit 2; }
root=$(git rev-parse --show-toplevel)
cd "$root/frontend"
npm ci --ignore-scripts --no-audit --no-fund >/dev/null
# Public build-time values only. Same-origin API; one-clip off. 5.1: the long-video DRAFT composer is on;
# server quotes, the fixture model and billing cards are OFF (the gateway also refuses quote writes unless
# STUDIO_ENABLE_LONG_VIDEO_QUOTES=true is set on the app, which this release does not do).
VITE_ENTRA_SPA_CLIENT_ID=6d5e9e96-8be6-445c-9176-3b67d020612c \
VITE_ENABLE_AUTHENTICATED_JOURNEY=true \
VITE_ENABLE_STUDIO_PROJECT_PICKER=true \
VITE_VIDEO_API_ORIGIN= \
VITE_VIDEO_PROJECT_ID= \
VITE_ENABLE_LOCAL_STUDIO_ONE_CLIP=false \
VITE_ENABLE_LONG_VIDEO_DRAFT=true \
VITE_ENABLE_LONG_VIDEO_MODEL_QUOTES=$quotes \
VITE_ENABLE_LONG_VIDEO_EXPORT=$export_video \
VITE_ENABLE_R184_LEDGER=$ledger \
VITE_ENABLE_R184_SETUP=$setup \
VITE_ENABLE_FAL_KEYS=$fal_keys VITE_ENABLE_MONEY_APART=$fal_keys VITE_ENABLE_WORK_IDS=$fal_keys \
VITE_ENABLE_STUDIO_PAGES=$pages \
VITE_ENABLE_FILM_VERSIONS=$pages \
VITE_ENABLE_LONG_VIDEO_FIXTURE_MODEL=false \
VITE_ENABLE_STUDIO_BILLING_READS=false \
VITE_STUDIO_BILLING_ENV= \
VITE_C1_SHA= VITE_C1_DIRTY= \
  npm run build >/dev/null
mkdir -p "$out/wheels"
cp "$root/gateway/Dockerfile.durable-wheelhouse" "$out/Dockerfile"
cp "$root/gateway/requirements.txt" "$out/"
cp -r "$root/gateway/studio_owner_gateway" "$root/gateway/studio_durable_gateway" "$out/"
find "$out" -name __pycache__ -prune -exec rm -rf {} +
cp -r "$root/frontend/dist" "$out/static"
python3.12 -m pip download --quiet --no-deps --require-hashes --only-binary=:all: \
  --platform manylinux_2_34_x86_64 --platform manylinux_2_28_x86_64 --platform manylinux_2_17_x86_64 --platform manylinux2014_x86_64 --platform any --python-version 3.12 --implementation cp \
  -r "$root/gateway/requirements.txt" -d "$out/wheels"
cd "$out"
find . -type f ! -name MANIFEST.sha256 -print0 | LC_ALL=C sort -z | xargs -0 sha256sum > MANIFEST.sha256
tar --sort=name --mtime='2026-12-13 00:00:00Z' --owner=0 --group=0 --numeric-owner \
    -cf ../"$(basename "$out")".tar .
echo "context: $out"; sha256sum ../"$(basename "$out")".tar
