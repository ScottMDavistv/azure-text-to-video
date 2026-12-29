"""R184 protocol v3 §12 (owner decision 12-18 ~13:15 MT): the long-video adopter.

The R184 lane worker is the only sender. The adopter never submits. For each shot it:
  1. reads the writer's bind receipt (``read bind``, role Ledger.AdoptLong) and checks it belongs
     to this approval, this item and this endpoint, with canonical locators;
  2. polls Fal's status at the bind's status URL and fetches the result at its response URL, with
     its own read-only key (``fal-adopter-read``), following no redirects;
  3. downloads and validates the clip (5.2.2 ``validate_one_clip``);
  4. archives it write-once at the one path the contract allows and verifies the STORED bytes under
     the returned ETag before asking for a receipt (B2), including after a create conflict;
  5. records the archive receipt (``record_archive``), its only ledger write.

Its journal is the ledger's bind and archive receipts: there is no 5.2.2 reservation or journal
row, so a crash at any point is resumed from the receipts alone. Nothing here can create, authorize
or resend a request.
"""

import json
import json
import time
from dataclasses import dataclass
from hashlib import sha256

from fal_capacity_ledger import archive_path, canonical_locators, final_path
from ledger_client import COMMITTED, REFUSED, RETRY

WAITING, RUNNING, ARCHIVED, HELD = "waiting_for_send", "running", "archived", "held"
_CHUNK = 2 * 1024 * 1024


RECEIPT_RETRY_SECONDS = (0.3, 0.7, 1.5, 3.0)


def _receipt(client, name, args, sleep=time.sleep):
    """5.3: a receipt command, repeated only when the ledger proved nothing was written."""
    o = client.command(name, args)
    for wait in RECEIPT_RETRY_SECONDS:
        if o.kind != RETRY:
            break
        sleep(wait)
        o = client.command(name, args)
    return o


class AdopterHeld(Exception):
    """A fixed reason; the shot holds (never a resend)."""


@dataclass(frozen=True)
class Shot:
    approval_id: str
    project: str
    position: int          # 1-based
    duration_s: int
    endpoint: str          # the one this shot was quoted for

    @property
    def item_key(self):
        return f"item:{self.approval_id}:{self.position - 1:03d}"


def _need(ok, reason):
    if not ok:
        raise AdopterHeld(reason)


def check_bind(bind, shot, approval):
    """The bind must be this approval's item, at this shot's own endpoint (from the stored quote), with the
    writer's canonical locators. The approval names that endpoint too: alone, or (5.4) in its list."""
    _need(bind["approvalId"] == shot.approval_id and bind["item"] == shot.item_key, "bind_mismatch")
    one, many = approval.get("endpoint"), approval.get("endpoints")
    _need(bool(one) != bool(many), "bind_mismatch")
    try:
        named = [one] if one else json.loads(many)
    except (ValueError, TypeError):
        raise AdopterHeld("bind_mismatch") from None
    _need(type(named) is list and shot.endpoint in named and bind["endpoint"] == shot.endpoint, "bind_mismatch")
    _need(bind["statusUrl"] is not None and bind["responseUrl"] is not None, "result_locator_missing")
    canon = canonical_locators(bind["endpoint"], bind["requestId"])
    _need(canon is not None and (bind["statusUrl"], bind["responseUrl"]) == canon, "bind_mismatch")


def archive_write_once(container, key, data, bind_id):
    """Write-once, then verify the stored bytes under the returned ETag (B2). An existing blob
    (a crash after the write, before the receipt) is accepted only if its stored bytes hash to the
    freshly fetched clip; it is never overwritten. Returns (etag, size, sha256)."""
    from azure.core import MatchConditions
    from azure.core.exceptions import ResourceExistsError
    from azure.storage.blob import ContentSettings
    _need(type(data) is bytes and data, "shot_media_missing")
    digest, size = sha256(data).hexdigest(), len(data)
    blob = container.get_blob_client(key)
    try:
        blob.upload_blob(data, overwrite=False, length=size, max_concurrency=1,
                         content_settings=ContentSettings(content_type="video/mp4"),
                         metadata={"sha256": digest, "bindid": bind_id})
    except ResourceExistsError:
        pass                                       # verified below from the stored bytes themselves
    props = blob.get_blob_properties()
    etag = props.get("etag")
    meta = props.get("metadata") or {}
    _need(type(etag) is str and etag and props.get("size") == size and meta.get("sha256") == digest
          and meta.get("bindid") == bind_id, "archive_conflict")
    stored, offset = sha256(), 0
    while offset < size:                           # every stored byte, pinned to the ETag just read
        take = min(_CHUNK, size - offset)
        part = blob.download_blob(offset=offset, length=take, etag=etag, max_concurrency=1,
                                  match_condition=MatchConditions.IfNotModified).readall()
        _need(type(part) is bytes and len(part) == take, "archive_readback_truncated")
        stored.update(part)
        offset += take
    _need(stored.hexdigest() == digest, "archive_conflict")
    return etag, size, digest


def _verify_stored(blob, size, digest, reason):
    """Hash every stored byte under the ETag read first; metadata and length alone prove nothing."""
    from azure.core import MatchConditions
    props = blob.get_blob_properties()
    etag = props.get("etag")
    _need(type(etag) is str and etag and props.get("size") == size, reason)
    stored, offset = sha256(), 0
    while offset < size:
        take = min(_CHUNK, size - offset)
        part = blob.download_blob(offset=offset, length=take, etag=etag, max_concurrency=1,
                                  match_condition=MatchConditions.IfNotModified).readall()
        _need(type(part) is bytes and len(part) == take, reason)
        stored.update(part)
        offset += take
    _need(stored.hexdigest() == digest, reason)
    return etag


def media_check(model, default):
    """The file check for a quote's model. HappyWan has its own rules; every other model keeps the
    strict Wan 2.6 check unchanged."""
    from long_video_plan import HAPPYWAN
    if model == HAPPYWAN:
        from happywan_media import validate_happywan
        return validate_happywan
    return default


def adopt_shot(client, fal, container, shot, *, validate):
    """Advance one shot by one step. Returns (state, detail). Never sends."""
    have = client.read("archive", {"item_key": shot.item_key})
    if have.kind == COMMITTED:
        return ARCHIVED, "receipt"
    if not (have.kind == REFUSED and have.code == "not_found"):
        return HELD, "archive_read_" + have.kind
    b = client.read("bind", {"item_key": shot.item_key})
    if b.kind == REFUSED and b.code == "not_found":
        return WAITING, "no_bind"
    if b.kind != COMMITTED:
        return HELD, "bind_read_" + b.kind
    a = client.read("approval", {"key": "approval:" + shot.approval_id})
    if a.kind != COMMITTED:
        return HELD, "approval_read_" + a.kind
    bind = b.result
    try:
        check_bind(bind, shot, a.result)
        state = fal.status(bind["statusUrl"], bind["requestId"])
        if state == "running":
            return RUNNING, "provider_running"
        _need(state == "completed", "provider_failed")
        data = fal.media(bind["responseUrl"], bind["requestId"])
        validate(data, duration_s=shot.duration_s)
        key = archive_path(shot.project, shot.approval_id, shot.position, bind["bindId"])
        etag, size, digest = archive_write_once(container, key, data, bind["bindId"])
        del data
    except AdopterHeld as exc:
        return HELD, str(exc)
    except Exception as exc:
        from one_clip_media import ClipMediaRejected
        # the file check's own fixed reason (never file content), so a refused format can be fixed; Fal keeps
        # the clip, so a corrected check adopts it later without another render
        return HELD, "adopter_unverified" + (": " + str(exc)[:80] if type(exc) is ClipMediaRejected else "")
    args = {"bind_id": bind["bindId"], "blob_key": key, "blob_etag": etag, "size_bytes": size, "sha256": digest}
    o = _receipt(client, "record_archive", args)
    if o.kind == COMMITTED:
        return ARCHIVED, "recorded"
    again = client.read("archive", {"item_key": shot.item_key})          # a lost acknowledgement
    if again.kind == COMMITTED and all(again.result[k] == v for k, v in
                                        (("bindId", bind["bindId"]), ("blobKey", key), ("blobEtag", etag),
                                         ("sizeBytes", size), ("sha256", digest))):
        return ARCHIVED, "confirmed"
    return HELD, "archive_receipt_" + (o.code or o.kind)


MAX_FINAL_BYTES = 400 * 1024 * 1024
MAX_CLIP_BYTES = 100 * 1024 * 1024        # the model's own file check applies its smaller limit after this


class FalReadPort:
    """Status, result and media through the adopter's read-only key. No submit method exists."""

    def __init__(self, *, api_key, session=None):
        from fal_provider import FalQueueClient, ONE_CLIP_MODEL
        self.client = FalQueueClient(model_id=ONE_CLIP_MODEL, api_key=api_key, session=session, timeout=30,
                                     one_clip=True)
        self.session = session

    def status(self, status_url, request_id):
        body = self.client.status(status_url)
        _need(body.get("request_id") in (None, request_id), "provider_status_identity_mismatch")
        state = body.get("status")
        if state in ("IN_QUEUE", "IN_PROGRESS"):
            return "running"
        if state == "COMPLETED":
            return "failed" if any(body.get(k) for k in ("error", "error_type", "cancelled")) else "completed"
        raise AdopterHeld("provider_status_unrecognized")

    def media(self, response_url, request_id):
        from video_download import download_mp4
        result = self.client.result(response_url)
        video = result.get("video")
        _need(type(video) is dict and video.get("content_type") == "video/mp4"
              and result.get("request_id") in (None, request_id), "provider_media_missing")
        return download_mp4(video.get("url"), session=self.session, max_bytes=MAX_CLIP_BYTES, strict_length=True)


# ----------------------------------------------------------------------------- assembly (§9.2)
SPARE_DISK = 64 * 1024 * 1024


def _room(sizes, workdir, max_input_bytes, max_output_bytes):
    """5.4: from the receipts alone, before any download: the clips fit the limit, and the disk has room for
    them and for the joined video (as large as the clips twice over, or its own limit if that is less)."""
    import shutil
    total = sum(sizes)
    _need(total <= max_input_bytes, "clips_too_large")
    _need(shutil.disk_usage(workdir).free >= total + min(2 * total, max_output_bytes) + SPARE_DISK, "not_enough_disk")


def stage_archived(client, container, quote, project, workdir, *, max_input_bytes=None, max_output_bytes=MAX_FINAL_BYTES):
    """Download every archived shot of a COMPLETE approval with If-Match on its receipt's ETag and
    verify size and sha256 before use. A missing or replaced blob, or any mismatch, holds."""
    from pathlib import Path
    from azure.core import MatchConditions
    from long_video_assembly import StagedShot
    a = client.read("approval", {"key": "approval:" + quote.quote_id})
    _need(a.kind == COMMITTED and a.result["state"] == "complete", "approval_not_complete")
    _need(a.result.get("quoteDigest") == quote.quote_digest, "quote_mismatch")
    staged, sources, receipts = [], {}, []
    for position, slot in enumerate(quote.film_slots, 1):
        # 5.3 redo: a reused clip is read under the earlier plan's own receipt, which must still be exactly
        # the one this quote was approved with
        source, at = (quote.quote_id, slot.shot) if slot.shot is not None else (slot.quote_id, slot.position)
        if source != quote.quote_id and source not in sources:
            sources[source] = client.read("approval", {"key": "approval:" + source})
            _need(sources[source].kind == COMMITTED and sources[source].result.get("state") in ("complete", "reconciled")
                  and sources[source].result.get("project") == project, "reused_plan_not_complete")
        item = f"item:{source}:{at - 1:03d}"
        r = client.read("archive", {"item_key": item})
        _need(r.kind == COMMITTED, "archive_receipt_missing")
        rec = r.result
        _need(rec["blobKey"] == archive_path(project, source, at, rec["bindId"]), "archive_path_invalid")
        _need(slot.shot is not None or (rec["bindId"], rec["blobEtag"], rec["sizeBytes"], rec["sha256"])
              == (slot.bind_id, slot.blob_etag, slot.size_bytes, slot.sha256), "reused_clip_changed")
        receipts.append(rec)
    _room([rec["sizeBytes"] for rec in receipts], workdir,
          input_cap(quote) if max_input_bytes is None else max_input_bytes, max_output_bytes)
    for position, rec in enumerate(receipts, 1):
        blob = container.get_blob_client(rec["blobKey"])
        path = Path(workdir) / f"in-{position:03d}.mp4"
        digest, offset, size = sha256(), 0, rec["sizeBytes"]
        try:
            with path.open("xb") as out:
                while offset < size:                      # pinned to the receipt's ETag: a replaced blob fails
                    take = min(_CHUNK, size - offset)
                    part = blob.download_blob(offset=offset, length=take, etag=rec["blobEtag"],
                                              match_condition=MatchConditions.IfNotModified,
                                              max_concurrency=1).readall()
                    _need(type(part) is bytes and len(part) == take, "archive_digest_mismatch")
                    digest.update(part)
                    out.write(part)
                    offset += take
        except AdopterHeld:
            raise
        except Exception:
            raise AdopterHeld("archive_replaced_or_missing") from None
        _need(path.stat().st_size == rec["sizeBytes"] and digest.hexdigest() == rec["sha256"], "archive_digest_mismatch")
        staged.append(StagedShot(quote.quote_id, quote.quote_digest, position, path, rec["sizeBytes"], rec["sha256"]))
    return tuple(staged)


MIN_INPUT_CAP = 400 * 1024 * 1024


def input_cap(quote):
    """5.3: room for every archived clip at the download limit each one already passed."""
    return max(MIN_INPUT_CAP, len(quote.film_slots) * MAX_CLIP_BYTES)


def publish_final(client, container, quote, project, *, assemble):
    """5.3: join the finished plan and record its receipt in the ledger, once. Restart-safe: the video is
    write-once and re-verified from its stored bytes, and the receipt is write-once too. Returns the receipt."""
    have = client.read("final", {"approval_id": quote.quote_id})
    if have.kind == COMMITTED:
        return {k: have.result[k] for k in ("blobKey", "blobEtag", "sizeBytes", "sha256")}
    _need(have.kind == REFUSED and have.code == "not_found", "final_read_" + have.kind)
    final = assemble(client, container, quote, project)
    o = _receipt(client, "record_final", {"approval_id": quote.quote_id, "blob_key": final["blobKey"],
                                          "blob_etag": final["blobEtag"], "size_bytes": final["sizeBytes"],
                                          "sha256": final["sha256"]})
    if o.kind != COMMITTED:                                   # a lost answer: only the ledger's own row decides
        again = client.read("final", {"approval_id": quote.quote_id})
        _need(again.kind == COMMITTED and all(again.result[k] == final[k] for k in final),
              "final_receipt_" + (o.code or o.kind))
    return final


def assemble_complete(client, container, quote, project, *, max_input_bytes=None,
                      max_output_bytes=MAX_FINAL_BYTES, timeout_s=900):
    """Assemble a complete approval from its archive receipts and store final.mp4 write-once.
    Returns {"blobKey", "sizeBytes", "sha256"}: the assembly receipt."""
    import tempfile
    from azure.core.exceptions import ResourceExistsError
    from azure.storage.blob import ContentSettings
    from long_video_assembly import assemble
    key = final_path(project, quote.quote_id)
    max_input_bytes = input_cap(quote) if max_input_bytes is None else max_input_bytes
    with tempfile.TemporaryDirectory(prefix="r184-assembly-") as work:
        staged = stage_archived(client, container, quote, project, work, max_input_bytes=max_input_bytes,
                                max_output_bytes=max_output_bytes)
        with assemble(quote, staged, max_input_bytes=max_input_bytes, max_output_bytes=max_output_bytes,
                      timeout_s=timeout_s) as out:
            data = out.path.read_bytes()
            _need(sha256(data).hexdigest() == out.sha256, "assembly_output_unverified")
            blob = container.get_blob_client(key)
            try:
                blob.upload_blob(data, overwrite=False, length=len(data), max_concurrency=1,
                                 content_settings=ContentSettings(content_type="video/mp4"),
                                 metadata={"sha256": out.sha256})
            except ResourceExistsError:
                pass                                   # verified below from the stored bytes, never trusted
            etag = _verify_stored(blob, len(data), out.sha256, "final_conflict")
            # v3 build H6: the receipt names the exact verified version; serve only under this ETag
            return {"blobKey": key, "blobEtag": etag, "sizeBytes": out.size_bytes, "sha256": out.sha256}
