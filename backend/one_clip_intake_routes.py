"""Owner-only intake for the single paid Fal one-clip pilot job. Disabled by default.

Creates the one paid-lane job (fixed profile, USD) and reserves the pinned profile
cost for it, through the same Entra-verified identity and server-recorded project
membership as the project video routes. It does not queue, dispatch, submit or
settle: the job runs only when the owner starts the manual worker job for it.

Gates, all required: ENABLE_AUTHENTICATED_VIDEO_JOBS, ENABLE_PROJECT_ROUTES,
ENABLE_ONE_CLIP_INTAKE, and ONE_CLIP_INTAKE_OWNER_ID naming the caller, who must
also hold the project's owner role. Retrying with the same operation_id returns
the same job and never reserves twice.
"""
import os
from datetime import datetime, timezone
from uuid import UUID, uuid5

from azure.core.exceptions import AzureError, ResourceExistsError
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from fal_one_clip import LANE, PROFILE, PROFILE_COST_CENTS, reservation_covers_profile
from fal_provider import one_clip_body
from finance_controls import FinanceDenied, load
from project_access import Action, AccessDenied
from project_models import ProjectRole
from project_security import require_project_role
from project_store import get_membership_role, get_project
from project_video_routes import journey_enabled, verified_actor
from storage import get_jobs_table_client

router = APIRouter(prefix="/projects", tags=["one-clip-pilot"])

# Versioned, public namespace; not a secret or an authorization boundary.
ONE_CLIP_OPERATION_NAMESPACE = UUID("8f0d1c53-7a41-4c39-9d0e-2b6f4e1a9c75")
UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
JOB_FIELDS = ("RowKey", "projectId", "createdBy", "createOperationId", "prompt",
              "dispatchQueueType", "oneClipProfile", "oneClipCurrency")


class OneClipRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=1500)
    operation_id: str = Field(pattern=UUID_PATTERN)


from job_timeline import bind_job

def intake_enabled():
    return journey_enabled() and os.getenv("ENABLE_ONE_CLIP_INTAKE", "").lower() == "true"


def allowed_owner():
    value = os.getenv("ONE_CLIP_INTAKE_OWNER_ID", "").strip()
    try:
        return value if str(UUID(value)) == value else None
    except ValueError:
        return None


def require_owner(table, actor, project_id):
    try:
        require_project_role(table, actor, project_id, Action.REQUEST_BUDGET)
        project = get_project(table, project_id)
        role = get_membership_role(table, project_id, actor.user_id)
    except (AccessDenied, ValueError):
        raise HTTPException(403, "Project access denied") from None
    if (project is None or project.status.value != "active" or role != ProjectRole.OWNER
            or actor.user_id != allowed_owner()):
        raise HTTPException(403, "Project owner required")


def ensure_reservation(finance, project_id, job_id):
    """Reserve once; on retry or any ambiguous outcome, verify what is stored."""
    try:
        existing = load(finance, "reservation:" + job_id)
    except FinanceDenied:
        existing = None  # not found; storage errors propagate as 503
    if existing is None:
        try:
            from finance_controls import reserve
            reserve(finance, project_id, job_id, PROFILE_COST_CENTS, currency="USD")
        except FinanceDenied:
            pass  # A concurrent intake may have reserved it; decided below.
    try:
        if reservation_covers_profile(finance, job_id, project_id) is True:
            return
    except FinanceDenied:
        pass
    raise HTTPException(409, "Pilot budget reservation unavailable")


@router.post("/{project_id}/one-clip-jobs", status_code=201)
def create_one_clip_job(project_id: UUID, request: OneClipRequest,
                        authorization: str | None = Header(default=None)):
    if not intake_enabled():
        raise HTTPException(503, "One-clip intake is disabled")
    from long_video_routes import closed_while_checked
    closed_while_checked()
    pid = str(project_id)
    try:
        table = get_jobs_table_client()
        actor = verified_actor(table, authorization)
        require_owner(table, actor, pid)
        try:
            prompt = one_clip_body(request.prompt.strip())["prompt"]
        except ValueError:
            raise HTTPException(422, "Prompt not accepted for the pilot profile") from None
        job_id = str(uuid5(ONE_CLIP_OPERATION_NAMESPACE, f"{pid}:{actor.user_id}:{request.operation_id}"))
        job = {"PartitionKey": "video", "RowKey": job_id, "prompt": prompt, "status": "queued",
               "createdAt": datetime.now(timezone.utc).isoformat(), "projectId": pid,
               "createdBy": actor.user_id, "createOperationId": request.operation_id,
               "dispatchQueueType": LANE, "oneClipProfile": PROFILE, "oneClipCurrency": "USD"}
        try:
            table.create_entity(entity=job)  # create-only; never replaces a row
        except ResourceExistsError:
            require_owner(table, actor, pid)
            prior = table.get_entity(partition_key="video", row_key=job_id)
            if any(prior.get(key) != job[key] for key in JOB_FIELDS):
                raise HTTPException(409, "Operation conflicts with stored job") from None
            job = prior
        bind_job(job_id)
        ensure_reservation(table, pid, job_id)
        return {"job_id": job_id, "status": job["status"], "profile": PROFILE,
                "reserved_cents": PROFILE_COST_CENTS, "currency": "USD"}
    except AzureError:
        raise HTTPException(503, "Pilot job storage unavailable") from None
