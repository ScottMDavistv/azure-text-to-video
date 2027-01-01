"""R242: one lasting ID for each approved piece of work. Two runs at once, a dead run, a repeated message and a double click
each give one result and one charge, for a render and for a version, and the same ID shows it. Every answer also passes the gateway."""
import json
from datetime import timedelta

import pytest

import film_versions as fv
import find_work
from studio_durable_gateway import app as gateway, work
from r53_synthetic import OTHER_H, OWNER_H, PROJECT
from test_r53_acceptance import make, pytestmark, seen, settled, start, until  # noqa: F401
from test_r54_part2 import studio, vid  # noqa: F401

SHOT = 250_000_000


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setenv("STUDIO_WORK_IDS", "1")


def ask(s, tail="", headers=OWNER_H):
    got = s.api.get(f"/projects/{PROJECT}/work{tail}", headers=headers)
    if got.status_code != 200:
        return got.status_code
    assert got.headers["cache-control"] == "private, no-store"
    return work.read((work.ONE if tail else work.LIST).name, got.json(), PROJECT)


def once(s, quote_id, shots=2):
    """A finished render, seen by its ID alone: one sending, one request and one bill for each shot, and one video."""
    w = ask(s, "/" + quote_id)
    assert (w["work_id"], w["kind"], w["state"], w["results"], w["once"]) == (quote_id, "render", "done", 1, "once")
    assert [(x["sendings"], len(x["requests"]), x["state"]) for x in w["steps"]] == [(1, 1, "settled")] * shots
    assert int(w["billed_nano"]) == shots * SHOT == sum(s.fal.cost(r) for r in s.fal.requests) and s.fal.posts == len(s.fal.requests) == shots
    assert w["held_nano"] == "0" and w["booked_nano"] == w["max_nano"]
    assert sorted(x["requests"][0] for x in w["steps"]) == sorted(r[-6:] for r in s.fal.requests)
    assert [x["work_id"] for x in ask(s)["work"] if x["kind"] == "render"] == [quote_id]
    return w


# ------------------------------------------------------------------ a render
def test_render_two_runs_at_once(make):                                                     # noqa: F811
    s = make(shots=2)
    quote_id, _ = start(s)
    real, inside = s.fal.post, []

    def post(*a, **k):
        if not inside:
            inside.append(1)
            s.lane()                                                 # a second run while the first one is sending
        return real(*a, **k)
    s.fal.post = post
    assert until(s, quote_id, ("ready",), 90)["phase"] == "ready" and inside
    settled(s, quote_id)
    once(s, quote_id)


def test_render_a_run_that_dies_after_fal_took_the_shot(make):                              # noqa: F811
    s = make(shots=2)
    quote_id, _ = start(s)
    real, died = s.fal.post, []

    class Killed(BaseException):
        pass

    def post(*a, **k):
        got = real(*a, **k)
        if not died:
            died.append(1)
            raise Killed()                                            # the container is gone; nobody writes anything more
        return got
    s.fal.post = post
    for _ in range(20):
        try:
            s.minutes(1)
        except Killed:
            break
    assert died and ask(s, "/" + quote_id)["steps"][0]["state"] == "pending" and s.fal.posts == 1
    b = until(s, quote_id, ("ready", "failed", "stopped"), 180)
    assert s.fal.posts == len(s.fal.requests)                         # never sent again by itself
    assert b["phase"] == "ready", b                                   # found again in Fal's own records, by its tag
    settled(s, quote_id)
    once(s, quote_id)


def test_render_a_double_click_and_a_repeated_request(make):                                # noqa: F811
    s = make(shots=2)
    s.collector()
    q = s.quote()
    hold = s.preview(q).json()
    assert ask(s, "/" + q["quote_id"]) == 404 and ask(s)["work"] == []              # a price is not an approved piece of work
    for session in (None, s.new_session(), None):
        assert s.build(q, hold, session).json()["state"] == "approved"
    assert s.money() == (0, int(hold["values"]["maxChargeNano"]))
    until(s, q["quote_id"], ("ready",), 90)
    settled(s, q["quote_id"])
    assert s.build(q, hold).status_code in (200, 409, 422)                           # pressed again long after
    once(s, q["quote_id"])


def test_render_a_lost_answer_stays_held_and_is_only_read(make):                            # noqa: F811
    s = make(shots=2)
    quote_id, hold = start(s)
    s.fal.never_arrive = {1}
    s.minutes(60)
    w = ask(s, "/" + quote_id)
    assert (w["state"], w["steps"][0]["state"], w["steps"][0]["sendings"], w["steps"][0]["requests"], s.fal.posts) == ("open", "pending", 1, [], 1)
    assert w["held_nano"] == hold["values"]["maxChargeNano"] and w["billed_nano"] == "0" and w["results"] == 0


# ------------------------------------------------------------------ a version
def version_once(st, runs=1, price=100_000):
    w = ask(st.s, "/" + vid(1))
    assert (w["work_id"], w["kind"], w["video_id"], w["state"], w["results"], w["tries"]) == (vid(1), "film", st.quote_id, "done", 1, runs)
    assert (w["held_nano"], w["booked_nano"], w["billed_nano"]) == ("0", str(runs * price * 1000), None)
    b = fv.Store(st.table)._budget(PROJECT)[0]
    assert (b["spent"], b["reserved"]) == (runs * price, 0)
    assert [x["work_id"] for x in ask(st.s)["work"]].count(vid(1)) == 1
    assert len([k for k in st.outputs.objects if vid(1) in k]) == 1                   # one film, whatever happened
    assert (w["once"], w["counted"], w["calls"]) == ("unknown", "runs", None)          # our runs are counted; what Azure was asked is not known
    return w


def test_version_a_double_click(studio):                                                    # noqa: F811
    st = studio
    doc = st.ask(st.upload().json()["image"])
    price = st.preview(doc).json()
    assert [st.approve(doc, price).status_code for _ in range(3)] == [202] * 3
    w = ask(st.s, "/" + vid(1))
    assert w["state"] == "open" and w["held_nano"] == w["max_nano"] and w["booked_nano"] == "0"       # held once
    st.run()
    version_once(st)


def test_version_a_repeated_message(studio):                                                # noqa: F811
    st = studio
    st.made(1)
    st.queue.rows += [dict(st.queue.rows[0]) for _ in range(3)]
    st.run()
    st.run()
    version_once(st)
    assert all(x.get("version") in (None, vid(1)) for x in st.lines)                  # the log says the same ID


def test_version_two_runs_at_once(studio, monkeypatch):                                     # noqa: F811
    import finishing_job_main as job
    st = studio
    st.made(1)
    st.queue.rows.append(dict(st.queue.rows[0]))
    real, inside = job._film, []

    def film(*a, **k):
        if not inside:
            inside.append(1)
            st.run()                                                  # the second start finds the first one at work
            w = ask(st.s, "/" + vid(1))
            assert w["state"] == "open" and w["tries"] == 1 and int(w["held_nano"]) + int(w["booked_nano"]) == int(w["max_nano"])
        return real(*a, **k)
    monkeypatch.setattr(job, "_film", film)
    st.run()
    assert inside
    version_once(st)


def test_version_a_dead_run_is_paid_for_and_makes_no_second_result(studio, monkeypatch):    # noqa: F811
    import finishing_job_main as job
    st = studio
    st.made(1)

    class Killed(BaseException):
        pass
    real, died = job._keep, []

    def keep(*a, **k):
        if not died:
            died.append(1)
            raise Killed()
        return real(*a, **k)
    monkeypatch.setattr(job, "_keep", keep)
    with pytest.raises(Killed):
        st.run()
    assert ask(st.s, "/" + vid(1))["state"] == "open"
    st.s.clock.t += timedelta(minutes=20)
    st.run()
    version_once(st, runs=2)                                          # the lost run stays paid; one film


# ------------------------------------------------------------------ who sees it, and the switch
def test_only_the_owner_only_switched_on_and_nothing_private(studio, monkeypatch):          # noqa: F811
    st = studio
    st.made(1)
    for tail in ("", "/" + st.quote_id, "/" + vid(1)):
        assert ask(st.s, tail, {}) == 401 and ask(st.s, tail, OTHER_H) == 403
    assert ask(st.s, "/" + vid(50)) == 404
    text = json.dumps([ask(st.s), ask(st.s, "/" + st.quote_id), ask(st.s, "/" + vid(1))])
    assert "https://" not in text and "blob" not in text and not any(r in text for r in st.s.fal.requests)
    for value in ("0", "", "true"):
        monkeypatch.setenv("STUDIO_WORK_IDS", value)
        assert ask(st.s) == 404 and ask(st.s, "/" + vid(1)) == 404


def test_without_versions_the_renders_are_still_there(make):                                # noqa: F811
    s = make(shots=1)
    quote_id, _ = start(s)
    assert [(w["work_id"], w["state"]) for w in ask(s)["work"]] == [(quote_id, "open")] and ask(s, "/" + quote_id)["results"] == 0


def test_the_words_agree():
    from pathlib import Path
    assert set(work.KINDS) == {"render"} | fv.KINDS and set(find_work._RENDER.values()) | set(find_work._VERSION.values()) == set(work.STATES)
    import fal_capacity_ledger
    assert find_work.ONCE == work.ONCE and find_work.BUILDS_PAGE == fal_capacity_ledger.BUILDS_PAGE
    assert work.SHOT_STATES == gateway.money.STATES
    studio = (Path(__file__).resolve().parents[2] / "frontend/src/workIds.mjs").read_text()
    assert all(f"{w}: '" in studio for w in (*work.KINDS, *work.STATES))


def test_how_often_is_said_only_when_it_was_seen_whole():
    step = lambda **over: {"tries": 1, "sendings": 1, "requests": ["a"], "state": "settled", **over}       # noqa: E731
    quiet = step(tries=0, sendings=0, requests=[], state="held")
    for steps, done, want in [([quiet], False, "none"), ([step(), quiet], False, "once"), ([step()], True, "once"), ([step(), quiet], True, "unknown"),
                              ([step(sendings=2)], True, "more"), ([step(requests=["a", "b"])], False, "more"), ([step(state="review")], False, "unknown"),
                              ([step(sendings=0)], False, "unknown"), ([step(tries=find_work.MAX_TRIES)], False, "unknown")]:
        assert find_work._sent(steps, done) == want, steps


def test_the_list_says_when_older_jobs_are_left_out(make, monkeypatch):                     # noqa: F811
    s = make(shots=1)
    start(s)
    assert ask(s)["complete"] is True
    monkeypatch.setattr(find_work, "BUILDS_PAGE", 1)
    assert ask(s)["complete"] is False


@pytest.mark.parametrize("moved", ["attempts", "state", "money"])
def test_the_whole_chain_comes_from_one_moment_or_nothing_is_claimed(make, monkeypatch, moved):       # noqa: F811
    s = make(shots=2)
    quote_id, _ = start(s)
    assert ask(s, "/" + quote_id)["once"] == "none"
    real, calls, always = find_work._render, [], []

    def moving(*args):
        calls.append(1)
        doc = real(*args)
        if len(calls) == 1 or always:                                                       # the ledger moved right after this read
            if moved == "attempts":
                doc["steps"][0]["tries"], doc["tries"] = (len(calls),) * 2
            elif moved == "state":
                doc["state"] = ("open", "stopped")[len(calls) % 2]
            else:
                doc["steps"][0]["state"] = ("held", "pending")[len(calls) % 2]
        return doc
    monkeypatch.setattr(find_work, "_render", moving)
    w = ask(s, "/" + quote_id)
    assert (w["once"], w["tries"], w["state"], w["steps"][0]["state"]) == ("none", 0, "open", "held") and len(calls) == 3
    always.append(1)
    assert ask(s, "/" + quote_id)["once"] == "unknown"                                       # never quiet: not "none" and not "once"


def test_the_gateway_takes_only_the_job_that_was_asked_for(make):                            # noqa: F811
    s = make(shots=1)
    quote_id, _ = start(s)
    doc = ask(s, "/" + quote_id)
    work.read(work.ONE.name, doc, PROJECT, quote_id)
    for bad, asked in [(doc, vid(1)), ({**doc, "held_nano": "1"}, quote_id), ({**doc, "tries": 3}, quote_id), ({**doc, "calls": 1}, quote_id), ({**doc, "counted": "runs"}, quote_id)]:
        with pytest.raises(ValueError):
            work.read(work.ONE.name, bad, PROJECT, asked)
