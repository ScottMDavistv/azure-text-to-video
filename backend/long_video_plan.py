"""R168: immutable long-video quote preview. No persistence or paid side effects."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from hmac import compare_digest
import json
import re
from uuid import UUID, uuid4
from types import MappingProxyType

from duration_policy import STUDIO_DURATIONS, WAN26_PROFILE, get_profile
from fal_capture_envelope import FAL_WAN27_FIXTURE_ENDPOINT


MAX_SHOTS_IN_REQUEST = 256
_MAX_COUNTER = (1 << 31) - 1
_MAX_TEXT = 2_000
_PRICING_VERSION = "r50-wan26-quote-v1"
_RATE_VERSION = re.compile(r"r50-wan26-linear-v1:([1-9][0-9]{0,9}):([0-9]{1,2}(?:,[0-9]{1,2})*)")
_V1_DURATIONS = (5, 10, 15)  # Immutable terms for the initial quote schema.
_QUOTE_LIFETIME = timedelta(minutes=10)
_DIGEST = re.compile(r"[0-9a-f]{64}")
_PROFILE = "wan26-720p"
FAL_WAN26_ENDPOINT = "wan/v2.6/text-to-video"
FAL_HAPPYWAN_ENDPOINT = "alibaba/happy-wan/text-to-video"      # 12-26: Fal allows 25,000 characters
HAPPYWAN = "happywan-720p"
_MODEL_TEXT = MappingProxyType({HAPPYWAN: 10_000})             # brief, shot, and both together; others 2,000
_MODEL_TERMS = MappingProxyType({
    _PROFILE: (FAL_WAN26_ENDPOINT, "r51-wan26-720p-v1", 10, _V1_DURATIONS),
    HAPPYWAN: (FAL_HAPPYWAN_ENDPOINT, "r60-happywan-720p-v1", 10, _V1_DURATIONS),
    "wan27-720p-fixture": (FAL_WAN27_FIXTURE_ENDPOINT, "r51-wan27-fixture-720p-v1", 10, _V1_DURATIONS),
})
MODEL_ENDPOINTS = frozenset(terms[0] for terms in _MODEL_TERMS.values())
_POLICY_ENV = ("V50_LONG_VIDEO_MAX_TOTAL_SECONDS", "V50_LONG_VIDEO_MAX_SHOTS",
               "V50_LONG_VIDEO_MAX_CONCURRENCY", "V50_LONG_VIDEO_MAX_CENTS")


class PlanRejected(ValueError):
    """Only fixed, client-safe reason codes are attached to this exception."""


def _positive(value, ceiling=_MAX_COUNTER):
    return type(value) is int and 0 < value <= ceiling


@dataclass(frozen=True, slots=True)
class QuoteLimits:
    max_seconds: int
    max_shots: int
    max_concurrency: int
    max_cents: int

    def __post_init__(self):
        if (not _positive(self.max_seconds) or not _positive(self.max_cents)
                or not _positive(self.max_shots, MAX_SHOTS_IN_REQUEST)
                or not _positive(self.max_concurrency, self.max_shots)):
            raise PlanRejected("quote_policy_invalid")

    @classmethod
    def from_env(cls, env):
        raw = [env.get(name, "") for name in _POLICY_ENV]
        if any(type(value) is not str or not re.fullmatch(r"[1-9][0-9]{0,9}", value)
               for value in raw):
            raise PlanRejected("quote_policy_invalid")
        return cls(*(int(value) for value in raw))


def _identity(value):
    try:
        if type(value) is str and (parsed := UUID(value)).int and str(parsed) == value:
            return value
    except ValueError:
        pass
    raise PlanRejected("quote_binding_invalid")


def _canonical_hash(data):
    return sha256(json.dumps(data, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=True, allow_nan=False).encode("ascii")).hexdigest()


def _text(value, *, required, limit=_MAX_TEXT):
    if (type(value) is not str or len(value) > limit or value.strip() != value
            or (required and not value)
            or any((ord(ch) < 32 and ch not in "\n\t") or ord(ch) == 127
                   or 0xD800 <= ord(ch) <= 0xDFFF for ch in value)):
        raise PlanRejected("plan_text_invalid")
    return value


def _utc(value):
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise PlanRejected("quote_clock_invalid")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class Shot:
    prompt: str = field(repr=False)
    duration_s: int
    estimated_cents: int


@dataclass(frozen=True, slots=True)
class PlanQuote:
    quote_id: str
    project_id: str
    owner_id: str
    shared_brief: str = field(repr=False)
    shots: tuple[Shot, ...] = field(repr=False)
    concurrency: int
    total_seconds: int
    estimated_cents: int
    issued_at: datetime
    expires_at: datetime
    plan_digest: str = field(repr=False)
    quote_digest: str = field(repr=False)
    pricing_version: str = _PRICING_VERSION

    model_id: str | None = None

    @property
    def model_endpoint(self):
        return FAL_WAN26_ENDPOINT if self.model_id is None else _MODEL_TERMS[self.model_id][0]

    def preview(self):
        return {
            **({"model_id": self.model_id, "endpoint_id": self.model_endpoint, "resolution": "720p"}
               if self.model_id is not None else {}),
            "state": "quote_preview", "submission_authorized": False,
            "project_id": self.project_id, "quote_id": self.quote_id,
            "quote_digest": self.quote_digest,
            "profile": self.model_id or _PROFILE, "currency": "USD", "pricing_version": self.pricing_version,
            "expires_at": self.expires_at.isoformat(),
            "shot_count": len(self.shots), "duration_s": self.total_seconds,
            "concurrency": self.concurrency, "estimated_cents": self.estimated_cents,
            "quote_ceiling_cents": self.estimated_cents,
            "shots": [{"position": index, "duration_s": shot.duration_s,
                       "estimated_cents": shot.estimated_cents}
                      for index, shot in enumerate(self.shots, start=1)],
        }


def make_quote(body, *, project_id, owner_id, limits, now, quote_id=None, model_quotes=False, fixture_model=False):
    """Calculate a new quote from current server-side terms only."""
    if type(body) is dict and "model_id" in body:
        if not model_quotes:
            raise PlanRejected("plan_shape_invalid")
        model = body["model_id"]
        if type(model) is not str or model not in _MODEL_TERMS or (model not in (_PROFILE, HAPPYWAN) and not fixture_model):
            raise PlanRejected("model_unavailable")
        _, version, rate, durations = _MODEL_TERMS[model]
        if model == _PROFILE and (rate != get_profile(WAN26_PROFILE).cents_per_second
                                  or durations != tuple(sorted(STUDIO_DURATIONS))):
            raise PlanRejected("quote_policy_invalid")
        return restore_quote(body, project_id=project_id, owner_id=owner_id, limits=limits,
                             now=now, quote_id=quote_id, pricing_version=version)
    rate = get_profile(WAN26_PROFILE).cents_per_second
    durations = tuple(sorted(STUDIO_DURATIONS))
    if not _positive(rate) or not durations or not all(_positive(d, 30) for d in durations):
        raise PlanRejected("quote_policy_invalid")
    version = (_PRICING_VERSION if (rate, durations) == (10, _V1_DURATIONS)
               else f"r50-wan26-linear-v1:{rate}:" + ",".join(map(str, durations)))
    return restore_quote(body, project_id=project_id, owner_id=owner_id, limits=limits,
                         now=now, quote_id=quote_id, pricing_version=version)


def pricing_terms(version):
    """Decode versioned historical terms without consulting mutable live policy."""
    for _, model_version, rate, durations in _MODEL_TERMS.values():
        if version == model_version:
            return rate, durations
    if version == _PRICING_VERSION:
        return 10, _V1_DURATIONS
    if type(version) is str and len(version) <= 330 and (match := _RATE_VERSION.fullmatch(version)):
        rate = int(match[1])
        durations = tuple(int(d) for d in match[2].split(","))
        if (_positive(rate) and all(_positive(d, 30) for d in durations)
                and durations == tuple(sorted(set(durations)))
                and ",".join(map(str, durations)) == match[2]
                and (rate, durations) != (10, _V1_DURATIONS)):
            return rate, durations
    raise PlanRejected("quote_pricing_invalid")


def restore_quote(body, *, project_id, owner_id, limits, now, quote_id, pricing_version):
    """Rebuild from version-bound prices; caller checks stored per-shot amounts and digest."""
    rate, durations = pricing_terms(pricing_version)
    project_id, owner_id = _identity(project_id), _identity(owner_id)
    quote_id = _identity(str(uuid4()) if quote_id is None else quote_id)
    now = _utc(now)
    if not isinstance(limits, QuoteLimits):
        raise PlanRejected("quote_policy_invalid")
    model = next((key for key, terms in _MODEL_TERMS.items() if terms[1] == pricing_version), None)
    fields = {"shared_brief", "shots", "concurrency"} | ({"model_id"} if model else set())
    if (type(body) is not dict or "shots" not in body or set(body) - fields
            or (model is not None and body.get("model_id") != model)):
        raise PlanRejected("plan_shape_invalid")
    raw_shots = body["shots"]
    if type(raw_shots) is not list or not raw_shots:
        raise PlanRejected("plan_shape_invalid")
    if len(raw_shots) > limits.max_shots:
        raise PlanRejected("shot_limit")
    concurrency = body.get("concurrency", 1)
    if type(concurrency) is not int or concurrency != 1:
        raise PlanRejected("concurrency_limit")
    limit = _MODEL_TEXT.get(model, _MAX_TEXT)
    brief = _text(body.get("shared_brief", ""), required=False, limit=limit)
    seconds = cents = 0
    shots = []
    for raw in raw_shots:
        if type(raw) is not dict or set(raw) != {"prompt", "duration_s"}:
            raise PlanRejected("shot_shape_invalid")
        prompt = _text(raw["prompt"], required=True, limit=limit)
        duration = raw["duration_s"]
        if type(duration) is not int or duration not in durations:
            raise PlanRejected("shot_duration_unsupported")
        # The shared brief is prepended with a blank line in the planned renderer.
        # Both the exact approved text and the effective provider prompt must fit.
        if brief and len(brief) + 2 + len(prompt) > limit:
            raise PlanRejected("effective_prompt_too_long")
        estimate = rate * duration
        seconds += duration
        cents += estimate
        shots.append(Shot(prompt, duration, estimate))
    if seconds > limits.max_seconds:
        raise PlanRejected("duration_limit")
    if cents > limits.max_cents:
        raise PlanRejected("spend_limit")

    expires = now + _QUOTE_LIFETIME
    fingerprint = _canonical_hash({
        **({"model_id": model, "endpoint_id": _MODEL_TERMS[model][0], "provider": "fal",
            "resolution": "720p", "aspect_ratio": "16:9"} if model else {}),
        "schema": "r51-plan-v1" if model else "r50-plan-v1",
        "profile": model or _PROFILE, "project_id": project_id,
        "owner_id": owner_id, "concurrency": concurrency, "shared_brief": brief,
        "shots": [[shot.duration_s, shot.prompt] for shot in shots],
    })
    quote_digest = _canonical_hash({
        "schema": "r50-quote-v1", "quote_id": quote_id, "plan_digest": fingerprint,
        "pricing_version": pricing_version, "currency": "USD",
        "issued_at": now.isoformat(), "expires_at": expires.isoformat(),
        "shot_cents": [shot.estimated_cents for shot in shots], "quote_ceiling_cents": cents,
    })
    return PlanQuote(quote_id, project_id, owner_id, brief, tuple(shots), concurrency,
                     seconds, cents, now, expires, fingerprint, quote_digest, pricing_version, model)


def check_acknowledgment(server_quote, *, project_id, owner_id, quote_digest, now):
    """Future caller must supply a trusted stored quote, never deserialize one from the client.

    This checks binding and freshness only. It never grants or records approval,
    reserves a ledger, or makes a job eligible for dispatch.
    """
    now = _utc(now)
    if (not isinstance(server_quote, PlanQuote)
            or server_quote.project_id != _identity(project_id)
            or server_quote.owner_id != _identity(owner_id)
            or type(quote_digest) is not str or not _DIGEST.fullmatch(quote_digest)
            or not compare_digest(server_quote.quote_digest, quote_digest)):
        raise PlanRejected("quote_binding_invalid")
    if not server_quote.issued_at <= now < server_quote.expires_at:
        raise PlanRejected("quote_not_current")
