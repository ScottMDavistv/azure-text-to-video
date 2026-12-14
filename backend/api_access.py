"""
Fail-closed service-level authentication for the legacy job API.

Default: authentication enforcement enabled. Only an explicit
ALLOW_UNAUTHENTICATED_DEV=true override permits unsafe local development.

Unless this deliberate development override is enabled, every /jobs request
requires an API_ACCESS_TOKEN Bearer token.

This is a temporary service credential, not per-user
authentication or ownership authorization.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hmac
import os
import re
from uuid import UUID, uuid5

from job_timeline import intake_closed
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse


MINIMUM_TOKEN_LENGTH = 32


def api_auth_required():
    # A missing or false REQUIRE_JOB_API_AUTH is not sufficient to turn
    # off authentication. Only this explicit local-dev-only opt-out can.
    return os.getenv(
        "ALLOW_UNAUTHENTICATED_DEV", ""
    ).strip().lower() not in {"1", "true", "yes"}


def protected_job_path(path):
    return path == "/jobs" or path.startswith("/jobs/")


def api_auth_configured():
    return len(
        os.getenv("API_ACCESS_TOKEN", "").strip()
    ) >= MINIMUM_TOKEN_LENGTH


def check_api_authorization(authorization):
    expected = os.getenv(
        "API_ACCESS_TOKEN", ""
    ).strip()

    if len(expected) < MINIMUM_TOKEN_LENGTH:
        return False

    supplied = ""

    if isinstance(authorization, str):
        scheme, separator, token = (
            authorization.partition(" ")
        )

        if separator and scheme.lower() == "bearer":
            supplied = token.strip()

    return hmac.compare_digest(supplied.encode('utf-8'), expected.encode('utf-8'))


def intake_paused():
    """A deployment can keep the API readable while withholding every mutation."""
    return os.getenv("STUDIO_INTAKE_PAUSED", "false") != "false"


# Named intake scopes (Release 5.2) live in the dependency-free intake_scope
# module so the worker image can share them; re-exported here unchanged.
from intake_scope import (  # noqa: E402,F401
    DEV_QUOTE_FLAG as _DEV_QUOTE_FLAG, INTAKE_HARD_STOP, INTAKE_SCOPE_ACTIONS, INTAKE_SCOPE_ROUTES,
    INTAKE_SCOPES_ENV, INTAKE_STOP_ROUTES, intake_hard_stopped, intake_scope_allows, intake_scope_for,
    intake_scope_open, intake_scopes, intake_stop_route,
)


def _plain_path(asgi_scope):
    """The request path only when its raw bytes carry no encoding (no %XX) and
    decode to exactly what the router will route; otherwise None."""
    path, raw = asgi_scope.get("path"), asgi_scope.get("raw_path")
    if not isinstance(path, str) or not isinstance(raw, bytes):
        return None
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        return None
    return path if "%" not in text and text == path else None


# Only the isolated Dev acceptance lane may admit these three mutations while
# ordinary intake stays paused. Production never sets this test-only flag.
_DEV_QUOTE_STATE = "v501_dev_quote_permit"
_DEV_SUBSCRIPTION = "9cc39db6-29da-4971-9b3c-4e1a4feb83dc"
_DEV_TENANT = "773e9051-c546-4b75-9432-90f4f8242660"
_DEV_AUDIENCE = "a5a09b74-aead-455f-9de7-9b844c8a8465"
_DEV_ORIGIN = "http://localhost:5173"
_DEV_ENROLLMENT_NAMESPACE = UUID("8848eead-6233-41e2-af03-81b64f39b288")
_CANONICAL_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.ASCII)
_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", re.ASCII)
_DEV_OFF = (
    "ENABLE_V501_DEV_ENROLLMENT", "ENABLE_V50_LONG_VIDEO_EXPORT",
    "ENABLE_V50_LONG_VIDEO_WORKER", "ENABLE_V50_LONG_VIDEO_SETTLEMENT",
    "ENABLE_V50_LONG_VIDEO_ASSEMBLY", "ENABLE_V50_LONG_VIDEO_PAID_SUBMIT",
    "ENABLE_LOCAL_STUDIO_ONE_CLIP", "ENABLE_ONE_CLIP_INTAKE",
    "STUDIO_HOSTED_FAL_ENABLED", "STUDIO_HOSTED_FAL_WORKER",
    "STUDIO_HOSTED_FAL_SETTLEMENT", "ENABLE_FAL_ONE_CLIP", "ENABLE_PAID_FAL_WORKER",
)
_DEV_NO_CREDENTIALS = (
    "API_ACCESS_TOKEN", "FAL_KEY", "FAL_API_KEY", "FAL_BILLING_KEY", "FAL_REQUESTS_KEY",
    "STUDIO_FAL_VAULT_NAME", "STUDIO_FAL_RENDER_SECRET_VERSION",
    "STUDIO_FAL_BILLING_SECRET_VERSION", "STUDIO_FAL_REQUESTS_SECRET_VERSION",
    "V50_LONG_VIDEO_PROVIDER",
)


@dataclass(frozen=True, slots=True)
class DevQuotePermit:
    action: str
    project_id: str
    owner_id: str
    quote_id: str | None
    expires_at: datetime

    def permits(self, action, project_id, quote_id=None, *, now=None):
        now = datetime.now(timezone.utc) if now is None else now
        return (self.action, self.project_id, self.quote_id) == (action, project_id, quote_id) and (
            now < self.expires_at <= now + timedelta(minutes=20)
        )


def dev_quote_request_permit(request):
    permit = request.scope.get("state", {}).get(_DEV_QUOTE_STATE)
    return permit if isinstance(permit, DevQuotePermit) else None


def _dev_quote_mode_requested():
    return os.getenv(_DEV_QUOTE_FLAG, "false") not in {"", "false"}


def dev_quote_mode_requested():
    """Public read of the Dev quote flag for route-level gates."""
    return _dev_quote_mode_requested()


def _dev_quote_permit(request, *, env=None, now=None):
    env = os.environ if env is None else env
    now = datetime.now(timezone.utc) if now is None else now
    run = env.get("V501_DEV_QUOTE_RUN", "")
    scope = f"/subscriptions/{_DEV_SUBSCRIPTION}/resourcegroups/rg-video-render-dev-v501-{run}"
    owner = env.get("V501_DEV_QUOTE_OWNER_ID", "")
    end = env.get("V501_DEV_QUOTE_NOT_AFTER", "")
    if (env.get(_DEV_QUOTE_FLAG) != "true"
            or re.fullmatch(r"[0-9a-f]{12}", run, re.ASCII) is None
            or _CANONICAL_ID.fullmatch(owner) is None or not UUID(owner).int
            or _UTC.fullmatch(end) is None):
        return None
    expect = {
        "V501_DEV_QUOTE_SCOPE": scope,
        "CONTAINER_APP_NAME": f"ca-lv-api-{run}",
        "AZURE_STORAGE_ACCOUNT": f"stlv{run}",
        "AZURE_JOBS_TABLE": f"LvJobsS{run}",
        "STUDIO_INTAKE_PAUSED": "true",
        "REQUIRE_JOB_API_AUTH": "true",
        "ALLOW_UNAUTHENTICATED_DEV": "false",
        "ENABLE_AUTHENTICATED_VIDEO_JOBS": "true",
        "ENABLE_PROJECT_ROUTES": "true",
        "ENABLE_V50_LONG_VIDEO_QUOTES": "true",
        "ENABLE_V50_LONG_VIDEO_RESERVATIONS": "true",
        "V50_LONG_VIDEO_MAX_TOTAL_SECONDS": "60",
        "V50_LONG_VIDEO_MAX_SHOTS": "6",
        "V50_LONG_VIDEO_MAX_CONCURRENCY": "1",
        "V50_LONG_VIDEO_MAX_CENTS": "600",
        "PROJECT_OIDC_AUDIENCE": _DEV_AUDIENCE,
        "PROJECT_OIDC_ISSUER": f"https://login.microsoftonline.com/{_DEV_TENANT}/v2.0",
        "PROJECT_OIDC_JWKS_URL": f"https://login.microsoftonline.com/{_DEV_TENANT}/discovery/v2.0/keys",
    }
    if (any(env.get(k) != v for k, v in expect.items())
            or any(env.get(k, "false") != "false" for k in _DEV_OFF)
            or any(k in env for k in _DEV_NO_CREDENTIALS)):
        return None
    try:
        expiry = datetime.strptime(end, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    if not now < expiry <= now + timedelta(minutes=20):
        return None
    if (request.method != "POST" or request.headers.getlist("origin") != [_DEV_ORIGIN]
            or request.scope.get("query_string") != b"" or request.scope.get("root_path", "")):
        return None

    from first_user_onboarding import project_id_for_enrollment

    enrollment = str(uuid5(_DEV_ENROLLMENT_NAMESPACE, f"{scope}:{run}"))
    project = project_id_for_enrollment(enrollment)
    path = request.scope.get("path", "")
    raw = request.scope.get("raw_path")
    if not isinstance(raw, bytes) or not path.isascii() or raw != path.encode("ascii"):
        return None
    base = f"/projects/{project}/long-video"
    if path == f"{base}/quote":
        return DevQuotePermit("preview", project, owner, None, expiry)
    if path == f"{base}/quotes":
        return DevQuotePermit("mint", project, owner, None, expiry)
    prefix, suffix = f"{base}/quotes/", "/approve"
    if path.startswith(prefix) and path.endswith(suffix):
        quote = path[len(prefix):-len(suffix)]
        if _CANONICAL_ID.fullmatch(quote) and UUID(quote).int:
            return DevQuotePermit("approve", project, owner, quote, expiry)
    return None


class JobApiAuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        # Enforce this on the server, including legacy and administrative routes.
        # Neither a trusted address nor an already-issued token can bypass it.
        if request.method not in {"GET", "HEAD", "OPTIONS"} and (
            intake_paused() or _dev_quote_mode_requested()
        ):
            # A named scope admits only its exact routes, never in Dev quote
            # mode (which keeps its own permit) and never under the hard stop.
            path = _plain_path(request.scope)
            scope = intake_scope_for(request.method, path)
            scoped = (not _dev_quote_mode_requested() and scope is not None
                      and intake_scope_open(scope))
            # Release 5.2.1: the owner's long-video cancel (the live stop) is
            # admitted in every intake state, the hard stop included. The route
            # still requires the project owner and its feature flags.
            stop = not _dev_quote_mode_requested() and intake_stop_route(request.method, path)
            if not scoped and not stop:
                permit = _dev_quote_permit(request)
                if permit is None:
                    intake_closed()
                    return JSONResponse(
                        status_code=503,
                        content={"detail": {"code": "studio_intake_paused"}},
                        headers={"Cache-Control": "no-store"},
                    )
                request.scope.setdefault("state", {})[_DEV_QUOTE_STATE] = permit
        if not protected_job_path(request.url.path):
            return await call_next(request)

        if not api_auth_required():
            return await call_next(request)

        if not api_auth_configured():
            return JSONResponse(
                status_code=503,
                content={
                    "detail": (
                        "Job API authentication "
                        "is not configured"
                    )
                },
                headers={"Cache-Control": "no-store"},
            )

        if not check_api_authorization(
            request.headers.get("authorization")
        ):
            return JSONResponse(
                status_code=401,
                content={
                    "detail": "Unauthorized"
                },
                headers={
                    "WWW-Authenticate": "Bearer",
                    "Cache-Control": "no-store",
                },
            )

        return await call_next(request)
