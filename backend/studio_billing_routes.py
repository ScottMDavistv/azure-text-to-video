"""One authorized Studio read of already collected, redacted billing snapshots."""
import os

from azure.core.exceptions import AzureError
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from project_access import AccessDenied, Action
from project_security import require_project_role
from project_video_routes import verified_actor
from storage import get_jobs_table_client
from studio_billing_snapshot import (
    ENVIRONMENTS, KINDS, checked_account, checked_environment, checked_identity, checked_scope,
    decode, open_billing_container, read_snapshot, utc_now,
)

router = APIRouter(tags=["studio-billing"])
_NO_STORE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


def _config(project_id):
    env = os.environ
    if env.get("ENABLE_STUDIO_BILLING_READS") != "true":
        raise HTTPException(404, "Billing unavailable", headers=_NO_STORE)
    try:
        project = checked_identity(env.get("STUDIO_BILLING_PROJECT_ID"))
        if project_id != project:
            raise HTTPException(403, "Billing access denied", headers=_NO_STORE)
        return (
            checked_environment(env.get("STUDIO_BILLING_ENV")),
            checked_account(env.get("STUDIO_BILLING_STORAGE_ACCOUNT")),
            checked_identity(env.get("STUDIO_BILLING_READER_CLIENT_ID")),
            checked_identity(env.get("STUDIO_BILLING_READER_TENANT_ID")),
            checked_identity(env.get("STUDIO_BILLING_READER_OBJECT_ID")),
            {"fal": checked_scope("fal", env.get("STUDIO_BILLING_FAL_ACCOUNT")),
             "azure": checked_scope("azure", env.get("STUDIO_BILLING_AZURE_SUBSCRIPTION"))},
        )
    except ValueError:
        raise HTTPException(503, "Billing unavailable", headers=_NO_STORE) from None


def _allow(request, project_id, tenant, oid):
    auth = request.headers.getlist("authorization")
    if len(auth) != 1:
        raise HTTPException(401, "Sign in required", headers=_NO_STORE)
    try:
        table = get_jobs_table_client()
        actor = verified_actor(table, auth[0])
        if not actor.authenticated or (actor.entra_tenant_id, actor.entra_object_id) != (tenant, oid):
            raise HTTPException(403, "Billing access denied")
        require_project_role(table, actor, project_id, Action.READ)
    except HTTPException as error:
        denial = 401 if error.status_code == 401 else 403 if error.status_code == 403 else 503
        raise HTTPException(denial, "Billing access unavailable", headers=_NO_STORE) from None
    except (AccessDenied, ValueError):
        raise HTTPException(403, "Billing access denied", headers=_NO_STORE) from None
    except AzureError:
        raise HTTPException(503, "Billing access unavailable", headers=_NO_STORE) from None


def _values(environment, account, reader_client, scopes):
    amounts = dict.fromkeys(KINDS)
    try:
        with open_billing_container(account, environment, reader_client) as container:
            for source, kind in KINDS.items():
                scope = scopes[source]
                try:
                    with container.get_blob_client(f"{source}.json") as client:
                        value = decode(read_snapshot(client), source, environment, scope, utc_now())
                except (AzureError, ValueError, OSError, RecursionError):
                    continue
                if value is not None:
                    amounts[source] = {"binding": {"kind": kind, "scopeId": scope, "environment": environment,
                                                   "scopeLabel": ENVIRONMENTS[environment] + (
                                                       " subscription" if source == "azure" else " Fal account")},
                                       "snapshot": value}
    except (AzureError, ValueError, OSError):
        pass
    return amounts


@router.get("/projects/{project_id}/studio-billing")
def studio_billing_read(project_id: str, request: Request):
    environment, account, reader_client, tenant, oid, scopes = _config(project_id)
    path = f"/projects/{project_id}/studio-billing"
    if (request.scope.get("raw_path") != path.encode("ascii") or request.scope.get("query_string")
            or request.scope.get("root_path") or request.headers.get("content-length", "0") != "0"
            or "transfer-encoding" in request.headers):
        raise HTTPException(400, "Invalid billing request", headers=_NO_STORE)
    _allow(request, project_id, tenant, oid)
    return JSONResponse({"project_id": project_id, "environment": environment,
                         **_values(environment, account, reader_client, scopes)}, headers=_NO_STORE)
