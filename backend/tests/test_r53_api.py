"""Release 5.3, the API: build status for a returning owner, a lost Build answer, readiness, and playback from
the ledger's own final receipt. Real main.app routes and stored quotes; no Azure, no Entra, no Fal."""
import dataclasses
import json
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import pytest

import ledger_builds as lb
import ledger_studio as st
import long_video_routes as routes
from fal_capacity_ledger import final_path
from ledger_client import COMMITTED, REFUSED, RETRY, UNAVAILABLE, UNKNOWN, Outcome
from ledger_payload_rows import PayloadRows
from test_long_video_hosted import OTHER_H, OWNER_H, PROJECT, world  # noqa: F401
from test_r184_export import DATA, r                                  # noqa: F401
from fal_capacity_ledger import _capacity_view
from test_r184_ledger_studio import Api as StudioApi, Rows, quote as any_quote
from test_r184_protocol_v3 import H, V3World
from test_r522_ledger_split import split  # noqa: F401


class Api(StudioApi):
    def read(self, kind, body=None):
        if kind == "account":
            return Outcome(COMMITTED, result=_capacity_view(self.w.ledger))
        return super().read(kind, body)


def quote(w, n=2, qid=None):
    """A real quote's lifetime: ten minutes."""
    q = dataclasses.replace(any_quote(w, n=n), expires_at=w.clock() + timedelta(minutes=10))
    if qid is not None:
        q = dataclasses.replace(q, quote_id=qid)
    return q


@pytest.fixture
def w():
    return V3World()


def build(w, q=None, n=2, rows=None, api=None):
    q = q or quote(w, n=n)
    api = api or Api(w)
    pv = st.preview(api, q, w.clock())
    out = st.approve(PayloadRows(Rows() if rows is None else rows, clock=w.clock), api, q, cutoff=pv["cutoff"],
                     confirm=pv["confirm"], owner_token="t")
    return q, out


def status(w, q, env=None, api=None):
    return lb.build_status(api or Api(w), q, w.clock(), env or {})


# ------------------------------------------------------------------ a lost Build answer (acceptance C)
def test_a_lost_answer_that_committed_is_found_after_the_quote_expired_with_no_second_charge(w):
    class Lost(Api):
        def command(self, name, args, owner_headers=None):
            got = super().command(name, args, owner_headers)
            return Outcome(UNKNOWN) if name == "approve" else got

        def read(self, kind, body=None):
            return Outcome(UNKNOWN) if kind == "op" else super().read(kind, body)
    q, out = build(w, api=Lost(w))
    assert out["state"] == "approval_pending_confirmation"
    held = w.acct()["exposureNano"]
    w.clock.step(minutes=30)
    got = status(w, q)                                              # a new session: only the stored quote
    assert got["phase"] == "rendering" and got["max_charge_nano"] == held and w.acct()["exposureNano"] == held
    assert [b["quote_id"] for b in lb.builds(Api(w), "p1", w.clock(), {})["builds"]] == [q.quote_id]


class Silent(Api):
    """The approve never reaches the ledger and no answer comes back; everything else works."""

    def command(self, name, args, owner_headers=None):
        return Outcome(UNKNOWN) if name == "approve" else super().command(name, args, owner_headers)


def test_a_lost_answer_is_on_the_servers_record_for_any_browser_and_blocks_a_second_build(w):
    """ChatGPT 5.3 H2: a fresh browser, with nothing stored, right after the lost answer."""
    q, out = build(w, api=Silent(w))
    assert out["state"] == "approval_pending_confirmation"
    doc = lb.builds(Api(w), "p1", w.clock(), {})
    assert [(b["quote_id"], b["phase"]) for b in doc["builds"]] == [(q.quote_id, "unconfirmed")]
    assert (doc["readiness"]["state"], doc["readiness"]["reasons"]) == ("waiting", ["build_unconfirmed"])
    other = quote(w, qid="9f1c2d3e-0000-4000-8000-0000000000aa")
    with pytest.raises(st.StudioHeld) as e:
        build(w, other)
    assert str(e.value) == "build_unconfirmed" and w.acct()["exposureNano"] == "0"


def test_only_the_ledgers_permanent_record_says_not_approved(w):
    """ChatGPT 5.3 H3: however late it is, a read that cannot make the record says "unconfirmed"."""
    q, _ = build(w, api=Silent(w))
    assert status(w, q)["phase"] == "unconfirmed" and w.ledger._get("approval:" + q.quote_id) is None

    class NoDecline(Api):
        def command(self, name, args, owner_headers=None):
            return Outcome(UNAVAILABLE)
    w.clock.t = q.expires_at + timedelta(days=2)
    assert status(w, q, api=NoDecline(w))["phase"] == "unconfirmed"
    got = status(w, q)
    assert got["phase"] == "not_approved" and got["max_charge_nano"] is None and w.acct()["exposureNano"] == "0"
    row = w.ledger._get("approval:" + q.quote_id)
    assert row["tombstone"] is True and row["closeReason"] == "not_approved"
    doc = lb.builds(Api(w), "p1", w.clock(), {})
    assert doc["builds"][0]["phase"] == "not_approved" and "build_unconfirmed" not in doc["readiness"]["reasons"]


def test_an_expired_read_of_an_approved_build_never_changes_it(w):
    q, _ = build(w)
    w.clock.step(hours=1)
    held = w.acct()["exposureNano"]
    assert status(w, q)["phase"] == "rendering" and w.acct()["exposureNano"] == held


@pytest.mark.parametrize("refused_at", ["prepare_build", "open_build"])
@pytest.mark.parametrize("answer", [UNKNOWN, UNAVAILABLE])
def test_without_the_record_no_approval_is_asked_for(w, monkeypatch, answer, refused_at):
    monkeypatch.setattr("time.sleep", lambda s: None)

    class NoRecord(Api):
        def command(self, name, args, owner_headers=None):
            self.calls.append(name)
            if name == refused_at:
                return Outcome(answer)
            return super().command(name, args, owner_headers) if name == "prepare_build" else pytest.fail("asked for an approval")
    with pytest.raises(st.StudioHeld) as e:                  # at "prepare_build" not even a price is offered
        build(w, api=NoRecord(w))
    assert str(e.value) == "ledger_unavailable"


def test_an_unreadable_ledger_is_never_reported_as_not_approved(w):
    class Down(Api):
        def read(self, kind, body=None):
            return Outcome(UNAVAILABLE)
    q = quote(w, n=2)
    w.clock.t = q.expires_at + timedelta(days=1)
    with pytest.raises(st.StudioHeld) as e:
        status(w, q, api=Down(w))
    assert str(e.value) == "ledger_unavailable"


# ------------------------------------------------------------------ approve (contention, one quote tried twice)
class Clash(Api):
    def __init__(self, w, n, kind=RETRY):
        super().__init__(w)
        self.n, self.kind = n, kind

    def command(self, name, args, owner_headers=None):
        if self.n > 0 and name == "approve":
            self.n -= 1
            self.calls.append(name)
            return Outcome(self.kind, status=409)
        return super().command(name, args, owner_headers)


def test_approve_repeats_only_a_proven_no_write(w, monkeypatch):
    waits = []
    monkeypatch.setattr("ledger_payload_rows.time.sleep", waits.append)
    api = Clash(w, 3)
    _, out = build(w, api=api)
    assert out["state"] == "approved" and api.calls.count("approve") == 4 and len(waits) == 3
    w2 = V3World()
    api = Clash(w2, 1, UNKNOWN)
    _, out = build(w2, api=api)
    assert out["state"] == "approval_pending_confirmation" and api.calls.count("approve") == 1
    assert w2.acct()["exposureNano"] == "0"


def test_a_refused_build_is_closed_for_good_and_a_fresh_quote_works(w):
    rows, q, policy = Rows(), quote(w, n=2), w.effective()
    w.stop()
    with pytest.raises(st.StudioHeld) as e:
        build(w, q, rows=rows)
    assert str(e.value) == "admission_stopped"
    w.clock.step(minutes=1)
    w.collector_tick()
    w.resume(effective=policy)
    with pytest.raises(st.StudioHeld):
        build(w, q, rows=rows)
    assert status(w, q)["phase"] == "not_approved" and w.acct()["pendingBuild"] == ""
    assert build(w, quote(w, qid="9f1c2d3e-0000-4000-8000-0000000000aa"), rows=rows)[1]["state"] == "approved"


def test_a_refusal_after_the_approval_committed_is_answered_as_approved(w):
    q, api = quote(w), Api(w)
    pv = st.preview(api, q, w.clock())
    again = lambda: st.approve(PayloadRows(Rows(), clock=w.clock), api, q, cutoff=pv["cutoff"], confirm=pv["confirm"],  # noqa: E731
                               owner_token="t")
    again()
    held = w.acct()["exposureNano"]
    assert again()["state"] == "approved" and w.acct()["exposureNano"] == held
    assert st._refused(Api(w), q.quote_id, "confirm_mismatch")["state"] == "approved"


def test_the_cutoff_is_the_same_for_every_review_and_never_longer_than_before(w):
    q = quote(w, n=2)
    first = st.cutoff_for(q, w.clock())
    w.clock.step(minutes=3)
    assert st.cutoff_for(q, w.clock()) == first
    assert datetime.fromisoformat(first) <= w.clock() + st.APPROVAL_WINDOW


# ------------------------------------------------------------------ the status words (15, 17, 19)
def test_every_stage_has_its_own_word_and_the_money_is_the_ledgers(w):
    q, _ = build(w, n=2)
    seen = lambda: (status(w, q)["phase"], status(w, q)["shot"], status(w, q)["reason"])     # noqa: E731
    assert seen() == ("rendering", 1, "waiting_to_send")
    lane = w.worker()
    items = [f"item:{q.quote_id}:{i:03d}" for i in range(2)]
    i = w.ledger.create_intent(lane, item_key=items[0])
    assert seen() == ("rendering", 1, "sending") and i["attempt"]
    w.stop()
    w.ledger.abandon_attempt(lane, attempt_key=i["attempt"])
    assert seen() == ("rendering", 1, "stopped_by_administrator")
    got = status(w, q)
    assert (got["charged_nano"], got["held_nano"]) == ("0", w.acct()["exposureNano"])
    assert got["settling"] is True and [s["state"] for s in got["shots"]] == ["waiting", "waiting"]


def test_a_finished_plan_is_finishing_then_ready_and_a_failed_one_says_why(w):
    base = {"approvalId": "q", "project": "p", "tombstone": False, "approvedAt": None}
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    ph = lambda state, why=None, final=False, closed=now: lb._phase(state, why, final, closed, now)   # noqa: E731
    assert ph("complete") == ("finishing", "joining_video") and ph("complete", final=True) == ("ready", None)
    assert ph("complete", closed=now - timedelta(days=15)) == ("failed", "publish_failed")
    assert ph("cancelled", "shot_failed") == ("failed", "shot_failed") and ph("cancelled") == ("stopped", None)
    assert ph("reconciled") == ("stopped", None) and base


def test_a_stop_before_any_approval_is_stopped(w):
    q = quote(w, n=2)
    st.cancel(Api(w), q.quote_id)
    assert status(w, q)["phase"] == "stopped"


def test_a_plan_recorded_for_another_quote_is_refused(w):
    q, _ = build(w)
    for change in ({"quote_digest": H("x")}, {"project_id": "p2"}):
        with pytest.raises(st.StudioHeld):
            status(w, dataclasses.replace(q, **change))


# ------------------------------------------------------------------ readiness (2, 9, 11)
def test_readiness_tells_waiting_from_blocked(w):
    ready = lambda: lb.readiness(Api(w), w.clock())                                      # noqa: E731
    assert ready()["state"] == "ready" and ready()["available_nano"] == str(w.capacity())
    build(w)
    assert (ready()["state"], ready()["reasons"]) == ("waiting", ["another_build_open"])
    w.stop()
    assert ready()["state"] == "blocked" and "stopped_by_administrator" in ready()["reasons"]
    w2 = V3World()
    w2.clock.step(hours=2)
    got = lb.readiness(Api(w2), w2.clock())
    assert (got["state"], got["reasons"]) == ("waiting", ["waiting_for_ledger_data"])
    w3 = V3World(activate=False)
    assert "activation_missing" in lb.readiness(Api(w3), w3.clock())["reasons"]


# ------------------------------------------------------------------ the routes and playback (24)
def final_row(r, **over):
    return {"approvalId": r.qid, "project": PROJECT, "blobKey": r.final, "blobEtag": r.receipt["blobEtag"],
            "sizeBytes": len(DATA), "sha256": sha256(DATA).hexdigest(), "committedAt": "2026-12-28T00:00:00+00:00", **over}


@pytest.fixture
def pub(r, monkeypatch):                                              # noqa: F811
    """A published video whose only receipt is the ledger's: no API setting exists."""
    monkeypatch.delenv("R184_FINAL_RECEIPTS")
    real = r.ledger184.read
    r.row = final_row(r)

    def read(kind, body=None):
        if kind == "final" and not r.ledger184.down:
            r.ledger184.reads.append(kind)
            return Outcome(COMMITTED, result=dict(r.row)) if r.row else Outcome(REFUSED, code="not_found")
        return real(kind, body)
    monkeypatch.setattr(r.ledger184, "read", read)
    return r


def test_the_owner_plays_a_video_with_no_setting_and_no_deployment(pub):
    got = pub.client.get(pub.url, headers=OWNER_H)
    assert got.status_code == 200 and got.content == DATA
    part = pub.client.get(pub.url, headers={**OWNER_H, "Range": "bytes=5-9"})
    assert part.status_code == 206 and part.content == DATA[5:10]


@pytest.mark.parametrize("over,code", [
    ({"sha256": "0" * 64}, 409), ({"sizeBytes": len(DATA) - 1}, 409), ({"blobEtag": '"other"'}, 409),
    ({"blobKey": "long-videos/x/final.mp4"}, 409), ({"project": "other"}, 409), ({"approvalId": "other"}, 409)])
def test_a_ledger_receipt_that_does_not_match_the_stored_video_is_refused(pub, over, code):
    pub.row = final_row(pub, **over)
    got = pub.client.get(pub.url, headers=OWNER_H)
    assert got.status_code == code and b"ftyp" not in got.content


def test_a_replaced_final_is_refused_with_a_ledger_receipt_too(pub):
    other = DATA[:100] + b"another video" + DATA[113:]
    pub.container._put(pub.final, other, "video/mp4", {"sha256": sha256(other).hexdigest()})
    pub.container.objects[pub.final]["etag"] = pub.receipt["blobEtag"]
    assert pub.client.get(pub.url, headers=OWNER_H).status_code == 409


def test_an_unreadable_ledger_never_falls_back_to_the_setting(pub, monkeypatch):
    monkeypatch.setenv("R184_FINAL_RECEIPTS", json.dumps({pub.qid: pub.receipt}))
    pub.ledger184.down = True
    assert pub.client.get(pub.url, headers=OWNER_H).status_code == 503


def test_other_people_reach_nothing(pub):
    for path in ("export", "build"):
        url = f"/projects/{PROJECT}/long-video/quotes/{pub.qid}/{path}"
        for headers, code in (({}, 401), (OTHER_H, 403)):
            assert pub.client.get(url, headers=headers).status_code == code
    for headers, code in (({}, 401), (OTHER_H, 403)):
        assert pub.client.get(f"/projects/{PROJECT}/long-video/builds", headers=headers).status_code == code
    assert pub.ledger184.reads == []


def test_the_status_routes_answer_the_owner_and_are_off_outside_r184(r, monkeypatch):          # noqa: F811
    seen = []
    monkeypatch.setattr(lb, "builds", lambda c, p, now, env, viewer=None: seen.append(p) or {"project_id": p, "builds": []})
    monkeypatch.setattr(lb, "build_status", lambda c, q, now, env: {"quote_id": q.quote_id})
    url = f"/projects/{PROJECT}/long-video"
    got = r.client.get(url + "/builds", headers=OWNER_H)
    assert got.status_code == 200 and got.headers["cache-control"] == "private, no-store" and seen == [PROJECT]
    assert r.client.get(f"{url}/quotes/{r.qid}/build", headers=OWNER_H).json() == {"quote_id": r.qid}
    missing = "00000000-0000-0000-0000-00000000dead"
    assert r.client.get(f"{url}/quotes/{missing}/build", headers=OWNER_H).status_code in (404, 422)
    monkeypatch.delenv("R184_LONG_VIDEO_MODE")
    assert r.client.get(url + "/builds", headers=OWNER_H).status_code == 404


def test_a_starting_writer_is_a_503_not_an_error_page(r, monkeypatch):                          # noqa: F811
    from ledger_identity import LedgerConfigError

    def starting():
        raise LedgerConfigError("the ledger writer is not the expected protocol and inventory")
    monkeypatch.setattr(routes, "_r184_deps", starting)
    for path in ("builds", f"quotes/{r.qid}/build"):
        got = r.client.get(f"/projects/{PROJECT}/long-video/{path}", headers=OWNER_H)
        assert got.status_code == 503 and got.json()["detail"]["code"] == "ledger_unavailable"


def test_the_final_path_is_one_definition():
    assert final_path("p", "q") == "long-videos/p/q/final.mp4"
