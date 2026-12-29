"""Release 4 A23: server-side duration policy and request estimates.

D9 (provisional, Scott 2026-12-01): paid Wan 2.6 720p requests are capped at
5 s per request and 15 s stitched per job; projects also need an
admin-provisioned paid-duration limit. The synthetic acceptance profile is a
separate, non-paid profile: a fixed 300 s plan at 0 cents that never builds a
provider client and never counts against any paid cap.

This module is pure and offline: no provider SDKs, no network, no storage.
"""
from dataclasses import dataclass
import os

from render_request import RenderRequest


class DurationPolicyError(ValueError):
    """The request breaks the duration policy. Nothing was written."""


@dataclass(frozen=True)
class ProfilePolicy:
    profile_id: str
    paid: bool
    model: str | None
    allowed_segment_seconds: tuple
    per_request_max_seconds: int
    per_job_max_seconds: int
    cents_per_second: int
    fixed_segments: tuple | None = None


SYNTHETIC_PROFILE = "synthetic-300s"
WAN26_PROFILE = "wan26-single-5s-720p-v1"  # persisted compatibility ID
STUDIO_DURATIONS = (5, 10, 15)  # Wan 2.6: the only lengths that endpoint accepts
# 5.4 (R190): lengths a new or redone long-video shot may have, by model, and every length a saved clip may
# have. 15 seconds is no longer offered; clips and records that have it stay readable.
MAX_NEW_SHOT_SECONDS = 10
HAPPYWAN_OFFERED = tuple(range(2, MAX_NEW_SHOT_SECONDS + 1))
WAN26_OFFERED = tuple(d for d in STUDIO_DURATIONS if d <= MAX_NEW_SHOT_SECONDS)
HAPPYWAN_READABLE = HAPPYWAN_OFFERED + (15,)
CLIP_DURATIONS = tuple(sorted({*STUDIO_DURATIONS, *HAPPYWAN_READABLE}))


def happywan_tolerance_ms(duration_s):
    """How far a HappyWan clip's real length may be from its planned one. Fal does not document it. One rule
    for the clip check, for saving a clip and for joining, so a clip that is accepted can always be joined."""
    return 500 if duration_s >= 5 else duration_s * 100

# Frozen allowlist. Adding a paid model is out of R4 scope (R44).
PROFILES = {
    SYNTHETIC_PROFILE: ProfilePolicy(
        profile_id=SYNTHETIC_PROFILE, paid=False, model=None,
        allowed_segment_seconds=(60,), per_request_max_seconds=60,
        per_job_max_seconds=300, cents_per_second=0,
        fixed_segments=(60, 60, 60, 60, 60)),
    WAN26_PROFILE: ProfilePolicy(
        profile_id=WAN26_PROFILE, paid=True, model="wan/v2.6/text-to-video",
        allowed_segment_seconds=(5,), per_request_max_seconds=5,
        per_job_max_seconds=15, cents_per_second=10),
}

# D9 (confirmed 2026-12-01): $1.00 project paid limit. Admission caps the
# project's effective ceiling here even if a stored row says more.
PROJECT_PAID_LIMIT_CENTS = 100

PAID_SWITCHES = ("ENABLE_PAID_FAL_WORKER", "ENABLE_LIVE_VIDEO_RENDERING",
                 "ENABLE_PAID_STUDIO_REQUESTS")


@dataclass(frozen=True)
class DurationPlan:
    profile_id: str
    paid: bool
    segments: tuple
    total_seconds: int
    estimated_cents: int

    def to_dict(self):
        return {"profile": self.profile_id, "paid": self.paid,
                "segments": list(self.segments),
                "duration_s": self.total_seconds,
                "estimated_cents": self.estimated_cents}


def get_profile(profile_id):
    if type(profile_id) is not str or profile_id not in PROFILES:
        raise DurationPolicyError("Unsupported render profile")
    return PROFILES[profile_id]


def plan_request(profile_id, duration_s=None, *, studio=False):
    """Turn a requested total duration into a capped, priced segment plan.

    Synthetic: the plan is fixed; any other requested duration is rejected
    rather than silently changed. Paid: the total must be a whole number of
    allowed segments and within the per-job cap. Stitched totals count every
    segment.
    """
    profile = get_profile(profile_id)
    if studio and profile_id == WAN26_PROFILE:
        if type(duration_s) is not int or duration_s not in STUDIO_DURATIONS:
            raise DurationPolicyError("Choose a duration supported by the Studio model")
        RenderRequest(prompt="duration policy check", duration_seconds=duration_s)
        return DurationPlan(profile_id, True, (duration_s,), duration_s,
                            duration_s * profile.cents_per_second)
    if profile.fixed_segments is not None:
        total = sum(profile.fixed_segments)
        if duration_s is not None and (
                type(duration_s) is not int or duration_s != total):
            raise DurationPolicyError(
                "This profile has a fixed duration of %d seconds" % total)
        segments = profile.fixed_segments
    else:
        if type(duration_s) is not int:
            raise DurationPolicyError("Duration must be a whole number of seconds")
        segment = profile.allowed_segment_seconds[0]
        if duration_s < segment or duration_s % segment:
            raise DurationPolicyError(
                "Duration must be a multiple of %d seconds" % segment)
        if duration_s > profile.per_job_max_seconds:
            raise DurationPolicyError(
                "Duration exceeds the %d second limit for this profile"
                % profile.per_job_max_seconds)
        segments = (segment,) * (duration_s // segment)
    for seconds in segments:
        if seconds > profile.per_request_max_seconds:
            raise DurationPolicyError("Segment exceeds the per-request limit")
        if profile.paid:
            # Paid segments must also satisfy the generic provider request bound.
            RenderRequest(prompt="duration policy check", duration_seconds=seconds)
    total = sum(segments)
    if total > profile.per_job_max_seconds:
        raise DurationPolicyError("Total duration exceeds the job limit")
    return DurationPlan(profile.profile_id, profile.paid, tuple(segments),
                        total, total * profile.cents_per_second)


def paid_requests_enabled(environ=None):
    """Paid Studio requests stay off unless every paid switch is exactly 'true'.

    Release 4 deploys none of these switches; this exists so tests can prove
    the paid path reserves before any provider call when it is ever enabled.
    """
    env = os.environ if environ is None else environ
    return all(env.get(name) == "true" for name in PAID_SWITCHES)
