#!/usr/bin/env python3
"""R214: one release plan, made complete and sealed. Offline; it reads files only.

  python tools/rollout/seal_plan.py deploy/r55/plans/1-mp4.json values.json sealed.json [--job voice-job.json] [--leave-out step ...]

``values.json`` holds the values that the plan names as @@NAME@@: image digests from the reviewed image receipt, the present
images, addresses, prices. No secret belongs there, and a name that looks like one is refused. ``--job`` is what Azure says about
the voice job (a read); from it comes the change of its schedule, by ``voice_job_schedule.py``. ``--leave-out`` takes out steps
of parts that ADMIN keeps switched off. Every check program is written into the plan, so the plan's SHA-256 covers it too.

It prints the steps and the SHA-256 that ADMIN approves. Anything that is missing, left over or unknown ends it."""
import argparse
import json
import re
import sys
from hashlib import sha256
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import voice_job_schedule as schedule  # noqa: E402

MARK = re.compile(r"@@([A-Z0-9_]+)@@")
SECRET = re.compile(r"(^|_)(KEY|SECRET|TOKEN|PASSWORD|CONNECTION_STRING|SAS)(_|$)")
IMAGE = re.compile(r"[a-z0-9.]+/[a-z0-9./_-]+@sha256:[0-9a-f]{64}")


class NotWhole(ValueError):
    pass


def _need(ok, why):
    if not ok:
        raise NotWhole(why)


def voice_event(job):
    """The start rule after the change. The switch of R221 is set one step earlier in the plan; here it is assumed."""
    job = json.loads(json.dumps(job))
    env = job["properties"]["template"]["containers"][0].setdefault("env", [])
    env[:] = [e for e in env if e["name"] != schedule.SWITCH] + [{"name": schedule.SWITCH, "value": "1"}]
    change, bad = schedule.plan(job)
    _need(not bad, "the voice job's schedule cannot be changed: " + "; ".join(bad))
    return change["properties"]["configuration"]["eventTriggerConfig"]


def seal(plan, values, *, root, job=None, leave_out=()):
    values = dict(values)
    for name in values:
        _need(re.fullmatch(r"[A-Z0-9_]+", name) and not SECRET.search(name), f"{name} does not belong into a plan")
    if job is not None:
        values["VOICE_EVENT"] = voice_event(job)
    steps = {s["id"] for g in plan["stages"] for s in g["steps"]}
    _need(set(leave_out) <= steps, "there is no such step: " + ", ".join(sorted(set(leave_out) - steps)))
    plan = json.loads(json.dumps(plan))
    for g in plan["stages"]:
        g["steps"] = [s for s in g["steps"] if s["id"] not in leave_out]
    plan["stages"] = [g for g in plan["stages"] if g["steps"]]
    _need(plan["stages"], "nothing is left to do")
    used = set()

    def fill(x):
        if isinstance(x, dict):
            return {k: fill(v) for k, v in x.items()}
        if isinstance(x, list):
            return [fill(v) for v in x]
        if not isinstance(x, str):
            return x
        if x.startswith("@file:"):
            return (root / x[6:]).read_text(encoding="utf-8")
        whole = MARK.fullmatch(x)
        for name in MARK.findall(x):
            _need(name in values and values[name] not in (None, ""), f"{name} has no value")
            used.add(name)
        return values[whole[1]] if whole else MARK.sub(lambda m: str(values[m[1]]), x)
    plan = fill(plan)
    left = sorted(set(values) - used - {"VOICE_EVENT"})
    _need(not left, "nothing in this plan uses " + ", ".join(left))
    for name, p in plan["parts"].items():
        _need(IMAGE.fullmatch(p["image_now"]), f"the present image of {name} needs its full digest")
    for s in (s for g in plan["stages"] for s in g["steps"]):
        _need("image" not in s or IMAGE.fullmatch(s["image"]), f"the image of {s['id']} needs its full digest")
        _need("image" not in s or s["image"] != plan["parts"][s["part"]]["image_now"], f"{s['id']} would change nothing")
        for k, v in s.get("env", {}).items():
            _need(v is None or type(v) is str and v, f"{s['id']}: {k} must be a text")
    return json.dumps(plan, ensure_ascii=False, indent=1, sort_keys=False) + "\n"


def told(text):
    plan, lines = json.loads(text), []
    for n, g in enumerate(plan["stages"], 1):
        lines.append(f"Stage {n}: {g['name']}")
        for s in g["steps"]:
            does = [f"image {s['image'][-12:]}" if "image" in s else "", ", ".join(f"{k}={v}" if v is not None else f"without {k}" for k, v in s.get("env", {}).items()),
                    "start rule" if "event" in s else "", f"all visitors to {s['traffic']}" if "traffic" in s else "", f"stops {s['stop_revision']}" if "stop_revision" in s else ""]
            lines.append(f"  {s['id']}: {plan['parts'][s['part']]['name']}: " + "; ".join(x for x in does if x))
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("plan", type=Path)
    p.add_argument("values", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--job", type=Path)
    p.add_argument("--leave-out", nargs="*", default=[])
    a = p.parse_args(argv)
    try:
        _need(not a.out.exists(), f"{a.out} is there already")
        text = seal(json.loads(a.plan.read_text(encoding="utf-8")), json.loads(a.values.read_text(encoding="utf-8-sig")), root=a.plan.resolve().parents[1],
                    job=json.loads(a.job.read_text(encoding="utf-8-sig")) if a.job else None, leave_out=a.leave_out)
    except (NotWhole, KeyError, TypeError, json.JSONDecodeError, OSError) as exc:
        print(f"NOT SEALED: {exc if not isinstance(exc, KeyError) else 'missing ' + str(exc)}")
        return 2
    a.out.write_bytes(text.encode())
    print(told(text))
    print(f"\n{a.out.name}  SHA-256 {sha256(text.encode()).hexdigest()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
