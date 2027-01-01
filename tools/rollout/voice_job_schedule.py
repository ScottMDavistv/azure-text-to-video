"""Release 5.5 (R221): the voice job looks at its queue every 60 seconds instead of every 300. Offline; no Azure access.

It reads what Azure says about the job (the JSON of a read) and answers with the one change, or with every reason why not.
The rollout script reads, asks here, writes, reads back and asks here again. Nothing else of the job is changed.

  python tools/rollout/voice_job_schedule.py plan  job.json      the change, as a PATCH body
  python tools/rollout/voice_job_schedule.py back  job.json      the way back: every 300 seconds again, nothing else
  python tools/rollout/voice_job_schedule.py check job.json      is the new schedule in place, and only that
  python tools/rollout/voice_job_schedule.py late  <folder>      is the newest look younger than an hour
  python tools/rollout/voice_job_schedule.py watch <folder>      what the real runs say: OK, HOLD or BACK
Exit 0 = yes or OK, 2 = no or HOLD, 3 = BACK; the reasons are printed.

``watch`` reads the files that ``deploy/r55/voice_job.ps1 -Look`` writes, one every half hour while the job looks every minute.
  BACK   two runs at once, or a UTC day or the last 24 hours cost more than ADMIN allowed, even if only a part of them is known.
         Then the job goes back to 300 seconds: ``voice_job.ps1 -Back``.
  HOLD   the last 24 hours are not known without a gap: no list, an empty or a cut-off one, a gap between two lists, a run without an
         end that is not at work in the last look, a run that left the list too early, a look at another job or another size of it, a
         job that is not the same as a day ago but for its schedule, a way back that is not approved for the job as it is, a run that only the lasting log names, or no fresh look. Nothing is called within the limit then. If the next look does
         not clear it, the job goes back to 300 seconds as well.
  OK     the last 24 hours are known whole, one run at a time, within the limit.
Azure's list ends after about a hundred runs and has hidden new ones before. So each look also asks the lasting log which runs wrote
there, and a look reaches back only to its oldest run. A missed look is named. It is no HOLD by itself, because the next one reaches back over it; but
plan 4 cannot be sealed before a whole day without one (``ready``). The sum is our own count at the list price, not Azure's bill.

Why more than one number changes: Azure's queue rule counts hidden messages too unless told otherwise. A message that waits
(after a Stop, or for a later try) would then start the job every minute for nothing.
"""
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BEFORE, AFTER = 300, 60
SWITCH = "STUDIO_FINISHING_ONE_AT_A_TIME"                       # backend/finishing_turn.py
RUN_SECONDS, CPU, MEMORY = 900, 2, "4Gi"
# Azure's list price for Container Apps, East US, active use: as in the design, section 3 C. Micro-dollars.
CPU_SECOND, GIB_SECOND = 24, 3
CEILING_CENTS = 1100                                            # ADMIN, Jan 1, 2027: $11 a day for a fault, in place of $5.18
AT_WORK = ("Running", "Processing")                             # Azure's words for a run that has no end yet
SIZE = {"cpu": CPU, "memory": MEMORY, "limit": RUN_SECONDS, "retries": 0, "at_once": 1, "copies": 1, "containers": 1}    # what one run is counted with
LOOKS_A_DAY = 40                                                # of 48; fewer is no steady watch
FRESH = timedelta(hours=1)                                      # a look is made every half hour
USELESS_SECONDS = 60                                            # a start that finds the turn taken; measured at the install


def second():
    """Micro-dollars for one second of one start."""
    return CPU * CPU_SECOND + int(MEMORY[:-2]) * GIB_SECOND


def cents_a_day(seconds=AFTER):
    """The likely fault: one run without a pause, and at every look one more start that ends at once. It is an estimate and no
    bound: Azure promises nowhere that there are no more starts. If every start hung until its limit, 60 s could cost $77.76 a
    day, 300 s $15.55. ADMIN knew this when he decided. So the real runs are added up, always (``watch``)."""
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


def _at(text):
    """A moment in UTC that says that it is UTC. Without that word it could be this computer's own time."""
    if type(text) is not str or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,7})?(Z|\+00:00)", text):
        raise ValueError("a time is not given in UTC")
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def overlaps(runs):
    """Pairs of runs that were there at the same time. A run without an end is refused: nothing is known about it."""
    spans = []
    for r in runs:
        begin, end = (_at(r[k]) if isinstance(r.get(k), str) and r[k] else None for k in ("start", "end"))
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


def cost(runs, since, until):
    """Cents of what ran between the two moments. A run across a border counts on each side with its own part."""
    return sum(max(0.0, (min(_at(r["end"]), until) - max(_at(r["start"]), since)).total_seconds()) for r in runs) * second() / 10_000


def joined(looks):
    """(runs, since): all runs of the looks, and from when on they are known without a gap. Refuses what does not fit together."""
    runs, since, last = {}, None, {}
    for look in sorted(looks, key=lambda x: _at(x["at"])):
        now = {}
        for r in look["runs"]:
            if r["name"] in now:
                raise ValueError("a run is listed twice")
            now[r["name"]] = r
            was = runs.get(r["name"])
            if was and (_at(was["start"]) != _at(r["start"]) or was.get("end") and was["end"] != r.get("end")):
                raise ValueError(f"run {r['name']} changed between two looks")
        if not now:
            raise ValueError("a look without any run shows no time at all")
        oldest = min(_at(r["start"]) for r in now.values())
        if since is None or not set(now) & set(last):              # nothing ties it to the look right before it: what was between them is unknown
            since = oldest
        elif any(_at(r["start"]) > oldest and n not in now for n, r in last.items()):
            raise ValueError("a run is gone from the list, and older ones are still in it")
        runs.update(now)
        last = now
    return list(runs.values()), since


def verdict(looks, now):
    """{"verdict", "why", "last24h", "days"}; amounts in cents, None: not known whole."""
    hold, back, out = [], [], {"last24h": None, "days": {}, "missed": []}
    try:
        if not looks:
            raise ValueError("there is no look at the runs")
        runs, since = joined(looks)
        until = max(_at(x["at"]) for x in looks)
        if not timedelta(0) <= now - until <= FRESH:
            hold.append(f"the last look is from {until.isoformat()}")
        day_ago = until - timedelta(days=1)
        near = [x for x in looks if _at(x["at"]) >= day_ago]
        newest = max(near, key=lambda x: _at(x["at"]))
        if len({x["job"] for x in looks}) != 1 or any(x["size"] != SIZE for x in near):
            hold.append("the looks are not about one job of the size that is counted with")
        if len({x["rest"] for x in near}) != 1:
            hold.append("the job was changed within the last day, and not only its schedule")
        if newest["every"] not in (BEFORE, AFTER) or newest["every"] == AFTER and not (newest["back"]["approved"] is True and newest["back"]["open"] is False):
            hold.append("the way back is not approved for the job as it is, or an earlier attempt is open")
        out["missed"] = missed(near, now)
        names = {r["name"] for r in runs}
        unseen = sorted({g for x in looks for g in x["logged"] if not any(g == n or g.startswith(n + "-") for n in names)})
        if unseen:
            hold.append(f"{len(unseen)} runs are in the lasting log and in no list, the first {unseen[0]}")
        # a run at work has cost money until the last look, and was there beside every other one until then. Its end is known only if the
        # last look itself still shows it at work, and not longer than a run may take
        last = {r["name"] for x in looks if _at(x["at"]) == until for r in x["runs"]}
        begun = [r for r in runs if not r.get("end")]
        if any(r["name"] not in last or r.get("status") not in AT_WORK or not timedelta(0) <= until - _at(r["start"]) <= timedelta(seconds=2 * RUN_SECONDS) for r in begun):
            hold.append("a run has no proven end")
        done = [r if r.get("end") else {**r, "end": max(until, _at(r["start"])).isoformat()} for r in runs]
        back += [f"{a} and {b} ran at the same time" for a, b in overlaps(done)]
        day = datetime(since.year, since.month, since.day, tzinfo=timezone.utc)
        while day <= until:
            end, cents = day + timedelta(days=1), cost(done, day, day + timedelta(days=1))
            out["days"][day.date().isoformat()] = cents if since < day and end <= until and not hold else None
            if cents > CEILING_CENTS:
                back.append(f"{day.date()} cost {cents / 100:.2f} dollars")
            day = end
        cents = cost(done, until - timedelta(days=1), until)
        if cents > CEILING_CENTS:
            back.append(f"the last 24 hours cost {cents / 100:.2f} dollars")
        if since >= until - timedelta(days=1):
            hold.append(f"the runs are known without a gap only since {since.isoformat()}")
        elif not hold:
            out["last24h"] = cents
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        hold.append(str(exc) or "the looks cannot be understood")
    return {"verdict": "BACK" if back else "HOLD" if hold else "OK", "why": back + hold, **out}


def missed(looks, now):
    """Where more than an hour lies between two looks, or since the last one."""
    at = [*sorted(_at(x["at"]) for x in looks), now]
    return [f"no look between {a.isoformat()} and {b.isoformat()}" for a, b in zip(at, at[1:]) if b - a > FRESH]


def ready(looks, now):
    """Everything that is missing before the job may look every minute: a whole day, watched without a gap, and OK."""
    got = verdict(looks, now)
    near = [x for x in looks if now - timedelta(days=1) <= _at(x["at"]) <= now] if got["verdict"] == "OK" else []
    return got["why"] or got["missed"] or ([] if len(near) >= LOOKS_A_DAY else [f"only {len(near)} looks in the last 24 hours, not {LOOKS_A_DAY}"])


def read_looks(folder):
    return [json.loads(p.read_text(encoding="utf-8-sig")) for p in sorted(Path(folder).glob("look-*.json"))]


def main(argv, now=None):
    if len(argv) != 2 or argv[0] not in ("plan", "back", "check", "watch", "late"):
        print(__doc__)
        return 2
    if argv[0] == "late":
        now = now or datetime.now(timezone.utc)
        try:
            good = any(timedelta(0) <= now - _at(x["at"]) <= FRESH for x in read_looks(argv[1]))
        except (OSError, ValueError, KeyError, TypeError):
            good = False
        print("a look is there" if good else "no look in the last hour")
        return 0 if good else 2
    if argv[0] == "watch":
        try:
            looks = read_looks(argv[1])
        except (OSError, ValueError):
            looks = [None]
        got = verdict(looks, now or datetime.now(timezone.utc))
        print(json.dumps(got, indent=1))
        return {"OK": 0, "HOLD": 2, "BACK": 3}[got["verdict"]]
    with open(argv[1], encoding="utf-8-sig") as f:
        doc = json.load(f)
    change, bad = {"plan": plan, "back": back}[argv[0]](doc) if argv[0] != "check" else (None, problems(doc, AFTER))
    print(json.dumps({"ok": not bad, "problems": bad, **({"change": change} if change else {})}, indent=1))
    return 2 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
