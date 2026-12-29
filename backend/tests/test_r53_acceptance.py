"""Release 5.3 mandatory acceptance tests A to H (offline, synthetic only). I is test_r53_demo.

The world is r53_synthetic: real API, ledger writer, clients, lane worker, settlement, adopter, media checks and
ffmpeg assembly; synthetic Fal, tables and Blob. No network, no credential, no spend."""
import json
import shutil
import subprocess
import sys
from datetime import timedelta
from hashlib import sha256
from pathlib import Path

import pytest

import ledger_worker_main as lwm
import long_video_routes as routes
import r53_synthetic as syn
from fal_capacity_ledger import ROLE_ADOPT_LONG, ROLE_API, ROLE_SETTLE, final_path
from r53_synthetic import LONG, OTHER_H, OWNER_H, PROJECT, SyntheticStudio

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "gateway"))
pytestmark = pytest.mark.skipif(not all(shutil.which(t, path="/usr/bin") for t in ("ffmpeg", "ffprobe")),
                                reason="requires /usr/bin/ffmpeg and ffprobe")


@pytest.fixture
def make(tmp_path, monkeypatch):
    def no_network(*_a, **_k):
        pytest.fail("the synthetic world must not open a network connection")
    import socket
    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr("time.sleep", lambda s: None)
    for name in syn.CLOUD_SETTINGS:
        monkeypatch.delenv(name, raising=False)
    return lambda **kw: SyntheticStudio(tmp_path, monkeypatch, **{"shots": 2, "seconds": 5, **kw})


def seen(s, quote_id, session=None):
    """The owner's status, which must also pass the gateway's own field-by-field check."""
    from studio_durable_gateway.app import _build_status
    got = s.status(quote_id, session)
    assert got.status_code == 200, got.text
    return _build_status(got.json(), PROJECT, quote_id)


def listed(s, session=None):
    from studio_durable_gateway.app import _build_list
    got = s.builds(session)
    assert got.status_code == 200, got.text
    return _build_list(got.json(), PROJECT)


def start(s, **kw):
    s.collector()
    q = s.quote(**kw)
    hold = s.preview(q).json()
    got = s.build(q, hold)
    assert got.status_code == 200 and got.json()["state"] == "approved", got.text
    return q["quote_id"], hold


def until(s, quote_id, phases, minutes):
    for _ in range(0, minutes, 5):
        if seen(s, quote_id)["phase"] in phases:
            return seen(s, quote_id)
        s.minutes(5)
    return seen(s, quote_id)


def settled(s, quote_id, minutes=30):
    for _ in range(0, minutes, 5):
        if not seen(s, quote_id)["settling"]:
            break
        s.minutes(5)
    b = seen(s, quote_id)
    assert b["settling"] is False and b["held_nano"] == "0", b
    return b


def next_build_can_start(s, session=None):
    assert listed(s, session)["readiness"]["state"] == "ready"
    q, _ = start(s, shots=1)
    return q


def duration(data, tmp_path):
    f = tmp_path / "played.mp4"
    f.write_bytes(data)
    out = subprocess.run(["/usr/bin/ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                          "default=nk=1:nw=1", str(f)], capture_output=True, check=True, text=True).stdout
    return float(out)


# ================================================================== A. the normal build, end to end
def test_a_twelve_shots_one_approval_browser_closed_then_played_from_a_new_session(make, tmp_path):
    s = make(shots=12, seconds=10)
    quote_id, hold = start(s)
    assert int(hold["values"]["maxChargeNano"]) == 12 * 10**9
    s.api.close()                                                     # the browser is gone; only the jobs run
    s.api = s.new_session()
    began = s.clock()
    b = until(s, quote_id, ("ready", "failed", "stopped"), 240)
    assert b["phase"] == "ready", b
    assert s.clock() - began > timedelta(hours=1.5)
    b = settled(s, quote_id)

    fresh = s.new_session()                                           # it knows only who the owner is
    top = listed(s, fresh)["builds"][0]
    assert (top["quote_id"], top["phase"]) == (quote_id, "ready")
    got = s.play(quote_id, fresh)
    assert got.status_code == 200 and got.headers["cache-control"] == "private, no-store"
    final = s.w.ledger.read_final(s.w.api, approval_id=quote_id)
    assert sha256(got.content).hexdigest() == final["sha256"] and len(got.content) == final["sizeBytes"]
    assert abs(duration(got.content, tmp_path) - 120) < 0.5
    part = fresh.get(s.url(f"quotes/{quote_id}/export"), headers={**OWNER_H, "Range": "bytes=0-99"})
    assert part.status_code == 206 and part.content == got.content[:100]

    assert s.fal.posts == 12 and [x["state"] for x in b["shots"]] == ["saved"] * 12
    assert b["charged_nano"] == str(sum(s.fal.cost(r) for r in s.fal.requests)) == str(6 * 10**9)
    assert s.money()[1] == 0 and s.w.ledger.read_fence(s.w.api) is None
    approvals = [k for k in s.w.table.rows if k[1].startswith("approval:")]
    assert len(approvals) == 1                                        # one authorization, ever
    next_build_can_start(s, fresh)


# ================================================================== B. a cold start
def test_b_a_starting_service_changes_nothing_and_clears_by_itself(make, monkeypatch):
    s = make()
    s.collector()
    from ledger_identity import LedgerConfigError
    real = routes._r184_deps

    def starting():
        raise LedgerConfigError("the ledger writer is not the expected protocol and inventory")
    q = s.quote()
    monkeypatch.setattr(routes, "_r184_deps", starting)
    for got in (s.builds(), s.preview(q), s.status(q["quote_id"])):
        assert got.status_code == 503 and got.json()["detail"]["code"] == "ledger_unavailable"
    assert s.money() == (0, 0)
    monkeypatch.setattr(routes, "_r184_deps", real)                   # it is up: the same reads now answer
    assert listed(s)["readiness"]["state"] == "ready"
    hold = s.preview(q).json()
    assert s.build(q, hold).status_code == 200
    s.minutes(4)
    down = lwm.main(env={"LEDGER_LANE": "long-video"}, connect=lambda e: starting(), out=__import__("io").StringIO())
    assert down == 4 and s.fal.posts == 0                             # a job that cannot reach it sends nothing
    assert until(s, q["quote_id"], ("ready",), 60)["phase"] == "ready" and s.fal.posts == 2


# ================================================================== C. the Build answer is lost
def lose(names, *, commit, times=1):
    """A transport that loses the answer of ``names`` (committed or never delivered)."""
    left = [times]

    def wrap(send):
        def transport(method, url, headers, body, timeout):
            if left[0] and any(url.endswith("/" + n) for n in names):
                left[0] -= 1
                if commit:
                    send(method, url, headers, body, timeout)
                raise TimeoutError("synthetic: no answer")
            return send(method, url, headers, body, timeout)
        return transport
    return wrap


def test_c_a_lost_answer_that_committed_is_recovered_after_expiry_with_no_new_charge_or_hold(make):
    s = make()
    s.collector()
    q = s.quote()
    hold = s.preview(q).json()
    s.faults[ROLE_API] = lose(["approve", "op"], commit=True, times=2)
    assert s.build(q, hold).json()["state"] == "approval_pending_confirmation"
    s.faults.clear()
    money = s.money()
    s.w.clock.step(minutes=20)                                         # the quote has expired
    s.collector()
    fresh = s.new_session()
    b = seen(s, q["quote_id"], fresh)
    assert b["phase"] == "rendering" and b["max_charge_nano"] == hold["values"]["maxChargeNano"]
    assert s.money() == money and money[1] == int(hold["values"]["maxChargeNano"])
    assert until(s, q["quote_id"], ("ready",), 60)["phase"] == "ready" and s.fal.posts == 2


def test_c_a_lost_answer_that_did_not_commit_is_unknown_until_the_ledger_can_say_no(make):
    s = make()
    s.collector()
    q = s.quote()
    hold = s.preview(q).json()
    s.faults[ROLE_API] = lose(["approve"], commit=False)
    assert s.build(q, hold).json()["state"] == "approval_pending_confirmation"
    fresh = s.new_session()                                            # it has stored nothing
    doc = listed(s, fresh)
    assert (doc["builds"][0]["quote_id"], doc["builds"][0]["phase"]) == (q["quote_id"], "unconfirmed")
    assert doc["readiness"]["reasons"] == ["build_unconfirmed"] and s.money() == (0, 0)
    q2 = s.quote()
    got = s.preview(q2, fresh)                                         # a second Build is not even offered meanwhile
    assert got.status_code == 422 and got.json()["detail"]["code"] == "build_unconfirmed" and s.money() == (0, 0)
    s.minutes(16)                                                      # nobody looks: the settlement job decides
    assert listed(s, fresh)["builds"][0]["phase"] == "not_approved" and s.w.ledger._get("approval:" + q["quote_id"])["tombstone"]
    assert seen(s, q["quote_id"], fresh)["phase"] == "not_approved"
    assert s.build(q, hold).status_code in (409, 422) and s.money() == (0, 0)      # the old quote is dead
    next_build_can_start(s)


def test_c_a_build_delayed_before_it_arrives_is_known_to_a_fresh_browser_and_closed_before_another(make):
    """ChatGPT round 2 H2: browser A selects Build, its request is delayed on the way, and A closes."""
    s = make()
    s.collector()
    a = s.quote()
    a_hold = s.preview(a).json()                                       # Build was offered, so it is on record
    fresh = s.new_session()                                            # browser B has stored nothing
    doc = listed(s, fresh)
    assert [(b["quote_id"], b["phase"]) for b in doc["builds"]] == [(a["quote_id"], "prepared")]
    b = s.quote(fresh)
    unregistered = s.build(b, a_hold, fresh)                           # B cannot build around the record
    assert unregistered.status_code == 422 and unregistered.json()["detail"]["code"] == "build_not_prepared"
    b_hold = s.preview(b, fresh).json()                                # B's price: A's quote is closed first, for good
    assert seen(s, a["quote_id"], fresh)["phase"] == "not_approved"
    late = s.build(a, a_hold)                                          # A's request arrives now
    assert late.status_code == 409 and late.json()["detail"]["code"] == "approval_exists" and s.money() == (0, 0)
    assert s.build(b, b_hold, fresh).json()["state"] == "approved"
    assert s.build(a, a_hold).status_code == 409                       # and again, during B's build
    assert until(s, b["quote_id"], ("ready",), 60)["phase"] == "ready" and s.fal.posts == 2
    assert [x["quote_id"] for x in listed(s, fresh)["builds"]] == [b["quote_id"]]


def test_c_a_delayed_build_that_arrives_first_is_the_one_that_runs(make):
    s = make()
    s.collector()
    a = s.quote()
    a_hold = s.preview(a).json()
    fresh = s.new_session()
    b = s.quote(fresh)
    assert s.build(a, a_hold).json()["state"] == "approved"            # it arrives before B asks for a price
    got = s.build(b, a_hold, fresh)
    assert got.status_code in (409, 422) and seen(s, a["quote_id"], fresh)["phase"] == "rendering"
    held = s.money()[1]
    s.preview(b, fresh)
    assert s.money()[1] == held and until(s, a["quote_id"], ("ready",), 60)["phase"] == "ready" and s.fal.posts == 2


# ================================================================== D. ledger contention
def clash(every):
    """The first and then every ``every``-th command is refused as a concurrent write, before the writer."""
    count = [0]

    def wrap(send):
        def transport(method, url, headers, body, timeout):
            if not any(x in url for x in ("/v1/read/", "/healthz")):
                count[0] += 1
                if count[0] % every == 1:
                    return 409, json.dumps({"code": "concurrent_update", "retry": True}).encode()
            return send(method, url, headers, body, timeout)
        return transport
    wrap.count = count
    return wrap


def test_d_heavy_contention_everywhere_still_sends_each_shot_once(make):
    s = make(shots=3)
    s.collector()
    faults = {role: clash(2) for role in (ROLE_API, LONG, ROLE_SETTLE, ROLE_ADOPT_LONG)}
    s.faults.update(faults)
    q = s.quote()
    assert s.build(q, s.preview(q).json()).json()["state"] == "approved"
    b = until(s, q["quote_id"], ("ready", "failed"), 120)
    assert b["phase"] == "ready" and s.fal.posts == 3 and all(f.count[0] > 1 for f in faults.values())
    assert settled(s, q["quote_id"])["charged_nano"] == str(3 * 250_000_000)


def test_d_an_answer_lost_while_asking_to_send_never_sends_twice(make):
    s = make()
    quote_id, _ = start(s)
    s.faults[LONG] = lose(["mark_sending"], commit=True)               # permission given, never received
    s.minutes(10)
    assert s.fal.posts == 0
    b = until(s, quote_id, ("failed",), 30)
    assert (b["phase"], b["reason"]) == ("failed", "send_lost") and s.fal.posts == 0


# ================================================================== E. an unknown provider submission
def test_e_a_lost_provider_answer_is_proven_from_fals_records_and_the_build_continues(make):
    s = make(shots=3)
    s.fal.lose_reply = {2}
    quote_id, _ = start(s)
    for _ in range(24):
        s.minutes(5)
        if s.fal.posts == 2 and seen(s, quote_id)["reason"] == "send_unconfirmed":
            break
    else:
        pytest.fail("the unknown state was never shown")
    assert until(s, quote_id, ("ready", "failed"), 120)["phase"] == "ready"
    assert s.fal.posts == 3 and settled(s, quote_id)["charged_nano"] == str(3 * 250_000_000)


def test_e_a_send_fal_never_received_holds_for_a_day_then_frees_the_next_build(make):
    s = make(shots=3)
    s.fal.never_arrive = {2}
    quote_id, hold = start(s)
    s.minutes(60)
    b = seen(s, quote_id)
    assert (b["phase"], b["reason"], b["shot"], s.fal.posts) == ("rendering", "send_unconfirmed", 2, 2)
    assert listed(s)["readiness"]["reasons"] == ["another_build_open"]
    s.quiet(21)
    s.minutes(5)
    assert seen(s, quote_id)["phase"] == "rendering"                   # not yet a full day
    s.quiet(3)
    b = until(s, quote_id, ("failed",), 15)
    assert (b["phase"], b["reason"]) == ("failed", "send_lost")
    b = settled(s, quote_id)
    assert [x["state"] for x in b["shots"]] == ["saved", "never_received", "not_sent"] and s.fal.posts == 2
    next_build_can_start(s)


# ================================================================== F. Stop and safety
def test_f_an_administrator_stop_mid_render_holds_new_sends_and_is_never_cleared_by_the_jobs(make):
    s = make(shots=3)
    quote_id, _ = start(s)
    s.minutes(5)
    assert s.fal.posts == 1
    s.w.stop()
    s.minutes(40)
    b = seen(s, quote_id)
    assert s.fal.posts == 1 and b["stopped"] is True and b["shots"][0]["state"] == "saved"   # what was sent is kept
    assert (b["phase"], b["reason"]) == ("rendering", "stopped_by_administrator")
    assert s.w.acct()["dispatchStopped"] is True and s.w.acct()["admissionStopped"] is True
    assert "stopped_by_administrator" in listed(s)["readiness"]["reasons"]
    s.resume()
    assert until(s, quote_id, ("ready",), 90)["phase"] == "ready" and s.fal.posts == 3


def test_f_a_stop_while_a_send_is_unknown_keeps_the_hold_and_the_stop(make):
    s = make()
    s.fal.never_arrive = {1}
    quote_id, hold = start(s)
    s.minutes(5)
    s.w.stop()
    s.minutes(60)
    b = seen(s, quote_id)
    assert b["reason"] == "send_unconfirmed" and b["held_nano"] == hold["values"]["maxChargeNano"] and s.fal.posts == 1
    assert s.w.acct()["dispatchStopped"] is True


def test_f_the_owners_stop_ends_the_plan_and_releases_only_what_was_never_sent(make):
    s = make(shots=3)
    quote_id, _ = start(s)
    s.minutes(5)
    got = s.api.post(s.url(f"quotes/{quote_id}/cancel"), headers=OWNER_H)
    assert got.status_code == 200 and got.json()["state"] == "cancelled"
    b = settled(s, quote_id, 45)
    assert b["phase"] == "stopped" and s.fal.posts == 1 and b["charged_nano"] == "250000000"
    next_build_can_start(s)


def test_f_a_wrong_render_key_never_sends(make, monkeypatch):
    s = make()
    quote_id, _ = start(s)
    monkeypatch.setattr(syn, "FAL_KEY", "other:synthetic")
    s.minutes(15)
    assert s.fal.posts == 0 and seen(s, quote_id)["phase"] == "rendering"


def test_f_stale_evidence_blocks_the_build_and_clears_by_itself(make):
    s = make()
    s.collector()
    s.w.clock.step(minutes=30)                                         # no balance or price reading for half an hour
    q = s.quote()
    assert listed(s)["readiness"]["reasons"] == ["waiting_for_ledger_data"]
    got = s.preview(q)                                                 # no current price: no maximum to approve
    assert got.status_code == 422 and got.json()["detail"]["code"] == "price_unavailable"
    got = s.build(q, {"confirm": "0" * 64, "cutoff": (s.clock() + timedelta(hours=6)).isoformat()})
    assert got.status_code in (409, 422) and s.money() == (0, 0), got.text
    s.w.new_epoch()                                                    # the collector's own next run after a gap
    for _ in range(3):
        s.w.clock.step(seconds=59)
        s.collector()
    assert listed(s)["readiness"]["state"] == "ready"
    q = s.quote()
    assert s.build(q, s.preview(q).json()).json()["state"] == "approved"


def test_f_insufficient_funds_is_refused_and_holds_nothing(make):
    s = make(balance_usd=4, shots=6)                                    # $2 is always kept in reserve
    s.collector()
    q = s.quote()
    hold = s.preview(q)
    got = s.build(q, hold.json())
    assert got.status_code == 422 and got.json()["detail"]["code"] == "insufficient_capacity" and s.money() == (0, 0)


def test_f_the_two_dollar_refusal_and_the_deposit_confirmed_once(make):
    """The 12-28 incident, end to end: finished shots count at list price, so a build is refused although Fal shows
    money, and a deposit did not help. The owner confirms the deposit once; every later build is still one click."""
    s = make(balance_usd=8, shots=10)                                    # ten shots: $5 list, $2.50 charged by Fal
    first, _ = start(s)
    until(s, first, ("ready",), 240)
    settled(s, first)
    q = s.quote(shots=4)                                                 # $2 at list price
    hold = s.preview(q).json()
    a = listed(s)["account"]
    assert (a["evidence"], a["quote_id"], a["quote_max_nano"], a["quote_short_nano"], a["quote_reason"], a["limited_by"]) == (
        "fresh", q["quote_id"], "2000000000", "1000000000", "funding_limit_reached", "funding")
    assert (a["balance_nano"], a["posted_nano"], a["billed_nano"], a["capacity_nano"], a["unconfirmed_nano"]) == (
        "5500000000", "5000000000", "2500000000", "1000000000", "0")
    money = s.money()
    got = s.build(q, hold)
    assert got.status_code == 422 and got.json()["detail"]["code"] == "funding_limit_reached" and s.money() == money

    s.balance_nano += 25 * 10**9                                         # the deposit: seen, never counted by itself
    s.minutes(7)
    q = s.quote(shots=4)
    hold = s.preview(q).json()
    a = listed(s)["account"]
    assert (a["unconfirmed_nano"], a["deposit_ready"], a["quote_reason"], a["capacity_nano"]) == (
        "25000000000", True, "deposit_unconfirmed", "1000000000")
    got = s.build(q, hold)
    assert got.status_code == 422 and got.json()["detail"]["code"] == "deposit_unconfirmed" and s.money() == money

    wrong, _ = s.deposit(20)
    assert wrong.status_code == 422 and wrong.json()["detail"]["code"] == "deposit_mismatch"
    shown, done = s.deposit(25)
    assert (shown.json()["values"]["balanceNano"], shown.json()["values"]["countedNano"]) == ("30500000000", "30500000000")
    assert done.json()["state"] == "committed" and s.money() == money    # nothing spent, held or released
    url, body = s.sent_deposit
    again = s.api.post(url, json=body, headers={**OWNER_H, "X-Ledger-Owner-Token": s.owner_token()})
    assert again.json()["state"] == "committed"                          # the same press again: the same answer
    twice, _ = s.deposit(25)
    assert twice.status_code == 422                                      # the same money is never a second deposit
    a = listed(s)["account"]
    assert (a["unconfirmed_nano"], a["checkpoint_nano"], a["posted_since_nano"], a["capacity_nano"], a["quote_reason"]) == (
        "0", "30500000000", "0", "28500000000", None)

    for spent in ("500000000", "1000000000"):                            # two builds, each one click, no new confirmation
        q = s.quote(shots=2)
        got = s.build(q, s.preview(q).json())
        assert got.json().get("state") == "approved", (spent, got.text)
        until(s, q["quote_id"], ("ready",), 120)
        assert settled(s, q["quote_id"])["charged_nano"] == "500000000"
        a = listed(s)["account"]
        assert (a["baseline_nano"], a["unconfirmed_nano"], a["balance_nano"]) == (
            "8000000000", "0", str(30500000000 - int(spent)))
    assert a["capacity_nano"] == "26500000000"                           # $30.50 less $2 at list price less the $2 reserve


def test_f_the_account_is_shown_only_to_an_owner_of_the_ledger(make):
    """Review round 1, H3: someone else who owns this very project sees the project's videos and no team money."""
    s = make()
    quote_id, _ = start(s)
    until(s, quote_id, ("ready",), 60)
    assert listed(s)["account"]["quote_id"] is None and listed(s)["readiness"]["available_nano"] is not None
    s.people[syn.OWNER] = "00000000-0000-0000-0000-000000000099"
    doc = listed(s)
    assert doc["account"] is None and doc["readiness"]["available_nano"] is None and doc["builds"][0]["quote_id"] == quote_id
    s.balance_nano += 100 * 10**9
    s.minutes(7)
    hold = s.preview(s.quote(shots=24)).json()
    assert str(s.balance_nano) not in json.dumps(hold)
    shown, done = s.deposit(100)                                         # nor may they look at or confirm a deposit
    assert shown.status_code == 422 and shown.json()["detail"]["code"] == "owner_required" and done is None
    assert str(s.balance_nano) not in shown.text
    s.people[syn.OWNER] = None                                           # a token that names nobody at Microsoft
    assert listed(s)["account"] is None


def test_f_an_unreadable_summary_is_said_and_hides_nothing_else(make, monkeypatch):
    s = make()
    s.collector()
    real = s.w.ledger.account_summary

    def down(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(s.w.ledger, "account_summary", down)
    s.writer = type(s.writer)(s.writer.app, headers=s.writer.headers, raise_server_exceptions=False)
    assert listed(s)["account"] is None and listed(s)["readiness"]["state"] == "ready"
    monkeypatch.setattr(s.w.ledger, "account_summary", real)
    assert listed(s)["account"]["evidence"] == "fresh"


@pytest.mark.parametrize("change", ["digest", "confirm", "cutoff", "token_reused", "no_token"])
def test_f_a_changed_or_unsigned_build_is_refused_and_holds_nothing(make, change):
    s = make()
    s.collector()
    q = s.quote()
    hold, token = s.preview(q).json(), s.owner_token()
    if change == "token_reused":
        assert s.build(q, hold, token=token).status_code == 200
        money = s.money()
        q2 = s.quote()
        assert s.build(q2, s.preview(q2).json(), token=token).status_code == 422 and s.money() == money
        return
    over = {"digest": {"quote_digest": "0" * 64}, "confirm": {"confirm": "0" * 64},
            "cutoff": {"cutoff": (s.clock() + timedelta(hours=9)).isoformat()}}.get(change, {})
    if change == "no_token":
        got = s.api.post(s.url(f"quotes/{q['quote_id']}/approve"), headers=OWNER_H,
                         json={"quote_digest": q["quote_digest"], "confirm": hold["confirm"], "cutoff": hold["cutoff"]})
    else:
        got = s.build(q, hold, **over)
    assert got.status_code in (409, 422) and s.money() == (0, 0), got.text


def test_f_pressing_build_twice_approves_and_charges_once(make):
    s = make()
    s.collector()
    q = s.quote()
    hold = s.preview(q).json()
    first, second = s.build(q, hold), s.build(q, hold, s.new_session())
    assert first.json()["state"] == second.json()["state"] == "approved"      # the same approval, read back
    assert s.money() == (0, int(hold["values"]["maxChargeNano"]))
    q2 = s.quote()
    got = s.build(q2, s.preview(q2).json())
    assert got.status_code == 409 and got.json()["detail"]["code"] == "lane_fenced"
    assert until(s, q["quote_id"], ("ready",), 60)["phase"] == "ready" and s.fal.posts == 2


def test_f_an_expired_quote_is_refused(make):
    s = make()
    s.collector()
    q = s.quote()
    hold = s.preview(q).json()
    s.w.clock.step(minutes=11)
    s.collector()
    assert s.build(q, hold).status_code == 422 and s.preview(q).status_code == 422 and s.money() == (0, 0)


def test_f_a_price_rise_before_build_needs_a_new_look_and_after_it_stops_the_plan(make):
    s = make(shots=3)
    s.collector()
    q = s.quote()
    hold = s.preview(q).json()
    s.price = "0.12"
    s.collector()
    got = s.build(q, hold)
    assert got.status_code == 409 and got.json()["detail"]["code"] == "confirm_mismatch" and s.money() == (0, 0)
    assert s.preview(q).status_code == 409                             # the refused quote is closed for good
    q = s.quote()
    higher = s.preview(q).json()
    assert int(higher["values"]["maxChargeNano"]) > int(hold["values"]["maxChargeNano"])
    assert s.build(q, higher).json()["state"] == "approved"            # the owner saw the new maximum
    s.minutes(5)
    s.price = "0.20"
    b = until(s, q["quote_id"], ("failed",), 60)
    assert (b["phase"], b["reason"], s.fal.posts) == ("failed", "price_changed", 1)
    assert int(settled(s, q["quote_id"])["charged_nano"]) <= int(higher["values"]["maxChargeNano"])
    s.collector()
    next_build_can_start(s)


def test_f_a_failed_shot_ends_the_build_with_its_reason_and_frees_the_next(make):
    s = make(shots=3)
    s.fal.fail = {2}
    quote_id, _ = start(s)
    b = until(s, quote_id, ("failed",), 90)
    assert (b["phase"], b["reason"], s.fal.posts) == ("failed", "shot_failed", 2)
    assert [x["state"] for x in settled(s, quote_id)["shots"]] == ["saved", "failed", "not_sent"]
    next_build_can_start(s)


def test_f_conflicting_evidence_stops_everything(make):
    s = make()
    quote_id, _ = start(s)
    s.minutes(9)
    rid = next(iter(s.fal.requests))
    s.w.ledger.publish_evidence(s.w.collector, epoch=s.w.epoch, claim=s.w.claim, rows=[
        {"kind": "reqterm", "key": f"t-{rid}", "request_id": rid, "accountFp": syn.base.ACCOUNT, "env": syn.base.ENV,
         "endpoint_id": "other/model", "ended_at": s.clock().isoformat(), "status_code": 500, "readComplete": True}])
    assert s.w.acct()["dispatchStopped"] is True
    s.minutes(30)
    assert s.fal.posts == 1 and seen(s, quote_id)["stopped"] is True


# ================================================================== G. media, publication and privacy
def shot_blob(s, quote_id, position):
    return next(k for k in s.container.objects if f"/{quote_id}/shots/{position:03d}/" in k)


@pytest.mark.parametrize("damage", ["missing", "replaced", "corrupt"])
def test_g_a_damaged_saved_clip_is_never_joined_or_served(make, damage, monkeypatch):
    s = make()
    monkeypatch.setattr(syn.lam, "publish_pending", lambda *a, **k: ({}, {}))        # hold the joining back
    quote_id, _ = start(s)
    assert until(s, quote_id, ("finishing",), 60)["phase"] == "finishing"
    key = shot_blob(s, quote_id, 2)
    if damage == "missing":
        s.container.objects.pop(key)
    elif damage == "replaced":
        s.container._put(key, s.fal.clips[0], "video/mp4", {})
    else:
        path = s.container.objects[key]["path"]
        path.write_bytes(path.read_bytes()[:-1] + b"!")
    import importlib
    importlib.reload(syn.lam)
    code, rep = s.adopter()
    assert code == 2 and quote_id in rep["finalHeld"] and final_path(PROJECT, quote_id) not in s.container.objects
    assert seen(s, quote_id)["phase"] == "finishing" and s.play(quote_id).status_code == 404


def test_g_an_interrupted_save_is_finished_later_without_another_render(make):
    s = make()
    quote_id, _ = start(s)
    s.faults[ROLE_ADOPT_LONG] = lose(["record_archive"], commit=False, times=3)
    assert until(s, quote_id, ("ready",), 90)["phase"] == "ready" and s.fal.posts == 2


@pytest.mark.parametrize("commit", [True, False])
def test_g_an_interrupted_publication_is_finished_later_and_never_overwritten(make, commit):
    s = make()
    quote_id, _ = start(s)
    s.faults[ROLE_ADOPT_LONG] = lose(["record_final", "final"], commit=commit, times=2)
    assert until(s, quote_id, ("ready",), 90)["phase"] == "ready"
    key = final_path(PROJECT, quote_id)
    before = (s.container.objects[key]["etag"], s.container.uploads)
    for _ in range(3):
        assert s.adopter()[0] == 0
    assert (s.container.objects[key]["etag"], s.container.uploads) == before
    assert s.play(quote_id).status_code == 200


@pytest.mark.parametrize("damage,code", [("missing", 404), ("replaced", 409), ("corrupt", 409)])
def test_g_a_damaged_final_is_never_served(make, damage, code):
    s = make()
    quote_id, _ = start(s)
    assert until(s, quote_id, ("ready",), 60)["phase"] == "ready"
    key = final_path(PROJECT, quote_id)
    data = s.container.objects[key]["path"].read_bytes()
    if damage == "missing":
        s.container.objects.pop(key)
    elif damage == "replaced":
        other = data[:-9] + b"different"
        s.container._put(key, other, "video/mp4", {"sha256": sha256(other).hexdigest()})
    else:
        s.container.objects[key]["path"].write_bytes(data[:-1] + b"!")
    got = s.play(quote_id)
    assert got.status_code == code and b"ftyp" not in got.content


def test_g_nobody_else_can_see_play_or_stop_a_build(make):
    s = make()
    quote_id, _ = start(s)
    until(s, quote_id, ("ready",), 60)
    for headers, code in ((OTHER_H, 403), ({"Authorization": "Bearer x"}, 401)):
        assert s.play(quote_id, headers=headers).status_code == code
        assert s.status(quote_id, headers=headers).status_code == code
        assert s.builds(headers=headers).status_code == code
        assert s.api.post(s.url(f"quotes/{quote_id}/cancel"), headers=headers).status_code == code


def test_g_no_answer_or_job_report_carries_a_prompt_or_a_secret(make):
    s = make()
    quote_id, _ = start(s, brief="a private synthetic brief")
    until(s, quote_id, ("ready",), 60)
    text = json.dumps([s.log, s.status(quote_id).json(), s.builds().json()], default=str)
    for private in ("private synthetic brief", "synthetic shot", syn.FAL_KEY, "nonce", ".fal.run"):
        assert private not in text


# ================================================================== H. settlement of long plans
def test_h_a_plan_of_more_than_two_hours_settles_and_closes_by_itself(make):
    s = make(shots=3)
    s.fal.seconds = 55 * 60                                            # Fal takes 55 minutes for each shot
    quote_id, _ = start(s)
    began = s.clock()
    b = until(s, quote_id, ("ready", "failed"), 330)
    assert b["phase"] == "ready", b
    assert s.clock() - began > timedelta(hours=2.5)
    done = s.clock()
    settled(s, quote_id)
    assert s.clock() - done <= timedelta(minutes=15)                   # no manual start and no hourly sweep
    assert s.w.ledger.read_fence(s.w.api) is None
    next_build_can_start(s)
