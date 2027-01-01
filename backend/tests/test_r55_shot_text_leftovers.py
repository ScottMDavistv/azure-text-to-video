"""Release 5.5 (R251, offline): the list of shot texts that are left over. The real ledger and its client; the table in memory."""
import io
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import ledger_client as lc
import ledger_payload_rows as pr
import shot_text_leftovers as left
from fal_capacity_ledger import ROLE_API, ROLE_SETTLE
from test_r184_ledger_client import make_client
from test_r184_ledger_payload_rows import FakeTable, Row, stage
from test_r184_ledger_writer_service import svc  # noqa: F401


class ReadOnly:
    """Only a listing, only of the fields that were asked for: anything else would fail here."""

    def __init__(self, table):
        self.table, self.asked = table, None

    def query_entities(self, flt, *, parameters, select):
        self.asked = select
        for r in self.table.query_entities(flt, parameters):
            yield Row({k: r[k] for k in select if k in r}, r.metadata["etag"])


def refused_then_closed(w, app, api, table, approval_id="a1", n=2):
    """As on a real day: the texts are written, the approval is refused, later the ledger closes the plan for good."""
    assert stage(w, app, table, approval_id, n, bad_confirm=True).kind != lc.COMMITTED
    assert api.command("decline_build", {"approval_id": approval_id}).result == {"state": "not_approved"}


def look(w, table, client, **kw):
    reader = ReadOnly(table)
    got = left.leftovers(reader, client, clock=w.clock, **kw)
    assert "payloadB64" not in reader.asked
    return got


def test_texts_of_a_plan_closed_before_its_approval_are_listed_after_30_days_and_nothing_is_deleted(svc):  # noqa: F811
    w, app = svc
    table, api, settle = FakeTable(), make_client(w, app, ROLE_API), make_client(w, app, ROLE_SETTLE)
    refused_then_closed(w, app, api, table)
    w.clock.step(days=10)
    assert pr.cleanup_payload_rows(table, settle, "long-video", clock=w.clock) == {"deleted": 0, "kept": 2, "unknown": 0, "raced": 0}     # the gap this closes
    assert look(w, table, settle) | {"rows": 0} == {"rows": 0, "complete": True, "plans": {"too_young": [1, 2]}, "listed": [], "more": 0}
    w.clock.step(days=21, hours=1)
    before = {k: dict(v) for k, v in table.rows.items()}
    got = look(w, table, settle)
    assert got["plans"] == {"candidate": [1, 2]} and got["listed"] == [{"approval": "a1", "rows": 2, "days": 30, "reason": "candidate"}]
    assert {k: dict(v) for k, v in table.rows.items()} == before and "scene" not in json.dumps(got)


def test_a_real_plan_and_one_without_a_decision_are_never_candidates(svc):  # noqa: F811
    w, app = svc
    table, api, settle = FakeTable(), make_client(w, app, ROLE_API), make_client(w, app, ROLE_SETTLE)
    assert stage(w, app, table, "real", 1).kind == lc.COMMITTED
    stage(w, app, table, "open", 1, bad_confirm=True)
    w.clock.step(days=60)
    got = look(w, table, settle)
    assert got["plans"] == {"no_decision_yet": [1, 1], "real_plan": [1, 1]} and got["listed"] == []


class Says:
    """A ledger that answers as told."""

    def __init__(self, **answers):
        self.answers = answers

    def read(self, kind, body=None):
        return self.answers[kind]


def yes(result):
    return SimpleNamespace(kind=lc.COMMITTED, result=result, code=None)


NO, LOST = SimpleNamespace(kind=lc.REFUSED, result=None, code="not_found"), SimpleNamespace(kind="unknown", result=None, code=None)
DENIED = SimpleNamespace(kind=lc.REFUSED, result=None, code="forbidden")
CLOSED = {"RowKey": "approval:a1", "state": "cancelled", "lane": "", "project": "", "maxChargeNano": "0", "cutoff": ""}


class Clock:
    def __init__(self):
        self.at = datetime(2027, 1, 1, tzinfo=timezone.utc)

    def __call__(self):
        return self.at

    def step(self, **kw):
        self.at += timedelta(**kw)


@pytest.fixture
def old():
    clock, table = Clock(), FakeTable()
    table.create_entity({"PartitionKey": "long-video", "RowKey": "item:a1:000", "approvalId": "a1", "cutoff": clock().isoformat(), "payloadB64": "secret"})
    clock.step(days=40)
    return SimpleNamespace(clock=clock), table


@pytest.mark.parametrize("answers,reason", [
    ({}, "candidate"), ({"fence": yes(None)}, "candidate"), ({"fence": yes({"approvalId": "other"})}, "candidate"),
    ({"fence": yes({"approvalId": "a1"})}, "being_worked_on"), ({"fence": LOST}, "ledger_unclear"), ({"fence": DENIED}, "ledger_unclear"),
    ({"approval": LOST}, "ledger_unclear"), ({"approval": DENIED}, "ledger_unclear"), ({"approval": NO}, "no_decision_yet"),
    ({"approval": yes({**CLOSED, "state": "active"})}, "real_plan"), ({"approval": yes({**CLOSED, "lane": "long-video"})}, "real_plan"), ({"approval": yes({**CLOSED, "maxChargeNano": "5"})}, "real_plan"),
    ({"approval": yes({**CLOSED, "quoteDigest": "x"})}, "real_plan"), ({"approval": yes({**CLOSED, "RowKey": "approval:b"})}, "real_plan"),
    ({"item": yes({})}, "has_shots"), ({"item": LOST}, "ledger_unclear"), ({"item": DENIED}, "ledger_unclear")])
def test_only_a_plan_with_every_proof_is_a_candidate(old, answers, reason):
    w, table = old
    got = look(w, table, Says(**{"approval": yes(CLOSED), "item": NO, "fence": NO, **answers}))
    assert got["plans"] == {reason: [1, 1]} and [x["reason"] for x in got["listed"]] == ([reason] if reason in ("candidate", "has_shots") else [])


@pytest.mark.parametrize("row", [{"cutoff": "soon"}, {"cutoff": "2026-01-01T00:00:00"}, {"cutoff": None}, {"RowKey": "item:b:000"}, {"RowKey": "item:a1:0x0"}, {"approvalId": ""}])
def test_an_odd_row_is_counted_and_never_a_candidate(old, row):
    w, table = old
    (key, have), = table.rows.items()
    table.rows = {("long-video", row.get("RowKey", key[1])): Row({**have, **row}, "e")}
    assert look(w, table, Says(approval=yes(CLOSED), item=NO, fence=NO))["plans"] == {"not_readable": [1, 1]}


def test_a_long_table_says_that_it_was_not_read_to_its_end(old):
    w, table = old
    for n in range(1, 5):
        table.create_entity({"PartitionKey": "long-video", "RowKey": f"item:a{n + 1}:000", "approvalId": f"a{n + 1}", "cutoff": w.clock().isoformat(), "payloadB64": "x"})
    got = look(w, table, Says(approval=NO, item=NO, fence=NO), max_rows=3)
    assert (got["rows"], got["complete"]) == (3, False)


def test_the_program_only_reports_and_this_file_has_no_delete(old):
    w, table = old
    env = {"AZURE_CLIENT_ID": "x", "LEDGER_PAYLOAD_STORAGE_ACCOUNT": "x", "LEDGER_PAYLOAD_TABLE": "x"}

    def run(connect, **over):
        out = io.StringIO()
        return left.main(env={**env, **over}, connect=connect, table=ReadOnly(table), out=out), json.loads(out.getvalue())
    code, said = run(lambda e: Says(approval=NO, item=NO, fence=NO))
    assert code == 0 and said["deletes"] is False and said["report"]["rows"] == 1 and "secret" not in json.dumps(said)
    assert run(None, LEDGER_PAYLOAD_TABLE="")[0] == 3
    assert run(lambda e: (_ for _ in ()).throw(RuntimeError("private words"))) == (5, {"job": "shot-text-leftovers", "deletes": False, "held": "RuntimeError"})
    words = open(left.__file__, encoding="utf-8").read()
    assert not any(w in words for w in ("delete_entity", "submit_transaction", "update_entity", "create_entity", ".command("))
