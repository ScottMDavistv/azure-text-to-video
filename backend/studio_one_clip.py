"""Explicit owner-only local Studio lane. No API operation calls the provider."""
import os
import re
from uuid import UUID

from duration_policy import DurationPolicyError, WAN26_PROFILE, plan_request

MARKER = "studio-one-clip-v1"
LANE = "paid-fal-one-clip"


def canonical(value):
    try:
        return type(value) is str and str(UUID(value)) == value
    except ValueError:
        return False


def allowed(project_id, owner_id=None):
    owner = os.getenv("STUDIO_ONE_CLIP_OWNER_ID")
    return (os.getenv("ENABLE_LOCAL_STUDIO_ONE_CLIP") == "true"
            and canonical(project_id) and project_id == os.getenv("STUDIO_ONE_CLIP_PROJECT_ID")
            and canonical(owner) and (owner_id is None or owner_id == owner))


def require_scope(project_id, owner_id=None):
    if not allowed(project_id, owner_id):
        raise ValueError("Owner Studio lane unavailable")


def loopback_request(http):
    # Check both peer and target. Run Uvicorn loopback-bound with proxy headers
    # disabled; this is not permission to expose Studio via a reverse proxy.
    return (http is not None and http.client is not None
            and http.client.host in {"127.0.0.1", "::1"}
            and http.url.hostname in {"localhost", "127.0.0.1", "::1"})


def exact_plan(plan):
    try:
        return plan.profile_id == WAN26_PROFILE and plan == plan_request(
            WAN26_PROFILE, plan.total_seconds, studio=True)
    except DurationPolicyError:
        return False


def exact_prompt(prompt):
    return type(prompt) is str and 1 <= len(prompt) <= 1500 and prompt.strip() == prompt


def reserve(table, project_id, job_id, job):
    from paid_admission import admit_studio_one_clip
    return admit_studio_one_clip(table, project_id, job_id, job["durationSeconds"], job["estimatedCents"])


def submitted_intent(table, job):
    from provider_submission_ledger import read_intent
    from fal_one_clip import binding, require_binding
    intent = read_intent(table, job["RowKey"])
    require_binding(intent, binding(job))
    return intent


def studio_reservation(row, job):
    return (matches_job(job) and row.get("projectId") == job.get("projectId")
            and row.get("currency") == "USD"
            and type(row.get("reservedCents")) is int and row["reservedCents"] == job["estimatedCents"]
            and type(row.get("reservedSeconds")) is int and row["reservedSeconds"] == job["durationSeconds"]
            and row.get("profile") == WAN26_PROFILE and row.get("segments") == str(job["durationSeconds"]))


def approved_cents():
    raw = os.getenv("STUDIO_ONE_CLIP_APPROVED_CENTS", "")
    if not re.fullmatch(r"[1-9][0-9]{0,9}", raw) or int(raw) > 2**31 - 1:
        raise ValueError("Explicit Studio spend approval required")
    return int(raw)


def approved_job(job_id, project_id, owner_id):
    return (allowed(project_id, owner_id) and canonical(job_id)
            and os.getenv("STUDIO_ONE_CLIP_APPROVED_JOB_ID") == job_id)


def require_storage():
    from storage import BLOB_CONTAINER, JOBS_TABLE, STORAGE_ACCOUNT
    expected = tuple(os.getenv(name) for name in
                     ("STUDIO_ONE_CLIP_STORAGE_ACCOUNT", "STUDIO_ONE_CLIP_TABLE", "STUDIO_ONE_CLIP_CONTAINER"))
    if (expected != (STORAGE_ACCOUNT, JOBS_TABLE, BLOB_CONTAINER)
            or not re.fullmatch(r"[a-z0-9]{3,24}", STORAGE_ACCOUNT)
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9]{2,62}", JOBS_TABLE)
            or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", BLOB_CONTAINER)
            or not 3 <= len(BLOB_CONTAINER) <= 63
            or BLOB_CONTAINER in {"videos", "oneclip-pilot"}):
        raise ValueError("Explicit separate Studio storage required")
    return BLOB_CONTAINER


def settlement_dependencies(billing_key, requests_key, ids, pin):
    """Owner-operated settlement for the one explicitly approved 4.1 job."""
    import requests
    from one_clip_pilot_cli import membership_authorizer
    from deadline_send import guarded_table_client
    from storage import (JOBS_TABLE, STORAGE_ACCOUNT, PrivateOneClipWriter,
                         get_blob_container_client, get_credential)
    require_storage()
    if not approved_job(*ids):
        raise ValueError('Studio scope not approved')
    # Both settlement writes must use the reviewed one-transmission guard.
    jobs = guarded_table_client(
        endpoint=f"https://{STORAGE_ACCOUNT}.table.core.windows.net",
        table_name=JOBS_TABLE, credential=get_credential())
    owner = membership_authorizer(jobs)

    def authorize(job_id, project_id, owner_id):
        return ((job_id, project_id, owner_id) == tuple(ids)
                and approved_job(job_id, project_id, owner_id)
                and owner(job_id, project_id, owner_id)
                and matches_job(jobs.get_entity(partition_key='video', row_key=job_id)))

    session = requests.Session()
    session.trust_env = False
    return {'jobs_table': jobs, 'finance_table': jobs, 'submission_table': jobs,
            'authorize_job': authorize, 'artifact_writer': PrivateOneClipWriter(get_blob_container_client()),
            'session': session, 'billing_key': billing_key, 'requests_key': requests_key,
            'pilot': pin, 'pinned_event': False, 'studio': True}


def verified_media(job, table):
    """Return only exact settled bytes, after private-container and ETag checks."""
    import hashlib
    from azure.core import MatchConditions
    from finance_controls import load
    from one_clip_media import MAX_BYTES
    from storage import get_blob_container_client
    name = require_storage()
    job_id = job["RowKey"]
    expected = f"renders/{job_id}.mp4"
    size, digest = job.get("artifactBytes"), job.get("artifactSha256")
    if (not matches_job(job) or job.get("status") != "completed" or job.get("billingStatus") != "settled"
            or job.get("blobName") != expected or job.get("artifactProfile") != WAN26_PROFILE
            or type(size) is not int or not 0 < size <= MAX_BYTES
            or type(digest) is not str or not re.fullmatch("[0-9a-f]{64}", digest)):
        raise ValueError("Completed Studio artifact required")
    intent = submitted_intent(table, job)
    charge = load(table, "reservation:" + job_id)
    if (not studio_reservation(charge, job) or charge.get("state") != "settled"
            or charge.get("providerRequestId") != intent["providerRequestId"]
            or not charge.get("receiptKey") or type(charge.get("actualCents")) is not int
            or not 0 <= charge["actualCents"] <= charge["reservedCents"]):
        raise ValueError("Verified Studio charge required")
    container = get_blob_container_client()
    props = container.get_container_properties()
    if container.container_name != name or "public_access" not in props or props["public_access"] is not None:
        raise ValueError("Private Studio container required")
    blob = container.get_blob_client(expected)
    properties = blob.get_blob_properties()
    tag = properties.etag
    if (properties.size != size or type(tag) is not str or not tag.strip() or tag.strip() == "*"
            or properties.metadata != {"sha256": digest}):
        raise ValueError("Studio artifact binding mismatch")
    data = bytearray()
    for chunk in blob.download_blob(etag=tag, match_condition=MatchConditions.IfNotModified,
                                    max_concurrency=1).chunks():
        if len(data) + len(chunk) > size:
            raise ValueError("Studio artifact length mismatch")
        data.extend(chunk)
    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Studio artifact integrity mismatch")
    return bytes(data)


def matches_job(job):
    from hashlib import sha256
    prompt = job.get("prompt")
    try:
        plan = plan_request(WAN26_PROFILE, job.get("durationSeconds"), studio=True)
        return (job.get("studioLane") == MARKER and job.get("profile") == WAN26_PROFILE
                and type(job.get("estimatedCents")) is int and job["estimatedCents"] == plan.estimated_cents
                and canonical(job.get("createOperationId"))
                and type(job.get("confirmedAt")) is str and bool(job["confirmedAt"])
                and exact_prompt(prompt)
                and job.get("promptSha256") == sha256(prompt.encode()).hexdigest())
    except (TypeError, UnicodeError, ValueError):
        return False
