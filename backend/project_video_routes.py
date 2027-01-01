"""Development-only Entra-authenticated, project-owned video journey.

Legacy /jobs service-token endpoints are deliberately NOT exposed to browsers.
These routes use the existing signed Entra token verifier and server-recorded
project membership, and remain disabled until explicit rollout approval.
"""
import os
from datetime import datetime, timezone
from uuid import UUID, uuid4, uuid5

from azure.core import MatchConditions
from azure.core.exceptions import AzureError, ResourceNotFoundError, ResourceExistsError
from fastapi import APIRouter, Header, HTTPException, Request, Response as HTTPResponse
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr

from project_access import Action, AccessDenied
from project_oidc import KeyDependencyError, ProjectIdentityError, ProjectScopeDenied, verify_project_token
from project_security import require_project_role
from project_models import ProjectRole, ProjectStatus, validate_id
from project_store import get_project, get_membership_role
from storage import get_jobs_table_client
from video_routes import downloads_enabled, get_video_resource, MAX_DELIVERY_BYTES
import studio_one_clip as studio
import hosted_studio_one_clip as hosted
import studio_job_history as recent_history


from job_timeline import bind_job

def studio_access(http, project_id, owner_id):
    if not studio.loopback_request(http) or not studio.allowed(project_id, owner_id):
        raise HTTPException(403, "Local Studio paid lane unavailable")


def studio_draft_input(http, project_id, owner_id, plan, prompt, *, hosted_job=False):
    if hosted_job:
        if not hosted.allowed(project_id, owner_id):
            raise HTTPException(403, "Hosted Studio paid lane unavailable")
        valid_plan = hosted.exact_plan(plan)
    else:
        studio_access(http, project_id, owner_id)
        valid_plan = studio.exact_plan(plan)
    if not valid_plan or not studio.exact_prompt(prompt):
        raise HTTPException(422, "Use one supported Studio clip and a prompt with no outer whitespace") from None


def studio_job_access(http, project_id, owner_id, job, *, write=False):
    if hosted.TRANSPORT_FIELD not in job:
        studio_access(http, project_id, owner_id)
        return
    scope = hosted.allowed if write else hosted.read_allowed
    if (not hosted.is_hosted(job) or job.get("studioLane") != studio.MARKER
            or not scope(project_id, owner_id)):
        raise HTTPException(403, "Hosted Studio paid lane unavailable")

router = APIRouter(prefix="/projects", tags=["project-video"])

class PromptRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)
    operation_id: str | None = Field(default=None, pattern=(
        r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"))
    # R4 A22/A23: what the owner is drafting. Synthetic is the only profile
    # that can be confirmed in Release 4.
    profile: str = Field(default="synthetic-300s", min_length=1, max_length=64)
    duration_s: StrictInt | None = Field(default=None)
    # Scott 2026-12-02: the same user sending the exact same prompt within 60 s
    # is asked first; true means "yes, create another".
    confirm_duplicate: StrictBool = False

class DraftUpdate(BaseModel):
    """R4 A22: revise a draft. Profile and duration are required so a revision
    can never silently reset them. expected_draft_version (verdict M5) guards
    lost updates to ANY draft field, including plan-only edits."""
    prompt: str = Field(min_length=1, max_length=2000)
    profile: str = Field(min_length=1, max_length=64)
    duration_s: StrictInt | None
    expected_draft_version: StrictInt = Field(ge=1)

class ConfirmRequest(BaseModel):
    """R4 A22: the owner confirms exactly what they saw: prompt, duration, estimate."""
    prompt_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    profile: str = Field(min_length=1, max_length=64)
    duration_s: StrictInt
    estimated_cents: StrictInt
    draft_version: StrictInt = Field(ge=1)

def prompt_digest(prompt):
    import hashlib
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()

def creation_fingerprint(prompt, profile, duration_s):
    """Immutable digest of the original create request (verdict M5).

    A create replay is compared with this, never with the mutable draft, so a
    replay still recognises its own job after the owner has revised it.
    """
    import hashlib
    import json
    body = json.dumps({"prompt": prompt, "profile": profile, "duration_s": duration_s},
                      sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()

def draft_plan(profile, duration_s, *, studio_enabled=False):
    """Server-computed plan; never adjusts the owner's numbers silently."""
    from duration_policy import DurationPolicyError, plan_request
    try:
        return plan_request(profile, duration_s, studio=studio_enabled)
    except DurationPolicyError as exc:
        raise HTTPException(422, str(exc)) from None

def exact_prompt(prompt):
    # R4 A21/A22: store exactly what the owner wrote; only reject blank text.
    if not prompt.strip():
        raise HTTPException(422, "Prompt cannot be blank")
    return prompt

DUPLICATE_WINDOW_SECONDS = 60
# Claim rows live in the job partition so the claim and the job commit in ONE
# entity-group transaction (ChatGPT R4-02). Their RowKeys start with "~", which
# sorts after every UUID job RowKey; job listings stop before "~".
CLAIM_PREFIX = "~dedupe:"


class DuplicatePrompt(Exception):
    def __init__(self, info):
        super().__init__("duplicate")
        self.info = info


class ClaimContention(Exception):
    pass


def duplicate_key(project_id, user_id, prompt_sha256):
    return f"{CLAIM_PREFIX}{project_id}:{user_id}:{prompt_sha256}"


def create_job_with_claim(table, job, project_id, user_id, *, confirmed, now=None):
    """Scott 2026-12-02: one create per user, project and exact prompt per 60 s
    unless the user confirms.

    The job row and its claim row are written in one atomic transaction, so a
    claim never exists without its job and a writer can never be superseded
    mid-flight (ChatGPT R4-02). A confirmed create that fails leaves the
    previous claim untouched. Returns "created", or "exists" when this exact
    job row already exists (keyed replay); raises DuplicatePrompt or
    ClaimContention.
    """
    import time
    from azure.data.tables import TableTransactionError, UpdateMode
    from jobs import JobTransitionConflict, concurrency_etag
    fixed_now = now
    key = duplicate_key(project_id, user_id, job["promptSha256"])
    for _ in range(3):
        try:
            prior = table.get_entity(partition_key="video", row_key=key)
        except ResourceNotFoundError:
            prior = None
        # ChatGPT a21-a23 rounds 1-2, M1 (Scott 2026-12-03: the window starts at
        # the durable commit). Read the clock AFTER the claim read, on every
        # attempt, so a claim another writer committed while this read waited is
        # never mistaken for a "future" value. The prior claim's age is measured
        # from its storage-assigned commit time when storage reports one.
        now = time.time() if fixed_now is None else fixed_now
        anchor = _claim_anchor(prior) if prior is not None else None
        # The stored time can only move forward: a replacing claim never
        # carries an earlier time than the claim it replaces (within the skew
        # allowance). The replace stays ETag-conditional on exactly this read.
        claim_epoch = now
        if anchor is not None and now < anchor <= now + DUPLICATE_WINDOW_SECONDS:
            claim_epoch = anchor
        claim = {"PartitionKey": "video", "RowKey": key, "rowKind": "create-dedupe",
                 "jobId": job["RowKey"], "createdAtEpoch": claim_epoch}
        if prior is not None and prior.get("jobId") != job["RowKey"] and not confirmed:
            # A claim with no usable time is treated as expired, not a 500.
            age = DUPLICATE_WINDOW_SECONDS if anchor is None else now - anchor
            # Clock skew: a claim that appears to be from the near future is
            # still recent (R4-02); only a wildly future value is ignored.
            if -DUPLICATE_WINDOW_SECONDS <= age < DUPLICATE_WINDOW_SECONDS:
                # Re-review R4-03: resolve THIS operation first. If its own job
                # row already committed (lost acknowledgement), it is a replay,
                # not a duplicate, whatever the claim points at now.
                if _job_exists(table, job["RowKey"]):
                    return "exists"
                if _job_exists(table, prior["jobId"]):
                    raise DuplicatePrompt({"job_id": prior["jobId"], "seconds_ago": max(0, int(age))})
                # else: the earlier job was removed since; nothing to open
        if prior is None:
            claim_op = ("create", claim)
        else:
            try:
                etag = concurrency_etag(prior)
            except JobTransitionConflict:
                raise ClaimContention() from None
            claim_op = ("update", claim, {"mode": UpdateMode.REPLACE, "etag": etag,
                                          "match_condition": MatchConditions.IfNotModified})
        try:
            table.submit_transaction([("create", job), claim_op])
            return "created"
        except TableTransactionError as exc:
            if getattr(exc, "status_code", None) not in (409, 412):
                raise
            try:
                table.get_entity(partition_key="video", row_key=job["RowKey"])
                return "exists"  # this job row is already stored: keyed replay
            except ResourceNotFoundError:
                continue  # the claim moved under us; re-read and decide again
    if _job_exists(table, job["RowKey"]):
        return "exists"  # R4-03: contention never hides this operation's own job
    raise ClaimContention()


def _claim_anchor(row):
    """When the claim's window starts: its storage commit time (the durable
    commit) when storage reports one, otherwise the time the writer stored."""
    stamp = getattr(row, "metadata", None)
    stamp = stamp.get("timestamp") if isinstance(stamp, dict) else None
    if stamp is not None and hasattr(stamp, "timestamp"):
        if getattr(stamp, "tzinfo", "aware") is None and hasattr(stamp, "replace"):
            from datetime import timezone
            stamp = stamp.replace(tzinfo=timezone.utc)  # storage times are UTC
        try:
            value = float(stamp.timestamp())
        except (TypeError, ValueError, OverflowError, OSError):
            value = None
        if value is not None and value == value:
            return value
    return _claim_epoch(row)


def _claim_epoch(row):
    """The claim's stored time as a float, or None when missing or malformed."""
    try:
        value = float(row.get("createdAtEpoch"))
    except (TypeError, ValueError):
        return None
    return value if value == value else None  # NaN is malformed


_R4_CREATE_FIELDS = ("profile", "durationSeconds", "estimatedCents", "promptSha256",
                     "draftVersion", "creationFingerprint")


def is_pre_r4_create_row(row):
    """A job row written by the base (v3.0.0) create path: none of the R4 fields."""
    return not any(name in row for name in _R4_CREATE_FIELDS)


def _job_exists(table, row_key):
    try:
        table.get_entity(partition_key="video", row_key=row_key)
        return True
    except ResourceNotFoundError:
        return False


# Versioned, public namespace; not a secret or an authorization boundary.
CREATE_OPERATION_NAMESPACE = UUID("495bc78b-d6ab-4805-a609-53b7cba53572")

def journey_enabled():
    return (os.getenv("ENABLE_AUTHENTICATED_VIDEO_JOBS", "").lower() == "true"
            and os.getenv("ENABLE_PROJECT_ROUTES", "").lower() == "true")

def verified_actor(table, authorization):
    if not journey_enabled():
        raise HTTPException(503, "Authenticated video jobs are disabled")
    if not isinstance(authorization, str):
        raise HTTPException(401, "Bearer token required")
    scheme, separator, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not separator or not token.strip():
        raise HTTPException(401, "Bearer token required")
    try:
        return verify_project_token(token.strip(), table)
    except KeyDependencyError:
        raise HTTPException(503, "Identity signing keys unavailable") from None
    except ProjectScopeDenied as exc:
        raise HTTPException(403, "Required API permission missing") from exc
    except ProjectIdentityError as exc:
        raise HTTPException(401, "Invalid user identity") from exc

def require_studio_owner(role):
    """R4 (ChatGPT A21-H1/A25-H3): the Studio journey is owner-only.

    Network controls (IP, CORS) are not identity. Every Studio route requires
    the caller's server-recorded role on this exact project to be OWNER;
    members and admins get 403 even from the allowed network.
    """
    from project_models import ProjectRole
    if role != ProjectRole.OWNER:
        raise HTTPException(403, "Project owner required")

def authorized_job(table, project_id, job_id, actor, action=Action.READ):
    try:
        role = require_project_role(table, actor, project_id, action)
    except ResourceNotFoundError:
        raise HTTPException(404, "Video job not found") from None
    except (AccessDenied, ValueError):
        raise HTTPException(403, "Project access denied") from None
    # Low L-01 (a21-a23 round 1): decide ownership BEFORE any job lookup, so a
    # non-owner gets the same 403 for a stored or a missing job ID.
    require_studio_owner(role)
    try:
        job = table.get_entity(partition_key="video", row_key=job_id)
    except ResourceNotFoundError:
        raise HTTPException(404, "Video job not found") from None
    # Missing ownership fields on legacy jobs are NOT treated as public.
    if (job.get("projectId") != project_id or
            job.get("createdBy") != actor.user_id):
        raise HTTPException(404, "Video job not found")
    return job

def get_context(project_id, authorization, action):
    table = get_jobs_table_client()
    actor = verified_actor(table, authorization)
    try:
        role = require_project_role(table, actor, project_id, action)
    except (AccessDenied, ValueError):
        raise HTTPException(403, "Project access denied") from None
    require_studio_owner(role)
    return table, actor


@router.get("/studio-projects")
def list_studio_projects(response: HTTPResponse, authorization: str | None = Header(default=None)):
    """Read-only owner project discovery; the same membership gate still applies to actions."""
    if not journey_enabled() or os.getenv("ENABLE_STUDIO_PROJECT_PICKER") != "true":
        raise HTTPException(503, "Studio project selection is disabled")
    try:
        table = get_jobs_table_client()
        actor = verified_actor(table, authorization)
        if not actor.authenticated:
            raise HTTPException(403, "Verified Studio identity required")
        member_key = f"member:{validate_id(actor.user_id)}"
        prefix = "project-members:"
        pages = table.query_entities(
            query_filter="PartitionKey ge @prefix and PartitionKey lt @end and RowKey eq @member",
            parameters={"prefix": prefix, "end": "project-members;", "member": member_key},
            select=["PartitionKey", "RowKey"], results_per_page=100,
        ).by_page()
        found, seen = [], set()
        for page_no, page in enumerate(pages, 1):
            if page_no > 10:
                raise ValueError("Incomplete membership listing")
            for row in page:
                partition = row.get("PartitionKey")
                if row.get("RowKey") != member_key or not isinstance(partition, str) or not partition.startswith(prefix):
                    raise ValueError("Unexpected membership listing")
                pid = validate_id(partition[len(prefix):])
                if pid in seen or len(seen) >= 100:
                    raise ValueError("Ambiguous or oversized membership listing")
                seen.add(pid)
                project = get_project(table, pid)
                if (project is not None and project.project_id == pid and project.status is ProjectStatus.ACTIVE
                        and get_membership_role(table, pid, actor.user_id) is ProjectRole.OWNER):
                    found.append({
                        "id": pid, "name": project.name,
                        "owner_id": project.owner_id,
                        "short_description": project.short_description,
                    })
            if pages.continuation_token is None:
                response.headers["Cache-Control"] = "private, no-store"
                return {"projects": sorted(found, key=lambda item: item["id"])}
        raise ValueError("Incomplete membership listing")
    except (AzureError, ValueError, KeyError, TypeError):
        raise HTTPException(503, "Studio project list unavailable") from None

def response_job(job):
    response = {
        "job_id": job["RowKey"],
        "status": job["status"],
        "prompt": job["prompt"],
        "created_at": job["createdAt"],
    }
    # This optional field belongs to the explicitly bound hosted Studio view.
    # Preserve the existing job response everywhere else.
    if hosted.read_allowed(job.get("projectId"), job.get("createdBy")):
        response["owner_id"] = job["createdBy"]
    if isinstance(job.get("profile"), str):
        response["profile"] = job["profile"]
        response["duration_s"] = job.get("durationSeconds")
        response["estimated_cents"] = job.get("estimatedCents")
        response["prompt_sha256"] = job.get("promptSha256")
        if type(job.get("draftVersion")) is int:
            response["draft_version"] = job["draftVersion"]
    if job["status"] == "failed":
        # Storage is not a public error vocabulary. Never return arbitrary
        # exception names/messages, even from legacy or malformed records.
        response["error_type"] = "RenderFailed"
    if job.get("studioLane") == studio.MARKER and job.get("billingStatus") == "awaiting_verified_charge":
        response["billing_status"] = "awaiting_verified_charge"
    if job.get("studioLane") == studio.MARKER and studio.has_recorded_artifact(job):
        response["artifact_status"] = "recorded"
    return response

@router.post("/{project_id}/jobs", status_code=201)
def create_project_job(project_id: UUID, request: PromptRequest,
                       authorization: str | None = Header(default=None), http: Request = None):
    pid = str(project_id)
    try:
        table, actor = get_context(pid, authorization, Action.CREATE_JOB)
        now = datetime.now(timezone.utc).isoformat()
        operation_id = request.operation_id
        job_id = (uuid5(CREATE_OPERATION_NAMESPACE,
                       f"{pid}:{actor.user_id}:{operation_id}")
                  if operation_id is not None else uuid4())
        prompt = exact_prompt(request.prompt)
        hosted_job = request.profile == studio.WAN26_PROFILE and hosted.allowed(pid, actor.user_id)
        plan = draft_plan(request.profile, request.duration_s,
                          studio_enabled=studio.allowed(pid) or hosted_job)
        paid_studio = plan.paid and (studio.allowed(pid) or hosted_job)
        if paid_studio:
            studio_draft_input(http, pid, actor.user_id, plan, prompt, hosted_job=hosted_job)
            if not studio.canonical(operation_id):
                raise HTTPException(422, "Paid Studio requires an operation ID")
            if request.confirm_duplicate:
                raise HTTPException(409, "Paid Studio cannot override a recent duplicate")
        # R4 A22: every new Studio request starts as a draft. A draft cannot be
        # queued and never reaches a provider; only /confirm makes it "created".
        job = {
            "PartitionKey": "video", "RowKey": str(job_id),
            "prompt": prompt, "status": "draft",
            "createdAt": now, "projectId": pid, "createdBy": actor.user_id,
            "dispatchQueueType": "synthetic",
            "profile": plan.profile_id, "durationSeconds": plan.total_seconds,
            "estimatedCents": plan.estimated_cents,
            "promptSha256": prompt_digest(prompt),
            "draftVersion": 1,
            "creationFingerprint": creation_fingerprint(
                prompt, request.profile, request.duration_s),
        }
        if operation_id is not None:
            job["createOperationId"] = operation_id
        if paid_studio:
            job.update(studioLane=studio.MARKER, dispatchQueueType=studio.LANE,
                       oneClipProfile=studio.WAN26_PROFILE, oneClipCurrency="USD")
        if hosted_job:
            job[hosted.TRANSPORT_FIELD] = hosted.TRANSPORT
        existing = None
        if operation_id is not None:
            try:
                existing = table.get_entity(partition_key="video", row_key=str(job_id))
            except ResourceNotFoundError:
                existing = None
        try:
            if existing is not None:
                raise ResourceExistsError("keyed replay")
            try:
                outcome = create_job_with_claim(table, job, pid, actor.user_id,
                                                confirmed=request.confirm_duplicate)
            except DuplicatePrompt as dup:
                raise HTTPException(409, {"code": "duplicate_recent_prompt",
                                          "message": "You sent this exact prompt moments ago.",
                                          "window_seconds": DUPLICATE_WINDOW_SECONDS,
                                          **dup.info}) from None
            except ClaimContention:
                # Definite no-write for this request (R4-03): typed, retryable.
                raise HTTPException(409, {"code": "duplicate_check_contention",
                                          "message": "Another request for this prompt is in progress; try again."}) from None
            if outcome == "exists":
                raise ResourceExistsError("keyed replay")
        except ResourceExistsError:
            if operation_id is None:
                raise
            # Recheck current membership before reading/returning the prior row.
            try:
                role = require_project_role(table, actor, pid, Action.CREATE_JOB)
            except (AccessDenied, ValueError):
                raise HTTPException(403, "Project access denied") from None
            require_studio_owner(role)
            prior = table.get_entity(partition_key="video", row_key=str(job_id))
            # Immutable keys only: the draft's prompt and plan may have been
            # revised since creation (verdict M5). Rows written before the
            # fingerprint existed are compared on their original fields.
            immutable = ("RowKey", "projectId", "createdBy", "createOperationId",
                         "dispatchQueueType", hosted.TRANSPORT_FIELD)
            if any(prior.get(key) != job.get(key) for key in immutable):
                raise HTTPException(409, "Creation operation conflicts with stored job")
            if "creationFingerprint" in prior:
                matches = prior.get("creationFingerprint") == job["creationFingerprint"]
            elif is_pre_r4_create_row(prior):
                # ChatGPT a21-a23 round 1, M3: the base (v3.0.0) create path
                # stored only the stripped prompt, with no profile, duration or
                # draft fields. Match it on that original normalisation and
                # return it as it is: no confirmation is added and nothing
                # about it becomes queueable here.
                # v3.0.0 had no profile or duration choice: only the default
                # synthetic request with no duration can be that operation.
                matches = (prior.get("prompt") == request.prompt.strip()
                           and request.profile == PromptRequest.model_fields["profile"].default
                           and request.duration_s is None)
            else:
                matches = all(prior.get(key) == job[key]
                              for key in ("prompt", "profile", "durationSeconds"))
            if not matches:
                raise HTTPException(409, "Creation operation conflicts with stored job")
            if (not isinstance(prior.get("status"), str)
                    or prior.get("status") not in {
                    "draft", "created", "queued", "processing", "completed", "failed", "cancelled"}
                    or not isinstance(prior.get("createdAt"), str)
                    or not prior["createdAt"]):
                raise HTTPException(503, "Stored creation result unavailable")
            bind_job(str(job_id))
            return response_job(prior)
        bind_job(str(job_id))
        return response_job(job)
    except AzureError:
        raise HTTPException(503, "Project job storage unavailable") from None

class EstimateRequest(BaseModel):
    # Verdict L4: strict types, no coercion, no extra fields.
    model_config = ConfigDict(extra="forbid")
    profile: StrictStr = Field(default="synthetic-300s", min_length=1, max_length=64)
    duration_s: StrictInt | None = Field(default=None)

@router.post("/{project_id}/estimates")
def estimate_project_request(project_id: UUID, request: EstimateRequest,
                             authorization: str | None = Header(default=None), http: Request = None):
    """R4 A23: read-only, server-computed duration plan and cost estimate.

    Creates nothing, reserves nothing and never touches a provider. Paid
    profiles are still estimated so the owner can see the cap, but the
    response says whether paid requests are enabled (Release 4: never).
    """
    from duration_policy import DurationPolicyError, plan_request
    try:
        _, actor = get_context(str(project_id), authorization, Action.CREATE_JOB)
    except AzureError:
        raise HTTPException(503, "Project storage unavailable") from None
    try:
        plan = plan_request(request.profile, request.duration_s,
                            studio=studio.allowed(str(project_id), actor.user_id) and studio.loopback_request(http))
    except DurationPolicyError as exc:
        raise HTTPException(422, str(exc)) from None
    result = plan.to_dict()
    enabled = (studio.exact_plan(plan) and studio.allowed(str(project_id), actor.user_id)
               and studio.loopback_request(http))
    result["paid_enabled"] = enabled
    result["paid_available"] = enabled
    return result

MAX_APPROVED_TERMS = 200

def approved_terms(project_row):
    """R4 A21 (verdict L7): the project's approved vocabulary.

    Stored on the project row as ``approvedTerms`` (a JSON list of 1-80
    character strings, at most 200), set by an administrator outside the
    Studio. Anything malformed is refused rather than partially used.
    """
    import json
    raw = project_row.get("approvedTerms")
    if raw is None:
        return []
    try:
        terms = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        terms = None
    if (not isinstance(terms, list) or len(terms) > MAX_APPROVED_TERMS
            or any(type(t) is not str or not t.strip() or len(t) > 80 for t in terms)):
        raise HTTPException(503, "Project vocabulary unavailable")
    return terms

@router.get("/{project_id}/vocabulary")
def read_project_vocabulary(project_id: UUID,
                            authorization: str | None = Header(default=None)):
    """Owner-only, read-only: terms the spelling suggester must never flag."""
    pid = str(project_id)
    try:
        table, _ = get_context(pid, authorization, Action.READ)
        project = table.get_entity(partition_key="projects", row_key=pid)
        terms = approved_terms(project)
        return {"project_id": pid, "terms": terms,
                "source": "project" if terms else "none"}
    except ResourceNotFoundError:
        raise HTTPException(404, "Project not found") from None
    except AzureError:
        raise HTTPException(503, "Project storage unavailable") from None

JOB_HISTORY_SIZE = 25
JOB_HISTORY_STORAGE_PAGES = 4
JOB_HISTORY_STATES = frozenset({"created", "queued", "processing", "completed", "failed", "cancelled"})
JOB_HISTORY_FIELDS = ["PartitionKey", "RowKey", "projectId", "createdBy", "status", "createdAt",
                      "profile", "durationSeconds", "estimatedCents", "billingStatus", "studioLane",
                      hosted.TRANSPORT_FIELD]


def job_history(table, project_id, owner_id, after, *, studio_visible, hosted_visible=False):
    """'video' rows only. Stable RowKey order, with Azure continuations bounded per request."""
    conditions = ["PartitionKey eq @partition", "projectId eq @project", "RowKey lt @claim"]
    parameters = {"partition": "video", "project": project_id, "claim": "~"}
    allowed_states = JOB_HISTORY_STATES
    if owner_id is not None:
        conditions.extend(["createdBy eq @owner", "status ne @draft"])
        parameters["owner"] = owner_id
        parameters["draft"] = "draft"
    else:
        allowed_states = JOB_HISTORY_STATES | {"draft"}
    if after is not None:
        conditions.append("RowKey gt @after")
        parameters["after"] = after
    pages = table.query_entities(" and ".join(conditions), parameters=parameters,
                                 results_per_page=JOB_HISTORY_SIZE + 1,
                                 select=JOB_HISTORY_FIELDS).by_page()
    items = []
    previous = after or ""
    for _ in range(JOB_HISTORY_STORAGE_PAGES):
        try:
            page = next(pages)
        except StopIteration:
            return {"jobs": items, "next_after": None}
        for row in page:
            key = row.get("RowKey")
            if (row.get("PartitionKey") != "video" or row.get("projectId") != project_id
                    or (owner_id is not None and row.get("createdBy") != owner_id)
                    or not studio.canonical(row.get("createdBy")) or not studio.canonical(key)
                    or not isinstance(row.get("status"), str)
                    or row["status"] not in allowed_states
                    or (hosted.TRANSPORT_FIELD in row and not (
                        hosted_visible and hosted.is_hosted(row) and row.get("studioLane") == studio.MARKER))
                    or ("studioLane" in row and hosted.TRANSPORT_FIELD not in row and not studio_visible)):
                continue
            if key <= previous:
                raise HTTPException(503, "Job history order unavailable")
            previous = key
            if len(items) == JOB_HISTORY_SIZE:
                return {"jobs": items, "next_after": items[-1]["job_id"]}
            created_at = row.get("createdAt")
            try:
                if not isinstance(created_at, str) or len(created_at) > 40:
                    raise ValueError
                timestamp = datetime.fromisoformat(created_at)
                if timestamp.utcoffset() is None:
                    raise ValueError
                created_at = timestamp.astimezone(timezone.utc).isoformat()
            except (ValueError, OverflowError):
                created_at = None
            item = {"job_id": key, "status": row["status"], "created_at": created_at}
            if owner_id is None:
                item.update(admin_summary(table, row, project_id, key))
            items.append(item)
        if pages.continuation_token is None:
            return {"jobs": items, "next_after": None}
    raise HTTPException(503, "Job history page could not be completed")


def recent_my_jobs(table, project, actor, before, resume, *, studio_visible, hosted_visible):
    if before is not None and not recent_history.RANK_RE.fullmatch(before):
        raise HTTPException(400, "Invalid job history boundary")
    before_key = recent_history.rank_key(before) if before is not None else None
    scope = [project, actor.user_id, before, studio_visible, hosted_visible]
    continuation = recent_history.decode_cursor(resume, scope)
    pages = table.query_entities(
        "PartitionKey eq @partition and projectId eq @project and RowKey lt @claim "
        "and createdBy eq @owner and status ne @draft",
        parameters={"partition": "video", "project": project, "claim": "~",
                    "owner": actor.user_id, "draft": "draft"},
        results_per_page=recent_history.RECENT_WINDOW,
        select=["PartitionKey", "RowKey", "projectId", "createdBy", "status", "createdAt",
                "studioLane", hosted.TRANSPORT_FIELD],
    ).by_page(continuation_token=continuation)
    items = {}
    for _ in range(JOB_HISTORY_STORAGE_PAGES):
        try:
            page = next(pages)
        except StopIteration:
            continuation = None
            break
        for index, row in enumerate(page):
            if index >= recent_history.RECENT_WINDOW:
                raise HTTPException(503, "Job history storage page exceeded its limit")
            key, status = row.get("RowKey"), row.get("status")
            if (row.get("PartitionKey") != "video" or row.get("projectId") != project
                    or row.get("createdBy") != actor.user_id or not studio.canonical(key)
                    or not isinstance(status, str) or status not in JOB_HISTORY_STATES
                    or (hosted.TRANSPORT_FIELD in row and not (
                        hosted_visible and hosted.is_hosted(row) and row.get("studioLane") == studio.MARKER))
                    or ("studioLane" in row and hosted.TRANSPORT_FIELD not in row and not studio_visible)):
                continue
            item = {"job_id": key, "status": status, "created_at": recent_history.normalise_time(row.get("createdAt"))}
            item_rank = recent_history.rank_key(recent_history.rank(item))
            if before_key is None or item_rank < before_key:
                items[key] = item
        next_token = pages.continuation_token
        if next_token is not None and next_token == continuation:
            raise HTTPException(503, "Job history scan could not advance")
        continuation = next_token
        if continuation is None:
            break
    candidates = sorted(
        items.values(), key=lambda item: recent_history.rank_key(recent_history.rank(item)), reverse=True,
    )[:recent_history.RECENT_WINDOW]
    return {
        "jobs": candidates,
        "next_scan": recent_history.encode_cursor(continuation, scope) if continuation is not None else None,
    }


@router.get("/{project_id}/jobs")
def list_my_jobs(project_id: UUID, http: Request, response: HTTPResponse,
                 after: UUID | None = None, authorization: str | None = Header(default=None),
                 history: str | None = None, before: str | None = None, resume: str | None = None):
    try:
        project = str(project_id)
        table, actor = get_context(project, authorization, Action.READ)
        response.headers["Cache-Control"] = "private, no-store"
        studio_visible = studio.loopback_request(http) and studio.allowed(project, actor.user_id)
        hosted_visible = hosted.read_allowed(project, actor.user_id)
        if history is not None or before is not None or resume is not None:
            fields = [key for key, _ in http.query_params.multi_items()]
            if (history != "recent" or after is not None or len(set(fields)) != len(fields)
                    or not set(fields) <= {"history", "before", "resume"}):
                raise HTTPException(400, "Invalid job history query")
            return recent_my_jobs(table, project, actor, before, resume,
                                  studio_visible=studio_visible, hosted_visible=hosted_visible)
        return job_history(table, project, actor.user_id, str(after) if after else None,
                           studio_visible=studio_visible, hosted_visible=hosted_visible)
    except AzureError:
        raise HTTPException(503, "Project job storage unavailable") from None


def admin_summary(table, row, project_id, job_id):
    def bounded_int(value):
        return value if type(value) is int and 0 <= value <= 2**31 - 1 else None

    actual = None
    estimate = bounded_int(row.get("estimatedCents"))
    if row.get("studioLane") == studio.MARKER and row.get("billingStatus") == "settled":
        from finance_controls import PARTITION
        try:
            charge = table.get_entity(partition_key=PARTITION, row_key="reservation:" + job_id)
        except ResourceNotFoundError:
            charge = {}
        cents = bounded_int(charge.get("actualCents"))
        if (charge.get("RowKey") == "reservation:" + job_id and charge.get("projectId") == project_id
                and charge.get("state") == "settled" and charge.get("currency") == "USD"
                and charge.get("profile") == row.get("profile") and charge.get("receiptKey")
                and type(charge.get("reservedCents")) is int and estimate == charge["reservedCents"]
                and type(charge.get("reservedSeconds")) is int
                and charge["reservedSeconds"] == bounded_int(row.get("durationSeconds"))
                and cents is not None and cents <= estimate):
            actual = cents
    return {"owner_id": row["createdBy"], "duration_s": bounded_int(row.get("durationSeconds")),
            "estimated_cents": estimate, "actual_cents": actual}


def studio_admin_context(project_id, authorization):
    if os.getenv("ENABLE_STUDIO_ADMIN") != "true":
        raise HTTPException(403, "Studio Admin unavailable")
    tenant = os.getenv("STUDIO_ADMIN_TENANT_ID")
    subject = os.getenv("STUDIO_ADMIN_OBJECT_ID")
    if not studio.canonical(tenant) or not studio.canonical(subject):
        raise HTTPException(403, "Studio Admin unavailable")
    table = get_jobs_table_client()
    actor = verified_actor(table, authorization)
    if (actor.entra_tenant_id, actor.entra_object_id) != (tenant, subject):
        raise HTTPException(403, "Studio Admin unavailable")
    try:
        require_project_role(table, actor, project_id, Action.READ)
    except (AccessDenied, ValueError, ResourceNotFoundError):
        raise HTTPException(403, "Studio Admin project access denied") from None
    return table, actor


def studio_admin_job(table, project_id, job_id, http):
    try:
        row = table.get_entity(partition_key="video", row_key=job_id)
    except ResourceNotFoundError:
        raise HTTPException(404, "Video job not found") from None
    if (row.get("projectId") != project_id or row.get("RowKey") != job_id
            or not studio.canonical(row.get("createdBy")) or not isinstance(row.get("status"), str)
            or row["status"] not in JOB_HISTORY_STATES | {"draft"}):
        raise HTTPException(404, "Video job not found")
    if "studioLane" in row or hosted.TRANSPORT_FIELD in row:
        studio_job_access(http, project_id, row["createdBy"], row)
    return row


def audit_studio_access(table, actor, project_id, job_id, action):
    # Audit must be acknowledged before a prompt or media response is released.
    # Do not record prompts, credential material, video pointers or provider URLs.
    table.create_entity({"PartitionKey": "studio-admin-access", "RowKey": str(uuid4()),
                         "actorId": actor.user_id, "projectId": project_id, "jobId": job_id,
                         "action": action, "atUtc": datetime.now(timezone.utc).isoformat()},
                        retry_total=0)


@router.get("/{project_id}/studio-admin/access")
def studio_admin_access(project_id: UUID, response: HTTPResponse, http: Request,
                        authorization: str | None = Header(default=None)):
    try:
        from project_store import get_project
        project = str(project_id)
        table, _ = studio_admin_context(project, authorization)
        record = get_project(table, project)
        if record is None or record.project_id != project or record.status.value != "active":
            raise HTTPException(403, "Studio Admin project access denied")
        response.headers["Cache-Control"] = "private, no-store"
        result = {"admin": True, "project_read": True, "downloads_enabled": downloads_enabled(),
                  "project_name": record.name}
        if (os.getenv("ENABLE_STUDIO_VAULT_READINESS") == "true"
                and studio.loopback_request(http) and studio.allowed(project)):
            from studio_runtime_readiness import read_public
            result["vault_readiness"] = read_public(table, project)
        return result
    except (KeyError, ValueError):
        raise HTTPException(503, "Studio Admin project unavailable") from None
    except AzureError:
        raise HTTPException(503, "Studio Admin storage unavailable") from None


@router.get("/{project_id}/studio-admin/jobs")
def list_admin_jobs(project_id: UUID, http: Request, response: HTTPResponse,
                    after: UUID | None = None, authorization: str | None = Header(default=None)):
    try:
        project = str(project_id)
        table, _ = studio_admin_context(project, authorization)
        response.headers["Cache-Control"] = "private, no-store"
        return job_history(table, project, None, str(after) if after else None,
                           studio_visible=studio.loopback_request(http) and studio.allowed(project))
    except AzureError:
        raise HTTPException(503, "Studio Admin storage unavailable") from None


@router.get("/{project_id}/studio-admin/jobs/{job_id}")
def open_admin_job(project_id: UUID, job_id: UUID, http: Request, response: HTTPResponse,
                   authorization: str | None = Header(default=None)):
    try:
        project, job = str(project_id), str(job_id)
        table, actor = studio_admin_context(project, authorization)
        row = studio_admin_job(table, project, job, http)
        prompt = row.get("prompt")
        if not isinstance(prompt, str) or len(prompt) > 2000:
            raise HTTPException(409, "Stored prompt unavailable")
        result = {"job_id": job, "status": row["status"], "prompt": prompt,
                  **admin_summary(table, row, project, job)}
        if row.get("studioLane") == studio.MARKER and studio.has_recorded_artifact(row):
            result["artifact_status"] = "recorded"
        audit_studio_access(table, actor, project, job, "open")
        response.headers["Cache-Control"] = "private, no-store"
        return result
    except AzureError:
        raise HTTPException(503, "Studio Admin storage unavailable") from None


@router.get("/{project_id}/studio-admin/jobs/{job_id}/settlement")
def admin_settlement_status(project_id: UUID, job_id: UUID, http: Request, response: HTTPResponse,
                            authorization: str | None = Header(default=None)):
    from studio_settlement_status import snapshot
    try:
        project, job = str(project_id), str(job_id)
        table, actor = studio_admin_context(project, authorization)
        row = studio_admin_job(table, project, job, http)
        if row.get("studioLane") != studio.MARKER:
            raise HTTPException(404, "Studio settlement unavailable")
        try:
            result = snapshot(table, row, admin_enabled=(
                os.getenv("ENABLE_STUDIO_ADMIN_SETTLEMENT") == "true" and actor.user_id == row.get("createdBy")))
        except AzureError:
            raise
        except Exception:
            raise HTTPException(409, "Bound settlement evidence unavailable") from None
        if result is None:
            raise HTTPException(409, "Verified artifact record unavailable")
        response.headers["Cache-Control"] = "private, no-store"
        return result
    except AzureError:
        raise HTTPException(503, "Studio Admin storage unavailable") from None


class AdminSettlementRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: StrictStr = Field(min_length=36, max_length=36)


@router.post("/{project_id}/studio-admin/jobs/{job_id}/settlement", status_code=202)
def request_admin_settlement(project_id: UUID, job_id: UUID, body: AdminSettlementRequest,
                             http: Request, response: HTTPResponse, authorization: str | None = Header(default=None)):
    from studio_settlement_status import request_manual
    try:
        project, job = str(project_id), str(job_id)
        table, actor = studio_admin_context(project, authorization)
        row = studio_admin_job(table, project, job, http)
        if (os.getenv("ENABLE_STUDIO_ADMIN_SETTLEMENT") != "true" or row.get("studioLane") != studio.MARKER
                or actor.user_id != row.get("createdBy")):
            raise HTTPException(403, "Admin settlement request unavailable")
        try:
            request_manual(table, row, actor.user_id, body.request_id)
        except (ResourceExistsError, ValueError):
            raise HTTPException(409, "Settlement request held. Check the timeline.") from None
        except AzureError:
            raise
        except Exception:
            raise HTTPException(409, "Bound settlement evidence unavailable") from None
        response.headers["Cache-Control"] = "private, no-store"
        return {"job_id": job, "status": "queued"}
    except AzureError:
        raise HTTPException(503, "Settlement request uncertain. Check the timeline.") from None


@router.get("/{project_id}/jobs/{job_id}")
def read_project_job(project_id: UUID, job_id: UUID,
                     authorization: str | None = Header(default=None), http: Request = None):
    try:
        table = get_jobs_table_client()
        actor = verified_actor(table, authorization)
        job = authorized_job(table, str(project_id), str(job_id), actor)
        if "studioLane" in job or hosted.TRANSPORT_FIELD in job:
            studio_job_access(http, str(project_id), actor.user_id, job)
        result = response_job(job)
        if result.get("billing_status") == "awaiting_verified_charge":
            try:
                intent = studio.submitted_intent(table, job)
                result["settlement_evidence"] = {"request_id": intent["providerRequestId"],
                                                 "sha256": job["artifactSha256"],
                                                 "bytes": job["artifactBytes"]}
            except Exception:
                raise HTTPException(409, "Studio settlement evidence unavailable") from None
        return result
    except AzureError:
        raise HTTPException(503, "Project job storage unavailable") from None

def _conditional_replace(table, current, **changes):
    from azure.data.tables import UpdateMode
    from jobs import JobTransitionConflict, concurrency_etag
    try:
        etag = concurrency_etag(current)
    except JobTransitionConflict:
        raise HTTPException(409, "Job state changed; refresh") from None
    entity = {**dict(current), **changes}
    try:
        table.update_entity(entity=entity, mode=UpdateMode.REPLACE, etag=etag,
                            match_condition=MatchConditions.IfNotModified)
    except ResourceNotFoundError:
        raise HTTPException(404, "Video job not found") from None
    except AzureError as exc:
        status = getattr(exc, "status_code", None)
        if status in (409, 412):
            raise HTTPException(409, "Job state changed; refresh") from None
        raise
    return entity

@router.put("/{project_id}/jobs/{job_id}/draft")
def revise_project_draft(project_id: UUID, job_id: UUID, request: DraftUpdate,
                         authorization: str | None = Header(default=None), http: Request = None):
    """R4 A22: the owner revises a draft (prompt, profile, duration). Nothing queues."""
    try:
        table = get_jobs_table_client()
        actor = verified_actor(table, authorization)
        job = authorized_job(table, str(project_id), str(job_id), actor, Action.CREATE_JOB)
        if job.get("status") != "draft":
            raise HTTPException(409, "Only drafts can be revised")
        version = job.get("draftVersion")
        if type(version) is not int or version < 1:
            raise HTTPException(409, "Draft has no version; create a new draft")
        if version != request.expected_draft_version:
            raise HTTPException(409, "Draft changed since it was loaded; refresh")
        prompt = exact_prompt(request.prompt)
        plan = draft_plan(request.profile, request.duration_s, studio_enabled=job.get("studioLane") == studio.MARKER)
        if "studioLane" in job or hosted.TRANSPORT_FIELD in job:
            if job.get("studioLane") != studio.MARKER:
                raise HTTPException(409, "Job lane mismatch")
            studio_job_access(http, str(project_id), actor.user_id, job, write=True)
            studio_draft_input(http, str(project_id), actor.user_id, plan, prompt,
                               hosted_job=hosted.is_hosted(job))
        # The table ETag still guards the write; the version makes every
        # change (prompt or plan) visible to the client that saw the draft.
        updated = _conditional_replace(
            table, job, prompt=prompt, promptSha256=prompt_digest(prompt),
            profile=plan.profile_id, durationSeconds=plan.total_seconds,
            estimatedCents=plan.estimated_cents, draftVersion=version + 1,
            revisedAt=datetime.now(timezone.utc).isoformat())
        return response_job(updated)
    except AzureError:
        raise HTTPException(503, "Project job storage unavailable") from None

@router.post("/{project_id}/jobs/{job_id}/confirm")
def confirm_project_draft(project_id: UUID, job_id: UUID, request: ConfirmRequest,
                          authorization: str | None = Header(default=None), http: Request = None):
    """R4 A22: the owner confirms the revised prompt, duration and estimate.

    Every value must equal both the stored draft and a freshly computed server
    plan; any difference is a 409 and nothing changes. Confirming only moves
    draft -> created. Queuing stays a separate, explicit step. Paid profiles
    cannot be confirmed in Release 4.
    """
    try:
        table = get_jobs_table_client()
        actor = verified_actor(table, authorization)
        job = authorized_job(table, str(project_id), str(job_id), actor, Action.CREATE_JOB)
        status = job.get("status")
        stored = (job.get("promptSha256"), job.get("profile"),
                  job.get("durationSeconds"), job.get("estimatedCents"),
                  job.get("draftVersion"))
        supplied = (request.prompt_sha256, request.profile,
                    request.duration_s, request.estimated_cents,
                    request.draft_version)
        if "studioLane" in job or hosted.TRANSPORT_FIELD in job:
            if job.get("studioLane") != studio.MARKER:
                raise HTTPException(409, "Job lane mismatch")
            studio_job_access(http, str(project_id), actor.user_id, job, write=True)
            studio_draft_input(http, str(project_id), actor.user_id,
                               draft_plan(job.get("profile"), job.get("durationSeconds"), studio_enabled=True),
                               job.get("prompt"), hosted_job=hosted.is_hosted(job))
        if status == "created" and stored == supplied and job.get("confirmedAt"):
            return response_job(job)  # idempotent replay of the same confirmation
        if status != "draft":
            raise HTTPException(409, "Only drafts can be confirmed")
        if not isinstance(job.get("prompt"), str) or prompt_digest(job["prompt"]) != job.get("promptSha256"):
            raise HTTPException(409, "Stored draft is inconsistent; refresh")
        plan = draft_plan(job.get("profile"), job.get("durationSeconds"), studio_enabled=job.get("studioLane") == studio.MARKER)
        fresh = (prompt_digest(job["prompt"]), plan.profile_id,
                 plan.total_seconds, plan.estimated_cents, job.get("draftVersion"))
        if supplied != stored or supplied != fresh:
            raise HTTPException(409, "Confirmation does not match the current draft or estimate")
        if plan.paid and job.get("studioLane") != studio.MARKER:
            raise HTTPException(409, "Paid requests are not available in this release")
        updated = _conditional_replace(
            table, job, status="created",
            confirmedAt=datetime.now(timezone.utc).isoformat())
        return response_job(updated)
    except AzureError:
        raise HTTPException(503, "Project job storage unavailable") from None

def require_recorded_confirmation(job):
    """R4 (ChatGPT A21-H2): only a job with a persisted R4 confirmation of its
    exact prompt and plan may be queued. Legacy or pre-R4 'created' rows (no
    confirmation) are refused rather than silently queued."""
    if not isinstance(job.get("confirmedAt"), str) or not job.get("confirmedAt"):
        raise HTTPException(409, "Owner confirmation required before queuing")
    if (not isinstance(job.get("prompt"), str)
            or job.get("promptSha256") != prompt_digest(job["prompt"])):
        raise HTTPException(409, "Confirmed prompt does not match the stored job")
    plan = draft_plan(job.get("profile"), job.get("durationSeconds"))
    if (plan.paid or plan.total_seconds != job.get("durationSeconds")
            or plan.estimated_cents != job.get("estimatedCents")):
        raise HTTPException(409, "Confirmed plan does not match the stored job")

def synthetic_dispatch_enabled():
    from job_queue import synthetic_queue_name
    try:
        synthetic_queue_name()
    except ValueError:
        return False
    # A queued job must never enter a paid/live worker configuration, regardless
    # of which common affirmative environment spelling was used.
    unsafe = {"1", "true", "yes"}
    if os.getenv("ENABLE_SYNTHETIC_VIDEO_DISPATCH", "").strip().lower() != "true":
        return False
    if os.getenv("VIDEO_RENDER_PROVIDER", "disabled").strip().lower() != "disabled":
        return False
    if os.getenv("VIDEO_PROVIDER", "disabled").strip().lower() != "disabled":
        return False
    return all(
        os.getenv(name, "false").strip().lower() not in unsafe
        for name in (
            "ENABLE_PAID_FAL_WORKER", "ENABLE_LIVE_VIDEO_RENDERING",
            "ENABLE_WORKER_CONSUMPTION", "ALLOW_UNAUTHENTICATED_DEV",
        )
    )

@router.post("/{project_id}/jobs/{job_id}/queue")
def queue_project_job(project_id: UUID, job_id: UUID,
                      authorization: str | None = Header(default=None), http: Request = None):
    from jobs import transition_job
    from job_queue import enqueue_synthetic_job
    from dispatch_recovery import (DispatchConflict, DispatchUncertain,
                                   dispatch_queued_job)
    try:
        table = get_jobs_table_client()
        actor = verified_actor(table, authorization)
        job = authorized_job(table, str(project_id), str(job_id), actor, Action.CREATE_JOB)
        if job.get("status") == "draft":
            # R4 A22: never queue a draft, whatever the dispatch configuration.
            raise HTTPException(409, "Confirm the draft before queuing")
        if "studioLane" in job or hosted.TRANSPORT_FIELD in job:
            studio_job_access(http, str(project_id), actor.user_id, job, write=True)
            return queue_studio_one_clip(table, str(project_id), str(job_id), actor, job)
        bind_job(str(job_id))
        require_recorded_confirmation(job)
        if job.get("dispatchQueueType") != "synthetic":
            raise HTTPException(409, "Synthetic queue ownership marker required")
        if not synthetic_dispatch_enabled():
            raise HTTPException(503, "Synthetic dispatch is disabled")
        if job["status"] == "created":
            transition_job(str(job_id), "queued", dispatchState="pending")
        elif job["status"] == "queued" and job.get("dispatchState") == "sent":
            # An acknowledged send is not a recovery request, even after the
            # generic redispatch window expires.
            return {"job_id": str(job_id), "status": "queued", "dispatched": False}
        result = dispatch_queued_job(str(job_id), table=table, send=enqueue_synthetic_job)
        return {"job_id": str(job_id), "status": "queued",
                "dispatched": result["dispatched"]}
    except (DispatchConflict, ValueError) as exc:
        raise HTTPException(409, "Job dispatch conflict") from exc
    except DispatchUncertain as exc:
        raise HTTPException(503, "Dispatch outcome uncertain; recovery required") from exc
    except AzureError:
        raise HTTPException(503, "Job storage unavailable") from None


def queue_studio_one_clip(table, project_id, job_id, actor, job):
    from finance_controls import AmbiguousCommit, FinanceDenied, load
    from long_video_routes import closed_while_checked
    closed_while_checked()
    hosted_job = hosted.is_hosted(job)
    if hosted.TRANSPORT_FIELD in job and not hosted.approved_row(job, "api"):
        raise HTTPException(403, "Exact hosted job, prompt, price and window approval required")
    if (not studio.matches_job(job) or job.get("dispatchQueueType") != studio.LANE
            or job.get("oneClipProfile") != studio.WAN26_PROFILE or job.get("oneClipCurrency") != "USD"
            or job.get("status") not in {"created", "queued"}):
        raise HTTPException(409, "Confirmed Studio job required")
    try:
        studio.require_storage()
    except ValueError:
        raise HTTPException(503, "Studio storage is not configured") from None
    key = "reservation:" + job_id
    try:
        reserved = load(table, key)
    except FinanceDenied:
        reserved = None
    if reserved is None and job["status"] == "created":
        try:
            if hosted_job:
                studio.reserve_hosted(table, project_id, job_id, job)
            else:
                studio.reserve(table, project_id, job_id, job)
        except AmbiguousCommit:
            raise HTTPException(503, "Reservation outcome uncertain; reconcile by job ID") from None
        except FinanceDenied:
            # A concurrent attempt can win the create-only transaction.
            pass
        try:
            reserved = load(table, key)
        except FinanceDenied:
            raise HTTPException(409, "Paid budget or duration reservation unavailable") from None
    if reserved is None or reserved.get("state") != "reserved" or not studio.studio_reservation(reserved, job):
        raise HTTPException(409, "Matching reservation required")
    latest = authorized_job(table, project_id, job_id, actor, Action.CREATE_JOB)
    if not studio.matches_job(latest) or any(latest.get(k) != job.get(k) for k in
            ("promptSha256", "createOperationId", "dispatchQueueType", "oneClipProfile", "oneClipCurrency",
             "durationSeconds", "estimatedCents", hosted.TRANSPORT_FIELD)):
        raise HTTPException(409, "Confirmed Studio job changed")
    if hosted_job and not hosted.approved_row(latest, "api"):
        raise HTTPException(403, "Hosted Studio approval no longer applies")
    if latest["status"] == "created":
        _conditional_replace(table, latest, status="queued")
    elif latest["status"] != "queued":
        raise HTTPException(409, "Studio job already started; check its status")
    # No queue message and no provider call. A separately approved owner run
    # must opt in to this exact job ID using the existing one-clip worker.
    return {"job_id": job_id, "status": "queued", "dispatched": False}

def authorized_video(project_id, job_id, authorization, http=None):
    table = get_jobs_table_client()
    actor = verified_actor(table, authorization)
    if not downloads_enabled():
        raise HTTPException(503, "Video downloads are disabled")
    job = authorized_job(table, str(project_id), str(job_id), actor)
    return verified_job_video(table, project_id, job_id, job, http)


def verified_job_video(table, project_id, job_id, job, http):
    if "studioLane" in job or hosted.TRANSPORT_FIELD in job:
        studio_job_access(http, str(project_id), job.get("createdBy"), job)
        try:
            data = studio.verified_media(job, table)
        except AzureError:
            raise
        except Exception:
            raise HTTPException(409, "Verified Studio video unavailable") from None
        return {"data": data, "size_bytes": len(data)}
    if job.get("status") != "completed":
        raise HTTPException(409, "Video generation is not completed")
    return get_video_resource(str(job_id), authorized_job=job)

@router.get("/{project_id}/jobs/{job_id}/video/metadata")
def project_video_metadata(project_id: UUID, job_id: UUID,
                           authorization: str | None = Header(default=None), http: Request = None):
    try:
        video = authorized_video(project_id, job_id, authorization, http)
        return {"job_id": str(job_id), "status": "completed",
                "available": True, "content_type": "video/mp4",
                "size_bytes": video["size_bytes"],
                "download_endpoint": f"/projects/{project_id}/jobs/{job_id}/video"}
    except AzureError:
        raise HTTPException(503, "Video storage unavailable") from None

@router.get("/{project_id}/jobs/{job_id}/video")
def project_video_download(project_id: UUID, job_id: UUID,
                           authorization: str | None = Header(default=None), http: Request = None):
    try:
        video = authorized_video(project_id, job_id, authorization, http)
    except AzureError:
        raise HTTPException(503, "Video storage unavailable") from None
    return private_video_response(job_id, video)


def private_video_response(job_id, video):
    def chunks():
        total = 0
        for chunk in video["blob"].download_blob(
                max_concurrency=1, etag=video["etag"],
                match_condition=MatchConditions.IfNotModified).chunks():
            total += len(chunk)
            if total > MAX_DELIVERY_BYTES or total > video["size_bytes"]:
                raise RuntimeError("Video exceeds verified content length")
            yield chunk
        if total != video["size_bytes"]:
            raise RuntimeError("Video shorter than verified content length")
    headers = {
            "Content-Length": str(video["size_bytes"]),
            "Content-Disposition": f'inline; filename="{job_id}.mp4"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Accept-Ranges": "none",
        }
    if "data" in video:
        return Response(video["data"], media_type="video/mp4", headers=headers)
    return StreamingResponse(chunks(), media_type="video/mp4", headers=headers)


def admin_video_context(project_id, job_id, authorization, http):
    project, job = str(project_id), str(job_id)
    table, _ = studio_admin_context(project, authorization)
    if not downloads_enabled():
        raise HTTPException(503, "Video downloads are disabled")
    row = studio_admin_job(table, project, job, http)
    return row["status"], verified_job_video(table, project_id, job_id, row, http)


@router.get("/{project_id}/studio-admin/jobs/{job_id}/media")
def admin_video_metadata(project_id: UUID, job_id: UUID, http: Request, response: HTTPResponse,
                         authorization: str | None = Header(default=None)):
    try:
        status, video = admin_video_context(project_id, job_id, authorization, http)
        response.headers["Cache-Control"] = "private, no-store"
        return {"job_id": str(job_id), "status": status, "available": True,
                "content_type": "video/mp4", "size_bytes": video["size_bytes"]}
    except AzureError:
        raise HTTPException(503, "Studio Admin video unavailable") from None


@router.get("/{project_id}/studio-admin/jobs/{job_id}/media/{action}")
def admin_video_download(project_id: UUID, job_id: UUID, action: str, http: Request,
                         authorization: str | None = Header(default=None)):
    try:
        # Even unsupported Admin actions are answered only after checking identity and project.
        table, actor = studio_admin_context(str(project_id), authorization)
        if action not in ("preview", "download"):
            raise HTTPException(404, "Video action not found")
        if not downloads_enabled():
            raise HTTPException(503, "Video downloads are disabled")
        row = studio_admin_job(table, str(project_id), str(job_id), http)
        video = verified_job_video(table, project_id, job_id, row, http)
        audit_studio_access(table, actor, str(project_id), str(job_id), action)
        return private_video_response(job_id, video)
    except AzureError:
        raise HTTPException(503, "Studio Admin video unavailable") from None
