"""R184 step 3: the lane worker's send path, for one logical shot.

    create_intent -> mark_sending (exact bytes) -> ONE POST to Fal -> report -> read back

Rules (LEDGER_WRITER_PROTOCOL.md §3-§4, design v6 P8):
- ONE ABSOLUTE DEADLINE. It is fixed on the monotonic clock when the FIRST mark_sending request
  starts: started_at + ttlSeconds. It is never restarted and every later check uses that same
  instant: after the authorization arrives, AFTER the Fal key lookup, immediately before the
  connection, and through the LAST request-body byte (the production transport re-arms the socket
  timeout to the remaining time before every write). No retry, no reset.
- Classification is by what may have left the machine:
    nothing written (deadline passed before the first request byte, connect/TLS failed, the
    request provably did not start)  -> NOT_SENT  -> burn_authorization
    any request byte may have left and no clean answer             -> SEND_UNKNOWN -> record_unknown
    a clean 2xx JSON object with a well-formed request_id          -> SENT -> record_send_result
- The POST carries exactly the bytes the ledger authorized (sha256 == payloadDigest), to exactly
  https://queue.fal.run/<authorized endpoint> - a CANONICAL endpoint: no empty, "." or ".."
  segment, nothing any HTTP library would rewrite - with X-Fal-No-Retry: 1 and the issued
  X-Fal-Tags. One POST per authorization, ever: no retries, no redirects, no proxy environment.
- After a SENT, three facts are reported separately: provider accepted (the request_id),
  ledger recorded (attempt submitted with that id), item bound (the id is in the item's requests
  and not rejected). A binding conflict is reported, never followed by another send.
- A create_intent or mark_sending whose outcome is unknown is never retried: the worker follows
  the recovery view, reports what it did and whether it is confirmed, and never sends from it.
- The Fal key comes from ``fal_key()`` at send time and goes only into the Authorization header
  of that one POST; it is never logged, stored or returned.
"""
import hashlib
import http.client
import json
import re
import socket
import ssl
import threading
import time
from base64 import b64encode

from ledger_client import COMMITTED, REFUSED, RETRY, UNAVAILABLE, UNKNOWN, decoded_ids

QUEUE_HOST = "queue.fal.run"
QUEUE_ORIGIN = "https://" + QUEUE_HOST + "/"
MIN_SEND_SECONDS = 2.0                 # at least this much of the TTL must remain to start the POST
RESPONSE_TIMEOUT_SECONDS = 15.0        # reading the answer, after the last request byte
MAX_FAL_RESPONSE_BYTES = 1024 * 1024
ENDPOINT_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+$")
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
TAG_PATTERN = re.compile(r"^vr-op=[0-9a-f]{24}$")
MAX_REPORT_TRIES = 5

SENT, NOT_SENT, SEND_UNKNOWN = "sent", "not_sent", "unknown"


def canonical_endpoint(endpoint):
    """True only for an endpoint path that every client sends byte-for-byte unchanged."""
    return (type(endpoint) is str and len(endpoint) <= 200 and ENDPOINT_PATTERN.fullmatch(endpoint) is not None
            and all(seg.strip(".") != "" for seg in endpoint.split("/")))


class SendRefused(RuntimeError):
    """The POST was not made (expired, wrong bytes, wrong endpoint, already used)."""


class NotStarted(Exception):
    """No request byte was written (connect/TLS failed, or the deadline passed first)."""


class DeadlinePassed(Exception):
    """The deadline passed after a request byte may have left: the outcome is unknown."""


class Authorization:
    """A single-use send authorization with ONE absolute monotonic deadline."""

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
        if not canonical_endpoint(self.endpoint):
            raise SendRefused("endpoint")
        if not TAG_PATTERN.fullmatch(self.tag):
            raise SendRefused("tag")
        self.check(now)

    def check(self, now):
        if self.deadline - now < MIN_SEND_SECONDS:
            raise SendRefused("authorization expired")


# ----------------------------------------------------------------------------- production transport
WRITE_CHUNK_BYTES = 16384


class _DeadlineConnection(http.client.HTTPSConnection):
    """HTTPS to one host under ONE absolute monotonic deadline.

    connect: the deadline is checked before DNS, after DNS, before every address attempt, before
    the TLS handshake and after it. Nothing of the HTTP request has been written yet, so any
    failure or expiry here is NotStarted.
    send: the request (headers and body) is written by this class in pieces of at most
    WRITE_CHUNK_BYTES with ``sock.send`` - never ``sendall`` - and the deadline is checked, and the
    socket timeout re-armed to the time left, before EVERY piece, including every partial-write
    continuation (step-3b High: TLS short writes). After the first HTTP byte may have left, an
    expiry is DeadlinePassed (unknown); before it, NotStarted."""

    def __init__(self, host, port, deadline, clock, context, tls=True):
        super().__init__(host, port, context=context)
        self.deadline, self.clock, self.tls = deadline, clock, tls
        self.bytes_may_have_left = False
        self.write_times = []                                  # test evidence: when each piece started

    def _remaining(self):
        return self.deadline - self.clock()

    def _before_any_write(self, what):
        if self._remaining() <= 0:
            raise NotStarted("deadline " + what)

    def connect(self):
        self._before_any_write("before DNS")
        try:
            infos = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise NotStarted("dns") from exc
        self._before_any_write("after DNS")
        sock = None
        for family, kind, proto, _, address in infos:
            self._before_any_write("before connect")
            candidate = socket.socket(family, kind, proto)
            try:
                candidate.settimeout(self._remaining())
                candidate.connect(address)
                sock = candidate
                break
            except (OSError, ValueError):
                candidate.close()
        if sock is None:
            raise NotStarted("connect")
        try:
            if self.tls:
                self._before_any_write("before TLS")
                sock.settimeout(self._remaining())
                sock = self._context.wrap_socket(sock, server_hostname=QUEUE_HOST)
            self._before_any_write("after TLS")
        except (OSError, ValueError, NotStarted) as exc:
            sock.close()
            raise exc if isinstance(exc, NotStarted) else NotStarted("tls")
        self.sock = sock

    def send(self, data):
        if self.sock is None:
            self.connect()
        if hasattr(data, "read"):
            raise TypeError("streamed bodies are not used")
        view = memoryview(bytes(data))
        while len(view):
            left = self._remaining()
            if left <= 0:
                if self.bytes_may_have_left:
                    raise DeadlinePassed("deadline during the request")
                raise NotStarted("deadline before the first request byte")
            self.sock.settimeout(left)
            self.bytes_may_have_left = True
            self.write_times.append(self.clock())
            try:
                n = self.sock.send(view[:WRITE_CHUNK_BYTES])
            except socket.timeout as exc:
                raise DeadlinePassed("write stalled past the deadline") from exc
            view = view[n:]


class IncompleteResponse(Exception):
    pass


def _read_complete(resp):
    """The whole response body, bounded, and provably complete: a Content-Length body must be read
    to its declared length; a chunked body must reach its terminator. Anything else raises."""
    if resp.getheader("Content-Length") is None and not resp.chunked:
        raise IncompleteResponse("no framing")
    if resp.length is not None and resp.length > MAX_FAL_RESPONSE_BYTES:
        raise IncompleteResponse("too large")
    data = resp.read(MAX_FAL_RESPONSE_BYTES + 1)
    if len(data) > MAX_FAL_RESPONSE_BYTES:
        raise IncompleteResponse("too large")
    if resp.length not in (None, 0):
        raise IncompleteResponse("closed before Content-Length")
    if resp.read() != b"":                                     # chunked: raises IncompleteRead if cut
        raise IncompleteResponse("trailing body")
    return data


def fal_post_transport(*, host=QUEUE_HOST, port=443, tls=True, context=None, clock=time.monotonic):
    """The production transport for the one POST, with an absolute deadline through the last body
    byte (see _DeadlineConnection). Returns (status, body_bytes, sent_path). Raises NotStarted when
    no request byte was written, anything else when one may have been (including an incomplete
    response)."""
    ctx = context or ssl.create_default_context()

    def post(url, headers, body, deadline):
        if not url.startswith(f"https://{QUEUE_HOST}/"):
            raise NotStarted("url")
        path = url[len(f"https://{QUEUE_HOST}"):]
        conn = _DeadlineConnection(host, port, deadline, clock, ctx, tls=tls)
        post.last_connection = conn
        try:
            conn.putrequest("POST", path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", QUEUE_HOST)
            for k, v in headers.items():
                conn.putheader(k, v)
            conn.putheader("Content-Length", str(len(body)))
            conn.endheaders(message_body=body)                 # headers + body, deadline per piece
            conn.sock.settimeout(RESPONSE_TIMEOUT_SECONDS)     # the request is fully written now
            resp = conn.getresponse()
            return resp.status, _read_complete(resp), path
        finally:
            conn.close()
    post.last_connection = None
    return post


# ----------------------------------------------------------------------------- the one POST
FAL_KEY_PATTERN = re.compile(r"^[\x21-\x7e]{8,512}$")      # printable, no whitespace, no CR/LF


def _strict_json(raw):
    """JSON with duplicate keys refused anywhere (a duplicate request_id is ambiguous)."""
    def pairs(items):
        out = {}
        for k, v in items:
            if k in out:
                raise ValueError("duplicate key")
            out[k] = v
        return out
    try:
        return json.loads(raw, object_pairs_hook=pairs)
    except (ValueError, TypeError, RecursionError):
        return None
def send_once(authorization, *, fal_key, post, clock=time.monotonic):
    """Make the single POST. Returns (SENT, request_id) | (NOT_SENT, reason) | (SEND_UNKNOWN, reason)."""
    try:
        authorization.take(clock())
        key = fal_key()
        if type(key) is not str or not FAL_KEY_PATTERN.fullmatch(key):
            raise SendRefused("fal_key_invalid")              # checked before any connection
        authorization.check(clock())                           # re-check AFTER the key lookup
    except SendRefused as exc:
        return NOT_SENT, str(exc)
    except Exception:
        return NOT_SENT, "fal_key_unavailable"
    url = QUEUE_ORIGIN + authorization.endpoint
    headers = {"Authorization": "Key " + key, "Content-Type": "application/json",
               "X-Fal-No-Retry": "1", "X-Fal-Tags": authorization.tag,
               "X-Fal-Store-IO": "0", "x-app-fal-disable-fallback": "true"}
    key = None
    try:
        status, body, sent_path = post(url, headers, authorization.payload, authorization.deadline)
    except NotStarted as exc:
        return NOT_SENT, "not_started:" + str(exc)
    except Exception:
        return SEND_UNKNOWN, "transport"                        # bytes may have left: never "not sent"
    finally:
        headers.clear()
    if sent_path != "/" + authorization.endpoint:
        return SEND_UNKNOWN, "path_rewritten"
    if not 200 <= status < 300 or len(body) > MAX_FAL_RESPONSE_BYTES:
        return SEND_UNKNOWN, f"status_{status}"
    result = _strict_json(body)
    if result is None:
        return SEND_UNKNOWN, "body"
    rid = result.get("request_id") if type(result) is dict else None
    if type(rid) is not str or not REQUEST_ID_PATTERN.fullmatch(rid):
        return SEND_UNKNOWN, "request_id"
    return SENT, rid


# ----------------------------------------------------------------------------- orchestration
class ShotResult:
    __slots__ = ("outcome", "request_id", "recorded", "bound", "detail")

    def __init__(self, outcome, *, request_id=None, recorded=None, bound=None, detail=None):
        self.outcome, self.request_id, self.recorded, self.bound, self.detail = \
            outcome, request_id, recorded, bound, detail

    def __repr__(self):
        return (f"ShotResult({self.outcome}, recorded={self.recorded}, bound={self.bound}, "
                f"detail={self.detail})")


def _report(client, name, args, execution_id, attempt_key, expect):
    """Send a one-shot report; confirm by read-back. A refusal is never a receipt."""
    for _ in range(MAX_REPORT_TRIES):
        o = client.command(name, args, execution_id=execution_id)
        if o.kind == COMMITTED:
            return "committed"
        if o.kind in (RETRY, UNAVAILABLE):
            continue
        r = client.read("attempt", {"key": attempt_key, "execution_id": execution_id})
        if r.kind == COMMITTED and expect(r.result):
            return "confirmed"
        if r.kind == COMMITTED and r.result.get("state") == "sending" and o.kind == UNKNOWN:
            continue
        return "unconfirmed"
    return "unconfirmed"


def _binding(client, item_key, request_id):
    """'bound' | 'rejected' (binding conflict: reported, never re-sent) | 'unconfirmed'."""
    r = client.read("item", {"key": item_key})
    if r.kind != COMMITTED:
        return "unconfirmed"
    requests_ = decoded_ids(r.result["requests"])
    rejected = decoded_ids(r.result.get("rejectedRequests", "[]"))
    if requests_ is None or rejected is None:                  # never substring-match a string
        return "unconfirmed"
    if request_id in rejected:
        return "rejected"
    return "bound" if request_id in requests_ else "unconfirmed"


def _recover(client, item_key, execution_id):
    """After an unknown or refused create_intent / mark_sending: follow the advisory recovery view.
    Returns a ShotResult whose outcome says what happened; never sends."""
    view = client.read("recovery", {"item_key": item_key, "execution_id": execution_id})
    if view.kind != COMMITTED:
        return ShotResult("recovery_unconfirmed", detail="recovery_read_" + view.kind)
    action, attempt = view.result["action"], view.result["activeAttempt"]
    if action == "abandon_attempt" and attempt:
        o = client.command("abandon_attempt", {"attempt_key": attempt}, execution_id=execution_id)
        if o.kind == COMMITTED and o.result["state"] in ("aborted_unsent", "burned"):
            return ShotResult("abandoned", detail=o.result["state"])
        return ShotResult("recovery_unconfirmed", detail="abandon_" + o.kind)
    if action == "none":
        return ShotResult("nothing_open", detail="none")
    # wait / reacquire_lane / abort_stale_unsent (needs a newer execution) / settlement
    return ShotResult("recovery_pending", detail=action)


def run_shot(client, *, item_key, execution_id, payload, fal_key, post, clock=time.monotonic):
    """One logical shot end to end. Never sends twice; every path ends in a ledger report, an
    explicit recovery result, or a refusal that committed nothing."""
    intent = client.command("create_intent", {"item_key": item_key}, execution_id=execution_id)
    if intent.kind in (UNKNOWN,) or (intent.kind == REFUSED and intent.code == "attempt_open"):
        return _recover(client, item_key, execution_id)
    if intent.kind != COMMITTED:
        return ShotResult("no_intent", detail=intent.code or intent.kind)
    attempt, command_id, tag = intent.result["attempt"], intent.result["sendCommandId"], intent.result["tag"]

    started_at = clock()                            # the absolute deadline is fixed from here
    mark = client.command("mark_sending", {"attempt_key": attempt, "command_id": command_id,
                                            "payload_b64": b64encode(payload).decode()},
                          execution_id=execution_id)
    if mark.kind != COMMITTED:
        return _recover(client, item_key, execution_id)
    if "authorization" not in mark.result:
        return ShotResult("declined", detail=mark.result.get("reason", "state_only"))
    auth = mark.result["authorization"]
    if auth["attempt"] != attempt or auth["executionId"] != execution_id:
        _report(client, "burn_authorization", {"attempt_key": attempt}, execution_id, attempt,
                lambda a: a.get("state") == "burned")
        return ShotResult("declined", detail="authorization_mismatch")
    authorization = Authorization(auth, started_at=started_at, tag=tag, payload=payload)

    outcome, value = send_once(authorization, fal_key=fal_key, post=post, clock=clock)
    if outcome == SENT:
        rec = _report(client, "record_send_result", {"attempt_key": attempt, "request_id": value},
                      execution_id, attempt,
                      lambda a: a.get("state") == "submitted" and a.get("requestId") == value)
        return ShotResult(SENT, request_id=value, recorded=rec, bound=_binding(client, item_key, value))
    if outcome == NOT_SENT:
        rec = _report(client, "burn_authorization", {"attempt_key": attempt}, execution_id, attempt,
                      lambda a: a.get("state") == "burned")
        return ShotResult(NOT_SENT, recorded=rec, detail=value)
    rec = _report(client, "record_unknown", {"attempt_key": attempt}, execution_id, attempt,
                  lambda a: a.get("state") == "unknown")
    return ShotResult(SEND_UNKNOWN, recorded=rec, detail=value)
