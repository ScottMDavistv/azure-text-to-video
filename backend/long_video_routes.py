"""Additive Release 5.0 preview, exact owner approval and ledger-read API. No dispatch."""

from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
import json
import os
import re
import threading
from uuid import UUID, uuid4

from azure.core.exceptions import AzureError
from azure.identity import ManagedIdentityCredential
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from api_access import dev_quote_mode_requested, dev_quote_request_permit, intake_scope_allows
from intake_scope import DEV_QUOTE_FLAG
from deadline_send import guarded_table_client
from long_video_cancel import CancellationHeld, cancel_original, read_cancellation
from long_video_plan import HAPPYWAN, PlanRejected, QuoteLimits, make_quote
from long_video_storage_names import (
    LEDGER_TABLE_ENV, TABLE_NAME, StorageNamesInvalid, split_required, storage_binding, table_names,
)
from long_video_reservations import (
    AdmissionRejected, approve, persist_quote, read_status, storage_binding_scope, valid_digest,
)
from project_access import Actor
from project_models import ProjectRole, ProjectStatus
from project_store import get_membership_role, get_project
from project_video_routes import verified_actor
from storage import JOBS_TABLE, STORAGE_ACCOUNT, get_jobs_table_client


router = APIRouter(prefix="/projects", tags=["long-video"])
_NO_STORE = {"Cache-Control": "private, no-store"}
_MAX_REQUEST_BYTES = 256 * 1024
_ONE_IMAGE = threading.Lock()
_MAX_JSON_DEPTH = 8
_CANCEL_PATH = "/projects/{project_id}/long-video/quotes/{quote_id}/cancel"


def _problem(status, code):
    return HTTPException(status, {"code": code}, headers=_NO_STORE)


def _owner(project_id, authorization, *, table=None, seen=None):
    """The proven project owner's user ID. ``seen``: a list that also receives the verified Actor."""
    try:
        if table is None:
            table = get_jobs_table_client()
        actor = verified_actor(table, authorization)
        if not isinstance(actor, Actor) or actor.authenticated is not True:
            raise _problem(403, "project_owner_required")
        project = get_project(table, project_id)
        if (project is None or project.project_id != project_id
                or project.status is not ProjectStatus.ACTIVE
                or get_membership_role(table, project_id, actor.user_id) is not ProjectRole.OWNER):
            raise _problem(403, "project_owner_required")
    except HTTPException as error:
        code = {401: "identity_required", 403: "project_owner_required"}.get(
            error.status_code, "long_video_unavailable")
        raise _problem(error.status_code, code) from None
    except (AzureError, ValueError, KeyError, TypeError):
        raise _problem(503, "long_video_unavailable") from None
    if seen is not None:
        seen.append(actor)
    return actor.user_id


def _unique_keys(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _invalid_constant(_value):
    raise ValueError("Non-JSON number")


def _check_depth(raw):
    """Count structural brackets only; the JSON parser still validates syntax."""
    depth = 0
    quoted = escaped = False
    for byte in raw:
        if quoted:
            if escaped:
                escaped = False
            elif byte == 92:  # backslash
                escaped = True
            elif byte == 34:  # double quote
                quoted = False
        elif byte == 34:
            quoted = True
        elif byte in (91, 123):  # [ or {
            depth += 1
            if depth > _MAX_JSON_DEPTH:
                raise ValueError("JSON nesting too deep")
        elif byte in (93, 125):  # ] or }
            depth -= 1
            if depth < 0:
                raise ValueError("Unbalanced JSON")


async def _read_plan(request, *, max_bytes=_MAX_REQUEST_BYTES):
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise _problem(415, "json_required")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > max_bytes:
            raise _problem(413, "plan_body_too_large")
        raw.extend(chunk)
    try:
        _check_depth(raw)
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys,
                          parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        raise _problem(422, "invalid_plan_json") from None


def _model_quote_flags(permit):
    from long_video_reservations import words_bound
    return {**({"bound": True} if words_bound() else {}),
            "model_quotes": os.getenv("ENABLE_V51_LONG_VIDEO_MODEL_QUOTES") == "true",
            "fixture_model": permit is not None and os.getenv("ENABLE_V51_LONG_VIDEO_FIXTURE_MODEL") == "true"}


@router.post("/{project_id}/long-video/quote")
async def quote_preview(project_id: UUID, request: Request):
    if os.getenv("ENABLE_V50_LONG_VIDEO_QUOTES") != "true":
        raise _problem(404, "long_video_unavailable")
    authorization = request.headers.getlist("authorization")
    if len(authorization) != 1:
        raise _problem(401, "identity_required")
    pid = str(project_id)
    owner_id = await run_in_threadpool(_owner, pid, authorization[0])
    # ChatGPT ed2dfea M6 and 1bd1ff2 Low: the preview saves nothing, but it answers
    # from exactly the storage readiness mint checks, so it refuses whenever mint would.
    _storage_ready()
    try:
        limits = QuoteLimits.from_env(os.environ)
    except PlanRejected:
        raise _problem(503, "quote_policy_unavailable") from None
    body = await _read_plan(request)
    permit = dev_quote_request_permit(request)
    _dev_quote_constraints(permit, "preview", pid, owner_id, body)
    try:
        quote = make_quote(body, project_id=pid, owner_id=owner_id, limits=limits,
                           now=datetime.now(timezone.utc), **_model_quote_flags(permit))
    except PlanRejected as error:
        if str(error) in {"quote_binding_invalid", "quote_clock_invalid", "quote_policy_invalid"}:
            raise _problem(503, "quote_policy_unavailable") from None
        raise _problem(422, str(error)) from None
    return JSONResponse(quote.preview(), headers=_NO_STORE)


def _dev_quote_constraints(permit, action, project, owner, body=None, quote=None):
    if permit is None:
        return
    if not permit.permits(action, project, quote):
        raise _problem(503, "studio_intake_paused")
    if owner != permit.owner_id:
        raise _problem(403, "project_owner_required")
    if action != "approve":
        shots = body.get("shots")
        if (not isinstance(shots, list) or len(shots) != 6
                or any(type(shot) is not dict or shot.get("duration_s") != 10 for shot in shots)
                or type(body.get("concurrency", 1)) is not int or body.get("concurrency", 1) != 1):
            raise _problem(422, "dev_quote_requires_six_ten_second_shots")


def _reservation_gate(*, write, permit=None, action=None, project=None, quote=None, scope_action=None):
    if (os.getenv("ENABLE_V50_LONG_VIDEO_QUOTES") != "true"
            or os.getenv("ENABLE_V50_LONG_VIDEO_RESERVATIONS") != "true"):
        raise _problem(404, "long_video_unavailable")
    if not write:
        return
    paused = os.getenv("STUDIO_INTAKE_PAUSED")
    # Release 5.2.1 (ChatGPT Medium 1): cancel is the durable live stop. It is
    # admitted in every intake state, the hard stop included, outside Dev quote
    # mode. Ownership is still checked inside the cancel itself.
    if scope_action == "cancel" and permit is None and not dev_quote_mode_requested():
        return
    # Release 5.2 (ChatGPT review Low 2): this gate stands on its own rather
    # than relying on the middleware. The hard stop refuses before any permit
    # is considered; Dev quote mode always needs its exact permit; otherwise
    # paused (or unset) intake admits only the named scope's listed actions.
    if paused == "all":
        raise _problem(503, "studio_intake_paused")
    if permit is not None or dev_quote_mode_requested():
        # ChatGPT re-review R2-L1: re-check what the middleware checked before it
        # issued the permit (exact Dev flag, intake paused "true"), so a direct
        # caller holding a passing permit cannot write with Dev mode off or with
        # the pause unset or open.
        if (permit is None or os.getenv(DEV_QUOTE_FLAG) != "true" or paused != "true"
                or not permit.permits(action, project, quote)):
            raise _problem(503, "studio_intake_paused")
    elif paused != "false" and not intake_scope_allows("long-video-quotes", scope_action):
        raise _problem(503, "studio_intake_paused")


def _cancel_is_mounted(request):
    # Fail closed even if flags are on when a different app composition omits
    # cancellation. Requiring the exact endpoint avoids a name-only placeholder.
    def mounted(routes, seen):
        for route in routes:
            if id(route) in seen:
                continue
            seen.add(id(route))
            if (getattr(route, "path", None) == _CANCEL_PATH
                    and getattr(route, "endpoint", None) is cancel_quote
                    and "POST" in (getattr(route, "methods", None) or ())):
                return True
            # Some FastAPI versions lazily wrap included routers.
            inner = getattr(route, "original_router", None)
            if inner is not None and not getattr(getattr(route, "include_context", None), "prefix", ""):
                # An included router already carries its own /projects prefix.
                if mounted(inner.routes, seen):
                    return True
        return False

    if not mounted(request.app.routes, set()):
        raise _problem(503, "reservation_cancellation_unavailable")


def _authorization(request):
    values = request.headers.getlist("authorization")
    if len(values) != 1:
        raise _problem(401, "identity_required")
    return values[0]


_TABLE_NAME = TABLE_NAME
# Release 5.2.2: the long-video ledger may live in its own table. When this
# setting is present, quote, reservation, cancel, attempt, settlement and export
# rows are read and written only there, and the jobs table (history, projects,
# memberships) is read for owner checks only, so the API needs no write access
# to it. Absent (and not required), the 5.2.1 behaviour is unchanged: one
# shared table. With V52_LONG_VIDEO_REQUIRE_LEDGER_SPLIT=true a missing ledger
# refuses instead of falling back (ChatGPT ed6f317 Medium 1). Names are checked
# by the validator the jobs and the setup role share (Medium 2).


def _storage_binding():
    """The pilot storage fingerprint for this API (None outside pilot mode); 503 when invalid."""
    try:
        return storage_binding(os.environ)
    except StorageNamesInvalid:
        raise _problem(503, "reservation_storage_unavailable") from None


def _binding_kw():
    binding = _storage_binding()
    return {} if binding is None else {"storage_binding": binding}


def _same_table(a, b):
    # Azure table names are case-insensitive.
    return a.lower() == b.lower()


def _ledger_table_name():
    """None for the shared 5.2.1 table, else a valid table distinct from the jobs and source tables."""
    try:
        if not split_required(os.environ) and LEDGER_TABLE_ENV not in os.environ:
            return None
        _jobs, name, _sources = table_names(os.environ)
    except StorageNamesInvalid:
        raise _problem(503, "reservation_storage_unavailable") from None
    if name is None or _same_table(name, JOBS_TABLE):
        raise _problem(503, "reservation_storage_unavailable")
    return name


def _reservation_settings(ledger_name=None):
    """(account, table name, client id) for one table, or 503; no I/O.

    The exact checks _reservation_table applies before opening anything, shared
    with the non-persisting preview so it refuses whenever mint would
    (ChatGPT 1bd1ff2, Low on preview readiness).
    """
    account = os.getenv("AZURE_STORAGE_ACCOUNT")
    jobs = os.getenv("AZURE_JOBS_TABLE")
    name = jobs if ledger_name is None else ledger_name
    client_id = os.getenv("AZURE_CLIENT_ID")
    try:
        if (not account or account != STORAGE_ACCOUNT or not re.fullmatch(r"[a-z0-9]{3,24}", account)
                or not name or not _TABLE_NAME.fullmatch(name)
                or (ledger_name is None and name != JOBS_TABLE)
                or (ledger_name is not None and (_same_table(name, JOBS_TABLE) or _same_table(name, jobs or "")))
                or not client_id or not UUID(client_id).int or str(UUID(client_id)) != client_id):
            raise ValueError
    except ValueError:
        raise _problem(503, "reservation_storage_unavailable") from None
    return account, name, client_id


def _storage_ready():
    """In pilot mode, everything mint checks before opening storage (account,
    table names, managed identity), without opening it. Outside pilot mode the
    preview keeps its 5.2.1 behaviour: only the split names are validated."""
    ledger_name = _ledger_table_name()
    if _storage_binding() is None:
        return
    _reservation_settings()
    _reservation_settings(ledger_name)


@contextmanager
def _reservation_table(ledger_name=None):
    """One table, the API's own identity; no implicit account or dev credential.

    Without a name: the jobs table (AZURE_JOBS_TABLE). With a name: the separate
    long-video ledger, which must differ from the jobs table.
    """
    account, name, client_id = _reservation_settings(ledger_name)
    with ManagedIdentityCredential(client_id=client_id) as credential:
        with guarded_table_client(endpoint=f"https://{account}.table.core.windows.net",
                                  table_name=name, credential=credential) as table:
            yield table


@contextmanager
def _ledger_tables():
    """(owner table, ledger table): one client for both when no separate ledger is set.

    Every quote read inside (status, approve, Stop and its readback, export)
    checks the quote's storage stamp against this API's own (ChatGPT 1bd1ff2, M9).
    """
    ledger_name = _ledger_table_name()
    binding = _storage_binding()
    with storage_binding_scope(binding):
        if ledger_name is None:
            with _reservation_table() as table:
                yield table, table
            return
        with _reservation_table() as owners, _reservation_table(ledger_name) as ledger:
            yield owners, ledger


def _admission_error(error):
    code = str(error)
    for status, codes in (
        (404, {"quote_not_found"}),
        (413, {"stored_plan_too_large"}),
        (422, {"invalid_quote_id", "quote_binding_invalid"}),
        (409, {"quote_not_current", "quote_policy_or_snapshot_changed", "insufficient_budget",
               "insufficient_paid_seconds", "reservation_contention"}),
        (503, {"reservation_unconfirmed", "reservation_unavailable", "quote_storage_unavailable",
               "stored_quote_invalid", "storage_binding_mismatch"}),
    ):
        if code in codes:
            return _problem(status, code)
    return _problem(503, "reservation_unavailable")


def _limits():
    try:
        return QuoteLimits.from_env(os.environ)
    except PlanRejected:
        raise _problem(503, "quote_policy_unavailable") from None


# ---- 5.4: the owner's reference images (reference_images). Off unless the container and address are set.
_IMAGE_PROBLEMS = {"unavailable": 503, "image_too_large": 413}


def _image_problem(refused):
    code = str(refused)
    return _problem(_IMAGE_PROBLEMS.get(code, 422), "reference_storage_unavailable" if code == "unavailable" else code)


def _reference_container():
    import reference_images
    return reference_images.open_container(os.environ)


def _split_images(rows):
    """(the shots without their ``images``, {shot number: images}) or 422. ``images``: SHA-256 names of images
    this project's owner uploaded. An address is never accepted from a request."""
    chosen = {n: r["images"] for n, r in enumerate(rows, 1) if type(r) is dict and "images" in r}
    if any(type(v) is not list or not 1 <= len(v) <= 4 or not all(type(x) is str for x in v) or len(set(v)) != len(v)
           for v in chosen.values()):
        raise _problem(422, "reference_images_invalid")
    return [{k: v for k, v in r.items() if k != "images"} if type(r) is dict else r for r in rows], chosen


_FORMAT_ON = threading.Event()          # it is never turned off again, so a "yes" is kept for this process


def _need_format():
    """5.4 rollback barrier: nothing an earlier release cannot read is written (a HappyWan quote, a picture, a
    grant) before the ledger holds the owner's confirmation that there is no way back past 5.4."""
    if not _r184_mode() or _FORMAT_ON.is_set():
        return
    from ledger_client import COMMITTED
    client, _ = _r184_deps()
    got = client.read("key_policy", {})
    if got.kind != COMMITTED:
        raise _problem(503, "ledger_unavailable")
    if not got.result["format54At"]:
        raise _problem(422, "format_not_enabled")
    _FORMAT_ON.set()


def _stored_images(chosen, *, project_id, owner_id, quote_id, now):
    """{shot number: reference documents, each with a new address}. Reads the private container only."""
    if not chosen:
        return None
    import ledger_studio
    import reference_images
    from long_video_plan import _QUOTE_LIFETIME
    if not _r184_mode():
        raise _problem(422, "reference_images_off")
    try:
        with _reference_container() as container:
            return reference_images.resolve(container, chosen, project_id=project_id, owner_id=owner_id, quote_id=quote_id,
                                            last_send=now + _QUOTE_LIFETIME + ledger_studio.APPROVAL_WINDOW - ledger_studio.QUOTE_LIFETIME,
                                            origin=os.environ.get(reference_images.ORIGIN_ENV),
                                            key=reference_images.signing_key(os.environ))
    except reference_images.ReferenceRefused as refused:
        raise _image_problem(refused) from None


def _grant_images(quote):
    """The grants of a new quote, recorded before the quote is stored. They open nothing by themselves."""
    if not any(s.references for s in quote.shots):
        return
    import ledger_studio
    import reference_images
    from ledger_identity import LedgerConfigError
    try:
        _, rows = _r184_deps()
        reference_images.create_grants(rows.table, quote, ledger_studio.last_send(quote))
    except (reference_images.ReferenceRefused, LedgerConfigError):
        raise _problem(503, "reference_storage_unavailable") from None


@router.post("/{project_id}/long-video/images", status_code=201)
async def upload_reference_image(project_id: UUID, request: Request):
    """One picture as the request body. Answers with its name (the SHA-256 of what is kept) and size."""
    import reference_images as ri
    if not _r184_mode() or not os.environ.get(ri.CONTAINER_ENV):
        raise _problem(404, "not_found")
    _reservation_gate(write=True, scope_action="mint")
    authorization = _authorization(request)
    pid = str(project_id)

    def allowed():                                                # before the picture is read
        _setup_owner(pid, authorization)
        _need_format()
    await run_in_threadpool(_r184_call, allowed)
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > ri.MAX_UPLOAD:
            raise _problem(413, "image_too_large")
        raw.extend(chunk)

    def run():
        try:
            with _ONE_IMAGE:                                      # one large picture in memory at a time
                data, width, height = ri.clean(bytes(raw))
            import film_version_routes                                # 5.4 part 2: no upload outside the storage limit
            film_version_routes.count_picture(pid, data)
            with _reference_container() as container:
                return {"image": ri.store(container, pid, data), "size_bytes": len(data), "width": width, "height": height}
        except ri.ReferenceRefused as refused:
            raise _image_problem(refused) from None
    return JSONResponse(await run_in_threadpool(_r184_call, run), status_code=201, headers=_NO_STORE)


reference_router = APIRouter()


@reference_router.api_route("/fal-reference", methods=["GET", "HEAD"], include_in_schema=False)
async def reference_image(request: Request):
    """For the Studio gateway only: Fal reading one image it was sent. The grant arrives in a header, so it is
    in no path and no access log. Every refusal is the same 404."""
    import reference_images as ri
    from ledger_identity import LedgerConfigError
    grants = request.headers.getlist("x-reference-grant")

    def run():
        if not _r184_mode() or not os.environ.get(ri.CONTAINER_ENV) or len(grants) != 1:
            return None
        try:
            if not ri.signed(ri.signing_key(os.environ), grants[0], datetime.now(timezone.utc)):
                return None                                       # before any storage or ledger call
            client, rows = _r184_deps()
            with _reference_container() as container:
                return ri.serve(rows.table, container, client, grants[0], body=request.method == "GET",
                                now=datetime.now(timezone.utc), key=ri.signing_key(os.environ))
        except (ri.ReferenceRefused, AzureError, LedgerConfigError, KeyError, ValueError, TypeError):
            return None
    got = await run_in_threadpool(run)
    if got is None:
        return Response(status_code=404, headers=_NO_STORE)
    data, size = got
    return Response(data or b"", media_type="image/jpeg", headers={**_NO_STORE, "Content-Length": str(size)})


def _mint(project_id, authorization, body, *, permit=None):
    gate = dict(permit=permit, action="mint", project=project_id) if permit else {}
    _reservation_gate(write=True, scope_action="mint", **gate)
    try:
        with _ledger_tables() as (owners, ledger):
            owner_id = _owner(project_id, authorization, table=owners)
            _dev_quote_constraints(permit, "mint", project_id, owner_id, body)
            chosen = {}
            if type(body) is dict and type(body.get("shots")) is list:
                rows, chosen = _split_images(body["shots"])
                body = {**body, "shots": rows}
            terms = dict(project_id=project_id, owner_id=owner_id, limits=_limits(), **_model_quote_flags(permit))
            quote = make_quote(body, now=datetime.now(timezone.utc), **terms)     # everything but the pictures
            if quote.per_shot:
                _need_format()
            if chosen:                                    # the same quote again, with its pictures' addresses
                images = _stored_images(chosen, project_id=project_id, owner_id=owner_id, quote_id=quote.quote_id, now=quote.issued_at)
                quote = make_quote(body, now=quote.issued_at, quote_id=quote.quote_id, references=images, **terms)
            _reservation_gate(write=True, scope_action="mint", **gate)
            _grant_images(quote)
            binding = _storage_binding()
            # Outside pilot mode the call is exactly 5.2.1's.
            persist_quote(ledger, quote, **({} if binding is None else {"storage_binding": binding}))
    except PlanRejected as error:
        if str(error) in {"quote_binding_invalid", "quote_clock_invalid", "quote_policy_invalid"}:
            raise _problem(503, "quote_policy_unavailable") from None
        raise _problem(422, str(error)) from None
    except AdmissionRejected as error:
        raise _admission_error(error) from None
    except AzureError:
        raise _problem(503, "reservation_unavailable") from None
    return {**quote.preview(), "state": "quoted"}


def _redo(project_id, authorization, base_id, body):
    """5.3: a new quote that renders only the replaced shots of a finished video and reuses its other clips.
    The owner sends positions, new prompts and (5.4) each new shot's length, images and the sound choice;
    everything else comes from the server's own records."""
    import ledger_studio
    _reservation_gate(write=True, scope_action="mint")
    base = _r184_quote(project_id, authorization, base_id)
    chosen = _replacements(body, len(base.film_slots))
    client, _ = _r184_deps()
    with _saved_videos() as container:
        film = ledger_studio.redo_film(client, container, base, set(chosen), silent=body["silent"])
    plan = {"shared_brief": body.get("shared_brief", base.shared_brief), "concurrency": 1,
            "shots": [{"prompt": chosen[p]["prompt"],
                       "duration_s": chosen[p].get("duration_s", base.film_slots[p - 1].duration_s)} for p in sorted(chosen)],
            **({"model_id": base.model_id} if base.model_id is not None else {}),
            **_redo_sound(base, body)}
    _, pictures = _split_images([chosen[p] for p in sorted(chosen)])
    now, new_id = datetime.now(timezone.utc), str(uuid4())
    if base.model_id == HAPPYWAN:
        _need_format()
    images = _stored_images(pictures, project_id=project_id, owner_id=base.owner_id, quote_id=new_id, now=now)
    try:
        with _ledger_tables() as (owners, ledger):
            if _owner(project_id, authorization, table=owners) != base.owner_id:
                raise _problem(403, "project_owner_required")
            quote = make_quote(plan, project_id=project_id, owner_id=base.owner_id, limits=_limits(),
                               now=now, quote_id=new_id, film=film, references=images, **_model_quote_flags(None))
            _reservation_gate(write=True, scope_action="mint")
            _grant_images(quote)
            persist_quote(ledger, quote, **_binding_kw())
    except PlanRejected as error:
        raise _problem(422, str(error)) from None
    return {**quote.preview(), "state": "quoted"}


def _redo_sound(base, body):
    """The sound of a redo. A model without the choice can only keep all its sound or be silent."""
    asked = body.get("sound")
    if base.model_id != HAPPYWAN:
        if asked == "scene":
            raise _problem(422, "sound_invalid")
        return {}
    if asked is None:
        asked = "silent" if body["silent"] else base.sound if base.sound in ("scene", "all") else "all"
    return {"sound": asked}


@contextmanager
def _saved_videos():
    """The private videos, read only. Without them no clip could be reused. 5.5 (R220): a clip in the bin is not there."""
    import film_segments
    import film_version_routes
    import long_video_hosted as hosted
    settings = hosted.export_settings()
    if settings is None:
        raise _problem(422, "redo_base_unavailable")
    with hosted.open_export_container(settings[0]) as container:
        yield film_segments.without_binned(container, os.environ, lambda: film_version_routes._versions_table())


def _replacements(body, places):
    """{position: that shot's row} from the request, or 422. Not every shot: that is simply a new video."""
    rows = body.get("replacements") if type(body) is dict else None
    if (type(body) is not dict or not {"replacements", "silent"} <= set(body) <= {"replacements", "silent", "shared_brief", "sound"}
            or type(body["silent"]) is not bool or type(rows) is not list or not 1 <= len(rows) < places
            or ("sound" in body and (type(body["sound"]) is not str or (body["sound"] == "silent") != body["silent"]))
            or not all(type(r) is dict and {"position", "prompt"} <= set(r) <= {"position", "prompt", "duration_s", "images"}
                       and type(r["position"]) is int
                       and 1 <= r["position"] <= places for r in rows)
            or len({r["position"] for r in rows}) != len(rows)):
        raise _problem(422, "redo_invalid")
    return {r["position"]: r for r in rows}


@router.post("/{project_id}/long-video/quotes/{quote_id}/redo", status_code=201)
async def redo_quote(project_id: UUID, quote_id: UUID, request: Request):
    if not _r184_mode():
        raise _problem(404, "not_found")
    _reservation_gate(write=True, scope_action="mint")
    authorization = _authorization(request)
    body = await _read_plan(request)
    result = await run_in_threadpool(_r184_call, lambda: _redo(str(project_id), authorization, str(quote_id), body))
    return JSONResponse(result, status_code=201, headers=_NO_STORE)


def _approve(project_id, authorization, quote_id, digest, *, permit=None):
    gate = dict(permit=permit, action="approve", project=project_id, quote=quote_id) if permit else {}
    _reservation_gate(write=True, scope_action="approve", **gate)
    closed_while_checked()
    try:
        with _ledger_tables() as (owners, ledger):
            owner_id = _owner(project_id, authorization, table=owners)
            _dev_quote_constraints(permit, "approve", project_id, owner_id, quote=quote_id)

            def reauthorize():
                _reservation_gate(write=True, scope_action="approve", **gate)
                if _owner(project_id, authorization, table=owners) != owner_id:
                    raise _problem(403, "project_owner_required")

            def quote_gate(quote):
                flags = _model_quote_flags(permit)
                if quote.model_id is not None and (
                    not flags["model_quotes"] or
                    (quote.model_id not in ("wan26-720p", "happywan-720p") and not flags["fixture_model"])
                ):
                    raise _problem(403, "model_quote_unavailable")

            return approve(ledger, project=project_id, owner=owner_id, quote_id=quote_id,
                           quote_digest=digest, limits=_limits(), reauthorize=reauthorize,
                           quote_gate=quote_gate, **_binding_kw())
    except AdmissionRejected as error:
        raise _admission_error(error) from None
    except AzureError:
        raise _problem(503, "reservation_unavailable") from None


def _status(project_id, authorization, quote_id):
    _reservation_gate(write=False)
    try:
        with _ledger_tables() as (owners, ledger):
            owner_id = _owner(project_id, authorization, table=owners)
            return read_status(ledger, project=project_id, owner=owner_id, quote_id=quote_id)
    except AdmissionRejected as error:
        raise _admission_error(error) from None
    except AzureError:
        raise _problem(503, "reservation_unavailable") from None


@router.post("/{project_id}/long-video/quotes", status_code=201)
async def create_quote(project_id: UUID, request: Request):
    permit = dev_quote_request_permit(request)
    gate = dict(permit=permit, action="mint", project=str(project_id)) if permit else {}
    _reservation_gate(write=True, scope_action="mint", **gate)
    _cancel_is_mounted(request)
    authorization = _authorization(request)
    body = await _read_plan(request)
    result = await run_in_threadpool(
        _mint, str(project_id), authorization, body, **({"permit": permit} if permit else {}))
    return JSONResponse(result, status_code=201, headers=_NO_STORE)


@router.post("/{project_id}/long-video/quotes/{quote_id}/approve")
async def approve_quote(project_id: UUID, quote_id: UUID, request: Request):
    if _r184_mode():                              # R184: the ledger is the only admission
        return await _r184_approve(str(project_id), str(quote_id), request)
    permit = dev_quote_request_permit(request)
    gate = dict(permit=permit, action="approve", project=str(project_id), quote=str(quote_id)) if permit else {}
    _reservation_gate(write=True, scope_action="approve", **gate)
    _cancel_is_mounted(request)
    authorization = _authorization(request)
    body = await _read_plan(request, max_bytes=1024)
    if type(body) is not dict or set(body) != {"quote_digest"} or not valid_digest(body["quote_digest"]):
        raise _problem(422, "quote_binding_invalid")
    result = await run_in_threadpool(
        _approve, str(project_id), authorization, str(quote_id), body["quote_digest"],
        **({"permit": permit} if permit else {}))
    return JSONResponse(result, headers=_NO_STORE)


@router.get("/{project_id}/long-video/quotes/{quote_id}")
async def get_quote_status(project_id: UUID, quote_id: UUID, request: Request):
    _reservation_gate(write=False)
    result = await run_in_threadpool(_status, str(project_id), _authorization(request), str(quote_id))
    return JSONResponse(result, headers=_NO_STORE)


def _cancel(project_id, authorization, quote_id, *, write):
    _reservation_gate(write=write, scope_action="cancel")
    try:
        with _ledger_tables() as (owners, ledger):
            owner = _owner(project_id, authorization, table=owners)

            def authorized(project, actor, quote):
                _reservation_gate(write=write, scope_action="cancel")
                return ((project, actor, quote) == (project_id, owner, quote_id)
                        and _owner(project, authorization, table=owners) == owner)

            scope = dict(project=project_id, owner=owner, quote_id=quote_id)
            if not write:
                result = read_cancellation(ledger, **scope, may_read=authorized)
            else:
                result = cancel_original(ledger, **scope, may_cancel=authorized,
                                         deadline=datetime.now(timezone.utc) + timedelta(seconds=55))
            # ChatGPT 5.2.1 Low: bind the answer to the exact project and quote,
            # so a relay can require the pair it sent.
            return {**result, "project_id": project_id, "quote_id": quote_id}
    except CancellationHeld as error:
        code = str(error)
        status = {"original_cancel_denied": 403, "original_cancel_contention": 409,
                  "original_cancel_publication_committed": 409}.get(code, 503)
        raise _problem(status, code) from None
    except AzureError:
        raise _problem(503, "original_cancel_read_unavailable") from None


@router.post("/{project_id}/long-video/quotes/{quote_id}/cancel")
async def cancel_quote(project_id: UUID, quote_id: UUID, request: Request):
    if _r184_mode():                              # R184: ledger first; no legacy reservation exists
        return await _r184_cancel(str(project_id), str(quote_id), request)
    _reservation_gate(write=True, scope_action="cancel")
    result = await run_in_threadpool(_cancel, str(project_id), _authorization(request), str(quote_id), write=True)
    return JSONResponse(result, headers=_NO_STORE)


@router.get("/{project_id}/long-video/quotes/{quote_id}/cancel")
async def get_quote_cancellation(project_id: UUID, quote_id: UUID, request: Request):
    _reservation_gate(write=False)
    result = await run_in_threadpool(_cancel, str(project_id), _authorization(request), str(quote_id), write=False)
    return JSONResponse(result, headers=_NO_STORE)


# ============================================================================ R184 mode (protocol v3)
# With R184_LONG_VIDEO_MODE=1 the approve and cancel routes go to the R184 ledger (ledger_studio):
# no 5.2.2 reservation is made or released; the owner confirms the ledger's preview with a delegated
# Ledger.Owner token (header X-Ledger-Owner-Token) and the preview's confirm hash. Off by default.
def _r184_mode():
    return os.environ.get("R184_LONG_VIDEO_MODE") == "1"


_CONNECT_WAITS = (1, 2)      # 5.3: a request answers within the gateway's limit; Studio asks again


def _r184_deps():
    """(ledger client as Ledger.Api, payload rows writer). Built per request from the deployment."""
    from azure.data.tables import TableServiceClient
    from ledger_identity import connect, managed_identity_credential
    from ledger_payload_rows import PayloadRows
    env = os.environ
    table = TableServiceClient(endpoint=f"https://{env['LEDGER_PAYLOAD_STORAGE_ACCOUNT']}.table.core.windows.net",
                               credential=managed_identity_credential(env["AZURE_CLIENT_ID"], env),
                               connection_timeout=2, read_timeout=3, retry_total=0
                               ).get_table_client(env["LEDGER_PAYLOAD_TABLE"])
    return connect(env, waits=_CONNECT_WAITS), PayloadRows(table)


def _r184_quote(project_id, authorization, quote_id, digest=None):
    """The stored, digest-checked quote (5.2.2 reader), for its owner only. 5.5 (R247): by its own frozen terms, so a
    lowered limit never closes a finished video or a cancel. Anything that leads to paid work asks ``_r184_admitted``."""
    from long_video_reservations import _check_storage_binding, _frozen_snapshot, _read_quote
    from long_video_plan import check_acknowledgment
    with _ledger_tables() as (owners, ledger):
        owner_id = _owner(project_id, authorization, table=owners)
        row = _read_quote(ledger, project_id, owner_id, quote_id)
        _check_storage_binding(row)
        quote = _frozen_snapshot(row, quote_id=quote_id, project=project_id, owner=owner_id)
    if digest is not None:
        try:
            check_acknowledgment(quote, project_id=project_id, owner_id=owner_id, quote_digest=digest,
                                 now=datetime.now(timezone.utc))
        except PlanRejected as error:
            raise _problem(422, str(error)) from None
    return quote


def _r184_admitted(project_id, authorization, quote_id, digest=None):
    """The stored quote on its way to paid work (preview, approval, and pressing either again): today's limits too."""
    from long_video_reservations import admitted
    return admitted(_r184_quote(project_id, authorization, quote_id, digest), _limits())


def _safety(project_id):
    """(store, client, settings) of the content check, or None while it is off. 5.5 (R157)."""
    import content_safety as cs
    conf = cs.settings(os.environ)
    if conf is None:
        return None
    from azure_post import SCOPE, post_once
    from film_version_routes import _versions_table
    from ledger_identity import managed_identity_credential
    env = os.environ
    cred = managed_identity_credential(env["AZURE_CLIENT_ID"], env)
    return cs.Store(_versions_table()), cs.Client(conf, lambda: cred.get_token(SCOPE).token, post_once), conf


def safe(project_id, items):
    """Every one of these has passed the content check, or it is refused here. ``items``: a function, called only when the
    check is on. Before a price can be approved and again at the approval: a decision that exists is only read. Returns them
    without their content, for ``admit``; an empty list while the check is off."""
    import content_safety as cs
    on = _safety(project_id)
    if on is not None:
        store, client, conf = on
        if (began := cs.since(os.environ)) is not None:
            store.cutover(began)                                  # kept with the first paid work that was checked, whatever is set later
        some = items()
        cs.check(some, project=project_id, store=store, client=client, conf=conf)
        return [cs.Known(i.kind, i.sha, i) for i in some]
    return []


def admit(project_id, work, about, items, sends=()):
    """The last thing before paid work is approved: everything that goes into it, once more and together (``Store.admit``)."""
    on = _safety(project_id)
    if on is not None:
        on[0].admit(project_id, work, about, items, sends)


def may_be_seen(project_id, shas, made_at, *, released=True):
    """5.5 (R199): a finished file is played, downloaded or worked on only when its own check passed or ADMIN released it.
    Files that were finished before the check began stay as they are; ``made_at``: when exactly this file was finished, by its
    receipt, or None when that is not known: then it is not "from before"; or a function that says it. ``shas``: a function. This
    does not ask whether the check is switched on now: what was held back stays held back."""
    began = check_began()
    if began is None:
        return
    import content_safety as cs
    from film_version_routes import _versions_table
    store = cs.Store(_versions_table())
    if not from_before(store, began, made_at() if callable(made_at) else made_at):
        store.may_be_seen(project_id, shas(), released=released)


def smaller_picture(data):
    """For a picture that is too large for Azure's check (ADMIN, December 31, 2026). The decision belongs to the original."""
    import content_safety as cs
    import reference_images
    try:
        return reference_images.smaller(data)
    except reference_images.ReferenceRefused:
        raise cs.SafetyRefused("safety_unavailable") from None


def check_began():
    """Since when finished videos need a check, or None: never. The setting, and without it the date that was kept with the first
    use: taking all settings away again shows nothing that was held back. "Never" needs the table's own answer that no date was
    kept. Without the table nobody knows, so nothing is shown (V10, round 3)."""
    import content_safety as cs
    began = cs.since(os.environ)
    if began is not None:
        return began
    if not os.environ.get("STUDIO_VERSIONS_TABLE"):
        raise cs.SafetyRefused("safety_unavailable")
    from film_version_routes import _versions_table
    return cs.Store(_versions_table()).kept_date()


def from_before(store, began, made_at):
    return made_at is not None and made_at < store.cutover(began)


def finished_at(quote, committed):
    """When the ledger recorded the finished file. A video from before 5.3 has no such record, only its entry in the fixed
    list of old videos: then the plan's own date stands for it."""
    if committed is None:
        return quote.issued_at
    try:
        at = datetime.fromisoformat(committed)
        return at if at.utcoffset() is not None else None
    except (TypeError, ValueError):
        return None


def set_aside(key, project_id, seconds, shots, *, films=1, scene=False, write=True):
    """5.5: before paid work is approved, the most that checking its result can cost is set aside, or the work is refused. It is
    never given back: no single read proves that another approval of the same work is not still on its way (V10, round 3). The
    same work uses what was set aside for it when it is approved again."""
    import content_safety as cs
    on = _safety(project_id)
    if on is not None:
        store, _, conf = on
        store.set_aside(key, project_id, cs.cost_of_result(conf, seconds, shots, films=films, scene=scene), conf, write=write)


def closed_while_checked():
    """5.5 (R194): the paid ways from before the ledger have no content check, so they are closed while it is on."""
    if os.environ.get("STUDIO_CONTENT_SAFETY", "") not in ("", "0"):
        raise _problem(503, "safety_unavailable")


def _safe_quote(project_id, quote):
    def items():
        import content_safety as cs
        import reference_images
        if not any(s.references for s in quote.shots):
            return cs.quote_items(quote, None)
        with _reference_container() as container:
            def picture(r):
                from hashlib import sha256
                data = container.get_blob_client(reference_images.blob_key(project_id, r.image)).download_blob(
                    offset=0, length=reference_images.MAX_STORED + 1, max_concurrency=1).readall()
                if sha256(data).hexdigest() != r.image:                 # the stored picture is named by its own bytes
                    raise cs.SafetyRefused("safety_unavailable")
                return data
            return cs.quote_items(quote, picture, smaller_picture)
    return safe(project_id, items)


def _r184_call(fn):
    from content_safety import SafetyRefused
    from ledger_identity import LedgerConfigError
    from ledger_studio import StudioHeld
    try:
        return fn()
    except SafetyRefused as refused:
        raise HTTPException(409 if str(refused) in ("content_held", "content_not_checked", "viewing_over") else 422, {"code": str(refused), **({"where": refused.where} if refused.where else {})}, headers=_NO_STORE) from None
    except StudioHeld as error:
        code = str(error)
        raise _problem({"confirm_mismatch": 409, "approval_exists": 409, "lane_fenced": 409,
                        "quote_expired": 422}.get(code, 422 if code != "ledger_unavailable" else 503), code) from None
    except AdmissionRejected as error:
        raise _admission_error(error) from None
    except (AzureError, LedgerConfigError):          # 5.3: a starting writer is a 503, never a 500
        raise _problem(503, "ledger_unavailable") from None


# ---- 5.3: build status. Reads only, owner only; a closed browser loses nothing.
@router.get("/{project_id}/long-video/builds")
async def r53_builds(project_id: UUID, request: Request):
    if not _r184_mode():
        raise _problem(404, "not_found")
    import ledger_builds
    authorization = _authorization(request)

    def run():
        who = []
        _setup_owner(str(project_id), authorization, who)         # the project owner, before any ledger read
        client, _ = _r184_deps()
        return ledger_builds.builds(client, str(project_id), datetime.now(timezone.utc), os.environ,
                                    viewer=who[0].entra_object_id)
    return JSONResponse(await run_in_threadpool(_r184_call, run), headers=_NO_STORE)


@router.get("/{project_id}/long-video/quotes/{quote_id}/build")
async def r53_build(project_id: UUID, quote_id: UUID, request: Request):
    if not _r184_mode():
        raise _problem(404, "not_found")
    import ledger_builds
    authorization = _authorization(request)

    def run():
        quote = _r184_quote(str(project_id), authorization, str(quote_id))
        client, _ = _r184_deps()
        return ledger_builds.build_status(client, quote, datetime.now(timezone.utc), os.environ)
    return JSONResponse(await run_in_threadpool(_r184_call, run), headers=_NO_STORE)


def film_prompts(project_id, authorization, quote):
    """5.4: the prompt each place of this video was made from, with its shared look. A reused clip's words are in the
    earlier quote it came from, which must be the same owner's."""
    known, out = {quote.quote_id: quote}, []
    for slot in quote.film_slots:
        where, at = (quote.quote_id, slot.shot) if slot.shot is not None else (slot.quote_id, slot.position)
        if where not in known:
            known[where] = _r184_quote(project_id, authorization, where)
        made = known[where]
        if made.owner_id != quote.owner_id or not 1 <= at <= len(made.shots):
            raise _problem(404, "not_found")
        out.append({"prompt": made.shots[at - 1].prompt, "same_look": made.shared_brief == quote.shared_brief})
    return out


@router.get("/{project_id}/long-video/quotes/{quote_id}/prompts")
async def r54_prompts(project_id: UUID, quote_id: UUID, request: Request):
    """Only for the project owner, only when asked, never logged: "Start from the old prompt"."""
    if not _r184_mode():
        raise _problem(404, "not_found")
    authorization = _authorization(request)

    def run():
        pid, qid = str(project_id), str(quote_id)
        quote = _r184_quote(pid, authorization, qid)
        return {"project_id": pid, "quote_id": qid, "shared_brief": quote.shared_brief, "shots": film_prompts(pid, authorization, quote)}
    return JSONResponse(await run_in_threadpool(_r184_call, run), headers=_NO_STORE)


@router.post("/{project_id}/long-video/quotes/{quote_id}/ledger-preview")
async def r184_preview(project_id: UUID, quote_id: UUID, request: Request):
    if not _r184_mode():
        raise _problem(404, "not_found")
    import ledger_studio
    authorization = _authorization(request)

    def run():
        quote = _r184_admitted(str(project_id), authorization, str(quote_id))
        _safe_quote(str(project_id), quote)                     # before a maximum is shown, so a refused plan is never approved
        set_aside("film:" + quote.quote_id, str(project_id), quote.film_seconds, len(quote.film_slots), write=False)
        client, _ = _r184_deps()
        return ledger_studio.preview(client, quote, datetime.now(timezone.utc))
    result = await run_in_threadpool(_r184_call, run)
    return JSONResponse(result, headers=_NO_STORE)


async def _r184_approve(project_id, quote_id, request):
    import ledger_studio
    authorization = _authorization(request)
    token = request.headers.get("x-ledger-owner-token")
    body = await _read_plan(request, max_bytes=2048)
    if (not token or type(body) is not dict or set(body) != {"quote_digest", "confirm", "cutoff"}
            or not valid_digest(body["quote_digest"]) or not valid_digest(body["confirm"])
            or type(body["cutoff"]) is not str):
        raise _problem(422, "ledger_confirmation_invalid")

    def run():
        try:
            quote = _r184_admitted(project_id, authorization, quote_id, body["quote_digest"])
        except (AdmissionRejected, PlanRejected, HTTPException):     # 5.5 (R204): Build pressed again on a video that was approved before the switch
            from long_video_reservations import words_bound as bound_now
            stored = _r184_quote(project_id, authorization, quote_id) if bound_now() else None
            before = ledger_studio.approved_before(_r184_deps()[0], stored) if stored is not None and stored.quote_digest == body["quote_digest"] else None
            if before is None:
                raise
            return before
        sure, held = _safe_quote(project_id, quote), []
        set_aside("film:" + quote.quote_id, project_id, quote.film_seconds, len(quote.film_slots))
        client, rows = _r184_deps()
        import reference_images
        import film_segments
        import film_version_routes
        film_segments.reserve(os.environ, lambda: film_version_routes._versions_table(), quote)      # 5.5 (R220): from here on the bin cannot take a clip of this plan
        pictures = any(s.references for s in quote.shots)

        def last():                                                  # the last thing before the approval is sent (V10, round 6)
            from content_safety import SafetyRefused
            from ledger_payload_rows import canonical_payload
            try:
                admit(project_id, "film:" + quote.quote_id, quote.quote_digest, sure,
                      [canonical_payload(s["body"])[1] for s in ledger_studio.ledger_shots(quote)])
            except SafetyRefused as no:
                held.append(no)
                raise ledger_studio.StudioHeld(str(no)) from None
        try:
            with (_saved_videos() if quote.film is not None else nullcontext() as container,
                  _reference_container() if pictures else nullcontext() as images):
                return ledger_studio.approve(rows, client, quote, cutoff=body["cutoff"], confirm=body["confirm"],
                                             owner_token=token, container=container, images=images, last=last)
        except ledger_studio.StudioHeld:
            if held:                                                 # with what was found; the ledger has closed the plan's request meanwhile
                raise held[0] from None
            raise
        except reference_images.ReferenceRefused as refused:                 # not set up: nothing was asked for
            raise _image_problem(refused) from None
    return JSONResponse(await run_in_threadpool(_r184_call, run), headers=_NO_STORE)


async def _r184_cancel(project_id, quote_id, request):
    import ledger_studio
    authorization = _authorization(request)

    def run():
        _r184_quote(project_id, authorization, quote_id)          # owner check on the stored quote
        client, _ = _r184_deps()
        return ledger_studio.cancel(client, quote_id)
    return JSONResponse(await run_in_threadpool(_r184_call, run), headers=_NO_STORE)


def r184_export_receipt(container, project_id, quote_id, authorization, *, max_bytes, held=False):
    """R184 owner download: (owner id, verified receipt). ``held``: for the private look of R259 alone. The owner is proved from the stored quote's
    project before any ledger or Blob read, and again after the bytes were verified."""
    import ledger_studio
    from ledger_identity import LedgerConfigError
    codes = {"export_unavailable": 404, "export_publication_unverified": 409,
             "export_exceeds_delivery_cap": 413}

    def run():
        quote = _r184_quote(project_id, authorization, quote_id)
        try:
            client, _ = _r184_deps()
            final, committed = ledger_studio.delivery(client, os.environ, project_id, quote_id)
            if not held:
                may_be_seen(project_id, lambda: [final["sha256"]], finished_at(quote, committed))
            receipt = ledger_studio.verified_final(client, container, quote, final, max_bytes=max_bytes)
        except LedgerConfigError:
            raise _problem(503, "ledger_unavailable") from None
        except ledger_studio.StudioHeld as error:
            raise _problem(codes.get(str(error), 503), str(error)) from None
        with _ledger_tables() as (owners, _):
            if _owner(project_id, authorization, table=owners) != quote.owner_id:
                raise _problem(403, "project_owner_required")
        return quote.owner_id, receipt
    return _r184_call(run)


# ============================================================================ R184 P11: ledger setup (12-22)
# The owner's ledger setup steps for the Studio "Ledger setup" page (ledger_setup). Off unless
# R184_LONG_VIDEO_MODE=1 and R184_LEDGER_SETUP=1. Every command still needs the owner's Ledger.Owner
# token and the preview's confirm hash at the writer; this API only checks project ownership.
def _setup_enabled():
    return _r184_mode() and os.environ.get("R184_LEDGER_SETUP") == "1"


def _setup_gate():
    """Defence in depth behind the intake middleware: the setup commands need the ledger-setup scope
    (or fully open intake); never under the hard stop."""
    from intake_scope import SETUP_SCOPE, intake_scope_allows
    if not intake_scope_allows(SETUP_SCOPE, "setup"):
        raise _problem(503, "studio_intake_paused")


def _setup_owner(project_id, authorization, seen=None):
    with _ledger_tables() as (owners, _ledger):
        _owner(project_id, authorization, table=owners, seen=seen)


def _setup_client():
    from ledger_identity import connect
    return connect(os.environ, waits=_CONNECT_WAITS)


@router.get("/{project_id}/ledger/setup")
async def ledger_setup_status(project_id: UUID, request: Request):
    if not _setup_enabled():
        raise _problem(404, "not_found")
    import ledger_setup
    authorization = _authorization(request)

    def run():
        _setup_owner(str(project_id), authorization)
        return ledger_setup.status(_setup_client())
    return JSONResponse(await run_in_threadpool(_r184_call, run), headers=_NO_STORE)


@router.post("/{project_id}/ledger/setup/stop")
async def ledger_setup_stop(project_id: UUID, request: Request):
    """5.4.2: needs no switch of the setup page or the R184 mode, only the owner and the writer itself."""
    import ledger_setup
    authorization = _authorization(request)

    def run():
        _setup_owner(str(project_id), authorization)
        return ledger_setup.stop(_setup_client())
    return JSONResponse(await run_in_threadpool(_r184_call, run), headers=_NO_STORE)


@router.post("/{project_id}/ledger/setup/{step}/preview")
async def ledger_setup_preview(project_id: UUID, step: str, request: Request):
    if not _setup_enabled():
        raise _problem(404, "not_found")
    import ledger_setup
    if step not in ledger_setup.COMMANDS:
        raise _problem(404, "not_found")
    _setup_gate()
    authorization = _authorization(request)
    body = await _read_plan(request, max_bytes=16384)
    if type(body) is not dict or set(body) != {"args"}:
        raise _problem(422, "invalid_request")

    def run():
        _setup_owner(str(project_id), authorization)
        return ledger_setup.preview(_setup_client(), step, body["args"])
    return JSONResponse(await run_in_threadpool(_r184_call, run), headers=_NO_STORE)


@router.post("/{project_id}/ledger/setup/{step}")
async def ledger_setup_command(project_id: UUID, step: str, request: Request):
    if not _setup_enabled():
        raise _problem(404, "not_found")
    import ledger_setup
    if step not in ledger_setup.COMMANDS:
        raise _problem(404, "not_found")
    _setup_gate()
    authorization = _authorization(request)
    token = request.headers.get("x-ledger-owner-token")
    body = await _read_plan(request, max_bytes=16384)
    if (not token or type(body) is not dict or set(body) != {"args", "confirm", "attempt"}
            or not valid_digest(body["confirm"]) or type(body["attempt"]) is not str
            or not re.fullmatch(r"[0-9a-f]{32}", body["attempt"])):
        raise _problem(422, "ledger_confirmation_invalid")

    def run():
        _setup_owner(str(project_id), authorization)
        return ledger_setup.run(_setup_client(), step, body["args"], confirm=body["confirm"],
                                attempt=body["attempt"], owner_token=token)
    return JSONResponse(await run_in_threadpool(_r184_call, run), headers=_NO_STORE)
