"""R184 step 3j: Studio saves each approved shot's exact Fal request, then approves.

The lane worker sends exactly the bytes the owner approved: the ledger checks
``sha256(bytes) == the approved digest`` at ``mark_sending``, and the worker reads those bytes from
the payload table (``LvShotPayloads``: PartitionKey = lane, RowKey = item key) by key only. This
module is the only writer of those rows (Studio API identity) and the payload cleanup that
settlement runs.

Order, one approval:
1. Build each shot's payload once: canonical JSON (sorted keys, no spaces, UTF-8). Its sha256 is
   the shot digest the owner approves.
2. Write every payload row first, create-only. An existing row with identical content is a replay
   (fine); different content refuses the whole approval (``PayloadConflict``) before approve.
3. Only then the owner ``approve`` command through the writer. If it is refused or its outcome is
   unknown, the rows stay but can never be sent: the worker's work list comes from the ledger
   (``pending_items``), and an item that doesn't exist is never in it. Cleanup removes them.

Cleanup never deletes the row of an item that is admitted and unsent; every delete is conditional
on the ETag of the row it read, so a row rewritten in between is left alone.
"""

import base64
import hashlib
import json
import math
import time
from datetime import datetime, timedelta, timezone

LANES = ("one-clip", "long-video")
MAX_PAYLOAD_BYTES = 48 * 1024          # one Azure Table property is at most 64 KiB once base64-encoded
CLEANUP_MAX_ROWS = 500                  # one cleanup pass looks at no more than this many rows
CUTOFF_MARGIN = timedelta(minutes=10)   # clock skew allowance: the ledger refuses approve after cutoff
REPLAY = "replay"
CREATED = "created"


class PayloadConflict(Exception):
    """A row already exists for this item key with different content. Nothing is approved."""


class PayloadInvalid(ValueError):
    pass


def item_key(approval_id, index):
    """The ledger's item key for shot ``index`` of an approval (fal_capacity_ledger.approve)."""
    if type(index) is not int or not 0 <= index < 1000:
        raise PayloadInvalid("index")
    if type(approval_id) is not str or not approval_id or ":" in approval_id:
        raise PayloadInvalid("approval_id")
    return f"item:{approval_id}:{index:03d}"


def _no_floats_that_drift(value):
    if isinstance(value, float):
        if not math.isfinite(value):
            raise PayloadInvalid("non-finite number")
    elif isinstance(value, dict):
        for k, v in value.items():
            if type(k) is not str:
                raise PayloadInvalid("key")
            _no_floats_that_drift(v)
    elif isinstance(value, list):
        for v in value:
            _no_floats_that_drift(v)
    elif value is not None and type(value) not in (str, int, bool):
        raise PayloadInvalid("type")


def canonical_payload(body):
    """The exact Fal request body: canonical JSON bytes and their sha256 hex digest."""
    if type(body) is not dict or not body:
        raise PayloadInvalid("body")
    _no_floats_that_drift(body)
    data = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")
    if len(data) > MAX_PAYLOAD_BYTES:
        raise PayloadInvalid("too large")
    return data, hashlib.sha256(data).hexdigest()


def _utc(value):
    """The ledger's rule: an ISO time whose offset is exactly UTC."""
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise PayloadInvalid("time") from None
    if dt.utcoffset() != timedelta(0):
        raise PayloadInvalid("not UTC")
    return dt


class PayloadRows:
    """Create-only writer of payload rows (Studio API identity: add + read on this table only)."""

    def __init__(self, table, clock=lambda: datetime.now(timezone.utc)):
        self.table, self.clock = table, clock

    def put(self, lane, key, data, *, approval_id, cutoff):
        from azure.core.exceptions import ResourceExistsError
        if lane not in LANES:
            raise PayloadInvalid("lane")
        if type(data) is not bytes or not data or len(data) > MAX_PAYLOAD_BYTES:
            raise PayloadInvalid("payload")
        _utc(cutoff)
        digest = hashlib.sha256(data).hexdigest()
        entity = {"PartitionKey": lane, "RowKey": key, "payloadB64": base64.b64encode(data).decode(),
                  "digest": digest, "approvalId": approval_id, "cutoff": cutoff,
                  "createdAt": self.clock().isoformat()}
        try:
            self.table.create_entity(entity)
            return CREATED
        except ResourceExistsError:
            pass
        row = self.table.get_entity(partition_key=lane, row_key=key)
        same = all(row.get(f) == entity[f] for f in ("payloadB64", "digest", "approvalId", "cutoff"))
        if not same:
            raise PayloadConflict(key)
        return REPLAY


def stage_and_approve(rows, client, *, approval_id, lane, project, cutoff, shots, owner_headers,
                      fresh_render=None, quote_digest=None, endpoint=None, operation_id=None,
                      quote_expires_at=None, retry_waits=(), preflight=None):
    """``shots``: [{logicalShotId, shape, body}] in approval order; ``body`` is the Fal request.
    ``retry_waits`` (5.3): repeat the same approve, with its operation ID, only after RETRY (nothing
    was committed). An unknown outcome is never repeated here. ``preflight`` (5.3) runs right before
    every approve; if it raises, that approve is not sent.

    Writes every payload row (create-only) and only then sends the owner ``approve`` command with
    each shot's digest. Returns (outcome, digests). A PayloadConflict is raised before approve and
    nothing is approved. ``owner_headers`` must have been made for exactly these digests."""
    if lane not in LANES or not shots:
        raise PayloadInvalid("request")
    _utc(cutoff)                                        # before any row is written
    built = []
    for i, s in enumerate(shots):
        if set(s) - {"endpoint"} != {"logicalShotId", "shape", "body"} or ("endpoint" in s) != ("endpoint" in shots[0]):
            raise PayloadInvalid("shot")
        data, digest = canonical_payload(s["body"])
        built.append((item_key(approval_id, i), data, digest, s))
    for key, data, _, _ in built:                       # every row before the approval
        rows.put(lane, key, data, approval_id=approval_id, cutoff=cutoff)
    args = {"approval_id": approval_id, "lane": lane, "project": project, "cutoff": cutoff,
            "shots": [{"logicalShotId": s["logicalShotId"], "digest": d, "shape": s["shape"],
                       **({"endpoint": s["endpoint"]} if "endpoint" in s else {})} for _, _, d, s in built]}
    if fresh_render is not None:
        args["fresh_render"] = list(fresh_render)
    for name, value in (("quote_digest", quote_digest), ("endpoint", endpoint), ("operation_id", operation_id),
                        ("quote_expires_at", quote_expires_at)):
        if value is not None:                           # v3 (long video): bound into the confirm hash
            args[name] = value
    from ledger_client import RETRY

    def send():
        if preflight is not None:
            preflight()
        return client.command("approve", args, owner_headers=owner_headers)
    outcome = send()
    for wait in retry_waits if operation_id is not None else ():
        if outcome.kind != RETRY:
            break
        time.sleep(wait)
        outcome = send()
    return outcome, [d for _, _, d, _ in built]


# ----------------------------------------------------------------------------- cleanup (settlement)
KEEP = "keep"
DELETE = "delete"
UNKNOWN_KEEP = "unknown"


def _decide(client, row, now):
    """Read the ledger for one payload row. Only a committed, well-formed read can lead to a delete."""
    from ledger_client import COMMITTED, REFUSED
    key = row["RowKey"]
    item = client.read("item", {"key": key})
    if item.kind == COMMITTED:
        r = item.result
        if r.get("RowKey") != key or r.get("lane") != row["PartitionKey"]:
            return UNKNOWN_KEEP
        if r["state"] == "admitted" and r["sent"] is not True:
            return KEEP                                 # sendable: never removed
        if r["sent"] is True or r["state"] in ("released", "final", "unresolved"):
            return DELETE                               # will never be sent again
        return KEEP
    if item.kind == REFUSED and item.code == "not_found":
        # never created: the approval was refused or its outcome never committed. The ledger refuses
        # approve once the cutoff has passed, so after cutoff + margin, with no approval row, the
        # item can never be created any more.
        try:
            cutoff = _utc(row["cutoff"])
        except Exception:
            return UNKNOWN_KEEP
        if now <= cutoff + CUTOFF_MARGIN:
            return KEEP
        appr = client.read("approval", {"key": "approval:" + row.get("approvalId", "")})
        if appr.kind == REFUSED and appr.code == "not_found":
            return DELETE
        return KEEP if appr.kind == COMMITTED else UNKNOWN_KEEP
    return UNKNOWN_KEEP


def cleanup_payload_rows(table, client, lane, *, clock=lambda: datetime.now(timezone.utc),
                         max_rows=CLEANUP_MAX_ROWS):
    """Settlement's payload cleanup for one lane. Settle identity: read + delete on this table and
    the ledger Settle role. Returns counts. Every delete is ETag-conditional on the row it read."""
    from azure.core import MatchConditions
    from azure.core.exceptions import HttpResponseError, ResourceModifiedError, ResourceNotFoundError
    if lane not in LANES:
        raise PayloadInvalid("lane")
    out = {"deleted": 0, "kept": 0, "unknown": 0, "raced": 0}
    seen = 0
    for row in table.query_entities("PartitionKey eq @lane", parameters={"lane": lane}):
        if seen >= max_rows:
            break
        seen += 1
        decision = _decide(client, row, clock())
        if decision == KEEP:
            out["kept"] += 1
            continue
        if decision == UNKNOWN_KEEP:
            out["unknown"] += 1
            continue
        try:
            table.delete_entity(partition_key=lane, row_key=row["RowKey"], etag=row.metadata["etag"],
                                match_condition=MatchConditions.IfNotModified)
            out["deleted"] += 1
        except (ResourceModifiedError, ResourceNotFoundError):
            out["raced"] += 1
        except HttpResponseError as exc:
            if getattr(exc, "status_code", None) == 412:
                out["raced"] += 1
            else:
                raise
    return out
