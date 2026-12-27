"""R184 protocol v3 runtime: the adopter (§12, owner decision 12-18), the settlement v3 tick and the
collector's v3 rows. Offline: in-memory ledger, in-memory blobs, fake Fal reads. No Azure, no Fal."""
import hashlib
import json
import uuid
from datetime import timedelta

import pytest

import ledger_adopter as la
import ledger_settlement
from fal_capacity_ledger import LedgerRefused, archive_path, canonical_locators
from hosted_lv_fakes import MemContainer
from ledger_client import COMMITTED, REFUSED, Outcome
from ledger_writer_service import SAFE_FIELDS, V3_READS
from test_r184_protocol_v3 import ENDPOINT, V3World

CLIP = b"\x00\x00\x00\x18ftypmp42" + b"m" * 5000


class Direct:
    """The adopter's ledger client, over the in-memory ledger (wire shapes are covered elsewhere)."""

    def __init__(self, w, caller):
        self.w, self.caller, self.commands = w, caller, []

    def read(self, kind, body=None):
        try:
            if kind == "approval":
                row = self.w.ledger._get(body["key"])
                if row is None:
                    return Outcome(REFUSED, code="not_found")
                return Outcome(COMMITTED, result={k: row.get(k) for k in SAFE_FIELDS["approval"]})
            return Outcome(COMMITTED, result=V3_READS[kind](self.w.ledger, self.caller, body or {}))
        except LedgerRefused as e:
            return Outcome(REFUSED, code=str(e))

    def command(self, name, args):
        self.commands.append(name)
        a = dict(args)
        if name == "record_archive":
            a["sha256_hex"] = a.pop("sha256")
        try:
            return Outcome(COMMITTED, result=getattr(self.w.ledger, name)(self.caller, **a))
        except LedgerRefused as e:
            return Outcome(REFUSED, code=str(e))


class FakeFal:
    """Status and media reads only. Records every URL; there is no submit method to call."""

    def __init__(self, state="completed", media=CLIP):
        self.state, self.data, self.urls = state, media, []

    def status(self, url, rid):
        self.urls.append(("status", url))
        return self.state

    def media(self, url, rid):
        self.urls.append(("result", url))
        return self.data


def ok_clip(data, *, duration_s):
    assert duration_s == 5
    if not data.startswith(b"\x00\x00\x00\x18ftyp"):
        raise ValueError("not mp4")


@pytest.fixture
def w():
    return V3World()


@pytest.fixture
def box(tmp_path):
    return MemContainer("https://acct.blob.core.windows.net/media", tmp_path / "blobs")


def _sent(w, item="item:a1:000", rid=None):
    worker = w.worker()
    rid = rid or str(uuid.uuid4())
    i, res = w.send(worker, item)
    assert res["state"] == "sending"
    w.result(worker, i["attempt"], rid)
    return rid


def _shot(pos=1):
    return la.Shot("a1", "p1", pos, 5)


# ================================================================== adopter
def test_adopter_waits_for_a_bind_and_never_sends(w, box):
    w.approve("a1", w.shots(1))
    fal, client = FakeFal(), Direct(w, w.adopter)
    assert la.adopt_shot(client, fal, box, _shot(), validate=ok_clip) == (la.WAITING, "no_bind")
    assert fal.urls == [] and client.commands == [] and not hasattr(fal, "submit")
    assert not hasattr(la.FalReadPort, "submit")


def test_adopter_archives_once_with_verified_stored_bytes(w, box):
    w.approve("a1", w.shots(1))
    rid = _sent(w)
    fal, client = FakeFal(), Direct(w, w.adopter)
    state, why = la.adopt_shot(client, fal, box, _shot(), validate=ok_clip)
    assert (state, why) == (la.ARCHIVED, "recorded")
    s, r = canonical_locators(ENDPOINT, rid)
    assert fal.urls == [("status", s), ("result", r)]                     # the bind's URLs, byte-exact
    bind = w.ledger.read_bind(w.adopter, item_key="item:a1:000")
    key = archive_path("p1", "a1", 1, bind["bindId"])
    assert box.sha(key) == hashlib.sha256(CLIP).hexdigest()
    assert box.objects[key]["metadata"] == {"sha256": hashlib.sha256(CLIP).hexdigest(), "bindid": bind["bindId"]}
    assert sum(n for (name, _, n) in box.reads if name == key) == len(CLIP)        # B2: every stored byte
    rec = w.ledger.read_archive(w.adopter, item_key="item:a1:000")
    assert rec["blobEtag"] == box.objects[key]["etag"] and rec["sizeBytes"] == len(CLIP)
    # a second pass is a no-op: the receipt is the journal
    fal2 = FakeFal()
    assert la.adopt_shot(client, fal2, box, _shot(), validate=ok_clip) == (la.ARCHIVED, "receipt")
    assert fal2.urls == [] and box.uploads == 1


def test_adopter_running_and_failed_requests_never_archive(w, box):
    w.approve("a1", w.shots(1))
    _sent(w)
    client = Direct(w, w.adopter)
    assert la.adopt_shot(client, FakeFal("running"), box, _shot(), validate=ok_clip) == (la.RUNNING, "provider_running")
    assert la.adopt_shot(client, FakeFal("failed"), box, _shot(), validate=ok_clip) == (la.HELD, "provider_failed")
    assert box.objects == {} and "record_archive" not in client.commands


def test_adopter_holds_on_bad_media(w, box):
    w.approve("a1", w.shots(1))
    _sent(w)
    client = Direct(w, w.adopter)
    assert la.adopt_shot(client, FakeFal(media=b"<html>"), box, _shot(), validate=ok_clip)[0] == la.HELD
    assert box.objects == {}


def test_crash_after_write_before_receipt_resumes_from_the_stored_bytes(w, box):
    w.approve("a1", w.shots(1))
    _sent(w)
    bind = w.ledger.read_bind(w.adopter, item_key="item:a1:000")
    key = archive_path("p1", "a1", 1, bind["bindId"])
    la.archive_write_once(box, key, CLIP, bind["bindId"])                  # the crashed run's write
    client = Direct(w, w.adopter)
    assert la.adopt_shot(client, FakeFal(), box, _shot(), validate=ok_clip) == (la.ARCHIVED, "recorded")
    assert box.uploads == 1                                                # never overwritten


def test_a_different_blob_at_the_path_is_a_conflict_not_a_receipt(w, box):
    w.approve("a1", w.shots(1))
    _sent(w)
    bind = w.ledger.read_bind(w.adopter, item_key="item:a1:000")
    key = archive_path("p1", "a1", 1, bind["bindId"])
    la.archive_write_once(box, key, CLIP + b"x", bind["bindId"])           # other bytes already there
    client = Direct(w, w.adopter)
    assert la.adopt_shot(client, FakeFal(), box, _shot(), validate=ok_clip) == (la.HELD, "archive_conflict")
    with pytest.raises(LedgerRefused):
        w.ledger.read_archive(w.adopter, item_key="item:a1:000")


def test_stored_bytes_that_differ_from_their_metadata_are_caught_by_the_re_hash(w, box):
    w.approve("a1", w.shots(1))
    _sent(w)
    bind = w.ledger.read_bind(w.adopter, item_key="item:a1:000")
    key = archive_path("p1", "a1", 1, bind["bindId"])
    la.archive_write_once(box, key, CLIP, bind["bindId"])
    box.objects[key]["path"].write_bytes(CLIP[:-1] + b"z")                 # same size and metadata, other bytes
    client = Direct(w, w.adopter)
    assert la.adopt_shot(client, FakeFal(), box, _shot(), validate=ok_clip) == (la.HELD, "archive_conflict")


def test_bind_for_another_endpoint_or_with_moved_locators_holds(w, box):
    w.approve("a1", w.shots(1))
    _sent(w)
    bind = w.ledger.read_bind(w.adopter, item_key="item:a1:000")
    with pytest.raises(la.AdopterHeld):
        la.check_bind(dict(bind, endpoint="fal-ai/other"), _shot(), {"endpoint": ENDPOINT})
    with pytest.raises(la.AdopterHeld):
        la.check_bind(dict(bind, statusUrl=bind["statusUrl"] + "?x=1"), _shot(), {"endpoint": ENDPOINT})
    with pytest.raises(la.AdopterHeld):
        la.check_bind(bind, la.Shot("a1", "p1", 2, 5), {"endpoint": ENDPOINT})
    la.check_bind(bind, _shot(), {"endpoint": ENDPOINT})


def test_lost_receipt_acknowledgement_is_confirmed_by_read_back(w, box):
    w.approve("a1", w.shots(1))
    _sent(w)

    class LostAck(Direct):
        def command(self, name, args):
            super().command(name, args)
            return Outcome("unknown")
    assert la.adopt_shot(LostAck(w, w.adopter), FakeFal(), box, _shot(), validate=ok_clip) == (la.ARCHIVED, "confirmed")


# ================================================================== settlement v3 tick
def _settle(w):
    def call(name, body):
        try:
            return 200, {"result": getattr(w.ledger, name)(w.settle, **body)}
        except LedgerRefused as e:
            return 422, {"code": str(e)}
    return call


def test_settlement_v3_tick_records_terminal_finalizes_and_releases_the_fence(w):
    w.approve("a1", w.shots(1))
    rid = _sent(w)
    call = _settle(w)
    first = ledger_settlement.v3_tick(call)
    assert first["terminal"] == {} and first["finalized"] == {}
    assert first["fence"] in ("fence_not_releasable", {"released": False})          # the open shot holds it
    w.terminal(rid)
    w.bill(rid, 1.5)
    import test_r184_capacity_ledger as base
    base.release(w, rid)
    out = ledger_settlement.v3_tick(call)
    att = next(iter(out["terminal"]))
    assert out["terminal"] == {att: "recorded"} and out["finalized"] == {"item:a1:000": "final"}
    assert ledger_settlement.v3_tick(call)["terminal"] == {}                # durable: nothing left to do


def test_settlement_v3_tick_never_records_an_ambiguous_tag_join(w):
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i, _ = w.send(worker, "item:a1:000")                                   # sent, acknowledgement lost
    work = w.ledger.pending_terminal_work(w.settle)
    assert work == {"terminal": [], "finalize": []}


# ================================================================== collector v3 rows
def test_collector_publishes_reqterm_corr_and_recon_rows():
    from test_r184_ledger_evidence_source import FakePlatform, T0, by_kind, schema_ok, source
    import ledger_evidence_source as les
    rid, open_rid = str(uuid.uuid4()), str(uuid.uuid4())
    reqs = [{"request_id": rid, "endpoint_id": ENDPOINT, "started_at": les._iso(T0 - timedelta(minutes=9)),
             "sent_at": les._iso(T0 - timedelta(minutes=9)), "ended_at": les._iso(T0 - timedelta(minutes=5)),
             "status_code": 200},
            {"request_id": open_rid, "endpoint_id": ENDPOINT, "started_at": les._iso(T0 - timedelta(minutes=2)),
             "sent_at": les._iso(T0 - timedelta(minutes=2)), "ended_at": None}]
    src = source(FakePlatform(requests=reqs))
    src.context = {"freezeId": "f1", "freezeAt": les._iso(T0 - timedelta(minutes=30)), "epoch": 1,
                   "scopeKey": "scope", "teamCreatedAt": les._iso(T0 - timedelta(days=1)), "baselineAt": None}
    rows = src.rows(1, 5)
    assert all(schema_ok(r) for r in rows)
    term = by_kind(rows, "reqterm")
    assert [(r["key"], r["status_code"]) for r in term] == [("t-" + rid, 200)]     # only ended requests
    corr = {r["scanType"]: r for r in by_kind(rows, "corr")}
    assert corr["exposure"]["count"] == 2 and corr["observation"]["count"] == 2
    assert corr["exposure"]["key"] == "c-f1-exposure-g5" and corr["exposure"]["windowEnd"] == les._iso(T0)
    assert by_kind(rows, "recon") == []
    src.context = {"freezeId": None, "freezeAt": None, "epoch": None, "scopeKey": None,
                   "teamCreatedAt": les._iso(T0 - timedelta(days=1)), "baselineAt": les._iso(T0 - timedelta(hours=1))}
    rec = by_kind(src.rows(1, 6), "recon")
    assert len(rec) == 1 and json.loads(rec[0]["requestIds"]) == sorted([rid, open_rid])
    assert rec[0]["readStatus"] == "read" and rec[0]["key"] == "r-1-g6"


def test_collector_marks_a_failed_request_read_unread_never_zero():
    from test_r184_ledger_evidence_source import FakePlatform, T0, by_kind, source
    import ledger_evidence_source as les
    fake = FakePlatform()
    fake.fault["requests"] = "500"
    src = source(fake)
    src.context = {"freezeId": "f1", "freezeAt": les._iso(T0 - timedelta(minutes=30)), "epoch": 1,
                   "scopeKey": "scope", "teamCreatedAt": les._iso(T0 - timedelta(days=1)),
                   "baselineAt": les._iso(T0 - timedelta(hours=1))}
    rows = src.rows(1, 5)
    assert by_kind(rows, "reqterm") == []
    assert {r["readStatus"] for r in by_kind(rows, "corr") + by_kind(rows, "recon")} == {"unread"}


# ================================================================== attestation modes (§10.3)
def _challenge_world():
    w = V3World(activate=False)
    return w, w.challenge("activate")


def test_lane_worker_attests_the_key_it_loaded_without_sending():
    import ledger_worker_main as lwm
    w, ch = _challenge_world()
    env = {"STUDIO_FAL_RENDER_SECRET_VERSION": "v7", "LEDGER_DEPLOYMENT_IMAGE_DIGEST": "sha256:" + "a" * 64,
           "LEDGER_DEPLOYMENT_REVISION": "rev-3", "AZURE_CLIENT_ID": "lane-client"}
    client = Direct(w, w.lane)
    assert lwm.attest_render_main(client, "long-video", ch["challengeId"], lambda: "kid-9:s3cret", env) == "attested"
    payload = json.loads(w.ledger._get(f"att:{ch['challengeId']}:render")["payload"])
    assert payload == {"keyIdFp": hashlib.sha256(b"kid-9").hexdigest(), "vaultVersion": "v7",
                       "deployment": {"imageDigest": "sha256:" + "a" * 64, "revision": "rev-3", "clientId": "lane-client"}}
    assert "s3cret" not in json.dumps(payload) and client.commands == ["attest_render"]
    assert lwm.attest_render_main(client, "one-clip", ch["challengeId"], lambda: "k:s", env) == "lane_not_attestable"
    assert lwm.attest_render_main(client, "long-video", "nope", lambda: "k:s", env) == "challenge_unavailable"
    assert lwm.attest_render_main(Direct(w, w.lane), "long-video", ch["challengeId"], lambda: "k:s",
                                  {}) == "binding_incomplete"


class KeysPlatform:
    """The two reads the key-policy attestation makes, with the documented key-list shape only."""

    def __init__(self, keys, username):
        self.keys, self.username, self.calls = keys, username, []

    def __call__(self, method, url, headers, body, timeout):
        from urllib.parse import urlsplit
        path = urlsplit(url).path
        self.calls.append(path)
        assert method == "GET"
        if path == "/v1/account/billing":
            return 200, json.dumps({"username": self.username}).encode()
        if path == "/v1/keys":
            return 200, json.dumps({"keys": self.keys, "next_cursor": None, "has_more": False}).encode()
        return 404, b"{}"


def _key(kid, mode="custom", perms=("models:queue:submit",), **extra):
    return {"key_id": kid, "alias": kid, "created_at": "2026-12-18T00:00:00Z", "mode": mode,
            "expires_at": "2027-01-10T00:00:00Z", "permissions": list(perms), **extra}


def test_collector_attests_only_what_fals_key_list_reports():
    import ledger_jobs_main as ljm
    from ledger_evidence_source import FalReader
    from test_r184_protocol_v3 import ACCOUNT
    w, ch = _challenge_world()
    w.ledger.attest_render(w.lane, challenge_id=ch["challengeId"], nonce=ch["nonce"],
                           key_id_fp=hashlib.sha256(b"kid-9").hexdigest(), vault_version="v1",
                           deployment={"imageDigest": "i", "revision": "r", "clientId": "c"})
    import ledger_evidence_source as les
    username = "starving-man-design"
    plat = KeysPlatform([_key("kid-9"), _key("kid-r1", "preset", ("billing:read",))], username)
    reader = FalReader(plat, lambda: ("kid-123:secret-abcdefgh", "kid-456:secret-requests1"), clock=lambda: 0.0,
                       budget_seconds=60)
    w.observe(w.current_balance())
    w.recon()                                               # the same generation's reconciliation row
    out = ljm.collector_attest_main(Direct(w, w.collector), reader, account=ACCOUNT,
                                    challenge_id=ch["challengeId"], obs_gen=w.gen)
    assert out == "attested"
    pol = json.loads(w.ledger._get(f"att:{ch['challengeId']}:policy")["payload"])
    assert pol["found"] is True
    assert pol["effective"] == {"mode": "custom", "permissions": ["models:queue:submit"],
                                "expiresAt": "2027-01-10T00:00:00Z"}      # no model or IP fields from Fal
    assert pol["teamFp"] == les.account_fingerprint(username)               # another team's key list: refused later
    assert plat.calls == ["/v1/account/billing", "/v1/keys"]


def test_collector_attestation_needs_the_render_attestation_first():
    import ledger_jobs_main as ljm
    w, ch = _challenge_world()
    assert ljm.collector_attest_main(Direct(w, w.collector), None, account="a", challenge_id=ch["challengeId"],
                                     obs_gen=1) == "render_not_attested"


def test_activation_needs_the_owners_dashboard_attestation():
    w, ch = _challenge_world()
    w.attest(ch)
    w.dashboard_over = {"endpoints": None}                 # the owner did not supply the dashboard values
    with pytest.raises(LedgerRefused) as e:
        w.owner("record_activation", "recordActivation", ["challenge:" + ch["challengeId"]],
                w.activation_values(ch), challenge_id=ch["challengeId"])
    assert str(e.value).startswith("activation_")


# ================================================================== B5 deployment check
def _inv():
    import uuid as u
    def e(account, env, n, synthetic=False):
        return {"account": account, "environment": env, "audience": f"api://{u.UUID(int=n)}",
                "identity": str(u.UUID(int=100 + n)), "storageAccount": "st", "table": f"t{n}", "synthetic": synthetic}
    return [e("acct-real", "prod", 1), e("synthetic-a", "rehearsal", 2, True)]


def test_b5_passes_only_when_every_writer_runs_this_inventory_on_v3():
    from ledger_inventory import validate_inventory, verify_before_real_dispatch
    inv = _inv()
    d = validate_inventory(inv)
    ok = {e["audience"]: {"ok": True, "protocol": 3, "inventory": d} for e in inv}
    assert verify_before_real_dispatch(inv, ok) == d
    for bad in ({**ok, "api://extra": ok[inv[0]["audience"]]},                   # a writer outside the inventory
                {k: v for k, v in list(ok.items())[:1]},                           # a writer missing
                {**ok, inv[1]["audience"]: {"ok": True, "protocol": 3, "inventory": "0" * 64}},
                {**ok, inv[1]["audience"]: {"ok": True, "protocol": 2, "inventory": d}}):
        with pytest.raises(ValueError):
            verify_before_real_dispatch(inv, bad)


def test_b5_refuses_one_real_account_in_two_ledgers():
    from ledger_inventory import verify_before_real_dispatch
    inv = _inv()
    twin = dict(inv[0], environment="staging", audience="api://" + str(uuid.UUID(int=9)),
                identity=str(uuid.UUID(int=109)), table="t9")
    with pytest.raises(ValueError):
        verify_before_real_dispatch(inv + [twin], {})


# ================================================================== R184 assembly (real ffmpeg, offline)
def _assembly_setup(tmp_path):
    from datetime import datetime, timezone
    from uuid import UUID
    from long_video_plan import QuoteLimits, make_quote
    from long_video_providers import synthetic_media
    q = make_quote({"shots": [{"prompt": "offline fixture", "duration_s": 5}] * 2},
                   project_id=str(UUID(int=1)), owner_id=str(UUID(int=2)),
                   limits=QuoteLimits(120, 12, 1, 1200), now=datetime.now(timezone.utc))
    box = MemContainer("https://acct.blob.core.windows.net/media", tmp_path / "blobs")
    receipts = {}
    for pos in (1, 2):
        data = synthetic_media(pos, 5, str(tmp_path))
        bind_id = hashlib.sha256(f"b{pos}".encode()).hexdigest()
        key = archive_path("p1", q.quote_id, pos, bind_id)
        etag, size, digest = la.archive_write_once(box, key, data, bind_id)
        receipts[f"item:{q.quote_id}:{pos - 1:03d}"] = {"bindId": bind_id, "blobKey": key, "blobEtag": etag,
                                                         "sizeBytes": size, "sha256": digest}

    class Reads:
        def read(self, kind, body):
            if kind == "approval":
                return Outcome(COMMITTED, result={"state": "complete", "quoteDigest": q.quote_digest})
            r = receipts.get(body["item_key"])
            return Outcome(COMMITTED, result=r) if r else Outcome(REFUSED, code="not_found")
    return q, box, Reads(), receipts


def test_r184_assembly_uses_only_archive_receipts_and_stores_final_once(tmp_path):
    q, box, reads, _ = _assembly_setup(tmp_path)
    out = la.assemble_complete(reads, box, q, "p1", timeout_s=300)
    key = f"long-videos/p1/{q.quote_id}/final.mp4"
    assert out["blobKey"] == key and box.sha(key) == out["sha256"]
    again = la.assemble_complete(reads, box, q, "p1", timeout_s=300)          # idempotent: same bytes
    assert again["sha256"] == out["sha256"]


def test_r184_assembly_holds_when_an_archived_shot_was_replaced(tmp_path):
    q, box, reads, receipts = _assembly_setup(tmp_path)
    rec = receipts[f"item:{q.quote_id}:001"]
    box._put(rec["blobKey"], b"swapped", "video/mp4", {})                      # a new ETag
    with pytest.raises(la.AdopterHeld) as e:
        la.assemble_complete(reads, box, q, "p1", timeout_s=300)
    assert str(e.value) == "archive_replaced_or_missing"


def test_the_owners_confirmation_covers_the_dashboard_values():
    w, ch = _challenge_world()
    w.attest(ch)
    signed = w.activation_values(ch)                              # Scott confirms these dashboard values
    sent = dict(signed["dashboard"], ipAllowlist=["198.51.100.1"])   # something else arrives
    with pytest.raises(LedgerRefused) as e:
        w.ledger.record_activation(w.api, w.token("recordActivation", ["challenge:" + ch["challengeId"]], signed),
                                   operation_id="op-x", challenge_id=ch["challengeId"],
                                   dashboard_endpoints=sent["endpoints"], dashboard_ips=sent["ipAllowlist"],
                                   dashboard_evidence_sha256=sent["evidenceSha256"],
                                   dashboard_team_fp=sent["teamFp"], dashboard_key_id_fp=sent["keyIdFp"])
    assert str(e.value) == "confirm_mismatch"


def test_h2_a_tagged_only_billed_event_is_counted_and_refuses_the_baseline_or_activation():
    from test_r184_ledger_evidence_source import FakePlatform, T0, by_kind, ev, source
    import ledger_evidence_source as les
    rid = str(uuid.uuid4())
    plat = FakePlatform(tagged=[ev(rid, 3, tags={"vr-op": "tok"})])
    src = source(plat)
    src.context = {"freezeId": "f1", "freezeAt": les._iso(T0 - timedelta(minutes=30)), "epoch": 1,
                   "scopeKey": "scope", "teamCreatedAt": les._iso(T0 - timedelta(days=1)),
                   "baselineAt": les._iso(T0 - timedelta(hours=1))}
    rows = src.rows(1, 5)
    assert {r["scanType"]: r["count"] for r in by_kind(rows, "corr")} == {"exposure": 1, "observation": 1}
    assert json.loads(by_kind(rows, "recon")[0]["billedIds"]) == [rid]


def test_h2_a_failed_tagged_feed_makes_the_rows_unread():
    from test_r184_ledger_evidence_source import FakePlatform, T0, by_kind, source
    import ledger_evidence_source as les

    class Half(FakePlatform):
        def __call__(self, method, url, headers, body, timeout):
            if "billing-events" in url and "tagged-billed" in url:
                return 500, b"{}"
            return super().__call__(method, url, headers, body, timeout)
    src = source(Half())
    src.context = {"freezeId": "f1", "freezeAt": les._iso(T0 - timedelta(minutes=30)), "epoch": 1,
                   "scopeKey": "scope", "teamCreatedAt": les._iso(T0 - timedelta(days=1)),
                   "baselineAt": les._iso(T0 - timedelta(hours=1))}
    rows = src.rows(1, 5)
    assert {r["readStatus"] for r in by_kind(rows, "corr") + by_kind(rows, "recon")} == {"unread"}


def test_h4_the_collector_publishes_fals_key_list_during_a_freeze():
    from test_r184_ledger_evidence_source import FakePlatform, T0, USERNAME, by_kind, schema_ok, source
    import ledger_evidence_source as les

    class WithKeys(FakePlatform):
        def __call__(self, method, url, headers, body, timeout):
            if url.split("?")[0].endswith("/v1/keys"):
                return 200, json.dumps({"keys": [{"key_id": "kid-a", "alias": "a", "created_at": "x", "mode": "preset",
                                                  "expires_at": None, "permissions": ["billing:usage:read"]}],
                                        "next_cursor": None, "has_more": False}).encode()
            return super().__call__(method, url, headers, body, timeout)
    src = source(WithKeys())
    src.context = {"freezeId": "f1", "freezeAt": les._iso(T0 - timedelta(minutes=30)), "epoch": 1,
                   "scopeKey": "scope", "teamCreatedAt": les._iso(T0 - timedelta(days=1)), "baselineAt": None}
    [k] = by_kind(src.rows(1, 5), "keys")
    assert schema_ok(k) and k["readStatus"] == "read" and k["teamFp"] == les.account_fingerprint(USERNAME)
    assert json.loads(k["keys"]) == [{"keyIdFp": hashlib.sha256(b"kid-a").hexdigest(), "mode": "preset",
                                      "permissions": ["billing:usage:read"]}]


def test_h6_a_replaced_final_with_copied_metadata_never_gets_the_receipt(tmp_path):
    q, box, reads, _ = _assembly_setup(tmp_path)
    out = la.assemble_complete(reads, box, q, "p1", timeout_s=300)
    key = out["blobKey"]
    assert out["blobEtag"] == box.objects[key]["etag"]
    data = box.objects[key]["path"].read_bytes()
    box._put(key, data[:-1] + bytes([data[-1] ^ 1]), "video/mp4", {"sha256": out["sha256"]})   # same size + metadata
    with pytest.raises(la.AdopterHeld) as e:
        la.assemble_complete(reads, box, q, "p1", timeout_s=300)
    assert str(e.value) == "final_conflict"


# ================================================================== re-review follow-ons (8819656)
def test_h1_follow_on_conflicting_tag_rows_from_the_collector_hold_the_fence():
    """Collector to writer: Fal's tagged feed returns two disagreeing rows for request B under the
    attempt's tag. The collector must not drop them; the writer must not release on A alone."""
    from test_r184_ledger_evidence_source import FakePlatform, source, ev
    from test_r184_protocol_v3 import ACCOUNT
    w = V3World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    a, b = str(uuid.uuid4()), str(uuid.uuid4())
    i, _ = w.send(worker, "item:a1:000")
    w.result(worker, i["attempt"], a)
    w.clock.step(minutes=10)
    w.ledger.record_provider_terminal(w.settle, attempt_key=i["attempt"], request_id=a, status="COMPLETED",
                                      evidence_key=w.terminal(a))
    token = w.row(i["attempt"])["tagToken"]
    import test_r184_ledger_evidence_source as tes
    t0 = tes.T0
    tes.T0 = w.clock()                                            # the platform's "now" = the world's now
    try:
        plat = FakePlatform(tagged=[ev(b, 4, tags={"vr-op": token}), ev(b, 3, tags={"vr-op": token})])
        src = source(plat, account=ACCOUNT)
        src.reader.begin()                                        # the collector's tagged-feed read itself
        try:
            rows = src._tags(w.clock() - timedelta(hours=2), w.clock())
        finally:
            src.reader.end()
    finally:
        tes.T0 = t0
    assert [r["readComplete"] for r in rows] == [False] and rows[0]["request_id"] == b
    w.publish(*rows)
    w.ledger.cancel(w.api, approval_id="a1")
    with pytest.raises(LedgerRefused) as e:
        w.ledger.release_fence(w.settle)
    assert str(e.value) == "fence_not_releasable"


def test_h4_follow_on_a_fourth_key_seen_mid_freeze_breaks_it_for_good():
    from test_r184_protocol_v3 import H, _pre_baseline
    w = _pre_baseline()
    listing = [{"keyIdFp": k["keyIdFp"], "mode": "custom", "permissions": k["effectivePermissions"]}
               for k in w.scope_doc()["readKeys"]]
    w.publish(w.keys_row(listing=listing + [{"keyIdFp": H("rogue"), "mode": "preset",
                                              "permissions": ["models:requests:submit:*"]}], gen=w.gen - 1))
    assert w.row("freeze:" + w.freeze_id)["broken"] == "keys_extra"
    w.corroborate()                                               # a clean list at the last generation
    with pytest.raises(LedgerRefused) as e:
        w.baseline()
    assert str(e.value) == "freeze_broken"


@pytest.mark.parametrize("older_first", [True, False])
def test_h1_follow_on_2_conflicting_rows_straddling_the_send_hold_in_either_order(older_first):
    """Re-review 2: one disagreeing row before the send floor, one after; the collector keeps the
    first it saw (marked incomplete). Either order must hold the fence."""
    from test_r184_ledger_evidence_source import FakePlatform, source, ev
    from test_r184_protocol_v3 import ACCOUNT
    import test_r184_ledger_evidence_source as tes
    w = V3World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    a, b = str(uuid.uuid4()), str(uuid.uuid4())
    i, _ = w.send(worker, "item:a1:000")
    w.result(worker, i["attempt"], a)
    w.clock.step(minutes=10)
    w.ledger.record_provider_terminal(w.settle, attempt_key=i["attempt"], request_id=a, status="COMPLETED",
                                      evidence_key=w.terminal(a))
    token = w.row(i["attempt"])["tagToken"]
    t0, tes.T0 = tes.T0, w.clock()
    try:
        old, new = ev(b, 60, tags={"vr-op": token}), ev(b, 3, tags={"vr-op": token})   # 60 min ago: before the send
        plat = FakePlatform(tagged=[old, new] if older_first else [new, old])
        src = source(plat, account=ACCOUNT)
        src.reader.begin()
        try:
            rows = src._tags(w.clock() - timedelta(hours=2), w.clock())
        finally:
            src.reader.end()
    finally:
        tes.T0 = t0
    assert [r["readComplete"] for r in rows] == [False]
    w.publish(*rows)
    w.ledger.cancel(w.api, approval_id="a1")
    with pytest.raises(LedgerRefused) as e:
        w.ledger.release_fence(w.settle)
    assert str(e.value) == "fence_not_releasable"


def test_h1_re_review_3_two_polls_a_rejected_ambiguous_update_still_holds_the_fence():
    """Poll 1 stores B's older tag row (before the send floor). Poll 2 sees both versions and
    publishes B incomplete; the writer rejects the conflicting row (Stop latched) but records the
    ambiguity durably, so the fence never releases on A's proof alone."""
    from test_r184_ledger_evidence_source import FakePlatform, source, ev
    from test_r184_protocol_v3 import ACCOUNT
    import test_r184_ledger_evidence_source as tes
    w = V3World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    a, b = str(uuid.uuid4()), str(uuid.uuid4())
    i, _ = w.send(worker, "item:a1:000")
    w.result(worker, i["attempt"], a)
    w.clock.step(minutes=10)
    w.ledger.record_provider_terminal(w.settle, attempt_key=i["attempt"], request_id=a, status="COMPLETED",
                                      evidence_key=w.terminal(a))
    token = w.row(i["attempt"])["tagToken"]

    def poll(events):
        t0, tes.T0 = tes.T0, w.clock()
        try:
            src = source(FakePlatform(tagged=[ev(b, m, tags={"vr-op": token}) for m in events]), account=ACCOUNT)
            src.reader.begin()
            try:
                return src._tags(w.clock() - timedelta(hours=2), w.clock())
            finally:
                src.reader.end()
        finally:
            tes.T0 = t0
    first = poll([60])                                           # only the older row, before the send
    assert [r["readComplete"] for r in first] == [True]
    w.publish(*first)
    second = poll([60, 3])                                       # both versions: ambiguous
    assert [r["readComplete"] for r in second] == [False]
    out = w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=second)
    assert out["recorded"] == 0 and out["faults"]                # rejected, Stop latched
    assert w.row("tagamb:" + token)["requestId"] == b            # ... and the ambiguity is durable
    w.ledger.cancel(w.api, approval_id="a1")
    with pytest.raises(LedgerRefused) as e:
        w.ledger.release_fence(w.settle)
    assert str(e.value) == "fence_not_releasable"


def test_h1_re_review_4_an_unrelated_conflict_in_the_batch_keeps_the_incomplete_tag_as_a_blocker():
    w = V3World()
    w.approve("a1", w.shots(1))
    worker = w.worker()
    a, b = str(uuid.uuid4()), str(uuid.uuid4())
    i, _ = w.send(worker, "item:a1:000")
    w.result(worker, i["attempt"], a)
    w.clock.step(minutes=10)
    w.ledger.record_provider_terminal(w.settle, attempt_key=i["attempt"], request_id=a, status="COMPLETED",
                                      evidence_key=w.terminal(a))
    token = w.row(i["attempt"])["tagToken"]
    from test_r184_protocol_v3 import ACCOUNT, ENV
    stored = {"kind": "bill", "key": "other:r1", "request_id": "other", "accountFp": ACCOUNT, "env": ENV,
              "endpoint_id": "fal-ai/other", "cost_estimate_nano_usd": 1}
    w.publish(stored)
    incomplete = {"kind": "tag", "key": f"{token}:{b}", "token": token, "request_id": b,
                  "accountFp": stored["accountFp"], "env": stored["env"], "endpoint_id": "wan/v2.6/text-to-video",
                  "readComplete": False, "timestamp": w.clock().isoformat()}
    out = w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim,
                                    rows=[incomplete, dict(stored, cost_estimate_nano_usd=2)])   # unrelated collision
    assert out["recorded"] == 0 and out["faults"] == ["ev:bill:other:r1"]
    assert w.row("tagamb:" + token)["requestId"] == b
    w.ledger.cancel(w.api, approval_id="a1")
    with pytest.raises(LedgerRefused) as e:
        w.ledger.release_fence(w.settle)
    assert str(e.value) == "fence_not_releasable"


def test_re_review_4_the_collector_ends_each_v3_tick_with_its_tick_row():
    from test_r184_ledger_evidence_source import FakePlatform, T0, schema_ok, source
    import ledger_evidence_source as les
    ctx = {"freezeId": None, "freezeAt": None, "epoch": None, "scopeKey": None,
           "teamCreatedAt": les._iso(T0 - timedelta(days=1)), "baselineAt": les._iso(T0 - timedelta(hours=1))}
    src = source(FakePlatform())
    src.context = ctx
    rows = src.rows(1, 7)
    assert rows[-1]["kind"] == "tick" and schema_ok(rows[-1]) and rows[-1]["key"] == "d-1-g7"
    assert rows[-1]["tagsRead"] is True

    class NoTags(FakePlatform):
        def __call__(self, method, url, headers, body, timeout):
            if "billing-events" in url and "tagged-billed" in url:
                return 500, b"{}"
            return super().__call__(method, url, headers, body, timeout)
    src = source(NoTags())
    src.context = ctx
    assert src.rows(1, 7)[-1]["tagsRead"] is False
