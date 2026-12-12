#!/usr/bin/env bash
# Build the two pinned linux/amd64 images. Smoke-test only local images and loopback.
# This does not push, deploy, pass credentials or call hosted services.
set -euo pipefail
usage() { echo "Usage: $0 <unpacked-source-root> <evidence-directory> <12-char-candidate-prefix>" >&2; exit 64; }
[[ $# == 3 && "$3" =~ ^[0-9a-f]{12}$ ]] || usage
src="$(cd "$1" && pwd)"
out="$2"
pin="$3"
mkdir -p "$out"
out="$(cd "$out" && pwd)"
offline_wheels=()
context="$src/backend"
if [[ -n "${V501_WHEELHOUSE:-}${V501_WHEELHOUSE_SHA256:-}" ]]; then
    [[ -f "${V501_WHEELHOUSE:-}" && "${V501_WHEELHOUSE_SHA256:-}" =~ ^[0-9a-f]{64}$ ]] || usage
    printf '%s  %s\n' "$V501_WHEELHOUSE_SHA256" "$V501_WHEELHOUSE" | sha256sum --check --strict
    context="$out/build-context"
    mkdir "$context"
    cp -a "$src/backend/." "$context/"
    cp -- "$V501_WHEELHOUSE" "$context/v501_wheelhouse.tar"
    offline_wheels=(--build-arg "V501_WHEELHOUSE_SHA256=$V501_WHEELHOUSE_SHA256")
fi
export DOCKER_CONFIG="$out/docker-config"
mkdir -p "$DOCKER_CONFIG"
api="video-render-v501-api:local-$pin"
worker="video-render-v501-worker:local-$pin"
cid=""
cleanup() { if [[ -n "$cid" ]]; then docker rm -f "$cid" >/dev/null 2>&1 || true; fi; }
trap cleanup EXIT

docker version --format '{{.Server.Os}}/{{.Server.Arch}}' | tee "$out/docker-platform.txt"
grep -qx 'linux/amd64' "$out/docker-platform.txt"

build() {
    local role="$1" image="$2" recipe="$3"
    docker build "${offline_wheels[@]}" --platform linux/amd64 --iidfile "$out/$role.iid" -f "$context/$recipe" -t "$image" "$context" \
        2>&1 | tee "$out/$role-build.log"
    docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' "$image" \
        | tee "$out/$role-image.txt"
    grep -q '^sha256:.* linux/amd64$' "$out/$role-image.txt"
    [[ "$(cut -d ' ' -f1 "$out/$role-image.txt")" == "$(cat "$out/$role.iid")" ]]
}

smoke_api() {
    cid="$(docker run --pull never --detach --network none "$api" \
        uvicorn main:app --host 0.0.0.0 --port 8000 --no-access-log)"
    docker exec -i "$cid" python - <<'PY'
import http.client
import json
from pathlib import Path
import time

for _ in range(60):
    try:
        c = http.client.HTTPConnection("127.0.0.1", 8000, timeout=2)
        c.request("GET", "/health")
        r = c.getresponse()
        status, health = r.status, json.loads(r.read())
        c.close()
        break
    except OSError:
        time.sleep(0.5)
else:
    raise AssertionError("API did not start")
assert status == 200 and health["status"] == "healthy"
path = ("/projects/00000000-0000-0000-0000-000000000001/long-video/quotes/"
        "00000000-0000-0000-0000-000000000002")
for method, operation in (("GET", "/export"), ("POST", "/approve")):
    c = http.client.HTTPConnection("127.0.0.1", 8000, timeout=5)
    c.request(method, path + operation)
    assert c.getresponse().status == 404, operation
    c.close()
assert not Path("/tmp/v501-wheels").exists() and not Path("/app/v501_wheelhouse.tar").exists()
assert not any(Path("/app", n + ".py").exists() for n in (
    "long_video_client", "long_video_dev_identity", "long_video_stack_setup", "long_video_worker"))
print("PASS: API starts, /health 200, dark approve/export 404, operator and worker code absent")
PY
    docker rm -f "$cid" >/dev/null
    cid=""
    local code
    code=0
    docker run --pull never --rm --network none \
        -e ENABLE_V50_LONG_VIDEO_EXPORT=true \
        -e ENABLE_V50_LONG_VIDEO_QUOTES=true \
        -e ENABLE_V50_LONG_VIDEO_RESERVATIONS=true \
        "$api" uvicorn main:app --no-access-log >"$out/api-invalid-start.log" 2>&1 || code=$?
    [[ $code -ne 0 ]]
    grep -q 'export_configuration_invalid' "$out/api-invalid-start.log"
    echo "PASS: invalid export config refuses startup"
    docker run --pull never --rm --network none -i "$api" python - \
        <"$src/scripts/v501_dev_quote_smoke.py" | tee "$out/api-dev-quote-smoke.log"
}

smoke_worker() {
    local role code expected
    for role in worker settlement assembly; do
        code=0
        docker run --pull never --rm --network none "$worker" \
            python long_video_worker.py --role "$role" --run >"$out/$role-disabled.json" || code=$?
        [[ $code == 2 ]]
        grep -q '"reason": "long_video_disabled"' "$out/$role-disabled.json"
        local provider=(-e V50_LONG_VIDEO_PROVIDER=synthetic)
        expected=synthetic
        if [[ "$role" == assembly ]]; then provider=(); expected=no_provider; fi
        docker run --pull never --rm --network none \
            -e ENABLE_V50_LONG_VIDEO_QUOTES=true -e ENABLE_V50_LONG_VIDEO_RESERVATIONS=true \
            -e "ENABLE_V50_LONG_VIDEO_${role^^}=true" -e "V50_LONG_VIDEO_ROLE=$role" \
            -e AZURE_STORAGE_ACCOUNT=lvfixture501 -e AZURE_JOBS_TABLE=VideoJobs \
            -e V50_LONG_VIDEO_SOURCE_TABLE=LongVideoSources \
            -e V50_LONG_VIDEO_CONTAINER=long-video-private \
            -e AZURE_CLIENT_ID=00000000-0000-0000-0000-00000000a001 \
            -e V50_LONG_VIDEO_PROJECT_ID=00000000-0000-0000-0000-000000000001 \
            -e V50_LONG_VIDEO_QUOTE_ID=00000000-0000-0000-0000-000000000002 \
            -e V50_LONG_VIDEO_OWNER_ID=00000000-0000-0000-0000-000000000003 \
            -e V50_LONG_VIDEO_QUOTE_DIGEST=cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc \
            "${provider[@]}" "$worker" python long_video_worker.py --role "$role" --check \
            | tee "$out/$role-check.json"
        grep -q "\"reason\": \"$expected\"" "$out/$role-check.json"
        grep -q '"state": "configuration_ok"' "$out/$role-check.json"
        echo "PASS: $role refuses disabled run and accepts synthetic configuration-only check"
    done
    docker run --pull never --rm --network none "$worker" sh -ec '
        test "$(id -u)" = 10001
        test ! -e /tmp/v501-wheels && test ! -e /app/v501_wheelhouse.tar
        for mod in long_video_client long_video_dev_identity long_video_stack_setup; do
            test ! -e "/app/$mod.py"
        done
        test "$(dpkg-query -W -f="\${Version}" ffmpeg)" = 7:5.1.9-0+deb12u1
        ffmpeg -nostdin -hide_banner -loglevel error -f lavfi -i color=c=blue:s=64x64:r=24 \
            -t 1 -an -c:v libx264 /tmp/v501-smoke.mp4
        test "$(ffprobe -v error -select_streams v:0 -show_entries stream=codec_name \
            -of default=noprint_wrappers=1:nokey=1 /tmp/v501-smoke.mp4)" = h264
    '
    echo "PASS: worker runs as uid 10001, operator code absent, and pinned FFmpeg encodes H.264"
    docker run --pull never --rm --network none -i "$worker" python - \
        <"$src/scripts/v501_assembly_smoke.py" | tee "$out/worker-assembly-smoke.log"
}

api_status=0
worker_status=0
# Isolate failures: a blocked base pull must not prevent the other build attempt.
( set -e; trap cleanup EXIT; build api "$api" Dockerfile; smoke_api ) >"$out/api-summary.log" 2>&1 &
api_task=$!
wait "$api_task" || api_status=$?
cat "$out/api-summary.log"
( set -e; build worker "$worker" Dockerfile.worker; smoke_worker ) >"$out/worker-summary.log" 2>&1 &
worker_task=$!
wait "$worker_task" || worker_status=$?
cat "$out/worker-summary.log"
printf 'api_exit=%s worker_exit=%s\n' "$api_status" "$worker_status" | tee "$out/result.txt"
[[ "$api_status" == 0 && "$worker_status" == 0 ]]
