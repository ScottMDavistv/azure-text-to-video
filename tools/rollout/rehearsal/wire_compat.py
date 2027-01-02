#!/usr/bin/env python3
"""R219, offline: do the old and the new programs still understand each other over the ledger's wire?

During the rollout a 5.4.4 client talks to the 5.5 writer, and the other way round if the writer comes later. Both programs are the real
ones. The writer's own tests run in its source tree, and every request and answer is written down. Then the client of the other tree
gets the same request and the same answer, and has to come to the same result as the writer's own client.

    wire_compat.py --writer <source tree> --client <source tree> [--tests file ...]

Ends with 0 only if nothing differs. It opens no connection and reads no key: the tests work with a table in memory."""
import argparse
import base64
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

TESTS = ("test_r184_ledger_writer_service.py", "test_r184_ledger_client.py", "test_r184_v3_e2e.py", "test_r184_owner_preview.py", "test_r53_demo.py")

RECORD = '''
import base64, json, os, starlette.testclient as t
_was = t.TestClient.request
def request(self, method, url, **k):
    r = _was(self, method, url, **k)
    path = str(url).split("://", 1)[-1]
    path = path[path.index("/"):] if "/" in path else path
    if path.startswith("/v1/") or path == "/healthz":
        body = k.get("json")
        if body is None and k.get("content"):
            try:
                body = json.loads(k["content"])
            except (TypeError, ValueError):
                return r
        with open(os.environ["WIRE_OUT"], "a") as f:
            f.write(json.dumps([path, body or {}, r.status_code, base64.b64encode(r.content).decode()], sort_keys=True) + "\\n")
    return r
t.TestClient.request = request
'''

JUDGE = '''
import base64, json, sys
import ledger_client as lc
def judge(path, body, status, raw):
    c = lc.LedgerClient("http://writer", account="a", environment="p", token=lambda: "t", transport=lambda *a: (status, base64.b64decode(raw)))
    if path == "/healthz":
        return ["health", c.check_health(), c.starting]
    _, _, sort, name = path.split("/", 3)
    try:
        if sort == "read":
            o = c.read(name, body)
        else:
            args = dict(body); ex = args.pop("execution_id", None)
            owner = {"X-Ledger-Owner-Token": "o", "X-Ledger-Confirm": "c"} if lc.COMMANDS[name]["owner"] else None
            o = c.command(name, args, execution_id=ex, owner_headers=owner)
    except Exception as exc:
        return ["not sent", type(exc).__name__]
    return [o.kind, o.code, o.status, o.result]
for line in open(sys.argv[1]):
    print("JUDGED " + json.dumps(judge(*json.loads(line)), sort_keys=True))
'''


def environment(tree, **more):
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "TMPDIR", "VIRTUAL_ENV")}
    return {**keep, "PYTHONPATH": f"{tree}/backend:{tree}/gateway:{tree}/backend/tests", "PYTHONDONTWRITEBYTECODE": "1", "VIDEO_PROVIDER": "disabled",
            "VIDEO_RENDER_PROVIDER": "disabled", "ENABLE_PROJECT_ROUTES": "false", **more}


def record(tree, tests, work):
    (work / "wire_recorder.py").write_text(RECORD)
    out, env = work / "wire.jsonl", environment(tree)
    env.update(WIRE_OUT=str(out), PYTHONPATH=f"{work}:{env['PYTHONPATH']}")
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "wire_recorder", *(f"backend/tests/{t}" for t in tests)], cwd=tree, env=env, capture_output=True, text=True)
    if done.returncode or not out.exists():
        raise SystemExit("the writer's own tests did not pass:\n" + done.stdout[-1500:] + done.stderr[-500:])
    once = sorted(set(out.read_text().splitlines()))
    out.write_text("\n".join(once) + "\n")
    return out, once


def judge(tree, wire):
    done = subprocess.run([sys.executable, "-c", JUDGE, str(wire)], cwd=tree, env=environment(tree), capture_output=True, text=True)
    if done.returncode:
        raise SystemExit("a client could not be asked:\n" + done.stderr[-1500:])
    return [json.loads(x[7:]) for x in done.stdout.splitlines() if x.startswith("JUDGED ")]


def compare(writer, client, tests=TESTS):
    """(how many exchanges, the commands and reads for which no good answer was seen, what differs)"""
    with tempfile.TemporaryDirectory() as d:
        wire, lines = record(Path(writer).resolve(), tests, Path(d))
        own, other = judge(Path(writer).resolve(), wire), judge(Path(client).resolve(), wire)
    if not len(lines) == len(own) == len(other):
        raise SystemExit("not every exchange was judged")
    asked = [json.loads(x) for x in lines]
    good = {a[0] for a, o in zip(asked, own) if o[0] == "committed"}
    contract = json.loads((Path(writer) / "backend/ledger_writer_protocol.json").read_text())
    every = {f"/v1/commands/{x}" for x in contract["commands"]} | {f"/v1/read/{x}" for x in contract["reads"]}
    return len(lines), sorted(every - good), [{"path": a[0], "status": a[2], "own": o[:2], "other": x[:2]} for a, o, x in zip(asked, own, other) if o != x]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--writer", required=True)
    p.add_argument("--client", required=True)
    p.add_argument("--tests", nargs="*", default=TESTS)
    a = p.parse_args()
    n, unseen, bad = compare(a.writer, a.client, a.tests)
    print(json.dumps({"exchanges": n, "no_good_answer_seen": unseen, "different": bad[:50], "differences": len(bad)}, indent=1))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
