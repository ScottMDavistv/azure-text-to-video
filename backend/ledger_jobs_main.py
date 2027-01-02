"""R184 step 3h: the deployed settlement and collector jobs. One run per schedule tick each
(settlement about every 5 minutes, the collector every minute), one replica, no retries.

Settlement (Ledger.Settle identity):
    connect -> settlement_tick (expire abandoned sends, then release credited holds)
    Exit 0: the tick finished. Exit 2: the tick halted (identity, refusal or unconfirmed outcome);
    the next tick resumes from durable ledger rows. The report is progress, never a receipt.

Collector (Ledger.Collect identity), steps 3h2-3h4 (review Medium): ONE owner at a time, and the
epoch is KEPT across ticks. Two locks, in order:
    1. the state-row claim (ETag, owner, expiry): one run at a time, taken before ANY writer contact
       (a skipped tick sends nothing, not even /healthz);
    2. the WRITER-issued claim (protocol v2 collector_claim, step 3h5): the takeover commit. Roll and
       publish must carry exactly the active claim, so a replaced run's request already in transit
       is refused (claim_superseded) the moment the new owner has claimed - before it has read or
       published anything. No clock and no local counter: a recreated state row changes nothing.
    Every publish retry re-proves ownership; the release always runs (finally) and is reported
    (released / not_owned / unconfirmed; an unconfirmed release fails the run).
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
from datetime import datetime

from azure.core import MatchConditions

from ledger_collector import CollectorHalt, batches, cover, coverage_receipt, publish, start, take_claim
import r184_observability as diag
from ledger_settlement import SettlementHalt, settlement_tick


def _connect(env, connect):
    from ledger_identity import LedgerConfigError
    if connect is None:
        from ledger_identity import connect
    try:
        return connect(env), None
    except LedgerConfigError as exc:
        return None, (4 if "writer" in str(exc) else 3, str(exc))


PAYLOAD_LANE = "long-video"


def _payload_table(env):
    """The shot-payload table, read + delete for the settle identity (12-19: cleanup wired into the job)."""
    from azure.data.tables import TableServiceClient
    from ledger_identity import managed_identity_credential
    return TableServiceClient(endpoint=f"https://{env['LEDGER_PAYLOAD_STORAGE_ACCOUNT']}.table.core.windows.net",
                              credential=managed_identity_credential(env["AZURE_CLIENT_ID"], env)
                              ).get_table_client(env["LEDGER_PAYLOAD_TABLE"])


def _plan_closed(client):
    """True only if the ledger itself reports the fenced approval as closed to new sends (read-only)."""
    from fal_capacity_ledger import APPROVAL_CLOSED
    from ledger_client import COMMITTED
    fence = client.read("fence")
    if fence.kind != COMMITTED or not fence.result:
        return False
    approval = client.read("approval", {"key": "approval:" + fence.result["approvalId"]})
    return approval.kind == COMMITTED and bool(approval.result) and approval.result.get("state") in APPROVAL_CLOSED


def settlement_main(*, env=None, connect=None, out=sys.stdout, payload_table=None):
    """One settlement tick, then (when the payload table is configured) one payload-row cleanup pass
    for the long-video lane. Exit codes: 0 ok; 2 settlement halted (no cleanup); 3/4 refused before
    any call; 5 the tick succeeded but cleanup failed (fixed label, never response content)."""
    env = os.environ if env is None else env
    cleanup_wanted = bool(env.get("LEDGER_PAYLOAD_TABLE"))
    if cleanup_wanted and not env.get("LEDGER_PAYLOAD_STORAGE_ACCOUNT"):
        out.write(json.dumps({"job": "settlement", "refused": "missing setting LEDGER_PAYLOAD_STORAGE_ACCOUNT"}) + "\n")
        return 3
    client, refused = _connect(env, connect)
    if refused:
        out.write(json.dumps({"job": "settlement", "refused": refused[1]}) + "\n")
        return refused[0]
    try:
        report = settlement_tick(client.settlement_call(), v3=env.get("LEDGER_PROTOCOL", "3") == "3",   # the writer defaults to v3 rules
                                 plan_closed=lambda: _plan_closed(client))
    except SettlementHalt as exc:
        out.write(json.dumps({"job": "settlement", "halted": str(exc)}) + "\n")
        return 2
    code = 0
    if cleanup_wanted:
        from ledger_payload_rows import cleanup_payload_rows
        try:
            table = payload_table if payload_table is not None else _payload_table(env)
            report["payloadCleanup"] = cleanup_payload_rows(table, client, PAYLOAD_LANE)
        except Exception as exc:
            report["payloadCleanup"] = {"failed": type(exc).__name__}
            code = 5
    diag.emit("settlement_tick", outcome="completed" if code == 0 else "cleanup_failed",
              expiry_entries=len(report.get("expired", {})), release_entries=len(report.get("releases", {})),
              finalization_entries=len(report.get("v3", {}).get("finalized", {})))
    out.write(json.dumps({"job": "settlement", "report": report}, sort_keys=True) + "\n")
    return code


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


class AcquireUnknown(Exception):
    """The state-row acquire raised; str() says what the read-back showed."""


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
        if e.get("unread"):
            state["unread"] = str(e["unread"])
        return state, e.metadata["etag"]

    def save(self, state, etag):
        from azure.core.exceptions import ResourceExistsError, ResourceModifiedError
        entity = {"PartitionKey": "collector", "RowKey": self.row, "epoch": int(state["epoch"]),
                  "nextGen": int(state["nextGen"]), "inFlight": bool(state["inFlight"]),
                  "owner": str(state.get("owner", "")), "claimUntil": float(state.get("claimUntil", 0.0))}
        if state.get("unread"):                                      # R246 only: without it the row is as before
            entity["unread"] = str(state["unread"])
        try:
            if etag is None:
                return self.table.create_entity(entity)["etag"]
            return self.table.update_entity(entity, mode="replace", etag=etag,
                                            match_condition=MatchConditions.IfNotModified)["etag"]
        except (ResourceExistsError, ResourceModifiedError) as exc:
            raise StateConflict("collector state changed") from exc


KEEP = ("epoch", "nextGen", "inFlight")
RELEASE_TRIES = 3
UNREAD_MOST = 60                         # lists and times kept in the state row; more are joined to one for each list


def _kept(state):
    """What one write of the state row carries on. ``unread`` (R246): what a run wanted to read for the lasting record and no
    run has accounted for yet. It is there only while coverage is on and a run is going on, or one ended without its word."""
    return {**{k: state[k] for k in KEEP}, **({"unread": state["unread"]} if state.get("unread") else {})}


def _unread_text(items):
    """[(feed, kind, start, end)] as one text: the same list from the same start once, up to its latest end."""
    each = {}
    for feed, kind, start, end in items:
        if start >= end:
            continue                                                 # no time at all: nothing to read
        each[(feed, kind, start)] = max(end, each.get((feed, kind, start), end))
    if len(each) > UNREAD_MOST:
        every, each = each, {}
        for (feed, kind, start), end in every.items():
            first, last = each.get((feed, kind), (start, end))
            each[(feed, kind)] = (min(first, start), max(last, end))
        each = {(*name, start): end for name, (start, end) in each.items()}
    return json.dumps([[feed, kind, start.isoformat(), end.isoformat()] for (feed, kind, start), end in sorted(each.items())]) if each else ""


def _unread_items(text):
    """The note of an earlier run. One without a kind is of an earlier build of R246: nothing says what Fal had answered."""
    each = [x if len(x) == 4 else [x[0], "unusable", *x[1:]] for x in json.loads(text or "[]")]
    return [(feed, kind, datetime.fromisoformat(start), datetime.fromisoformat(end)) for feed, kind, start, end in each]


class _Claim:
    """This run's ownership of the collector state row (one run at a time). Every state write is
    ETag-conditional on our last write, so a replaced run (claim lapsed and taken) fails at its next
    write, which always comes before its next writer call. The WRITER's own fence is the
    writer-issued claim (``writer_claim``, from collector_claim)."""

    def __init__(self, store, owner, clock):
        self.store, self.owner, self.clock = store, owner, clock
        self.etag, self.state, self.writer_claim = None, None, None
        self.generation = None           # the first generation this run works on (for the log)

    def take(self, current, etag):
        now = self.clock()
        if current is not None and current.get("owner") and current.get("claimUntil", 0) > now:
            return "another run holds the claim"
        base = {"epoch": 0, "nextGen": 1, "inFlight": False} if current is None else \
            _kept(current)
        new = {**base, "owner": self.owner, "claimUntil": now + CLAIM_SECONDS}
        try:
            self.etag = self.store.save(new, etag)
        except StateConflict:
            return "lost the claim race"
        except Exception:
            # step-3h6 Low: the acquire's outcome is unknown. Read back by this run's unique id; if the
            # write landed, this run owns the row (at the read-back ETag) and must release it; it
            # makes no writer call either way.
            try:
                cur, read_etag = self.store.load()
            except Exception:
                raise AcquireUnknown("unconfirmed") from None
            if cur is not None and cur.get("owner") == self.owner:
                self.etag, self.state = read_etag, {**_kept(cur), "owner": self.owner,
                                                    "claimUntil": cur["claimUntil"]}
                raise AcquireUnknown("landed") from None
            raise AcquireUnknown("not_landed") from None
        self.state = new
        return None

    def left(self):
        return self.state["claimUntil"] - self.clock()

    def write(self, **changes):
        """Renew the claim and record ``changes``; ClaimLost if replaced or the claim has lapsed."""
        now = self.clock()
        if self.state["claimUntil"] <= now:
            raise ClaimLost("claim lapsed")
        new = {**_kept(self.state), **changes, "owner": self.owner,
               "claimUntil": now + CLAIM_SECONDS}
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
        """released | not_owned | unconfirmed. Another write only while a read-back proves the row
        is still ours (step-3h5 Low); never overwrites another run's claim."""
        if self.etag is None:
            return "not_held"
        for _ in range(RELEASE_TRIES):
            try:
                self.etag = self.store.save({**_kept(self.state), "owner": "", "claimUntil": 0.0},
                                            self.etag)
                return "released"
            except StateConflict:
                return "not_owned"                     # someone else wrote since our last write
            except Exception:                          # outcome unknown: was it written?
                try:
                    cur, etag = self.store.load()
                except Exception:
                    return "unconfirmed"               # cannot prove ownership: no further write
                if cur is None or cur.get("owner") != self.owner:
                    return "not_owned" if (cur or {}).get("owner") else "released"
                self.etag = etag                       # proven still ours: retry at the row's ETag
        return "unconfirmed"


def _source_rows(source, epoch, next_gen, deadline):
    """Pass the runner's absolute monotonic deadline to a source that takes one (step 3i2)."""
    import inspect
    if "deadline" in inspect.signature(source.rows).parameters:
        return source.rows(epoch, next_gen, deadline=deadline)
    return source.rows(epoch, next_gen)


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
    if env.get("LEDGER_COVERAGE") not in (None, "both", "only"):          # R246: a wrong value is refused, never "off"
        out.write(json.dumps({"job": "collector", "refused": "LEDGER_COVERAGE"}) + "\n")
        return 5
    claim = _Claim(state, owner or uuid.uuid4().hex, clock)
    try:                                               # step-3h4 Low: claim FIRST, before any writer contact
        current, etag = state.load()
        busy = claim.take(current, etag)
    except AcquireUnknown as exc:                      # step-3h6 Low: no writer call in any case
        if str(exc) == "landed":
            return _halt(out, {"halted": "state-row acquire acknowledgement lost",
                               "claim_release": claim.release()})
        return _halt(out, {"halted": "state-row acquire acknowledgement lost",
                           "claim_release": "unconfirmed" if str(exc) == "unconfirmed" else "not_held"})
    except Exception:
        return _halt(out, {"halted": "collector state unavailable"})
    if busy:
        return _halt(out, {"skipped": busy}, code=0)          # no writer call at all, not even /healthz
    code, report = 2, {"halted": "unexpected error"}
    try:                                               # step-3h5 Low: cleanup can never be skipped
        code, report = _owned_tick(env, connect, source, claim, PreflightTimeout, _bounded)
    except Exception:
        code, report = 2, {"halted": "unexpected error"}
    finally:
        released = claim.release()
    report["claim_release"] = released
    finished = code == 0
    if released == "unconfirmed" and code == 0:
        code = 2                                       # the next tick would skip on a claim we could not release
        report["halted"] = "claim release unconfirmed"
    if code != 0:
        # Report the abandoned generation if one was acquired; never fabricate a tick receipt.
        state_snapshot = claim.state if isinstance(claim.state, dict) else {}
        # R249: the run's own generation, not the next one, and whether only giving back the claim failed
        diag.emit("collector_tick", outcome="halted", stage="claim_release" if finished else None, epoch=state_snapshot.get("epoch"),
                  generation=claim.generation or state_snapshot.get("nextGen"), claim=claim.writer_claim, tick_committed=finished)
    return _halt(out, report, code=code)


def _owned_tick(env, connect, source, claim, PreflightTimeout, _bounded):
    """Everything a run does while it owns the claim. Returns (exit code, report)."""
    rolled, recorded, rows = None, 0, []
    client, refused = _connect(env, connect)
    if refused:
        return refused[0], {"refused": refused[1]}
    try:
        claim.writer_claim = take_claim(client, claim.before_writer_call)   # the takeover commit (CAS)
        if hasattr(source, "run_claim"):             # 5.5 (R211): the keys of this run are written down under its own claim
            source.run_claim = claim.writer_claim
        if claim.state["epoch"] <= 0 or claim.state["inFlight"]:
            rolled = "first_run" if claim.state["epoch"] <= 0 else "abandoned_publish"
            claim.before_writer_call(inFlight=True)             # if we die here, the next owner rolls again
            epoch = start(client, claim.writer_claim)
            claim.write(epoch=epoch, nextGen=1, inFlight=False)
        epoch, next_gen = claim.state["epoch"], claim.state["nextGen"]
        claim.generation = next_gen
        if hasattr(source, "context") and env.get("LEDGER_PROTOCOL", "3") == "3":
            # v3: the freeze / baseline windows for corr and recon rows; unknown -> none published
            from ledger_client import COMMITTED
            got = client.read("freeze")
            source.context = got.result if got.kind == COMMITTED else None
            if hasattr(source, "tag_floor"):       # unknown -> the ordinary look-back; the fence then just waits
                got = client.read("tag_floor")
                source.tag_floor = got.result["from"] if got.kind == COMMITTED and got.result else None
            if hasattr(source, "coverage") and env.get("LEDGER_COVERAGE") in ("both", "only"):     # R246, off by default
                got = client.read("coverage")          # a writer that does not know it, or has it off: as before
                source.coverage = got.result if got.kind == COMMITTED else None
                source.coverage_only = env["LEDGER_COVERAGE"] == "only"
        owed = []                                                # R246: what an earlier run wanted to read and never said a word about
        if getattr(source, "coverage", None):
            since = datetime.fromisoformat(source.coverage["baselineAt"])
            owed = [x for x in _unread_items(claim.state.get("unread")) if x[2] >= since]
            claim.write(unread=_unread_text(owed + source.coverage_plan(next_gen)))      # before the first call: this run may not live to say it
        budget = claim.left() - CLAIM_MARGIN_SECONDS
        deadline = time.monotonic() + budget         # step-3i2 Medium: ONE deadline, runner and source alike


        def unread(cut_off=True):
            """This run ends without its word. A time of the first note leaves it only if its own outcome is known. If even this cannot be noted, the first note stays."""
            if getattr(source, "coverage", None):
                claim.write(unread=_unread_text(owed + source.coverage_open(cut_off)))
        try:
            rows = _bounded(lambda: list(_source_rows(source, epoch, next_gen, deadline)), budget, cap=None)
            if time.monotonic() > deadline:              # step 3i3: a result after the cutoff is discarded
                raise PreflightTimeout()
        except PreflightTimeout:
            unread()
            return 2, {"halted": "evidence source timed out", "epoch_rolled": rolled}
        except Exception:
            unread()
            return 2, {"halted": "evidence source failed", "epoch_rolled": rolled}
        unread(cut_off=False)                                    # what Fal did answer, before the first publish: should this run stop there, the next one knows it
        if _check_generations(rows, epoch, next_gen) is None:
            return 2, {"halted": "source rows are not this epoch's next generations", "epoch_rolled": rolled}
        reads, covered = getattr(source, "coverage_reads", None) or [], None
        if owed:
            reads = [(feed, kind, start, end, []) for feed, kind, start, end in owed] + list(reads)
        # the tick is the run's last word: with coverage it follows the lists, so it is a batch of its own. A late run has none
        word = rows[-1:] if rows and rows[-1].get("kind") == "tick" else []
        parts = batches(rows, epoch=epoch) if not reads else batches(rows[:len(rows) - len(word)], epoch=epoch) + [None] + (batches(word, epoch=epoch) if word else [])
        for index, batch in enumerate(parts):
            if batch is None:
                covered = cover(client, reads, now=source._tick_now, scope=source.coverage_scope(), epoch=epoch, claim=claim.writer_claim, gen=claim.state["nextGen"] - 1,
                                before_call=lambda: claim.before_writer_call())
                claim.write(unread="")                               # the writer has every one of them, as read or as failed
                continue
            claim.before_writer_call(inFlight=True)
            try:
                recorded += publish(client, epoch, batch, claim=claim.writer_claim,
                                    before_retry=lambda: claim.before_writer_call(inFlight=True))
            except CollectorHalt as exc:
                return 2, {"halted": str(exc), "batch": index, "code": exc.code, "faults": exc.faults,
                           "next_owner": "rolls_epoch", "epoch_rolled": rolled}
            claim.write(nextGen=claim.state["nextGen"] + _check_generations(batch, epoch, claim.state["nextGen"]),
                        inFlight=False)
    except ClaimLost as exc:
        return 2, {"halted": "claim lost: " + str(exc), "epoch_rolled": rolled}
    except CollectorHalt as exc:                              # collector_claim / collector_start not confirmed or refused
        return 2, {"halted": str(exc), "code": exc.code, "epoch_rolled": rolled}
    except Exception:
        return 2, {"halted": "collector state unavailable", "epoch_rolled": rolled}
    report = {"rows": len(rows), "recorded": recorded, "epoch_rolled": rolled}
    if env.get("LEDGER_COVERAGE") in ("both", "only"):        # R246: said apart from the run's own success
        report["coverage"] = {"reads": covered or [], **coverage_receipt(client, covered or [])}
        diag.emit("collector_tick", stage="coverage", epoch=epoch, generation=claim.state["nextGen"] - 1, claim=claim.writer_claim,
                  receipt_valid=report["coverage"]["complete"])
    attested = attest_open_check(client, source, claim.state["nextGen"] - 1)
    if attested is not None:
        report["attest"] = attested
    scope_fields = {"account_fp": env.get("LEDGER_ACCOUNT_FP"), "environment": env.get("LEDGER_ENVIRONMENT")}
    # A clean publish receipt establishes delivery, not validity of the provider reads.
    # Do not inspect/emit provider identifiers or row values beyond the fixed fields.
    for row in rows:
        if row.get("kind") == "obs":
            diag.emit("collector_tick", stage="observation", epoch=epoch, generation=row.get("gen"),
                      claim=claim.writer_claim, observation_ok=row.get("ok"), observation_at=row.get("receivedAt"), **scope_fields)
        elif row.get("kind") == "recon":
            # Counts of observed IDs only; the writer decides which are unmatched.
            counts = {}
            for field, key in (("requestIds", "requests"), ("billedIds", "bills")):
                try:
                    ids = json.loads(row[field])
                    if type(ids) is list:
                        counts[key] = len(ids)
                except (ValueError, TypeError, KeyError):
                    pass
            diag.emit("collector_tick", stage="reconciliation", epoch=epoch, generation=row.get("gen"),
                      claim=claim.writer_claim, read_status=row.get("readStatus") if row.get("readStatus") in
                      ("read", "unread", "key_unverified") else "invalid", **counts, **scope_fields)
        elif row.get("kind") == "tick":
            diag.emit("collector_tick", stage="completed_tick", epoch=epoch, generation=row.get("gen"),
                      claim=claim.writer_claim, tick_committed=True, tags_read=row.get("tagsRead"),
                      recorded=recorded, rows=len(rows), **scope_fields)
    diagnostics = getattr(source, "diagnostics", None)
    if diagnostics:
        report["source"] = dict(diagnostics)                  # step 3i2: surfaced, e.g. tag conflicts
    return 0, report


def collector_attest_main(client, reader, *, account, challenge_id, obs_gen):
    """v3 §10.3 key-policy attestation by the collector identity: the render key's effective policy as
    Fal's key list reports it (billing key), for one open challenge the render lane already attested.
    Returns a fixed status word. Never sends, never touches the render key."""
    from ledger_client import COMMITTED
    from ledger_evidence_source import ReadFailed, key_policy_attestation
    ch = client.read("challenge", {"challenge_id": challenge_id})
    if ch.kind != COMMITTED or ch.result.get("state") != "open" or not ch.result.get("nonce"):
        return "challenge_unavailable"
    if not ch.result.get("keyIdFp"):
        return "render_not_attested"
    try:
        reader.begin()
        try:
            got = key_policy_attestation(reader, account=account, key_id_fp=ch.result["keyIdFp"])
        finally:
            reader.end()
    except ReadFailed:
        return "key_list_unread"
    args = {"challenge_id": challenge_id, "nonce": ch.result["nonce"], "obs_gen": int(obs_gen),
            **{k: v for k, v in got.items() if v is not None}}
    o = client.command("attest_key_policy", args)
    if o.kind != COMMITTED:
        return "refused:" + str(o.code or o.kind)
    return "attested" if got["effective"] is not None else "attested_key_not_found"


def attest_open_check(client, source, obs_gen):
    """5.3: after a complete tick, the key-policy half of an activation check an administrator opened in
    Studio, once the render lane has attested. None when there is nothing to attest. A failure is reported
    and never fails the tick: the evidence was already published."""
    from ledger_client import COMMITTED
    reader, account = getattr(source, "reader", None), getattr(source, "account", None)
    if reader is None or account is None or obs_gen < 1:
        return None
    try:
        got = client.read("open_challenge")
        if got.kind != COMMITTED or got.result is None or not got.result["renderAttested"] \
                or got.result["policyAttested"]:
            return None
        return collector_attest_main(client, reader, account=account, challenge_id=got.result["challengeId"],
                                     obs_gen=obs_gen)
    except Exception:
        return "attest_error"


COLLECTOR_SETTINGS = ("LEDGER_COLLECTOR_STORAGE_ACCOUNT", "LEDGER_COLLECTOR_STATE_TABLE", "LEDGER_ACCOUNT_FP",
                      "LEDGER_ENVIRONMENT", "LEDGER_SHAPES", "AZURE_CLIENT_ID")


def validate_collector_settings(env):
    """Step-3i2 Medium: every setting the deployed collector needs, checked with NO I/O, before
    any state, writer, vault or Fal access. Raises ValueError naming nothing secret."""
    import re
    from ledger_identity import LedgerSettings
    from studio_vault_credentials import _config
    for name in COLLECTOR_SETTINGS:
        if not env.get(name):
            raise ValueError("collector setting missing")
    if not re.fullmatch(r"[a-z0-9]{3,24}", env["LEDGER_COLLECTOR_STORAGE_ACCOUNT"]) or \
            not re.fullmatch(r"[A-Za-z][A-Za-z0-9]{2,62}", env["LEDGER_COLLECTOR_STATE_TABLE"]):
        raise ValueError("collector storage settings")
    from fal_capacity_ledger import spec_digest
    from ledger_identity import require_managed_identity_backend
    shapes = json.loads(env["LEDGER_SHAPES"])
    if type(shapes) is not dict or not shapes or not all(
            type(k) is str and k and spec_digest(s) is not None for k, s in shapes.items()):
        raise ValueError("collector shapes")           # step 3i3: the ledger's own full shape validator
    if len({s["endpoint"] for s in shapes.values()}) > 50:
        raise ValueError("collector shapes")           # Fal's request-list limit: 50 endpoints per read
    require_managed_identity_backend(env)              # platform identity settings, before any client
    LedgerSettings(env)                                # writer address, audience, inventory, identity
    _config(env, "collector")                          # its own vault identity and pinned versions
    if env["AZURE_CLIENT_ID"] != env.get("STUDIO_FAL_COLLECTOR_CLIENT_ID"):
        raise ValueError("collector identity")
    return shapes


def _production_collector(env):
    """Step 3i: the deployed collector's evidence source (its own identity's pinned read keys) and
    its own state table. Any missing or invalid setting leaves source/state None -> exit 5, with
    nothing read: no state, writer, vault or Fal access (step 3i2)."""
    try:
        validate_collector_settings(env)
        from azure.data.tables import TableServiceClient
        from ledger_evidence_source import production_source
        from ledger_identity import managed_identity_credential
        table = TableServiceClient(
            endpoint=f"https://{env['LEDGER_COLLECTOR_STORAGE_ACCOUNT']}.table.core.windows.net",
            credential=managed_identity_credential(env["AZURE_CLIENT_ID"], env),
            connection_timeout=2, read_timeout=3, retry_total=0).get_table_client(env["LEDGER_COLLECTOR_STATE_TABLE"])
        return {"source": production_source(env),
                "state": TableCollectorState(table, env["LEDGER_ACCOUNT_FP"], env["LEDGER_ENVIRONMENT"])}
    except Exception:                                  # step 3i3: client construction is inside the guard too
        return {"source": None, "state": None}


def collector_attest_entry(env, args, *, connect=None, prod=None, out=sys.stdout):
    if len(args) != 1 or not args[0]:
        out.write(json.dumps({"job": "collector-attest", "refused": "challenge id required"}) + "\n")
        return 64
    prod = prod or _production_collector(env)
    if prod["source"] is None or prod["state"] is None:
        out.write(json.dumps({"job": "collector-attest", "refused": "collector settings"}) + "\n")
        return 5
    client, refused = _connect(env, connect)
    if refused:
        out.write(json.dumps({"job": "collector-attest", "refused": refused[1]}) + "\n")
        return refused[0]
    try:
        current, _ = prod["state"].load()
        obs_gen = int(current["nextGen"]) - 1
    except Exception:
        out.write(json.dumps({"job": "collector-attest", "halted": "collector state unavailable"}) + "\n")
        return 2
    if obs_gen < 1:
        out.write(json.dumps({"job": "collector-attest", "halted": "no observation yet"}) + "\n")
        return 2
    result = collector_attest_main(client, prod["source"].reader, account=prod["source"].account,
                                   challenge_id=args[0], obs_gen=obs_gen)
    out.write(json.dumps({"job": "collector-attest", "attest": result}) + "\n")
    return 0 if result.startswith("attested") else 2


def _collector_with_key_versions():
    import fal_key_jobs
    from ledger_identity import LedgerConfigError, connect
    try:
        fal_key_jobs.switched_on(os.environ)
        return fal_key_jobs.balance_reader_main(dict(os.environ), connect=connect, production=_production_collector,
                                                run=collector_main, out=sys.stdout)
    except (LedgerConfigError, fal_key_jobs.KeyVersionUnknown):
        sys.stdout.write(json.dumps({"job": "collector", "refused": "key versions"}) + "\n")
        return 3


def main(argv=None):
    job = (argv or sys.argv[1:] or [""])[0]
    if job == "settlement":
        return settlement_main()
    if job == "collector" and os.environ.get("LEDGER_KEY_VERSIONS", "0") != "0":          # 5.5 (R210); off: as before
        return _collector_with_key_versions()
    if job == "collector":
        return collector_main(**_production_collector(os.environ))
    if job == "collector-attest":                    # v3 §10.3: owner-started, one challenge
        return collector_attest_entry(os.environ, (argv or sys.argv[1:])[1:])
    sys.stderr.write("usage: ledger_jobs_main.py settlement|collector|collector-attest <challenge>\n")
    return 64


if __name__ == "__main__":
    sys.exit(main())
