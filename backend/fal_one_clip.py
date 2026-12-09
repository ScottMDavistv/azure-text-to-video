"""One selected paid-lane job, fixed profile. No defaults, loop or live entry CLI.

Existing readiness still hard-blocks production. Tests inject fixtures only.
"""
import hashlib
import os
from azure.core import MatchConditions
from azure.core.exceptions import ResourceNotFoundError
from azure.data.tables import UpdateMode
from fal_provider import FalQueueClient, ONE_CLIP_MODEL, one_clip_body, one_clip_urls
from fal_safe_submission import submit_once
from one_clip_diagnostics import checkpoint
from provider_submission_ledger import read_intent
from fal_budget_guard import verify_job_reservation
from finance_controls import audit, check_id, commit, create, load, now, replace
from paid_admission import is_legacy_reservation
import hosted_studio_one_clip as hosted
from worker_readiness import (require_one_clip_readiness, studio_vault_render_enabled,
                              studio_vault_render_requested)

PROFILE = 'wan26-single-5s-720p-v1'
# Pinned profile cost: 5 s x $0.10 per second at 720p (Fal model page). The
# durable USD reservation must cover it before any POST can leave.
PROFILE_COST_CENTS = 50
LANE = 'paid-fal-one-clip'


class OneClipHeld(RuntimeError):
    pass


def etag(row):
    tag = getattr(row, 'metadata', {}).get('etag')
    if type(tag) is not str or not tag.strip() or tag.strip() == '*':
        raise OneClipHeld('Specific concurrency token required')
    return tag


def binding(job):
    studio = 'studioLane' in job
    if studio:
        from studio_one_clip import matches_job
        if not matches_job(job):
            raise OneClipHeld('Invalid Studio job plan')
    seconds = job.get('durationSeconds') if studio else None
    body = one_clip_body(job.get('prompt'), seconds)
    result = {'modelId': ONE_CLIP_MODEL, 'projectId': job['projectId'],
            'ownerId': job['createdBy'], 'profile': PROFILE,
            'promptHash': hashlib.sha256(body['prompt'].encode()).hexdigest()}
    if studio and seconds != 5:  # keep old five-second intent records readable
        result['durationSeconds'] = seconds
    return result


def authorized_job(jobs, job_id, project_id, owner_id, authorize):
    for value in (job_id, project_id, owner_id):
        if check_id(value) != value:
            raise OneClipHeld('Noncanonical scope')
    job = jobs.get_entity(partition_key='video', row_key=job_id)
    if (job.get('RowKey') != job_id or job.get('projectId') != project_id
            or job.get('createdBy') != owner_id or job.get('dispatchQueueType') != LANE
            or job.get('oneClipProfile') != PROFILE or job.get('oneClipCurrency') != 'USD'):
        raise OneClipHeld('Job scope or lane mismatch')
    if not callable(authorize) or authorize(job_id, project_id, owner_id) is not True:
        raise OneClipHeld('Job authorization required')
    etag(job)
    return job


def reservation_covers_profile(finance_table, job_id, project_id, *, studio_job=None):
    """Open USD reservation for this exact job and project, covering the pinned cost."""
    row = load(finance_table, 'reservation:' + job_id)
    amount = row.get('reservedCents')
    # A Studio paid admission (any paid-duration field) never funds a one-clip POST;
    # same predicate as settlement (ChatGPT a21-a23 round 1, M4).
    return (row.get('currency') == 'USD' and row.get('state') == 'reserved'
            and reservation_shape(finance_table, row, project_id, studio_job)
            and type(amount) is int and amount >= (PROFILE_COST_CENTS if studio_job is None else studio_job["estimatedCents"])
            and verify_job_reservation(finance_table, job_id, project_id) is True)


def reservation_shape(table, row, project_id, studio_job):
    if studio_job is None:
        return is_legacy_reservation(row)
    from studio_one_clip import studio_reservation
    from paid_admission import duration_key
    if not studio_reservation(row, studio_job):
        return False
    seconds = load(table, duration_key(project_id))
    ceiling, used, reserved = (seconds.get(k) for k in
                                ("ceilingSeconds", "usedSeconds", "reservedSeconds"))
    return (all(type(n) is int and n >= 0 for n in (ceiling, used, reserved))
            and reserved >= row["reservedSeconds"] and used + reserved <= ceiling)


def fence_reservation_for_submit(finance_table, job_id, project_id, *, studio_job=None):
    """Mark this job's covering reservation as fenced by its claimed submission.

    One atomic, ETag-conditional batch on the exact row just checked: a release or
    settlement that changed the row first makes this fail (no POST); one that
    comes later sees the fence and must refuse release.
    """
    row = load(finance_table, 'reservation:' + job_id)
    amount = row.get('reservedCents')
    if not (row.get('currency') == 'USD' and row.get('state') == 'reserved'
            and row.get('projectId') == project_id and type(amount) is int
            and amount >= (PROFILE_COST_CENTS if studio_job is None else studio_job["estimatedCents"]) and not row.get('submissionFence')
            and reservation_shape(finance_table, row, project_id, studio_job)
            and verify_job_reservation(finance_table, job_id, project_id) is True):
        return False
    from uuid import uuid4
    op_id = str(uuid4())
    commit(finance_table, [replace(row, submissionFence=job_id, submissionFencedAt=now()),
                           create(audit('submission_fenced', op_id=op_id, jobId=job_id))], op_id=op_id)
    return True


def require_binding(intent, expected):
    if (any(intent.get(k) != v for k, v in expected.items())
            or ("durationSeconds" in intent) != ("durationSeconds" in expected)):
        raise OneClipHeld('Stored submission binding mismatch')
    if intent.get('state') != 'submitted':
        raise OneClipHeld('Submission unresolved; no repeat POST')
    status, result = one_clip_urls(intent.get('providerRequestId'))
    if intent.get('statusUrl') != status or intent.get('responseUrl') != result:
        raise OneClipHeld('Stored polling binding mismatch')
    return status, result


def process_one_clip(*, enabled=False, job_id, project_id, owner_id, jobs_table,
                     finance_table, submission_table, client, authorize_job,
                     artifact_writer=None, media_session=None, remaining=None):
    # Catch raw provider/storage exceptions at this explicit boundary. Never
    # return remote URL/prompt/error body or chain their messages into logs.
    try:
        return _process(enabled=enabled, job_id=job_id, project_id=project_id,
            owner_id=owner_id, jobs_table=jobs_table, finance_table=finance_table,
            submission_table=submission_table, client=client, authorize_job=authorize_job,
            artifact_writer=artifact_writer, media_session=media_session, remaining=remaining)
    except Exception:
        raise OneClipHeld('One-clip held; reconcile existing evidence') from None


def provider_get_timeout(client, remaining):
    """Timeout for the next provider GET, or None when the run's budget is spent.

    remaining is the caller's clock (seconds left in this run); None means no run
    budget applies (single invocation), so the client's own bound is used.
    """
    if remaining is None:
        return client.timeout
    left = remaining()
    if type(left) not in (int, float) or left != left or left <= 0:
        return None
    return min(client.timeout, left)


from job_timeline import mark as timeline_mark


def _process(*, enabled, job_id, project_id, owner_id, jobs_table, finance_table,
             submission_table, client, authorize_job, artifact_writer, media_session, remaining=None):
    if enabled is not True or os.getenv('ENABLE_FAL_ONE_CLIP') != 'true' or os.getenv('ENABLE_PAID_FAL_WORKER') != 'true':
        raise OneClipHeld('One-clip disabled')
    if type(client) is not FalQueueClient or client.one_clip is not True or client.model_id != ONE_CLIP_MODEL:
        raise OneClipHeld('Fixed REST profile required')
    vault = studio_vault_render_requested()
    if vault:
        if not studio_vault_render_enabled():
            raise OneClipHeld('Dedicated Studio render scope required')
        require_one_clip_readiness("worker", vault_key=client.api_key)
    else:
        require_one_clip_readiness("worker")  # legacy lane; general readiness stays hard-blocked
    checkpoint('job_read')
    job = authorized_job(jobs_table, job_id, project_id, owner_id, authorize_job)
    checkpoint('job_guard')
    studio = 'studioLane' in job
    hosted_job = hosted.is_hosted(job)
    if not hosted.subprocess_row_allowed(job, "worker"):
        raise OneClipHeld('Hosted job or worker approval mismatch')
    if vault and not studio:
        raise OneClipHeld('Studio worker cannot run a legacy job')
    if studio:
        if not vault:
            raise OneClipHeld('Studio job requires the Vault render worker')
        from studio_one_clip import approved_cents, approved_job, matches_job, require_storage
        from storage import PrivateOneClipWriter
        name = require_storage()
        if (not approved_job(job_id, project_id, owner_id) or not matches_job(job)
                or approved_cents() != job["estimatedCents"]
                or type(artifact_writer) is not PrivateOneClipWriter
                or getattr(artifact_writer.container, "container_name", None) != name
                or not artifact_writer.private_container_ok()):
            raise OneClipHeld('Studio job not approved')
    expected = binding(job)
    if job.get('status') not in {'queued', 'processing'}:
        raise OneClipHeld('Job not eligible')
    if reservation_covers_profile(finance_table, job_id, project_id, studio_job=job if studio else None) is not True:
        raise OneClipHeld('Reservation required')
    if job['status'] == 'queued':
        checkpoint('job_claim')
        from budgeted_worker_service import _claim_on_table
        if not _claim_on_table(jobs_table, job_id, job):
            raise OneClipHeld('Concurrent claim')
        # Reauthorize and re-read before intent/POST. Crash here holds safely.
        latest = authorized_job(jobs_table, job_id, project_id, owner_id, authorize_job)
        if (latest.get('status') != 'processing' or binding(latest) != expected
                or ('studioLane' in latest) != studio or (studio and not matches_job(latest))
                or latest.get(hosted.TRANSPORT_FIELD) != job.get(hosted.TRANSPORT_FIELD)
                or not hosted.subprocess_row_allowed(latest, "worker")):
            raise OneClipHeld('Claimed scope changed')
        def hosted_dispatch_guard():
            fresh = authorized_job(jobs_table, job_id, project_id, owner_id, authorize_job)
            # Do the local cutoff/permit check last: the Table reads above
            # and inside reservation verification may use the last of the window.
            return (fresh.get("status") == "processing" and binding(fresh) == expected
                    and reservation_covers_profile(
                        finance_table, job_id, project_id, studio_job=fresh) is True
                    and hosted.approved_row(fresh, "worker"))

        # Intent fencing can fail before transport. Until a bound request is
        # read back, never classify this boundary as definitely not sent.
        checkpoint('fal_dispatch', submission='outcome_unknown')
        timeline_mark("provider", "requested")
        submit_once(submission_table, job_id, job['prompt'], client,
            # Re-read immediately before the POST: amount, currency and scope.
            verify_reservation=lambda jid: reservation_covers_profile(finance_table, jid, project_id, studio_job=job if studio else None),
            fence_reservation=lambda jid: fence_reservation_for_submit(finance_table, jid, project_id, studio_job=job if studio else None),
            intent_binding=expected,
            duration_s=job["durationSeconds"] if studio else None,
            **({"submit_guard": hosted_dispatch_guard} if hosted_job else {}))
    checkpoint('submission_readback', submission='outcome_unknown')
    intent = read_intent(submission_table, job_id)
    status_url, result_url = require_binding(intent, expected)
    timeline_mark("provider", "accepted", provider_request_id=intent.get("providerRequestId"))
    checkpoint('fal_status', submission='request_confirmed')
    if job.get('blobName'):
        checkpoint('private_artifact')
        from storage import PrivateOneClipWriter
        if (type(artifact_writer) is not PrivateOneClipWriter or job.get('artifactProfile') != PROFILE
                or job.get('billingStatus') != 'awaiting_verified_charge'
                or artifact_writer.verify(job_id, {'sha256':job.get('artifactSha256'), 'bytes':job.get('artifactBytes')},
                                           **({'duration_s': job['durationSeconds']} if studio and 'durationSeconds' in expected else {})) != job['blobName']):
            raise OneClipHeld('Stored media verification required')
        timeline_mark("artifact", "verified")
        return {'status':'awaiting_verified_charge','event':'one_clip_artifact_verified'}
    # One bounded GET per invocation, checked against the run budget at the call
    # boundary: no budget left means no GET; otherwise the timeout is capped by it.
    timeout = provider_get_timeout(client, remaining)
    if timeout is None:
        return {'status': 'provider_pending', 'event': 'one_clip_budget_spent'}
    status = client.status(status_url, timeout=timeout)
    request_id = intent['providerRequestId']
    if status.get('request_id') != request_id:
        raise OneClipHeld('Provider status identity mismatch')
    if status.get('status') in {'IN_QUEUE', 'IN_PROGRESS'}:
        return {'status': 'provider_pending', 'event': 'one_clip_pending'}
    if status.get('status') != 'COMPLETED' or any(status.get(k) for k in ('error','error_type','cancelled')):
        raise OneClipHeld('Provider result unresolved')
    timeline_mark("provider", "completed", provider_request_id=request_id)
    timeout = provider_get_timeout(client, remaining)
    if timeout is None:
        return {'status': 'provider_pending', 'event': 'one_clip_budget_spent'}
    checkpoint('fal_result')
    result = client.result(result_url, timeout=timeout)
    if (any(result.get(k) for k in ('error','error_type','detail','cancelled'))
            or ('request_id' in result and result['request_id'] != request_id)):
        raise OneClipHeld('Provider result rejected')
    video = result.get('video')
    if type(video) is not dict or video.get('content_type') != 'video/mp4':
        raise OneClipHeld('Provider media missing')
    if artifact_writer is None:
        return {'status': 'awaiting_private_validation', 'event': 'one_clip_pending'}
    checkpoint('private_artifact')
    from one_clip_media import persist_one_clip
    # No provider metadata is authoritative for actual dimensions/bytes/duration.
    persisted = persist_one_clip(job_id=job_id, project_id=project_id, owner_id=owner_id,
        expected=expected, jobs_table=jobs_table, authorize_job=authorize_job,
        video=video, writer=artifact_writer, media_session=media_session)
    if persisted.get("event") in {"one_clip_artifact_verified", "one_clip_artifact_already_recorded"}:
        timeline_mark("artifact", "verified")
    return persisted
