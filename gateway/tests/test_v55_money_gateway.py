"""R188: the amounts of one video through the real gateway; off by default."""
from test_durable_owner_gateway import JOB, PROJECT
from test_r53_build_status_gateway import ON, T, get

PATH = f"/projects/{PROJECT}/long-video/quotes/{JOB}/money"
ROW = {"position": 1, "held_nano": "0", "booked_nano": "5", "billed_nano": "3", "state": "settled"}
DOC = {"quote_id": JOB, "project_id": PROJECT, "as_of": T, "max_nano": "5", "held_nano": "0", "booked_nano": "5", "billed_nano": "3", "shots": [ROW]}
SWITCH = {**ON, "STUDIO_ENABLE_MONEY_APART": "true"}


def test_relayed_only_with_the_switch_and_only_whole():
    got, up = get(PATH, DOC, SWITCH)
    assert got == (200, DOC) and up.requests[0][:2] == ("GET", PATH)
    for env in (ON, {**SWITCH, "STUDIO_ENABLE_R184_LEDGER": "false"}, {**ON, "STUDIO_ENABLE_MONEY_APART": "1"}):
        got, up = get(PATH, DOC, env)
        assert got[0] in (404, 405) and up.requests == []
    for bad in ({**DOC, "billed_nano": "5"}, {**DOC, "prompt": "x"}, {**DOC, "shots": [{**ROW, "state": "x"}]}, []):
        assert get(PATH, bad, SWITCH)[0][0] == 502
    assert get(PATH, {"detail": "x"}, SWITCH, 404)[0][0] == 404
