from contextlib import asynccontextmanager
from datetime import datetime, timezone
import os
import time

import r184_observability as diag

_START = time.monotonic()
_STARTED_AT = datetime.now(timezone.utc).isoformat()
from uuid import UUID, uuid4

from azure.core.exceptions import ResourceNotFoundError
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from storage import get_jobs_table_client


@asynccontextmanager
async def _lifespan(_app):
    diag.startup("api", _START, _STARTED_AT)
    yield


app = FastAPI(
    lifespan=_lifespan,
    title="Azure Text-to-Video API",
    description="Backend API for cinematic AI video generation",
    version="0.2.0",
)

from video_routes import router as video_router
app.include_router(video_router)

from job_admin_routes import router as job_admin_router
app.include_router(job_admin_router)

from project_api_routes import router as project_router
app.include_router(project_router)

from project_video_routes import router as project_video_router
app.include_router(project_video_router)

from studio_project_limits import router as studio_project_limits_router
app.include_router(studio_project_limits_router)

from one_clip_intake_routes import router as one_clip_intake_router
app.include_router(one_clip_intake_router)

from long_video_routes import router as long_video_router
app.include_router(long_video_router)
from film_version_routes import router as film_version_router
app.include_router(film_version_router)
from film_segment_routes import router as film_segment_router
app.include_router(film_segment_router)
from long_video_money import router as long_video_money_router
app.include_router(long_video_money_router)
from find_work import router as work_router
app.include_router(work_router)
from fal_key_routes import router as fal_key_router
app.include_router(fal_key_router)
from film_override_routes import router as film_override_router
app.include_router(film_override_router)
from long_video_routes import reference_router
app.include_router(reference_router)


def _mount_long_video_export():
    """Release 5.0.1 owner-only export. Answers 404 unless ENABLE_V50_LONG_VIDEO_EXPORT=true.

    When enabled, invalid export configuration stops startup instead of serving
    an unverified path. Storage opens per request with the API's own identity.
    """
    import long_video_hosted as hosted
    from long_video_export_routes import build_export_router
    import long_video_routes

    settings = hosted.export_settings()
    target, cap = settings if settings is not None else (None, None)

    return build_export_router(open_tables=lambda: long_video_routes._ledger_tables(),
                               load_candidate=lambda *a, **k: hosted.load_candidate(*a, **k),
                               open_container=lambda: hosted.open_export_container(target),
                               r184_receipt=lambda *a, **k: long_video_routes.r184_export_receipt(*a, **k),
                               target=target, max_bytes=cap)


app.include_router(_mount_long_video_export())

# Dev candidate enrollment is absent from the default API and its API schema.
if os.getenv("ENABLE_V501_DEV_ENROLLMENT") == "true":
    from long_video_dev_enrollment import router as dev_enrollment_router
    app.include_router(dev_enrollment_router)

# Billing readers are absent from the default API, even in its OpenAPI schema.
if os.getenv("ENABLE_STUDIO_BILLING_READS") == "true":
    from studio_billing_routes import router as studio_billing_router
    app.include_router(studio_billing_router)

from api_access import JobApiAuthMiddleware
app.add_middleware(JobApiAuthMiddleware)

from job_timeline import JobTimelineMiddleware
app.add_middleware(JobTimelineMiddleware)
app.add_middleware(diag.ApiTraceMiddleware)


class VideoJobRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)


@app.get("/")
def root():
    return {
        "application": "Azure Text-to-Video",
        "status": "running",
    }


@app.get("/health")
def health():
    return {
        "status": "healthy",
        "service": "textvideo-api",
    }


@app.post("/jobs", status_code=201)
def create_job(request: VideoJobRequest):
    job_id = str(uuid4())
    created_at = datetime.now(timezone.utc).isoformat()

    entity = {
        "PartitionKey": "video",
        "RowKey": job_id,
        "prompt": request.prompt,
        "status": "created",
        "createdAt": created_at,
    }

    get_jobs_table_client().create_entity(entity=entity)

    return {
        "job_id": job_id,
        "status": "created",
        "created_at": created_at,
    }


@app.get("/jobs/{job_id}")
def get_job(job_id: UUID):
    try:
        entity = get_jobs_table_client().get_entity(
            partition_key="video",
            row_key=str(job_id),
        )
    except ResourceNotFoundError:
        raise HTTPException(
            status_code=404,
            detail="Video job not found",
        )

    return {
        "job_id": entity["RowKey"],
        "prompt": entity["prompt"],
        "status": entity["status"],
        "created_at": entity["createdAt"],
    }


@app.post("/jobs/{job_id}/queue")
def queue_job(job_id: UUID):
    from jobs import transition_job
    from dispatch_recovery import (
        DispatchConflict, DispatchUncertain, dispatch_queued_job,
    )

    try:
        # The queued status and pending-dispatch marker commit together.
        transition_job(str(job_id), "queued", dispatchState="pending")
    except ResourceNotFoundError:
        raise HTTPException(status_code=404, detail="Video job not found")
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    try:
        result = dispatch_queued_job(str(job_id))
    except ResourceNotFoundError:
        raise HTTPException(status_code=404, detail="Video job not found")
    except DispatchConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except DispatchUncertain as exc:
        raise HTTPException(
            status_code=503,
            detail="Job queued, but dispatch outcome is uncertain; recovery required",
        ) from exc

    return {
        "job_id": str(job_id),
        "status": "queued",
        "dispatched": result["dispatched"],
    }


@app.post("/jobs/{job_id}/retry-dispatch")
def retry_job_dispatch(job_id: UUID):
    """Safe, lease-based redispatch; duplicate queue messages may still occur."""
    from dispatch_recovery import (
        DispatchConflict, DispatchUncertain, dispatch_queued_job,
    )

    try:
        result = dispatch_queued_job(str(job_id))
    except ResourceNotFoundError:
        raise HTTPException(status_code=404, detail="Video job not found")
    except DispatchConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except DispatchUncertain as exc:
        raise HTTPException(
            status_code=503,
            detail="Queue delivery is uncertain; retry only after lease expiry",
        ) from exc

    return {
        "job_id": str(job_id),
        "status": "queued",
        "dispatched": result["dispatched"],
        "recovery": True,
        "dispatch_outcome": result["status"],
    }
