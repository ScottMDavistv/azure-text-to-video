#!/usr/bin/env bash
# Build the worker image LOCALLY from an exact source SHA and smoke-test it.
# Pushes nothing. Uses no Azure command and no credentials.
#
# Usage (repository root, clean checkout of the commit to build):
#   bash scripts/build_worker_image_local.sh <expected-40-char-source-sha> [out-dir]
#
# Verifies the three committed pins in backend/Dockerfile.worker (python:3.12-slim-bookworm
# linux/amd64 manifest digest, one Debian snapshot, the exact ffmpeg version in it)
# against the registry and the snapshot, HOLDing on drift, checks them, builds linux/amd64 OCI output with
# provenance and SBOM, runs the worker smoke test inside the image with no network
# as UID 10001 on a read-only filesystem, and confirms the tested image is the
# built one. Writes summary.json in the output directory.
set -euo pipefail

EXPECTED_SHA=${1:?expected source SHA required}
OUT=${2:-/tmp/worker-build-${EXPECTED_SHA:0:12}}
BASE_REF='python:3.12-slim-bookworm'
SNAPSHOT='20261127T000000Z'
BUILDER='vr-a4-builder'
TAG="vr-worker-a4:${EXPECTED_SHA:0:12}"

hold() { echo "HOLD: $*" >&2; docker buildx rm "$BUILDER" >/dev/null 2>&1 || true; exit 1; }
step() { printf '\n== %s\n' "$*"; }

step '1. Preflight'
for tool in docker git python3 tar curl; do command -v "$tool" >/dev/null || hold "$tool not found"; done
[[ "$(docker version --format '{{.Server.Os}}' 2>/dev/null)" == linux ]] || hold 'Docker engine not running (linux)'
docker buildx version >/dev/null || hold 'docker buildx not available'
curl -sSfI --max-time 20 'https://files.pythonhosted.org/packages/5b/db/325c6d7312d2200251c52323878281045aaffcb5586612296484e4280eaa/azure_core-1.41.0-py3-none-any.whl' >/dev/null \
  || hold 'HTTPS to files.pythonhosted.org fails from this machine'
echo "Docker $(docker version --format '{{.Server.Version}}'), $(docker buildx version)"

step '2. Exact source'
[[ -z "$(git status --porcelain --untracked-files=no)" ]] || hold 'working tree has tracked changes'
HEAD_SHA=$(git rev-parse HEAD)
[[ "$HEAD_SHA" == "$EXPECTED_SHA" ]] || hold "source is $HEAD_SHA, expected $EXPECTED_SHA"
echo "Source $HEAD_SHA"
rm -rf "$OUT"; mkdir -p "$OUT"
WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
git archive "$HEAD_SHA" backend scripts | tar -x -C "$WORK"

step '3. Verify committed pins'
# The pins live in backend/Dockerfile.worker (committed, reviewed). This step only
# re-derives them from the registry and the snapshot and HOLDs on any drift; it
# never rewrites the recipe.
DF="$WORK/backend/Dockerfile.worker"
AMD64_DIGEST=$(sed -n 's|^FROM python:3\.12-slim-bookworm@\(sha256:[0-9a-f]\{64\}\)$|\1|p' "$DF")
PIN_SNAPSHOT=$(grep -o 'snapshot.debian.org/archive/debian/[0-9TZ]*' "$DF" | head -1 | sed 's|.*/||')
PIN_FFMPEG=$(grep -o 'ffmpeg=[^ ]*' "$DF" | sed 's|ffmpeg=||')
[[ -n "$AMD64_DIGEST" && "$PIN_SNAPSHOT" == "$SNAPSHOT" && -n "$PIN_FFMPEG" ]] || hold 'committed pins missing or unexpected'
# Fetch the exact manifest and config bytes by digest from Docker Hub and verify
# them offline: manifest hash == pin, single image manifest, config hash bound by
# the manifest, config reports linux/amd64 (scripts/verify_base_image.py).
REG='https://registry-1.docker.io/v2/library/python'
HUB_TOKEN=$(curl -fsS --max-time 20 'https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/python:pull' \
  | python3 -c 'import json,sys; t=json.load(sys.stdin).get("token"); print(t if isinstance(t,str) and t else "")') || hold 'registry token unavailable'
[[ -n "$HUB_TOKEN" ]] || hold 'registry token unavailable'
curl -fsS --max-time 30 -H "Authorization: Bearer $HUB_TOKEN" \
  -H 'Accept: application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json' \
  -o "$WORK/base-manifest.json" "$REG/manifests/$AMD64_DIGEST" || hold "cannot fetch $BASE_REF@$AMD64_DIGEST"
CONFIG_DIGEST=$(python3 "$WORK/scripts/verify_base_image.py" config-digest "$AMD64_DIGEST" "$WORK/base-manifest.json") \
  || hold 'pinned base manifest failed verification'
curl -fsSL --max-time 30 -H "Authorization: Bearer $HUB_TOKEN" -o "$WORK/base-config.json" "$REG/blobs/$CONFIG_DIGEST" \
  || hold "cannot fetch base image config $CONFIG_DIGEST"
unset HUB_TOKEN
[[ "$(python3 "$WORK/scripts/verify_base_image.py" verify "$AMD64_DIGEST" "$WORK/base-manifest.json" "$WORK/base-config.json")" == BASE_IMAGE_LINUX_AMD64 ]] \
  || hold 'pinned base image is not a verified linux/amd64 image'
cp "$WORK/base-manifest.json" "$OUT/base-manifest.json"; cp "$WORK/base-config.json" "$OUT/base-config.json"
INDEX_DIGEST='not-used:build-pins-the-linux-amd64-manifest'
echo "Base $BASE_REF@$AMD64_DIGEST (committed pin; manifest and config hashes verified; linux/amd64)"
PROBE="printf 'deb [check-valid-until=no] http://snapshot.debian.org/archive/debian/$SNAPSHOT bookworm main\ndeb [check-valid-until=no] http://snapshot.debian.org/archive/debian-security/$SNAPSHOT bookworm-security main\n' > /etc/apt/sources.list && rm -f /etc/apt/sources.list.d/debian.sources && apt-get update -qq >/dev/null && apt-cache policy ffmpeg"
FFMPEG=$(docker run --rm --platform linux/amd64 "$BASE_REF@$AMD64_DIGEST" sh -c "$PROBE" | sed -n 's/^ *Candidate: *//p')
[[ "$FFMPEG" == "$PIN_FFMPEG" ]] || hold "snapshot $SNAPSHOT offers ffmpeg '$FFMPEG', pinned '$PIN_FFMPEG'"
echo "Debian snapshot $SNAPSHOT, ffmpeg $FFMPEG (matches pin)"
CHECK=$(python3 "$WORK/scripts/check_worker_build_inputs.py" "$DF" || true)
[[ "$CHECK" == WORKER_BUILD_INPUTS_PINNED ]] || hold "input checker: $CHECK"
cp "$DF" "$OUT/Dockerfile.worker.resolved"
docker build --check -f "$DF" "$WORK/backend" >/dev/null || hold 'docker build --check reported problems'
echo "$CHECK; docker build --check clean"

step '4. Build (local only, no push)'
EPOCH=$(git log -1 --format=%ct "$HEAD_SHA")
docker buildx rm "$BUILDER" >/dev/null 2>&1 || true
docker buildx create --name "$BUILDER" --driver docker-container >/dev/null
common=(--builder "$BUILDER" --platform linux/amd64 --build-arg "SOURCE_DATE_EPOCH=$EPOCH"
        --label "org.opencontainers.image.revision=$HEAD_SHA" -f "$DF" "$WORK/backend")
docker buildx build "${common[@]}" --provenance=mode=max --sbom=true \
  --metadata-file "$OUT/build-metadata.json" --output "type=oci,dest=$OUT/worker.oci.tar" || hold 'OCI build failed'
docker buildx build "${common[@]}" --output "type=docker,name=$TAG,dest=$OUT/worker.docker.tar" || hold 'image build for smoke test failed'
docker load -i "$OUT/worker.docker.tar" >/dev/null
docker buildx rm "$BUILDER" >/dev/null
mkdir "$WORK/oci" && tar -xf "$OUT/worker.oci.tar" -C "$WORK/oci"
IMAGE_JSON=$(python3 -I - "$WORK/oci" <<'EOF'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
blob = lambda d: json.loads((root / 'blobs/sha256' / d.split(':')[1]).read_text())
top = json.loads((root / 'index.json').read_text())['manifests'][0]
inner = blob(top['digest'])
images = [m for m in inner['manifests'] if m.get('platform', {}).get('architecture') == 'amd64']
att = [m for m in inner['manifests'] if m.get('annotations', {}).get('vnd.docker.reference.type') == 'attestation-manifest']
if len(images) != 1 or not att:
    sys.exit('OCI output lacks one amd64 image or its attestations')
print(json.dumps({'index_digest': top['digest'], 'linux_amd64_manifest_digest': images[0]['digest'],
                  'config_digest': blob(images[0]['digest'])['config']['digest'],
                  'attestation_predicates': [l.get('annotations', {}).get('in-toto.io/predicate-type')
                                             for l in blob(att[0]['digest'])['layers']]}))
EOF
) || hold 'OCI output lacks one amd64 image or its attestations'
CONFIG=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["config_digest"])' "$IMAGE_JSON")
MANIFEST=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["linux_amd64_manifest_digest"])' "$IMAGE_JSON")
LOADED=$(docker image inspect --format '{{.Id}}' "$TAG")
# Classic image store reports the config digest; the containerd store reports the
# image manifest digest. Either must equal this exact OCI image.
[[ "$LOADED" == "$CONFIG" || "$LOADED" == "$MANIFEST" ]] \
  || hold "smoke-test image $LOADED is neither OCI manifest $MANIFEST nor config $CONFIG"
echo "$IMAGE_JSON"

step '5. Smoke test inside the image (no network, UID 10001, read-only)'
FACTS=$(docker run --rm --network none --read-only --tmpfs /tmp "$TAG" sh -c 'id -u; ffmpeg -hide_banner -version | head -n1; python --version')
echo "$FACTS"
[[ "$(head -n1 <<<"$FACTS")" == 10001 ]] || hold 'image does not run as UID 10001 by default'
docker run --rm --network none --user 10001:10001 --read-only --tmpfs /tmp \
  -v "$WORK/scripts:/smoke:ro" "$TAG" python -I /smoke/worker_local_smoke.py /app /usr/local/bin/python \
  > "$OUT/smoke-result.json" || { cat "$OUT/smoke-result.json"; hold 'smoke test failed inside the image'; }
cat "$OUT/smoke-result.json"

python3 - "$OUT" "$HEAD_SHA" "$EPOCH" "$INDEX_DIGEST" "$AMD64_DIGEST" "$SNAPSHOT" "$FFMPEG" "$IMAGE_JSON" "$FACTS" <<'EOF'
import hashlib, json, sys
from pathlib import Path
out, sha, epoch, index, amd64, snap, ffmpeg, image, facts = sys.argv[1:]
h = lambda p: hashlib.sha256((Path(out) / p).read_bytes()).hexdigest()
summary = {'result': 'BUILT_AND_SMOKED_LOCALLY_NOT_PUSHED', 'pushed': False, 'source_sha': sha,
           'source_date_epoch': int(epoch),
           'base': {'ref': 'python:3.12-slim-bookworm', 'index_digest': index, 'linux_amd64_digest': amd64},
           'debian_snapshot': snap, 'ffmpeg_version': ffmpeg,
           'resolved_dockerfile_sha256': h('Dockerfile.worker.resolved'),
           'image': dict(json.loads(image), oci_tar_sha256=h('worker.oci.tar')),
           'image_facts': facts.splitlines(),
           'smoke': json.loads((Path(out) / 'smoke-result.json').read_text())}
(Path(out) / 'summary.json').write_text(json.dumps(summary, indent=1))
print(json.dumps(summary, indent=1))
EOF
printf '\nDone. Nothing was pushed. Output: %s\n' "$OUT"
