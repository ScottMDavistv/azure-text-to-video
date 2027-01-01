"""5.5 (R242): every approved piece of work and its one lasting ID. Off unless ``STUDIO_WORK_IDS`` is "1".

No ID is invented here. Each kind of work already has one that exists before its approval and never changes:
    a render                     the quote's ID. The ledger's approval, items, attempts and logs, the payload rows, the saved
                                 clips and the final video all carry it
    a version (logo, voice, …)   the version's ID. Its approval, runs, reservation, files and the job's log all carry it
What lies behind keeps its own ID and is linked by it, never merged: plan (digest) -> approval -> shot -> attempt ->
Fal request -> bill. All that protects against doing something twice is decided by conditional writes on rows with these IDs,
in the ledger and in the versions table. This module only reads them and shows the chain, for the proven owner.

Amounts as in R188: held, booked, billed. For a version ``billed`` is null: Azure does not bill one job apart, so nobody can
say it. This file's name keeps it out of the rendering job's image, which copies files by pattern. Of a Fal request only the last six characters are shown, enough to find it in Fal's own list."""
import json
import os
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

import film_version_routes as fvr
import film_versions as fv
import ledger_builds
import long_video_money
import long_video_routes as lv
from ledger_client import COMMITTED, REFUSED
from ledger_studio import StudioHeld

router = APIRouter(prefix="/projects", tags=["work"])
MAX_TRIES = 20                                        # attempts looked at for one shot
BUILDS_PAGE = 50                                      # the ledger's own page (fal_capacity_ledger.BUILDS_PAGE); a test holds them equal
ONCE = ("none", "once", "more", "unknown")
_RENDER = {"rendering": "open", "finishing": "open", "ready": "done", "stopped": "stopped", "failed": "failed"}
_VERSION = {fv.APPROVED: "open", fv.READY: "done", fv.FAILED: "failed"}


def on(env=None):
    return (os.environ if env is None else env).get("STUDIO_WORK_IDS") == "1"


def _nano(micro):
    return str(micro * 1000)


# ------------------------------------------------------------------ renders, from the ledger
def _render_row(b):
    return {"work_id": b["quote_id"], "kind": "render", "video_id": b["quote_id"], "state": _RENDER[b["phase"]],
            "approved_at": b["approved_at"], "ended_at": b["closed_at"], "max_nano": b["max_charge_nano"]}


def renders(client, project, now, env):
    """(the renders, whether these are all): the ledger gives its newest page only."""
    rows = ledger_builds.builds(client, project, now, env)["builds"]
    return [_render_row(b) for b in rows if b["approved_at"] and b["phase"] in _RENDER], len(rows) < BUILDS_PAGE


def _read(client, kind, key):
    got = client.read(kind, {"key": key})
    if got.kind == COMMITTED:
        return got.result
    if got.kind == REFUSED and got.code == "not_found":
        return None
    raise StudioHeld("ledger_unavailable")


def _step(client, work_id, shot):
    """One shot: how often it was tried, how often something was sent, and which requests Fal has for it."""
    place = f"{work_id}:{shot['position'] - 1:03d}"
    item, tries, sendings = _read(client, "item", place), 0, 0
    for n in range(1, MAX_TRIES + 1):
        attempt = _read(client, "attempt", f"{place}:{n:02d}")
        if attempt is None:
            break
        tries, sendings = n, sendings + bool(attempt.get("sendingAt"))
    requests = json.loads((item or {}).get("requests") or "[]")
    return {"position": shot["position"], "tries": tries, "sendings": sendings, "requests": [r[-6:] for r in requests],
            "held_nano": shot["held_nano"], "booked_nano": shot["booked_nano"], "billed_nano": shot["billed_nano"], "state": shot["state"]}


def _sent(steps, done):
    """One word for how often Fal was asked. Never "once" for something that was not seen whole."""
    if any(s["sendings"] > 1 or len(s["requests"]) > 1 for s in steps):
        return "more"
    if any(s["tries"] >= MAX_TRIES or s["state"] == "review" or len(s["requests"]) > s["sendings"] for s in steps) or (done and not all(s["sendings"] for s in steps)):
        return "unknown"
    return "once" if any(s["sendings"] for s in steps) else "none"


def render(client, quote, now, env):
    """The chain of one render, or None without an approval. It takes many reads, and the ledger can move in between. So the whole
    chain is read until two readings, one after the other, are the same: amounts, state, attempts, sendings and requests. If that
    never happens, nothing is claimed about how often something was sent."""
    before = _render(client, quote, now, env)
    for _ in range(3):
        doc = _render(client, quote, now, env)
        if doc == before:
            return doc
        before = doc
    return None if before is None else {**before, "once": "unknown"}


def _render(client, quote, now, env):
    cost = long_video_money.money(client, quote, now)
    if cost is None:
        return None
    b = ledger_builds.build_status(client, quote, now, env)
    if b["phase"] not in _RENDER:
        return None
    steps = [_step(client, quote.quote_id, s) for s in cost["shots"]]
    return {**_render_row(b), "plan": quote.quote_digest, "held_nano": cost["held_nano"], "booked_nano": cost["booked_nano"],
            "billed_nano": cost["billed_nano"], "tries": sum(s["tries"] for s in steps), "results": int(b["phase"] == "ready"), "steps": steps,
            "once": _sent(steps, b["phase"] == "ready"), "counted": "sendings", "calls": sum(s["sendings"] for s in steps)}


# ------------------------------------------------------------------ versions, from their own table
def _version_row(v):
    return {"work_id": v["id"], "kind": v["kind"], "video_id": v["base"]["quote_id"], "state": _VERSION[v["state"]],
            "approved_at": v["approvedAt"], "ended_at": v["endedAt"], "max_nano": _nano(v["maximum"])}


def version(v):
    """What is counted here are the runs of our own job, as they were booked. How often a run asked Azure, and what Azure billed for
    it, is not known here and is said as unknown. Each run is paid once, before it starts. While one works, its price is still reserved as well; that is said once here."""
    if v["state"] not in _VERSION or not v["approvedAt"]:
        return None
    held = v["reserved"] - (v["runPrice"] if v["charging"] else 0)
    return {**_version_row(v), "plan": v["digest"], "held_nano": _nano(held), "booked_nano": _nano(v["runs"] * v["runPrice"]), "billed_nano": None,
            "tries": v["runs"], "results": int(v["state"] == fv.READY), "steps": [], "once": "unknown" if v["runs"] else "none", "counted": "runs", "calls": None if v["runs"] else 0}


def _versions(project):
    """The versions' store, or None when this project has none."""
    try:
        fvr._on(project)
    except HTTPException as off:
        if off.status_code == 404:
            return None
        raise
    return fv.Store(fvr._versions_table())


async def _answer(project_id, request, fn):
    if not on() or not lv._r184_mode():
        raise lv._problem(404, "not_found")
    authorization = lv._authorization(request)
    return JSONResponse(await fvr._run(lambda: fn(str(project_id), authorization)), headers=lv._NO_STORE)


@router.get("/{project_id}/work")
async def all_work(project_id: UUID, request: Request):
    """Everything that was approved, newest first."""
    def run(project, authorization):
        owner, now = fvr._owner_of(project, authorization), datetime.now(timezone.utc)
        client, _ = lv._r184_deps()
        (rows, complete), store = renders(client, project, now, os.environ), _versions(project)
        if store is not None:
            listed = store.listed(project, owner)
            complete = complete and len(listed) < fv.PAGE // 2 + 40                       # from there on the store leaves older ones out
            rows += [_version_row(v) for v in listed if v["state"] in _VERSION and v["approvedAt"]]
        rows.sort(key=lambda w: (w["approved_at"], w["work_id"]), reverse=True)
        return {"project_id": project, "as_of": now.isoformat(), "work": rows[:200], "complete": complete and len(rows) <= 200}
    return await _answer(project_id, request, run)


@router.get("/{project_id}/work/{work_id}")
async def one_work(project_id: UUID, work_id: UUID, request: Request):
    """One piece of work and what lies behind it. Someone else's looks like a missing one."""
    def run(project, authorization):
        owner, now, store = fvr._owner_of(project, authorization), datetime.now(timezone.utc), _versions(project)
        v = store.get(str(work_id)) if store is not None else None
        if v is not None:
            doc = version(v) if (v["project"], v["owner"]) == (project, owner) else None
        else:
            try:
                quote = lv._r184_quote(project, authorization, str(work_id))
            except lv.AdmissionRejected as refused:
                if str(refused) != "quote_not_found":
                    raise
                quote = None
            doc = None if quote is None else render(lv._r184_deps()[0], quote, now, os.environ)
        if doc is None:
            raise lv._problem(404, "not_found")
        return {"project_id": project, "as_of": now.isoformat(), **doc}
    return await _answer(project_id, request, run)
