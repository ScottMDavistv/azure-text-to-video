"""Release 5.5, R246: the six points of the fresh look at round 3 (January 1, 2027). The reviewer's own cases, now with their answers."""
import json
import uuid
from datetime import timedelta

import pytest

import fal_capacity_ledger as L
import ledger_client
import ledger_evidence_source as les
import ledger_jobs_main as jobs
import test_r184_capacity_ledger as base
from azure.core.exceptions import HttpResponseError
from ledger_client import Outcome
from test_r55_coverage import DAY, HOUR, another_run, issues, made, often, own, send, usable, w  # noqa: F401
from test_r55_coverage_round3 import PK, moment, open_facts, read, rows, started, two_disputes


def old(source, start, end):
    return end != source._tick_now


def gaps(w):
    return [(r["problem"], r["since"], r["to"]) for r in w.ledger._holes(w.acct())]


# ================================================================== 1: a piece that used up the run's time is open
def too_late(w, monkeypatch, times=1):
    """The next ``times`` pieces of history take all the time the run has."""
    real, hit = w.run.source._facts, []

    def facts(feed, start, end, **kw):
        if old(w.run.source, start, end) and len(hit) < times:
            hit.append((feed, L._fact_time(start), L._fact_time(end)))
            w.run.source.reader.deadline = float("-inf")
            raise les.NoAnswer("finished after the tick deadline")
        return real(feed, start, end, **kw)
    monkeypatch.setattr(w.run.source, "_facts", facts)
    return hit


def test_1_a_piece_that_used_up_the_runs_time_is_open_from_that_run_on(w, monkeypatch):
    started(w)
    assert usable(w) == (True, True)
    hit = too_late(w, monkeypatch)
    for _ in range(30):
        w.minutes(ok=False)
        if hit:
            break
    (feed, lo, hi), = hit
    word = "answer_not_usable" if w.run.source._coverage_held(feed, L._fact_at(lo), L._fact_at(hi)) else "read_failed"      # another list of that run may have held this time
    assert [k for k in rows(w, f"covhole:{feed}:{word}:")] and any(p == word and a <= lo and hi <= b for p, a, b in gaps(w))
    assert w.problem() == "answer_not_usable" and usable(w) == (False, False)      # the lists that Fal did answer in this run were thrown away with it
    assert {k for k, _, _ in gaps(w)} == {word, "answer_not_usable"}
    w.caught_up(20)                                                    # and it is closed by reading exactly that time
    w.minutes()
    assert usable(w) == (True, True) and not gaps(w)


def test_1_a_later_ordinary_run_does_not_count_while_such_pieces_go_on_failing(w, monkeypatch):
    started(w)
    hit, log = too_late(w, monkeypatch, times=10 ** 6), []
    for _ in range(15):
        n = len(hit)
        w.minutes(ok=False)
        log.append((len(hit) > n, usable(w)[0]))
    first = [late for late, _ in log].index(True)
    assert len(hit) > 1 and not any(good for late, good in log[first:] if late) and not log[first + 1][1]


def test_1_at_the_real_speed_a_slow_piece_is_on_record(monkeypatch):
    """The real reader with its 60 seconds and its clock; Fal is slow only for old pieces."""
    from urllib.parse import parse_qsl, urlsplit
    from test_r55_coverage_rate import RealTime
    w = RealTime(monkeypatch)
    for n in range(3):
        own(w, w.fal.request(w.clock() + n * DAY + timedelta(seconds=10)))
    w.clock.step(days=4)
    w.caught_up()
    w.minutes(2)
    assert usable(w) == (True, True)
    real, slow = type(w.fal).__call__, []

    def call(self, method, url, headers, body, timeout):
        q = dict(parse_qsl(urlsplit(url).query))
        if "end" in q and w.clock() - L._utc(q["end"].replace("Z", "+00:00")) > HOUR:
            slow.append(q["end"])
            w.clock.step(seconds=60)
        return real(self, method, url, headers, body, timeout)
    with monkeypatch.context() as m:
        m.setattr(type(w.fal), "__call__", call)
        seen = []
        for _ in range(12):
            n = len(slow)
            w.minutes(ok=False)
            seen.append((len(slow) > n, w.problem()))
        assert slow and rows(w, "covhole:") and all(p == "answer_not_usable" for late, p in seen if late) and not any("read_failed" in k[1] for k in rows(w, "covhole:"))      # Fal did answer, only too late      # until an ordinary read that holds its time too, or its own
    w.caught_up()
    w.minutes()
    assert usable(w) == (True, True)


@pytest.mark.parametrize("how", ["hangs", "breaks", "is killed", "is killed and nothing is noted at its end"])
def test_1_a_run_that_cannot_say_it_leaves_it_to_the_next_one(w, monkeypatch, how):
    from ledger_worker_main import PreflightTimeout
    started(w)
    real, hit = w.run.source._facts, []

    def facts(feed, start, end, **kw):
        if old(w.run.source, start, end) and not hit:
            hit.append((feed, L._fact_time(start), L._fact_time(end)))
            raise {"hangs": PreflightTimeout, "breaks": RuntimeError}.get(how, SystemExit)()
        return real(feed, start, end, **kw)
    monkeypatch.setattr(w.run.source, "_facts", facts)
    for _ in range(30):
        try:
            w.minutes(ok=False)
        except SystemExit:
            pass
        if hit:
            break
    (feed, lo, hi), = hit
    assert json.loads(w.run.state.store["row"]["unread"])
    w.run.state.store["row"].update(owner="", claimUntil=0.0)           # a killed run's claim ends by itself after four minutes
    w.minutes(ok=False)
    assert [r for r in w.ledger._rows(f"covhole:{feed}:" + "answer_not_usable:") if r["since"] <= lo and hi <= r["to"] or r["before"] and r["before"] <= lo and hi <= r["beforeTo"]]
    assert "unread" not in w.run.state.store["row"]
    w.caught_up(20)
    w.minutes()
    assert usable(w) == (True, True)


def test_1_until_it_is_written_no_later_run_counts_as_good(w, monkeypatch):
    started(w)
    hit = too_late(w, monkeypatch)
    real = ledger_client.LedgerClient.command
    monkeypatch.setattr(ledger_client.LedgerClient, "command", lambda self, name, args=None, **kw: Outcome("unknown") if name == "record_coverage" and args["read"]["kind"] in ("failed", "unusable") else real(self, name, args, **kw))
    for _ in range(30):
        w.minutes(ok=False)
        if hit:
            break
    for _ in range(5):
        got = w.minutes(ok=False)
        assert got["halted"] == "coverage failure not recorded" and w.problem() is not None and usable(w)[0] is False
    monkeypatch.setattr(ledger_client.LedgerClient, "command", real)
    w.minutes()
    assert rows(w, f"covhole:{hit[0][0]}:")


def test_1_the_state_row_is_as_before_while_it_is_off(w):
    w.minutes()
    assert set(w.run.state.store["row"]) == {"epoch", "nextGen", "inFlight", "owner", "claimUntil"}
    w.run.mode = None
    w.minutes()
    assert set(w.run.state.store["row"]) == {"epoch", "nextGen", "inFlight", "owner", "claimUntil"}


def test_1_the_note_survives_the_real_state_row():
    from hosted_lv_fakes import MemTable
    at = L._utc("2027-01-01T00:00:00+00:00")
    text = jobs._unread_text([("req", "failed", at, at + HOUR), ("req", "failed", at, at + DAY), ("req", "unusable", at, at + HOUR), ("bill", "failed", at, at + HOUR), ("tag", "failed", at, at)])
    assert jobs._unread_items(text) == [("bill", "failed", at, at + HOUR), ("req", "failed", at, at + DAY), ("req", "unusable", at, at + HOUR)]
    many = jobs._unread_text([("req", "failed", at + n * HOUR, at + (n + 1) * HOUR) for n in range(400)])
    assert jobs._unread_items(many) == [("req", "failed", at, at + 400 * HOUR)]

    class Table(MemTable):
        def create_entity(self, entity=None, **kw):
            super().create_entity(entity, **kw)
            return {"etag": 'W/"1"'}

        def update_entity(self, entity, **kw):
            super().update_entity(entity, **kw)
            return {"etag": 'W/"%d"' % self.versions[(entity["PartitionKey"], entity["RowKey"])]}
    state = jobs.TableCollectorState(Table(), "a", "prod")
    plain = {"epoch": 1, "nextGen": 2, "inFlight": False, "owner": "", "claimUntil": 0.0}
    etag = state.save(plain, None)
    assert state.load()[0] == plain and "unread" not in state.table.rows[("collector", "a|prod")]
    state.save({**plain, "unread": text}, etag)
    assert state.load()[0] == {**plain, "unread": text}


# ================================================================== 2: a piece at the edge of what Fal can be asked
def edge(w, monkeypatch, feed="bill", rounds=0):
    w.accept()
    w.minutes(2)
    w.days(91, every=24)
    w.minutes(2)
    w.caught_up()
    assert usable(w) == (True, True)
    for _ in range(600):
        if len(rows(w, f"covround:{feed}:")) >= 2 + rounds:             # the two of the start, and so many since
            break
        w.minutes()
    real, hit = w.run.source._facts, []

    def facts(f, start, end, **kw):
        if f == feed and old(w.run.source, start, end) and not hit and start <= w.run.source._tick_now - 89 * DAY + timedelta(minutes=2):
            hit.append(L._fact_time(start))
            raise les.NoAnswer("one 500 of Fal")
        return real(f, start, end, **kw)
    monkeypatch.setattr(w.run.source, "_facts", facts)
    begin = w.ledger._askable_from(w.acct(), w.clock())
    w.table.rows[(PK, "cov:" + feed)].update(sweepTo=begin, roundFrom=begin, roundAt="", sweptAt=(w.clock() - 2 * DAY).isoformat())      # its next round begins now
    for _ in range(10):
        w.minutes()
        if hit:
            return hit[0]
    raise AssertionError("no round began at the edge")


@pytest.mark.parametrize("feed", ["bill", "req", "tag"])
def test_2_one_error_at_the_edge_is_read_again_and_closed(w, monkeypatch, often, feed):
    since = edge(w, monkeypatch, feed)
    assert w.problem() == "read_failed" and min(a for _, a, _ in gaps(w)) == since and usable(w)[0] is False
    w.minutes(6)
    assert not gaps(w) and w.problem() is None and usable(w) == (True, True)


def test_2_it_is_asked_for_as_long_as_fal_answers_and_then_it_stays_open(w, monkeypatch, often):
    since = edge(w, monkeypatch)
    w.fal.broken.add("bill")
    w.clock.step(hours=20)
    w.minutes()
    w.fal.broken.clear()
    assert w.ledger.read_coverage(w.collector)["next"][0]["from"] == since       # nearly a day later: still the first thing wanted
    w.caught_up(20)
    assert not gaps(w)


@pytest.mark.parametrize("longer", [False, True])
def test_2_after_that_a_piece_read_whole_twice_is_a_residual_that_admin_has_to_accept(w, monkeypatch, often, longer):
    """WorkSpace's rule (January 1, 2027). ``longer``: the gap goes on into a time that Fal still shows; that rest is read."""
    since = edge(w, monkeypatch, rounds=2)
    w.clock.step(hours=23)
    accepted = w.ledger.residual_accepted
    if longer:
        assert max(b for _, a, b in gaps(w) if a == since) > w.ledger._again_from(w.acct(), w.clock())
    else:
        for r in w.ledger._rows("covhole:bill:read_failed:"):
            w.table.rows[(PK, r["RowKey"])]["to"] = L._fact_time(L._fact_at(since) + timedelta(minutes=5))
    w.minutes(40)
    (row,) = [r for r in w.ledger._rows("covaged:") if r["state"] == "residual"]
    assert row["since"] == since and row["why"] == "read_twice_not_again" and not gaps(w)
    assert w.problem() == "residual_undecided" and usable(w) == (False, False)
    assert w.ledger.read_coverage(w.collector)["residual"] != accepted                     # what ADMIN accepted before does not cover it
    w.accept()
    w.minutes()
    assert w.problem() is None and usable(w) == (True, True) and w.ledger._rows("covaged:")      # accepted, and still on record


@pytest.mark.parametrize("how", ["one round", "no claim of its own", "a changed receipt"])
def test_2_a_piece_that_was_not_read_whole_twice_blocks_for_good(w, monkeypatch, often, how):
    since = edge(w, monkeypatch, rounds=2)
    at = L._fact_time(L._fact_at(since) + timedelta(minutes=1))
    there = [k for k in rows(w, "covpiece:bill:r") if w.table.rows[k]["since"] <= at < w.table.rows[k]["to"]]
    assert len(there) > 1
    monkeypatch.setattr(w.ledger, "_start_proven", lambda *a, **k: True)                  # only this one question is asked here
    for k in there[1:] if how != "no claim of its own" else ():
        if how == "one round":
            del w.table.rows[k]
        else:
            w.table.rows[k]["count"] += 1
    if how == "no claim of its own":
        real = w.ledger._read_twice
        monkeypatch.setattr(w.ledger, "_piece_good", lambda acct, r: r.update(run="2-1-1") or True)
        assert real(w.acct(), "bill", since, at) == []
        return
    w.clock.step(hours=23)
    w.minutes(30)
    w.accept()
    assert since in [a for _, a, _ in gaps(w)] and w.problem() == "read_failed" and usable(w) == (False, False)
    assert not [r for r in w.ledger._rows("covaged:") if r["state"] == "residual"]


# ================================================================== 3: the proof of a dispute after its final look
def final(w):
    one, two = two_disputes(w)
    for f in (one, two):
        read(w, [f], **moment(f)), read(w, [f], **moment(f))
    for _ in range(3):
        read(w, [one, two])
    (row,) = issues(w, "resolved")
    assert row["final"] is True and row["proof"] and not issues(w)
    return one, two


@pytest.mark.parametrize("how", ["gone", "changed"])
@pytest.mark.parametrize("prefix", ["covsight:", "covfact:", "covpiece:"])
def test_3_after_the_final_look_too_every_part_of_the_proof_has_to_be_there(w, prefix, how):
    final(w)
    for key in rows(w, prefix):
        with_it = dict(w.table.rows[key])
        if prefix == "covpiece:" and not any(key[1] in json.loads(r["runs"]) for r in w.ledger._rows("covissue:")):
            continue
        if how == "gone":
            del w.table.rows[key]
        else:
            w.table.rows[key]["added"] = "x"
        assert len(issues(w)) == 1 and w.problem() == "contradicted" and usable(w) == (False, False), key
        w.table.rows[key] = with_it
        assert not issues(w)


def test_3_a_lost_proof_is_made_again_by_two_new_reads_and_lost_facts_never(w):
    one, two = final(w)
    for key in rows(w, "covsight:"):
        del w.table.rows[key]
    assert open_facts(w) == sorted([one[2], two[2]])
    for f in (one, two):
        read(w, [f], **moment(f)), read(w, [f], **moment(f))
    assert not issues(w)
    for _ in range(3):
        read(w, [one, two])
    assert issues(w, "resolved")[0]["final"] is True
    for key in rows(w, "covfact:"):
        del w.table.rows[key]
    for _ in range(4):
        read(w, [one, two])
    assert len(issues(w)) == 1 and w.ledger.read_coverage(w.collector)["problem"] == "contradicted"       # open for good, and everything still answers


# ================================================================== 4: recorded before the baseline, as the real writer writes it
def older_rows(w, at):
    acct, rid = w.acct(), str(uuid.uuid4())
    who = dict(request_id=rid, accountFp=base.ACCOUNT, env=base.ENV, endpoint_id=base.ENDPOINT, readComplete=True)
    w.ledger.publish_evidence(w.collector, epoch=int(acct["collectorEpoch"]), claim=int(acct["collectorClaim"]), rows=[
        dict(kind="tag", key="vr-x:" + rid, token="vr-x", timestamp=at.isoformat(), **who),
        dict(kind="reqterm", key="t-" + rid, ended_at=at.isoformat(), status_code=200, **who)])
    return rid


@pytest.mark.parametrize("before", [True, False])
def test_4_a_tag_and_an_end_are_excused_by_the_storages_own_time(w, before):
    """The writer puts no time of its own on them, also not on those that 5.4.4 wrote: Azure's time of the row decides."""
    at = L._utc(w.acct()["baselineAt"])
    if before:
        rid = older_rows(w, at - HOUR)
        w.clock.step(minutes=10)
        w.table.rows[(PK, "account")]["baselineAt"] = w.clock().isoformat()
        w.clock.step(minutes=10)
    else:
        w.clock.step(minutes=10)
        rid = older_rows(w, at - HOUR)                                  # Fal's time is from before; our record of it is not
    assert all("committedAt" not in w.table.rows[k] for k in rows(w, "ev:tag:") + rows(w, "ev:reqterm:"))
    w.minutes(30)
    if before:
        assert w.ledger._history_lost(w.acct()) == [] and w.problem() is None
    else:
        assert w.ledger._history_lost(w.acct()) == ["ended:" + rid, "tag:" + rid + ":vr-x"] and w.problem() == "history_missing"


def test_4_only_a_row_that_was_never_changed_and_is_strictly_older(w):
    baseline = L._utc(w.acct()["baselineAt"])
    rid = older_rows(w, baseline - HOUR)
    (key,) = rows(w, "ev:tag:")

    def old_enough(at, kind="tag", **over):
        row = w.ledger._get(key[1])
        row.update(over)
        row.metadata["timestamp"] = at
        return w.ledger._recorded_by(row, baseline, kind)
    good = baseline - timedelta(seconds=6)
    assert rid in key[1] and old_enough(good) is True
    for at in (None, good.replace(tzinfo=None), baseline, baseline - L.COMMIT_CLOCK_SKEW, baseline + HOUR):
        assert old_enough(at) is False
    assert old_enough(good, "") is False                                   # a kind that the writer may change, or that has its own time
    assert old_enough(good, token="vr-y") is False and old_enough(good, key="vr-y:" + rid) is False and old_enough(good, endpoint_id="x/y") is False
    assert old_enough(good, committedAt=(baseline + HOUR).isoformat()) is False      # the writer's own time comes first


# ================================================================== 5: a known send in all three lists, and a second request of one attempt
def sent(w, second=None):
    w.minutes()
    at = w.clock() + timedelta(seconds=5)
    rid = own(w, w.fal.request(at))
    w.table.create_entity({"PartitionKey": PK, "RowKey": "attempt:old:000:01", "item": "item:old:000", "requestId": rid, "tagToken": "vr-mine", "sendingAt": at.isoformat(),
                           "state": "submitted", "accountFp": "other", "env": "other"})
    w.clock.step(hours=1)
    return rid, at, lambda feed, r, model=base.ENDPOINT, value="", n="a": (feed, [L._fact_time(at), r if feed == "req" else f"{feed}-" + n * 40, r, model, value, ""])


@pytest.mark.parametrize("feed, value", [("bill", "5"), ("tag", "vr-mine")])
def test_5_a_bill_or_a_tag_of_our_request_for_another_model_is_a_difference(w, feed, value):
    rid, _, f = sent(w)
    lost = lambda *more: w.ledger._history_lost(w.acct(), [f("req", rid), *more])      # noqa: E731
    assert lost() == [] and lost(f(feed, rid, value=value)) == []
    assert lost(f(feed, rid, "x/y", value)) == ["send:" + rid]
    assert lost(f(feed, rid, value=value), f(feed, rid, "x/y", value, "b")) == ["send:" + rid]


@pytest.mark.parametrize("known", [True, False])
def test_5_a_second_request_of_one_attempt_holds_whatever_fal_shows(w, known):
    """WorkSpace's rule (January 1, 2027): only ADMIN's own resolution of what it cost clears it. Both requests stay on record."""
    rid, at, f = sent(w)
    two = own(w, w.fal.request(at))
    if not known:                                                          # the ledger has not noted which of them was the answer
        w.table.rows[(PK, "attempt:old:000:01")]["requestId"] = ""
    both, want = [f("req", rid), f("req", two)], ["second:" + x for x in sorted([two] if known else [rid, two])]
    lost = lambda *more: w.ledger._history_lost(w.acct(), [*both, *more])      # noqa: E731
    assert lost() == want
    assert lost(f("tag", two, value="vr-mine"), f("tag", rid, value="vr-mine", n="b"), f("bill", two, value="5"), f("bill", rid, value="5", n="b")) == want
    w.table.rows.pop((PK, "covhistory"))                                   # as at the start: the older record is compared for the first time
    w.minutes(30)
    assert w.problem() == "history_missing" and usable(w) == (False, False)
    assert {r["rid"] for r in w.facts("req")} == {rid, two} and w.row("attempt:old:000:01")


# ================================================================== 6: Azure's limit for one text
def azure_limit(w):
    """A text property holds at most 32,768 characters."""
    real, refused = w.table.submit_transaction, []

    def submit(ops, **kw):
        for o in ops:
            for k, v in o[1].items():
                if isinstance(v, str) and len(v) > 32768:
                    refused.append((o[1]["RowKey"], k, len(v)))
                    e = HttpResponseError("PropertyValueTooLarge")
                    e.status_code = 400
                    raise e
        return real(ops, **kw)
    w.table.submit_transaction = submit
    return refused


def test_6_many_disputes_settled_by_one_read_fit_into_azures_limit(w):
    refused = azure_limit(w)
    w.minutes(2)
    w.clock.step(minutes=30)
    facts, longest = made(w, 380), 0

    def whole():
        w.clock.step(minutes=1)
        another_run(w)
        n = (len(facts) + 41) // 42
        for i in range(n):
            send(w, facts[i * 42:(i + 1) * 42], part=i + 1, parts=n, digest=L.coverage_digest(facts), end=w.clock())
            yield len(w.row("covread:req")["shown"])
    list(whole())
    read(w, [])
    assert len(open_facts(w)) == 380
    for _ in range(8):
        longest = max(longest, *whole())
        if not issues(w):
            break
    assert not issues(w) and not refused and 30000 < longest <= 32768


def test_6_the_whole_way_with_380_bills_that_vanish_and_come_back(w):
    refused, t, ids = azure_limit(w), w.clock() + timedelta(seconds=10), []
    for i in range(380):
        if i < 90:
            ids.append(own(w, w.fal.request(t + i * timedelta(seconds=3))))
        w.fal.bill(ids[i % 90], t + i * timedelta(seconds=3), nano=5)
    w.clock.step(minutes=25)
    w.caught_up(60)
    w.minutes(2)
    assert usable(w) == (True, True)
    w.fal.hidden |= set(ids)
    w.minutes()
    assert w.problem() == "contradicted"
    w.fal.hidden.clear()
    w.caught_up(60)
    assert not refused and not issues(w)


# ================================================================== the second fresh look (round 4): A, B and the addition
def residual(w, monkeypatch):
    """A piece at the edge that failed and is out of reach now, after two whole rounds; ADMIN has accepted it."""
    since = edge(w, monkeypatch, rounds=2)
    w.clock.step(hours=23)
    w.minutes(40)
    (row,) = [r for r in w.ledger._rows("covaged:") if r["state"] == "residual"]
    w.accept()
    w.minutes()
    assert row["since"] == since and w.problem() is None and usable(w) == (True, True)
    return row


def test_a_the_two_reads_behind_a_residual_are_named_and_looked_at_each_time(w, monkeypatch, often):
    row = residual(w, monkeypatch)
    names, accepted = json.loads(row["receipts"]), w.ledger.residual_accepted
    assert row["proof"] and len({x.split(":")[2] for x in names}) == 2 and all(w.ledger._get(x) for x in names)      # of two rounds
    for name in names:
        for how in ("gone", "changed"):
            kept = dict(w.table.rows[(PK, name)])
            if how == "gone":
                del w.table.rows[(PK, name)]
            else:
                w.table.rows[(PK, name)]["count"] += 1
            assert w.problem() == "aged_out" and usable(w) == (False, False) and w.ledger.read_coverage(w.collector)["residual"] != accepted
            w.accept()                                                     # nor does a new acceptance help: there is nothing to accept
            assert w.problem() == "aged_out" and any(r["RowKey"] == row["RowKey"] for r, _ in w.ledger._held(w.acct()))
            w.table.rows[(PK, name)], w.ledger.residual_accepted = kept, accepted
            assert w.problem() is None
    w.table.rows[(PK, row["RowKey"])]["receipts"] = json.dumps(names[:1])       # the row itself was changed
    assert w.problem() == "aged_out"


@pytest.mark.parametrize("what", ["too many", "an unusable entry", "both, one after the other", "no answer"])
def test_b_an_answer_that_cannot_be_used_never_becomes_a_residual(w, monkeypatch, often, what):
    """250 late bills in one second, or one whose ID nobody can use: Fal did answer, so this is not "could not be read"."""
    since = edge(w, monkeypatch, rounds=2)
    at = L._fact_at(since) + timedelta(seconds=30)
    if what == "no answer":
        w.fal.broken.add("bill")
    elif what == "an unusable entry":
        w.fal.bills[("not-an-id", 0)] = dict(request_id="not-an-id", endpoint_id=base.ENDPOINT, at=at, nano=5, tag=None, seen_from=at)
    else:
        for i in range(250):
            w.fal.bill(str(uuid.uuid4()), at, nano=5)
    w.minutes(8)
    word = "read_failed" if what == "no answer" else "answer_not_usable"
    assert word in [p for p, a, b in gaps(w) if a <= L._fact_time(at) < b] and w.problem() is not None
    if what.startswith("both"):                                            # and then Fal does not answer at all any more
        w.fal.broken.add("bill")
        w.minutes(3)
        assert {"read_failed", "answer_not_usable"} <= {p for p, _, _ in gaps(w)}
    w.clock.step(hours=23)
    w.fal.broken.clear()
    w.minutes(40)
    w.accept()
    w.minutes()
    if what == "no answer":
        assert w.problem() is None and usable(w) == (True, True) and [r for r in w.ledger._rows("covaged:") if r["state"] == "residual"]
    else:
        assert "answer_not_usable" in [p for p, _, _ in gaps(w)] and w.problem() is not None and usable(w) == (False, False)


def test_b_a_read_in_parts_keeps_what_was_wrong_in_it(w):
    w.minutes(2)
    w.clock.step(minutes=10)
    at = w.clock() - timedelta(minutes=5)
    facts = [[L._fact_time(at), "bill-" + "a" * 40, str(uuid.uuid4()), base.ENDPOINT, "5", ""]]
    another_run(w)
    assert send(w, facts, feed="bill", part=1, parts=2, digest="0" * 64)["state"] == "partial"
    assert {p for p, _, _ in gaps(w)} == {"unfinished", "bill_not_recorded"}       # the second part never comes
    w.clock.step(minutes=2)
    another_run(w)
    assert w.problem() in ("unfinished", "bill_not_recorded") and usable(w)[0] is False


def test_b_what_the_reader_says_about_an_answer(w):
    """No answer, an answer it cannot use, and the same again from what this run remembers of it."""
    w.minutes(2)
    source, now = w.run.source, w.clock()
    source.reader.begin(None)
    source._tick_now, source._feeds, source._coverage_came, source._coverage_closed = now, {}, [], False      # a run that goes on
    said = lambda: (source._read_facts("bill", "check", now - HOUR, now - HOUR / 2, 1), source.coverage_reads[-1][1])[1]       # noqa: E731
    w.fal.broken.add("bill")
    assert said() == "failed" and said() == "failed"
    w.fal.broken.clear()
    source.reader.begin(None)
    source.coverage_reads, source.coverage_tried, source._coverage_came = [], [], []
    w.fal.bills[("x", 0)] = dict(request_id="x", endpoint_id=base.ENDPOINT, at=now - 0.9 * HOUR, nano=5, tag=None, seen_from=now - HOUR)
    assert said() == "unusable" and said() == "unusable"
    source.reader.begin(None)
    source.reader.send = lambda *a, **k: (200, b"{not json")
    assert said() == "unusable" and said() == "unusable"
    assert {k for _, k, _, _ in source.coverage_open()} == {"unusable"}


def test_two_looks_at_the_last_minutes_are_not_read_twice(w):
    """Both rounds of the start ran while the time was minutes old; a bill that came half an hour later was in neither."""
    w.minutes(6)
    acct = w.acct()
    lo, hi = acct["baselineAt"], w.cov("bill")["settledTo"]
    lo = L._fact_time(L._utc(lo))
    hi = max(hi, L._fact_time(L._fact_at(lo) + timedelta(minutes=1)))
    assert w.ledger._start_proven(acct, "bill", w.cov("bill")) and w.ledger._read_twice(acct, "bill", lo, hi) == []
    for k in rows(w, "covpiece:bill:r"):                                    # the same two, had they been made two hours after it
        r = w.table.rows[k]
        r["at"] = (L._fact_at(hi) + L.COVERAGE_OVERLAP).isoformat()
        r["receipt"] = w.ledger._hash(r["RowKey"], {a: b for a, b in r.items() if a not in ("PartitionKey", "RowKey", "receipt")})
    assert len({x.split(":")[2] for x in w.ledger._read_twice(acct, "bill", lo, hi)}) == 2


# ================================================================== the third fresh look (round 5)
@pytest.mark.parametrize("stops_at", ["publish_evidence", "record_coverage"])
def test_an_unusable_answer_is_not_forgotten_when_the_run_stops_before_the_writer_knows_it(w, monkeypatch, often, stops_at):
    """Then Fal does not answer for 23 hours. It did answer once, so this can never become a residual."""
    since = edge(w, monkeypatch, rounds=2)
    at, real, stopped = L._fact_at(since) + timedelta(seconds=30), ledger_client.LedgerClient.command, []
    w.fal.bills[("not-an-id", 0)] = dict(request_id="not-an-id", endpoint_id=base.ENDPOINT, at=at, nano=5, tag=None, seen_from=at)

    def command(self, name, args=None, **kw):
        if name == stops_at and any(k == "unusable" for _, k, *_ in w.run.source.coverage_reads):
            stopped.append(name)
            return Outcome("unknown")
        return real(self, name, args, **kw)
    with monkeypatch.context() as m:
        m.setattr(ledger_client.LedgerClient, "command", command)
        for _ in range(6):
            w.minutes(ok=False)
            if stopped:
                break
    assert stopped and ["bill", "unusable"] in [x[:2] for x in json.loads(w.run.state.store["row"]["unread"])]
    w.fal.broken.add("bill")
    w.minutes(3, ok=False)
    w.clock.step(hours=23)
    w.minutes(3, ok=False)
    w.fal.broken.clear()
    w.minutes(40)
    w.accept()
    w.minutes()
    assert "answer_not_usable" in [p for p, _, _ in gaps(w)] and w.problem() is not None and usable(w) == (False, False)


def test_what_fal_answered_is_never_noted_as_not_answered(w):
    source, at = w.run.source, w.clock()
    times = [(at + n * HOUR, at + (n + 1) * HOUR) for n in range(5)]
    source.coverage_tried = [("bill", *t) for t in times]
    source.coverage_reads = [("bill", kind, *t, []) for kind, t in zip(("recent", "dense", "unusable", "failed"), times)]
    assert [k for _, k, _, _ in source.coverage_open()] == ["unusable", "dense", "unusable", "failed", "unusable"]      # the last one was still going on: nobody knows
    source.coverage_reads = []
    assert {k for _, k, _, _ in source.coverage_open()} == {"unusable"}


def test_a_residual_without_its_digest_blocks_and_an_older_note_is_read(w, monkeypatch, often):
    row = residual(w, monkeypatch)
    del w.table.rows[(PK, row["RowKey"])]["proof"]
    assert w.problem() == "aged_out" and usable(w) == (False, False) and w.ledger.read_coverage(w.collector)["problem"] == "aged_out"
    at = w.clock()
    assert jobs._unread_items(json.dumps([["req", at.isoformat(), (at + HOUR).isoformat()]])) == [("req", "unusable", at, at + HOUR)]


# ================================================================== WorkSpace, round 4 (January 1, 2027): one case each of H1 and H2
def resolved_not_sealed(w):
    """A dispute that two good reads settled, before the one full look seals it."""
    one, two = two_disputes(w)
    for f in (one, two):
        read(w, [f], **moment(f)), read(w, [f], **moment(f))
    (row,) = w.ledger._rows("covissue:req:")
    assert row["state"] == "resolved" and row["final"] is False and not issues(w)
    return one, two


@pytest.mark.parametrize("how", ["gone", "changed", "empty", "one fact less", "another number"])
def test_h1_a_resolved_dispute_without_its_exact_facts_is_never_settled(w, how):
    one, two = resolved_not_sealed(w)
    (key,), (head,) = rows(w, "covfact:req:"), rows(w, "covissue:req:")
    kept = w.table.rows[key]
    if how == "gone":
        del w.table.rows[key]
    elif how == "changed":
        kept["d0"] = kept["d0"].replace("missing", "other")
    elif how == "empty":
        for k in [k for k in kept if k.startswith("d")]:
            del kept[k]
    elif how == "one fact less":
        kept["d0"] = json.dumps(json.loads(kept["d0"])[:1])
    else:                                                                  # the small row no longer says how many they were
        w.table.rows[head]["count"] = 1
    for again in range(4):                                                 # at once, and after more good reads
        assert len(issues(w)) == 1 and w.problem() == "contradicted" and usable(w) == (False, False)
        assert read(w, [one, two])["state"] == "complete"
    (row,) = w.ledger._rows("covissue:req:")
    assert row["final"] is False and not row.get("proof") and len(issues(w)) == 1 and w.ledger.read_coverage(w.collector)["problem"] == "contradicted"


def test_h1_with_its_facts_intact_it_is_settled_and_sealed(w):
    one, two = resolved_not_sealed(w)
    for _ in range(3):
        read(w, [one, two])
    (row,) = issues(w, "resolved")
    assert row["final"] is True and row["proof"] and not issues(w) and w.problem() != "contradicted"


def test_h1_unknown_facts_are_not_an_empty_list_of_what_is_left(w):
    resolved_not_sealed(w)
    (row,) = w.ledger._rows("covissue:req:")
    assert w.ledger._issue_facts(w.acct(), row) == [] and len(w.ledger._kept_facts(row)) == 2      # every one is settled
    (key,) = rows(w, "covfact:req:")
    w.table.rows[key]["added"] = "x"
    assert w.ledger._issue_facts(w.acct(), row) == [] and w.ledger._kept_facts(row) is None        # nobody knows


class Scripted:
    """Fal, one answer after another: (status, body), an error, or a number of seconds that pass before the next one comes."""

    def __init__(self, *answers):
        self.answers, self.now = list(answers), [0.0]

    def __call__(self, method, url, headers, body, timeout):
        a = self.answers.pop(0)
        if isinstance(a, (int, float)):
            self.now[0] += a
            a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a[0], json.dumps(a[1]).encode() if not isinstance(a[1], bytes) else a[1]

    def reader(self):
        r = les.FalReader(self, lambda: ("kid:billing-secret", "kid:requests-secret"), clock=lambda: self.now[0], sleep=lambda s: None, budget_seconds=60)
        r.begin()
        return r


def page(more):
    return 200, {"items": [{"n": 1}], "next_cursor": "c1" if more else None, "has_more": more}


def unconnected():
    e = OSError("no route")
    e.never_connected = True
    return e


@pytest.mark.parametrize("name,answers,nothing", [
    ("Fal's own error", [(500, b"{}")], True), ("Fal says too often, twice", [(429, b"{}"), (429, b"{}")], True), ("no connection", [unconnected()], True),
    ("Fal's own error, late", [61, (503, b"{}")], True),
    ("one page, then an error", [page(True), (500, b"{}")], False), ("one page, then no connection", [page(True), unconnected()], False), ("one page, then nothing in time", [page(True), OSError("timeout")], False),
    ("one page, then the time is over", [page(True), 61, page(False)], False), ("a whole answer, too late", [61, page(False)], False),
    ("something broke, and nobody knows when", [OSError("reset")], False), ("a part of a page", [(206, b"{}")], False), ("moved", [(302, b"")], False),
    ("half a page", [(200, b'{"items": [')], False), ("no status at all", [(None, b"")], False)], ids=lambda x: x if isinstance(x, str) else "")
def test_h2_only_what_is_proven_to_have_brought_nothing_is_no_answer(name, answers, nothing):
    reader = Scripted(*answers).reader()
    with pytest.raises(les.ReadFailed) as got:
        reader.pages("models/requests/by-endpoint", [], "items")
    assert isinstance(got.value, les.NoAnswer) is nothing
    first = type(got.value)
    with pytest.raises(les.ReadFailed) as got:                             # the same question again in this run: the same word from memory
        reader.pages("models/requests/by-endpoint", [], "items")
    assert type(got.value) is first


def test_h2_after_the_time_is_over_nothing_is_asked_and_that_is_known():
    fal = Scripted(page(False))
    reader = fal.reader()
    fal.now[0] = 59.5
    with pytest.raises(les.NoAnswer):
        reader.pages("models/requests/by-endpoint", [], "items")
    assert reader.calls == 0


@pytest.mark.parametrize("error,known", [("ConnectTimeout", True), ("ReadTimeout", False), ("ConnectionError", False), ("ChunkedEncodingError", False)])
def test_h2_the_real_transport_says_so_only_when_no_connection_was_made(error, known):
    import requests

    class Session:
        trust_env = True

        def request(self, *a, **k):
            raise getattr(requests.exceptions, error)("synthetic")
    reader = les.FalReader(les.requests_send(Session()), lambda: ("kid:billing-secret", "kid:requests-secret"))
    reader.begin()
    with pytest.raises(les.ReadFailed) as got:
        reader.get("account/billing", [])
    assert isinstance(got.value, les.NoAnswer) is known


def test_h2_the_real_transport_that_hangs_or_breaks_in_the_middle_is_not_no_answer():
    import time

    class Body:
        status_code = 200

        def __init__(self, hangs):
            self.hangs = hangs

        def iter_content(self, chunk_size):
            yield b"{"
            if self.hangs:
                time.sleep(3)
            raise OSError("reset")

        def close(self):
            pass
    for hangs in (False, True):
        session = type("S", (), {"request": lambda self, *a, **k: Body(hangs)})()
        reader = les.FalReader(les.requests_send(session), lambda: ("kid:billing-secret", "kid:requests-secret"), budget_seconds=1.5 if hangs else 60)
        reader.begin()
        with pytest.raises(les.ReadFailed) as got:
            reader.get("account/billing", [])
        assert not isinstance(got.value, les.NoAnswer)


def spoiled(w, monkeypatch, how, since):
    """From now on the piece of requests that begins at ``since`` is answered like this. The other lists are fine."""
    from urllib.parse import parse_qsl, urlsplit
    real, hit = type(w.fal).__call__, []

    def call(self, method, url, headers, body, timeout):
        q = dict(parse_qsl(urlsplit(url).query))
        if "by-endpoint" not in url or L._fact_time(L._utc(q["start"].replace("Z", "+00:00"))) != since:
            return real(self, method, url, headers, body, timeout)
        hit.append(q.get("cursor"))
        if how == "a partial read":
            return (500, b"{}") if "cursor" in q else (200, b'{"items": [], "next_cursor": "c", "has_more": true}')
        if how == "a late response":
            w.run.source.reader.deadline = float("-inf")
            return real(self, method, url, headers, body, timeout)
        if how == "the process dies first":
            raise SystemExit
        return 500, b"{}"                                                 # Fal's own word that there is nothing
    monkeypatch.setattr(type(w.fal), "__call__", call)
    return hit


def next_round(w, feed="req"):
    """The next round of this list begins now, at the edge of what Fal shows. Returns where."""
    begin = w.ledger._askable_from(w.acct(), w.clock() + timedelta(minutes=1))
    w.table.rows[(PK, "cov:" + feed)].update(sweepTo=begin, roundFrom=begin, roundAt="", sweptAt=(w.clock() - 2 * DAY).isoformat())
    return begin


def one_run(w):
    try:
        w.minutes(ok=False)
    except SystemExit:
        w.run.state.store["row"].update(owner="", claimUntil=0.0)          # a killed run's claim ends by itself after four minutes


@pytest.mark.parametrize("then", ["it ages out", "it is read whole"])
@pytest.mark.parametrize("how", ["a partial read", "a late response", "the process dies first", "proven no answer"])
def test_h2_a_part_a_late_one_and_an_interrupted_one_never_age_into_a_residual(w, monkeypatch, often, how, then):
    w.accept()
    w.minutes(2)
    w.days(91, every=24)
    w.minutes(2)
    w.caught_up()
    for _ in range(600):
        if len(rows(w, "covround:req:")) >= 4:                              # the two of the start, and two whole ones since
            break
        w.minutes()
    with monkeypatch.context() as m:
        for _ in range(12):                                                # a round begins at the minute of the run that reads it
            since = next_round(w)
            hit = spoiled(w, m, how, since)
            one_run(w)
            if hit:
                break
        assert hit
    if how == "the process dies first":
        one_run(w)                                                         # the next one finds the note and tells the writer
    mine = [(p, a) for p, a, _ in gaps(w) if a <= since]
    word = "read_failed" if how == "proven no answer" else "answer_not_usable"
    assert word in [p for p, _ in mine] and (how == "proven no answer" or "read_failed" not in [p for p, _ in mine]) and usable(w)[0] is False
    if then == "it is read whole":
        w.minutes(15)
        assert not gaps(w) and w.problem() is None and usable(w) == (True, True)
        return
    w.clock.step(hours=23)
    w.minutes(40)
    w.accept()
    w.minutes()
    residual_rows = [r for r in w.ledger._rows("covaged:") if r["state"] == "residual"]
    if how == "proven no answer":
        assert residual_rows and w.problem() is None and usable(w) == (True, True)
    else:
        assert not residual_rows and w.problem() == "answer_not_usable" and usable(w) == (False, False)


def test_h2_a_read_in_parts_that_did_not_finish_is_no_residual_either(w, monkeypatch, often):
    """Its first part came, so Fal did answer."""
    since = edge(w, monkeypatch, rounds=2)
    (key,) = [k for k in rows(w, "covhole:bill:read_failed:") if w.table.rows[k]["state"] == "open"]
    row = w.table.rows.pop(key)
    name = key[1].replace("read_failed", "unfinished")
    w.table.rows[(PK, name)] = {**row, "RowKey": name, "problem": "unfinished"}
    w.table.versions[(PK, name)] = 1
    w.clock.step(hours=23)
    w.minutes(30)
    w.accept()
    assert since in [a for p, a, _ in gaps(w) if p == "unfinished"] and usable(w) == (False, False) and not [r for r in w.ledger._rows("covaged:") if r["state"] == "residual"]


# ================================================================== WorkSpace, round 5 (January 1, 2027): a run that is cut off inside a list that several questions share
def cut_in_a_shared_list(w, m, feed, how, wanted=lambda planned: True):
    """One page of the run's own first list of this feed came; then the run is over, before any read has named a time of the record."""
    from ledger_worker_main import PreflightTimeout
    source, hit = w.run.source, []
    real = source.reader.pages
    mark = {"bill": "billed", "tag": "tagged-billed", "req": "by-endpoint"}[feed]

    def pages(path, params, *a, **kw):
        if hit or not source.coverage or not (path.endswith(mark) or ("source", mark) in params):
            return real(path, params, *a, **kw)
        planned = jobs._unread_items(w.run.state.store["row"]["unread"])
        if not wanted(planned):
            return real(path, params, *a, **kw)
        assert not source.coverage_reads                                    # nobody has named it yet
        source.reader.get(path, params, **({"key": kw["key"]} if "key" in kw else {}))
        hit.append(planned)
        raise {"hangs": PreflightTimeout, "breaks": RuntimeError, "is killed": SystemExit}[how]()
    m.setattr(source.reader, "pages", pages)
    return hit


@pytest.mark.parametrize("how", ["hangs", "breaks", "is killed"])
@pytest.mark.parametrize("feed", ["bill", "tag", "req"])
def test_h2_a_run_that_is_cut_off_in_a_shared_list_keeps_every_time_it_wanted(w, monkeypatch, feed, how):
    started(w)
    assert usable(w) == (True, True)
    with monkeypatch.context() as m:
        hit = cut_in_a_shared_list(w, m, feed, how)
        one_run(w)
    (planned,) = hit
    kept = jobs._unread_items(w.run.state.store["row"]["unread"])
    assert {x[0] for x in planned} == {"bill", "tag", "req"} and {(f, s) for f, _, s, _ in planned} <= {(f, s) for f, _, s, _ in kept} and {k for _, k, _, _ in kept} == {"unusable"}
    w.fal.broken.update({"bill", "tag", "req"})                              # the next run is told, and reads nothing itself
    one_run(w)
    w.fal.broken.clear()
    open_ = gaps(w)
    for f, _, start, end in planned:
        assert [r for r in w.ledger._rows(f"covhole:{f}:answer_not_usable:") if r["state"] == "open" and r["since"] <= L._fact_time(start) and L._fact_time(end) <= r["to"]], (f, open_)
    assert usable(w)[0] is False
    w.caught_up(20)
    w.minutes()
    assert usable(w) == (True, True) and not gaps(w)


@pytest.mark.parametrize("then", ["it ages out", "it is read whole"])
@pytest.mark.parametrize("how", ["hangs", "breaks"])
def test_h2_what_a_run_wanted_when_it_was_cut_off_in_a_shared_list_never_ages_into_a_residual(w, monkeypatch, often, how, then):
    w.accept()
    w.minutes(2)
    w.days(91, every=24)
    w.minutes(2)
    w.caught_up()
    for _ in range(600):
        if len(rows(w, "covround:req:")) >= 4:
            break
        w.minutes()
    with monkeypatch.context() as m:
        since = [None]
        hit = cut_in_a_shared_list(w, m, "req", how, wanted=lambda planned: any(f == "req" and L._fact_time(s) == since[0] for f, _, s, _ in planned))
        for _ in range(12):
            since[0] = next_round(w)
            one_run(w)
            if hit:
                break
        assert hit
    one_run(w)                                                             # this one tells the writer; it was not asked to read that time itself
    assert ("answer_not_usable", since[0]) in [(p, a) for p, a, _ in gaps(w)] and usable(w)[0] is False
    if then == "it is read whole":
        w.minutes(15)
        assert not gaps(w) and w.problem() is None and usable(w) == (True, True)
        return
    w.clock.step(hours=23)
    w.minutes(40)
    w.accept()
    w.minutes()
    assert not [r for r in w.ledger._rows("covaged:") if r["state"] == "residual"] and w.problem() == "answer_not_usable" and usable(w) == (False, False)


def test_h2_after_a_whole_run_what_was_never_asked_for_is_not_open(w, monkeypatch):
    """The run has no calls left for some of the history that it was asked for. The writer wants it again, and nothing blocks for it."""
    for n in range(20):
        own(w, w.fal.request(w.clock() + n * DAY + timedelta(seconds=10)))
    w.clock.step(days=21)
    monkeypatch.setattr(les, "CALLS_A_RUN", 0)                              # one piece in any case, and no more
    real, asked = les.FalEvidenceSource.coverage_plan, []
    monkeypatch.setattr(les.FalEvidenceSource, "coverage_plan", lambda self, g: (asked.append(real(self, g)), asked[-1])[1])
    skipped = 0
    for _ in range(12):
        w.minutes()
        assert not w.run.state.store["row"].get("unread") and not gaps(w)
        skipped += len(w.run.source._coverage_wanted)
    assert skipped and max(len(x) for x in asked) > 1
    w.caught_up()
    w.minutes(2)
    assert usable(w) == (True, True) and not gaps(w)


def test_h2_when_no_list_was_asked_for_nothing_is_open_and_when_only_a_shared_one_was_everything_is(w, monkeypatch):
    started(w)
    with monkeypatch.context() as m:
        m.setattr(w.run.source, "_balance", lambda doc: (_ for _ in ()).throw(les.ReadFailed("billing shape")))
        w.minutes(ok=False)
        assert not w.run.state.store["row"].get("unread")
    real = ledger_client.LedgerClient.read
    with monkeypatch.context() as m:                                        # the writer does not say how the baseline is: the run reads only the shared lists
        m.setattr(ledger_client.LedgerClient, "read", lambda self, name, *a, **k: Outcome("unavailable") if name == "freeze" else real(self, name, *a, **k))
        w.minutes(ok=False)
    assert not w.run.state.store["row"].get("unread") and {k[1].split(":")[1] for k in rows(w, "covhole:") if w.table.rows[k]["state"] == "open"} == {"bill", "tag", "req"}
    assert w.problem() == "answer_not_usable" and usable(w)[0] is False      # the writer was told by that very run
    w.caught_up(20)
    w.minutes(2)
    assert usable(w) == (True, True) and not gaps(w)


# ================================================================== the fresh look at round 5 (January 2, 2027): a list that came only in part, and a piece of history that it holds
def wanted_inside(w, feed):
    """The writer asks for a piece of this list from five to four hours ago, which the run's own shared list holds too."""
    now = w.clock() + timedelta(minutes=1)
    return now - 5 * HOUR, now - 4 * HOUR


def history_want(w, m, feed, calls=9):
    """The next run is asked for exactly one old piece; the rest of the writer's answer is its own."""
    lo, hi = wanted_inside(w, feed)
    real = ledger_client.LedgerClient.read
    want = {"feed": feed, "kind": "check", "from": lo.isoformat(), "to": hi.isoformat()}

    def read_(self, name, *a, **k):
        got = real(self, name, *a, **k)
        return Outcome(got.kind, result={**got.result, "next": [*extra, want], "oldList": False}) if name == "coverage" and got.result else got
    extra = [] if calls else [{"feed": "req" if feed != "req" else "bill", "kind": "check", "from": (lo - 20 * HOUR).isoformat(), "to": (lo - 19 * HOUR).isoformat()}]
    m.setattr(ledger_client.LedgerClient, "read", read_)
    m.setattr(les, "CALLS_A_RUN", calls)
    return lo, hi


def shared_list_breaks(w, m, feed, own=None, shared="in part"):
    """The run's own shared list of this feed comes in part (page 1, then a 500), or brings nothing, or comes whole. ``own``: what the piece's own read gets."""
    from urllib.parse import parse_qsl, urlsplit
    real, seen = type(w.fal).__call__, []

    def call(self, method, url, headers, body, timeout):
        parts = urlsplit(url)
        q = dict(parse_qsl(parts.query))
        mine = "by-endpoint" in parts.path if feed == "req" else q.get("source") == {"bill": "billed", "tag": "tagged-billed"}[feed]
        if not mine or "end" not in q:
            return real(self, method, url, headers, body, timeout)
        whole = L._utc(q["end"].replace("Z", "+00:00")) >= w.clock() - timedelta(seconds=30)
        seen.append("shared" if whole else "own")
        if whole and shared == "in part":
            key = "items" if feed == "req" else "billing_events"
            return (500, b"{}") if "cursor" in q else (200, json.dumps({key: [], "next_cursor": "c", "has_more": True}).encode())
        if whole and shared == "nothing" or not whole and own == "nothing":
            return 500, b"{}"
        return real(self, method, url, headers, body, timeout)
    m.setattr(type(w.fal), "__call__", call)
    return seen


def recent_from(w, feed):
    """From where the run's ordinary read of this list wanted it."""
    return min([s for f, s, e in w.run.source.coverage_tried if f == feed and e == w.run.source._tick_now])


def holes_of(w, feed, lo, hi):
    return {r["problem"] for r in w.ledger._rows(f"covhole:{feed}:") if r["state"] == "open" and r["since"] <= L._fact_time(lo) and L._fact_time(hi) <= r["to"]}


@pytest.mark.parametrize("feed", ["bill", "tag", "req"])
@pytest.mark.parametrize("shared,word", [("in part", "answer_not_usable"), ("nothing", "read_failed"), ("whole", "answer_not_usable")])
def test_h2_a_shared_list_that_came_in_part_counts_for_the_history_that_it_holds(w, monkeypatch, feed, shared, word):
    started(w)
    with monkeypatch.context() as m:
        lo, hi = history_want(w, m, feed)
        seen = shared_list_breaks(w, m, feed, own="nothing", shared=shared)
        w.minutes(ok=False)
    if shared == "whole" and recent_from(w, feed) <= lo:
        word = None                                                         # the run's ordinary read of this list holds that time whole, and closes it at once
    assert {"shared", "own"} <= set(seen) and holes_of(w, feed, lo, hi) == ({word} if word else set()) and usable(w)[0] is (word is None)
    w.caught_up(20)
    w.minutes()
    assert usable(w) == (True, True) and not gaps(w)


@pytest.mark.parametrize("feed", ["bill", "tag", "req"])
@pytest.mark.parametrize("shared", ["in part", "nothing", "whole"])
def test_h2_a_piece_without_a_read_of_its_own_does_not_vanish_when_the_shared_list_came_in_part(w, monkeypatch, feed, shared):
    started(w)
    with monkeypatch.context() as m:
        lo, hi = history_want(w, m, feed, calls=0)
        seen = shared_list_breaks(w, m, feed, shared=shared)
        w.minutes(ok=False)
    assert "shared" in seen and "own" not in seen
    held = {"in part": "answer_not_usable", "nothing": "read_failed"}.get(shared) if recent_from(w, feed) <= lo or shared == "in part" else None
    assert holes_of(w, feed, lo, hi) == ({held} if held else set())          # "nothing": only if the ordinary read wanted that time too
    w.caught_up(20)
    w.minutes()
    assert usable(w) == (True, True) and not gaps(w)


@pytest.mark.parametrize("own", ["nothing", None])
def test_h2_what_a_broken_shared_list_held_never_ages_into_a_residual(w, monkeypatch, often, own):
    """The same at the edge: the shared list is made to reach back to it."""
    w.accept()
    w.minutes(2)
    w.days(91, every=24)
    w.minutes(2)
    w.caught_up()
    for _ in range(600):
        if len(rows(w, "covround:req:")) >= 4:
            break
        w.minutes()
    with monkeypatch.context() as m:
        since = next_round(w)
        lo, hi = L._fact_at(since), L._fact_at(since) + 2 * HOUR
        real, plan = ledger_client.LedgerClient.read, les.FalEvidenceSource._plan_tick
        first = {"feed": "bill", "kind": "check", "from": (w.clock() - 40 * HOUR).isoformat(), "to": (w.clock() - 39 * HOUR).isoformat()}
        want = {"feed": "req", "kind": "sweep", "from": lo.isoformat(), "to": hi.isoformat()}

        def read_(self, name, *a, **k):
            got = real(self, name, *a, **k)
            return Outcome(got.kind, result={**got.result, "next": [want] if own else [first, want], "problem": "not_read_again"}) if name == "coverage" and got.result else got
        m.setattr(ledger_client.LedgerClient, "read", read_)
        m.setattr(les, "CALLS_A_RUN", 9 if own else 0)
        m.setattr(les.FalEvidenceSource, "_plan_tick", lambda self, now, g: (plan(self, now, g), setattr(self, "_req_start", lo))[0])
        seen = shared_list_breaks(w, m, "req", own=own)
        w.minutes(ok=False)
    assert ("own" in seen) is bool(own) and holes_of(w, "req", lo, hi) == {"answer_not_usable"}
    w.clock.step(hours=26)
    w.minutes(40)
    w.accept()
    w.minutes()
    assert not [r for r in w.ledger._rows("covaged:") if r["state"] == "residual"] and w.problem() == "answer_not_usable" and usable(w) == (False, False)


@pytest.mark.parametrize("how", ["hangs", "breaks", "is killed"])
@pytest.mark.parametrize("where", ["_balance", "_prices"])
def test_a_run_that_is_cut_off_before_the_first_list_brought_nothing_and_says_so(w, monkeypatch, where, how):
    """Only a killed one cannot say it. Its note stays as it was."""
    from ledger_worker_main import PreflightTimeout
    started(w)

    def cut(*a):
        raise {"hangs": PreflightTimeout, "breaks": RuntimeError, "is killed": SystemExit}[how]()
    with monkeypatch.context() as m:
        m.setattr(w.run.source, where, cut)
        one_run(w)
    assert bool(w.run.state.store["row"].get("unread")) is (how == "is killed")
    w.minutes()
    told = [k for k in rows(w, "covhole:") if ":answer_not_usable:" in k[1]]
    assert bool(told) is (how == "is killed")
    w.caught_up(40)
    w.minutes()
    assert usable(w) == (True, True) and not gaps(w)


def test_a_run_whose_time_is_over_begins_no_list_any_more(w):
    """Its thread may still go on. What the runner noted stays true: after that, no list is asked for."""
    started(w)
    source = w.run.source
    source.coverage_plan(1)
    assert source.coverage_open() == [] and source.coverage_reads == []
    with pytest.raises(les.ReadFailed):
        source._coverage_begins("bill", w.clock())
    source.coverage_plan(1)
    source._coverage_begins("bill", w.clock())                              # the other order: then it is seen
    assert {x[0] for x in source.coverage_open()} == {"bill", "tag", "req"}


@pytest.mark.parametrize("ends", ["by itself", "cut off"])
def test_h2_a_part_that_comes_after_no_answer_counts_too(w, ends):
    """First a piece gets nothing; then another list of the same run, which holds its time as well, comes only in part."""
    started(w)
    source, at = w.run.source, w.clock() - 9 * HOUR
    source.coverage_plan(1)
    source._coverage_begins("bill", w.clock())
    answers = [les.NoAnswer("500"), les.NoAnswer("500"), les.ReadFailed("page 2")]
    source.reader.pages = lambda *a, **k: (_ for _ in ()).throw(answers.pop(0))
    other = (at - 9 * HOUR, at - 8 * HOUR)
    for start, end in ((at, at + HOUR), other, (at - HOUR, at + 2 * HOUR)):
        assert source._read_facts("bill", "check", start, end, 1) is None
    if ends == "by itself":
        source._coverage_end()
        said = {(s, e): k for f, k, s, e, _ in source.coverage_reads}
    else:
        said = {(s, e): k for f, k, s, e in source.coverage_open()}
    assert said[(at, at + HOUR)] == said[(at - HOUR, at + 2 * HOUR)] == "unusable" and said[other] == "failed"


# ================================================================== the fresh look at round 6: one rule in one place. Did anything come?
def spoil(w, m, feed, at, own_read):
    """The shared list comes whole with one row that cannot be used; the piece's own read, if there is one, gets a 500."""
    from urllib.parse import parse_qsl, urlsplit
    real, seen = type(w.fal).__call__, []
    stamp = at.isoformat().replace("+00:00", "Z")
    bad = {"bill": {"request_id": "not-a-uuid", "endpoint_id": base.ENDPOINT, "timestamp": stamp, "quantity": 1, "unit_price": 1, "percent_discount": 0, "unit": "second", "cost_estimate_nano_usd": 5},
           "tag": {"request_id": str(uuid.uuid4()), "endpoint_id": base.ENDPOINT, "timestamp": stamp, "quantity": 1, "unit_price": 1, "percent_discount": 0, "unit": "second", "cost_estimate_nano_usd": 5, "tags": {"team": 5}},
           "req": {"request_id": str(uuid.uuid4()), "endpoint_id": base.ENDPOINT, "started_at": stamp, "sent_at": "yesterday", "ended_at": stamp, "status_code": 200}}[feed]

    def call(self, method, url, headers, body, timeout):
        parts = urlsplit(url)
        q = dict(parse_qsl(parts.query))
        mine = "by-endpoint" in parts.path if feed == "req" else q.get("source") == {"bill": "billed", "tag": "tagged-billed"}[feed]
        if not mine or "end" not in q:
            return real(self, method, url, headers, body, timeout)
        whole = L._utc(q["end"].replace("Z", "+00:00")) >= w.clock() - timedelta(seconds=30)
        seen.append("shared" if whole else "own")
        if not whole:
            return (500, b"{}") if own_read else real(self, method, url, headers, body, timeout)
        status, raw = real(self, method, url, headers, body, timeout)
        doc = json.loads(raw)
        if doc["has_more"] is False and L._utc(q["start"].replace("Z", "+00:00")) <= at:
            doc["items" if feed == "req" else "billing_events"].append(bad)
        return status, json.dumps(doc).encode()
    m.setattr(type(w.fal), "__call__", call)
    return seen


@pytest.mark.parametrize("own_read", [True, False])
@pytest.mark.parametrize("feed", ["bill", "tag", "req"])
def test_h2_a_shared_list_that_came_whole_and_cannot_be_used_counts_too(w, monkeypatch, feed, own_read):
    started(w)
    with monkeypatch.context() as m:
        lo, hi = history_want(w, m, feed, calls=9 if own_read else 0)
        seen = spoil(w, m, feed, lo + HOUR / 2, own_read)
        w.minutes(ok=False)
    assert "shared" in seen and ("own" in seen) is own_read and holes_of(w, feed, lo, hi) == {"answer_not_usable"} and usable(w)[0] is False
    w.caught_up(20)
    w.minutes()
    assert w.problem() is None and not gaps(w)
    assert usable(w) == (True, feed == "tag")                              # the invented bill, or the end of an invented request, is unknown to the ledger: no Resume, and that is right


@pytest.mark.parametrize("how", ["hangs", "breaks"])
def test_h2_a_list_that_was_still_being_read_when_the_run_was_cut_off_counts(w, how):
    """A piece got nothing. Then the run is over inside another list that holds the same time."""
    from ledger_worker_main import PreflightTimeout
    started(w)
    source, at = w.run.source, w.clock() - 9 * HOUR
    source.coverage_plan(1)
    source._coverage_begins("bill", w.clock())
    answers = [les.NoAnswer("500"), les.NoAnswer("500"), {"hangs": PreflightTimeout, "breaks": RuntimeError}[how]()]
    source.reader.pages = lambda *a, **k: (_ for _ in ()).throw(answers.pop(0))
    other = (at - 9 * HOUR, at - 8 * HOUR)
    for start, end in ((at, at + HOUR), other):
        assert source._read_facts("bill", "check", start, end, 1) is None
    with pytest.raises((PreflightTimeout, RuntimeError)):
        source._read_facts("bill", "sweep", at - HOUR, at + 2 * HOUR, 1)
    said = {(s, e): k for f, k, s, e in source.coverage_open()}
    assert said[(at, at + HOUR)] == said[(at - HOUR, at + 2 * HOUR)] == "unusable" and said[other] == "failed"


@pytest.mark.parametrize("own", ["nothing", None])
def test_h2_a_list_that_was_too_long_forbids_failed_but_reports_no_piece_that_had_no_turn(w, monkeypatch, own):
    """Only its first pages came. ADMIN and WorkSpace know this rule: otherwise every busy hour would block."""
    from urllib.parse import parse_qsl, urlsplit
    started(w)
    with monkeypatch.context() as m:
        lo, hi = history_want(w, m, "req", calls=9 if own else 0)
        real, pages = type(w.fal).__call__, []

        def call(self, method, url, headers, body, timeout):
            q = dict(parse_qsl(urlsplit(url).query))
            if "by-endpoint" not in url or "end" not in q:
                return real(self, method, url, headers, body, timeout)
            end, start = (L._utc(q[k].replace("Z", "+00:00")) for k in ("end", "start"))
            if end < w.clock() - timedelta(seconds=30):
                return (500, b"{}") if own and start == lo else real(self, method, url, headers, body, timeout)
            if start < w.clock() - 20 * HOUR:
                pages.append(1)
                return 200, json.dumps({"items": [], "next_cursor": f"c{len(pages)}", "has_more": True}).encode()
            return real(self, method, url, headers, body, timeout)
        m.setattr(type(w.fal), "__call__", call)
        m.setattr(w.run.source, "_coverage_from", lambda feed, now, real=w.run.source._coverage_from: [now - HOUR * 2] if feed == "req" else real(feed, now))
        w.minutes(ok=False)
    assert pages
    mine = {k for f, k, s, e, _ in w.run.source.coverage_reads if (f, s, e) == ("req", lo, hi)}
    assert mine == ({"unusable"} if own else set())


# ================================================================== the fresh look at round 7
def judged(w, feed, piece, rows_, begins):
    """What a tick says at its end about a piece that had no turn, when its shared list came whole with these rows."""
    source = w.run.source
    source.coverage = {"feeds": {}, "next": []}
    source.coverage_plan(1)
    source._tick_now, source._feeds, source._req_start = w.clock(), {"requests": (True, rows_)}, begins
    source._coverage_came.append(["req", begins, w.clock(), "whole"])
    source._coverage_wanted[("piece",)] = (feed, *piece)
    source._coverage_end()
    return [(k, s, e) for f, k, s, e, _ in source.coverage_reads]


def test_h2_one_bad_row_counts_only_for_the_time_that_it_belongs_to(w):
    w.minutes(2)
    now = w.clock()
    text = lambda at: at.isoformat().replace("+00:00", "Z")                 # noqa: E731
    good = lambda at: {"request_id": str(uuid.uuid4()), "endpoint_id": base.ENDPOINT, "started_at": text(at), "sent_at": text(at), "ended_at": None, "status_code": None}      # noqa: E731
    bad = {**good(now - 10 * HOUR), "request_id": "not-an-id"}
    begins, held = now - 24 * HOUR, (now - 12 * HOUR, now - 8 * HOUR)
    for piece, row, blocks in (((now - 101 * HOUR, now - 100 * HOUR), bad, False), ((now - 101 * HOUR, now - 100 * HOUR), {**bad, "sent_at": "yesterday"}, False),
                               ((now - 20 * HOUR, now - 19 * HOUR), bad, False), (held, bad, True), ((now - 20 * HOUR, now - 19 * HOUR), {**bad, "sent_at": "yesterday"}, True),
                               (held, good(now - 10 * HOUR), False), ((now - 30 * HOUR, now - 23 * HOUR), {**bad, "sent_at": None}, True), (held, "no row at all", True)):
        assert judged(w, "req", piece, [good(now - 3 * HOUR), row], begins) == ([("unusable", *piece)] if blocks else []), (piece, row)


@pytest.mark.parametrize("hours", [80, 5])
def test_h2_a_bad_row_of_the_last_day_does_not_open_an_old_piece(w, monkeypatch, hours):
    """The reviewer's case, with the whole run. The ordinary read of the last hours is open, as it has to be."""
    started(w)
    with monkeypatch.context() as m:
        m.setitem(globals(), "wanted_inside", lambda w, feed: (w.clock() - hours * HOUR, w.clock() - (hours - 1) * HOUR))
        lo, hi = history_want(w, m, "bill" if hours == 5 else "req", calls=0)
        seen = spoil(w, m, "req", w.clock() - 10 * HOUR, False)
        w.minutes(ok=False)
    assert "shared" in seen and not holes_of(w, "bill" if hours == 5 else "req", lo, hi)


@pytest.mark.parametrize("where", ["the source sees it", "the runner sees it"])
def test_h2_a_run_that_ends_too_late_keeps_its_whole_first_note(w, monkeypatch, where):
    """The shared list came whole and good, and the piece that it holds had no turn. Then the run is thrown away as late."""
    started(w)
    with monkeypatch.context() as m:
        lo, hi = history_want(w, m, "bill", calls=0)
        if where == "the source sees it":
            m.setattr(w.run.source.reader, "past_deadline", lambda: True)
        else:
            real, clock, late = jobs._source_rows, jobs.time.monotonic, []
            m.setattr(jobs, "_source_rows", lambda *a: (real(*a), late.append(1))[0])
            m.setattr(jobs.time, "monotonic", lambda: clock() + (10 ** 6 if late else 0))
        w.minutes(ok=False)
    if where == "the runner sees it":
        kept = jobs._unread_items(w.run.state.store["row"]["unread"])
        assert ("bill", "unusable", lo, hi) in kept and {x[0] for x in kept} == {"bill", "tag", "req"}
        w.fal.broken.update({"bill", "tag", "req"})
        one_run(w)                                                          # the next one tells the writer
        w.fal.broken.clear()
    assert "answer_not_usable" in holes_of(w, "bill", lo, hi) and usable(w)[0] is False
    w.caught_up(30)
    w.minutes()
    assert usable(w) == (True, True) and not gaps(w)


def test_h2_a_thread_that_was_given_up_asks_for_no_list_any_more(w):
    started(w)
    source, at, asked = w.run.source, w.clock() - 9 * HOUR, []
    source.coverage_plan(1)
    source._coverage_begins("bill", w.clock())

    def pages(*a, **k):
        asked.append(a)
        raise les.NoAnswer("500")
    source.reader.pages = pages
    assert source._read_facts("bill", "check", at, at + HOUR, 1) is None and len(asked) == 1
    assert ("bill", "failed", at, at + HOUR) in source.coverage_open(cut_off=True)
    for feed in ("bill", "tag", "req"):
        assert source._read_facts(feed, "sweep", at - HOUR, at + 2 * HOUR, 1) is None
    assert len(asked) == 1


def test_without_the_record_the_end_of_a_tick_says_nothing(w):
    started(w)
    source = w.run.source
    source.coverage_plan(1)
    source._coverage_wanted[("piece",)] = ("bill", w.clock() - 5 * HOUR, w.clock() - 4 * HOUR)
    source._coverage_came.append(["bill", w.clock() - 8 * HOUR, w.clock(), "part"])
    source.coverage = None
    source._coverage_end()
    assert source.coverage_reads == []


def test_h2_a_thread_that_comes_to_its_end_while_the_runner_gives_it_up_takes_no_time_out_of_the_note(w):
    """The runner asks what is open; in exactly that moment the thread says that its tick has ended."""
    started(w)
    source, lo, hi = w.run.source, w.clock() - 5 * HOUR, w.clock() - 4 * HOUR

    class Race(type(source)):
        def __setattr__(self, name, value):
            super().__setattr__(name, value)
            if name == "_coverage_closed" and value:
                super().__setattr__("_coverage_ended", True)
    source.coverage_plan(1)
    source._coverage_wanted[("piece",)] = ("bill", lo, hi)
    source._coverage_asked = True
    source.__class__ = Race
    assert ("bill", "unusable", lo, hi) in source.coverage_open(cut_off=True)
