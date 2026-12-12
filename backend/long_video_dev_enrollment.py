"""One explicit, synthetic-only approval for one isolated 5.0.1 Dev project."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
import re
from types import SimpleNamespace
from uuid import UUID, uuid5

from azure.core.exceptions import AzureError, ResourceNotFoundError
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from finance_controls import PARTITION as FINANCE, FinanceDenied, commit, create, scope_key
from first_user_onboarding import OnboardingBlocked, onboard_first_owner, project_id_for_enrollment
from long_video_hosted import owner_active
from paid_admission import duration_key
from project_oidc import ProjectIdentityError, ProjectScopeDenied, verify_entra_access_claims, verify_project_token

# This is an isolated candidate, not a configurable production bypass. The
# object hashes are immutable identity pins, not secrets or bearer credentials.
DEV_SUBSCRIPTION = "9cc39db6-29da-4971-9b3c-4e1a4feb83dc"
DEV_TENANT = "773e9051-c546-4b75-9432-90f4f8242660"
DEV_API = "a5a09b74-aead-455f-9de7-9b844c8a8465"
DEV_BROWSER = "6d5e9e96-8be6-445c-9176-3b67d020612c"
SCOTT = "e42dfc3d5908c6c886afde08b9a0f2bfbe911173739a4941a389f5081fa3c4d6"
DEV_OWNER = "232f26bd017586a55e5aadd32914d210af544a66a9efcddee8bb47f93ac6650c"
ORIGIN = "http://localhost:5173"
FLAG = "ENABLE_V501_DEV_ENROLLMENT"
AUDIT = "v501-dev-enrollment"
NAME = "5.0.1 synthetic Dev acceptance"
NS = UUID("8848eead-6233-41e2-af03-81b64f39b288")
CENTS, SECONDS = 600, 60
router = APIRouter(prefix="/dev/v501/enrollment", include_in_schema=False)
NO_STORE = {"Cache-Control": "private, no-store"}


class Held(RuntimeError):
    """Fixed code for a write that must not be retried automatically."""


def clock():
    return datetime.now(timezone.utc)


def problem(status, code):
    return HTTPException(status, {"code": code}, headers=NO_STORE)


def check_window(expiry):
    now = clock()
    if not now < expiry <= now + timedelta(minutes=20):
        raise problem(409, "dev_enrollment_window_closed")


def configuration():
    env = os.environ
    run = env.get("V501_DEV_ENROLLMENT_RUN", "")
    group = env.get("V501_DEV_ENROLLMENT_SCOPE", "")
    if not (
        env.get(FLAG) == "true"
        and re.fullmatch(r"[0-9a-f]{12}", run)
        and re.fullmatch(rf"/subscriptions/{DEV_SUBSCRIPTION}/resourcegroups/[a-z0-9_.()-]+", group.lower())
        and env.get("V501_DEV_ENROLLMENT_PROVIDER") == "synthetic"
        and env.get("CONTAINER_APP_NAME") == f"ca-lv-api-{run}"
        and not env.get("CONTAINER_APP_JOB_NAME")
        and env.get("AZURE_STORAGE_ACCOUNT") == f"stlv{run}"
        and env.get("AZURE_JOBS_TABLE") == f"LvJobsS{run}"
        and env.get("PROJECT_OIDC_ISSUER") == f"https://login.microsoftonline.com/{DEV_TENANT}/v2.0"
        and env.get("PROJECT_OIDC_JWKS_URL") == f"https://login.microsoftonline.com/{DEV_TENANT}/discovery/v2.0/keys"
        and env.get("PROJECT_OIDC_AUDIENCE") == DEV_API
        and env.get("STUDIO_INTAKE_PAUSED") == "false"
        and env.get("ALLOW_UNAUTHENTICATED_DEV") == "false"
    ):
        raise problem(404, "dev_enrollment_not_available")
    until = env.get("V501_DEV_ENROLLMENT_NOT_AFTER", "")
    try:
        expiry = datetime.strptime(until, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if expiry.strftime("%Y-%m-%dT%H:%M:%SZ") != until:
            raise ValueError
    except ValueError:
        raise problem(404, "dev_enrollment_not_available") from None
    check_window(expiry)
    enrollment = str(uuid5(NS, group.lower() + ":" + run))
    project = project_id_for_enrollment(enrollment)
    binding = {
        "schemaVersion": 1, "kind": "synthetic_dev_first_owner",
        "scope": group.lower(), "stackRun": run, "provider": "synthetic",
        "enrollmentId": enrollment, "projectId": project, "role": "owner",
        "approverObjectDigest": SCOTT, "ownerObjectDigest": DEV_OWNER,
        "windowEnd": until, "ceilingCents": CENTS, "ceilingSeconds": SECONDS,
    }
    return SimpleNamespace(expiry=expiry, enrollment=enrollment, project=project, binding=binding)


def read(table, partition, key):
    try:
        return table.get_entity(partition_key=partition, row_key=key)
    except ResourceNotFoundError:
        return None


def matches(record, exact):
    return record is not None and all(type(record.get(k)) is type(v) and record[k] == v for k, v in exact.items())


def once(table, key, values, expiry):
    row = {"PartitionKey": AUDIT, "RowKey": key, **values}
    existing = read(table, AUDIT, key)
    if existing is None:
        check_window(expiry)
        try:
            table.create_entity(entity={**row, "createdAt": clock().isoformat()}, retry_total=0)
        except AzureError:
            if not matches(read(table, AUDIT, key), row):
                raise Held("dev_enrollment_write_unconfirmed") from None
        return
    if not matches(existing, row):
        raise Held("dev_enrollment_binding_conflict")


def limits(table, cfg):
    """One atomic, create-only synthetic ledger initialization. No existing limits are adopted."""
    marker = {"PartitionKey": FINANCE, "RowKey": "audit:dev-enrollment-" + cfg.enrollment, **cfg.binding}
    rows = [
        {"PartitionKey": FINANCE, "RowKey": k, "ceilingCents": CENTS, "reservedCents": 0,
         "spentCents": 0, "schemaVersion": 1, "currency": "USD"}
        for k in (scope_key(cfg.project), scope_key())
    ]
    rows.append({"PartitionKey": FINANCE, "RowKey": duration_key(cfg.project),
                 "ceilingSeconds": SECONDS, "reservedSeconds": 0, "usedSeconds": 0})
    if read(table, FINANCE, marker["RowKey"]) is None:
        check_window(cfg.expiry)
        try:
            commit(table, [create(item) for item in (*rows, marker)], op_id="dev-enrollment-" + cfg.enrollment)
        except FinanceDenied:
            pass  # Read back only. Never issue a second write from this request.
    if not matches(read(table, FINANCE, marker["RowKey"]), marker) or any(
        not matches(read(table, FINANCE, row["RowKey"]), row) for row in rows
    ):
        raise Held("dev_enrollment_limits_unconfirmed")


class WindowedCreates:
    """Prevent new writes after cutoff and disable SDK write retries in the reused helper."""

    def __init__(self, table, expiry):
        self.table, self.expiry = table, expiry

    def get_entity(self, **kw):
        return self.table.get_entity(**kw)

    def create_entity(self, *, entity):
        check_window(self.expiry)
        return self.table.create_entity(entity=entity, retry_total=0)


def _storage():
    # Reuse the API's exact managed-identity TableClient and its account/table
    # validation. The route never accepts a connection string or target.
    from long_video_routes import _reservation_table
    return _reservation_table()


def execute(action, token, cfg):
    if action not in {"approve", "claim"}:
        raise problem(404, "dev_enrollment_not_available")
    signed = verify_entra_access_claims(token, expected_client_id=DEV_BROWSER)
    oid = signed.get("object_id")
    oid_digest = sha256(oid.encode()).hexdigest() if oid else ""
    approved_oid = SCOTT if action == "approve" else DEV_OWNER
    if signed["tenant"] != DEV_TENANT or oid_digest != approved_oid:
        raise ProjectScopeDenied("dev_enrollment_wrong_identity")
    with _storage() as table:
        check_window(cfg.expiry)
        if action == "approve":
            once(table, "approval", cfg.binding, cfg.expiry)
            return {"state": "approved", "project_id": cfg.project}
        if not matches(read(table, AUDIT, "approval"), cfg.binding):
            raise problem(409, "dev_enrollment_approval_required")

        subject = sha256((signed["issuer"] + "|" + signed["subject"]).encode()).hexdigest()
        claim = {**cfg.binding, "subjectDigest": subject}
        prior = read(table, AUDIT, "claim")
        finished = read(table, "project-onboarding-audit", "first-owner-completed:" + cfg.enrollment)
        if finished is not None:
            if not matches(prior, claim) or not matches(finished, {
                "enrollmentId": cfg.enrollment, "projectId": cfg.project, "subjectDigest": subject,
            }):
                raise Held("dev_enrollment_binding_conflict")
            existing = verify_project_token(token, table)
            if existing.user_id != finished.get("userId") or not owner_active(table, cfg.project, existing.user_id):
                raise Held("dev_enrollment_owner_inactive")
            # Do not reinitialize, recreate, or mutate a completed enrollment.
            return {"state": "already_enrolled", "project_id": cfg.project, "owner_id": existing.user_id}
        if prior is None and (
            read(table, "projects", cfg.project) is not None or
            read(table, "project-oidc-users", subject) is not None
        ):
            raise Held("dev_enrollment_target_not_fresh")
        once(table, "claim", claim, cfg.expiry)
        limits(table, cfg)

        operator_id = str(uuid5(NS, SCOTT))
        def approved(**values):
            check_window(cfg.expiry)
            return values == {
                "operator_id": operator_id, "enrollment_id": cfg.enrollment,
                "project_id": cfg.project, "subject_digest": subject, "role": "owner",
            }
        result = onboard_first_owner(
            WindowedCreates(table, cfg.expiry), token=token, operator_id=operator_id,
            enrollment_id=cfg.enrollment, project_name=NAME, project_id=cfg.project, authorize_operator=approved,
        )
        return {"state": "enrolled", "project_id": cfg.project, "owner_id": result["user_id"]}


async def call(action, request):
    cfg = configuration()
    if request.headers.getlist("origin") != [ORIGIN]:
        raise problem(403, "dev_enrollment_origin_refused")
    auth = request.headers.getlist("authorization")
    parts = auth[0].split(" ") if len(auth) == 1 else []
    if len(parts) != 2 or parts[0].lower() != "bearer" or not 1 <= len(parts[1]) <= 8192:
        raise problem(401, "dev_enrollment_identity_required")
    if request.url.query:  # No caller-controlled target or parameters.
        raise problem(400, "dev_enrollment_parameters_refused")
    async for chunk in request.stream():
        if chunk:
            raise problem(400, "dev_enrollment_parameters_refused")
    try:
        result = await run_in_threadpool(execute, action, parts[1], cfg)
    except ProjectIdentityError:
        raise problem(401, "dev_enrollment_identity_required") from None
    except ProjectScopeDenied:
        raise problem(403, "dev_enrollment_identity_refused") from None
    except Held as err:
        raise problem(409, str(err)) from None
    except (AzureError, OnboardingBlocked, FinanceDenied):
        raise problem(409, "dev_enrollment_held_readback_required") from None
    return JSONResponse(result, headers=NO_STORE)


@router.post("/approve")
async def approve(request: Request):
    return await call("approve", request)


@router.post("/claim")
async def claim(request: Request):
    return await call("claim", request)
