"""ASGI application for the 4.3 owner-only Studio entry (read-only).

Request handling, in order:

1. Path hygiene (no encoded, dotted or doubled segments).
2. ``/healthz`` and static Studio shell files: served without a session.
3. ``/projects/...``:
   a. any method other than GET is refused (405) before anything else;
   b. no owner binding configured, or the window end has passed -> 503;
   c. bearer token verified (tenant, issuer, audience, time, scope, Studio
      client) -> 401/403/503;
   d. token ``oid`` must equal the bound owner -> 403;
   e. path must be one of the allowlisted read routes -> 404/400;
   f. a project ID in the path must be the bound project -> 403;
   g. forwarded to the one fixed upstream, which re-checks the app-user
      mapping and project membership; its answer is held unless it is a
      well-formed success or a known denial.

Logs carry method, route name, status and a decision code only. Never a
token, cookie, query, prompt or response body.
"""

import asyncio
import http.client
import json
import os
import re
import sys
import threading
import time

from . import pins, routes
from .config import canonical_uuid, load_owner_binding
from .tokens import (KeysUnavailable, SigningKeys, TokenForbidden, TokenInvalid,
                     bearer_from_header, verify_access_token)
from .upstream import FixedUpstream, OpenHandle, UpstreamUnavailable, UpstreamUnexpected

CHUNK = 64 * 1024
DENIAL_STATUSES = {401: "Sign in again.", 403: "Access denied.", 404: "Not found.",
                   409: "Not available in this state.", 413: "Too large.",
                   503: "Service unavailable."}
SECURITY_HEADERS = (
    (b"strict-transport-security", b"max-age=86400"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"x-frame-options", b"DENY"),
)
HTML_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "font-src 'self'; media-src 'self' blob:; "
            "connect-src 'self' https://login.microsoftonline.com; "
            "frame-src https://login.microsoftonline.com; base-uri 'none'; "
            "form-action 'none'; frame-ancestors 'none'").encode()
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml",
                 ".txt": "text/plain; charset=utf-8", ".json": "application/json",
                 ".png": "image/png", ".ico": "image/x-icon", ".woff2": "font/woff2"}
_SAFE_SEGMENT = re.compile(r"[A-Za-z0-9._-]+\Z")
_DIGITS = re.compile(r"[0-9]{1,10}\Z")
_DISPOSITION = re.compile(r'inline; filename="[0-9a-f-]{36}\.mp4"\Z')


def stdout_logger(record):
    sys.stdout.write(json.dumps(record, sort_keys=True) + "\n")
    sys.stdout.flush()


def load_static(root):
    """Map exact URL paths to (bytes, content type, cache policy). Read once."""
    files = {}
    if not root or not os.path.isdir(root):
        return files
    for base, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if _SAFE_SEGMENT.match(d) and not d.startswith("."))
        for name in sorted(names):
            full = os.path.join(base, name)
            if not _SAFE_SEGMENT.match(name) or name.startswith(".") or os.path.islink(full):
                continue
            ext = os.path.splitext(name)[1].lower()
            if ext not in CONTENT_TYPES:
                continue
            rel = "/" + os.path.relpath(full, root).replace(os.sep, "/")
            with open(full, "rb") as handle:
                data = handle.read()
            immutable = rel.startswith("/assets/")
            files[rel] = (data, CONTENT_TYPES[ext],
                          "public, max-age=31536000, immutable" if immutable else "no-store")
    if "/index.html" in files:
        files["/"] = files["/index.html"]
    return files


class OwnerGateway:
    def __init__(self, *, environ=None, static_root=None, keys=None, upstream=None,
                 logger=stdout_logger, clock=time.time):
        environ = os.environ if environ is None else environ
        self.binding = load_owner_binding(environ)
        self.static = load_static(static_root if static_root is not None
                                  else environ.get("STUDIO_STATIC_ROOT", "/app/static"))
        self.keys = keys or SigningKeys()
        self.upstream = upstream or FixedUpstream()
        self.log = logger
        self.clock = clock

    def _started(self):
        """The program is up. Nothing waits for what happens here."""

    # ---- ASGI entry -------------------------------------------------------
    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    if getattr(self, "r184_ledger", False):
                        try:
                            from datetime import datetime, timezone
                            from studio_durable_gateway import timeline
                            event = {"event": "r184.startup", "service": "gateway", "stage": "ready",
                                     "started_at": self._r184_started_at, "ready_at": datetime.now(timezone.utc).isoformat(),
                                     "elapsed_ms": int((time.monotonic()-self._r184_boot)*1000), **self._r184_platform}
                            timeline._write((json.dumps(event, separators=(",", ":")) + "\n").encode("ascii"))
                        except Exception:
                            pass
                    await send({"type": "lifespan.startup.complete"})
                    self._started()
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        if scope["type"] != "http":
            return
        started = time.monotonic()
        method = scope.get("method", "")
        route_name, status, decision = "none", 500, "error"
        try:
            route_name, status, decision = await self._handle(scope, receive, send, method)
        except StreamInterrupted as stopped:
            # Headers were sent; the connection is aborted, and the log says why.
            route_name, status, decision = stopped.route, 200, stopped.decision
            raise
        finally:
            self.log({"method": method[:10], "route": route_name, "status": status,
                      "decision": decision, "ms": int((time.monotonic() - started) * 1000)})

    async def _handle(self, scope, receive, send, method):
        path = scope.get("path", "")
        raw = scope.get("raw_path")
        query = scope.get("query_string", b"")
        if (not isinstance(path, str) or not path.startswith("/") or "//" in path
                or "/./" in path or "/../" in path or path.endswith("/..") or path.endswith("/.")
                or (raw is not None and raw != path.encode("ascii", "replace"))
                or not path.isascii() or len(path) > 512
                or len(query) > (routes.RECENT_QUERY_BYTES if query.startswith(b"history=recent") else 128)):
            await self._deny(send, 400, "Bad request.")
            return "invalid", 400, "path-refused"

        if path == "/healthz":
            if method != "GET":
                await self._deny(send, 405, "Method not allowed.", allow=b"GET")
                return "health", 405, "method-refused"
            await self._plain(send, 200, b"ok", b"text/plain; charset=utf-8")
            return "health", 200, "health"

        if not routes.is_project_path(path):
            return await self._static(send, method, path, query)

        # 3a. Writes are closed regardless of identity.
        if method not in routes.READ_METHODS:
            await self._deny(send, 405, "Writes are closed in this build.", allow=b"GET")
            return "projects", 405, "write-refused"
        # 3b. Fail closed without an owner binding.
        if self.binding is None:
            await self._deny(send, 503, "Owner binding is not configured.")
            return "projects", 503, "binding-missing"
        if self.clock() >= self.binding.expires_at:
            await self._deny(send, 503, "This temporary Studio entry has closed.")
            return "projects", 503, "entry-expired"
        headers = _headers(scope)
        if headers is None:
            await self._deny(send, 400, "Bad request.")
            return "projects", 400, "header-refused"
        if headers.get(b"content-length", b"0") != b"0" or b"transfer-encoding" in headers:
            await self._deny(send, 400, "Request body not allowed.")
            return "projects", 400, "body-refused"
        # 3c. Token.
        try:
            raw_auth = headers.get(b"authorization")
            bearer = bearer_from_header(raw_auth.decode("latin-1") if raw_auth is not None else None)
            claims = await asyncio.to_thread(verify_access_token, bearer, self.keys)
        except TokenInvalid:
            await self._deny(send, 401, "Sign in again.", authenticate=True)
            return "projects", 401, "token-invalid"
        except TokenForbidden:
            await self._deny(send, 403, "Access denied.")
            return "projects", 403, "token-forbidden"
        except KeysUnavailable:
            await self._deny(send, 503, "Sign-in check unavailable.")
            return "projects", 503, "keys-unavailable"
        # 3d. Owner.
        if claims.get("oid") != self.binding.object_id or claims.get("tid") != pins.TENANT_ID:
            await self._deny(send, 403, "Access denied.")
            return "projects", 403, "not-owner"
        # 3e. Route.
        query_text = query.decode("ascii", "replace")
        try:
            route, project = self._match_read_route(method, path, query_text)
        except routes.RouteRefused as refused:
            await self._deny(send, refused.status, "Not available." if refused.status == 404 else "Bad request.")
            return "projects", refused.status, "route-refused"
        # 3f. Project binding.
        if route.project_bound and project != self.binding.project_id:
            await self._deny(send, 403, "Access denied.")
            return route.name, 403, "project-not-bound"
        # 3g. Forward.
        target = path + ("?" + query_text if query_text else "")
        accept = "video/mp4" if route.kind == "video" else "application/json"
        return await self._forward(send, route, target, bearer, accept, receive=receive)

    # ---- forwarding -------------------------------------------------------
    async def _forward(self, send, route, target, bearer, accept, *, receive=None):
        policy = self._video_stream_policy(route) if route.kind == "video" else None
        if policy is not None:
            return await self._forward_watched(send, route, target, bearer, accept, receive, policy)
        try:
            response = await asyncio.to_thread(self.upstream.get, target, bearer, accept)
        except UpstreamUnavailable:
            await self._deny(send, 503, "Studio API unavailable; nothing was changed.")
            return route.name, 503, "upstream-unavailable"
        except UpstreamUnexpected:
            await self._deny(send, 502, "Unexpected Studio API response; held.")
            return route.name, 502, "upstream-unexpected"
        try:
            if response.status in DENIAL_STATUSES:
                await self._deny(send, response.status, DENIAL_STATUSES[response.status],
                                 authenticate=response.status == 401)
                return route.name, response.status, "upstream-denied"
            if response.status != 200 or response.headers.get("transfer-encoding") \
                    or response.headers.get("content-encoding") or "location" in response.headers:
                await self._deny(send, 502, "Unexpected Studio API response; held.")
                return route.name, 502, "upstream-unexpected"
            if route.kind == "json":
                return await self._forward_json(send, route, response)
            return await self._forward_video(send, route, response)
        finally:
            await asyncio.to_thread(response.close)

    def _match_read_route(self, method, path, query):
        return routes.match(method, path, query)

    def _video_limit(self, route):
        return pins.MAX_VIDEO_BYTES

    def _video_stream_policy(self, route):
        """None: the one-clip stream, unchanged. Otherwise a total deadline in seconds
        for a watched stream that stops on client disconnect (Release 5.2.2)."""
        return None

    async def _forward_json(self, send, route, response):
        ctype = response.headers.get("content-type", "")
        if ctype.split(";")[0].strip().lower() != "application/json":
            await self._deny(send, 502, "Unexpected Studio API response; held.")
            return route.name, 502, "upstream-unexpected"
        declared = response.headers.get("content-length")
        try:
            body = await asyncio.to_thread(response.read, pins.MAX_JSON_BYTES + 1)
        except (OSError, http.client.HTTPException):
            await self._deny(send, 503, "Studio API unavailable; nothing was changed.")
            return route.name, 503, "upstream-unavailable"
        if (len(body) > pins.MAX_JSON_BYTES or
                (declared is not None and (not _DIGITS.match(declared) or int(declared) != len(body)))):
            await self._deny(send, 502, "Unexpected Studio API response; held.")
            return route.name, 502, "upstream-unexpected"
        try:
            document = json.loads(body)
        except ValueError:
            await self._deny(send, 502, "Unexpected Studio API response; held.")
            return route.name, 502, "upstream-unexpected"
        if route.name == "studio-projects":
            # Show only the bound project; other owned projects stay invisible here.
            projects = document.get("projects") if isinstance(document, dict) else None
            if not isinstance(projects, list) or not all(isinstance(p, dict) for p in projects):
                await self._deny(send, 502, "Unexpected Studio API response; held.")
                return route.name, 502, "upstream-unexpected"
            visible = []
            for project in projects:
                if project.get("id") != self.binding.project_id:
                    continue
                name = project.get("name")
                description = project.get("short_description")
                if (type(name) is not str or not 1 <= len(name) <= 120
                        or ("owner_id" in project and not canonical_uuid(project["owner_id"]))
                        or (description is not None
                            and (type(description) is not str or len(description) > 240))):
                    await self._deny(send, 502, "Unexpected Studio API response; held.")
                    return route.name, 502, "upstream-unexpected"
                visible.append({k: v for k, v in project.items()
                                if k in {"id", "name", "owner_id", "short_description"}})
            if len(visible) > 1:
                await self._deny(send, 502, "Unexpected Studio API response; held.")
                return route.name, 502, "upstream-unexpected"
            body = json.dumps({"projects": visible}).encode()
        if route.name in {"project-limits", "project-paid-limits"}:
            try:
                body = json.dumps(self._limit_document(document,
                    include_clip_options=route.name == "project-paid-limits")).encode()
            except (TypeError, ValueError):
                await self._deny(send, 502, "Unexpected Studio API response; held.")
                return route.name, 502, "upstream-unexpected"
        await self._plain(send, 200, body, b"application/json", cache=b"private, no-store")
        return route.name, 200, "forwarded"

    def _video_headers(self, route, response):
        """(length, headers) for an acceptable video answer, else None."""
        declared = response.headers.get("content-length", "")
        ctype = response.headers.get("content-type", "")
        disposition = response.headers.get("content-disposition")
        if (ctype.strip().lower() != "video/mp4" or not _DIGITS.match(declared) or
                not 0 < int(declared) <= self._video_limit(route) or
                (disposition is not None and not _DISPOSITION.match(disposition))):
            return None
        headers = [(b"content-type", b"video/mp4"), (b"content-length", declared.encode()),
                   (b"cache-control", b"private, no-store"), (b"accept-ranges", b"none"),
                   *SECURITY_HEADERS]
        if disposition:
            headers.append((b"content-disposition", disposition.encode()))
        return int(declared), headers

    async def _forward_watched(self, send, route, target, bearer, accept, receive, deadline_s):
        """Release 5.2.2: the long-video export, watched from the first moment.

        ChatGPT ed6f317 M4 and ed2dfea M8. The disconnect watch and ONE absolute
        deadline start before the export is opened and bound every step: the
        open, each read and each send. An open still running when the client
        leaves, time runs out or the task is cancelled is abandoned and aborted
        where possible (a socket sending the request or awaiting the answer is
        shut down; a connect or TLS handshake runs to its own 20 s timeout); a
        late answer is closed when it arrives. The answer's socket is shut down
        from the event loop itself, never queued in the thread pool behind the
        read it has to interrupt; the rest of the close runs on its own thread.
        Interrupted exports are never logged as forwarded.
        """
        loop = asyncio.get_running_loop()
        stop_at = loop.time() + deadline_s
        gone = asyncio.Event()

        async def watch():
            if receive is None:
                return
            body_complete = False
            while True:
                try:
                    message = await receive()
                except Exception:
                    # A broken receive channel means the client is gone.
                    gone.set()
                    return
                kind = message.get("type")
                if kind == "http.disconnect":
                    gone.set()
                    return
                if kind != "http.request":
                    return
                if not message.get("more_body", False):
                    # Per ASGI, receive() now blocks until disconnect. A server that
                    # answers again instead is not watched further; the deadline still holds.
                    if body_complete:
                        return
                    body_complete = True

        watcher = asyncio.ensure_future(watch())
        gone_wait = asyncio.ensure_future(gone.wait())

        def interrupted():
            return StreamInterrupted(route.name, "client-disconnected" if gone.is_set() else "stream-deadline")

        async def bounded(awaitable, *, cancel=True):
            """Await within the deadline unless the client leaves. A thread-backed
            step (cancel=False) is abandoned, not cancelled; its owner cleans up."""
            step = asyncio.ensure_future(awaitable)
            remaining = stop_at - loop.time()
            if gone.is_set() or remaining <= 0:
                if cancel:
                    step.cancel()
                step.add_done_callback(_consume)
                raise interrupted()
            try:
                done, _ = await asyncio.wait({step, gone_wait}, timeout=remaining,
                                             return_when=asyncio.FIRST_COMPLETED)
            except asyncio.CancelledError:
                # The handler itself is being cancelled (ChatGPT 1bd1ff2 Low / L4 on
                # this path): never leave a send running; collect whatever it ends with.
                if cancel:
                    step.cancel()
                step.add_done_callback(_consume)
                raise
            if step not in done:
                if cancel:
                    step.cancel()
                step.add_done_callback(_consume)
                raise interrupted()
            return step.result()

        handle = OpenHandle()
        response = None
        started = False
        # Pre-review of 90773c4, L-e: any response start that went out (video or
        # error), so a fallback 503 is never sent after one.
        first_status = []

        async def send_tracked(event):
            if event.get("type") == "http.response.start":
                first_status.append(event.get("status"))
            await send(event)
        opener = getattr(self.upstream, "open_abortable", None)

        # Whoever finishes second closes a late answer: the opening thread when the
        # request was already abandoned, else the event loop. Neither waits on the other.
        claim = threading.Lock()
        fate = {"abandoned": False, "delivered": False}

        def open_upstream():
            if opener is not None:
                answer = opener(target, bearer, accept, handle)
            else:
                answer = self.upstream.get(target, bearer, accept)
            with claim:
                late = fate["abandoned"]
                fate["delivered"] = not late
            if late:
                _abort_and_close(answer)
                raise UpstreamUnavailable("abandoned")
            return answer

        opening = asyncio.ensure_future(asyncio.to_thread(open_upstream))
        try:
            try:
                response = await bounded(opening, cancel=False)
            except (StreamInterrupted, asyncio.CancelledError):
                # Also on cancellation (gateway shutdown; pre-review of 90773c4, L-c):
                # the open is aborted and its late answer is still closed.
                handle.abort()
                with claim:
                    fate["abandoned"] = True
                    delivered = fate["delivered"]
                # Exactly one closer for a late answer (the loop if it was already
                # delivered, else the opening thread), and the open's outcome is
                # always collected (ChatGPT 1bd1ff2 Low).
                opening.add_done_callback(_close_late if delivered else _consume)
                raise
            except UpstreamUnavailable:
                await bounded(self._deny(send_tracked, 503, "Studio API unavailable; nothing was changed."))
                return route.name, 503, "upstream-unavailable"
            except UpstreamUnexpected:
                await bounded(self._deny(send_tracked, 502, "Unexpected Studio API response; held."))
                return route.name, 502, "upstream-unexpected"
            if response.status in DENIAL_STATUSES:
                await bounded(self._deny(send_tracked, response.status, DENIAL_STATUSES[response.status],
                                         authenticate=response.status == 401))
                return route.name, response.status, "upstream-denied"
            accepted = self._video_headers(route, response)
            if (response.status != 200 or response.headers.get("transfer-encoding")
                    or response.headers.get("content-encoding") or "location" in response.headers
                    or accepted is None):
                await bounded(self._deny(send_tracked, 502, "Unexpected Studio API response; held."))
                return route.name, 502, "upstream-unexpected"
            length, headers = accepted
            await bounded(send_tracked({"type": "http.response.start", "status": 200, "headers": headers}))
            started = True
            total = 0
            while True:
                read = asyncio.to_thread(response.read, min(CHUNK, length - total + 1))
                try:
                    chunk = await bounded(read, cancel=False)
                except StreamInterrupted:
                    raise
                except (OSError, http.client.HTTPException):
                    chunk = None
                if chunk is None or (not chunk and total != length) or total + len(chunk) > length:
                    raise StreamInterrupted(route.name, "length-mismatch")
                if not chunk:
                    break
                total += len(chunk)
                await bounded(send({"type": "http.response.body", "body": chunk, "more_body": True}))
            await bounded(send({"type": "http.response.body", "body": b"", "more_body": False}))
            return route.name, 200, "forwarded"
        except StreamInterrupted as stopped:
            if started:
                raise                      # video headers went out: abort the connection
            if first_status:
                # An error answer had already started: never send a second start;
                # log what the client actually received.
                return route.name, first_status[0], stopped.decision
            # Nothing was sent yet. A client that left gets nothing; one that is
            # still there gets a short 503 when time ran out.
            if stopped.decision == "stream-deadline" and not gone.is_set():
                try:
                    await asyncio.wait_for(self._deny(send, 503, "Studio API unavailable; nothing was changed."), 1)
                except (asyncio.TimeoutError, Exception):
                    pass
                return route.name, 503, "stream-deadline"
            return route.name, 499, "client-disconnected"
        finally:
            watcher.cancel()
            gone_wait.cancel()
            for task in (watcher, gone_wait):
                task.add_done_callback(_consume)
            if response is not None:
                _abort_and_close(response)

    async def _forward_video(self, send, route, response):
        declared = response.headers.get("content-length", "")
        ctype = response.headers.get("content-type", "")
        disposition = response.headers.get("content-disposition")
        if (ctype.strip().lower() != "video/mp4" or not _DIGITS.match(declared) or
                not 0 < int(declared) <= self._video_limit(route) or
                (disposition is not None and not _DISPOSITION.match(disposition))):
            await self._deny(send, 502, "Unexpected Studio API response; held.")
            return route.name, 502, "upstream-unexpected"
        length = int(declared)
        headers = [(b"content-type", b"video/mp4"), (b"content-length", declared.encode()),
                   (b"cache-control", b"private, no-store"), (b"accept-ranges", b"none"),
                   *SECURITY_HEADERS]
        if disposition:
            headers.append((b"content-disposition", disposition.encode()))
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        total = 0
        while True:
            try:
                chunk = await asyncio.to_thread(response.read, min(CHUNK, length - total + 1))
            except (OSError, http.client.HTTPException):
                chunk = None
            if chunk is None or (not chunk and total != length) or total + len(chunk) > length:
                # Headers are gone; close without completing so the client sees a broken body.
                raise ConnectionAbortedError("video length mismatch")
            if not chunk:
                break
            total += len(chunk)
            await send({"type": "http.response.body", "body": chunk, "more_body": True})
        await send({"type": "http.response.body", "body": b"", "more_body": False})
        return route.name, 200, "forwarded"

    # ---- static and helpers ----------------------------------------------
    async def _static(self, send, method, path, query):
        if method not in ("GET", "HEAD"):
            await self._deny(send, 405, "Method not allowed.", allow=b"GET, HEAD")
            return "static", 405, "method-refused"
        entry = self.static.get(path)
        if entry is None:
            await self._deny(send, 404, "Not found.")
            return "static", 404, "static-missing"
        data, ctype, cache = entry
        extra = [(b"content-security-policy", HTML_CSP)] if ctype.startswith("text/html") else []
        await self._plain(send, 200, b"" if method == "HEAD" else data, ctype.encode(),
                          cache=cache.encode(), extra=extra, length=len(data))
        return "static", 200, "static"

    async def _plain(self, send, status, body, ctype, *, cache=b"no-store", extra=(), length=None):
        headers = [(b"content-type", ctype), (b"content-length", str(len(body) if length is None else length).encode()),
                   (b"cache-control", cache), *SECURITY_HEADERS, *extra]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body, "more_body": False})

    async def _deny(self, send, status, detail, *, allow=None, authenticate=False):
        body = json.dumps({"detail": detail}).encode()
        extra = []
        if allow:
            extra.append((b"allow", allow))
        if authenticate:
            extra.append((b"www-authenticate", b"Bearer"))
        await self._plain(send, status, body, b"application/json", extra=extra)


class StreamInterrupted(ConnectionAbortedError):
    """A watched video stream stopped before its declared length. Fixed decision only."""

    def __init__(self, route, decision):
        super().__init__(decision)
        self.route, self.decision = route, decision


def _close_late(opening):
    # An abandoned open that still produced an answer: close it on its own thread.
    if not opening.cancelled() and opening.exception() is None:
        _abort_and_close(opening.result())


def _abort_and_close(response):
    """Shut the socket down here and now (never blocks), then finish the close on
    a dedicated thread, never queued behind reads in the shared pool."""
    abort = getattr(response, "abort", None)
    if abort is not None:
        try:
            abort()
        except Exception:
            pass
    threading.Thread(target=_quiet_close, args=(response,), daemon=True).start()


def _quiet_close(response):
    try:
        response.close()
    except Exception:
        pass


def _consume(future):
    # A read abandoned after a disconnect or deadline may still fail when the
    # upstream is closed; retrieve that so it is never reported as unhandled.
    if not future.cancelled():
        future.exception()


def _headers(scope):
    """Lowercase header map; None if a security-relevant header repeats."""
    found = {}
    for name, value in scope.get("headers", []):
        key = name.lower()
        if key in found and key in (b"authorization", b"content-length", b"transfer-encoding"):
            return None
        found[key] = value
    return found


def create_app():
    """Entry point for uvicorn --factory."""
    return OwnerGateway()
