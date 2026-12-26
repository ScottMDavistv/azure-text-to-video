"""Unmounted, additive 5.0 delivery route factory. No implicit storage clients.

The production composition root must supply a private scoped storage client and
server-side candidate reader. This module does not contact Azure or enable itself.
"""

from contextlib import ExitStack
import os
from uuid import UUID

from anyio import CancelScope
from azure.core.exceptions import AzureError
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from long_video_delivery import deliver
from long_video_publication_proof import PublicationCandidate
from long_video_publisher import PublicationHeld, read_verified
from long_video_routes import _authorization, _owner, _problem, _r184_mode, _storage_binding


class _ManagedStream(StreamingResponse):
    """Close the exact private client on success, disconnect and body errors."""

    def __init__(self, response, resources):
        super().__init__(response.body_iterator, status_code=response.status_code)
        self.raw_headers = response.raw_headers
        self.resources = resources

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            with CancelScope(shield=True):
                await run_in_threadpool(self.resources.close)


def build_export_router(*, open_table=None, load_candidate, open_container, target, max_bytes,
                        open_tables=None, r184_receipt=None):
    """Build but do not register a strict owner-only route.

    load_candidate(table, project_id, owner_id, quote_id) can only load from
    an authoritative server store, never from client request fields or Blob metadata.
    The composition root must prove that store and the authorization/network path.

    Storage comes from exactly one of open_table (one table for owner checks and
    the publication rows) or open_tables (Release 5.2.2: an (owner table, ledger
    table) pair, so owner checks only read the jobs table).

    r184_receipt(container, project_id, quote_id, authorization, max_bytes=...) replaces the
    publication-row lookup while R184_LONG_VIDEO_MODE=1: that mode writes no publication row, and
    the capacity ledger's records are the proof (12-26, P12a finding). Delivery is the same code.
    """
    if (open_table is None) == (open_tables is None):
        raise ValueError("exactly one of open_table or open_tables is required")
    router = APIRouter(prefix="/projects", tags=["long-video-export"])

    def tables(resources):
        if open_tables is not None:
            return resources.enter_context(open_tables())
        table = resources.enter_context(open_table())
        return table, table

    def open_export(pid, qid, authorization, ranges, if_ranges):
        resources = ExitStack()
        try:
            if r184_receipt is not None and _r184_mode():
                container = resources.enter_context(open_container())
                if getattr(container, "url", None) != target:
                    raise _problem(503, "private_delivery_unverified")
                owner_id, receipt = r184_receipt(container, pid, qid, authorization, max_bytes=max_bytes)
                response = deliver(container, receipt, project_id=pid, owner_id=owner_id, ranges=ranges,
                                   if_ranges=if_ranges, max_bytes=max_bytes)
                managed = _ManagedStream(response, resources)
                managed.resources = resources.pop_all()
                return managed
            owners, table = tables(resources)
            owner_id = _owner(pid, authorization, table=owners)
            # ChatGPT ed2dfea M7: in pilot mode the approved quote must carry this API's storage stamp.
            binding = _storage_binding()
            candidate = (load_candidate(table, pid, owner_id, qid) if binding is None
                         else load_candidate(table, pid, owner_id, qid, storage_binding=binding))
            if (type(candidate) is not PublicationCandidate
                    or (candidate.project_id, candidate.owner_id, candidate.quote_id) != (pid, owner_id, qid)):
                raise _problem(404, "export_unavailable")

            def owner_still_active(project, owner):
                return (project, owner) == (pid, owner_id) and _owner(pid, authorization, table=owners) == owner_id

            receipt = read_verified(table, candidate, target=target, active_owner=owner_still_active,
                                    max_bytes=max_bytes)
            container = resources.enter_context(open_container())
            if getattr(container, "url", None) != target:
                raise _problem(503, "private_delivery_unverified")
            response = deliver(container, receipt, project_id=pid, owner_id=owner_id, ranges=ranges,
                               if_ranges=if_ranges, max_bytes=max_bytes)
            managed = _ManagedStream(response, resources)
            managed.resources = resources.pop_all()
            return managed
        except PublicationHeld as error:
            if str(error) == "publication_owner_required":
                raise _problem(403, "project_owner_required") from None
            if str(error) == "publication_receipt_unavailable":
                raise _problem(404, "export_unavailable") from None
            if str(error) == "publication_receipt_read_failed":
                raise _problem(503, "private_delivery_unverified") from None
            raise _problem(409, "export_publication_unverified") from None
        except AzureError:
            raise _problem(503, "private_delivery_unverified") from None
        finally:
            resources.close()

    @router.get("/{project_id}/long-video/quotes/{quote_id}/export")
    async def get_export(project_id: UUID, quote_id: UUID, request: Request):
        if os.getenv("ENABLE_V50_LONG_VIDEO_EXPORT") != "true":
            raise _problem(404, "export_unavailable")
        authorization = _authorization(request)
        scheme, separator, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not separator or not token.strip():
            raise _problem(401, "identity_required")
        return await run_in_threadpool(open_export, str(project_id), str(quote_id), authorization,
                                       request.headers.getlist("range"), request.headers.getlist("if-range"))

    return router
