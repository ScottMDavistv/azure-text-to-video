"""R184 step 3h: the deployed settlement and collector jobs. One run per schedule tick each
(settlement about every 5 minutes, the collector every minute), one replica, no retries.

Settlement (Ledger.Settle identity):
    connect -> settlement_tick (expire abandoned sends, then release credited holds)
    Exit 0: the tick finished. Exit 2: the tick halted (identity, refusal or unconfirmed outcome);
    the next tick resumes from durable ledger rows. The report is progress, never a receipt.

Collector (Ledger.Collect identity), step 3h2 (review Medium): the epoch is KEPT across ticks.
    The collector's own state row (CollectorState: epoch, next observation generation, in-flight
    flag; ETag-guarded, single writer) carries the writer-issued epoch from tick to tick, so the
    ledger's same-epoch balance history accumulates and the baseline can be corroborated.
    A tick:
      load state -> if there is no state, or the last publish was not confirmed (in flight), or the
      writer refused our epoch as stale: collector_start (recovery / takeover: a new epoch, next
      generation 1) and save it -> rows = source.rows(epoch, next_generation) -> check every
      observation row is that epoch's canonical key with contiguous generations from
      next_generation -> mark in flight -> publish in batches -> on confirmation advance
      next_generation past the published observations and clear in flight.
    A publish that halted (fault, refusal, unconfirmed) leaves the state in flight, so the next tick
    rolls the epoch instead of reusing a generation whose content may already be recorded (an
    observation key with different content would be a fault that latches both stops).
    Exit 0: all rows published. Exit 2: halted; the reason says whether the next tick rolls.

The evidence source - the reader that turns Fal billing and request data into EVIDENCE_SCHEMA rows
- is the next component (step 3i). Until it exists the collector refuses to run (exit 5) unless a
source is supplied; it never publishes an empty or synthetic generation by default.

Exit 3: settings refused. Exit 4: the writer was not the expected protocol and inventory.
"""
import json
import os
import sys

from azure.core import MatchConditions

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
    """rows(epoch, next_generation) -> the ordered evidence rows (EVIDENCE_SCHEMA) for this pass.
    Observation rows must use this epoch and contiguous generations starting at next_generation,
    with the canonical key e<epoch:010d>-g<gen:012d>. Billing, tag and quiet rows are stable
    provider rows (create-only keys, idempotent across epochs)."""

    def rows(self, epoch, next_generation):
        raise NotImplementedError


class StateConflict(Exception):
    pass


class CollectorState:
    """The collector's own durable state. load() -> (state | None, etag); save(state, etag) -> new
    etag, raising StateConflict if another writer changed it. state = {epoch, nextGen, inFlight}."""

    def load(self):
        raise NotImplementedError

    def save(self, state, etag):
        raise NotImplementedError


class TableCollectorState(CollectorState):
    """One row in the collector's own table (PartitionKey 'collector', RowKey = account|environment).
    Create-only when absent, ETag-conditional replace otherwise."""

    def __init__(self, table, account, environment):
        self.table, self.row = table, f"{account}|{environment}"

    def load(self):
        from azure.core.exceptions import ResourceNotFoundError
        try:
            e = self.table.get_entity(partition_key="collector", row_key=self.row)
        except ResourceNotFoundError:
            return None, None
        state = {"epoch": int(e["epoch"]), "nextGen": int(e["nextGen"]), "inFlight": e["inFlight"] is True}
        return state, e.metadata["etag"]

    def save(self, state, etag):
        from azure.core.exceptions import ResourceExistsError, ResourceModifiedError
        entity = {"PartitionKey": "collector", "RowKey": self.row, "epoch": int(state["epoch"]),
                  "nextGen": int(state["nextGen"]), "inFlight": bool(state["inFlight"])}
        try:
            if etag is None:
                return self.table.create_entity(entity)["etag"]
            return self.table.update_entity(entity, mode="replace", etag=etag,
                                            match_condition=MatchConditions.IfNotModified)["etag"]
        except (ResourceExistsError, ResourceModifiedError) as exc:
            raise StateConflict("collector state changed") from exc


def _check_generations(rows, epoch, next_gen):
    """Observation rows of this pass: this epoch, contiguous from next_gen. Returns the count."""
    gen = next_gen
    for r in rows:
        if not isinstance(r, dict):
            return None
        if r.get("kind") == "obs":
            if type(r.get("gen")) is not int or r["gen"] != gen or r.get("key") != f"e{int(epoch):010d}-g{gen:012d}":
                return None
            gen += 1
    return gen - next_gen


def _halt(out, report, code=2):
    out.write(json.dumps({"job": "collector", **report}, sort_keys=True) + "\n")
    return code


def collector_main(*, env=None, connect=None, source=None, state=None, out=sys.stdout):
    env = os.environ if env is None else env
    if source is None:
        out.write(json.dumps({"job": "collector", "refused": "evidence source not configured"}) + "\n")
        return 5
    if state is None:
        out.write(json.dumps({"job": "collector", "refused": "collector state not configured"}) + "\n")
        return 5
    client, refused = _connect(env, connect)
    if refused:
        out.write(json.dumps({"job": "collector", "refused": refused[1]}) + "\n")
        return refused[0]
    try:
        current, etag = state.load()
    except Exception:
        return _halt(out, {"halted": "collector state unavailable"})
    rolled = None
    if current is None or current["inFlight"] or current["epoch"] <= 0:
        rolled = "first_run" if current is None else "unconfirmed_publish"
    try:
        if rolled:
            epoch = start(client)
            current = {"epoch": epoch, "nextGen": 1, "inFlight": False}
            etag = state.save(current, etag)
        epoch, next_gen = current["epoch"], current["nextGen"]
        try:
            rows = list(source.rows(epoch, next_gen))
        except Exception:
            return _halt(out, {"halted": "evidence source failed", "epoch_rolled": rolled})
        observed = _check_generations(rows, epoch, next_gen)
        if observed is None:
            return _halt(out, {"halted": "source rows are not this epoch's next generations", "epoch_rolled": rolled})
        if not rows:
            return _halt(out, {"rows": 0, "recorded": 0, "epoch_rolled": rolled}, code=0)
        etag = state.save({**current, "inFlight": True}, etag)
        try:
            recorded = publish(client, epoch, rows)
        except CollectorHalt as exc:
            nxt = "rolls_epoch" if exc.code != "epoch_stale" else "rolls_epoch_stale"
            return _halt(out, {"halted": str(exc), "batch": exc.batch_index, "code": exc.code,
                               "faults": exc.faults, "next_tick": nxt, "epoch_rolled": rolled})
        state.save({"epoch": epoch, "nextGen": next_gen + observed, "inFlight": False}, etag)
    except StateConflict:
        return _halt(out, {"halted": "collector state changed by another writer", "epoch_rolled": rolled})
    except CollectorHalt as exc:                              # collector_start not confirmed
        return _halt(out, {"halted": str(exc), "code": exc.code, "epoch_rolled": rolled})
    except Exception:
        return _halt(out, {"halted": "collector state unavailable", "epoch_rolled": rolled})
    return _halt(out, {"rows": len(rows), "recorded": recorded, "epoch_rolled": rolled}, code=0)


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
