"""R184 v3 Studio approve / cancel / preview (ledger_studio). In-memory ledger, in-memory payload rows."""
from dataclasses import dataclass
from datetime import timedelta

import pytest

import ledger_studio as st
from fal_capacity_ledger import LedgerRefused, OwnerToken
from ledger_client import COMMITTED, REFUSED, Outcome
from ledger_payload_rows import PayloadRows
from ledger_writer_service import SAFE_FIELDS, V3_READS
from test_r184_capacity_ledger import OWNER
from test_r184_protocol_v3 import ENDPOINT, H, V3World


@dataclass(frozen=True)
class Shot:
    prompt: str
    duration_s: int
    references: tuple = ()


@dataclass(frozen=True)
class Quote:
    quote_id: str
    project_id: str
    quote_digest: str
    shared_brief: str
    shots: tuple
    expires_at: object
    model_endpoint: str = ENDPOINT
    owner_id: str = "owner-1"
    per_shot = False                                # a plan from before 5.4: one endpoint for all its shots
    film = sound = None                             # and no changed film or sound choice

    def shot_endpoint(self, shot):
        return self.model_endpoint

    def provider_text(self, shot):
        return self.shared_brief + "\n\n" + shot.prompt if self.shared_brief else shot.prompt

    @property
    def film_slots(self):
        from long_video_plan import FilmSlot
        return tuple(FilmSlot(s.duration_s, shot=i) for i, s in enumerate(self.shots, 1))


class Rows:
    def __init__(self):
        self.rows = {}

    def create_entity(self, e):
        from azure.core.exceptions import ResourceExistsError
        k = (e["PartitionKey"], e["RowKey"])
        if k in self.rows:
            raise ResourceExistsError("exists")
        self.rows[k] = dict(e)

    def get_entity(self, partition_key, row_key):
        return self.rows[(partition_key, row_key)]

    def query_entities(self, _filter, *, parameters, select=None):
        """Only the one filter that is used: a partition and a range of row keys."""
        assert _filter == "PartitionKey eq @p and RowKey ge @a and RowKey lt @b"
        p = parameters
        return [dict(v) for k, v in sorted(self.rows.items()) if k[0] == p["p"] and p["a"] <= k[1] < p["b"]]


class Api:
    """Ledger.Api over the in-memory ledger; owner headers become the token the writer would verify."""

    def __init__(self, w, lose=()):
        self.w, self.lose, self.calls, self.uti = w, set(lose), [], 0

    def read(self, kind, body=None):
        try:
            if kind == "approval":
                row = self.w.ledger._get(body["key"])
                if row is None:
                    return Outcome(REFUSED, code="not_found")
                return Outcome(COMMITTED, result={k: row.get(k) for k in SAFE_FIELDS["approval"]})
            return Outcome(COMMITTED, result=V3_READS[kind](self.w.ledger, self.w.api, body or {}))
        except LedgerRefused as e:
            return Outcome(REFUSED, code=str(e))

    def command(self, name, args, owner_headers=None):
        self.calls.append(name)
        fn = getattr(self.w.ledger, name)
        try:
            if owner_headers is not None:
                self.uti += 1
                tok = OwnerToken(f"uti-s{self.uti}", OWNER, self.w.clock(), owner_headers["X-Ledger-Confirm"])
                res = fn(self.w.api, tok, **args)
            else:
                res = fn(self.w.api, **args)
        except LedgerRefused as e:
            return Outcome(REFUSED, code=str(e))
        return Outcome("unknown") if name in self.lose else Outcome(COMMITTED, result=res)


@pytest.fixture
def w():
    return V3World()


def quote(w, qid="9f1c2d3e-0000-4000-8000-000000000001", n=2, prompt="a red kite"):
    return Quote(qid, "p1", H("quote"), "", tuple(Shot(f"{prompt} {i}", 15) for i in range(n)),
                 w.clock() + timedelta(hours=2))


def test_preview_then_approve_binds_quote_payloads_endpoint_and_stages_rows(w):
    q, api, table = quote(w), Api(w), Rows()
    pv = st.preview(api, q, w.clock())
    assert set(pv) == {"objects", "values", "confirm", "cutoff"} and api.calls == ["prepare_build"]
    assert w.acct()["exposureNano"] == "0" and w.ledger._get("approval:" + q.quote_id) is None    # nothing is held
    out = st.approve(PayloadRows(table, clock=w.clock), api, q, cutoff=pv["cutoff"], confirm=pv["confirm"],
                     owner_token="tok")
    assert out == {"state": "approved", "approval_id": q.quote_id}
    appr = w.ledger._get("approval:" + q.quote_id)
    assert appr["quoteDigest"] == q.quote_digest and appr["endpoint"] == ENDPOINT
    assert sorted(k for (_, k) in table.rows) == [f"item:{q.quote_id}:000", f"item:{q.quote_id}:001"]
    assert w.ledger._get(f"item:{q.quote_id}:001")["logicalShotId"] == f"{q.quote_id}:002"


def test_any_change_after_preview_is_a_confirm_mismatch_never_a_silent_reprice(w):
    q, api = quote(w), Api(w)
    pv = st.preview(api, q, w.clock())
    changed = quote(w, prompt="a blue kite")
    with pytest.raises(st.StudioHeld) as e:
        st.approve(PayloadRows(Rows(), clock=w.clock), api, changed, cutoff=pv["cutoff"], confirm=pv["confirm"],
                   owner_token="tok")
    assert str(e.value) == "confirm_mismatch"
    row = w.ledger._get("approval:" + q.quote_id)          # 5.3: only the permanent "not approved" record
    assert row["tombstone"] is True and row["closeReason"] == "not_approved" and row["maxChargeNano"] == "0"


def test_an_unknown_approve_is_read_back_by_its_stable_operation_id(w):
    q = quote(w)
    api = Api(w, lose={"approve"})
    pv = st.preview(api, q, w.clock())
    out = st.approve(PayloadRows(Rows(), clock=w.clock), api, q, cutoff=pv["cutoff"], confirm=pv["confirm"],
                     owner_token="tok")
    assert out["state"] == "approved"                                  # committed, found through ``op``
    assert st.operation_id(q.quote_id, pv["confirm"]) == "approve:" + q.quote_id + ":" + pv["confirm"][:16]


def test_cancel_goes_to_the_ledger_first_and_tombstones_a_missing_approval(w):
    q, api = quote(w), Api(w)
    assert st.cancel(api, q.quote_id) == {"state": "cancelled", "approval_id": q.quote_id}
    with pytest.raises(st.StudioHeld) as e:                           # a late approve after the tombstone
        p2 = st.preview(api, q, w.clock())
        st.approve(PayloadRows(Rows(), clock=w.clock), api, q, cutoff=p2["cutoff"], confirm=p2["confirm"],
                   owner_token="tok")
    assert str(e.value) == "approval_exists"


def test_cancel_of_an_active_approval_reads_back_cancelled(w):
    q, api = quote(w), Api(w)
    pv = st.preview(api, q, w.clock())
    st.approve(PayloadRows(Rows(), clock=w.clock), api, q, cutoff=pv["cutoff"], confirm=pv["confirm"],
               owner_token="tok")
    assert st.cancel(api, q.quote_id)["state"] == "cancelled"
    assert w.ledger._get("approval:" + q.quote_id)["state"] == "cancelled"


def test_an_expired_quote_never_reaches_the_ledger(w):
    q = quote(w)
    api = Api(w)
    late = Quote(q.quote_id, q.project_id, q.quote_digest, "", q.shots, w.clock() - timedelta(seconds=1))
    with pytest.raises(st.StudioHeld) as e:
        st.preview(api, late, w.clock())
    assert str(e.value) == "quote_expired" and api.calls == []


def test_r184_mode_is_off_by_default(monkeypatch):
    import long_video_routes
    monkeypatch.delenv("R184_LONG_VIDEO_MODE", raising=False)
    assert long_video_routes._r184_mode() is False
    monkeypatch.setenv("R184_LONG_VIDEO_MODE", "1")
    assert long_video_routes._r184_mode() is True


def test_pilot_shapes_allow_exactly_the_body_studio_sends():
    from fal_capacity_ledger import spec_digest
    from fal_provider import one_clip_body
    shapes = st.pilot_shapes()
    for d in (5, 10, 15):
        spec = shapes[st.shape_for(d)]
        assert spec_digest(spec) is not None
        assert set(spec["allowed"]) == set(one_clip_body("p", d)) and spec["billing"]["duration"] == str(d)


def test_studio_prompts_are_exactly_the_5_2_2_compose_rule(w):
    from long_video_providers import compose_prompt
    for brief in ("", "shared brief"):
        q = Quote("9f1c2d3e-0000-4000-8000-000000000002", "p1", H("q2"), brief,
                  (Shot("one", 15), Shot("two", 15)), w.clock() + timedelta(hours=2))
        assert [s["body"]["prompt"] for s in st.ledger_shots(q)] == [compose_prompt(q, p) for p in (1, 2)]



def test_a_real_ten_minute_quote_is_approvable_and_the_cutoff_is_the_approval_window(w):
    """12-19 e2e finding: 5.2.2 quotes live 10 minutes; the ledger cutoff is 6 h, not the expiry.
    5.3: counted from when the quote was issued (here 1 minute ago), so every review of it agrees."""
    q = Quote("9f1c2d3e-0000-4000-8000-000000000003", "p1", H("q3"), "", (Shot("a", 15),),
              w.clock() + timedelta(minutes=9))
    pv = st.preview(Api(w), q, w.clock())
    assert pv["cutoff"] == (w.clock() - timedelta(minutes=1) + st.APPROVAL_WINDOW).isoformat()


def test_a_quote_that_expires_during_staging_creates_no_approval_fence_or_holds(w):
    """12-19 image-prep review H1: the quote passes Studio's check with 1 s left, staging takes 2 s,
    and the writer itself refuses the approval at the stored quote expiry. Nothing is created."""
    q = Quote("9f1c2d3e-0000-4000-8000-000000000004", "p1", H("q4"), "", (Shot("a", 15), Shot("b", 15)),
              w.clock() + timedelta(seconds=1))
    api = Api(w)
    pv = st.preview(api, q, w.clock())
    assert pv["values"]["quoteExpiresAt"] == q.expires_at.isoformat()          # bound into the confirmation
    holds_before = {k: dict(v) for k, v in w.ledger.rows.items()} if hasattr(w.ledger, "rows") else None
    fence_before = api.read("fence").result

    class SlowRows(PayloadRows):
        def put(self, *a, **k):
            w.clock.step(seconds=1)                                         # 2 shots: 2 s of staging
            return super().put(*a, **k)
    with pytest.raises(st.StudioHeld) as e:
        st.approve(SlowRows(Rows(), clock=w.clock), api, q, cutoff=pv["cutoff"], confirm=pv["confirm"],
                   owner_token="tok")
    assert str(e.value) == "quote_expired"
    row = w.ledger._get("approval:" + q.quote_id)          # 5.3: only the permanent "not approved" record
    assert row["tombstone"] is True and row["closeReason"] == "not_approved" and row["maxChargeNano"] == "0"
    assert all(w.ledger._get(f"item:{q.quote_id}:{i:03d}") is None for i in range(2))     # no items, no holds
    assert api.read("fence").result == fence_before is None
    if holds_before is not None:
        assert {k: dict(v) for k, v in w.ledger.rows.items()} == holds_before


def test_the_writer_refuses_a_quote_expiry_later_than_the_send_cutoff_or_missing(w):
    from test_r184_protocol_v3 import QUOTE
    shots = w.shots(1)
    from fal_capacity_ledger import _utc
    for bad in (None, "not-a-time", (_utc(w.cutoff()) + timedelta(seconds=1)).isoformat()):
        with pytest.raises(LedgerRefused) as e:
            w.ledger._approve_terms(w.acct(), approval_id="a9", lane="long-video", project="p1", cutoff=w.cutoff(),
                                    shots=shots, fresh_render=(), quote_digest=QUOTE, endpoint=ENDPOINT,
                                    quote_expires_at=bad)
        assert str(e.value) == "invalid_request"


@pytest.mark.parametrize("slow_key", ["approval:", "account"])
def test_a_slow_read_inside_the_writer_cannot_admit_an_expired_quote(w, monkeypatch, slow_key):
    """12-19 image-prep re-review H1: the quote has 1 s left when the writer starts; a writer-side
    read then takes 2 s. The writer rechecks right before its one batch: nothing is created."""
    q = Quote("9f1c2d3e-0000-4000-8000-000000000005", "p1", H("q5"), "", (Shot("a", 15),),
              w.clock() + timedelta(seconds=1))
    api = Api(w)
    pv = st.preview(api, q, w.clock())
    real_get, slowed = w.ledger._get, []

    def slow_get(key, *a, **k):
        if key.startswith(slow_key) and not slowed and "approve" in api.calls:
            slowed.append(key)
            w.clock.step(seconds=2)
        return real_get(key, *a, **k)
    monkeypatch.setattr(w.ledger, "_get", slow_get)
    with pytest.raises(st.StudioHeld) as e:
        st.approve(PayloadRows(Rows(), clock=w.clock), api, q, cutoff=pv["cutoff"], confirm=pv["confirm"],
                   owner_token="tok")
    monkeypatch.setattr(w.ledger, "_get", real_get)
    assert slowed and str(e.value) == "quote_expired"
    row = w.ledger._get("approval:" + q.quote_id)          # 5.3: only the permanent "not approved" record
    assert row["tombstone"] is True and row["closeReason"] == "not_approved" and row["maxChargeNano"] == "0" and w.ledger._get(f"item:{q.quote_id}:000") is None
    assert api.read("fence").result is None


def test_an_exact_committed_replay_still_returns_its_receipt_after_expiry(w):
    q = Quote("9f1c2d3e-0000-4000-8000-000000000006", "p1", H("q6"), "", (Shot("a", 15),),
              w.clock() + timedelta(seconds=5))
    api = Api(w, lose={"approve"})                                    # committed, outcome lost
    pv = st.preview(api, q, w.clock())
    assert st.approve(PayloadRows(Rows(), clock=w.clock), api, q, cutoff=pv["cutoff"], confirm=pv["confirm"],
                      owner_token="tok")["state"] == "approved"
    w.clock.step(seconds=30)
    api2 = Api(w)
    out = st.approve(PayloadRows(Rows(), clock=w.clock), api2, q, cutoff=pv["cutoff"], confirm=pv["confirm"],
                     owner_token="tok")
    assert out["state"] == "approved"
