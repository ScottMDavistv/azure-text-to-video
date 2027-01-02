"""5.5 (R188, R168.08): what one video's money is, with the three kinds kept apart. Off unless ``STUDIO_MONEY_APART`` is "1".

    held     kept free for a shot that is not settled; nothing was spent with it
    booked   what the ledger counts as spent: a settled shot with its approved maximum, also when Fal billed less
    billed   what Fal's own records say; it is part of the booked amount and is never added to it

An address of its own, so that no answer that 5.4.4 knows changes. It only reads, from the ledger alone, and works out
nothing but the totals. An amount is called billed only if a bill of Fal's is there."""
import os
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

import long_video_routes as lv
from ledger_client import COMMITTED, REFUSED
from ledger_studio import StudioHeld

# the ledger's own words for a shot (fal_capacity_ledger); a test holds them equal
FINAL, UNRESOLVED, RELEASED = "final", "unresolved", "released"
OVER = (FINAL, UNRESOLVED, RELEASED)

router = APIRouter(prefix="/projects", tags=["long-video-money"])


def on(env=None):
    return (os.environ if env is None else env).get("STUDIO_MONEY_APART") == "1"


def word(shot):
    """One fixed word for a shot's money."""
    held, booked, billed = (int(shot[k]) for k in ("holdNano", "postedNano", "billedNano"))
    if shot["conflict"]:
        return "review"
    if held:
        return "pending" if shot["sent"] else "held"
    if shot["state"] not in OVER:                         # nothing held is not yet an end: the ledger has not closed this shot
        return "pending" if shot["sent"] else "review"
    if shot["state"] == FINAL and billed:                 # only a shot that the ledger itself closed, with its own bill
        return "settled"
    return "booked" if booked else "none"


def money(client, quote, now):
    """For the proven owner of ``quote``. None: there is no approval, so there is no money."""
    got = client.read("build", {"approval_id": quote.quote_id})
    if got.kind == REFUSED and got.code == "not_found":
        return None
    if got.kind != COMMITTED:
        raise StudioHeld("ledger_unavailable")
    b = got.result
    if b["tombstone"] or b["closeReason"] == "not_approved":
        return None
    if b["project"] != quote.project_id or b["quoteDigest"] != quote.quote_digest or len(b["shots"]) != len(quote.shots):
        raise StudioHeld("build_record_mismatch")
    return {"quote_id": quote.quote_id, "project_id": quote.project_id, "as_of": now.isoformat(), "max_nano": b["maxChargeNano"],
            "held_nano": b["holdNano"], "booked_nano": b["postedNano"], "billed_nano": b["billedNano"],
            "shots": [{"position": s["position"], "held_nano": s["holdNano"], "booked_nano": s["postedNano"],
                       "billed_nano": s["billedNano"], "state": word(s)} for s in b["shots"]]}


@router.get("/{project_id}/long-video/quotes/{quote_id}/money")
async def build_money(project_id: UUID, quote_id: UUID, request: Request):
    if not on() or not lv._r184_mode():
        raise lv._problem(404, "not_found")
    authorization = lv._authorization(request)

    def run():
        quote = lv._r184_quote(str(project_id), authorization, str(quote_id))
        client, _ = lv._r184_deps()
        doc = money(client, quote, datetime.now(timezone.utc))
        if doc is None:
            raise lv._problem(404, "not_found")
        return doc
    return JSONResponse(await run_in_threadpool(lv._r184_call, run), headers=lv._NO_STORE)
