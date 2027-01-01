"""5.5 (R248, review V8): what a maximum rests on, for ADMIN to read before confirming. Only there when the ledger has price
cards. It is part of what the ledger's confirmation hash covers; nothing here can be sent back or changed."""
import re
from datetime import datetime

FIELDS = {"endpoint": "endpoint", "resolution": "resolution", "unit": "unit", "units": "units", "cardUsdPerUnit": "usd_per_unit",
          "cardSource": "source", "cardCheckedAt": "checked_at", "cardExpiresAt": "expires_at", "estimateNano": "estimate_nano",
          "shotMaxNano": "shot_max_nano"}
KEYS = {*FIELDS, "card", "unitPrice"}


def _text(v):
    return type(v) is str and 0 < len(v) <= 200 and v.isprintable()


def read(prices, shapes, endpoints, maximum):
    """One entry for each price shape of the plan. ``shapes``: {shape: number of shots}, ``maximum``: the plan's, in nano-USD."""
    if type(prices) is not dict or set(prices) != set(shapes):
        raise ValueError("unexpected price basis")
    out = []
    for shape, b in sorted(prices.items()):
        if (type(b) is not dict or set(b) != KEYS or type(b["units"]) is not int or b["units"] <= 0
                or not all(_text(b[k]) for k in KEYS - {"units"}) or b["endpoint"] not in endpoints
                or not all(re.fullmatch(r"[1-9][0-9]{0,20}", b[k]) for k in ("estimateNano", "shotMaxNano"))
                or not re.fullmatch(r"(0|[1-9][0-9]?)(\.[0-9]{1,9})?", b["cardUsdPerUnit"])
                or not datetime.fromisoformat(b["cardCheckedAt"]) < datetime.fromisoformat(b["cardExpiresAt"])):
            raise ValueError("unexpected price basis")
        out.append({"shots": shapes[shape], **{name: b[k] for k, name in FIELDS.items()}})
    if sum(x["shots"] * int(x["shot_max_nano"]) for x in out) != int(maximum):
        raise ValueError("the maximum is not the sum of its shots")
    return out
