"""R184 protocol v3 §§1, 9 (3k rev 2 §1, adopter decision 12-18): Studio's long-video approve, cancel
and preview in R184 mode. No 5.2.2 reservation is made or released (legacy holds are removed in R184
mode); the ledger's approval is the only admission.

IDs: approval_id = quote_id; logicalShotId = "<quote_id>:<position:03d>"; item key
item:<quote_id>:<position-1:03d>. Payload bytes: canonical_payload(one_clip_body(compose_prompt(quote, p),
duration)) from the stored, digest-checked 5.2.2 quote. The confirm hash binds the quote digest, every
payload digest, the endpoint, the cutoff and the maximum charge; any change gives a new preview.
"""
from datetime import timedelta

from ledger_client import COMMITTED, REFUSED, UNKNOWN
from ledger_payload_rows import CUTOFF_MARGIN, canonical_payload, stage_and_approve

LANE = "long-video"
APPROVAL_WINDOW = timedelta(hours=6)       # cutoff = issue time of the approval + this window


QUOTE_LIFETIME = timedelta(minutes=10)     # long_video_plan quotes


class StudioHeld(Exception):
    """A fixed code for the route to return."""


def shape_for(duration_s, model="wan26-720p"):
    """The ledger shape name for a pilot shot; the writer's LEDGER_SHAPES must define it."""
    return f"{model}-{int(duration_s)}s"


REFERENCE_MODEL = "happywan-ref-720p"      # the shape family of HappyWan shots that have reference images


def shot_body(model, text, duration_s, references=()):
    """The exact Fal body for one shot of a quote's model (None = the first quotes, Wan 2.6)."""
    from fal_provider import happywan_body, happywan_reference_body, one_clip_body
    from long_video_plan import HAPPYWAN
    if references:
        if model != HAPPYWAN:
            raise ValueError("model")
        return happywan_reference_body(text, duration_s, [r.url for r in references])
    if model == HAPPYWAN:
        return happywan_body(text, duration_s)
    if model in (None, "wan26-720p"):
        return one_clip_body(text, duration_s)
    raise ValueError("model")


def happywan_shapes(origin=None):
    """The HappyWan LEDGER_SHAPES, from the exact body Studio sends. ``duration`` is a price field with
    one allowed value, so Fal's own estimate is for the real length and no other length can be sent.
    ``origin``: Studio's exact public address, the only one a reference image may come from; without it there are
    no reference shapes, so such a shot cannot be approved."""
    from duration_policy import HAPPYWAN_OFFERED, HAPPYWAN_READABLE
    from fal_provider import MAX_REFERENCE_IMAGES, happywan_reference_body
    from long_video_plan import FAL_HAPPYWAN_ENDPOINT, FAL_HAPPYWAN_REFERENCE_ENDPOINT, HAPPYWAN
    shapes = {}
    for d in HAPPYWAN_READABLE:                      # 15 stays defined for records that name it; no quote offers it
        body = shot_body(HAPPYWAN, "x", d)
        allowed = {k: ("boolean" if type(v) is bool else "string") for k, v in body.items()}
        allowed["duration"] = {"type": "integer", "min": d, "max": d}
        shapes[shape_for(d, HAPPYWAN)] = {
            "endpoint": FAL_HAPPYWAN_ENDPOINT, "units": d, "unit": "second",
            "billing": {k: body[k] for k in ("duration", "resolution", "aspect_ratio")}, "allowed": allowed}
        if d not in HAPPYWAN_OFFERED or origin is None:
            continue
        body = happywan_reference_body("x", d, ["https://x/fal-reference/x"])
        shapes[shape_for(d, REFERENCE_MODEL)] = {
            "endpoint": FAL_HAPPYWAN_REFERENCE_ENDPOINT, "units": d, "unit": "second",
            "billing": {k: body[k] for k in ("duration", "resolution", "aspect_ratio")},
            "allowed": {**allowed, "reference_image_urls": {"type": "reference_urls", "min": 1, "max": MAX_REFERENCE_IMAGES,
                                                         "origin": origin}}}
    return shapes


def pilot_shapes(endpoint="wan/v2.6/text-to-video"):
    """LEDGER_SHAPES for the pilot, generated from the exact body Studio sends (one_clip_body), so the
    writer's payload check and the sender can never disagree (e2e finding 12-18: a hand-written
    ``allowed`` list refused the real body with payload_unknown_field). Deploy this output verbatim."""
    from duration_policy import STUDIO_DURATIONS
    from fal_provider import one_clip_body
    shapes = {}
    for d in STUDIO_DURATIONS:
        body = one_clip_body("x", d)
        allowed = {k: ("boolean" if type(v) is bool else "string") for k, v in body.items()}
        billing = {k: body[k] for k in ("duration", "resolution", "aspect_ratio")}
        shapes[shape_for(d)] = {"endpoint": endpoint, "units": d, "unit": "second", "billing": billing,
                                "allowed": allowed}
    return shapes


def ledger_shots(quote):
    model = getattr(quote, "model_id", None)
    shots = []
    for position, shot in enumerate(quote.shots, 1):
        try:
            body = shot_body(model, quote.provider_text(shot), shot.duration_s, shot.references)
        except ValueError:
            raise StudioHeld("shot_prompt_exceeds_profile") from None
        shots.append({"logicalShotId": f"{quote.quote_id}:{position:03d}",
                      "shape": shape_for(shot.duration_s, REFERENCE_MODEL if shot.references else model or "wan26-720p"),
                      **({"endpoint": quote.shot_endpoint(shot)} if quote.per_shot else {}), "body": body})
    return shots


def _wire(quote, shots, cutoff):
    return {"approval_id": quote.quote_id, "lane": LANE, "project": quote.project_id, "cutoff": cutoff,
            "shots": [{"logicalShotId": s["logicalShotId"], "digest": canonical_payload(s["body"])[1],
                       "shape": s["shape"], **({"endpoint": s["endpoint"]} if quote.per_shot else {})} for s in shots],
            "quote_digest": quote.quote_digest, **({} if quote.per_shot else {"endpoint": quote.model_endpoint}),
            "quote_expires_at": quote.expires_at.isoformat()}


def cutoff_for(quote, now):
    """The quote must still be valid when it is previewed and approved (5.2.2 quotes live 10 min);
    the ledger's send cutoff is its own window from now, not the quote's expiry (12-19 e2e finding:
    deriving it from the 10-minute quote expiry minus the 10-minute cleanup margin refused every
    real quote).

    5.3: the same instant for every review of one quote (never later than now + APPROVAL_WINDOW). The
    saved shot requests carry it, so a build that was refused can be tried again on the same quote."""
    if quote.expires_at <= now:
        raise StudioHeld("quote_expired")
    return min(quote.expires_at + APPROVAL_WINDOW - QUOTE_LIFETIME, now + APPROVAL_WINDOW).isoformat()


def preview(client, quote, now):
    """What Scott confirms. 5.3: this also registers the quote as the one that may be built (``prepare_build``). Returns {objects, values, confirm, cutoff}: the frontend sends ``confirm``
    and ``cutoff`` back unchanged with its Ledger.Owner token."""
    cutoff = cutoff_for(quote, now)
    got = client.read("approve_preview", _wire(quote, ledger_shots(quote), cutoff))
    if got.kind == REFUSED:
        raise StudioHeld(got.code or "refused")
    if got.kind != COMMITTED:
        raise StudioHeld("ledger_unavailable")
    values = got.result["values"]
    if "prices" in values and values["maxChargeNano"] != str(quote.estimated_cents * NANO_PER_CENT):
        # R248: the quote's own price was checked against today's spending limit; what the ledger would hold has to be the same
        raise StudioHeld("confirm_mismatch")
    # acknowledged first: Build is offered only after this. The maximum lets the account summary say if it fits.
    _register(client, "prepare_build", quote, max_charge_nano=values["maxChargeNano"])
    return {**got.result, "cutoff": cutoff}


NANO_PER_CENT = 10_000_000
APPROVE_RETRY_SECONDS = (0.3, 0.7, 1.5)     # 5.3: only after "nothing was written", same operation ID


def operation_id(quote_id, confirm):
    """Stable across retries of the same confirmation (3k rev 2 §1 step 4)."""
    return "approve:" + quote_id + ":" + confirm[:16]


def approve(rows, client, quote, *, cutoff, confirm, owner_token, container=None, images=None, last=lambda: None):
    """Stage every payload row, then the owner approve. A redo's reused clips (in ``container``) are checked
    again right before it, against the pins the owner approved: nothing is held for a video that could not be joined. Unknown -> read back ``op`` by the same
    operation ID; never a refusal and never retried with a new token. ``last`` (5.5) comes after everything else, right before the
    request; it may raise StudioHeld. Returns a status word."""
    shots = ledger_shots(quote)
    wire = _wire(quote, shots, cutoff)
    op = operation_id(quote.quote_id, confirm)
    done = open_build(client, quote)
    if done is not None:
        return done
    from ledger_payload_rows import PayloadConflict
    try:
        outcome, _ = stage_and_approve(
            rows, client, approval_id=wire["approval_id"], lane=LANE, project=wire["project"], cutoff=cutoff,
            shots=shots,
            owner_headers={"X-Ledger-Owner-Token": owner_token, "X-Ledger-Confirm": confirm},
            quote_digest=wire["quote_digest"], endpoint=wire.get("endpoint"), operation_id=op,
            quote_expires_at=wire["quote_expires_at"], retry_waits=APPROVE_RETRY_SECONDS,
            preflight=lambda: (check_reused(client, container, quote), check_references(rows, images, quote), last()))
    except StudioHeld as held:                       # a reused clip or a reference image: no approve was sent
        return _refused(client, quote.quote_id, str(held))
    except PayloadConflict:                          # another review's cutoff: nothing was approved here
        return _refused(client, quote.quote_id, "confirm_mismatch")
    if outcome.kind == COMMITTED:
        return {"state": "approved", "approval_id": quote.quote_id}
    if outcome.kind == REFUSED:
        return _refused(client, quote.quote_id, outcome.code or "refused")
    return read_back(client, quote.quote_id, confirm)


def last_send(quote):
    """The latest send limit this quote can get (``cutoff_for``)."""
    return quote.expires_at + APPROVAL_WINDOW - QUOTE_LIFETIME


def check_references(rows, images, quote):
    """5.4: every reference image is still the stored version the quote names, under its own grant."""
    if not any(s.references for s in quote.shots):
        return
    from reference_images import ReferenceRefused, check_quote
    if images is None:
        raise StudioHeld("reference_images_off")
    try:
        check_quote(rows.table, images, quote, last_send(quote))
    except ReferenceRefused as refused:
        code = str(refused)
        raise StudioHeld("ledger_unavailable" if code == "unavailable" else "reference_image_changed") from None


def open_build(client, quote):
    """5.3: put this Build on the ledger's record before asking for its approval. None: recorded, go on. An
    approval that already exists for this quote is answered as approved (pressing Build twice approves once); one that was
    stopped is not.
    Anything unclear stops here: no approval was asked for, and the record decides (``decline_build``)."""
    try:
        _register(client, "open_build", quote)
    except StudioHeld as held:
        if str(held) == "approval_exists":
            got = client.read("approval", {"key": "approval:" + quote.quote_id})
            if got.kind == COMMITTED and got.result.get("quoteDigest") == quote.quote_digest and got.result.get("state") != "cancelled":
                return {"state": "approved", "approval_id": quote.quote_id}
        raise
    return None


def approved_before(client, quote):
    """5.5 (R204): with bound quotes switched on, Build pressed again on an older quote that was already approved still gets
    its answer; that video is finished under its own terms. Reads only. None: nothing was approved, the refusal stands."""
    got = client.read("approval", {"key": "approval:" + quote.quote_id})
    if got.kind == COMMITTED:
        same = got.result.get("quoteDigest") == quote.quote_digest and got.result.get("state") != "cancelled"
        return {"state": "approved", "approval_id": quote.quote_id} if same else None
    if got.kind == REFUSED and got.code == "not_found":
        return None
    raise StudioHeld("ledger_unavailable")


def _register(client, command, quote, **shown):
    """Idempotent, and it holds nothing. Returns only once the ledger has said it is on record."""
    import time
    from hashlib import sha256
    from ledger_client import RETRY
    args = {"approval_id": quote.quote_id, "project": quote.project_id, "quote_digest": quote.quote_digest,
            "owner_ref": sha256(quote.owner_id.encode()).hexdigest(), "quote_expires_at": quote.expires_at.isoformat(), **shown}
    for wait in APPROVE_RETRY_SECONDS + (None,):
        o = client.command(command, args)
        if o.kind not in (RETRY, UNKNOWN) or wait is None:
            break
        time.sleep(wait)
    if o.kind == REFUSED:
        raise StudioHeld(o.code or "refused")
    if o.kind != COMMITTED:
        raise StudioHeld("ledger_unavailable")


def _refused(client, quote_id, code):
    """The ledger refused the approval. Another request for the same quote could still be on its way, so the
    refusal is made final under the account ETag before the owner is told that nothing was approved."""
    o = client.command("decline_build", {"approval_id": quote_id})
    if o.kind == COMMITTED and o.result["state"] == "approved":
        return {"state": "approved", "approval_id": quote_id}
    raise StudioHeld(code)


def close_if_never_approved(client, quote_id):
    """5.5 (R220, review V12): this plan can never be approved any more, or it was. The ledger decides both in one step
    (``decline_build``, unchanged since 5.3): its lasting row and every approval need the same version of the account, so only one of the two
    can win, and an approval that arrives later is refused by that row. True: closed for good, and it was never approved. False: it
    was approved, now or long ago, and nothing of it was touched. Anything unclear is StudioHeld: then nothing may be released.
    ``cancel`` is something else: it also stops a plan that was approved."""
    import time
    from ledger_client import RETRY
    for wait in APPROVE_RETRY_SECONDS + (None,):                      # asking again changes nothing: the first answer stays
        o = client.command("decline_build", {"approval_id": quote_id})
        if o.kind not in (RETRY, UNKNOWN) or wait is None:
            break
        time.sleep(wait)
    state = o.result.get("state") if o.kind == COMMITTED and type(o.result) is dict else None
    if state not in ("not_approved", "stopped", "approved"):          # stopped: a Stop that came before any approval left the same lasting row
        raise StudioHeld("ledger_unavailable")
    return state != "approved"


def read_back(client, quote_id, confirm):
    got = client.read("op", {"operation_id": operation_id(quote_id, confirm)})
    if got.kind == COMMITTED:
        return {"state": "approved", "approval_id": quote_id}
    if got.kind == REFUSED and got.code == "not_found":
        return {"state": "approval_pending_confirmation", "approval_id": quote_id}
    return {"state": "approval_pending_confirmation", "approval_id": quote_id}


def cancel(client, quote_id, *, attempts=5):
    """Ledger first (3k rev 2 §1): retried until ``read approval`` shows cancelled. A missing approval
    is tombstoned, so a late approve is refused. Returns a status word; never touches a reservation."""
    for _ in range(attempts):
        o = client.command("cancel", {"approval_id": quote_id})
        if o.kind == REFUSED and o.code not in (None, "conflict"):
            raise StudioHeld(o.code)
        got = client.read("approval", {"key": "approval:" + quote_id})
        if got.kind == COMMITTED and got.result.get("state") == "cancelled":
            return {"state": "cancelled", "approval_id": quote_id}
        if got.kind == COMMITTED and got.result.get("state") in ("complete", "reconciled"):
            return {"state": got.result["state"], "approval_id": quote_id}
    return {"state": "cancel_pending_confirmation", "approval_id": quote_id}


# ---------------------------------------------------------------- owner download (12-26, P12a finding)
FINAL_STATES = ("complete", "reconciled")
FINAL_RECEIPTS_ENV = "R184_FINAL_RECEIPTS"
_RECEIPT_KEYS = {"projectId", "blobKey", "blobEtag", "sizeBytes", "sha256"}
_READ_CHUNK = 2 * 1024 * 1024


def final_receipt(env, project_id, quote_id):
    """The adopter's own assembly receipt for this quote, held OUTSIDE the video container in the API's
    deployed settings: {quote ID: {projectId, blobKey, blobEtag, sizeBytes, sha256}}. It is copied from
    the adopter run's report (which it prints after hashing the stored bytes), never from the current
    blob, and changes only with an approved deployment. No receipt means not downloadable."""
    import json
    import re

    def pairs(items):
        if len({k for k, _ in items}) != len(items):
            raise ValueError("duplicate")
        return dict(items)
    raw = env.get(FINAL_RECEIPTS_ENV)
    if raw is None:
        raise StudioHeld("export_unavailable")
    try:
        table = json.loads(raw, object_pairs_hook=pairs)
    except (ValueError, TypeError):
        raise StudioHeld("export_receipts_invalid") from None
    if type(table) is not dict:
        raise StudioHeld("export_receipts_invalid")
    if quote_id not in table:
        raise StudioHeld("export_unavailable")
    r = table[quote_id]
    if (type(r) is not dict or set(r) != _RECEIPT_KEYS or type(r["sizeBytes"]) is not int or r["sizeBytes"] <= 0
            or type(r["sha256"]) is not str or not re.fullmatch(r"[0-9a-f]{64}", r["sha256"])
            or type(r["blobEtag"]) is not str or not re.fullmatch(r'"[!#-~]{1,100}"', r["blobEtag"])
            or r["projectId"] != project_id
            or r["blobKey"] != f"long-videos/{project_id}/{quote_id}/final.mp4"):
        raise StudioHeld("export_receipts_invalid")
    return r


def redo_film(client, container, base, replaced, *, silent):
    """5.3: the film of a redo of ``base`` (a finished video of this owner): new shots at ``replaced``
    positions, and every other place pinned to the clip the base used. A clip the base itself reused keeps the
    pin that was approved with it; a changed receipt is refused, never adopted."""
    a = client.read("approval", {"key": "approval:" + base.quote_id})
    if a.kind != COMMITTED:
        raise StudioHeld("redo_base_unavailable" if a.kind == REFUSED else "ledger_unavailable")
    if a.result.get("state") not in FINAL_STATES or a.result.get("quoteDigest") != base.quote_digest \
            or a.result.get("project") != base.project_id:
        raise StudioHeld("redo_base_unavailable")
    slots, new = [], 0
    for position, slot in enumerate(base.film_slots, 1):
        if position in replaced:
            new += 1
            slots.append(new)
            continue
        source, at = (base.quote_id, slot.shot) if slot.shot is not None else (slot.quote_id, slot.position)
        r = _saved_clip(client, container, base.project_id, source, at, pin=slot if slot.shot is None else None)
        slots.append({"quote_id": source, "position": at, "bind_id": r["bindId"], "blob_etag": r["blobEtag"],
                      "size_bytes": r["sizeBytes"], "sha256": r["sha256"], "duration_s": slot.duration_s})
    return {"base_quote_id": base.quote_id, "silent": silent, "slots": slots}


def check_reused(client, container, quote):
    """Every clip this quote reuses is still exactly the one it was approved with, by the ledger's receipt and
    by the stored file. Reads only; the quote is never changed. A plan with no reused clip needs nothing."""
    pins = [s for s in quote.film_slots if s.shot is None]
    if pins and container is None:
        raise StudioHeld("redo_base_unavailable")
    for source in sorted({p.quote_id for p in pins}):
        a = client.read("approval", {"key": "approval:" + source})
        if a.kind != COMMITTED:
            raise StudioHeld("redo_base_unavailable" if a.kind == REFUSED else "ledger_unavailable")
        if a.result.get("state") not in FINAL_STATES or a.result.get("project") != quote.project_id:
            raise StudioHeld("redo_base_unavailable")
    for p in pins:
        _saved_clip(client, container, quote.project_id, p.quote_id, p.position, pin=p)


def _saved_clip(client, container, project, source, at, *, pin):
    """The archive receipt of one saved clip, or StudioHeld: it must equal ``pin`` when there is one, and the
    file must be stored under exactly its path, ETag and size. (Its bytes are hashed when the video is joined.)"""
    from azure.core.exceptions import AzureError, ResourceNotFoundError
    r = client.read("archive", {"item_key": f"item:{source}:{at - 1:03d}"})
    if r.kind != COMMITTED:
        raise StudioHeld("redo_base_unavailable" if r.kind == REFUSED else "ledger_unavailable")
    rec = r.result
    key = f"long-videos/{project}/{source}/shots/{at:03d}/{rec['bindId']}.mp4"
    if rec["blobKey"] != key or (pin is not None and (rec["bindId"], rec["blobEtag"], rec["sizeBytes"], rec["sha256"])
                                 != (pin.bind_id, pin.blob_etag, pin.size_bytes, pin.sha256)):
        raise StudioHeld("redo_base_unavailable")
    try:
        props = container.get_blob_client(key).get_blob_properties()
    except ResourceNotFoundError:
        raise StudioHeld("redo_base_unavailable") from None
    except AzureError:
        raise StudioHeld("ledger_unavailable") from None
    if (props.get("etag"), props.get("size")) != (rec["blobEtag"], rec["sizeBytes"]):
        raise StudioHeld("redo_base_unavailable")
    return rec


def legacy_receipt(env, project_id, quote_id):
    """A pre-5.3 receipt from the API's settings for this quote, or None. Never raises: a missing or
    invalid setting must not hide builds; ``final_receipt`` still refuses it for playback."""
    try:
        return final_receipt(env, project_id, quote_id)
    except StudioHeld:
        return None


def delivery_receipt(client, env, project_id, quote_id):
    return delivery(client, env, project_id, quote_id)[0]


def delivery(client, env, project_id, quote_id):
    """(receipt, when the ledger recorded the finished file; None for a video published before 5.3).
    5.3: the receipt to serve a final video under. The ledger's write-once ``final`` row, recorded by
    the adopter, comes first; the settings table is only for videos published before 5.3. The ledger being
    unreadable is never treated as "no receipt"."""
    got = client.read("final", {"approval_id": quote_id})
    if got.kind == COMMITTED:
        r = got.result
        if (r["approvalId"] != quote_id or r["project"] != project_id
                or r["blobKey"] != f"long-videos/{project_id}/{quote_id}/final.mp4"):
            raise StudioHeld("export_publication_unverified")
        return {k: r[k] for k in ("blobKey", "blobEtag", "sizeBytes", "sha256")}, r.get("committedAt") or ""      # a missing date is not "before 5.3"
    if got.kind != REFUSED or got.code != "not_found":
        raise StudioHeld("ledger_unavailable")
    return final_receipt(env, project_id, quote_id), None


def verified_final(client, container, quote, receipt, *, max_bytes):
    """The delivery receipt for an R184 final.mp4, or StudioHeld. Read-only. The proof is:
    - the approval is this quote's (project and quote digest) and closed as complete or reconciled;
    - every shot of the quote has the ledger's archive record, under this plan's own path;
    - ``receipt`` (``final_receipt``: the adopter's own, kept outside the container) names the exact
      version, size and digest. The stored blob must BE that version, and all its bytes, read under
      that ETag, must hash to that digest. Nothing the blob says about itself is trusted, so a
      replaced final is refused even when its own metadata agrees with its new bytes.
    The caller has already proved the project owner (``_r184_quote``)."""
    import hashlib

    from azure.core import MatchConditions
    from azure.core.exceptions import ResourceModifiedError, ResourceNotFoundError
    from long_video_delivery import PublishedVideo

    def record(kind, body):
        got = client.read(kind, body)
        if got.kind == REFUSED and got.code == "not_found":
            raise StudioHeld("export_unavailable")
        if got.kind != COMMITTED or type(got.result) is not dict:
            raise StudioHeld("ledger_unavailable")
        return got.result

    approval = record("approval", {"key": "approval:" + quote.quote_id})
    if approval.get("project") != quote.project_id or approval.get("quoteDigest") != quote.quote_digest:
        raise StudioHeld("export_publication_unverified")
    if approval.get("state") not in FINAL_STATES:
        raise StudioHeld("export_unavailable")
    root = f"long-videos/{quote.project_id}/{quote.quote_id}/"
    for position in range(1, len(quote.shots) + 1):
        item = f"item:{quote.quote_id}:{position - 1:03d}"
        shot = record("archive", {"item_key": item})
        if shot.get("item") != item or shot.get("blobKey") != f"{root}shots/{position:03d}/{shot.get('bindId')}.mp4":
            raise StudioHeld("export_publication_unverified")
    for slot in quote.film_slots:          # 5.3 redo: the reused clips' receipts, unchanged
        if slot.shot is None:
            clip = record("archive", {"item_key": f"item:{slot.quote_id}:{slot.position - 1:03d}"})
            if (clip.get("bindId"), clip.get("sha256"), clip.get("sizeBytes"), clip.get("blobEtag")) \
                    != (slot.bind_id, slot.sha256, slot.size_bytes, slot.blob_etag):
                raise StudioHeld("export_publication_unverified")
    if receipt["blobKey"] != root + "final.mp4":
        raise StudioHeld("export_publication_unverified")
    size, etag, digest = receipt["sizeBytes"], receipt["blobEtag"], receipt["sha256"]
    if size > max_bytes:
        raise StudioHeld("export_exceeds_delivery_cap")
    blob = container.get_blob_client(receipt["blobKey"])
    try:
        props = blob.get_blob_properties()
    except ResourceNotFoundError:
        raise StudioHeld("export_unavailable") from None
    if props.get("etag") != etag or props.get("size") != size:
        raise StudioHeld("export_publication_unverified")
    seen, offset = hashlib.sha256(), 0
    try:
        while offset < size:
            take = min(_READ_CHUNK, size - offset)
            part = blob.download_blob(offset=offset, length=take, etag=etag, max_concurrency=1,
                                      match_condition=MatchConditions.IfNotModified).readall()
            if type(part) is not bytes or len(part) != take:
                raise StudioHeld("export_publication_unverified")
            seen.update(part)
            offset += take
    except ResourceModifiedError:
        raise StudioHeld("export_publication_unverified") from None
    if seen.hexdigest() != digest:
        raise StudioHeld("export_publication_unverified")
    return PublishedVideo(quote.project_id, quote.owner_id, quote.quote_id, size, digest, etag)


__all__ = ["StudioHeld", "final_receipt", "legacy_receipt", "redo_film", "check_reused", "delivery", "delivery_receipt", "verified_final", "preview", "approve", "read_back", "cancel", "close_if_never_approved", "ledger_shots", "operation_id", "UNKNOWN"]
