#!/usr/bin/env bash
# Explicit owner-approved local tooling only. Never pushes or authenticates to Azure.
set -euo pipefail
export LC_ALL=C
hold() { printf 'HOLD: %s\n' "$*" >&2; exit 2; }
commit=${1:-}
output=${2:-}
[[ "$commit" =~ ^[0-9a-f]{40}$ ]] || hold 'Exact source commit required.'
[[ "$output" = /* && ! -e "$output" && ! -L "$output" ]] || hold 'A new absolute evidence path is required.'
[[ $(git rev-parse HEAD) == "$commit" && -z "$(git status --porcelain --untracked-files=no)" ]] || hold 'Source drift.'
command -v docker >/dev/null || hold 'Docker is not installed.'
[[ -z "${DOCKER_HOST:-}" && -z "${BUILDX_BUILDER:-}" ]] || hold 'Unexpected Docker override.'
[[ $(docker context inspect --format '{{.Endpoints.docker.Host}}') = unix:///* ]] || hold 'Docker must be local.'
[[ $(docker version --format '{{.Server.Os}}') = linux ]] || hold 'Linux Docker is required.'
umask 077
mkdir "$output"
work=$(mktemp -d)
builder="vr43-publisher-${work##*.}"
made=0
cleanup() {
  if (( made )); then docker buildx rm "$builder" >/dev/null 2>&1 || true; fi
  rm -rf -- "$work"
}
trap cleanup EXIT
git -c tar.umask=0022 archive "$commit" infra/Dockerfile.a18-publisher backend/worker-requirements.lock \
  scripts/v43_publisher_worker.py scripts/v43_oci_pin.py | tar -x -C "$work"
docker buildx create --driver docker-container --name "$builder" >/dev/null
made=1
tag="video-render-a18-publisher:${commit:0:12}-${work##*.}"
docker buildx build --builder "$builder" --platform linux/amd64 --provenance=false --sbom=false \
  --label "org.opencontainers.image.revision=$commit" -f "$work/infra/Dockerfile.a18-publisher" \
  --output "type=oci,compression=gzip,force-compression=true,dest=$output/publisher.oci.tar" \
  --output "type=docker,name=$tag,dest=$output/publisher.docker.tar" "$work"
python3 "$work/scripts/v43_oci_pin.py" "$output/publisher.oci.tar" "$commit" >"$output/publisher.oci.json"
docker load -i "$output/publisher.docker.tar" >/dev/null
id=$(docker image inspect --format '{{.Id}}' "$tag")
python3 -c 'import json,sys; x=json.load(open(sys.argv[1])); sys.exit(sys.argv[2] not in (x["manifestDigest"],x["configDigest"]))' \
  "$output/publisher.oci.json" "$id" || hold 'Docker image and OCI archive differ.'
docker run --rm --network none --read-only --tmpfs /tmp "$id" --self-test >"$output/publisher-smoke.txt"
printf '%s\n' "$id" >"$output/publisher-tested-id.txt"
[[ $(git rev-parse HEAD) == "$commit" && -z "$(git status --porcelain --untracked-files=no)" ]] || hold 'Source drift.'
printf '%s\n' 'PASS: publisher built and smoked locally; no Azure action or push.'
