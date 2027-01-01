#!/usr/bin/env python3
"""R214: one release plan, made complete and sealed. Offline; it reads files only.

  python tools/rollout/seal_plan.py deploy/r55/plans/1-mp4.json values.json sealed.json --start start.json [--leave-out step ...]

``values.json`` holds the values that the plan names as @@NAME@@: image digests from the reviewed image receipt, the present
images, addresses, prices. No secret belongs there, and a name that looks like one is refused. ``--start`` is how every part is now, whole, as
``deploy/r55/read_start.ps1`` read it: the rollout begins only if Azure still says the same. From it comes the change of the voice job's
schedule too, by ``voice_job_schedule.py``. ``--leave-out`` takes out steps: of parts that ADMIN keeps switched off, or that are
installed already. If a step that stays needs one of them, the start must show that it is installed. Every check program is written into the plan, so the plan's SHA-256 covers it too.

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
    """The start rule after the change. The switch of R221 must be on in the running program already."""
    change, bad = schedule.plan(job)
    _need(not bad, "the voice job's schedule cannot be changed: " + "; ".join(bad))
    return change["properties"]["configuration"]["eventTriggerConfig"]


def _env(doc):
    return {e["name"]: e.get("value") for e in doc["properties"]["template"]["containers"][0].get("env") or []}


def installed(step, start):
    """Does the start show what this step would have brought?"""
    doc = start[step["part"]]
    conf, env = doc["properties"]["configuration"], _env(doc)
    seen = [f"{t['revisionName']} {t['weight']}" for t in (conf.get("ingress") or {}).get("traffic") or [] if t.get("weight") and "revisionName" in t]
    return ("image" not in step or doc["properties"]["template"]["containers"][0]["image"] == step["image"]) and all(env.get(k) == v for k, v in step.get("env", {}).items()) \
        and ("event" not in step or conf["eventTriggerConfig"] == step["event"]) and ("traffic" not in step or seen == [step["traffic"] + " 100"]) \
        and ("stop_revision" not in step or step["stop_revision"] not in doc["activeRevisions"])


def older(step, start):
    """One step for each active revision that has no visitors. None of them is deleted; each can be switched on again."""
    doc = start[step["part"]]
    seen = {t.get("revisionName") for t in doc["properties"]["configuration"]["ingress"]["traffic"] if t.get("weight")}
    _need(seen and None not in seen and seen <= set(doc["activeRevisions"]), f"it is not clear which revision of {step['part']} is visited")
    names = sorted(set(doc["activeRevisions"]) - seen)
    _need(names, f"{step['part']} has no older active revision")
    rest = {k: v for k, v in step.items() if k not in ("id", "stop_older", "quiet_seconds")}
    return [{"id": f"{step['id']}-{n}", **rest, "stop_revision": name, "quiet_seconds": step["quiet_seconds"] if n == len(names) else 1} for n, name in enumerate(names, 1)]


def seal(plan, values, *, root, job=None, leave_out=()):
    """``values["START"]``: how every part is now (``--start``). ``job``: the voice job, if it is not to come from there."""
    values = dict(values)
    start = values.pop("START", None)
    _need(type(start) is dict and set(start) >= set(plan["parts"]), "how every part is now is missing (--start)")
    start = {k: start[k] for k in plan["parts"]}
    if job is None:
        job = start.get("voice")
    for name in values:
        _need(re.fullmatch(r"[A-Z0-9_]+", name) and not SECRET.search(name), f"{name} does not belong into a plan")
    steps = {s["id"] for g in plan["stages"] for s in g["steps"]}
    _need(set(leave_out) <= steps, "there is no such step: " + ", ".join(sorted(set(leave_out) - steps)))
    plan = json.loads(json.dumps(plan))
    needed = {n for g in plan["stages"] for s in g["steps"] if s["id"] not in leave_out for n in s.get("needs", [])}
    out = [s for g in plan["stages"] for s in g["steps"] if s["id"] in leave_out and s["id"] in needed]
    gone = [s for g in plan["stages"] for s in g["steps"] if s["id"] in leave_out and "env" in s]
    for g in plan["stages"]:
        g["steps"] = [s for s in g["steps"] if s["id"] not in leave_out]
        g["steps"] = [x for s in g["steps"] for x in (older(s, start) if s.get("stop_older") else [s])]
    plan["stages"] = [g for g in plan["stages"] if g["steps"]]
    _need(plan["stages"], "nothing is left to do")
    if job is not None and "@@VOICE_EVENT@@" in json.dumps(plan):
        values["VOICE_EVENT"] = voice_event(job)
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
    plan, out = fill(plan), fill(out)
    for name, p in plan["parts"].items():
        _need(IMAGE.fullmatch(p["image_now"]), f"the present image of {name} needs its full digest")
        now = start[name]
        _need(now["name"] == p["name"] and now["properties"]["template"]["containers"][0]["image"] == p["image_now"] and now["properties"]["provisioningState"] == "Succeeded",
              f"the start of {name} is another part, another image, or not finished")
        _need(not any(s.get("value") for s in now["properties"]["configuration"].get("secrets") or []), f"the start of {name} shows a secret")
        here = _env(now)                                              # a left-out step that is installed already may have brought its own settings, exactly
        mine = {k for s in gone if s["part"] == name for k, v in s["env"].items() if k in here and fill(v) == here[k]}
        on = sorted(k for k in plan.get("off_at_start", {}).get(name, []) if k in here and k not in mine)
        _need(not on, f"{name} has settings that must be off at the start: " + ", ".join(on))
        only = plan.get("only_active", {}).get(name)
        _need(only is None or now["activeRevisions"] == [only], f"{name} has other active revisions than {only}")
        p["start"] = now
    for s in out:
        _need(installed(s, start), f"{s['id']} is left out, other steps need it, and the start does not show that it is installed")
    left = sorted(set(values) - used - {"VOICE_EVENT"})
    _need(not left, "nothing in this plan uses " + ", ".join(left))
    if out:
        plan["done_before"] = [s["id"] for s in out]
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
    p.add_argument("--start", type=Path, required=True)
    p.add_argument("--leave-out", nargs="*", default=[])
    a = p.parse_args(argv)
    try:
        _need(not a.out.exists(), f"{a.out} is there already")
        text = seal(json.loads(a.plan.read_text(encoding="utf-8")), {**json.loads(a.values.read_text(encoding="utf-8-sig")), "START": json.loads(a.start.read_text(encoding="utf-8-sig"))},
                    root=a.plan.resolve().parents[1], leave_out=a.leave_out)
    except (NotWhole, KeyError, TypeError, json.JSONDecodeError, OSError) as exc:
        print(f"NOT SEALED: {exc if not isinstance(exc, KeyError) else 'missing ' + str(exc)}")
        return 2
    a.out.write_bytes(text.encode())
    print(told(text))
    print(f"\n{a.out.name}  SHA-256 {sha256(text.encode()).hexdigest()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
