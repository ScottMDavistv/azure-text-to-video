#!/usr/bin/env bash
# Assemble the gateway image build context offline. No network beyond the
# npm registry for `npm ci` (lockfile-pinned, scripts ignored). Does not build
# or publish an image.
#   usage: gateway/build_context.sh <output-dir>   (run from the repository root)
set -euo pipefail
out=${1:?output directory required}
[ ! -e "$out" ] || { echo "refusing: $out exists" >&2; exit 2; }
root=$(git rev-parse --show-toplevel)
cd "$root/frontend"
npm ci --ignore-scripts --no-audit --no-fund >/dev/null
# Public build-time values only (no secrets). Same-origin API; no one-clip lane.
VITE_ENTRA_SPA_CLIENT_ID=6d5e9e96-8be6-445c-9176-3b67d020612c \
VITE_ENABLE_AUTHENTICATED_JOURNEY=true \
VITE_ENABLE_STUDIO_PROJECT_PICKER=true \
VITE_VIDEO_API_ORIGIN= \
VITE_VIDEO_PROJECT_ID= \
VITE_ENABLE_LOCAL_STUDIO_ONE_CLIP=false \
VITE_C1_SHA= VITE_C1_DIRTY= \
  npm run build >/dev/null
mkdir -p "$out"
cp "$root/gateway/Dockerfile" "$root/gateway/requirements.txt" "$out/"
cp -r "$root/gateway/studio_owner_gateway" "$out/"
find "$out/studio_owner_gateway" -name __pycache__ -prune -exec rm -rf {} +
cp -r "$root/frontend/dist" "$out/static"
cd "$out"
find . -type f ! -name MANIFEST.sha256 -print0 | LC_ALL=C sort -z | xargs -0 sha256sum > MANIFEST.sha256
# Deterministic tarball of the context for hashing and transfer.
tar --sort=name --mtime='2026-12-07 00:00:00Z' --owner=0 --group=0 --numeric-owner \
    -cf ../"$(basename "$out")".tar .
echo "context: $out"; sha256sum ../"$(basename "$out")".tar
