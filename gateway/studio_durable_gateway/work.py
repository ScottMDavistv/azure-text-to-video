"""5.5 (R242): every approved piece of work with its one lasting ID, at the gateway. Off unless STUDIO_ENABLE_WORK_IDS=true.
Amounts, counts, times and fixed words only; of a Fal request no more than its last six characters."""
import re
from datetime import datetime

from studio_owner_gateway import routes

ID = routes.UUID_RE
LIST = routes.Route("lv-work", re.compile(rf"/projects/(?P<project>{ID})/work\Z"), True, "json", None)
ONE = routes.Route("lv-work-one", re.compile(rf"/projects/(?P<project>{ID})/work/(?P<work>{ID})\Z"), True, "json", None)
READS = (LIST, ONE)
NAMES = frozenset(r.name for r in READS)
ONCE = ("none", "once", "more", "unknown")
KINDS = ("render", "film", "stills", "voice", "words", "one", "check")
STATES = ("open", "done", "stopped", "failed")
SHOT_STATES = ("held", "pending", "settled", "booked", "none", "review")
_ROW = {"work_id", "kind", "video_id", "state", "approved_at", "ended_at", "max_nano"}
_MONEY = ("held_nano", "booked_nano", "billed_nano")


def _need(ok):
    if not ok:
        raise ValueError("unexpected work document")


def _is(pattern, v):
    return type(v) is str and re.fullmatch(pattern, v) is not None


def _time(v, none=False):
    return (none and v is None) or (type(v) is str and len(v) <= 40 and datetime.fromisoformat(v).utcoffset() is not None)


def _nano(v):
    return _is(r"[0-9]{1,24}", v)


def _count(v, most):
    return type(v) is int and 0 <= v <= most


def _row(w):
    _need(_is(ID, w["work_id"]) and _is(ID, w["video_id"]) and w["kind"] in KINDS and w["state"] in STATES and _time(w["approved_at"])
          and _time(w["ended_at"], none=True) and _nano(w["max_nano"]))


def read(route, doc, project, asked=None):
    _need(type(doc) is dict and doc.get("project_id") == project and _time(doc.get("as_of")))
    if route == LIST.name:
        _need(set(doc) == {"project_id", "as_of", "work", "complete"} and type(doc["complete"]) is bool and type(doc["work"]) is list and len(doc["work"]) <= 200)
        for w in doc["work"]:
            _need(type(w) is dict and set(w) == _ROW)
            _row(w)
        _need(len({w["work_id"] for w in doc["work"]}) == len(doc["work"]))
        return doc
    _need(set(doc) == {"project_id", "as_of", "plan", "tries", "results", "steps", "once", "counted", "calls", *_ROW, *_MONEY})
    _row(doc)
    _need(asked is None or doc["work_id"] == asked)                         # exactly the job that was asked for
    render = doc["kind"] == "render"
    _need(_is(r"[0-9a-f]{64}", doc["plan"]) and _count(doc["tries"], 5000) and _count(doc["results"], 1) and doc["once"] in ONCE
          and _nano(doc["held_nano"]) and _nano(doc["booked_nano"]) and (_nano(doc["billed_nano"]) if render else doc["billed_nano"] is None)
          and type(doc["steps"]) is list and len(doc["steps"]) <= 256 and bool(doc["steps"]) == render)
    _need(doc["counted"] == ("sendings" if render else "runs") and (_count(doc["calls"], 5120) if render else doc["calls"] == (0 if doc["tries"] == 0 else None)
          and doc["once"] == ("none" if doc["tries"] == 0 else "unknown")))
    for i, s in enumerate(doc["steps"], 1):
        _need(type(s) is dict and set(s) == {"position", "tries", "sendings", "requests", "state", *_MONEY} and type(s["position"]) is int
              and s["position"] == i and _count(s["tries"], 20) and _count(s["sendings"], s["tries"]) and s["state"] in SHOT_STATES and all(_nano(s[k]) for k in _MONEY)
              and type(s["requests"]) is list and len(s["requests"]) <= 20 and all(_is(r"[A-Za-z0-9_-]{6}", r) for r in s["requests"]))
    _need(not render or (all(sum(int(s[k]) for s in doc["steps"]) == int(doc[k]) for k in _MONEY) and sum(s["tries"] for s in doc["steps"]) == doc["tries"]
                         and sum(s["sendings"] for s in doc["steps"]) == doc["calls"]))
    return doc
