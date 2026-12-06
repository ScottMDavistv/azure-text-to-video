#!/usr/bin/env bash
# Build and smoke-test images locally. No Azure, Fal, registry push or login.
set -euo pipefail
export LC_ALL=C

hold() { printf 'HOLD: %s\n' "$*" >&2; exit 2; }
expected=${1:-}
output=${2:-}
[[ "$expected" =~ ^[0-9a-f]{40}$ ]] || hold 'Exact 40-character source commit required.'
[[ "$output" = /* && ! -e "$output" && ! -L "$output" ]] || hold 'A new absolute output path is required.'
for cmd in docker git python3 tar; do command -v "$cmd" >/dev/null || hold "$cmd is unavailable."; done
[[ -z "${DOCKER_HOST:-}" ]] || hold 'Refusing a Docker host override.'
context=$(docker context inspect --format '{{.Endpoints.docker.Host}}')
[[ "$context" = unix:///* ]] || hold 'Docker must be on a local Unix socket.'
[[ $(docker version --format '{{.Server.Os}}') == linux ]] || hold 'Linux Docker is required.'
docker buildx version >/dev/null
[[ $(git rev-parse HEAD) == "$expected" ]] || hold 'Source commit does not match.'
[[ -z "$(git status --porcelain --untracked-files=no)" ]] || hold 'Tracked source changed.'

umask 077
mkdir -- "$output" || hold 'Could not create the output directory.'
work=$(mktemp -d)
builder="vr43-local-${work##*.}"
created=0
cleanup() {
  if (( created )); then docker buildx rm "$builder" >/dev/null 2>&1 || true; fi
  rm -rf -- "$work"
}
trap cleanup EXIT
# The surrounding scratch path stays private; runtime files retain their
# tracked archive modes so the worker's non-root UID can read the scripts.
git -c tar.umask=0022 archive "$expected" backend scripts | tar --same-permissions -x -C "$work"
docker buildx create --driver docker-container --name "$builder" >/dev/null
created=1

for kind in api worker; do
  recipe=Dockerfile
  if [[ $kind == worker ]]; then recipe=Dockerfile.worker; fi
  tag="video-render-v43-${kind}:${expected:0:12}-${work##*.}"
  docker buildx build --builder "$builder" --platform linux/amd64 \
    --label "org.opencontainers.image.revision=$expected" \
    --provenance=false --sbom=false --file "$work/backend/$recipe" \
    --output "type=oci,compression=gzip,force-compression=true,dest=$output/$kind.oci.tar" \
    --output "type=docker,name=$tag,dest=$output/$kind.docker.tar" "$work/backend"
  python3 "$work/scripts/v43_oci_pin.py" "$output/$kind.oci.tar" "$expected" >"$output/$kind.oci.json" ||
    hold "$kind OCI digest evidence failed."
  docker load -i "$output/$kind.docker.tar" >/dev/null
  id=$(docker image inspect --format '{{.Id}}' "$tag")
  python3 -c 'import json,sys; x=json.load(open(sys.argv[1])); sys.exit(sys.argv[2] not in (x["manifestDigest"],x["configDigest"]))' \
    "$output/$kind.oci.json" "$id" || hold "Loaded $kind image differs from its verified OCI archive."
  if [[ $kind == api ]]; then
    docker run --rm --network none --read-only --tmpfs /tmp -e PYTHONDONTWRITEBYTECODE=1 "$id" \
      python -c 'import main; assert main.app' >"$output/$kind-smoke.txt"
  else
    {
      docker run --rm --network none --read-only --tmpfs /tmp "$id" python worker_runtime.py --check
      docker run --rm --network none --read-only --tmpfs /tmp "$id" \
        python -c 'import synthetic_worker_cli, studio_vault_credentials; from azure.keyvault.secrets import SecretClient'
      docker run --rm --network none --read-only --tmpfs /tmp "$id" ffmpeg -hide_banner -version
    } >"$output/$kind-smoke.txt"
  fi
  # Execute the same alternate command used by the named Azure capture job.
  # An unconfigured capture must not open credentials or start either workload.
  set +e
  docker run --rm --network none --read-only --tmpfs /tmp "$id" \
    /usr/local/bin/python -I -B /app/v43_private_probe/v43_private_entrypoint.py \
    >"$output/$kind-probe-hold.txt" 2>&1
  probe_rc=$?
  set -e
  [[ $probe_rc -eq 2 && $(cat "$output/$kind-probe-hold.txt") == \
    'HOLD: approved private-path capture did not complete' ]] || hold "$kind probe did not hold safely."
  printf '%s\n' "$id" >"$output/$kind-tested-id.txt"
done
[[ $(git rev-parse HEAD) == "$expected" && -z "$(git status --porcelain --untracked-files=no)" ]] || hold 'Source changed during build.'
printf '%s\n' 'PASS: API and worker built and smoked locally by immutable ID. Nothing was pushed.'
