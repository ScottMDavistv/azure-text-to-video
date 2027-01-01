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
            raise les.ReadFailed("finished after the tick deadline")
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
    assert [k for k in rows(w, f"covhole:{feed}:read_failed:")] and any(p == "read_failed" and a <= lo and hi <= b for p, a, b in gaps(w))
    assert w.problem() == "read_failed" and usable(w) == (False, False)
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
        assert slow and rows(w, "covhole:") and all(p == "read_failed" for late, p in seen if late)      # until an ordinary read that holds its time too, or its own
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
    assert [r for r in w.ledger._rows(f"covhole:{feed}:read_failed:") if r["since"] <= lo and hi <= r["to"] or r["before"] and r["before"] <= lo and hi <= r["beforeTo"]]
    assert "unread" not in w.run.state.store["row"]
    w.caught_up(20)
    w.minutes()
    assert usable(w) == (True, True)


def test_1_until_it_is_written_no_later_run_counts_as_good(w, monkeypatch):
    started(w)
    hit = too_late(w, monkeypatch)
    real = ledger_client.LedgerClient.command
    monkeypatch.setattr(ledger_client.LedgerClient, "command", lambda self, name, args=None, **kw: Outcome("unknown") if name == "record_coverage" and args["read"]["kind"] == "failed" else real(self, name, args, **kw))
    for _ in range(30):
        w.minutes(ok=False)
        if hit:
            break
    for _ in range(5):
        got = w.minutes(ok=False)
        assert got["halted"] == "coverage failure not recorded" and w.problem() is not None and usable(w)[0] is False
    monkeypatch.setattr(ledger_client.LedgerClient, "command", real)
    w.minutes()
    assert rows(w, f"covhole:{hit[0][0]}:read_failed:")


def test_1_the_state_row_is_as_before_while_it_is_off(w):
    w.minutes()
    assert set(w.run.state.store["row"]) == {"epoch", "nextGen", "inFlight", "owner", "claimUntil"}
    w.run.mode = None
    w.minutes()
    assert set(w.run.state.store["row"]) == {"epoch", "nextGen", "inFlight", "owner", "claimUntil"}


def test_1_the_note_survives_the_real_state_row():
    from hosted_lv_fakes import MemTable
    at = L._utc("2027-01-01T00:00:00+00:00")
    text = jobs._unread_text([("req", at, at + HOUR), ("req", at, at + DAY), ("bill", at, at + HOUR), ("tag", at, at)])
    assert jobs._unread_items(text) == [("bill", at, at + HOUR), ("req", at, at + DAY)]
    many = jobs._unread_text([("req", at + n * HOUR, at + (n + 1) * HOUR) for n in range(400)])
    assert jobs._unread_items(many) == [("req", at, at + 400 * HOUR)]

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
def edge(w, monkeypatch, feed="bill"):
    w.accept()
    w.minutes(2)
    w.days(91, every=24)
    w.minutes(2)
    w.caught_up()
    assert usable(w) == (True, True)
    real, hit = w.run.source._facts, []

    def facts(f, start, end, **kw):
        if f == feed and old(w.run.source, start, end) and not hit and start <= w.run.source._tick_now - 89 * DAY + timedelta(minutes=2):
            hit.append(L._fact_time(start))
            raise les.ReadFailed("one 500 of Fal")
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


def test_2_after_that_it_is_neither_asked_for_nor_dropped(w, monkeypatch, often):
    """Also where an earlier round had read this time whole. Nothing says so by itself; that is a decision, not a rule of the code."""
    since = edge(w, monkeypatch)
    w.clock.step(hours=23)
    w.minutes(30)
    assert since in [a for _, a, _ in gaps(w)] and w.problem() == "read_failed" and usable(w) == (False, False)
    assert all(n["from"] >= w.ledger._again_from(w.acct(), w.clock()) for n in w.ledger.read_coverage(w.collector)["next"])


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


@pytest.mark.parametrize("at", [None, "naive", "same second"])
def test_4_without_a_clear_time_of_the_storage_nothing_is_excused(w, at):
    baseline = L._utc(w.acct()["baselineAt"])
    when = {"naive": (baseline - DAY).replace(tzinfo=None), "same second": baseline - timedelta(seconds=4)}.get(at)

    class Row(dict):
        metadata = {"timestamp": when}
    assert L.Ledger._recorded_by(Row(), baseline) is False and L.Ledger._recorded_by({}, baseline) is False
    Row.metadata = {"timestamp": baseline - timedelta(seconds=6)}
    assert L.Ledger._recorded_by(Row(), baseline) is True
    assert L.Ledger._recorded_by(Row(committedAt=(baseline + HOUR).isoformat()), baseline) is False      # the writer's own time comes first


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


def test_5_a_second_request_of_one_attempt_counts_once_fal_shows_our_tag_on_it(w):
    """It happens when one send made two requests: the ledger bound the second by its tag. Without that tag nothing says it is ours."""
    rid, at, f = sent(w)
    two = own(w, w.fal.request(at))
    both = [f("req", rid), f("req", two)]
    lost = lambda *more: w.ledger._history_lost(w.acct(), [*both, *more])      # noqa: E731
    assert lost() == ["send:" + two]
    assert lost(f("tag", two, value="vr-other")) == ["send:" + two] and lost(f("tag", rid, value="vr-mine")) == ["send:" + two]
    assert lost(f("tag", two, value="vr-mine")) == []
    assert lost(f("tag", two, value="vr-mine"), f("bill", two, "x/y", "5")) == ["send:" + two]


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
