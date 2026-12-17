"""R184 step 3: the lane worker's send path, for one logical shot.

    create_intent -> mark_sending (exact bytes) -> ONE POST to Fal -> report

The rules (LEDGER_WRITER_PROTOCOL.md §3-§4, design v6 P8):
- The authorization deadline runs from the moment the FIRST mark_sending request is started,
  on the monotonic clock, and is never restarted. The POST is refused unless at least
  MIN_SEND_SECONDS of the ledger's ttlSeconds remain.
- The POST carries exactly the bytes the ledger authorized (sha256 must equal payloadDigest), to
  exactly https://queue.fal.run/<authorized endpoint>, with X-Fal-No-Retry: 1 and the issued
  X-Fal-Tags. One POST per authorization, ever: no retries, no redirects, no proxy environment.
- A response that is not a clean 2xx JSON object with a request_id is UNKNOWN (never "not sent"),
  except an exception raised before the request could be started, which is NOT_SENT.
- An unknown mark_sending outcome is never retried: go straight to the recovery view; an
  authorization that arrives late is discarded unsent.
- The Fal key comes from ``fal_key()`` at send time and goes only into the Authorization header
  of that one POST; it is never logged, stored or returned.
"""
import hashlib
import json
import re
import threading
import time
from base64 import b64encode

from ledger_client import COMMITTED, REFUSED, RETRY, UNAVAILABLE, UNKNOWN

QUEUE_ORIGIN = "https://queue.fal.run/"
MIN_SEND_SECONDS = 2.0                 # at least this much of the TTL must remain at the POST
FAL_TIMEOUT_CAP_SECONDS = 15.0
MAX_FAL_RESPONSE_BYTES = 1024 * 1024
ENDPOINT_PATTERN = re.compile(r"^[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_.-]+)+$")
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
MAX_REPORT_TRIES = 5

SENT, NOT_SENT, SEND_UNKNOWN = "sent", "not_sent", "unknown"


class SendRefused(RuntimeError):
    """The POST was not made (expired, wrong bytes, wrong endpoint, already used)."""


class Authorization:
    """A single-use send authorization, bound to the monotonic time its mark_sending started."""

    def __init__(self, auth, *, started_at, tag, payload):
        self.attempt, self.endpoint = auth["attempt"], auth["endpoint"]
        self.payload_digest, self.ttl = auth["payloadDigest"], auth["ttlSeconds"]
        self.deadline = started_at + self.ttl
        self.tag, self.payload = tag, bytes(payload)
        self._used = False
        self._lock = threading.Lock()

    def take(self, now):
        """Claim the one POST. Every refusal leaves the authorization unused-but-dead."""
        with self._lock:
            if self._used:
                raise SendRefused("authorization already used")
            self._used = True
        if hashlib.sha256(self.payload).hexdigest() != self.payload_digest:
            raise SendRefused("payload is not the authorized bytes")
        if not ENDPOINT_PATTERN.fullmatch(self.endpoint) or ".." in self.endpoint:
            raise SendRefused("endpoint")
        if not re.fullmatch(r"vr-op=[0-9a-f]{24}", self.tag):
            raise SendRefused("tag")
        if self.deadline - now < MIN_SEND_SECONDS:
            raise SendRefused("authorization expired")
        return self.deadline - now


def fal_post_transport(session=None):
    """Production transport for the one POST: requests, zero retries, no redirects, no proxy env,
    streamed and size-capped response. Returns (status, body_bytes)."""
    import requests
    from requests.adapters import HTTPAdapter
    s = session or requests.Session()
    s.trust_env = False
    s.mount("https://", HTTPAdapter(max_retries=0))

    def post(url, headers, body, timeout):
        r = s.post(url, headers=headers, data=body, timeout=timeout, allow_redirects=False, stream=True)
        try:
            out = bytearray()
            for chunk in r.iter_content(16384):
                out.extend(chunk)
                if len(out) > MAX_FAL_RESPONSE_BYTES:
                    break
            return r.status_code, bytes(out)
        finally:
            r.close()
    return post


class NotStarted(Exception):
    """Raised by a transport when it can prove no request byte was written (e.g. DNS failure)."""


def send_once(authorization, *, fal_key, post, clock=time.monotonic):
    """Make the single POST. Returns (SENT, request_id) | (NOT_SENT, reason) | (SEND_UNKNOWN, None)."""
    try:
        remaining = authorization.take(clock())
    except SendRefused as exc:
        return NOT_SENT, str(exc)
    headers = {"Authorization": "Key " + fal_key(), "Content-Type": "application/json",
               "X-Fal-No-Retry": "1", "X-Fal-Tags": authorization.tag,
               "X-Fal-Store-IO": "0", "x-app-fal-disable-fallback": "true"}
    timeout = min(FAL_TIMEOUT_CAP_SECONDS, max(0.5, remaining - 0.5))
    try:
        status, body = post(QUEUE_ORIGIN + authorization.endpoint, headers, authorization.payload, timeout)
    except NotStarted:
        return NOT_SENT, "not_started"
    except Exception:
        return SEND_UNKNOWN, None                 # bytes may have left: never "not sent"
    finally:
        headers.clear()                           # drop the key reference promptly
    if not 200 <= status < 300 or len(body) > MAX_FAL_RESPONSE_BYTES:
        return SEND_UNKNOWN, None
    try:
        result = json.loads(body)
    except ValueError:
        return SEND_UNKNOWN, None
    rid = result.get("request_id") if type(result) is dict else None
    if type(rid) is not str or not REQUEST_ID_PATTERN.fullmatch(rid):
        return SEND_UNKNOWN, None
    return SENT, rid


class ShotResult:
    __slots__ = ("outcome", "request_id", "report", "detail")

    def __init__(self, outcome, *, request_id=None, report=None, detail=None):
        self.outcome, self.request_id, self.report, self.detail = outcome, request_id, report, detail

    def __repr__(self):
        return f"ShotResult({self.outcome}, report={self.report}, detail={self.detail})"


def _report(client, name, args, execution_id, attempt_key, expect):
    """Send a one-shot report and confirm it by read-back; a refusal is never a receipt."""
    for _ in range(MAX_REPORT_TRIES):
        o = client.command(name, args, execution_id=execution_id)
        if o.kind == COMMITTED:
            return "committed"
        if o.kind in (RETRY, UNAVAILABLE):
            continue
        # unknown or refused: read back the attempt
        r = client.read("attempt", {"key": attempt_key, "execution_id": execution_id})
        if r.kind == COMMITTED and expect(r.result):
            return "confirmed"
        if r.kind == COMMITTED and r.result.get("state") == "sending" and o.kind == UNKNOWN:
            continue                                # not applied yet: the same report again
        return "unconfirmed"
    return "unconfirmed"


def run_shot(client, *, item_key, execution_id, payload, fal_key, post, clock=time.monotonic):
    """One logical shot end to end. Never sends twice; every path ends in a ledger report or an
    explicit recovery hand-off."""
    intent = client.command("create_intent", {"item_key": item_key}, execution_id=execution_id)
    if intent.kind != COMMITTED:
        return ShotResult("no_intent", detail=intent.kind if intent.kind != REFUSED else intent.code)
    attempt, command_id, tag = intent.result["attempt"], intent.result["sendCommandId"], intent.result["tag"]

    started_at = clock()                            # the TTL runs from here; never restarted
    mark = client.command("mark_sending", {"attempt_key": attempt, "command_id": command_id,
                                            "payload_b64": b64encode(payload).decode()},
                          execution_id=execution_id)
    if mark.kind != COMMITTED:
        # unknown: never retried; recovery decides (abandon / settlement). refused: nothing issued.
        view = client.read("recovery", {"item_key": item_key, "execution_id": execution_id})
        action = view.result["action"] if view.kind == COMMITTED else None
        if action == "abandon_attempt":
            client.command("abandon_attempt", {"attempt_key": attempt}, execution_id=execution_id)
        return ShotResult("not_authorized", detail=action or mark.kind)
    if "authorization" not in mark.result:
        return ShotResult("declined", detail=mark.result.get("reason"))
    auth = mark.result["authorization"]
    if auth["attempt"] != attempt or auth["executionId"] != execution_id:
        client.command("burn_authorization", {"attempt_key": attempt}, execution_id=execution_id)
        return ShotResult("declined", detail="authorization_mismatch")
    authorization = Authorization(auth, started_at=started_at, tag=tag, payload=payload)

    outcome, value = send_once(authorization, fal_key=fal_key, post=post, clock=clock)
    if outcome == SENT:
        rep = _report(client, "record_send_result", {"attempt_key": attempt, "request_id": value},
                      execution_id, attempt,
                      lambda a: a.get("state") == "submitted" and a.get("requestId") == value)
        return ShotResult(SENT, request_id=value, report=rep)
    if outcome == NOT_SENT:
        rep = _report(client, "burn_authorization", {"attempt_key": attempt}, execution_id, attempt,
                      lambda a: a.get("state") == "burned")
        return ShotResult(NOT_SENT, report=rep, detail=value)
    rep = _report(client, "record_unknown", {"attempt_key": attempt}, execution_id, attempt,
                  lambda a: a.get("state") == "unknown")
    return ShotResult(SEND_UNKNOWN, report=rep)
