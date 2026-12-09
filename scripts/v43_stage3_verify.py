"""Isolated offline entry point for the Stage 3 history verifier.

Invoke as: python -I -S -B /path/to/repo/scripts/v43_stage3_verify.py --help
No Azure calls, credentials, or permissions to run a job are part of this tool.
"""

from pathlib import Path
import sys


def main(argv=None):
    # With -I, neither the current directory nor PYTHONPATH can shadow the
    # release's sibling reducer; -S also excludes installed site hooks.
    # Preserve the cwd for operator evidence paths.
    if not (sys.flags.isolated and sys.flags.no_site):
        print("Run with: python -I -S -B /path/to/repo/scripts/v43_stage3_verify.py ...",
              file=sys.stderr)
        return 2
    scripts_dir = Path(__file__).resolve().parent
    probe_dir = scripts_dir.parent / "backend" / "v43_private_probe"
    sys.path[:0] = [str(probe_dir), str(scripts_dir)]
    from v43_stage3_history import main as verify

    return verify(argv)


if __name__ == "__main__":
    raise SystemExit(main())
