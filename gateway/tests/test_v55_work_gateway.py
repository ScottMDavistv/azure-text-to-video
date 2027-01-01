"""R242: the jobs and their lasting IDs through the real gateway; off by default."""
import pytest

from test_durable_owner_gateway import JOB, PROJECT
from test_r53_build_status_gateway import ON, T, get

LIST, ONE = f"/projects/{PROJECT}/work", f"/projects/{PROJECT}/work/{JOB}"
ROW = {"work_id": JOB, "kind": "render", "video_id": JOB, "state": "done", "approved_at": T, "ended_at": None, "max_nano": "5"}
STEP = {"position": 1, "tries": 1, "sendings": 1, "requests": ["a1b2c3"], "state": "settled", "held_nano": "0", "booked_nano": "5", "billed_nano": "3"}
ALL = {"project_id": PROJECT, "as_of": T, "work": [ROW], "complete": True}
DOC = {"project_id": PROJECT, "as_of": T, **ROW, "plan": "a" * 64, "tries": 1, "results": 1, "once": "once", "counted": "sendings", "calls": 1, "held_nano": "0", "booked_nano": "5",
       "billed_nano": "3", "steps": [STEP]}
SWITCH = {**ON, "STUDIO_ENABLE_WORK_IDS": "true"}


def test_relayed_only_with_the_switch():
    for path, doc in ((LIST, ALL), (ONE, DOC), (ONE, {**DOC, "kind": "voice", "once": "unknown", "counted": "runs", "calls": None, "billed_nano": None, "steps": []})):
        got, up = get(path, doc, SWITCH)
        assert got == (200, doc) and up.requests[0][:2] == ("GET", path)
        for env in (ON, {**SWITCH, "STUDIO_ENABLE_R184_LEDGER": "false"}, {**ON, "STUDIO_ENABLE_WORK_IDS": "1"}):
            got, up = get(path, doc, env)
            assert got[0] in (404, 405) and up.requests == []


@pytest.mark.parametrize("bad", [{"extra": 1}, {"project_id": JOB}, {"kind": "x"}, {"state": "paid"}, {"results": True}, {"results": 2}, {"once": True}, {"calls": None}, {"counted": "runs"}, {"kind": "voice", "billed_nano": None, "steps": []}, {"plan": "x"}, {"billed_nano": None},
                                 {"steps": []}, {"steps": [{**STEP, "requests": ["4333e8a9-fc5a-49e6-876f-c5ded30a0bd7"]}]}, {"steps": [{**STEP, "sendings": 2}]}, {"approved_at": None}])
def test_anything_else_is_refused(bad):
    assert get(ONE, {**DOC, **bad}, SWITCH)[0][0] == 502


def test_the_list_holds_each_job_once_and_nothing_private():
    for bad in ([ROW, ROW], [{**ROW, "prompt": "x"}], [ROW] * 201, {}):
        assert get(LIST, {**ALL, "work": bad}, SWITCH)[0][0] == 502


def test_another_job_than_the_one_asked_for_is_refused():
    other = "00000000-0000-4000-8000-00000000beef"
    assert get(ONE, {**DOC, "work_id": other}, SWITCH)[0][0] == 502
    for bad in ({"held_nano": "1"}, {"tries": 2}, {"steps": [{**STEP, "billed_nano": "4"}]}):              # the totals are those of the shots
        assert get(ONE, {**DOC, **bad}, SWITCH)[0][0] == 502
