"""Dedicated hosted Studio scope for one explicitly approved Fal clip.

The API is private and still verifies the signed-in owner. This module grants
no access, opens no network connection and never enables the local pilot.
"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
import re
from uuid import UUID

from duration_policy import STUDIO_DURATIONS, WAN26_PROFILE, plan_request

TRANSPORT = "hosted-fal-v44"
TRANSPORT_FIELD = "studioTransport"
FLAGS = {"api": "STUDIO_HOSTED_FAL_ENABLED", "worker": "STUDIO_HOSTED_FAL_WORKER",
         "settlement": "STUDIO_HOSTED_FAL_SETTLEMENT"}
READS = "STUDIO_HOSTED_FAL_READS"
PREFIX = "STUDIO_HOSTED_FAL_"
NIL = "00000000-0000-0000-0000-000000000000"
SHA = re.compile(r"[0-9a-f]{64}", re.ASCII)
UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", re.ASCII)


def _canonical(value):
    try:
        return type(value) is str and value != NIL and str(UUID(value)) == value
    except ValueError:
        return False


def _off(value):
    return value in (None, "", "false")


def _binding(env, project_id, owner_id):
    return (_canonical(project_id) and _canonical(owner_id)
            and project_id == env.get(PREFIX + "PROJECT_ID")
            and owner_id == env.get(PREFIX + "OWNER_ID")
            and _off(env.get("ENABLE_LOCAL_STUDIO_ONE_CLIP"))
            and _off(env.get("ENABLE_ONE_CLIP_INTAKE")))


def role_enabled(role, environ=None):
    env = os.environ if environ is None else environ
    return (role in FLAGS and env.get(FLAGS[role]) == "true"
            and all(_off(env.get(flag)) for other, flag in FLAGS.items() if other != role)
            and _off(env.get("ENABLE_LOCAL_STUDIO_ONE_CLIP"))
            and _off(env.get("ENABLE_ONE_CLIP_INTAKE")))


def allowed(project_id, owner_id, environ=None):
    """Only permits preparing an exact-profile draft, never charging."""
    env = os.environ if environ is None else environ
    return (role_enabled("api", env) and _binding(env, project_id, owner_id)
            and env.get("STUDIO_INTAKE_PAUSED") == "false")


def read_allowed(project_id, owner_id, environ=None):
    env = os.environ if environ is None else environ
    return ((env.get(READS) == "true" or role_enabled("api", env))
            and _off(env.get(FLAGS["worker"])) and _off(env.get(FLAGS["settlement"]))
            and _binding(env, project_id, owner_id))


def is_hosted(job):
    return job.get(TRANSPORT_FIELD) == TRANSPORT


def exact_plan(plan):
    return any(plan == plan_request(WAN26_PROFILE, duration, studio=True)
               for duration in STUDIO_DURATIONS)


def _approved_plan(env):
    # Existing permits did not have a duration field and authorized only 5 s.
    # A new permit must bind the exact provider duration and its exact price.
    duration = env.get(PREFIX + "APPROVED_DURATION_SECONDS", "5")
    cents = env.get(PREFIX + "APPROVED_CENTS")
    for seconds in STUDIO_DURATIONS:
        if duration == str(seconds):
            plan = plan_request(WAN26_PROFILE, seconds, studio=True)
            return plan if cents == str(plan.estimated_cents) else None
    return None


def _cutoff_time(env):
    cutoff = env.get(PREFIX + "NOT_AFTER", "")
    if not isinstance(cutoff, str) or not UTC.fullmatch(cutoff):
        return None
    try:
        return datetime.fromisoformat(cutoff[:-1] + "+00:00")
    except ValueError:
        return None


def settlement_cutoff_matches(not_after, environ=None):
    env = os.environ if environ is None else environ
    if _off(env.get(FLAGS["settlement"])):
        return True  # legacy path keeps its existing cutoff guards
    end = _cutoff_time(env)
    return (role_enabled("settlement", env) and end is not None
            and isinstance(not_after, datetime) and not_after.utcoffset() == timedelta(0)
            and not_after == end)


def _cutoff(env, when):
    end = _cutoff_time(env)
    return (end is not None and isinstance(when, datetime) and when.utcoffset() == timedelta(0)
            and when < end and end - when <= timedelta(hours=8))


def approved_ids(job_id, project_id, owner_id, role, *, environ=None, now=None):
    env = os.environ if environ is None else environ
    when = datetime.now(timezone.utc) if now is None else now
    pinned_digest = env.get(PREFIX + "PROMPT_SHA256", "")
    return (role_enabled(role, env) and _binding(env, project_id, owner_id)
            and (role != "api" or allowed(project_id, owner_id, env))
            and _canonical(job_id) and job_id == env.get(PREFIX + "JOB_ID")
            and type(pinned_digest) is str and bool(SHA.fullmatch(pinned_digest))
            and _approved_plan(env) is not None
            and _cutoff(env, when))


def approved_cents(environ=None):
    env = os.environ if environ is None else environ
    plan = _approved_plan(env)
    if plan is None:
        raise ValueError("Exact hosted clip duration and price approval required")
    return plan.estimated_cents


def approved_row(job, role, *, environ=None, now=None):
    env = os.environ if environ is None else environ
    if not is_hosted(job) or not approved_ids(job.get("RowKey"), job.get("projectId"),
                                              job.get("createdBy"), role, environ=env, now=now):
        return False
    prompt = job.get("prompt")
    try:
        digest = sha256(prompt.encode("utf-8")).hexdigest() if type(prompt) is str else None
    except UnicodeError:
        return False
    plan = _approved_plan(env)
    return (plan is not None and digest is not None and digest == env.get(PREFIX + "PROMPT_SHA256")
            and job.get("promptSha256") == digest and job.get("profile") == plan.profile_id
            and type(job.get("durationSeconds")) is int and job["durationSeconds"] == plan.total_seconds
            and type(job.get("estimatedCents")) is int and job["estimatedCents"] == plan.estimated_cents)


def subprocess_row_allowed(job, role, *, environ=None):
    """Legacy workers may never handle a hosted or unknown transport marker."""
    env = os.environ if environ is None else environ
    if env.get(FLAGS[role]) == "true" or TRANSPORT_FIELD in job:
        return approved_row(job, role, environ=env)
    return True
