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
from r53_synthetic import OWNER_H, PROJECT
from test_r54_part3 import make, studio  # noqa: F401
import finishing_job_main as job
import film_versions as fv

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


def test_whether_an_api_without_the_bin_may_come_back(st):
    """Review V12, round 3, HIGH 4: an empty bin is not enough. The plans that hold clips count too, and the table must be the right one."""
    if "film_segments" not in sys.modules and not (Path(job.__file__).parent / "film_segments.py").exists():
        pytest.skip("5.4.4 has no bin")
    import film_segments as seg
    assert ask("bin")[1] == 1                                                                # a table without this project's own row proves nothing
    store, rows = fv.Store(st.table), seg.Bin(st.table)
    store.stop(PROJECT)
    got, code = ask("bin")
    assert code == 0 and (got["active"], got["binned"], got["empty"], got["plans"]) == (False, 0, True, []), got
    none = ask("holds", "money")[0]
    assert none["over"] is True and none["plansSha256"] == got["plansSha256"]
    quote, plan = "00000000-0000-4000-8000-000000000003", "00000000-0000-4000-8000-00000000000d"
    clip = {"blobKey": "k", "blobEtag": "e", "bindId": "b", "sizeBytes": 1, "sha256": "0" * 64}
    rows.put(PROJECT, "o", quote, 1, clip)
    got, code = ask("bin")
    assert code == 0 and (got["active"], got["binned"], got["empty"]) == (True, 1, False)
    rows.back(PROJECT, "o", quote, 1)
    slot = SimpleNamespace(quote_id=quote, position=1, bind_id="b", blob_etag="e", size_bytes=1, sha256="0" * 64)
    rows.reserve(PROJECT, "o", slot, plan, st.s.clock().isoformat())
    got, code = ask("bin")
    assert code == 0 and got["empty"] is True and got["plans"] == [plan]
    held, code = ask("holds", "money", plan)
    assert code == 0 and (held["unknown"], held["over"]) == (1, False) and held["plansSha256"] == got["plansSha256"]      # on its way, perhaps: no
    assert ask("holds", "money")[0]["plansSha256"] != got["plansSha256"]                                       # a shorter list does not fit
    from fal_capacity_ledger import ROLE_API
    from ledger_studio import close_if_never_approved
    assert close_if_never_approved(st.s.client(ROLE_API), plan) is True
    held, code = ask("holds", "money", plan)
    assert code == 0 and (held["closed"], held["over"]) == (1, True)
    del st.table.rows[(seg.PARTITION, seg.LIBRARY)]
    assert ask("bin")[1] == 1                                                                # marks without the lasting row


def test_a_plan_at_work_or_a_wrong_list_is_no_way_back(st, monkeypatch):
    """The first film's own plan: approved and at work, and one that is finished."""
    if not (Path(job.__file__).parent / "film_segments.py").exists():
        pytest.skip("5.4.4 has no bin")
    fv.Store(st.table).stop(PROJECT)
    monkeypatch.setenv("STUDIO_VERSIONS_TABLE", "synthetic")
    q = st.s.redo(st.quote_id, {2: "synthetic again"}).json()
    assert st.s.build(q, st.s.preview(q).json()).status_code == 200
    got, code = ask("holds", "money", q["quote_id"])
    assert code == 0 and (got["open"], got["over"]) == (1, False)
    got, code = ask("holds", "money", st.quote_id)
    assert code == 0 and (got["complete"], got["over"]) == (1, True)
    with monkeypatch.context() as m:
        m.setattr(ledger_identity, "connect", lambda env: st.s.client(ROLE_ADOPT_LONG))               # the clip job's own identity
        files, code = ask("holds", "files", q["quote_id"], st.quote_id)
        assert code == 0 and files["joined"] == 1 and files["plansSha256"] == ask("holds", "files", st.quote_id, q["quote_id"])[0]["plansSha256"]
        assert ask("holds", "money", st.quote_id, "00000000-0000-4000-8000-00000000000d")[0]["over"] is False
    assert ask("holds", "files", st.quote_id)[1] == 1                                          # settlement may not read a receipt: no answer, never a zero
    assert ask("holds", "both", st.quote_id)[1] == 1
    for wrong in (["x"], [st.quote_id, st.quote_id], [st.quote_id.upper() + "A"]):
        got, code = ask("holds", "money", *wrong)
        assert code == 1 and "over" not in got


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


@pytest.mark.parametrize("change,good", [({}, True), *(({"back": {k: False}}, False) for k in FACTS), *(({"back": {k: None}}, False) for k in FACTS), ({"problem": "gap"}, False), ({"held": [{"row": "x"}]}, False), ({"moves": 1}, False), ({"kind": "refused"}, False)])
def test_the_lasting_record_is_switched_off_only_when_every_fact_is_proven(monkeypatch, change, good):
    """The writer's answer as Lane 2 names it in its plan, section 4. Anything missing, open, unclear or moving is a no."""
    n = []

    def read(kind):
        n.append(kind)
        facts = {**dict.fromkeys(FACTS, True), **change.get("back", {})}
        back = {k: v for k, v in {"ok": all(facts.values()), **facts}.items() if v is not None}
        held = change.get("held", []) + [{"row": str(i)} for i in range(change.get("moves", 0) * len(n))]
        return SimpleNamespace(kind=change.get("kind", "committed"), result={"problem": change.get("problem"), "held": held, "back": back})
    monkeypatch.setattr(ledger_identity, "connect", lambda env: SimpleNamespace(read=read))
    got, code = ask("coverage")
    assert (got["pass"], code) == (good, 0 if good else 1) and set(n) == {"coverage"}
