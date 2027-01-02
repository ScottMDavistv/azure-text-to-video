"""R248: are these price cards right for the ledger before the writer gets them? One run of the balance reader's job with this text instead of its
own work. It reads the cards from its argument and the kinds of shots from the job's own settings. It asks nobody, not even Fal.
A card that is malformed would stop the writer at its start; one that is missing, or that ends in less than 25 days, would stop every new video,
at once or soon. So would a price below the published one: the reader never reports less for these models. One above it would let a
dearer price through. And without ``LEDGER_PRICE_EXACT`` in this very job no card prices anything.
A second argument is the day of a renewal, as year, month, day and a counter; a name that was used before would stop the writer's change."""
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

out = {"check": "prices", "run": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""), "client": os.environ.get("AZURE_CLIENT_ID", ""), "readable": False}
try:
    from decimal import Decimal

    from fal_capacity_ledger import price_cards
    from ledger_evidence_source import TIERED_LIST
    cards, now = price_cards(sys.argv[1]), datetime.now(timezone.utc)
    out["readable"] = True
    when = lambda c, k: datetime.fromisoformat(c[k].replace("Z", "+00:00"))  # noqa: E731
    out["current"] = all(when(c, "checkedAt") <= now and when(c, "expiresAt") >= now + timedelta(days=25) for c in cards.values())
    shapes = json.loads(os.environ["LEDGER_SHAPES"])
    bare = sorted({s["endpoint"] for s in shapes.values() if (s["endpoint"], s["billing"].get("resolution"), s["billing"].get("aspect_ratio"), s["unit"]) not in cards})
    mine = {s["endpoint"] for s in shapes.values() if s["endpoint"].startswith("alibaba/happy-wan/")}
    out["happywan"] = "covered" if mine and not mine & set(bare) else "not covered"
    out["ends"] = min(when(c, "expiresAt") for c in cards.values()).astimezone(timezone.utc).isoformat()       # the first card that ends, as a time and not as a text
    out["without"] = ", ".join(bare) or "none"                      # these models can no longer be approved
    wrong = sorted({f"{c['endpoint']} {c['resolution']}" for c in cards.values() if c["endpoint"] in TIERED_LIST
                    and (c["unit"] != "second" or Decimal(c["usdPerUnit"]) != TIERED_LIST[c["endpoint"]].get(c["resolution"]))})
    out["prices"] = "as published" if not wrong else "not as published: " + ", ".join(wrong)
    out["exact"] = os.environ.get("LEDGER_PRICE_EXACT") == "1"
    day = re.fullmatch(r"(20[0-9]{6})-[1-9]", sys.argv[2]) if sys.argv[2:] else None
    out["day"] = not sys.argv[2:] or day is not None and bool(datetime.strptime(day[1], "%Y%m%d"))
    out["pass"] = out["current"] and out["happywan"] == "covered" and not wrong and out["exact"] and out["day"]
except Exception as exc:                                              # its kind only
    out["pass"], out["error"] = False, type(exc).__name__[:40]
print("R55CHECK " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
