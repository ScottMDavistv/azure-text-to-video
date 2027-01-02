"""Release 5.5 (R246, offline): the two plans that switch the lasting Fal record on, and the way back from the first of them. None of them may
be sealed before WorkSpace has passed R246. They lie apart from ``plans/``, because they are not part of the approved order yet."""
import json
import re
import shutil

import pytest

import test_r55_rollout as base
from test_r184_ledger_client import svc  # noqa: F401
from test_r55_rollout import page  # noqa: F401
from test_r55_rollout_plans import BACK, ROOT, sealed, sp, values
from test_r55_rollout_rehearsal import Real

R55 = ROOT / "deploy/r55"
SIX, SEVEN, HOME = R55 / "r246/6-fal-record.json", R55 / "r246/7-fal-record-decides.json", R55 / "back/r246-record.json"
EIGHT = R55 / "r246/8-late-bills.json"
TWO = R55 / "plans/2-ledger-and-jobs.json"
read = lambda p: json.loads(p.read_text())  # noqa: E731
steps = lambda p: {s["id"]: s for g in read(p)["stages"] for s in g["steps"]}  # noqa: E731
BEFORE = {SIX: {}, SEVEN: {"writer": "record", "reader": "both"}, HOME: {"writer": "record", "reader": "both"}, EIGHT: {"writer": "enforce", "reader": "only"}}        # how LEDGER_COVERAGE is when each begins


@pytest.mark.parametrize("path", [SIX, SEVEN, EIGHT], ids=lambda p: p.stem)
def test_neither_plan_can_be_sealed_before_r246_has_passed(path, tmp_path, capsys):
    for n in ("v.json", "s.json"):
        (tmp_path / n).write_text("{}")
    assert sp.main([str(path), str(tmp_path / "v.json"), str(tmp_path / "out.json"), "--start", str(tmp_path / "s.json"), "--receipts", "r"]) == 2
    said = capsys.readouterr().out
    assert "WorkSpace's PASS for R246" in said and "ADMIN's own" in said and not (tmp_path / "out.json").exists()


@pytest.mark.parametrize("path", [SIX, SEVEN], ids=lambda p: p.stem)
def test_they_stand_on_the_same_proofs_as_plan_2_and_change_nothing_but_the_record(path):
    plan, two = read(path), read(TWO)
    for k in ("parts", "guards", "gates", "ledger_probe", "ledger_fresh_seconds"):
        assert plan[k] == two[k], k
    assert {k: v for k, v in plan["probes"].items() if k != "coverage"} == two["probes"]
    assert {**plan["probes"]["coverage"], "keep": []} == read(BACK)["probes"]["coverage"] and plan["probes"]["coverage"]["keep"] == ["residual"]
    assert {(s["part"], *s["env"]) for s in steps(path).values()} == {("writer", "LEDGER_COVERAGE"), ("reader", "LEDGER_COVERAGE")} and not any("image" in s for s in steps(path).values())
    assert [s["part"] for s in steps(path).values()] == ["writer", "reader"]                 # a reader that no longer reads the old list must never stand beside a writer that needs it


def test_first_it_records_then_it_decides_and_each_word_is_the_right_one():
    six, seven = steps(SIX), steps(SEVEN)
    assert [s["env"]["LEDGER_COVERAGE"] for s in (*six.values(), *seven.values())] == ["record", "both", "enforce", "only"]
    assert seven["decides-writer"]["before"] == seven["decides-reader"]["before"] == ["coverage"] and seven["decides-writer"]["probes"] == six["record-reader"]["probes"] == ["coverage"]
    assert read(SIX)["off_at_start"] == {"writer": ["LEDGER_COVERAGE", "LEDGER_COVERAGE_RESIDUAL"], "reader": ["LEDGER_COVERAGE"]} and read(SEVEN)["off_at_start"] == {"writer": ["LEDGER_COVERAGE_RESIDUAL"]}
    for path in (SIX, SEVEN):
        for s in steps(path).values():
            assert "LEDGER_COVERAGE_RESIDUAL" not in s["env"]                                 # ADMIN's decision about late bills is never made by a plan that says nothing of it
            if "watch" in s:
                w = s["watch"]
                assert "reconciliation" not in json.dumps(w) and w["equals"]["record.receipt_valid"] is True and w["runs"] == 3
                assert w["minutes"] <= 90                                                     # one run a minute, and Azure's list ends after about a hundred


def test_each_stands_on_the_receipts_of_what_it_needs():
    for path, name in ((SIX, "2-ledger-and-jobs"), (SEVEN, "6-fal-record"), (HOME, "6-fal-record"), (BACK, "7-fal-record-decides"), (EIGHT, "7-fal-record-decides")):
        plan = read(path)
        v = values(plan)
        assert sealed(plan, v)["built_on"][-1]["name"] == name
        v["BUILT_ON"] = [b for b in v["BUILT_ON"] if b["name"] != name]
        with pytest.raises(sp.NotWhole, match=f"of {name}, and no receipt shows that it is done"):
            sealed(plan, v)


def test_the_way_back_from_the_first_part_is_the_known_one_without_its_first_step():
    known, mine = read(BACK), read(HOME)
    with pytest.raises(sp.NotWhole, match="reader-both is left out"):                         # so the known file cannot be used by leaving that step out
        sealed(known, values(known), leave_out=["reader-both"])
    first = known["stages"].pop(0)
    assert [s["id"] for s in first["steps"]] == ["reader-both"] and known["stages"][0]["steps"][0].pop("needs") == ["reader-both"]
    assert {k: v for k, v in mine.items() if k not in ("name", "release", "after")} == {k: v for k, v in known.items() if k not in ("name", "release", "after")}


def test_the_way_back_from_recording_can_be_sealed_when_plan_6_stopped_in_its_watch():
    """Then no receipt says that the reader's step is done. What is open is still found: by the check before the first change."""
    plan = read(HOME)
    v = values(plan)
    (six,) = [b for b in v["BUILT_ON"] if b["name"] == "6-fal-record"]
    assert list(six["done"]) == ["record-writer"]
    got = sealed(plan, v)
    assert got["stages"][0]["steps"][0]["before"] == ["coverage"] and got["probes"]["coverage"]["equals"]["open"] == 0


def test_the_way_back_from_deciding_needs_plan_7_and_works_also_when_it_stopped_in_its_watch():
    plan = read(BACK)
    v = values(plan)
    (seven,) = [b for b in v["BUILT_ON"] if b["name"] == "7-fal-record-decides"]
    assert list(seven["done"]) == ["decides-writer"] and sealed(plan, v)
    seven["done"].clear()
    with pytest.raises(sp.NotWhole, match="needs step decides-writer of 7-fal-record-decides"):
        sealed(plan, v)


def test_the_late_bills_are_one_step_with_exactly_the_value_that_admin_accepted():
    plan, seven = read(EIGHT), read(SEVEN)
    for k in ("parts", "guards", "gates", "ledger_probe", "ledger_fresh_seconds"):
        assert plan[k] == seven[k], k
    (step,) = steps(EIGHT).values()
    assert step["part"] == "writer" and step["env"] == {"LEDGER_COVERAGE_RESIDUAL": "@@RESIDUAL@@"} and "image" not in step and step["quiet_seconds"] == 300
    before, after = plan["probes"][step["before"][0]], plan["probes"][step["probes"][0]]
    assert before["command"] == after["command"] and before["command"][-1] == "deciding"
    assert before["equals"] == {"pass": True, "open": 0, "residual": "@@RESIDUAL@@"} and after["equals"] == {**before["equals"], "problem": "none"}
    ledger = plan["probes"]["ledger"]["equals"]                                            # what the word leaves out is asked here, before every change
    assert ledger["admissionStopped"] is ledger["dispatchStopped"] is True and ledger["plan"] == "none" and ledger["exposureNano"] == "0"
    v = values(plan)
    v["RESIDUAL"] = "e" * 64
    got = sealed(plan, v)
    assert json.dumps(got["stages"]).count("e" * 64) == 1 and all(got["probes"][k]["equals"]["residual"] == "e" * 64 for k in ("only-late-bills", "nothing-waits"))
    v.pop("RESIDUAL")
    with pytest.raises(sp.NotWhole, match="RESIDUAL has no value"):
        sealed(plan, v)


def test_the_page_names_every_plan_the_order_and_what_a_doubt_means_while_only_recording():
    text = (R55 / "r246/README.md").read_text()
    for p in (SIX, SEVEN, EIGHT, HOME, BACK):
        assert f"{p.name}`" in text, p.name
    assert "the Fal keys, **6, 7**" in text and "both Stops of the ledger stay set" in text and "does not clear a known doubt" in text and "decides-writer" in text


# ------------------------------------------------------------------ what the watches ask, against the real lines of the balance reader
def judged(want, lines):
    """The engine's ``Select-Report`` and ``Test-Report`` in a few lines: '' if this run counts."""
    each = {}
    for name, where in want["lines"].items():
        mine = [x for x in lines if all(x.get(k) == v for k, v in where.items())]
        if len(mine) != 1:
            return f"{len(mine)} lines of {name}"
        each[name] = mine[0]

    def field(path):
        return each[path.split(".")[0]].get(path.split(".")[1])
    for k, v in want["equals"].items():
        if field(k) != v:
            return k
    for group in want["same"]:
        if None in map(field, group) or len({json.dumps(field(k)) for k in group}) != 1:
            return ", ".join(group)
    for k, v in want.get("least", {}).items():
        if type(field(k)) is not int or field(k) < v:
            return k
    return next((k for k in want["keep"] if field(k) is None), "")


OLD_LIST = [(TWO, "reader"), (HOME, "reader-old-list"), (BACK, "reader-both"), (BACK, "reader-old-list")]


def asked(path, step, account):
    return json.loads(json.dumps(steps(path)[step]["watch"]).replace("@@ACCOUNT@@", account))


@pytest.mark.parametrize("path,step", OLD_LIST, ids=lambda x: getattr(x, "stem", x))
def test_a_failed_request_that_fal_never_bills_does_not_stop_a_good_run(path, step, svc, monkeypatch):  # noqa: F811
    """The real reading of Fal's lists and the real run of the balance reader: three requests, one of them failed and never billed."""
    import io
    import uuid
    from datetime import timedelta

    import ledger_evidence_source as les
    import ledger_jobs_main as jobs
    import r184_observability as diag
    from test_r184_capacity_ledger import ENDPOINT, ENV
    from test_r184_ledger_evidence_source import FakePlatform, T0, by_kind, source
    from test_r184_ledger_runners import MemState, ObsSource, _collector, _env
    ids = [str(uuid.uuid4()) for _ in range(3)]
    requests = [dict(request_id=r, endpoint_id=ENDPOINT, sent_at=les._iso(T0 - timedelta(minutes=9)), started_at=les._iso(T0 - timedelta(minutes=9)), ended_at=les._iso(T0 - timedelta(minutes=5)),
                     status_code=500 if n == 2 else 200) for n, r in enumerate(ids)]
    src = source(FakePlatform(requests=requests))
    monkeypatch.setattr(src, "_billed_ids", lambda start, now: ids[:2])
    src.context = {"freezeId": None, "baselineAt": les._iso(T0 - timedelta(hours=1))}
    (recon,) = by_kind(src.rows(1, 6), "recon")
    assert recon["readStatus"] == "read" and (len(json.loads(recon["requestIds"])), len(json.loads(recon["billedIds"]))) == (3, 2)
    w, client = svc

    class Whole(ObsSource):
        status = "read"

        def rows(self, epoch, gen):
            who, now = dict(accountFp=w.ledger.account, env=w.ledger.env), w.clock().isoformat()
            lists = dict(requestIds=recon["requestIds"], billedIds=recon["billedIds"]) if self.status == "read" else dict(requestIds="[]", billedIds="[]")
            return [*super().rows(epoch, gen), dict(kind="quiet", key=f"q-{now}", complete=False, requestCount=0, windowStart=now, windowEnd=now, **who),
                    dict(kind="recon", key=f"r-{epoch}-g{gen}", epoch=epoch, gen=gen, windowStart=now, windowEnd=now, readStatus=self.status, **lists, **who),
                    dict(kind="tick", key=f"d-{epoch}-g{gen}", epoch=epoch, gen=gen, tagsRead=True, tagWindowStart=now, tagWindowEnd=now, **who)]
    lines, state, real = [], MemState(), Whole(w)
    monkeypatch.setattr(diag, "emit", lambda event, **k: lines.append({"event": event, **k}))

    def run():
        lines.clear()
        w.clock.step(minutes=1)
        out = io.StringIO()
        assert jobs.collector_main(env=_env(w), connect=_collector(client), source=real, state=state, out=out) == 0, out.getvalue()
        return [{k: v for k, v in x.items() if k != "event"} for x in lines if x["event"] == "collector_tick"]
    want = asked(path, step, w.ledger.account)
    want["equals"] = {k: w.ledger.env if k.endswith(".environment") else v for k, v in want["equals"].items()}
    assert ENV == w.ledger.env
    got = run()
    (matched,) = [x for x in got if x["stage"] == "reconciliation"]
    assert (matched["requests"], matched["bills"]) == (3, 2) and judged(want, got) == ""
    assert judged({**want, "same": [*want["same"], ["matched.requests", "matched.bills"]]}, got) == "matched.requests, matched.bills"      # what the plans asked before
    real.status = "unread"                                                # a list that was not read whole is still no good run
    assert judged(want, run()) == "matched.read_status"


def test_what_the_two_numbers_meant_is_asked_where_it_is_known():
    """Every bill belongs to a shot: ``unmatchedNano`` in the check before every change. Every request does: the ledger, at each Resume."""
    for path in (TWO, HOME, BACK):
        plan = read(path)
        ledger = plan["probes"][plan["ledger_probe"]]["equals"]
        assert ledger["unmatchedNano"] == "0" and ledger["openConflicts"] == ledger["openBillAnomalies"] == 0
    for path, step in OLD_LIST:
        w = steps(path)[step]["watch"]
        assert w["least"]["matched.requests"] == w["least"]["matched.bills"] == 0 and {"matched.requests", "matched.bills"} <= set(w["keep"])      # both were counted, and both are kept
        assert not any({"matched.requests", "matched.bills"} <= set(g) for g in w["same"])


def test_the_programs_of_r246_know_these_words():
    text = {n: (ROOT / "backend" / n).read_text() for n in ("ledger_writer_main.py", "ledger_jobs_main.py", "fal_capacity_ledger.py")}
    if "LEDGER_COVERAGE" not in text["ledger_writer_main.py"]:
        pytest.skip("R246 is not on this branch yet")
    assert re.search(r'get\("LEDGER_COVERAGE"\) not in \(None, "both", "only"\)', text["ledger_jobs_main.py"])
    assert re.search(r'stage="coverage", epoch=.*generation=.*claim=.*\n?.*receipt_valid=', text["ledger_jobs_main.py"])
    assert all(f'"{k}"' in text["fal_capacity_ledger.py"] for k in ("record", "enforce", "residual", *read(SIX)["probes"]["coverage"]["equals"].keys() - {"pass"}))


# ------------------------------------------------------------------ the real engine against the stand-in for Azure
def stood(tmp_path, page, path):  # noqa: F811
    w = Real(tmp_path, path, page)
    world = w.load()
    for part, word in BEFORE[path].items():
        p = w.plan["parts"][part]
        doc = world["parts"][p["name"]]
        doc["properties"]["template"]["containers"][0]["env"].append({"name": "LEDGER_COVERAGE", "value": word})
        for r in doc.get("revisions", {}).values():
            r["template"] = json.loads(json.dumps(doc["properties"]["template"]))
        p["start"] = base.as_it_is(doc, p, w.plan["subscription"])
    w.save(world)
    return w


def coverage(w):
    return {n: [e["value"] for e in w.load()["parts"][w.plan["parts"][n]["name"]]["properties"]["template"]["containers"][0]["env"] if e["name"] == "LEDGER_COVERAGE"] for n in ("writer", "reader")}


pwsh = pytest.mark.skipif(not shutil.which("pwsh"), reason="needs PowerShell 7")


@pwsh
@pytest.mark.parametrize("path,after", [(SIX, ("record", "both")), (SEVEN, ("enforce", "only")), (HOME, None), (EIGHT, ("enforce", "only"))], ids=lambda x: getattr(x, "stem", ""))
def test_each_runs_from_the_first_read_to_the_receipt(tmp_path, page, path, after):  # noqa: F811
    w = stood(tmp_path, page, path)
    assert w.run("-CheckOnly") == 0 and w.changes == [], w.said[-3000:]
    assert w.run() == 0 and w.receipt["result"] == "PASS", w.said[-3000:]
    assert w.changes == [w.plan["parts"][s["part"]]["name"] for s in steps(path).values()]
    assert coverage(w) == ({"writer": [after[0]], "reader": [after[1]]} if after else {"writer": [], "reader": []})


@pwsh
@pytest.mark.parametrize("path", [SIX, SEVEN], ids=lambda p: p.stem)
@pytest.mark.parametrize("nth", [0, 1])
def test_a_lost_answer_is_looked_up_and_nothing_is_sent_twice(tmp_path, page, path, nth):  # noqa: F811
    w = stood(tmp_path, page, path)
    w.fault("--method patch", "lose", skip=nth)
    assert w.run() == 0 and "Nothing is sent again" in w.said and len(w.changes) == 2, w.said[-3000:]


@pwsh
def test_a_record_that_is_not_whole_yet_does_not_count_and_going_on_finishes_it(tmp_path, page):  # noqa: F811
    """Runs that end well while the first two rounds are not done: the step waits, stops in the end, and -Continue sends nothing again."""
    w = stood(tmp_path, page, SIX)
    w.pace = 0.0002                                                       # the first run has to run out of time, the second one needs all of it
    w.edit(lambda x: [r.update(receipt_valid=False) for r in x["lines"] if r["stage"] == "coverage"])
    assert w.run() == 2 and "3 good runs" in w.receipt["why"] and "does not count: record.receipt_valid" in w.said, w.said[-3000:]
    assert coverage(w) == {"writer": ["record"], "reader": ["both"]} and len(w.changes) == 2
    w.edit(lambda x: [r.update(receipt_valid=True) for r in x["lines"] if r["stage"] == "coverage"])
    w.pace = 0.001
    assert w.go_on() == 0 and w.receipt["result"] == "PASS" and len(w.changes) == 2, w.said[-3000:]


@pwsh
@pytest.mark.parametrize("fact,value", [("tagsKnown", False), ("open", 1), ("problem", "history_missing")])
def test_the_record_never_decides_while_one_fact_is_not_true(tmp_path, page, fact, value):  # noqa: F811
    w = stood(tmp_path, page, SEVEN)
    w.edit(lambda x: x["reports"]["rehearsal-coverage"].update({fact: value}))
    assert w.run() == 2 and "the check coverage" in w.receipt["why"] and w.changes == [] and coverage(w) == {"writer": ["record"], "reader": ["both"]}, w.receipt["why"]


def test_the_check_reads_the_real_ledger_of_r246(monkeypatch):
    """With Lane 2's own ledger, writer and client: good when everything is whole, a no when a Stop is missing or the last read is too old."""
    if "LEDGER_COVERAGE" not in (ROOT / "backend/ledger_writer_main.py").read_text():
        pytest.skip("R246 is not on this branch yet")
    import ledger_identity
    import test_r55_coverage as cover
    from test_r55_coverage_acceptance import PK
    from test_r55_rollout_checks import ask
    w = cover.CoverWorld(monkeypatch)
    w.run.mode = "both"
    w.minutes(8)
    w.table.rows[(PK, "account")].update(admissionStopped=True, dispatchStopped=True)
    monkeypatch.setattr(ledger_identity, "connect", lambda env: w.client(cover.L.ROLE_COLLECT))
    got, code = ask("coverage")
    want = {**read(SIX)["probes"]["coverage"]["equals"]}
    assert code == 0 and {k: got[k] for k in want} == want and re.fullmatch("[0-9a-f]{64}", got["residual"]), got
    w.table.rows[(PK, "account")]["dispatchStopped"] = False
    assert ask("coverage")[1] == 1 and ask("coverage")[0]["idle"] is False
    w.table.rows[(PK, "account")]["dispatchStopped"] = True
    w.clock.step(minutes=11)
    assert ask("coverage")[1] == 1


def test_the_word_deciding_reads_the_real_ledger_after_the_old_list_is_gone(monkeypatch):
    """A baseline of 90 days: only ADMIN's decision is missing. His value, and nothing else, ends the waiting."""
    if "LEDGER_COVERAGE" not in (ROOT / "backend/ledger_writer_main.py").read_text():
        pytest.skip("R246 is not on this branch yet")
    import ledger_identity
    import test_r55_coverage as cover
    from test_r55_rollout_checks import ask
    monkeypatch.setattr("time.sleep", lambda s: None)
    w = cover.CoverWorld(monkeypatch)
    w.minutes(2)
    w.days(90, every=24)
    w.minutes(2)
    w.caught_up(until=("residual_undecided",))
    monkeypatch.setattr(ledger_identity, "connect", lambda env: w.client(cover.L.ROLE_COLLECT))
    assert ask("coverage")[1] == 1                                        # the full check says no: the old list is not read any more
    got, code = ask("coverage", "deciding")
    assert code == 0 and got["problem"] == "residual_undecided" and got["open"] == 0 and re.fullmatch("[0-9a-f]{64}", got["residual"])
    w.ledger.residual_accepted = "accepted"
    assert ask("coverage", "deciding")[0]["problem"] == "residual_undecided"
    w.ledger.residual_accepted = got["residual"]
    assert ask("coverage", "deciding") == ({**got, "problem": "none"}, 0)
    w.fal.broken.add("req")
    w.minutes(2)
    got, code = ask("coverage", "deciding")
    assert code == 1 and got["open"] > 0
