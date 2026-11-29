#!/usr/bin/env bash
# Fetch the pinned base image manifest and config by digest from Docker Hub and
# verify them with verify_base_image.py. Used by build_worker_image_local.sh.
#
#   fetch_base_image.sh <sha256:pin> <private-work-dir> <out-dir>
#
# The anonymous pull token never enters a shell variable, a command argument or
# a trace: Python writes it straight into a mode-600 header file that curl reads
# with -H @file, and tracing is switched off for this script. Only the manifest
# and config JSON are written to <out-dir>.
{ set +x; } 2>/dev/null
set -euo pipefail
PIN=${1:?pin}; WORK=${2:?work dir}; OUT=${3:?out dir}
HERE=$(cd "$(dirname "$0")" && pwd)
REG=${BASE_IMAGE_REGISTRY:-https://registry-1.docker.io/v2/library/python}
AUTH_URL=${BASE_IMAGE_AUTH_URL:-https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/python:pull}
HDR="$WORK/.registry-auth-header"
trap 'rm -f "$HDR"' EXIT
fail() { echo "HOLD_BASE_IMAGE: $*" >&2; exit 2; }

umask 077
curl -fsS --max-time 20 "$AUTH_URL" | python3 -I -c '
import json, os, sys
try:
    token = json.load(sys.stdin).get("token")
except ValueError:
    token = None
if not isinstance(token, str) or not token or any(c in token for c in "\r\n"):
    sys.exit(2)
fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.write(fd, ("Authorization: Bearer " + token + "\n").encode())
os.close(fd)' "$HDR" || fail 'registry token unavailable'

curl -fsS --max-time 30 -H @"$HDR" \
  -H 'Accept: application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json' \
  -o "$WORK/base-manifest.json" "$REG/manifests/$PIN" || fail 'cannot fetch the pinned manifest'
CONFIG_DIGEST=$(python3 -I "$HERE/verify_base_image.py" config-digest "$PIN" "$WORK/base-manifest.json") \
  || fail 'pinned base manifest failed verification'
curl -fsSL --max-time 30 -H @"$HDR" -o "$WORK/base-config.json" "$REG/blobs/$CONFIG_DIGEST" \
  || fail 'cannot fetch the base image config'
rm -f "$HDR"
[[ "$(python3 -I "$HERE/verify_base_image.py" verify "$PIN" "$WORK/base-manifest.json" "$WORK/base-config.json")" == BASE_IMAGE_LINUX_AMD64 ]] \
  || fail 'pinned base image is not a verified linux/amd64 image'
cp "$WORK/base-manifest.json" "$OUT/base-manifest.json"
cp "$WORK/base-config.json" "$OUT/base-config.json"
echo BASE_IMAGE_LINUX_AMD64
