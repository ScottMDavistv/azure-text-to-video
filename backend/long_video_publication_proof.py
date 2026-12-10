"""Offline binding of complete, ordered private shot evidence to one local export.

There is no storage client, upload, permission grant, or delivery receipt here.
The server must separately authenticate the owner, read approved active attempts
and completed object receipts under its own storage identity, and verify each
version while staging. Request JSON cannot provide either of those snapshots.
"""

from dataclasses import dataclass, field
from hashlib import sha256
import json
import re
from uuid import UUID

from long_video_assembly import LocalAssembly
from long_video_plan import MAX_SHOTS_IN_REQUEST, PlanQuote
from long_video_reservations import valid_digest


_STRONG_ETAG = re.compile(r'"[!#-~]{1,100}"', re.ASCII)
_MAX_BYTES = (1 << 63) - 1


class ProofHeld(RuntimeError):
    """Fixed reason only; no paths, secret material, or input values."""


@dataclass(frozen=True, slots=True)
class CompletedShot:
    quote_id: str
    quote_digest: str = field(repr=False)
    project_id: str
    owner_id: str
    position: int
    attempt_id: str
    terminal_state: str
    private_key: str = field(repr=False)
    etag: str = field(repr=False)
    size_bytes: int
    sha256: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class PublicationCandidate:
    quote_id: str
    quote_digest: str = field(repr=False)
    project_id: str
    owner_id: str
    blob_key: str = field(repr=False)
    source_snapshot_sha256: str = field(repr=False)
    size_bytes: int
    sha256: str = field(repr=False)


def _require(ok, code):
    if not ok:
        raise ProofHeld(code)


def _uuid(value):
    try:
        return type(value) is str and bool(UUID(value).int) and str(UUID(value)) == value
    except ValueError:
        return False


def _bounded_int(value, maximum):
    return type(value) is int and 0 < value <= maximum


def _scope(quote):
    _require(type(quote) is PlanQuote and _uuid(quote.quote_id) and _uuid(quote.project_id)
             and _uuid(quote.owner_id) and valid_digest(quote.quote_digest)
             and type(quote.shots) is tuple and 0 < len(quote.shots) <= MAX_SHOTS_IN_REQUEST,
             "publication_quote_unverified")
    return quote.quote_id, quote.quote_digest, quote.project_id, quote.owner_id


def bind_assembly(quote, active_attempts, completed, assembly, *, max_input_bytes, max_output_bytes):
    """Accept trusted snapshots only, and bind their in-order bytes to an assembly.

    The ordinary return is a prospective write binding, not proof of publication.
    The storage writer must validate the actual MP4 bytes from the same private
    open file against this candidate and create an independently verified receipt.
    """
    qid, qdigest, project, owner = _scope(quote)
    _require(_bounded_int(max_input_bytes, _MAX_BYTES) and _bounded_int(max_output_bytes, _MAX_BYTES),
             "publication_policy_unverified")
    _require(type(active_attempts) is tuple and type(completed) is tuple
             and len(active_attempts) == len(completed) == len(quote.shots)
             and all(_uuid(a) for a in active_attempts)
             and len(set(active_attempts)) == len(active_attempts),
             "publication_attempts_unverified")
    stem = f"long-videos/{project}/{qid}"
    byte_manifest = []
    snapshot = []
    total = 0
    for pos, (attempt, receipt) in enumerate(zip(active_attempts, completed, strict=True), 1):
        key = f"{stem}/shots/{pos:03d}/{attempt}.mp4"
        _require(type(receipt) is CompletedShot and type(receipt.position) is int
                 and (receipt.quote_id, receipt.quote_digest, receipt.project_id, receipt.owner_id,
                      receipt.position, receipt.attempt_id, receipt.terminal_state, receipt.private_key)
                 == (qid, qdigest, project, owner, pos, attempt, "completed", key)
                 and type(receipt.etag) is str and _STRONG_ETAG.fullmatch(receipt.etag) is not None
                 and _bounded_int(receipt.size_bytes, max_input_bytes) and valid_digest(receipt.sha256),
                 "publication_shot_unverified")
        total += receipt.size_bytes
        _require(total <= max_input_bytes, "publication_sources_exceed_cap")
        byte_manifest.append((pos, receipt.size_bytes, receipt.sha256))
        snapshot.append((pos, attempt, key, receipt.etag, receipt.size_bytes, receipt.sha256))
    _require(type(assembly) is LocalAssembly and (assembly.quote_id, assembly.quote_digest)
             == (qid, qdigest) and type(assembly.duration_s) is int and assembly.duration_s == quote.total_seconds
             and _bounded_int(assembly.size_bytes, max_output_bytes) and valid_digest(assembly.sha256)
             and assembly.ordered_bytes == tuple(byte_manifest),
             "publication_assembly_unverified")
    evidence = json.dumps(["long-video-source-snapshot/v1", project, owner, qid, qdigest, snapshot],
                          ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    return PublicationCandidate(qid, qdigest, project, owner, f"{stem}/final.mp4",
                                sha256(evidence).hexdigest(), assembly.size_bytes, assembly.sha256)
