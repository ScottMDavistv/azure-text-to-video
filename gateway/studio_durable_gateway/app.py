"""Durable owner-only Studio, separate from the temporary read-only factory.

A deployment must explicitly select its mode. The private API separately
enforces intake, ownership and synthetic dispatch. This gateway never starts
the worker, follows a redirect, retries a mutation, or logs a request body.
"""
import asyncio
import base64
from collections import deque
import contextvars
import dataclasses
from dataclasses import dataclass
import hmac
import http.client
import json
from uuid import uuid4
import time
from datetime import datetime, timezone
import re
import secrets

from studio_owner_gateway import pins, routes
from . import billing, fal_keys, money, price_basis, segments, timeline, versions, work
from studio_owner_gateway.app import SECURITY_HEADERS, OwnerGateway
from studio_owner_gateway.config import OwnerBinding, canonical_uuid
from studio_owner_gateway.tokens import (
    KeysUnavailable, TokenForbidden, TokenInvalid, bearer_from_header, verify_access_token,
)
from studio_owner_gateway.upstream import (
    FixedUpstream, UpstreamResponse, UpstreamUnavailable, UpstreamUnexpected,
    build_request_headers, R184_TRACE,
)

MODE_KEY = "STUDIO_DURABLE_MODE"
SHUT = "owner-reads"
SYNTHETIC = "owner-synthetic"
HOSTED_PAID = "owner-hosted-fal"
HOSTED_OWNER_KEY = "STUDIO_HOSTED_FAL_OWNER_ID"
PROFILE = "synthetic-300s"
PAID_PROFILE = "wan26-single-5s-720p-v1"
# Mirror the one pinned model's offline contract at the gateway boundary.
PAID_CLIP_CENTS = {5: 50, 10: 100, 15: 150}
LIMITS_ROUTE = routes.Route(
    "project-limits", re.compile(rf"/projects/(?P<project>{routes.UUID_RE})/limits\Z"),
    True, "json", None)
PAID_LIMITS_ROUTE = routes.Route(
    "project-paid-limits", re.compile(rf"/projects/(?P<project>{routes.UUID_RE})/paid-limits\Z"),
    True, "json", None)

BILLING_ROUTE = routes.Route(
    "studio-billing", re.compile(rf"/projects/(?P<project>{routes.UUID_RE})/studio-billing\Z"),
    True, "json", None)

# Release 5.2.1 (ChatGPT Medium): the owner's read-only stop status, so an
# uncertain stop can be resolved without repeating the write.
CANCEL_STATUS_ROUTE = routes.Route(
    "lv-cancel-status",
    re.compile(rf"/projects/(?P<project>{routes.UUID_RE})/long-video/quotes/(?P<quote>{routes.UUID_RE})/cancel\Z"),
    True, "json", None)
STATUS_STATES = frozenset({"not_cancelled", "cancellation_requested", "cancelled"})
# R184 P11: the owner's ledger setup status (reads only), with STUDIO_ENABLE_R184_SETUP=true.
SETUP_STATUS_ROUTE = routes.Route(
    "lv-setup-status", re.compile(rf"/projects/(?P<project>{routes.UUID_RE})/ledger/setup\Z"), True, "json", None)
SETUP_ACCOUNT_BOOLS = ("baselineSet", "ready", "admissionStopped", "dispatchStopped")
SETUP_ACCOUNT_INTS = ("stopVersion", "collectorEpoch", "openBillAnomalies", "openConflicts")
SETUP_ACCOUNT_NANOS = ("capacityNano", "reserveNano", "exposureNano", "postedNano", "unmatchedNano")


def _setup_status(doc):
    """Only fixed fields, each type-checked."""
    def nano(v):
        return type(v) is str and re.fullmatch(r"-?[0-9]{1,24}", v) is not None

    def text(v, n=80):
        return v is None or (type(v) is str and len(v) <= n)
    if isinstance(doc, dict):
        doc = {"check": None, "policy": None, **doc}  # an API older than 5.3, or 5.4, has no such field
    if not isinstance(doc, dict) or set(doc) != {"account", "cutover", "freeze", "activation", "check", "policy"}:
        raise ValueError("unexpected setup status")
    a, c, f, act = doc["account"], doc["cutover"], doc["freeze"], doc["activation"]
    if a is not None and not (isinstance(a, dict)
                              and set(a) == set(SETUP_ACCOUNT_BOOLS + SETUP_ACCOUNT_INTS + SETUP_ACCOUNT_NANOS)
                              and all(type(a[k]) is bool for k in SETUP_ACCOUNT_BOOLS)
                              and all(type(a[k]) is int and 0 <= a[k] < 2**53 for k in SETUP_ACCOUNT_INTS)
                              and all(nano(a[k]) for k in SETUP_ACCOUNT_NANOS)):
        raise ValueError("unexpected setup account")
    if c is not None and not (isinstance(c, dict) and set(c) == {"inventoryDigest", "legacyExposureNano"}
                              and text(c["inventoryDigest"], 128) and nano(c["legacyExposureNano"])):
        raise ValueError("unexpected setup cutover")
    if f is not None and not (isinstance(f, dict) and set(f) == {"freezeId", "freezeAt", "teamCreatedAt", "baselineAt"}
                              and all(text(f[k]) for k in f)):
        raise ValueError("unexpected setup freeze")
    if act is not None and not (isinstance(act, dict) and set(act) == {"activationId", "state", "expiresAt"}
                                and all(text(act[k]) for k in act)):
        raise ValueError("unexpected setup activation")
    chk = doc["check"]                                # 5.3: the open activation check, or null
    if chk is not None and not (isinstance(chk, dict)
                                and set(chk) == {"challengeId", "purpose", "expiresAt", "renderAttested", "policyAttested"}
                                and type(chk["challengeId"]) is str
                                and re.fullmatch(r"[0-9a-f]{32}", chk["challengeId"])
                                and chk["purpose"] in ("activate", "reverify", "replace") and text(chk["expiresAt"])
                                and chk["expiresAt"] is not None
                                and type(chk["renderAttested"]) is bool and type(chk["policyAttested"]) is bool):
        raise ValueError("unexpected setup check")
    pol = doc["policy"]                               # 5.4: what the approved policy asks of a key; no secret, no key

    def words(v):
        return type(v) is list and 1 <= len(v) <= 16 and all(type(x) is str and 0 < len(x) <= 128 for x in v)
    if pol is not None and not (isinstance(pol, dict)
                                and set(pol) == {"digest", "acceptedAt", "endpoints", "egressIps", "permissions",
                                                 "maxLifetimeDays"}
                                and _digest_ok(pol["digest"]) and text(pol["acceptedAt"]) and words(pol["endpoints"])
                                and words(pol["egressIps"]) and words(pol["permissions"])
                                and type(pol["maxLifetimeDays"]) is int and 1 <= pol["maxLifetimeDays"] <= 365):
        raise ValueError("unexpected setup policy")
    return {"account": a, "cutover": c, "freeze": f, "activation": act, "check": chk, "policy": pol}


# Release 5.3: build status for a returning owner. Reads only, relayed with STUDIO_ENABLE_R184_LEDGER=true.
BUILDS_ROUTE = routes.Route(
    "lv-builds", re.compile(rf"/projects/(?P<project>{routes.UUID_RE})/long-video/builds\Z"), True, "json", None)
BUILD_ROUTE = routes.Route(
    "lv-build", re.compile(rf"/projects/(?P<project>{routes.UUID_RE})/long-video/quotes/(?P<quote>{routes.UUID_RE})/build\Z"),
    True, "json", None)
# 5.4: the prompts one finished video was made from, for its owner, when "Start from the old prompt" is chosen.
PROMPTS_ROUTE = routes.Route(
    "lv-prompts", re.compile(rf"/projects/(?P<project>{routes.UUID_RE})/long-video/quotes/(?P<quote>{routes.UUID_RE})/prompts\Z"),
    True, "json", None)
BUILD_PHASES = frozenset({"not_approved", "prepared", "unconfirmed", "rendering", "finishing", "ready", "stopped", "failed"})
BUILD_REASONS = frozenset({
    "joining_video", "publish_failed", "shot_failed", "price_changed", "send_lost", "clip_unavailable", "cutoff_passed",
    "needs_review", "saving_clip", "provider_rendering", "waiting_for_billing", "send_unconfirmed", "sending",
    "stopped_by_administrator", "activation_expired", "waiting_for_ledger_data", "waiting_to_send", "fal_refused",
    "waiting_for_funds"})
SHOT_STATES = frozenset({"saved", "rendered", "never_received", "failed", "not_sent", "price_changed", "rendering",
                         "unconfirmed", "sending", "waiting"})
READY_REASONS = frozenset({"ledger_not_set_up", "stopped_by_administrator", "activation_missing", "activation_expired",
                           "waiting_for_ledger_data", "another_build_open", "build_unconfirmed"})
_BUILD_QUOTE = contextvars.ContextVar("lv_build_quote", default=None)
_TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?\+00:00\Z")


def _is_nano(v, *, none=False):
    return (none and v is None) or (type(v) is str and re.fullmatch(r"[0-9]{1,24}", v) is not None)


def _is_time(v, *, none=True):
    return (none and v is None) or (type(v) is str and _TIME_RE.fullmatch(v) is not None)


def _film_ok(film, shots):
    """The finished video's places in order: ``shot`` numbers this quote's own shots 1..n; null is a saved clip."""
    return (type(film) is list and shots <= len(film) <= 256
            and all(type(x) is dict and set(x) == {"duration_s", "shot"} and type(x["duration_s"]) is int
                    and 1 <= x["duration_s"] <= 60 and (x["shot"] is None or type(x["shot"]) is int) for x in film)
            and [x["shot"] for x in film if x["shot"] is not None] == list(range(1, shots + 1)))


def _build_status(doc, project, quote):
    """Exactly the fixed fields, each checked, for the exact project and quote relayed. Status words only:
    no prompt, request ID, Blob path or digest can pass."""
    keys = {"quote_id", "project_id", "as_of", "phase", "reason", "shot", "shots", "shot_count", "max_charge_nano",
            "charged_nano", "held_nano", "approved_at", "closed_at", "cutoff", "settling", "stopped", "film", "sound", "finished_at"}
    if isinstance(doc, dict):
        doc = {"sound": None, "finished_at": None, **doc}     # an API before 5.4 part 4 has no such fields
    if (not isinstance(doc, dict) or set(doc) != keys or doc["project_id"] != project or doc["quote_id"] != quote
            or doc["phase"] not in BUILD_PHASES or not (doc["reason"] is None or doc["reason"] in BUILD_REASONS)
            or type(doc["shot_count"]) is not int or not 1 <= doc["shot_count"] <= 256
            or not _film_ok(doc["film"], doc["shot_count"])
            or not (doc["shot"] is None or (type(doc["shot"]) is int and 1 <= doc["shot"] <= doc["shot_count"]))
            or not all(_is_nano(doc[k], none=True) for k in ("max_charge_nano", "charged_nano", "held_nano"))
            or not all(_is_time(doc[k]) for k in ("approved_at", "closed_at", "cutoff", "finished_at"))
            or not (doc["sound"] is None or doc["sound"] in SOUNDS)
            or not _is_time(doc["as_of"], none=False)
            or type(doc["settling"]) is not bool or type(doc["stopped"]) is not bool
            or type(doc["shots"]) is not list or len(doc["shots"]) not in (0, doc["shot_count"])):
        raise ValueError("unexpected build status")
    for i, s in enumerate(doc["shots"], 1):
        if (not isinstance(s, dict) or set(s) != {"position", "duration_s", "state", "charged_nano", "held_nano"}
                or s["position"] != i or type(s["position"]) is not int or type(s["duration_s"]) is not int
                or not 1 <= s["duration_s"] <= 60 or s["state"] not in SHOT_STATES
                or not _is_nano(s["charged_nano"]) or not _is_nano(s["held_nano"])):
            raise ValueError("unexpected build shot")
    return doc


def _prompts(doc, project, quote):
    if (not isinstance(doc, dict) or set(doc) != {"project_id", "quote_id", "shared_brief", "shots"} or (doc["project_id"], doc["quote_id"]) != (project, quote)
            or type(doc["shared_brief"]) is not str or len(doc["shared_brief"]) > 20_000 or type(doc["shots"]) is not list or not 1 <= len(doc["shots"]) <= 256
            or not all(type(s) is dict and set(s) == {"prompt", "same_look"} and type(s["prompt"]) is str and 1 <= len(s["prompt"]) <= 20_000
                       and type(s["same_look"]) is bool for s in doc["shots"])):
        raise ValueError("unexpected prompts")
    return doc


ACCOUNT_NANOS = ("counted_nano", "held_nano", "unmatched_nano", "recent_nano", "reserve_nano", "baseline_nano", "lowest_nano",
                 "posted_nano")
ACCOUNT_NANOS_OR_NULL = ("balance_nano", "billed_nano", "quote_max_nano", "quote_short_nano")
ACCOUNT_BOOLS = ("baseline_set", "ready", "plan_open", "admission_stopped", "dispatch_stopped")
ACCOUNT_INTS = ("collector_epoch", "collector_generation", "open_conflicts", "open_bill_anomalies")
ACCOUNT_KEYS = frozenset(ACCOUNT_NANOS + ACCOUNT_NANOS_OR_NULL + ACCOUNT_BOOLS + ACCOUNT_INTS
                         + ("as_of", "observed_at", "evidence", "capacity_nano", "quote_id"))


def _account_ok(a):
    """The ledger's account summary: exactly these amounts, times, counts and fixed words, or null."""
    return a is None or (
        isinstance(a, dict) and set(a) == ACCOUNT_KEYS
        and all(_is_nano(a[k]) for k in ACCOUNT_NANOS) and all(_is_nano(a[k], none=True) for k in ACCOUNT_NANOS_OR_NULL)
        and type(a["capacity_nano"]) is str and re.fullmatch(r"-?[0-9]{1,24}", a["capacity_nano"]) is not None
        and all(type(a[k]) is bool for k in ACCOUNT_BOOLS)
        and all(type(a[k]) is int and 0 <= a[k] < 2**53 for k in ACCOUNT_INTS)
        and type(a["evidence"]) is str and a["evidence"] in ("fresh", "stale", "unavailable")
        and _is_time(a["as_of"], none=False) and _is_time(a["observed_at"])
        and (a["balance_nano"] is None) == (a["observed_at"] is None) == (a["evidence"] == "unavailable")
        and (a["quote_id"] is None or (type(a["quote_id"]) is str and re.fullmatch(routes.UUID_RE, a["quote_id"]) is not None))
        and (a["quote_id"] is None) == (a["quote_max_nano"] is None) == (a["quote_short_nano"] is None))


def _build_list(doc, project):
    if isinstance(doc, dict):
        doc = {"account": None, **doc}                    # an API older than the account summary has no such field
    if not isinstance(doc, dict) or set(doc) != {"project_id", "as_of", "readiness", "builds", "account"} \
            or not _account_ok(doc["account"]) \
            or doc["project_id"] != project or not _is_time(doc["as_of"], none=False):
        raise ValueError("unexpected build list")
    r, rows = doc["readiness"], doc["builds"]
    if isinstance(r, dict):
        r = doc["readiness"] = {"key_ends": None, **r}        # an API before 5.4 has no such field
    if (not isinstance(r, dict) or set(r) != {"state", "reasons", "available_nano", "key_ends"}
            or not (r["key_ends"] is None or (isinstance(r["key_ends"], dict) and set(r["key_ends"]) == {"key", "at"}
                                              and r["key_ends"]["key"] in ("render", "read") and _is_time(r["key_ends"]["at"], none=False)))
            or r["state"] not in ("ready", "waiting", "blocked") or type(r["reasons"]) is not list
            or not all(type(x) is str and x in READY_REASONS for x in r["reasons"])
            or (r["state"] == "ready") != (r["reasons"] == [])
            or not (r["available_nano"] is None or (type(r["available_nano"]) is str
                                                    and re.fullmatch(r"-?[0-9]{1,24}", r["available_nano"])))):
        raise ValueError("unexpected readiness")
    keys = {"quote_id", "phase", "reason", "approved_at", "closed_at", "opened_at", "max_charge_nano"}
    if type(rows) is not list or len(rows) > 50:
        raise ValueError("unexpected build list")
    for b in rows:
        if (not isinstance(b, dict) or set(b) != keys or type(b["quote_id"]) is not str
                or not re.fullmatch(routes.UUID_RE, b["quote_id"]) or b["phase"] not in BUILD_PHASES
                or not (b["reason"] is None or b["reason"] in BUILD_REASONS) or not _is_nano(b["max_charge_nano"], none=b["phase"] in ("prepared", "unconfirmed", "not_approved"))
                or not all(_is_time(b[k]) for k in ("approved_at", "closed_at", "opened_at"))):
            raise ValueError("unexpected build row")
    if len({b["quote_id"] for b in rows}) != len(rows):
        raise ValueError("unexpected build list")
    return doc

# Release 5.2.2: the owner's download of a published long video. Read-only,
# off unless STUDIO_ENABLE_LONG_VIDEO_EXPORT=true; the API checks ownership and
# the verified publication receipt. Streamed whole (no Range), like one-clip.
EXPORT_ROUTE = routes.Route(
    "lv-export",
    re.compile(rf"/projects/(?P<project>{routes.UUID_RE})/long-video/quotes/{routes.UUID_RE}/export\Z"),
    True, "video", None)
LONG_VIDEO_MAX_BYTES = 512 * 1024 * 1024
LONG_VIDEO_STREAM_DEADLINE_S = 300
_STATUS_QUOTE = contextvars.ContextVar("lv_cancel_status_quote", default=None)

MAX_INPUT = 16 * 1024
MAX_CHUNKS = 64
BODY_TIMEOUT = 5
SHA = re.compile(r"[0-9a-f]{64}\Z")
ID = routes.UUID_RE
MUTATIONS = (
    ("POST", re.compile(rf"/projects/(?P<project>{ID})/jobs\Z"), "create", 201),
    ("PUT", re.compile(rf"/projects/(?P<project>{ID})/jobs/(?P<job>{ID})/draft\Z"), "revise", 200),
    ("POST", re.compile(rf"/projects/(?P<project>{ID})/jobs/(?P<job>{ID})/confirm\Z"), "confirm", 200),
    ("POST", re.compile(rf"/projects/(?P<project>{ID})/jobs/(?P<job>{ID})/queue\Z"), "queue", 200),
)
MODEL_QUOTES = {
    "happywan-720p": "alibaba/happy-wan/text-to-video",
    "wan26-720p": "wan/v2.6/text-to-video",
    "wan27-720p-fixture": "fal-ai/wan/v2.7/text-to-video",
}
# Release 5.4: HappyWan shots with reference images go to its second endpoint, at the same price.
HAPPYWAN_REFERENCE = "alibaba/happy-wan/reference-to-video"
SHOT_SECONDS = {"happywan-720p": tuple(range(2, 11)), "wan26-720p": (5, 10), "wan27-720p-fixture": (5, 10, 15)}
SOUNDS = ("scene", "all", "silent")
MAX_SHOT_IMAGES = 4
LONG_VIDEO_MUTATIONS = (
    (re.compile(rf"/projects/(?P<project>{ID})/long-video/quotes\Z"), "lv-mint", 201),
    (re.compile(rf"/projects/(?P<project>{ID})/long-video/quotes/(?P<job>{ID})/approve\Z"), "lv-approve", 200),
    # Release 5.2.1: the owner's cancel is the durable live stop (no body).
    (re.compile(rf"/projects/(?P<project>{ID})/long-video/quotes/(?P<job>{ID})/cancel\Z"), "lv-cancel", 200),
)
# R184 (protocol v3): the owner's ledger preview. Relayed only with STUDIO_ENABLE_R184_LEDGER=true;
# no body, read-only at the ledger (approve_preview never commits).
LEDGER_MUTATIONS = (
    # 5.4: one picture the owner chose, as the request body. It is stored privately and spends nothing.
    (re.compile(rf"/projects/(?P<project>{ID})/long-video/images\Z"), "lv-image", 201),
    # 5.3: a new quote that redoes chosen shots of a finished video. Commits and spends nothing.
    (re.compile(rf"/projects/(?P<project>{ID})/long-video/quotes/(?P<job>{ID})/redo\Z"), "lv-redo", 201),
    (re.compile(rf"/projects/(?P<project>{ID})/long-video/quotes/(?P<job>{ID})/ledger-preview\Z"), "lv-ledger-preview", 200),
)
# R184 P11 (12-22): the owner's ledger setup steps. Relayed only with STUDIO_ENABLE_R184_SETUP=true
# (and the ledger flag). The step name rides in Mutation.job. The writer still needs the owner's
# Ledger.Owner token (relayed on lv-setup only) and the preview's confirm hash.
SETUP_STEPS = ("record-cutover", "record-pilot-scope", "freeze-for-baseline", "cancel-freeze", "quiet-period-start",
               "activation-challenge", "record-activation", "resume", "revoke-activation", "record-render-policy",
               "accept-key-policy")
_STEP = "(?P<job>" + "|".join(SETUP_STEPS) + ")"
SETUP_MUTATIONS = (
    (re.compile(rf"/projects/(?P<project>{ID})/ledger/setup/{_STEP}/preview\Z"), "lv-setup-preview", 200),
    (re.compile(rf"/projects/(?P<project>{ID})/ledger/setup/{_STEP}\Z"), "lv-setup", 200),
)
STOPS = ((re.compile(rf"/projects/(?P<project>{ID})/ledger/setup/stop\Z"), "lv-setup-stop", 200), *versions.STOP)
SETUP_ROUTES = frozenset({"lv-setup-stop", "lv-setup-preview", "lv-setup"})
SETUP_RESULT_FIELDS = frozenset({"scopeKey", "freezeId", "challengeId", "expiresAt", "activationId", "policyDigest"})
NO_BODY = frozenset({"queue", "lv-cancel", "lv-ledger-preview", "lv-setup-stop"}) | versions.NO_BODY | segments.NO_BODY
# One per-route body cap, enforced by the handler and the adapter alike.
BODY_LIMITS = {"queue": 0, "lv-cancel": 0, "lv-ledger-preview": 0, "lv-mint": 256 * 1024, "lv-redo": 256 * 1024, "lv-approve": 1024,
               "lv-setup-stop": 0, "lv-setup-preview": 16 * 1024, "lv-setup": 16 * 1024, "lv-image": 10 * 1024 * 1024}
BODY_LIMITS.update({**versions.BODY_LIMITS, **segments.BODY_LIMITS, **fal_keys.BODY_LIMITS})
FILE_ROUTES = frozenset({"lv-image", versions.LOGO})
IMAGE_TYPES = frozenset({b"image/png", b"image/jpeg", b"image/webp"})
IMAGE_CHUNKS, IMAGE_TIMEOUT = 4096, 60
# 5.4: the address Fal reads one reference image from. The 256-bit ID is the only credential: it is never logged,
# and it goes to the private API in a header, never in a path.
FAL_REFERENCE_PREFIX = "/fal-reference/"
_GRANT = re.compile(r"/fal-reference/([A-Za-z0-9_-]{112})\Z")
MAX_REFERENCE_BYTES = 12 * 1024 * 1024
WAKE_EVERY_S = 300
WAKES_PER_DAY = 24
# 5.4 (review H3): limits on addresses this Studio really made. A made-up one never gets this far.
REFERENCE_KEY = "STUDIO_REFERENCE_KEY"
REFERENCE_AT_ONCE, REFERENCE_PER_MINUTE, REFERENCE_PER_GRANT = 8, 240, 40


# 5.4 (review H3): opening the page wakes the API only for a browser the owner signed in on before. The mark is
# signed, so a restart or another replica needs no memory to refuse everyone else. It opens nothing else.
SEEN_COOKIE, SEEN_FOR_S, SEEN_AGAIN_S = "__Host-vr_seen", 30 * 86400, 7 * 86400


@dataclasses.dataclass(frozen=True)
class _Asked(routes.Route):
    """A read of one named thing, with the ID that was asked for."""
    asked: str = ""


class SeenMark:
    def __init__(self, raw_key, *, wall=time.time):
        ok = type(raw_key) is str and re.fullmatch(r"[0-9a-f]{64}", raw_key)
        self._key, self._wall = bytes.fromhex(raw_key) if ok else None, wall

    def _mac(self, head):
        return hmac.new(self._key, b"vr-seen-v1" + head, "sha256").digest()[:16]

    def left(self, headers):
        """Seconds the browser's mark still has; 0 for none, a made-up or an old one."""
        for value in [v for k, v in headers if k.lower() == b"cookie"][:1]:
            m = re.search(rb"(?:^|; )" + SEEN_COOKIE.encode() + rb"=([A-Za-z0-9_-]{48})(?:;|\Z)", value[:4096])
            if m and self._key is not None:
                raw = base64.urlsafe_b64decode(m[1])
                if hmac.compare_digest(raw[20:], self._mac(raw[:20])):
                    return max(0, int.from_bytes(raw[:4], "big") - int(self._wall()))
        return 0

    def header(self):
        head = (int(self._wall()) + SEEN_FOR_S).to_bytes(4, "big") + secrets.token_bytes(16)
        mark = base64.urlsafe_b64encode(head + self._mac(head)).decode()
        return b"set-cookie", f"{SEEN_COOKIE}={mark}; Path=/; Max-Age={SEEN_FOR_S}; Secure; HttpOnly; SameSite=Lax".encode()


class ReferenceGate:
    """Decides on an address by itself, before anything is called: its signature and expiry (the same check as
    the API's ``reference_images.signed``), then how often it was used here and how much is running."""

    def __init__(self, raw_key, *, wall=time.time, clock=time.monotonic):
        ok = type(raw_key) is str and re.fullmatch(r"[0-9a-f]{64}", raw_key)
        self._key, self._wall, self._clock = bytes.fromhex(raw_key) if ok else None, wall, clock
        self._used, self._recent, self._running = {}, deque(), 0

    def enter(self, grant):
        """None: go on, and call ``leave`` afterwards. Otherwise why not."""
        if self._key is None:
            return "reference-refused"
        raw, now = base64.urlsafe_b64decode(grant), self._wall()
        ends = int.from_bytes(raw[32:36], "big")
        if not hmac.compare_digest(raw[68:], hmac.new(self._key, b"vr-reference-v1" + raw[:68], "sha256").digest()[:16]) \
                or now >= ends:
            return "reference-refused"
        tick = self._clock()
        while self._recent and self._recent[0] <= tick - 60:
            self._recent.popleft()
        used = self._used.get(raw[:32], (0, ends))[0]
        if used >= REFERENCE_PER_GRANT or self._running >= REFERENCE_AT_ONCE or len(self._recent) >= REFERENCE_PER_MINUTE:
            return "reference-limited"
        if len(self._used) >= 4096:                          # only real, unexpired addresses are ever counted
            self._used = {k: v for k, v in self._used.items() if v[1] > now}
            if len(self._used) >= 4096 and raw[:32] not in self._used:
                return "reference-limited"
        self._used[raw[:32]] = (used + 1, ends)
        self._recent.append(tick)
        self._running += 1
        return None

    def leave(self):
        self._running -= 1
# R184: the owner's delegated Ledger.Owner token (a JWT), relayed on lv-approve only, never logged.
OWNER_TOKEN_HEADER = b"x-ledger-owner-token"
OWNER_TOKEN_RE = re.compile(rb"[A-Za-z0-9_-]{10,4096}\.[A-Za-z0-9_-]{10,4096}\.[A-Za-z0-9_-]{10,4096}")
OWNER_TOKEN_MAX = 8192
CUTOFF_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?\+00:00\Z")
R184_APPROVE_STATES = frozenset({"approved", "approval_pending_confirmation"})
R184_CANCEL_STATES = frozenset({"cancelled", "complete", "reconciled", "cancel_pending_confirmation"})
# 12-21: the reason a long-video refusal (409/422) carries, passed to Studio only when it is one of these
# fixed codes, so the owner sees "prices not ready" rather than a generic refusal. Nothing else is echoed.
LV_REASON_ROUTES = versions.NAMES | segments.NAMES | fal_keys.NAMES | frozenset({"lv-image", "lv-mint", "lv-redo", "lv-approve", "lv-cancel", "lv-ledger-preview", "lv-setup-preview",
                              "lv-setup", "lv-setup-stop"})
LV_REASON_CODES = frozenset({
    # capacity ledger (writer) refusals reachable from preview, approve and cancel
    "account_missing", "price_unavailable", "price_invalid", "shape_not_allowed", "lane_disabled", "lane_fenced", "lane_busy",
    "cutoff_passed", "quote_expired", "invalid_request", "confirm_mismatch", "approval_exists", "approval_missing",
    "admission_stopped", "build_unconfirmed", "build_not_prepared", "insufficient_capacity", "owner_required", "owner_token_stale", "owner_token_used",
    "freeze_active", "stopped", "shot_prompt_exceeds_profile", "ledger_confirmation_invalid",
    # API quote and plan refusals
    "redo_invalid", "redo_base_unavailable", "film_invalid",
    "image_invalid", "image_too_small", "image_missing", "reference_images_invalid", "reference_images_off",
    "reference_image_changed", "sound_invalid", "policy_not_accepted", "policy_already_accepted", "format_not_enabled", "reference_images_off", *versions.REASONS, *segments.REASONS, *fal_keys.REASONS,
    "quote_binding_invalid", "invalid_quote_id", "quote_not_current", "quote_policy_or_snapshot_changed",
    "insufficient_budget", "insufficient_paid_seconds", "reservation_contention", "concurrency_limit",
    "duration_limit", "effective_prompt_too_long", "model_unavailable", "plan_shape_invalid", "plan_text_invalid",
    "shot_duration_unsupported", "shot_limit", "shot_shape_invalid", "spend_limit", "quote_pricing_invalid",
    # R184 P11 ledger setup refusals (contract v3 §§5.3, 10, 13)
    "cutover_recorded", "cutover_missing", "legacy_exposure_unknown", "scope_exists", "scope_record_invalid",
    "scope_missing", "freeze_missing", "freeze_stale", "freeze_broken", "scope_changed", "cutover_changed",
    "work_open", "observation_incomplete", "corroboration_missing", "funding_mismatch", "baseline_already_set",
    "not_ready", "not_idle", "not_stopped", "challenge_stale", "activation_missing", "activation_exists",
    "activation_invalid", "activation_expired", "activation_mismatch", "activation_revoked", "evidence_incomplete",
    "operation_conflict", "conflict_unresolved", "bill_anomaly_unresolved", "keys_unverified", "keys_mismatch",
    "content_refused", "content_unchecked", "picture_too_large_to_check", "safety_unavailable", "safety_limit_reached",                     # 5.5 (R257)
})


def _where(rows):
    """5.5 (R257, R259): which fields the content check is about. Fixed words and small numbers; the text itself never."""
    ok = type(rows) is list and 1 <= len(rows) <= 400 and all(
        type(r) is dict and set(r) - {"item", "kind"} == {"field", "number", "language", "category", "level"} and (("item" in r) == ("kind" in r)) and ("item" not in r or (type(r["item"]) is str and re.fullmatch(r"[0-9a-f]{64}", r["item"]) and r["kind"] in ("text", "image") and r["level"] is not None)) and r["field"] in ("look", "shot", "picture", "line", "description")
        and (r["number"] is None or (type(r["number"]) is int and 1 <= r["number"] <= 999)) and (r["language"] is None or r["language"] in versions.LANGUAGES)
        and (r["category"], r["level"]) != (None, 0) and (r["category"] in ("sexual", "hate", "self_harm", "violence") and type(r["level"]) is int and r["level"] in (2, 4, 6)
                                                            or (r["category"] is None and r["level"] is None)) for r in rows)
    return {"where": rows[:60]} if ok else {}


REFUSED = "The Studio API refused this action."


def _lv_reason(response):
    """The API's fixed refusal code, or None. Any read or shape problem simply means no code."""
    try:
        detail = _response_object(response).get("detail")
    except (ValueError, OSError, http.client.HTTPException, RecursionError, KeyError, TypeError):
        return None
    code = detail.get("code") if isinstance(detail, dict) else None
    if type(code) is not str or code not in LV_REASON_CODES:
        return None
    # 5.4 part 3: which line or shot of the owner's own script it is about, as a small number only
    return {"code": code, **{k: detail[k] for k in ("line", "shot") if type(detail.get(k)) is int and 0 < detail[k] <= 999},
            **(_where(detail.get("where")) if code in ("content_refused", "content_unchecked", "picture_too_large_to_check") else {})}


def _body_limit(name):
    return BODY_LIMITS.get(name, MAX_INPUT)
CANCEL_STATES = frozenset({"cancellation_requested", "cancelled"})
STATES = frozenset({"draft", "created", "queued", "processing", "completed", "failed", "cancelled"})
SIGNED_HEADERS = frozenset({
    b"authorization", b"origin", b"content-length", b"content-type",
    b"transfer-encoding", b"content-encoding", b"sec-fetch-site", b"x-ledger-owner-token",
})
RESPONSE_HEADERS = frozenset({"content-type", "content-length", "content-encoding",
                              "transfer-encoding", "location"})
JOB_FIELDS = ("job_id", "status", "prompt", "created_at", "profile", "duration_s",
              "estimated_cents", "prompt_sha256", "draft_version")
# The private API's intake fence (backend/api_access.py, JobApiAuthMiddleware)
# answers every non-read request with exactly this before any route runs, so it
# is a definite no-write. Only this exact answer is trusted as one.
INTAKE_PAUSED = {"detail": {"code": "studio_intake_paused"}}
INTAKE_PAUSED_BODY = b'{"detail":{"code":"studio_intake_paused"}}'


@dataclass(frozen=True)
class Mutation:
    name: str
    project: str
    job: str | None
    status: int


def _mutation(method, path, *, long_video=False, ledger=False, setup=False, film=False, clips=False, keys=False):
    if method == "POST" and clips:                              # 5.5 (R220)
        for pattern, name, status in segments.MUTATIONS:
            if match := pattern.fullmatch(path):
                return Mutation(name, match["project"], match["job"], status)
    if method == "POST" and keys:
        for pattern, name, status in fal_keys.MUTATIONS:
            if match := pattern.fullmatch(path):
                return Mutation(name, match["project"], match.groupdict().get("job"), status)
    if method == "POST" and film:
        for pattern, name, status in versions.MUTATIONS:
            if match := pattern.fullmatch(path):
                return Mutation(name, match["project"], match.groupdict().get("job"), status)
    if method == "POST":                                        # 5.4.2: the two Stops depend on no switch
        for pattern, name, status in STOPS:
            if match := pattern.fullmatch(path):
                return Mutation(name, match["project"], None, status)
    for verb, pattern, name, status in MUTATIONS:
        match = pattern.fullmatch(path) if method == verb else None
        if match:
            return Mutation(name, match["project"], match.groupdict().get("job"), status)
    if method == "POST" and long_video and ledger and setup:
        for pattern, name, status in SETUP_MUTATIONS:
            if match := pattern.fullmatch(path):
                return Mutation(name, match["project"], match.groupdict().get("job"), status)
    if method == "POST" and long_video and ledger:
        for pattern, name, status in LEDGER_MUTATIONS:
            if match := pattern.fullmatch(path):
                return Mutation(name, match["project"], match.groupdict().get("job"), status)
    if method == "POST":
        for pattern, name, status in LONG_VIDEO_MUTATIONS:
            # The owner's stop stays reachable when quote flags are turned off.
            if (long_video or name == "lv-cancel") and (match := pattern.fullmatch(path)):
                return Mutation(name, match["project"], match.groupdict().get("job"), status)
    return None


def _durable_binding(environ):
    mode = environ.get(MODE_KEY)
    oid = canonical_uuid(environ.get("STUDIO_OWNER_ENTRA_OBJECT_ID"))
    pid = canonical_uuid(environ.get("STUDIO_OWNER_PROJECT_ID"))
    nil = "00000000-0000-0000-0000-000000000000"
    # A temporary launch must never silently become durable.
    app_owner = canonical_uuid(environ.get(HOSTED_OWNER_KEY))
    if (mode not in {SHUT, SYNTHETIC, HOSTED_PAID} or not oid or not pid or nil in (oid, pid)
            or (mode == HOSTED_PAID and (not app_owner or app_owner == nil))
            or "STUDIO_ENTRY_EXPIRES_UTC" in environ):
        return None, None
    # This deliberately has no window expiry. Short-lived Entra tokens,
    # the gateway mode and the API's independent intake gate still apply.
    return mode, OwnerBinding(oid, pid, float("inf"))


def _header_map(scope):
    headers = {}
    for name, value in scope.get("headers", []):
        name = name.lower()
        if name in headers and name in SIGNED_HEADERS:
            return None
        headers[name] = value
    return headers


def _unique(pairs):
    d = {}
    for key, val in pairs:
        if key in d:
            raise ValueError("duplicate key")
        d[key] = val
    return d


def _bad_constant(_value):
    raise ValueError("nonstandard JSON")


def _json_object(raw):
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_bad_constant)
    if not isinstance(obj, dict):
        raise ValueError("object required")
    return obj


def _prompt(value):
    return isinstance(value, str) and 1 <= len(value) <= 2000 and bool(value.strip())


def _natural(n):
    return type(n) is int and 1 <= n < 2**53


def _plan(d):
    return d.get("profile") == PROFILE and type(d.get("duration_s")) is int and d["duration_s"] == 300


def _paid_plan(d):
    return (d.get("profile") == PAID_PROFILE and type(d.get("duration_s")) is int
            and d["duration_s"] in PAID_CLIP_CENTS)


def _owner_token_ok(raw):
    return type(raw) is bytes and len(raw) <= OWNER_TOKEN_MAX and OWNER_TOKEN_RE.fullmatch(raw) is not None


def _model_text(model):
    return 10_000 if model == "happywan-720p" else 2000


def _images_ok(x):
    """5.4: up to four names (SHA-256) of images the owner uploaded. Never an address."""
    v = x.get("images")
    return "images" not in x or (type(v) is list and 1 <= len(v) <= MAX_SHOT_IMAGES and all(_digest_ok(i) for i in v)
                                 and len(set(v)) == len(v))


def _payload_ok(route, d, *, hosted=False, ledger=False):
    keys = set(d)
    paid = hosted and _paid_plan(d)
    if route in versions.NAMES:
        return versions.payload_ok(route, d)
    if route in segments.NAMES:
        return segments.payload_ok(route, d)
    if route in fal_keys.NAMES:
        return fal_keys.payload_ok(route, d)
    if route == "lv-setup-preview":                   # R184 P11: the step's own arguments (the API checks them)
        return keys == {"args"} and type(d["args"]) is dict
    if route == "lv-setup":                           # plus the preview's confirm hash and the attempt ID (P11 kit H2)
        return (keys == {"args", "confirm", "attempt"} and type(d["args"]) is dict and _digest_ok(d["confirm"])
                and type(d["attempt"]) is str and re.fullmatch(r"[0-9a-f]{32}", d["attempt"]) is not None)
    if route == "lv-approve" and ledger:              # R184: the preview's confirm hash and cutoff, unchanged
        return (keys == {"quote_digest", "confirm", "cutoff"} and _digest_ok(d["quote_digest"])
                and _digest_ok(d["confirm"]) and type(d["cutoff"]) is str and CUTOFF_RE.fullmatch(d["cutoff"]) is not None)
    if route == "lv-approve":
        return keys == {"quote_digest"} and _digest_ok(d["quote_digest"])
    if route == "lv-redo":                            # positions and new prompts only; the API holds the rest
        rows, brief = d.get("replacements"), d.get("shared_brief", "")
        return ({"replacements", "silent"} <= keys <= {"replacements", "silent", "shared_brief", "sound"}
                and ("sound" not in d or (d["sound"] in SOUNDS and (d["sound"] == "silent") is d["silent"]))
                and type(d["silent"]) is bool and type(brief) is str and len(brief) <= 10_000
                and type(rows) is list and 1 <= len(rows) <= 255
                and all(type(x) is dict and {"position", "prompt"} <= set(x) <= {"position", "prompt", "duration_s", "images"}
                        and _images_ok(x) and type(x.get("duration_s", 5)) is int and 2 <= x.get("duration_s", 5) <= 10
                        and type(x["position"]) is int and 1 <= x["position"] <= 256 and type(x["prompt"]) is str and 1 <= len(x["prompt"]) <= 10_000
                        for x in rows)
                and len({x["position"] for x in rows}) == len(rows))
    if route == "lv-mint":
        model = d.get("model_id")
        shots = d.get("shots")
        brief = d.get("shared_brief", "")
        happy = model == "happywan-720p"
        return (keys <= {"model_id", "shared_brief", "concurrency", "shots"} | ({"sound"} if happy else set())
                and d.get("sound", "all") in SOUNDS
                and type(model) is str and model in MODEL_QUOTES
                and (not hosted or model in ("wan26-720p", "happywan-720p"))
                and type(d.get("concurrency", 1)) is int and d.get("concurrency", 1) == 1
                and type(brief) is str and len(brief) <= _model_text(model)
                and type(shots) is list and 1 <= len(shots) <= 256
                and all(type(x) is dict and {"prompt", "duration_s"} <= set(x) <= {"prompt", "duration_s"} | ({"images"} if happy and ledger else set())
                        and _images_ok(x)
                        and type(x["prompt"]) is str and 1 <= len(x["prompt"]) <= _model_text(model)
                        and type(x["duration_s"]) is int and x["duration_s"] in SHOT_SECONDS[model]
                        for x in shots))
    if route == "create":
        required = {"prompt", "operation_id"}
        if paid:
            required |= {"profile", "duration_s"}
        return (required <= keys <= required | {"confirm_duplicate"}
                and _prompt(d.get("prompt")) and bool(canonical_uuid(d.get("operation_id")))
                and d.get("confirm_duplicate", False) is False)
    if route == "revise":
        return (keys == {"prompt", "profile", "duration_s", "expected_draft_version"}
                and _prompt(d.get("prompt")) and (_plan(d) or paid) and _natural(d.get("expected_draft_version")))
    if route == "confirm":
        return (keys == {"prompt_sha256", "profile", "duration_s", "estimated_cents", "draft_version"}
                and isinstance(d.get("prompt_sha256"), str) and bool(SHA.fullmatch(d["prompt_sha256"]))
                and (_plan(d) or paid) and type(d.get("estimated_cents")) is int
                and d["estimated_cents"] == (PAID_CLIP_CENTS[d["duration_s"]] if paid else 0)
                and _natural(d.get("draft_version")))
    return False


async def _read_body(receive, declared, limit, *, chunks=MAX_CHUNKS, timeout=None):
    data = bytearray()
    async with asyncio.timeout(BODY_TIMEOUT if timeout is None else timeout):
        for _ in range(chunks):
            event = await receive()
            chunk = event.get("body", b"")
            if event.get("type") != "http.request" or not isinstance(chunk, bytes):
                raise ValueError("unexpected request event")
            if len(data) + len(chunk) > limit or (declared is not None and len(data) + len(chunk) > declared):
                raise ValueError("body over limit")
            data.extend(chunk)
            if not event.get("more_body", False):
                if declared is not None and len(data) != declared:
                    raise ValueError("incorrect length")
                return bytes(data)
    raise ValueError("too many body events")


class DurableUpstream(FixedUpstream):
    """Only the four mutation shapes, on the same single pinned TLS target."""

    def wake(self):
        """5.4: one health read, so a sleeping API starts while the owner signs in. The answer is not used."""
        conn = self._factory()
        try:
            conn.request("GET", "/health", headers={"Host": pins.UPSTREAM_HOST, "User-Agent": "vr43-owner-gateway",
                                                    "Connection": "close"})
            conn.getresponse().read(1024)
        except (OSError, http.client.HTTPException):
            pass
        finally:
            conn.close()

    def reference(self, method, grant):
        """5.4: one image for Fal. A fixed path; the grant travels in a header. No bearer, no other caller data."""
        if method not in ("GET", "HEAD") or not _GRANT.fullmatch(FAL_REFERENCE_PREFIX + grant):
            raise UpstreamUnexpected("invalid grant")
        conn = self._factory()
        try:
            conn.request(method, "/fal-reference", headers={
                "Host": pins.UPSTREAM_HOST, "X-Reference-Grant": grant, "Accept": "image/jpeg",
                "User-Agent": "vr43-owner-gateway", "Connection": "close"})
            response = conn.getresponse()
            return UpstreamResponse(response.status, {k.lower(): v for k, v in response.getheaders()}, response.read, conn.close)
        except (OSError, http.client.HTTPException):
            conn.close()
            raise UpstreamUnavailable("reference unavailable") from None

    def mutate(self, method, path, bearer, body, owner_token=None, content_type=None):
        # ChatGPT 5.2.1 High: the adapter must accept exactly the shapes the
        # handler relays (long-video included) with the same no-body rule.
        spec = _mutation(method, path, long_video=True, ledger=True, setup=True, film=True, clips=True, keys=True)
        if (spec is None or len(body) > _body_limit(spec.name)
                or (bool(body) != (spec.name not in NO_BODY))
                or (owner_token is not None and (spec.name not in ("lv-approve", "lv-setup", *fal_keys.WITH_OWNER_TOKEN)
                                                 or not _owner_token_ok(owner_token)))
                or (content_type is not None) != (spec.name in FILE_ROUTES)
                or (content_type is not None and content_type not in IMAGE_TYPES)):
            raise UpstreamUnexpected("invalid mutation")
        headers = build_request_headers(bearer, "application/json")
        if owner_token is not None:
            headers["X-Ledger-Owner-Token"] = owner_token.decode("ascii")
        trace = timeline.TRACE.get()
        if trace is not None:
            headers["X-Video-Trace-Id"] = trace["request"]
        headers["Content-Length"] = str(len(body))
        if body:
            headers["Content-Type"] = "application/json" if content_type is None else content_type.decode("ascii")
        conn = self._factory()
        obs = R184_TRACE.get()
        started = time.monotonic()
        try:
            conn.request(method, path, body=body, headers=headers)
            if obs is not None:
                obs["request_write_ms"] = int((time.monotonic()-started)*1000)
            headers_started = time.monotonic()
            response = conn.getresponse()
            if obs is not None:
                obs.update(upstream_status=response.status, response_header_ms=int((time.monotonic()-headers_started)*1000))
            found = {}
            for key, val in response.getheaders():
                key = key.lower()
                if key in found and key in RESPONSE_HEADERS:
                    raise UpstreamUnexpected("duplicate response header")
                found[key] = val
            return UpstreamResponse(response.status, found, response.read, conn.close)
        except (OSError, http.client.HTTPException, UpstreamUnexpected) as exc:
            if obs is not None:
                obs["category"] = "timeout" if isinstance(exc, TimeoutError) else "transport_failure"
            conn.close()
            raise UpstreamUnavailable("mutation outcome unconfirmed") from None


def _response_object(response):
    if (response.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"
            or any(key in response.headers for key in ("content-encoding", "transfer-encoding", "location"))):
        raise ValueError("unexpected response headers")
    declared = response.headers.get("content-length")
    if declared is not None and (not re.fullmatch(r"[0-9]{1,7}", declared) or int(declared) > pins.MAX_JSON_BYTES):
        raise ValueError("unexpected response length")
    raw = response.read(pins.MAX_JSON_BYTES + 1)
    if len(raw) > pins.MAX_JSON_BYTES or (declared is not None and int(declared) != len(raw)):
        raise ValueError("mismatched response length")
    return _json_object(raw)


def _intake_paused(response):
    """True only for the API's exact intake-paused 503; any lookalike is uncertain."""
    h = response.headers
    if (response.status != 503 or h.get("content-type") != "application/json"
            or h.get("content-length") != str(len(INTAKE_PAUSED_BODY))
            or h.get("cache-control") != "no-store"
            or any(key in h for key in ("content-encoding", "transfer-encoding", "location"))):
        return False
    return response.read(len(INTAKE_PAUSED_BODY) + 1) == INTAKE_PAUSED_BODY


def _known_conflict(doc):
    detail = doc.get("detail")
    if not isinstance(detail, dict):
        return {"detail": "Job state changed; check the existing job."}
    code = detail.get("code")
    if code == "duplicate_check_contention":
        return {"detail": {"code": code}}
    seconds = detail.get("seconds_ago")
    if (code == "duplicate_recent_prompt" and canonical_uuid(detail.get("job_id"))
            and type(seconds) is int and 0 <= seconds < 60
            and type(detail.get("window_seconds")) is int and detail["window_seconds"] == 60):
        return {"detail": {k: detail[k] for k in ("code", "job_id", "seconds_ago", "window_seconds")}}
    return {"detail": "Job state changed; check the existing job."}


def _digest_ok(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def _whole(n):
    return type(n) is int and 0 <= n < 2**53


def _long_video_cancel_receipt(spec, doc):
    """The cancel answer carries no identity of its own; the gateway adds the
    exact project and quote it relayed, and passes only checked fields."""
    return _cancel_document(doc, spec.project, spec.job, CANCEL_STATES)


def _cancel_document(doc, project, quote, states):
    """Checked cancel answer (write receipt or status read). The API binds it
    to the actual project and quote (ChatGPT 5.2.1 Low); both must equal the
    exact pair relayed. Amounts are reported only once released; otherwise all
    three are null (long_video_cancel._status). Anything else raises ValueError."""
    if not isinstance(doc, dict):
        raise ValueError("unexpected long-video cancel answer")
    missing = object()  # a missing key is neither null nor a count
    released = [doc.get(k, missing) for k in ("released_cents", "released_seconds", "released_shots")]
    state = doc.get("state")
    if (type(state) is not str or state not in states
            or doc.get("project_id") != project or doc.get("quote_id") != quote
            or not (all(_whole(n) for n in released) if state == "cancelled"
                    else all(n is None for n in released))
            or doc.get("running_attempts_stopped") is not False
            or doc.get("submission_authorized") is not False
            or doc.get("automatic_retry_allowed") is not False):
        raise ValueError("unexpected long-video cancel answer")
    fields = ("state", "released_cents", "released_seconds", "released_shots", "running_attempts_stopped",
              "submission_authorized", "automatic_retry_allowed")
    return {"project_id": project, "quote_id": quote, **{k: doc[k] for k in fields}}


def _r184_receipt(spec, doc, sent):
    """R184 answers. The preview is summarised (no shot specs, no digests beyond the quote's); the
    approve and cancel answers are status words bound to the exact quote relayed."""
    if not isinstance(doc, dict):
        raise ValueError("unexpected ledger answer")
    if spec.name == "lv-ledger-preview":
        v, objects = doc.get("values"), doc.get("objects")
        if (set(doc) != {"objects", "values", "confirm", "cutoff"} or not _digest_ok(doc["confirm"])
                or type(doc["cutoff"]) is not str or CUTOFF_RE.fullmatch(doc["cutoff"]) is None
                or not isinstance(v, dict) or v.get("lane") != "long-video" or v.get("project") != spec.project
                or v.get("cutoff") != doc["cutoff"] or not _digest_ok(v.get("quoteDigest"))
                or type(v.get("maxChargeNano")) is not str or not re.fullmatch(r"[1-9][0-9]{0,20}", v["maxChargeNano"])
                or type(v.get("quoteExpiresAt")) is not str
                or type(v.get("shots")) is not list or not 1 <= len(v["shots"]) <= 256
                or not all(type(x) is list and len(x) in (5, 6) and type(x[2]) is str and _whole(x[3]) for x in v["shots"])
                or type(objects) is not list):
            raise ValueError("unexpected ledger preview")
        # 5.4: one endpoint for the whole plan (older quotes), or the sorted list of what its shots name
        one, per_shot = v.get("endpoint"), {x[5] for x in v["shots"] if len(x) == 6}
        if not (type(one) is str and not per_shot or
                type(one) is list and all(len(x) == 6 and type(x[5]) is str for x in v["shots"]) and one == sorted(per_shot)):
            raise ValueError("unexpected ledger preview")
        endpoints = [one] if type(one) is str else one
        if not set(endpoints) <= {*MODEL_QUOTES.values(), HAPPYWAN_REFERENCE}:
            raise ValueError("unexpected ledger preview")
        # ChatGPT 12-21: the writer sorts ``objects``, so the approval ID need not come first. Require the
        # exact set instead: this quote's approval ID plus each shot's logical ID, each once, nothing else.
        expected = ["approval:" + spec.job] + [x[0] for x in v["shots"]]
        if (not all(type(o) is str for o in expected) or len(set(expected)) != len(expected)
                or not all(type(o) is str for o in objects) or sorted(objects) != sorted(expected)):
            raise ValueError("unexpected ledger preview")
        shapes = {}
        for x in v["shots"]:
            shapes[x[2]] = shapes.get(x[2], 0) + 1
        return {"quote_id": spec.job, "project_id": spec.project, "confirm": doc["confirm"], "cutoff": doc["cutoff"],
                "quote_digest": v["quoteDigest"], "endpoints": endpoints, "quote_expires_at": v["quoteExpiresAt"],
                "max_charge_nano": v["maxChargeNano"], "shot_count": len(v["shots"]),
                "shot_seconds": sum(x[3] for x in v["shots"]), "shapes": dict(sorted(shapes.items())),
                **({"price_basis": price_basis.read(v["prices"], shapes, endpoints, v["maxChargeNano"])} if "prices" in v else {})}   # 5.5 (R248)
    states = R184_APPROVE_STATES if spec.name == "lv-approve" else R184_CANCEL_STATES
    if set(doc) != {"state", "approval_id"} or doc["state"] not in states or doc["approval_id"] != spec.job:
        raise ValueError("unexpected ledger answer")
    return {"state": doc["state"], "approval_id": spec.job, "project_id": spec.project}


def _setup_receipt(spec, doc):
    """R184 P11: the setup answers. The preview is what the owner confirms, so its objects and values
    pass whole (bounded); the command and stop answers are fixed status words plus fixed ID fields."""
    command = spec.job.replace("-", "_") if spec.job else None
    if spec.name == "lv-setup-preview":
        v, objects = doc.get("values"), doc.get("objects")
        keys = {"command", "objects", "values", "confirm"} | ({"attested"} if command == "record_activation" else set())
        a = doc.get("attested")
        if command == "record_activation" and not (
                isinstance(a, dict) and set(a) == {"teamFp", "keyIdFp"}
                and all(x is None or (type(x) is str and len(x) <= 64) for x in a.values())):
            raise ValueError("unexpected setup preview")
        if (set(doc) != keys or doc["command"] != command
                or not _digest_ok(doc["confirm"]) or type(objects) is not list or not 1 <= len(objects) <= 8
                or not all(type(o) is str and 0 < len(o) <= 128 for o in objects) or not isinstance(v, dict)
                or len(json.dumps(v)) > 8192):
            raise ValueError("unexpected setup preview")
        out = {"command": command, "objects": objects, "values": v, "confirm": doc["confirm"]}
        if command == "record_activation":
            out["attested"] = {"teamFp": a["teamFp"], "keyIdFp": a["keyIdFp"]}
        return out
    if spec.name == "lv-setup":
        r = doc.get("result")
        if (set(doc) != {"state", "command", "result"} or doc["state"] not in ("committed", "pending_confirmation")
                or doc["command"] != command
                or not (r is None or (isinstance(r, dict) and set(r) <= SETUP_RESULT_FIELDS
                                      and all(type(x) is str and 0 < len(x) <= 64 for x in r.values())))):
            raise ValueError("unexpected setup answer")
        return {"state": doc["state"], "command": command, "result": r}
    if set(doc) != {"state"} or doc["state"] not in ("stopped", "stop_pending_confirmation"):
        raise ValueError("unexpected stop answer")
    return {"state": doc["state"]}


def _long_video_receipt(spec, doc, sent, *, ledger=False):
    """Only allowlisted data leaves the owner-only boundary, never echoed prompts."""
    if spec.name in versions.NAMES:
        return versions.receipt(spec.name, doc, sent)
    if spec.name in segments.NAMES:
        return segments.receipt(spec.name, spec.job, doc)
    if spec.name in fal_keys.NAMES:
        return fal_keys.receipt(spec.name, doc, sent)
    if spec.name in SETUP_ROUTES:
        return _setup_receipt(spec, doc)
    if ledger and spec.name in ("lv-ledger-preview", "lv-approve", "lv-cancel"):
        return _r184_receipt(spec, doc, sent)
    if spec.name == "lv-cancel":
        return _long_video_cancel_receipt(spec, doc)
    if spec.name == "lv-image":
        if (set(doc) != {"image", "size_bytes", "width", "height"} or not _digest_ok(doc["image"])
                or not all(_natural(doc[k]) for k in ("size_bytes", "width", "height"))):
            raise ValueError("unexpected image receipt")
        return doc
    if (doc.get("project_id") != spec.project or not canonical_uuid(doc.get("quote_id"))
            or not _digest_ok(doc.get("quote_digest")) or doc.get("currency") != "USD"
            or doc.get("submission_authorized") is not False):
        raise ValueError("unexpected long-video quote identity")
    if spec.name in ("lv-mint", "lv-redo"):
        redo = spec.name == "lv-redo"
        model = doc.get("model_id") if redo else sent["model_id"]
        items = doc.get("shots")
        if redo:
            new = [i for i, x in enumerate(doc.get("film") or [], 1) if type(x) is dict and x.get("shot") is not None]
            if (type(model) is not str or model not in MODEL_QUOTES or doc.get("base_quote_id") != spec.job
                    or doc["quote_id"] == spec.job or doc.get("silent") is not sent["silent"]
                    or not _film_ok(doc.get("film"), len(sent["replacements"])) or len(new) == len(doc["film"])
                    or new != sorted(x["position"] for x in sent["replacements"])):
                raise ValueError("unexpected redo quote")
            asked = sorted(sent["replacements"], key=lambda x: x["position"])
            expected_shots = [{"images": x.get("images"), "duration_s": x.get("duration_s", doc["film"][i - 1]["duration_s"])}
                              for i, x in zip(new, asked)]
            if any(doc["film"][i - 1]["duration_s"] != x["duration_s"] for i, x in zip(new, expected_shots)):
                raise ValueError("unexpected redo quote")
        else:
            expected_shots = sent["shots"]
        extra = {"reference_images"} if model == "happywan-720p" else set()
        if extra and (doc.get("sound") not in SOUNDS or ("sound" in sent and doc["sound"] != sent["sound"])
                      or (redo and (doc["sound"] == "silent") is not sent["silent"])):
            raise ValueError("unexpected long-video sound")
        if (doc.get("state") != "quoted" or doc.get("profile") != model or doc.get("model_id") != model
                or doc.get("endpoint_id") != MODEL_QUOTES[model] or doc.get("resolution") != "720p"
                or type(items) is not list or len(items) != len(expected_shots)):
            raise ValueError("unexpected long-video model quote")
        for i, (actual, expected) in enumerate(zip(items, expected_shots), 1):
            if (type(actual) is not dict or set(actual) != {"position", "duration_s", "estimated_cents"} | extra
                    or (extra and (type(actual["reference_images"]) is not int
                                   or actual["reference_images"] != len(expected.get("images") or [])))
                    or type(actual["position"]) is not int or actual["position"] != i
                    or type(actual["duration_s"]) is not int or actual["duration_s"] != expected["duration_s"]
                    or not _natural(actual["estimated_cents"])):
                raise ValueError("unexpected long-video shot quote")
        fields = ("state", "submission_authorized", "project_id", "quote_id", "quote_digest", "profile",
                  "model_id", "endpoint_id", "resolution", "currency", "pricing_version", "expires_at",
                  "shot_count", "duration_s", "concurrency", "estimated_cents", "quote_ceiling_cents", "shots") + (("base_quote_id", "silent", "film") if redo else ()) + (("sound",) if extra else ())
    else:
        if (doc.get("state") != "reserved" or doc.get("quote_id") != spec.job
                or doc.get("reservation_id") != spec.job or doc["quote_digest"] != sent["quote_digest"]
                or not all(_natural(doc.get(k)) for k in ("reserved_seconds", "reserved_cents", "shot_count"))):
            raise ValueError("unexpected long-video approval receipt")
        fields = ("state", "quote_id", "reservation_id", "project_id", "approved_at", "quote_digest",
                  "shot_count", "reserved_seconds", "reserved_cents", "currency", "submission_authorized")
    if not all(k in doc for k in fields):
        raise ValueError("incomplete long-video receipt")
    return {k: doc[k] for k in fields}


def _mutation_receipt(spec, doc, *, paid_duration=None):
    jid = canonical_uuid(doc.get("job_id"))
    if not jid or (spec.job is not None and jid != spec.job):
        raise ValueError("unexpected job identity")
    if spec.name == "queue":
        if doc.get("status") != "queued" or ("dispatched" in doc and type(doc["dispatched"]) is not bool):
            raise ValueError("unexpected queue state")
        return {k: doc[k] for k in ("job_id", "status", "dispatched") if k in doc}
    permitted = {"revise": {"draft"}, "confirm": {"created"}}.get(spec.name, STATES)
    if (not isinstance(doc.get("status"), str) or doc["status"] not in permitted
            or not _prompt(doc.get("prompt")) or not isinstance(doc.get("created_at"), str)
            or not ((_paid_plan(doc) and doc["duration_s"] == paid_duration)
                    if paid_duration is not None else _plan(doc))
            or type(doc.get("estimated_cents")) is not int
            or doc["estimated_cents"] != (PAID_CLIP_CENTS[paid_duration] if paid_duration is not None else 0)
            or not _natural(doc.get("draft_version")) or not isinstance(doc.get("prompt_sha256"), str)
            or not SHA.fullmatch(doc["prompt_sha256"])):
        raise ValueError("unexpected Studio receipt")
    result = {k: doc[k] for k in JOB_FIELDS}
    if "owner_id" in doc:
        if not canonical_uuid(doc["owner_id"]):
            raise ValueError("unexpected Studio job owner")
        result["owner_id"] = doc["owner_id"]
    return result


class DurableOwnerGateway(OwnerGateway):
    def __init__(self, *, environ, static_root=None, keys=None, upstream=None, **kwargs):
        self._r184_boot = time.monotonic()
        self._wakes, self._waking = deque(), None
        self._references, self._seen = ReferenceGate(environ.get(REFERENCE_KEY)), SeenMark(environ.get(REFERENCE_KEY))
        self._r184_started_at = datetime.now(timezone.utc).isoformat()
        self._r184_platform = {k: environ.get(env) for k, env in (("revision", "CONTAINER_APP_REVISION"), ("replica", "CONTAINER_APP_REPLICA_NAME"))
                               if type(environ.get(env)) is str and re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", environ[env])}
        super().__init__(environ=environ, static_root=static_root, keys=keys,
                         upstream=upstream if upstream is not None else DurableUpstream(), **kwargs)
        self.durable_mode, self.binding = _durable_binding(environ)
        self.timeline_enabled = timeline.enabled(environ)
        self.model_quotes_enabled = environ.get("STUDIO_ENABLE_LONG_VIDEO_QUOTES") == "true"
        # R184: preview + owner-token approve + ledger cancel. Needs the quote flag too.
        self.r184_ledger = self.model_quotes_enabled and environ.get("STUDIO_ENABLE_R184_LEDGER") == "true"
        # R184 P11: the owner's ledger setup steps. Needs the ledger flag too.
        self.r184_setup = self.r184_ledger and environ.get("STUDIO_ENABLE_R184_SETUP") == "true"
        self.export_enabled = environ.get("STUDIO_ENABLE_LONG_VIDEO_EXPORT") == "true"
        self.film_versions = self.r184_ledger and environ.get("STUDIO_ENABLE_FILM_VERSIONS") == "true"      # 5.4 part 2
        self.segments = self.film_versions and environ.get("STUDIO_ENABLE_SEGMENT_LIBRARY") == "true"               # 5.5 (R220)
        self.fal_keys = self.r184_setup and environ.get("STUDIO_ENABLE_FAL_KEYS") == "true"                # 5.5 (R205)
        self.work_ids = self.r184_ledger and environ.get("STUDIO_ENABLE_WORK_IDS") == "true"                # 5.5 (R242)
        self.money_apart = self.r184_ledger and environ.get("STUDIO_ENABLE_MONEY_APART") == "true"          # 5.5 (R188)
        self.wake_at_start = environ.get("STUDIO_WAKE_API_AT_START") == "true"                                   # 5.5 (R238)
        self.hosted_owner_id = canonical_uuid(environ.get(HOSTED_OWNER_KEY))
        self.billing_config = billing.settings(environ)

    def _match_read_route(self, method, path, query):
        read_routes = (*routes.ROUTES, LIMITS_ROUTE, PAID_LIMITS_ROUTE, CANCEL_STATUS_ROUTE, versions.SERVICES)
        if self.r184_ledger:
            read_routes += (BUILDS_ROUTE, BUILD_ROUTE, PROMPTS_ROUTE)
        if self.r184_setup:
            read_routes += (SETUP_STATUS_ROUTE,)
        if self.billing_config is not None:
            read_routes += (BILLING_ROUTE,)
        if self.export_enabled:
            read_routes += (EXPORT_ROUTE,)
        if self.film_versions:
            read_routes += versions.READS
        if self.segments:
            read_routes += segments.READS
        if self.fal_keys:
            read_routes += fal_keys.READS
        if self.money_apart:
            read_routes += (money.ROUTE,)
        if self.work_ids:
            read_routes += work.READS
        route, project = routes.match(method, path, query, read_routes=read_routes)
        if route.name in (money.ROUTE.name, work.ONE.name):                 # the answer has to be about exactly this one
            found = route.pattern.match(path)
            route = _Asked(**vars(route), asked=found[found.lastindex])
        return route, project

    def _video_limit(self, route):
        return LONG_VIDEO_MAX_BYTES if route.name in (EXPORT_ROUTE.name, versions.FILE.name, versions.VIEWING.name, segments.FILE.name) else super()._video_limit(route)

    def _video_stream_policy(self, route):
        # ChatGPT ed6f317 Medium 4: the long-video export stops on disconnect and
        # within the same total time Studio allows for this read. One-clip: unchanged.
        return LONG_VIDEO_STREAM_DEADLINE_S if route.name in (EXPORT_ROUTE.name, versions.FILE.name, versions.VIEWING.name, segments.FILE.name) else super()._video_stream_policy(route)

    async def _forward_json(self, send, route, response):
        if route.name == CANCEL_STATUS_ROUTE.name:
            return await self._forward_cancel_status(send, route, response)
        if route.name in (BUILDS_ROUTE.name, BUILD_ROUTE.name, PROMPTS_ROUTE.name):
            try:
                document = await asyncio.to_thread(_response_object, response)
                answer = (_build_list(document, self.binding.project_id) if route.name == BUILDS_ROUTE.name
                          else _prompts(document, self.binding.project_id, _BUILD_QUOTE.get()) if route.name == PROMPTS_ROUTE.name
                          else _build_status(document, self.binding.project_id, _BUILD_QUOTE.get()))
            except (ValueError, OSError, http.client.HTTPException, RecursionError, KeyError, TypeError):
                await self._deny(send, 502, "Build status unavailable.")
                return route.name, 502, "upstream-unexpected"
            await self._plain(send, 200, json.dumps(answer).encode(), b"application/json", cache=b"private, no-store")
            return route.name, 200, "forwarded"
        if route.name in versions.NAMES | segments.NAMES:
            try:
                answer = (versions if route.name in versions.NAMES else segments).read(route.name, await asyncio.to_thread(_response_object, response))
                if route.name == "lv-version-list":
                    answer = versions.only_open(answer, {k for k, on in (("segments", self.segments), ("work", self.work_ids), ("amounts", self.money_apart), ("keys", self.fal_keys)) if on})
            except (ValueError, OSError, http.client.HTTPException, RecursionError, KeyError, TypeError):
                await self._deny(send, 502, "Video versions unavailable.")
                return route.name, 502, "upstream-unexpected"
            await self._plain(send, 200, json.dumps(answer).encode(), b"application/json", cache=b"private, no-store")
            return route.name, 200, "forwarded"
        if route.name == money.ROUTE.name:                                                                     # 5.5 (R188)
            try:
                answer = money.read(await asyncio.to_thread(_response_object, response), self.binding.project_id, route.asked)
            except (ValueError, OSError, http.client.HTTPException, RecursionError, KeyError, TypeError):
                await self._deny(send, 502, "Amounts unavailable.")
                return route.name, 502, "upstream-unexpected"
            await self._plain(send, 200, json.dumps(answer).encode(), b"application/json", cache=b"private, no-store")
            return route.name, 200, "forwarded"
        if route.name in work.NAMES:                                                                           # 5.5 (R242)
            try:
                answer = work.read(route.name, await asyncio.to_thread(_response_object, response), self.binding.project_id, getattr(route, "asked", None))
            except (ValueError, OSError, http.client.HTTPException, RecursionError, KeyError, TypeError):
                await self._deny(send, 502, "Work unavailable.")
                return route.name, 502, "upstream-unexpected"
            await self._plain(send, 200, json.dumps(answer).encode(), b"application/json", cache=b"private, no-store")
            return route.name, 200, "forwarded"
        if route.name in fal_keys.NAMES:
            try:
                answer = fal_keys.read(route.name, await asyncio.to_thread(_response_object, response))
            except (ValueError, OSError, http.client.HTTPException, RecursionError, KeyError, TypeError):
                await self._deny(send, 502, "Fal keys unavailable.")
                return route.name, 502, "upstream-unexpected"
            await self._plain(send, 200, json.dumps(answer).encode(), b"application/json", cache=b"private, no-store")
            return route.name, 200, "forwarded"
        if route.name == SETUP_STATUS_ROUTE.name:
            try:
                answer = _setup_status(await asyncio.to_thread(_response_object, response))
            except (ValueError, OSError, http.client.HTTPException, RecursionError, KeyError, TypeError):
                await self._deny(send, 502, "Ledger status unavailable.")
                return route.name, 502, "upstream-unexpected"
            await self._plain(send, 200, json.dumps(answer).encode(), b"application/json", cache=b"private, no-store")
            return route.name, 200, "forwarded"
        if route.name != BILLING_ROUTE.name:
            return await super()._forward_json(send, route, response)
        try:
            content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
            declared = response.headers.get("content-length")
            if content_type != "application/json" or (
                    declared is not None and (not re.fullmatch(r"[0-9]{1,4}", declared) or int(declared) > 4096)):
                raise ValueError("unexpected billing content")
            body = await asyncio.to_thread(response.read, 4097)
            if len(body) > 4096 or (declared is not None and len(body) != int(declared)):
                raise ValueError("unexpected billing content size")
            answer = billing.sanitize(_json_object(body), self.binding.project_id, self.billing_config)
        except (ValueError, OSError, http.client.HTTPException, RecursionError):
            await self._deny(send, 502, "Billing unavailable.")
            return route.name, 502, "unverified-billing"
        await self._plain(send, 200, json.dumps(answer).encode(), b"application/json", cache=b"private, no-store")
        return route.name, 200, "forwarded"

    async def _forward_cancel_status(self, send, route, response):
        quote = _STATUS_QUOTE.get()
        try:
            document = await asyncio.to_thread(_response_object, response)
            answer = _cancel_document(document, self.binding.project_id, quote, STATUS_STATES)
        except (ValueError, OSError, http.client.HTTPException, RecursionError, KeyError, TypeError):
            await self._deny(send, 502, "Stop status unavailable.")
            return route.name, 502, "upstream-unexpected"
        await self._plain(send, 200, json.dumps(answer).encode(), b"application/json", cache=b"private, no-store")
        return route.name, 200, "forwarded"

    def _limit_document(self, doc, *, include_clip_options=False):
        fields = {"project_limit_cents", "project_available_cents", "global_available_cents",
                  "available_cents", "duration_limit_s", "remaining_duration_s"}
        allowed_fields = fields | {"project_id", "paid_path_enabled"}
        if include_clip_options:
            allowed_fields.add("paid_clip_options")
        if (not isinstance(doc, dict) or set(doc) != allowed_fields
                or doc["project_id"] != self.binding.project_id
                or type(doc["paid_path_enabled"]) is not bool
                or any(type(doc[key]) is not int or not 0 <= doc[key] < 2**31 for key in fields)
                or doc["project_available_cents"] > doc["project_limit_cents"]
                or doc["available_cents"] != min(doc["project_available_cents"], doc["global_available_cents"])
                or doc["remaining_duration_s"] > doc["duration_limit_s"]):
            raise ValueError("unexpected project limits")
        options = [{"duration_s": seconds, "estimated_cents": cents}
                   for seconds, cents in PAID_CLIP_CENTS.items()
                   if doc["paid_path_enabled"] and cents <= doc["available_cents"]
                   and seconds <= doc["remaining_duration_s"]]
        if include_clip_options:
            supplied = doc["paid_clip_options"]
            if (type(supplied) is not list or supplied != options or any(
                type(option) is not dict or any(type(value) is not int for value in option.values())
                for option in supplied
            )):
                raise ValueError("unexpected hosted clip options")
        exposed = options if self.durable_mode == HOSTED_PAID else []
        result = {**doc, "paid_path_enabled": bool(exposed)}
        if include_clip_options:
            result["paid_clip_options"] = exposed
        return result

    def _started(self):
        """5.5 (R238): Studio itself only starts because somebody opens it, so the API starts at the same moment and not after
        the page's first question. One health read for each start; both go back to zero by themselves."""
        if self.wake_at_start and self.binding is not None:
            self._wake_api()

    def _wake_api(self):
        """The owner's browser opening the page starts a sleeping API, at most once in WAKE_EVERY_S and WAKES_PER_DAY
        times in any 24 hours. Anyone else's never does (``SeenMark``). Never waited for, and nothing depends on it."""
        now, wake = time.monotonic(), getattr(self.upstream, "wake", None)
        while self._wakes and self._wakes[0] <= now - 86400:
            self._wakes.popleft()
        if wake is None or len(self._wakes) >= WAKES_PER_DAY or (self._wakes and now < self._wakes[-1] + WAKE_EVERY_S):
            return
        self._wakes.append(now)
        self._waking = asyncio.get_running_loop().run_in_executor(None, wake)

    async def _reference(self, scope, send, method):
        """5.4: Fal reads one image. No sign-in: the signed ID is the credential. A made-up, expired or overused
        one ends here with no call behind it. The counts here are this process's own; the API keeps the lasting ones in
        its table, before it reads anything else for a real address. Every refusal is the same 404. The record of it names the route and the outcome only."""
        async def refuse(why):
            await self._deny(send, 404, "Not found.")
            return "fal-reference", 404, why
        path, h = scope.get("path"), _header_map(scope)
        grant = _GRANT.fullmatch(path)
        if (not self.r184_ledger or grant is None or method not in ("GET", "HEAD") or h is None
                or scope.get("raw_path", path.encode("ascii", "replace")) != path.encode("ascii", "replace")
                or scope.get("query_string", b"") != b""
                or h.get(b"content-length", b"0") != b"0" or b"transfer-encoding" in h):
            return await refuse("reference-refused")
        if (why := self._references.enter(grant[1])) is not None:
            return await refuse(why)
        try:
            return await self._forward_reference(send, method, grant[1], refuse)
        finally:
            self._references.leave()

    async def _forward_reference(self, send, method, grant, refuse):
        try:
            r = await asyncio.to_thread(self.upstream.reference, method, grant)
        except (UpstreamUnavailable, UpstreamUnexpected):
            return await refuse("upstream-unavailable")
        try:
            size = r.headers.get("content-length", "")
            if (r.status != 200 or r.headers.get("content-type") != "image/jpeg" or "location" in r.headers
                    or not re.fullmatch(r"[1-9][0-9]{0,7}", size) or int(size) > MAX_REFERENCE_BYTES):
                return await refuse("upstream-denied")
            body = b""
            if method == "GET":                                  # whole, and checked, before the first byte leaves
                body = await asyncio.to_thread(r.read, int(size) + 1)
                if len(body) != int(size):
                    return await refuse("upstream-unexpected")
        except (OSError, http.client.HTTPException):
            return await refuse("upstream-unavailable")
        finally:
            await asyncio.to_thread(r.close)
        await send({"type": "http.response.start", "status": 200, "headers": [
            (b"content-type", b"image/jpeg"), (b"content-length", size.encode()), (b"cache-control", b"private, no-store"),
            (b"accept-ranges", b"none"), (b"x-robots-tag", b"noindex"), *SECURITY_HEADERS]})
        await send({"type": "http.response.body", "body": body})
        return "fal-reference", 200, "forwarded"

    async def _handle(self, scope, receive, send, method):
        path = scope.get("path")
        if path in ("/", "/index.html") and method == "GET" and self.binding is not None and self._seen.left(scope.get("headers", [])):
            self._wake_api()
        if isinstance(path, str) and routes.is_project_path(path) and self._seen._key is not None \
                and self._seen.left(scope.get("headers", [])) < SEEN_FOR_S - SEEN_AGAIN_S:
            onward = send

            async def send(message):                              # a project path answers 200 only to the signed-in owner
                if message["type"] == "http.response.start" and message["status"] == 200:
                    message = {**message, "headers": [*message.get("headers", []), self._seen.header()]}
                await onward(message)
        if isinstance(path, str) and path.startswith(FAL_REFERENCE_PREFIX):
            return await self._reference(scope, send, method)
        if self.r184_ledger and isinstance(path, str) and re.fullmatch(
                rf"/projects/{routes.UUID_RE}/(?:ledger/setup(?:/[a-z-]{{1,40}}(?:/preview)?)?|long-video/(?:builds|images|quotes(?:/{routes.UUID_RE}(?:/[a-z-]{{1,30}})?)?))", path):
            # Do not use an inbound ID unless its shape is canonical and unambiguous.
            values = [v for k,v in scope.get("headers", []) if k.lower() == b"x-video-trace-id"]
            request = None
            if len(values) == 1:
                try:
                    request = canonical_uuid(values[0].decode("ascii"))
                except (UnicodeError, AttributeError):
                    pass
            ctx = {"request": request or str(uuid4())}
            token = R184_TRACE.set(ctx)
            started = time.monotonic()
            route, status, decision = "none", 500, "unknown"
            async def observe(message):
                if message["type"] == "http.response.start":
                    hdr = [(k,v) for k,v in message.get("headers", []) if k.lower() != b"x-video-trace-id"]
                    message = {**message, "headers": hdr + [(b"x-video-trace-id", ctx["request"].encode("ascii"))]}
                await send(message)
            try:
                route, status, decision = await self._handle_durable(scope, receive, observe, method)
                return route, status, decision
            finally:
                R184_TRACE.reset(token)
                # Nonblocking existing telemetry channel, fixed route/decision labels only.
                try:
                    event = {"event": "r184.gateway_request", "service": "gateway", "correlation_id": ctx["request"],
                             "route": route, "status": status, "decision": decision, "method": method if method in ("GET", "POST") else "other",
                             "utc": datetime.now(timezone.utc).isoformat(), "elapsed_ms": int((time.monotonic()-started)*1000)}
                    event.update({k: ctx[k] for k in ("upstream_status", "connection_ms", "request_write_ms", "response_header_ms", "category") if k in ctx})
                    timeline._write((json.dumps(event, separators=(",", ":")) + "\n").encode("ascii"))
                except Exception:
                    pass
        return await self._handle_timeline(scope, receive, send, method)

    async def _handle_timeline(self, scope, receive, send, method):
        path = scope.get("path")
        if not self.timeline_enabled or not isinstance(path, str):
            return await self._handle_durable(scope, receive, send, method)
        mutation = _mutation(method, path)
        delivery = (re.fullmatch(rf"/projects/{ID}/jobs/(?P<job>{ID})/video", path)
                    if method == "GET" else None)
        stage = ("intake" if mutation.name in {"create", "revise"} else mutation.name) if mutation else (
            "delivery" if delivery else None)
        if stage is None:
            return await self._handle_durable(scope, receive, send, method)
        context = timeline.begin()
        token = timeline.TRACE.set(context)
        timeline.emit(context, stage, "received")
        try:
            result = await self._handle_durable(scope, receive, send, method)
            _, status, decision = result
            if 200 <= status < 300:
                if delivery:
                    context["job"] = delivery["job"]
                timeline.emit(context, stage, "accepted")
            elif status < 500 or decision in {"intake-paused", "write-refused"}:
                reason = "intake_paused" if decision == "intake-paused" else (
                    "unauthorized" if status in {401, 403} else
                    "validation" if status in {400, 413, 422} else "refused")
                timeline.emit(context, stage, "rejected", reason)
            else:
                timeline.emit(context, stage, "unknown", "outcome_unconfirmed")
            return result
        except BaseException:
            timeline.emit(context, stage, "unknown", "stream_incomplete" if delivery else "outcome_unconfirmed")
            raise
        finally:
            timeline.TRACE.reset(token)

    async def _handle_durable(self, scope, receive, send, method):
        path = scope.get("path")
        if isinstance(path, str) and BILLING_ROUTE.pattern.fullmatch(path) and method == "GET":
            headers = _header_map(scope)
            if (headers is None or headers.get(b"origin", pins.STUDIO_ORIGIN.encode()) != pins.STUDIO_ORIGIN.encode()
                    or headers.get(b"sec-fetch-site", b"same-origin") != b"same-origin"):
                await self._deny(send, 403, "Request must come from this Studio.")
                return BILLING_ROUTE.name, 403, "origin-or-headers-refused"
        if method == "GET" and isinstance(path, str) and (status := CANCEL_STATUS_ROUTE.pattern.fullmatch(path)):
            token = _STATUS_QUOTE.set(status["quote"])
            try:
                return await super()._handle(scope, receive, send, method)
            finally:
                _STATUS_QUOTE.reset(token)
        if method == "GET" and isinstance(path, str) and (build := BUILD_ROUTE.pattern.fullmatch(path) or PROMPTS_ROUTE.pattern.fullmatch(path)):
            token = _BUILD_QUOTE.set(build["quote"])
            try:
                return await super()._handle(scope, receive, send, method)
            finally:
                _BUILD_QUOTE.reset(token)
        if method == "GET" or not isinstance(path, str) or not routes.is_project_path(path):
            return await super()._handle(scope, receive, send, method)
        if self.durable_mode not in {SYNTHETIC, HOSTED_PAID}:
            return await super()._handle(scope, receive, send, method)
        spec = _mutation(method, path, long_video=self.model_quotes_enabled, ledger=self.r184_ledger, film=self.film_versions, clips=self.segments,
                         setup=self.r184_setup, keys=self.fal_keys)
        if spec is None:
            await self._deny(send, 405, "This Studio action is unavailable.")
            return "projects", 405, "method-refused"
        if scope.get("raw_path") != path.encode("ascii") or scope.get("query_string", b"") != b"":
            await self._deny(send, 400, "Bad request.")
            return spec.name, 400, "path-refused"
        h = _header_map(scope)
        if h is None or (b"transfer-encoding" in h or b"content-encoding" in h
                or h.get(b"origin") != pins.STUDIO_ORIGIN.encode()
                or h.get(b"sec-fetch-site", b"same-origin") != b"same-origin"):
            await self._deny(send, 403, "Request must come from this Studio.")
            return spec.name, 403, "origin-or-headers-refused"
        try:
            raw_auth = h.get(b"authorization")
            bearer = bearer_from_header(raw_auth.decode("latin1") if raw_auth else None)
            claims = await asyncio.to_thread(verify_access_token, bearer, self.keys)
        except TokenInvalid:
            await self._deny(send, 401, "Sign in again.", authenticate=True)
            return spec.name, 401, "token-invalid"
        except TokenForbidden:
            await self._deny(send, 403, "Access denied.")
            return spec.name, 403, "token-forbidden"
        except KeysUnavailable:
            await self._deny(send, 503, "Sign-in check unavailable.")
            return spec.name, 503, "keys-unavailable"
        if claims.get("tid") != pins.TENANT_ID or claims.get("oid") != self.binding.object_id or spec.project != self.binding.project_id:
            await self._deny(send, 403, "Access denied.")
            return spec.name, 403, "scope-refused"
        owner_token = h.get(OWNER_TOKEN_HEADER)
        if (self.r184_ledger and spec.name == "lv-approve") or spec.name in ("lv-setup", *fal_keys.WITH_OWNER_TOKEN):
            if not _owner_token_ok(owner_token):
                await self._deny(send, 422, "Owner confirmation sign-in is required.")
                return spec.name, 422, "owner-token-refused"
        elif owner_token is not None:
            await self._deny(send, 400, "Bad request.")
            return spec.name, 400, "owner-token-unexpected"

        raw_length = h.get(b"content-length")
        if raw_length is not None and not re.fullmatch(rb"[0-9]{1,8}", raw_length):
            await self._deny(send, 400, "Invalid request length.")
            return spec.name, 400, "body-refused"
        length = None if raw_length is None else int(raw_length)
        limit = _body_limit(spec.name)
        if length is not None and length > limit:
            await self._deny(send, 413, "Request too large.")
            return spec.name, 413, "body-refused"
        ctype = h.get(b"content-type", b"").lower()
        if spec.name in FILE_ROUTES:
            if ctype not in IMAGE_TYPES or length is None or length == 0:
                await self._deny(send, 422, "Choose a PNG, JPEG or WebP image.")
                return spec.name, 422, "body-refused"
            try:
                body = await _read_body(receive, length, limit, chunks=IMAGE_CHUNKS, timeout=IMAGE_TIMEOUT)
            except (ValueError, TimeoutError):
                await self._deny(send, 422, "The image did not arrive whole. Try again.")
                return spec.name, 422, "body-refused"
            return await self._forward_mutation(send, spec, method, path, bearer, body, long_video_document={}, content_type=ctype)
        if (spec.name in NO_BODY and ctype) or (spec.name not in NO_BODY and
                ctype not in {b"application/json", b"application/json; charset=utf-8"}):
            await self._deny(send, 422, "This Studio action has an invalid body type.")
            return spec.name, 422, "body-refused"
        try:
            body = await _read_body(receive, length, limit)
            document = _json_object(body) if spec.name not in NO_BODY else {}
            hosted = self.durable_mode == HOSTED_PAID
            if spec.name not in NO_BODY and not _payload_ok(spec.name, document, hosted=hosted, ledger=self.r184_ledger):
                raise ValueError("invalid Studio payload")
            paid_duration = document["duration_s"] if hosted and _paid_plan(document) else None
        except (ValueError, TimeoutError, RecursionError):
            detail = ("This action requires a valid synthetic request." if self.durable_mode == SYNTHETIC
                      else "This action requires a valid Studio request.")
            await self._deny(send, 422, detail)
            return spec.name, 422, "body-refused"
        if spec.name.startswith("lv-"):
            return await self._forward_mutation(send, spec, method, path, bearer, body, long_video_document=document,
                                                owner_token=owner_token if (spec.name == "lv-approve" and self.r184_ledger)
                                                or spec.name in ("lv-setup", *fal_keys.WITH_OWNER_TOKEN) else None)
        return await self._forward_mutation(send, spec, method, path, bearer, body, paid_duration=paid_duration)

    async def _forward_mutation(self, send, spec, method, path, bearer, body, *, paid_duration=None, long_video_document=None,
                                owner_token=None, content_type=None):
        r = None
        try:
            if content_type is not None:
                r = await asyncio.to_thread(self.upstream.mutate, method, path, bearer, body, None, content_type)
            elif owner_token is not None:
                r = await asyncio.to_thread(self.upstream.mutate, method, path, bearer, body, owner_token)
            else:
                r = await asyncio.to_thread(self.upstream.mutate, method, path, bearer, body)
            if r.status == 503 and await asyncio.to_thread(_intake_paused, r):
                result, code = INTAKE_PAUSED, 503
            elif r.status == 409 and spec.name == "create":
                result = _known_conflict(await asyncio.to_thread(_response_object, r))
                code = 409
            elif r.status in {409, 422} and spec.name in LV_REASON_ROUTES:
                reason = await asyncio.to_thread(_lv_reason, r)
                result = {"detail": REFUSED, **reason} if reason else {"detail": REFUSED}
                code = r.status
            elif r.status in {400, 401, 403, 404, 405, 409, 413, 422}:
                result, code = {"detail": REFUSED}, r.status
            elif r.status == spec.status:
                answer = await asyncio.to_thread(_response_object, r)
                result = (_long_video_receipt(spec, answer, long_video_document, ledger=self.r184_ledger)
                          if long_video_document is not None
                          else _mutation_receipt(spec, answer, paid_duration=paid_duration))
                if paid_duration is not None and result.get("owner_id") != self.hosted_owner_id:
                    raise ValueError("unexpected hosted job owner")
                code = r.status
                trace = timeline.TRACE.get()
                if trace is not None and long_video_document is None:
                    trace["job"] = result["job_id"]
            else:
                raise ValueError("unknown upstream outcome")
        except (UpstreamUnavailable, UpstreamUnexpected, OSError, http.client.HTTPException, ValueError, RecursionError,
                KeyError, TypeError):
            await self._deny(send, 502, "Action outcome unconfirmed. Check the existing job before doing anything else.")
            return spec.name, 502, "mutation-outcome-unconfirmed"
        finally:
            if r is not None:
                await asyncio.to_thread(r.close)
        await self._plain(send, code, json.dumps(result).encode(), b"application/json", cache=b"private, no-store")
        decision = ("mutation-confirmed" if code < 300 else
                    "intake-paused" if result is INTAKE_PAUSED else "upstream-denied")
        return spec.name, code, decision


def create_app():
    import os
    return DurableOwnerGateway(environ=os.environ)
