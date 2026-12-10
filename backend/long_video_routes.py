"""Additive Release 5.0 API. Exposes a non-persisted quote preview, not submission."""

from datetime import datetime, timezone
import json
import os
from uuid import UUID

from azure.core.exceptions import AzureError
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from long_video_plan import PlanRejected, QuoteLimits, make_quote
from project_access import Actor
from project_models import ProjectRole, ProjectStatus
from project_store import get_membership_role, get_project
from project_video_routes import verified_actor
from storage import get_jobs_table_client


router = APIRouter(prefix="/projects", tags=["long-video"])
_NO_STORE = {"Cache-Control": "private, no-store"}
_MAX_REQUEST_BYTES = 256 * 1024
_MAX_JSON_DEPTH = 8


def _problem(status, code):
    return HTTPException(status, {"code": code}, headers=_NO_STORE)


def _owner(project_id, authorization):
    try:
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


async def _read_plan(request):
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise _problem(415, "json_required")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > _MAX_REQUEST_BYTES:
            raise _problem(413, "plan_body_too_large")
        raw.extend(chunk)
    try:
        _check_depth(raw)
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys,
                          parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        raise _problem(422, "invalid_plan_json") from None


@router.post("/{project_id}/long-video/quote")
async def quote_preview(project_id: UUID, request: Request):
    if os.getenv("ENABLE_V50_LONG_VIDEO_QUOTES") != "true":
        raise _problem(404, "long_video_unavailable")
    authorization = request.headers.getlist("authorization")
    if len(authorization) != 1:
        raise _problem(401, "identity_required")
    pid = str(project_id)
    owner_id = await run_in_threadpool(_owner, pid, authorization[0])
    try:
        limits = QuoteLimits.from_env(os.environ)
    except PlanRejected:
        raise _problem(503, "quote_policy_unavailable") from None
    body = await _read_plan(request)
    try:
        quote = make_quote(body, project_id=pid, owner_id=owner_id, limits=limits,
                           now=datetime.now(timezone.utc))
    except PlanRejected as error:
        if str(error) in {"quote_binding_invalid", "quote_clock_invalid", "quote_policy_invalid"}:
            raise _problem(503, "quote_policy_unavailable") from None
        raise _problem(422, str(error)) from None
    return JSONResponse(quote.preview(), headers=_NO_STORE)
