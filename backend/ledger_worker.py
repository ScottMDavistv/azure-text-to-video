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
import errno
import hashlib
import http.client
import json
import re
import select
import socket
import ssl
import threading
import time
from base64 import b64encode

from ledger_client import COMMITTED, REFUSED, RETRY, UNAVAILABLE, UNKNOWN, decoded_ids

QUEUE_HOST = "queue.fal.run"
QUEUE_ORIGIN = "https://" + QUEUE_HOST + "/"
MIN_SEND_SECONDS = 2.0                 # at least this much of the TTL must remain to start the POST
RESPONSE_TOTAL_SECONDS = 15.0          # ONE total budget for the whole answer, from the last request byte
SUCCESS_STATUSES = frozenset({200, 201, 202})   # submission accepted; 204/205/others are never a receipt

MAX_FAL_RESPONSE_BYTES = 1024 * 1024
MAX_RAW_RESPONSE_BYTES = 4 * MAX_FAL_RESPONSE_BYTES + 65536    # status line, headers, chunk framing
ENDPOINT_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+$")
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
TAG_PATTERN = re.compile(r"^vr-op=[0-9a-f]{24}$")
MAX_REPORT_TRIES = 5

SENT, NOT_SENT, SEND_UNKNOWN = "sent", "not_sent", "unknown"
# 5.3: RETRY is the client's definitive "nothing was committed" (a concurrent ledger write won, or storage
# refused the write). Only that outcome is repeated, a bounded number of times.
INTENT_RETRY_SECONDS = (0.3, 0.7, 1.5, 3.0, 5.0)
MARK_RETRY_SECONDS = (0.2, 0.4, 0.8, 1.6)
LOOK_SECONDS = 8.0                       # the last look's share of the send window; the two steps after it need the rest
MARK_RETRY_BUDGET_SECONDS = 6.0          # of the send window, from its fixed start; the POST needs the rest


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
MAX_HEADER_BYTES = 65536                 # status line + header block, measured to the CRLFCRLF
MAX_DNS_LOOKUPS = 4
_DNS_SLOTS = threading.BoundedSemaphore(MAX_DNS_LOOKUPS)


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
        self.sock_ = None
        self.write_times = []                                  # test evidence: each underlying write call

    def _remaining(self):
        return self.deadline - self.clock()

    def _before_any_write(self, what):
        if self._remaining() <= 0:
            raise NotStarted("deadline " + what)

    def _wait(self, readable, what):
        """Wait for the socket, never past the absolute deadline."""
        left = self._remaining()
        if left <= 0:
            raise _Expired(what)
        r, w, _ = select.select([self.sock_] if readable else [], [] if readable else [self.sock_], [], left)
        if not r and not w:
            raise _Expired(what)

    def _resolve(self):
        """Name resolution bounded by the deadline (step-3d Low): the lookup runs on a daemon thread
        and is abandoned when the time left runs out. No HTTP byte exists yet: NotStarted.
        At most MAX_DNS_LOOKUPS lookups exist at once, abandoned ones included (step-3e Low): a slot
        is freed only when its native lookup returns; when none is free the send fails before
        connect (NotStarted, so not_sent) instead of starting another thread."""
        box, slots = {}, _DNS_SLOTS
        if not slots.acquire(blocking=False):                 # step-3e Low: no unbounded pile-up
            raise NotStarted("dns saturated")

        def lookup():
            try:
                box["infos"] = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
            except OSError as exc:
                box["error"] = exc
            finally:
                slots.release()                                 # only when the native lookup returns
        try:
            t = threading.Thread(target=lookup, daemon=True)
            t.start()
        except Exception as exc:                                # no lookup is running: free its slot
            slots.release()
            raise NotStarted("dns thread") from exc
        t.join(max(0.0, self._remaining()))
        if t.is_alive():
            raise NotStarted("dns timed out")
        if "error" in box:
            raise NotStarted("dns") from box["error"]
        return box["infos"]

    def connect(self):
        self._before_any_write("before DNS")
        infos = self._resolve()
        self._before_any_write("after DNS")
        sock = None
        for family, kind, proto, _, address in infos:
            self._before_any_write("before connect")
            candidate = socket.socket(family, kind, proto)
            candidate.setblocking(False)                       # every wait is bounded by the deadline
            self.sock_ = candidate
            try:
                err = candidate.connect_ex(address)
                if err not in (0, errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY):
                    raise OSError(err, "connect")
                if err != 0:
                    self._wait(False, "connect")
                    err = candidate.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                    if err:
                        raise OSError(err, "connect")
                sock = candidate
                break
            except (OSError, ValueError, _Expired):
                candidate.close()
        if sock is None:
            raise NotStarted("connect")
        try:
            if self.tls:
                self._before_any_write("before TLS")
                sock = self._context.wrap_socket(sock, server_hostname=QUEUE_HOST, do_handshake_on_connect=False)
                self.sock_ = sock
                while True:                                    # non-blocking handshake, deadline-bounded
                    try:
                        sock.do_handshake()
                        break
                    except ssl.SSLWantReadError:
                        self._wait(True, "tls")
                    except ssl.SSLWantWriteError:
                        self._wait(False, "tls")
            self._before_any_write("after TLS")
        except (OSError, ValueError, NotStarted, _Expired) as exc:
            sock.close()
            raise exc if isinstance(exc, NotStarted) else NotStarted("tls")
        self.sock = sock

    def send(self, data):
        """Write the request in pieces on the NON-BLOCKING socket. The deadline is checked
        immediately before each underlying write call AND immediately after it returns, including
        after the final piece: a write that may have reached the wire and ends past the deadline is
        DeadlinePassed (unknown), even when it completed the request (step-3c High). Every wait for
        writability (or TLS readability) is bounded by the time left."""
        if self.sock is None:
            self.connect()
        if hasattr(data, "read"):
            raise TypeError("streamed bodies are not used")
        view = memoryview(bytes(data))
        while len(view):
            if self._remaining() <= 0:
                if self.bytes_may_have_left:
                    raise DeadlinePassed("deadline during the request")
                raise NotStarted("deadline before the first request byte")
            self.bytes_may_have_left = True
            try:
                n = self._write(view[:WRITE_CHUNK_BYTES])
            except ssl.SSLWantWriteError:
                self._wait_or_unknown(False)
                continue
            except ssl.SSLWantReadError:
                self._wait_or_unknown(True)
                continue
            except BlockingIOError:
                self._wait_or_unknown(False)
                continue
            if self._remaining() <= 0:                          # the write ended past the deadline
                raise DeadlinePassed("a write crossed the deadline")
            view = view[n:]

    def _write(self, piece):
        """The underlying write. Tests time-stamp here (the real write boundary)."""
        self.write_times.append(self.clock())
        return self.sock.send(piece)

    def _wait_or_unknown(self, readable):
        try:
            self._wait(readable, "write")
        except _Expired as exc:
            raise DeadlinePassed("write stalled past the deadline") from exc


class _Expired(Exception):
    pass


class IncompleteResponse(Exception):
    """The answer is malformed, ambiguous, incomplete or too large: the send is unknown."""


_STATUS_LINE = re.compile(rb"HTTP/1\.[01] ([1-5][0-9]{2})(?: [\x20-\x7e\t]*)?")
_HEADER_LINE = re.compile(rb"([!#$%&'*+.^_`|~0-9A-Za-z-]+):[ \t]*([\x21-\x7e](?:[\x20-\x7e\t]*[\x21-\x7e])?)?[ \t]*")


class ResponseHead:
    __slots__ = ("status", "framing", "length", "body_start")

    def __init__(self, status, framing, length, body_start):
        self.status, self.framing, self.length, self.body_start = status, framing, length, body_start


def parse_head(raw):
    """THE one parser of the answer's status line and header block (step-3e Medium). Both the
    early-stop decision and receipt acceptance use its result; nothing else reads the headers.
    Returns None while the header block is incomplete; raises IncompleteResponse on anything
    malformed. Rules:
    - lines end in CRLF only (a bare CR or LF anywhere in the head is refused);
    - status line exactly ``HTTP/1.0|1.1 SP DDD [SP reason]``; DDD is three digits 100-599;
    - each header is ``token ":" OWS value OWS`` with visible ASCII only: no space before the colon,
      no continuation (folded) lines, no empty names, no control bytes;
    - framing: exactly one Content-Length of 1-9 digits and no Transfer-Encoding, or exactly one
      Transfer-Encoding equal to ``chunked`` (any case) and no Content-Length. Anything else -
      duplicates, both, a list, other codings, no framing - is refused."""
    end = raw.find(b"\r\n\r\n", 0, MAX_HEADER_BYTES + 4)
    if end < 0:
        if len(raw) > MAX_HEADER_BYTES:                     # no delimiter within the limit, even if one
            raise IncompleteResponse("header block too large")   # arrives later in the same read
        return None
    head = raw[:end]
    if b"\n" in head.replace(b"\r\n", b"") or b"\r" in head.replace(b"\r\n", b""):
        raise IncompleteResponse("bare CR or LF in the head")
    lines = head.split(b"\r\n")
    m = _STATUS_LINE.fullmatch(lines[0])
    if m is None:
        raise IncompleteResponse("status line")
    lengths, encodings = [], []
    for line in lines[1:]:
        h = _HEADER_LINE.fullmatch(line)
        if h is None:
            raise IncompleteResponse("header line")
        name, value = h.group(1).lower(), (h.group(2) or b"")
        if name == b"content-length":
            lengths.append(value)
        elif name == b"transfer-encoding":
            encodings.append(value)
    if lengths and encodings:
        raise IncompleteResponse("both Content-Length and Transfer-Encoding")
    if encodings:
        if len(encodings) != 1 or encodings[0].lower() != b"chunked":
            raise IncompleteResponse("transfer encoding")
        return ResponseHead(int(m.group(1)), "chunked", None, end + 4)
    if len(lengths) != 1 or not re.fullmatch(rb"[0-9]{1,9}", lengths[0]):
        raise IncompleteResponse("content length")
    return ResponseHead(int(m.group(1)), "length", int(lengths[0]), end + 4)


def _complete(raw):
    """Early stop: (head, True) once a Content-Length answer is exactly complete. Chunked answers
    are read to EOF (the request asked for Connection: close). Uses parse_head only."""
    head = parse_head(raw)
    if head is None or head.framing != "length":
        return head, False
    have = len(raw) - head.body_start
    if have > head.length:
        raise IncompleteResponse("bytes after Content-Length")
    return head, have == head.length


def _read_raw_response(sock, deadline, clock):
    """Read the whole answer - status line, headers, body and the wait for close - under ONE
    absolute response deadline and a byte cap. Each recv gets only the time left, and the deadline
    is checked again IMMEDIATELY AFTER every recv returns, data or EOF (step-3e Medium): an answer
    that completes after the deadline is unknown. Returns (head, raw)."""
    sock.setblocking(True)
    buf = bytearray()
    while True:
        left = deadline - clock()
        if left <= 0:
            raise TimeoutError("response deadline")
        sock.settimeout(left)
        chunk = sock.recv(65536)
        if clock() > deadline:
            raise TimeoutError("response completed after the deadline")
        if not chunk:
            head = parse_head(bytes(buf))
            if head is None:
                raise IncompleteResponse("closed before the header block ended")
            return head, bytes(buf)
        buf += chunk
        if len(buf) > MAX_RAW_RESPONSE_BYTES:
            raise IncompleteResponse("response too large")
        head, done = _complete(bytes(buf))
        if done:
            return head, bytes(buf)


def _strict_chunks(raw):
    """Decode a chunked body strictly: hex sizes (no extensions), CRLF after every chunk, the final
    zero-size chunk, and exactly one terminating CRLF with no trailers and nothing after it."""
    out, i = bytearray(), 0
    while True:
        j = raw.find(b"\r\n", i)
        if j < 0:
            raise IncompleteResponse("chunk size line")
        size_line = raw[i:j]
        if not size_line or not re.fullmatch(rb"[0-9A-Fa-f]{1,8}", size_line):
            raise IncompleteResponse("chunk size")
        size, i = int(size_line, 16), j + 2
        if size == 0:
            if raw[i:] != b"\r\n":
                raise IncompleteResponse("chunked terminator")
            return bytes(out)
        if len(raw) < i + size + 2 or raw[i + size:i + size + 2] != b"\r\n":
            raise IncompleteResponse("chunk data")
        out += raw[i:i + size]
        if len(out) > MAX_FAL_RESPONSE_BYTES:
            raise IncompleteResponse("too large")
        i += size + 2


def _body(head, raw):
    """The body under the head's (already validated) framing, bounded and provably complete."""
    rest = raw[head.body_start:]
    if head.framing == "chunked":
        return _strict_chunks(rest)
    if head.length > MAX_FAL_RESPONSE_BYTES:
        raise IncompleteResponse("too large")
    if len(rest) != head.length:
        raise IncompleteResponse("closed before Content-Length" if len(rest) < head.length
                                 else "bytes after Content-Length")
    return rest


def _refusal(head, raw):
    """R252: the whole, short body of a 401, 402 or 403, or nothing. An answer that names a request in its head, is cut
    off or is too long proves no refusal."""
    if _NAMES_A_REQUEST.search(raw[:head.body_start]):
        return b""
    try:
        body = _body(head, raw)
    except IncompleteResponse:
        return b""
    return body if len(body) <= MAX_REFUSAL_BYTES else b""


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
            conn.putheader("Connection", "close")
            conn.endheaders(message_body=body)                 # headers + body, deadline per piece
            # the request is fully written: ONE total budget for the whole answer (step-3d Medium)
            head, raw = _read_raw_response(conn.sock, clock() + RESPONSE_TOTAL_SECONDS, clock)
            if head.status in FAL_REFUSED:
                return head.status, _refusal(head, raw), path  # R252: only whole, short, and without a request
            if head.status not in SUCCESS_STATUSES:
                return head.status, b"", path                  # no body is decoded for any other status
            return head.status, _body(head, raw), path
        finally:
            conn.close()
    post.last_connection = None
    return post


# ----------------------------------------------------------------------------- the one POST
FAL_KEY_PATTERN = re.compile(r"^[\x21-\x7e]{8,512}$")      # printable, no whitespace, no CR/LF


def valid_fal_key(key):
    """The one key rule. The runner checks it before create_intent (step 3h2); send_once keeps it
    as the backstop before any connection."""
    return type(key) is str and FAL_KEY_PATTERN.fullmatch(key) is not None


def _strict_json(raw):
    """JSON with duplicate keys refused anywhere (a duplicate request_id is ambiguous)."""
    def pairs(items):
        out = {}
        for k, v in items:
            if k in out:
                raise ValueError("duplicate key")
            out[k] = v
        return out
    def constant(name):
        raise ValueError("non-standard JSON constant " + name)   # NaN, Infinity, -Infinity
    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
    except (ValueError, TypeError, RecursionError):
        return None


FAL_REFUSED = frozenset({401, 402, 403})       # the ledger's own set (fal_capacity_ledger); a test compares them


MAX_REFUSAL_BYTES = 4096
_NAMES_A_REQUEST = re.compile(rb"\r\nx-fal-request-id:", re.IGNORECASE)
# Fal's documented error types name none for a refused account or key. These are the beginnings of Fal's own sentences as
# its users report them; any other text is not taken for a refusal.
FAL_REFUSAL_WORDS = {401: ("No user found for Key ID", "Cannot access application"), 402: ("User is locked.",),
                     403: ("User is locked.", "Cannot access application")}


def fal_said_no(status, body):
    """R252: Fal refused only when its error document says so in Fal's known words and names no request. An empty body, a
    page of something in between, or a bare ``detail`` is no proof. It only explains the stop: the hold stays and nothing
    is sent again either way, until Fal's records decide."""
    doc = _strict_json(body) if type(body) is bytes and 0 < len(body) <= MAX_REFUSAL_BYTES else None
    return type(doc) is dict and type(doc.get("detail")) is str and "request_id" not in doc \
        and doc["detail"].startswith(FAL_REFUSAL_WORDS.get(status, ()))


def _answered(value):
    """The HTTP number Fal answered with, for the log."""
    seen = re.fullmatch(r"(?:status|unproven)_([1-5][0-9]{2})", value)
    return {"status": int(seen[1])} if seen else {}


def send_once(authorization, *, fal_key, post, clock=time.monotonic, locators=None):
    """Make the single POST. Returns (SENT, request_id) | (NOT_SENT, reason) | (SEND_UNKNOWN, reason).
    v3 §8: when ``locators`` (a dict) is given, Fal's returned status_url and response_url are copied
    into it as received. The writer, not the worker, decides whether they are canonical."""
    try:
        authorization.take(clock())
        key = fal_key()
        if not valid_fal_key(key):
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
    if status in FAL_REFUSED and not fal_said_no(status, body):
        return SEND_UNKNOWN, f"unproven_{status}"               # R252: not Fal's own refusal; nothing is known
    if status not in SUCCESS_STATUSES or len(body) > MAX_FAL_RESPONSE_BYTES:
        return SEND_UNKNOWN, f"status_{status}"
    result = _strict_json(body)
    if result is None:
        return SEND_UNKNOWN, "body"
    rid = result.get("request_id") if type(result) is dict else None
    if type(rid) is not str or not REQUEST_ID_PATTERN.fullmatch(rid):
        return SEND_UNKNOWN, "request_id"
    if locators is not None:
        for field in ("status_url", "response_url"):
            value = result.get(field)
            if type(value) is str and 0 < len(value) <= 200:    # longer: omitted, so never adoptable
                locators[field] = value
    return SENT, rid


# ----------------------------------------------------------------------------- orchestration
import r184_observability as diag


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


def run_shot(client, *, item_key, execution_id, payload, fal_key, post, clock=time.monotonic, binding=None,
             sleep=time.sleep, last=lambda: None):
    """One logical shot end to end. Never sends twice; every path ends in a ledger report, an
    explicit recovery result, or a refusal that committed nothing.

    5.3: create_intent and mark_sending are repeated only on RETRY (nothing committed), with the same
    command ID and inside the send window fixed by the first mark_sending. An unknown outcome is never
    repeated: it goes to the recovery view, as before.

    5.5: ``last`` is asked between the two, when only the ledger's word to send is missing. If it names a reason, nothing is sent; the
    attempt stays unsent and the next run takes it back, as after any run that ended here. The send window
    of 20 seconds begins before this look, so an older one sends nothing."""
    intent = client.command("create_intent", {"item_key": item_key}, execution_id=execution_id)
    for wait in INTENT_RETRY_SECONDS:
        if intent.kind != RETRY:
            break
        sleep(wait)
        intent = client.command("create_intent", {"item_key": item_key}, execution_id=execution_id)
    if intent.kind in (UNKNOWN,) or (intent.kind == REFUSED and intent.code == "attempt_open"):
        return _recover(client, item_key, execution_id)
    if intent.kind != COMMITTED:
        return ShotResult("no_intent", detail=intent.code or intent.kind)
    attempt, command_id, tag = intent.result["attempt"], intent.result["sendCommandId"], intent.result["tag"]

    started_at = clock()                            # the absolute deadline is fixed from here: this last look counts too
    why = last()
    if why is None and clock() - started_at > LOOK_SECONDS:
        why = "input_check_slow"
    if why is not None:                             # no right to send was asked for, so none is used up
        return ShotResult("held", detail=why)
    mark_args = {"attempt_key": attempt, "command_id": command_id, "payload_b64": b64encode(payload).decode()}
    if binding is not None:                         # v3 §10.3: the credential this send will use
        mark_args.update(binding)
    mark = client.command("mark_sending", mark_args, execution_id=execution_id)
    for wait in MARK_RETRY_SECONDS:
        if mark.kind != RETRY or clock() + wait - started_at > MARK_RETRY_BUDGET_SECONDS:
            break
        sleep(wait)
        mark = client.command("mark_sending", mark_args, execution_id=execution_id)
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

    locators = {}
    outcome, value = send_once(authorization, fal_key=fal_key, post=post, clock=clock, locators=locators)
    if outcome == SENT:
        rec = _report(client, "record_send_result", {"attempt_key": attempt, "request_id": value, **locators},
                      execution_id, attempt,
                      lambda a: a.get("state") == "submitted" and a.get("requestId") == value)
        binding_result = _binding(client, item_key, value)
        diag.emit("worker_shot", attempt_id=attempt, item_id=item_key, outcome=SENT, record_status=rec, binding=binding_result)
        return ShotResult(SENT, request_id=value, recorded=rec, bound=binding_result)
    if outcome == NOT_SENT:
        rec = _report(client, "burn_authorization", {"attempt_key": attempt}, execution_id, attempt,
                      lambda a: a.get("state") == "burned")
        diag.emit("worker_shot", attempt_id=attempt, item_id=item_key, outcome=NOT_SENT, record_status=rec)
        return ShotResult(NOT_SENT, recorded=rec, detail=value)
    # 5.3.1: if Fal answered with a refusal, its status goes on record so the owner is told why. It proves nothing.
    refused = {"fal_status": int(value[len("status_"):])} if value.startswith("status_") else {}
    rec = _report(client, "record_unknown", {"attempt_key": attempt, **refused}, execution_id, attempt,
                  lambda a: a.get("state") == "unknown")
    # R252: the ledger takes a 401, 402 or 403 for Fal's refusal, so an unproven one stays out of it; the log keeps the number
    diag.emit("worker_shot", attempt_id=attempt, item_id=item_key, outcome=SEND_UNKNOWN, record_status=rec,
              **_answered(value),
              reason="fal_refused" if refused.get("fal_status") in FAL_REFUSED else "send_unconfirmed")
    return ShotResult(SEND_UNKNOWN, recorded=rec, detail=value)
