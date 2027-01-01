"""Release 5.5 (R259): ADMIN's override for a false alarm of the content check. One exact text, picture or finished file at a
time, never above a fixed limit, never for what could not be checked. Off unless ``STUDIO_SAFETY_OVERRIDE`` is 1 and the
server can prove a fresh sign-in.

A finished file takes two separate steps. First it is looked at in a short private session: owner only, no cache, every part
asked for is checked again and counted. Then the same session, once, lets go of exactly that file, when the whole file was sent
and ADMIN says it was looked at. One new sign-in is good for one text, for one picture, or for looking at and releasing one
file (ADMIN, December 31, 2026); it is recorded and never counts for a second thing. An override approves no build and no money,
and what was released stays on record for good."""
import os
import re
from contextlib import ExitStack
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

import content_safety as cs
import film_version_routes as films
import film_versions as fv
import long_video_routes as lv

router = APIRouter(prefix="/projects", tags=["content-overrides"])
MAX_BODY, SHA = 4096, re.compile(r"[0-9a-f]{64}")


def override_on(env=None):
    return (os.environ if env is None else env).get("STUDIO_SAFETY_OVERRIDE") == "1"


def _fresh(project, request):
    """(ADMIN's user ID, the ID of the sign-in), proven by a new sign-in with a second factor. ``fresh_sign_in`` decides;
    without it: off."""
    if not override_on():
        raise fv.VersionRefused("override_off")
    try:
        from fresh_sign_in import NotFresh, proven_sign_in
    except ImportError:
        raise fv.VersionRefused("override_off") from None
    owner = films._owner_of(project, films._authorization(request))
    try:
        who, signed = proven_sign_in(project, request.headers)
    except NotFresh:
        raise fv.VersionRefused("sign_in_again") from None
    if who != owner:
        raise fv.VersionRefused("sign_in_again")
    return owner, signed.sign_in_id


def _file(project, authorization, quote_id, version_id, sha):
    """(where it is, the file) of exactly these bytes among the finished files of this video or version, or a refusal."""
    if version_id is None:
        _, base = films._base(project, authorization, quote_id, seen=False)
        if base["sha256"] == sha:
            return "film", base
    else:
        v = films._finished(project, authorization, version_id, "film", "voice", "one")
        if v["base"]["quote_id"] == quote_id:
            for f in v["receipt"]["files"]:
                if f["sha256"] == sha and f["type"] == "video/mp4":
                    return "version", {**f, "owner": v["owner"], "version": version_id}
    raise fv.VersionRefused("file_missing")


def _answer(doc, status=200):
    return JSONResponse(doc, status_code=status, headers=films._NO_STORE)


@router.post("/{project_id}/content-overrides")
async def release_text_or_picture(project_id: UUID, request: Request):
    """One refused text or reference picture, named by the fingerprint that the refusal gave."""
    films._on(project_id)
    films._writes()
    pid, doc = str(project_id), films._document(await films._bytes(request, MAX_BODY, "invalid_request"), {"kind", "item", "reason"})

    def go():
        who, signed = _fresh(pid, request)
        if doc["kind"] not in ("text", "image") or type(doc["item"]) is not str or not SHA.fullmatch(doc["item"]):
            raise fv.VersionRefused("invalid_request")
        store = cs.Store(films._versions_table())
        store.use_sign_in(pid, signed, f"{doc['kind']}:{doc['item']}", who=who)
        store.release_item(pid, doc["kind"], doc["item"], who=who, reason=doc["reason"])
        return _answer({"item": doc["item"], "released": True})
    return await films._run(go)


@router.post("/{project_id}/film-viewings", status_code=201)
async def begin_viewing(project_id: UUID, request: Request):
    """The first step for a finished file that is held back."""
    films._on(project_id)
    films._writes()
    pid, doc = str(project_id), films._document(await films._bytes(request, MAX_BODY, "invalid_request"), {"quote_id", "version_id", "item"})

    def go():
        who, signed = _fresh(pid, request)
        if not fv._uuid(doc["quote_id"]) or not (doc["version_id"] is None or fv._uuid(doc["version_id"])) or type(doc["item"]) is not str or not SHA.fullmatch(doc["item"]):
            raise fv.VersionRefused("invalid_request")
        _file(pid, films._authorization(request), doc["quote_id"], doc["version_id"], doc["item"])
        store = cs.Store(films._versions_table())
        store.use_sign_in(pid, signed, "file:" + doc["item"], who=who)
        v = store.begin_viewing(pid, doc["item"], who=who, quote=doc["quote_id"], version=doc["version_id"])
        return _answer({"viewing_id": v["id"], "item": v["sha256"], "ends_at": v["ends"]}, 201)
    return await films._run(go)


@router.get("/{project_id}/film-viewings/{viewing_id}/video")
async def view(project_id: UUID, viewing_id: UUID, request: Request):
    """The held-back file, for the one person who began this session and only while it lasts."""
    films._on(project_id)
    pid, vid, authorization = str(project_id), str(viewing_id), films._authorization(request)

    def go():
        if not override_on():
            raise fv.VersionRefused("override_off")
        import long_video_hosted as hosted
        from long_video_delivery import PublishedVideo, deliver
        from long_video_export_routes import _ManagedStream
        who = films._owner_of(pid, authorization)
        store = cs.Store(films._versions_table())
        v = store.look(pid, vid, who=who)
        where, f = _file(pid, authorization, v["quote"], v["version"], v["sha256"])
        with ExitStack() as resources:
            if where == "film":
                settings = hosted.export_settings()
                if settings is None:
                    raise fv.VersionRefused("file_missing")
                target, cap = settings
                container = resources.enter_context(hosted.open_export_container(target))
                owner, receipt = lv.r184_export_receipt(container, pid, v["quote"], authorization, max_bytes=cap, held=True)
                if receipt.sha256 != v["sha256"]:
                    raise fv.VersionRefused("film_changed")
            else:
                container, cap, owner = resources.enter_context(films._versions_container()), 500 * 1024 * 1024, f["owner"]
                receipt = PublishedVideo(pid, owner, f["version"], f["size_bytes"], f["sha256"], f["etag"], f["key"])
            stream = _ManagedStream(deliver(container, receipt, project_id=pid, owner_id=owner, ranges=request.headers.getlist("range"),
                                            if_ranges=request.headers.getlist("if-range"), max_bytes=cap), resources)
            if stream.status_code == 200:                             # the whole file, not a part of it
                stream.body_iterator = _told(stream.body_iterator, lambda: store.arrived(pid, vid, who=who))
            stream.resources = resources.pop_all()
            return stream
    return await films._run(go)


async def _told(parts, arrived):
    """Passes the file on and records only after its last byte that it was sent. A broken answer records nothing."""
    async for part in parts:
        yield part
    try:
        await run_in_threadpool(arrived)
    except cs.SafetyRefused:
        pass                                                         # the time was over meanwhile: then nothing can be released


@router.post("/{project_id}/film-viewings/{viewing_id}/release")
async def release_file(project_id: UUID, viewing_id: UUID, request: Request):
    """The second step: exactly the file that was looked at, once. The session was opened with a new sign-in, which covers this
    step too; it belongs to the same owner and lasts twenty minutes."""
    films._on(project_id)
    films._writes()
    pid, vid, doc = str(project_id), str(viewing_id), films._document(await films._bytes(request, MAX_BODY, "invalid_request"), {"item", "reason", "looked"})

    def go():
        if not override_on():
            raise fv.VersionRefused("override_off")
        who = films._owner_of(pid, films._authorization(request))
        store = cs.Store(films._versions_table())
        store.use_viewing(pid, vid, who=who, sha=doc["item"], reason=doc["reason"], looked=doc["looked"])
        return _answer({"item": doc["item"], "released": True})
    return await films._run(go)
