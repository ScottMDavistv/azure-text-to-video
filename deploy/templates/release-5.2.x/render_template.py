#!/usr/bin/env python3
"""Fill a release 5.2.x deployment template with private values. Offline: reads two files, writes one, runs nothing.

    python render_template.py worker_image.ps1.template values.json out.ps1 [--expect-sha256 HEX]

Keep values.json and the filled script outside this public repository. The tool stops, and writes nothing, when a
value is missing or empty, holds a line break or a quote, is unknown to every template here, or when the output exists.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
TOKEN = re.compile(r"@@([A-Z0-9_]+)@@")
SAFE = re.compile(r"[A-Za-z0-9._/-]+(?:@[A-Za-z0-9.-]+)?")


def names(text):
    return set(TOKEN.findall(text))


def fill(text, values):
    known = set().union(*(names(p.read_text(encoding="utf-8")) for p in HERE.glob("*.template"))) | names(text)
    if not isinstance(values, dict):
        raise ValueError("the values file must be one JSON object")
    unknown = sorted(set(values) - known)
    if unknown:
        raise ValueError(f"unknown values: {', '.join(unknown)}")
    bad = sorted(n for n in names(text) if not isinstance(values.get(n), str) or not SAFE.fullmatch(values[n]))
    if bad:
        raise ValueError(f"missing or unsafe values: {', '.join(bad)}")
    out = TOKEN.sub(lambda m: values[m.group(1)], text)
    if "@@" in out:
        raise ValueError("a placeholder is left in the output")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("template", type=Path)
    ap.add_argument("values", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--expect-sha256")
    a = ap.parse_args(argv)
    try:
        data = fill(a.template.read_bytes().decode("utf-8"), json.loads(a.values.read_text(encoding="utf-8"))).encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        if a.expect_sha256 and digest != a.expect_sha256.lower():
            raise ValueError(f"sha256 {digest} is not the expected one")
        if a.output.resolve().is_relative_to(HERE.parents[2]):
            raise ValueError("write the filled script outside this repository")
        with open(a.output, "xb") as f:
            f.write(data)
    except (OSError, ValueError) as e:
        print(f"STOP: {e}", file=sys.stderr)
        return 2
    print(f"{digest}  {a.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
