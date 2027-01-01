"""Release 5.5 (R220): the owner's private list of saved clips, their download and the bin. Off unless STUDIO_SEGMENT_LIBRARY=1.

Owner only, in the one project that has versions. Nothing here renders, pays, asks Fal or deletes a file, and no address of
Fal or of the storage leaves it. Giving a clip to the bin needs the confirmation that names the videos that use it.
"""
import os
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

import film_segments as seg
import film_version_routes as fvr
import long_video_routes as lv
from long_video_routes import _NO_STORE, _authorization, _problem

router = APIRouter(prefix="/projects", tags=["film-segments"])
_STATUS = {"segment_missing": 404, "segments_off": 404, "segment_gone": 409, "segment_in_use": 409, "segment_in_bin": 409, "segment_not_in_bin": 409,
           "confirm_mismatch": 409, "segment_unproven": 409}


def _on(project_id, position=None):
    if not seg.on(os.environ):
        raise _problem(404, "segments_off")
    fvr._on(project_id)
    if position is not None and not 1 <= position <= seg.MAX_POSITION:
        raise _problem(404, "segment_missing")


def _bin():
    return seg.Bin(fvr._versions_table())


def _run(fn):
    def call():
        try:
            return fn()
        except seg.SegmentRefused as refused:
            raise _problem(_STATUS[str(refused)], str(refused)) from None
        except seg.SegmentUncertain as unsure:
            raise _problem(503, str(unsure)) from None
    return fvr._run(call)


def _quote(project, authorization, quote_id):
    """The stored quote, for its owner only; someone else's looks like a missing one."""
    from long_video_reservations import AdmissionRejected
    try:
        return lv._r184_quote(project, authorization, quote_id)
    except AdmissionRejected as refused:
        if str(refused) == "quote_not_found":
            raise seg.SegmentRefused("segment_missing") from None
        raise


def _clip(client, quote, position):
    seg._need(1 <= position <= len(quote.shots), "segment_missing")
    clip = seg.receipt(client, quote.project_id, quote.quote_id, position)
    seg._need(clip is not None, "segment_missing")
    return clip


def _shown(client, container, quote, position):
    there = seg.stored(container, quote.project_id, quote.quote_id).get((quote.quote_id, position), [])
    return {"quote_id": quote.quote_id, "clip": seg.one(client, _bin(), quote.project_id, quote.quote_id, position, quote.shots[position - 1].duration_s, there)}


@router.get("/{project_id}/film-segments")
async def list_segments(project_id: UUID, request: Request):
    _on(project_id)
    pid, authorization = str(project_id), _authorization(request)

    def read():
        fvr._owner_of(pid, authorization)                            # before any storage or ledger read
        client, _ = lv._r184_deps()
        with lv._saved_videos() as container:
            return seg.videos(container, client, _bin(), pid, datetime.now(timezone.utc))
    return JSONResponse(await _run(read), headers=_NO_STORE)


@router.get("/{project_id}/film-segments/{quote_id}")
async def video_segments(project_id: UUID, quote_id: UUID, request: Request):
    """Every shot of one video that was made: saved, in the bin, gone, or only at Fal."""
    _on(project_id)
    pid, qid, authorization = str(project_id), str(quote_id), _authorization(request)

    def read():
        quote = _quote(pid, authorization, qid)
        client, _ = lv._r184_deps()
        build = seg._ledger(client, "build", {"approval_id": qid})
        shots = {s["position"]: s for s in build["shots"]} if build is not None else {}
        with lv._saved_videos() as container:
            files = seg.stored(container, pid, qid)
        rows = [seg.one(client, _bin(), pid, qid, n, s.duration_s, files.get((qid, n), []), shots.get(n), days=seg.fal_days(os.environ))
                for n, s in enumerate(quote.shots, 1) if n in shots]
        return {"quote_id": qid, "as_of": datetime.now(timezone.utc).isoformat(), "clips": [r for r in rows if r is not None]}
    return JSONResponse(await _run(read), headers=_NO_STORE)


def _used(client, quote, position, clip, mark=None):
    with lv._ledger_tables() as (_, ledger):
        return seg.uses(ledger, client, quote.project_id, quote.owner_id, quote.quote_id, position, clip, datetime.now(timezone.utc), os.environ, (mark or {}).get("plans"))


@router.get("/{project_id}/film-segments/{quote_id}/{position}/uses")
async def segment_uses(project_id: UUID, quote_id: UUID, position: int, request: Request):
    """Before the bin: the finished videos that use this clip, and what the owner then confirms."""
    _on(project_id, position)
    pid, qid, authorization = str(project_id), str(quote_id), _authorization(request)

    def read():
        quote = _quote(pid, authorization, qid)
        client, _ = lv._r184_deps()
        clip = _clip(client, quote, position)
        used_by, needed = _used(client, quote, position, clip, _bin().read(qid, position)[0])
        return {"quote_id": qid, "position": position, "used_by": used_by, "in_use": needed, "confirm": seg.confirmation(clip, used_by)}
    return JSONResponse(await _run(read), headers=_NO_STORE)


@router.post("/{project_id}/film-segments/{quote_id}/{position}/bin")
async def to_bin(project_id: UUID, quote_id: UUID, position: int, request: Request):
    _on(project_id, position)
    fvr._writes()
    pid, qid, authorization = str(project_id), str(quote_id), _authorization(request)
    doc = fvr._document(await fvr._bytes(request, 1024, "request_too_large"), {"confirm"})

    def write():
        quote = _quote(pid, authorization, qid)
        client, _ = lv._r184_deps()
        clip = _clip(client, quote, position)
        looked = _bin().read(qid, position)[:2]                      # first the row, then the question: an approval in between changes the row
        used_by, needed = _used(client, quote, position, clip, looked[0])
        seg._need(not needed, "segment_in_use")
        seg._need(doc["confirm"] == seg.confirmation(clip, used_by), "confirm_mismatch")
        fvr._writes()
        _bin().put(pid, quote.owner_id, qid, position, clip, looked=looked)
        # an older API beside this one holds no clip for its approvals; the file is still there, but the owner must hear of it
        if _used(client, quote, position, clip, looked[0])[1]:
            _bin().back(pid, quote.owner_id, qid, position, what="back_in_use")
            raise seg.SegmentRefused("segment_in_use")
        with lv._saved_videos() as container:
            return _shown(client, container, quote, position)
    return JSONResponse(await _run(write), headers=_NO_STORE)


@router.post("/{project_id}/film-segments/{quote_id}/{position}/back")
async def from_bin(project_id: UUID, quote_id: UUID, position: int, request: Request):
    _on(project_id, position)
    fvr._writes()
    pid, qid, authorization = str(project_id), str(quote_id), _authorization(request)

    def write():
        quote = _quote(pid, authorization, qid)
        client, _ = lv._r184_deps()
        _clip(client, quote, position)
        _bin().back(pid, quote.owner_id, qid, position)
        with lv._saved_videos() as container:
            return _shown(client, container, quote, position)
    return JSONResponse(await _run(write), headers=_NO_STORE)


def _may_be_seen(client, quote, clip):
    """5.5 (R199): a clip has no check of its own. It was looked at as a part of its finished video, every second and both edges
    of each shot, and its sound too if that video has the shots' sound. So it goes out only when that video passed. A release of
    the video is for that one file and lets no clip go. From before the check is only a clip whose video, if it was ever
    finished, is from before it as well."""
    final = seg._ledger(client, "final", {"approval_id": quote.quote_id})
    heard = final is not None and not quote.silent
    dates = [lv.finished_at(quote, x.get("committedAt") or "") for x in (clip, final) if x is not None]
    made = None if None in dates else max(dates)
    lv.may_be_seen(quote.project_id, lambda: [final["sha256"] if heard else "0" * 64], made, released=False)


@router.get("/{project_id}/film-segments/{quote_id}/{position}/file")
async def segment_file(project_id: UUID, quote_id: UUID, position: int, request: Request):
    """The saved clip, only under its own receipt's ETag and size. Not while it is in the bin."""
    from long_video_delivery import PublishedVideo, deliver
    from long_video_export_routes import _ManagedStream
    _on(project_id, position)
    pid, qid, authorization = str(project_id), str(quote_id), _authorization(request)

    def open_file():
        from contextlib import ExitStack
        quote = _quote(pid, authorization, qid)
        client, _ = lv._r184_deps()
        clip = _clip(client, quote, position)
        mark = _bin().read(qid, position)[0]
        seg._need(mark is None or mark["state"] != seg.BINNED, "segment_in_bin")
        seg._need(mark is None or mark["state"] not in seg.OUT, "segment_gone")
        _may_be_seen(client, quote, clip)
        with ExitStack() as resources:
            container = resources.enter_context(lv._saved_videos())
            found = PublishedVideo(pid, quote.owner_id, qid, clip["sizeBytes"], clip["sha256"], clip["blobEtag"], clip["blobKey"])
            stream = _ManagedStream(deliver(container, found, project_id=pid, owner_id=quote.owner_id, ranges=request.headers.getlist("range"),
                                            if_ranges=request.headers.getlist("if-range"), max_bytes=100 * 1024 * 1024), resources)
            stream.resources = resources.pop_all()
            return stream
    return await _run(open_file)
