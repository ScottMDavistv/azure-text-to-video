"""R184 step 3: the collector's publish path (protocol v1 §4 collector_start / publish_evidence).

- Batches of at most MAX_EVIDENCE_ROWS (20), published strictly in order.
- A batch with any fault was rejected WHOLE (recorded 0) and latched both stops: the collector halts
  at that batch and never advances its generation or cursor past it.
- An unknown outcome (timeout, 5xx, gateway error, malformed 200) is resolved by sending the SAME
  batch again: evidence keys are create-only, so an exact replay is skipped by the ledger.
- epoch_stale (or any other refusal) halts: the collector restarts with a fresh collector_start.
Returns how many rows the ledger acknowledged as newly recorded; this is progress, the ledger rows
are the record.
"""
from ledger_client import COMMITTED, LIMITS, REFUSED

MAX_TRIES_PER_BATCH = 5


class CollectorHalt(RuntimeError):
    def __init__(self, reason, *, batch_index, faults=None, code=None):
        super().__init__(reason)
        self.batch_index, self.faults, self.code = batch_index, list(faults or []), code


def start(client):
    o = client.command("collector_start")
    if o.kind != COMMITTED:
        # not replayable: a lost reply may have started epoch N+1; the next start issues a newer one
        raise CollectorHalt("collector_start not confirmed", batch_index=-1, code=o.code or o.kind)
    return o.result["epoch"]


def batches(rows, size=None):
    size = size or LIMITS["maxEvidenceRows"]
    if not 1 <= size <= LIMITS["maxEvidenceRows"]:
        raise ValueError("batch size")
    return [rows[i:i + size] for i in range(0, len(rows), size)]


def publish(client, epoch, rows, *, size=None):
    recorded = 0
    for index, batch in enumerate(batches(list(rows), size)):
        for _ in range(MAX_TRIES_PER_BATCH):
            o = client.command("publish_evidence", {"epoch": epoch, "rows": batch})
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
