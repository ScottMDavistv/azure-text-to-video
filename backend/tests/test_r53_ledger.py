"""Release 5.3, ledger level, offline: the final receipt, automatic closing, proven lost replies, sends proven
never received (owner decision D1), the build status reads and the open activation check."""
import json
import os
import uuid
from datetime import timedelta

import pytest

import test_r184_capacity_ledger as base
from fal_capacity_ledger import LedgerRefused, final_path
from test_r184_protocol_v3 import H, V3World


@pytest.fixture
def w():
    return V3World()


def refused(code, fn, *a, **kw):
    with pytest.raises(LedgerRefused) as e:
        fn(*a, **kw)
    assert str(e.value) == code


def total(w):
    return int(w.acct()["exposureNano"]) + int(w.acct()["postedNano"])


def complete(w, aid="a1", n=2):
    w.approve(aid, w.shots(n, prefix=aid))
    lane = w.worker()
    for i in range(n):
        w.complete_shot(lane, f"item:{aid}:{i:03d}")
        w.collector_tick()
    return lane


def receipt(aid="a1", **over):
    return {"approval_id": aid, "blob_key": final_path("p1", aid), "blob_etag": '"0x8DF"', "size_bytes": 999,
            "sha256_hex": H("final"), **over}


# ------------------------------------------------------------------ the final receipt (requirement 24)
def test_final_receipt_is_write_once_and_survives_the_fence(w):
    complete(w)
    assert w.ledger.read_pending_finals(w.adopter) == {"approvals": ["a1"]}
    w.collector_tick()
    assert w.ledger.release_fence(w.settle) == {"released": True}
    assert w.ledger.read_pending_finals(w.adopter) == {"approvals": ["a1"]}      # still found with no fence
    before = total(w)
    assert w.ledger.record_final(w.adopter, **receipt()) == {"recorded": True}
    assert w.ledger.record_final(w.adopter, **receipt()) == {"recorded": True}   # an exact repeat
    refused("final_exists", w.ledger.record_final, w.adopter, **receipt(sha256_hex=H("other")))
    refused("final_exists", w.ledger.record_final, w.adopter, **receipt(blob_etag='"0xNEW"'))
    got = w.ledger.read_final(w.api, approval_id="a1")
    assert (got["project"], got["sizeBytes"], got["sha256"]) == ("p1", 999, H("final"))
    assert w.ledger.read_pending_finals(w.adopter) == {"approvals": []} and total(w) == before


@pytest.mark.parametrize("over,code", [
    ({"blob_key": "long-videos/p2/a1/final.mp4"}, "final_path_invalid"),
    ({"blob_key": "long-videos/p1/a1/shots/001/x.mp4"}, "final_path_invalid"),
    ({"blob_etag": "unquoted"}, "invalid_request"), ({"blob_etag": '"a"b"'}, "invalid_request"),
    ({"size_bytes": 0}, "invalid_request"), ({"size_bytes": True}, "invalid_request"),
    ({"sha256_hex": "A" * 64}, "invalid_request"), ({"approval_id": "nope"}, "approval_missing")])
def test_final_receipt_refuses_wrong_paths_and_values(w, over, code):
    complete(w)
    refused(code, w.ledger.record_final, w.adopter, **receipt(**over))


def test_final_receipt_needs_the_adopter_and_a_complete_plan(w):
    w.approve("a1", w.shots(2))
    lane = w.worker()
    w.complete_shot(lane, "item:a1:000")
    refused("approval_not_complete", w.ledger.record_final, w.adopter, **receipt())
    for caller in (w.api, w.settle, w.collector, w.lane):
        refused("role_denied", w.ledger.record_final, caller, **receipt())
    assert w.ledger.read_pending_finals(w.adopter) == {"approvals": []}
    refused("not_found", w.ledger.read_final, w.api, approval_id="a1")


# ------------------------------------------------------------------ automatic closing (requirements 17, 22)
def failed_shot(w, lane, item):
    rid = str(uuid.uuid4())
    i, _ = w.send(lane, item)
    w.result(lane, i["attempt"], rid)
    ev = w.terminal(rid, code=500)
    w.ledger.record_provider_terminal(w.settle, attempt_key=i["attempt"], request_id=rid, status="FAILED",
                                      evidence_key=ev)
    assert w.ledger.finalize_item(w.settle, item_key=item) == {"state": "unresolved"}
    return i, rid


def test_a_failed_shot_closes_the_plan_releases_unsent_holds_and_the_next_build_can_start(w):
    w.approve("a1", w.shots(3))
    refused("not_stalled", w.ledger.close_stalled, w.settle, approval_id="a1")
    failed_shot(w, w.worker(), "item:a1:000")
    assert w.ledger.pending_recovery_work(w.settle) == {"adopt": [], "absent": [], "close": ["a1"], "sweep": [],
                                                            "decline": []}
    refused("role_denied", w.ledger.close_stalled, w.api, approval_id="a1")
    assert w.ledger.close_stalled(w.settle, approval_id="a1") == {"reason": "shot_failed"}
    work = w.ledger.pending_recovery_work(w.settle)
    assert work["close"] == [] and work["sweep"] == ["item:a1:001", "item:a1:002"]
    for item in work["sweep"]:
        w.ledger.sweep(w.settle, item_key=item)
    assert w.acct()["exposureNano"] == "0"                            # the failed shot keeps its full posted amount
    assert int(w.row("item:a1:000")["appliedDebitNano"]) == int(w.row("item:a1:000")["maxChargeNano"])
    w.collector_tick()
    assert w.ledger.release_fence(w.settle) == {"released": True}
    assert w.ledger.pending_recovery_work(w.settle) == {"adopt": [], "absent": [], "close": [], "sweep": [],
                                                            "decline": []}
    w.approve("a2", w.shots(1, prefix="b"))


def test_a_passed_cutoff_closes_only_when_no_send_is_open(w):
    w.approve("a1", w.shots(2))
    lane = w.worker()
    w.send(lane, "item:a1:000")
    w.clock.step(days=2)
    assert w.ledger.pending_recovery_work(w.settle)["close"] == []       # a send is open: never closed
    refused("not_stalled", w.ledger.close_stalled, w.settle, approval_id="a1")


def test_a_passed_cutoff_with_nothing_sent_closes(w):
    w.approve("a1", w.shots(2))
    w.clock.step(days=2)
    assert w.ledger.close_stalled(w.settle, approval_id="a1") == {"reason": "cutoff_passed"}
    assert w.row("approval:a1")["state"] == "cancelled"


def test_a_complete_or_cancelled_plan_is_never_closed_again(w):
    complete(w)
    refused("not_stalled", w.ledger.close_stalled, w.settle, approval_id="a1")
    assert w.row("approval:a1")["state"] == "complete"


# ------------------------------------------------------------------ a lost reply that the provider proves (13, 14)
def lose_reply(w, item="item:a1:000", lane=None):
    lane = lane or w.worker()
    i, res = w.send(lane, item)
    assert res["state"] == "sending"
    w.ledger.record_unknown(lane, attempt_key=i["attempt"])
    return i["attempt"]


def prove(w, attempt, rid, code=200):
    w.tag(attempt, rid)
    ev = w.terminal(rid, code=code)
    w.ledger.record_provider_terminal(w.settle, attempt_key=attempt, request_id=rid,
                                      status="COMPLETED" if code == 200 else "FAILED", evidence_key=ev)


def test_a_proven_lost_reply_is_adopted_once_and_the_chain_continues(w):
    w.approve("a1", w.shots(2))
    lane, rid = w.worker(), str(uuid.uuid4())
    att = lose_reply(w, lane=lane)
    refused("not_recoverable", w.ledger.adopt_proven_request, w.settle, attempt_key=att)
    assert w.ledger.pending_recovery_work(w.settle)["close"] == []
    prove(w, att, rid)
    assert w.ledger.pending_recovery_work(w.settle)["adopt"] == [att]
    before = total(w)
    assert w.ledger.adopt_proven_request(w.settle, attempt_key=att) == {"requestId": rid}
    assert total(w) == before
    bind = w.ledger.read_bind(w.adopter, item_key="item:a1:000")
    assert bind["requestId"] == rid and bind["statusUrl"]
    refused("not_recoverable", w.ledger.adopt_proven_request, w.settle, attempt_key=att)      # once only
    w.bill(rid, 1.5)
    base.release(w, rid)
    assert w.ledger.finalize_item(w.settle, item_key="item:a1:000") == {"state": "final"}
    w.archive("item:a1:000")
    w.complete_shot(lane, "item:a1:001")
    assert w.row("approval:a1")["state"] == "complete"


@pytest.mark.parametrize("how", ["second_tag", "incomplete_tag", "wrong_endpoint_tag"])
def test_an_ambiguous_lost_reply_is_never_adopted(w, how):
    w.approve("a1", w.shots(2))
    att, rid = lose_reply(w), str(uuid.uuid4())
    prove(w, att, rid)
    w.tag(att, str(uuid.uuid4()), **({"complete": False} if how == "incomplete_tag" else
                                     {"endpoint": "other/model"} if how == "wrong_endpoint_tag" else {}))
    assert w.ledger.pending_recovery_work(w.settle)["adopt"] == []
    refused("not_recoverable", w.ledger.adopt_proven_request, w.settle, attempt_key=att)


# ------------------------------------------------------------------ D1: a send proven never received
def bound(w):
    return sorted(k[1][len("reqbind:"):] for k in w.table.rows if k[1].startswith("reqbind:"))


def bills(w):
    return sorted({r["request_id"] for k, r in w.table.rows.items() if k[1].startswith("ev:bill:")})


def read(w, ids=None, billed=None, tick=True, **kw):
    """One full collector run: claim, balance, whole request list and billing feeds, tick row."""
    w.clock.step(seconds=1)
    w.ledger.collector_claim(w.collector, expected=w.claim)
    w.observe(w.current_balance())
    w.recon(bound(w) if ids is None else ids, bills(w) if billed is None else billed, **kw)
    if tick:
        w.end_tick()


def lost(w):
    w.clock.step(minutes=3)                     # the send is after the baseline, as it always is in practice
    w.collector_tick()
    w.approve("a1", w.shots(3))
    lane = w.worker()
    w.complete_shot(lane, "item:a1:000")
    return lose_reply(w, "item:a1:001", lane)


def provable(w):
    att = lost(w)
    w.clock.step(hours=12)
    read(w)
    w.clock.step(hours=13)
    read(w)
    return att


def test_d1_proven_absence_releases_the_hold_closes_the_plan_and_unblocks_the_next_build(w):
    att = provable(w)
    hold = int(w.row("item:a1:001")["holdNano"])
    assert hold > 0 and w.ledger.pending_recovery_work(w.settle)["absent"] == [att]
    posted, exposure = int(w.acct()["postedNano"]), int(w.acct()["exposureNano"])
    refused("role_denied", w.ledger.settle_never_arrived, w.api, attempt_key=att)
    assert w.ledger.settle_never_arrived(w.settle, attempt_key=att) == {"releasedNano": hold}
    assert (int(w.acct()["postedNano"]), int(w.acct()["exposureNano"])) == (posted, exposure - hold)
    refused("absence_not_proven", w.ledger.settle_never_arrived, w.settle, attempt_key=att)
    refused("predecessor_failed", w.ledger.create_intent, w.worker(), item_key="item:a1:002")   # never continues
    assert w.ledger.close_stalled(w.settle, approval_id="a1") == {"reason": "send_lost"}
    assert w.ledger.pending_recovery_work(w.settle)["sweep"] == ["item:a1:002"]
    w.ledger.sweep(w.settle, item_key="item:a1:002")
    w.clock.step(seconds=5)
    read(w)
    assert w.ledger.release_fence(w.settle) == {"released": True} and w.acct()["exposureNano"] == "0"
    w.approve("a2", w.shots(1, prefix="b"))


def test_d1_the_lost_shot_itself_is_never_sent_again(w):
    att = provable(w)
    w.ledger.settle_never_arrived(w.settle, attempt_key=att)
    with pytest.raises(LedgerRefused):
        w.ledger.create_intent(w.worker(), item_key="item:a1:001")


def test_d1_late_evidence_posts_the_maximum_and_sets_both_stops(w):
    att = provable(w)
    w.ledger.settle_never_arrived(w.settle, attempt_key=att)
    posted, version = int(w.acct()["postedNano"]), int(w.acct()["stopVersion"])
    w.tag(att, str(uuid.uuid4()))
    acct = w.acct()
    assert acct["admissionStopped"] is True and acct["dispatchStopped"] is True and int(acct["stopVersion"]) > version
    assert int(acct["postedNano"]) == posted + int(w.row("item:a1:001")["maxChargeNano"])
    w.ledger.close_stalled(w.settle, approval_id="a1")
    w.clock.step(seconds=5)
    read(w)
    refused("fence_not_releasable", w.ledger.release_fence, w.settle)            # an unproven ID holds it again


def early(w):
    att = lost(w); w.clock.step(hours=12); read(w); w.clock.step(hours=11); read(w); return att


def one_read(w):
    att = lost(w); w.clock.step(hours=25); read(w); return att


def unread(w):
    att = provable(w); w.clock.step(minutes=1); read(w, status="unread", ids=[], billed=[]); return att


def unknown_request(w):
    att = lost(w); w.clock.step(hours=12); read(w); w.clock.step(hours=13)
    read(w, ids=bound(w) + [str(uuid.uuid4())]); return att


def earlier_unknown_request(w):
    att = lost(w); w.clock.step(hours=12); read(w, ids=bound(w) + [str(uuid.uuid4())]); w.clock.step(hours=13)
    read(w); return att


def unknown_bill(w):
    att = lost(w); w.clock.step(hours=12); read(w); w.clock.step(hours=13)
    read(w, billed=bills(w) + [str(uuid.uuid4())]); return att


def empty_list(w):
    att = lost(w); w.clock.step(hours=12); read(w); w.clock.step(hours=13); read(w, ids=[]); return att


def short_window(w):
    att = lost(w); w.clock.step(hours=12); read(w); w.clock.step(hours=13)
    read(w, start=w.clock().isoformat()); return att


def stale_read(w):
    att = provable(w); w.clock.step(minutes=11); return att


def newer_run_unfinished(w):
    att = provable(w); w.ledger.collector_claim(w.collector, expected=w.claim); return att


def tagged(w):
    att = provable(w); w.tag(att, str(uuid.uuid4()), complete=False); return att


def unmatched_money(w):
    att = provable(w); w.bill(str(uuid.uuid4()), 0.5); return att


def earlier_read_omits_a_known_request(w):          # ChatGPT 5.3 H1, first example
    att = lost(w); w.clock.step(hours=12); read(w, ids=[], billed=[]); w.clock.step(hours=13); read(w); return att


def later_read_omits_a_known_bill(w):               # ChatGPT 5.3 H1, second example
    att = lost(w); w.clock.step(hours=12); read(w); w.clock.step(hours=13); read(w, billed=[]); return att


def earlier_read_omits_a_known_bill(w):
    att = lost(w); w.clock.step(hours=12); read(w, billed=[]); w.clock.step(hours=13); read(w); return att


def later_read_omits_a_known_request(w):
    att = lost(w); w.clock.step(hours=12); read(w); w.clock.step(hours=13); read(w, ids=[]); return att


def contradiction_between_two_good_reads(w):
    att = lost(w); w.clock.step(hours=12); read(w); w.clock.step(hours=6); read(w, billed=[])
    w.clock.step(hours=7); read(w); return att


def earlier_run_never_finished(w):
    att = lost(w); w.clock.step(hours=12); read(w, tick=False); w.clock.step(hours=13); read(w); return att


def tags_not_read_back_to_the_send(w):
    att = lost(w); w.clock.step(hours=12); read(w)
    w.clock.step(hours=13)
    real = w.end_tick
    w.end_tick = lambda: w.publish({"kind": "tick", "key": f"d-{w.epoch}-g{w.gen}", "epoch": w.epoch, "gen": w.gen,
                                    "tagsRead": True, "tagWindowStart": (w.clock() - timedelta(hours=8)).isoformat(),
                                    "tagWindowEnd": w.clock().isoformat(), "accountFp": base.ACCOUNT, "env": base.ENV})
    read(w); w.end_tick = real; return att


@pytest.mark.parametrize("make", [earlier_read_omits_a_known_request, later_read_omits_a_known_bill,
                                  earlier_read_omits_a_known_bill, later_read_omits_a_known_request,
                                  contradiction_between_two_good_reads, earlier_run_never_finished,
                                  tags_not_read_back_to_the_send, early, one_read, unread, unknown_request, earlier_unknown_request, unknown_bill,
                                  empty_list, short_window, stale_read, newer_run_unfinished, tagged, unmatched_money],
                         ids=lambda f: f.__name__)
def test_d1_any_doubt_keeps_the_hold_and_the_fence(w, make):
    control = V3World()                         # the same story without the doubt IS provable
    assert control.ledger.pending_recovery_work(control.settle)["absent"] == [] and provable(control)
    assert control.ledger.pending_recovery_work(control.settle)["absent"] != []
    att = make(w)
    hold = w.row("item:a1:001")["holdNano"]
    assert w.ledger.pending_recovery_work(w.settle)["absent"] == []
    refused("absence_not_proven", w.ledger.settle_never_arrived, w.settle, attempt_key=att)
    assert w.row("item:a1:001")["holdNano"] == hold and w.acct()["lvFence"]


def test_d1_a_contradiction_is_overcome_only_by_two_new_agreeing_reads(w):
    att = contradiction_between_two_good_reads(w)
    absent = lambda: w.ledger.pending_recovery_work(w.settle)["absent"]                    # noqa: E731
    w.clock.step(minutes=50); read(w)
    assert absent() == []
    w.clock.step(minutes=15); read(w)
    assert absent() == [att]


def lost_first_shot(w):
    w.clock.step(minutes=3)
    w.collector_tick()
    w.approve("a1", w.shots(2))
    att = lose_reply(w)
    for hours in (12, 13):
        w.clock.step(hours=hours)
        read(w)
    return att


def test_d1_two_empty_lists_never_prove_a_first_shot_absent(w):
    att = lost_first_shot(w)
    assert bound(w) == bills(w) == []
    refused("absence_not_proven", w.ledger.settle_never_arrived, w.settle, attempt_key=att)


def test_d1_a_lost_first_shot_is_proven_against_an_earlier_plans_records(w):
    w.clock.step(minutes=3)
    w.collector_tick()
    lane = complete(w, "a0", 1)
    w.ledger.release_lane(lane, lane="long-video")
    w.collector_tick()
    w.ledger.release_fence(w.settle)
    att = lost_first_shot(w)
    assert w.ledger.settle_never_arrived(w.settle, attempt_key=att)["releasedNano"] > 0


@pytest.mark.parametrize("state", ["sending", "submitted"])
def test_d1_never_applies_to_a_submitted_or_open_send(w, state):
    w.clock.step(minutes=3)
    w.collector_tick()
    w.approve("a1", w.shots(1))
    lane = w.worker()
    i, _ = w.send(lane, "item:a1:000")
    if state == "submitted":
        w.result(lane, i["attempt"], str(uuid.uuid4()))
    for hours in (12, 13):
        w.clock.step(hours=hours)
        read(w)
    refused("absence_not_proven", w.ledger.settle_never_arrived, w.settle, attempt_key=i["attempt"])


def test_the_collector_is_told_to_read_tags_back_to_the_open_plans_first_send(w):
    assert w.ledger.read_tag_floor(w.collector) is None
    w.approve("a1", w.shots(1))
    assert w.ledger.read_tag_floor(w.collector) is None                       # nothing sent yet
    sent = w.clock()
    w.send(w.worker(), "item:a1:000")
    assert w.ledger.read_tag_floor(w.collector) == {"from": (sent - timedelta(minutes=5)).isoformat()}
    refused("role_denied", w.ledger.read_tag_floor, w.api)
    from ledger_evidence_source import PLAN_WINDOW, SWEEP_WINDOW, FalEvidenceSource
    src = FalEvidenceSource(None, account="a", environment="e", shapes={})
    now = w.clock()
    assert src._tag_window(now, 2) == PLAN_WINDOW and src._tag_window(now, 61) == SWEEP_WINDOW
    for hours, want in ((1, PLAN_WINDOW), (26, timedelta(hours=26)), (24 * 60, SWEEP_WINDOW)):
        src.tag_floor = (now - timedelta(hours=hours)).isoformat()
        assert src._tag_window(now, 2) == want


# ------------------------------------------------------------------ a Build on the record before its approval (H2, H3)
def opened(w, aid="b1", **over):
    args = {"approval_id": aid, "project": "p1", "owner_ref": H("owner"), "quote_digest": H("q"),
            "quote_expires_at": (w.clock() + timedelta(minutes=10)).isoformat(), **over}
    w.ledger.prepare_build(w.api, **args)
    return w.ledger.open_build(w.api, **args), args


def test_a_sent_build_is_listed_and_blocks_every_other_until_it_is_decided(w):
    got, args = opened(w)
    assert got == {"state": "unconfirmed"} == w.ledger.open_build(w.api, **args)              # the same one, again
    doc = w.ledger.read_builds(w.api, project="p1")
    assert doc["unconfirmed"] is True and [(b["approvalId"], b["decided"]) for b in doc["opened"]] == [("b1", False)]
    assert w.ledger.read_builds(w.api, project="p2")["opened"] == []
    refused("build_unconfirmed", opened, w, "b2")
    refused("build_unconfirmed", w.approve, "a2", w.shots(1))                 # no way around it at the ledger
    refused("operation_conflict", opened, w, "b1", quote_digest=H("other"))
    assert w.acct()["exposureNano"] == "0"
    w.approve("b1", w.shots(1))                                               # its own approval decides it
    doc = w.ledger.read_builds(w.api, project="p1")
    assert doc["unconfirmed"] is False and doc["opened"] == [] and doc["builds"][0]["approvalId"] == "b1"


def registered(w, aid="b1", **over):
    args = {"approval_id": aid, "project": "p1", "owner_ref": H("owner"), "quote_digest": H("q"),
            "quote_expires_at": (w.clock() + timedelta(minutes=10)).isoformat(), **over}
    return w.ledger.prepare_build(w.api, **args), args


def test_a_build_needs_its_registered_quote(w):
    """ChatGPT round 2 H2: Build is only possible for the quote the ledger already has on record."""
    got, args = registered(w)
    assert got == {"state": "prepared"} == w.ledger.prepare_build(w.api, **args)
    doc = w.ledger.read_builds(w.api, project="p1")
    assert doc["unconfirmed"] is False and [(b["approvalId"], b["sent"], b["decided"]) for b in doc["opened"]] == [("b1", False, False)]
    refused("build_not_prepared", w.ledger.open_build, w.api, **{**args, "approval_id": "b9"})
    for field, value in (("quote_digest", H("x")), ("project", "p2"), ("owner_ref", H("x")),
                         ("quote_expires_at", w.clock().isoformat())):
        refused("operation_conflict", w.ledger.open_build, w.api, **{**args, field: value})
    w.ledger.decline_build(w.api, approval_id="b1")
    prepare, w.ledger.prepare_build = w.ledger.prepare_build, lambda *a, **k: None          # an approve on its own
    refused("build_not_prepared", w.approve, "a9", w.shots(1))
    w.ledger.prepare_build = prepare
    assert w.acct()["exposureNano"] == "0"


def test_a_new_price_closes_the_earlier_unsent_quote_for_good(w):
    _, first = registered(w)
    got, second = registered(w, "b2")
    assert got == {"state": "prepared"} and w.acct()["pendingBuild"] == "b2"
    row = w.ledger._get("approval:b1")
    assert row["tombstone"] is True and row["closeReason"] == "not_approved"
    refused("approval_exists", w.ledger.open_build, w.api, **first)                          # the delayed Build arrives
    refused("approval_exists", w.approve, "b1", w.shots(1), quote_expires_at=first["quote_expires_at"])
    assert [b["approvalId"] for b in w.ledger.read_builds(w.api, project="p1")["opened"]] == ["b2"]
    w.ledger.open_build(w.api, **second)
    assert w.acct()["exposureNano"] == "0" and w.approve("b2", w.shots(1))["approvalId"] == "b2"


def test_a_sent_or_someone_elses_quote_is_never_closed_by_a_new_price(w):
    registered(w)
    for over in ({"owner_ref": H("someone")}, {"project": "p2"}):
        refused("build_unconfirmed", registered, w, "b2", **over)
    opened(w, "b3")                                                       # the owner's own new quote; now it is sent
    refused("build_unconfirmed", registered, w, "b4")
    assert w.ledger._get("approval:b3") is None


@pytest.mark.parametrize("first", ["build", "price"])
def test_a_build_and_a_new_price_at_the_same_moment_have_one_winner(w, first):
    """The other browser commits between this one's reads and its write: the account ETag decides."""
    from fal_capacity_ledger import LedgerConflict
    _, args = registered(w)
    real, once = w.table.submit_transaction, []
    slow, fast = ((lambda: registered(w, "b2")), lambda: w.ledger.open_build(w.api, **args)) if first == "build" else \
        ((lambda: w.ledger.open_build(w.api, **args)), lambda: registered(w, "b2"))

    def race(ops, **kw):
        if not once:
            once.append(1)
            fast()
        return real(ops, **kw)
    w.table.submit_transaction = race
    with pytest.raises(LedgerConflict):
        slow()
    w.table.submit_transaction = real
    refused("build_unconfirmed" if first == "build" else "approval_exists", slow)
    assert w.acct()["pendingBuild"] == ("b1" if first == "build" else "b2")


def test_not_approved_is_a_permanent_record_that_beats_a_delayed_approval(w):
    """ChatGPT 5.3 H3: the approve has read everything and is about to commit when the Build is declined."""
    opened(w)
    real, late = w.table.submit_transaction, []

    def delayed(ops, **kw):
        if not late and any(op[1]["RowKey"] == "approval:b1" for op in ops):
            late.append(1)
            assert w.ledger.decline_build(w.api, approval_id="b1") == {"state": "not_approved"}
        return real(ops, **kw)
    w.table.submit_transaction = delayed
    from fal_capacity_ledger import LedgerConflict
    with pytest.raises(LedgerConflict):
        w.approve("b1", w.shots(1))                                           # its ETag is no longer current
    w.table.submit_transaction = real
    refused("approval_exists", w.approve, "b1", w.shots(1))                   # and it can never commit later
    refused("approval_exists", opened, w)
    assert late and w.acct()["exposureNano"] == "0" and w.acct()["pendingBuild"] == ""
    assert w.ledger.read_build(w.api, approval_id="b1")["closeReason"] == "not_approved"
    w.approve("a2", w.shots(1))


def test_the_settlement_job_declines_only_after_the_quote_expired_and_never_an_approved_build(w):
    opened(w)
    assert w.ledger.pending_recovery_work(w.settle)["decline"] == []
    refused("quote_not_expired", w.ledger.decline_build, w.settle, approval_id="b1")
    refused("quote_not_expired", w.ledger.decline_build, w.settle, approval_id="unknown")
    w.clock.step(minutes=11)
    assert w.ledger.pending_recovery_work(w.settle)["decline"] == ["b1"]
    assert w.ledger.decline_build(w.settle, approval_id="b1") == {"state": "not_approved"}
    assert w.ledger.pending_recovery_work(w.settle)["decline"] == []
    refused("quote_expired", opened, w, "b2", quote_expires_at=w.clock().isoformat())
    w2 = V3World()
    opened(w2)
    w2.approve("b1", w2.shots(1))
    held = w2.acct()["exposureNano"]
    assert w2.ledger.decline_build(w2.api, approval_id="b1") == {"state": "approved"} and w2.acct()["exposureNano"] == held


def test_a_stop_also_decides_a_sent_build(w):
    opened(w)
    w.ledger.cancel(w.api, approval_id="b1")
    assert w.acct()["pendingBuild"] == "" and w.ledger.decline_build(w.api, approval_id="b1") == {"state": "stopped"}


def test_only_the_api_opens_a_build(w):
    for caller in (w.settle, w.lane, w.adopter, w.collector):
        for command in (w.ledger.prepare_build, w.ledger.open_build):
            refused("role_denied", command, caller, approval_id="b", project="p", owner_ref=H("o"),
                    quote_digest=H("q"), quote_expires_at=w.clock().isoformat())
    refused("role_denied", w.ledger.decline_build, w.adopter, approval_id="b")


# ------------------------------------------------------------------ fair publishing (H4)
def test_ten_videos_that_cannot_be_published_never_hide_the_eleventh(w):
    from fal_capacity_ledger import FINAL_BACKOFF
    for i in range(12):
        lane = complete(w, f"v{i:02d}", 1)
        w.ledger.release_lane(lane, lane="long-video")
        w.collector_tick()
        w.ledger.release_fence(w.settle)
        w.clock.step(seconds=5)
    due = lambda: w.ledger.read_pending_finals(w.adopter)["approvals"]                        # noqa: E731
    first = due()
    assert len(first) == 10 and first[0] == "v11" and "v00" not in first
    for aid in first:
        assert w.ledger.start_final_try(w.adopter, approval_id=aid) == {"tries": 1}           # recorded, then it fails
    assert due() == ["v01", "v00"]                                             # the rest get their turn at once
    refused("not_due", w.ledger.start_final_try, w.adopter, approval_id="v11")
    w.clock.step(minutes=5)
    assert due()[:2] == ["v01", "v00"] and len(due()) == 10                    # untried still first, then the retries
    w.ledger.record_final(w.adopter, **receipt("v00"))
    refused("final_exists", w.ledger.start_final_try, w.adopter, approval_id="v00")
    for wait in FINAL_BACKOFF:
        w.ledger.start_final_try(w.adopter, approval_id="v11")
        w.clock.step(seconds=wait.total_seconds() + 3700 * 24)
    refused("role_denied", w.ledger.start_final_try, w.api, approval_id="v01")


# ------------------------------------------------------------------ status reads (15, 19) and the open check (11)
def test_build_status_matches_the_ledger_and_is_api_only(w):
    w.approve("a1", w.shots(2))
    lane = w.worker()
    w.complete_shot(lane, "item:a1:000")
    lose_reply(w, "item:a1:001", lane)
    b = w.ledger.read_build(w.api, approval_id="a1")
    assert [(s["position"], s["state"], s["attempt"], s["archived"]) for s in b["shots"]] == [
        (1, "final", "submitted", True), (2, "admitted", "unknown", False)]
    assert (b["postedNano"], b["holdNano"]) == (w.acct()["postedNano"], w.acct()["exposureNano"])
    assert b["billedNano"] == str(int(1.5 * 10**9)) == b["shots"][0]["billedNano"]        # Fal's own bill
    assert b["fenced"] is True and b["state"] == "active" and b["project"] == "p1" and b["finalAt"] is None
    refused("role_denied", w.ledger.read_build, w.adopter, approval_id="a1")
    refused("not_found", w.ledger.read_build, w.api, approval_id="a2")
    assert w.ledger.read_builds(w.api, project="p2") == {"builds": [], "opened": [], "unconfirmed": False}
    assert [x["approvalId"] for x in w.ledger.read_builds(w.api, project="p1")["builds"]] == ["a1"]


def test_builds_are_newest_first(w):
    complete(w, "a1", 1)
    w.collector_tick()
    w.ledger.release_fence(w.settle)
    w.ledger.record_final(w.adopter, **receipt())
    w.clock.step(seconds=30)
    w.approve("a2", w.shots(1, prefix="b"))
    got = w.ledger.read_builds(w.api, project="p1")["builds"]
    assert [(b["approvalId"], b["state"], b["final"]) for b in got] == [("a2", "active", False), ("a1", "complete", True)]


def test_open_challenge_shows_the_check_without_its_nonce_and_only_while_it_is_open(w):
    assert w.ledger.read_open_challenge(w.collector) is None
    ch = w.challenge("reverify")
    got = w.ledger.read_open_challenge(w.lane)
    assert got["challengeId"] == ch["challengeId"] and "nonce" not in got
    assert (got["renderAttested"], got["policyAttested"]) == (False, False)
    w.attest(ch)
    got = w.ledger.read_open_challenge(w.api)
    assert (got["renderAttested"], got["policyAttested"]) == (True, True)
    refused("role_denied", w.ledger.read_open_challenge, w.adopter)
    w.ledger.stop(w.api)                                       # a Stop after the check makes it useless
    assert w.ledger.read_open_challenge(w.collector) is None


def test_reads_and_results_match_the_published_contract(w):
    doc = json.load(open(os.path.join(os.path.dirname(__file__), "..", "ledger_writer_protocol.json")))
    complete(w)
    w.ledger.record_final(w.adopter, **receipt())
    w.challenge("reverify")
    for kind, got in (("build", w.ledger.read_build(w.api, approval_id="a1")),
                      ("builds", w.ledger.read_builds(w.api, project="p1")),
                      ("final", w.ledger.read_final(w.api, approval_id="a1")),
                      ("tag_floor", {"from": "x"}),
                      ("pending_finals", w.ledger.read_pending_finals(w.adopter)),
                      ("open_challenge", w.ledger.read_open_challenge(w.api))):
        assert sorted(got) == doc["readRequired"][kind], kind
