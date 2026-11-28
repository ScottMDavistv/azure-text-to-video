"""Refuse a worker recipe whose inputs are not fully pinned. Offline; reads files only."""
import re
import sys
from pathlib import Path

FROM = re.compile(r'^FROM python:3\.12(\.\d+)?-slim-bookworm@sha256:[0-9a-f]{64}$')
SNAPSHOT = re.compile(r'snapshot\.debian\.org/archive/debian(-security)?/(\d{8}T\d{6}Z) ')
FFMPEG = re.compile(r'ffmpeg=([0-9][A-Za-z0-9.+~:-]*)')
HASHED = re.compile(r'^([a-z0-9][a-z0-9._-]*)==([0-9][A-Za-z0-9.+!-]*) \\$')


def problems(dockerfile, lock):
    text = dockerfile.read_text()
    out = []
    if 'UNRESOLVED' in text:
        out.append('unresolved placeholder present')
    froms = [l for l in text.splitlines() if l.upper().startswith('FROM')]
    if len(froms) != 1 or not FROM.fullmatch(froms[0]):
        out.append('base image must be one python 3.12 slim-bookworm linux/amd64 manifest digest')
    snaps = {m.group(2) for m in SNAPSHOT.finditer(text)}
    if len(snaps) != 1:
        out.append('Debian main and security must use one fixed snapshot timestamp')
    if len(FFMPEG.findall(text)) != 1:
        out.append('ffmpeg must be installed at one exact version')
    if '--platform=' in text:
        out.append('FROM --platform constant is disallowed by docker build --check; pin the amd64 digest')
    if 'apt-get upgrade' in text or 'pip install --upgrade' in text:
        out.append('upgrades are not pinned')
    if '--require-hashes' not in text or '--no-deps' not in text or 'worker-requirements.lock' not in text:
        out.append('pip must install the hashed worker lock without dependency resolution')
    lines = lock.read_text().splitlines()
    names, current = [], None
    for line in lines:
        if not line or line.startswith('#'):
            continue
        m = HASHED.fullmatch(line)
        if m:
            current = m.group(1)
            names.append(current)
        elif not re.fullmatch(r'    --hash=sha256:[0-9a-f]{64}( \\)?', line) or current is None:
            out.append(f'lock line not pinned: {line[:60]}')
    if not names or len(names) != len(set(names)):
        out.append('lock must list each package once')
    return out


if __name__ == '__main__':
    found = problems(Path(sys.argv[1]), Path(sys.argv[2] if len(sys.argv) > 2 else
                     Path(sys.argv[1]).parent / 'worker-requirements.lock'))
    print('WORKER_BUILD_INPUTS_PINNED' if not found else 'HOLD_WORKER_BUILD_INPUTS: ' + '; '.join(found))
    sys.exit(0 if not found else 1)
