#!/usr/bin/env bash
# Fetch the pinned base image manifest and config by digest from Docker Hub and
# verify them with verify_base_image.py. Used by build_worker_image_local.sh.
#
#   fetch_base_image.sh <sha256:pin> <private-work-dir> <out-dir>
#
# The anonymous pull token never enters a shell variable, a command argument, a
# trace or any file: it reaches curl only through an anonymous pipe (-H @<(...)).
# Tracing is switched off for this script; curl runs with -q (no .curlrc). Only the
# manifest and config JSON are written to <out-dir>.
{ set +x; } 2>/dev/null
set -euo pipefail
PIN=${1:?pin}; WORK=${2:?work dir}; OUT=${3:?out dir}
HERE=$(cd "$(dirname "$0")" && pwd)
REG=${BASE_IMAGE_REGISTRY:-https://registry-1.docker.io/v2/library/python}
AUTH_URL=${BASE_IMAGE_AUTH_URL:-https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/python:pull}
fail() { echo "HOLD_BASE_IMAGE: $*" >&2; exit 2; }

# The auth header travels only through an anonymous pipe (process substitution):
# the anonymous token goes from the token response straight to curl's -H @/dev/fd/N,
# never into a variable, argument, trace or file. Every curl starts with -q so no
# user .curlrc can add tracing, and a fresh token is fetched per request.
auth_header() {
  curl -q -fsS --max-time 20 "$AUTH_URL" | python3 -I -c '
import json, sys
try:
    token = json.load(sys.stdin).get("token")
except ValueError:
    token = None
if not isinstance(token, str) or not token or any(c in token for c in "\r\n"):
    sys.exit(2)
sys.stdout.write("Authorization: Bearer " + token + "\n")'
}

umask 077
curl -q -fsS --max-time 30 -H @<(auth_header) \
  -H 'Accept: application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json' \
  -o "$WORK/base-manifest.json" "$REG/manifests/$PIN" || fail 'cannot fetch the pinned manifest'
CONFIG_DIGEST=$(python3 -I "$HERE/verify_base_image.py" config-digest "$PIN" "$WORK/base-manifest.json") \
  || fail 'pinned base manifest failed verification'
curl -q -fsSL --max-time 30 -H @<(auth_header) -o "$WORK/base-config.json" "$REG/blobs/$CONFIG_DIGEST" \
  || fail 'cannot fetch the base image config'
[[ "$(python3 -I "$HERE/verify_base_image.py" verify "$PIN" "$WORK/base-manifest.json" "$WORK/base-config.json")" == BASE_IMAGE_LINUX_AMD64 ]] \
  || fail 'pinned base image is not a verified linux/amd64 image'
cp "$WORK/base-manifest.json" "$OUT/base-manifest.json"
cp "$WORK/base-config.json" "$OUT/base-config.json"
echo BASE_IMAGE_LINUX_AMD64
