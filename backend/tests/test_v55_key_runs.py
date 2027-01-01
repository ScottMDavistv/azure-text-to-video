"""R211, R258, after review 5.5-V11, round 4: whose run a proof belongs to, and when a run that loaded a key is over."""
import json
from datetime import timedelta

import pytest

import ledger_key_versions as key_versions
from ledger_key_names import KEY_REFUSALS
from ledger_key_writer import key_jobs
from test_r184_protocol_v3 import H
from test_v55_key_versions import FP, JOBS, NEW, OWNER, RUN, V, World, refused, w  # noqa: F401

COLUMNS = ("keyUse", "keyVersion", "keyIdFp", "keyExecution", "keyJob", "keyOid")
FACTS = ("use", "version", "keyIdFp", "execution", "job", "byOid")
USER = {"render": "lane", "billing": "collector", "requests": "collector", "clip": "adopter"}


def spoil(w, key, **changes):
    """Evidence that is not whole: as an older program would have left it, or somebody else."""
    w.ledger._finish(w.acct(), [w.ledger._upd(w.ledger._get(key), **changes)])


def record(run="clip", **over):
    name = RUN[run]
    return {"id": f"{JOBS[key_versions._JOB_OF[run]]}/executions/{name}", "name": name, "status": "Failed", **over}


def times(w, before=10, after=5):
    """Azure's own two times of a run around the moment when its key was loaded, ``before`` and ``after`` minutes ago."""
    return {"startTime": (w.clock() - timedelta(minutes=before)).isoformat(), "endTime": (w.clock() - timedelta(minutes=after)).isoformat()}


def end(w, rec, **sign_in):
    values = w.k.read_run_end_preview(w.api, record=rec)["values"]
    return w.k.end_run(w.api, w.token("keyRunEnd", ["keyrunend:" + rec["name"]], values, oid=OWNER), record=rec, sign_in=w.sign_in(**sign_in))


# ---------------------------------------------------------------- HIGH 1: whose run was it?
@pytest.mark.parametrize("execution", ["", "job-clip", "job-clip-", "job-clip-abc/1", "job-clip-abc-1234", "job-reader-abc1234", "job-clipper-abc1234", "JOB-CLIP-abc1234", None, 7])
def test_no_key_is_given_to_a_run_that_is_not_named_as_one_of_the_approved_job(w, execution):  # noqa: F811
    before = w.row("keyslot:clip")
    refused("key_job_unknown", w.k.begin_use, w.adopter, purpose="clip", version=V["clip"], key_id_fp=FP["clip"], proof=False, execution=execution)
    assert w.row("keyslot:clip") == before and not w.k._open("clip")


@pytest.mark.parametrize("bad", ["", "x", "{}", json.dumps({**JOBS, "more": JOBS["clip"]}), json.dumps({**JOBS, "clip": "job-clip"}), json.dumps({**JOBS, "clip": JOBS["reader"]}),
                                 json.dumps({**JOBS, "clip": JOBS["clip"] + "/executions/x"}), json.dumps({k: v for k, v in JOBS.items() if k != "clip"})])
def test_the_writer_does_not_start_without_the_exact_names_of_the_three_jobs(bad):
    with pytest.raises(RuntimeError, match="LEDGER_KEY_JOBS"):
        key_jobs({"LEDGER_KEY_JOBS": bad})
    assert key_jobs({"LEDGER_KEY_JOBS": json.dumps(JOBS)}) == JOBS


@pytest.mark.parametrize("value", [None, "", "other"])
@pytest.mark.parametrize("column", COLUMNS)
def test_a_saved_clip_without_one_of_the_six_facts_proves_nothing(w, column, value):  # noqa: F811
    w.saved("clip")
    uid = w.use("clip")
    item = w.archived("item:p:000", uid)
    spoil(w, "archive:" + item, **{column: value})
    assert w.k.record_proof(w.adopter, use_id=uid, worked=True, item=item)["state"] == "candidate" and w.slot("clip")["candidate"]["version"] == NEW
    w.archived("item:q:000", w.use("clip", version=V["clip"], fp=FP["clip"], proof=False))
    assert w.k.read_worked(w.adopter, purpose="clip")["workedAt"]
    spoil(w, "archive:item:q:000", **{column: value})
    got = w.k.read_worked(w.adopter, purpose="clip")
    assert (got["workedAt"], got["use"], got["execution"], got["job"], got["identity"], got["evidence"]) == (None,) * 6


@pytest.mark.parametrize("fact", FACTS)
@pytest.mark.parametrize("row", ["tick", "obs", "recon"])
def test_a_run_of_the_balance_reader_without_one_of_the_six_facts_proves_nothing(w, row, fact):  # noqa: F811
    def key():
        a = w.acct()
        e, g = int(a["collectorEpoch"]), int(a["lastObsGeneration"])
        return {"tick": f"ev:tick:d-{e}-g{g}", "obs": f"ev:obs:e{e:010d}-g{g:012d}", "recon": f"ev:recon:r-{e}-g{g}"}[row]
    w.saved("billing")
    uid = w.full_run(proof="billing")
    uses = json.loads(w.row(key())["keyUses"])
    for value in (None, "", "other"):
        spoil(w, key(), keyUses=json.dumps({**uses, "billing": {**uses["billing"], fact: value}}))
        assert w.k._evidence(w.acct(), w.row("keyuse:" + uid), None) == "" and w.k.read_worked(w.collector, purpose="billing")["workedAt"] is None
    spoil(w, key(), keyUses=json.dumps({**uses, "billing": {k: v for k, v in uses["billing"].items() if k != fact}}))
    assert w.k.record_proof(w.collector, use_id=uid, worked=True)["state"] == "candidate"


def paid(w):  # noqa: F811
    w.resume(vault=V["render"])
    w.approve("a1", w.shots(1))
    plain = w.send
    w.send = lambda worker, item: plain(worker, item, vault=V["render"])
    w.complete_shot(w.worker(), "item:a1:000")
    return next(r["RowKey"] for r in w.ledger._rows("attempt:"))


@pytest.mark.parametrize("value", [None, "", "other"])
@pytest.mark.parametrize("column", COLUMNS)
def test_a_paid_shot_without_one_of_the_six_facts_does_not_count_as_work(w, column, value):  # noqa: F811
    att = paid(w)
    got = w.k.read_worked(w.lane, purpose="render")
    assert got["workedAt"] and (got["execution"], got["job"], got["identity"], got["evidence"]) == (RUN["render"], JOBS["render"], w.lane.oid, att)
    spoil(w, att, **{column: value})
    assert w.k.read_worked(w.lane, purpose="render")["workedAt"] is None


@pytest.mark.parametrize("change", [{"job": JOBS["clip"]}, {"execution": "job-clip-abc1234"}, {"byOid": ""}, {"purpose": "clip"}, {"version": NEW}])
def test_a_use_whose_own_row_is_of_another_job_counts_for_nothing(w, change):  # noqa: F811
    w.take_over()
    uid = w.use("billing", version=V["billing"], fp=FP["billing"], proof=False)
    w.use("requests", version=V["requests"], fp=FP["requests"], proof=False)
    w.full_run(claimed=True)
    assert w.k.read_worked(w.collector, purpose="billing")["use"] == uid
    spoil(w, "keyrun:" + uid, **change)
    got = w.k.read_worked(w.collector, purpose="billing")
    assert got["workedAt"] is None and got["confirmed"] is False


def test_a_send_needs_the_use_of_exactly_this_holder_of_the_lane(w):  # noqa: F811
    w.resume(vault=V["render"])
    w.approve("a1", w.shots(1))
    worker = w.worker()
    intent = w.ledger.create_intent(worker, item_key="item:a1:000")
    send = lambda: w.ledger.mark_sending(worker, attempt_key=intent["attempt"], command_id=intent["sendCommandId"], payload=__import__("test_r184_capacity_ledger").P(0),  # noqa: E731
                                         key_id_fp=FP["render"], vault_version=V["render"], deployment=__import__("test_r184_protocol_v3").DEPLOY)
    other = w.use("render", version=V["render"], fp=FP["render"], proof=False)                      # a run that only looked after its key
    refused("key_job_unknown", send)
    assert w.row(intent["attempt"])["state"] != "sending"                                           # nothing went out
    mine = w.use("render", worker, version=V["render"], fp=FP["render"], proof=False)
    refused("lane_not_held", w.k.bind_lane, w.lane, use_id=other)                                   # only the holder can say it
    w.k.bind_lane(worker, use_id=mine), w.k.bind_lane(worker, use_id=mine)
    assert send()["state"] == "sending" and w.row(intent["attempt"])["keyUse"] == mine
    refused("key_version_changed", w.k.bind_lane, worker, use_id=w.use("clip", version=V["clip"], fp=FP["clip"], proof=False))


def test_before_the_rendering_job_works_with_the_ledgers_versions_a_send_is_as_in_544():
    w = World(started=False)  # noqa: F811
    w.start()                                                                    # the page is set up; the jobs still run as in 5.4.4
    w.resume(vault=V["render"])
    w.approve("a1", w.shots(1))
    assert w.send(w.worker(), "item:a1:000", vault=V["render"], bound=False)[1]["state"] == "sending"
    assert "keyUse" not in next(r for r in w.ledger._rows("attempt:"))


# ---------------------------------------------------------------- HIGH 2: when is a run over?
@pytest.mark.parametrize("hours", [1, 25, 24 * 400])
@pytest.mark.parametrize("purpose", ["billing", "requests", "clip"])
def test_a_run_that_never_said_it_is_over_holds_the_old_version_however_old_it_is(w, purpose, hours):  # noqa: F811
    w.render_end = (w.clock() + timedelta(days=500)).isoformat()
    w.use(purpose, version=V[purpose], fp=FP[purpose], proof=False)
    w.saved(purpose)
    w.prove(purpose)
    w.clock.step(hours=hours)
    w.use(purpose, proof=False)                                                  # the new key works normally meanwhile
    assert w.slot(purpose)["active"]["version"] == NEW and w.k.read_switch_off(w.keys) == {"versions": []}
    refused("key_version_changed", w.k.begin_switch_off, w.keys, purpose=purpose, version=V[purpose])
    held = next(k for k in w.k.read_status(w.api)["keys"] if k["purpose"] == purpose)["heldBy"]
    assert [(h["job"], h["execution"]) for h in held] == [(JOBS[key_versions._JOB_OF[purpose]], RUN[purpose])]


def test_two_hundred_and_fifty_dead_runs_are_all_kept_and_ending_one_leaves_the_others(w, monkeypatch):  # noqa: F811
    ids = [w.use("clip", version=V["clip"], fp=FP["clip"], proof=False) for _ in range(250)]
    assert list(w.k._open("clip")) == ids and len(w.ledger._rows("keyopen:clip:")) == 2
    w.over(ids[3], ids[240], who=w.adopter)
    assert set(w.k._open("clip")) == set(ids) - {ids[3], ids[240]}
    new = w.use("clip", version=V["clip"], fp=FP["clip"], proof=False)
    assert new in w.k._open("clip") and len(w.ledger._rows("keyopen:clip:")) == 2
    assert all(w.row("keyrun:" + u) is not None for u in ids)                    # each use stays written down for good


def test_admin_ends_a_dead_run_with_azures_own_record_and_a_new_sign_in(w):  # noqa: F811
    dead = w.use("clip", version=V["clip"], fp=FP["clip"], proof=False)
    w.saved("clip")
    w.prove("clip")
    w.clock.step(hours=2)
    rec = record(**times(w, 130, 60))
    refused("second_factor_missing", end, w, rec, amr=["pwd"])
    assert w.k.read_switch_off(w.keys) == {"versions": []}
    assert end(w, rec) == {"state": "over"}
    kept, run = w.row("keyrunend:" + RUN["clip"]), w.row("keyrun:" + dead)
    assert json.loads(kept["record"])["status"] == "Failed" and json.loads(kept["uses"]) == [dead] and kept["ownerOid"] == OWNER and run["state"] == "ended_by_admin"
    assert w.k.read_switch_off(w.keys)["versions"][0]["version"] == V["clip"]
    was = w.row("keyrun:" + dead)
    w.over(dead, who=w.adopter)                                                  # a late word of that run changes nothing
    assert w.row("keyrun:" + dead) == was
    refused("key_version_changed", w.k.record_archive, w.adopter, use_id=dead, bind_id=H("b"), blob_key="x", blob_etag="e", size_bytes=1, sha256=H("a"))
    refused("key_run_other", w.k.read_run_end_preview, w.api, record=rec)        # nothing of it is open any more


@pytest.mark.parametrize("code, change", [
    ("key_run_not_over", {"status": "Running"}), ("key_run_not_over", {"status": "Processing"}), ("key_run_not_over", {"status": "Unknown"}), ("key_run_not_over", {"status": "succeeded"}),
    ("key_run_other", {"name": "job-clip-zzz9999"}), ("key_run_other", {"id": JOBS["reader"] + "/executions/" + RUN["clip"]}), ("key_run_record", {"endTime": ""}),
    ("key_run_record", {"endTime": "yesterday"}), ("key_run_record", {"endTime": "2020-01-01T00:00:00+00:00"}), ("key_run_record", {"endTime": "2099-01-01T00:00:00+00:00"}),
    ("key_run_record", {"startTime": "2099-01-01T00:00:00+00:00"}), ("key_run_record", {"more": "x"}), ("key_run_record", {"status": None})])
def test_anything_but_azures_whole_record_of_exactly_this_ended_run_ends_nothing(w, code, change):  # noqa: F811
    w.use("clip", version=V["clip"], fp=FP["clip"], proof=False)
    w.clock.step(hours=2)
    good = record(**times(w, 130, 60))
    refused(code, w.k.read_run_end_preview, w.api, record={k: v for k, v in {**good, **change}.items() if v is not None})
    assert w.k._open("clip") and w.k.read_run_end_preview(w.api, record=good)["values"]["uses"] == list(w.k._open("clip"))


def test_one_run_of_the_balance_reader_ends_with_both_of_its_keys(w):  # noqa: F811
    w.take_over()
    ids = {w.use(p, version=V[p], fp=FP[p], proof=False) for p in ("billing", "requests")}
    w.clock.step(hours=1)
    end(w, record("billing", **times(w, 70, 30)))
    assert not w.k._open("billing") and not w.k._open("requests") and {w.row("keyrun:" + u)["state"] for u in ids} == {"ended_by_admin"}


def test_a_render_key_that_was_only_loaded_to_be_attested_is_written_down_too(w):  # noqa: F811
    w.saved("render")
    uid = w.use("render", w.lane, version=NEW, fp=H("new"), proof=True)
    assert w.k._held_by_runs("render", NEW) == [uid] and w.row("keyslot:render").get("seenVersion") != NEW
    w.k.discard(w.api, w.token("keyDiscard", ["keyslot:render"], {"purpose": "render", "version": NEW}, oid=OWNER), purpose="render", version=NEW, sign_in=w.sign_in())
    assert w.k.read_switch_off(w.keys) == {"versions": []}
    w.over(uid, who=w.lane)
    assert [v["version"] for v in w.k.read_switch_off(w.keys)["versions"]] == [NEW]


# ---------------------------------------------------------------- the hand-over: no older, unwritten run is left
def test_no_key_is_replaced_before_admin_has_confirmed_the_installs_receipt():
    w = World(started=False)  # noqa: F811
    refused("keys_not_started", w.k.read_handover_preview, w.api, receipt=H("r"))
    w.start()
    refused("keys_not_adopted", w.k.read_handover_preview, w.api, receipt=H("r"))
    assert w.k.read_status(w.api)["handedOver"] is None
    w.adopt()
    assert w.k.read_status(w.api)["handedOver"] is False
    cid = w.check("billing")
    refused("keys_not_handed_over", w.permit, cid)
    refused("second_factor_missing", w.hand_over, amr=["pwd"])
    assert w.hand_over() == {"done": True} and w.k.read_status(w.api)["handedOver"] is True
    kept = w.row("keyhandover")
    assert kept["receipt"] == H("receipt") and json.loads(kept["jobs"]) == JOBS and all(w.row("keyrun:" + u) for u in json.loads(kept["loaded"]).values())
    refused("keys_handed_over", w.hand_over)
    w.saved("billing")


def test_the_new_refusals_are_known_everywhere():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    page, gate = (root / "frontend/src/falKeys.mjs").read_text(), (root / "gateway/studio_durable_gateway/fal_keys.py").read_text()
    for code in ("keys_not_handed_over", "keys_handed_over", "key_run_record", "key_run_other", "key_run_not_over"):
        assert code in KEY_REFUSALS and f"{code}:" in page and f'"{code}"' in gate, code
