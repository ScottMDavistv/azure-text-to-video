"""Release 5.5, R220 (review V12, round 3, HIGH 3): a plan is closed only if it was never approved, in one step with every approval."""
import pytest

import ledger_studio as st
import r53_synthetic as syn
from ledger_client import UNKNOWN, Outcome
from ledger_studio import StudioHeld, close_if_never_approved
from test_r53_acceptance import make, pytestmark, settled, until  # noqa: F401


@pytest.fixture
def ready(make, monkeypatch):  # noqa: F811
    monkeypatch.setattr(st, "APPROVE_RETRY_SECONDS", (0, 0))
    s = make()
    s.minutes(3)
    q = s.quote()
    return s, q, s.preview(q).json(), s.client(syn.ROLE_API)


def row(s, q):
    return s.w.ledger._get("approval:" + q["quote_id"])


def between(s, when, other):
    """``other`` happens after this command has read everything and right before it writes."""
    real, done = s.w.table.submit_transaction, []

    def submit(ops, **kw):
        if not done and any(when(op[1]["RowKey"], op[1]) for op in ops):
            done.append(1)
            other()
        return real(ops, **kw)
    s.w.table.submit_transaction = submit
    return done


def untouched(s, q, posts):
    """The approved video is as it was and is finished and paid as always."""
    assert row(s, q)["state"] == "active" and s.money()[1] > 0
    assert until(s, q["quote_id"], ("ready", "failed", "stopped"), 240)["phase"] == "ready"
    settled(s, q["quote_id"])
    assert s.fal.posts == posts + 2


def test_closed_first_then_no_approval_gets_through(ready):
    s, q, hold, client = ready
    posts = s.fal.posts
    assert close_if_never_approved(client, q["quote_id"]) is True
    kept = dict(row(s, q))
    assert (kept["state"], kept["tombstone"], kept["closeReason"], kept["maxChargeNano"]) == ("cancelled", True, "not_approved", "0")
    assert s.build(q, hold).status_code in (409, 422)
    s.minutes(20)
    assert dict(row(s, q)) == kept and s.money() == (0, 0) and s.fal.posts == posts
    assert close_if_never_approved(client, q["quote_id"]) is True and dict(row(s, q)) == kept      # asked again: the same, nothing written


def test_approved_first_then_nothing_of_it_is_touched(ready):
    s, q, hold, client = ready
    posts = s.fal.posts
    assert s.build(q, hold).status_code == 200
    before, seq = dict(row(s, q)), s.w.acct()["seq"]
    assert close_if_never_approved(client, q["quote_id"]) is False
    assert dict(row(s, q)) == before and s.w.acct()["seq"] == seq
    untouched(s, q, posts)
    assert close_if_never_approved(client, q["quote_id"]) is False      # also when it is long over


def test_at_the_same_moment_the_approval_wins_and_its_video_is_made(ready):
    s, q, hold, client = ready
    posts = s.fal.posts
    done = between(s, lambda key, r: key == "approval:" + q["quote_id"] and r.get("tombstone") is True, lambda: s.build(q, hold))
    assert close_if_never_approved(client, q["quote_id"]) is False and done
    untouched(s, q, posts)


def test_at_the_same_moment_the_closing_wins_and_nothing_is_approved(ready):
    s, q, hold, client = ready
    posts, said = s.fal.posts, []
    done = between(s, lambda key, r: key == "approval:" + q["quote_id"] and not r.get("tombstone"), lambda: said.append(close_if_never_approved(client, q["quote_id"])))
    got = s.build(q, hold)
    s.minutes(20)
    assert done and said == [True] and got.status_code != 200
    assert row(s, q)["closeReason"] == "not_approved" and s.money() == (0, 0) and s.fal.posts == posts and not s.w.ledger._rows("item:")


def test_a_plan_the_ledger_never_heard_of_is_closed_for_good_too(ready):
    s, _, _, client = ready
    gone = "00000000-0000-4000-8000-00000000000c"
    assert close_if_never_approved(client, gone) is True
    assert s.w.ledger._get("approval:" + gone)["closeReason"] == "not_approved"


def test_a_stop_that_came_before_any_approval_counts_as_never_approved(ready):
    s, q, hold, client = ready
    st.cancel(client, q["quote_id"])
    assert close_if_never_approved(client, q["quote_id"]) is True and s.build(q, hold).status_code in (409, 422)


@pytest.mark.parametrize("approved", [False, True])
def test_a_lost_answer_is_asked_for_again_and_says_the_same(ready, approved):
    s, q, hold, client = ready
    if approved:
        assert s.build(q, hold).status_code == 200
    real, lost = client.command, []

    def command(name, args):
        got = real(name, args)
        if not lost:
            lost.append(got)
            return Outcome(UNKNOWN)
        return got
    client.command = command
    assert close_if_never_approved(client, q["quote_id"]) is not approved and lost


@pytest.mark.parametrize("answer", ["unknown", "unavailable", "retry", "refused", "another word", "nothing"])
def test_anything_unclear_releases_nothing(ready, answer):
    s, q, _, client = ready
    client.command = lambda name, args: {"refused": Outcome("refused", code="role_denied"), "another word": Outcome("committed", result={"state": "closed"}),
                                         "nothing": Outcome("committed", result=None)}.get(answer) or Outcome(answer)
    with pytest.raises(StudioHeld, match="ledger_unavailable"):
        close_if_never_approved(client, q["quote_id"])
    assert row(s, q) is None


def test_it_never_uses_the_general_stop(ready):
    s, q, hold, client = ready
    assert s.build(q, hold).status_code == 200
    real, asked = client.command, []
    client.command = lambda name, args: (asked.append(name), real(name, args))[1]
    assert close_if_never_approved(client, q["quote_id"]) is False and asked == ["decline_build"]
