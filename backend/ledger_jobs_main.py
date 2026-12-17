"""R184 step 3h: the deployed settlement and collector jobs. One run per schedule tick each
(settlement about every 5 minutes, the collector every minute), one replica, no retries.

Settlement (Ledger.Settle identity):
    connect -> settlement_tick (expire abandoned sends, then release credited holds)
    Exit 0: the tick finished. Exit 2: the tick halted (identity, refusal or unconfirmed outcome);
    the next tick resumes from durable ledger rows. The report is progress, never a receipt.

Collector (Ledger.Collect identity), steps 3h2-3h3 (review Medium): ONE owner at a time, and the
epoch is KEPT across ticks.
    The collector's own state row (CollectorState; ETag-guarded) holds the writer-issued epoch, the
    next observation generation, an in-flight flag, and a CLAIM: the owning run's id and the time
    its claim ends.
    A tick:
      1. load state; a live claim held by another run -> skip (exit 0): no writer call at all.
      2. take the claim with an ETag write BEFORE any writer call; losing that race -> skip.
      3. in flight with no live owner = abandoned work: collector_start (a new epoch). A first run
         also starts one. Every other tick keeps the epoch.
      4. rows = source.rows(epoch, next_generation), bounded by the claim's remaining time; every
         observation must be this epoch's canonical key, generations contiguous.
      5. per batch: re-prove ownership with an ETag write that also marks in flight (a replaced run
         fails here, before the writer is called), and only if at least CLAIM_MARGIN_SECONDS of the
         claim remain; publish; save the advanced generation, not in flight.
      6. release the claim (if still ours).
    Every ownership write renews the claim. A publish that halted leaves in flight set; the next owner
    treats it as abandoned and rolls the epoch rather than reusing a generation whose content may
    already be recorded (a conflicting observation would latch both stops).
    Exit 0: done, or skipped (another run owns the collector). Exit 2: halted; the report says why.
    Deployment (step 4): the job's replica timeout must be below CLAIM_SECONDS.

The evidence source - the reader that turns Fal billing and request data into EVIDENCE_SCHEMA rows
- is the next component (step 3i). Until it exists the collector refuses to run (exit 5) unless a
source is supplied; it never publishes an empty or synthetic generation by default.

Exit 3: settings refused. Exit 4: the writer was not the expected protocol and inventory.
"""
import json
import os
import sys
import time
import uuid

from azure.core import MatchConditions

from ledger_collector import CollectorHalt, batches, publish, start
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


CLAIM_SECONDS = 240                      # a run's claim on the collector; renewed by every ownership write
CLAIM_MARGIN_SECONDS = 90                # no writer call unless this much claim remains (5 tries x 10 s + token)


class StateConflict(Exception):
    pass


class ClaimLost(Exception):
    pass


class CollectorState:
    """The collector's own durable state. load() -> (state | None, etag); save(state, etag) -> new
    etag, raising StateConflict if another writer changed it.
    state = {epoch, nextGen, inFlight, owner, claimUntil (unix seconds)}."""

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
        state = {"epoch": int(e["epoch"]), "nextGen": int(e["nextGen"]), "inFlight": e["inFlight"] is True,
                 "owner": str(e.get("owner", "")), "claimUntil": float(e.get("claimUntil", 0.0))}
        return state, e.metadata["etag"]

    def save(self, state, etag):
        from azure.core.exceptions import ResourceExistsError, ResourceModifiedError
        entity = {"PartitionKey": "collector", "RowKey": self.row, "epoch": int(state["epoch"]),
                  "nextGen": int(state["nextGen"]), "inFlight": bool(state["inFlight"]),
                  "owner": str(state.get("owner", "")), "claimUntil": float(state.get("claimUntil", 0.0))}
        try:
            if etag is None:
                return self.table.create_entity(entity)["etag"]
            return self.table.update_entity(entity, mode="replace", etag=etag,
                                            match_condition=MatchConditions.IfNotModified)["etag"]
        except (ResourceExistsError, ResourceModifiedError) as exc:
            raise StateConflict("collector state changed") from exc


class _Claim:
    """This run's ownership of the collector. Every write is ETag-conditional on our last write, so a
    run that was replaced (its claim lapsed and another run took it) fails at its next write, which
    always comes before its next writer call."""

    def __init__(self, store, owner, clock):
        self.store, self.owner, self.clock = store, owner, clock
        self.etag, self.state = None, None

    def take(self, current, etag):
        now = self.clock()
        if current is not None and current.get("owner") and current.get("claimUntil", 0) > now:
            return "another run holds the claim"
        base = {"epoch": 0, "nextGen": 1, "inFlight": False} if current is None else \
            {k: current[k] for k in ("epoch", "nextGen", "inFlight")}
        try:
            self.etag = self.store.save({**base, "owner": self.owner, "claimUntil": now + CLAIM_SECONDS}, etag)
        except StateConflict:
            return "lost the claim race"
        self.state = {**base, "owner": self.owner, "claimUntil": now + CLAIM_SECONDS}
        return None

    def left(self):
        return self.state["claimUntil"] - self.clock()

    def write(self, **changes):
        """Renew the claim and record ``changes``; ClaimLost if replaced or the claim has lapsed."""
        now = self.clock()
        if self.state["claimUntil"] <= now:
            raise ClaimLost("claim lapsed")
        new = {**{k: self.state[k] for k in ("epoch", "nextGen", "inFlight")}, **changes,
               "owner": self.owner, "claimUntil": now + CLAIM_SECONDS}
        try:
            self.etag = self.store.save(new, self.etag)
        except StateConflict:
            raise ClaimLost("replaced by another run") from None
        self.state = new

    def before_writer_call(self, **changes):
        self.write(**changes)
        if self.left() < CLAIM_MARGIN_SECONDS:        # cannot happen right after a renewal unless CLAIM is misset
            raise ClaimLost("claim too short for a writer call")

    def release(self):
        if self.etag is None:
            return "not_held"
        try:
            self.store.save({**{k: self.state[k] for k in ("epoch", "nextGen", "inFlight")},
                             "owner": "", "claimUntil": 0.0}, self.etag)
            return "released"
        except Exception:
            return "unconfirmed"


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


def collector_main(*, env=None, connect=None, source=None, state=None, out=sys.stdout,
                   clock=time.time, owner=None):
    from ledger_worker_main import PreflightTimeout, _bounded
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
    claim = _Claim(state, owner or uuid.uuid4().hex, clock)
    try:
        current, etag = state.load()
        busy = claim.take(current, etag)
    except Exception:
        return _halt(out, {"halted": "collector state unavailable"})
    if busy:
        return _halt(out, {"skipped": busy}, code=0)          # no writer call, no epoch change
    rolled, recorded, rows = None, 0, []
    try:
        try:
            if current is None or claim.state["epoch"] <= 0 or claim.state["inFlight"]:
                rolled = "first_run" if current is None or claim.state["epoch"] <= 0 else "abandoned_publish"
                claim.before_writer_call(inFlight=True)             # if we die here, the next owner rolls again
                epoch = start(client)
                claim.write(epoch=epoch, nextGen=1, inFlight=False)
            epoch, next_gen = claim.state["epoch"], claim.state["nextGen"]
            try:
                rows = _bounded(lambda: list(source.rows(epoch, next_gen)), claim.left() - CLAIM_MARGIN_SECONDS)
            except PreflightTimeout:
                return _halt(out, {"halted": "evidence source timed out", "epoch_rolled": rolled})
            except Exception:
                return _halt(out, {"halted": "evidence source failed", "epoch_rolled": rolled})
            if _check_generations(rows, epoch, next_gen) is None:
                return _halt(out, {"halted": "source rows are not this epoch's next generations", "epoch_rolled": rolled})
            for index, batch in enumerate(batches(rows, epoch=epoch)):
                claim.before_writer_call(inFlight=True)
                try:
                    recorded += publish(client, epoch, batch)
                except CollectorHalt as exc:
                    return _halt(out, {"halted": str(exc), "batch": index, "code": exc.code, "faults": exc.faults,
                                       "next_owner": "rolls_epoch", "epoch_rolled": rolled})
                claim.write(nextGen=claim.state["nextGen"] + _check_generations(batch, epoch, claim.state["nextGen"]),
                            inFlight=False)
        except ClaimLost as exc:
            return _halt(out, {"halted": "claim lost: " + str(exc), "epoch_rolled": rolled})
        except CollectorHalt as exc:                              # collector_start not confirmed
            return _halt(out, {"halted": str(exc), "code": exc.code, "epoch_rolled": rolled})
        except Exception:
            return _halt(out, {"halted": "collector state unavailable", "epoch_rolled": rolled})
        return _halt(out, {"rows": len(rows), "recorded": recorded, "epoch_rolled": rolled}, code=0)
    finally:
        claim.release()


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
