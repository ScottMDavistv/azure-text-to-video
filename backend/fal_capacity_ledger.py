"""R184: capacity-admitted Fal spend ledger. Pure state machine; never calls Fal.

Design: claude/release-5.x-R184-always-on-rendering-design-v5-2026-12-16.md (v4 body,
v5 "pilot money rules" P1-P8 override). Only the ledger writer service calls this
module; every public method is one typed command and one entity-group transaction in
the account partition ``fal:<account fingerprint>`` of the ledger table.

Pilot rules enforced here:
- P1 no automatic release; debits posted by delta; the union of billing rows is
  dollars only, never completion evidence.
- P2 per-job owner reconciliation with request-bound amounts; an attempt with no
  request ID is charged at its full maximum and never freed.
- P3 no automatic credit; a top-up re-runs ``quiet_period_start`` with zero exposure.
- P4 overcharge, late charge or tag conflict latches both stop flags.
- P6 every unapplied observation of the current epoch is folded in generation order.
- P7 owner commands carry a single-use token id (uti) and a confirm hash.
- P8 one send per logical shot across requotes unless the owner approves a fresh render.

All money is integer nano-USD, stored as decimal strings (Azure Tables Int32 limit).
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING
from hashlib import sha256
import hmac
from hmac import compare_digest
import json
import secrets
import uuid

from azure.core import MatchConditions
from azure.core.exceptions import AzureError, HttpResponseError, ResourceNotFoundError
from azure.data.tables import UpdateMode

NANO_PER_USD = 10**9
DEFAULT_RESERVE_NANO = 2 * NANO_PER_USD
BALANCE_FRESH = timedelta(minutes=10)
PRICE_FRESH_INTENT = timedelta(minutes=10)
PRICE_FRESH_SEND = timedelta(minutes=2)
AUTH_TTL_SECONDS = 20
LANE_LEASE = timedelta(minutes=10)
OWNER_TOKEN_MAX_AGE = timedelta(minutes=5)
FUTURE_SKEW = timedelta(seconds=60)
QUIET_WINDOW = timedelta(minutes=60)
QUIET_READ_GAP = timedelta(minutes=5)
MAX_SHOTS = 40
LANES = ("one-clip", "long-video")

ROLE_API = "Ledger.Api"
ROLE_OWNER = "Ledger.Owner"            # delegated; always alongside Ledger.Api
ROLE_DISPATCH = {"one-clip": "Ledger.DispatchOneClip", "long-video": "Ledger.DispatchLong"}
ROLE_SETTLE = "Ledger.Settle"

# Attempt states (design §4.1)
CREATED, SENDING, SUBMITTED, UNKNOWN, BURNED, ABORTED = (
    "created", "sending", "submitted", "unknown", "burned", "aborted_unsent")
SENT_STATES = (SENDING, SUBMITTED, UNKNOWN, BURNED)
# Item states
ADMITTED, PAUSED_PRICE, RELEASED, FINAL, UNRESOLVED, CONFLICT = (
    "admitted", "paused_price", "released", "final", "unresolved", "conflict")


class LedgerRefused(Exception):
    """A fixed, safe reason code. Nothing was written."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class LedgerConflict(LedgerRefused):
    """A concurrent change won (HTTP 412/409). Nothing was written; reread and retry."""

    def __init__(self):
        super().__init__("concurrent_update")


class LedgerAmbiguous(Exception):
    """The batch may or may not have committed. Resolve with the same commandId."""


def _utc(value):
    t = datetime.fromisoformat(value)
    if t.utcoffset() != timedelta(0):
        raise ValueError("not UTC")
    return t


def _iso(t):
    return t.astimezone(timezone.utc).isoformat()


def _n(value):
    """Decimal-string nano amount -> int (non-negative)."""
    v = int(value)
    if v < 0:
        raise ValueError("negative amount")
    return v


def shot_bound_nano(units, unit_price, estimate_nano):
    """Design §3.2 / P5: the larger of list price x units and the account estimate, rounded up."""
    listed = (Decimal(str(units)) * Decimal(str(unit_price)) * NANO_PER_USD).to_integral_value(ROUND_CEILING)
    return max(int(listed), int(estimate_nano))


def confirm_hash(command, environment, object_ids, values):
    """P7: what the Admin saw. Studio and the writer both compute it."""
    body = json.dumps({"c": command, "e": environment, "o": sorted(object_ids), "v": values},
                      sort_keys=True, separators=(",", ":"))
    return sha256(body.encode()).hexdigest()


class Caller:
    """An authenticated caller, as the writer service verified it (design §6.3)."""

    def __init__(self, oid, role, execution_id=None):
        self.oid, self.role, self.execution_id = oid, role, execution_id


class OwnerToken:
    """The Admin's single-use delegated token, already signature-checked by the service."""

    def __init__(self, uti, oid, issued_at, confirm):
        self.uti, self.oid, self.issued_at, self.confirm = uti, oid, issued_at, confirm


class Ledger:
    def __init__(self, table, *, account, environment, obs_table, clock,
                 reserve_nano=DEFAULT_RESERVE_NANO, owner_oids=(), tag_secret=b""):
        self.t, self.obs = table, obs_table
        self.account, self.env = account, environment
        self.pk = "fal:" + account
        self.clock = clock
        self.reserve = reserve_nano
        self.owner_oids = frozenset(owner_oids)
        self.tag_secret = tag_secret

    # ------------------------------------------------------------------ storage
    def _get(self, key):
        try:
            row = self.t.get_entity(partition_key=self.pk, row_key=key)
        except ResourceNotFoundError:
            return None
        return row

    def _must(self, key, code):
        row = self._get(key)
        if row is None:
            raise LedgerRefused(code)
        return row

    @staticmethod
    def _upd(row, **changes):
        entity = {k: v for k, v in row.items()}
        entity.update(changes)
        return ("update", entity, {"mode": UpdateMode.REPLACE, "etag": row.metadata["etag"],
                                   "match_condition": MatchConditions.IfNotModified})

    def _new(self, key, **fields):
        return ("create", {"PartitionKey": self.pk, "RowKey": key, **fields})

    def _audit(self, command, caller, **fields):
        return self._new("audit:" + uuid.uuid4().hex, command=command, callerOid=caller.oid,
                         at=_iso(self.clock()), detail=json.dumps(fields, sort_keys=True))

    def _commit(self, ops):
        try:
            self.t.submit_transaction(ops, retry_total=0)
        except HttpResponseError as exc:
            if getattr(exc, "status_code", None) in (409, 412):
                raise LedgerConflict() from exc
            raise LedgerAmbiguous("ledger write outcome unknown") from exc
        except AzureError as exc:
            raise LedgerAmbiguous("ledger write outcome unknown") from exc

    # ------------------------------------------------------------------ command rows
    def _replay(self, command_id, caller, payload_hash):
        row = self._get("cmd:" + command_id)
        if row is None:
            return None
        if row["callerOid"] != caller.oid:
            raise LedgerRefused("command_owner_mismatch")
        if row["payloadHash"] == "abandoned":
            return json.loads(row["result"])  # tombstone: the original can never commit now
        if row["payloadHash"] != payload_hash:
            raise LedgerRefused("command_payload_mismatch")
        return json.loads(row["result"])

    def _cmd(self, command_id, caller, payload_hash, result, command):
        return self._new("cmd:" + command_id, callerOid=caller.oid, payloadHash=payload_hash,
                         result=json.dumps(result, sort_keys=True), command=command)

    @staticmethod
    def _hash(*parts):
        return sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()

    def _role(self, caller, *roles):
        if caller.role not in roles:
            raise LedgerRefused("role_denied")

    def _owner(self, caller, token, command, object_ids, values):
        """P7: Ledger.Api caller + the Admin's fresh, single-use token with a matching confirm hash."""
        self._role(caller, ROLE_API)
        if token is None or token.oid not in self.owner_oids:
            raise LedgerRefused("owner_required")
        age = self.clock() - token.issued_at
        if age > OWNER_TOKEN_MAX_AGE or age < -FUTURE_SKEW:
            raise LedgerRefused("owner_token_stale")
        expected = confirm_hash(command, self.env, object_ids, values)
        if not compare_digest(token.confirm, expected):
            raise LedgerRefused("confirm_mismatch")
        return [self._new("uti:" + token.uti, oid=token.oid, command=command, at=_iso(self.clock()))]

    # ------------------------------------------------------------------ account and observations
    def account_row(self):
        return self._must("account", "account_missing")

    def _capacity(self, acct):
        baseline, posted = _n(acct["baselineNano"]), _n(acct["postedNano"])
        ceiling = min(baseline - posted, _n(acct["providerLowNano"]))
        return ceiling - _n(acct["exposureNano"]) - self.reserve

    def _fold_observations(self, acct):
        """P6: fold every unapplied observation of the ledger's collector epoch, in generation
        order. Returns the account changes (dict). Observations are immutable create-only rows."""
        epoch = int(acct.get("collectorEpoch", 0))
        if epoch <= 0:
            return {}
        last = int(acct.get("lastObsGeneration", 0))
        rows = [r for r in self.obs.query_entities(query_filter=f"PartitionKey eq 'obs:{self.account}'")
                if r["RowKey"].startswith(f"e{epoch:010d}-g")]
        rows.sort(key=lambda r: int(r["RowKey"].split("-g")[1]))
        changes = {}
        low = _n(acct["providerLowNano"])
        prices = json.loads(acct.get("prices", "{}"))
        now = self.clock()
        for r in rows:
            gen = int(r["RowKey"].split("-g")[1])
            if gen <= last:
                continue
            if gen != last + 1:
                changes["obsGap"] = True  # v5 review M5: a known gap is unready until a new epoch
            last = gen
            if r.get("ok") is not True or r.get("accountFp") != self.account or r.get("env") != self.env \
                    or r.get("currency") != "USD":
                continue  # a failed or foreign poll never renews freshness
            received = _utc(r["receivedAt"])
            if received - now > FUTURE_SKEW:
                continue
            balance = _n(r["balanceNano"])
            if acct.get("baselineSet") is True:
                low = min(low, balance)
            changes["lastBalanceNano"] = str(balance)
            changes["lastObsReceivedAt"] = _iso(received)
            changes["lastObsGenerationOk"] = gen
            for shape, p in json.loads(r.get("prices", "{}")).items():
                prices[shape] = {"unit": p["unit"], "unitPrice": str(p["unitPrice"]),
                                 "estimateNano": str(int(p["estimateNano"])), "receivedAt": _iso(received),
                                 "gen": gen}
            hist = json.loads(changes.get("balanceHistory", acct.get("balanceHistory", "[]")))
            hist = (hist + [[_iso(received), str(balance)]])[-4:]
            changes["balanceHistory"] = json.dumps(hist)
        if last != int(acct.get("lastObsGeneration", 0)):
            changes["lastObsGeneration"] = last
            changes["providerLowNano"] = str(low)
            changes["prices"] = json.dumps(prices, sort_keys=True)
        return changes

    def _fresh_account(self):
        """Account row plus folded observations (not yet committed) for a command transaction."""
        acct = self.account_row()
        merged = dict(acct)
        merged.update(self._fold_observations(acct))
        return acct, merged

    def _balance_fresh(self, acct):
        if acct.get("obsGap") is True:
            return False
        at = acct.get("lastObsReceivedAt")
        return at is not None and self.clock() - _utc(at) <= BALANCE_FRESH

    def _price(self, acct, shape, max_age):
        p = json.loads(acct.get("prices", "{}")).get(shape)
        if p is None or self.clock() - _utc(p["receivedAt"]) > max_age:
            return None
        return p

    def init_account(self):
        """Create the empty account row (no baseline: no admission until quiet_period_start)."""
        self._commit([self._new("account", baselineNano="0", postedNano="0", exposureNano="0",
                                providerLowNano="0", baselineSet=False, collectorEpoch=0,
                                lastObsGeneration=0, prices="{}", balanceHistory="[]",
                                admissionStopped=False, dispatchStopped=False)])

    def adopt_collector_epoch(self, caller, lease):
        """Design §2.5: advance the ledger-side fence to the lease's epoch (Settle role).
        ``lease`` is the lease row read from LvFalObs by the writer."""
        self._role(caller, ROLE_SETTLE)
        acct = self.account_row()
        epoch = int(lease["epoch"])
        if epoch <= int(acct.get("collectorEpoch", 0)):
            raise LedgerRefused("epoch_not_newer")
        if _utc(lease["expiresAt"]) <= self.clock():
            raise LedgerRefused("lease_expired")
        if lease.get("holderRole") != "collector":
            raise LedgerRefused("lease_holder_invalid")
        # The existing providerLow is carried through; a new epoch starts a clean generation run.
        self._commit([self._upd(acct, collectorEpoch=epoch, lastObsGeneration=0, obsGap=False),
                      self._audit("adoptCollectorEpoch", caller, epoch=epoch)])

    def apply_observations(self, caller):
        """Settlement's periodic backstop; commands also fold on demand."""
        self._role(caller, ROLE_SETTLE)
        acct = self.account_row()
        changes = self._fold_observations(acct)
        if changes:
            self._commit([self._upd(acct, **changes)])
        return changes

    # ------------------------------------------------------------------ owner: baseline (P3)
    def quiet_period_start(self, caller, token, *, quiet_evidence):
        """P3 / §2.3. ``quiet_evidence``: collector read of the whole account's billing events,
        {"windowStart": iso, "windowEnd": iso, "complete": bool, "requestCount": int}."""
        acct, cur = self._fresh_account()
        hist = json.loads(cur.get("balanceHistory", "[]"))
        if len(hist) < 2:
            raise LedgerRefused("need_two_readings")
        (t1, b1), (t2, b2) = hist[-2], hist[-1]
        values = {"balanceNano": b2}
        uti = self._owner(caller, token, "quietPeriodStart", ["account"], values)
        if cur.get("baselineSet") is True:
            raise LedgerRefused("baseline_already_set")  # v5 review H1: one baseline for the pilot
        if _n(cur["exposureNano"]) != 0:
            raise LedgerRefused("exposure_open")
        if self._open_items() or self._lanes_held():
            raise LedgerRefused("work_open")
        if b1 != b2 or _utc(t2) - _utc(t1) < QUIET_READ_GAP or not self._balance_fresh(cur):
            raise LedgerRefused("balance_not_corroborated")
        q = quiet_evidence
        if not (q.get("complete") is True and q.get("requestCount") == 0
                and _utc(q["windowEnd"]) - _utc(q["windowStart"]) >= QUIET_WINDOW
                and self.clock() - _utc(q["windowEnd"]) <= timedelta(minutes=5)):
            raise LedgerRefused("not_quiet")
        b = _n(b2)
        ops = uti + [self._upd(acct, **{**cur, "baselineNano": str(b), "postedNano": "0",
                                         "providerLowNano": str(b), "baselineSet": True}),
                     self._audit("quietPeriodStart", caller, balanceNano=b, oldBaseline=cur["baselineNano"],
                                 oldPosted=cur["postedNano"], uti=token.uti)]
        self._commit(ops)

    def _rows(self, prefix):
        return [r for r in self.t.query_entities(query_filter=f"PartitionKey eq '{self.pk}'")
                if r["RowKey"].startswith(prefix)]

    def _items(self):
        return [r for r in self.t.query_entities(query_filter=f"PartitionKey eq '{self.pk}'")
                if r["RowKey"].startswith("item:")]

    def _open_items(self):
        return [r for r in self._items() if r["state"] in (ADMITTED, PAUSED_PRICE, CONFLICT)
                or int(r.get("holdNano", "0")) > 0]

    def _lanes_held(self):
        now = self.clock()
        out = []
        for lane in LANES:
            row = self._get("lane:" + lane)
            if row is not None and row.get("executionId") and _utc(row["expiresAt"]) > now:
                out.append(lane)
        return out

    # ------------------------------------------------------------------ stop / resume (P4)
    def stop(self, caller, *, dispatch=True):
        self._role(caller, ROLE_API)
        acct = self.account_row()
        changes = {"admissionStopped": True}
        if dispatch:
            changes["dispatchStopped"] = True
        self._commit([self._upd(acct, **changes), self._audit("stop", caller, dispatch=dispatch)])

    def resume(self, caller, token):
        acct = self.account_row()
        uti = self._owner(caller, token, "resume", ["account"], {})
        if [r for r in self._items() if r["state"] == CONFLICT]:
            raise LedgerRefused("conflict_unreconciled")
        self._commit(uti + [self._upd(acct, admissionStopped=False, dispatchStopped=False),
                            self._audit("resume", caller, uti=token.uti)])

    # ------------------------------------------------------------------ approve = admit (§3.1)
    def approve(self, caller, token, *, approval_id, lane, project, cutoff, shots, fresh_render=()):
        """``shots``: list of {logicalShotId, digest, shape, units}. Creates the approval, one item
        per shot, and their holds, if capacity covers the total maximum. Owner command."""
        if lane not in LANES or not 1 <= len(shots) <= MAX_SHOTS:
            raise LedgerRefused("invalid_request")
        acct, cur = self._fresh_account()
        object_ids = ["approval:" + approval_id] + [s["logicalShotId"] for s in shots]
        bounds = []
        for s in shots:
            p = self._price(cur, s["shape"], PRICE_FRESH_INTENT)
            if p is None:
                raise LedgerRefused("price_unavailable")
            bounds.append(shot_bound_nano(s["units"], p["unitPrice"], p["estimateNano"]))
        total = sum(bounds)
        values = {"lane": lane, "project": project, "cutoff": cutoff, "maxChargeNano": str(total),
                  "shots": [[s["logicalShotId"], s["digest"]] for s in shots],
                  "freshRender": sorted(fresh_render)}
        uti = self._owner(caller, token, "approve", object_ids, values)
        if cur.get("baselineSet") is not True:
            raise LedgerRefused("no_baseline")
        if cur.get("admissionStopped") is True:
            raise LedgerRefused("admission_stopped")
        if not self._balance_fresh(cur):
            raise LedgerRefused("balance_stale")
        if self._get("approval:" + approval_id) is not None:
            raise LedgerRefused("approval_exists")
        if total > self._capacity(cur):
            raise LedgerRefused("insufficient_capacity")
        gens = {}
        for s in shots:
            sid = s["logicalShotId"]
            if sid in fresh_render:
                taken = [int(r["RowKey"].rsplit(":", 1)[1]) for r in self._rows("gen:" + sid + ":")]
                gens[sid] = max(taken, default=0) + 1
            else:
                gens[sid] = 0
        ops = uti + [self._upd(acct, **{**cur, "exposureNano": str(_n(cur["exposureNano"]) + total)}),
                     self._new("approval:" + approval_id, lane=lane, project=project, cutoff=cutoff,
                               state="active", maxChargeNano=str(total), ownerOid=token.oid,
                               freshRender=json.dumps(sorted(fresh_render)))]
        ops += [self._new(f"gen:{sid}:{g}", approval=approval_id) for sid, g in gens.items() if g > 0]
        for i, (s, bound) in enumerate(zip(shots, bounds)):
            p = json.loads(cur["prices"])[s["shape"]]
            ops.append(self._new(f"item:{approval_id}:{i:03d}", approval=approval_id, lane=lane,
                                 logicalShotId=s["logicalShotId"], digest=s["digest"], shape=s["shape"],
                                 units=str(s["units"]), unit=p["unit"], unitPrice=p["unitPrice"],
                                 maxChargeNano=str(bound), holdNano=str(bound), appliedDebitNano="0",
                                 state=ADMITTED, attempts=0, activeAttempt="", requestId="",
                                 renderGen=gens[s["logicalShotId"]]))
        ops.append(self._audit("approve", caller, approval=approval_id, total=total, uti=token.uti))
        self._commit(ops)
        return {"approvalId": approval_id, "maxChargeNano": total}

    def cancel(self, caller, *, approval_id):
        self._role(caller, ROLE_API)
        row = self._must("approval:" + approval_id, "approval_missing")
        self._commit([self._upd(row, state="cancelled"),
                      self._audit("cancel", caller, approval=approval_id)])

    # ------------------------------------------------------------------ lanes and attempts (§4)
    def acquire_lane_lock(self, caller, *, lane):
        self._role(caller, ROLE_DISPATCH.get(lane, "-"))
        now = self.clock()
        row = self._get("lane:" + lane)
        execution = uuid.uuid4().hex
        fields = dict(executionId=execution, holderOid=caller.oid, expiresAt=_iso(now + LANE_LEASE))
        if row is None:
            self._commit([self._new("lane:" + lane, epoch=1, **fields)])
            return {"executionId": execution, "epoch": 1}
        if row.get("executionId") and _utc(row["expiresAt"]) > now:
            raise LedgerRefused("lane_busy")
        if self._lane_sending(lane):
            raise LedgerRefused("lane_sending")
        epoch = int(row["epoch"]) + 1
        self._commit([self._upd(row, epoch=epoch, **fields)])
        return {"executionId": execution, "epoch": epoch}

    def _lane_sending(self, lane):
        return [a for a in self._attempts() if a["lane"] == lane and a["state"] == SENDING]

    def _attempts(self):
        return [r for r in self.t.query_entities(query_filter=f"PartitionKey eq '{self.pk}'")
                if r["RowKey"].startswith("attempt:")]

    def _lane_check(self, caller, lane):
        self._role(caller, ROLE_DISPATCH.get(lane, "-"))
        row = self._must("lane:" + lane, "lane_not_held")
        if (row.get("executionId") != caller.execution_id or row.get("holderOid") != caller.oid
                or _utc(row["expiresAt"]) <= self.clock()):
            raise LedgerRefused("lane_not_held")
        return row

    def _shot_guard(self, item):
        """v5 review H3: one permanent create-only guard per (logical shot, render generation),
        created atomically by the markSending that authorizes it."""
        return f"shotsent:{item['logicalShotId']}:{int(item.get('renderGen', 0))}"

    def create_intent(self, caller, *, item_key):
        item = self._must(item_key, "item_missing")
        lane = self._lane_check(caller, item["lane"])
        approval = self._must("approval:" + item["approval"], "approval_missing")
        acct, cur = self._fresh_account()
        if cur.get("admissionStopped") is True or cur.get("dispatchStopped") is True:
            raise LedgerRefused("stopped")
        if item["state"] != ADMITTED or approval["state"] != "active":
            raise LedgerRefused("item_not_admitted")
        if _utc(approval["cutoff"]) <= self.clock():
            raise LedgerRefused("cutoff_passed")
        if item.get("activeAttempt"):
            active = self._must(item["activeAttempt"], "attempt_missing")
            if active["state"] != ABORTED:
                raise LedgerRefused("attempt_open")
        if self._get(self._shot_guard(item)) is not None:
            raise LedgerRefused("shot_already_sent")
        if not self._balance_fresh(cur) or self._capacity(cur) < 0:
            raise LedgerRefused("insufficient_capacity")
        if self._price(cur, item["shape"], PRICE_FRESH_INTENT) is None:
            raise LedgerRefused("price_unavailable")
        n = int(item["attempts"]) + 1
        key = f"attempt:{item_key[5:]}:{n:02d}"
        token = self._tag(key)
        ops = [self._upd(acct, **cur), self._upd(item, attempts=n, activeAttempt=key),
               self._new(key, item=item_key, approval=item["approval"], lane=item["lane"],
                         logicalShotId=item["logicalShotId"], state=CREATED, callerOid=caller.oid,
                         executionId=caller.execution_id, laneEpoch=int(lane["epoch"]),
                         createdAt=_iso(self.clock()), tagToken=token, requestId=""),
               self._audit("createIntent", caller, attempt=key)]
        self._commit(ops)
        return {"attempt": key, "tag": "vr-op=" + token}

    def _tag(self, attempt_key):
        return hmac.new(self.tag_secret, attempt_key.encode(), sha256).hexdigest()[:24]

    def mark_sending(self, caller, *, attempt_key, command_id, payload_digest):
        """§4.2: the last check. Returns the single-use authorization only to the committing call."""
        h = self._hash("markSending", attempt_key, payload_digest)
        replay = self._replay(command_id, caller, h)
        if replay is not None:
            return replay  # state only; never a nonce
        att = self._must(attempt_key, "attempt_missing")
        item = self._must(att["item"], "item_missing")
        lane = self._lane_check(caller, att["lane"])
        if att["callerOid"] != caller.oid or att["executionId"] != caller.execution_id \
                or int(att["laneEpoch"]) != int(lane["epoch"]):
            raise LedgerRefused("attempt_owner_mismatch")
        if att["state"] != CREATED:
            raise LedgerRefused("attempt_not_created")
        approval = self._must("approval:" + item["approval"], "approval_missing")
        acct, cur = self._fresh_account()
        reason = None
        price = self._price(cur, item["shape"], PRICE_FRESH_SEND)
        if cur.get("dispatchStopped") is True:
            reason = "dispatch_stopped"
        elif approval["state"] != "active" or item["state"] != ADMITTED:
            reason = "approval_inactive"
        elif _utc(approval["cutoff"]) <= self.clock():
            reason = "cutoff_passed"
        elif self._get(self._shot_guard(item)) is not None:
            reason = "shot_already_sent"
        elif not compare_digest(str(payload_digest), item["digest"]):
            reason = "payload_mismatch"
        elif not self._balance_fresh(cur):
            reason = "balance_stale"
        elif price is None:
            reason = "price_stale"
        elif (price["unit"] != item["unit"] or price["unitPrice"] != item["unitPrice"]
              or shot_bound_nano(item["units"], price["unitPrice"], price["estimateNano"])
              > _n(item["maxChargeNano"])):
            reason = "price_changed"
        elif self._capacity(cur) < 0:
            reason = "insufficient_capacity"
        if reason is not None:
            result = {"state": ABORTED, "reason": reason}
            item_changes = {"state": PAUSED_PRICE} if reason == "price_changed" else {}
            ops = [self._upd(acct, **cur), self._upd(att, state=ABORTED, reason=reason),
                   self._cmd(command_id, caller, h, result, "markSending"),
                   self._audit("markSending", caller, attempt=attempt_key, refused=reason)]
            if item_changes:
                ops.append(self._upd(item, **item_changes))
            self._commit(ops)
            return result
        nonce = secrets.token_hex(16)
        stored = {"state": SENDING, "authorizationIssued": True}
        self._commit([self._upd(acct, **cur),
                      self._upd(att, state=SENDING, sendingAt=_iso(self.clock())),
                      self._new(self._shot_guard(item), attempt=attempt_key, approval=item["approval"]),
                      self._cmd(command_id, caller, h, stored, "markSending"),
                      self._audit("markSending", caller, attempt=attempt_key)])
        return {**stored, "authorization": {"attempt": attempt_key, "executionId": caller.execution_id,
                                            "nonce": nonce, "ttlSeconds": AUTH_TTL_SECONDS}}

    def abandon_attempt(self, caller, *, attempt_key, command_id):
        """§4.3 / P8: a lost markSending reply. Tombstone the command first; if the original
        committed, the attempt is burned (never reclassified as unsent)."""
        att = self._must(attempt_key, "attempt_missing")
        self._lane_check(caller, att["lane"])
        if att["callerOid"] != caller.oid:
            raise LedgerRefused("attempt_owner_mismatch")
        existing = self._get("cmd:" + command_id)
        if existing is None and att["state"] == CREATED:
            try:
                self._commit([self._new("cmd:" + command_id, callerOid=caller.oid, payloadHash="abandoned",
                                        result=json.dumps({"state": ABORTED, "reason": "abandoned"}),
                                        command="markSending"),
                              self._upd(att, state=ABORTED, reason="abandoned"),
                              self._audit("abandonAttempt", caller, attempt=attempt_key)])
                return {"state": ABORTED}
            except LedgerConflict:
                att = self._must(attempt_key, "attempt_missing")
                existing = self._get("cmd:" + command_id)
        if att["state"] == SENDING:
            self._commit([self._upd(att, state=BURNED, reason="reply_lost"),
                          self._audit("abandonAttempt", caller, attempt=attempt_key, burned=True)])
            return {"state": BURNED}
        return {"state": att["state"]}

    def burn_authorization(self, caller, *, attempt_key):
        att = self._must(attempt_key, "attempt_missing")
        self._lane_check(caller, att["lane"])
        if att["callerOid"] != caller.oid or att["executionId"] != caller.execution_id:
            raise LedgerRefused("attempt_owner_mismatch")
        if att["state"] != SENDING:
            raise LedgerRefused("attempt_not_sending")
        self._commit([self._upd(att, state=BURNED, reason="authorization_unused"),
                      self._audit("burnAuthorization", caller, attempt=attempt_key)])

    def record_send_result(self, caller, *, attempt_key, request_id):
        att = self._must(attempt_key, "attempt_missing")
        self._lane_check(caller, att["lane"])
        if att["callerOid"] != caller.oid or att["state"] != SENDING:
            raise LedgerRefused("attempt_not_sending")
        item = self._must(att["item"], "item_missing")
        self._commit([self._upd(att, state=SUBMITTED, requestId=request_id),
                      self._upd(item, requestId=request_id),
                      self._new("reqbind:" + request_id, item=att["item"], attempt=attempt_key),
                      self._audit("recordSendResult", caller, attempt=attempt_key, request=request_id)])

    def record_unknown(self, caller, *, attempt_key):
        att = self._must(attempt_key, "attempt_missing")
        self._lane_check(caller, att["lane"])
        if att["callerOid"] != caller.oid or att["state"] != SENDING:
            raise LedgerRefused("attempt_not_sending")
        self._commit([self._upd(att, state=UNKNOWN, reason="no_response"),
                      self._audit("recordUnknown", caller, attempt=attempt_key)])

    def release_lane(self, caller, *, lane):
        row = self._lane_check(caller, lane)
        if self._lane_sending(lane):
            raise LedgerRefused("lane_sending")
        self._commit([self._upd(row, executionId="", holderOid="")])

    def abort_stale_unsent(self, caller, *, attempt_key):
        """A dead worker's ``created`` attempt, after its lane lease expired."""
        att = self._must(attempt_key, "attempt_missing")
        self._lane_check(caller, att["lane"])
        if att["state"] != CREATED:
            raise LedgerRefused("attempt_not_created")
        if att["executionId"] == caller.execution_id:
            raise LedgerRefused("own_attempt")
        self._commit([self._upd(att, state=ABORTED, reason="stale"),
                      self._audit("abortStaleUnsent", caller, attempt=attempt_key)])

    def expire_sending(self, caller, *, attempt_key):
        """Settle role: a worker crashed in ``sending``; once its lane lease expired -> unknown."""
        self._role(caller, ROLE_SETTLE)
        att = self._must(attempt_key, "attempt_missing")
        lane = self._must("lane:" + att["lane"], "lane_missing")
        if att["state"] != SENDING:
            raise LedgerRefused("attempt_not_sending")
        if lane.get("executionId") == att["executionId"] and _utc(lane["expiresAt"]) > self.clock():
            raise LedgerRefused("lane_still_held")
        self._commit([self._upd(att, state=UNKNOWN, reason="worker_lost"),
                      self._audit("expireSending", caller, attempt=attempt_key)])

    # ------------------------------------------------------------------ settlement (P1, P2, P4)
    def _billing_rows(self, request_id):
        return [r for r in self.obs.query_entities(query_filter=f"PartitionKey eq 'bill:{self.account}'")
                if r.get("request_id") == request_id and r.get("accountFp") == self.account]

    def _debit(self, rows, endpoint):
        """P1: union of distinct row identities, dollars only."""
        seen = {}
        for r in rows:
            if r.get("endpoint_id") != endpoint:
                raise LedgerRefused("evidence_endpoint_mismatch")
            seen[r["RowKey"]] = int(r["cost_estimate_nano_usd"])
        return sum(seen.values())

    def post_debit(self, caller, *, item_key, endpoint):
        """P1: post the union debit by delta. Never releases a hold below maxCharge - debit."""
        self._role(caller, ROLE_SETTLE)
        item = self._must(item_key, "item_missing")
        request_id = item.get("requestId")
        if not request_id:
            raise LedgerRefused("no_request_id")
        bind = self._must("reqbind:" + request_id, "request_unbound")
        if bind["item"] != item_key:
            raise LedgerRefused("request_bound_elsewhere")
        debit = self._debit(self._billing_rows(request_id), endpoint)
        applied = _n(item["appliedDebitNano"])
        if debit <= applied:
            return {"postedDeltaNano": 0}
        acct = self.account_row()
        delta = debit - applied
        max_charge = _n(item["maxChargeNano"])
        hold = _n(item["holdNano"])
        new_hold = 0 if item["state"] in (FINAL, UNRESOLVED) else max(max_charge - debit, 0)
        changes = {"postedNano": str(_n(acct["postedNano"]) + delta),
                   "exposureNano": str(_n(acct["exposureNano"]) - hold + new_hold)}
        latch = debit > max_charge or item["state"] in (FINAL, UNRESOLVED)
        if latch:  # P4
            changes.update(admissionStopped=True, dispatchStopped=True)
        self._commit([self._upd(acct, **changes),
                      self._upd(item, appliedDebitNano=str(debit), holdNano=str(new_hold)),
                      self._audit("postDebit", caller, item=item_key, delta=delta, latched=latch)])
        return {"postedDeltaNano": delta, "latched": latch}

    def adopt_request_id(self, caller, *, attempt_key, request_ids):
        """§4.6 / P2 / v5 review M4: every distinct request ID found under this attempt's tag is
        accounted for. More than one -> conflict: one full maximum held (or posted, once the item
        is closed) per distinct ID, both stops latched, resume refused until reconciled."""
        self._role(caller, ROLE_SETTLE)
        att = self._must(attempt_key, "attempt_missing")
        item = self._must(att["item"], "item_missing")
        known = set(json.loads(item.get("conflictIds", "[]")))
        if att.get("requestId"):
            known.add(att["requestId"])
        ids = known | set(request_ids)
        if not request_ids or ids == known and len(ids) <= 1 and att.get("requestId"):
            return {"state": item["state"]}
        acct = self.account_row()
        max_charge = _n(item["maxChargeNano"])
        if len(ids) == 1 and not att.get("requestId"):
            rid = next(iter(ids))
            self._commit([self._upd(att, requestId=rid), self._upd(item, requestId=rid),
                          self._new("reqbind:" + rid, item=att["item"], attempt=attempt_key),
                          self._audit("adoptRequestId", caller, attempt=attempt_key, request=rid)])
            return {"state": att["state"], "requestId": rid}
        need = max_charge * len(ids)
        hold, applied = _n(item["holdNano"]), _n(item["appliedDebitNano"])
        acct_changes = {"admissionStopped": True, "dispatchStopped": True}
        if item["state"] in (FINAL, UNRESOLVED):
            extra = max(need - applied, 0)
            acct_changes["postedNano"] = str(_n(acct["postedNano"]) + extra)
            item_changes = {"appliedDebitNano": str(applied + extra), "conflictIds": json.dumps(sorted(ids))}
        else:
            new_hold = max(need - applied, hold)
            acct_changes["exposureNano"] = str(_n(acct["exposureNano"]) - hold + new_hold)
            item_changes = {"state": CONFLICT, "holdNano": str(new_hold), "conflictIds": json.dumps(sorted(ids))}
        self._commit([self._upd(item, **item_changes), self._upd(acct, **acct_changes),
                      self._audit("adoptRequestId", caller, attempt=attempt_key, conflict=sorted(ids))])
        return {"state": item_changes.get("state", item["state"]), "requests": sorted(ids)}

    def reconcile_job(self, caller, token, *, approval_id, amounts):
        """P2: owner reconciliation of a finished job. ``amounts``: {request_id: nano} as the Fal
        dashboard shows for that exact request (0 = failed, no charge)."""
        approval = self._must("approval:" + approval_id, "approval_missing")
        items = sorted((r for r in self._items() if r["approval"] == approval_id), key=lambda r: r["RowKey"])
        values = {"amounts": {k: str(v) for k, v in sorted(amounts.items())}}
        uti = self._owner(caller, token, "reconcileJob", ["approval:" + approval_id], values)
        if approval["state"] == "reconciled":
            return {"state": "reconciled"}  # whole-job idempotent
        attempts = [a for a in self._attempts() if a["approval"] == approval_id]
        if [a for a in attempts if a["state"] in (CREATED, SENDING)]:
            raise LedgerRefused("job_still_running")
        acct = self.account_row()
        posted, exposure = _n(acct["postedNano"]), _n(acct["exposureNano"])
        ops = []
        for item in items:
            if item["state"] in (FINAL, UNRESOLVED, RELEASED):
                continue
            sent = [a for a in attempts if a["item"] == item["RowKey"] and a["state"] in SENT_STATES]
            hold, applied = _n(item["holdNano"]), _n(item["appliedDebitNano"])
            requests = max(1, len(json.loads(item.get("conflictIds", "[]"))))
            if not sent:
                state, charge = RELEASED, applied
            else:
                # v5 review H2: no dashboard screen is taken as final-charge evidence in the pilot.
                # Every sent item consumes its full approved maximum (per distinct request) as an
                # internal capacity debit; the owner's amount is recorded for the audit only.
                state = FINAL if item.get("requestId") and item["state"] != CONFLICT else UNRESOLVED
                charge = max(applied, _n(item["maxChargeNano"]) * requests)
            posted += charge - applied
            exposure -= hold
            ops.append(self._upd(item, state=state, holdNano="0", appliedDebitNano=str(charge)))
        if len(ops) + 3 > 100:
            raise LedgerRefused("job_too_large")
        ops = uti + [self._upd(acct, postedNano=str(posted), exposureNano=str(exposure)),
                     self._upd(approval, state="reconciled")] + ops
        ops.append(self._audit("reconcileJob", caller, approval=approval_id, uti=token.uti, amounts=values))
        self._commit(ops)
        return {"postedNano": posted, "exposureNano": exposure}

    # ------------------------------------------------------------------ sweep (§7.1)
    def sweep(self, caller, *, item_key):
        self._role(caller, ROLE_SETTLE)
        item = self._must(item_key, "item_missing")
        approval = self._must("approval:" + item["approval"], "approval_missing")
        if item["state"] not in (ADMITTED, PAUSED_PRICE):
            raise LedgerRefused("not_sweepable")
        attempts = [a for a in self._attempts() if a["item"] == item_key]
        if any(a["state"] != ABORTED for a in attempts):
            raise LedgerRefused("not_sweepable")
        if approval["state"] != "cancelled" and _utc(approval["cutoff"]) > self.clock():
            raise LedgerRefused("not_sweepable")
        acct = self.account_row()
        hold = _n(item["holdNano"])
        self._commit([self._upd(item, state=RELEASED, holdNano="0"),
                      self._upd(acct, exposureNano=str(_n(acct["exposureNano"]) - hold)),
                      self._audit("sweep", caller, item=item_key, released=hold)])
        return {"releasedNano": hold}
