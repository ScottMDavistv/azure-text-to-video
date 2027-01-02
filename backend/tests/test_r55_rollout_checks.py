"""Release 5.5 (R213 to R219, offline): the three reading checks of the rollout, run against the real writer, job and API.

The same file also runs against the 5.4.4 programs (``R55_CHECKS`` names the folder of the checks): during the rollout both are there."""
import io
import json
import os
import runpy
import sys
import urllib.request
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import ledger_identity
from fal_capacity_ledger import ROLE_ADOPT_LONG, ROLE_SETTLE
from r53_synthetic import OWNER_H, PROJECT, VERSIONS_TABLE
from test_r54_part3 import make, studio  # noqa: F401
import finishing_job_main as job
import film_versions as fv

TABLE = VERSIONS_TABLE["STUDIO_VERSIONS_TABLE_ID"]
CHECKS = Path(os.environ.get("R55_CHECKS") or Path(__file__).resolve().parents[2] / "deploy/r55/checks")


def ask(name, *args):
    """The check's one line and its exit code."""
    out, was = io.StringIO(), sys.argv
    sys.argv = ["-c", *args]
    try:
        with redirect_stdout(out), pytest.raises(SystemExit) as end:
            runpy.run_path(str(CHECKS / f"{name}.py"), run_name="__main__")
    finally:
        sys.argv = was
    lines = [x for x in out.getvalue().splitlines() if x.startswith("R55CHECK ")]
    assert len(lines) == 1
    return json.loads(lines[0][9:]), end.value.code


@pytest.fixture
def st(studio, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ledger_identity, "connect", lambda env: studio.s.client(ROLE_SETTLE))
    monkeypatch.setattr(job, "_production", lambda env: (studio.queue, fv.Store(studio.table), {}))
    monkeypatch.setenv("STUDIO_REFERENCE_CONTAINER", "https://synthetic.blob.core.windows.net/references")
    monkeypatch.setenv("AZURE_CLIENT_ID", "00000000-0000-4000-8000-000000000001")
    monkeypatch.setattr(type(studio.queue), "get_queue_properties", lambda me: SimpleNamespace(approximate_message_count=len(me.rows)), raising=False)
    monkeypatch.setattr("time.sleep", lambda s: None)
    studio.table.account_name, studio.table.table_name = VERSIONS_TABLE["STUDIO_VERSIONS_TABLE_ACCOUNT"], VERSIONS_TABLE["STUDIO_VERSIONS_TABLE"]
    return studio


def test_the_ledger_is_read_and_nothing_in_it_moves(st):
    before = repr(st.s.w.table.rows)
    got, code = ask("ledger")
    assert code == 0 and got["pass"] is True and got["plan"] == "none" and got["activation"].split()[1] == "active"
    assert got["admissionStopped"] is False and type(got["stopVersion"]) is int and len(got["activationSha256"]) == 64 and got["exposureNano"] == "0"
    assert ask("ledger")[0] == got and repr(st.s.w.table.rows) == before


def test_a_ledger_that_does_not_answer_is_no_pass(st, monkeypatch):
    def gone(env):
        raise RuntimeError("https://private.example/secret")
    monkeypatch.setattr(ledger_identity, "connect", gone)
    got, code = ask("ledger")
    assert code == 1 and got["pass"] is False and got["error"] == "RuntimeError" and "private" not in json.dumps(got)


def test_the_services_are_read_stopped_empty_and_at_work(st):
    got, code = ask("services")
    assert code == 0 and (got["stopped"], got["waiting"], got["running"], got["messages"], got["reserved"]) == (False, 0, 0, 0, 0)
    st.made()
    rows, messages = dict(st.table.rows), [dict(m) for m in st.queue.rows]
    got, _ = ask("services")
    assert got["waiting"] == 1 and got["messages"] == 1 and got["reserved"] > 0 and got["stopped"] is False
    assert st.table.rows == rows and [dict(m) for m in st.queue.rows] == messages          # only looked
    stops = got["stops"]
    assert st.s.api.post(st.url("film-services/stop"), headers=OWNER_H).status_code == 200
    got, _ = ask("services")
    assert got["stopped"] is True and got["stops"] == stops + 1


def test_settings_that_are_not_whole_are_no_pass(st, monkeypatch):
    monkeypatch.setenv("STUDIO_FINISHING_QUEUE", "")
    assert ask("services")[1] == 1


def test_the_api_answers_a_stranger_as_the_plan_expects(st, monkeypatch):
    class Answer:
        def __init__(self, r):
            self.status, self.code, self.raw = r.status_code, r.status_code, r.content

        def read(self, n):
            return self.raw[:n]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class Opener:
        def open(self, req, timeout):
            server, path = req.full_url.split("://", 1)[1].split("/", 1)
            if server == "writer.example":
                return Answer(st.s.writer.get("/" + path))
            r = st.s.api.request(req.get_method(), "/" + path, headers=dict(req.header_items()))
            return Answer(r)
    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: Opener())
    st.s.clock.t += timedelta(seconds=1)
    got, code = ask("api", "https://api.example", "https://writer.example", PROJECT)
    assert code == 0 and got["health"] == 200 and got["writer"]["ok"] is True and got["writer"]["protocol"] == 3
    shut = {k: got[k] for k in ("setup", "setupStop", "builds", "build", "redo", "prompts", "versionsMine", "export")}
    assert {v.split()[0] for v in shut.values()} == {"401"}, got
    assert got["versionsOther"] == "404 versions_off"
    new = hasattr(__import__("film_version_routes"), "film_segments")
    assert got["segments"] == ("404 segments_off" if new else "404 -")


def reasons(bin_, money, files, table=TABLE):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/rollout"))
    try:
        from clips_way_back import reasons as of
    finally:
        sys.path.pop(0)
    return of(table, bin_, money, files)


def files_of(st, monkeypatch, *plans):
    """The same text in the clip job, with that job's own identity: settlement may not read a receipt."""
    with monkeypatch.context() as m:
        m.setattr(ledger_identity, "connect", lambda env: st.s.client(ROLE_ADOPT_LONG))
        got, code = ask("holds", "files", *plans)
    assert code == 0, got
    return got


def both_stops(st):
    """As right before a way back: nothing may be approved or sent."""
    st.s.w.table.rows[next(k for k in st.s.w.table.rows if k[1] == "account")].update(admissionStopped=True, dispatchStopped=True)


def test_whether_an_api_without_the_bin_may_come_back(st, monkeypatch):
    """Review V12, rounds 3 and 4, HIGH 4: an empty bin is not enough. The plans that hold clips count too, and the table must be the approved one."""
    if "film_segments" not in sys.modules and not (Path(job.__file__).parent / "film_segments.py").exists():
        pytest.skip("5.4.4 has no bin")
    import film_segments as seg
    store, rows = fv.Store(st.table), seg.Bin(st.table)
    store.stop(PROJECT)
    both_stops(st)
    got, code = ask("bin", TABLE)
    assert code == 0 and (got["active"], got["binned"], got["empty"], got["plans"], got["table"]) == (False, 0, True, [], TABLE), got
    none = ask("holds", "money")[0]
    assert none["idle"] is True and none["plansSha256"] == got["plansSha256"]
    assert reasons(got, none, files_of(st, monkeypatch)) == []                                  # empty, settled and the right table: nothing is missing
    # a table with this project's own row that is not the approved one, a name that is not whole, none at all
    for wrong in ([TABLE + "Old"], [TABLE.replace("Accounts/synthetic", "Accounts/another")], ["FilmVersions"], [""], []):
        assert ask("bin", *wrong)[1] == 1
    assert reasons(got, none, files_of(st, monkeypatch), table=TABLE + "Old") == ["bin: not the approved table"]
    budget = ("film-versions-v1", "budget:" + PROJECT)
    kept = st.table.rows.pop(budget)
    assert ask("bin", TABLE)[1] == 1                                                            # and one without this project's own row
    st.table.rows[budget] = kept
    quote, plan = "00000000-0000-4000-8000-000000000003", "00000000-0000-4000-8000-00000000000d"
    clip = {"blobKey": "k", "blobEtag": "e", "bindId": "b", "sizeBytes": 1, "sha256": "0" * 64}
    rows.put(PROJECT, "o", quote, 1, clip)
    got, code = ask("bin", TABLE)
    assert code == 0 and (got["active"], got["binned"], got["empty"]) == (True, 1, False)
    assert reasons(got, none, files_of(st, monkeypatch)) == ["bin: a clip is in the bin"]
    rows.back(PROJECT, "o", quote, 1)
    slot = SimpleNamespace(quote_id=quote, position=1, bind_id="b", blob_etag="e", size_bytes=1, sha256="0" * 64)
    rows.reserve(PROJECT, "o", slot, plan, st.s.clock().isoformat())
    got, code = ask("bin", TABLE)
    assert code == 0 and got["empty"] is True and got["plans"] == [plan]
    held, code = ask("holds", "money", plan)
    assert code == 0 and held["unknown"] == [plan] and held["plansSha256"] == got["plansSha256"]
    assert reasons(got, held, files_of(st, monkeypatch, plan)) == ["money: a plan could still be approved"]                 # on its way, perhaps: no
    assert reasons(got, none, files_of(st, monkeypatch)) == ["the three checks were not asked about the same plans", "money: not every plan is in exactly one list"]      # a shorter list does not fit
    from fal_capacity_ledger import ROLE_API
    from ledger_studio import close_if_never_approved
    assert close_if_never_approved(st.s.client(ROLE_API), plan) is True
    held, code = ask("holds", "money", plan)
    assert code == 0 and held["closed"] == [plan] and reasons(got, held, files_of(st, monkeypatch, plan)) == []
    del st.table.rows[(seg.PARTITION, seg.LIBRARY)]
    assert ask("bin", TABLE)[1] == 1                                                            # marks without the lasting row


def test_cancelled_work_that_is_not_settled_is_no_way_back(st, monkeypatch):
    """Review V12a, HIGH 4: a plan that is cancelled after its approval may still have paid shots and held money."""
    if not (Path(job.__file__).parent / "film_segments.py").exists():
        pytest.skip("5.4.4 has no bin")
    from fal_capacity_ledger import ROLE_API
    fv.Store(st.table).stop(PROJECT)
    q = st.s.redo(st.quote_id, {2: "synthetic again"}).json()
    assert st.s.build(q, st.s.preview(q).json()).status_code == 200
    plan, bin_ = q["quote_id"], lambda *p: {"check": "bin", "pass": True, "table": TABLE, "binned": 0, "empty": True, "plans": sorted(p), "plansSha256": ask("holds", "money", *p)[0]["plansSha256"]}
    got, code = ask("holds", "money", plan)
    assert code == 0 and got["open"] == [plan] and got["idle"] is False
    assert reasons(bin_(plan), got, files_of(st, monkeypatch, plan)) == ["money: a plan is at work", "money: the ledger is not stopped and settled"]
    from ledger_studio import cancel
    cancel(st.s.client(ROLE_API), plan)
    both_stops(st)
    got, code = ask("holds", "money", plan)
    account = next(r for k, r in st.s.w.table.rows.items() if k[1] == "account")
    assert code == 0 and got["closed"] == [plan] and account["exposureNano"] != "0"             # closed for new shots, and its money is still held
    assert got["idle"] is False and reasons(bin_(plan), got, files_of(st, monkeypatch, plan)) == ["money: the ledger is not stopped and settled"]
    settled = {"exposureNano": "0", "lvFence": ""}
    kept = {k: account.get(k) for k in settled}
    account.update(settled)
    assert ask("holds", "money", plan)[0]["idle"] is True
    for change in (kept, {"admissionStopped": False}, {"dispatchStopped": False}, {"unmatchedNano": "5"}):      # each alone is a no
        was = {k: account.get(k) for k in change}
        account.update(change)
        assert ask("holds", "money", plan)[0]["idle"] is False, change
        account.update(was)


def test_the_finished_plans_are_compared_by_name_and_not_by_number(st, monkeypatch):
    if not (Path(job.__file__).parent / "film_segments.py").exists():
        pytest.skip("5.4.4 has no bin")
    both_stops(st)
    money, files = ask("holds", "money", st.quote_id)[0], files_of(st, monkeypatch, st.quote_id)
    assert money["complete"] == [st.quote_id] == files["receipts"]
    bin_ = {"check": "bin", "pass": True, "table": TABLE, "binned": 0, "empty": True, "plans": [st.quote_id], "plansSha256": money["plansSha256"]}
    assert reasons(bin_, money, files) == []
    # as many receipts as finished plans, but another plan's: the two counts would agree
    import hashlib
    a, b = st.quote_id, "00000000-0000-4000-8000-00000000000d"
    both = {"plans": sorted([a, b]), "plansSha256": hashlib.sha256("\n".join(sorted([a, b])).encode()).hexdigest()}
    bin2, m2, f2 = {**bin_, **both}, {**money, "closed": [b], "plansSha256": both["plansSha256"]}, {**files, "receipts": [b], "plansSha256": both["plansSha256"]}
    assert len(m2["complete"]) == len(f2["receipts"]) and reasons(bin2, m2, f2) == ["files: the finished plans are not exactly those with a receipt"]
    assert reasons(bin2, m2, {**f2, "receipts": [a]}) == []
    for wrong in ({**m2, "closed": []}, {**m2, "closed": [a, b]}, {**m2, "pass": False}, {**m2, "what": "files"}, {**m2, "complete": 1}, None):
        assert reasons(bin2, wrong, {**f2, "receipts": [a]})
    assert ask("holds", "files", st.quote_id)[1] == 1                                          # settlement may not read a receipt: no answer, never a zero
    assert ask("holds", "both", st.quote_id)[1] == 1
    for wrong in (["x"], [st.quote_id, st.quote_id], [st.quote_id.upper() + "A"]):
        got, code = ask("holds", "money", *wrong)
        assert code == 1 and "idle" not in got


def test_the_comparison_as_a_program(tmp_path):
    import subprocess
    tool = Path(__file__).resolve().parents[2] / "tools/rollout/clips_way_back.py"
    empty = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    lines = {"bin": {"check": "bin", "pass": True, "table": TABLE, "binned": 0, "empty": True, "plans": [], "plansSha256": empty},
             "money": {"check": "holds", "what": "money", "pass": True, "closed": [], "complete": [], "open": [], "unknown": [], "idle": True, "plansSha256": empty},
             "files": {"check": "holds", "what": "files", "pass": True, "receipts": [], "plansSha256": empty}}
    for k, v in lines.items():
        (tmp_path / k).write_text(json.dumps(v))
    run = lambda *a: subprocess.run([sys.executable, str(tool), *a], capture_output=True, text=True)      # noqa: E731
    paths = [str(tmp_path / k) for k in ("bin", "money", "files")]
    good = run(TABLE, *paths)
    assert good.returncode == 0 and json.loads(good.stdout) == {"proven": True, "missing": []}
    assert run(TABLE + "Old", *paths).returncode == 1 and run(TABLE, *paths[:2], str(tmp_path / "none")).returncode == 1 and run(TABLE).returncode == 2


def test_the_content_checks_settings_are_tried_with_one_harmless_sentence(st, monkeypatch):
    if not hasattr(__import__("content_safety") if (Path(job.__file__).parent / "content_safety.py").exists() else None, "Store"):
        pytest.skip("5.4.4 has no content check")
    import content_safety as cs
    import finishing_services as fs
    monkeypatch.setattr(ledger_identity, "managed_identity_credential", lambda *a: SimpleNamespace(get_token=lambda s: SimpleNamespace(token="t")))
    asked, level = [], [0]

    def post(url, **k):
        asked.append(json.loads(k["body"])["text"])
        return 200, json.dumps({"categoriesAnalysis": [{"category": c, "severity": level[0]} for c in cs.CATEGORIES]}).encode()
    monkeypatch.setattr(fs, "post_once", post)
    assert ask("safety")[1] == 1 and not asked                                            # off, or half set: nobody is asked
    day = "2026-12-01T00:00:00+00:00"
    for k, v in {"STUDIO_CONTENT_SAFETY": "1", "STUDIO_SAFETY_SINCE": day, "STUDIO_SAFETY_HOST": "https://synthetic.cognitiveservices.azure.com", "STUDIO_SAFETY_TEXT_MICRO_PER_THOUSAND": "380000",
                 "STUDIO_SAFETY_IMAGE_MICRO_PER_THOUSAND": "750000", "STUDIO_SAFETY_SOUND_MICRO_PER_HOUR": "1000000", "STUDIO_SAFETY_DAILY_MICRO": "3000000", "STUDIO_SAFETY_PRICES_READ": "2026-12-01"}.items():
        monkeypatch.setenv(k, v)
    rows = dict(st.table.rows)
    got, code = ask("safety")
    assert code == 0 and (got["since"], got["kept"], got["daily"], got["harmless"]) == (day, "not yet", 3_000_000, "passed") and len(asked) == 1 and st.table.rows == rows
    level[0] = 6
    assert ask("safety")[1] == 1                                                          # a harmless sentence refused: something is wrong
    level[0] = 0
    cs.Store(st.table).cutover(cs.since(os.environ))
    assert ask("safety")[1] == 0
    monkeypatch.setenv("STUDIO_SAFETY_SINCE", "2026-12-02T00:00:00+00:00")
    assert ask("safety")[0]["keptOk"] is False                                            # another date than the one that was kept
    monkeypatch.setenv("STUDIO_SAFETY_SINCE", "2999-01-01T00:00:00+00:00")
    assert ask("safety")[0]["sinceOk"] is False                                           # videos finished until then would escape the check


FACTS = ("fits", "sameRequests", "sameBills", "booked", "tagsKnown", "nothingOpen", "explained", "idle")


@pytest.mark.parametrize("change,good", [({}, True), *(({"back": {k: False}}, False) for k in FACTS), *(({"back": {k: None}}, False) for k in FACTS), ({"problem": "gap"}, False), ({"open": 1}, False), ({"open": 21}, False), ({"open": None}, False), ({"open": "0"}, False), ({"open": True}, False), ({"moves": 1}, False), ({"kind": "refused"}, False)])
def test_the_lasting_record_is_switched_off_only_when_every_fact_is_proven(monkeypatch, change, good):
    """The writer's answer as Lane 2 names it in its plan, section 4. Anything missing, open, unclear or moving is a no."""
    n = []

    def read(kind):
        n.append(kind)
        facts = {**dict.fromkeys(FACTS, True), **change.get("back", {})}
        facts["open"] = change.get("open", 0)
        if "moves" in change:
            facts["open"] = len(n)
        back = {k: v for k, v in {"ok": all(v for k, v in facts.items() if k != "open"), **facts}.items() if v is not None}
        return SimpleNamespace(kind=change.get("kind", "committed"), result={"problem": change.get("problem"), "residual": "e" * 64, "held": [], "back": back})     # ``held`` may be short; it is not asked
    monkeypatch.setattr(ledger_identity, "connect", lambda env: SimpleNamespace(read=read))
    waits = []
    monkeypatch.setattr("time.sleep", waits.append)
    got, code = ask("coverage")
    assert (got["pass"], code) == (good, 0 if good else 1) and set(n) == {"coverage"}
    asked_again = not good and "kind" not in change and type(change.get("open", 0)) is int      # no answer, or one without its number, is no answer
    assert waits == ([20, 20, 20] if asked_again else [])
    assert not good or got["residual"] == "e" * 64                                        # ADMIN can read the exact value that he may accept


@pytest.mark.parametrize("words", [(), ("deciding",)])
def test_an_open_row_that_is_gone_after_some_seconds_is_no_reason_to_stop(monkeypatch, words):
    """The reader sends a long list in parts: for that time the ledger shows one open row. Twenty seconds later it is over."""
    at, waits = [0], []
    monkeypatch.setattr("time.sleep", lambda s: (waits.append(s), at.__setitem__(0, at[0] + 1)))

    def connect(until):
        def read(kind):
            busy = at[0] < until
            return SimpleNamespace(kind="committed", result={"problem": "unfinished" if busy else None, "residual": "e" * 64,
                                                             "back": {**dict.fromkeys((*FACTS, "ok"), not busy), "open": int(busy)}})
        return lambda env: SimpleNamespace(read=read)
    monkeypatch.setattr(ledger_identity, "connect", connect(2))
    assert ask("coverage", *words)[1] == 0 and waits == [20, 20]
    at[0] = 0
    monkeypatch.setattr(ledger_identity, "connect", connect(99))
    got, code = ask("coverage", *words)
    assert code == 1 and got["open"] == 1 and got["problem"] == "unfinished" and waits[2:] == [20, 20, 20]


@pytest.mark.parametrize("problem,open_,good", [(None, 0, True), ("residual_undecided", 0, True), ("aged_out", 0, False), ("read_failed", 1, False), (None, 1, False), ("residual_undecided", 1, False)])
def test_the_word_deciding_lets_only_the_late_bills_wait(monkeypatch, problem, open_, good):
    """After plan 7, and also with more than 200 requests, where the ledger names no fact of the comparison at all."""
    monkeypatch.setattr("time.sleep", lambda s: None)
    answer = SimpleNamespace(kind="committed", result={"problem": problem, "residual": "e" * 64, "back": {"ok": False, "fits": False, "open": open_}})
    monkeypatch.setattr(ledger_identity, "connect", lambda env: SimpleNamespace(read=lambda kind: answer))
    got, code = ask("coverage", "deciding")
    assert (code == 0) is got["pass"] is good and got["residual"] == "e" * 64 and "sameRequests" not in got
    assert ask("coverage")[1] == 1
