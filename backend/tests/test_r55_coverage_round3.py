"""Release 5.5, R246: WorkSpace's four points of round 3 (January 1, 2027): H1, H2, H4 and H5."""
import json
import uuid
from datetime import timedelta

import pytest

import fal_capacity_ledger as L
import ledger_evidence_source as les
import test_r184_capacity_ledger as base
from ledger_client import Outcome
from test_r55_coverage import DAY, HOUR, another_run, issues, made, own, send, usable, w  # noqa: F401
from test_r55_coverage_acceptance import restart

PK = f"fal:{base.ACCOUNT}"


def read(w, facts, **kw):
    w.clock.step(minutes=1)
    another_run(w)
    return send(w, facts, **kw)


def open_facts(w):
    return sorted(d["expected"][2] for r in issues(w) for d in w.ledger._issue_facts(w.acct(), r))


def rows(w, prefix):
    return [k for k in w.table.rows if k[1].startswith(prefix)]


# ================================================================== H1: one exact dispute, one exact proof
def two_disputes(w):
    w.minutes(2)
    w.clock.step(minutes=10)
    facts = made(w, 2)
    assert send(w, facts)["state"] == "complete"
    assert read(w, [])["problem"] == "contradicted" and open_facts(w) == sorted(f[2] for f in facts)
    return facts


def moment(fact):
    at = L._fact_at(fact[0])
    return dict(kind="check", start=at, end=at + timedelta(seconds=1))


def test_h1_proof_about_one_disputed_fact_says_nothing_about_another(w):
    one, two = two_disputes(w)
    for _ in range(3):
        assert read(w, [one], **moment(one))["state"] == "complete"
    assert open_facts(w) == [two[2]] and w.problem() == "contradicted" and usable(w) == (False, False)
    for _ in range(3):                                                    # a time between them, and another list: whole reads, and no proof
        assert read(w, [], kind="check", start=L._fact_at(one[0]) + timedelta(microseconds=1), end=L._fact_at(two[0]))["state"] == "complete"
        assert read(w, [], feed="bill")["state"] == "complete"
    assert open_facts(w) == [two[2]]
    read(w, [two], **moment(two)), read(w, [two], **moment(two))
    assert not issues(w)


@pytest.mark.parametrize("how", ["names the other dispute", "names another fact", "is gone", "names another receipt"])
def test_h1_the_proof_of_a_dispute_names_it_and_the_fact_that_was_shown(w, how):
    one, two = two_disputes(w)
    read(w, [one], **moment(one)), read(w, [one], **moment(one))
    (row,) = issues(w)
    first = rows(w, "covsight:req:")[0]
    kept = w.table.rows[first]
    (n, text), = json.loads(kept["s0"]).items()
    other = w.ledger._issue_facts(w.acct(), row, left=False)[1]
    if how == "names the other dispute":
        kept["s0"] = json.dumps({n: other["id"] + text[32:]})
    elif how == "names another fact":                                     # the number of the other dispute, with this one's proof
        kept["s0"] = json.dumps({"1": text})
        w.table.rows[(PK, row["RowKey"])]["sights"] = json.dumps({"1": [0, 1]})
    elif how == "is gone":
        del w.table.rows[first]
    else:
        kept["receipt"] = "0" * 64
    assert two[2] in open_facts(w) and one[2] in open_facts(w) and usable(w) == (False, False)


def test_h1_a_changed_record_of_a_dispute_stays_open_for_good(w):
    facts = two_disputes(w)
    (key,) = rows(w, "covfact:req:")
    w.table.rows[key]["d0"] = "[]"
    for _ in range(4):
        assert read(w, facts)["state"] == "complete"
    assert len(issues(w)) == 1 and w.problem() == "contradicted"


def test_h1_what_does_not_fit_is_never_closed_by_time_or_by_good_reads(w, monkeypatch):
    monkeypatch.setattr(L, "COVERAGE_ISSUE_TEXTS", 1)
    monkeypatch.setattr(L, "COVERAGE_ISSUE_ROWS", 1)
    w.minutes(2)
    w.clock.step(minutes=30)
    facts = made(w, 210)

    def whole():
        w.clock.step(minutes=1)
        another_run(w)
        n = (len(facts) + 41) // 42
        return [send(w, facts[i * 42:(i + 1) * 42], part=i + 1, parts=n, digest=L.coverage_digest(facts), end=w.clock()) for i in range(n)][-1]
    assert whole()["state"] == "complete"
    assert read(w, [])["problem"] == "contradicted"
    some, rest = sorted(issues(w), key=lambda r: r["unrecorded"])
    assert rest["unrecorded"] is True and some["count"] + rest["count"] == 210 and not w.ledger._holes(w.acct())      # no gap in time in its place
    for _ in range(5):
        assert whole()["state"] == "complete"                             # every one of them was shown, again and again
    (left,) = issues(w)
    assert left["RowKey"] == rest["RowKey"] and w.problem() == "contradicted" and usable(w) == (False, False)
    assert w.ledger.read_coverage(w.collector)["held"][0]["count"] == rest["count"]


# ================================================================== H2: a wanted read that failed is on record
def pieces_fail(w, monkeypatch, feed, error=les.ReadFailed):
    """Every read of an old piece of this list fails; the ordinary reads up to now go on well."""
    real = w.run.source._facts

    def facts(f, start, end, **kw):
        if f == feed and end != w.run.source._tick_now:
            raise error("piece")
        return real(f, start, end, **kw)
    monkeypatch.setattr(w.run.source, "_facts", facts)


@pytest.mark.parametrize("error, word", [(les.NoAnswer, "read_failed"), (les.ReadFailed, "answer_not_usable"), (les.TooMuch, "answer_not_usable")])
@pytest.mark.parametrize("feed", ["req", "bill", "tag"])
def test_h2_a_failed_piece_of_history_blocks_at_once_although_the_ordinary_reads_are_whole(w, monkeypatch, feed, error, word):
    for n in range(3):
        own(w, w.fal.request(w.clock() + n * DAY + timedelta(seconds=10)))
    w.clock.step(days=4)
    w.caught_up()
    w.minutes()
    assert usable(w) == (True, True)
    with monkeypatch.context() as m:
        pieces_fail(w, m, feed, error)
        for _ in range(8):
            got = w.minutes()
            if w.ledger._holes(w.acct()):
                break
        assert [r for r in got["coverage"]["reads"] if r[1:] == ["recent", "complete"]] and got["coverage"]["complete"] is False
        (hole,) = w.ledger._holes(w.acct())
        if error is les.NoAnswer and w.run.source._coverage_held(feed, L._fact_at(hole["since"]), L._fact_at(hole["to"])):
            word = "answer_not_usable"                                      # an ordinary list of that run came and holds this time: so it is not true that nothing came
        assert hole["problem"] == word and hole["RowKey"].split(":")[1] == feed and w.problem() == word and usable(w) == (False, False)
        rid = own(w, w.fal.request(w.clock()))
        w.fal.bill(rid, w.clock() + timedelta(seconds=5), nano=7000)
        w.minutes(4)
        restart(w)
        assert [r for r in w.ledger._rows("ev:bill:") if r["request_id"] == rid]      # money is still collected
        assert w.problem() == word and usable(w) == (False, False)
    w.caught_up(40)
    w.minutes()
    assert not w.ledger._holes(w.acct()) and usable(w) == (True, True)
    assert {r["state"] for r in w.ledger._rows(f"covhole:{feed}:{word}:")} == {"resolved"}


def test_h2_only_a_whole_read_of_that_time_closes_it(w):
    w.minutes(3)
    w.clock.step(hours=1)
    start, end = w.clock() - timedelta(minutes=50), w.clock() - timedelta(minutes=40)
    another_run(w)
    assert send(w, [], kind="failed", start=start, end=end)["problem"] == "read_failed"
    assert read(w, [], kind="check", start=end, end=w.clock())["state"] == "complete"       # right beside it
    assert read(w, [], feed="bill", kind="check", start=start, end=end)["state"] == "complete"
    assert read(w, [], kind="check", start=start, end=start + timedelta(minutes=4))["state"] == "complete"      # only its first part
    (hole,) = w.ledger._holes(w.acct())
    assert (L._fact_at(hole["since"]), L._fact_at(hole["to"])) == (start + timedelta(minutes=4), end)
    assert read(w, [], kind="check", start=start + timedelta(minutes=4), end=end)["state"] == "complete"
    assert not w.ledger._holes(w.acct())


@pytest.mark.parametrize("how", ["refused", "unknown"])
def test_h2_a_list_that_the_writer_did_not_take_is_on_record_too(w, monkeypatch, how):
    import ledger_client
    w.minutes(3)
    real, n = ledger_client.LedgerClient.command, []

    def command(self, name, args=None, **kw):
        if name == "record_coverage" and args["read"]["feed"] == "bill" and args["read"]["kind"] == "recent":
            n.append(1)
            return Outcome(how, code="evidence_invalid" if how == "refused" else None)
        return real(self, name, args, **kw)
    with monkeypatch.context() as m:
        m.setattr(ledger_client.LedgerClient, "command", command)
        w.minutes()
    assert n and [h["problem"] for h in w.ledger._holes(w.acct())] == ["answer_not_usable"] and w.problem() == "answer_not_usable"      # Fal did answer


def test_h2_a_failure_that_cannot_be_recorded_ends_the_run_without_its_last_word(w, monkeypatch):
    import ledger_client
    w.minutes(3)
    w.fal.broken.add("tag")
    rid = own(w, w.fal.request(w.clock()))
    w.fal.bill(rid, w.clock() + timedelta(seconds=5), nano=7000)
    real = ledger_client.LedgerClient.command
    with monkeypatch.context() as m:
        m.setattr(ledger_client.LedgerClient, "command", lambda self, name, args=None, **kw: Outcome("unknown") if name == "record_coverage" and args["read"]["kind"] == "failed" else real(self, name, args, **kw))
        got = w.minutes(ok=False)
    assert got["halted"] == "coverage failure not recorded"
    a = w.acct()
    assert w.ledger._get(f"ev:tick:d-{a['collectorEpoch']}-g{a['lastObsGeneration']}") is None
    w.clock.step(seconds=91)
    assert w.problem() == "last_read_incomplete" and usable(w) == (False, False)


# ================================================================== H4: two whole rounds, each with its own receipts
def started(w):
    for n in range(3):
        own(w, w.fal.request(w.clock() + n * DAY + timedelta(seconds=10)))
    w.clock.step(days=4)
    w.caught_up()
    w.minutes(2)
    assert usable(w) == (True, True)


@pytest.mark.parametrize("sealed", [False, True])
@pytest.mark.parametrize("feed", ["req", "bill", "tag"])
@pytest.mark.parametrize("which", [0, 1])
def test_h4_without_one_whole_round_it_is_not_ready_although_the_other_is_whole(w, which, feed, sealed):
    started(w)
    names = json.loads(w.cov(feed)["start"])
    assert len(names) == 2
    if not sealed:
        for name in names:
            w.table.rows[(PK, name)].update(seal="", skip="[]")
    assert usable(w) == (True, True)
    n = int(w.row(names[which])["n"])
    for key in rows(w, f"covpiece:{feed}:r{n:06d}:"):
        del w.table.rows[key]
    other = names[1 - which]
    assert w.ledger._round_pieces(w.acct(), feed, other, again=True)      # one unbroken chain is still there
    assert w.problem() == "start_unproven" and usable(w) == (False, False)
    w.minutes(8)
    assert w.problem() == "start_unproven"                                # and later rounds do not take its place


@pytest.mark.parametrize("what", ["one piece", "one changed piece", "the round's own row", "a run that did not end"])
def test_h4_a_round_with_a_hole_is_no_round(w, what):
    started(w)
    name = json.loads(w.cov("req")["start"])[0]
    row = w.table.rows[(PK, name)]
    key = rows(w, f"covpiece:req:r{int(row['n']):06d}:")[0]
    if what == "one piece":
        del w.table.rows[key]
    elif what == "one changed piece":
        w.table.rows[key]["digest"] = "0" * 64
    elif what == "the round's own row":
        del w.table.rows[(PK, name)]
    else:
        epoch, gen, _ = w.table.rows[key]["run"].split("-")
        del w.table.rows[(PK, f"ev:tick:d-{epoch}-g{gen}")]
    assert usable(w)[1] is False and (what == "a run that did not end" or w.problem() == "start_unproven")      # Resume looks every run up again


def test_h4_the_same_claims_twice_are_not_two_rounds(w):
    started(w)
    names = json.loads(w.cov("req")["start"])
    w.table.rows[(PK, "cov:req")]["start"] = json.dumps([names[0], names[0]])
    assert w.problem() == "start_unproven" and usable(w) == (False, False)


@pytest.mark.parametrize("which", [0, 1])
@pytest.mark.parametrize("when", ["right after", "long after"])
def test_h4_a_dispute_without_one_of_its_two_receipts_is_open_again(w, which, when):
    one, two = two_disputes(w)
    for f in (one, two):
        read(w, [f], **moment(f)), read(w, [f], **moment(f))
    assert not issues(w)
    if when == "long after":
        for _ in range(3):
            assert read(w, [one, two])["state"] == "complete"
        assert issues(w, "resolved")[0]["final"] is True
    (row,) = issues(w, "resolved")
    piece = json.loads(row["runs"])[which]
    kept = w.table.rows.pop((PK, piece))
    assert len(issues(w)) == 1 and w.problem() == "contradicted" and usable(w) == (False, False)
    w.table.rows[(PK, piece)] = kept
    assert not issues(w)
    kept["digest"] = "0" * 64                                             # there, but no longer what was written
    assert len(issues(w)) == 1


# ================================================================== H5: no time and no ID alone
@pytest.mark.parametrize("kind", ["tag", "reqterm"])
@pytest.mark.parametrize("recorded, lost", [("before", False), ("after", True), ("unknown", True)])
def test_h5_a_time_that_fal_gave_excuses_nothing(w, kind, recorded, lost):
    """Fal says that it was before the baseline. Only our own record of it from before the baseline says that it is older."""
    at, rid = L._utc(w.acct()["baselineAt"]), str(uuid.uuid4())
    when = {"before": (at - timedelta(minutes=5)).isoformat(), "after": (at + timedelta(minutes=5)).isoformat(), "unknown": ""}[recorded]
    fields = {"tag": dict(RowKey="ev:tag:vr-x:" + rid, token="vr-x", timestamp=(at - HOUR).isoformat()), "reqterm": dict(RowKey="ev:reqterm:t-" + rid, ended_at=(at - HOUR).isoformat(), status_code=200)}[kind]
    w.table.create_entity({"PartitionKey": PK, "request_id": rid, "endpoint_id": base.ENDPOINT, "accountFp": base.ACCOUNT, "env": base.ENV, "committedAt": when, **fields})
    w.clock.step(minutes=10)
    assert bool(w.ledger._history_lost(w.acct())) is lost
    w.minutes(3)
    assert (w.problem() == "history_missing") is lost


SENT = {"endpoint": "x/y", "time": None, "item": "item:else:000", "attempt": "attempt:old:000:02", "tag": "vr-else", "no bind": None}


@pytest.mark.parametrize("differs", [None, *SENT])
def test_h5_a_known_send_has_to_be_what_fal_shows_and_not_only_the_same_id(w, differs):
    w.minutes()
    at = w.clock() + timedelta(seconds=5)
    rid = own(w, w.fal.request(at))
    w.table.create_entity({"PartitionKey": PK, "RowKey": "attempt:old:000:01", "item": "item:old:000", "requestId": rid, "tagToken": "vr-mine", "sendingAt": at.isoformat(), "state": "submitted"})
    req = ("req", [L._fact_time(at), rid, rid, base.ENDPOINT, "", ""])
    tag = ("tag", [L._fact_time(at), "tag-" + "a" * 40, rid, base.ENDPOINT, "vr-mine", ""])
    bind = w.table.rows[(PK, "reqbind:" + rid)]
    if differs == "endpoint":
        req[1][3] = "x/y"
    elif differs == "time":
        req[1][0] = L._fact_time(at - timedelta(minutes=11))
    elif differs in ("item", "attempt"):
        bind[differs] = SENT[differs]
    elif differs == "tag":
        tag[1][4] = "vr-else"
    elif differs == "no bind":
        del w.table.rows[(PK, "reqbind:" + rid)]
    w.clock.step(hours=1)
    lost = w.ledger._history_lost(w.acct(), [req, tag])
    assert lost == ([] if differs is None else ["send:" + rid])
    assert w.ledger._history_lost(w.acct(), [tag]) == ["req:" + rid]


def test_h2_a_busy_day_that_is_read_again_opens_no_gap(w):
    """It was read before, so the piece is cut to what fits. Only an unexpected size is an open gap."""
    start_ = w.clock() + timedelta(seconds=10)
    for i in range(450):
        rid = own(w, w.fal.request(start_ + i * timedelta(seconds=20)))
        w.fal.bill(rid, start_ + i * timedelta(seconds=20), nano=5)
    w.clock.step(days=4)
    w.caught_up(200)
    w.minutes(2)
    assert usable(w) == (True, True)
    was, rounds = rows(w, "covhole:"), len(rows(w, "covround:"))
    for _ in range(3):
        w.clock.step(hours=26)
        w.minutes(40)
    assert len(rows(w, "covround:")) > rounds and [k for k in rows(w, "covhole:") if k not in was and "read_failed" in k[1]] == [] and w.problem() is None


def test_the_fullest_command_fits_into_one_transaction(w, monkeypatch):
    """A full part that also closes a round, every kind of gap and a dispute, and compares the history."""
    w.clock.step(minutes=10)
    facts = made(w, 42)
    another = facts[0]
    w.minutes(1)
    w.table.rows.pop((PK, "covhistory"))
    send(w, [another]), read(w, [])                                       # a dispute
    read(w, [another], kind="check", end=w.clock())
    send(w, [another], part=1, parts=2, digest="0" * 64)                  # and every kind of gap of this list
    send(w, [], kind="failed", start=w.clock() - timedelta(minutes=2))
    send(w, [another], scope=L.coverage_scope(["x/y"]))
    w.table.rows[(PK, "cov:req")].update(need=1, needRun="", history="read")
    sizes, finish = [], w.ledger._finish
    monkeypatch.setattr(w.ledger, "_finish", lambda acct, ops, **kw: (sizes.append(len(ops) + 1), finish(acct, ops, **kw))[1])      # and the account
    w.clock.step(minutes=1)
    another_run(w)
    for feed in ("bill", "tag"):
        send(w, [], feed=feed)
    gaps = len(w.ledger._holes(w.acct(), "req"))
    assert send(w, facts)["state"] == "complete" and gaps >= 3 and not issues(w)
    assert not w.ledger._holes(w.acct(), "req") and 90 <= max(sizes) <= 100
