#!/usr/bin/env bash
# Assemble the Production durable owner Studio build context (5.1) offline. Network: the npm registry for
# `npm ci` (lockfile-pinned, scripts ignored) and PyPI for `pip download` (hash-pinned wheels only).
# Does not build or publish an image.
#   usage: gateway/build_context_durable_prod.sh <output-dir>   (run from the repository root; needs python3.12)
set -euo pipefail
out=${1:?output directory required}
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
VITE_ENABLE_LONG_VIDEO_MODEL_QUOTES=false \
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
