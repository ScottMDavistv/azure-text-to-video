"""R168: immutable long-video quote preview. No persistence or paid side effects."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from hmac import compare_digest
import json
import re
from uuid import UUID, uuid4
from types import MappingProxyType

from duration_policy import CLIP_DURATIONS, HAPPYWAN_OFFERED, STUDIO_DURATIONS, WAN26_OFFERED, WAN26_PROFILE, get_profile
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
FAL_HAPPYWAN_REFERENCE_ENDPOINT = "alibaba/happy-wan/reference-to-video"
MAX_REFERENCE_IMAGES = 4
MAX_REFERENCE_BYTES = 12 * 1024 * 1024                        # one stored (re-encoded) reference image
# 5.4: one fixed sentence, sent after the owner's own words and bound by the quote digest and the payload.
SOUND_SENTENCE = MappingProxyType({
    "scene": "Sound: natural scene sounds and speech only. No music, no singing, no soundtrack.",
    "all": None, "silent": None})
_REFERENCE = ("image", "etag", "size_bytes", "media_type", "url")
_REFERENCE_URL = re.compile(r"https://[a-z0-9.-]{3,200}/fal-reference/[A-Za-z0-9_-]{112}")
_HAPPYWAN_V2 = "r64-happywan-720p-v2"                          # 5.4: whole seconds, sound, reference images
_MODEL_TERMS = MappingProxyType({
    _PROFILE: (FAL_WAN26_ENDPOINT, "r51-wan26-720p-v1", 10, _V1_DURATIONS),
    HAPPYWAN: (FAL_HAPPYWAN_ENDPOINT, "r60-happywan-720p-v1", 10, _V1_DURATIONS),
    "wan27-720p-fixture": (FAL_WAN27_FIXTURE_ENDPOINT, "r51-wan27-fixture-720p-v1", 10, _V1_DURATIONS),
})
# New quotes use the newest version of their model's terms; every older version stays readable, unchanged.
_LATEST_TERMS = MappingProxyType({HAPPYWAN: (FAL_HAPPYWAN_ENDPOINT, _HAPPYWAN_V2, 10, HAPPYWAN_OFFERED)})
_OFFERED = MappingProxyType({_PROFILE: WAN26_OFFERED, HAPPYWAN: HAPPYWAN_OFFERED})
MODEL_ENDPOINTS = frozenset(terms[0] for terms in _MODEL_TERMS.values()) | {FAL_HAPPYWAN_REFERENCE_ENDPOINT}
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
class ReferenceImage:
    """One stored reference image of a shot, in the owner's order: its content, its exact stored version, and
    the one address Fal may read it from. The address is a secret: it never leaves the server but to Fal."""
    image: str = field(repr=False)          # sha256 of the stored bytes
    etag: str = field(repr=False)
    size_bytes: int
    media_type: str
    url: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Shot:
    prompt: str = field(repr=False)
    duration_s: int
    estimated_cents: int
    references: tuple[ReferenceImage, ...] = field(default=(), repr=False)


@dataclass(frozen=True, slots=True)
class FilmSlot:
    """One place in the finished video: a shot of this quote (``shot``, 1-based) or a saved clip of an
    earlier finished video, pinned to its exact archive receipt."""
    duration_s: int
    shot: int | None = None
    quote_id: str | None = None
    position: int | None = None
    bind_id: str | None = field(default=None, repr=False)
    blob_etag: str | None = field(default=None, repr=False)
    size_bytes: int | None = None
    sha256: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class Film:
    """5.3 redo: this quote renders only its own shots; the finished video is ``slots`` in order."""
    base_quote_id: str
    silent: bool
    slots: tuple[FilmSlot, ...]


_PIN = ("quote_id", "position", "bind_id", "blob_etag", "size_bytes", "sha256", "duration_s")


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
    film: Film | None = None
    sound: str | None = None               # 5.4 quotes only: scene, all or silent

    @property
    def per_shot(self):
        """5.4 quotes name an endpoint for every shot. Older ones have exactly one for the whole plan."""
        return self.pricing_version == _HAPPYWAN_V2

    @property
    def silent(self):
        return self.sound == "silent" or (self.film is not None and self.film.silent)

    def shot_endpoint(self, shot):
        if self.per_shot and shot.references:
            return FAL_HAPPYWAN_REFERENCE_ENDPOINT
        return self.model_endpoint

    @property
    def endpoints(self):
        """Every Fal endpoint this plan uses, sorted."""
        return tuple(sorted({self.shot_endpoint(s) for s in self.shots}))

    def provider_text(self, shot):
        """The exact text sent to the model for one shot."""
        text = shot.prompt if not self.shared_brief else self.shared_brief + "\n\n" + shot.prompt
        sentence = SOUND_SENTENCE.get(self.sound)
        return text if sentence is None else text + "\n\n" + sentence

    @property
    def film_slots(self):
        """Every place in the finished video, in order. Without a redo, simply this quote's shots."""
        if self.film is not None:
            return self.film.slots
        return tuple(FilmSlot(s.duration_s, shot=i) for i, s in enumerate(self.shots, 1))

    @property
    def film_seconds(self):
        return sum(s.duration_s for s in self.film_slots)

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
                       "estimated_cents": shot.estimated_cents,
                       **({"reference_images": len(shot.references)} if self.per_shot else {})}
                      for index, shot in enumerate(self.shots, start=1)],
            **({"sound": self.sound} if self.per_shot else {}),
            **({"base_quote_id": self.film.base_quote_id, "silent": self.film.silent,
                "film": [{"duration_s": s.duration_s, "shot": s.shot} for s in self.film.slots]}
               if self.film is not None else {}),
        }


def film_document(film):
    """The film as stored in the quote's body and bound by its digest."""
    return {"base_quote_id": film.base_quote_id, "silent": film.silent,
            "slots": [s.shot if s.shot is not None else {k: getattr(s, k) for k in _PIN} for s in film.slots]}


def _film(doc, shots, durations, limits):
    """A redo's film, strictly checked: each of this quote's shots exactly once and in order, at least one
    saved clip, every saved clip fully pinned, and the whole video within the same limits as any other."""
    if type(doc) is not dict or set(doc) != {"base_quote_id", "silent", "slots"} or type(doc["silent"]) is not bool \
            or type(doc["slots"]) is not list or not len(shots) < len(doc["slots"]) <= limits.max_shots:
        raise PlanRejected("film_invalid")
    slots, own = [], 0
    for raw in doc["slots"]:
        if type(raw) is int:
            own += 1
            if raw != own or own > len(shots):
                raise PlanRejected("film_invalid")
            slots.append(FilmSlot(shots[own - 1].duration_s, shot=own))
            continue
        if (type(raw) is not dict or set(raw) != set(_PIN) or not _positive(raw["position"], MAX_SHOTS_IN_REQUEST)
                or not _positive(raw["size_bytes"], 2**40) or type(raw["duration_s"]) is not int
                or raw["duration_s"] not in durations
                or not all(type(raw[k]) is str and _DIGEST.fullmatch(raw[k]) for k in ("bind_id", "sha256"))
                or type(raw["blob_etag"]) is not str or not 0 < len(raw["blob_etag"]) <= 200):
            raise PlanRejected("film_invalid")
        _identity(raw["quote_id"])
        slots.append(FilmSlot(**raw))
    if own != len(shots):
        raise PlanRejected("film_invalid")
    if sum(s.duration_s for s in slots) > limits.max_seconds:
        raise PlanRejected("duration_limit")
    return Film(_identity(doc["base_quote_id"]), doc["silent"], tuple(slots))


def reference_document(ref):
    return {k: getattr(ref, k) for k in _REFERENCE}


def _references(raw):
    """The stored form only: made by the server from its own upload records, never by a request."""
    if type(raw) is not list or not 1 <= len(raw) <= MAX_REFERENCE_IMAGES:
        raise PlanRejected("reference_images_invalid")
    out = []
    for r in raw:
        if (type(r) is not dict or set(r) != set(_REFERENCE) or not _positive(r["size_bytes"], MAX_REFERENCE_BYTES)
                or type(r["image"]) is not str or not _DIGEST.fullmatch(r["image"])
                or type(r["etag"]) is not str or not 0 < len(r["etag"]) <= 200
                or r["media_type"] not in ("image/png", "image/jpeg")
                or type(r["url"]) is not str or not _REFERENCE_URL.fullmatch(r["url"])):
            raise PlanRejected("reference_images_invalid")
        out.append(ReferenceImage(**r))
    if len({r.image for r in out}) != len(out) or len({r.url for r in out}) != len(out):
        raise PlanRejected("reference_images_invalid")
    return tuple(out)


def make_quote(body, *, project_id, owner_id, limits, now, quote_id=None, model_quotes=False, fixture_model=False,
               film=None, references=None):
    """Calculate a new quote from current server-side terms only. ``film`` (5.3 redo) and ``references`` (5.4:
    {shot number: stored reference documents}) come from the server's own records, never from the request."""
    if type(body) is dict and ("film" in body or any(type(s) is dict and "references" in s
                                                     for s in (body["shots"] if type(body.get("shots")) is list else ()))):
        raise PlanRejected("plan_shape_invalid")
    if references:
        body = _with_references(body, references)
    if film is not None:
        body = {**body, "film": film}
    if type(body) is dict and "model_id" in body:
        if not model_quotes:
            raise PlanRejected("plan_shape_invalid")
        model = body["model_id"]
        if type(model) is not str or model not in _MODEL_TERMS or (model not in (_PROFILE, HAPPYWAN) and not fixture_model):
            raise PlanRejected("model_unavailable")
        _, version, rate, durations = _LATEST_TERMS.get(model) or _MODEL_TERMS[model]
        if model == _PROFILE and (rate != get_profile(WAN26_PROFILE).cents_per_second
                                  or durations != tuple(sorted(STUDIO_DURATIONS))):
            raise PlanRejected("quote_policy_invalid")
        offered = _OFFERED.get(model)
        if offered is not None and type(body.get("shots")) is list and any(
                type(s) is dict and type(s.get("duration_s")) is int and s["duration_s"] not in offered
                for s in body["shots"]):
            raise PlanRejected("shot_duration_unsupported")
        if version == _HAPPYWAN_V2:
            # a redo of a silent video stays silent; without a choice the sound is as before 5.4
            default = "silent" if type(film) is dict and film.get("silent") is True else "all"
            body = {**body, "sound": body.get("sound", default)}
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


def _with_references(body, references):
    """The request's body with the server's reference documents put into their shots."""
    shots = body.get("shots") if type(body) is dict else None
    if (type(shots) is not list or body.get("model_id") != HAPPYWAN
            or not all(type(n) is int and 1 <= n <= len(shots) and type(shots[n - 1]) is dict for n in references)):
        raise PlanRejected("reference_images_invalid")
    return {**body, "shots": [{**s, "references": references[n]} if n in references else s
                              for n, s in enumerate(shots, 1)]}


def _version_model(version):
    """(model, its terms) of a model quote's pricing version, or (None, None)."""
    for terms_by_model in (_MODEL_TERMS, _LATEST_TERMS):
        for key, terms in terms_by_model.items():
            if terms[1] == version:
                return key, terms
    return None, None


def pricing_terms(version):
    """Decode versioned historical terms without consulting mutable live policy."""
    for _, model_version, rate, durations in (*_MODEL_TERMS.values(), *_LATEST_TERMS.values()):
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
    model, terms = _version_model(pricing_version)
    v2 = pricing_version == _HAPPYWAN_V2
    fields = {"shared_brief", "shots", "concurrency", "film"} | ({"model_id"} if model else set()) | ({"sound"} if v2 else set())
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
    sound = body.get("sound") if v2 else None
    if v2 and (type(sound) is not str or sound not in SOUND_SENTENCE):
        raise PlanRejected("sound_invalid")
    extra = len(SOUND_SENTENCE[sound]) + 2 if v2 and SOUND_SENTENCE[sound] else 0
    brief = _text(body.get("shared_brief", ""), required=False, limit=limit)
    seconds = cents = 0
    shots = []
    for raw in raw_shots:
        if type(raw) is not dict or set(raw) - ({"references"} if v2 else set()) != {"prompt", "duration_s"}:
            raise PlanRejected("shot_shape_invalid")
        references = _references(raw["references"]) if "references" in raw else ()
        prompt = _text(raw["prompt"], required=True, limit=limit)
        duration = raw["duration_s"]
        if type(duration) is not int or duration not in durations:
            raise PlanRejected("shot_duration_unsupported")
        # The shared brief is prepended with a blank line in the planned renderer.
        # Both the exact approved text and the effective provider prompt must fit.
        if (len(brief) + 2 if brief else 0) + len(prompt) + extra > limit:
            raise PlanRejected("effective_prompt_too_long")
        estimate = rate * duration
        seconds += duration
        cents += estimate
        shots.append(Shot(prompt, duration, estimate, references))
    if seconds > limits.max_seconds:
        raise PlanRejected("duration_limit")
    if cents > limits.max_cents:
        raise PlanRejected("spend_limit")
    urls = [r.url for s in shots for r in s.references]
    if len(set(urls)) != len(urls):                 # one address serves one image of one shot
        raise PlanRejected("reference_images_invalid")
    film = _film(body["film"], shots, CLIP_DURATIONS if v2 else durations, limits) if "film" in body else None
    if v2 and film is not None and film.silent != (sound == "silent"):
        raise PlanRejected("film_invalid")

    expires = now + _QUOTE_LIFETIME
    fingerprint = _canonical_hash({
        **({"model_id": model, "endpoint_id": terms[0], "provider": "fal",
            "resolution": "720p", "aspect_ratio": "16:9"} if model else {}),
        **({"sound": sound, "shot_endpoints": [FAL_HAPPYWAN_REFERENCE_ENDPOINT if s.references else terms[0] for s in shots],
            "references": [[reference_document(r) for r in s.references] for s in shots]} if v2 else {}),
        "schema": "r64-plan-v2" if v2 else "r51-plan-v1" if model else "r50-plan-v1",
        "profile": model or _PROFILE, "project_id": project_id,
        "owner_id": owner_id, "concurrency": concurrency, "shared_brief": brief,
        "shots": [[shot.duration_s, shot.prompt] for shot in shots],
        **({"film": film_document(film)} if film is not None else {}),
    })
    quote_digest = _canonical_hash({
        "schema": "r50-quote-v1", "quote_id": quote_id, "plan_digest": fingerprint,
        "pricing_version": pricing_version, "currency": "USD",
        "issued_at": now.isoformat(), "expires_at": expires.isoformat(),
        "shot_cents": [shot.estimated_cents for shot in shots], "quote_ceiling_cents": cents,
    })
    return PlanQuote(quote_id, project_id, owner_id, brief, tuple(shots), concurrency,
                     seconds, cents, now, expires, fingerprint, quote_digest, pricing_version, model, film, sound)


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
