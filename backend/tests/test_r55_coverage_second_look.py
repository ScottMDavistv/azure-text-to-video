"""R246, second look by Lane 1, Jan 1, 2027, on d0c7683. Each test says what should hold; all of them fail there."""
import json
import uuid
from datetime import timedelta

import pytest

import fal_capacity_ledger as L
import ledger_jobs_main as jobs
from test_r55_coverage import another_run, issues, made, older_read, own, send, usable, w  # noqa: F401
from test_r55_coverage_review import bill_fact, disputed_bill, first_read, ledger_bill


def add_model(w, name):
    first = next(iter(w.ledger.shapes.values()))
    w.ledger.shapes = w.fal.shapes = w.run.source.shapes = {**w.ledger.shapes, name.replace("/", "-") + "-5s": {**first, "endpoint": name}}


def test_h1_each_new_model_gets_its_own_aged_out_row(w):
    w.accept()
    w.minutes(3)
    rid = own(w, w.fal.request(w.clock() - timedelta(seconds=50), endpoint="new/c"))
    w.fal.bill(rid, w.clock() - timedelta(seconds=40), nano=7000)          # model C was used and paid, long ago
    w.minutes(2)
    w.days(100, every=12)
    w.minutes(2)
    w.caught_up()
    add_model(w, "new/b")
    w.minutes(2)
    w.clock.step(hours=3)
    w.caught_up(until=(None, "aged_out"))
    add_model(w, "new/c")
    w.minutes(2)
    for _ in range(4):
        w.clock.step(hours=3)
        w.minutes(25)
    assert any("new/c" in (r.get("models") or "") for r in w.ledger._rows("covaged:")) and w.problem() == "aged_out" and not usable(w)[0]


@pytest.mark.parametrize("how", ["other models", "lacks another fact"])
def test_h2_a_read_that_is_itself_refused_settles_nothing(w, how):
    w.minutes()
    w.clock.step(minutes=10)
    facts = made(w, 3)
    assert send(w, facts)["state"] == "complete"
    w.clock.step(minutes=1)
    assert send(w, facts[1:])["problem"] == "contradicted"
    w.clock.step(minutes=1)
    got = send(w, facts, scope=L.coverage_scope(["x/y"])) if how == "other models" else send(w, facts[:2])
    assert got["state"] == "refused" and not issues(w, "resolved")


def test_h3_an_older_bill_that_fal_does_not_show_is_not_excused(w):
    w.clock.step(minutes=10)
    ledger_bill(w, str(uuid.uuid4()), nano="7000", committedAt=w.clock().isoformat())      # recorded after the baseline, by a run whose list of IDs was "unread"
    w.clock.step(minutes=5)
    older_read(w)                                                          # the next whole read lacks it
    assert first_read(w) and w.problem() == "history_missing"


def test_h4_a_run_that_died_before_its_lists_stops_at_once_when_the_next_one_begins(w, monkeypatch):
    w.minutes(4)
    assert w.problem() is None

    def killed(*a, **k):
        raise RuntimeError("killed")
    monkeypatch.setattr(jobs, "cover", killed)
    w.minutes(2, ok=False)
    assert w.problem() is not None and not usable(w)[0]


def test_m1_a_second_and_different_answer_about_a_disputed_fact_is_kept_too(w):
    rid, at = disputed_bill(w)
    w.clock.step(minutes=1)
    send(w, [bill_fact(w, at, rid, "9999")], feed="bill")
    assert "9999" in json.dumps([dict(v) for v in w.table.rows.values()], default=str)


def test_m2_a_closed_hole_stays_on_record_when_the_next_one_opens(w):
    w.minutes(2)
    for _ in range(2):
        w.clock.step(minutes=1)
        send(w, [], scope=L.coverage_scope(["x/y"]))
        w.minutes(3)
    assert len([r for r in w.ledger._rows("covhole:") if r["state"] == "resolved"]) == 2


# ------------------------------------------------------------------ Lane 2's own, for the same points
def test_h1_two_new_models_have_two_rows_while_both_are_open(w):
    w.accept()
    w.minutes(3)
    w.days(95, every=24)
    w.minutes(3)
    w.caught_up()
    for name in ("new/b", "new/c"):
        add_model(w, name)
        w.minutes(3)
    assert sorted(r["models"] for r in w.ledger._aged(w.acct())) == ['["new/b"]', '["new/c"]']


@pytest.mark.parametrize("how", ["other models", "lacks another fact"])
def test_h2_a_refused_read_is_neither_the_first_nor_the_second_proof(w, how):
    w.minutes()
    w.clock.step(minutes=10)
    facts = made(w, 3)
    send(w, facts)
    w.clock.step(minutes=1)
    assert send(w, facts[1:])["problem"] == "contradicted"

    def go(good):
        w.clock.step(minutes=1)
        another_run(w)
        got = send(w, facts) if good else send(w, facts, scope=L.coverage_scope(["x/y"])) if how == "other models" else send(w, facts[:2])
        assert (got["state"] == "complete") is good
    go(False), go(False), go(False)
    assert len([d for r in issues(w) for d in w.ledger._issue_facts(w.acct(), r)]) == (1 if how == "other models" else 2)
    go(True)
    assert issues(w)                                                       # the first good one, after three refused ones
    go(True)
    assert not issues(w)


def test_h2_disputes_side_by_side_are_read_apart_so_that_one_can_close(w):
    """A read that still lacks one of them is refused and proves nothing about the other. So the pieces get smaller."""
    rids = [own(w, w.fal.request(w.clock() + timedelta(seconds=10 * n))) for n in range(1, 7)]
    w.minutes(4)
    w.fal.hidden.update(rids)
    w.minutes()
    w.fal.hidden.clear()
    w.fal.hidden.add(rids[2])                                              # five are back, one is not
    left = lambda: {d["expected"][2] for r in issues(w) for d in w.ledger._issue_facts(w.acct(), r)}       # noqa: E731
    for _ in range(40):
        w.minutes()
        if left() == {rids[2]}:
            break
    assert left() == {rids[2]} and w.problem() == "contradicted"
    w.minutes(10)
    assert left() == {rids[2]}
    w.fal.hidden.clear()
    w.minutes(8)
    assert not issues(w) and usable(w) == (True, True)


@pytest.mark.parametrize("recorded, lost", [("before the baseline", False), ("after it", True), ("nobody knows when", True)])
def test_h3_an_ended_request_is_excused_only_if_it_was_recorded_before_the_baseline(w, recorded, lost):
    at, rid = L._utc(w.acct()["baselineAt"]), str(uuid.uuid4())
    when = {"before the baseline": (at - timedelta(minutes=5)).isoformat(), "after it": (at + timedelta(minutes=5)).isoformat(), "nobody knows when": ""}[recorded]
    w.table.create_entity({"PartitionKey": w.ledger.pk, "RowKey": "ev:reqterm:t-" + rid, "request_id": rid, "endpoint_id": "x/y", "ended_at": (at + timedelta(minutes=1)).isoformat(), "status_code": 200,
                           "accountFp": w.ledger.account, "env": w.ledger.env, "committedAt": when})
    w.clock.step(minutes=10)
    older_read(w)                                                          # a later whole read lacks it: no excuse
    assert w.ledger._history_lost(w.acct()) == (["ended:" + rid] if lost else [])


def test_h4_only_the_newest_run_may_be_under_way_and_not_for_long(w, monkeypatch):
    w.minutes(4)

    def killed(*a, **k):
        raise RuntimeError("killed")
    monkeypatch.setattr(jobs, "cover", killed)
    w.minutes(1, ok=False)
    assert w.problem() is None                                             # its balance is there, its lists may still come
    w.clock.step(seconds=91)
    assert w.problem() == "last_read_incomplete"


def test_m2_a_read_in_parts_that_ends_well_leaves_no_row_behind_each_minute(w):
    w.minutes(2)
    w.clock.step(minutes=10)
    facts = made(w, 50)
    for _ in range(3):
        another_run(w)
        for n in (1, 2):
            send(w, facts[(n - 1) * 42:n * 42], part=n, parts=2, digest=L.coverage_digest(facts))
        w.clock.step(minutes=1)
    assert len(list(w.ledger._rows("covhole:req:unfinished:"))) == 1 and not w.ledger._holes(w.acct())


def test_m3_an_id_that_the_old_list_names_later_holds_at_once(w, monkeypatch):
    w.run.mode = "both"
    w.minutes(8)
    assert w.problem() is None
    other, plain = str(uuid.uuid4()), w.ledger._get

    def get(key):                                                          # this run's own old list names one more
        row = plain(key)
        if key.startswith("ev:recon:") and row is not None and row.get("readStatus") == "read":
            row["requestIds"] = json.dumps([*json.loads(row["requestIds"]), other])
        return row
    rows = w.ledger._rows
    monkeypatch.setattr(w.ledger, "_get", get)
    monkeypatch.setattr(w.ledger, "_rows", lambda p: [get(r["RowKey"]) if p == "ev:recon:" else r for r in rows(p)])
    w.minutes(3)
    assert w.problem() == "history_missing" and usable(w)[0] is False


def test_the_way_back_counts_every_open_row_and_not_only_the_first_twenty(w):
    w.minutes(3)
    w.clock.step(minutes=10)
    facts = made(w, 25)
    send(w, facts)
    for n in range(25):
        w.clock.step(seconds=1)
        another_run(w)
        send(w, [*facts[:n], [*facts[n][:5], "500"], *facts[n + 1:]])
    got = w.ledger.read_coverage(w.collector)
    assert got["back"]["open"] == 25 and len(got["held"]) == 20 and got["back"]["ok"] is False
