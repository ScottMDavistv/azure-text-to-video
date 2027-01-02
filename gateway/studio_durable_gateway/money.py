"""5.5 (R188, R168.08): held, booked and billed of one video, at the gateway. Off unless STUDIO_ENABLE_MONEY_APART=true.
Only these amounts and fixed words pass, and the totals must be the sum of the shots."""
import re
from datetime import datetime

from studio_owner_gateway import routes

ROUTE = routes.Route("lv-money", re.compile(
    rf"/projects/(?P<project>{routes.UUID_RE})/long-video/quotes/(?P<quote>{routes.UUID_RE})/money\Z"), True, "json", None)
STATES = ("held", "pending", "settled", "booked", "none", "review")
AMOUNTS = ("held_nano", "booked_nano", "billed_nano")


def _nano(v):
    return type(v) is str and re.fullmatch(r"[0-9]{1,24}", v) is not None


def read(doc, project, asked=None):
    if (type(doc) is not dict or set(doc) != {"quote_id", "project_id", "as_of", "max_nano", "shots", *AMOUNTS}
            or doc["project_id"] != project or type(doc["quote_id"]) is not str or not re.fullmatch(routes.UUID_RE, doc["quote_id"])
            or not all(_nano(doc[k]) for k in ("max_nano", *AMOUNTS)) or type(doc["as_of"]) is not str or len(doc["as_of"]) > 40
            or datetime.fromisoformat(doc["as_of"]).utcoffset() is None
            or type(doc["shots"]) is not list or not 1 <= len(doc["shots"]) <= 256):
        raise ValueError("unexpected money document")
    if asked is not None and doc["quote_id"] != asked:
        raise ValueError("the amounts of another video")
    for i, s in enumerate(doc["shots"], 1):
        if (type(s) is not dict or set(s) != {"position", "state", *AMOUNTS} or type(s["position"]) is not int or s["position"] != i
                or s["state"] not in STATES or not all(_nano(s[k]) for k in AMOUNTS)):
            raise ValueError("unexpected money of a shot")
    if any(sum(int(s[k]) for s in doc["shots"]) != int(doc[k]) for k in AMOUNTS):
        raise ValueError("the totals are not the sum of the shots")
    return doc
