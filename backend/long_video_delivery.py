"""5.0 private single-range delivery primitive; not mounted on the legacy API.

The integration must supply the authenticated active owner and an independently
verified publication receipt. Never construct the receipt from request fields,
Blob metadata, a URL supplied by a client, or a synthetic run.
"""

from dataclasses import dataclass
import re
from uuid import UUID

from azure.core import MatchConditions
from azure.core.exceptions import AzureError, ResourceModifiedError, ResourceNotFoundError

from long_video_reservations import valid_digest

_NO_STORE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
_MAX_BYTES = (1 << 63) - 1
CHUNK_BYTES = 2 * 1024 * 1024
_RANGE = re.compile(r"bytes=([0-9]{0,19})-([0-9]{0,19})", re.ASCII | re.IGNORECASE)
_ETAG = re.compile(r'"[!#-~]{1,100}"', re.ASCII)


@dataclass(frozen=True, slots=True)
class PublishedVideo:
    project_id: str
    owner_id: str
    video_id: str
    size_bytes: int
    sha256: str
    etag: str
    path: str | None = None                  # 5.4: a version's own file, or (5.5) a saved clip, from its receipt; None is the original film


class DeliveryAborted(RuntimeError):
    """Fixed diagnostic only; a partial stream is never a complete download."""


def _uuid(value):
    try:
        return type(value) is str and bool(UUID(value).int) and str(UUID(value)) == value
    except ValueError:
        return False


def _error(status, reason, **more):
    # HTTP-only dependency: the assembly worker imports just the receipt types.
    from fastapi import HTTPException

    return HTTPException(status, {"code": reason}, headers={**_NO_STORE, **more})


def _slice(size, ranges, if_ranges, etag):
    """Return (offset, length, partial) for a single bounded HTTP byte range."""
    if not ranges:
        return 0, size, False
    if len(ranges) != 1 or len(if_ranges) > 1:
        raise _error(400, "invalid_byte_range")
    if if_ranges and if_ranges[0] != etag:
        # Dates and weak tags are deliberately not supported validators.
        return 0, size, False
    raw = ranges[0]
    m = _RANGE.fullmatch(raw) if type(raw) is str and len(raw) <= 45 else None
    if m is None or not (m.group(1) or m.group(2)):
        raise _error(400, "invalid_byte_range")
    first, last = m.groups()
    if first:
        start, stop = int(first), min(size - 1, int(last)) if last else size - 1
        if start < size and stop >= start:
            return start, stop - start + 1, True
    else:
        count = min(int(last), size)
        if count:
            return size - count, count, True
    raise _error(416, "byte_range_unsatisfiable", **{"Content-Range": f"bytes */{size}",
                                                      "Accept-Ranges": "bytes"})


def _exact_blob(container, receipt):
    if (
        type(receipt.size_bytes) is not int or not 1 <= receipt.size_bytes <= _MAX_BYTES
        or not valid_digest(receipt.sha256) or type(receipt.etag) is not str
        or not _ETAG.fullmatch(receipt.etag) or not _uuid(receipt.video_id)
    ):
        raise _error(409, "export_publication_unverified")
    # Enforce the public-access state before touching the artifact. Do not
    # resolve or follow a pre-signed URL or use the single-clip blob path.
    try:
        container_props = container.get_container_properties()
        if "public_access" not in container_props or container_props["public_access"] is not None:
            raise _error(503, "private_delivery_unverified")
        path = f"long-videos/{receipt.project_id}/{receipt.video_id}/final.mp4"
        if receipt.path is not None:
            clip = re.fullmatch(rf"long-videos/{receipt.project_id}/{receipt.video_id}/shots/[0-9]{{3}}/[0-9a-f]{{64}}\.mp4", receipt.path)      # 5.5 (R220)
            if not receipt.path.startswith(f"film-versions/{receipt.project_id}/{receipt.video_id}/") and clip is None:
                raise _error(409, "export_publication_unverified")
            path = receipt.path
        blob = container.get_blob_client(path)
        props = blob.get_blob_properties()
    except ResourceNotFoundError:
        raise _error(404, "export_unavailable") from None
    except AzureError:
        raise _error(503, "private_delivery_unverified") from None
    meta = props.get("metadata")
    content = props.get("content_settings")
    if (
        type(props.get("size")) is not int or props["size"] != receipt.size_bytes
        or props.get("etag") != receipt.etag or not isinstance(meta, dict)
        or meta.get("sha256") != receipt.sha256
        or content is None or content.get("content_type") != "video/mp4"
        or content.get("content_encoding") not in (None, "")
    ):
        raise _error(409, "export_publication_unverified")
    return blob


def _fetch(blob, start, length, etag):
    downloader = blob.download_blob(
        offset=start, length=length, etag=etag, match_condition=MatchConditions.IfNotModified,
        max_concurrency=1, retry_total=0,
    )
    data = downloader.readall()
    if type(data) is not bytes or len(data) != length:
        raise DeliveryAborted("export_range_incomplete")
    return data


def deliver(container, receipt, *, project_id, owner_id, ranges=(), if_ranges=(), max_bytes):
    """Caller must independently authenticate/authorize before supplying owner_id.

    Read only exact private Blob bytes, using a fixed range per SDK request.
    Any length or ETag drift after the first chunk aborts the body rather
    than silently mixing generations. The caller must retain the client for
    the lifetime of the response stream.
    """
    if not _uuid(project_id) or not _uuid(owner_id):
        raise _error(403, "project_owner_required")
    if (type(receipt) is not PublishedVideo or receipt.project_id != project_id
            or receipt.owner_id != owner_id):
        raise _error(404, "export_unavailable")
    if type(max_bytes) is not int or not 1 <= max_bytes <= _MAX_BYTES:
        raise _error(503, "export_delivery_policy_unavailable")
    if type(receipt.size_bytes) is not int:
        raise _error(409, "export_publication_unverified")
    if receipt.size_bytes > max_bytes:
        raise _error(413, "export_exceeds_delivery_cap")
    blob = _exact_blob(container, receipt)
    start, length, partial = _slice(receipt.size_bytes, ranges, if_ranges, receipt.etag)
    # Do not send a successful header or any body bytes if Azure changed the
    # version before the first actual range, or the first read is truncated.
    try:
        first = _fetch(blob, start, min(CHUNK_BYTES, length), receipt.etag)
    except ResourceModifiedError:
        raise _error(409, "export_publication_unverified") from None
    except (AzureError, DeliveryAborted):
        raise _error(503, "export_range_unavailable") from None

    def chunks(initial):
        transferred = len(initial)
        yield initial
        del initial
        while transferred < length:
            take = min(CHUNK_BYTES, length - transferred)
            try:
                body = _fetch(blob, start + transferred, take, receipt.etag)
            except (AzureError, DeliveryAborted):
                raise DeliveryAborted("export_read_interrupted") from None
            transferred += len(body)
            yield body
            del body

    headers = {**_NO_STORE, "Accept-Ranges": "bytes", "Content-Length": str(length),
               "ETag": receipt.etag, "Content-Disposition": f'inline; filename="{receipt.video_id}.mp4"'}
    if partial:
        headers["Content-Range"] = f"bytes {start}-{start + length - 1}/{receipt.size_bytes}"
    from fastapi.responses import StreamingResponse

    return StreamingResponse(chunks(first), status_code=206 if partial else 200,
                             media_type="video/mp4", headers=headers)
