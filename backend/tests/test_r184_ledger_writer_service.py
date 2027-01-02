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


def token(roles=None, *, oid=API_OID, scp=None, azp=None, aud=APP_ID, tid=TENANT, key=KEY, exp=600,
          uti=None, iat=None, iss_tid=None, kid="k1"):
    now = int(time.time()) if iat is None else iat
    claims = {"iss": f"https://login.microsoftonline.com/{iss_tid or tid}/v2.0", "aud": aud, "tid": tid, "oid": oid,
              "iat": now, "exp": now + exp}
    if roles is not None:
        claims["roles"] = roles
    if scp is not None:
        claims["scp"], claims["azp"], claims["uti"] = scp, azp or STUDIO, uti or uuid.uuid4().hex[:22]
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})


APP_ID_B = str(uuid.UUID(int=4))
AUDIENCE_B = "api://" + APP_ID_B
ACCOUNT_B = "acct-fp-2"


WRITER_ID_A, WRITER_ID_B = str(uuid.UUID(int=30)), str(uuid.UUID(int=31))


def inventory():
    """The one deployment inventory (step-2b H1 / step-2c): one writer per account."""
    return [{"account": base.ACCOUNT, "environment": base.ENV, "audience": AUDIENCE, "identity": WRITER_ID_A,
             "storageAccount": "stledger", "table": "LvLedgerS522", "synthetic": False},
            {"account": ACCOUNT_B, "environment": base.ENV, "audience": AUDIENCE_B, "identity": WRITER_ID_B,
             "storageAccount": "stledger", "table": "LvLedgerB522", "synthetic": False}]


def WC(**kw):
    kw.setdefault("account", base.ACCOUNT)
    kw.setdefault("environment", base.ENV)
    kw.setdefault("inventory", inventory())
    return WriterConfig(**kw)


@pytest.fixture
def svc(monkeypatch):
    monkeypatch.setattr(base, "Clock", NowClock)
    w = base.World(balance_usd=20)
    w.clock.t = datetime.now(timezone.utc).replace(microsecond=0)
    w.observe(20)                                  # a fresh reading at real time
    w.ledger.owner_oids = frozenset({OWNER_OID})
    jwks = MagicMock()
    jwks.get_signing_key_from_jwt.return_value = MagicMock(key=KEY.public_key())
    cfg = WC(tenant=TENANT, audience=AUDIENCE, studio_client_id=STUDIO, owner_oids=[OWNER_OID],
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


@pytest.mark.parametrize("make", [      # step 3j: minted when the test runs, so only the intended
    lambda: {}, lambda: {"Authorization": "Bearer garbage"}, lambda: {"Authorization": "Basic x"},   # defect fails it
    lambda: {"Authorization": "Bearer " + token([ROLE_API], oid="not-a-uuid")},
    lambda: {"Authorization": "Bearer " + token([ROLE_API], aud="api://" + str(uuid.UUID(int=99)))},
    lambda: {"Authorization": "Bearer " + token([ROLE_API], tid=str(uuid.UUID(int=98)))},
    lambda: {"Authorization": "Bearer " + token([ROLE_API], tid=str(uuid.UUID(int=98)), iss_tid=TENANT)},
    lambda: {"Authorization": "Bearer " + token([ROLE_API], exp=-120)},
    lambda: {"Authorization": "Bearer " + token([ROLE_API], key=OTHER_KEY)},
], ids=["none", "garbage", "basic", "bad_oid", "bad_aud", "bad_tid", "bad_iss", "expired", "bad_key"])
def test_unauthenticated_calls_are_401_and_change_nothing(svc, make):
    w, client = svc
    r = cmd(client, "stop", make())
    assert r.status_code == 401
    assert w.acct()["dispatchStopped"] is False


@pytest.mark.parametrize("make", [      # step 3j: minted when the test runs, not at collection (600 s
    lambda: token([ROLE_API], scp="Ledger.Owner"),           # lifetime; the Azurite run is longer)
    lambda: token([ROLE_API, ROLE_SETTLE]),                  # two roles
    lambda: token([ROLE_API], oid=str(uuid.UUID(int=77))),   # unpinned caller
    lambda: token([ROLE_SETTLE], oid=SETTLE_OID),            # wrong role for stop
    lambda: token(["Some.Other"], oid=API_OID),
], ids=["delegated", "two_roles", "unpinned", "wrong_role", "other_role"])
def test_forbidden_callers_are_403(svc, make):
    w, client = svc
    r = cmd(client, "stop", {"Authorization": "Bearer " + make()})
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
    # 5.3 funding: the summary view is the API's alone; the plain read keeps its exact old shape
    summary = {"view": "summary", "project": "p1", "viewer": OWNER_OID}
    got = client.post("/v1/read/account", headers=hdr(ROLE_API), json=summary)
    assert got.status_code == 200 and "capacityNano" in got.json()["result"] and "baselineSet" in got.json()["result"]
    other = client.post("/v1/read/account", headers=hdr(ROLE_API), json={**summary, "viewer": str(uuid.UUID(int=99))})
    assert other.status_code == 422 and other.json()["code"] == "owner_required" and "Nano" not in other.text
    for role in (ROLE_SETTLE, ROLE_COLLECT, ROLE_DISPATCH["long-video"]):
        assert client.post("/v1/read/account", headers=hdr(role), json=summary).status_code == 403
    unsigned = {k: v for k, v in hdr(ROLE_API).items() if k != "Authorization"}
    assert client.post("/v1/read/account", headers=unsigned, json=summary).status_code == 401
    for bad in ({"view": "summary"}, {**summary, "view": "rows"}, {"view": "summary", "project": "p1"}, {**summary, "x": 1}, {"project": "p1"}, {**summary, "project": 1}):
        assert client.post("/v1/read/account", headers=hdr(ROLE_API), json=bad).status_code in (400, 422), bad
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
    r = cmd(client, "publish_evidence", hdr(ROLE_COLLECT), {"epoch": epoch, "rows": [row], "claim": w.claim})
    assert r.status_code == 200 and r.json()["result"]["recorded"] == 1
    r = cmd(client, "publish_evidence", hdr(ROLE_COLLECT), {"epoch": epoch - 1, "rows": [row], "claim": w.claim})
    assert r.status_code == 422 and r.json()["code"] == "epoch_stale"
    assert cmd(client, "publish_evidence", hdr(ROLE_API), {"epoch": epoch, "rows": [row], "claim": w.claim}).status_code == 403


def test_every_ledger_command_is_routed_or_deliberately_internal():
    import inspect
    from fal_capacity_ledger import Ledger
    from ledger_writer_service import COMMANDS
    public = {n for n, f in inspect.getmembers(Ledger, inspect.isfunction)
              if not n.startswith("_") and "caller" in inspect.signature(f).parameters}
    from ledger_writer_service import READ_ROLES
    internal = {"apply_observations",   # backstop folding; commands fold on demand
                "bind_status", "challenge_snapshot"}   # v3 helpers used by reads
    internal |= {"account_summary"}                      # read ``account``, view ``summary``
    internal |= {"ensure_account", "init_account"}       # 12-22: create-once at writer startup, not routed
    routed_reads = {"pending_items", "approve_preview", "owner_preview", "read_bind", "read_archive", "read_op", "read_challenge",
                    "read_fence", "read_activation", "read_freeze",
                    "read_final", "read_pending_finals", "read_builds", "read_build", "read_open_challenge",
                    "read_tag_floor", "read_key_policy", "read_coverage"}     # ledger methods served as reads
    assert {r[len("read_"):] if r.startswith("read_") else r for r in routed_reads} <= set(READ_ROLES)
    assert public - internal - routed_reads == set(COMMANDS), public ^ set(COMMANDS)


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
        w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=[
            base._bill_row("req-M", f"req-M:{j:03d}", int(0.01 * base.USD)) for j in range(k, k + 20)])
    w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=[base._tag_row(w, att, "req-M")])
    report = settlement_tick(_settle_call(client))
    assert report == {"expired": {}, "releases": {"req-M": {"repliedReleasedNano": 1 * base.USD, "replyLost": False,
                                                            "complete": True, "remaining": 0}}}
    assert settlement_tick(_settle_call(client)) == {"expired": {}, "releases": {}}   # idempotent
    assert int(w.acct()["unmatchedNano"]) == 0


def test_settlement_tick_retries_conflicts_and_unknown_outcomes(svc):
    from ledger_settlement import settlement_tick
    w, client = svc
    w.ledger.owner_oids = frozenset({OWNER_OID, base.OWNER})        # the direct-call helper approves as base.OWNER
    att = base._unknown_shot(w)
    w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim,
                              rows=[base._bill_row("req-R", "req-R:1", int(0.5 * base.USD))])
    w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=[base._tag_row(w, att, "req-R")])
    w.table.lose_ack_after = lambda ops: True                         # the first release's reply is lost
    result = settlement_tick(_settle_call(client))
    assert int(w.acct()["unmatchedNano"]) == 0
    # the committed chunk's reply was lost: the report says so instead of posing as a receipt
    assert result["releases"]["req-R"]["replyLost"] is True and result["releases"]["req-R"]["complete"] is True
    assert result["releases"]["req-R"]["repliedReleasedNano"] in (0, int(0.5 * base.USD))


def test_signing_key_outage_is_503_not_401(svc, monkeypatch):
    from ledger_writer_service import CachedJwks
    from project_signing_keys import KeyDependencyError
    w, client = svc

    class Down:
        def get(self, url, kid):
            raise KeyDependencyError("down")
    jwks = CachedJwks("https://login.microsoftonline.com/x/discovery/v2.0/keys", cache=Down())
    cfg = WC(tenant=TENANT, audience=AUDIENCE, studio_client_id=STUDIO, owner_oids=[OWNER_OID],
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
    inv = inventory()
    shared = [inv[0], {**inv[1], "audience": AUDIENCE}]
    for bad in (dict(tenant="not-a-uuid"), dict(audience="https://x"), dict(role_oids={"Ledger.Root": [API_OID]}),
                dict(inventory=shared),                               # two accounts, one audience
                dict(audience=AUDIENCE_B),                            # another account's audience
                dict(inventory=inventory()[1:]),                      # own account not pinned
                dict(inventory=[inv[0], {**inv[1], "identity": WRITER_ID_A}]),          # shared identity
                dict(inventory=[inv[0], {**inv[1], "table": "LvLedgerS522"}]),          # shared table
                # one real billing account in two environments: one balance, two ledgers
                dict(inventory=[inv[0], {**inv[1], "account": base.ACCOUNT, "environment": "rehearsal"}]),
                dict(inventory=[inv[0], {**inv[1], "synthetic": True}]),                # synthetic flag, real fp
                dict(inventory=[inv[0], {**inv[1], "account": "synthetic-x"}]),         # synthetic fp, no flag
                dict(inventory=[{**inv[0], "extra": 1}]), dict(inventory=[]),
                dict(account=""), dict(environment="")):
        kw = dict(tenant=TENANT, audience=AUDIENCE, studio_client_id=STUDIO, owner_oids=[OWNER_OID],
                  role_oids={ROLE_API: [API_OID]})
        kw.update(bad)
        with pytest.raises(ValueError):
            WC(**kw)


# ============================================================================ step-2a review fixes (step 2b)
def _second_writer(monkeypatch, *, audience=AUDIENCE_B):
    """Account B's own writer: its own ledger partition (a separate table, built for account B
    from the start), its own audience, the same tenant, Studio client and identity pins."""
    with monkeypatch.context() as m:
        m.setattr(base, "ACCOUNT", ACCOUNT_B)
        w2 = base.World(balance_usd=20)
        w2.clock.t = datetime.now(timezone.utc).replace(microsecond=0)
        w2.observe(20)
    assert w2.ledger.account == ACCOUNT_B and w2.table is not None
    w2.ledger.owner_oids = frozenset({OWNER_OID})
    jwks = MagicMock()
    jwks.get_signing_key_from_jwt.return_value = MagicMock(key=KEY.public_key())
    cfg = WC(tenant=TENANT, audience=audience, studio_client_id=STUDIO, owner_oids=[OWNER_OID],
             role_oids={ROLE_API: [API_OID], ROLE_DISPATCH["long-video"]: [LONG_OID]},
             account=ACCOUNT_B)
    return w2, TestClient(create_app(w2.ledger, cfg, jwks))


def test_one_owner_approval_cannot_be_replayed_on_another_account(svc, monkeypatch):
    """Step-2a High / step-2b H1: neither the signed request nor its tokens work on account B."""
    w, client = svc
    w2, client2 = _second_writer(monkeypatch)
    shots = w.shots(1)
    total = base.shot_bound_nano(15, "0.10", int(1.5 * base.USD))
    cutoff = (w.clock() + timedelta(days=1)).isoformat()
    values = {"lane": "long-video", "project": "p1", "cutoff": cutoff, "maxChargeNano": str(total),
              "shots": [[s["logicalShotId"], s["digest"], s["shape"], 15, base.SPEC_DIGEST] for s in shots],
              "freshRender": []}
    objects = ["approval:a1", shots[0]["logicalShotId"]]
    h = {**owner_hdr(w, "approve", objects, values), **ledger_hdr(w)}
    uti = jwt.decode(h["X-Ledger-Owner-Token"], options={"verify_signature": False})["uti"]
    body = {"approval_id": "a1", "lane": "long-video", "project": "p1", "cutoff": cutoff, "shots": shots}
    utis = lambda: sorted(r["RowKey"] for r in w2.table.rows.values() if str(r.get("RowKey", "")).startswith("uti:"))
    setup_utis = utis()                                      # the World's own setup owner tokens
    assert client.post("/v1/commands/approve", headers=h, json=body).status_code == 200
    assert w.ledger._get("uti:" + uti) is not None
    # 1. the unchanged request: the tokens are for account A's audience -> 401 at B
    assert client2.post("/v1/commands/approve", headers=h, json=body).status_code == 401
    # 2. re-addressed to B with a RECOMPUTED confirmation, reusing both signed tokens -> still 401
    h2 = {**h, **ledger_hdr(w2),
          "X-Ledger-Confirm": confirm_hash("approve", ACCOUNT_B, base.ENV, objects, values)}
    assert client2.post("/v1/commands/approve", headers=h2, json=body).status_code == 401
    # 3. tokens for B's audience but a confirmation for A: the hash binds the account
    hb = {**ledger_hdr(w2), "Authorization": "Bearer " + token([ROLE_API], aud=APP_ID_B),
          "X-Ledger-Owner-Token": token(None, oid=OWNER_OID, scp="Ledger.Owner", aud=APP_ID_B),
          "X-Ledger-Confirm": h["X-Ledger-Confirm"]}
    r = client2.post("/v1/commands/approve", headers=hb, json=body)
    assert r.status_code == 422 and r.json()["code"] == "confirm_mismatch"
    # nothing was written on B: no approval, no consumed owner token
    assert w2.ledger._get("approval:a1") is None and w2.ledger._get("uti:" + uti) is None
    assert utis() == setup_utis


def test_writer_refuses_a_ledger_for_another_account(svc):
    w, client = svc
    cfg = WC(tenant=TENANT, audience=AUDIENCE_B, studio_client_id=STUDIO, owner_oids=[OWNER_OID],
             role_oids={ROLE_API: [API_OID]}, account=ACCOUNT_B)
    with pytest.raises(ValueError):
        create_app(w.ledger, cfg, MagicMock())                  # config for B, ledger for A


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
        cfg = WC(tenant=TENANT, audience=AUDIENCE, studio_client_id=STUDIO, owner_oids=[OWNER_OID],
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
        if name == "pending_expiry_work":
            return 200, {"result": []}
        if name == "pending_release_work":
            return 200, {"result": ["req-Z"]}
        return 200, {"result": {"released": "5", "remaining": 3}}
    report = ledger_settlement.settlement_tick(call)
    assert report["releases"] == {"req-Z": {"repliedReleasedNano": 10, "replyLost": False, "complete": False,
                                            "remaining": 3}}


def test_settlement_tick_halts_on_identity_failure():
    import ledger_settlement
    with pytest.raises(ledger_settlement.SettlementHalt):
        ledger_settlement.settlement_tick(lambda n, b: (503, {"code": "identity_unavailable"}))


# ============================================================================ step-2b review fixes (step 2c)
def _writer_env(monkeypatch, **override):
    env = {"LEDGER_TENANT_ID": TENANT, "LEDGER_AUDIENCE": AUDIENCE,
           "LEDGER_ROLE_OIDS": json.dumps({ROLE_API: [API_OID]}), "LEDGER_OWNER_OIDS": json.dumps([OWNER_OID]),
           "LEDGER_STUDIO_CLIENT_ID": STUDIO, "LEDGER_ACCOUNT_FP": base.ACCOUNT, "LEDGER_ENVIRONMENT": base.ENV,
           "LEDGER_INVENTORY": json.dumps(inventory()), "AZURE_CLIENT_ID": WRITER_ID_A,
           "LEDGER_SHAPES": json.dumps(base.SPEC), "LEDGER_TAG_SECRET": "s" * 32}
    env.update(override)
    for k in list(__import__("os").environ):
        if k.startswith("LEDGER_") or k == "AZURE_CLIENT_ID":
            monkeypatch.delenv(k)
    for k, v in env.items():
        if v is not None:
            monkeypatch.setenv(k, v)


def test_entrypoint_builds_the_real_table_client_and_serves_a_command(monkeypatch):
    """Step-2b H2: the real build_app wires the configured table into the ledger."""
    import ledger_writer_main
    _writer_env(monkeypatch)
    w = base.World(balance_usd=20)
    service_client = MagicMock()
    service_client.return_value.get_table_client.return_value = w.table
    monkeypatch.setattr(ledger_writer_main, "TableServiceClient", service_client)
    credential = MagicMock(return_value="mi-credential")
    monkeypatch.setattr(ledger_writer_main, "ManagedIdentityCredential", credential)
    app = ledger_writer_main.build_app()
    service_client.return_value.get_table_client.assert_called_once_with("LvLedgerS522")
    credential.assert_called_once_with(client_id=WRITER_ID_A)         # explicit identity, no chain
    assert service_client.call_args.kwargs["credential"] == "mi-credential"
    kwargs = service_client.call_args.kwargs
    assert kwargs["endpoint"] == "https://stledger.table.core.windows.net"
    assert kwargs["connection_timeout"] == 2 and kwargs["read_timeout"] == 3 and kwargs["retry_total"] == 0
    # a command runs against that table through the real app (keys from a stub cache)
    import ledger_writer_service as service
    monkeypatch.setattr(service.CachedJwks, "get_signing_key_from_jwt",
                        lambda self, t: MagicMock(key=KEY.public_key()))
    r = TestClient(app, headers=ledger_hdr(w)).post("/v1/commands/stop", headers=hdr(ROLE_API), json={})
    assert r.status_code == 200 and w.acct()["dispatchStopped"] is True


@pytest.mark.parametrize("missing", ["LEDGER_INVENTORY", "AZURE_CLIENT_ID", "LEDGER_ACCOUNT_FP", "LEDGER_AUDIENCE"])
def test_entrypoint_fails_closed_without_each_setting(monkeypatch, missing):
    import ledger_writer_main
    _writer_env(monkeypatch, **{missing: None})
    service_client = MagicMock()
    monkeypatch.setattr(ledger_writer_main, "TableServiceClient", service_client)
    monkeypatch.setattr(ledger_writer_main, "ManagedIdentityCredential", MagicMock())
    with pytest.raises(KeyError):
        ledger_writer_main.build_app()
    service_client.assert_not_called()


def test_entrypoint_refuses_an_identity_that_is_not_its_inventory_entry(monkeypatch):
    import ledger_writer_main
    _writer_env(monkeypatch, AZURE_CLIENT_ID=WRITER_ID_B)              # account B's identity
    service_client = MagicMock()
    monkeypatch.setattr(ledger_writer_main, "TableServiceClient", service_client)
    monkeypatch.setattr(ledger_writer_main, "ManagedIdentityCredential", MagicMock())
    with pytest.raises(RuntimeError):
        ledger_writer_main.build_app()
    service_client.assert_not_called()


def test_stop_is_not_delayed_by_a_stalled_refresh_in_the_real_key_cache(svc):
    """Step-2b M1, with the production cache class: a refresh stalled on another key id
    neither delays Stop (cached key, no lock) nor lets a request through unchecked."""
    import threading
    import anyio
    from jwt.algorithms import RSAAlgorithm
    from ledger_writer_service import CachedJwks, writer_key_cache
    w, client = svc
    jwk = json.loads(RSAAlgorithm.to_jwk(KEY.public_key()))
    jwk.update(kid="k1", use="sig", alg="RS256")
    gate, calls = threading.Event(), []
    now = [1000.0]

    def loader(url):
        calls.append(url)
        if len(calls) > 1:                      # every refresh after the first stalls
            gate.wait(10)
        return {"keys": [jwk]}
    cache = writer_key_cache(loader=loader, clock=lambda: now[0])
    url = f"https://login.microsoftonline.com/{TENANT}/discovery/v2.0/keys"
    jwks = CachedJwks(url, cache=cache)
    cfg = WC(tenant=TENANT, audience=AUDIENCE, studio_client_id=STUDIO, owner_oids=[OWNER_OID],
             role_oids={ROLE_API: [API_OID]})
    app = create_app(w.ledger, cfg, jwks)
    cache.get(url, "k1")                        # primed
    now[0] += 31                                # past the refresh throttle, keys still valid
    unknown = {"Authorization": "Bearer " + token([ROLE_API], kid="rotated"), **ledger_hdr(w)}

    async def main():
        async with _async_client(app) as ac:
            async with anyio.create_task_group() as tg:
                results = []

                async def stalled():
                    results.append(await ac.post("/v1/commands/pause_admission", headers=unknown, json={}))
                tg.start_soon(stalled)          # holds the real refresh lock
                await anyio.sleep(0.3)
                assert cache.lock._lock.locked()
                with anyio.fail_after(2):
                    stop = await ac.post("/v1/commands/stop", headers={**hdr(ROLE_API), **ledger_hdr(w)}, json={})
                gate.set()
            return stop, results
    try:
        stop, results = anyio.run(main)
    finally:
        gate.set()
    assert stop.status_code == 200 and w.acct()["dispatchStopped"] is True
    assert results[0].status_code == 401            # the rotated, unknown key id is never accepted


def test_a_caller_needing_a_refresh_waits_a_bounded_time_and_fails_closed(monkeypatch):
    import threading
    import time as _time
    import ledger_writer_service as service
    from project_signing_keys import KeyDependencyError
    monkeypatch.setattr(service, "KEY_LOCK_WAIT_SECONDS", 0.3)
    cache = service.writer_key_cache(loader=lambda url: {"keys": []})
    cache.lock._lock.acquire()                     # a refresh that never finishes
    try:
        t0 = _time.monotonic()
        with pytest.raises(KeyDependencyError):
            cache.get("https://login.microsoftonline.com/x/discovery/v2.0/keys", "k1")
        assert _time.monotonic() - t0 < 2
    finally:
        cache.lock._lock.release()


def _recovery(client, role, body):
    return client.post("/v1/read/recovery", headers=hdr(role), json=body)


def test_recovery_view_after_a_lost_create_intent_reply(svc):
    """Step-2b M2: a worker whose create_intent reply was lost learns the attempt and the one
    command it may use; nothing sensitive is returned."""
    w, client = svc
    approve(w, client)
    long_role = ROLE_DISPATCH["long-video"]
    ex = lane(client)
    before = _recovery(client, long_role, {"item_key": "item:a1:000", "execution_id": ex}).json()["result"]
    assert before["activeAttempt"] is None and before["action"] == "none"
    w.table.lose_ack_after = lambda ops: True      # create_intent commits, its reply is lost
    r = cmd(client, "create_intent", hdr(long_role), {"item_key": "item:a1:000", "execution_id": ex})
    assert r.status_code == 503 and r.json() == {"code": "outcome_unknown"}
    w.table.lose_ack_after = None
    view = _recovery(client, long_role, {"item_key": "item:a1:000", "execution_id": ex}).json()["result"]
    assert view["activeAttempt"] and view["attemptState"] == "created" and view["ownExecution"] is True
    assert view["action"] == "abandon_attempt"
    text = json.dumps(view)
    att = w.ledger._get(view["activeAttempt"])
    for secret in (att["sendCommandId"], att["tagToken"], ex):
        assert secret not in text
    r = cmd(client, "abandon_attempt", hdr(long_role), {"attempt_key": view["activeAttempt"], "execution_id": ex})
    assert r.status_code == 200 and r.json()["result"]["state"] == "aborted_unsent"
    after = _recovery(client, long_role, {"item_key": "item:a1:000", "execution_id": ex}).json()["result"]
    assert after["action"] == "none"
    r = cmd(client, "create_intent", hdr(long_role), {"item_key": "item:a1:000", "execution_id": ex})
    assert r.status_code == 200, r.text                # a fresh attempt may follow


def test_recovery_view_for_a_replacement_execution(svc):
    w, client = svc
    approve(w, client)
    long_role = ROLE_DISPATCH["long-video"]
    ex1 = lane(client)
    att = cmd(client, "create_intent", hdr(long_role), {"item_key": "item:a1:000", "execution_id": ex1}).json()["result"]
    w.clock.step(minutes=11)                           # the first execution's lease ends
    ex2 = lane(client)
    view = _recovery(client, long_role, {"item_key": "item:a1:000", "execution_id": ex2}).json()["result"]
    assert view["ownExecution"] is False and view["action"] == "abort_stale_unsent"
    assert view["activeAttempt"] == att["attempt"]
    r = cmd(client, "abort_stale_unsent", hdr(long_role), {"attempt_key": att["attempt"], "execution_id": ex2})
    assert r.status_code == 200, r.text
    # the other lane and the collector see nothing
    r = _recovery(client, ROLE_DISPATCH["one-clip"], {"item_key": "item:a1:000", "execution_id": ex2})
    assert r.status_code == 422 and r.json() == {"code": "not_found"}
    assert _recovery(client, ROLE_COLLECT, {"item_key": "item:a1:000"}).status_code == 403
    assert _recovery(client, long_role, {"item_key": "item:a1:000"}).status_code == 400   # execution required


def test_recovery_view_never_offers_a_resend_after_sending(svc):
    w, client = svc
    approve(w, client)
    long_role = ROLE_DISPATCH["long-video"]
    ex = lane(client)
    intent = cmd(client, "create_intent", hdr(long_role), {"item_key": "item:a1:000", "execution_id": ex}).json()["result"]
    body = {"attempt_key": intent["attempt"], "command_id": intent["sendCommandId"],
            "payload_b64": base64.b64encode(base.P(0)).decode(), "execution_id": ex}
    assert cmd(client, "mark_sending", hdr(long_role), body).status_code == 200
    own = _recovery(client, long_role, {"item_key": "item:a1:000", "execution_id": ex}).json()["result"]
    assert own["attemptState"] == "sending" and own["action"] == "abandon_attempt"   # burns, never resends
    other = _recovery(client, long_role, {"item_key": "item:a1:000", "execution_id": "other"}).json()["result"]
    assert other["action"] == "settlement"
    assert "nonce" not in json.dumps(own) and "authorization" not in json.dumps(own)


@pytest.mark.parametrize("value", [b"9" * 5000, b"9" * 40, b"99999999999", b"12abc", b"-1"])
def test_boundary_rejects_malformed_content_length_without_crashing(svc, value):
    """Step-2b L1: header values are bounded before conversion; errors stay fixed and no-store."""
    from ledger_writer_service import Boundary
    w, client = svc
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(msg):
        sent.append(msg)

    async def app(scope, rcv, snd):
        raise AssertionError("must not reach the app")
    scope = {"type": "http", "method": "POST", "path": "/v1/commands/stop", "headers": [(b"content-length", value)]}
    import anyio
    anyio.run(Boundary(app), scope, receive, send)
    start = sent[0]
    assert start["status"] in (400, 413) and (b"cache-control", b"no-store") in start["headers"]


def test_boundary_rejects_conflicting_content_lengths_and_receive_errors(svc):
    from ledger_writer_service import Boundary
    import anyio
    for headers, rcv_error in (([(b"content-length", b"2"), (b"content-length", b"3")], False), ([], True)):
        sent = []

        async def receive():
            if rcv_error:
                raise RuntimeError("socket gone secret-xyz")
            return {"type": "http.request", "body": b"{}", "more_body": False}

        async def send(msg):
            sent.append(msg)

        async def app(scope, rcv, snd):
            raise AssertionError("must not reach the app")
        anyio.run(Boundary(app), {"type": "http", "method": "POST", "path": "/", "headers": headers}, receive, send)
        assert sent[0]["status"] == 400 and b"secret-xyz" not in sent[1]["body"]


# ============================================================================ step-2c review fixes (step 2d)
def test_entra_v2_tokens_carry_the_app_id_guid_as_audience(svc):
    """Step-2c High: v2 access tokens have aud = the API's application (client) ID GUID. App and
    owner tokens in that documented form are accepted; the api:// resource URI as aud is not."""
    w, client = svc
    w.ledger.stop(w.api)
    v = int(w.acct()["stopVersion"])
    h = owner_hdr(w, "resume", ["account"], {"stopVersion": v})
    for t in (h["Authorization"][7:], h["X-Ledger-Owner-Token"]):
        assert jwt.decode(t, options={"verify_signature": False})["aud"] == APP_ID
    assert cmd(client, "resume", h).status_code == 200
    assert cmd(client, "stop", {"Authorization": "Bearer " + token([ROLE_API], aud=AUDIENCE)}).status_code == 401
    w.ledger.stop(w.api)
    h = owner_hdr(w, "resume", ["account"], {"stopVersion": int(w.acct()["stopVersion"])})
    h["X-Ledger-Owner-Token"] = token(None, oid=OWNER_OID, scp="Ledger.Owner", aud=AUDIENCE)
    assert cmd(client, "resume", h).status_code == 401


def test_every_writer_reports_the_inventory_digest(svc, monkeypatch):
    w, client = svc
    w2, client2 = _second_writer(monkeypatch)
    a, b = client.get("/healthz").json(), client2.get("/healthz").json()
    assert a["inventory"] == b["inventory"] and len(a["inventory"]) == 64 and a["protocol"] == 3
    other = inventory()
    other[1] = {**other[1], "table": "LvLedgerC522"}                    # a drifted copy
    cfg = WC(tenant=TENANT, audience=AUDIENCE, studio_client_id=STUDIO, owner_oids=[OWNER_OID],
             role_oids={ROLE_API: [API_OID]}, inventory=other)
    assert cfg.inventory_digest != a["inventory"]


def test_stop_has_its_own_slots_under_control_saturation_conflicts_and_cold_keys(svc, monkeypatch):
    """Step-2c Medium: Stop is not queued behind pause/cancel or ordinary work, is retried in the
    writer on ETag conflicts, and commits with a cold signing-key cache."""
    import threading
    import time as _time
    import anyio
    from jwt.algorithms import RSAAlgorithm
    import ledger_writer_service as service
    w, client = svc
    gate = threading.Event()
    for name in ("cancel", "pause_admission"):
        orig = getattr(w.ledger, name)
        monkeypatch.setattr(w.ledger, name, lambda *a, _o=orig, **k: (gate.wait(10), _o(*a, **k))[1])
    monkeypatch.setattr(service, "_capacity_view", lambda ledger: (gate.wait(10), {})[1])
    jwk = json.loads(RSAAlgorithm.to_jwk(KEY.public_key()))
    jwk.update(kid="k1", use="sig", alg="RS256")

    def slow_loader(url):                       # cold cache: the first fetch takes 1 s
        _time.sleep(1)
        return {"keys": [jwk]}
    cache = service.writer_key_cache(loader=slow_loader)
    jwks = service.CachedJwks(f"https://login.microsoftonline.com/{TENANT}/discovery/v2.0/keys", cache=cache)
    cfg = WC(tenant=TENANT, audience=AUDIENCE, studio_client_id=STUDIO, owner_oids=[OWNER_OID],
             role_oids={ROLE_API: [API_OID]})
    app = create_app(w.ledger, cfg, jwks)
    conflicts = [2]

    def conflict_twice(ops):                    # two competing commits land first
        if conflicts[0] > 0:
            conflicts[0] -= 1
            w.table.before_batch = None
            w.ledger._finish(w.ledger._begin(), [w.ledger._audit("competing", w.api)])
            w.table.before_batch = conflict_twice
    api = {**hdr(ROLE_API), **ledger_hdr(w)}

    async def main():
        async with _async_client(app) as ac:
            async with anyio.create_task_group() as tg:
                async def held(path, body):
                    await ac.post(path, headers=api, json=body)
                for _ in range(service.CONTROL_SLOTS + 2):
                    tg.start_soon(held, "/v1/commands/cancel", {"approval_id": "none"})
                    tg.start_soon(held, "/v1/commands/pause_admission", {})
                for _ in range(service.GENERAL_SLOTS + 2):
                    tg.start_soon(held, "/v1/read/account", {})
                await anyio.sleep(1.5)          # cold key fetch done; every other pool is full
                w.table.before_batch = conflict_twice
                t0 = _time.monotonic()
                with anyio.fail_after(3):
                    r = await ac.post("/v1/commands/stop", headers=api, json={})
                elapsed = _time.monotonic() - t0
                w.table.before_batch = None
                gate.set()
            return r, elapsed
    try:
        r, elapsed = anyio.run(main)
    finally:
        gate.set()
    assert r.status_code == 200 and w.acct()["dispatchStopped"] is True
    assert conflicts[0] == 0 and elapsed < 3


def test_stop_conflicts_beyond_the_retry_budget_are_409_and_unconfirmed(svc):
    w, client = svc

    def always(ops):
        w.table.before_batch = None
        w.ledger._finish(w.ledger._begin(), [w.ledger._audit("competing", w.api)])
        w.table.before_batch = always
    w.table.before_batch = always
    r = cmd(client, "stop", hdr(ROLE_API))
    w.table.before_batch = None
    assert r.status_code == 409 and w.acct()["dispatchStopped"] is False   # unconfirmed: client re-reads


def test_recovery_advice_matches_what_the_writer_accepts(svc):
    """Step-2c Medium: an expired original execution is told to re-acquire the lane, never
    offered a command the writer would refuse; following each advised action succeeds."""
    w, client = svc
    approve(w, client)
    long_role = ROLE_DISPATCH["long-video"]
    ex1 = lane(client)
    att = cmd(client, "create_intent", hdr(long_role), {"item_key": "item:a1:000", "execution_id": ex1}).json()["result"]
    w.clock.step(minutes=11)                                           # ex1's lease ends
    stale = _recovery(client, long_role, {"item_key": "item:a1:000", "execution_id": ex1}).json()["result"]
    assert stale["ownExecution"] is True and stale["holdsLane"] is False
    assert stale["action"] == "reacquire_lane" and stale["advisory"] is True
    r = cmd(client, "abandon_attempt", hdr(long_role), {"attempt_key": att["attempt"], "execution_id": ex1})
    assert r.status_code == 422                                        # what the advice avoided
    ex2 = lane(client)
    view = _recovery(client, long_role, {"item_key": "item:a1:000", "execution_id": ex2}).json()["result"]
    assert view["action"] == "abort_stale_unsent" and view["holdsLane"] is True
    r = cmd(client, "abort_stale_unsent", hdr(long_role), {"attempt_key": att["attempt"], "execution_id": ex2})
    assert r.status_code == 200
    assert _recovery(client, long_role, {"item_key": "item:a1:000", "execution_id": ex2}).json()["result"]["action"] == "none"


def test_protocol_document_covers_every_command_and_read():
    """Step-2c Low: one versioned contract. Every routed command and read kind is specified."""
    import os
    from ledger_writer_service import COMMANDS, PROTOCOL_VERSION, READ_ROLES
    path = os.path.join(os.path.dirname(__file__), "..", "LEDGER_WRITER_PROTOCOL.md")
    text = open(path).read()
    assert "ledger_writer_protocol.json" in text
    assert f"Protocol version: {PROTOCOL_VERSION}" in text
    for name in COMMANDS:
        assert f"### `{name}`" in text, name
    for kind in READ_ROLES:
        assert f"### read `{kind}`" in text, kind


# ============================================================================ step-2d review fixes (step 2e)
def _contract():
    import os
    return json.load(open(os.path.join(os.path.dirname(__file__), "..", "ledger_writer_protocol.json")))


def test_recovery_sends_an_expired_sending_attempt_to_settlement_never_to_a_resend(svc):
    """Step-2d Medium: an expired original execution in SENDING blocks the lane until Settle's
    expire_sending; it is told 'settlement', the hold stays, and no resend is ever offered."""
    w, client = svc
    approve(w, client)
    long_role = ROLE_DISPATCH["long-video"]
    ex = lane(client)
    intent = cmd(client, "create_intent", hdr(long_role), {"item_key": "item:a1:000", "execution_id": ex}).json()["result"]
    body = {"attempt_key": intent["attempt"], "command_id": intent["sendCommandId"],
            "payload_b64": base64.b64encode(base.P(0)).decode(), "execution_id": ex}
    assert cmd(client, "mark_sending", hdr(long_role), body).status_code == 200
    hold = w.ledger._get("item:a1:000")["holdNano"]
    exposure = w.acct()["exposureNano"]
    w.clock.step(minutes=11)                                           # the sender's lease ends
    view = _recovery(client, long_role, {"item_key": "item:a1:000", "execution_id": ex}).json()["result"]
    assert view["attemptState"] == "sending" and view["ownExecution"] is True and view["holdsLane"] is False
    assert view["action"] == "settlement"
    r = cmd(client, "acquire_lane_lock", hdr(long_role), {"lane": "long-video"})
    assert r.status_code == 422 and r.json()["code"] == "lane_inflight"   # why reacquire was wrong
    assert cmd(client, "expire_sending", hdr(ROLE_SETTLE), {"attempt_key": intent["attempt"]}).status_code == 200
    att = client.post("/v1/read/attempt", headers=hdr(ROLE_SETTLE), json={"key": intent["attempt"]}).json()["result"]
    assert att["state"] == "unknown"
    assert w.ledger._get("item:a1:000")["holdNano"] == hold and w.acct()["exposureNano"] == exposure
    after = _recovery(client, long_role, {"item_key": "item:a1:000", "execution_id": ex}).json()["result"]
    assert after["action"] == "settlement"
    ex2 = lane(client)                                                 # lane usable again
    r = cmd(client, "create_intent", hdr(long_role), {"item_key": "item:a1:000", "execution_id": ex2})
    assert r.status_code == 422                                        # the shot is never re-sent


def test_record_send_result_read_back_separates_recorded_from_bound(svc):
    """Step-2d Medium: 'report recorded' (attempt submitted with the ID) is not 'request bound'
    (item.requests holds it, not rejected). A request already bound elsewhere is recorded but
    rejected and flags a conflict in the same transaction; the read-back shows the difference."""
    w, client = svc
    approve(w, client, n=2)
    long_role = ROLE_DISPATCH["long-video"]
    ex = lane(client)

    def send(item_key, n, request_id):
        i = cmd(client, "create_intent", hdr(long_role), {"item_key": item_key, "execution_id": ex}).json()["result"]
        b = {"attempt_key": i["attempt"], "command_id": i["sendCommandId"],
             "payload_b64": base64.b64encode(base.P(n)).decode(), "execution_id": ex}
        assert cmd(client, "mark_sending", hdr(long_role), b).status_code == 200, n
        r = cmd(client, "record_send_result", hdr(long_role),
                {"attempt_key": i["attempt"], "request_id": request_id, "execution_id": ex})
        assert r.status_code == 200
        att = client.post("/v1/read/attempt", headers=hdr(long_role),
                          json={"key": i["attempt"], "execution_id": ex}).json()["result"]
        item = client.post("/v1/read/item", headers=hdr(long_role), json={"key": item_key}).json()["result"]
        return att, item
    att, item = send("item:a1:000", 0, "req-1")
    assert att["state"] == "submitted" and att["requestId"] == "req-1"             # recorded
    assert "req-1" in json.loads(item["requests"]) and item["conflict"] is False      # bound cleanly
    att, item = send("item:a1:001", 1, "req-1")                                      # same ID, other item
    assert att["state"] == "submitted" and att["requestId"] == "req-1"             # recorded...
    assert "req-1" in json.loads(item["rejectedRequests"]) and item["conflict"] is True   # ...not bound


def test_owner_command_read_backs_expose_receipt_fields(svc):
    """Step-2d Medium: each owner command's protocol read-back names a field that exists."""
    w, client = svc
    acct = client.post("/v1/read/account", headers=hdr(ROLE_API), json={}).json()["result"]
    assert acct["cutover"] is not None and acct["cutover"]["inventoryDigest"] == "inv-digest"
    assert acct["openBillAnomalies"] == 0 and acct["openConflicts"] == 0 and acct["baselineSet"] is True
    approve(w, client)
    item = client.post("/v1/read/item", headers=hdr(ROLE_API), json={"key": "item:a1:000"}).json()["result"]
    assert "resolvedVersion" not in item or item["resolvedVersion"] is None or isinstance(item["resolvedVersion"], int)
    r = client.post("/v1/read/anomaly", headers=hdr(ROLE_API), json={"key": "none"})
    assert r.status_code == 422 and r.json() == {"code": "not_found"}
    assert client.post("/v1/read/anomaly", headers=hdr(ROLE_DISPATCH["long-video"]), json={"key": "x"}).status_code == 403


def test_contract_fixture_matches_the_code():
    """Step-2d Low: an executable contract. Commands, argument types, roles, limits, read fields,
    the collector evidence schema and the owner-confirmation inputs must match the fixture."""
    import ast
    import inspect
    import fal_capacity_ledger as L
    import ledger_writer_service as svc
    c = _contract()
    names = {svc._str: "str", svc._nano: "nano", svc._bool: "bool", svc._lane: "lane", svc._shots: "shots",
             svc._fresh: "fresh_render", svc._amounts: "amounts", svc._rows: "evidence_rows", svc._facts: "coverage_facts",
             svc._payload: "payload_b64", svc._sha: "sha256", svc._obj: "object", svc._int: "int"}
    assert c["protocol"] == svc.PROTOCOL_VERSION
    assert set(c["commands"]) == set(svc.COMMANDS)
    for n, (roles, owner, req, opt, ex) in svc.COMMANDS.items():
        assert c["commands"][n] == {"roles": sorted(roles), "owner": owner, "required": {k: names[v] for k, v in req.items()},
                                    "optional": {k: names[v] for k, v in opt.items()}, "executionId": ex}, n
    lim = c["limits"]
    assert (lim["maxBodyBytes"], lim["maxStr"], lim["maxNano"], lim["maxAmounts"]) == \
        (svc.MAX_BODY, svc.MAX_STR, svc.MAX_NANO, svc.MAX_AMOUNTS)
    assert (lim["maxShots"], lim["maxEvidenceRows"], lim["maxEvidenceStr"], lim["authTtlSeconds"]) == \
        (L.MAX_SHOTS, L.MAX_EVIDENCE_ROWS, L.MAX_EVIDENCE_STR, L.AUTH_TTL_SECONDS)
    assert lim["maxEvidenceStrByField"] == L.MAX_EVIDENCE_STR_BY_FIELD
    assert (lim["stopSlots"], lim["controlSlots"], lim["generalSlots"], lim["latchAttemptsTotal"],
            lim["keyLockWaitSeconds"]) == (svc.STOP_SLOTS, svc.CONTROL_SLOTS, svc.GENERAL_SLOTS,
                                           svc.LATCH_CONFLICT_RETRIES, svc.KEY_LOCK_WAIT_SECONDS)
    assert lim["laneLeaseSeconds"] == L.LANE_LEASE.total_seconds()
    assert lim["pendingPage"] == L.PENDING_PAGE
    assert lim["ownerTokenMaxAgeSeconds"] == L.OWNER_TOKEN_MAX_AGE.total_seconds()
    assert set(c["reads"]) == set(svc.READ_ROLES)
    for k, spec in c["reads"].items():
        assert spec["roles"] == sorted(svc.READ_ROLES[k]), k
        if k in svc.SAFE_FIELDS:
            extra = {"bindStatus", "providerTerminal"} if k == "attempt" else set()   # v3 computed fields
            assert spec["fields"] == sorted(set(svc.SAFE_FIELDS[k]) | extra), k
    assert c["evidenceSchema"] == {k: {f: t.__name__ for f, t in v.items()} for k, v in L.EVIDENCE_SCHEMA.items()}
    # owner confirmation inputs: the ledger's runtime-enforced registry (B4) equals the contract
    assert c["ownerConfirm"] == {k: {f: v[f] for f in ("values", "cardValues") if f in v} for k, v in L.OWNER_CONFIRM.items()}
    import ast
    import inspect
    owner_calls = set()
    for call in ast.walk(ast.parse(inspect.getsource(L))):
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "_owner" \
                and len(call.args) == 5 and isinstance(call.args[2], ast.Constant):
            owner_calls.add(call.args[2].value)
    # 12-22: setup commands build their confirmation in _owner_terms (shared with owner_preview)
    terms = next(f for f in ast.walk(ast.parse(inspect.getsource(L))) if isinstance(f, ast.FunctionDef)
                 and f.name == "_owner_terms")
    for ret in ast.walk(terms):
        if isinstance(ret, ast.Return) and isinstance(ret.value, ast.Tuple) \
                and isinstance(ret.value.elts[0], ast.Constant):
            owner_calls.add(ret.value.elts[0].value)
    assert owner_calls == set(L.OWNER_CONFIRM)
    owner_cmds = {n for n, spec in svc.COMMANDS.items() if spec[1]}
    assert len(owner_cmds) == len(L.OWNER_CONFIRM)


def test_results_and_reads_match_the_contract(svc):
    w, client = svc
    c = _contract()
    long_role = ROLE_DISPATCH["long-video"]
    assert sorted(approve(w, client).json()["result"]) == c["results"]["approve"]
    r = cmd(client, "acquire_lane_lock", hdr(long_role), {"lane": "long-video"}).json()["result"]
    assert sorted(r) == c["results"]["acquire_lane_lock"]
    ex = r["executionId"]
    i = cmd(client, "create_intent", hdr(long_role), {"item_key": "item:a1:000", "execution_id": ex}).json()["result"]
    assert sorted(i) == c["results"]["create_intent"]
    m = cmd(client, "mark_sending", hdr(long_role), {"attempt_key": i["attempt"], "command_id": i["sendCommandId"],
            "payload_b64": base64.b64encode(base.P(0)).decode(), "execution_id": ex}).json()["result"]
    assert sorted(m["authorization"]) == c["results"]["mark_sending.authorization"]
    assert type(m["authorization"]["ttlSeconds"]) is int and type(m["authorization"]["nonce"]) is str
    acct = client.post("/v1/read/account", headers=hdr(ROLE_API), json={}).json()["result"]
    assert sorted(acct) == c["reads"]["account"]["fields"]
    for field, wire in c["wireTypes"]["account"].items():
        assert type(acct[field]).__name__ == wire, field
    for field, wire in c["wireTypes"]["cutover"].items():
        assert type(acct["cutover"][field]).__name__ == wire, field
    rec = _recovery(client, long_role, {"item_key": "item:a1:000", "execution_id": ex}).json()["result"]
    assert sorted(rec) == c["reads"]["recovery"]["fields"] and rec["action"] in c["recoveryActions"]
    for kind, key in (("item", "item:a1:000"), ("approval", "a1")):
        got = client.post(f"/v1/read/{kind}", headers=hdr(ROLE_API), json={"key": key}).json()["result"]
        assert set(got) <= set(c["reads"][kind]["fields"]), kind
    assert sorted(cmd(client, "collector_start", hdr(ROLE_COLLECT), {"claim": w.claim}).json()["result"]) == c["results"]["collector_start"]
    assert sorted(cmd(client, "release_credited_holds", hdr(ROLE_SETTLE), {"request_id": "none"}).json()["result"]) \
        == c["results"]["release_credited_holds"]


def test_stop_pays_the_cold_key_cost_itself_with_every_other_pool_proven_full(svc, monkeypatch):
    """Step-2d Low: barriers prove the control and general pools are full before Stop, and Stop's
    own token needs a key refresh (1 s) that it pays itself."""
    import threading
    import time as _time
    import anyio
    from jwt.algorithms import RSAAlgorithm
    import ledger_writer_service as service
    w, client = svc
    gate = threading.Event()
    entered = {"control": 0, "general": 0}
    lock = threading.Lock()

    def stall(kind):
        with lock:
            entered[kind] += 1
        gate.wait(10)
    for name in ("cancel", "pause_admission"):
        orig = getattr(w.ledger, name)
        monkeypatch.setattr(w.ledger, name, lambda *a, _o=orig, **k: (stall("control"), _o(*a, **k))[1])
    monkeypatch.setattr(service, "_capacity_view", lambda ledger: (stall("general"), {})[1])
    jwks_docs = []
    for kid in ("k1", "k2"):
        j = json.loads(RSAAlgorithm.to_jwk(KEY.public_key()))
        j.update(kid=kid, use="sig", alg="RS256")
        jwks_docs.append(j)
    fetches = []
    now = [1000.0]

    def loader(url):
        fetches.append(_time.monotonic())
        if len(fetches) == 1:
            return {"keys": jwks_docs[:1]}       # k1 only: everyone else signs with k1
        _time.sleep(1)                           # Stop's k2 needs this slow refresh
        return {"keys": jwks_docs}
    cache = service.writer_key_cache(loader=loader, clock=lambda: now[0])
    jwks = service.CachedJwks(f"https://login.microsoftonline.com/{TENANT}/discovery/v2.0/keys", cache=cache)
    cfg = WC(tenant=TENANT, audience=AUDIENCE, studio_client_id=STUDIO, owner_oids=[OWNER_OID],
             role_oids={ROLE_API: [API_OID]})
    app = create_app(w.ledger, cfg, jwks)
    api = {**hdr(ROLE_API), **ledger_hdr(w)}

    async def main():
        async with _async_client(app) as ac:
            async with anyio.create_task_group() as tg:
                async def held(path, body):
                    await ac.post(path, headers=api, json=body)
                for _ in range(service.CONTROL_SLOTS + 2):
                    tg.start_soon(held, "/v1/commands/cancel", {"approval_id": "none"})
                for _ in range(service.GENERAL_SLOTS + 2):
                    tg.start_soon(held, "/v1/read/account", {})
                with anyio.fail_after(5):
                    while entered["control"] < service.CONTROL_SLOTS or entered["general"] < service.GENERAL_SLOTS:
                        await anyio.sleep(0.02)
                await anyio.sleep(0.2)
                assert entered == {"control": service.CONTROL_SLOTS, "general": service.GENERAL_SLOTS}  # full
                now[0] += 31                     # past the refresh throttle; k1 still cached
                stop_hdr = {"Authorization": "Bearer " + token([ROLE_API], kid="k2"), **ledger_hdr(w)}
                t0 = _time.monotonic()
                with anyio.fail_after(4):
                    r = await ac.post("/v1/commands/stop", headers=stop_hdr, json={})
                elapsed = _time.monotonic() - t0
                gate.set()
            return r, elapsed
    try:
        r, elapsed = anyio.run(main)
    finally:
        gate.set()
    assert r.status_code == 200 and w.acct()["dispatchStopped"] is True
    assert len(fetches) == 2 and 1.0 <= elapsed < 4                     # Stop paid the refresh itself


# ============================================================================ step-2e review fixes (step 2f)
def _sending_then_vanish(w, client):
    approve(w, client)
    long_role = ROLE_DISPATCH["long-video"]
    ex = lane(client)
    i = cmd(client, "create_intent", hdr(long_role), {"item_key": "item:a1:000", "execution_id": ex}).json()["result"]
    b = {"attempt_key": i["attempt"], "command_id": i["sendCommandId"],
         "payload_b64": base64.b64encode(base.P(0)).decode(), "execution_id": ex}
    assert cmd(client, "mark_sending", hdr(long_role), b).status_code == 200
    return i["attempt"], ex                                  # the worker disappears here


def test_a_fresh_settlement_tick_finds_and_expires_an_abandoned_send(svc):
    """Step-2e Medium: a restarted settlement client, handed no attempt key, discovers the
    abandoned send from durable rows, expires it, frees the lane, keeps the hold, never resends."""
    from ledger_settlement import settlement_tick
    w, client = svc
    attempt, ex = _sending_then_vanish(w, client)
    hold, exposure = w.ledger._get("item:a1:000")["holdNano"], w.acct()["exposureNano"]
    # while the sender's lease is live, the attempt is not expirable and not listed
    assert cmd(client, "pending_expiry_work", hdr(ROLE_SETTLE)).json()["result"] == []
    assert settlement_tick(_settle_call(client))["expired"] == {}
    w.clock.step(minutes=11)
    assert cmd(client, "pending_expiry_work", hdr(ROLE_SETTLE)).json()["result"] == [attempt]
    report = settlement_tick(_settle_call(client))                   # a fresh tick: no key handed in
    assert report["expired"] == {attempt: "expired"}
    att = client.post("/v1/read/attempt", headers=hdr(ROLE_SETTLE), json={"key": attempt}).json()["result"]
    assert att["state"] == "unknown"
    assert w.ledger._get("item:a1:000")["holdNano"] == hold and w.acct()["exposureNano"] == exposure
    ex2 = lane(client)                                                # the lane is free again
    view = _recovery(client, ROLE_DISPATCH["long-video"], {"item_key": "item:a1:000", "execution_id": ex2}).json()["result"]
    assert view["action"] == "settlement"                            # never a resend
    r = cmd(client, "create_intent", hdr(ROLE_DISPATCH["long-video"]), {"item_key": "item:a1:000", "execution_id": ex2})
    assert r.status_code == 422
    assert settlement_tick(_settle_call(client))["expired"] == {}    # nothing left


def test_expiry_tick_treats_a_refusal_as_not_a_receipt_and_retries_unknowns():
    import ledger_settlement
    calls = []

    def call(name, body):
        calls.append(name)
        if name == "pending_expiry_work":
            return 200, {"result": ["attempt:a", "attempt:b", "attempt:c"]}
        key = body["attempt_key"]
        if key == "attempt:a":
            return (503, {"code": "outcome_unknown"}) if calls.count("expire_sending") == 1 else (200, {"result": None})
        if key == "attempt:b":
            return 422, {"code": "attempt_not_sending"}
        return 422, {"code": "lane_still_held"}
    assert ledger_settlement.expiry_tick(call) == {"attempt:a": "expired", "attempt:b": "settled",
                                                   "attempt:c": "lane_still_held"}
    with pytest.raises(ledger_settlement.SettlementHalt):
        ledger_settlement.expiry_tick(lambda n, b: (200, {"result": ["attempt:x"]}) if n == "pending_expiry_work"
                                      else (403, {"code": "forbidden"}))


def test_cutover_read_back_matches_digest_and_exact_amount(svc):
    """Step-2e Medium: the cutover receipt is the digest AND the exact carried nano-USD amount,
    as a decimal string; the same digest with a different amount is not a receipt."""
    w, client = svc
    acct = client.post("/v1/read/account", headers=hdr(ROLE_API), json={}).json()["result"]
    requested = {"inventory_digest": "inv-digest", "legacy_exposure_nano": 0}
    assert _cutover_committed(acct, requested) is True                           # the World's own cutover
    assert _cutover_committed(acct, {**requested, "legacy_exposure_nano": 5 * base.USD}) is False
    assert _cutover_committed(acct, {**requested, "inventory_digest": "other"}) is False
    assert type(acct["cutover"]["legacyExposureNano"]) is str                    # wire type: decimal string


def _cutover_committed(acct, requested):
    """The protocol's record_cutover read-back rule, as a step 3 client implements it."""
    c = acct.get("cutover")
    return (c is not None and c["inventoryDigest"] == requested["inventory_digest"]
            and c["legacyExposureNano"] == str(requested["legacy_exposure_nano"]))


def test_owner_receipts_positive_bill_anomaly(svc):
    """Step-2d partial: a positive owner receipt, end to end over HTTP."""
    w, client = svc
    w.ledger.publish_evidence(w.collector, epoch=w.epoch, claim=w.claim, rows=[base._bill_row("req-Y", "req-Y:r1", "2000000000")])
    acct = client.post("/v1/read/account", headers=hdr(ROLE_API), json={}).json()["result"]
    assert acct["openBillAnomalies"] == 1
    values = {"row": "req-Y:r1", "requestId": "req-Y", "amountNano": str(2 * base.USD)}
    h = owner_hdr(w, "resolveBillAnomaly", ["billanomaly:req-Y:r1"], values)
    assert cmd(client, "resolve_bill_anomaly", h, {"row_key": "req-Y:r1", "amount_nano": 2 * base.USD}).status_code == 200
    a = client.post("/v1/read/anomaly", headers=hdr(ROLE_API), json={"key": "req-Y:r1"}).json()["result"]
    assert a["resolved"] is True and a["amountNano"] == str(2 * base.USD)     # receipt: resolved + exact amount
    assert client.post("/v1/read/account", headers=hdr(ROLE_API), json={}).json()["result"]["openBillAnomalies"] == 0


def test_item_wire_types_for_requests_fields(svc):
    """Step-2e Low: requests / rejectedRequests are JSON-encoded strings; absent until set."""
    w, client = svc
    approve(w, client)
    item = client.post("/v1/read/item", headers=hdr(ROLE_API), json={"key": "item:a1:000"}).json()["result"]
    assert "rejectedRequests" not in item and "resolvedVersion" not in item      # missing-field case
    assert type(item["requests"]) is str and json.loads(item["requests"]) == []
    long_role = ROLE_DISPATCH["long-video"]
    ex = lane(client)
    i = cmd(client, "create_intent", hdr(long_role), {"item_key": "item:a1:000", "execution_id": ex}).json()["result"]
    cmd(client, "mark_sending", hdr(long_role), {"attempt_key": i["attempt"], "command_id": i["sendCommandId"],
        "payload_b64": base64.b64encode(base.P(0)).decode(), "execution_id": ex})
    cmd(client, "record_send_result", hdr(long_role), {"attempt_key": i["attempt"], "request_id": "req-1",
        "execution_id": ex})
    item = client.post("/v1/read/item", headers=hdr(ROLE_API), json={"key": "item:a1:000"}).json()["result"]
    assert type(item["requests"]) is str and json.loads(item["requests"]) == ["req-1"]     # populated
    assert type(item["rejectedRequests"]) is str and json.loads(item["rejectedRequests"]) == []
    c = _contract()
    for field, wire in c["wireTypes"]["item"].items():
        if field in item:
            assert type(item[field]).__name__ == wire, field


def test_evidence_faults_reject_the_whole_batch(svc):
    """Step-2e Low: any fault rejects every row of the batch (recorded 0) and latches both stops."""
    w, client = svc
    row = w.obs_row(str(20 * base.USD), json.dumps({}))
    assert cmd(client, "publish_evidence", hdr(ROLE_COLLECT), {"epoch": w.epoch, "rows": [row], "claim": w.claim}).json()["result"]["recorded"] == 1
    conflicting = {**row, "balanceNano": str(19 * base.USD)}                      # same key, other content
    fresh = w.obs_row(str(20 * base.USD), json.dumps({}))
    r = cmd(client, "publish_evidence", hdr(ROLE_COLLECT), {"epoch": w.epoch, "rows": [conflicting, fresh], "claim": w.claim}).json()["result"]
    assert r["recorded"] == 0 and r["faults"]                                       # the fresh row is NOT in
    assert w.ledger._get("ev:obs:" + fresh["key"]) is None
    assert w.acct()["dispatchStopped"] is True and w.acct()["admissionStopped"] is True
