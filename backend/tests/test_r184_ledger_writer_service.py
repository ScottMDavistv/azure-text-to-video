"""R184 step 2: the ledger writer HTTP service over the frozen step-1 ledger. Offline.

Tokens are real RS256 JWTs signed with a throwaway key; the JWKS client is a stub that returns
its public key. The ledger underneath is the in-memory MemTable world from the step-1 suite.
"""

import base64
from datetime import datetime, timedelta, timezone
import json
import time
import uuid
from unittest.mock import MagicMock

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
import jwt
import pytest

import test_r184_capacity_ledger as base
from fal_capacity_ledger import ROLE_API, ROLE_COLLECT, ROLE_DISPATCH, ROLE_SETTLE, confirm_hash
from ledger_writer_service import WriterConfig, create_app

TENANT = str(uuid.UUID(int=1))
APP_ID = str(uuid.UUID(int=2))
AUDIENCE = "api://" + APP_ID
STUDIO = str(uuid.UUID(int=3))
API_OID, SETTLE_OID, COLLECT_OID = (str(uuid.UUID(int=n)) for n in (10, 11, 12))
LONG_OID, ONECLIP_OID = str(uuid.UUID(int=13)), str(uuid.UUID(int=14))
OWNER_OID = str(uuid.UUID(int=20))
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class NowClock(base.Clock):
    """Real time (PyJWT checks iat/exp against it), advanced by the world's step()."""

    def __init__(self):
        # the world's setup polls for 61 minutes; start early so it ends at real time
        self.t = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=62)


def token(roles=None, *, oid=API_OID, scp=None, azp=None, aud=AUDIENCE, tid=TENANT, key=KEY, exp=600,
          uti=None, iat=None, iss_tid=None):
    now = int(time.time()) if iat is None else iat
    claims = {"iss": f"https://login.microsoftonline.com/{iss_tid or tid}/v2.0", "aud": aud, "tid": tid, "oid": oid,
              "iat": now, "exp": now + exp}
    if roles is not None:
        claims["roles"] = roles
    if scp is not None:
        claims["scp"], claims["azp"], claims["uti"] = scp, azp or STUDIO, uti or uuid.uuid4().hex[:22]
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})


@pytest.fixture
def svc(monkeypatch):
    monkeypatch.setattr(base, "Clock", NowClock)
    w = base.World(balance_usd=20)
    w.clock.t = datetime.now(timezone.utc).replace(microsecond=0)
    w.observe(20)                                  # a fresh reading at real time
    w.ledger.owner_oids = frozenset({OWNER_OID})
    jwks = MagicMock()
    jwks.get_signing_key_from_jwt.return_value = MagicMock(key=KEY.public_key())
    cfg = WriterConfig(tenant=TENANT, audience=AUDIENCE, studio_client_id=STUDIO, owner_oids=[OWNER_OID],
                       role_oids={ROLE_API: [API_OID], ROLE_SETTLE: [SETTLE_OID], ROLE_COLLECT: [COLLECT_OID],
                                  ROLE_DISPATCH["long-video"]: [LONG_OID],
                                  ROLE_DISPATCH["one-clip"]: [ONECLIP_OID]})
    client = TestClient(create_app(w.ledger, cfg, jwks))
    return w, client


def hdr(role, oid=None, **kw):
    oid = oid or {ROLE_API: API_OID, ROLE_SETTLE: SETTLE_OID, ROLE_COLLECT: COLLECT_OID,
                  ROLE_DISPATCH["long-video"]: LONG_OID, ROLE_DISPATCH["one-clip"]: ONECLIP_OID}[role]
    return {"Authorization": "Bearer " + token([role], oid=oid, **kw)}


def owner_hdr(w, command, object_ids, values, **kw):
    h = hdr(ROLE_API)
    h["X-Ledger-Owner-Token"] = token(None, oid=OWNER_OID, scp="Ledger.Owner", **kw)
    h["X-Ledger-Confirm"] = confirm_hash(command, base.ENV, object_ids, values)
    return h


def cmd(client, name, headers, body=None):
    return client.post(f"/v1/commands/{name}", headers=headers, json=body or {})


def approve(w, client, approval_id="a1", n=1):
    shots = w.shots(n)
    total = sum(base.shot_bound_nano(15, "0.10", int(1.5 * base.USD)) for _ in shots)
    cutoff = (w.clock() + timedelta(days=1)).isoformat()
    values = {"lane": "long-video", "project": "p1", "cutoff": cutoff, "maxChargeNano": str(total),
              "shots": [[s["logicalShotId"], s["digest"], s["shape"], 15, base.SPEC_DIGEST] for s in shots],
              "freshRender": []}
    h = owner_hdr(w, "approve", ["approval:" + approval_id] + [s["logicalShotId"] for s in shots], values)
    return cmd(client, "approve", h, {"approval_id": approval_id, "lane": "long-video", "project": "p1",
                                      "cutoff": cutoff, "shots": shots})


def lane(client, role=ROLE_DISPATCH["long-video"]):
    r = cmd(client, "acquire_lane_lock", hdr(role), {"lane": "long-video"})
    assert r.status_code == 200, r.text
    return r.json()["result"]["executionId"]


# ============================================================================ identity
def test_health_and_no_store(svc):
    w, client = svc
    r = client.get("/healthz")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("bad", [
    {}, {"Authorization": "Bearer garbage"}, {"Authorization": "Basic x"},
    {"Authorization": "Bearer " + token([ROLE_API], oid="not-a-uuid")},
    {"Authorization": "Bearer " + token([ROLE_API], aud="api://" + str(uuid.UUID(int=99)))},
    {"Authorization": "Bearer " + token([ROLE_API], tid=str(uuid.UUID(int=98)))},
    {"Authorization": "Bearer " + token([ROLE_API], tid=str(uuid.UUID(int=98)), iss_tid=TENANT)},
    {"Authorization": "Bearer " + token([ROLE_API], exp=-120)},
    {"Authorization": "Bearer " + token([ROLE_API], key=OTHER_KEY)},
])
def test_unauthenticated_calls_are_401_and_change_nothing(svc, bad):
    w, client = svc
    r = cmd(client, "stop", bad)
    assert r.status_code == 401
    assert w.acct()["dispatchStopped"] is False


@pytest.mark.parametrize("headers", [
    {"Authorization": "Bearer " + token([ROLE_API], scp="Ledger.Owner")},          # delegated on app header
    {"Authorization": "Bearer " + token([ROLE_API, ROLE_SETTLE])},                 # two roles
    {"Authorization": "Bearer " + token([ROLE_API], oid=str(uuid.UUID(int=77)))},  # unpinned caller
    {"Authorization": "Bearer " + token([ROLE_SETTLE], oid=SETTLE_OID)},           # wrong role for stop
    {"Authorization": "Bearer " + token(["Some.Other"], oid=API_OID)},
])
def test_forbidden_callers_are_403(svc, headers):
    w, client = svc
    r = cmd(client, "stop", headers)
    assert r.status_code == 403 and w.acct()["dispatchStopped"] is False


# ============================================================================ request shape
def test_unknown_command_bad_args_and_size_limits(svc):
    w, client = svc
    assert cmd(client, "drop_table", hdr(ROLE_API)).status_code == 404
    assert cmd(client, "cancel", hdr(ROLE_API), {"approval_id": "a1", "extra": 1}).status_code == 400
    assert cmd(client, "cancel", hdr(ROLE_API), {"approval_id": 5}).status_code == 400
    assert cmd(client, "cancel", hdr(ROLE_API), {}).status_code == 400
    r = client.post("/v1/commands/stop", headers=hdr(ROLE_API), content=b"{not json")
    assert r.status_code == 400
    r = client.post("/v1/commands/stop", headers=hdr(ROLE_API), content=b" " * (300 * 1024))
    assert r.status_code == 413


def test_errors_never_echo_tokens(svc):
    w, client = svc
    t = token([ROLE_API], oid=str(uuid.UUID(int=77)))
    r = cmd(client, "stop", {"Authorization": "Bearer " + t})
    assert t not in r.text and t[:40] not in r.text


# ============================================================================ owner commands
def test_owner_command_requires_admin_token_scope_client_and_confirm(svc):
    w, client = svc
    w.ledger.stop(w.api)
    v = int(w.acct()["stopVersion"])
    assert cmd(client, "resume", hdr(ROLE_API)).status_code == 401              # no owner token
    h = owner_hdr(w, "resume", ["account"], {"stopVersion": v}, azp=str(uuid.UUID(int=55)))
    assert cmd(client, "resume", h).status_code == 403                           # other client
    h = owner_hdr(w, "resume", ["account"], {"stopVersion": v})
    h["X-Ledger-Owner-Token"] = token(None, oid=OWNER_OID, scp="something.else")
    assert cmd(client, "resume", h).status_code == 403                           # no Ledger.Owner scope
    h = owner_hdr(w, "resume", ["account"], {"stopVersion": v})
    del h["X-Ledger-Confirm"]
    assert cmd(client, "resume", h).status_code == 400                           # no confirm hash
    h = owner_hdr(w, "resume", ["account"], {"stopVersion": v - 1})
    assert cmd(client, "resume", h).json() == {"code": "confirm_mismatch"}       # what the Admin saw differs
    h = owner_hdr(w, "resume", ["account"], {"stopVersion": v})
    assert cmd(client, "resume", h).status_code == 200
    assert w.acct()["dispatchStopped"] is False
    w.ledger.stop(w.api)
    h2 = owner_hdr(w, "resume", ["account"], {"stopVersion": v + 1})
    h2["X-Ledger-Owner-Token"] = h["X-Ledger-Owner-Token"]                       # reuse the same token
    r = cmd(client, "resume", h2)
    assert r.status_code == 422 and r.json()["code"] == "owner_token_used"


def test_non_owner_identity_with_owner_scope_is_refused(svc):
    w, client = svc
    w.ledger.stop(w.api)
    h = owner_hdr(w, "resume", ["account"], {"stopVersion": int(w.acct()["stopVersion"])})
    h["X-Ledger-Owner-Token"] = token(None, oid=str(uuid.UUID(int=66)), scp="Ledger.Owner")
    r = cmd(client, "resume", h)
    assert r.status_code == 422 and r.json()["code"] == "owner_required"


# ============================================================================ send path over HTTP
def test_send_path_authorization_once_and_replay_bound(svc):
    w, client = svc
    assert approve(w, client).status_code == 200
    long_role = ROLE_DISPATCH["long-video"]
    ex = lane(client)
    r = cmd(client, "create_intent", hdr(long_role), {"item_key": "item:a1:000", "execution_id": ex})
    assert r.status_code == 200, r.text
    intent = r.json()["result"]
    body = {"attempt_key": intent["attempt"], "command_id": intent["sendCommandId"],
            "payload_b64": base64.b64encode(base.P(0)).decode(), "execution_id": ex}
    first = cmd(client, "mark_sending", hdr(long_role), body)
    assert first.status_code == 200 and first.headers["cache-control"] == "no-store"
    auth = first.json()["result"]["authorization"]
    assert auth["endpoint"] == base.ENDPOINT and auth["nonce"]
    again = cmd(client, "mark_sending", hdr(long_role), body).json()["result"]
    assert "authorization" not in again and auth["nonce"] not in json.dumps(again)
    other = cmd(client, "mark_sending", hdr(long_role), {**body, "execution_id": "another-execution"})
    assert other.status_code == 422
    # the one-clip worker cannot act on a long-video attempt
    oc = cmd(client, "record_unknown", hdr(ROLE_DISPATCH["one-clip"]),
             {"attempt_key": intent["attempt"], "execution_id": ex})
    assert oc.status_code == 422


def test_bad_payload_encoding_is_400(svc):
    w, client = svc
    approve(w, client)
    ex = lane(client)
    r = cmd(client, "mark_sending", hdr(ROLE_DISPATCH["long-video"]),
            {"attempt_key": "attempt:x", "command_id": "c", "payload_b64": "not base64!!", "execution_id": ex})
    assert r.status_code == 400


def test_conflict_is_409_and_ambiguous_is_503(svc):
    w, client = svc
    approve(w, client)
    long_role = ROLE_DISPATCH["long-video"]
    ex = lane(client)
    intent = cmd(client, "create_intent", hdr(long_role), {"item_key": "item:a1:000", "execution_id": ex}).json()["result"]
    body = {"attempt_key": intent["attempt"], "command_id": intent["sendCommandId"],
            "payload_b64": base64.b64encode(base.P(0)).decode(), "execution_id": ex}
    w.table.before_batch = lambda ops: w.ledger.cancel(w.api, approval_id="a1")
    r = cmd(client, "mark_sending", hdr(long_role), body)
    assert r.status_code == 409 and r.json() == {"code": "concurrent_update", "retry": True}
    r = cmd(client, "mark_sending", hdr(long_role), body)
    assert r.status_code == 200 and r.json()["result"]["reason"] == "approval_inactive"
    w.table.lose_ack_after = lambda ops: True
    r = cmd(client, "stop", hdr(ROLE_API))
    assert r.status_code == 503 and r.json() == {"code": "outcome_unknown"}


# ============================================================================ reads, settlement, collector
def test_reads_are_role_scoped(svc):
    w, client = svc
    assert client.post("/v1/read/account", headers=hdr(ROLE_API), json={}).json()["result"]["baselineSet"] is True
    assert client.post("/v1/read/account", headers=hdr(ROLE_DISPATCH["long-video"]), json={}).status_code == 403
    approve(w, client)
    long_role = ROLE_DISPATCH["long-video"]
    ex = lane(client)
    intent = cmd(client, "create_intent", hdr(long_role), {"item_key": "item:a1:000", "execution_id": ex}).json()["result"]
    mine = client.post("/v1/read/attempt", headers=hdr(long_role), json={"key": intent["attempt"]})
    assert mine.status_code == 200 and "tagToken" not in mine.json()["result"]
    assert "sendCommandId" not in mine.json()["result"]
    theirs = client.post("/v1/read/attempt", headers=hdr(ROLE_DISPATCH["one-clip"]), json={"key": intent["attempt"]})
    assert theirs.status_code == 403
    assert client.post("/v1/read/item", headers=hdr(ROLE_COLLECT), json={"key": "item:a1:000"}).status_code == 403


def test_settlement_sweep_and_collector_over_http(svc):
    w, client = svc
    r = cmd(client, "pending_release_work", hdr(ROLE_SETTLE))
    assert r.status_code == 200 and r.json()["result"] == []
    epoch = w.epoch
    row = w.obs_row(str(20 * base.USD), json.dumps({}))
    r = cmd(client, "publish_evidence", hdr(ROLE_COLLECT), {"epoch": epoch, "rows": [row]})
    assert r.status_code == 200 and r.json()["result"]["recorded"] == 1
    r = cmd(client, "publish_evidence", hdr(ROLE_COLLECT), {"epoch": epoch - 1, "rows": [row]})
    assert r.status_code == 422 and r.json()["code"] == "epoch_stale"
    assert cmd(client, "publish_evidence", hdr(ROLE_API), {"epoch": epoch, "rows": [row]}).status_code == 403


def test_every_ledger_command_is_routed_or_deliberately_internal():
    import inspect
    from fal_capacity_ledger import Ledger
    from ledger_writer_service import COMMANDS
    public = {n for n, f in inspect.getmembers(Ledger, inspect.isfunction)
              if not n.startswith("_") and "caller" in inspect.signature(f).parameters}
    internal = {"apply_observations"}   # backstop folding; commands fold on demand
    assert public - internal == set(COMMANDS), public ^ set(COMMANDS)


# ============================================================================ settlement tick, keys, entrypoint
def _settle_call(client):
    def call(name, body):
        r = cmd(client, name, hdr(ROLE_SETTLE), body)
        return r.status_code, r.json()
    return call


def test_settlement_tick_releases_credited_holds_through_the_service(svc):
    from ledger_settlement import settlement_tick
    w, client = svc
    w.ledger.owner_oids = frozenset({OWNER_OID, base.OWNER})        # the direct-call helper approves as base.OWNER
    att = base._unknown_shot(w)
    for k in range(0, 100, 20):
        w.ledger.publish_evidence(w.collector, epoch=w.epoch, rows=[
            base._bill_row("req-M", f"req-M:{j:03d}", int(0.01 * base.USD)) for j in range(k, k + 20)])
    w.ledger.publish_evidence(w.collector, epoch=w.epoch, rows=[base._tag_row(w, att, "req-M")])
    assert settlement_tick(_settle_call(client)) == {"req-M": 1 * base.USD}
    assert settlement_tick(_settle_call(client)) == {}               # nothing left: idempotent
    assert int(w.acct()["unmatchedNano"]) == 0


def test_settlement_tick_retries_conflicts_and_unknown_outcomes(svc):
    from ledger_settlement import settlement_tick
    w, client = svc
    w.ledger.owner_oids = frozenset({OWNER_OID, base.OWNER})        # the direct-call helper approves as base.OWNER
    att = base._unknown_shot(w)
    w.ledger.publish_evidence(w.collector, epoch=w.epoch,
                              rows=[base._bill_row("req-R", "req-R:1", int(0.5 * base.USD))])
    w.ledger.publish_evidence(w.collector, epoch=w.epoch, rows=[base._tag_row(w, att, "req-R")])
    w.table.lose_ack_after = lambda ops: True                         # the first release's reply is lost
    result = settlement_tick(_settle_call(client))
    assert int(w.acct()["unmatchedNano"]) == 0 and result["req-R"] in (0, int(0.5 * base.USD))


def test_signing_key_outage_is_503_not_401(svc, monkeypatch):
    from ledger_writer_service import CachedJwks
    from project_signing_keys import KeyDependencyError
    w, client = svc

    class Down:
        def get(self, url, kid):
            raise KeyDependencyError("down")
    jwks = CachedJwks("https://login.microsoftonline.com/x/discovery/v2.0/keys", cache=Down())
    cfg = WriterConfig(tenant=TENANT, audience=AUDIENCE, studio_client_id=STUDIO, owner_oids=[OWNER_OID],
                       role_oids={ROLE_API: [API_OID]})
    down = TestClient(create_app(w.ledger, cfg, jwks))
    r = cmd(down, "stop", hdr(ROLE_API))
    assert r.status_code == 503 and r.json() == {"code": "identity_unavailable"}
    assert w.acct()["dispatchStopped"] is False


def test_entrypoint_fails_closed_without_configuration(monkeypatch):
    import ledger_writer_main
    for k in list(__import__("os").environ):
        if k.startswith("LEDGER_"):
            monkeypatch.delenv(k)
    with pytest.raises(KeyError):
        ledger_writer_main.build_app()


def test_config_rejects_unpinned_shapes_of_identity():
    for bad in (dict(tenant="not-a-uuid"), dict(audience="https://x"), dict(role_oids={"Ledger.Root": [API_OID]})):
        kw = dict(tenant=TENANT, audience=AUDIENCE, studio_client_id=STUDIO, owner_oids=[OWNER_OID],
                  role_oids={ROLE_API: [API_OID]})
        kw.update(bad)
        with pytest.raises(ValueError):
            WriterConfig(**kw)
