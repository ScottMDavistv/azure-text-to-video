"""R184 offline proofs for the capacity ledger (design v5 §9 and P1-P8). No Azure, no Fal."""

from datetime import datetime, timedelta, timezone

import pytest

from fal_capacity_ledger import (
    ABORTED, BURNED, CONFLICT, FINAL, NANO_PER_USD, PAUSED_PRICE, RELEASED, ROLE_API, ROLE_DISPATCH,
    ROLE_SETTLE, SENDING, SUBMITTED, UNKNOWN, UNRESOLVED, Caller, Ledger, LedgerConflict, LedgerRefused,
    OwnerToken, confirm_hash, shot_bound_nano,
)
from hosted_lv_fakes import MemTable

USD = NANO_PER_USD
ACCOUNT, ENV = "acct-fp-1", "prod"
OWNER = "owner-oid"
SHAPE = "wan26-720p-15s"


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def step(self, **kw):
        self.t += timedelta(**kw)


class World:
    def __init__(self, balance_usd=20):
        self.clock = Clock()
        self.table, self.obs = MemTable(), MemTable()
        self.ledger = Ledger(self.table, account=ACCOUNT, environment=ENV, obs_table=self.obs,
                             clock=self.clock, owner_oids=[OWNER], tag_secret=b"k")
        self.ledger.init_account()
        self.gen = 0
        self.api = Caller("api-oid", ROLE_API)
        self.settle = Caller("settle-oid", ROLE_SETTLE)
        self.uti = 0
        self.obs.create_entity({"PartitionKey": "lease", "RowKey": "lease", "epoch": 1})
        self.ledger.adopt_collector_epoch(self.settle, {"epoch": 1, "holderRole": "collector",
                                                        "expiresAt": (self.clock() + timedelta(minutes=5)).isoformat()})
        self.observe(balance_usd)
        self.clock.step(minutes=6)
        self.observe(balance_usd)
        self.quiet_start()

    # collector -------------------------------------------------------------
    def observe(self, balance_usd=None, *, balance_nano=None, price="0.10", estimate_usd="1.50", ok=True,
                epoch=1, gen=None, unit="second"):
        self.gen = gen if gen is not None else self.gen + 1
        bal = balance_nano if balance_nano is not None else int(balance_usd * USD)
        self.obs.create_entity({
            "PartitionKey": f"obs:{ACCOUNT}", "RowKey": f"e{epoch:010d}-g{self.gen:012d}", "ok": ok,
            "accountFp": ACCOUNT, "env": ENV, "currency": "USD", "balanceNano": str(bal),
            "receivedAt": self.clock().isoformat(),
            "prices": __import__("json").dumps({SHAPE: {"unit": unit, "unitPrice": price,
                                                         "estimateNano": int(float(estimate_usd) * USD)}})})

    def bill(self, request_id, cost_usd, row="r1", endpoint="wan/v2.6/text-to-video"):
        self.obs.create_entity({"PartitionKey": f"bill:{ACCOUNT}", "RowKey": f"{request_id}:{row}",
                                "request_id": request_id, "accountFp": ACCOUNT, "endpoint_id": endpoint,
                                "cost_estimate_nano_usd": int(cost_usd * USD)})

    # owner -----------------------------------------------------------------
    def token(self, command, object_ids, values, *, oid=OWNER, uti=None, age=0):
        self.uti += 1
        return OwnerToken(uti or f"uti-{self.uti}", oid, self.clock() - timedelta(seconds=age),
                          confirm_hash(command, ENV, object_ids, values))

    def quiet_start(self):
        hist = __import__("json").loads(self.ledger.account_row().get("balanceHistory", "[]"))
        acct_obs = self.ledger._fold_observations(self.ledger.account_row())
        hist = __import__("json").loads(acct_obs.get("balanceHistory", self.ledger.account_row()["balanceHistory"]))
        tok = self.token("quietPeriodStart", ["account"], {"balanceNano": hist[-1][1]})
        self.ledger.quiet_period_start(self.api, tok, quiet_evidence={
            "complete": True, "requestCount": 0,
            "windowStart": (self.clock() - timedelta(minutes=61)).isoformat(),
            "windowEnd": self.clock().isoformat()})

    def shots(self, n, prefix="shot"):
        return [{"logicalShotId": f"{prefix}-{i}", "digest": f"{i:064x}", "shape": SHAPE, "units": 15}
                for i in range(n)]

    def approve(self, approval_id, shots, lane="long-video", fresh=()):
        total = sum(shot_bound_nano(s["units"], "0.10", int(1.5 * USD)) for s in shots)
        values = {"lane": lane, "project": "p1", "cutoff": self.cutoff(), "maxChargeNano": str(total),
                  "shots": [[s["logicalShotId"], s["digest"]] for s in shots], "freshRender": sorted(fresh)}
        tok = self.token("approve", ["approval:" + approval_id] + [s["logicalShotId"] for s in shots], values)
        return self.ledger.approve(self.api, tok, approval_id=approval_id, lane=lane, project="p1",
                                   cutoff=self.cutoff(), shots=shots, fresh_render=fresh)

    def cutoff(self):
        return datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).isoformat()

    def worker(self, lane="long-video", oid="worker-oid"):
        c = Caller(oid, ROLE_DISPATCH[lane])
        c.execution_id = self.ledger.acquire_lane_lock(c, lane=lane)["executionId"]
        return c

    def acct(self):
        return self.ledger.account_row()

    def capacity(self):
        return self.ledger._capacity(self.acct())


def send_one(w, worker, item, cmd="c1"):
    att = w.ledger.create_intent(worker, item_key=item)["attempt"]
    digest = w.table.rows[(f"fal:{ACCOUNT}", item)]["digest"]
    return att, w.ledger.mark_sending(worker, attempt_key=att, command_id=cmd, payload_digest=digest)


# --------------------------------------------------------------------------- basics
def test_shot_bound_takes_the_larger_and_rounds_up():
    assert shot_bound_nano(15, "0.10", int(1.2 * USD)) == int(1.5 * USD)
    assert shot_bound_nano(15, "0.10", int(1.7 * USD)) == int(1.7 * USD)
    assert shot_bound_nano(3, "0.0000000001", 0) == 1  # proof 12: rounds up


def test_no_admission_without_baseline():
    w = World.__new__(World)
    w.clock, w.table, w.obs = Clock(), MemTable(), MemTable()
    w.ledger = Ledger(w.table, account=ACCOUNT, environment=ENV, obs_table=w.obs, clock=w.clock,
                      owner_oids=[OWNER])
    w.ledger.init_account()
    w.api, w.uti, w.gen = Caller("api", ROLE_API), 0, 0
    with pytest.raises(LedgerRefused):
        w.approve("a1", w.shots(1))


def test_capacity_and_reserve():
    w = World(balance_usd=20)
    assert w.capacity() == 18 * USD                         # $20 - $2 reserve
    w.approve("a1", w.shots(8))                             # 8 x $1.50 = $12
    assert w.capacity() == 6 * USD
    with pytest.raises(LedgerRefused, match="insufficient_capacity"):
        w.approve("a2", w.shots(5, "other"))                # $7.50 > $6


def test_racing_approvals_exactly_one_wins():               # proof 6
    w = World(balance_usd=14)
    w.approve("a1", w.shots(8))
    with pytest.raises(LedgerRefused):
        w.approve("a2", w.shots(1, "x"))


# --------------------------------------------------------------------------- send path
def test_happy_send_and_single_use_authorization():        # proof 22
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    att, res = send_one(w, worker, "item:a1:000")
    assert res["state"] == SENDING and res["authorization"]["nonce"]
    replay = w.ledger.mark_sending(worker, attempt_key=att, command_id="c1",
                                   payload_digest=f"{0:064x}")
    assert "authorization" not in replay and replay["authorizationIssued"] is True
    other = Caller("other-oid", ROLE_DISPATCH["long-video"], worker.execution_id)
    with pytest.raises(LedgerRefused):
        w.ledger.mark_sending(other, attempt_key=att, command_id="c1", payload_digest=f"{0:064x}")


def test_payload_digest_must_match_approval():               # proof 25
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    att = w.ledger.create_intent(worker, item_key="item:a1:000")["attempt"]
    res = w.ledger.mark_sending(worker, attempt_key=att, command_id="c1", payload_digest="f" * 64)
    assert res == {"state": ABORTED, "reason": "payload_mismatch"}


def test_stop_before_sending_aborts_without_authorization():  # proofs 4, 14
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    att = w.ledger.create_intent(worker, item_key="item:a1:000")["attempt"]
    w.ledger.stop(w.api)
    res = w.ledger.mark_sending(worker, attempt_key=att, command_id="c1", payload_digest=f"{0:064x}")
    assert res["state"] == ABORTED and "authorization" not in res


def test_lower_balance_between_created_and_sending_blocks():  # proofs 24, 35
    w = World(balance_usd=14)
    w.approve("a1", w.shots(8))                     # exactly fills: 14 - 2 - 12 = 0
    worker = w.worker()
    att = w.ledger.create_intent(worker, item_key="item:a1:000")["attempt"]
    w.observe(10)                                   # a $10 reading, then a $25 reading
    w.observe(25)
    res = w.ledger.mark_sending(worker, attempt_key=att, command_id="c1", payload_digest=f"{0:064x}")
    assert res["reason"] == "insufficient_capacity"
    assert int(w.acct()["providerLowNano"]) == 10 * USD   # the low was folded, not skipped


def test_price_change_pauses_the_job():                     # proof 10
    w = World()
    w.approve("a1", w.shots(3))
    worker = w.worker()
    w.observe(20, price="0.12")
    att = w.ledger.create_intent(worker, item_key="item:a1:000")["attempt"]
    res = w.ledger.mark_sending(worker, attempt_key=att, command_id="c1", payload_digest=f"{0:064x}")
    assert res["reason"] == "price_changed"
    assert w.table.rows[(f"fal:{ACCOUNT}", "item:a1:000")]["state"] == PAUSED_PRICE


def test_stale_price_blocks_send():
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    att = w.ledger.create_intent(worker, item_key="item:a1:000")["attempt"]
    w.clock.step(minutes=3)
    res = w.ledger.mark_sending(worker, attempt_key=att, command_id="c1", payload_digest=f"{0:064x}")
    assert res["reason"] in ("price_stale", "balance_stale")


def test_committed_reply_lost_burns_never_unsent():          # proof 19
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    att = w.ledger.create_intent(worker, item_key="item:a1:000")["attempt"]
    w.table.lose_ack_after = lambda ops: True
    with pytest.raises(Exception):
        w.ledger.mark_sending(worker, attempt_key=att, command_id="c1", payload_digest=f"{0:064x}")
    assert w.ledger.abandon_attempt(worker, attempt_key=att, command_id="c1") == {"state": BURNED}
    with pytest.raises(LedgerRefused):                       # never replaced
        w.ledger.create_intent(worker, item_key="item:a1:000")


def test_not_committed_reply_lost_tombstones_first():          # proof 20
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    att = w.ledger.create_intent(worker, item_key="item:a1:000")["attempt"]
    assert w.ledger.abandon_attempt(worker, attempt_key=att, command_id="c1") == {"state": ABORTED}
    # the delayed original markSending now finds the tombstone and cannot authorize
    res = w.ledger.mark_sending(worker, attempt_key=att, command_id="c1", payload_digest=f"{0:064x}")
    assert "authorization" not in res
    # a fresh attempt is allowed: nothing was ever sent
    assert w.ledger.create_intent(worker, item_key="item:a1:000")["attempt"].endswith(":02")


def test_crash_in_sending_expires_to_unknown_and_frees_lane():   # proof 26
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    att, _ = send_one(w, worker, "item:a1:000")
    with pytest.raises(LedgerRefused, match="lane_still_held"):
        w.ledger.expire_sending(w.settle, attempt_key=att)
    w.clock.step(minutes=11)
    w.ledger.expire_sending(w.settle, attempt_key=att)
    assert w.table.rows[(f"fal:{ACCOUNT}", att)]["state"] == UNKNOWN
    w.worker()                                                     # lane free again


def test_one_send_per_logical_shot_across_requotes():          # proof 37 / P8
    w = World(balance_usd=40)
    w.approve("a1", w.shots(1))
    worker = w.worker()
    att, _ = send_one(w, worker, "item:a1:000")
    w.ledger.record_send_result(worker, attempt_key=att, request_id="req-1")
    w.approve("a2", w.shots(1))                                    # requote, same logical shot
    with pytest.raises(LedgerRefused, match="shot_already_sent"):
        w.ledger.create_intent(worker, item_key="item:a2:000")
    w.approve("a3", w.shots(1), fresh=("shot-0",))                 # owner approves a fresh render
    assert w.ledger.create_intent(worker, item_key="item:a3:000")["attempt"]


def test_cross_lane_and_wrong_role_denied():                     # proof 17
    w = World()
    w.approve("a1", w.shots(1))
    one_clip = w.worker(lane="one-clip", oid="oc-oid")
    with pytest.raises(LedgerRefused):
        w.ledger.create_intent(one_clip, item_key="item:a1:000")
    with pytest.raises(LedgerRefused, match="role_denied"):
        w.ledger.post_debit(Caller("x", ROLE_DISPATCH["long-video"]), item_key="item:a1:000", endpoint="e")
    with pytest.raises(LedgerRefused, match="role_denied"):
        w.ledger.sweep(w.api, item_key="item:a1:000")


# --------------------------------------------------------------------------- owner binding (P7)
def test_owner_token_single_use_and_confirm_hash():              # proofs 28, 36
    w = World()
    shots = w.shots(1)
    total = shot_bound_nano(15, "0.10", int(1.5 * USD))
    values = {"lane": "long-video", "project": "p1", "cutoff": w.cutoff(), "maxChargeNano": str(total),
              "shots": [[s["logicalShotId"], s["digest"]] for s in shots], "freshRender": []}
    tok = w.token("approve", ["approval:a1", "shot-0"], values)
    w.ledger.approve(w.api, tok, approval_id="a1", lane="long-video", project="p1", cutoff=w.cutoff(), shots=shots)
    with pytest.raises((LedgerRefused, LedgerConflict)):          # same uti again
        w.ledger.approve(w.api, tok, approval_id="a9", lane="long-video", project="p1", cutoff=w.cutoff(),
                         shots=shots)
    swapped = w.token("approve", ["approval:a1", "shot-0"], values)  # hash for a1, used for a2
    with pytest.raises(LedgerRefused, match="confirm_mismatch"):
        w.ledger.approve(w.api, swapped, approval_id="a2", lane="long-video", project="p1",
                         cutoff=w.cutoff(), shots=shots)
    old = w.token("resume", ["account"], {}, age=301)
    with pytest.raises(LedgerRefused, match="owner_token_stale"):
        w.ledger.resume(w.api, old)
    stranger = w.token("resume", ["account"], {}, oid="someone")
    with pytest.raises(LedgerRefused, match="owner_required"):
        w.ledger.resume(w.api, stranger)


# --------------------------------------------------------------------------- settlement (P1, P2, P4)
def _submitted(w, n=1, approval="a1"):
    w.approve(approval, w.shots(n))
    worker = w.worker()
    out = []
    for i in range(n):
        att, _ = send_one(w, worker, f"item:{approval}:{i:03d}", cmd=f"c{i}")
        w.ledger.record_send_result(worker, attempt_key=att, request_id=f"req-{i}")
        out.append(att)
    return worker, out


def test_partial_billing_never_frees_more_than_the_debit():      # proofs 9, 31 / P1
    w = World()
    _submitted(w)
    item = "item:a1:000"
    w.bill("req-0", 0.40, row="r1")
    w.ledger.post_debit(w.settle, item_key=item, endpoint="wan/v2.6/text-to-video")
    w.bill("req-0", 1.20, row="r2")                                 # revised or second row: union
    res = w.ledger.post_debit(w.settle, item_key=item, endpoint="wan/v2.6/text-to-video")
    acct = w.acct()
    assert res["postedDeltaNano"] == int(1.20 * USD)                # by delta: total posted 1.60
    assert int(acct["postedNano"]) == int(1.60 * USD)
    assert int(w.table.rows[(f"fal:{ACCOUNT}", item)]["holdNano"]) == 0
    assert acct["dispatchStopped"] is True                          # 1.60 > 1.50 bound: P4 latch


def test_request_cannot_settle_two_holds():
    w = World()
    worker, (att,) = _submitted(w)
    w.approve("a2", w.shots(1, "z"))
    att2 = w.ledger.create_intent(worker, item_key="item:a2:000")["attempt"]
    w.ledger.mark_sending(worker, attempt_key=att2, command_id="cz", payload_digest=f"{0:064x}")
    with pytest.raises((LedgerRefused, LedgerConflict)):
        w.ledger.record_send_result(worker, attempt_key=att2, request_id="req-0")


# --------------------------------------------------------------------------- top-ups (P3) and sweep
def test_sweep_only_cancelled_or_expired_and_never_sent():        # proofs 11, 2
    w = World()
    w.approve("a1", w.shots(2))
    with pytest.raises(LedgerRefused, match="not_sweepable"):
        w.ledger.sweep(w.settle, item_key="item:a1:000")
    worker = w.worker()
    send_one(w, worker, "item:a1:001")
    w.ledger.cancel(w.api, approval_id="a1")
    assert w.ledger.sweep(w.settle, item_key="item:a1:000")["releasedNano"] == int(1.5 * USD)
    with pytest.raises(LedgerRefused, match="not_sweepable"):
        w.ledger.sweep(w.settle, item_key="item:a1:001")


def test_old_epoch_observation_is_ignored_after_adoption():        # proof 13
    w = World(balance_usd=20)
    w.ledger.adopt_collector_epoch(w.settle, {"epoch": 2, "holderRole": "collector",
                                              "expiresAt": (w.clock() + timedelta(minutes=5)).isoformat()})
    w.observe(20, epoch=2, gen=1)
    w.ledger.apply_observations(w.settle)
    w.observe(5, epoch=1, gen=99)                                   # delayed old-epoch low
    w.ledger.apply_observations(w.settle)
    assert int(w.acct()["providerLowNano"]) == 20 * USD


def test_higher_reading_never_adds_capacity():                      # proofs 1, 5
    w = World(balance_usd=20)
    w.observe(50)
    w.ledger.apply_observations(w.settle)
    assert w.capacity() == 18 * USD


# --------------------------------------------------------------------------- v5 review fixes
def test_reconcile_consumes_full_maximum_for_every_sent_item():   # v5 review H2, proof 32
    w = World(balance_usd=30)
    worker, atts = _submitted(w, n=2)
    w.approve("a2", w.shots(1, "lost"))
    att = w.ledger.create_intent(worker, item_key="item:a2:000")["attempt"]
    w.ledger.mark_sending(worker, attempt_key=att, command_id="cx", payload_digest=f"{0:064x}")
    w.ledger.record_unknown(worker, attempt_key=att)
    amounts = {"req-0": int(1.2 * USD), "req-1": 0}      # "failed, no charge" is not final evidence
    tok = w.token("reconcileJob", ["approval:a1"], {"amounts": {k: str(v) for k, v in sorted(amounts.items())}})
    w.ledger.reconcile_job(w.api, tok, approval_id="a1", amounts=amounts)
    assert int(w.acct()["postedNano"]) == 3 * USD
    again = w.token("reconcileJob", ["approval:a1"], {"amounts": {k: str(v) for k, v in sorted(amounts.items())}})
    assert w.ledger.reconcile_job(w.api, again, approval_id="a1", amounts=amounts) == {"state": "reconciled"}
    tok = w.token("reconcileJob", ["approval:a2"], {"amounts": {}})
    w.ledger.reconcile_job(w.api, tok, approval_id="a2", amounts={})
    row = w.table.rows[(f"fal:{ACCOUNT}", "item:a2:000")]
    assert row["state"] == UNRESOLVED and int(row["appliedDebitNano"]) == int(1.5 * USD)
    assert int(w.acct()["postedNano"]) == int(4.5 * USD) and int(w.acct()["exposureNano"]) == 0


def test_charge_above_maximum_after_reconcile_latches_both_stops():   # proofs 15, 27 / P4
    w = World()
    _submitted(w)
    tok = w.token("reconcileJob", ["approval:a1"], {"amounts": {"req-0": "0"}})
    w.ledger.reconcile_job(w.api, tok, approval_id="a1", amounts={"req-0": 0})
    w.bill("req-0", 1.0)
    assert w.ledger.post_debit(w.settle, item_key="item:a1:000",
                               endpoint="wan/v2.6/text-to-video")["postedDeltaNano"] == 0
    w.bill("req-0", 1.0, row="r2")                         # union 2.00 > 1.50 maximum
    res = w.ledger.post_debit(w.settle, item_key="item:a1:000", endpoint="wan/v2.6/text-to-video")
    assert res["latched"] is True and res["postedDeltaNano"] == int(0.5 * USD)
    assert w.acct()["admissionStopped"] is True and w.acct()["dispatchStopped"] is True


def test_tag_conflict_holds_one_maximum_per_request_and_blocks_resume():   # v5 review M4, proof 33
    w = World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    att, _ = send_one(w, worker, "item:a1:000")
    w.ledger.record_unknown(worker, attempt_key=att)
    w.ledger.adopt_request_id(w.settle, attempt_key=att, request_ids=["req-A"])
    res = w.ledger.adopt_request_id(w.settle, attempt_key=att, request_ids=["req-B"])
    assert res["state"] == CONFLICT and w.acct()["dispatchStopped"] is True
    assert int(w.table.rows[(f"fal:{ACCOUNT}", "item:a1:000")]["holdNano"]) == 3 * USD
    with pytest.raises(LedgerRefused, match="conflict_unreconciled"):
        w.ledger.resume(w.api, w.token("resume", ["account"], {}))
    tok = w.token("reconcileJob", ["approval:a1"], {"amounts": {}})
    w.ledger.reconcile_job(w.api, tok, approval_id="a1", amounts={})
    assert int(w.acct()["postedNano"]) == 3 * USD and int(w.acct()["exposureNano"]) == 0


def test_new_request_id_after_reconcile_posts_another_maximum():   # v5 review M4
    w = World()
    worker, (att,) = _submitted(w)
    tok = w.token("reconcileJob", ["approval:a1"], {"amounts": {}})
    w.ledger.reconcile_job(w.api, tok, approval_id="a1", amounts={})
    w.ledger.adopt_request_id(w.settle, attempt_key=att, request_ids=["req-0", "req-late"])
    assert int(w.acct()["postedNano"]) == 3 * USD and w.acct()["dispatchStopped"] is True


def test_single_baseline_for_the_pilot():                     # v5 review H1, proof 34
    w = World()
    worker, _ = _submitted(w)
    tok = w.token("reconcileJob", ["approval:a1"], {"amounts": {}})
    w.ledger.reconcile_job(w.api, tok, approval_id="a1", amounts={})
    w.ledger.release_lane(worker, lane="long-video")
    w.observe(30)                                         # a top-up shows; the $1.50 may be missing
    w.clock.step(minutes=6)
    w.observe(30)
    with pytest.raises(LedgerRefused, match="baseline_already_set"):
        w.quiet_start()
    assert w.capacity() == int(16.5 * USD)                # 20 - 1.50 - 2: the top-up adds nothing


def test_two_prepared_attempts_cannot_both_send_one_shot():    # v5 review H3
    w = World(balance_usd=40)
    w.approve("a1", w.shots(1))
    w.approve("a2", w.shots(1))                           # ordinary requote: same logical shot
    worker = w.worker()
    a1 = w.ledger.create_intent(worker, item_key="item:a1:000")["attempt"]
    a2 = w.ledger.create_intent(worker, item_key="item:a2:000")["attempt"]
    r1 = w.ledger.mark_sending(worker, attempt_key=a1, command_id="m1", payload_digest=f"{0:064x}")
    r2 = w.ledger.mark_sending(worker, attempt_key=a2, command_id="m2", payload_digest=f"{0:064x}")
    assert r1["state"] == SENDING and r2 == {"state": ABORTED, "reason": "shot_already_sent"}


def test_fresh_render_generation_is_minted_once():
    w = World(balance_usd=40)
    w.approve("a1", w.shots(1))
    worker = w.worker()
    send_one(w, worker, "item:a1:000")
    w.approve("a2", w.shots(1), fresh=("shot-0",))
    with pytest.raises(LedgerConflict):                    # a generation row is create-only
        w.ledger._commit([w.ledger._new("gen:shot-0:1", approval="dup")])
    att = w.ledger.create_intent(worker, item_key="item:a2:000")["attempt"]
    res = w.ledger.mark_sending(worker, attempt_key=att, command_id="m2", payload_digest=f"{0:064x}")
    assert res["state"] == SENDING


def test_observation_gap_is_unready_until_new_epoch():        # v5 review M5, proof 35
    w = World()
    w.observe(20, gen=w.gen + 2)                          # generation skipped
    w.ledger.apply_observations(w.settle)
    with pytest.raises(LedgerRefused, match="balance_stale"):
        w.approve("a1", w.shots(1))
    w.ledger.adopt_collector_epoch(w.settle, {"epoch": 2, "holderRole": "collector",
                                              "expiresAt": (w.clock() + timedelta(minutes=5)).isoformat()})
    w.observe(20, epoch=2, gen=1)
    assert w.approve("a1", w.shots(1))["maxChargeNano"] == int(1.5 * USD)
