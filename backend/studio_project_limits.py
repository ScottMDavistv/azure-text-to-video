"""R98: an owner-only Studio snapshot of the selected project's paid limits.

This read never reserves funds or duration. The eventual paid start must
re-read and atomically reserve all three ledgers; this snapshot is not approval.
"""

from uuid import UUID

from azure.core.exceptions import AzureError
from fastapi import APIRouter, Header, HTTPException, Response

from duration_policy import WAN26_PROFILE, plan_request
from finance_controls import FinanceDenied, PARTITION, load, scope_key
from paid_admission import PaidAdmissionDenied, _check_seconds, available_cents, duration_key
from project_access import Actor
from project_models import ProjectRole, ProjectStatus
from project_store import get_membership_role, get_project
from project_video_routes import verified_actor
from storage import get_jobs_table_client


router = APIRouter(prefix="/projects", tags=["studio-project-limits"])
_NO_STORE = {"Cache-Control": "private, no-store"}


def _exact_row(table, key):
    row = load(table, key)
    tag = getattr(row, "metadata", {}).get("etag")
    if (row.get("PartitionKey") != PARTITION
            or row.get("RowKey") != key
            or type(tag) is not str
            or not tag.strip() or tag.strip() == "*"):
        raise PaidAdmissionDenied("Unexpected ledger row")
    return row


def _hosted_scope(project_id, owner_id):
    # This reports the dedicated hosted scope only. Do not reuse the legacy
    # local policy or the estimator's paid_available flag.
    from hosted_studio_one_clip import allowed

    return allowed(project_id, owner_id) is True


def _can_start_hosted(snapshot, owner_id):
    # R162 v1 is intentionally one supported five-second request.
    quote = plan_request(WAN26_PROFILE, 5, studio=True)
    return (quote.paid
            and 0 < quote.estimated_cents <= snapshot["available_cents"]
            and quote.total_seconds <= snapshot["remaining_duration_s"]
            and _hosted_scope(snapshot["project_id"], owner_id) is True)


def read_limits(table, project_id):
    """Return only bounded aggregate fields, never the raw ledger rows."""
    project = _exact_row(table, scope_key(project_id))
    global_budget = _exact_row(table, scope_key())
    duration = _exact_row(table, duration_key(project_id))
    project_available = available_cents(project)
    global_available = available_cents(global_budget)
    available = min(project_available, global_available)
    ceiling = _check_seconds(duration.get("ceilingSeconds"))
    used = _check_seconds(duration.get("usedSeconds"))
    reserved = _check_seconds(duration.get("reservedSeconds"))
    if used + reserved > ceiling:
        raise PaidAdmissionDenied("Inconsistent duration ledger")
    remaining = ceiling - used - reserved
    return {
        "project_id": project_id,
        "project_limit_cents": project["ceilingCents"],
        "project_available_cents": project_available,
        "global_available_cents": global_available,
        "available_cents": available,
        "duration_limit_s": ceiling,
        "remaining_duration_s": remaining,
    }


@router.get("/{project_id}/limits")
def studio_project_limits(
    project_id: UUID, response: Response, authorization: str | None = Header(default=None)
):
    """Read R98 only after the signed-in owner's exact project is verified."""
    pid = str(project_id)
    try:
        table = get_jobs_table_client()
        actor = verified_actor(table, authorization)
        if not isinstance(actor, Actor) or not actor.authenticated:
            raise HTTPException(403, "Project owner required", headers=_NO_STORE)
        project = get_project(table, pid)
        if project is None or project.project_id != pid or project.status is not ProjectStatus.ACTIVE:
            raise HTTPException(403, "Project owner required", headers=_NO_STORE)
        if get_membership_role(table, pid, actor.user_id) is not ProjectRole.OWNER:
            raise HTTPException(403, "Project owner required", headers=_NO_STORE)
        result = read_limits(table, pid)
        result["paid_path_enabled"] = _can_start_hosted(result, actor.user_id)
    except (AzureError, FinanceDenied, ValueError, KeyError, TypeError):
        raise HTTPException(503, "Project limits unavailable", headers=_NO_STORE) from None
    response.headers.update(_NO_STORE)
    return result
