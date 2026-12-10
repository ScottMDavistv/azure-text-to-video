"""Dormant server-side publication. No public route, credentials or client factory.

Factories must supply separately authorized private clients, an independently
loaded source candidate and active-owner verification. Never call with values
constructed from HTTP request data. Mutations require the existing deadline
guard at the transport. Deployment still needs private network and identity
proof. Local tests use no Azure account.
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from hmac import compare_digest
import os
from pathlib import Path
import re
import stat
import time
from uuid import UUID, uuid4

from azure.core import MatchConditions
from azure.core.exceptions import AzureError, ResourceExistsError, ResourceNotFoundError
from azure.data.tables import UpdateMode
from azure.storage.blob import BlobBlock, BlobClient, BlockState, ContentSettings

from deadline_send import DeadlineGuardPolicy, DeadlineSend, GuardTransport, NotSent, SentUncertain

from long_video_assembly import LocalAssembly
from long_video_delivery import CHUNK_BYTES, PublishedVideo
from long_video_publication_proof import PublicationCandidate
from long_video_reservations import valid_digest


_MAX_BLOCKS = 50_000
_BLOB_TAG = re.compile(r'"[!#-~]{1,100}"', re.ASCII)
_CONTAINER_URL = re.compile(r"https://[a-z0-9]{3,24}\.blob\.core\.windows\.net/[a-z0-9][a-z0-9-]{1,61}[a-z0-9]")


class PublicationHeld(RuntimeError):
    """Fixed result codes only. No storage error bodies or file paths."""


def _require(ok, code):
    if not ok:
        raise PublicationHeld(code)


def _id(value):
    try:
        return type(value) is str and bool(UUID(value).int) and str(UUID(value)) == value
    except ValueError:
        return False


def _blob_tag(value):
    return type(value) is str and _BLOB_TAG.fullmatch(value) is not None


def _check(p, max_bytes):
    _require(type(p) is PublicationCandidate and all(_id(x) for x in (p.owner_id, p.project_id, p.quote_id))
             and all(valid_digest(x) for x in (p.quote_digest, p.sha256, p.source_snapshot_sha256))
             and p.blob_key == f"long-videos/{p.project_id}/{p.quote_id}/final.mp4",
             "publication_binding_unverified")
    _require(type(max_bytes) is int and 0 < max_bytes <= _MAX_BLOCKS * CHUNK_BYTES
             and type(p.size_bytes) is int and 0 < p.size_bytes <= max_bytes, "publication_size_policy")


def _authorize(p, active_owner):
    _require(active_owner(p.project_id, p.owner_id) is True, "publication_owner_required")


def _row_for(p, target, attempt):
    return {"PartitionKey": f"long-exports:{p.project_id}", "RowKey": p.quote_id, "schema": 1,
            "state": "publishing", "attempt": attempt, "owner": p.owner_id, "quote_hash": p.quote_digest,
            "snapshot_hash": p.source_snapshot_sha256, "blob_key": p.blob_key, "target": target,
            "bytes": str(p.size_bytes), "sha256": p.sha256}


def _metadata(p, attempt):
    return {"sha256": p.sha256, "publication_attempt": attempt, "source_snapshot_sha256": p.source_snapshot_sha256}


def _read(table, expected, end):
    return table.get_entity(partition_key=expected["PartitionKey"], row_key=expected["RowKey"], **_read_opts(end))


def _row_etag(row):
    meta = getattr(row, "metadata", None)
    value = meta.get("etag") if isinstance(meta, dict) else None
    _require(type(value) is str and 1 <= len(value) <= 156 and value != "*"
             and all(32 <= ord(c) <= 126 for c in value), "publication_table_version_unverified")
    return value


def _private(container, target, end):
    _require(type(target) is str and _CONTAINER_URL.fullmatch(target)
             and getattr(container, "url", None) == target, "publication_target_unverified")
    props = container.get_container_properties(**_read_opts(end))
    _require("public_access" in props and props["public_access"] is None, "publication_target_not_private")


def _remaining(end):
    seconds = end - time.monotonic()
    _require(seconds > 0, "publication_deadline")
    return min(10.0, seconds)


def _read_opts(end):
    return {"retry_total": 0, "retry_connect": 0, "retry_read": 0, "retry_status": 0,
            "permit_redirects": False, "connection_timeout": _remaining(end), "read_timeout": _remaining(end)}


def _sdk_mutation(cls, end, fn):
    until = datetime.now(timezone.utc) + timedelta(seconds=min(30.0, end - time.monotonic()))
    try:
        return cls(until).call(fn)
    except (AzureError, NotSent, SentUncertain):
        raise
    except Exception:
        raise PublicationHeld("publication_outcome_unknown") from None


def _send(end, fn):
    return _sdk_mutation(DeadlineSend, end, fn)


class _BlobDeadline(DeadlineSend):
    def _policy_ran(self, request):
        # Blob 12.31.1 calls the request hook before the factory's trailing
        # policy, unlike the Table pipeline. Bind the same guard at both
        # points, and still require the real guard on the transport.
        context = getattr(request, "context", None)
        if context is not None and context.options.get("deadline_guard") is self:
            context["deadline_guard"] = self
        super()._policy_ran(request)


def _send_blob(end, fn):
    return _sdk_mutation(_BlobDeadline, end, fn)


def guarded_export_blob(*, target, blob_key, credential, inner_transport=None):
    """Build the exact BlobClient directly; the ContainerClient child may rebuild policies."""
    parts = blob_key.split("/") if type(blob_key) is str else ()
    _require(type(target) is str and _CONTAINER_URL.fullmatch(target)
             and len(parts) == 4 and parts[0] == "long-videos" and _id(parts[1]) and _id(parts[2])
             and parts[3] == "final.mp4", "publication_target_unverified")
    host, container_name = target.rsplit("/", 1)
    return BlobClient(account_url=host, container_name=container_name, blob_name=blob_key, credential=credential,
                      transport=GuardTransport(inner_transport), _additional_pipeline_policies=[DeadlineGuardPolicy()],
                      retry_total=0, retry_connect=0, retry_read=0, retry_status=0)


def _deadline(timeout_seconds):
    _require(type(timeout_seconds) is int and 0 < timeout_seconds <= 3600, "publication_time_policy")
    return time.monotonic() + timeout_seconds


@contextmanager
def _assembly_file(assembly, p):
    _require(type(assembly) is LocalAssembly and isinstance(assembly.path, Path)
             and (assembly.quote_id, assembly.quote_digest, assembly.size_bytes, assembly.sha256)
             == (p.quote_id, p.quote_digest, p.size_bytes, p.sha256), "publication_assembly_unverified")
    fd = os.open(assembly.path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as src:
        props = os.fstat(src.fileno())
        _require(stat.S_ISREG(props.st_mode) and props.st_size == p.size_bytes, "publication_source_changed")
        yield src


def _stage(blob, src, p, attempt, end):
    gen = UUID(attempt).hex
    digest, count, blocks = sha256(), 0, []
    while count < p.size_bytes:
        take = min(p.size_bytes - count, CHUNK_BYTES)
        data = src.read(take)
        _require(len(data) == take, "publication_source_changed")
        digest.update(data)
        bid = f"{gen}{len(blocks):06d}"
        _send_blob(end, lambda **guard: blob.stage_block(bid, data, length=take, **guard))
        # Pinned SDK 12.31.1 serializes Latest. A unique attempt namespace
        # plus the final If-None-Match:* condition rules out pre-existing
        # committed blocks at this path; matching IDs were staged only here.
        blocks.append(BlobBlock(block_id=bid, state=BlockState.LATEST))
        count += take
    _require(not src.read(1) and compare_digest(digest.hexdigest(), p.sha256), "publication_source_changed")
    return blocks


def _exact_props(blob, p, attempt, end, prior_etag=None):
    props = blob.get_blob_properties(**_read_opts(end))
    settings = props.get("content_settings")
    etag = props.get("etag")
    _require(_blob_tag(etag) and (prior_etag is None or etag == prior_etag)
             and type(props.get("size")) is int and props["size"] == p.size_bytes
             and settings is not None and settings.get("content_type") == "video/mp4"
             and settings.get("content_encoding") in (None, "")
             and props.get("metadata") == _metadata(p, attempt), "publication_blob_unverified")
    return etag


def _full_readback(blob, p, attempt, end):
    # A matching response header, Blob metadata or ACK alone cannot authorize delivery.
    etag = _exact_props(blob, p, attempt, end)
    digest, offset = sha256(), 0
    while offset < p.size_bytes:
        take = min(p.size_bytes - offset, CHUNK_BYTES)
        body = blob.download_blob(offset=offset, length=take, max_concurrency=1, etag=etag,
                                  match_condition=MatchConditions.IfNotModified, **_read_opts(end)).readall()
        _require(type(body) is bytes and len(body) == take, "publication_readback_truncated")
        digest.update(body)
        offset += take
    _require(compare_digest(digest.hexdigest(), p.sha256), "publication_readback_hash_mismatch")
    _exact_props(blob, p, attempt, end, prior_etag=etag)
    return etag


def _replace_row(table, row, desired, end):
    row_etag = _row_etag(row)
    _send(end, lambda **guard: table.update_entity(desired, mode=UpdateMode.REPLACE, etag=row_etag,
                                                   match_condition=MatchConditions.IfNotModified, **guard))
    stored = _read(table, desired, end)
    _require(dict(stored) == desired, "publication_receipt_unverified")
    return stored


def _record_verified(table, row, expected, etag, end):
    final = {**expected, "state": "verified", "blob_etag": etag}
    _replace_row(table, row, final, end)
    return PublishedVideo(final["PartitionKey"].split(":", 1)[1], final["owner"], final["RowKey"],
                          int(final["bytes"]), final["sha256"], final["blob_etag"])


def _uncommitted_blob(blob, end):
    try:
        blob.get_blob_properties(**_read_opts(end))
    except ResourceNotFoundError:
        return
    raise PublicationHeld("publication_object_exists")


def _publish(table, container, candidate, assembly, *, target, open_guarded_blob, active_owner,
             max_bytes, timeout_seconds, recover_unsealed):
    p = candidate
    _check(p, max_bytes)
    _authorize(p, active_owner)
    end = _deadline(timeout_seconds)
    try:
        with _assembly_file(assembly, p) as src:
            _private(container, target, end)
            with open_guarded_blob(target, p.blob_key) as blob:
                _require(getattr(blob, "url", None) == f"{target}/{p.blob_key}",
                         "publication_target_unverified")
                attempt = str(uuid4())
                expected = _row_for(p, target, attempt)
                staging = {**expected, "state": "staging"}
                if recover_unsealed:
                    previous = _read(table, staging, end)
                    prior = previous.get("attempt")
                    _require(_id(prior) and prior != attempt
                             and dict(previous) == {**staging, "attempt": prior},
                             "publication_recovery_requires_unsealed_claim")
                    _uncommitted_blob(blob, end)
                    _authorize(p, active_owner)
                    # CAS fences the old attempt before any recovery staging.
                    # An older writer cannot seal or commit after it loses the ETag.
                    row = _replace_row(table, previous, staging, end)
                else:
                    try:
                        _send(end, lambda **guard: table.create_entity(staging, **guard))
                    except ResourceExistsError:
                        raise PublicationHeld("publication_already_claimed") from None
                    row = _read(table, staging, end)
                    _require(dict(row) == staging, "publication_claim_unverified")
                    _uncommitted_blob(blob, end)
                _row_etag(row)
                blocks = _stage(blob, src, p, attempt, end)
                _private(container, target, end)
                _authorize(p, active_owner)
                # A definite rejection here conveys no Blob-write authority.
                # After successful sealing, only this winner may send once;
                # neither this function nor recovery tries a second final write.
                sealed = _replace_row(table, row, expected, end)
                _private(container, target, end)
                _authorize(p, active_owner)
                _send_blob(end, lambda **guard: blob.commit_block_list(
                    blocks, content_settings=ContentSettings(content_type="video/mp4"),
                    metadata=_metadata(p, attempt), match_condition=MatchConditions.IfMissing, **guard))
                final_etag = _full_readback(blob, p, attempt, end)
                _private(container, target, end)
                _authorize(p, active_owner)
                return _record_verified(table, sealed, expected, final_etag, end)
    except (AzureError, OSError, NotSent, SentUncertain):
        raise PublicationHeld("publication_outcome_unknown") from None


def publish_once(table, container, candidate, assembly, *, target, open_guarded_blob, active_owner,
                 max_bytes, timeout_seconds):
    """One initial claim; a concurrent or repeated call never stages for this quote."""
    return _publish(table, container, candidate, assembly, target=target, open_guarded_blob=open_guarded_blob,
                    active_owner=active_owner, max_bytes=max_bytes, timeout_seconds=timeout_seconds,
                    recover_unsealed=False)


def resume_unsealed_publication(table, container, candidate, assembly, *, target,
                                open_guarded_blob, active_owner, max_bytes, timeout_seconds):
    """Explicit owner recovery of an abandoned staging claim, never a final commit retry.

    Storage proves a staged attempt had no authority to commit. A sealed row
    with no Blob still holds because an earlier final write may be in flight.
    """
    return _publish(table, container, candidate, assembly, target=target, open_guarded_blob=open_guarded_blob,
                    active_owner=active_owner, max_bytes=max_bytes, timeout_seconds=timeout_seconds,
                    recover_unsealed=True)


def read_verified(table, candidate, *, target, active_owner, max_bytes, timeout_seconds=10):
    """Unpublished, foreign, and malformed rows never become delivery receipts."""
    p = candidate
    _check(p, max_bytes)
    _authorize(p, active_owner)
    end = _deadline(timeout_seconds)
    expected = _row_for(p, target, "")
    try:
        row = _read(table, expected, end)
    except ResourceNotFoundError:
        raise PublicationHeld("publication_receipt_unavailable") from None
    except AzureError:
        raise PublicationHeld("publication_receipt_read_failed") from None
    _row_etag(row)
    attempt, etag = row.get("attempt"), row.get("blob_etag")
    _require(_id(attempt) and _blob_tag(etag) and type(target) is str and _CONTAINER_URL.fullmatch(target)
             and type(row.get("schema")) is int
             and dict(row) == {**expected, "attempt": attempt, "state": "verified", "blob_etag": etag},
             "publication_receipt_unverified")
    return PublishedVideo(p.project_id, p.owner_id, p.quote_id, p.size_bytes, p.sha256, etag)


def reconcile_existing(table, container, candidate, *, target, active_owner, max_bytes, timeout_seconds):
    """Verify a previously attempted exact Blob and certify it, without a Blob write."""
    p = candidate
    _check(p, max_bytes)
    _authorize(p, active_owner)
    end = _deadline(timeout_seconds)
    try:
        key = _row_for(p, target, "")
        row = _read(table, key, end)
        attempt = row.get("attempt")
        _require(_id(attempt), "publication_claim_unverified")
        expected = {**key, "attempt": attempt}
        _require(dict(row) == expected, "publication_claim_unverified")
        _row_etag(row)
        _private(container, target, end)
        blob = container.get_blob_client(p.blob_key)
        _require(getattr(blob, "url", None) == f"{target}/{p.blob_key}", "publication_target_unverified")
        etag = _full_readback(blob, p, attempt, end)
        _private(container, target, end)
        _authorize(p, active_owner)
        return _record_verified(table, row, expected, etag, end)
    except (AzureError, OSError, NotSent, SentUncertain):
        raise PublicationHeld("publication_outcome_unknown") from None
