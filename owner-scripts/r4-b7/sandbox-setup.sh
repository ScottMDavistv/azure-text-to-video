#!/usr/bin/env bash
# Rebuilds the OFFLINE test sandbox for test-runners.sh in a fresh Claude cloud session (Linux, root).
# NEVER run this on Scott's PC or any machine with a real Azure CLI: it REPLACES /usr/bin/az with a fake.
#
#   bash owner-scripts/r4-b7/sandbox-setup.sh <repo-root> <path-to-A10-mp4>
#
# Then:  mkdir -p /home/claude/b7 && cp owner-scripts/r4-b7/{b7-common.sh,b7-role.sh,b7-wsl.sh,test-runners.sh,fake-arm-for-tests.py} /home/claude/b7/
#        python3 owner-scripts/r4-b7/mkbundle.py <repo> <backend-commit> owner-scripts/r4-b7/requirements-b7.lock /home/claude/b7/r4-b7-backend-<commit>.tar.gz
#        (test-runners.sh expects the e83bade bundle as $B and the settle bundle named in its B2= line)
#        bash /home/claude/b7/test-runners.sh        # prints PASS/FAIL per case, exits nonzero on any failure
#
# The A10 clip (sha256 a9ab75e4...d88f, 979,963 bytes) is NOT in git: stage it from Scott's PC
# (C:\Users\scott\azure-text-to-video\pilot-output\r3-a10-paid-bedab896.mp4) and pass its path.
set -euo pipefail
REPO=${1:?repo root}; CLIP=${2:?A10 clip path}
HERE=$REPO/owner-scripts/r4-b7
[ "$(id -u)" = 0 ] || { echo "run as root (cloud sandbox only)"; exit 1; }
[ "$(sha256sum "$CLIP" | cut -d' ' -f1)" = a9ab75e4b8f2df079b2f1f05bb3f32da8f66e9454ef45027b305b721d3a9d88f ] || { echo "not the A10 clip"; exit 1; }

# Tools the runners require (Ubuntu 24.04 equivalents of Scott's WSL): python3.12, ffmpeg, flock, script.
command -v python3.12 >/dev/null || { echo "python3.12 required at /usr/bin/python3.12"; exit 1; }
command -v ffmpeg >/dev/null || apt-get install -y -qq ffmpeg >/dev/null
command -v script >/dev/null && command -v flock >/dev/null || apt-get install -y -qq util-linux bsdutils >/dev/null

# Dedicated non-root test user whose home is inside the sandbox state folder.
mkdir -p /tmp/b7w/home; chmod 777 /tmp/b7w
id b7test >/dev/null 2>&1 || useradd -d /tmp/b7w/home -M -s /bin/bash b7test
chown b7test /tmp/b7w/home

# Fake Azure CLI (stateful; faults via /tmp/b7w/faults). Replaces /usr/bin/az in THIS sandbox only.
install -m 0755 "$HERE/fake-az-for-tests.py" /usr/bin/az
cp "$HERE/fake-az-for-tests.py" /tmp/b7w/az

# Test CA + server certificate for the local HTTPS stand-in of management.azure.com.
mkdir -p /tmp/b7tls && cd /tmp/b7tls
if [ ! -f srv.crt ]; then
  openssl req -x509 -newkey rsa:2048 -nodes -keyout ca.key -out ca.crt -days 30 -subj "/CN=B7 test CA" 2>/dev/null
  openssl req -newkey rsa:2048 -nodes -keyout srv.key -out srv.csr -subj "/CN=management.azure.com" 2>/dev/null
  printf 'subjectAltName=DNS:management.azure.com\n' > ext.cnf
  openssl x509 -req -in srv.csr -CA ca.crt -CAkey ca.key -CAcreateserial -out srv.crt -days 30 -extfile ext.cnf 2>/dev/null
fi
cp ca.crt /usr/local/share/ca-certificates/b7-test-ca.crt && update-ca-certificates >/dev/null 2>&1
# (test-runners.sh itself adds the hosts entry and starts fake-arm-for-tests.py on 127.0.0.1:443.)

# The clip where test-runners.sh expects it.
mkdir -p /home/claude/a10clip && cp "$CLIP" /home/claude/a10clip/r3-a10-paid-bedab896.mp4
echo "sandbox ready: b7test user, fake az, test CA, A10 clip"
