"""R184 step 3h: the deployed lane worker (one-clip or long-video), one run per schedule tick.

    connect (managed identity, health + inventory pinned)
    -> acquire_lane_lock (writer-issued execution id)
    -> for each admitted shot of this lane, in order:
         recovery first   (an earlier run's leftovers; the step-3b note on a NEW execution)
         payload bytes    (exact bytes; sha256 must equal the approved shot digest - checked here
                           before the ledger is asked, and again by the ledger at mark_sending)
         Fal key          (Key Vault, pinned version, read BEFORE the shot's 20 s window opens and
                           held in memory for that one shot only)
         run_shot         (create_intent -> mark_sending -> ONE POST -> report -> read back)
    -> release_lane

Recovery under a new execution (advisory view, never a send):
- abort_stale_unsent : an UNSENT attempt left by an earlier execution whose lease ended. This run
                       aborts it (confirmed by read-back) and may then send the shot.
- settlement         : an attempt that reached sending (any execution). Never re-sent; the
                       settlement job expires it and reconciles. Skipped.
- wait / reacquire   : an attempt still held by a live lease. Skipped.
- abandon_attempt    : only possible for this run's own attempt (cannot happen at the top of a
                       fresh run); followed and confirmed if it does.

The run stops starting new shots when the lane lease is within LEASE_STOP_MARGIN_SECONDS of its
end, when the ledger reports the dispatch Stop, or when the Fal key cannot be read. It never
retries a send. The report printed at the end holds outcomes and codes only - no key, no nonce, no
payload, no execution id.
"""
import hashlib
import json
import os
import sys
import time

from ledger_client import COMMITTED, REFUSED
from ledger_worker import NOT_SENT, SEND_UNKNOWN, SENT, fal_post_transport, run_shot

LANES = ("one-clip", "long-video")
LANE_LEASE_SECONDS = 600
LEASE_STOP_MARGIN_SECONDS = 150          # no new shot unless this much of the lease remains
STOPPING_CODES = frozenset({"stopped"})


class PayloadUnavailable(Exception):
    pass


class PayloadSource:
    """Where a lane's admitted shots and their exact request bytes come from.

    Contract (written by the Studio approval path, read-only here):
      pending(lane) -> ordered item keys ("item:<approvalId>:<NNN>") for that lane
      payload(item_key) -> (bytes, digest) with digest == sha256(bytes), the approved shot digest
    """

    def pending(self, lane):
        raise NotImplementedError

    def payload(self, item_key):
        raise NotImplementedError


class TablePayloadSource(PayloadSource):
    """Azure Table 'LvShotPayloads': PartitionKey = lane, RowKey = item key, payloadB64, digest.
    Read-only; the table client is the worker's own managed identity with read rights only."""

    def __init__(self, table, lane):
        if lane not in LANES:
            raise ValueError("lane")
        self.table, self.lane = table, lane

    def pending(self, lane):
        if lane != self.lane:
            raise ValueError("lane")
        rows = self.table.query_entities("PartitionKey eq @lane", parameters={"lane": lane},
                                         select=["RowKey"])
        return sorted(r["RowKey"] for r in rows if str(r["RowKey"]).startswith("item:"))

    def payload(self, item_key):
        import base64
        try:
            row = self.table.get_entity(partition_key=self.lane, row_key=item_key)
            data = base64.b64decode(row["payloadB64"], validate=True)
            return data, row["digest"]
        except Exception as exc:
            raise PayloadUnavailable("payload") from exc


def _exact_payload(source, item_key):
    data, digest = source.payload(item_key)
    if type(data) is not bytes or not data or type(digest) is not str or len(digest) != 64:
        raise PayloadUnavailable("payload shape")
    if hashlib.sha256(data).hexdigest() != digest:
        raise PayloadUnavailable("payload digest mismatch")         # never asked of the ledger
    return data


def _prepare_shot(client, item_key, execution_id):
    """Recovery first. Returns None when the shot may be attempted now, or a skip reason."""
    item = client.read("item", {"key": item_key})
    if item.kind != COMMITTED:
        return "item_unconfirmed"
    if item.result["state"] != "admitted" or item.result["sent"] is True:
        return "not_admitted"
    view = client.read("recovery", {"item_key": item_key, "execution_id": execution_id})
    if view.kind != COMMITTED:
        return "recovery_unconfirmed"
    action, attempt = view.result["action"], view.result["activeAttempt"]
    if action == "none":
        return None
    if action == "abort_stale_unsent" and attempt:
        o = client.command("abort_stale_unsent", {"attempt_key": attempt}, execution_id=execution_id)
        again = client.read("recovery", {"item_key": item_key, "execution_id": execution_id})
        if again.kind == COMMITTED and again.result["action"] == "none" and \
                again.result["attemptState"] in (None, "aborted_unsent"):
            return None                                            # confirmed by read-back, not by `o`
        return "stale_abort_unconfirmed:" + o.kind
    if action == "abandon_attempt" and attempt:
        o = client.command("abandon_attempt", {"attempt_key": attempt}, execution_id=execution_id)
        if o.kind == COMMITTED and o.result["state"] == "aborted_unsent":
            return None
        return "abandoned_" + (o.result["state"] if o.kind == COMMITTED else o.kind)
    return "recovery_" + action                                    # settlement / wait / reacquire_lane


def run_lane(client, lane, source, *, read_fal_key, post, clock=time.monotonic):
    if lane not in LANES:
        raise ValueError("lane")
    started = clock()
    report = {"lane": lane, "shots": [], "stopped_because": None}
    acquired = client.command("acquire_lane_lock", {"lane": lane})
    if acquired.kind != COMMITTED:
        report["stopped_because"] = "lane_" + (acquired.code or acquired.kind)
        return report
    execution_id = acquired.result["executionId"]
    try:
        try:
            pending = list(source.pending(lane))
        except Exception:
            report["stopped_because"] = "work_source_unavailable"
            pending = []
        for item_key in pending:
            if clock() - started > LANE_LEASE_SECONDS - LEASE_STOP_MARGIN_SECONDS:
                report["stopped_because"] = "lease_low"
                break
            skip = _prepare_shot(client, item_key, execution_id)
            if skip is not None:
                report["shots"].append({"item": item_key, "outcome": "skipped", "detail": skip})
                continue
            try:
                payload = _exact_payload(source, item_key)
            except PayloadUnavailable as exc:
                report["shots"].append({"item": item_key, "outcome": "skipped", "detail": str(exc)})
                continue
            try:
                key = read_fal_key()                               # before the 20 s window opens
            except Exception:
                report["stopped_because"] = "fal_key_unavailable"
                break
            try:
                r = run_shot(client, item_key=item_key, execution_id=execution_id, payload=payload,
                             fal_key=lambda: key, post=post, clock=clock)
            finally:
                key = None
            report["shots"].append({"item": item_key, "outcome": r.outcome, "recorded": r.recorded,
                                    "bound": r.bound, "detail": r.detail})
            if r.outcome == "no_intent" and r.detail in STOPPING_CODES:
                report["stopped_because"] = "dispatch_stopped"
                break
    finally:
        rel = client.command("release_lane", {"lane": lane}, execution_id=execution_id)
        report["lane_released"] = rel.kind == COMMITTED or (rel.kind == REFUSED and rel.code == "lane_not_held")
    return report


def summary_counts(report):
    out = {SENT: 0, NOT_SENT: 0, SEND_UNKNOWN: 0}
    for s in report["shots"]:
        if s["outcome"] in out:
            out[s["outcome"]] += 1
    return out


def main(argv=None, *, env=None, connect=None, source=None, read_fal_key=None, post=None, out=sys.stdout):
    """Container entrypoint. Exit 0: the run finished (whatever it sent). Exit 3: settings refused.
    Exit 4: the writer was not the expected protocol and inventory. Nothing is sent on 3 or 4."""
    from ledger_identity import LedgerConfigError
    env = os.environ if env is None else env
    lane = env.get("LEDGER_LANE", "")
    try:
        if lane not in LANES:
            raise LedgerConfigError("LEDGER_LANE must be one-clip or long-video")
        if connect is None:
            from ledger_identity import connect
        client = connect(env)
    except LedgerConfigError as exc:
        out.write(json.dumps({"lane": lane, "refused": str(exc)}) + "\n")
        return 4 if "writer" in str(exc) else 3
    if source is None:
        source = _production_source(env, lane)
    if read_fal_key is None:
        from studio_vault_credentials import read_render_key
        read_fal_key = lambda: read_render_key(env=env)            # noqa: E731
    report = run_lane(client, lane, source, read_fal_key=read_fal_key, post=post or fal_post_transport())
    report["counts"] = summary_counts(report)
    out.write(json.dumps(report, sort_keys=True) + "\n")
    return 0


def _production_source(env, lane):
    from azure.data.tables import TableServiceClient
    from ledger_identity import managed_identity_credential
    account = env["LEDGER_PAYLOAD_STORAGE_ACCOUNT"]
    table = TableServiceClient(endpoint=f"https://{account}.table.core.windows.net",
                               credential=managed_identity_credential(env["AZURE_CLIENT_ID"]),
                               connection_timeout=2, read_timeout=3, retry_total=0
                               ).get_table_client(env["LEDGER_PAYLOAD_TABLE"])
    return TablePayloadSource(table, lane)


if __name__ == "__main__":
    sys.exit(main())
