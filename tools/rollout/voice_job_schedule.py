"""Release 5.5 (R221): the voice job looks at its queue every 60 seconds instead of every 300. Offline; no Azure access.

It reads what Azure says about the job (the JSON of a read) and answers with the one change, or with every reason why not.
The rollout script reads, asks here, writes, reads back and asks here again. Nothing else of the job is changed.

  python tools/rollout/voice_job_schedule.py plan  job.json      the change, as a PATCH body
  python tools/rollout/voice_job_schedule.py back  job.json      the way back: every 300 seconds again, nothing else
  python tools/rollout/voice_job_schedule.py check job.json      is the new schedule in place, and only that
  python tools/rollout/voice_job_schedule.py apart reads.json    for each whole day: no two runs overlap, and the day cost no more than allowed
Exit 0 = yes, 2 = no; the reasons are printed.

``reads.json``: every read of Azure's list of runs, kept with its time: [{"at": ..., "runs": [{"name", "start", "end"}, ...]}, ...].
Azure's list ends after about a hundred runs, so one read may show only the last part of a day. A day counts only if the reads
show it without a gap: the oldest run of a read is as far back as it can be trusted, and the next read must still hold a run
that the one before it had. A day that is not whole is never said to be within the limit.

Why more than one number changes: Azure's queue rule counts hidden messages too unless told otherwise. A message that waits
(after a Stop, or for a later try) would then start the job every minute for nothing.
"""
import json
import sys
from datetime import datetime, timedelta, timezone

BEFORE, AFTER = 300, 60
SWITCH = "STUDIO_FINISHING_ONE_AT_A_TIME"                       # backend/finishing_turn.py
RUN_SECONDS, CPU, MEMORY = 900, 2, "4Gi"
# Azure's list price for Container Apps, East US, active use: as in the design, section 3 C. Micro-dollars.
CPU_SECOND, GIB_SECOND = 24, 3
CEILING_CENTS = 1100                                            # ADMIN, Jan 1, 2027: $11 a day for a fault, in place of $5.18
USELESS_SECONDS = 60                                            # a start that finds the turn taken; measured at the install


def second():
    """Micro-dollars for one second of one start."""
    return CPU * CPU_SECOND + int(MEMORY[:-2]) * GIB_SECOND


def cents_a_day(seconds=AFTER):
    """The likely fault: one run without a pause, and at every look one more start that ends at once. It is an estimate and no
    bound: Azure promises nowhere that there are no more starts. If every start hung until its limit, 60 s could cost $77.76 a
    day, 300 s $15.55. ADMIN knew this when he decided. So the real runs are added up after the install (``apart``)."""
    return 86_400 * second() * (1 + USELESS_SECONDS / seconds) / 10_000


def _rule(job):
    rules = job["properties"]["configuration"]["eventTriggerConfig"]["scale"]["rules"]
    return rules[0] if len(rules) == 1 else None


def problems(job, seconds, *, switched=True):
    """Everything that makes one run at a time, or the ceiling, untrue. [] = none."""
    bad = []
    try:
        conf, template = job["properties"]["configuration"], job["properties"]["template"]
        event, scale, rule = conf["eventTriggerConfig"], conf["eventTriggerConfig"]["scale"], _rule(job)
        box = template["containers"]
        env = box[0].get("env") or []
        want = {"trigger": (conf["triggerType"], "Event"), "retries": (conf["replicaRetryLimit"], 0), "replicas at once": (event["parallelism"], 1),
                "replicas a run": (event["replicaCompletionCount"], 1), "runs at once": (scale["maxExecutions"], 1), "idle runs": (scale["minExecutions"], 0),
                "seconds between looks": (scale["pollingInterval"], seconds), "containers": (len(box), 1), "other containers": (len(template.get("initContainers") or []), 0),
                "processors": (float(box[0]["resources"]["cpu"]), float(CPU)), "memory": (box[0]["resources"]["memory"], MEMORY)}
        bad += [f"{name}: {have!r}, not {must!r}" for name, (have, must) in want.items() if have != must or type(have) is bool]
        if type(conf["replicaTimeout"]) is not int or not 0 < conf["replicaTimeout"] <= RUN_SECONDS:
            bad.append(f"longest run: {conf['replicaTimeout']!r}, not at most {RUN_SECONDS}")
        if rule is None or rule["type"] != "azure-queue" or str(rule["metadata"].get("queueLength")) != "1" or str(rule["metadata"].get("activationQueueLength", "0")) != "0":
            bad.append("the start rule is not the one queue, one message")
        elif seconds < BEFORE and rule["metadata"].get("queueLengthStrategy") != "visibleonly":
            bad.append("hidden messages would start the job")
        if switched and [e.get("value") for e in env if e["name"] == SWITCH] != ["1"]:
            bad.append(f"{SWITCH} is not 1, so the program does not hold to one at a time")
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        bad.append("the job's answer is not complete")
    if switched and cents_a_day() > CEILING_CENTS:               # the way back is always open
        bad.append("a likely fault costs more than ADMIN allowed")
    return bad


def _patch(job, seconds):
    """Azure replaces a list as a whole, so the rule goes back exactly as it was read. Counting visible messages only is right at
    every speed: it is added if it is missing, and the way back leaves it. (The live job had it already on Dec 31, 2026.)"""
    event = json.loads(json.dumps(job["properties"]["configuration"]["eventTriggerConfig"]))
    event["scale"]["pollingInterval"] = seconds
    meta = event["scale"]["rules"][0]["metadata"]
    meta["queueLengthStrategy"] = "visibleonly"
    return {"properties": {"configuration": {"eventTriggerConfig": event}}}


def plan(job):
    """(change, problems). The switch must be on in the running program first."""
    bad = problems(job, BEFORE)
    return (None, bad) if bad else (_patch(job, AFTER), [])


def back(job):
    """The way back is open also when the switch is off: a slower look needs nothing."""
    bad = problems(job, AFTER, switched=False)
    return (None, bad) if bad else (_patch(job, BEFORE), [])


def overlaps(runs):
    """Pairs of runs that were there at the same time. A run without an end is refused: nothing is known about it."""
    spans = []
    for r in runs:
        begin, end = (datetime.fromisoformat(r[k].replace("Z", "+00:00")) if isinstance(r.get(k), str) and r[k] else None for k in ("start", "end"))
        if not r.get("name") or begin is None or end is None or end < begin:
            raise ValueError(f"run {r.get('name')!r} has no proven time")
        spans.append((begin, end, r["name"]))
    if len({s[2] for s in spans}) != len(spans):
        raise ValueError("a run is listed twice")
    spans.sort()
    bad, last = [], None
    for s in spans:
        if last and s[0] < last[1]:
            bad.append((last[2], s[2]))
        last = s if last is None or s[1] > last[1] else last
    return bad


def dear(runs):
    """{day in UTC: cents} of the runs of each day, every start from its beginning to its end. Call ``overlaps`` first."""
    days = {}
    for r in runs:
        begin, end = (datetime.fromisoformat(r[k].replace("Z", "+00:00")) for k in ("start", "end"))
        day = begin.astimezone(timezone.utc).date().isoformat()
        days[day] = days.get(day, 0) + (end - begin).total_seconds() * second() / 10_000
    return days


def joined(reads):
    """(runs, from, to): all runs of the reads, and the time that they show without a gap. Refuses what does not fit together."""
    runs, since, until = {}, None, None
    for read in sorted(reads, key=lambda x: datetime.fromisoformat(x["at"].replace("Z", "+00:00"))):
        at, now = datetime.fromisoformat(read["at"].replace("Z", "+00:00")), {}
        for r in read["runs"]:
            if r["name"] in now:
                raise ValueError("a run is listed twice")
            now[r["name"]] = r
            was = runs.get(r["name"])
            if was and (was["start"] != r["start"] or was.get("end") not in (None, r.get("end"))):
                raise ValueError(f"run {r['name']} changed between two reads")
        if not now:
            raise ValueError("a read without any run shows no time at all")
        if not set(now) & set(runs):                              # nothing ties it to the reads before: what was between them is unknown
            runs, since = {}, min(datetime.fromisoformat(r["start"].replace("Z", "+00:00")) for r in now.values())
        runs.update(now)
        until = at
    return list(runs.values()), since, until


def days(reads):
    """{day in UTC: cents, or None if the reads do not show the whole day}. Two runs at once, or a run without an end, are refused."""
    runs, since, until = joined(reads)
    done = [r for r in runs if r.get("end") or datetime.fromisoformat(r["start"].replace("Z", "+00:00")) < until - timedelta(seconds=2 * RUN_SECONDS)]
    bad = overlaps(done)
    if bad:
        raise ValueError("; ".join(f"{a} and {b} ran at the same time" for a, b in bad))
    cost, out, day = dear(done), {}, since.astimezone(timezone.utc).date()
    open_ = [datetime.fromisoformat(r["start"].replace("Z", "+00:00")) for r in runs if r not in done]
    while day <= until.astimezone(timezone.utc).date():
        begin = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
        whole = since < begin and until >= begin + timedelta(days=1) and not any(begin <= s < begin + timedelta(days=1) for s in open_)
        out[day.isoformat()] = cost.get(day.isoformat(), 0) if whole else None
        day += timedelta(days=1)
    return out


def main(argv):
    if len(argv) != 2 or argv[0] not in ("plan", "back", "check", "apart"):
        print(__doc__)
        return 2
    with open(argv[1], encoding="utf-8-sig") as f:
        doc = json.load(f)
    if argv[0] == "apart":
        try:
            seen = days(doc)
            change, bad = None, [f"{day} cost {c / 100:.2f} dollars" for day, c in seen.items() if c is not None and c > CEILING_CENTS]
            print(json.dumps({"days": {d: "not whole, proves nothing" if c is None else f"{c / 100:.2f} dollars" for d, c in seen.items()}}, indent=1), file=sys.stderr)
            if all(c is None for c in seen.values()):
                bad.append("no day is shown whole")
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            change, bad = None, [str(exc) or "the reads cannot be understood"]
    else:
        change, bad = {"plan": plan, "back": back}[argv[0]](doc) if argv[0] != "check" else (None, problems(doc, AFTER))
    print(json.dumps({"ok": not bad, "problems": bad, **({"change": change} if change else {})}, indent=1))
    return 2 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
