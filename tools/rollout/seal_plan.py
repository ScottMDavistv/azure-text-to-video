#!/usr/bin/env python3
"""R214: one release plan, made complete and sealed. Offline; it reads files only.

  python tools/rollout/seal_plan.py deploy/r55/plans/1-mp4.json values.json sealed.json --start start.json --receipts <5.4.4 receipt> [rollout-folder ...] [--leave-out step ...]

``values.json`` holds the values that the plan names as @@NAME@@: image digests from the reviewed image receipt, the present
images, addresses, prices. No secret belongs there, and a name that looks like one is refused. ``--start`` is how every part is now, whole, as
``deploy/r55/read_start.ps1`` read it: the rollout begins only if Azure still says the same. From it comes the change of the voice job's
schedule too, by ``voice_job_schedule.py``. ``--leave-out`` takes out steps: of parts that ADMIN keeps switched off, or that are
installed already. If a step that stays needs one of them, the start must show that it is installed. Every check program is written into the plan, so the plan's SHA-256 covers it too.

``--receipts`` is the chain that this plan stands on, oldest first: the receipt of the 5.4.4 install, then the folder of every rollout of 5.5
since then. Each folder is read whole: its plan, every checkpoint, its receipt. A step that is left out or lies in an earlier plan counts
only if its own checkpoint there says "done", and an old program only if both proofs that it is stopped are there, 300 seconds apart. Each
receipt's hash and the state after the last one go into the plan; the rollout begins only if Azure is still in that state.

It prints the steps and the SHA-256 that ADMIN approves. Anything that is missing, left over or unknown ends it."""
import argparse
import json
import re
import sys
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import voice_job_schedule as schedule  # noqa: E402

MARK = re.compile(r"@@([A-Z0-9_]+)@@")
SECRET = re.compile(r"(^|_)(KEY|SECRET|TOKEN|PASSWORD|CONNECTION_STRING|SAS)(_|$)")
IMAGE = re.compile(r"[a-z0-9.]+/[a-z0-9./_-]+@sha256:[0-9a-f]{64}")


ANCHOR = "d41f7d2f25b789f1dfe67adfb7149730f53c70904491abb9fea87e410433a74e"                    # the receipt of the 5.4.4 install, 5.4.4-I1
TWICE = 300                                                     # seconds between the two proofs that an old program is stopped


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


def _when(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _stopped(proofs, pace):
    """{revision} whose two proofs are whole and far enough apart."""
    return {p["revision"] for p in proofs or [] if p["who"]["id"].endswith("/" + p["revision"].lower()) and p["quiet"] >= TWICE and (_when(p["second"]) - _when(p["first"])).total_seconds() >= TWICE * pace}


def link(folder, before, *, pace=1):
    """One rollout that is over, read whole: {name, plan, receipt, result, last, done: {step: [revisions proven stopped]}, end}. ``before``:
    the links before it; its own plan must name exactly those."""
    said = f"the rollout in {folder.name}"
    plan_text = (folder / "plan.json").read_text(encoding="utf-8")
    plan, plan_sha = json.loads(plan_text), sha256(plan_text.encode()).hexdigest()
    cps, last = [], ""
    for n, f in enumerate(sorted(folder.glob("cp-*.json")), 1):
        text = f.read_text(encoding="utf-8")
        cp = json.loads(text)
        _need(f.name == f"cp-{n:04d}.json" and cp["n"] == n and cp["before"] == last and cp["plan"] == plan_sha and (not cps or cp["script"] == cps[0]["script"]), f"{said}: {f.name} is not in its place")
        last = sha256(text.encode()).hexdigest()
        cps.append(cp)
    _need(cps and cps[0]["state"] == "base" and cps[0]["step"] == "start", f"{said} never began")
    receipts = [(f, json.loads(f.read_text(encoding="utf-8"))) for f in sorted(folder.glob("receipt-*.json"))]
    receipts = [(f, r) for f, r in receipts if not r["check_only"] and r.get("counts") is not False]         # a run that was refused or changed nothing is no part of it
    _need(receipts, f"{said} has no receipt")
    file, receipt = receipts[-1]
    _need(receipt["plan"] == plan_sha and receipt["script"] == cps[0]["script"] and receipt["last_checkpoint"] == last and receipt["pace"] == pace, f"{said}: the receipt does not belong to its checkpoints")
    _need(receipt["result"] in ("PASS", "STAGE DONE", "STOPPED", "SETTLED") and receipt["nobody_else"] is True, f"{said} has no result")
    _need([(b["name"], b["receipt"]) for b in plan["built_on"]] == [(b["name"], b["receipt"]) for b in before], f"{said} was built on other receipts than these")
    open_ = sorted(f.name[6:-5] for f in folder.glob("twice-*.json"))
    _need(not open_ and not receipt["last_look"] and not list(folder.glob("activity-open.json")), f"{said} has not finished its evidence; run it once more with -Settle")
    who = {n: {k: p[k] for k in ("kind", "group", "name")} for n, p in plan["parts"].items()}
    end = {n: {"who": who[n], "face": face, "revisions": cps[0]["revisions"].get(n)} for n, face in cps[0]["base"].items()}
    _need(set(end) == set(who), f"{said}: its first checkpoint does not name every part")
    for n, was in ((before[-1]["end"] or {}) if before else {}).items():                       # it began where the one before it ended; what it does not name stays as it was proven
        _need(n not in end or end[n] == {**was, **({"revisions": end[n]["revisions"]} if was["revisions"] is None else {})}, f"{said} did not begin where {before[-1]['name']} ended: {n}")
        end.setdefault(n, was)
    steps, done, begun, arrived = {s["id"]: s for g in plan["stages"] for s in g["steps"]}, {}, {}, set()
    for cp in cps[1:]:
        if cp["state"] == "intent":
            begun[cp["step"]] = cp
        elif cp["state"] == "not-sent":
            begun.pop(cp["step"])
        elif cp["state"] == "never":                                   # proven: Azure never took it
            _need(begun.pop(cp["step"])["number"] == cp["number"], f"{said}: {cp['step']} is settled by something else")
        elif cp["state"] == "arrived":
            _need(begun[cp["step"]]["number"] == cp["number"] and begun[cp["step"]]["after"] == cp["after"], f"{said}: {cp['step']} is settled by something else")
            arrived.add(cp["step"])
        elif cp["state"] == "done":
            was = begun.pop(cp["step"])
            _need(cp["step"] in arrived, f"{said}: nothing says that step {cp['step']} arrived")
            _need(cp["step"] in steps and was["after"] == cp["after"] and was["from"] == end[cp["part"]]["face"], f"{said}: step {cp['step']} does not follow from the one before it")
            end[cp["part"]] = {**end[cp["part"]], "face": cp["after"], "revisions": cp["revisions"]}
            done[cp["step"]] = sorted(_stopped(cp["stopped"], pace))
        else:
            _need(False, f"{said}: an unknown checkpoint")
    lost = sorted(set(begun) - arrived)
    _need(not lost, f"{said}: nobody knows yet what became of {', '.join(lost)}. No other plan can be sealed before it is settled (-Settle)")
    # that no file is open proves nothing: only a receipt of -Settle does, for exactly the last checkpoint, and every checkpoint lies in a window that such a receipt names
    _need(receipt["result"] == "SETTLED" and receipt["activity_confirmed"] is True, f"{said} has not finished its evidence: no receipt of -Settle for its last checkpoint; run it once more with -Settle")
    windows = [(_when(r["window"]["since"]), _when(r["window"]["until"])) for _, r in receipts if r["result"] == "SETTLED" and r["activity_confirmed"] is True and r["plan"] == plan_sha and r["window"]]
    _need(all(any(a <= _when(cp["at"]) <= b for a, b in windows) for cp in cps), f"{said}: no receipt of -Settle covers every checkpoint")
    for name, cp in begun.items():                                     # it arrived, but it was not found good: the state is known, the step is not done
        end[cp["part"]] = {**end[cp["part"]], "face": cp["after"], "revisions": None}
    for name, drained in done.items():                                 # a revision that one step switched off, and a later one of the same plan proved
        s = steps[name]
        if "stop_revision" in s:
            proven = drained + [r for later in done.values() for r in later]
            _need(s["stop_revision"] in proven, f"{said}: {s['stop_revision']} is not proven stopped twice")
        elif "revision" in s and plan["parts"][s["part"]]["start"]["properties"]["configuration"]["activeRevisionsMode"] == "Single":
            _need(drained, f"{said}: step {name} did not prove twice that the old program is stopped")
    return {"name": plan["name"], "plan": plan_sha, "receipt": sha256(file.read_bytes()).hexdigest(), "result": receipt["result"], "last": last, "not_good": sorted(begun), "done": done, "end": end}


def chain(paths, *, pace=1, anchor=ANCHOR):
    """The links, oldest first. The first is the receipt of 5.4.4 itself, the others are folders."""
    _need(paths and Path(paths[0]).is_file(), "the chain begins with the receipt of the 5.4.4 install (--receipts)")
    raw = Path(paths[0]).read_bytes()
    sha = sha256(raw).hexdigest()
    _need(sha == anchor and json.loads(raw.decode("utf-8-sig")).get("result") == "PASS", f"{Path(paths[0]).name} is not the receipt of the 5.4.4 install")
    out = [{"name": "5.4.4-I1", "receipt": sha, "result": "PASS", "done": {}, "end": None}]
    for p in paths[1:]:
        out.append(link(Path(p), out, pace=pace))
    return out


def older(step, start):
    """One step for each active revision that has no visitors. None of them is deleted; each can be switched on again."""
    doc = start[step["part"]]
    seen = {t.get("revisionName") for t in doc["properties"]["configuration"]["ingress"]["traffic"] if t.get("weight")}
    _need(seen and None not in seen and seen <= set(doc["activeRevisions"]), f"it is not clear which revision of {step['part']} is visited")
    names = sorted(set(doc["activeRevisions"]) - seen)
    _need(names, f"{step['part']} has no older active revision")
    rest = {k: v for k, v in step.items() if k not in ("id", "stop_older", "quiet_seconds")}
    return [{"id": f"{step['id']}-{n}", **rest, "stop_revision": name, "quiet_seconds": step["quiet_seconds"] if n == len(names) else 1,
             **({"drains": names} if n == len(names) else {"drained_by": f"{step['id']}-{len(names)}"})} for n, name in enumerate(names, 1)]


def needs_way_back(plan, leave_out=()):
    """After these steps Studio can no longer go back to plain 5.4.4, so the prepared one has to be there first."""
    return bool(({s["id"] for g in plan["stages"] for s in g["steps"]} - set(leave_out)) & set(plan.get("way_back", {}).get("needed_by", [])))


def prepared(plan, values, receipt, root):
    """The image and the page in ``values`` are exactly those of the receipt, and the receipt is about the reviewed program."""
    _need(receipt.get("settled") is True, "the receipt of Studio's way back does not say that every opening of the registry is settled")
    way = plan["way_back"]
    build = json.loads((root / way["build"]).read_text(encoding="utf-8"))
    _need(receipt.get("step") == "studio-back-build" and receipt.get("result") == "PASS", "the build of Studio's way back has no PASS")
    _need(all(receipt.get(k) == build[k] for k in ("commit", "context_sha256", "page_sha256", "gateway_sha256", "versions_sha256", "lists_sha256")), "the receipt of Studio's way back is about another program than the reviewed one")
    image, page = (values.get(way[k].strip("@")) for k in ("image", "page"))
    _need(IMAGE.fullmatch(str(receipt.get("image"))) and receipt["image"].startswith(f"{build['registry']}/{build['repository']}@") and image == receipt["image"], "the image of Studio's way back is not the one of its receipt")
    _need(page == build["page_sha256"], "the page of Studio's way back is not the one of its receipt")
    _need("STUDIO_IMAGE" not in values or values["STUDIO_IMAGE"] != image, "Studio's new image and its way back are the same")


def seal(plan, values, *, root, job=None, leave_out=(), built=None):
    """``values["START"]``: how every part is now (``--start``). ``job``: the voice job, if it is not to come from there."""
    values = dict(values)
    start, built_on = values.pop("START", None), values.pop("BUILT_ON", None)
    _need(built_on, "the receipts that this plan stands on are missing (--receipts)")
    before = {}
    for b in built_on:
        for s in b["done"]:
            before.setdefault(b["name"], {})[s] = b
    for name, ids in plan.get("after", {}).items():
        for i in ids:                                                  # "api-older-off" stands for its last numbered step
            _need(any(s == i or re.fullmatch(re.escape(i) + r"-\d+", s) for s in before.get(name, {})), f"this plan needs step {i} of {name}, and no receipt shows that it is done")
    _need(type(start) is dict and set(start) >= set(plan["parts"]), "how every part is now is missing (--start)")
    start = {k: start[k] for k in plan["parts"]}
    if job is None:
        job = start.get("voice")
    for name in values:
        _need(re.fullmatch(r"[A-Z0-9_]+", name) and not SECRET.search(name), f"{name} does not belong into a plan")
    for q, check in plan["probes"].items():                     # the one number that the ledger raises by itself; anything else that moves is a change
        _need(check.get("moves", []) in ([], ["collectorEpoch"] if q == plan["ledger_probe"] else []), f"the check {q} lets something move that must stay as it was")
    for name, form in plan.get("forms", {}).items():
        _need(re.fullmatch(form, str(values.get(name, ""))), f"{name} does not have its form")
    steps = {s["id"] for g in plan["stages"] for s in g["steps"]}
    _need(set(leave_out) <= steps, "there is no such step: " + ", ".join(sorted(set(leave_out) - steps)))
    plan = json.loads(json.dumps(plan))
    needed = {n for g in plan["stages"] for s in g["steps"] if s["id"] not in leave_out for n in s.get("needs", [])}
    out = [s for g in plan["stages"] for s in g["steps"] if s["id"] in leave_out and s["id"] in needed]
    gone = [s for g in plan["stages"] for s in g["steps"] if s["id"] in leave_out and "env" in s]
    for g in plan["stages"]:
        g["steps"] = [s for s in g["steps"] if s["id"] not in leave_out]
        for s in g["steps"]:                                           # an old program is always proven stopped twice; a plan cannot ask for less
            if "quiet_seconds" in s:
                s["quiet_seconds"] = max(TWICE, s["quiet_seconds"])
        g["steps"] = [x for s in g["steps"] for x in (older(s, start) if s.get("stop_older") else [s])]
    plan["stages"] = [g for g in plan["stages"] if g["steps"]]
    _need(bool(plan["stages"]) is not (plan.get("look_only") is True), "nothing is left to do" if not plan.get("look_only") else "a plan that only looks changes nothing")
    if not needs_way_back(plan):
        plan.pop("way_back", None)
    elif built:                                                  # the sealed plan, and so its own hash, names the one receipt that it rests on
        plan["way_back"]["receipt"] = built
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
        lacking = sorted(k for k in plan.get("on_at_start", {}).get(name, []) if not here.get(k))
        _need(not lacking, f"{name} needs settings that are not there: " + ", ".join(lacking))
        only = plan.get("only_active", {}).get(name)
        _need(only is None or now["activeRevisions"] == [only], f"{name} has other active revisions than {only}")
        p["start"] = now
        was = (built_on[-1]["end"] or {}).get(name)
        _need(was is None or (now.get("face") == was["face"] and (was["revisions"] is None or now.get("revisions") == was["revisions"])), f"{name} is not as {built_on[-1]['name']} left it")
    for s in out:
        _need(s["id"] in before.get(plan["name"], {}), f"{s['id']} is left out, other steps need it, and no receipt shows that it is done")
        _need(installed(s, start), f"{s['id']} is left out, other steps need it, and the start does not show that it is installed")
    left = sorted(set(values) - used - {"VOICE_EVENT"})
    _need(not left, "nothing in this plan uses " + ", ".join(left))
    plan["built_on"] = built_on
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
    p.add_argument("--receipts", nargs="+", required=True)
    p.add_argument("--looks", type=Path, help="plan 4 only: the folder of the looks at the voice job; a whole day must be OK")
    p.add_argument("--way-back", type=Path, help="the receipt of the build of Studio's way back (back/build_studio.ps1)")
    p.add_argument("--way-back-sha256", default="", help="the SHA-256 of exactly that receipt, as ADMIN approved it")
    p.add_argument("--leave-out", nargs="*", default=[])
    a = p.parse_args(argv)
    try:
        _need(not a.out.exists(), f"{a.out} is there already")
        held = json.loads(a.plan.read_text(encoding="utf-8")).get("held_for")
        _need(not held, f"this plan is not for this release; it waits for {held}")
        raw, built = json.loads(a.plan.read_text(encoding="utf-8")), None
        if needs_way_back(raw, a.leave_out):
            _need(a.way_back, "after this Studio cannot go back to plain 5.4.4; the receipt of its prepared way back is missing (--way-back)")
            kept = a.way_back.read_bytes()
            built = sha256(kept).hexdigest()
            _need(a.way_back_sha256 == built, "the receipt of Studio's way back is not the approved one (--way-back-sha256)")
            prepared(raw, json.loads(a.values.read_text(encoding="utf-8-sig")), json.loads(kept.decode("utf-8-sig")), a.plan.resolve().parents[1])
        if "@@VOICE_EVENT@@" in a.plan.read_text(encoding="utf-8"):
            _need(a.looks, "the voice job may look every minute only after a day of watching (--looks)")
            part = next(s["part"] for g in json.loads(a.plan.read_text(encoding="utf-8"))["stages"] for s in g["steps"] if "@@VOICE_EVENT@@" in json.dumps(s))
            bad = schedule.ready(schedule.read_looks(a.looks), datetime.now(timezone.utc), json.loads(a.start.read_text(encoding="utf-8-sig")).get(part))
            _need(not bad, "the watching is not good enough yet: " + "; ".join(bad))
        text = seal(json.loads(a.plan.read_text(encoding="utf-8")), {**json.loads(a.values.read_text(encoding="utf-8-sig")), "START": json.loads(a.start.read_text(encoding="utf-8-sig")), "BUILT_ON": chain(a.receipts)},
                    root=a.plan.resolve().parents[1], leave_out=a.leave_out, built=built)
    except (NotWhole, KeyError, TypeError, json.JSONDecodeError, OSError) as exc:
        print(f"NOT SEALED: {exc if not isinstance(exc, KeyError) else 'missing ' + str(exc)}")
        return 2
    a.out.write_bytes(text.encode())
    print(told(text))
    print("Built on: " + "; ".join(f"{b['name']} {b['result']} {b['receipt'][:12]}" for b in json.loads(text)["built_on"]))
    print(f"\n{a.out.name}  SHA-256 {sha256(text.encode()).hexdigest()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
