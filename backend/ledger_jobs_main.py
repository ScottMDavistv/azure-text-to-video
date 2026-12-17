"""R184 step 3h: the deployed settlement and collector jobs. One run per schedule tick each
(settlement about every 5 minutes, the collector every minute), one replica, no retries.

Settlement (Ledger.Settle identity):
    connect -> settlement_tick (expire abandoned sends, then release credited holds)
    Exit 0: the tick finished. Exit 2: the tick halted (identity, refusal or unconfirmed outcome);
    the next tick resumes from durable ledger rows. The report is progress, never a receipt.

Collector (Ledger.Collect identity):
    connect -> collector_start (a new epoch every run; never replayed) -> rows from the evidence
    source, in order -> publish in batches (<= 20 rows and <= 252 KiB), halting at a fault.
    Exit 0: all rows published. Exit 2: halted (fault, refusal, unconfirmed); the next run starts a
    new epoch and publishes again from the source, and create-only evidence keys make the replay
    record nothing twice.

The evidence source - the reader that turns Fal billing and request data into EVIDENCE_SCHEMA rows
- is the next component (step 3i). Until it exists the collector refuses to run (exit 5) unless a
source is supplied; it never publishes an empty or synthetic generation by default.

Exit 3: settings refused. Exit 4: the writer was not the expected protocol and inventory.
"""
import json
import os
import sys

from ledger_collector import CollectorHalt, publish, start
from ledger_settlement import SettlementHalt, settlement_tick


def _connect(env, connect):
    from ledger_identity import LedgerConfigError
    if connect is None:
        from ledger_identity import connect
    try:
        return connect(env), None
    except LedgerConfigError as exc:
        return None, (4 if "writer" in str(exc) else 3, str(exc))


def settlement_main(*, env=None, connect=None, out=sys.stdout):
    env = os.environ if env is None else env
    client, refused = _connect(env, connect)
    if refused:
        out.write(json.dumps({"job": "settlement", "refused": refused[1]}) + "\n")
        return refused[0]
    try:
        report = settlement_tick(client.settlement_call())
    except SettlementHalt as exc:
        out.write(json.dumps({"job": "settlement", "halted": str(exc)}) + "\n")
        return 2
    out.write(json.dumps({"job": "settlement", "report": report}, sort_keys=True) + "\n")
    return 0


class EvidenceSource:
    """rows() -> the ordered evidence rows (EVIDENCE_SCHEMA) for this collection pass."""

    def rows(self):
        raise NotImplementedError


def collector_main(*, env=None, connect=None, source=None, out=sys.stdout):
    env = os.environ if env is None else env
    if source is None:
        out.write(json.dumps({"job": "collector", "refused": "evidence source not configured"}) + "\n")
        return 5
    client, refused = _connect(env, connect)
    if refused:
        out.write(json.dumps({"job": "collector", "refused": refused[1]}) + "\n")
        return refused[0]
    try:
        epoch = start(client)
        rows = list(source.rows())
        recorded = publish(client, epoch, rows)
    except CollectorHalt as exc:
        out.write(json.dumps({"job": "collector", "halted": str(exc), "batch": exc.batch_index,
                              "code": exc.code, "faults": exc.faults}, sort_keys=True) + "\n")
        return 2
    except Exception:
        out.write(json.dumps({"job": "collector", "halted": "evidence source failed"}) + "\n")
        return 2
    out.write(json.dumps({"job": "collector", "rows": len(rows), "recorded": recorded}) + "\n")
    return 0


def main(argv=None):
    job = (argv or sys.argv[1:] or [""])[0]
    if job == "settlement":
        return settlement_main()
    if job == "collector":
        return collector_main()
    sys.stderr.write("usage: ledger_jobs_main.py settlement|collector\n")
    return 64


if __name__ == "__main__":
    sys.exit(main())
