"""R168.03/.04: dormant, atomic parent admission; never queues or calls a provider."""

from contextlib import contextmanager
import contextvars
from datetime import datetime, timedelta, timezone
from hmac import compare_digest
import json
import os
import re
from uuid import UUID, uuid4

from azure.core.exceptions import AzureError, ResourceNotFoundError

from deadline_send import DeadlineSend
from long_video_storage_names import BINDING_FIELD
from finance_controls import (
    AmbiguousCommit, FinanceConflict, FinanceDenied, PARTITION, audit, commit, create,
    load, replace, scope_key,
)
from long_video_plan import (
    PlanQuote, PlanRejected, QuoteLimits, _PRICING_VERSION, admit_quote, check_acknowledgment, film_document,
    make_quote, reference_document, restore_quote,
)
from paid_admission import available_cents, duration_key


# Azure Tables has a 64 KiB per-property string limit and a 1 MiB entity limit.
# ASCII 16 KiB chunks remain <64 KiB when stored as UTF-16, and 14 chunks leave
# headroom for entity/transaction encoding even when JSON escapes are repeated.
CHUNK = 16_384
MAX_CHUNKS = 14
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MAX_COUNTER = (1 << 31) - 1


class AdmissionRejected(Exception):
    """A fixed reason code, safe to expose. Never contains the plan or SDK text."""


def _id(value):
    try:
        if type(value) is str and (key := UUID(value)).int and str(key) == value:
            return value
    except ValueError:
        pass
    raise AdmissionRejected("invalid_quote_id")


def valid_digest(value):
    return type(value) is str and _DIGEST.fullmatch(value) is not None


def _matches(got, expected):
    return valid_digest(got) and valid_digest(expected) and compare_digest(got, expected)


def _counter(value, *, positive=False):
    if type(value) is not int or not int(positive) <= value <= _MAX_COUNTER:
        raise AdmissionRejected("reservation_unavailable")
    return value


def _instant(value):
    try:
        t = datetime.fromisoformat(value)
        if t.utcoffset() == timedelta(0) and t.isoformat() == value:
            return t
    except (ValueError, TypeError):
        pass
    raise AdmissionRejected("stored_quote_invalid")


def utc_now():
    return datetime.now(timezone.utc)


def _quote_key(quote_id):
    return "long-quote:" + _id(quote_id)


def _reservation_key(quote_id):
    # Deliberately not the prefix consumed by the one-clip settlement/release code.
    return "long-reservation:" + _id(quote_id)


def _quote_payload(quote):
    return json.dumps({
        **({"model_id": quote.model_id} if quote.model_id is not None else {}),
        "shared_brief": quote.shared_brief,
        "concurrency": quote.concurrency,
        **({"sound": quote.sound} if quote.sound is not None else {}),
        **({"sound_text": quote.sound_text, "payloads": list(quote.payloads)} if quote.payloads is not None else {}),
        "shots": [{"duration_s": item.duration_s, "prompt": item.prompt,
                   **({"references": [reference_document(r) for r in item.references]} if item.references else {})}
                  for item in quote.shots],
        **({"film": film_document(quote.film)} if quote.film is not None else {}),
    }, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def persist_quote(table, quote, *, storage_binding=None):
    """storage_binding: the pilot storage fingerprint to stamp (5.2.2), or None (5.2.1 row)."""
    if not isinstance(quote, PlanQuote):
        raise AdmissionRejected("stored_quote_invalid")
    if storage_binding is not None and not valid_digest(storage_binding):
        raise AdmissionRejected("stored_quote_invalid")
    payload = _quote_payload(quote)
    if len(payload) > CHUNK * MAX_CHUNKS:
        raise AdmissionRejected("stored_plan_too_large")
    parts = [payload[i:i + CHUNK] for i in range(0, len(payload), CHUNK)]
    row = {
        "PartitionKey": PARTITION, "RowKey": _quote_key(quote.quote_id), "schemaVersion": 1,
        "projectId": quote.project_id, "ownerId": quote.owner_id, "state": "quoted",
        "issuedAt": quote.issued_at.isoformat(), "expiresAt": quote.expires_at.isoformat(),
        "planDigest": quote.plan_digest, "quoteDigest": quote.quote_digest,
        "pricingVersion": quote.pricing_version,
        "shotCents": json.dumps([shot.estimated_cents for shot in quote.shots], separators=(",", ":")),
        "planChunks": len(parts), **{f"plan{i}": part for i, part in enumerate(parts)},
    }
    if storage_binding is not None:
        row[BINDING_FIELD] = storage_binding
    try:
        table.create_entity(entity=row, retry_total=0)
    except AzureError:
        raise AdmissionRejected("quote_storage_unavailable") from None


def _read_quote(table, project, owner, quote_id):
    key = _quote_key(quote_id)
    try:
        row = table.get_entity(partition_key=PARTITION, row_key=key)
    except ResourceNotFoundError:
        raise AdmissionRejected("quote_not_found") from None
    if (row.get("PartitionKey"), row.get("RowKey")) != (PARTITION, key):
        raise AdmissionRejected("stored_quote_invalid")
    if (row.get("projectId"), row.get("ownerId")) != (_id(project), _id(owner)):
        raise AdmissionRejected("quote_not_found")
    if (type(row.get("schemaVersion")) is not int or row["schemaVersion"] != 1
            or row.get("state") not in ("quoted", "reserved")
            or not getattr(row, "metadata", {}).get("etag")
            or not valid_digest(row.get("quoteDigest")) or not valid_digest(row.get("planDigest"))):
        raise AdmissionRejected("stored_quote_invalid")
    return row


# Release 5.2.2 (ChatGPT 1bd1ff2, M9): every read of a quote checks its storage
# stamp; nothing skips it. Each entry point (the API's ledger tables, each hosted
# role run) declares its own fingerprint once with storage_binding_scope(); every
# quote read inside, including status, Stop and internal re-reads, checks against
# it. With no scope declared the reader counts as legacy (None).
_ACTIVE_BINDING = contextvars.ContextVar("long_video_storage_binding", default=None)
_FROM_SCOPE = object()


@contextmanager
def storage_binding_scope(storage_binding):
    """Declare this process's pilot fingerprint (or None outside pilot mode)."""
    if storage_binding is not None and not valid_digest(storage_binding):
        raise AdmissionRejected("storage_binding_mismatch")
    # Restore by value, not by token: the export holds its tables open across
    # thread hops, so the exit may run in a different context than the entry.
    previous = _ACTIVE_BINDING.get()
    _ACTIVE_BINDING.set(storage_binding)
    try:
        yield
    finally:
        _ACTIVE_BINDING.set(previous)


def _check_storage_binding(row, storage_binding=_FROM_SCOPE):
    """Release 5.2.2 (ChatGPT ed2dfea, M7): in pilot mode the row must carry the
    reader's own storage fingerprint; a copy in another table or account holds.
    A stamped (pilot) row is also refused by a reader outside pilot mode
    (pre-review of 90773c4, L-a), so dropping the requirement cannot bypass it."""
    if storage_binding is _FROM_SCOPE:
        storage_binding = _ACTIVE_BINDING.get()
    if storage_binding is None:
        if BINDING_FIELD in row:
            raise AdmissionRejected("storage_binding_mismatch")
        return
    if row.get(BINDING_FIELD) != storage_binding:
        raise AdmissionRejected("storage_binding_mismatch")


def words_bound():
    """5.5 (R204), off unless "1": new HappyWan quotes hold their exact words and payloads in the digest."""
    return os.environ.get("STUDIO_QUOTE_WORDS_BOUND") == "1"


def admitted(quote, limits):
    """A stored quote may lead to paid work only while today's limits still allow it (``admit_quote``). The refusal is
    the one that lowered limits always gave, so no page or gateway sees a new answer."""
    try:
        return admit_quote(quote, limits, bound=words_bound())
    except PlanRejected:
        raise AdmissionRejected("quote_policy_or_snapshot_changed") from None


def _stored_expiry(row):
    try:
        return _instant(row.get("expiresAt"))
    except AdmissionRejected:
        raise PlanRejected("quote_clock_invalid") from None


def _frozen_snapshot(row, *, quote_id, project, owner):
    """The stored quote by its own frozen terms (R247). Reading only: see ``admitted`` for anything paid."""
    count = row.get("planChunks")
    if type(count) is not int or not 1 <= count <= MAX_CHUNKS:
        raise AdmissionRejected("stored_quote_invalid")
    parts = [row.get(f"plan{i}") for i in range(count)]
    if any(type(x) is not str or not x.isascii() or not 0 < len(x) <= CHUNK for x in parts):
        raise AdmissionRejected("stored_quote_invalid")
    serialized = "".join(parts)
    try:
        body = json.loads(serialized)
    except (ValueError, RecursionError):
        raise AdmissionRejected("stored_quote_invalid") from None
    try:
        # Legacy rows have neither price field. Their digest already committed to v1's
        # immutable terms. A partial price record never falls back to the legacy form.
        keys = row.keys() & {"pricingVersion", "shotCents"}
        if keys and len(keys) != 2:
            raise PlanRejected("quote_pricing_invalid")
        frozen = restore_quote(body, project_id=project, owner_id=owner,
                               quote_id=quote_id, now=_instant(row.get("issuedAt")),
                               expires_at=_stored_expiry(row),
                               pricing_version=row["pricingVersion"] if keys else _PRICING_VERSION)
        if keys and row["shotCents"] != json.dumps(
                [shot.estimated_cents for shot in frozen.shots], separators=(",", ":")):
            raise PlanRejected("quote_pricing_invalid")
    except (PlanRejected, OverflowError):
        raise AdmissionRejected("quote_policy_or_snapshot_changed") from None
    if (serialized != _quote_payload(frozen)
            or frozen.expires_at.isoformat() != row.get("expiresAt")
            or not _matches(frozen.plan_digest, row["planDigest"])
            or not _matches(frozen.quote_digest, row["quoteDigest"])):
        raise AdmissionRejected("quote_policy_or_snapshot_changed")
    return frozen


def _rebuild(row, *, quote_id, project, owner, limits, acknowledged_digest, clock):
    frozen = admitted(_frozen_snapshot(row, quote_id=quote_id, project=project, owner=owner), limits)
    try:
        check_acknowledgment(frozen, project_id=project, owner_id=owner,
                             quote_digest=acknowledged_digest, now=clock())
    except PlanRejected as error:
        raise AdmissionRejected(str(error)) from None
    return frozen


def _scoped_limit(table, key):
    row = load(table, key)
    if (row.get("PartitionKey"), row.get("RowKey")) != (PARTITION, key):
        raise AdmissionRejected("reservation_unavailable")
    return row


def _receipt_from_pair(table, row, quote_id):
    try:
        hold = _scoped_limit(table, _reservation_key(quote_id))
    except FinanceDenied:
        raise AdmissionRejected("reservation_unconfirmed") from None
    fields = ("projectId", "ownerId", "quoteDigest", "planDigest", "approvalId",
              "approvedAt", "reservedSeconds", "reservedCents", "reservationId", "shotCount")
    if (type(hold.get("schemaVersion")) is not int or hold["schemaVersion"] != 1
            or hold.get("state") != "reserved" or hold.get("currency") != "USD"
            or hold.get("kind") != "long-video-parent-v1" or hold.get("quoteId") != quote_id
            or hold.get("reservationId") != quote_id
            or any(type(hold.get(k)) is not type(row.get(k)) or hold.get(k) != row.get(k) for k in fields)):
        raise AdmissionRejected("reservation_unconfirmed")
    try:
        _id(hold.get("approvalId"))
        approved_at = _instant(hold.get("approvedAt"))
        if not _instant(row.get("issuedAt")) <= approved_at < _instant(row.get("expiresAt")):
            raise AdmissionRejected("reservation_unconfirmed")
        _counter(hold.get("reservedSeconds"), positive=True)
        _counter(hold.get("reservedCents"), positive=True)
        _counter(hold.get("shotCount"), positive=True)
    except AdmissionRejected:
        raise AdmissionRejected("reservation_unconfirmed") from None
    return {
        "state": "reserved", "quote_id": quote_id, "reservation_id": quote_id,
        "project_id": row["projectId"], "approved_at": hold["approvedAt"],
        "quote_digest": row["quoteDigest"], "shot_count": hold["shotCount"],
        "reserved_seconds": hold["reservedSeconds"], "reserved_cents": hold["reservedCents"],
        "currency": "USD", "submission_authorized": False,
    }


def read_status(table, *, project, owner, quote_id, storage_binding=_FROM_SCOPE):
    row = _read_quote(table, project, owner, quote_id)
    _check_storage_binding(row, storage_binding)
    if row["state"] == "quoted":
        return {"state": "quoted", "quote_id": quote_id, "submission_authorized": False}
    return _receipt_from_pair(table, row, quote_id)


def exact_reserved_snapshot(table, *, project, owner, quote_id, storage_binding=_FROM_SCOPE):
    """Rebuild immutable ordered plan using its proved historical hold.

    Internal only. Not evidence of present owner authority, a current permit,
    budget availability for replacement work, or a right to submit.
    """
    row = _read_quote(table, project, owner, quote_id)
    _check_storage_binding(row, storage_binding)
    if row["state"] != "reserved":
        raise AdmissionRejected("reservation_unconfirmed")
    receipt = _receipt_from_pair(table, row, quote_id)
    try:
        QuoteLimits(receipt["reserved_seconds"], receipt["shot_count"],     # a hold is never larger than a plan may be
                    receipt["shot_count"], receipt["reserved_cents"])
    except PlanRejected:
        raise AdmissionRejected("reservation_unconfirmed") from None
    plan = _frozen_snapshot(row, quote_id=quote_id, project=project, owner=owner)
    if ((plan.total_seconds, len(plan.shots), plan.estimated_cents)
            != (receipt["reserved_seconds"], receipt["shot_count"], receipt["reserved_cents"])):
        raise AdmissionRejected("reservation_unconfirmed")
    return plan



def approve(table, *, project, owner, quote_id, quote_digest, limits, reauthorize,
            clock=utc_now, guard_factory=DeadlineSend, quote_gate=None, storage_binding=_FROM_SCOPE):
    """One bounded write; exact status is read-only, including after a lost ACK."""
    row = _read_quote(table, project, owner, quote_id)
    _check_storage_binding(row, storage_binding)
    if not _matches(quote_digest, row["quoteDigest"]):
        raise AdmissionRejected("quote_binding_invalid")
    if row["state"] == "reserved":
        return _receipt_from_pair(table, row, quote_id)
    quote = _rebuild(row, quote_id=quote_id, project=project, owner=owner,
                     acknowledged_digest=quote_digest, limits=limits, clock=clock)
    if quote_gate is not None:
        quote_gate(quote)
    try:
        plimit = _scoped_limit(table, scope_key(project))
        glimit = _scoped_limit(table, scope_key())
        dlimit = _scoped_limit(table, duration_key(project))
        if min(available_cents(plimit), available_cents(glimit)) < quote.estimated_cents:
            raise AdmissionRejected("insufficient_budget")
    except FinanceDenied:
        raise AdmissionRejected("reservation_unavailable") from None
    ceiling = _counter(dlimit.get("ceilingSeconds"))
    used = _counter(dlimit.get("usedSeconds"))
    reserved = _counter(dlimit.get("reservedSeconds"))
    if used + reserved > ceiling:
        raise AdmissionRejected("reservation_unavailable")
    if ceiling - used - reserved < quote.total_seconds:
        raise AdmissionRejected("insufficient_paid_seconds")

    # Membership is in a separate Table partition. Recheck before committing,
    # and require the eventual dispatcher to recheck it again before any send.
    reauthorize()
    if quote_gate is not None:
        quote_gate(quote)
    stamp = clock()
    try:
        check_acknowledgment(quote, project_id=project, owner_id=owner,
                             quote_digest=quote_digest, now=stamp)
    except PlanRejected as error:
        raise AdmissionRejected(str(error)) from None
    ack_id = str(uuid4())
    proof = {
        "projectId": project, "ownerId": owner, "state": "reserved", "quoteDigest": quote.quote_digest,
        "planDigest": quote.plan_digest, "approvalId": ack_id, "approvedAt": stamp.isoformat(),
        "reservationId": quote_id, "reservedSeconds": quote.total_seconds,
        "reservedCents": quote.estimated_cents, "shotCount": len(quote.shots),
    }
    hold = {
        "PartitionKey": PARTITION, "RowKey": _reservation_key(quote_id), "schemaVersion": 1,
        "kind": "long-video-parent-v1", "currency": "USD", "quoteId": quote_id, **proof,
        "settledPositions": "0" * 64, "verifiedCents": 0, "billedSeconds": 0,
    }
    try:
        commit(table, [
            replace(row, **proof),
            replace(plimit, reservedCents=plimit["reservedCents"] + quote.estimated_cents),
            replace(glimit, reservedCents=glimit["reservedCents"] + quote.estimated_cents),
            replace(dlimit, reservedSeconds=reserved + quote.total_seconds),
            create(hold),
            create(audit("long_video_parent_reserved", op_id=ack_id, projectId=project,
                         quoteId=quote_id, amountCents=quote.estimated_cents,
                         durationSeconds=quote.total_seconds)),
        ], op_id=ack_id, send_guard=guard_factory(quote.expires_at, clock=clock))
    except AmbiguousCommit:
        raise AdmissionRejected("reservation_unconfirmed") from None
    except FinanceConflict:
        # Never resend. Permit an exact read-back of a simultaneous identical
        # approval (including after expiry); unrelated limit contention is 409.
        current = _read_quote(table, project, owner, quote_id)
        _check_storage_binding(current, storage_binding)    # every quote read (pre-review of 4f13b35)
        if current["state"] == "reserved" and _matches(quote_digest, current["quoteDigest"]):
            return _receipt_from_pair(table, current, quote_id)
        raise AdmissionRejected("reservation_contention") from None
    except FinanceDenied:
        raise AdmissionRejected("reservation_unavailable") from None
    return _receipt_from_pair(table, {**dict(row), **proof}, quote_id)
