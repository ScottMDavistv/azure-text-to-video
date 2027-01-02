"""Release 5.4 part 2: the API of versions (design sections 5 to 7). Owner only, off until every setting is there.

The API writes drafts and approvals and puts a version's ID in the queue. It cannot start, change or run the job,
read the queue, or write a version's files. Reading a status never starts, retries or pays for anything.
"""
import json
import os
import threading
from datetime import datetime, timedelta
from uuid import NAMESPACE_URL, UUID, uuid5

from azure.core.exceptions import AzureError
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

import content_safety as cs
import film_logo as fl
import film_segments
import film_versions as fv
import film_voice as voice
import film_words
import long_video_routes as lv
from intake_scope import VERSION_SCOPE, intake_scope_allows
from long_video_routes import _NO_STORE, _authorization, _problem

router = APIRouter(prefix="/projects", tags=["film-versions"])
_ONE_LOGO = threading.Lock()
MAX_BODY = 16 * 1024
MAX_SCRIPT_BODY = 768 * 1024
_STATUS = {"version_missing": 404, "film_missing": 404, "file_missing": 404, "versions_off": 404, "unavailable": 503, "logo_too_large": 413,
           "version_id_used": 409, "another_being_made": 409, "services_stopped": 409, "approval_not_proven": 409, "script_missing": 404, "confirm_mismatch": 409}


def _versions_table():
    from ledger_identity import managed_identity_credential
    return fv.open_table(os.environ, managed_identity_credential(os.environ["AZURE_CLIENT_ID"], os.environ))


def _versions_container():
    from azure.storage.blob import ContainerClient
    from ledger_identity import managed_identity_credential
    env = os.environ
    return ContainerClient.from_container_url(env["STUDIO_VERSIONS_CONTAINER"], credential=managed_identity_credential(env["AZURE_CLIENT_ID"], env),
                                              connection_timeout=5, read_timeout=60, retry_total=1)


def _queue():
    from azure.storage.queue import QueueClient
    from ledger_identity import managed_identity_credential
    env = os.environ
    return QueueClient.from_queue_url(env["STUDIO_FINISHING_QUEUE"], credential=managed_identity_credential(env["AZURE_CLIENT_ID"], env), retry_total=1)


def _on(project_id):
    """The limits, only for the one project that may have versions."""
    env = os.environ
    if env.get("STUDIO_FINISHING_PROJECT") != str(project_id) or not lv._r184_mode() or not fv.QUEUE.fullmatch(env.get("STUDIO_FINISHING_QUEUE", "")) or not fv.CONTAINER.fullmatch(env.get("STUDIO_VERSIONS_CONTAINER", "")) \
            or not env.get("STUDIO_REFERENCE_CONTAINER"):
        raise _problem(404, "versions_off")
    try:
        return fv.Limits(env)
    except fv.VersionRefused:
        raise _problem(404, "versions_off") from None


def _writes():
    if not intake_scope_allows(VERSION_SCOPE, "version"):
        raise _problem(503, "studio_intake_paused")


def _run(fn):
    """Every refusal is a fixed code; an unknown outcome is 503 and never a success."""
    def call():
        try:
            return fn()
        except voice.VoiceRefused as refused:                       # the line or shot it is about, never its words
            raise HTTPException(_STATUS.get(str(refused), 422), {"code": str(refused), **refused.where}, headers=_NO_STORE) from None
        except (fv.VersionRefused, fl.LogoRefused) as refused:
            raise _problem(_STATUS.get(str(refused), 422), str(refused)) from None
        except fv.VersionUncertain as unsure:
            raise _problem(503, str(unsure)) from None
        except AzureError:
            raise _problem(503, "unavailable") from None
    return run_in_threadpool(lv._r184_call, call)


def _owner_of(project, authorization):
    with lv._ledger_tables() as (owners, _):
        return lv._owner(project, authorization, table=owners)


async def _bytes(request, limit, code):
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > limit:
            raise _problem(413, code)
        raw.extend(chunk)
    return bytes(raw)


def _document(raw, keys):
    def once(pairs):
        if len({k for k, _ in pairs}) != len(pairs):
            raise ValueError
        return dict(pairs)
    try:
        doc = json.loads(raw, object_pairs_hook=once)
    except (ValueError, RecursionError):
        doc = None
    if type(doc) is not dict or set(doc) != keys:
        raise _problem(422, "invalid_request")
    return doc


# ------------------------------------------------------------------------------- the logo file
@router.post("/{project_id}/film-logos", status_code=201)
async def upload_logo(project_id: UUID, request: Request):
    """The file as the request body. Answers with what is kept: a new PNG's SHA-256 and size."""
    limits = _on(project_id)
    _writes()
    pid, authorization = str(project_id), _authorization(request)
    await _run(lambda: lv._setup_owner(pid, authorization))             # before the file is read
    raw = await _bytes(request, fl.MAX_UPLOAD, "logo_too_large")

    def keep():
        with _ONE_LOGO:
            data, *_ = fl.clean(raw)
        _count(pid, data, limits)                                   # before a byte is written
        with lv._reference_container() as container:
            fl.store(container, pid, data)
        return fl.facts(data)
    return JSONResponse(await _run(keep), status_code=201, headers=_NO_STORE)


@router.post("/{project_id}/film-logos/{logo}/treated", status_code=201)
async def treat_logo(project_id: UUID, logo: str, request: Request):
    """The stored logo without its plain background, or in white: kept as another logo, the first one unchanged."""
    limits = _on(project_id)
    _writes()
    pid, authorization = str(project_id), _authorization(request)
    doc = _document(await _bytes(request, MAX_BODY, "invalid_request"), {"remove_background", "white"})
    if any(type(v) is not bool for v in doc.values()):
        raise _problem(422, "invalid_request")

    def keep():
        lv._setup_owner(pid, authorization)
        with lv._reference_container() as container:
            before = fl.stored(container, pid, logo)
            with _ONE_LOGO:
                data, *_ = fl.clean(before, **doc)
            _count(pid, data, limits)
            fl.store(container, pid, data)
        return fl.facts(data)
    return JSONResponse(await _run(keep), status_code=201, headers=_NO_STORE)


# ------------------------------------------------------------------------------- the voice-over's text
@router.post("/{project_id}/film-scripts/parsed")
async def parse_script(project_id: UUID, request: Request):
    """Pasted text or a .txt file as lines and shots. Keeps nothing and costs nothing."""
    _on(project_id)
    _writes()
    pid, authorization = str(project_id), _authorization(request)
    doc = _document(await _bytes(request, MAX_SCRIPT_BODY, "script_too_long"), {"script"})

    def read():
        lv._setup_owner(pid, authorization)
        return {"lines": voice.parse(doc["script"])}
    return JSONResponse(await _run(read), headers=_NO_STORE)


@router.post("/{project_id}/film-scripts", status_code=201)
async def keep_script(project_id: UUID, request: Request):
    """The text the owner approved, in every language it will be spoken in: kept once under its own SHA-256."""
    limits = _on(project_id)
    _writes()
    pid, authorization = str(project_id), _authorization(request)
    doc = _document(await _bytes(request, MAX_SCRIPT_BODY, "script_too_long"), {"source", "lines"})

    def keep():
        lv._setup_owner(pid, authorization)
        data, name = voice.pack(doc)
        _keep_text(pid, data, name, limits)
        return {"script": name, "lines": len(doc["lines"]), "languages": sorted(doc["lines"][0]["text"])}
    return JSONResponse(await _run(keep), status_code=201, headers=_NO_STORE)


def _keep_text(project, data, name, limits):
    from azure.core.exceptions import ResourceExistsError
    from azure.storage.blob import ContentSettings
    _count(project, data, limits)
    with lv._reference_container() as container:
        try:
            container.get_blob_client(voice.blob_key(project, name)).upload_blob(data, overwrite=False, length=len(data), max_concurrency=1, metadata={},
                                                                                 content_settings=ContentSettings(content_type="application/json"))
        except ResourceExistsError:
            pass
        _script(container, project, name)                           # read back whole


def _script(container, project, name):
    if type(name) is not str or not voice.SHA.fullmatch(name):
        raise voice.VoiceRefused("script_missing")
    from azure.core.exceptions import ResourceNotFoundError
    blob = container.get_blob_client(voice.blob_key(project, name))
    try:
        size = blob.get_blob_properties()["size"]
    except ResourceNotFoundError:
        raise voice.VoiceRefused("script_missing") from None
    if not 0 < size <= 1024 * 1024:
        raise voice.VoiceRefused("script_changed")
    return film_words.unpack(_whole(container, {"key": voice.blob_key(project, name), "size_bytes": size, "sha256": name, "etag": blob.get_blob_properties()["etag"]}), name)


# ------------------------------------------------------------------------------- versions
def _base(project, authorization, quote_id, *, seen=True):
    """(owner, the exact original film) from the plan and the ledger's own receipt, never from the request."""
    import ledger_studio
    quote = lv._r184_quote(project, authorization, quote_id)
    client, _ = lv._r184_deps()
    try:
        final, committed = ledger_studio.delivery(client, os.environ, project, quote_id)
    except ledger_studio.StudioHeld as held:
        raise fv.VersionRefused("film_missing" if str(held) == "export_unavailable" else "unavailable") from None
    if seen:                                                         # nothing is made from a film that is held back
        lv.may_be_seen(project, lambda: [final["sha256"]], lv.finished_at(quote, committed))
    return quote.owner_id, {"quote_id": quote_id, "blob_key": final["blobKey"], "blob_etag": final["blobEtag"], "size_bytes": final["sizeBytes"],
                            "sha256": final["sha256"], "seconds": quote.film_seconds, "shots": [s.duration_s for s in quote.film_slots]}


def _count(project, data, limits):
    from hashlib import sha256
    fv.Store(_versions_table()).count_upload(project, sha256(data).hexdigest(), len(data), limits)


def count_picture(project, data):
    """A reference picture, in the same storage limit. Refusals carry the same fixed codes."""
    try:
        _count(project, data, fv.Limits(os.environ))
    except fv.VersionRefused as refused:                           # without the limit's settings, pictures are off too
        code = str(refused)
        raise _problem(422, "reference_images_off" if code == "versions_off" else code) from None
    except (fv.VersionUncertain, AzureError):
        raise _problem(503, "versions_unavailable") from None


def _one(project, authorization, doc):
    """5.5 (R243): the one file for a voice-over that is finished already. Made by copying its own files, named here with
    their fingerprints: nothing is spoken again and no service can be called."""
    try:
        source = str(UUID(doc["from"])) if type(doc["from"]) is str else None
    except ValueError:
        source = None
    if not one_file_on() or source is None or any(doc[k] is not None for k in ("logo", "voice", "words")):
        raise fv.VersionRefused("invalid_request")
    store, owner = fv.Store(_versions_table()), _owner_of(project, authorization)
    v = store.owned(project, owner, source)
    if v["state"] != fv.READY or v["kind"] != "voice" or v["base"]["quote_id"] != doc["quote_id"]:
        raise fv.VersionRefused("version_missing")
    _version_may_be_seen(project, v)                                  # 5.5 (R199): nothing is copied out of files that are held back
    owner, base = _base(project, authorization, v["base"]["quote_id"])
    if (owner, base) != (v["owner"], v["base"]):
        raise fv.VersionRefused("film_missing")
    others = [x for x in store.listed(project, owner) if x["kind"] == "one" and x["state"] == fv.READY and x["settings"]["one"]["from"] == source and x["id"] != doc.get("version_id")]
    if v["settings"]["voice"].get("together") or others:
        raise fv.VersionRefused("one_file_there")
    files, spoken = {f["name"]: f for f in v["receipt"]["files"]}, v["settings"]["voice"]
    codes = [r["language"] for r in spoken["languages"]]
    names = [f"voice-{c}.mp4" for c in codes] + [f"captions-{c}.srt" for c in codes if spoken["captions"]]
    if not set(names) <= set(files):
        raise fv.VersionRefused("file_missing")
    settings = {"one": {"from": source, "languages": codes, "captions": spoken["captions"], "files": [{k: files[n][k] for k in ("name", "size_bytes", "sha256")} for n in names]}}
    fv.one_file_fits("one", base, settings)
    return owner, base, settings, fv.settings_digest("one", base, settings)


def _plan(project, authorization, doc, sure=None):
    """``sure``: a list that gets everything that was checked for it, without its content."""
    sure = [] if sure is None else sure
    if doc["kind"] == "one":
        return _one(project, authorization, doc)
    parts = {k for k in ("logo", "voice", "words") if doc[k] is not None}
    if doc["kind"] not in fv.KINDS or parts not in _PARTS.get(doc["kind"], []) or type(doc["quote_id"]) is not str \
            or ("logo" in parts and (type(doc["logo"]) is not dict or set(doc["logo"]) != {"image", "appearances"})):
        raise fv.VersionRefused("invalid_request")
    try:
        quote_id = str(UUID(doc["quote_id"]))
    except ValueError:
        raise fv.VersionRefused("invalid_request") from None
    owner, base = _base(project, authorization, quote_id)
    settings = {}
    with lv._reference_container() as container:
        if "logo" in parts:
            picture = fl.stored(container, project, doc["logo"]["image"])
            sure.extend(lv.safe(project, lambda: [cs.Item("logo", None, picture, shrink=lv.smaller_picture)]))      # before a still, a price or a video shows it
            known = fl.facts(picture)
            settings["logo"] = fl.checked({**known, "appearances": doc["logo"]["appearances"]}, base["seconds"])
        about = doc["voice"] or doc["words"]
        script = _script(container, project, about["script"]) if type(about) is dict and "script" in about else None
    if "voice" in parts:
        if script is None or "schema" in script:
            raise voice.VoiceRefused("voice_settings_invalid")
        if type(doc["voice"]) is not dict or "together" in doc["voice"] or ("tone" in doc["voice"] and doc["voice"]["tone"] not in tones_on()):      # the first is never asked for: the server's own switch decides
            raise voice.VoiceRefused("voice_settings_invalid")
        settings["voice"] = voice.checked({**doc["voice"], **({"together": True} if one_file_on() else {})}, script, base["shots"])
        checked = cs.settings(os.environ) is not None
        if not checked and lv.check_began() is not None and {r["language"] for r in settings["voice"]["languages"]} & cs.BY_TEXT:
            raise cs.SafetyRefused("safety_unavailable")              # without its text checks such a voice-over could never be shown later
        settings["units"] = voice.all_units(settings["voice"], script, safety=checked)
    if "words" in parts:
        if type(doc["words"]) is dict and doc["words"].get("task") == "describe":
            raise voice.VoiceRefused("words_settings_invalid")       # only describe_film makes these
        settings["words"] = film_words.checked(doc["words"], script)
        if settings["words"]["task"] == "translate" and cs.settings(os.environ) is not None and len(settings["words"]["to"]) * len(script["lines"]) > cs.MAX_ITEMS:
            raise voice.VoiceRefused("script_too_long")              # said before it is paid: so much cannot be checked in one reading
        settings["units"] = film_words.units(settings["words"], script)
    if about is not None:
        sure.extend(lv.safe(project, lambda: _said(doc["voice"], settings, script)))
        now = fv.Limits(os.environ).services
        if not services_on() or now is None:
            raise fv.VersionRefused("services_off")
        settings["services"] = now
    if settings.get("voice", {}).get("together"):                    # the whole plan is looked at before any speech is paid
        fv.one_file_fits("voice", base, settings)
        if voice.run_seconds(script, [r["language"] for r in settings["voice"]["languages"]], base["seconds"], "logo" in settings,
                             longer=lambda c: voice.slower(settings["voice"], c), safety=cs.settings(os.environ) is not None) > ONE_RUN:
            raise fv.VersionRefused("too_much_for_one_run")
    return owner, base, settings, fv.settings_digest(doc["kind"], base, settings)


def _said(spoken, settings, script):
    """5.5 (R194): everything that a service will read, speak or show. For a language that Azure's check was not made for, the
    job also checks a translation back into English, before it speaks anything."""
    words = settings.get("words")
    if words is not None and words["task"] == "logo":
        return [cs.Item("description", None, words["description"])]
    if spoken is None:
        codes = [words["language"]] if words["task"] == "shorten" else [script["source"]]
    else:
        codes = sorted({r["language"] for r in settings["voice"]["languages"]} | {script["source"]})
    return cs.script_items(script, codes)


ONE_RUN = 780                                                       # of the job's 840 seconds
# what each kind is made of
_PARTS = {"film": [{"logo"}], "stills": [{"logo"}], "voice": [{"voice"}, {"voice", "logo"}], "words": [{"words"}]}


def services_on():
    """The rollout sets this only together with the services, versions and prices that the job has too."""
    return os.environ.get("STUDIO_FINISHING_SERVICES") == "1"


def hd_on(limits):
    """5.5 (R256): the high-definition voices are offered and accepted only with a price of their own."""
    return services_on() and limits.services is not None and "speech_hd" in limits.rates


def tones_on():
    """5.5 (R256): the tones that the owner heard and accepted, named in one setting: "calm,warm"."""
    asked = [t for t in os.environ.get("STUDIO_VOICE_TONES", "").split(",") if t]
    return asked if asked and len(set(asked)) == len(asked) and set(asked) <= set(voice.TONES) else []


def one_file_on():
    """5.5 (R243): every new voice-over also gets the one file with all its languages. Set only after the job, the gateway and
    Studio that know it are installed. Off, each answer, digest and price is the one of 5.4.4."""
    return os.environ.get("STUDIO_FILM_ONE_FILE") == "1"


def _notice(project, doc, settings, base):
    """For every language, the lines that will probably not fit: said before anything is paid."""
    if "voice" not in settings:
        return []
    with lv._reference_container() as container:
        script = _script(container, project, settings["voice"]["script"])
    return [voice.summary(r["language"], bad) for r in settings["voice"]["languages"] if (bad := voice.estimate(script, base["shots"], r["language"], voice.slower(settings["voice"], r["language"])))]


def _view(v, now=None):
    """What Studio may see of a version: no storage name, no ETag. An intent past its time can never be approved any more,
    whether or not its message still comes to say so."""
    if v["state"] == fv.INTENT and now is not None and now >= datetime.fromisoformat(v["intentEndsAt"]):
        v = {**v, "state": fv.EXPIRED, "reason": "approval_too_late", "endedAt": v["intentEndsAt"]}
    done = v["receipt"]
    return {"version_id": v["id"], "kind": v["kind"], "quote_id": v["base"]["quote_id"], "seconds": v["base"]["seconds"], "state": v["state"], "reason": v["reason"],
            "created_at": v["createdAt"], "ended_at": v["endedAt"], "maximum_micro": v["maximum"], "settings": v["settings"], "settings_digest": v["digest"],
            "notes": v["notes"], "files": [{k: f[k] for k in ("name", "type", "size_bytes", "sha256")} for f in done["files"]] if done else []}


_ASK = {"kind", "quote_id", "logo", "voice", "words"}


def _asked(raw, more=frozenset()):
    """Only a request for the one file of a finished voice-over (5.5) also names that version."""
    try:
        one = json.loads(raw).get("kind") == "one"
    except (ValueError, RecursionError, AttributeError):
        one = False
    return _document(raw, _ASK | more | ({"from"} if one else set()))


@router.post("/{project_id}/film-versions/preview")
async def preview_version(project_id: UUID, request: Request):
    """What the owner will confirm: the settings' digest and the most this can cost. Writes nothing."""
    limits = _on(project_id)
    _writes()
    pid, authorization = str(project_id), _authorization(request)
    doc = _asked(await _bytes(request, MAX_BODY, "invalid_request"))

    def look():
        store = fv.Store(_versions_table())
        _, base, settings, digest = _plan(pid, authorization, doc)
        limits.current(store.clock())
        _aside(pid, base, settings, doc["kind"], None)
        if fv.one_file_room(doc["kind"], base, settings):
            store.room_for(pid, limits, doc["kind"], base, settings)
        return {"kind": doc["kind"], "quote_id": base["quote_id"], "seconds": base["seconds"], "settings": settings, "settings_digest": digest,
                "probably_too_long": _notice(pid, doc, settings, base), "maximum_micro": limits.maximum(doc["kind"], settings), "money": store.money(pid, limits),
                "approve_before": (store.clock() + fv.INTENT_FOR).isoformat()}
    return JSONResponse(await _run(look), headers=_NO_STORE)


def _aside(project, base, settings, kind, version):
    """5.5: the check of the finished files is paid for before the work is. ``version`` None: only whether it could be. The one
    file of a finished voice-over holds only copies of checked files, so nothing is looked at for it."""
    spoken = [r["language"] for r in settings["voice"]["languages"]] if "voice" in settings else []
    films = len(spoken) or (1 if kind == "film" else 0)
    if films:
        lv.set_aside(f"version:{version}", project, base["seconds"], len(base["shots"]), films=films, write=version is not None,
                     scene=bool(spoken) and settings["voice"]["scene_percent"] > 0 and bool(set(spoken) & cs.BY_TEXT))


def _before(doc, now):
    """When the price that is being approved ends: the time the preview gave, never later than a new one would get."""
    try:
        at = datetime.fromisoformat(doc["approve_before"]) if type(doc["approve_before"]) is str else None
        if at is None or at.utcoffset() is None:
            raise ValueError
    except ValueError:
        raise fv.VersionRefused("invalid_request") from None
    return min(at, now + fv.INTENT_FOR)


@router.post("/{project_id}/film-versions", status_code=202)
async def approve_version(project_id: UUID, request: Request):
    """The owner's approval of exactly the previewed settings and maximum. Safe to repeat with the same ID."""
    limits = _on(project_id)
    _writes()
    pid, authorization = str(project_id), _authorization(request)
    doc = _asked(await _bytes(request, MAX_BODY, "invalid_request"), {"version_id", "settings_digest", "maximum_micro", "approve_before"})

    def approve():
        sure = []
        owner, base, settings, digest = _plan(pid, authorization, doc, sure)
        if (doc["settings_digest"], doc["maximum_micro"]) != (digest, limits.maximum(doc["kind"], settings)) or type(doc["maximum_micro"]) is not int:
            raise fv.VersionRefused("confirm_mismatch")
        store = fv.Store(_versions_table())
        limits.current(store.clock())
        if not fv._uuid(doc["version_id"]):
            raise fv.VersionRefused("version_invalid")
        _aside(pid, base, settings, doc["kind"], doc["version_id"])
        if sure:                                                     # the last thing before the approval is written: all of it at once
            lv.admit(pid, f"version:{doc['version_id']}", digest, sure)
        v = store.begin(doc["version_id"], project=pid, owner=owner, kind=doc["kind"], base=base, settings=settings, limits=limits, before=_before(doc, store.clock()))
        return _view(_send(store, v, limits))
    return JSONResponse(await _run(approve), status_code=202, headers=_NO_STORE)


# ------------------------------------------------------------------------------- what a finished video is
TRIES = 3


@router.post("/{project_id}/film-descriptions", status_code=202)
async def describe_film(project_id: UUID, request: Request):
    """A name and one sentence for one finished video, from its own prompts. The owner decided once that Studio writes
    these; each counts against the small daily limit. One a video: asking again gives the one there is, and after a
    failure at most one new try a day, three in all. The row that says so belongs to the video, not to any list."""
    limits = _on(project_id)
    _writes()
    pid, authorization = str(project_id), _authorization(request)
    doc = _document(await _bytes(request, MAX_BODY, "invalid_request"), {"quote_id"})

    def describe():
        try:
            quote_id = str(UUID(doc["quote_id"])) if type(doc["quote_id"]) is str else None
        except ValueError:
            quote_id = None
        if quote_id is None:
            raise fv.VersionRefused("invalid_request")
        owner, store = _owner_of(pid, authorization), fv.Store(_versions_table())
        for _ in range(8):
            now = store.clock()
            tries, etag = store.description(pid, owner, quote_id)
            if tries:
                last = store.owned(pid, owner, tries[-1]["id"])       # written together with its try
                if last["state"] == fv.INTENT and now < datetime.fromisoformat(last["intentEndsAt"]) - fv.SURE:
                    return _view(_send(store, last, limits), now)       # its message or approval was lost: both again, for the same one
                if store._open(last, now) or last["state"] == fv.READY or len(tries) >= TRIES or tries[-1]["day"] == now.date().isoformat():
                    return _view(last, now)
            if not services_on() or limits.services is None:
                raise fv.VersionRefused("services_off")
            limits.current(now)
            quote = lv._r184_quote(pid, authorization, quote_id)
            _, base = _base(pid, authorization, quote_id)
            data, name = film_words.prompts(quote.shared_brief, [x["prompt"] for x in lv.film_prompts(pid, authorization, quote)])
            text = film_words.unpack(data, name)
            words = film_words.checked({"task": "describe", "script": name}, text)
            settings = {"words": words, "units": film_words.units(words, text), "services": limits.services}
            sure = lv.safe(pid, lambda: [cs.Item("shot" if n else "look", n or None, t) for n, t in enumerate([text["look"], *text["shots"]]) if t.strip()])
            money = store.money(pid, limits)                        # a full day's limit does not use up a try
            if money["preview_spent_micro"] + money["preview_reserved_micro"] + limits.maximum("words", settings) > limits.previews:
                raise fv.VersionRefused("preview_limit_reached")
            _keep_text(pid, data, name, limits)
            new = {"id": str(uuid5(NAMESPACE_URL, f"film-description:{pid}:{quote_id}:{len(tries) + 1}")), "day": now.date().isoformat()}
            if sure:
                lv.admit(pid, f"version:{new['id']}", fv.settings_digest("words", base, settings), sure)
            v = store.begin(new["id"], project=pid, owner=owner, kind="words", base=base, settings=settings, limits=limits, tries=(tries, etag, new))
            if v is None:
                continue
            return _view(_send(store, v, limits), now)
        raise fv.VersionUncertain("versions_busy")
    return JSONResponse(await _run(describe), status_code=202, headers=_NO_STORE)


def _send(store, v, limits):
    """First the message, then the approval: an approved version always has its message."""
    if v["state"] != fv.INTENT:
        return v
    try:
        with _queue() as queue:
            queue.send_message(v["id"], time_to_live=-1)
    except AzureError:
        raise fv.VersionUncertain("versions_unavailable") from None
    return store.approve(v["id"], limits)


# ------------------------------------------------------------------------------- is a finished video safe to show (R197 to R199)
LOOKS_AT_MOST, TRIES_AT_MOST, NOT_AT_ONCE = 6, 60, timedelta(minutes=10)


def _films_of(v):
    """[(name, size, SHA-256, language)] of every MP4 that has to pass before ``v`` may be seen. The one file with all languages
    holds only copies of the others, so they decide for it."""
    if v["kind"] == "one":
        return [(f["name"], f["size_bytes"], f["sha256"], f["name"][6:-4]) for f in v["settings"]["one"]["files"] if f["name"].endswith(".mp4")]
    return [(f["name"], f["size_bytes"], f["sha256"], f["name"][6:-4] if v["kind"] == "voice" else None) for f in v["receipt"]["files"]
            if f["type"] == "video/mp4" and f["name"] != "voice-all.mp4"]


def _copies_of(v):
    """The one file with all languages in ``v``, in the same form. It holds only exact copies of the others, which the job compared
    before it stored the file; so it is not looked at again, but it gets a verdict, and if need be a release, of its own."""
    return [(f["name"], f["size_bytes"], f["sha256"], None) for f in v["receipt"]["files"] if f["name"] == "voice-all.mp4"]


def _copied(checks, project, v):
    for _, _, sha, _ in _copies_of(v):
        checks.copied(project, sha, [s for _, _, s, _ in _films_of(v)])


def _made(project, v):
    """When the files of ``v`` were finished. The one file made later from a finished voice-over has its own date too: it holds
    only copies, but it is a new file, and what it copies is checked first when that was never done (V10, round 3)."""
    return datetime.fromisoformat(v["endedAt"])


def _stills_may_be_seen(project, v):
    """Each of these pictures was checked by itself, by its exact bytes, unless they are from before the check began."""
    began = lv.check_began()
    if began is None:
        return
    store = cs.Store(_versions_table())
    if lv.from_before(store, began, _made(project, v)):
        return
    for f in v["receipt"]["files"]:
        store.picture_may_be_seen(project, f["sha256"])


def _version_may_be_seen(project, v, name=None):
    """``name``: one file alone. Otherwise every language's."""
    def shas():
        if name is None:
            return [s for _, _, s, _ in _films_of(v)]
        _copied(cs.Store(_versions_table()), project, v)
        return [s for n, _, s, _ in [*_films_of(v), *_copies_of(v)] if n == name] or ["0" * 64]
    lv.may_be_seen(project, shas, lambda: _made(project, v))


@router.post("/{project_id}/film-checks", status_code=202)
async def check_film(project_id: UUID, request: Request):
    """Studio asks this by itself for every finished video and version. It answers with the state; if there is none yet, it
    puts one look into the queue. Its compute counts against the daily limit, Azure's check against its own. What could
    not be checked may be looked at again, ``LOOKS_AT_MOST`` times in all, without rendering or speaking again."""
    import content_safety as safety
    limits = _on(project_id)
    _writes()
    pid, authorization = str(project_id), _authorization(request)
    doc = _document(await _bytes(request, MAX_BODY, "invalid_request"), {"quote_id", "version_id", "again"})

    def look():
        ids = [doc["quote_id"]] + ([doc["version_id"]] if doc["version_id"] is not None else [])
        if not all(fv._uuid(i) for i in ids) or type(doc["again"]) is not bool:
            raise fv.VersionRefused("invalid_request")
        began = lv.check_began()
        if began is None:
            raise fv.VersionRefused("versions_off")
        owner, base = _base(pid, authorization, doc["quote_id"], seen=False)
        store, checks = fv.Store(_versions_table()), safety.Store(_versions_table())
        import ledger_studio
        v, files, source = None, [("film.mp4", base["size_bytes"], base["sha256"], None)], None
        if doc["version_id"] is not None:
            v = store.owned(pid, owner, doc["version_id"])
            if v["state"] != fv.READY or v["kind"] not in ("film", "voice", "one") or v["base"] != base:
                raise fv.VersionRefused("version_missing")
            made, files, source = _made(pid, v), _films_of(v), v["settings"]["one"]["from"] if v["kind"] == "one" else v["id"]
        else:
            client, _ = lv._r184_deps()
            made = lv.finished_at(lv._r184_quote(pid, authorization, doc["quote_id"]), ledger_studio.delivery(client, os.environ, pid, doc["quote_id"])[1])

        def answer(state, findings=()):
            out = {"quote_id": doc["quote_id"], "version_id": doc["version_id"], "state": state, "findings": list(findings)}
            override, part = os.environ.get("STUDIO_SAFETY_OVERRIDE") == "1", state == "refused" and any(not free and (s is None or not safety.final(s)) for s, free in seen)
            if state == "refused" and (override or part):            # R259: what ADMIN may look at and release, and whether another look may help
                out["incomplete"] = part
                out["may_release"] = [] if not override else [{"item": f[2], "language": f[3]} for f in files if checks.may_be_released(pid, f[2])]
            return out
        if lv.from_before(checks, began, made):
            return answer("before")
        if v is not None and _copies_of(v):
            _copied(checks, pid, v)
            if all((s := checks.verdict(pid, f[2])) is not None and safety.final(s) for f in _copies_of(v)):       # only then every part has a final one
                files = _copies_of(v) if v["kind"] == "one" else [*files, *_copies_of(v)]
        seen = [(checks.verdict(pid, f[2]), checks.released(pid, f[2])) for f in files]
        held = [x for s, free in seen if s and s["state"] == safety.REFUSED and not free for x in s["findings"]]
        open_ = [f for f, (s, free) in zip(files, seen) if not free and (s is None or not safety.final(s)) and f[0] != "voice-all.mp4"]
        if held and not (doc["again"] and open_):                    # one refused language never stops the look at another
            return answer("refused", held)
        if not open_:
            return answer("released" if any(free for _, free in seen) else "passed")
        unsure = any(s is not None for s, free in seen if not free and (s is None or not safety.final(s)))
        settings = {"check": {"version": source, "files": [{"name": n, "size_bytes": size, "sha256": sha, "language": code} for n, size, sha, code in open_]}}
        ran, last = 0, None
        for n in range(1, TRIES_AT_MOST + 1):
            vid = str(uuid5(NAMESPACE_URL, f"film-check:{safety.POLICY}:{pid}:{doc['quote_id']}:{doc['version_id']}:{n}"))
            have = store.get(vid)
            if have is not None and store._open(have, store.clock()):
                if have["state"] == fv.INTENT and store.clock() < datetime.fromisoformat(have["intentEndsAt"]) - fv.SURE:
                    _send(store, have, limits)                       # its message or its approval was lost
                return answer("checking")
            if have is not None:                                     # only a look that really took place counts, and only for its day:
                ran, last = ran + (have["state"] == fv.READY and have["createdAt"][:10] == store.clock().date().isoformat()), have      # a long outage locks nothing for good
                if ran >= LOOKS_AT_MOST:
                    return answer("unchecked")
                continue
            if last is not None and last["state"] != fv.READY and store.clock() < datetime.fromisoformat(last["endedAt"] or last["intentEndsAt"]) + NOT_AT_ONCE:
                return answer("unchecked")                           # what stopped it, a limit for example, is probably still there
            if last is not None and last["state"] == fv.READY and store.clock() < datetime.fromisoformat(last["endedAt"]) + safety.PATIENCE:
                return answer("unchecked")                           # a part without an answer is not asked again so soon; no look is used up for it
            if (n > 1 or unsure) and not doc["again"]:                # a second look only when somebody asks for it
                return answer("unchecked")
            if safety.settings(os.environ) is None:                  # switched off later: held back stays held back
                return answer("unchecked")
            limits.current(store.clock())
            v = store.begin(vid, project=pid, owner=owner, kind="check", base=base, settings=settings, limits=limits)
            _send(store, v, limits)
            return answer("checking")
        return answer("unchecked")
    return JSONResponse(await _run(look), status_code=202, headers=_NO_STORE)


_NOT_INSTALLED = {"installed": False}


def _services_project(project_id):
    """The one project, whatever else is wrong with the settings. None: the deployment itself says that this part is not
    installed ("none"); the table must agree. A missing or odd value is unknown, never "not installed"."""
    named = os.environ.get("STUDIO_FINISHING_PROJECT", "")
    if named == "none":
        return None
    if not fv._uuid(named):
        raise _problem(503, "services_unknown")
    if named != str(project_id):
        raise _problem(403, "project_owner_required")
    return named


def _services(store, project, owner):
    """What the owner sees next to Stop and Start."""
    held, waiting = store.open_work(project)
    now, mine = store.clock(), store.listed(project, owner)
    failed = [v for v in mine if v["state"] == fv.FAILED and v["kind"] != "check" and v["endedAt"] and now - datetime.fromisoformat(v["endedAt"]) < timedelta(days=1)]
    try:
        money = store.money(project, _on(project))
    except HTTPException:                                           # nothing new can be approved then; Stop does not need them
        money = None
    b = store.state(project)
    return {"stopped": b["stoppedAt"] is not None, "stopped_at": b["stoppedAt"], "running": len(held), "waiting": len(waiting),
            "running_until": max((d["leaseEndsAt"] for d in held), default=None), "runs_today": b["runs"],
            "failed": [{"version_id": v["id"], "kind": v["kind"], "reason": v["reason"], "ended_at": v["endedAt"]} for v in failed[:10]],
            "money": money, "as_of": now.isoformat()}


async def _switch(project_id, request, change):
    authorization = _authorization(request)

    def switch():
        owner, pid = _owner_of(str(project_id), authorization), _services_project(project_id)
        store = fv.Store(_versions_table())
        if pid is None and not store.anything_installed():
            return _NOT_INSTALLED
        if pid is None or not store.bound(pid):                     # the setting and the table disagree: nothing may be concluded
            raise fv.VersionUncertain("services_unknown")
        change(store, pid)
        return _services(store, pid, owner)
    return JSONResponse(await _run(switch), headers=_NO_STORE)


@router.get("/{project_id}/film-services")
async def read_services(project_id: UUID, request: Request):
    return await _switch(project_id, request, lambda store, pid: None)


@router.post("/{project_id}/film-services/stop")
async def stop_services(project_id: UUID, request: Request):
    """The owner's Stop needs no switch, limit or queue: only the table that every approval and run is bound to."""
    return await _switch(project_id, request, lambda store, pid: store.stop(pid))


@router.post("/{project_id}/film-services/start")
async def start_services(project_id: UUID, request: Request):
    _on(project_id)
    _writes()
    return await _switch(project_id, request, lambda store, pid: store.start(pid))


def _shown_when_on():
    """5.5 (R242, R188, R205): Studio shows "All approved jobs", the amounts of each shot and the Fal keys page only when this says so."""
    import fal_key_routes
    import find_work                                            # it reads this module too
    import long_video_money
    return {"work": find_work.on, "amounts": long_video_money.on, "keys": fal_key_routes.keys_on}


@router.get("/{project_id}/film-versions")
async def list_versions(project_id: UUID, request: Request):
    limits = _on(project_id)
    pid, authorization = str(project_id), _authorization(request)

    def read():
        store, owner = fv.Store(_versions_table()), _owner_of(pid, authorization)
        out = {"versions": [_view(v, store.clock()) for v in store.listed(pid, owner) if v["kind"] != "check"], "money": store.money(pid, limits), "as_of": store.clock().isoformat()}
        out |= {"safety": True} if lv.check_began() is not None else {}
        out |= {"segments": True} if film_segments.on(os.environ) else {}              # 5.5 (R220): Studio shows the page "Saved clips"
        out |= {k: True for k, on in _shown_when_on().items() if on(os.environ)}
        return out | ({"hd_voices": {c: list(names) for c, names in voice.HD.items()}} if hd_on(limits) else {}) | ({"tones": {c: tones_on() for c in sorted(voice.TONED)}} if hd_on(limits) and tones_on() else {}) | ({"one_file": True} if one_file_on() else {}) \
            | ({"prices": {"film": fv.MAX_RUNS["film"] * limits.run}} if os.environ.get("STUDIO_FILM_PRICES") == "1" else {})     # 5.5 (R241): an estimate for the page; only a preview can be approved
    return JSONResponse(await _run(read), headers=_NO_STORE)


@router.get("/{project_id}/film-versions/{version_id}")
async def read_version(project_id: UUID, version_id: UUID, request: Request):
    _on(project_id)
    pid, authorization = str(project_id), _authorization(request)

    def read():
        store = fv.Store(_versions_table())
        return _view(store.owned(pid, _owner_of(pid, authorization), str(version_id)), store.clock())
    return JSONResponse(await _run(read), headers=_NO_STORE)


@router.get("/{project_id}/film-versions/{version_id}/stills")
async def version_stills(project_id: UUID, version_id: UUID, request: Request):
    """The still pictures of one look at the settings, inside one private answer."""
    _on(project_id)
    pid, vid, authorization = str(project_id), str(version_id), _authorization(request)

    def read():
        import base64
        v = _finished(pid, authorization, vid, "stills")
        _base(pid, authorization, v["base"]["quote_id"])             # pictures of a film that is held back are held back too
        _stills_may_be_seen(pid, v)
        with _versions_container() as container:
            return {"version_id": vid, "stills": [{"name": f["name"], "jpeg": base64.b64encode(_whole(container, f)).decode()} for f in v["receipt"]["files"]]}
    return JSONResponse(await _run(read), headers=_NO_STORE)


def _suggested(asked, words):
    """5.5 (R194): the words that a service wrote, as things to check."""
    if words["task"] == "translate":
        return [cs.Item("line", n, t, code) for code, lines in sorted(words["lines"].items()) for n, t in enumerate(lines, 1)]
    if words["task"] == "shorten" and words["line"]:
        return [cs.Item("line", asked["line"], words["line"], asked["language"])]
    return [cs.Item("description", None, words[k]) for k in ("name", "about") if words["task"] == "describe" and words[k]]


def _finished(project, authorization, version_id, *kinds):
    v = fv.Store(_versions_table()).owned(project, _owner_of(project, authorization), version_id)
    if v["state"] != fv.READY or v["kind"] not in kinds:
        raise fv.VersionRefused("file_missing")
    return v


@router.get("/{project_id}/film-versions/{version_id}/words")
async def version_words(project_id: UUID, version_id: UUID, request: Request):
    """What a language task suggests. The owner decides what to do with it."""
    _on(project_id)
    pid, vid, authorization = str(project_id), str(version_id), _authorization(request)

    def read():
        v = _finished(pid, authorization, vid, "words")
        with _versions_container() as container:
            words = json.loads(_whole(container, v["receipt"]["files"][0]))
        if items := _suggested(v["settings"]["words"], words):        # what a service wrote is checked before anyone sees or uses it;
            lv.safe(pid, lambda: items)                              # without an answer it is asked again, and nothing is written twice
        return {"version_id": vid, "words": words}
    return JSONResponse(await _run(read), headers=_NO_STORE)


@router.get("/{project_id}/film-versions/{version_id}/captions")
async def version_captions(project_id: UUID, version_id: UUID, request: Request):
    """Every language's captions, for the player (WebVTT) and for download (SRT)."""
    _on(project_id)
    pid, vid, authorization = str(project_id), str(version_id), _authorization(request)

    def read():
        v = _finished(pid, authorization, vid, "voice")
        codes, no = [], None
        for c in [r["language"] for r in v["settings"]["voice"]["languages"]]:
            try:
                _version_may_be_seen(pid, v, f"voice-{c}.mp4")
                codes.append(c)
            except cs.SafetyRefused as refused:                      # a language that is held back takes only its own captions along
                no = refused
        if no is not None and not codes:
            raise no
        files = {f["name"]: f for f in v["receipt"]["files"]}
        with _versions_container() as container:
            return {"version_id": vid, "captions": [{"language": c, **{k: _whole(container, files[f"captions-{c}.{k}"]).decode() for k in ("vtt", "srt")}}
                                                    for c in codes if f"captions-{c}.vtt" in files]}
    return JSONResponse(await _run(read), headers=_NO_STORE)


@router.get("/{project_id}/film-versions/{version_id}/file/{language}")
async def version_language(project_id: UUID, version_id: UUID, language: str, request: Request):
    """The finished video in one language."""
    return await _video(project_id, version_id, request, f"voice-{language}.mp4", "voice", "one")


@router.get("/{project_id}/film-versions/{version_id}/file")
async def version_file(project_id: UUID, version_id: UUID, request: Request):
    """The finished video, only under its own receipt and the original film's."""
    return await _video(project_id, version_id, request, "version.mp4", "film")


async def _video(project_id, version_id, request, name, *kinds):
    from long_video_delivery import PublishedVideo, deliver
    from long_video_export_routes import _ManagedStream
    _on(project_id)
    pid, vid, authorization = str(project_id), str(version_id), _authorization(request)

    def open_file():
        from contextlib import ExitStack
        v = _finished(pid, authorization, vid, *kinds)
        _, base = _base(pid, authorization, v["base"]["quote_id"])
        if base != v["base"]:
            raise fv.VersionRefused("film_missing")
        _version_may_be_seen(pid, v, name)
        mine = [f for f in v["receipt"]["files"] if f["name"] == name and f["type"] == "video/mp4"]
        if len(mine) != 1:
            raise fv.VersionRefused("file_missing")
        f = mine[0]
        with ExitStack() as resources:
            container = resources.enter_context(_versions_container())
            receipt = PublishedVideo(pid, v["owner"], vid, f["size_bytes"], f["sha256"], f["etag"], f["key"])
            stream = _ManagedStream(deliver(container, receipt, project_id=pid, owner_id=v["owner"], ranges=request.headers.getlist("range"),
                                            if_ranges=request.headers.getlist("if-range"), max_bytes=500 * 1024 * 1024), resources)
            stream.resources = resources.pop_all()
            return stream
    return await _run(open_file)


def _whole(container, f):
    from hashlib import sha256

    from azure.core import MatchConditions
    from azure.core.exceptions import AzureError
    try:
        data = container.get_blob_client(f["key"]).download_blob(offset=0, length=f["size_bytes"] + 1, etag=f["etag"],
                                                                 match_condition=MatchConditions.IfNotModified, max_concurrency=1).readall()
    except AzureError:
        raise fv.VersionUncertain("versions_unavailable") from None
    if sha256(data).hexdigest() != f["sha256"]:
        raise fv.VersionRefused("file_missing")
    return data
