"""12-22: owner_preview (the Studio "Ledger setup" page) and the create-once account step.

Each owner setup command is driven end to end (cutover -> scope -> freeze -> baseline -> activation ->
Resume) with the confirmation taken ONLY from ``owner_preview``; every preview must equal the existing
independent oracle in the v3 world. Plus refusals, never-commits, and ensure_account."""

import json
import uuid
import pytest
from datetime import timedelta

import test_r184_capacity_ledger as base
from test_r184_capacity_ledger import ACCOUNT, ENV, OWNER, USD, Clock, MemTable, SPEC
from test_r184_protocol_v3 import V3World
from fal_capacity_ledger import (ROLE_API, ROLE_COLLECT, Caller, Ledger, LedgerRefused, OwnerToken,
                                 confirm_hash)

KEYS = {"record_cutover": "recordCutover", "record_pilot_scope": "recordPilotScope",
        "freeze_for_baseline": "freezeForBaseline", "cancel_freeze": "cancelFreeze",
        "quiet_period_start": "quietPeriodStart", "activation_challenge": "activationChallenge",
        "record_activation": "recordActivation", "resume": "resume"}


class PreviewWorld(V3World):
    """The v3 world, but every owner token's confirm comes from owner_preview, which must equal the
    world's own oracle for that command."""
    previews = None

    def owner(self, method, command, objects, values, **args):
        self.previews = self.previews or []
        wire = dict(args)
        if method == "record_activation":
            d = values["dashboard"]
            wire.update(dashboard_endpoints=d["endpoints"], dashboard_ips=d["ipAllowlist"],
                        dashboard_evidence_sha256=d["evidenceSha256"], dashboard_team_fp=d["teamFp"],
                        dashboard_key_id_fp=d["keyIdFp"])
        p = self.ledger.owner_preview(self.api, command=method, args=wire)
        assert p["command"] == method and KEYS[method] == command
        assert p["objects"] == sorted(objects) and p["values"] == values            # the oracle
        assert p["confirm"] == confirm_hash(command, ACCOUNT, ENV, objects, values)
        self.previews.append(method)
        self.uti += 1
        tok = OwnerToken(f"uti-{self.uti}", OWNER, self.clock(), p["confirm"])
        return getattr(self.ledger, method)(self.api, tok, operation_id=self.op(), **wire)

    def cutover(self, legacy_usd=0):
        nano = int(legacy_usd * USD)
        values = {"legacyExposureNano": str(nano), "inventory": "inv-digest", "complete": True}
        return self.owner("record_cutover", "recordCutover", ["cutover"], values, legacy_exposure_nano=nano,
                          inventory_digest="inv-digest", inventory_complete=True)


def test_the_whole_setup_runs_on_preview_confirmations_alone():
    w = PreviewWorld()
    assert w.previews == ["record_cutover", "record_pilot_scope", "freeze_for_baseline", "quiet_period_start",
                          "activation_challenge", "record_activation", "activation_challenge", "resume"]
    acct = w.acct()
    assert acct["baselineSet"] is True and acct["admissionStopped"] is False and w.ledger._activation(acct)


def test_cancel_freeze_and_a_stale_cancel_preview():
    w = PreviewWorld(activate=False)
    # a fresh world stopped before the baseline: build one up to the freeze
    w2 = PreviewWorld.__new__(PreviewWorld)
    w2.clock, w2.table = Clock(), MemTable()
    w2.ledger = Ledger(w2.table, account=ACCOUNT, environment=ENV, clock=w2.clock, shapes=SPEC,
                       owner_oids=[OWNER], tag_secret=b"k")
    w2.ledger.init_account()
    w2.gen, w2.epoch, w2.uti, w2.ops, w2.last, w2.balance = 0, 0, 0, 0, None, 20
    w2.api, w2.collector = w.api, w.collector
    w2.team_created = w2.clock() - timedelta(hours=1)
    w2.new_epoch()
    w2.cutover(0)
    w2.scope()
    fid = w2.freeze()
    assert w2.owner("cancel_freeze", "cancelFreeze", ["freeze:" + fid], {"freezeId": fid}, freeze_id=fid) is None
    assert w2.acct()["freezeId"] == ""
    # a preview never commits: previewing a freeze changes nothing
    before = dict(w2.table.rows)
    w2.ledger.owner_preview(w2.api, command="freeze_for_baseline", args={})
    assert w2.table.rows == before


@pytest.mark.parametrize("command,args", [
    ("approve", {}), ("stop", {}), ("record_cutover", {}), ("record_cutover", None),
    ("cancel_freeze", {}), ("activation_challenge", {}), ("record_activation", {}), ("nope", {})])
def test_bad_preview_requests_are_refused_without_a_write(command, args):
    w = PreviewWorld(activate=False)
    before = dict(w.table.rows)
    with pytest.raises(LedgerRefused) as e:
        w.ledger.owner_preview(w.api, command=command, args=args)
    assert e.value.code == "invalid_request" and w.table.rows == before


def test_only_the_api_role_may_preview_and_an_uninitialised_ledger_says_account_missing():
    w = PreviewWorld(activate=False)
    with pytest.raises(LedgerRefused) as e:
        w.ledger.owner_preview(Caller("c", ROLE_COLLECT), command="freeze_for_baseline", args={})
    assert e.value.code == "role_denied"
    bare = Ledger(MemTable(), account=ACCOUNT, environment=ENV, clock=Clock(), shapes=SPEC, owner_oids=[OWNER])
    with pytest.raises(LedgerRefused) as e:
        bare.owner_preview(Caller("a", ROLE_API), command="freeze_for_baseline", args={})
    assert e.value.code == "account_missing"


def test_ensure_account_creates_once_and_never_touches_an_existing_row():
    t = MemTable()
    led = Ledger(t, account=ACCOUNT, environment=ENV, clock=Clock(), shapes=SPEC, owner_oids=[OWNER])
    assert led.ensure_account() == "created"
    row = dict(t.rows[(f"fal:{ACCOUNT}", "account")])
    assert row["baselineSet"] is False and row["admissionStopped"] is False
    t.rows[(f"fal:{ACCOUNT}", "account")]["seq"] = 7                       # it moved on
    assert led.ensure_account() == "exists"
    assert t.rows[(f"fal:{ACCOUNT}", "account")]["seq"] == 7


def test_ensure_account_decides_a_lost_create_by_reading_back(monkeypatch):
    t = MemTable()
    led = Ledger(t, account=ACCOUNT, environment=ENV, clock=Clock(), shapes=SPEC, owner_oids=[OWNER])
    real = led.init_account

    def lost():
        real()
        raise TimeoutError("reply lost")
    monkeypatch.setattr(led, "init_account", lost)
    assert led.ensure_account() == "exists"

    def failed():
        raise TimeoutError("nothing written")
    t2 = MemTable()
    led2 = Ledger(t2, account=ACCOUNT, environment=ENV, clock=Clock(), shapes=SPEC, owner_oids=[OWNER])
    monkeypatch.setattr(led2, "init_account", failed)
    with pytest.raises(TimeoutError):
        led2.ensure_account()


# ---------------------------------------------------------------- the writer's HTTP boundary
from test_r184_ledger_writer_service import svc, hdr, owner_hdr, cmd  # noqa: F401,E402  (fixture)
from fal_capacity_ledger import ROLE_SETTLE, ROLE_DISPATCH                # noqa: E402


def test_owner_preview_over_http_is_api_only_validated_and_matches_the_command(svc):  # noqa: F811
    w, client = svc
    body = {"command": "record_cutover",
            "args": {"legacy_exposure_nano": 0, "inventory_digest": "inv-2", "inventory_complete": True}}
    r = client.post("/v1/read/owner_preview", headers=hdr(ROLE_API), json=body)
    assert r.status_code == 200
    got = r.json()["result"]
    values = {"legacyExposureNano": "0", "inventory": "inv-2", "complete": True}
    assert got == {"command": "record_cutover", "objects": ["cutover"], "values": values,
                   "confirm": confirm_hash("recordCutover", w.ledger.account, w.ledger.env, ["cutover"], values)}
    for role in (ROLE_SETTLE, ROLE_COLLECT, ROLE_DISPATCH["long-video"]):
        assert client.post("/v1/read/owner_preview", headers=hdr(role), json=body).status_code == 403
    for bad in ({"command": "record_cutover"}, {**body, "x": 1}, {"command": "approve", "args": {}},
                {"command": "record_cutover", "args": {**body["args"], "operation_id": "op"}},
                {"command": "record_cutover", "args": {**body["args"], "inventory_complete": "yes"}},
                {"command": "record_cutover", "args": {"inventory_digest": "inv-2"}},
                {"command": "cancel_freeze", "args": {"freeze_id": 7}}):
        assert client.post("/v1/read/owner_preview", headers=hdr(ROLE_API), json=bad).status_code == 400, bad


def test_writer_startup_creates_the_account_once_only_when_named(monkeypatch):
    import ledger_writer_main as m
    created = []

    class FakeLedger:
        def __init__(self, *a, **k):
            pass

        def ensure_account(self):
            created.append(1)
            return "created"

    class Cfg:
        account, environment, owner_oids, jwks_url = "acct-fp", "prod", ("o",), "x"
        entry = {"identity": "id", "storageAccount": "s", "table": "t"}

    monkeypatch.setattr(m.WriterConfig, "from_env", staticmethod(lambda: Cfg()))
    monkeypatch.setattr(m, "Ledger", FakeLedger)
    monkeypatch.setattr(m, "TableServiceClient", lambda **k: type("T", (), {"get_table_client": lambda s, n: None})())
    monkeypatch.setattr(m, "ManagedIdentityCredential", lambda **k: None)
    monkeypatch.setattr(m, "create_app", lambda *a: "app")
    monkeypatch.setattr(m, "CachedJwks", lambda u: None)
    env = {"AZURE_CLIENT_ID": "id", "LEDGER_TAG_SECRET": "s" * 40, "LEDGER_SHAPES": "{}"}
    monkeypatch.setattr(m.os, "environ", dict(env))
    assert m.build_app() == "app" and created == []                       # not set: nothing created
    monkeypatch.setattr(m.os, "environ", {**env, "LEDGER_INIT_ACCOUNT": "acct-fp"})
    assert m.build_app() == "app" and created == [1]
    monkeypatch.setattr(m.os, "environ", {**env, "LEDGER_INIT_ACCOUNT": "other"})
    with pytest.raises(RuntimeError):
        m.build_app()
    assert created == [1]


# ---------------------------------------------------------------- the API's setup steps (ledger_setup)
# The whole setup through the API helper, the writer's HTTP service, real RS256 owner tokens and the
# ledger client: cutover -> scope -> freeze -> (collector evidence) -> baseline -> activate -> Resume.
import ledger_setup as ls                                                 # noqa: E402
from ledger_client import LedgerClient                                    # noqa: E402
from test_r184_ledger_writer_service import (KEY, NowClock, STUDIO, TENANT, AUDIENCE, API_OID,  # noqa: E402
                                             SETTLE_OID, COLLECT_OID, LONG_OID, ONECLIP_OID, OWNER_OID, WC,
                                             ledger_hdr, token)
from test_r184_v3_e2e import asgi_transport                               # noqa: E402
import test_r184_protocol_v3 as v3                                       # noqa: E402
from unittest.mock import MagicMock                                       # noqa: E402
from fastapi.testclient import TestClient                                 # noqa: E402
from ledger_writer_service import create_app                              # noqa: E402
from ledger_studio import StudioHeld                                      # noqa: E402


class HttpSetupWorld(v3.V3World):
    """The v3 world whose owner steps go through ledger_setup over HTTP with real owner tokens."""

    def __init__(self):
        self.clock, self.table = NowClock(), MemTable()
        self.ledger = Ledger(self.table, account=ACCOUNT, environment=ENV, clock=self.clock, shapes=SPEC,
                             owner_oids=[OWNER_OID], tag_secret=b"k")
        self.ledger.ensure_account()
        self.gen, self.epoch, self.uti, self.ops, self.last, self.balance = 0, 0, 0, 0, None, 20
        self.api, self.settle = Caller("api-oid", ROLE_API), Caller("settle-oid", "Ledger.Settle")
        self.collector, self.lane = Caller("collector-oid", ROLE_COLLECT), Caller("lane-oid", "Ledger.DispatchLong")
        self.team_created = self.clock() - timedelta(hours=1)
        jwks = MagicMock()
        jwks.get_signing_key_from_jwt.return_value = MagicMock(key=KEY.public_key())
        cfg = WC(tenant=TENANT, audience=AUDIENCE, studio_client_id=STUDIO, owner_oids=[OWNER_OID],
                 role_oids={ROLE_API: [API_OID], "Ledger.Settle": [SETTLE_OID], ROLE_COLLECT: [COLLECT_OID],
                            "Ledger.DispatchLong": [LONG_OID], "Ledger.DispatchOneClip": [ONECLIP_OID]})
        app = TestClient(create_app(self.ledger, cfg, jwks), headers=ledger_hdr(self))
        self.client = LedgerClient("http://writer", account=ACCOUNT, environment=ENV,
                                   token=lambda: token([ROLE_API], oid=API_OID), transport=asgi_transport(app))
        self.steps = []

    def owner_token(self):
        return token(None, oid=OWNER_OID, scp="Ledger.Owner", iat=int(self.clock().timestamp()), exp=7200)

    def owner(self, method, command, objects, values, **args):
        wire = dict(args)
        if method == "record_activation":
            d = values["dashboard"]
            wire.update(dashboard_endpoints=d["endpoints"], dashboard_ips=d["ipAllowlist"],
                        dashboard_evidence_sha256=d["evidenceSha256"], dashboard_team_fp=d["teamFp"],
                        dashboard_key_id_fp=d["keyIdFp"])
        name = method.replace("_", "-")
        p = ls.preview(self.client, name, wire)
        assert p["values"] == values and p["objects"] == sorted(objects)
        got = ls.run(self.client, name, wire, confirm=p["confirm"], attempt=uuid.uuid4().hex, owner_token=self.owner_token())
        assert got["state"] == "committed" and got["command"] == method, got
        assert "nonce" not in (got["result"] or {})
        self.steps.append(method)
        if method == "activation_challenge":                 # the attesters read the nonce themselves
            got["result"]["nonce"] = self.ledger._get("challenge:" + got["result"]["challengeId"])["nonce"]
        return got["result"]

    def cutover(self, legacy_usd=0):
        nano = int(legacy_usd * USD)
        values = {"legacyExposureNano": str(nano), "inventory": "inv-digest", "complete": True}
        return self.owner("record_cutover", "recordCutover", ["cutover"], values, legacy_exposure_nano=nano,
                          inventory_digest="inv-digest", inventory_complete=True)

    def run_all(self):
        assert ls.status(self.client)["freeze"] is None
        self.new_epoch()
        self.cutover(0)
        self.scope()
        self.freeze_id = self.freeze()
        st = ls.status(self.client)
        assert st["freeze"]["freezeId"] == self.freeze_id and st["account"]["admissionStopped"] is True
        self.poll(self.balance)
        self.corroborate()
        self.baseline()
        self.activate()
        self.resume()


def test_the_whole_setup_through_the_api_helper_and_the_writers_http_service(monkeypatch):
    monkeypatch.setattr(v3, "Clock", NowClock)
    w = HttpSetupWorld()
    w.run_all()
    assert w.steps == ["record_cutover", "record_pilot_scope", "freeze_for_baseline", "quiet_period_start",
                       "activation_challenge", "record_activation", "activation_challenge", "resume"]
    st = ls.status(w.client)
    assert st["account"]["baselineSet"] is True and st["account"]["admissionStopped"] is False
    assert st["activation"]["state"] == "active" and st["cutover"]["inventoryDigest"] == "inv-digest"


def test_a_lost_reply_is_decided_by_the_receipt_digest_and_a_wrong_digest_is_pending(monkeypatch):
    monkeypatch.setattr(v3, "Clock", NowClock)
    w = HttpSetupWorld()
    w.new_epoch()
    args = {"legacy_exposure_nano": 0, "inventory_digest": "inv-digest", "inventory_complete": True}
    p = ls.preview(w.client, "record-cutover", args)
    real = w.client.command

    def lost(*a, **k):
        real(*a, **k)
        from ledger_client import Outcome, UNKNOWN
        return Outcome(UNKNOWN)
    monkeypatch.setattr(w.client, "command", lost)
    attempt = uuid.uuid4().hex
    got = ls.run(w.client, "record-cutover", args, confirm=p["confirm"], attempt=attempt, owner_token=w.owner_token())
    assert got == {"state": "committed", "command": "record_cutover", "result": None}
    # same operation ID but a different request digest: never a receipt
    other = {**args, "inventory_digest": "inv-other"}
    assert ls.read_back(w.client, "record_cutover", other, attempt)["state"] == "pending_confirmation"


@pytest.mark.parametrize("name,args", [
    ("approve", {}), ("record-cutover", {"legacy_exposure_nano": 0, "inventory_digest": "d",
                                         "inventory_complete": False}),
    ("record-cutover", {"legacy_exposure_nano": -1, "inventory_digest": "d", "inventory_complete": True}),
    ("cancel-freeze", {"freeze_id": "not-hex"}), ("activation-challenge", {"purpose": "other"}),
    ("record-activation", {"challenge_id": "0" * 32, "dashboard_endpoints": ["b", "a"], "dashboard_ips": ["1"],
                           "dashboard_evidence_sha256": "0" * 64}),
    ("record-activation", {"challenge_id": "0" * 32, "dashboard_endpoints": ["a"], "dashboard_ips": ["1"],
                           "dashboard_evidence_sha256": "0" * 64}),            # no team or key identities
    ("record-activation", {"challenge_id": "0" * 32, "dashboard_endpoints": ["a"], "dashboard_ips": ["1"],
                           "dashboard_evidence_sha256": "0" * 64, "dashboard_team_fp": "t",
                           "dashboard_key_id_fp": "not-a-digest"}),
    ("resume", {}), ("freeze-for-baseline", {"x": 1}), ("record-pilot-scope", None)])
def test_the_api_checks_shapes_before_calling_the_writer(name, args):
    calls = []

    class C:
        def read(self, *a):
            calls.append(a)

        def command(self, *a, **k):
            calls.append(a)
    with pytest.raises(StudioHeld) as e:
        ls.preview(C(), name, args)
    assert str(e.value) == "invalid_request" and calls == []


def test_run_refuses_a_malformed_confirmation_without_calling_the_writer():
    calls = []

    class C:
        def command(self, *a, **k):
            calls.append(a)
    for confirm, tok in (("x" * 64, "t"), ("0" * 64, ""), ("0" * 64, None)):
        with pytest.raises(StudioHeld):
            ls.run(C(), "freeze-for-baseline", {}, confirm=confirm, attempt="a" * 32, owner_token=tok)
    assert calls == []


# ---------------------------------------------------------------- ChatGPT P11 H1: dashboard identities
def _activation_world(**dash):
    w = PreviewWorld(activate=False)
    w.dashboard_over = dash
    return w


@pytest.mark.parametrize("over", [
    {"teamFp": "fal-" + "0" * 24},                        # a screenshot of another team
    {"keyIdFp": "e" * 64},                                 # a screenshot of another key
    {"teamFp": None}, {"keyIdFp": None},
])
def test_activation_is_refused_unless_the_dashboard_names_the_attested_team_and_key(over):
    w = _activation_world(**over)
    with pytest.raises(LedgerRefused) as e:
        w.activate()
    assert e.value.code == "activation_invalid"
    assert w.ledger._activation(w.acct()) is None


def test_the_preview_shows_the_attested_team_and_key_next_to_the_dashboard_ones():
    w = PreviewWorld(activate=False)
    ch = w.challenge("activate")
    w.attest(ch)
    d = w.dashboard()
    p = w.ledger.owner_preview(w.api, command="record_activation", args={
        "challenge_id": ch["challengeId"], "dashboard_endpoints": d["endpoints"], "dashboard_ips": d["ipAllowlist"],
        "dashboard_evidence_sha256": d["evidenceSha256"], "dashboard_team_fp": d["teamFp"],
        "dashboard_key_id_fp": d["keyIdFp"]})
    assert p["attested"] == {"teamFp": ACCOUNT, "keyIdFp": w.render_key}
    assert p["values"]["dashboard"]["teamFp"] == ACCOUNT and p["values"]["dashboard"]["keyIdFp"] == w.render_key
    assert "nonce" not in json.dumps(p)


def test_the_api_side_request_digest_is_the_ledgers():
    import fal_capacity_ledger as fcl
    for cmd, args in (("record_cutover", {"inventory_digest": "x", "legacy_exposure_nano": 0}),
                      ("record_activation", {"challenge_id": "a" * 32, "replaces": None,
                                             "dashboard": {"endpoints": ["e"], "ipAllowlist": ["1"],
                                                           "evidenceSha256": "0" * 64, "teamFp": "t",
                                                           "keyIdFp": "k"}})):
        assert ls.request_digest(cmd, args) == fcl.request_digest(cmd, args)


def test_a_new_freeze_after_a_cancel_is_a_new_operation_with_the_same_confirmation(monkeypatch):
    """ChatGPT P11 kit H2: cutover and scope unchanged, so the second freeze has the SAME confirmation as the
    cancelled one. With a new attempt ID it is a new operation and opens a new freeze; reusing the old
    attempt replays the old (cancelled) receipt and opens nothing."""
    monkeypatch.setattr(v3, "Clock", NowClock)
    w = HttpSetupWorld()
    w.new_epoch()
    w.cutover(0)
    w.scope()
    p1 = ls.preview(w.client, "freeze-for-baseline", {})
    a1 = uuid.uuid4().hex
    f1 = ls.run(w.client, "freeze-for-baseline", {}, confirm=p1["confirm"], attempt=a1, owner_token=w.owner_token())
    fid1 = f1["result"]["freezeId"]
    pc = ls.preview(w.client, "cancel-freeze", {"freeze_id": fid1})
    ls.run(w.client, "cancel-freeze", {"freeze_id": fid1}, confirm=pc["confirm"], attempt=uuid.uuid4().hex,
           owner_token=w.owner_token())
    assert ls.status(w.client)["freeze"] is None or ls.status(w.client)["freeze"]["freezeId"] != fid1 \
        or ls.status(w.client)["freeze"].get("state") != "open"
    p2 = ls.preview(w.client, "freeze-for-baseline", {})
    assert p2["confirm"] == p1["confirm"]                  # same cutover and scope: same confirmation
    replay = ls.run(w.client, "freeze-for-baseline", {}, confirm=p2["confirm"], attempt=a1, owner_token=w.owner_token())
    assert replay["result"]["freezeId"] == fid1            # the old attempt only replays the old receipt
    f2 = ls.run(w.client, "freeze-for-baseline", {}, confirm=p2["confirm"], attempt=uuid.uuid4().hex,
                owner_token=w.owner_token())
    assert f2["state"] == "committed" and f2["result"]["freezeId"] != fid1
    assert ls.status(w.client)["freeze"]["freezeId"] == f2["result"]["freezeId"]
