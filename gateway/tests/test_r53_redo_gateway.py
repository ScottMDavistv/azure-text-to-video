"""Release 5.3: the redo quote through the durable gateway. Only positions and new prompts go in; only checked,
allowlisted fields come out."""
import copy
import json

import pytest

from studio_durable_gateway import app as gw
from test_durable_owner_gateway import JOB, PROJECT

NEW = "6f0c1d2e-0000-4000-8000-0000000000b2"
PATH = f"/projects/{PROJECT}/long-video/quotes/{JOB}/redo"
SENT = {"replacements": [{"position": 2, "prompt": "a new kite"}], "silent": True}
DOC = {"state": "quoted", "submission_authorized": False, "project_id": PROJECT, "quote_id": NEW, "quote_digest": "d" * 64,
       "profile": "happywan-720p", "model_id": "happywan-720p", "endpoint_id": "alibaba/happy-wan/text-to-video",
       "resolution": "720p", "currency": "USD", "pricing_version": "v", "expires_at": "x", "shot_count": 1, "duration_s": 10,
       "concurrency": 1, "estimated_cents": 100, "quote_ceiling_cents": 100, "base_quote_id": JOB, "silent": True,
       "sound": "silent", "shots": [{"position": 1, "duration_s": 10, "estimated_cents": 100, "reference_images": 0}],
       "film": [{"duration_s": 10, "shot": None}, {"duration_s": 10, "shot": 1}]}
SPEC = gw._mutation("POST", PATH, long_video=True, ledger=True)


def test_the_route_exists_only_with_the_ledger():
    assert SPEC == gw.Mutation("lv-redo", PROJECT, JOB, 201)
    assert gw._mutation("POST", PATH, long_video=True) is None and gw._mutation("GET", PATH, long_video=True, ledger=True) is None
    assert gw._payload_ok("lv-redo", SENT, hosted=True, ledger=True)
    assert gw._payload_ok("lv-redo", {**SENT, "shared_brief": "dusk"}, hosted=True, ledger=True)
    assert {"redo_invalid", "redo_base_unavailable", "film_invalid"} <= gw.LV_REASON_CODES and "lv-redo" in gw.LV_REASON_ROUTES


@pytest.mark.parametrize("bad", [
    {}, {"silent": True}, {**SENT, "silent": 1}, {**SENT, "film": []}, {**SENT, "replacements": []}, {**SENT, "shared_brief": 1},
    {**SENT, "replacements": SENT["replacements"] * 2}, {**SENT, "replacements": [{"position": 0, "prompt": "a"}]},
    {**SENT, "replacements": [{"position": True, "prompt": "a"}]}, {**SENT, "replacements": [{"position": 1, "prompt": ""}]},
    {**SENT, "replacements": [{"position": 1, "prompt": "a" * 10_001}]}, {**SENT, "replacements": [{"position": 1, "prompt": "a", "x": 1}]}])
def test_a_wrong_request_is_not_relayed(bad):
    assert not gw._payload_ok("lv-redo", bad, hosted=True, ledger=True)


def test_the_answer_is_exactly_the_checked_fields():
    assert gw._long_video_receipt(SPEC, {**DOC, "prompt": "secret"}, SENT, ledger=True) == DOC


@pytest.mark.parametrize("path,value", [
    (("base_quote_id",), NEW), (("quote_id",), JOB), (("silent",), False), (("project_id",), JOB), (("model_id",), "other"),
    (("film",), None), (("film",), DOC["film"][1:]), (("film", 0, "sha256"), "x"), (("film", 1, "shot"), 2),
    (("film",), DOC["film"][::-1]), (("shots",), []), (("shots", 0, "duration_s"), 5), (("shots", 0, "prompt"), "x")])
def test_any_other_answer_is_refused(path, value):
    doc = copy.deepcopy(DOC)
    at = doc
    for k in path[:-1]:
        at = at[k]
    at[path[-1]] = value
    with pytest.raises(ValueError):
        gw._long_video_receipt(SPEC, doc, json.loads(json.dumps(SENT)), ledger=True)
