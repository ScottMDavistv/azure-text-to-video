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
          uti=None, iat=None, iss_tid=None, kid="k1"):
    now = int(time.time()) if iat is None else iat
    claims = {"iss": f"https://login.microsoftonline.com/{iss_tid or tid}/v2.0", "aud": aud, "tid": tid, "oid": oid,
              "iat": now, "exp": now + exp}
    if roles is not None:
        claims["roles"] = roles
    if scp is not None:
        claims["scp"], claims["azp"], claims["uti"] = scp, azp or STUDIO, uti or uuid.uuid4().hex[:22]
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})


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
    client = TestClient(create_app(w.ledger, cfg, jwks), headers=ledger_hdr(w))
    return w, client


def ledger_hdr(w):
    return {"X-Ledger-Account": w.ledger.account, "X-Ledger-Environment": w.ledger.env}


def hdr(role, oid=None, **kw):
    oid = oid or {ROLE_API: API_OID, ROLE_SETTLE: SETTLE_OID, ROLE_COLLECT: COLLECT_OID,
                  ROLE_DISPATCH["long-video"]: LONG_OID, ROLE_DISPATCH["one-clip"]: ONECLIP_OID}[role]
    return {"Authorization": "Bearer " + token([role], oid=oid, **kw)}


def owner_hdr(w, command, object_ids, values, **kw):
    h = hdr(ROLE_API)
    h["X-Ledger-Owner-Token"] = token(None, oid=OWNER_OID, scp="Ledger.Owner", **kw)
    h["X-Ledger-Confirm"] = confirm_hash(command, w.ledger.account, w.ledger.env, object_ids, values)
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
    mine = client.post("/v1/read/attempt", headers=hdr(long_role), json={"key": intent["attempt"], "execution_id": ex})
    assert mine.status_code == 200 and "tagToken" not in mine.json()["result"]
    assert "sendCommandId" not in mine.json()["result"]
    theirs = client.post("/v1/read/attempt", headers=hdr(ROLE_DISPATCH["one-clip"]),
                         json={"key": intent["attempt"], "execution_id": ex})
    assert theirs.status_code == 422 and theirs.json() == {"code": "not_found"}   # same as missing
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
    report = settlement_tick(_settle_call(client))
    assert report == {"req-M": {"repliedReleasedNano": 1 * base.USD, "replyLost": False, "complete": True,
                                "remaining": 0}}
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
    assert int(w.acct()["unmatchedNano"]) == 0
    # the committed chunk's reply was lost: the report says so instead of posing as a receipt
    assert result["req-R"]["replyLost"] is True and result["req-R"]["complete"] is True
    assert result["req-R"]["repliedReleasedNano"] in (0, int(0.5 * base.USD))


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
    down = TestClient(create_app(w.ledger, cfg, jwks), headers=ledger_hdr(w))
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


# ============================================================================ step-2a review fixes (step 2b)
def _second_writer(w, account="acct-fp-2"):
    """Another writer over its own table for a different Fal account, same identity pins."""
    w2 = base.World(balance_usd=20)
    w2.clock.t = datetime.now(timezone.utc).replace(microsecond=0)
    w2.observe(20)
    w2.ledger.account = account
    w2.ledger.owner_oids = frozenset({OWNER_OID})
    jwks = MagicMock()
    jwks.get_signing_key_from_jwt.return_value = MagicMock(key=KEY.public_key())
    cfg = WriterConfig(tenant=TENANT, audience=AUDIENCE, studio_client_id=STUDIO, owner_oids=[OWNER_OID],
                       role_oids={ROLE_API: [API_OID], ROLE_DISPATCH["long-video"]: [LONG_OID]})
    return w2, TestClient(create_app(w2.ledger, cfg, jwks))


def test_one_owner_approval_cannot_be_replayed_on_another_account(svc):
    """Step-2a High: the identical signed request is refused by a writer for another account."""
    w, client = svc
    w2, client2 = _second_writer(w)
    shots = w.shots(1)
    total = base.shot_bound_nano(15, "0.10", int(1.5 * base.USD))
    cutoff = (w.clock() + timedelta(days=1)).isoformat()
    values = {"lane": "long-video", "project": "p1", "cutoff": cutoff, "maxChargeNano": str(total),
              "shots": [[s["logicalShotId"], s["digest"], s["shape"], 15, base.SPEC_DIGEST] for s in shots],
              "freshRender": []}
    h = {**owner_hdr(w, "approve", ["approval:a1", shots[0]["logicalShotId"]], values), **ledger_hdr(w)}
    body = {"approval_id": "a1", "lane": "long-video", "project": "p1", "cutoff": cutoff, "shots": shots}
    assert client.post("/v1/commands/approve", headers=h, json=body).status_code == 200
    # 1. the unchanged request (still naming account 1) is refused before any ledger access
    r = client2.post("/v1/commands/approve", headers=h, json=body)
    assert r.status_code == 421 and r.json() == {"code": "wrong_ledger"}
    # 2. even re-addressed to account 2, the Admin's confirmation was for account 1
    r = client2.post("/v1/commands/approve", headers={**h, **ledger_hdr(w2)}, json=body)
    assert r.status_code == 422 and r.json()["code"] == "confirm_mismatch"
    assert w2.ledger._get("approval:a1") is None and w2.ledger._get("uti:" + "x") is None


@pytest.mark.parametrize("extra", [
    {}, {"X-Ledger-Account": "acct-fp-other"}, {"X-Ledger-Environment": "staging"},
])
def test_requests_must_name_this_account_and_environment(svc, extra):
    w, client = svc
    h = {**hdr(ROLE_API), **ledger_hdr(w), **extra}
    if not extra:
        h = {k: v for k, v in h.items() if not k.startswith("X-Ledger-")}
        bare = TestClient(client.app)                         # no default ledger headers
        r = bare.post("/v1/commands/stop", headers=h, json={})
    else:
        r = client.post("/v1/commands/stop", headers=h, json={})
    assert r.status_code == 421 and r.headers["cache-control"] == "no-store"
    assert w.acct()["dispatchStopped"] is False


def test_worker_reads_are_bound_to_execution_and_lane(svc):
    """Step-2a Medium: no read of an earlier execution's attempt or another lane's rows."""
    w, client = svc
    approve(w, client)
    long_role, oc_role = ROLE_DISPATCH["long-video"], ROLE_DISPATCH["one-clip"]
    ex = lane(client)
    att = cmd(client, "create_intent", hdr(long_role), {"item_key": "item:a1:000", "execution_id": ex}).json()["result"]
    read = lambda kind, role, body: client.post(f"/v1/read/{kind}", headers=hdr(role), json=body)
    assert read("attempt", long_role, {"key": att["attempt"], "execution_id": ex}).status_code == 200
    # a later execution under the same identity knows the key but not the issuing execution
    later = read("attempt", long_role, {"key": att["attempt"], "execution_id": "later-execution"})
    missing = read("attempt", long_role, {"key": "attempt:none:01", "execution_id": "later-execution"})
    assert later.status_code == missing.status_code == 422 and later.json() == missing.json()
    assert read("attempt", long_role, {"key": att["attempt"]}).status_code == 400   # execution id required
    # the one-clip worker cannot see long-video rows, and they look missing
    for kind, key in (("item", "item:a1:000"), ("approval", "a1")):
        assert read(kind, long_role, {"key": key}).status_code == 200
        r = read(kind, oc_role, {"key": key})
        assert r.status_code == 422 and r.json() == {"code": "not_found"}
    # the collector is refused before any lookup: existing and missing keys answer alike
    a = read("item", ROLE_COLLECT, {"key": "item:a1:000"})
    b = read("item", ROLE_COLLECT, {"key": "item:zz:999"})
    assert a.status_code == b.status_code == 403 and a.json() == b.json()


def test_http_contract_holds_at_the_boundary(svc, monkeypatch):
    """Step-2a Medium: nested validation, strict JSON, streaming limit, no-store everywhere."""
    w, client = svc
    stopped = lambda: w.acct()["dispatchStopped"]
    h = owner_hdr(w, "approve", ["approval:a1"], {})
    r = client.post("/v1/commands/approve", headers=h, json={"approval_id": "a1", "lane": "long-video",
                                                             "project": "p1", "cutoff": "c", "shots": [{}]})
    assert r.status_code == 400 and r.headers["cache-control"] == "no-store"
    r = client.post("/v1/commands/approve", headers=h, json={"approval_id": "a1", "lane": "moon",
                                                             "project": "p1", "cutoff": "c", "shots": w.shots(1)})
    assert r.status_code == 400
    r = client.post("/v1/read/item", headers=hdr(ROLE_API), json=["item:a1:000"])
    assert r.status_code == 400 and r.headers["cache-control"] == "no-store"
    r = client.post("/v1/commands/cancel", headers={**hdr(ROLE_API), "content-type": "application/json"},
                    content=b'{"approval_id": "a1", "approval_id": "a2"}')
    assert r.status_code == 400 and r.json() == {"code": "bad_request"}
    r = client.post("/v1/commands/cancel", headers=hdr(ROLE_API), json={"approval_id": "x" * 201})
    assert r.status_code == 400
    r = client.post("/v1/commands/resolve_bill_anomaly", headers=hdr(ROLE_API),
                    json={"row_key": "k", "amount_nano": -1})
    assert r.status_code in (400, 401)                         # refused before the owner path
    for resp in (client.get("/nope"), client.get("/v1/commands/stop"), client.post("/v1/read/secrets", json={})):
        assert resp.status_code in (404, 405) and resp.headers["cache-control"] == "no-store"

    def chunks():                                              # no Content-Length: streamed
        for _ in range(40):
            yield b" " * 8192
    r = client.post("/v1/commands/stop", headers=hdr(ROLE_API), content=chunks())
    assert r.status_code == 413 and r.headers["cache-control"] == "no-store" and not stopped()

    def boom(*a, **k):
        raise RuntimeError("secret-detail-xyz")
    monkeypatch.setattr(w.ledger, "stop", boom)
    r = client.post("/v1/commands/stop", headers=hdr(ROLE_API), json={})
    assert r.status_code == 500 and r.json() == {"code": "internal"}
    assert r.headers["cache-control"] == "no-store" and "secret-detail-xyz" not in r.text


def _async_client(app):
    import httpx
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://writer")


@pytest.mark.parametrize("stall", ["storage", "keys"])
def test_stop_commits_while_ordinary_requests_are_stalled(svc, monkeypatch, stall):
    """Step-2a Medium: a saturated pool of stalled reads cannot delay Stop."""
    import threading
    import anyio
    import ledger_writer_service as service
    w, client = svc
    gate = threading.Event()
    app = client.app
    if stall == "storage":
        def slow_view(ledger):
            gate.wait(10)
            return {}
        monkeypatch.setattr(service, "_capacity_view", slow_view)
        slow_headers = {**hdr(ROLE_API), **ledger_hdr(w)}
    else:
        jwks = MagicMock()

        def keys(tok):
            if jwt.get_unverified_header(tok)["kid"] == "slow":
                gate.wait(10)
            return MagicMock(key=KEY.public_key())
        jwks.get_signing_key_from_jwt.side_effect = keys
        cfg = WriterConfig(tenant=TENANT, audience=AUDIENCE, studio_client_id=STUDIO, owner_oids=[OWNER_OID],
                           role_oids={ROLE_API: [API_OID]})
        app = create_app(w.ledger, cfg, jwks)
        slow_headers = {"Authorization": "Bearer " + token([ROLE_API], kid="slow"), **ledger_hdr(w)}

    async def main():
        async with _async_client(app) as ac:
            async with anyio.create_task_group() as tg:
                async def slow_read():
                    await ac.post("/v1/read/account", headers=slow_headers, json={})
                for _ in range(service.GENERAL_SLOTS + 4):
                    tg.start_soon(slow_read)
                await anyio.sleep(0.3)
                with anyio.fail_after(3):
                    r = await ac.post("/v1/commands/stop", headers={**hdr(ROLE_API), **ledger_hdr(w)}, json={})
                gate.set()
            return r
    try:
        r = anyio.run(main)
    finally:
        gate.set()
    assert r.status_code == 200 and w.acct()["dispatchStopped"] is True


def test_settlement_tick_reports_incomplete_work_at_the_chunk_cap(monkeypatch):
    import ledger_settlement
    monkeypatch.setattr(ledger_settlement, "MAX_CHUNKS_PER_REQUEST", 2)

    def call(name, body):
        if name == "pending_release_work":
            return 200, {"result": ["req-Z"]}
        return 200, {"result": {"released": "5", "remaining": 3}}
    report = ledger_settlement.settlement_tick(call)
    assert report == {"req-Z": {"repliedReleasedNano": 10, "replyLost": False, "complete": False, "remaining": 3}}


def test_settlement_tick_halts_on_identity_failure():
    import ledger_settlement
    with pytest.raises(ledger_settlement.SettlementHalt):
        ledger_settlement.settlement_tick(lambda n, b: (503, {"code": "identity_unavailable"}))
