#!/usr/bin/env python3
"""Offline preflight for the one-clip pilot template. No Azure calls.

Run before any what-if. Blocks unless workerImage is exactly the pinned ACR
login server + textvideo-worker@sha256:<64 hex> (scripts/worker-image-digest.py)
and registryServer is that same login server. Prints the what-if command for the
owner to run under separate approval; it never runs it.
"""
import argparse
import importlib.util
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('worker_image_digest', SCRIPTS / 'worker-image-digest.py')
digest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(digest)


def preflight(worker_image, registry_server):
    image = digest.validate_image(worker_image)
    if registry_server != digest.LOGIN:
        raise ValueError('registryServer must be the pinned ACR login server')
    return image


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker-image', required=True)
    parser.add_argument('--registry-server', required=True)
    args = parser.parse_args(argv)
    try:
        image = preflight(args.worker_image, args.registry_server)
    except ValueError as exc:
        print(f'One-clip pilot preflight BLOCKED: {exc}', file=sys.stderr)
        return 2
    print('PASS ' + image)
    print('Next (separate approval): az deployment group what-if --template-file infra/one-clip-pilot-job.bicep '
          '--parameters workerImage=' + image + ' registryServer=' + args.registry_server + ' ...')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
