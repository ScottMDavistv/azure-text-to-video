"""Explicit alternate command for approved manual probe jobs, never the workload CMD."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys

PROBE_ROOT = "/app/v43_private_probe"
PROBE_COMMAND = ("/usr/local/bin/python", "-I", "-B", PROBE_ROOT + "/v43_private_entrypoint.py")
FILES = frozenset((
    "v43_private_entrypoint.py", "v43_private_azure_leaf.py", "v43_private_collect.py",
    "v43_private_envelope.py", "v43_private_https.py", "v43_private_named.py",
    "v43_private_native.py", "v43_private_paths.py", "v43_private_wire.py", "v43_restore_gate.py",
))


def verify_package(expected, root):
    """Check the pinned manifest and only its exact immutable package files."""
    try:
        if not re.fullmatch(r"[0-9a-f]{64}", expected) or root.is_symlink():
            return False
        entries = {p.name: p for p in root.iterdir()}
        if set(entries) != FILES | {"SHA256SUMS"} or any(
            p.is_symlink() or not p.is_file() or p.stat().st_size > 200_000 for p in entries.values()
        ):
            return False
        actual_manifest = entries["SHA256SUMS"].read_bytes()
        canonical_manifest = "".join(
            f"{hashlib.sha256(entries[name].read_bytes()).hexdigest()}  {name}\n"
            for name in sorted(FILES)
        ).encode("ascii")
        return (hashlib.sha256(actual_manifest).hexdigest() == expected and
                actual_manifest == canonical_manifest)
    except (OSError, TypeError, ValueError):
        return False


def main():
    reported = False

    def print_failure(failure):
        nonlocal reported
        # Distinct stdout marker: never parsed as an acceptance receipt.
        print("V43_PRIVATE_PROBE_FAILURE " + json.dumps(failure, ensure_ascii=True, allow_nan=False,
                                                        separators=(",", ":"), sort_keys=True), flush=True)
        reported = True

    try:
        if len(sys.argv) != 1 or os.environ.get("V43_CAPTURE_ENABLED") != "true":
            raise ValueError
        root = Path(__file__).parent
        expected = os.environ.get("V43_CAPTURE_PACKAGE_SHA256", "")
        if not verify_package(expected, root):
            raise ValueError
        sys.path.insert(0, str(root))
        from v43_private_azure_leaf import run_from_azure_environment

        receipt = run_from_azure_environment(os.environ, verify_package=lambda digest: verify_package(digest, root),
                                             report_failure=print_failure)
        print(receipt, flush=True)
        return 0
    except Exception:
        # Fail closed; SDK/network errors may contain credentials or private input.
        if not reported:
            print("HOLD: approved private-path capture did not complete", file=sys.stderr, flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
