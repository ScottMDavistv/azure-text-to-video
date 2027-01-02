"""R184 step 3: the collector's publish path (protocol §4 collector_start / publish_evidence).

Protocol v2 (steps 3h5-3h6): a run first takes a writer-issued claim by compare-and-increment
(collector_claim_status, then its final state-row ownership proof, then collector_claim {expected};
the takeover commit); collector_start and publish_evidence must carry exactly that ACTIVE claim,
checked inside the same transaction (claim_superseded otherwise). Before every retry of a batch the caller
re-proves ownership (``before_retry``), so a replaced run stops even before the writer refuses it.

- Batches of at most MAX_EVIDENCE_ROWS (20) rows AND at most MAX_BATCH_BYTES of serialized request
  body (below the writer's 256 KiB limit), split in order; a single row that cannot fit halts
  before anything is sent. Batches are published strictly in order.
- A batch with any fault was rejected WHOLE (recorded 0) and latched both stops: the collector halts
  at that batch and never advances its generation or cursor past it.
- An unknown outcome (timeout, 5xx, gateway error, malformed 200) is resolved by sending the SAME
  batch again: evidence keys are create-only, so an exact replay is skipped by the ledger.
- epoch_stale (or any other refusal) halts: the collector restarts with a fresh collector_start.
Returns how many rows the ledger acknowledged as newly recorded; this is progress, the ledger rows
are the record.
"""
import json

from ledger_client import COMMITTED, LIMITS, REFUSED, RETRY

MAX_TRIES_PER_BATCH = 5
MAX_BATCH_BYTES = LIMITS["maxBodyBytes"] - 4096          # headroom for the envelope and epoch digits


class CollectorHalt(RuntimeError):
    def __init__(self, reason, *, batch_index, faults=None, code=None):
        super().__init__(reason)
        self.batch_index, self.faults, self.code = batch_index, list(faults or []), code


CLAIM_TRIES = 3


def take_claim(client, prove_ownership):
    """Step 3h6: compare-and-increment. Read the active claim, THEN prove state-row ownership (the
    final check), THEN collector_claim {expected}. A definitive claim_changed means another
    request got there first - possibly a replaced run's, which can do nothing more (it lost the
    state row) - so re-read and retry, a bounded number of times; so does a 409 concurrent_update
    (the writer's own retries ran out; nothing committed). Any unknown outcome - including a 200
    whose claim is not expected + 1 (receipt_mismatch, step 3h7) - halts: it
    is never retried blind and never refreshes the expectation without a new read and a new
    ownership proof."""
    for _ in range(CLAIM_TRIES):
        current = client.command("collector_claim_status")
        if current.kind != COMMITTED:
            raise CollectorHalt("collector_claim_status not confirmed", batch_index=-1,
                                code=current.code or current.kind)
        prove_ownership()                                   # raises if this run no longer owns the row
        o = client.command("collector_claim", {"expected": current.result["claim"]})
        if o.kind == COMMITTED:
            return o.result["claim"]
        if o.kind == REFUSED and o.code == "claim_changed":
            continue
        if o.kind == RETRY and o.status == 409:
            continue        # step-3h7 Low: 409 concurrent_update committed nothing; definitive, so retry
        # not replayable: a lost reply may have issued a claim; the next run reads and claims again
        raise CollectorHalt("collector_claim not confirmed", batch_index=-1, code=o.code or o.kind)
    raise CollectorHalt("collector claim contended", batch_index=-1, code="claim_changed")


def start(client, claim):
    o = client.command("collector_start", {"claim": claim})
    if o.kind != COMMITTED:
        # not replayable: a lost reply may have started epoch N+1; the next start issues a newer one
        raise CollectorHalt("collector_start not confirmed", batch_index=-1, code=o.code or o.kind)
    return o.result["epoch"]


def _wire_bytes(epoch, rows):
    return len(json.dumps({"epoch": epoch, "rows": rows}, separators=(",", ":")).encode())


def batches(rows, size=None, epoch=0, max_bytes=None):
    """Split in order by row count and by serialized bytes. A row that alone does not fit raises
    CollectorHalt before any batch is sent."""
    size = size or LIMITS["maxEvidenceRows"]
    max_bytes = max_bytes or MAX_BATCH_BYTES
    if not 1 <= size <= LIMITS["maxEvidenceRows"]:
        raise ValueError("batch size")
    out, cur = [], []
    for index, row in enumerate(rows):
        if _wire_bytes(epoch, [row]) > max_bytes:
            raise CollectorHalt("evidence row too large for one request", batch_index=len(out), code="row_too_large")
        if cur and (len(cur) == size or _wire_bytes(epoch, cur + [row]) > max_bytes):
            out.append(cur)
            cur = []
        cur.append(row)
    if cur:
        out.append(cur)
    return out


def cover(client, reads, *, now, scope, epoch, claim, gen, before_call):
    """R246: each complete read of one of Fal's lists, in parts. Returns [[feed, kind, how it ended]]. The same part is sent
    again only after an unclear answer; the writer answers a part it already has without writing. A list that could not be read is told
    first, and one that the writer did not take right away: that it is open has to be on record. If even that cannot be written, this run must
    not end as a good one; its evidence of money is already published, and without its last row nothing new is allowed."""
    from fal_capacity_ledger import COVERAGE_PART, coverage_digest
    ended = []

    def failed(feed, start, end, kind):
        read = {"feed": feed, "kind": kind, "start": start.isoformat(), "end": end.isoformat(), "part": 1, "parts": 1, "digest": coverage_digest([]), "scope": scope}
        for _ in range(MAX_TRIES_PER_BATCH):
            before_call()
            o = client.command("record_coverage", {"epoch": epoch, "claim": claim, "gen": gen, "read": read, "facts": []})
            if o.kind == COMMITTED:
                return
            if o.kind == REFUSED:
                break
        raise CollectorHalt("coverage failure not recorded", batch_index=None, code=o.code if o.kind == REFUSED else "unconfirmed")
    for feed, kind, start, end, facts in sorted(reads, key=lambda r: r[1] not in ("failed", "unusable")):
        if kind in ("failed", "unusable"):
            failed(feed, start, end, kind)
            ended.append([feed, "history" if end != now else "recent", "read_failed" if kind == "failed" else "answer_not_usable"])
            continue
        size = COVERAGE_PART[feed]
        chunks = [facts[i:i + size] for i in range(0, len(facts), size)] or [[]]
        digest, how = coverage_digest(facts), "unconfirmed"
        for n, chunk in enumerate(chunks, 1):
            read = {"feed": feed, "kind": kind, "start": start.isoformat(), "end": end.isoformat(), "part": n, "parts": len(chunks), "digest": digest, "scope": scope}
            for _ in range(MAX_TRIES_PER_BATCH):
                before_call()                                  # raises if this run no longer owns the claim
                o = client.command("record_coverage", {"epoch": epoch, "claim": claim, "gen": gen, "read": read, "facts": chunk})
                if o.kind in (COMMITTED, REFUSED):
                    break
            how = o.result["problem"] or o.result["state"] if o.kind == COMMITTED else o.code if o.kind == REFUSED else "unconfirmed"
            if o.kind != COMMITTED:
                failed(feed, start, end, "unusable")                # Fal did answer: what it said is not in the ledger
                break
        ended.append([feed, "history" if kind == "recent" and end != now else kind, how])
    return ended


def coverage_receipt(client, ended):
    """Whether THIS run left a complete record: all three lists read up to now, and the writer knows of no problem. A run can
    end well, with a good balance, without it; whoever switches R246 on waits for this, not for the run's exit code."""
    got = client.read("coverage")
    problem = (got.result or {}).get("problem", "no_baseline") if got.kind == COMMITTED else "unconfirmed"
    live = {feed for feed, kind, how in ended if (kind, how) == ("recent", "complete")}
    return {"complete": problem is None and live == {"bill", "req", "tag"}, "problem": problem}


def publish(client, epoch, rows, *, claim, before_retry=None, size=None, max_bytes=None):
    recorded = 0
    for index, batch in enumerate(batches(list(rows), size, epoch, max_bytes)):   # all split before sending
        for attempt in range(MAX_TRIES_PER_BATCH):
            if attempt and before_retry is not None:
                before_retry()                                 # raises if this run no longer owns the claim
            o = client.command("publish_evidence", {"epoch": epoch, "rows": batch, "claim": claim})
            if o.kind == COMMITTED:
                if o.result["faults"]:
                    raise CollectorHalt("evidence fault: batch rejected", batch_index=index,
                                        faults=o.result["faults"])
                recorded += o.result["recorded"]
                break
            if o.kind == REFUSED:
                raise CollectorHalt("publish refused", batch_index=index, code=o.code)
            # retry / unavailable / unknown: the same batch again (create-only keys)
        else:
            raise CollectorHalt("publish unconfirmed", batch_index=index, code="unconfirmed")
    return recorded
