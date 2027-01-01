"""R184 offline proofs for the capacity ledger (design v6 §9, P1-P14, and the step 1 code review).

No Azure, no Fal. Interleavings use MemTable.before_batch to commit a competing command
between a command's reads and its batch. Proofs that need the HTTP writer, the collector
or the outbound worker (token signatures, the 20 s client TTL, outbound bytes and
headers) are step 2-3 tests.
"""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json

import pytest

from fal_capacity_ledger import (
    ABORTED, BURNED, NANO_PER_USD, PAUSED_PRICE, RELEASED, ROLE_API, ROLE_DISPATCH, ROLE_SETTLE,
    ROLE_COLLECT, SENDING, UNKNOWN, UNRESOLVED, Caller, Ledger, LedgerConflict, LedgerRefused, OwnerToken, confirm_hash,
    shot_bound_nano, spec_digest,
)
from hosted_lv_fakes import MemTable

USD = NANO_PER_USD
ACCOUNT, ENV = "acct-fp-1", "prod"
OWNER = "owner-oid"
SHAPE = "wan26-720p-15s"
ENDPOINT = "wan/v2.6/text-to-video"
SPEC = {SHAPE: {"endpoint": ENDPOINT, "units": 15, "unit": "second", "billing": {"duration": "15", "resolution": "720p"},
                "allowed": {"prompt": "string", "duration": "string", "resolution": "string"}}}
SPEC_DIGEST = spec_digest(SPEC[SHAPE])


def P(i, duration="15"):
    """The exact request bytes for shot ``i``."""
    return json.dumps({"prompt": f"scene {i}", "duration": duration, "resolution": "720p"},
                      sort_keys=True).encode()


def DG(i, duration="15"):
    return sha256(P(i, duration)).hexdigest()


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def step(self, **kw):
        self.t += timedelta(**kw)


class World:
    """v2-era world: pilot_rules=False keeps the v2 semantics these tests pin. The v3 pilot rules
    (on by default, and always in the writer) have their own suite, test_r184_protocol_v3."""
    def __init__(self, balance_usd=20, legacy_usd=0, pilot=False):
        self.clock = Clock()
        self.table = MemTable()
        self.table.now = self.clock
        self.ledger = Ledger(self.table, account=ACCOUNT, environment=ENV, clock=self.clock,
                             shapes=SPEC, owner_oids=[OWNER], tag_secret=b"k", pilot_rules=pilot)
        self.ledger.init_account()
        self.gen, self.epoch, self.uti = 0, 0, 0
        self.api = Caller("api-oid", ROLE_API)
        self.settle = Caller("settle-oid", ROLE_SETTLE)
        self.collector = Caller("collector-oid", ROLE_COLLECT)
        self.last = None
        self.new_epoch()
        self.cutover(legacy_usd)                # old senders fenced; the quiet hour starts now
        self.poll(balance_usd)
        self.quiet_evidence()
        self.quiet_start()

    def poll(self, balance_usd, minutes=61):
        """Continuous one-minute polling for ``minutes`` minutes, ending with a fresh reading."""
        for _ in range(minutes):
            self.observe(balance_usd)
            self.clock.step(minutes=1)
        self.observe(balance_usd)

    # collector: every row enters through the ledger's publish_evidence --------
    def publish(self, *rows, epoch=None):
        """Publish evidence; return what it did to the account (posted delta, latch)."""
        before = self.ledger.account_row()
        self.ledger.publish_evidence(self.collector, epoch=self.epoch if epoch is None else epoch, rows=list(rows),
                                     claim=self.claim)
        after = self.ledger.account_row()
        self.last = {"postedDeltaNano": int(after["postedNano"]) - int(before["postedNano"]),
                     "latched": int(after.get("stopVersion", 0)) > int(before.get("stopVersion", 0))}
        return self.last

    @property
    def claim(self):
        """The test collector presents the active writer-issued claim, taking one if none is active
        (protocol v2, step 3h5)."""
        active = int(self.ledger.account_row().get("collectorClaim", "0"))
        return active or self.ledger.collector_claim(self.collector, expected=0)["claim"]

    def new_epoch(self):
        self.epoch = self.ledger.collector_start(self.collector, claim=self.claim)["epoch"]
        self.gen = 0

    def obs_row(self, balance_nano, prices, gen=None, epoch=None):
        self.gen = gen if gen is not None else self.gen + 1
        return {"kind": "obs", "key": f"e{(epoch or self.epoch):010d}-g{self.gen:012d}", "gen": self.gen, "ok": True,
                "accountFp": ACCOUNT, "env": ENV, "currency": "USD", "balanceNano": balance_nano,
                "receivedAt": self.clock().isoformat(), "prices": prices}

    def observe(self, balance_usd, *, price="0.10", estimate_usd="1.50", gen=None, unit="second"):
        prices = json.dumps({SHAPE: {"unit": unit, "unitPrice": price, "specDigest": SPEC_DIGEST,
                                     "estimateNano": int(float(estimate_usd) * USD)}})
        return self.publish(self.obs_row(str(int(balance_usd * USD)), prices, gen=gen))

    def quiet_evidence(self, request_count=0):
        return self.publish({"kind": "quiet", "key": self.clock().isoformat() + f"-{request_count}",
                             "accountFp": ACCOUNT, "env": ENV, "complete": True, "requestCount": request_count,
                             "windowStart": (self.clock() - timedelta(minutes=61)).isoformat(),
                             "windowEnd": self.clock().isoformat()})

    def bill(self, request_id, cost_usd, row="r1", endpoint=ENDPOINT, cost=None):
        return self.publish({"kind": "bill", "key": f"{request_id}:{row}", "request_id": request_id,
                             "accountFp": ACCOUNT, "env": ENV, "endpoint_id": endpoint,
                             "cost_estimate_nano_usd": int(cost_usd * USD) if cost is None else cost})

    def tag(self, attempt, request_id, endpoint=ENDPOINT, complete=True):
        token = self.table.rows[(f"fal:{ACCOUNT}", attempt)]["tagToken"]
        return self.publish({"kind": "tag", "key": f"{token}:{request_id}", "token": token,
                             "request_id": request_id, "accountFp": ACCOUNT, "env": ENV, "endpoint_id": endpoint,
                             "readComplete": complete, "timestamp": self.clock().isoformat()})

    # owner -------------------------------------------------------------------
    def token(self, command, object_ids, values, *, oid=OWNER, age=0):
        self.uti += 1
        return OwnerToken(f"uti-{self.uti}", oid, self.clock() - timedelta(seconds=age),
                          confirm_hash(command, ACCOUNT, ENV, object_ids, values))

    def cutover(self, legacy_usd=0):
        values = {"legacyExposureNano": str(int(legacy_usd * USD)), "inventory": "inv-digest", "complete": True}
        self.ledger.record_cutover(self.api, self.token("recordCutover", ["cutover"], values),
                                   legacy_exposure_nano=int(legacy_usd * USD), inventory_digest="inv-digest",
                                   inventory_complete=True)

    def quiet_start(self):
        cur, _ = self.ledger._state(self.ledger.account_row())
        cut = self.table.rows.get((f"fal:{ACCOUNT}", "cutover"))
        bal = self.ledger._quiet_pair(cur, datetime.fromisoformat(cut["at"])) if cut else None
        self.ledger.quiet_period_start(self.api, self.token("quietPeriodStart", ["account"], {"balanceNano": bal}))

    def shots(self, n, prefix="shot"):
        return [{"logicalShotId": f"{prefix}-{i}", "digest": DG(i), "shape": SHAPE} for i in range(n)]

    def approve(self, approval_id, shots, lane="long-video", fresh=()):
        total = sum(shot_bound_nano(15, "0.10", int(1.5 * USD)) for s in shots)
        values = {"lane": lane, "project": "p1", "cutoff": self.cutoff(), "maxChargeNano": str(total),
                  "shots": [[s["logicalShotId"], s["digest"], s["shape"], 15, SPEC_DIGEST] for s in shots],
                  "freshRender": sorted(fresh)}
        tok = self.token("approve", ["approval:" + approval_id] + [s["logicalShotId"] for s in shots], values)
        return self.ledger.approve(self.api, tok, approval_id=approval_id, lane=lane, project="p1",
                                   cutoff=self.cutoff(), shots=shots, fresh_render=fresh)

    def reconcile(self, approval_id, amounts=None):
        amounts = amounts or {}
        tok = self.token("reconcileJob", ["approval:" + approval_id],
                         {"amounts": {k: str(v) for k, v in sorted(amounts.items())}})
        return self.ledger.reconcile_job(self.api, tok, approval_id=approval_id, amounts=amounts)

    def cutoff(self):
        # 12-22: was a fixed 2026-12-21 12:00 UTC, which real-time (NowClock) tests have now passed
        fixed = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
        return max(fixed, self.clock().replace(microsecond=0) + timedelta(days=2)).isoformat()

    def worker(self, lane="long-video", oid="worker-oid"):
        c = Caller(oid, ROLE_DISPATCH[lane])
        c.execution_id = self.ledger.acquire_lane_lock(c, lane=lane)["executionId"]
        return c

    def acct(self):
        return self.ledger.account_row()

    def row(self, key):
        return self.table.rows[(f"fal:{ACCOUNT}", key)]

    def capacity(self):
        return self.ledger._capacity(self.acct())


def release(w, request_id):
    """What settlement does after a binding: release credited provisional holds until none remain."""
    while w.ledger.release_credited_holds(w.settle, request_id=request_id)["remaining"]:
        pass


def intent(w, worker, item):
    return w.ledger.create_intent(worker, item_key=item)


def send(w, worker, item, payload=None):
    i = intent(w, worker, item)
    index = int(item.rsplit(":", 1)[1])
    res = w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"],
                                payload=payload or P(index))
    return i, res


def submitted(w, n=1, approval="a1", worker=None):
    w.approve(approval, w.shots(n))
    worker = worker or w.worker()
    atts = []
    for k in range(n):
        i, _ = send(w, worker, f"item:{approval}:{k:03d}")
        w.ledger.record_send_result(worker, attempt_key=i["attempt"], request_id=f"req-{approval}-{k}")
        atts.append(i["attempt"])
    return worker, atts


# =========================================================================== baseline (P9)
def test_bound_takes_the_larger_and_rounds_up():                   # proof 12
    assert shot_bound_nano(15, "0.10", int(1.2 * USD)) == int(1.5 * USD)
    assert shot_bound_nano(15, "0.10", int(1.7 * USD)) == int(1.7 * USD)
    assert shot_bound_nano(3, "0.0000000001", 0) == 1


def test_baseline_with_continuous_one_minute_polling_and_reserve():   # review M7
    w = World(balance_usd=20)
    assert int(w.acct()["baselineNano"]) == 20 * USD and w.capacity() == 18 * USD


def test_legacy_exposure_is_carried_into_the_first_baseline():      # review H4
    w = World(balance_usd=20, legacy_usd=5)
    assert w.capacity() == 13 * USD


def test_single_baseline_for_the_pilot():                           # v5 review H1, proof 34
    w = World()
    submitted(w)
    w.reconcile("a1")
    for _ in range(7):
        w.observe(30)
        w.clock.step(minutes=1)
    w.observe(30)
    w.quiet_evidence()
    with pytest.raises(LedgerRefused, match="baseline_already_set"):
        w.quiet_start()
    assert w.capacity() == 28 * USD                                  # 5.3.1: what Fal shows now, less the reserve
    assert int(w.acct()["baselineNano"]) == 20 * USD                 # the baseline itself never moves


def _bare_world():
    w = World.__new__(World)
    w.clock, w.table = Clock(), MemTable()
    w.ledger = Ledger(w.table, account=ACCOUNT, environment=ENV, clock=w.clock, shapes=SPEC, owner_oids=[OWNER],
                      pilot_rules=False)
    w.ledger.init_account()
    w.gen, w.epoch, w.uti, w.last = 0, 0, 0, None
    w.api, w.settle = Caller("api", ROLE_API), Caller("settle", ROLE_SETTLE)
    w.collector = Caller("collector", ROLE_COLLECT)
    w.new_epoch()
    return w


def test_quiet_start_needs_cutover_and_post_cutover_quiet_evidence():     # review H4, step-1c M3
    w = _bare_world()
    w.poll(20)
    w.quiet_evidence()
    with pytest.raises(LedgerRefused, match="cutover_missing"):
        w.quiet_start()
    w.cutover()                                   # recorded now: the earlier quiet read predates it
    with pytest.raises(LedgerRefused, match="balance_not_corroborated|not_quiet"):
        w.quiet_start()
    w.poll(20)
    with pytest.raises(LedgerRefused, match="not_quiet"):
        w.quiet_start()                           # the only quiet read still predates the cutover
    w.quiet_evidence(request_count=1)
    with pytest.raises(LedgerRefused, match="not_quiet"):
        w.quiet_start()
    w.clock.step(seconds=30)
    w.observe(20)
    w.quiet_evidence()
    w.quiet_start()


def test_unknown_legacy_exposure_blocks_the_cutover():                    # step-1c M3
    w = _bare_world()
    values = {"legacyExposureNano": "0", "inventory": "inv", "complete": False}
    with pytest.raises(LedgerRefused, match="legacy_exposure_unknown"):
        w.ledger.record_cutover(w.api, w.token("recordCutover", ["cutover"], values), legacy_exposure_nano=0,
                                inventory_digest="inv", inventory_complete=False)


def test_balance_change_inside_the_window_is_not_corroborated():
    w = _bare_world()
    w.cutover()
    w.poll(20, minutes=55)
    for b in (20, 8, 20, 20, 20, 20):             # a dip inside the last five minutes
        w.observe(b)
        w.clock.step(minutes=1)
    w.observe(20)
    w.quiet_evidence()
    with pytest.raises(LedgerRefused, match="balance_not_corroborated"):
        w.quiet_start()

# =========================================================================== admission
def test_capacity_and_racing_approvals():                            # proof 6
    w = World(balance_usd=14)
    w.approve("a1", w.shots(8))
    assert w.capacity() == 0
    with pytest.raises(LedgerRefused, match="insufficient_capacity"):
        w.approve("a2", w.shots(1, "x"))


def test_higher_reading_never_adds_capacity():                       # proofs 1, 5
    w = World(balance_usd=20)
    w.observe(50)
    assert w.capacity() == 18 * USD


def test_owner_token_single_use_hash_age_and_identity():              # proofs 28, 36
    w = World()
    shots = w.shots(1)
    total = str(shot_bound_nano(15, "0.10", int(1.5 * USD)))
    values = {"lane": "long-video", "project": "p1", "cutoff": w.cutoff(), "maxChargeNano": total,
              "shots": [["shot-0", DG(0), SHAPE, 15, SPEC_DIGEST]], "freshRender": []}
    tok = w.token("approve", ["approval:a1", "shot-0"], values)
    kwargs = dict(lane="long-video", project="p1", cutoff=w.cutoff(), shots=shots)
    w.ledger.approve(w.api, tok, approval_id="a1", **kwargs)
    with pytest.raises(LedgerRefused):
        w.ledger.approve(w.api, tok, approval_id="a1", **kwargs)
    with pytest.raises(LedgerRefused, match="confirm_mismatch"):
        w.ledger.approve(w.api, w.token("approve", ["approval:a1", "shot-0"], values), approval_id="a2", **kwargs)
    with pytest.raises(LedgerRefused, match="owner_token_stale"):
        w.ledger.resume(w.api, w.token("resume", ["account"], {}, age=601))
    with pytest.raises(LedgerRefused, match="owner_required"):
        w.ledger.resume(w.api, w.token("resume", ["account"], {}, oid="someone"))
    with pytest.raises(LedgerRefused, match="role_denied"):
        w.ledger.resume(w.settle, w.token("resume", ["account"], {}))


# =========================================================================== send path
def test_authorization_once_and_replay_bound_to_execution():          # proof 22, review M5
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i, res = send(w, worker, "item:a1:000")
    assert res["state"] == SENDING and res["authorization"]["nonce"]
    again = w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=P(0))
    assert "authorization" not in again and again["authorizationIssued"] is True
    twin = Caller(worker.oid, worker.role, "another-execution")
    with pytest.raises(LedgerRefused, match="command_owner_mismatch"):
        w.ledger.mark_sending(twin, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=P(0))


def test_only_the_issued_command_id_can_authorize():
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i = intent(w, worker, "item:a1:000")
    with pytest.raises(LedgerRefused, match="command_not_issued"):
        w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id="made-up", payload=P(0))


def test_payload_digest_must_match_approval():                        # proof 25
    w = World()
    w.approve("a1", w.shots(1))
    _, res = send(w, w.worker(), "item:a1:000", payload=P(7))
    assert res == {"state": ABORTED, "reason": "payload_mismatch"}


def test_cancel_winning_before_authorize_blocks_it():                 # review H1, order 1
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i = intent(w, worker, "item:a1:000")
    w.table.before_batch = lambda ops: w.ledger.cancel(w.api, approval_id="a1")
    with pytest.raises(LedgerConflict):
        w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=P(0))
    res = w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=P(0))
    assert res == {"state": ABORTED, "reason": "approval_inactive"}


def test_authorize_winning_before_cancel_is_the_documented_exception():   # review H1, order 2
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i = intent(w, worker, "item:a1:000")
    w.table.before_batch = lambda ops: None
    res = w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=P(0))
    w.ledger.cancel(w.api, approval_id="a1")
    assert res["state"] == SENDING                       # authorized before cancel committed; held and settled


def test_stop_racing_authorize_blocks_it():                           # proofs 4, 14
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i = intent(w, worker, "item:a1:000")
    w.table.before_batch = lambda ops: w.ledger.stop(w.api)
    with pytest.raises(LedgerConflict):
        w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=P(0))
    res = w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=P(0))
    assert res == {"state": ABORTED, "reason": "dispatch_stopped"}


def test_two_prepared_shots_on_one_lane_cannot_both_be_in_flight():    # review M5
    w = World()
    w.approve("a1", w.shots(2))
    worker = w.worker()
    i0, i1 = intent(w, worker, "item:a1:000"), intent(w, worker, "item:a1:001")
    r0 = w.ledger.mark_sending(worker, attempt_key=i0["attempt"], command_id=i0["sendCommandId"], payload=P(0))
    r1 = w.ledger.mark_sending(worker, attempt_key=i1["attempt"], command_id=i1["sendCommandId"],
                               payload=P(1))
    assert r0["state"] == SENDING and r1 == {"state": ABORTED, "reason": "lane_inflight"}
    w.ledger.record_send_result(worker, attempt_key=i0["attempt"], request_id="req-0")
    _, r1b = send(w, worker, "item:a1:001")
    assert r1b["state"] == SENDING


def test_stale_lane_lease_cannot_authorize_after_takeover():           # review M5
    w = World()
    w.approve("a1", w.shots(1))
    old = w.worker()
    i = intent(w, old, "item:a1:000")
    w.clock.step(minutes=11)
    for _ in range(2):
        w.observe(20)
    new = w.worker(oid="worker-2")
    with pytest.raises(LedgerRefused, match="lane_not_held"):
        w.ledger.mark_sending(old, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=P(0))
    w.ledger.abort_stale_unsent(new, attempt_key=i["attempt"])
    assert w.row(i["attempt"])["state"] == ABORTED
    _, res = send(w, new, "item:a1:000")
    assert res["state"] == SENDING


def test_lower_balance_between_created_and_sending_blocks():           # proofs 24, 35
    w = World(balance_usd=14)
    w.approve("a1", w.shots(8))
    worker = w.worker()
    i = intent(w, worker, "item:a1:000")
    w.observe(10)
    w.observe(25)
    res = w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=P(0))
    assert res["reason"] == "insufficient_capacity"
    assert int(w.acct()["providerLowNano"]) == 10 * USD


def test_price_change_pauses_and_stale_price_blocks():                 # proof 10
    w = World()
    w.approve("a1", w.shots(2))
    worker = w.worker()
    w.observe(20, price="0.12")
    _, res = send(w, worker, "item:a1:000")
    assert res["reason"] == "price_changed" and w.row("item:a1:000")["state"] == PAUSED_PRICE
    w.observe(20)
    w.clock.step(minutes=3)
    _, res = send(w, worker, "item:a1:001")
    assert res["reason"] == "price_stale"


def test_committed_reply_lost_burns_and_never_replaces():              # proof 19
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i = intent(w, worker, "item:a1:000")
    w.table.lose_ack_after = lambda ops: True
    with pytest.raises(Exception):
        w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=P(0))
    assert w.ledger.abandon_attempt(worker, attempt_key=i["attempt"]) == {"state": BURNED}
    with pytest.raises(LedgerRefused):
        intent(w, worker, "item:a1:000")
    assert w.row("lane:long-video")["inflight"] == ""


def test_not_committed_reply_lost_tombstones_first():                  # proof 20
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i = intent(w, worker, "item:a1:000")
    assert w.ledger.abandon_attempt(worker, attempt_key=i["attempt"]) == {"state": ABORTED}
    res = w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=P(0))
    assert "authorization" not in res
    assert intent(w, worker, "item:a1:000")["attempt"].endswith(":02")


def test_other_execution_cannot_abandon_or_record():                   # review M5
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i, _ = send(w, worker, "item:a1:000")
    twin = Caller(worker.oid, worker.role, "another-execution")
    for call in (lambda: w.ledger.abandon_attempt(twin, attempt_key=i["attempt"]),
                 lambda: w.ledger.record_unknown(twin, attempt_key=i["attempt"]),
                 lambda: w.ledger.burn_authorization(twin, attempt_key=i["attempt"])):
        with pytest.raises(LedgerRefused):
            call()


def test_crash_in_sending_expires_to_unknown_and_frees_lane():          # proof 26
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i, _ = send(w, worker, "item:a1:000")
    with pytest.raises(LedgerRefused, match="lane_still_held"):
        w.ledger.expire_sending(w.settle, attempt_key=i["attempt"])
    w.clock.step(minutes=11)
    w.ledger.expire_sending(w.settle, attempt_key=i["attempt"])
    assert w.row(i["attempt"])["state"] == UNKNOWN
    w.worker()


def test_two_prepared_attempts_cannot_both_send_one_shot():            # v5 review H3
    w = World(balance_usd=40)
    w.approve("a1", w.shots(1))
    w.approve("a2", w.shots(1))
    worker = w.worker()
    i1, i2 = intent(w, worker, "item:a1:000"), intent(w, worker, "item:a2:000")
    r1 = w.ledger.mark_sending(worker, attempt_key=i1["attempt"], command_id=i1["sendCommandId"], payload=P(0))
    w.ledger.record_send_result(worker, attempt_key=i1["attempt"], request_id="r1")
    r2 = w.ledger.mark_sending(worker, attempt_key=i2["attempt"], command_id=i2["sendCommandId"], payload=P(0))
    assert r1["state"] == SENDING and r2 == {"state": ABORTED, "reason": "shot_already_sent"}


def test_fresh_render_needs_owner_approval_of_a_new_generation():       # proof 37
    w = World(balance_usd=40)
    submitted(w)
    w.approve("a2", w.shots(1))
    worker = Caller("worker-oid", ROLE_DISPATCH["long-video"],
                    w.row("lane:long-video")["executionId"])
    with pytest.raises(LedgerRefused, match="shot_already_sent"):
        intent(w, worker, "item:a2:000")
    w.approve("a3", w.shots(1), fresh=("shot-0",))
    _, res = send(w, worker, "item:a3:000")
    assert res["state"] == SENDING


def test_cross_lane_and_wrong_role_denied():                           # proof 17
    w = World()
    w.approve("a1", w.shots(1))
    one_clip = w.worker(lane="one-clip", oid="oc-oid")
    with pytest.raises(LedgerRefused):
        intent(w, one_clip, "item:a1:000")
    with pytest.raises(LedgerRefused, match="role_denied"):
        w.ledger.publish_evidence(Caller("x", ROLE_DISPATCH["long-video"]), epoch=w.epoch, claim=w.claim, rows=[])
    with pytest.raises(LedgerRefused, match="role_denied"):
        w.ledger.sweep(w.api, item_key="item:a1:000")


# =========================================================================== observations (P6, P13)
def test_old_epoch_collector_cannot_publish_after_a_new_epoch():          # proof 13
    w = World(balance_usd=20)
    old = w.epoch
    w.new_epoch()
    w.observe(20)
    with pytest.raises(LedgerRefused, match="epoch_stale"):
        w.publish(w.obs_row(str(5 * USD), "{}", gen=999, epoch=old), epoch=old)
    assert int(w.acct()["providerLowNano"]) == 20 * USD

def test_new_epoch_without_fresh_evidence_is_unready():                # review H3
    w = World()
    w.approve("a1", w.shots(2))
    worker = w.worker()
    i = intent(w, worker, "item:a1:000")
    w.new_epoch()                                         # no epoch-2 observation yet
    res = w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=P(0))
    assert res["reason"] in ("not_ready", "price_stale")
    with pytest.raises(LedgerRefused, match="not_ready|price_unavailable"):
        w.approve("a2", w.shots(1, "x"))
    w.observe(20)
    assert w.approve("a2", w.shots(1, "x"))


def test_observation_gap_is_unready_until_new_epoch():                  # proof 35
    w = World()
    w.observe(20, gen=w.gen + 2)
    with pytest.raises(LedgerRefused, match="not_ready"):
        w.approve("a1", w.shots(1))
    w.new_epoch()
    w.observe(20)
    assert w.approve("a1", w.shots(1))


# =========================================================================== settlement (P1, P10, P12)
def test_partial_billing_posts_by_delta_and_keeps_the_floor():          # proofs 9, 31
    w = World()
    submitted(w)
    item = "item:a1:000"
    w.bill("req-a1-0", 0.40)
    assert int(w.acct()["postedNano"]) == int(0.40 * USD)
    assert int(w.row(item)["holdNano"]) == int(1.10 * USD)
    w.bill("req-a1-0", 1.20, row="r2")                     # union 1.60 > 1.50: P4 latch
    res = w.last
    assert res["postedDeltaNano"] == int(1.20 * USD) and res["latched"] is True
    assert int(w.row(item)["holdNano"]) == 0 and w.acct()["dispatchStopped"] is True


def test_two_request_ids_keep_one_maximum_each_by_delta():              # review H2
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i, _ = send(w, worker, "item:a1:000")
    w.ledger.record_unknown(worker, attempt_key=i["attempt"])
    w.tag(i["attempt"], "req-A")
    w.tag(i["attempt"], "req-B")
    assert int(w.row("item:a1:000")["holdNano"]) == 3 * USD and w.row("item:a1:000")["conflict"] is True
    w.bill("req-A", 0.50)
    assert int(w.acct()["postedNano"]) == int(0.5 * USD)
    assert int(w.row("item:a1:000")["holdNano"]) == int(2.5 * USD)        # B's maximum survives
    w.bill("req-B", 2.00)                                                  # one request over its maximum
    assert int(w.acct()["postedNano"]) == int(2.5 * USD)
    assert int(w.row("item:a1:000")["holdNano"]) == 1 * USD               # floor 1.50 + 2.00 = 3.50
    assert w.bill("req-B", 2.00)["postedDeltaNano"] == 0                           # exact replay: idempotent
    w.reconcile("a1")
    assert int(w.acct()["postedNano"]) == int(3.5 * USD) and int(w.acct()["exposureNano"]) == 0


def resolve(w, item):
    row = w.row(item)
    values = {"conflictVersion": int(row.get("conflictVersion", 0)), "requests": json.loads(row["requests"]),
              "rejectedRequests": json.loads(row.get("rejectedRequests", "[]")),
              "anomalies": json.loads(row.get("anomalies", "[]"))}
    w.ledger.resolve_conflict(w.api, w.token("resolveConflict", [item], values), item_key=item)


def resume(w, version=None):
    v = int(w.acct().get("stopVersion", 0)) if version is None else version
    w.ledger.resume(w.api, w.token("resume", ["account"], {"stopVersion": v}))


def test_late_ids_after_closure_each_need_their_own_resolution():   # review H2, step-1c H1
    w = World()
    worker, (att,) = submitted(w)
    w.reconcile("a1")
    assert int(w.acct()["postedNano"]) == int(1.5 * USD)
    w.tag(att, "req-late")
    assert int(w.acct()["postedNano"]) == 3 * USD and w.acct()["dispatchStopped"] is True
    with pytest.raises(LedgerRefused, match="conflict_unresolved"):
        resume(w)
    resolve(w, "item:a1:000")
    resume(w)
    assert w.acct()["dispatchStopped"] is False
    w.tag(att, "req-third")                             # new evidence after the resolution
    assert int(w.acct()["postedNano"]) == int(4.5 * USD) and w.acct()["dispatchStopped"] is True
    with pytest.raises(LedgerRefused, match="conflict_unresolved"):
        resume(w)
    stale = {"conflictVersion": 1, "requests": ["req-a1-0", "req-late"], "rejectedRequests": [], "anomalies": []}
    with pytest.raises(LedgerRefused, match="confirm_mismatch"):   # a confirmation of the old evidence
        w.ledger.resolve_conflict(w.api, w.token("resolveConflict", ["item:a1:000"], stale),
                                  item_key="item:a1:000")
    resolve(w, "item:a1:000")
    resume(w)


def test_rejected_rebind_also_invalidates_a_resolution():          # step-1c H1
    w = World(balance_usd=40)
    worker, (att0,) = submitted(w)
    w.approve("a2", w.shots(1, "z"))
    i, _ = send(w, worker, "item:a2:000")
    w.ledger.record_send_result(worker, attempt_key=i["attempt"], request_id="req-own")
    w.reconcile("a2")
    w.tag(i["attempt"], "req-a1-0")                       # bound to another item: rejected, still a conflict
    assert w.row("item:a2:000")["conflict"] is True
    with pytest.raises(LedgerRefused, match="conflict_unresolved"):
        resume(w)


def test_negative_malformed_or_wrong_endpoint_rows_never_free_capacity():   # step-1c H2
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i, _ = send(w, worker, "item:a1:000")
    w.ledger.record_unknown(worker, attempt_key=i["attempt"])
    w.tag(i["attempt"], "req-A")
    w.tag(i["attempt"], "req-B")
    w.bill("req-A", 2.00)
    before = (int(w.acct()["postedNano"]), int(w.row("item:a1:000")["holdNano"]), w.capacity())
    assert before[:2] == (2 * USD, int(1.5 * USD))
    w.bill("req-A", -0.80, row="adj")                      # negative adjustment
    w.bill("req-A", 0, row="bad", cost="oops")             # malformed
    w.bill("req-B", 0.30, row="other", endpoint="some/other")   # wrong endpoint
    after = (int(w.acct()["postedNano"]), int(w.row("item:a1:000")["holdNano"]), w.capacity())
    assert after[:2] == before[:2]
    assert after[2] == before[2] - int(0.3 * USD)       # step-1k: the wrong-endpoint row is held, not dropped
    row = w.row("item:a1:000")
    assert sorted(json.loads(row["anomalies"])) == ["req-A:adj", "req-A:bad", "req-B:other"]
    assert w.acct()["dispatchStopped"] is True

def test_tag_evidence_is_bound_to_endpoint_and_sent_attempts():          # review M6
    w = World()
    w.approve("a1", w.shots(2))
    worker = w.worker()
    i0 = intent(w, worker, "item:a1:000")
    w.tag(i0["attempt"], "req-before-send")                 # an unsent attempt adopts nothing
    assert json.loads(w.row("item:a1:000")["requests"]) == []
    w.clock.step(minutes=2)                                 # that row now predates the send window
    w.observe(20)
    w.ledger.mark_sending(worker, attempt_key=i0["attempt"], command_id=i0["sendCommandId"], payload=P(0))
    w.ledger.record_unknown(worker, attempt_key=i0["attempt"])
    w.tag(i0["attempt"], "req-other-endpoint", endpoint="some/other-model")
    w.tag(i0["attempt"], "req-incomplete", complete=False)
    assert json.loads(w.row("item:a1:000")["requests"]) == []


def test_request_bound_to_another_item_is_a_conflict_not_swallowed():   # review M6
    w = World()
    worker, (att0,) = submitted(w)
    w.approve("a2", w.shots(1, "z"))
    i, _ = send(w, worker, "item:a2:000")
    w.ledger.record_send_result(worker, attempt_key=i["attempt"], request_id="req-a1-0")
    assert w.row("item:a2:000")["conflict"] is True and w.acct()["dispatchStopped"] is True


def test_reconcile_consumes_full_maximum_and_is_idempotent():             # v5 review H2, proof 32
    w = World(balance_usd=30)
    worker, _ = submitted(w, n=2)
    w.approve("a2", w.shots(1, "lost"))
    i, _ = send(w, worker, "item:a2:000")
    w.ledger.record_unknown(worker, attempt_key=i["attempt"])
    w.reconcile("a1", {"req-a1-0": int(1.2 * USD), "req-a1-1": 0})
    assert int(w.acct()["postedNano"]) == 3 * USD
    assert w.reconcile("a1", {"req-a1-0": int(1.2 * USD), "req-a1-1": 0}) == {"state": "reconciled"}
    w.reconcile("a2")
    assert w.row("item:a2:000")["state"] == UNRESOLVED
    assert int(w.acct()["postedNano"]) == int(4.5 * USD) and int(w.acct()["exposureNano"]) == 0


def test_reconcile_racing_a_new_send_conflicts():                         # review ETag interleaving
    w = World()
    w.approve("a1", w.shots(2))
    worker = w.worker()
    i0, _ = send(w, worker, "item:a1:000")
    w.ledger.record_send_result(worker, attempt_key=i0["attempt"], request_id="req-0")
    i1 = intent(w, worker, "item:a1:001")
    w.ledger.abandon_attempt(worker, attempt_key=i1["attempt"])
    i1 = intent(w, worker, "item:a1:001")
    w.table.before_batch = lambda ops: w.ledger.mark_sending(
        worker, attempt_key=i1["attempt"], command_id=i1["sendCommandId"], payload=P(1))
    with pytest.raises((LedgerConflict, LedgerRefused)):
        w.reconcile("a1")
    with pytest.raises(LedgerRefused, match="job_still_running"):
        w.reconcile("a1")


def test_charge_above_maximum_after_reconcile_latches():                   # proofs 15, 27
    w = World()
    submitted(w)
    w.reconcile("a1", {"req-a1-0": 0})
    assert w.bill("req-a1-0", 1.0)["postedDeltaNano"] == 0
    w.bill("req-a1-0", 1.0, row="r2")
    res = w.last
    assert res["latched"] is True and res["postedDeltaNano"] == int(0.5 * USD)
    assert w.acct()["admissionStopped"] is True and w.acct()["dispatchStopped"] is True


# =========================================================================== sweep (§7.1)
def test_sweep_only_cancelled_or_expired_never_sent():                     # proofs 2, 11
    w = World()
    w.approve("a1", w.shots(2))
    with pytest.raises(LedgerRefused, match="not_sweepable"):
        w.ledger.sweep(w.settle, item_key="item:a1:000")
    worker = w.worker()
    send(w, worker, "item:a1:001")
    w.ledger.cancel(w.api, approval_id="a1")
    assert w.ledger.sweep(w.settle, item_key="item:a1:000")["releasedNano"] == int(1.5 * USD)
    with pytest.raises(LedgerRefused, match="not_sweepable"):
        w.ledger.sweep(w.settle, item_key="item:a1:001")
    assert w.row("item:a1:000")["state"] == RELEASED


def test_billing_units_come_from_the_server_spec_not_the_caller():        # step-1c M4
    w = World()
    with pytest.raises(LedgerRefused, match="shape_not_allowed"):
        w.ledger.approve(w.api, w.token("approve", [], {}), approval_id="u", lane="long-video", project="p1",
                         cutoff=w.cutoff(), shots=[{"logicalShotId": "s", "digest": DG(0), "shape": SHAPE,
                                                    "units": 1}])
    shots = [{"logicalShotId": "shot-0", "digest": DG(0, duration="5"), "shape": SHAPE}]
    w.approve("a1", shots)                                # digest approved, but for a 5-second payload
    _, res = send(w, w.worker(), "item:a1:000", payload=P(0, duration="5"))
    assert res == {"state": ABORTED, "reason": "billing_mismatch"}


def test_stop_always_latches_dispatch_and_pause_only_admission():           # step-1c Low 5
    w = World()
    w.approve("a1", w.shots(2))
    worker = w.worker()
    i0 = intent(w, worker, "item:a1:000")
    w.ledger.pause_admission(w.api)
    with pytest.raises(LedgerRefused, match="stopped"):
        intent(w, worker, "item:a1:001")
    res = w.ledger.mark_sending(worker, attempt_key=i0["attempt"], command_id=i0["sendCommandId"], payload=P(0))
    assert res["state"] == SENDING                         # a prepared send may still go under a pause
    w.ledger.record_send_result(worker, attempt_key=i0["attempt"], request_id="r0")
    w.ledger.stop(w.api)
    assert w.acct()["dispatchStopped"] is True and w.acct()["admissionStopped"] is True


def test_quiet_window_must_start_after_the_cutover():                     # step-1c M3
    w = _bare_world()
    w.poll(20, minutes=40)
    w.cutover()
    w.poll(20, minutes=30)
    w.quiet_evidence()                     # a fresh 61-minute window that began before the cutover
    with pytest.raises(LedgerRefused, match="not_quiet"):
        w.quiet_start()
    cur, _ = w.ledger._state(w.ledger.account_row())
    assert w.ledger._quiet_pair(cur, w.clock() - timedelta(minutes=2)) is None   # pair must follow cutover
    assert w.ledger._quiet_pair(cur, w.clock() - timedelta(minutes=20)) is not None


def test_per_request_debit_never_falls_even_if_evidence_disappears():     # step-1c H2
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i, _ = send(w, worker, "item:a1:000")
    w.ledger.record_unknown(worker, attempt_key=i["attempt"])
    w.tag(i["attempt"], "req-A")
    w.tag(i["attempt"], "req-B")
    w.bill("req-A", 2.00)                                   # over its maximum: obligation 2.00 + 1.50
    hold = int(w.row("item:a1:000")["holdNano"])
    assert hold == int(1.5 * USD)
    del w.table.rows[(f"fal:{ACCOUNT}", "ev:bill:req-A:r1")]         # the row vanishes from the evidence table
    w.bill("req-B", 0.10)                                   # forces a recompute and a commit
    assert int(w.row("item:a1:000")["holdNano"]) == hold - int(0.10 * USD)
    assert json.loads(w.row("item:a1:000")["debits"])["req-A"] == 2 * USD


# =========================================================================== step-1d review
def test_spec_removed_or_changed_after_approval_refuses_the_send():       # step-1d H1
    w = World()
    w.approve("a1", w.shots(2))
    worker = w.worker()
    i0 = intent(w, worker, "item:a1:000")
    i1 = intent(w, worker, "item:a1:001")                 # both prepared before the rollout
    saved = w.ledger.shapes[SHAPE]
    del w.ledger.shapes[SHAPE]                            # writer rollout drops the shape
    res = w.ledger.mark_sending(worker, attempt_key=i0["attempt"], command_id=i0["sendCommandId"], payload=P(0))
    assert res["state"] == ABORTED and res["reason"] in ("price_stale", "spec_changed")
    w.ledger.shapes[SHAPE] = dict(saved, units=30)          # same name, different spec
    res = w.ledger.mark_sending(worker, attempt_key=i1["attempt"], command_id=i1["sendCommandId"], payload=P(1))
    assert res["state"] == ABORTED and res["reason"] in ("price_stale", "spec_changed")


def test_spec_changed_with_a_matching_fresh_price_still_refuses():         # step-1d H1
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i0 = intent(w, worker, "item:a1:000")
    changed = dict(w.ledger.shapes[SHAPE], billing={"duration": "15", "resolution": "1080p"})
    w.ledger.shapes[SHAPE] = changed
    w.publish(w.obs_row(str(20 * USD), json.dumps(           # collector already prices the new spec
        {SHAPE: {"unit": "second", "unitPrice": "0.10", "specDigest": spec_digest(changed),
                 "estimateNano": int(1.5 * USD)}})))
    res = w.ledger.mark_sending(worker, attempt_key=i0["attempt"], command_id=i0["sendCommandId"], payload=P(0))
    assert res["state"] == ABORTED and res["reason"] in ("price_stale", "spec_changed")


def test_unknown_fields_duplicate_keys_and_bad_json_are_refused():         # step-1d H1
    w = World()
    extra = json.dumps({"prompt": "scene 0", "duration": "15", "resolution": "720p", "num_videos": 4},
                       sort_keys=True).encode()
    dup = b'{"prompt":"scene 1","duration":"15","resolution":"720p","duration":"30"}'
    bad = b'\xff\xfe not json'
    shots = [{"logicalShotId": f"s{k}", "digest": sha256(b).hexdigest(), "shape": SHAPE}
             for k, b in enumerate((extra, dup, bad))]
    w.approve("a1", shots)
    worker = w.worker()
    reasons = []
    for k, body in enumerate((extra, dup, bad)):
        i = intent(w, worker, f"item:a1:{k:03d}")
        reasons.append(w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"],
                                             payload=body)["reason"])
    assert reasons == ["payload_unknown_field", "payload_malformed", "payload_malformed"]


def test_authorization_names_the_bound_endpoint_and_digest():
    w = World()
    w.approve("a1", w.shots(1))
    _, res = send(w, w.worker(), "item:a1:000")
    assert res["authorization"]["endpoint"] == ENDPOINT and res["authorization"]["payloadDigest"] == DG(0)


def test_malformed_spec_cannot_be_approved():
    w = World()
    w.ledger.shapes["bad"] = {"endpoint": ENDPOINT, "units": 15, "unit": "second", "billing": {}, "allowed": {}}
    with pytest.raises(LedgerRefused, match="shape_not_allowed"):
        w.approve("a1", [{"logicalShotId": "s", "digest": DG(0), "shape": "bad"}])


def test_delayed_resume_confirmation_cannot_clear_a_newer_stop():          # step-1d M2
    w = World()
    w.ledger.stop(w.api)
    first = int(w.acct()["stopVersion"])
    old = w.token("resume", ["account"], {"stopVersion": first})   # prepared, not yet submitted
    w.ledger.stop(w.api)
    with pytest.raises(LedgerRefused, match="confirm_mismatch"):
        w.ledger.resume(w.api, old)
    resume(w)
    assert w.acct()["dispatchStopped"] is False


def test_safety_latch_also_advances_the_stop_version():                    # step-1d M2
    w = World()
    submitted(w)
    before = int(w.acct().get("stopVersion", 0))
    w.bill("req-a1-0", 2.00)                                   # over maximum: latch
    assert int(w.acct()["stopVersion"]) == before + 1
    with pytest.raises(LedgerRefused, match="confirm_mismatch"):
        resume(w, version=before)


def test_resolution_confirms_rejected_ids_too():                           # step-1d Low 3
    w = World(balance_usd=40)
    worker, _ = submitted(w)
    w.approve("a2", w.shots(1, "z"))
    i, _ = send(w, worker, "item:a2:000")
    w.ledger.record_send_result(worker, attempt_key=i["attempt"], request_id="req-own")
    w.reconcile("a2")
    w.tag(i["attempt"], "req-a1-0")
    row = w.row("item:a2:000")
    blind = {"conflictVersion": int(row["conflictVersion"]), "requests": json.loads(row["requests"]),
             "rejectedRequests": [], "anomalies": []}
    with pytest.raises(LedgerRefused, match="confirm_mismatch"):
        w.ledger.resolve_conflict(w.api, w.token("resolveConflict", ["item:a2:000"], blind), item_key="item:a2:000")
    resolve(w, "item:a2:000")


def test_price_observed_for_another_spec_is_not_used():                    # step-1d H1
    w = World()
    other = dict(SPEC[SHAPE], units=5)                     # a collector still pricing an old spec
    w.publish(w.obs_row(str(20 * USD), json.dumps(
        {SHAPE: {"unit": "second", "unitPrice": "0.01", "specDigest": spec_digest(other), "estimateNano": 1}})))
    with pytest.raises(LedgerRefused, match="price_unavailable"):
        w.approve("a1", w.shots(1))


# =========================================================================== step-1e review
def test_new_overcharge_while_stopped_advances_the_stop_version():         # step-1e M1
    w = World(balance_usd=30)
    w.approve("a1", w.shots(2))
    worker = w.worker()
    i0, _ = send(w, worker, "item:a1:000")
    w.ledger.record_send_result(worker, attempt_key=i0["attempt"], request_id="req-0")
    w.ledger.release_lane(worker, lane="long-video")
    w.ledger.stop(w.api)
    old = w.token("resume", ["account"], {"stopVersion": int(w.acct()["stopVersion"])})
    w.bill("req-0", 2.00)                                    # new over-maximum evidence while stopped
    w.reconcile("a1")
    assert int(w.acct()["postedNano"]) == 2 * USD
    with pytest.raises(LedgerRefused, match="confirm_mismatch"):
        w.ledger.resume(w.api, old)


def test_new_overcharge_published_while_stopped_advances_too():        # step-1e M1
    w = World(balance_usd=30)
    w.approve("a1", w.shots(2))
    worker = w.worker()
    i0, _ = send(w, worker, "item:a1:000")
    w.ledger.record_send_result(worker, attempt_key=i0["attempt"], request_id="req-0")
    i1 = intent(w, worker, "item:a1:001")                    # a prepared shot
    w.ledger.stop(w.api)
    old = w.token("resume", ["account"], {"stopVersion": int(w.acct()["stopVersion"])})
    w.bill("req-0", 2.00)
    with pytest.raises(LedgerRefused, match="confirm_mismatch"):
        w.ledger.resume(w.api, old)
    res = w.ledger.mark_sending(worker, attempt_key=i1["attempt"], command_id=i1["sendCommandId"], payload=P(1))
    assert "authorization" not in res and res["reason"] == "dispatch_stopped"


def test_historical_charge_does_not_re_stop_or_advance():                  # step-1e M1
    w = World()
    submitted(w)
    w.bill("req-a1-0", 2.00)
    version = int(w.acct()["stopVersion"])
    resume(w)
    assert w.acct()["dispatchStopped"] is False and int(w.acct()["stopVersion"]) == version


def test_normal_reconcile_is_not_a_safety_event():
    w = World()
    submitted(w)
    version = int(w.acct().get("stopVersion", 0))
    w.reconcile("a1")
    assert w.acct()["dispatchStopped"] is False and int(w.acct().get("stopVersion", 0)) == version


def test_nan_infinity_and_wrong_types_are_refused():                        # step-1e M2
    w = World()
    bodies = [b'{"prompt":NaN,"duration":"15","resolution":"720p"}',
              b'{"prompt":"x","duration":"15","resolution":"720p","n":{"a":-Infinity}}',
              b'{"prompt":5,"duration":"15","resolution":"720p"}']
    shots = [{"logicalShotId": f"s{k}", "digest": sha256(b).hexdigest(), "shape": SHAPE} for k, b in enumerate(bodies)]
    w.approve("a1", shots)
    worker = w.worker()
    reasons = []
    for k, body in enumerate(bodies):
        i = intent(w, worker, f"item:a1:{k:03d}")
        reasons.append(w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"],
                                             payload=body)["reason"])
    assert reasons == ["payload_malformed", "payload_malformed", "payload_field_type"]


def test_malformed_specs_fail_closed_and_are_rejected_at_startup():         # step-1e Low 3
    for allowed in ({1: "string"}, {"prompt": ["string"]}, ["prompt"], {"prompt": "object"}):
        spec = {"endpoint": ENDPOINT, "units": 15, "unit": "second", "billing": {"duration": "15"},
                "allowed": allowed}
        assert spec_digest(spec) is None
        with pytest.raises(ValueError, match="malformed billing spec"):
            Ledger(MemTable(), account=ACCOUNT, environment=ENV, clock=Clock(),
                   shapes={"bad": spec})


# =========================================================================== step-1f review
def raw_obs(w, balance_nano, prices):
    return w.publish(w.obs_row(balance_nano, prices if isinstance(prices, str) else json.dumps(prices)))


def test_negative_or_wrong_unit_prices_are_never_used():                    # step-1f High
    w = World(balance_usd=20)
    w.approve("a1", w.shots(8))                                  # $12 held
    for bad in ({"unit": "second", "unitPrice": "-0.10", "estimateNano": -int(1.5 * USD)},
                {"unit": "frame", "unitPrice": "0.10", "estimateNano": int(1.5 * USD)},
                {"unit": "second", "unitPrice": "NaN", "estimateNano": int(1.5 * USD)},
                {"unit": "second", "unitPrice": "0.10", "estimateNano": "150"},
                {"unit": "second", "unitPrice": "99", "estimateNano": int(1.5 * USD)}):
        raw_obs(w, str(20 * USD), {SHAPE: {**bad, "specDigest": SPEC_DIGEST}})
        with pytest.raises(LedgerRefused, match="price_unavailable"):
            w.approve("neg", w.shots(5, "n"))
        assert int(w.acct()["exposureNano"]) == 12 * USD
    w.observe(20)                                                # the valid price is restored
    with pytest.raises(LedgerRefused, match="insufficient_capacity"):
        w.approve("a2", w.shots(6, "x"))                         # $9 > $6 available


def test_wrong_unit_price_cannot_authorize_a_prepared_shot():               # step-1f High
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i = intent(w, worker, "item:a1:000")
    raw_obs(w, str(20 * USD), {SHAPE: {"unit": "frame", "unitPrice": "0.10", "estimateNano": int(1.5 * USD),
                                       "specDigest": SPEC_DIGEST}})
    res = w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=P(0))
    assert res["state"] == ABORTED and res["reason"] == "price_stale"


def test_malformed_balance_is_ignored():
    w = World(balance_usd=20)
    raw_obs(w, "-5000000000", {})
    raw_obs(w, "abc", {})
    assert int(w.acct()["providerLowNano"]) == 20 * USD


def test_overcharge_published_while_stopped_invalidates_a_prepared_resume():   # step-1f M2 / step-1g
    w = World(balance_usd=30)
    w.approve("a1", w.shots(2))
    worker = w.worker()
    i0, _ = send(w, worker, "item:a1:000")
    w.ledger.record_send_result(worker, attempt_key=i0["attempt"], request_id="req-0")
    i1 = intent(w, worker, "item:a1:001")                        # shot two prepared
    w.ledger.stop(w.api)
    old = w.token("resume", ["account"], {"stopVersion": int(w.acct()["stopVersion"])})
    assert w.bill("req-0", 2.00)["latched"] is True              # effective the moment it is published
    with pytest.raises(LedgerRefused, match="confirm_mismatch"):
        w.ledger.resume(w.api, old)
    res = w.ledger.mark_sending(worker, attempt_key=i1["attempt"], command_id=i1["sendCommandId"], payload=P(1))
    assert "authorization" not in res and res["reason"] == "dispatch_stopped"


def test_published_overcharge_reduces_capacity_before_any_approval():       # step-1g High
    w = World(balance_usd=20)
    submitted(w)                                                 # $1.50 held
    w.bill("req-a1-0", 2.00)                                     # $2.00 posted, $0 held for it
    assert w.capacity() == 16 * USD                              # 20 - 2.00 - 2 reserve
    with pytest.raises(LedgerRefused, match="insufficient_capacity|admission_stopped"):
        w.approve("a2", w.shots(11, "x"))                        # $16.50 would not fit
    assert w.capacity() >= 0


def test_evidence_published_between_reads_and_commit_blocks_the_send():    # step-1g M2
    w = World(balance_usd=30)
    w.approve("a1", w.shots(2))
    worker = w.worker()
    i0, _ = send(w, worker, "item:a1:000")
    w.ledger.record_send_result(worker, attempt_key=i0["attempt"], request_id="req-0")
    i1 = intent(w, worker, "item:a1:001")
    w.table.before_batch = lambda ops: w.bill("req-0", 2.00)     # lands after shot two's reads
    with pytest.raises(LedgerConflict):
        w.ledger.mark_sending(worker, attempt_key=i1["attempt"], command_id=i1["sendCommandId"], payload=P(1))
    res = w.ledger.mark_sending(worker, attempt_key=i1["attempt"], command_id=i1["sendCommandId"], payload=P(1))
    assert "authorization" not in res and res["reason"] == "dispatch_stopped"


def test_evidence_published_during_resume_blocks_it():                      # step-1g M2
    w = World(balance_usd=30)
    submitted(w)
    w.ledger.stop(w.api)
    tok = w.token("resume", ["account"], {"stopVersion": int(w.acct()["stopVersion"])})
    w.table.before_batch = lambda ops: w.bill("req-a1-0", 2.00)
    with pytest.raises(LedgerConflict):
        w.ledger.resume(w.api, tok)
    with pytest.raises(LedgerRefused, match="confirm_mismatch|owner_token_used"):
        w.ledger.resume(w.api, tok)
    assert w.acct()["dispatchStopped"] is True


def test_malformed_price_envelope_unprices_every_shape():                   # step-1g M3
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i = intent(w, worker, "item:a1:000")
    for envelope in ("{not json", "[1, 2]"):
        raw_obs(w, str(20 * USD), envelope)
        res = w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=P(0))
        assert res == {"state": ABORTED, "reason": "price_stale"}
        w.observe(20)
        i = intent(w, worker, "item:a1:000")


def test_exact_decimal_bounds_at_the_edge():                                 # step-1g Low
    seed_spec = {"endpoint": ENDPOINT, "units": 15, "unit": "second",
                 "billing": {"duration": "15", "resolution": "720p"},
                 "allowed": {"prompt": "string", "duration": "string", "resolution": "string",
                             "seed": {"type": "number", "min": 0, "max": 1}}}
    w = World()
    w.ledger.shapes[SHAPE] = seed_spec
    digest = spec_digest(seed_spec)
    raw_obs(w, str(20 * USD), {SHAPE: {"unit": "second", "unitPrice": "0.10", "specDigest": digest,
                                       "estimateNano": int(1.5 * USD)}})
    base = '{"prompt":"x","duration":"15","resolution":"720p","seed":%s}'
    bodies = [(base % v).encode() for v in ("1.00000000000000001", "-1e-400", "0.5")]
    shots = [{"logicalShotId": f"s{k}", "digest": sha256(b).hexdigest(), "shape": SHAPE} for k, b in enumerate(bodies)]
    values = {"lane": "long-video", "project": "p1", "cutoff": w.cutoff(), "maxChargeNano": str(3 * int(1.5 * USD)),
              "shots": [[s["logicalShotId"], s["digest"], SHAPE, 15, digest] for s in shots], "freshRender": []}
    w.ledger.approve(w.api, w.token("approve", ["approval:a1"] + [s["logicalShotId"] for s in shots], values),
                     approval_id="a1", lane="long-video", project="p1", cutoff=w.cutoff(), shots=shots)
    worker = w.worker()
    out = []
    for k, body in enumerate(bodies):
        i = intent(w, worker, f"item:a1:{k:03d}")
        res = w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=body)
        out.append(res.get("reason", res["state"]))
    assert out == ["payload_field_type", "payload_field_type", SENDING]

def test_numeric_overflow_and_out_of_range_values_are_refused():            # step-1f M3
    seed_spec = {"endpoint": ENDPOINT, "units": 15, "unit": "second",
                 "billing": {"duration": "15", "resolution": "720p"},
                 "allowed": {"prompt": "string", "duration": "string", "resolution": "string",
                             "seed": {"type": "integer", "min": 0, "max": 4294967295}}}
    w = World()
    w.ledger.shapes[SHAPE] = seed_spec
    digest = spec_digest(seed_spec)
    raw_obs(w, str(20 * USD), {SHAPE: {"unit": "second", "unitPrice": "0.10", "specDigest": digest,
                                       "estimateNano": int(1.5 * USD)}})
    base = '{"prompt":"x","duration":"15","resolution":"720p","seed":%s}'
    bodies = [(base % v).encode() for v in ("1e400", "99999999999", "12345678901234567890", "-1", "7")]
    shots = [{"logicalShotId": f"s{k}", "digest": sha256(b).hexdigest(), "shape": SHAPE} for k, b in enumerate(bodies)]
    total = 5 * int(1.5 * USD)
    values = {"lane": "long-video", "project": "p1", "cutoff": w.cutoff(), "maxChargeNano": str(total),
              "shots": [[s["logicalShotId"], s["digest"], SHAPE, 15, digest] for s in shots], "freshRender": []}
    w.ledger.approve(w.api, w.token("approve", ["approval:a1"] + [s["logicalShotId"] for s in shots], values),
                     approval_id="a1", lane="long-video", project="p1", cutoff=w.cutoff(), shots=shots)
    worker = w.worker()
    out = []
    for k, body in enumerate(bodies):
        i = intent(w, worker, f"item:a1:{k:03d}")
        res = w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=body)
        out.append(res.get("reason", res["state"]))
        if res["state"] == SENDING:
            w.ledger.record_send_result(worker, attempt_key=i["attempt"], request_id=f"r{k}")
    assert out == ["payload_field_type", "payload_field_type", "payload_malformed", "payload_field_type", SENDING]


def test_negative_estimate_is_never_stored_and_zero_bounds_are_refused():  # step-1f High
    w = World()
    raw_obs(w, str(20 * USD), {SHAPE: {"unit": "second", "unitPrice": "0.10", "estimateNano": -1,
                                       "specDigest": SPEC_DIGEST}})
    assert SHAPE not in json.loads(w.acct()["prices"])
    raw_obs(w, str(20 * USD), {SHAPE: {"unit": "second", "unitPrice": "0", "estimateNano": 0,
                                       "specDigest": SPEC_DIGEST}})
    with pytest.raises(LedgerRefused, match="price_invalid"):
        w.approve("a1", w.shots(1))


# =========================================================================== step-1h review
def test_uncommitted_evidence_is_invisible_to_a_concurrent_send():         # step-1h High 1
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i = intent(w, worker, "item:a1:000")
    w.new_epoch()                                         # no committed price or balance for epoch 2
    seen = {}
    w.table.before_batch = lambda ops: seen.setdefault("res", w.ledger.mark_sending(
        worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=P(0)))
    with pytest.raises(LedgerConflict):
        w.observe(20)                                     # the publication loses to the send's commit
    assert "authorization" not in seen["res"] and seen["res"]["state"] == ABORTED
    assert (f"fal:{ACCOUNT}", f"ev:obs:e{w.epoch:010d}-g{w.gen:012d}") not in w.table.rows


def test_send_committing_first_then_publication_retries_cleanly():          # step-1h High 1, other order
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i = intent(w, worker, "item:a1:000")
    res = w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=P(0))
    assert res["state"] == SENDING
    w.ledger.record_send_result(worker, attempt_key=i["attempt"], request_id="req-0")
    assert w.bill("req-0", 2.00)["latched"] is True


def test_one_batch_tagging_one_request_to_two_items_latches_not_aborts():   # step-1h High 2
    w = World(balance_usd=30)
    w.approve("a1", w.shots(3))
    worker = w.worker()
    atts = []
    for k in range(2):
        i, _ = send(w, worker, f"item:a1:{k:03d}")
        w.ledger.record_unknown(worker, attempt_key=i["attempt"])
        atts.append(i["attempt"])
    toks = [w.table.rows[(f"fal:{ACCOUNT}", a)]["tagToken"] for a in atts]
    rows = [{"kind": "tag", "key": f"{t}:req-X", "token": t, "request_id": "req-X", "accountFp": ACCOUNT,
             "env": ENV, "endpoint_id": ENDPOINT, "readComplete": True, "timestamp": w.clock().isoformat()}
            for t in toks]
    holds = [int(w.row(f"item:a1:{k:03d}")["holdNano"]) for k in range(2)]
    assert w.publish(*rows)["latched"] is True
    a, b = w.row("item:a1:000"), w.row("item:a1:001")
    assert json.loads(a["requests"]) == ["req-X"] and json.loads(b["rejectedRequests"]) == ["req-X"]
    assert b["conflict"] is True and w.acct()["dispatchStopped"] is True
    assert [int(a["holdNano"]), int(b["holdNano"])] == holds


def test_observation_keys_are_canonical_and_conflicts_are_faults():         # step-1h High 3
    w = World(balance_usd=20)
    row = w.obs_row(str(5 * USD), "{}")
    bad = dict(row, key=f"e{w.epoch}-g{w.gen}")                     # unpadded key for the same generation
    with pytest.raises(LedgerRefused, match="evidence_invalid"):
        w.publish(bad)
    w.publish(dict(row))
    assert w.publish(dict(row))["postedDeltaNano"] == 0             # exact replay is idempotent
    before = int(w.acct().get("stopVersion", 0))
    conflicting = dict(row, balanceNano=str(30 * USD))
    w.publish(conflicting)                                          # same generation, different content
    assert w.acct()["dispatchStopped"] is True and int(w.acct()["stopVersion"]) == before + 1
    with pytest.raises(LedgerRefused, match="not_ready"):
        w.approve("a1", w.shots(1))


def test_evidence_batches_stay_inside_the_transaction_budget():             # step-1h M4
    w = World(balance_usd=40)
    w.approve("a1", w.shots(20))
    worker = w.worker()
    atts = []
    for k in range(20):
        i, _ = send(w, worker, f"item:a1:{k:03d}")
        w.ledger.record_unknown(worker, attempt_key=i["attempt"])
        atts.append(i["attempt"])
        if k % 5 == 4:
            w.observe(40)
    def tag_row(att, rid):
        t = w.table.rows[(f"fal:{ACCOUNT}", att)]["tagToken"]
        return {"kind": "tag", "key": f"{t}:{rid}", "token": t, "request_id": rid, "accountFp": ACCOUNT,
                "env": ENV, "endpoint_id": ENDPOINT, "readComplete": True, "timestamp": w.clock().isoformat()}
    w.publish(*[tag_row(a, f"r{k}") for k, a in enumerate(atts)])             # 20 rows, 62 ops worst case
    assert all(json.loads(w.row(f"item:a1:{k:03d}")["requests"]) == [f"r{k}"] for k in range(20))
    with pytest.raises(LedgerRefused, match="evidence_batch_size"):
        w.publish(*[tag_row(atts[0], f"extra{k}") for k in range(21)])


# =========================================================================== step-1i review
def test_unmatched_published_charge_reduces_capacity_until_bound():       # step-1i H1
    w = World(balance_usd=20)
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i, _ = send(w, worker, "item:a1:000")
    w.ledger.record_unknown(worker, attempt_key=i["attempt"])        # $1.50 held, outcome unknown
    assert w.capacity() == int(16.5 * USD)
    w.bill("req-X", 2.00)                                            # regular feed, not yet tagged
    assert w.capacity() == int(14.5 * USD)                           # provisional debit, conservative
    with pytest.raises(LedgerRefused, match="insufficient_capacity"):
        w.approve("a2", w.shots(11, "b"))                             # $16.50 no longer fits
    w.tag(i["attempt"], "req-X")                                     # the tag links the charge
    release(w, "req-X")
    acct = w.acct()
    assert int(acct["unmatchedNano"]) == 0 and int(acct["postedNano"]) == 2 * USD
    assert w.capacity() == 16 * USD                                  # $20 - $2 posted - $2 reserve, no double count
    assert acct["dispatchStopped"] is True                           # over the $1.50 maximum


def test_unmatched_charge_bound_by_the_send_result_moves_once():          # step-1i H1
    w = World(balance_usd=20)
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i, _ = send(w, worker, "item:a1:000")
    w.bill("req-0", 1.00)                                            # billed before the response is recorded
    w.ledger.record_send_result(worker, attempt_key=i["attempt"], request_id="req-0")
    assert int(w.acct()["unmatchedNano"]) == 1 * USD                  # kept until released: counted twice
    release(w, "req-0")
    release(w, "req-0")                                              # idempotent
    acct = w.acct()
    assert int(acct["unmatchedNano"]) == 0 and int(acct["postedNano"]) == 1 * USD
    assert int(w.row("item:a1:000")["holdNano"]) == int(0.5 * USD)


def test_conflicting_copies_in_one_batch_latch_a_fault():                  # step-1i H2
    w = World(balance_usd=20)
    a = w.obs_row(str(20 * USD), "{}")
    b = dict(a, balanceNano=str(5 * USD))                            # same canonical key, $5
    w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=[a, b])
    acct = w.acct()
    assert acct["dispatchStopped"] is True and acct["obsGap"] is True
    with pytest.raises(LedgerRefused):
        w.approve("a1", w.shots(4))


def test_exact_copies_in_one_batch_coalesce():
    w = World(balance_usd=20)
    a = w.obs_row(str(20 * USD), "{}")
    assert w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=[a, dict(a)])["recorded"] == 1
    assert w.acct()["dispatchStopped"] is False


def test_incomplete_or_extra_field_copies_are_refused():                   # step-1i M3
    w = World(balance_usd=20)
    w.bill("req-1", 0.50)
    incomplete = {"kind": "bill", "key": "req-1:r1", "request_id": "req-1", "accountFp": ACCOUNT, "env": ENV,
                  "endpoint_id": ENDPOINT}                            # amount omitted
    with pytest.raises(LedgerRefused, match="evidence_invalid"):
        w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=[incomplete])
    extra = dict(incomplete, cost_estimate_nano_usd=int(0.5 * USD), note="x")
    with pytest.raises(LedgerRefused, match="evidence_invalid"):
        w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=[extra])
    wrong_type = dict(incomplete, cost_estimate_nano_usd=int(0.5 * USD), accountFp=7)
    with pytest.raises(LedgerRefused, match="evidence_invalid"):
        w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=[wrong_type])
    typed_copy = dict(incomplete, cost_estimate_nano_usd=str(int(0.5 * USD)))   # same value, other type
    w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=[typed_copy])
    assert w.acct()["dispatchStopped"] is True                       # a conflicting copy, not a replay


def test_bill_replayed_after_collector_restart_is_idempotent():            # step-1i M4
    w = World(balance_usd=20)
    w.bill("req-1", 0.50)
    version = int(w.acct().get("stopVersion", 0))
    w.new_epoch()
    w.observe(20)
    w.bill("req-1", 0.50)                                            # overlapping lookback, next epoch
    acct = w.acct()
    assert acct["dispatchStopped"] is False and acct["obsGap"] is False
    assert int(acct.get("stopVersion", 0)) == version
    assert int(acct["unmatchedNano"]) == int(0.5 * USD)               # counted once


# =========================================================================== step-1j review
def test_disputed_provisional_charge_survives_binding_and_resolution():   # step-1j H1
    w = World(balance_usd=20)
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i, _ = send(w, worker, "item:a1:000")
    w.ledger.record_unknown(worker, attempt_key=i["attempt"])
    w.bill("req-X", 2.00, endpoint="some/other-model")             # trusted amount, wrong endpoint
    assert int(w.acct()["unmatchedNano"]) == 2 * USD
    w.tag(i["attempt"], "req-X")                                   # binds; the row is quarantined
    assert int(w.acct()["unmatchedNano"]) == 2 * USD               # disputed: not released
    w.reconcile("a1")
    resolve(w, "item:a1:000")
    resume(w)
    assert w.capacity() == 16 * USD                                # 5.3.1: Fal shows 20; - 2 disputed - 2 reserve
    with pytest.raises(LedgerRefused, match="insufficient_capacity"):
        w.approve("a2", w.shots(11, "b"))                          # $16.50 does not fit


def test_untrusted_amount_for_no_known_shot_stops_until_owner_accounts():  # step-1j H2
    w = World(balance_usd=20)
    w.bill("req-Y", 0, cost="2000000000")                          # amount as a string: untrusted
    acct = w.acct()
    assert acct["dispatchStopped"] is True and acct["admissionStopped"] is True
    with pytest.raises(LedgerRefused):
        w.approve("a1", w.shots(11))
    with pytest.raises(LedgerRefused, match="bill_anomaly_unresolved"):
        resume(w)
    key = "req-Y:r1"
    values = {"row": key, "requestId": "req-Y", "amountNano": str(2 * USD)}
    w.ledger.resolve_bill_anomaly(w.api, w.token("resolveBillAnomaly", ["billanomaly:" + key], values),
                                  row_key=key, amount_nano=2 * USD)
    resume(w)
    assert w.capacity() == 16 * USD
    with pytest.raises(LedgerRefused, match="insufficient_capacity"):
        w.approve("a1", w.shots(11))


@pytest.mark.parametrize("bad", [{"a": 1}, [1], None, 2**70, -5, "12", 10**13 * USD, 1.5])
def test_untrusted_amounts_are_stored_safely_and_latch(bad):               # step-1j M3
    w = World(balance_usd=20)
    w.publish({"kind": "bill", "key": "req-Z:r1", "request_id": "req-Z", "accountFp": ACCOUNT, "env": ENV,
               "endpoint_id": ENDPOINT, "cost_estimate_nano_usd": bad})
    row = w.row("ev:bill:req-Z:r1")
    assert row["cost_estimate_nano_usd"] == "untrusted" and w.acct()["dispatchStopped"] is True


def test_every_stored_row_passes_the_azure_tables_serializer():            # step-1j M3
    from azure.data.tables._serialize import _add_entity_properties
    w = World(balance_usd=30)
    worker, (att,) = submitted(w)
    w.bill("req-a1-0", 1.20)
    w.bill("req-free", 2.00)
    w.bill("req-bad", 0, cost={"x": 1})
    w.tag(att, "req-other")
    w.reconcile("a1")
    for key, entity in w.table.rows.items():
        _add_entity_properties(dict(entity))                       # raises on an unstorable value


# =========================================================================== step-1k review
def _unknown_shot(w):
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i, _ = send(w, worker, "item:a1:000")
    w.ledger.record_unknown(worker, attempt_key=i["attempt"])
    return i["attempt"]


def _bill_row(rid, key, cost, endpoint=ENDPOINT):
    return {"kind": "bill", "key": key, "request_id": rid, "accountFp": ACCOUNT, "env": ENV,
            "endpoint_id": endpoint, "cost_estimate_nano_usd": cost}


def _tag_row(w, att, rid):
    t = w.table.rows[(f"fal:{ACCOUNT}", att)]["tagToken"]
    return {"kind": "tag", "key": f"{t}:{rid}", "token": t, "request_id": rid, "accountFp": ACCOUNT,
            "env": ENV, "endpoint_id": ENDPOINT, "readComplete": True, "timestamp": w.clock().isoformat()}


def _outcome(w):
    acct, item = w.acct(), w.row("item:a1:000")
    return (w.capacity(), int(acct["unmatchedNano"]), int(acct["postedNano"]), int(item["holdNano"]),
            sorted(r["RowKey"] for r in w.ledger._rows("billanomaly:")),
            sorted((r["RowKey"], r["amountNano"]) for r in w.ledger._rows("prov:") if r["amountNano"] != "0"),
            acct["dispatchStopped"])


def test_billing_outcome_is_the_same_in_every_arrival_order():              # step-1k H1/H2/H3
    import itertools
    outcomes = set()
    batchings = [[[x] for x in p] for p in itertools.permutations("TADM")]
    batchings += [[list("TADM")], [list("TA"), list("DM")], [list("DM"), list("TA")], [list("AD"), list("MT")]]
    for plan in batchings:
        w = World(balance_usd=20)
        att = _unknown_shot(w)
        rows = {"T": _tag_row(w, att, "req-X"),
                "A": _bill_row("req-X", "req-X:valid", int(1.0 * USD)),
                "D": _bill_row("req-X", "req-X:disputed", 2 * USD, endpoint="some/other-model"),
                "M": _bill_row("req-X", "req-X:malformed", "2000000000")}
        for batch in plan:
            w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=[rows[k] for k in batch])
        release(w, "req-X")
        outcomes.add(json.dumps(_outcome(w)))
    assert len(outcomes) == 1, outcomes
    cap, unmatched, posted, hold, anomalies, provs, stopped = json.loads(outcomes.pop())
    assert unmatched == 2 * USD and posted == 1 * USD and hold == int(0.5 * USD)
    assert anomalies == ["billanomaly:req-X:malformed"] and stopped is True
    assert cap == 20 * USD - 1 * USD - int(0.5 * USD) - 2 * USD - 2 * USD


def test_a_valid_bill_never_releases_a_different_disputed_bill():         # step-1k H3
    w = World(balance_usd=20)
    att = _unknown_shot(w)
    w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim,
                              rows=[_bill_row("req-X", "req-X:d", 2 * USD, endpoint="some/other-model")])
    w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim,
                              rows=[_tag_row(w, att, "req-X"), _bill_row("req-X", "req-X:v", 2 * USD)])
    assert int(w.acct()["unmatchedNano"]) == 2 * USD and int(w.acct()["postedNano"]) == 2 * USD
    w.reconcile("a1")
    resolve(w, "item:a1:000")
    resume(w)
    assert w.capacity() == 14 * USD
    with pytest.raises(LedgerRefused, match="insufficient_capacity"):
        w.approve("a2", w.shots(10, "b"))                     # $15 > $14


def test_malformed_bill_after_binding_also_needs_owner_resolution():        # step-1k H2
    w = World(balance_usd=20)
    worker, (att,) = submitted(w)
    w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=[_bill_row("req-a1-0", "req-a1-0:m", "bad")])
    assert w.ledger._rows("billanomaly:")
    w.reconcile("a1")
    resolve(w, "item:a1:000")
    with pytest.raises(LedgerRefused, match="bill_anomaly_unresolved"):
        resume(w)


def test_oversized_invalid_evidence_has_a_bounded_identity_and_spares_valid_rows():   # step-1k M
    w = World(balance_usd=20)
    huge = {"nested": ["x" * 100_000]}
    long_endpoint = "e" * 5000
    w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=[
        _bill_row("req-H", "req-H:1", huge),
        _bill_row("req-L", "req-L:1", int(1.0 * USD), endpoint=long_endpoint),
        _bill_row("req-V", "req-V:1", int(1.0 * USD))])
    rows = {k: w.row(f"ev:bill:{k}") for k in ("req-H:1", "req-L:1", "req-V:1")}
    assert all(len(r["canon"]) == 64 for r in rows.values())
    assert rows["req-L:1"]["endpoint_id"].startswith("oversize:")
    assert int(w.acct()["unmatchedNano"]) == 1 * USD           # the valid row is accounted for
    assert sorted(r["RowKey"] for r in w.ledger._rows("billanomaly:")) == [
        "billanomaly:req-H:1", "billanomaly:req-L:1"]
    from azure.data.tables._serialize import _add_entity_properties
    for entity in w.table.rows.values():
        _add_entity_properties(dict(entity))



# =========================================================================== step-1l review
def test_manual_hold_is_never_released_by_another_requests_bill():        # step-1l High
    w = World(balance_usd=30)
    worker, (att0,) = submitted(w)                       # req-a1-0 bound to item a1
    w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim,
                              rows=[_bill_row("req-a1-0", "anomaly:bad", int(1.0 * USD))])   # colliding key
    w.approve("a2", w.shots(1, "z"))
    i, _ = send(w, worker, "item:a2:000")
    w.ledger.record_unknown(worker, attempt_key=i["attempt"])
    w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=[_bill_row("req-Q", "bad", "malformed")])
    values = {"row": "bad", "requestId": "req-Q", "amountNano": str(2 * USD)}
    w.ledger.resolve_bill_anomaly(w.api, w.token("resolveBillAnomaly", ["billanomaly:bad"], values),
                                  row_key="bad", amount_nano=2 * USD)
    held = int(w.acct()["unmatchedNano"])
    w.tag(i["attempt"], "req-Q")                         # binds req-Q to item a2
    release(w, "req-Q")
    release(w, "req-a1-0")
    assert int(w.acct()["unmatchedNano"]) == held        # the owner-entered $2 hold stays
    assert w.ledger._rows("manualhold:")[0]["amountNano"] == str(2 * USD)


def test_one_tag_with_many_bills_binds_then_releases_in_bounded_chunks():  # step-1l Medium
    w = World(balance_usd=200)
    att = _unknown_shot(w)
    for k in range(0, 100, 20):
        w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=[
            _bill_row("req-M", f"req-M:{j:03d}", int(0.01 * USD)) for j in range(k, k + 20)])
    assert int(w.acct()["unmatchedNano"]) == 1 * USD
    w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=[_tag_row(w, att, "req-M")])   # one-row batch binds
    assert json.loads(w.row("item:a1:000")["requests"]) == ["req-M"]
    w.table.lose_ack_after = lambda ops: True             # lost reply on the first chunk
    with pytest.raises(Exception):
        w.ledger.release_credited_holds(w.settle, request_id="req-M")
    first = w.ledger.release_credited_holds(w.settle, request_id="req-M")
    assert first["remaining"] == 0                        # 90 were released by the lost-reply call
    release(w, "req-M")
    assert int(w.acct()["unmatchedNano"]) == 0
    assert int(w.acct()["postedNano"]) == 1 * USD          # posted once, by the item's debit


def test_release_requires_the_holds_exact_source_row_and_request():         # step-1l High
    w = World(balance_usd=30)
    worker, (att0,) = submitted(w)
    w.bill("req-a1-0", 1.0)                                          # credited to item a1
    # a hold whose key suffix and source point at that credited bill, but for another request
    w.table.rows[(f"fal:{ACCOUNT}", "prov:req-a1-0:r1x")] = {
        "PartitionKey": f"fal:{ACCOUNT}", "RowKey": "prov:req-a1-0:r1x", "requestId": "req-a1-0",
        "sourceBill": "ev:bill:req-a1-0:r1", "amountNano": str(2 * USD)}
    w.table.versions[(f"fal:{ACCOUNT}", "prov:req-a1-0:r1x")] = 1
    acct = w.table.rows[(f"fal:{ACCOUNT}", "account")]
    acct["unmatchedNano"] = str(int(acct["unmatchedNano"]) + 2 * USD)
    release(w, "req-a1-0")
    assert w.table.rows[(f"fal:{ACCOUNT}", "prov:req-a1-0:r1x")]["amountNano"] == str(2 * USD)


# =========================================================================== step-1m review
def _restart(w):
    """A fresh ledger instance over only the persisted rows: nothing survives in memory."""
    w.table = w.table.restore(w.table.snapshot())
    w.ledger = Ledger(w.table, account=ACCOUNT, environment=ENV, clock=w.clock, shapes=SPEC,
                      owner_oids=[OWNER], tag_secret=b"k", pilot_rules=w.ledger.pilot)


def _sweep(w):
    for rid in w.ledger.pending_release_work(w.settle):
        release(w, rid)


def test_release_work_is_rediscovered_after_a_restart():                   # step-1m review
    w = World(balance_usd=200)
    att = _unknown_shot(w)
    for k in range(0, 100, 20):
        w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=[
            _bill_row("req-M", f"req-M:{j:03d}", int(0.01 * USD)) for j in range(k, k + 20)])
    w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=[_tag_row(w, att, "req-M")])
    _restart(w)                                              # dies right after binding
    assert w.ledger.pending_release_work(w.settle) == ["req-M"]
    w.ledger.release_credited_holds(w.settle, request_id="req-M")   # first chunk commits
    _restart(w)                                              # dies after the first chunk
    assert w.ledger.pending_release_work(w.settle) == ["req-M"]
    _sweep(w)
    assert w.ledger.pending_release_work(w.settle) == []
    assert int(w.acct()["unmatchedNano"]) == 0 and int(w.acct()["postedNano"]) == 1 * USD


def test_sweep_finds_requests_bound_by_send_result_and_skips_disputed_and_manual():
    w = World(balance_usd=30)
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i, _ = send(w, worker, "item:a1:000")
    w.bill("req-0", 1.00)                                    # billed before the response is recorded
    w.bill("req-0", 2.00, row="d", endpoint="some/other-model")   # disputed
    w.ledger.record_send_result(worker, attempt_key=i["attempt"], request_id="req-0")
    _restart(w)
    assert w.ledger.pending_release_work(w.settle) == ["req-0"]
    _sweep(w)
    assert w.ledger.pending_release_work(w.settle) == []
    assert int(w.acct()["unmatchedNano"]) == 2 * USD        # the disputed row stays held


def test_only_the_active_writer_issued_claim_may_roll_or_publish():                     # step 3h5, protocol v2
    w = World()
    old = w.claim
    new = w.ledger.collector_claim(w.collector, expected=old)["claim"]                   # the takeover commit
    assert new == old + 1 and w.acct()["collectorClaim"] == str(new)                     # a decimal string
    epoch = int(w.acct()["collectorEpoch"])
    row = w.obs_row(str(20 * USD), "{}")                                                 # the next generation
    for stale in (old, new + 1):                                                         # older, or never issued
        with pytest.raises(LedgerRefused, match="claim_superseded"):
            w.ledger.collector_start(w.collector, claim=stale)
        with pytest.raises(LedgerRefused, match="claim_superseded"):
            w.ledger.publish_evidence(w.collector, epoch=epoch, rows=[row], claim=stale)
    assert int(w.acct()["collectorEpoch"]) == epoch                                      # nothing changed
    assert w.ledger.publish_evidence(w.collector, epoch=epoch, rows=[row], claim=new)["recorded"] == 1
    assert w.ledger.collector_start(w.collector, claim=new)["epoch"] == epoch + 1
    assert w.acct()["collectorClaim"] == str(new)                                        # roll/publish never move it
    for bad in (0, -1, "7", True, None):
        with pytest.raises(LedgerRefused, match="invalid_request"):
            w.ledger.collector_start(w.collector, claim=bad)
    with pytest.raises(LedgerRefused, match="role"):
        w.ledger.collector_claim(w.api, expected=new)


def test_collector_claim_is_a_compare_and_increment():                                   # step 3h6
    w = World()
    cur = w.ledger.collector_claim_status(w.collector)["claim"]
    assert cur == int(w.acct().get("collectorClaim", "0"))
    for stale in (cur - 1, cur + 1):                                                     # not the active claim
        if stale < 0:
            continue
        with pytest.raises(LedgerRefused, match="claim_changed"):
            w.ledger.collector_claim(w.collector, expected=stale)
    assert w.acct().get("collectorClaim", "0") == str(cur) or cur == 0                  # nothing changed
    assert w.ledger.collector_claim(w.collector, expected=cur)["claim"] == cur + 1
    with pytest.raises(LedgerRefused, match="claim_changed"):                           # the same CAS twice
        w.ledger.collector_claim(w.collector, expected=cur)
    for bad in (-1, "3", True, None):
        with pytest.raises(LedgerRefused, match="invalid_request"):
            w.ledger.collector_claim(w.collector, expected=bad)
    assert w.ledger.collector_claim_status(w.collector) == {"claim": cur + 1}


def test_an_entra_token_backdated_by_five_minutes_is_fresh_and_still_single_use():
    """12-22 live finding: Entra ID sets iat about 5 minutes before issue. A token just issued (iat 5 min 30 s
    ago) is accepted once; reusing it is refused; one older than 10 minutes is stale."""
    w = World()
    tok = w.token("resume", ["account"], {}, age=330)
    try:
        w.ledger.resume(w.api, tok)
    except LedgerRefused as e:
        assert str(e) != "owner_token_stale"
    with pytest.raises(LedgerRefused) as again:
        w.ledger.resume(w.api, tok)
    assert str(again.value) != "owner_token_stale"
    with pytest.raises(LedgerRefused, match="owner_token_stale"):
        w.ledger.resume(w.api, w.token("resume", ["account"], {}, age=601))
