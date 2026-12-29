"""R184 protocol v3, offline end to end: one 8-shot long video through the REAL writer service and the
REAL ledger client, with the R184 lane worker as the only sender, the collector's evidence, the
settlement tick and the R184 adopter, plus fault injection. Fal is a fake that serves only documented
fields. Asserts exactly 8 POSTs, ever. No Azure, no Entra, no Fal, no spend."""
import json
import uuid
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

import ledger_adopter as la
import ledger_studio as st
import test_r184_capacity_ledger as base
from fal_capacity_ledger import ROLE_ADOPT_LONG, ROLE_API, ROLE_COLLECT, ROLE_DISPATCH, ROLE_SETTLE, canonical_locators
from hosted_lv_fakes import MemContainer
from ledger_client import LedgerClient
from ledger_payload_rows import PayloadRows
from ledger_settlement import settlement_tick
from ledger_worker_main import TablePayloadSource, run_lane
from ledger_writer_service import create_app
from test_r184_ledger_client import asgi_transport
from test_r184_ledger_studio import Api, Rows, quote
from test_r184_ledger_writer_service import (API_OID, AUDIENCE, COLLECT_OID, KEY, LONG_OID, ONECLIP_OID, OWNER_OID,
                                             SETTLE_OID, STUDIO, TENANT, WC, hdr, ledger_hdr)
from test_r184_protocol_v3 import DEPLOY, ENDPOINT, V3World

ADOPT_OID = str(uuid.UUID(int=15))
N = 8
FAL_KEY = "r:secret-render-key-1"        # key ID "r": the fingerprint the activation attested
BIND_ENV = {"STUDIO_FAL_RENDER_SECRET_VERSION": "v1", "LEDGER_DEPLOYMENT_IMAGE_DIGEST": None,
            "LEDGER_DEPLOYMENT_REVISION": None, "AZURE_CLIENT_ID": None}
CLIP = b"\x00\x00\x00\x18ftypmp42" + b"v" * 4000


class FalQueue:
    """Submit returns request_id plus the documented status/response URLs; status and result are read
    only at those URLs. Every POST is recorded: the test's central assertion is their count."""

    def __init__(self):
        self.posts, self.states = [], {}

    def post(self, url, headers, body, deadline):
        rid = str(uuid.uuid4())
        self.posts.append({"url": url, "body": body, "rid": rid})
        s, r = canonical_locators(ENDPOINT, rid)
        self.states[rid] = "IN_QUEUE"
        raw = json.dumps({"request_id": rid, "status_url": s, "response_url": r}).encode()
        return 200, raw, url[len("https://queue.fal.run"):]

    # the adopter's read port
    def status(self, url, rid):
        assert url == canonical_locators(ENDPOINT, rid)[0]
        return {"IN_QUEUE": "running", "COMPLETED": "completed"}[self.states[rid]]

    def media(self, url, rid):
        assert url == canonical_locators(ENDPOINT, rid)[1] and self.states[rid] == "COMPLETED"
        return CLIP


@pytest.fixture
def e2e(tmp_path, monkeypatch):
    from fal_capacity_ledger import spec_digest
    w = V3World()
    w.ledger.shapes = st.pilot_shapes()                         # the deployed shapes, generated from the real body
    monkeypatch.setattr(base, "SPEC_DIGEST", spec_digest(w.ledger.shapes[base.SHAPE]))
    w.observe(w.current_balance())                              # the collector prices the deployed spec
    w.recon()
    w.ledger.owner_oids = frozenset({OWNER_OID, base.OWNER})
    jwks = MagicMock()
    jwks.get_signing_key_from_jwt.return_value = MagicMock(key=KEY.public_key())
    cfg = WC(tenant=TENANT, audience=AUDIENCE, studio_client_id=STUDIO, owner_oids=[OWNER_OID],
             role_oids={ROLE_API: [API_OID], ROLE_SETTLE: [SETTLE_OID], ROLE_COLLECT: [COLLECT_OID],
                                  ROLE_DISPATCH["long-video"]: [LONG_OID], ROLE_DISPATCH["one-clip"]: [ONECLIP_OID],
                                  ROLE_ADOPT_LONG: [ADOPT_OID]})
    app = TestClient(create_app(w.ledger, cfg, jwks), headers=ledger_hdr(w))

    def client(role, oid=None):
        return LedgerClient("http://writer", account=w.ledger.account, environment=w.ledger.env,
                            token=lambda: hdr(role, oid=oid)["Authorization"][7:], transport=asgi_transport(app))
    box = MemContainer("https://acct.blob.core.windows.net/media", tmp_path / "blobs")
    return w, client, box


def _settle_call(client):
    c = client(ROLE_SETTLE)

    def call(name, body):
        o = c.command(name, body)
        if o.kind == "committed":
            return 200, {"result": o.result}
        return (422 if o.kind == "refused" else 503), {"code": o.code or o.kind}
    return call


def _approve_8(w, table):
    q = quote(w, n=N)
    api = Api(w)
    pv = st.preview(api, q, w.clock())
    assert st.approve(PayloadRows(table, clock=w.clock), api, q, cutoff=pv["cutoff"], confirm=pv["confirm"],
                      owner_token="t")["state"] == "approved"
    return q


def _lane(w, client, table, fal):
    env = dict(BIND_ENV, LEDGER_DEPLOYMENT_IMAGE_DIGEST=DEPLOY["imageDigest"],
               LEDGER_DEPLOYMENT_REVISION=DEPLOY["revision"], AZURE_CLIENT_ID=DEPLOY["clientId"])
    return run_lane(client(ROLE_DISPATCH["long-video"]), "long-video", TablePayloadSource(table, "long-video"),
                    read_fal_key=lambda: FAL_KEY, post=fal.post, binding_env=env)


def _collector_sees_end(w, rid):
    """What the collector publishes once Fal reports the request ended and billed: a reqterm row and
    the billing events (published through the ledger as the collector identity)."""
    w.terminal(rid)
    w.bill(rid, 1.5)


def test_eight_shots_end_to_end_with_faults_and_never_a_ninth_post(e2e):
    w, client, box = e2e
    table, fal = Rows(), FalQueue()
    q = _approve_8(w, table)
    adopter = client(ROLE_ADOPT_LONG, ADOPT_OID)
    settle = _settle_call(client)
    validate = lambda data, duration_s: None                     # noqa: E731  (media checks covered elsewhere)
    lost_ack_on = 3                                              # fault: the archive receipt reply is lost
    crash_on = 5                                                 # fault: crash after the write, before the receipt

    for pos in range(1, N + 1):
        before = len(fal.posts)
        _lane(w, client, table, fal)                             # sends exactly the next shot
        assert len(fal.posts) == before + 1, pos
        _lane(w, client, table, fal)                             # fault: a second worker run sends nothing
        assert len(fal.posts) == before + 1, pos
        rid = fal.posts[-1]["rid"]
        shot = la.Shot(q.quote_id, "p1", pos, 15, ENDPOINT)
        assert la.adopt_shot(adopter, fal, box, shot, validate=validate)[0] == la.RUNNING
        fal.states[rid] = "COMPLETED"
        _collector_sees_end(w, rid)
        settlement_tick(settle, v3=True)
        assert w.ledger._get(f"item:{q.quote_id}:{pos - 1:03d}")["state"] == "final", pos
        if pos == crash_on:
            bind = adopter.read("bind", {"item_key": shot.item_key}).result
            la.archive_write_once(box, la.archive_path("p1", q.quote_id, pos, bind["bindId"]), CLIP, bind["bindId"])
        if pos == lost_ack_on:
            real = adopter.command

            def lossy(name, args, **kw):
                real(name, args, **kw)
                from ledger_client import Outcome
                return Outcome("unknown")
            adopter.command = lossy
        state, why = la.adopt_shot(adopter, fal, box, shot, validate=validate)
        assert state == la.ARCHIVED, (pos, why)
        if pos == lost_ack_on:
            assert why == "confirmed"
            adopter.command = real

    # every shot final and archived; the approval complete; after one full collector tick, the fence
    # is released by settlement
    settlement_tick(settle, v3=True)
    w.collector_tick()
    settlement_tick(settle, v3=True)
    assert w.ledger._get("approval:" + q.quote_id)["state"] == "complete"
    assert w.ledger.read_fence(w.api) is None
    for _ in range(3):                                           # nothing left to send, ever
        _lane(w, client, table, fal)
    assert len(fal.posts) == N
    assert len({p["rid"] for p in fal.posts}) == N and box.uploads == N

    bodies = [json.loads(p["body"]) for p in fal.posts]
    assert [b["prompt"] for b in bodies] == [f"a red kite {i}" for i in range(N)]   # in order, exact bytes
    for pos in range(1, N + 1):
        rec = adopter.read("archive", {"item_key": f"item:{q.quote_id}:{pos - 1:03d}"})
        assert rec.committed and box.sha(rec.result["blobKey"]) == rec.result["sha256"]


def test_shot_two_is_never_sent_before_shot_one_is_final(e2e):
    w, client, box = e2e
    table, fal = Rows(), FalQueue()
    _approve_8(w, table)
    _lane(w, client, table, fal)
    for _ in range(3):
        _lane(w, client, table, fal)
    assert len(fal.posts) == 1                                   # predecessor_open holds shot 2


def test_a_failed_shot_stops_the_chain(e2e):
    w, client, box = e2e
    table, fal = Rows(), FalQueue()
    q = _approve_8(w, table)
    _lane(w, client, table, fal)
    rid = fal.posts[-1]["rid"]
    w.terminal(rid, code=500)                                    # Fal reports the request failed
    settlement_tick(_settle_call(client), v3=True)
    assert w.ledger._get(f"item:{q.quote_id}:000")["state"] == "unresolved"
    for _ in range(3):
        _lane(w, client, table, fal)
    assert len(fal.posts) == 1                                   # predecessor_failed: no replacement


def test_cancel_mid_run_stops_sending_and_the_fence_holds_until_drained(e2e):
    w, client, box = e2e
    table, fal = Rows(), FalQueue()
    q = _approve_8(w, table)
    _lane(w, client, table, fal)
    assert st.cancel(Api(w), q.quote_id)["state"] == "cancelled"
    for _ in range(3):
        _lane(w, client, table, fal)
    assert len(fal.posts) == 1
    settlement_tick(_settle_call(client), v3=True)
    assert w.ledger.read_fence(w.api) is not None                # shot 1 sent, not yet terminal
    rid = fal.posts[-1]["rid"]
    _collector_sees_end(w, rid)
    settlement_tick(_settle_call(client), v3=True)
    w.collector_tick()
    settlement_tick(_settle_call(client), v3=True)
    assert w.ledger.read_fence(w.api) is None                    # drained: provider-terminal, then released


def test_a_worker_whose_loaded_key_differs_from_the_activation_never_sends(e2e):
    w, client, box = e2e
    table, fal = Rows(), FalQueue()
    _approve_8(w, table)
    global FAL_KEY
    real, FAL_KEY = FAL_KEY, "other-key:secret-render-key-2"
    try:
        report = _lane(w, client, table, fal)
    finally:
        FAL_KEY = real
    assert fal.posts == [] and report["shots"][0]["detail"] == "aborted_unsent"   # the send binding


def test_h5_one_clip_is_refused_at_the_writers_http_boundary(e2e):
    w, client, box = e2e
    api = client(ROLE_API)
    body = {"approval_id": "oc1", "lane": "one-clip", "project": "p1",
            "cutoff": (w.clock() + __import__("datetime").timedelta(hours=1)).isoformat(),
            "shots": [{"logicalShotId": "s0", "digest": "0" * 64, "shape": base.SHAPE}]}
    got = api.read("approve_preview", body)
    assert got.kind == "refused" and got.code == "lane_disabled"


# ================================================================== 8 shots -> final.mp4 (adopter job, real ffmpeg)
def test_eight_shots_through_the_adopter_job_to_a_verified_final(e2e, tmp_path):
    """The backlog item from the v3 review: one 8-shot run from approval to final.mp4. Real writer
    service and ledger client; the lane worker sends; the collector's evidence and settlement close
    each shot; the ADOPTER JOB (ledger_adopter_main.tick) archives each shot and, once the approval
    is complete, assembles the final with real ffmpeg. 8 x 5 s synthetic clips. Exactly 8 POSTs."""
    import io
    from datetime import timezone as tz
    from uuid import UUID
    import ledger_adopter_main as lam
    from fal_capacity_ledger import spec_digest
    from long_video_plan import QuoteLimits, make_quote
    from long_video_providers import synthetic_media
    w, client, _ = e2e
    shapes = st.pilot_shapes()
    w.ledger.shapes = shapes

    def observe(balance_usd, **_):                               # the collector prices every pilot shape
        prices = {name: {"unit": "second", "unitPrice": "0.10", "specDigest": spec_digest(spec),
                         "estimateNano": int(0.1 * spec["units"] * base.USD)} for name, spec in shapes.items()}
        return w.publish(w.obs_row(str(int(balance_usd * base.USD)), json.dumps(prices)))
    w.observe = observe
    w.observe(w.current_balance())
    w.recon()

    quote = make_quote({"shots": [{"prompt": f"offline fixture shot {i}", "duration_s": 5} for i in range(N)]},
                       project_id=str(UUID(int=1)), owner_id=str(UUID(int=2)),
                       limits=QuoteLimits(120, 12, 1, 1200), now=w.clock(), quote_id=str(UUID(int=99)))
    table = Rows()
    api = Api(w)
    pv = st.preview(api, quote, w.clock())
    assert st.approve(PayloadRows(table, clock=w.clock), api, quote, cutoff=pv["cutoff"], confirm=pv["confirm"],
                      owner_token="t")["state"] == "approved"

    clips = [synthetic_media(p, 5, str(tmp_path)) for p in range(1, N + 1)]

    class Fal(FalQueue):
        def media(self, url, rid):
            super().media(url, rid)
            return clips[[p["rid"] for p in self.posts].index(rid)]
    fal = Fal()
    box = MemContainer("https://acct.blob.core.windows.net/media", tmp_path / "blobs")
    adopter = client(ROLE_ADOPT_LONG, ADOPT_OID)
    deps = {"fal": fal, "container": box, "load": lambda qid: quote, "validate": __import__("one_clip_media").validate_one_clip}
    settle = _settle_call(client)

    def adopter_run():
        code, report = lam.tick(adopter, deps["fal"], deps["container"], deps["load"], validate=deps["validate"])
        return code, report

    final = None
    for pos in range(1, N + 1):
        lane_report = _lane(w, client, table, fal)
        assert len(fal.posts) == pos, lane_report
        rid = fal.posts[-1]["rid"]
        code, rep = adopter_run()
        assert code == 0 and rep["shots"][-1]["state"] == la.RUNNING           # Fal still working
        fal.states[rid] = "COMPLETED"
        w.terminal(rid)
        w.bill(rid, 0.5)                                         # 5 s at $0.10/s: within the shot's hold
        settlement_tick(settle, v3=True)
        code, rep = adopter_run()
        assert code == 0, rep
        assert [s["state"] for s in rep["shots"]] == [la.ARCHIVED] * pos + ([] if pos == N else [la.WAITING])
        final = rep.get("final", final)
    assert final is not None and final["blobKey"] == f"long-videos/{quote.project_id}/{quote.quote_id}/final.mp4"
    assert box.sha(final["blobKey"]) == final["sha256"] and final["blobEtag"] == box.objects[final["blobKey"]]["etag"]
    for _ in range(3):
        _lane(w, client, table, fal)
    assert len(fal.posts) == N                                                   # never a 9th send
    # an owner-started assembly later returns the same verified final
    code, again = lam.assemble_only(adopter, box, deps["load"], quote.quote_id)
    assert code == 0 and again["final"]["sha256"] == final["sha256"]


def test_adopter_job_is_idle_without_a_fence_and_refuses_missing_settings(e2e):
    import io
    import ledger_adopter_main as lam
    w, client, box = e2e
    assert lam.tick(client(ROLE_ADOPT_LONG, ADOPT_OID), None, box, None, validate=None) == (0, {"idle": True})
    out = io.StringIO()
    assert lam.main([], env={}, out=out) == 3 and "missing setting" in out.getvalue()
