#!/usr/bin/env python3
"""Fail-closed verification that a pinned base digest is one linux/amd64 image.

Offline: reads files that build_worker_image_local.sh fetched by digest.
Every check is an explicit exit (no assert), so `python -O` cannot skip one.

  verify_base_image.py config-digest PIN MANIFEST_FILE
      -> prints the config digest of the single image manifest PIN
  verify_base_image.py verify PIN MANIFEST_FILE CONFIG_FILE
      -> prints BASE_IMAGE_LINUX_AMD64
"""
import hashlib
import json
import re
import sys

DIGEST = re.compile(r'sha256:[0-9a-f]{64}\Z')
IMAGE_MANIFEST_TYPES = {
    'application/vnd.oci.image.manifest.v1+json',
    'application/vnd.docker.distribution.manifest.v2+json',
}
CONFIG_TYPES = {
    'application/vnd.oci.image.config.v1+json',
    'application/vnd.docker.container.image.v1+json',
}


def hold(reason):
    print('HOLD_BASE_IMAGE: ' + reason, file=sys.stderr)
    sys.exit(2)


def digest_of(data):
    return 'sha256:' + hashlib.sha256(data).hexdigest()


def load(path, what):
    try:
        with open(path, 'rb') as handle:
            data = handle.read(4 * 1024 * 1024 + 1)
    except OSError:
        hold(what + ' unreadable')
    if not data or len(data) > 4 * 1024 * 1024:
        hold(what + ' empty or oversized')
    try:
        parsed = json.loads(data)
    except (ValueError, UnicodeDecodeError):
        hold(what + ' is not JSON')
    if type(parsed) is not dict:
        hold(what + ' is not a JSON object')
    return data, parsed


def config_digest(pin, manifest_path):
    if type(pin) is not str or not DIGEST.fullmatch(pin):
        hold('pinned digest malformed')
    raw, manifest = load(manifest_path, 'manifest')
    if digest_of(raw) != pin:
        hold('manifest bytes do not match the pinned digest')
    media_type = manifest.get('mediaType')
    if 'manifests' in manifest or type(media_type) is not str or media_type not in IMAGE_MANIFEST_TYPES:
        hold('pinned digest is not a single image manifest')
    if manifest.get('schemaVersion') != 2:
        hold('unexpected manifest schema')
    config = manifest.get('config')
    config_type = config.get('mediaType') if type(config) is dict else None
    if type(config_type) is not str or config_type not in CONFIG_TYPES:
        hold('manifest has no image config descriptor')
    cdigest = config.get('digest')
    if type(cdigest) is not str or not DIGEST.fullmatch(cdigest):
        hold('config digest malformed')
    layers = manifest.get('layers')
    if type(layers) is not list or not layers:
        hold('manifest has no layers')
    return cdigest


def verify(pin, manifest_path, config_path):
    cdigest = config_digest(pin, manifest_path)
    raw, config = load(config_path, 'config')
    if digest_of(raw) != cdigest:
        hold('config bytes do not match the manifest config digest')
    if type(config.get('os')) is not str or type(config.get('architecture')) is not str:
        hold('image config platform malformed')
    if config['os'] != 'linux' or config['architecture'] != 'amd64':
        hold('image config is not linux/amd64')
    if 'variant' in config and config['variant'] not in (None, ''):
        hold('unexpected architecture variant')
    return 'BASE_IMAGE_LINUX_AMD64'


def main(argv):
    if len(argv) == 3 and argv[0] == 'config-digest':
        print(config_digest(argv[1], argv[2]))
    elif len(argv) == 4 and argv[0] == 'verify':
        print(verify(argv[1], argv[2], argv[3]))
    else:
        hold('usage')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception:  # any unexpected shape still fails closed, without a traceback
        hold('unexpected input')
