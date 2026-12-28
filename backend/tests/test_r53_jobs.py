"""Release 5.3, the scheduled jobs, offline: contention retries, one plan publishing after its fence is gone,
automatic closing in settlement, hands-free activation checks and a writer that is still starting."""
import json

import pytest

import ledger_adopter as la
import ledger_adopter_main as lam
import ledger_jobs_main as jobs
import ledger_worker as lw
import ledger_worker_main as lwm
from fal_capacity_ledger import ROLE_ADOPT_LONG, ROLE_COLLECT, ROLE_DISPATCH, ROLE_SETTLE
from ledger_client import Outcome, RETRY, UNKNOWN
from ledger_settlement import settlement_tick, v3_tick
import test_r184_capacity_ledger as base
import test_r184_protocol_v3 as world
from test_r184_capacity_ledger import DG, P
from test_r184_protocol_v3 import DEPLOY, H
from test_r184_v3_e2e import ADOPT_OID, FAL_KEY, FalQueue, _settle_call, e2e as _e2e          # noqa: F401
from test_r184_v3_e2e import BIND_ENV

LONG = ROLE_DISPATCH["long-video"]
ENV = dict(BIND_ENV, LEDGER_DEPLOYMENT_IMAGE_DIGEST=DEPLOY["imageDigest"],
           LEDGER_DEPLOYMENT_REVISION=DEPLOY["revision"], AZURE_CLIENT_ID=DEPLOY["clientId"])


@pytest.fixture
def e2e(_e2e, monkeypatch):                                    # noqa: F811
    """The end-to-end world (real writer service and client) with the ledger tests' own small shape."""
    w = _e2e[0]
    w.ledger.shapes = base.SPEC
    monkeypatch.setattr(base, "SPEC_DIGEST", world.SPEC_DIGEST)
    w.observe(w.current_balance())
    w.recon()
    return _e2e


class Source:
    def payload(self, item):
        i = int(item.rsplit(":", 1)[1])
        return P(i), DG(i)


class Clashing:
    """A real client whose named commands first answer ``kind`` N times without reaching the ledger."""

    def __init__(self, real, faults):
        self.real, self.faults, self.calls = real, dict(faults), []

    def read(self, *a, **kw):
        return self.real.read(*a, **kw)

    def command(self, name, args=None, **kw):
        self.calls.append(name)
        kind, n = self.faults.get(name, (None, 0))
        if n > 0:
            self.faults[name] = (kind, n - 1)
            return Outcome(kind, status=409)
        return self.real.command(name, args, **kw)


def lane(client, fal, sleeps=None):
    waits = [] if sleeps is None else sleeps
    return lwm.run_lane(client, "long-video", Source(), read_fal_key=lambda: FAL_KEY, post=fal.post, binding_env=ENV,
                        sleep=waits.append)


# ------------------------------------------------------------------ contention (requirement 14)
@pytest.mark.parametrize("faults", [{"create_intent": (RETRY, 5)}, {"mark_sending": (RETRY, 4)},
                                    {"create_intent": (RETRY, 2), "mark_sending": (RETRY, 2)}])
def test_a_ledger_clash_is_retried_in_the_same_run_and_sends_once(e2e, faults):
    w, client, _ = e2e
    w.approve("a1", w.shots(2))
    fal, c, waits = FalQueue(), Clashing(client(LONG), faults), []
    r = lane(c, fal, waits)
    assert [s["outcome"] for s in r["shots"]][0] == lw.SENT and len(fal.posts) == 1
    assert len(waits) == sum(n for _, n in faults.values())


def test_a_lasting_clash_gives_up_without_a_send_and_the_next_run_sends(e2e):
    w, client, _ = e2e
    w.approve("a1", w.shots(1))
    fal = FalQueue()
    r = lane(Clashing(client(LONG), {"create_intent": (RETRY, 99)}), fal)
    assert r["shots"][0]["outcome"] == "no_intent" and fal.posts == []
    assert r["lane_released"] is True
    assert lane(client(LONG), fal)["shots"][0]["outcome"] == lw.SENT and len(fal.posts) == 1


def test_a_send_permission_lost_to_clashes_is_proven_unsent_before_another_attempt(e2e):
    w, client, _ = e2e
    w.approve("a1", w.shots(1))
    fal, c = FalQueue(), Clashing(client(LONG), {"mark_sending": (RETRY, 5)})        # the whole first attempt
    r = lane(c, fal)
    assert r["shots"][0]["outcome"] == lw.SENT and len(fal.posts) == 1
    assert c.calls.count("create_intent") == 2 and c.calls.count("abandon_attempt") == 1
    states = sorted(a["state"] for k, a in w.table.rows.items() if k[1].startswith("attempt:a1:"))
    assert states == ["aborted_unsent", "submitted"]


@pytest.mark.parametrize("name", ["create_intent", "mark_sending"])
def test_an_unknown_answer_is_never_repeated(e2e, name):
    w, client, _ = e2e
    w.approve("a1", w.shots(1))
    fal, real = FalQueue(), client(LONG)

    class Lost(Clashing):
        def command(self, n, args=None, **kw):
            self.calls.append(n)
            got = self.real.command(n, args, **kw)
            return Outcome(UNKNOWN) if n == name and self.calls.count(n) == 1 else got   # committed, reply lost
    c = Lost(real, {})
    r = lane(c, fal)
    assert c.calls.count("mark_sending") <= 2 and len(fal.posts) <= 1
    if name == "mark_sending":                                 # it committed: burned, and no second send ever
        assert fal.posts == [] and r["shots"][0]["detail"] == "burned"


def test_the_send_window_is_never_extended_by_retries():
    t = [0.0]
    calls = []

    class C:
        def command(self, name, args=None, execution_id=None):
            calls.append((name, t[0]))
            if name == "create_intent":
                return Outcome("committed", result={"attempt": "a", "sendCommandId": "c", "tag": "vr-op=" + "0" * 24})
            t[0] += 2.0
            return Outcome(RETRY, status=409)

        def read(self, *a, **k):
            return Outcome("unavailable")
    lw.run_shot(C(), item_key="i", execution_id="e", payload=b"x", fal_key=lambda: "k", post=None,
                clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s))
    last = max(at for n, at in calls if n == "mark_sending")
    assert last <= lw.MARK_RETRY_BUDGET_SECONDS


# ------------------------------------------------------------------ settlement (requirements 13, 17, 22)
def test_settlement_closes_a_failed_plan_and_frees_the_next_build_without_help(e2e):
    w, client, _ = e2e
    w.approve("a1", w.shots(3))
    fal = FalQueue()
    lane(client(LONG), fal)
    w.terminal(fal.posts[0]["rid"], code=500)
    out = settlement_tick(_settle_call(client), v3=True)["v3"]
    assert out["recovery"]["close"] == {"a1": "shot_failed"} and len(out["recovery"]["sweep"]) == 2
    assert w.acct()["exposureNano"] == "0" and out["fence"] == "fence_not_releasable"
    w.collector_tick()
    assert settlement_tick(_settle_call(client), v3=True)["v3"]["fence"] == {"released": True}
    w.approve("a2", w.shots(1, prefix="b"))


def test_settlement_steps_repeat_only_a_proven_no_write():
    seen, answers = [], {"finalize_item": [(409, "concurrent_update"), (503, "storage_unavailable"), (200, None)]}

    def call(name, body):
        seen.append(name)
        if name == "pending_terminal_work":
            return 200, {"result": {"terminal": [], "finalize": ["i"]}}
        if name == "pending_recovery_work":
            return 200, {"result": {"decline": [], "adopt": [], "absent": [], "close": [], "sweep": []}}
        if name == "release_fence":
            return 200, {"result": {"released": False}}
        status, code = answers[name].pop(0)
        return (200, {"result": {"state": "final"}}) if status == 200 else (status, {"code": code})
    assert v3_tick(call, sleep=lambda s: None)["finalized"] == {"i": "final"} and seen.count("finalize_item") == 3
    answers["finalize_item"], seen[:] = [(503, "outcome_unknown")], []
    assert v3_tick(call, sleep=lambda s: None)["finalized"] == {"i": "outcome_unknown"}
    assert seen.count("finalize_item") == 1


# ------------------------------------------------------------------ publishing (requirements 23, 24)
class Q:
    quote_digest, project_id, model_id, shots = H("q"), "p1", None, (1, 2)

    def __init__(self, quote_id):
        self.quote_id = quote_id


def closed_plan(w, aid="a1"):
    w.approve(aid, w.shots(2, prefix=aid))
    worker = w.worker()
    for i in range(2):
        w.complete_shot(worker, f"item:{aid}:{i:03d}")
        w.collector_tick()
    w.ledger.release_lane(worker, lane="long-video")
    w.collector_tick()
    assert w.ledger.release_fence(w.settle) == {"released": True}


def final(q):
    return {"blobKey": f"long-videos/p1/{q.quote_id}/final.mp4", "blobEtag": '"0x1"', "sizeBytes": 7, "sha256": H("f")}


def test_a_plan_whose_fence_is_already_gone_is_still_published_once(e2e):
    w, client, box = e2e
    closed_plan(w)
    made = []
    run = lambda: lam.tick(client(ROLE_ADOPT_LONG, ADOPT_OID), None, box, Q, validate=None,    # noqa: E731
                           assemble=lambda c, b, q, p: made.append(q.quote_id) or final(q))
    code, rep = run()
    assert code == 0 and rep["finals"] == {"a1": final(Q("a1"))} and made == ["a1"]
    assert w.ledger.read_final(w.api, approval_id="a1")["sha256"] == H("f")
    assert run() == (0, {"idle": True}) and made == ["a1"]


def test_one_held_video_never_keeps_another_from_being_published(e2e):
    w, client, box = e2e
    closed_plan(w)
    w.clock.step(seconds=10)
    closed_plan(w, "a2")

    def assemble(c, b, q, p):
        if q.quote_id == "a1":
            raise la.AdopterHeld("archive_replaced_or_missing")
        return final(q)
    code, rep = lam.tick(client(ROLE_ADOPT_LONG, ADOPT_OID), None, box, Q, validate=None, assemble=assemble)
    assert code == 2 and rep["finalHeld"] == {"a1": "archive_replaced_or_missing"} and list(rep["finals"]) == ["a2"]


@pytest.mark.parametrize("committed", [True, False])
def test_a_lost_final_receipt_answer_is_decided_by_the_ledger(e2e, committed):
    w, client, box = e2e
    closed_plan(w)
    real = client(ROLE_ADOPT_LONG, ADOPT_OID)

    class Lost:
        read = staticmethod(real.read)

        @staticmethod
        def command(name, args, **kw):
            if name != "record_final":
                return real.command(name, args, **kw)
            if committed:
                real.command(name, args, **kw)
            return Outcome(UNKNOWN)
    code, rep = lam.tick(Lost, None, box, Q, validate=None, assemble=lambda c, b, q, p: final(q))
    assert (code, "finals" in rep) == ((0, True) if committed else (2, False))
    w.clock.step(minutes=5)
    code, rep = lam.tick(real, None, box, Q, validate=None, assemble=lambda c, b, q, p: final(q))
    assert code == 0 and w.ledger.read_final(w.api, approval_id="a1")["sha256"] == H("f")


def test_a_run_that_dies_or_runs_long_leaves_the_next_run_to_other_videos(e2e):
    """ChatGPT 5.3 H4: the try is recorded before the join, and one run starts no more than its time allows."""
    w, client, box = e2e
    for aid in ("a1", "a2", "a3"):
        closed_plan(w, aid)
        w.clock.step(seconds=10)
    c, t, started = client(ROLE_ADOPT_LONG, ADOPT_OID), [0.0], []

    def killed(_c, _b, q, p):
        started.append(q.quote_id)
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        lam.publish_pending(c, box, Q, assemble=killed)
    assert started == ["a3"]                                    # the newest first; it never got a receipt

    def slow(_c, _b, q, p):
        t[0] += lam.PUBLISH_BUDGET_SECONDS + 1
        return final(q)
    finals, held = lam.publish_pending(c, box, Q, assemble=slow, clock=lambda: t[0])
    assert list(finals) == ["a2"] and held == {}
    finals, _ = lam.publish_pending(c, box, Q, assemble=slow, clock=lambda: t[0])
    assert list(finals) == ["a1"]
    w.clock.step(minutes=5)
    finals, _ = lam.publish_pending(c, box, Q, assemble=slow, clock=lambda: t[0])
    assert list(finals) == ["a3"]


def test_settlement_decides_an_expired_unapproved_build_with_no_browser(e2e):
    w, client, _ = e2e
    quote = dict(approval_id="b1", project="p1", owner_ref=H("o"), quote_digest=H("q"), quote_expires_at=w.quote_expiry())
    w.ledger.prepare_build(w.api, **quote)
    w.ledger.open_build(w.api, **quote)
    assert "decline" not in settlement_tick(_settle_call(client), v3=True)["v3"]["recovery"]
    w.clock.step(minutes=11)
    assert settlement_tick(_settle_call(client), v3=True)["v3"]["recovery"]["decline"] == {"b1": "not_approved"}
    assert w.ledger.read_builds(w.api, project="p1")["unconfirmed"] is False


def test_the_input_cap_follows_the_number_of_shots():
    class S:
        film_slots = (1,) * 12
    assert la.input_cap(S) == 12 * la.MAX_CLIP_BYTES
    S.film_slots = (1,)
    assert la.input_cap(S) == 400 * 1024 * 1024


# ------------------------------------------------------------------ the activation check nobody carries (11)
def test_both_jobs_find_and_attest_an_open_check_by_themselves(e2e, monkeypatch):
    w, client, _ = e2e
    env = dict(ENV)
    ln, col = client(LONG), client(ROLE_COLLECT)
    assert lwm.attest_open_check(ln, "long-video", lambda: FAL_KEY, env) is None        # nothing open
    ch = w.challenge("reverify")

    class Src:
        reader, account = object(), w.ledger.account
    calls = []
    monkeypatch.setattr(jobs, "collector_attest_main",
                        lambda c, r, *, account, challenge_id, obs_gen: calls.append((challenge_id, obs_gen)) or "attested")
    assert jobs.attest_open_check(col, Src, 5) is None and calls == []                  # the lane goes first
    assert lwm.attest_open_check(ln, "long-video", lambda: FAL_KEY, env) == "attested"
    assert lwm.attest_open_check(ln, "long-video", lambda: FAL_KEY, env) is None        # once only
    assert jobs.attest_open_check(col, Src, 5) == "attested" and calls == [(ch["challengeId"], 5)]
    assert w.acct()["admissionStopped"] is False                                        # it changed no Stop


def test_attesting_never_resumes_a_stopped_ledger(e2e):
    w, client, _ = e2e
    w.stop()
    w.challenge("reverify")
    assert lwm.attest_open_check(client(LONG), "long-video", lambda: FAL_KEY, ENV) == "attested"
    assert w.acct()["admissionStopped"] is True and w.acct()["dispatchStopped"] is True


def test_an_attestation_problem_never_breaks_the_run():
    class Bad:
        def read(self, *a):
            raise RuntimeError("no")
    assert lwm.attest_open_check(Bad(), "long-video", None, {}) == "attest_error"

    class Src:
        reader, account = object(), "a"
    assert jobs.attest_open_check(Bad(), Src, 3) == "attest_error"


# ------------------------------------------------------------------ a writer that is starting (requirement 2)
def test_jobs_wait_for_a_starting_writer_but_not_for_a_wrong_one(e2e, monkeypatch):
    import ledger_identity
    from ledger_client import LedgerClient, PROTOCOL_VERSION
    good = json.dumps({"ok": True, "protocol": PROTOCOL_VERSION, "inventory": "i"}).encode()
    answers, waits = [], []

    def transport(*a):
        got = answers.pop(0)
        if got is None:
            raise OSError("not up")
        return got

    class S:
        writer_url, audience, account, environment, inventory_digest = "http://w", "api://x", "a", "e", "i"
        client_id = "c"
    monkeypatch.setattr(ledger_identity, "LedgerSettings", lambda env: S)
    answers[:] = [None, (503, b""), (200, good)]
    assert isinstance(ledger_identity.connect({}, credential=object(), transport=transport, sleep=waits.append),
                      LedgerClient) and waits == [1, 2]
    answers[:], waits[:] = [(200, good.replace(b'"i"', b'"other"')), (200, good)], []
    with pytest.raises(ledger_identity.LedgerConfigError):
        ledger_identity.connect({}, credential=object(), transport=transport, sleep=waits.append)
    assert waits == [] and len(answers) == 1


def test_settlement_role_is_the_only_one_that_can_close(e2e):
    w, client, _ = e2e
    for role in (LONG, ROLE_COLLECT, ROLE_ADOPT_LONG):
        got = client(role).command("close_stalled", {"approval_id": "a1"})
        assert got.kind != "committed"
    assert client(ROLE_SETTLE).command("close_stalled", {"approval_id": "a1"}).code == "approval_missing"
