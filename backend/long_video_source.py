"""Dormant LV-16 read-only staging of an exact completed original shot.

The caller supplies approved private clients, an active-owner check and an
independent server-side source-attestation reader. Blob properties or a job
request are not source attestations. This module does not create the durable
producer proof, issue credentials, read provider URLs, or publish anything.
"""

from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time

from azure.core import MatchConditions

from long_video_assembly import StagedShot
from long_video_plan import MAX_SHOTS_IN_REQUEST
from long_video_publication_proof import CompletedShot, _STRONG_ETAG, _uuid
from long_video_reservations import valid_digest
from long_video_settlement import _verified_settlement


_CHUNK = 1024 * 1024
_MAX_SHOT_BYTES = 512 * _CHUNK
_CONTAINER = re.compile(r"https://[a-z0-9]{3,24}\.blob\.core\.windows\.net/[a-z0-9][a-z0-9-]{1,61}[a-z0-9]")


class SourceHeld(RuntimeError):
    """Fixed reason code, with no original SDK, source or provider text."""


@dataclass(frozen=True, slots=True)
class ShotSourceBinding:
    project_id: str
    owner_id: str
    quote_id: str
    quote_digest: str = field(repr=False)
    position: int
    attempt_id: str
    request_id: str = field(repr=False)
    terminal_observed_at: str
    target: str = field(repr=False)
    private_key: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ShotSourceReceipt:
    binding: ShotSourceBinding = field(repr=False)
    etag: str = field(repr=False)
    size_bytes: int
    sha256: str = field(repr=False)


def _need(ok, code):
    if not ok:
        raise SourceHeld(code)


def _call(fn, fixed_code):
    try:
        return fn()
    except SourceHeld:
        raise
    except Exception:
        # Ports must never allow a path, body, request ID or credential to
        # escape through the exception string, even on non-SDK adapter errors.
        raise SourceHeld(fixed_code) from None


def _trust(fn, fixed_code):
    try:
        return fn()
    except Exception:
        raise SourceHeld(fixed_code) from None


def _time_left(end):
    seconds = end - time.monotonic()
    _need(seconds > 0, "source_deadline_elapsed")
    return min(seconds, 10.0)


def _opts(end):
    left = _time_left(end)
    return {"retry_total": 0, "retry_connect": 0, "retry_read": 0,
            "retry_status": 0, "permit_redirects": False,
            "connection_timeout": left, "read_timeout": left}


class _BoundTableReads:
    def __init__(self, table, end):
        self._table, self._end = table, end

    def get_entity(self, *args, **opts):
        return self._table.get_entity(*args, **{**opts, **_opts(self._end)})


def _checked_scope(table, ids, position, target):
    project, owner, quote_id = ids
    result = _call(lambda: _verified_settlement(
        table, project=project, owner=owner, quote_id=quote_id, position=position,
    ), "source_attempt_unverified")
    quote, attempt, parent, proofs, _, cancel_phase = result
    _need(cancel_phase == "open", "source_plan_cancelled")
    _need(attempt["outcome"] == "completed", "source_attempt_not_completed")
    binding = ShotSourceBinding(
        project, owner, quote_id, quote.quote_digest, position, attempt["attemptId"],
        attempt["providerRequestId"], attempt["terminalObservedAt"], target,
        f"long-videos/{project}/{quote_id}/shots/{position:03d}/{attempt['attemptId']}.mp4",
    )
    # Snapshot both contents and opaque versions; do not keep mutable row refs.
    versions = tuple((row.metadata["etag"], dict(row)) for row in (parent, attempt, *proofs))
    return quote, binding, versions


def _receipt(reader, binding, max_bytes):
    receipt = _trust(lambda: reader(binding), "source_attestation_unavailable")
    _need(type(receipt) is ShotSourceReceipt and type(receipt.binding) is ShotSourceBinding
          and type(receipt.binding.position) is int and receipt.binding == binding
          and type(receipt.etag) is str and _STRONG_ETAG.fullmatch(receipt.etag)
          and type(receipt.size_bytes) is int and 0 < receipt.size_bytes <= max_bytes
          and valid_digest(receipt.sha256), "source_attestation_unverified")
    return receipt


def _private(container, target, end):
    _need(getattr(container, "url", None) == target, "source_target_unverified")
    props = container.get_container_properties(**_opts(end))
    _need("public_access" in props and props["public_access"] is None, "source_target_not_private")


def _blob_props(blob, receipt, end):
    props = blob.get_blob_properties(etag=receipt.etag, match_condition=MatchConditions.IfNotModified,
                                     **_opts(end))
    content = props.get("content_settings")
    meta = props.get("metadata")
    _need(props.get("etag") == receipt.etag and type(props.get("size")) is int
          and props["size"] == receipt.size_bytes and content is not None
          and content.get("content_type") == "video/mp4"
          and content.get("content_encoding") in (None, "")
          and isinstance(meta, dict) and meta.get("sha256") == receipt.sha256
          and meta.get("attempt_id") == receipt.binding.attempt_id, "source_blob_unverified")


def _range(blob, receipt, offset, length, end):
    # The pinned SDK has a separate streaming-download retry loop even when
    # the normal transport retry budget is zero. Bind one actual range request.
    sent = False
    exact_url = f"{receipt.binding.target}/{receipt.binding.private_key}"
    exact_range = f"bytes={offset}-{offset + length - 1}"

    def before(request):
        nonlocal sent
        _time_left(end)
        _need(not sent, "source_range_reissue_refused")
        http = request.http_request
        _need(http.method == "GET" and http.url == exact_url
              and http.headers.get("If-Match") == receipt.etag
              and http.headers.get("x-ms-range") == exact_range, "source_range_unverified")
        sent = True

    data = blob.download_blob(
        offset=offset, length=length, etag=receipt.etag,
        match_condition=MatchConditions.IfNotModified, max_concurrency=1,
        raw_request_hook=before, **_opts(end),
    ).readall()
    _need(sent and type(data) is bytes and len(data) == length, "source_range_incomplete")
    return data


def _stage(blob, receipt, path, end):
    digest = sha256()
    with path.open("xb") as out:
        for offset in range(0, receipt.size_bytes, _CHUNK):
            length = min(_CHUNK, receipt.size_bytes - offset)
            data = _range(blob, receipt, offset, length, end)
            out.write(data)
            digest.update(data)
    _need(compare_digest(digest.hexdigest(), receipt.sha256), "source_hash_mismatch")


@contextmanager
def stage_original(table, container, *, project, owner, quote_id, position, target,
                   active_owner, read_attestation, max_bytes, timeout_s):
    """Yield (approved quote, CompletedShot, StagedShot) after staging one shot.

    Exiting removes the private staging file. These are read-only point-in-time
    proofs: an eventual assembler/publisher must recheck whole-plan state and
    current authority before committing. Transport/client trust, no redirects,
    restricted filesystem and independent attestation are host obligations.
    timeout_s is a read budget checked between SDK operations, not a process
    kill timer. No alternate storage target or attempt is tried.
    """
    ids = (project, owner, quote_id)
    _need(all(_uuid(x) for x in ids) and type(position) is int and 0 < position <= MAX_SHOTS_IN_REQUEST,
          "source_scope_unverified")
    _need(type(target) is str and _CONTAINER.fullmatch(target), "source_target_unverified")
    _need(type(max_bytes) is int and 0 < max_bytes <= _MAX_SHOT_BYTES
          and type(timeout_s) is int and 0 < timeout_s <= 3600, "source_policy_unverified")
    end = time.monotonic() + timeout_s
    table_reads = _BoundTableReads(table, end)

    def authorize():
        _need(_trust(lambda: active_owner(project, owner), "source_owner_required") is True,
              "source_owner_required")

    authorize()
    snapshot = _checked_scope(table_reads, ids, position, target)
    q, binding, _ = snapshot
    receipt = _receipt(read_attestation, binding, max_bytes)
    authorize()

    def exact_blob():
        _private(container, target, end)
        blob = container.get_blob_client(binding.private_key)
        _need(getattr(blob, "url", None) == f"{target}/{binding.private_key}", "source_blob_unverified")
        _blob_props(blob, receipt, end)
        return blob

    blob = _call(exact_blob, "source_storage_unverified")
    with _call(lambda: TemporaryDirectory(prefix="lv-shot-"), "source_staging_unavailable") as temp:
        path = Path(temp) / "shot.mp4"
        _call(lambda: _stage(blob, receipt, path, end), "source_storage_unverified")
        _call(lambda: _blob_props(blob, receipt, end), "source_storage_unverified")
        _call(lambda: _private(container, target, end), "source_storage_unverified")
        _need(_receipt(read_attestation, binding, max_bytes) == receipt, "source_attestation_changed")
        _need(_checked_scope(table_reads, ids, position, target) == snapshot, "source_attempt_changed")
        authorize()
        _time_left(end)
        yield q, CompletedShot(
            quote_id, q.quote_digest, project, owner, position, binding.attempt_id,
            "completed", binding.private_key, receipt.etag, receipt.size_bytes, receipt.sha256,
        ), StagedShot(quote_id, q.quote_digest, position, path, receipt.size_bytes, receipt.sha256)
