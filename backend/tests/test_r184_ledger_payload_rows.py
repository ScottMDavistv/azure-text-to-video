"""R184 step 3j: Studio writes each approved shot's exact request (payload rows) before approve; the
lane worker's work list comes from the ledger's pending_items read; settlement's payload cleanup
never removes a sendable row. Offline: the writer is the real ASGI app over the in-memory ledger,
the payload table is an in-memory fake with ETags, Fal is a recording fake."""

import base64
import hashlib
import json
from datetime import timedelta

import pytest
from azure.core.exceptions import ResourceExistsError, ResourceModifiedError, ResourceNotFoundError

import test_r184_capacity_ledger as base
from test_r184_ledger_client import FAL_KEY, Clock, FakeFal, make_client
from test_r184_ledger_writer_service import (  # noqa: F401  (svc is a fixture)
    approve, cmd, hdr, owner_hdr, svc,
)
import ledger_client as lc
import ledger_payload_rows as pr
from fal_capacity_ledger import ROLE_API, ROLE_DISPATCH, ROLE_SETTLE, Caller, LedgerRefused
from ledger_worker_main import TablePayloadSource, ledger_pending, run_lane

LONG = ROLE_DISPATCH["long-video"]
ONE = ROLE_DISPATCH["one-clip"]


class Row(dict):
    def __init__(self, data, etag):
        super().__init__(data)
        self.metadata = {"etag": etag}


class FakeTable:
    """Azure Table semantics that matter here: create-only insert, point reads, ETag-conditional delete."""

    def __init__(self):
        self.rows, self.n, self.gets, self.scans = {}, 0, [], 0

    def _etag(self):
        self.n += 1
        return f'W/"{self.n}"'

    def create_entity(self, entity):
        k = (entity["PartitionKey"], entity["RowKey"])
        if k in self.rows:
            raise ResourceExistsError("exists")
        self.rows[k] = Row(entity, self._etag())

    def get_entity(self, partition_key, row_key):
        self.gets.append(row_key)
        try:
            r = self.rows[(partition_key, row_key)]
        except KeyError:
            raise ResourceNotFoundError("missing") from None
        return Row(r, r.metadata["etag"])

    def query_entities(self, flt, parameters):
        self.scans += 1
        return [Row(r, r.metadata["etag"]) for (pk, _), r in sorted(self.rows.items()) if pk == parameters["lane"]]

    def delete_entity(self, partition_key, row_key, etag, match_condition):
        k = (partition_key, row_key)
        if k not in self.rows:
            raise ResourceNotFoundError("missing")
        if self.rows[k].metadata["etag"] != etag:
            raise ResourceModifiedError("etag")
        del self.rows[k]

    def touch(self, partition_key, row_key):
        r = self.rows[(partition_key, row_key)]
        self.rows[(partition_key, row_key)] = Row(r, self._etag())


def body(i):
    return {"prompt": f"scene {i}", "duration": "15", "resolution": "720p"}


def stage(w, client, table, approval_id="a1", n=1, *, bodies=None, bad_confirm=False, cutoff=None):
    """Studio's approval: payload rows first, then the owner approve through the real client."""
    bodies = bodies or [body(i) for i in range(n)]
    shots = [{"logicalShotId": f"{approval_id}-shot-{i}", "shape": base.SHAPE, "body": b}
             for i, b in enumerate(bodies)]
    digests = [pr.canonical_payload(b)[1] for b in bodies]
    cutoff = cutoff or (w.clock() + timedelta(days=1)).isoformat()
    total = sum(base.shot_bound_nano(15, "0.10", int(1.5 * base.USD)) for _ in shots)
    values = {"lane": "long-video", "project": "p1", "cutoff": cutoff, "maxChargeNano": str(total),
              "shots": [[s["logicalShotId"], d if not bad_confirm else "0" * 64, s["shape"], 15, base.SPEC_DIGEST]
                        for s, d in zip(shots, digests)], "freshRender": []}
    h = owner_hdr(w, "approve", ["approval:" + approval_id] + [s["logicalShotId"] for s in shots], values)
    owner = {k: h[k] for k in ("X-Ledger-Owner-Token", "X-Ledger-Confirm")}
    outcome, got = pr.stage_and_approve(pr.PayloadRows(table, clock=w.clock), make_client(w, client, ROLE_API),
                                        approval_id=approval_id, lane="long-video", project="p1", cutoff=cutoff,
                                        shots=shots, owner_headers=owner)
    assert got == digests
    return outcome


# ============================================================================ canonical bytes
def test_canonical_bytes_and_digest_are_stable():
    a = pr.canonical_payload({"b": 1, "a": "é", "c": {"y": [1, 2], "x": None}})
    b = pr.canonical_payload({"c": {"x": None, "y": [1, 2]}, "a": "é", "b": 1})
    assert a == b and a[0] == '{"a":"é","b":1,"c":{"x":null,"y":[1,2]}}'.encode()
    assert a[1] == hashlib.sha256(a[0]).hexdigest()


@pytest.mark.parametrize("bad", [{}, [], "x", {"a": float("nan")}, {"a": float("inf")}, {1: "x"},
                                 {"a": b"bytes"}, {"a": "x" * (pr.MAX_PAYLOAD_BYTES + 1)}])
def test_non_canonical_or_oversized_bodies_are_refused(bad):
    with pytest.raises(pr.PayloadInvalid):
        pr.canonical_payload(bad)


def test_item_keys_match_the_ledger():
    assert pr.item_key("a1", 0) == "item:a1:000" and pr.item_key("a1", 39) == "item:a1:039"
    for args in (("a:1", 0), ("", 0), ("a1", -1), ("a1", 1000), ("a1", "0")):
        with pytest.raises(pr.PayloadInvalid):
            pr.item_key(*args)


# ============================================================================ create-only rows
def test_identical_replay_is_ok_and_different_content_is_refused():
    t = FakeTable()
    rows = pr.PayloadRows(t)
    cutoff = "2030-01-01T00:00:00+00:00"
    assert rows.put("long-video", "item:a1:000", b"abc", approval_id="a1", cutoff=cutoff) == pr.CREATED
    assert rows.put("long-video", "item:a1:000", b"abc", approval_id="a1", cutoff=cutoff) == pr.REPLAY
    for data, appr, cut in ((b"abd", "a1", cutoff), (b"abc", "a2", cutoff), (b"abc", "a1", "2031-01-01T00:00:00+00:00")):
        with pytest.raises(pr.PayloadConflict):
            rows.put("long-video", "item:a1:000", data, approval_id=appr, cutoff=cut)
    row = t.rows[("long-video", "item:a1:000")]
    assert base64.b64decode(row["payloadB64"]) == b"abc" and row["digest"] == hashlib.sha256(b"abc").hexdigest()
    with pytest.raises(pr.PayloadInvalid):
        rows.put("elsewhere", "item:a1:001", b"abc", approval_id="a1", cutoff=cutoff)


def test_rows_are_written_before_approve_and_a_conflict_stops_the_approval():
    t = FakeTable()
    seen = []

    class Client:
        def command(self, name, args, owner_headers):
            seen.append((name, sorted(k for _, k in t.rows)))
            return lc.Outcome(lc.COMMITTED, result={"approvalId": "a1", "maxChargeNano": 1})
    shots = [{"logicalShotId": f"s{i}", "shape": base.SHAPE, "body": body(i)} for i in range(3)]
    cutoff = "2030-01-01T00:00:00+00:00"
    out, digests = pr.stage_and_approve(pr.PayloadRows(t), Client(), approval_id="a1", lane="long-video", project="p",
                                        cutoff=cutoff, shots=shots, owner_headers={})
    assert seen == [("approve", ["item:a1:000", "item:a1:001", "item:a1:002"])]   # all rows, then approve
    t2 = FakeTable()
    pr.PayloadRows(t2).put("long-video", "item:a1:001", b"other", approval_id="a1", cutoff=cutoff)
    seen.clear()
    with pytest.raises(pr.PayloadConflict):
        pr.stage_and_approve(pr.PayloadRows(t2), Client(), approval_id="a1", lane="long-video", project="p",
                             cutoff=cutoff, shots=shots, owner_headers={})
    assert seen == []                                                     # nothing approved


# ============================================================================ end to end
def test_approve_then_worker_sends_exactly_the_approved_bytes(svc):
    w, client = svc
    t = FakeTable()
    assert stage(w, client, t, n=2).kind == lc.COMMITTED
    fal = FakeFal()
    report = run_lane(make_client(w, client, LONG), "long-video", TablePayloadSource(t, "long-video"),
                      read_fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert [s["outcome"] for s in report["shots"]] == ["sent", "sent"]
    assert [c["body"] for c in fal.calls] == [pr.canonical_payload(body(i))[0] for i in range(2)]
    assert t.scans == 0                                                   # looked up by key only


def test_with_both_stops_set_the_lane_reports_idle_and_nothing_can_be_approved_or_sent(svc):
    """P13i rev 2 puts the lane on its schedule while both stops are set. No plan: the exact idle report the script
    accepts, and a new approval is refused by the writer. A plan approved earlier: refused at the intent, no POST."""
    w, client = svc
    t, fal = FakeTable(), FakeFal()
    api, lane_client = make_client(w, client, ROLE_API), make_client(w, client, LONG)
    lane = lambda: run_lane(lane_client, "long-video", TablePayloadSource(t, "long-video"),       # noqa: E731
                            read_fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert api.command("stop", {}).kind == lc.COMMITTED
    assert lane() == {"lane": "long-video", "shots": [], "stopped_because": None, "lane_release": "released",
                      "lane_released": True}
    refused = stage(w, client, t, approval_id="late")
    assert refused.kind != lc.COMMITTED and refused.code == "admission_stopped"
    assert w.ledger._get("approval:late") is None
    assert lane()["shots"] == [] and fal.calls == []


def test_a_plan_approved_before_the_stop_is_not_sent_by_a_scheduled_lane_run(svc):
    w, client = svc
    t, fal = FakeTable(), FakeFal()
    assert stage(w, client, t, n=2).kind == lc.COMMITTED
    assert make_client(w, client, ROLE_API).command("stop", {}).kind == lc.COMMITTED
    report = run_lane(make_client(w, client, LONG), "long-video", TablePayloadSource(t, "long-video"),
                      read_fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert report["stopped_because"] == "dispatch_stopped" and fal.calls == []
    assert [s["outcome"] for s in report["shots"]] == ["no_intent"]


def test_the_gate_stale_rows_ahead_of_a_pending_shot_never_hide_it(svc):
    """Step-3h3 gate: 250 stale payload rows that sort before the one pending shot."""
    w, client = svc
    t = FakeTable()
    rows = pr.PayloadRows(t, clock=w.clock)
    past = (w.clock() - timedelta(days=2)).isoformat()
    for i in range(250):
        rows.put("long-video", f"item:a0{i:03d}:000", b'{"stale":true}', approval_id=f"a0{i:03d}", cutoff=past)
    assert stage(w, client, t, approval_id="zz").kind == lc.COMMITTED
    assert sorted(k for _, k in t.rows)[-1] == "item:zz:000"            # the shot sorts last
    fal = FakeFal()
    report = run_lane(make_client(w, client, LONG), "long-video", TablePayloadSource(t, "long-video"),
                      read_fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert [(s["item"], s["outcome"]) for s in report["shots"]] == [("item:zz:000", "sent")]
    assert [c["body"] for c in fal.calls] == [pr.canonical_payload(body(0))[0]]
    assert t.gets == ["item:zz:000"] and t.scans == 0                    # no stale row was even read


def test_a_refused_approval_leaves_rows_that_are_never_sent_and_cleanup_removes_them_after_cutoff(svc):
    w, client = svc
    t = FakeTable()
    out = stage(w, client, t, approval_id="r1", n=2, bad_confirm=True)
    assert out.kind != lc.COMMITTED and w.ledger._get("approval:r1") is None
    assert len(t.rows) == 2
    fal = FakeFal()
    report = run_lane(make_client(w, client, LONG), "long-video", TablePayloadSource(t, "long-video"),
                      read_fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert report["shots"] == [] and fal.calls == [] and t.gets == []
    settle = make_client(w, client, ROLE_SETTLE)
    cutoff = pr._utc(t.rows[("long-video", "item:r1:000")]["cutoff"])
    early = pr.cleanup_payload_rows(t, settle, "long-video", clock=lambda: cutoff + pr.CUTOFF_MARGIN)
    assert early["kept"] == 2 and len(t.rows) == 2                       # not before cutoff + margin
    late = pr.cleanup_payload_rows(t, settle, "long-video",
                                   clock=lambda: cutoff + pr.CUTOFF_MARGIN + timedelta(seconds=1))
    assert late["deleted"] == 2 and t.rows == {}


def test_the_ledger_refuses_an_approval_after_its_cutoff(svc):
    """What makes deleting a never-created item's rows after cutoff safe."""
    w, client = svc
    t = FakeTable()
    out = stage(w, client, t, approval_id="late", cutoff=(w.clock() - timedelta(seconds=1)).isoformat())
    assert out.kind == lc.REFUSED and out.code == "cutoff_passed" and w.ledger._get("approval:late") is None
    before = dict(t.rows)
    for cut in (w.clock().replace(tzinfo=None).isoformat(), "2030-01-01T00:00:00+02:00", "soon"):
        with pytest.raises(pr.PayloadInvalid):                           # refused before any row is written
            stage(w, client, t, approval_id="naive", cutoff=cut)
    assert t.rows == before
    caller = Caller("x", ROLE_API)
    with pytest.raises(LedgerRefused) as e:                              # and the ledger's own check
        w.ledger.approve(caller, None, approval_id="n2", lane="long-video", project="p", cutoff="soon",
                         shots=w.shots(1))
    assert e.value.code == "invalid_request"


def test_cleanup_keeps_admitted_unsent_rows_and_removes_sent_ones(svc):
    w, client = svc
    t = FakeTable()
    assert stage(w, client, t, approval_id="a1", n=2).kind == lc.COMMITTED
    settle = make_client(w, client, ROLE_SETTLE)
    far = w.clock() + timedelta(days=30)                                 # long past the cutoff
    assert pr.cleanup_payload_rows(t, settle, "long-video", clock=lambda: far)["kept"] == 2
    assert len(t.rows) == 2                                              # admitted, unsent: never removed
    fal = FakeFal()
    run_lane(make_client(w, client, LONG), "long-video", TablePayloadSource(t, "long-video"),
             read_fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert len(fal.calls) == 2
    assert pr.cleanup_payload_rows(t, settle, "long-video", clock=w.clock)["deleted"] == 2 and t.rows == {}


def test_cleanup_keeps_a_row_while_its_approval_is_racing_in(svc):
    """A row for an approval whose item doesn't exist yet is kept until cutoff + margin, so a
    fresh approval that commits meanwhile always finds its bytes."""
    w, client = svc
    t = FakeTable()
    pr.PayloadRows(t, clock=w.clock).put("long-video", "item:a1:000", pr.canonical_payload(body(0))[0],
                                         approval_id="a1", cutoff=(w.clock() + timedelta(days=1)).isoformat())
    settle = make_client(w, client, ROLE_SETTLE)
    assert pr.cleanup_payload_rows(t, settle, "long-video", clock=w.clock)["kept"] == 1
    assert stage(w, client, t, approval_id="a1",
                 cutoff=t.rows[("long-video", "item:a1:000")]["cutoff"]).kind == lc.COMMITTED   # replay row
    fal = FakeFal()
    run_lane(make_client(w, client, LONG), "long-video", TablePayloadSource(t, "long-video"),
             read_fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert [c["body"] for c in fal.calls] == [pr.canonical_payload(body(0))[0]]


def test_cleanup_delete_is_conditional_on_the_row_it_read(svc):
    w, client = svc
    t = FakeTable()
    out = stage(w, client, t, approval_id="r1", bad_confirm=True)
    assert out.kind != lc.COMMITTED
    settle = make_client(w, client, ROLE_SETTLE)
    real = settle.read

    def read_then_rewrite(kind, b=None):
        o = real(kind, b)
        if kind == "approval":
            t.touch("long-video", "item:r1:000")                       # rewritten after it was read
        return o
    settle.read = read_then_rewrite
    later = w.clock() + timedelta(days=2)
    assert pr.cleanup_payload_rows(t, settle, "long-video", clock=lambda: later)["raced"] == 1
    assert ("long-video", "item:r1:000") in t.rows


def test_cleanup_keeps_rows_when_the_ledger_cannot_be_read(svc):
    w, client = svc
    t = FakeTable()
    stage(w, client, t, approval_id="r1", bad_confirm=True)

    class Down:
        def read(self, kind, b=None):
            return lc.Outcome(lc.UNAVAILABLE, code="storage_unavailable")
    later = w.clock() + timedelta(days=2)
    assert pr.cleanup_payload_rows(t, Down(), "long-video", clock=lambda: later)["unknown"] == 1 and len(t.rows) == 1


def test_cleanup_is_bounded_per_pass():
    t = FakeTable()
    rows = pr.PayloadRows(t)
    for i in range(5):
        rows.put("long-video", f"item:a{i}:000", b"x", approval_id=f"a{i}", cutoff="2030-01-01T00:00:00+00:00")
    asked = []

    class Client:
        def read(self, kind, b=None):
            asked.append(b)
            return lc.Outcome(lc.UNAVAILABLE)
    assert pr.cleanup_payload_rows(t, Client(), "long-video", max_rows=3)["unknown"] == 3 and len(asked) == 3


# ============================================================================ pending_items
def test_pending_items_lists_only_admitted_unsent_items_of_an_active_approval(svc):
    w, client = svc
    approve(w, client, "a1", n=2)
    approve(w, client, "a2", n=1)
    caller = Caller("x", LONG)
    assert w.ledger.pending_items(caller, lane="long-video") == {
        "items": ["item:a1:000", "item:a1:001", "item:a2:000"], "next": None}
    assert cmd(client, "cancel", hdr(ROLE_API), {"approval_id": "a2"}).status_code == 200
    assert w.ledger.pending_items(caller, lane="long-video")["items"] == ["item:a1:000", "item:a1:001"]
    page = w.ledger.pending_items(caller, lane="long-video", limit=1)
    assert page == {"items": ["item:a1:000"], "next": "item:a1:000"}
    assert w.ledger.pending_items(caller, lane="long-video", after="item:a1:000", limit=1) == {
        "items": ["item:a1:001"], "next": None}
    for bad in ({"limit": 0}, {"limit": 101}, {"after": "approval:a1"}):
        with pytest.raises(LedgerRefused):
            w.ledger.pending_items(caller, lane="long-video", **bad)
    with pytest.raises(LedgerRefused):
        w.ledger.pending_items(Caller("x", ONE), lane="long-video")
    with pytest.raises(LedgerRefused):
        w.ledger.pending_items(Caller("x", ROLE_SETTLE), lane="long-video")


def test_pending_items_read_is_lane_scoped_before_any_lookup(svc):
    w, client = svc
    approve(w, client)
    r = client.post("/v1/read/pending_items", headers=hdr(LONG), json={"lane": "long-video"})
    assert r.status_code == 200 and r.json()["result"] == {"items": ["item:a1:000"], "next": None}
    for role in (ONE, ROLE_API, ROLE_SETTLE):
        assert client.post("/v1/read/pending_items", headers=hdr(role), json={"lane": "long-video"}).status_code == 403
    for b in ({}, {"lane": "long-video", "x": 1}, {"lane": "long-video", "after": "approval:a1"},
              {"lane": "long-video", "after": ""}, {"lane": 1}):
        assert client.post("/v1/read/pending_items", headers=hdr(LONG), json=b).status_code in (400, 403), b


@pytest.mark.parametrize("page,after,ok", [
    ({"items": [], "next": None}, None, True),
    ({"items": ["item:a:000", "item:a:001"], "next": "item:a:001"}, None, True),
    ({"items": ["item:a:001"], "next": None}, "item:a:000", True),
    ({"items": ["item:a:000"], "next": None}, "item:a:000", False),          # not after the cursor
    ({"items": ["item:a:001", "item:a:000"], "next": None}, None, False),    # out of order
    ({"items": ["item:a:000", "item:a:000"], "next": None}, None, False),    # repeated
    ({"items": ["item:a:000"], "next": "item:a:999"}, None, False),          # next skips
    ({"items": [], "next": "item:a:000"}, None, False),
    ({"items": ["approval:a"], "next": None}, None, False),
    ({"items": ["item:a:000"]}, None, False),
    ({"items": ["item:a:000"], "next": None, "x": 1}, None, False),
    ({"items": [f"item:a:{i:03d}" for i in range(101)], "next": None}, None, False),
])
def test_the_client_refuses_a_page_that_could_skip_or_repeat_work(page, after, ok):
    assert lc.pending_page_ok(page, after) is ok


def test_a_bad_page_stops_the_work_list_and_nothing_is_sent(svc):
    w, client = svc
    approve(w, client)
    t = FakeTable()
    worker = make_client(w, client, LONG, corrupt=lambda path, status, b: (
        (status, json.dumps({"result": {"items": ["item:a1:000", "item:a1:000"], "next": None}}).encode())
        if path.endswith("/pending_items") else (status, b)))
    with pytest.raises(Exception):
        ledger_pending(worker, "long-video")
    fal = FakeFal()
    report = run_lane(worker, "long-video", TablePayloadSource(t, "long-video"), read_fal_key=lambda: FAL_KEY,
                      post=fal, clock=Clock())
    assert report["stopped_because"] == "work_source_unavailable" and fal.calls == []


def test_cleanup_keeps_a_row_whose_approval_exists_or_cannot_be_read():
    """Item missing but the approval row present (or unreadable): never a delete."""
    t = FakeTable()
    pr.PayloadRows(t).put("long-video", "item:a1:000", b"x", approval_id="a1", cutoff="2030-01-01T00:00:00+00:00")
    later = pr._utc("2031-01-01T00:00:00+00:00")

    def client(approval):
        class C:
            def read(self, kind, b=None):
                if kind == "item":
                    return lc.Outcome(lc.REFUSED, code="not_found", status=422)
                return approval
        return C()
    exists = lc.Outcome(lc.COMMITTED, result={"RowKey": "approval:a1"})
    assert pr.cleanup_payload_rows(t, client(exists), "long-video", clock=lambda: later)["kept"] == 1
    down = lc.Outcome(lc.UNAVAILABLE)
    assert pr.cleanup_payload_rows(t, client(down), "long-video", clock=lambda: later)["unknown"] == 1
    assert len(t.rows) == 1


# ============================================================================ 12-19: cleanup wired into the settlement job
def test_the_settlement_job_cleans_up_a_sent_shots_payload_row(svc):
    import io
    import ledger_jobs_main
    w, client = svc
    t = FakeTable()
    assert stage(w, client, t, approval_id="j1").kind == lc.COMMITTED
    fal = FakeFal()
    run_lane(make_client(w, client, LONG), "long-video", TablePayloadSource(t, "long-video"),
             read_fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert len(fal.calls) == 1 and len(t.rows) == 1
    out = io.StringIO()
    env = {"LEDGER_PAYLOAD_TABLE": "LvShotPayloads", "LEDGER_PAYLOAD_STORAGE_ACCOUNT": "acct", "LEDGER_PROTOCOL": "3"}
    code = ledger_jobs_main.settlement_main(env=env, connect=lambda e: make_client(w, client, ROLE_SETTLE),
                                            out=out, payload_table=t)
    rep = json.loads(out.getvalue())["report"]
    assert code == 0 and rep["payloadCleanup"]["deleted"] == 1 and t.rows == {}


def test_settlement_without_a_payload_table_does_no_cleanup_and_a_cleanup_failure_is_exit_5(svc):
    import io
    import ledger_jobs_main
    w, client = svc
    out = io.StringIO()
    connect = lambda e: make_client(w, client, ROLE_SETTLE)        # noqa: E731
    assert ledger_jobs_main.settlement_main(env={}, connect=connect, out=out) == 0
    assert "payloadCleanup" not in json.loads(out.getvalue())["report"]

    class Broken:
        def query_entities(self, *a, **k):
            raise RuntimeError("storage said no: response-body-must-not-leak")
    out = io.StringIO()
    env = {"LEDGER_PAYLOAD_TABLE": "LvShotPayloads", "LEDGER_PAYLOAD_STORAGE_ACCOUNT": "acct"}
    assert ledger_jobs_main.settlement_main(env=env, connect=connect, out=out, payload_table=Broken()) == 5
    assert json.loads(out.getvalue())["report"]["payloadCleanup"] == {"failed": "RuntimeError"}
    assert "leak" not in out.getvalue()
    out = io.StringIO()
    assert ledger_jobs_main.settlement_main(env={"LEDGER_PAYLOAD_TABLE": "x"}, connect=connect, out=out) == 3
