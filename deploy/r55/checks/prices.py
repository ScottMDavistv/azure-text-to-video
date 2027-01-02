"""R248: are these price cards right for the ledger before the writer gets them? One run of the balance reader's job with this text instead of its
own work. It reads the cards from its argument and the kinds of shots from the job's own settings. It asks nobody, not even Fal.
A card that is malformed would stop the writer at its start; one that is missing or over would stop every new video."""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

out = {"check": "prices", "run": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""), "client": os.environ.get("AZURE_CLIENT_ID", ""), "readable": False}
try:
    from fal_capacity_ledger import price_cards
    cards, now = price_cards(sys.argv[1]), datetime.now(timezone.utc)
    out["readable"] = True
    when = lambda c, k: datetime.fromisoformat(c[k].replace("Z", "+00:00"))  # noqa: E731
    out["current"] = all(when(c, "checkedAt") <= now and when(c, "expiresAt") >= now + timedelta(days=14) for c in cards.values())
    shapes = json.loads(os.environ["LEDGER_SHAPES"])
    bare = sorted({s["endpoint"] for s in shapes.values() if (s["endpoint"], s["billing"].get("resolution"), s["billing"].get("aspect_ratio"), s["unit"]) not in cards})
    mine = {s["endpoint"] for s in shapes.values() if s["endpoint"].startswith("alibaba/happy-wan/")}
    out["happywan"] = "covered" if mine and not mine & set(bare) else "not covered"
    out["ends"] = min(c["expiresAt"] for c in cards.values())
    out["without"] = ", ".join(bare) or "none"                      # these models can no longer be approved
    out["pass"] = out["current"] and out["happywan"] == "covered"
except Exception as exc:                                              # its kind only
    out["pass"], out["error"] = False, type(exc).__name__[:40]
print("R55CHECK " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
