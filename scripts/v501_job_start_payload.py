"""Check the narrow JSON override used by the 5.0.1 synthetic job run.

This is an offline wire-shape check, not an authorization or a job launcher.
Pass a reviewed, credential-free request, never an Azure GET response.
"""

import argparse
import hashlib
import json
import math
from pathlib import Path
import re

_CONTAINER_KEYS = {"name", "image", "command", "args", "env", "resources"}
_IMAGE = re.compile(r"[a-z0-9]+[.]azurecr[.]io/[a-z0-9][a-z0-9_./-]*@sha256:[a-f0-9]{64}")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_MEMORY = re.compile(r"[1-9][0-9]*(?:[.][0-9]+)?Gi")
_ROLES = {"worker", "settlement", "assembly"}


def _no_duplicates(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def validate(payload):
    if type(payload) is not dict or set(payload) != {"containers"}:
        raise ValueError("root must contain only containers")
    containers = payload["containers"]
    if type(containers) is not list or len(containers) != 1:
        raise ValueError("one container required")
    container = containers[0]
    if type(container) is not dict or set(container) != _CONTAINER_KEYS:
        raise ValueError("unexpected container fields")
    name, image = container["name"], container["image"]
    if (type(name) is not str or not re.fullmatch(r"[a-z][a-z0-9-]*", name)
            or type(image) is not str or not _IMAGE.fullmatch(image)):
        raise ValueError("invalid container name or unpinned image")
    args = container["args"]
    if (container["command"] != ["python"] or type(args) is not list or len(args) != 4
            or args[:2] != ["long_video_worker.py", "--role"]
            or type(args[2]) is not str or args[2] not in _ROLES or args[3] != "--run"):
        raise ValueError("unexpected long-video role command")
    env = container["env"]
    if type(env) is not list:
        raise ValueError("expected literal environment list")
    names = set()
    for item in env:
        if (type(item) is not dict or set(item) != {"name", "value"}
                or type(item["name"]) is not str or not _NAME.fullmatch(item["name"])
                or item["name"] in names or type(item["value"]) is not str):
            raise ValueError("invalid, duplicate, or nonliteral environment entry")
        names.add(item["name"])
    resources = container["resources"]
    if type(resources) is not dict or set(resources) != {"cpu", "memory"}:
        raise ValueError("resources must contain only cpu and memory")
    cpu, memory = resources["cpu"], resources["memory"]
    if (type(cpu) not in (int, float) or not 0 < cpu <= 2 or not math.isfinite(cpu)
            or type(memory) is not str or not _MEMORY.fullmatch(memory)):
        raise ValueError("invalid resource values")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path, help="reviewed, credential-free request JSON")
    args = parser.parse_args()
    try:
        with args.request.open("rb") as request:
            data = request.read(65_537)
        if len(data) > 65_536:
            raise ValueError("request exceeds 64 KiB")
        validate(json.loads(data.decode("utf-8"), object_pairs_hook=_no_duplicates))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        # A JSON or I/O exception may echo input. Report only fixed validation
        # reasons or a generic read/parse error, never the request.
        reason = (str(exc) if type(exc) is ValueError else "cannot read or parse request JSON")
        parser.exit(2, reason + "\n")
    print(f"VALID_V501_JOB_START sha256:{hashlib.sha256(data).hexdigest()}")


if __name__ == "__main__":
    main()
