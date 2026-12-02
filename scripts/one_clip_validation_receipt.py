"""R4 A20.1 (verdict L2): validate one local clip offline and print a receipt.

Usage: python scripts/one_clip_validation_receipt.py <clip.mp4> <expected-sha256> <expected-bytes>

- Reads the file once, checks the exact sha256 and byte count first, then runs
  backend/one_clip_media.validate_one_clip on those bytes.
- Prints one JSON receipt: input hash/bytes, the FFmpeg/FFprobe version lines
  actually used, the validator source sha256, the git head if available, and
  the result or the rejection reason.
- Offline only: no network, no Azure, no Fal. The clip is never copied or
  committed; only the receipt is kept.

Run it twice for the A10 clip: here (any FFmpeg) and inside the pinned worker
image (FFmpeg 5.1.9), so the receipt names the decoder that accepted it.
"""
import hashlib
import json
import pathlib
import subprocess
import sys
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))


def _version(tool):
    try:
        out = subprocess.run([tool, "-version"], capture_output=True, text=True,
                             timeout=10, check=False).stdout
        return out.splitlines()[0] if out else "unavailable"
    except OSError:
        return "unavailable"


def _git_head():
    try:
        return subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                              capture_output=True, text=True, timeout=10,
                              check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def main(argv):
    if len(argv) != 4:
        print(__doc__, file=sys.stderr)
        return 2
    path, expected_sha, expected_bytes = argv[1], argv[2].lower(), int(argv[3])
    # Re-review R4-14: check the size through the open handle and read at most
    # expected + 1 bytes, so an oversized or endless input is never hashed whole.
    import os
    import stat
    # Pre-review Low: no-follow and non-blocking, so a link is refused and a
    # FIFO cannot hang the open.
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as exc:
        print(json.dumps({"tool": "one_clip_validation_receipt", "result": "HOLD",
                          "reason": f"input cannot be opened safely ({exc.__class__.__name__})"}, indent=2))
        return 1
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != expected_bytes:
            print(json.dumps({"tool": "one_clip_validation_receipt", "result": "HOLD",
                              "reason": "input is not a regular file of the expected byte count",
                              "expected": {"sha256": expected_sha, "bytes": expected_bytes}}, indent=2))
            return 1
        data = handle.read(expected_bytes + 1)
    receipt = {
        "tool": "one_clip_validation_receipt",
        "utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "input": {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)},
        "expected": {"sha256": expected_sha, "bytes": expected_bytes},
        "ffmpeg": _version("/usr/bin/ffmpeg"),
        "ffprobe": _version("/usr/bin/ffprobe"),
        "validator_sha256": hashlib.sha256(
            (ROOT / "backend" / "one_clip_media.py").read_bytes()).hexdigest(),
        "git_head": _git_head(),
    }
    if (receipt["input"]["sha256"], len(data)) != (expected_sha, expected_bytes):
        receipt["result"] = "HOLD"
        receipt["reason"] = "input does not match the expected sha256 and byte count"
        print(json.dumps(receipt, indent=2))
        return 1
    from one_clip_media import ClipMediaRejected, validate_one_clip
    try:
        receipt["validation"] = validate_one_clip(data)
        receipt["result"] = "PASS"
    except ClipMediaRejected as exc:
        receipt["result"] = "REJECTED"
        receipt["reason"] = str(exc)
    print(json.dumps(receipt, indent=2))
    return 0 if receipt["result"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
