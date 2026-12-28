"""R184 unified protocol v3 (contract rev 4): the pilot rules, ledger level, offline.

Covers: owner operation receipts (§7); the long-video fence and its release (§9.1, the rev 2 High);
fence ownership G7; the shot chain G5; bind receipts and canonical locators (§8); archive receipts
(§9.2); provider-terminal evidence from Fal's documented request-list fields (B1); scope, freeze,
accumulator and baseline (§10.1); activation, Resume re-verification and idle-only replacement with
same-generation reconciliation evidence (§§10.2-10.5, B3)."""

import json
import uuid
from datetime import timedelta

import pytest

import test_r184_capacity_ledger as base
from test_r184_capacity_ledger import (ACCOUNT, ENDPOINT, ENV, OWNER, SHAPE, SPEC, SPEC_DIGEST, USD, Clock,
                                       MemTable, P)
from fal_capacity_ledger import (ROLE_ADOPT_LONG, ROLE_API, ROLE_COLLECT, ROLE_DISPATCH, ROLE_SETTLE, Caller,
                                 Ledger, LedgerRefused, OwnerToken, archive_path, canonical_locators, confirm_hash,
                                 request_digest, shot_bound_nano)

import hashlib
H = lambda c: hashlib.sha256(c.encode()).hexdigest()        # noqa: E731  (a 64-hex label)
QUOTE = H("q")
DEPLOY = {"imageDigest": "sha256:" + H("d"), "revision": "lane--r1", "clientId": str(uuid.UUID(int=7))}
RENDER_PERMS = sorted(["models:requests:read", "models:requests:submit:wan/v2.6/text-to-video"])
EGRESS = ["203.0.113.10"]


class V3World(base.World):
    """A pilot ledger taken through the v3 freeze-and-drain baseline and first activation."""

    def __init__(self, balance_usd=20, activate=True, resume=True):
        self.clock = Clock()
        self.table = MemTable()
        self.ledger = Ledger(self.table, account=ACCOUNT, environment=ENV, clock=self.clock, shapes=SPEC,
                             owner_oids=[OWNER], tag_secret=b"k")          # pilot rules: the default
        assert self.ledger.pilot is True
        self.ledger.init_account()
        self.gen, self.epoch, self.uti, self.ops = 0, 0, 0, 0
        self.api = Caller("api-oid", ROLE_API)
        self.settle = Caller("settle-oid", ROLE_SETTLE)
        self.collector = Caller("collector-oid", ROLE_COLLECT)
        self.lane = Caller("lane-oid", ROLE_DISPATCH["long-video"])
        self.adopter = Caller("adopter-oid", ROLE_ADOPT_LONG)
        self.last = None
        self.balance = balance_usd
        self.team_created = self.clock() - timedelta(hours=1)
        self.new_epoch()
        self.cutover(0)
        self.scope()
        self.freeze_id = self.freeze()
        self.poll(balance_usd)
        self.corroborate()
        self.baseline()
        if activate:
            self.activate()
            if resume:
                self.resume()

    # owner -------------------------------------------------------------------------------
    def op(self):
        self.ops += 1
        return f"op-{self.ops}"

    def owner(self, method, command, objects, values, **args):
        if method == "record_activation":
            d = values["dashboard"]
            args = {"dashboard_endpoints": d["endpoints"], "dashboard_ips": d["ipAllowlist"],
                    "dashboard_evidence_sha256": d["evidenceSha256"], "dashboard_team_fp": d["teamFp"],
                    "dashboard_key_id_fp": d["keyIdFp"], **args}
        return getattr(self.ledger, method)(self.api, self.token(command, objects, values), operation_id=self.op(),
                                            **args)

    def scope_doc(self, **over):
        doc = {"teamFp": ACCOUNT, "teamCreatedAt": self.team_created.isoformat(), "environment": ENV,
               "fundedNano": str(self.balance * USD), "paymentRefDigest": H("p"), "coverage": "app_only",
               "members": ["owner"], "keyCount": 3, "keyListDigest": H("k"),
               "readKeys": [{"keyIdFp": H("1"), "role": "billing", "effectivePermissions": ["billing:usage:read"]},
                            {"keyIdFp": H("2"), "role": "requests",
                             "effectivePermissions": sorted(["account:users:read", "billing:usage:read",
                                                             "models:requests:read"])},
                            {"keyIdFp": H("3"), "role": "adopter", "effectivePermissions": ["models:requests:read"]}],
               "approvedRender": {"endpoints": [ENDPOINT], "egressIps": EGRESS, "permissions": RENDER_PERMS,
                                  "maxLifetimeDays": 30}}
        doc.update(over)
        return doc

    def scope(self, doc=None):
        doc = doc or self.scope_doc()
        return self.owner("record_pilot_scope", "recordPilotScope", ["scope"], {"scope": doc}, scope=doc)

    def freeze(self):
        cut = dict(self.row("cutover"))
        values = {"scopeKey": "scope", "cutoverDigest": request_digest("cutover", cut)}
        return self.owner("freeze_for_baseline", "freezeForBaseline", ["account"], values)["freezeId"]

    def corr(self, scan, gen=None, status="read", count=0, start=None, end=None, freeze_id=None):
        gen = self.gen if gen is None else gen
        fid = freeze_id or self.freeze_id
        start = start or (self.team_created if scan == "exposure" else
                          datetime_of(self.row("freeze:" + fid)["freezeAt"]))
        return {"kind": "corr", "key": f"c-{fid}-{scan}-g{gen}", "scopeKey": "scope", "freezeId": fid,
                "epoch": self.epoch, "gen": gen, "scanType": scan, "readStatus": status, "count": count,
                "windowStart": start.isoformat(), "windowEnd": (end or self.clock()).isoformat(),
                "accountFp": ACCOUNT, "env": ENV}

    def collector_tick(self, tags_read=True, window_start=None, window_end=None, publish=True):
        """One collector run (re-review 4/5): a new writer-issued claim, the next observation
        generation, and the tick row as its last row."""
        self.clock.step(seconds=1)
        self.ledger.collector_claim(self.collector, expected=self.claim)        # a new run: a new claim
        self.observe(self.current_balance())
        start = window_start or (self.clock() - timedelta(days=30))
        row = {"kind": "tick", "key": f"d-{self.epoch}-g{self.gen}", "epoch": self.epoch, "gen": self.gen,
               "tagsRead": tags_read, "tagWindowStart": start.isoformat(),
               "tagWindowEnd": (window_end or self.clock()).isoformat(), "accountFp": ACCOUNT, "env": ENV}
        return self.publish(row) if publish else row

    def keys_row(self, listing=None, status="read", team=ACCOUNT, gen=None, freeze_id=None):
        """What the collector publishes from Fal's key list during the freeze (v3 build H4)."""
        gen = self.gen if gen is None else gen
        fid = freeze_id or self.freeze_id
        if listing is None:
            listing = [{"keyIdFp": k["keyIdFp"], "mode": "custom", "permissions": k["effectivePermissions"]}
                       for k in self.scope_doc()["readKeys"]]
        return {"kind": "keys", "key": f"k-{fid}-g{gen}", "freezeId": fid, "epoch": self.epoch, "gen": gen,
                "teamFp": team, "keys": json.dumps(sorted(listing, key=lambda e: e["keyIdFp"])), "readStatus": status,
                "accountFp": ACCOUNT, "env": ENV}

    def corroborate(self, keys=None, **kw):
        return self.publish(self.corr("exposure", **kw), self.corr("observation", **kw),
                            self.keys_row(**(keys or {}), gen=kw.get("gen")))

    def baseline(self, freeze_id=None):
        fid = freeze_id or self.freeze_id
        fr = self.table.rows.get((f"fal:{ACCOUNT}", "freeze:" + fid), {})
        values = {"balanceNano": fr.get("balanceNano") or None, "freezeId": fid}
        return self.owner("quiet_period_start", "quietPeriodStart", ["account"], values, freeze_id=fid)

    def recon(self, request_ids=(), billed_ids=(), status="read", gen=None, end=None, start=None):
        gen = self.gen if gen is None else gen
        return self.publish({"kind": "recon", "key": f"r-{self.epoch}-g{gen}", "epoch": self.epoch, "gen": gen,
                             "windowStart": start or self.acct()["baselineAt"],
                             "windowEnd": (end or self.clock()).isoformat(), "readStatus": status,
                             "requestIds": json.dumps(sorted(request_ids)), "billedIds": json.dumps(sorted(billed_ids)),
                             "accountFp": ACCOUNT, "env": ENV})

    def challenge(self, purpose):
        acct = self.acct()
        act = self.ledger._activation(acct)
        values = {"purpose": purpose, "baselineId": acct.get("baselineAt") or "",
                  "activationId": (act or {}).get("RowKey", ""), "stopVersion": int(acct.get("stopVersion", 0))}
        return self.owner("activation_challenge", "activationChallenge", ["account"], values, purpose=purpose)

    def attest(self, ch, *, key=H("r"), vault="v1", deployment=None, found=True, team=ACCOUNT, effective=None,
               obs_gen=None, policy_key=None):
        self.render_key = key
        self.ledger.attest_render(self.lane, challenge_id=ch["challengeId"], nonce=ch["nonce"], key_id_fp=key,
                                  vault_version=vault, deployment=deployment or DEPLOY)
        self.observe(self.current_balance())
        self.recon_for_current()
        self.ledger.attest_key_policy(self.collector, challenge_id=ch["challengeId"], nonce=ch["nonce"],
                                      found=found, key_list_digest=H("l"),
                                      obs_gen=self.gen if obs_gen is None else obs_gen, team_fp=team,
                                      key_id_fp=policy_key or key, effective=effective or self.effective())

    def recon_for_current(self):
        out = self.recon()
        self.end_tick()
        return out

    def end_tick(self):
        """R184.ATT-WINDOW rev 3: the collector run's last row, for the current generation."""
        return self.publish({"kind": "tick", "key": f"d-{self.epoch}-g{self.gen}", "epoch": self.epoch, "gen": self.gen,
                             "tagsRead": True, "tagWindowStart": (self.clock() - timedelta(days=30)).isoformat(),
                             "tagWindowEnd": self.clock().isoformat(), "accountFp": ACCOUNT, "env": ENV})

    def current_balance(self):
        return self.balance

    def effective(self, **over):
        """Rev 5: what Fal's key list reports (collector attestation)."""
        eff = {"mode": "custom", "permissions": RENDER_PERMS,
               "expiresAt": (self.clock() + timedelta(days=29)).isoformat()}
        eff.update(over)
        return eff

    dashboard_over = {}

    def dashboard(self):
        """Rev 5: what the owner reads in Fal's dashboard (inside the confirmed activation)."""
        return {"endpoints": [ENDPOINT], "ipAllowlist": EGRESS, "evidenceSha256": H("screenshot"),
                "teamFp": ACCOUNT, "keyIdFp": getattr(self, "render_key", H("r")), **self.dashboard_over}

    def activation_values(self, ch, replaces=None):
        snap = self.ledger.challenge_snapshot(self.acct(), ch["challengeId"])
        return {**{k: snap[k] for k in ("renderDigest", "policyDigest", "obsGen", "balanceNano", "evidenceDigest")},
                "dashboard": self.dashboard(), "replaces": replaces}

    def activate(self, key=H("r"), **kw):
        ch = self.challenge("activate")
        self.attest(ch, key=key, **kw)
        return self.owner("record_activation", "recordActivation", ["challenge:" + ch["challengeId"]],
                          self.activation_values(ch), challenge_id=ch["challengeId"])

    def resume(self, **kw):
        ch = self.challenge("reverify")
        self.attest(ch, **kw)
        acct = self.acct()
        snap = self.ledger.challenge_snapshot(acct, ch["challengeId"])
        values = {"stopVersion": int(acct.get("stopVersion", 0)),
                  "activationId": self.ledger._activation(acct)["RowKey"], "challengeId": ch["challengeId"],
                  "evidenceDigest": snap["evidenceDigest"]}
        return self.owner("resume", "resume", ["account"], values, challenge_id=ch["challengeId"])

    def quote_expiry(self):
        return (self.clock() + timedelta(minutes=10)).isoformat()      # a real 5.2.2 quote's lifetime

    def approve(self, approval_id, shots, lane="long-video", fresh=(), operation_id=None, quote=QUOTE,
                endpoint=ENDPOINT, quote_expires_at=None):
        quote_expires_at = quote_expires_at or self.quote_expiry()
        total = sum(shot_bound_nano(15, "0.10", int(1.5 * USD)) for s in shots)
        values = {"lane": lane, "project": "p1", "cutoff": self.cutoff(), "maxChargeNano": str(total),
                  "shots": [[s["logicalShotId"], s["digest"], s["shape"], 15, SPEC_DIGEST] for s in shots],
                  "freshRender": sorted(fresh), "quoteDigest": quote, "endpoint": endpoint,
                  "quoteExpiresAt": quote_expires_at}
        tok = self.token("approve", ["approval:" + approval_id] + [s["logicalShotId"] for s in shots], values)
        if lane == "long-video":                             # 5.3: Studio registers the exact quote first
            from fal_capacity_ledger import LedgerRefused
            build = dict(approval_id=approval_id, project="p1", owner_ref=H("o"), quote_digest=quote,
                         quote_expires_at=quote_expires_at)
            try:
                self.ledger.prepare_build(self.api, **build)
                self.ledger.open_build(self.api, **build)
            except LedgerRefused:
                pass                                         # approve gives its own reason
        return self.ledger.approve(self.api, tok, approval_id=approval_id, lane=lane, project="p1",
                                   cutoff=self.cutoff(), shots=shots, fresh_render=fresh, quote_digest=quote,
                                   endpoint=endpoint, operation_id=operation_id or self.op(),
                                   quote_expires_at=quote_expires_at)

    def worker(self, lane="long-video", oid="lane-oid"):
        c = Caller(oid, ROLE_DISPATCH[lane])
        c.execution_id = self.ledger.acquire_lane_lock(c, lane=lane)["executionId"]
        return c

    # dispatch ----------------------------------------------------------------------------
    def send(self, worker, item, *, key=H("r"), vault="v1", deployment=None):
        i = self.ledger.create_intent(worker, item_key=item)
        res = self.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"],
                                       payload=P(int(item.rsplit(":", 1)[1])), key_id_fp=key,
                                       vault_version=vault, deployment=deployment or DEPLOY)
        return i, res

    def result(self, worker, attempt, rid, *, status=None, response=None):
        s, r = canonical_locators(ENDPOINT, rid)
        self.ledger.record_send_result(worker, attempt_key=attempt, request_id=rid,
                                       status_url=s if status is None else status,
                                       response_url=r if response is None else response)

    def terminal(self, rid, code=200, endpoint=ENDPOINT, ended=None, account=ACCOUNT):
        ended = self.clock().isoformat() if ended is None else ended         # after the send, not before
        self.publish({"kind": "reqterm", "key": f"t-{rid}", "request_id": rid, "accountFp": account, "env": ENV,
                      "endpoint_id": endpoint, "ended_at": ended, "status_code": code, "readComplete": True})
        return f"t-{rid}"

    def complete_shot(self, worker, item, rid=None, *, archive=True):
        """Send, bind, prove terminal, bill, finalize and archive one shot."""
        rid = rid or str(uuid.uuid4())
        i, res = self.send(worker, item)
        assert res["state"] == "sending", res
        self.result(worker, i["attempt"], rid)
        ev = self.terminal(rid)
        self.ledger.record_provider_terminal(self.settle, attempt_key=i["attempt"], request_id=rid,
                                             status="COMPLETED", evidence_key=ev)
        self.bill(rid, 1.5)
        base.release(self, rid)
        assert self.ledger.finalize_item(self.settle, item_key=item) == {"state": "final"}
        if archive:
            self.archive(item)
        return i, rid

    def archive(self, item, **over):
        bind = self.ledger.read_bind(self.adopter, item_key=item)
        args = {"bind_id": bind["bindId"], "blob_key": archive_path("p1", bind["approvalId"],
                                                                     int(item.rsplit(":", 1)[1]) + 1, bind["bindId"]),
                "blob_etag": '"0x8DD"', "size_bytes": 1234, "sha256_hex": H("a")}
        args.update(over)
        return self.ledger.record_archive(self.adopter, **args)

    def stop(self):
        self.ledger.stop(self.api)


def datetime_of(s):
    from datetime import datetime
    return datetime.fromisoformat(s)


@pytest.fixture
def w():
    return V3World()


def code(excinfo):
    return excinfo.value.code


# ================================================================== baseline and activation (§10, B3)
def test_the_v3_world_reaches_a_baseline_and_a_first_activation_and_resume(w):
    acct = w.acct()
    assert acct["baselineSet"] is True and acct["freezeId"] == "" and acct["activationId"]
    assert acct["admissionStopped"] is False and acct["dispatchStopped"] is False
    assert w.ledger.read_activation(w.api)["keyIdFp"] == H("r")


def test_a_fourth_key_or_a_write_permission_is_refused_in_the_scope():
    w = V3World(activate=False)
    for bad in ({"keyCount": 4},
                {"readKeys": w.scope_doc()["readKeys"][:2] + [{"keyIdFp": H("3"), "role": "adopter",
                                                                "effectivePermissions": ["models:requests:submit"]}]},
                {"readKeys": w.scope_doc()["readKeys"][:1] + [{"keyIdFp": H("2"), "role": "requests",
                                                                "effectivePermissions": ["billing:usage:read"]},
                                                               w.scope_doc()["readKeys"][2]]}):
        ledger = Ledger(MemTable(), account=ACCOUNT, environment=ENV, clock=w.clock, shapes=SPEC)
        assert ledger._scope_valid(w.scope_doc(**bad)) is False
    with pytest.raises(LedgerRefused) as e:
        w.scope()
    assert code(e) == "scope_exists"


# 12-22 (Scott): Fal's BILLING preset, exactly as the collector read it in Production (P11s).
BILLING_PRESET = sorted(["account:settings:read", "account:users:read", "auth:keys:read", "billing:balance:read",
                         "billing:contracts:read", "billing:invoices:read", "billing:settings:read",
                         "billing:spending:read", "billing:usage:read", "models:list"])


def test_the_billing_preset_with_models_list_is_a_valid_read_key_and_passes_the_baseline_key_check():
    w = V3World(activate=False)
    keys = [dict(w.scope_doc()["readKeys"][0], effectivePermissions=BILLING_PRESET)] + w.scope_doc()["readKeys"][1:]
    ledger = Ledger(MemTable(), account=ACCOUNT, environment=ENV, clock=w.clock, shapes=SPEC)
    assert ledger._scope_valid(w.scope_doc(readKeys=keys)) is True


@pytest.mark.parametrize("perm", ["models:submit", "models:list:write", "xmodels:list", "models:listx", "models:list "])
def test_only_exactly_models_list_is_accepted_beside_read_permissions(perm):
    w = V3World(activate=False)
    keys = [dict(w.scope_doc()["readKeys"][0], effectivePermissions=sorted(["billing:usage:read", perm]))] \
        + w.scope_doc()["readKeys"][1:]
    ledger = Ledger(MemTable(), account=ACCOUNT, environment=ENV, clock=w.clock, shapes=SPEC)
    assert ledger._scope_valid(w.scope_doc(readKeys=keys)) is False


def test_freeze_accumulator_breaks_on_a_balance_change_and_the_baseline_is_refused():
    w = V3World.__new__(V3World)
    w.clock, w.table = Clock(), MemTable()
    w.ledger = Ledger(w.table, account=ACCOUNT, environment=ENV, clock=w.clock, shapes=SPEC, owner_oids=[OWNER])
    w.ledger.init_account()
    w.gen, w.epoch, w.uti, w.ops, w.balance, w.last = 0, 0, 0, 0, 20, None
    w.api, w.settle = Caller("api-oid", ROLE_API), Caller("settle-oid", ROLE_SETTLE)
    w.collector = Caller("collector-oid", ROLE_COLLECT)
    w.team_created = w.clock() - timedelta(hours=1)
    w.new_epoch()
    w.cutover(0)
    w.scope()
    w.freeze_id = w.freeze()
    for i in range(62):
        w.observe(20 if i != 30 else 19)          # one changed reading mid-window
        w.clock.step(minutes=1)
    w.observe(20)
    w.corroborate()
    assert w.row("freeze:" + w.freeze_id)["broken"] == "balance_changed"
    with pytest.raises(LedgerRefused) as e:
        w.baseline()
    assert code(e) == "freeze_broken"


def test_mixed_generation_corroboration_is_refused():
    w = V3World.__new__(V3World)
    w.clock, w.table = Clock(), MemTable()
    w.ledger = Ledger(w.table, account=ACCOUNT, environment=ENV, clock=w.clock, shapes=SPEC, owner_oids=[OWNER])
    w.ledger.init_account()
    w.gen, w.epoch, w.uti, w.ops, w.balance, w.last = 0, 0, 0, 0, 20, None
    w.api, w.settle = Caller("api-oid", ROLE_API), Caller("settle-oid", ROLE_SETTLE)
    w.collector = Caller("collector-oid", ROLE_COLLECT)
    w.team_created = w.clock() - timedelta(hours=1)
    w.new_epoch()
    w.cutover(0)
    w.scope()
    w.freeze_id = w.freeze()
    w.poll(20)
    w.publish(w.corr("exposure", gen=w.gen - 1), w.corr("observation"))     # exposure from an older generation
    with pytest.raises(LedgerRefused) as e:
        w.baseline()
    assert code(e) == "corroboration_missing"


def test_activation_needs_the_key_in_this_teams_list_and_the_exact_policy():
    for kw, want in (({"found": False}, "activation_invalid"),
                     ({"team": "other-team"}, "activation_invalid"),
                     ({"policy_key": H("x")}, "activation_invalid"),
                     ({"effective": "preset"}, "activation_invalid"),
                     ({"effective": "wider-permissions"}, "activation_invalid"),
                     ({"dashboard": {"endpoints": ["fal-ai/other"]}}, "activation_invalid"),
                     ({"dashboard": {"ipAllowlist": []}}, "activation_invalid"),
                     ({"dashboard": {"evidenceSha256": "not-a-hash"}}, "activation_invalid"),
                     ({"effective": "31-days"}, "activation_invalid")):
        w = V3World(activate=False)
        kw = dict(kw)
        if "dashboard" in kw:
            w.dashboard_over = kw.pop("dashboard")
        if kw.get("effective") == "preset":
            kw["effective"] = w.effective(mode="preset")
        elif kw.get("effective") == "wider-permissions":
            kw["effective"] = w.effective(permissions=RENDER_PERMS + ["models:requests:submit:*"])
        elif kw.get("effective") == "31-days":
            kw["effective"] = w.effective(expiresAt=(w.clock() + timedelta(days=31)).isoformat())
        with pytest.raises(LedgerRefused) as e:
            w.activate(**kw)
        assert code(e) == want, kw


def test_first_activation_evidence_must_be_fresh_complete_and_same_generation():
    w = V3World(activate=False)
    ch = w.challenge("activate")
    w.ledger.attest_render(w.lane, challenge_id=ch["challengeId"], nonce=ch["nonce"], key_id_fp=H("r"),
                           vault_version="v1", deployment=DEPLOY)
    w.observe(20)
    w.recon(end=w.clock() + timedelta(minutes=5))                  # a window end in the future
    w.ledger.attest_key_policy(w.collector, challenge_id=ch["challengeId"], nonce=ch["nonce"], found=True,
                               key_list_digest=H("l"), obs_gen=w.gen, team_fp=ACCOUNT, key_id_fp=H("r"),
                               effective=w.effective())
    with pytest.raises(LedgerRefused) as e:
        w.owner("record_activation", "recordActivation", ["challenge:" + ch["challengeId"]],
                w.activation_values(ch), challenge_id=ch["challengeId"])
    assert code(e) == "evidence_incomplete"


def test_send_rebinds_the_exact_activated_credential(w):
    w.approve("a1", w.shots(1))
    worker = w.worker()
    for over in ({"key": H("z")}, {"vault": "v2"}, {"deployment": dict(DEPLOY, revision="lane--r2")}):
        with pytest.raises(LedgerRefused) as e:
            w.send(worker, "item:a1:000", **over)
        assert code(e) == "activation_mismatch", over
        att = w.ledger._get(w.ledger._get("item:a1:000")["activeAttempt"])
        w.ledger.abandon_attempt(worker, attempt_key=att["RowKey"])


def test_a_stop_invalidates_a_reverify_challenge_and_resume_needs_one(w):
    w.stop()
    ch = w.challenge("reverify")
    w.stop()                                                        # a new stop version
    with pytest.raises(LedgerRefused) as e:
        w.attest(ch)
    assert code(e) == "challenge_stale"


def test_resume_refuses_unmatched_spend_since_the_baseline(w):
    w.stop()
    ch = w.challenge("reverify")
    w.recon_for_current = lambda: w.recon(request_ids=[str(uuid.uuid4())])      # an unbound request
    w.attest(ch)
    acct = w.acct()
    values = {"stopVersion": int(acct["stopVersion"]), "activationId": w.ledger._activation(acct)["RowKey"],
              "challengeId": ch["challengeId"],
              "evidenceDigest": w.ledger.challenge_snapshot(acct, ch["challengeId"])["evidenceDigest"]}
    with pytest.raises(LedgerRefused) as e:
        w.owner("resume", "resume", ["account"], values, challenge_id=ch["challengeId"])
    assert code(e) == "evidence_incomplete"


def test_revoke_then_replace_only_when_idle_after_a_completed_shot(w):
    w.approve("a1", w.shots(1))
    worker = w.worker()
    w.complete_shot(worker, "item:a1:000")
    assert w.row("approval:a1")["state"] == "complete"
    w.ledger.release_lane(worker, lane="long-video")
    w.collector_tick()
    assert w.ledger.release_fence(w.settle) == {"released": True}
    w.stop()
    act = w.ledger._activation(w.acct())
    aid = act["RowKey"][len("activation:"):]
    w.owner("revoke_activation", "revokeActivation", ["activation:" + aid],
            {"activationId": aid, "stopVersion": int(w.acct()["stopVersion"])}, activation_id=aid)
    with pytest.raises(LedgerRefused) as e:
        w.send(w.worker(), "item:a1:000")
    assert code(e) in ("stopped", "item_not_admitted", "activation_revoked")
    ch = w.challenge("replace")
    bound = [w.row(k)["requestId"] for (pk, k) in list(w.table.rows) if k.startswith("bind:item:")]
    w.recon_for_current = lambda: (w.recon(request_ids=bound, billed_ids=bound), w.end_tick())   # all bound
    w.attest(ch, key=H("n"))
    res = w.owner("record_activation", "recordActivation", ["challenge:" + ch["challengeId"]],
                  w.activation_values(ch, replaces=act["RowKey"]), challenge_id=ch["challengeId"],
                  replaces=act["RowKey"])
    assert w.ledger.read_activation(w.api)["keyIdFp"] == H("n") and res["activationId"].startswith("activation:")


def test_replace_is_refused_while_not_idle(w):
    w.approve("a1", w.shots(1))
    w.stop()
    aid = w.ledger._activation(w.acct())["RowKey"][len("activation:"):]
    w.owner("revoke_activation", "revokeActivation", ["activation:" + aid],
            {"activationId": aid, "stopVersion": int(w.acct()["stopVersion"])}, activation_id=aid)
    with pytest.raises(LedgerRefused) as e:
        w.challenge("replace")
    assert code(e) == "not_idle"                                    # an active approval and its fence


# ================================================================== receipts (§7)
def test_owner_receipts_replay_and_conflict(w):
    shots = w.shots(1)
    first = w.approve("a1", shots, operation_id="approve:a1")
    again = w.approve("a1", shots, operation_id="approve:a1")       # same ID and payload: stored result
    assert again == first
    with pytest.raises(LedgerRefused) as e:
        w.approve("a2", shots, operation_id="approve:a1")
    assert code(e) == "operation_conflict"
    assert w.ledger.read_op(w.api, operation_id="approve:a1")["requestDigest"] == request_digest(
        "approve", dict(approval_id="a1", lane="long-video", project="p1", cutoff=w.cutoff(), shots=shots,
                        fresh_render=[], quote_digest=QUOTE, endpoint=ENDPOINT, quote_expires_at=w.quote_expiry()))


# ================================================================== fence (§9.1) and G7
def test_the_fence_is_held_while_the_approval_is_active_even_before_shot_one(w):
    w.approve("a1", w.shots(2))
    with pytest.raises(LedgerRefused) as e:
        w.ledger.release_fence(w.settle)
    assert code(e) == "fence_not_releasable"                         # right after approval
    with pytest.raises(LedgerRefused) as e:
        w.approve("b1", w.shots(1, prefix="b"))
    assert code(e) == "lane_fenced"


def test_the_fence_is_held_between_shots(w):
    w.approve("a1", w.shots(2))
    worker = w.worker()
    w.complete_shot(worker, "item:a1:000")                            # shot 1 final, archived, terminal
    with pytest.raises(LedgerRefused) as e:
        w.ledger.release_fence(w.settle)
    assert code(e) == "fence_not_releasable"


@pytest.mark.parametrize("state", ["created", "sending", "submitted", "unknown"])
def test_a_cancelled_approval_keeps_the_fence_until_its_sends_are_drained(w, state):
    w.approve("a1", w.shots(2))
    worker = w.worker()
    rid = str(uuid.uuid4())
    i = w.ledger.create_intent(worker, item_key="item:a1:000")
    if state != "created":
        w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=P(0),
                              key_id_fp=H("r"), vault_version="v1", deployment=DEPLOY)
    if state == "submitted":
        w.result(worker, i["attempt"], rid)
    if state == "unknown":
        w.ledger.record_unknown(worker, attempt_key=i["attempt"])
    w.ledger.cancel(w.api, approval_id="a1")
    with pytest.raises(LedgerRefused) as e:
        w.ledger.release_fence(w.settle)
    assert code(e) == "fence_not_releasable"
    with pytest.raises(LedgerRefused) as e:
        w.approve("b1", w.shots(1, prefix="b"))
    assert code(e) == "lane_fenced"
    if state == "created":
        w.ledger.abandon_attempt(worker, attempt_key=i["attempt"])
    elif state == "sending":
        w.result(worker, i["attempt"], rid)                            # binds after cancel (no reopening)
        assert w.ledger.bind_status(w.row(i["attempt"])) == "adoptable"
    if state in ("sending", "submitted"):
        ev = w.terminal(rid)
        w.ledger.record_provider_terminal(w.settle, attempt_key=i["attempt"], request_id=rid, status="COMPLETED",
                                          evidence_key=ev)
    if state == "unknown":
        with pytest.raises(LedgerRefused):                            # no ID ever learned, no tag: held
            w.ledger.record_provider_terminal(w.settle, attempt_key=i["attempt"], request_id=rid,
                                              status="COMPLETED", evidence_key="t-" + rid)
        w.tag(i["attempt"], rid)                                       # tagged billing joins tag -> ID
        ev = w.terminal(rid)
        w.ledger.record_provider_terminal(w.settle, attempt_key=i["attempt"], request_id=rid, status="COMPLETED",
                                          evidence_key=ev)
    w.collector_tick()
    assert w.ledger.release_fence(w.settle) == {"released": True}
    w.ledger.release_lane(worker, lane="long-video") if not w.row("lane:long-video").get("inflight") else None
    w.ledger.decline_build(w.api, approval_id="b1")                    # as Studio does after any refusal
    assert w.approve("b2", w.shots(1, prefix="b"))["approvalId"] == "b2"


def test_a_tombstone_never_takes_the_fence(w):
    w.ledger.cancel(w.api, approval_id="late")
    assert w.row("approval:late")["state"] == "cancelled" and w.acct().get("lvFence", "") == ""
    with pytest.raises(LedgerRefused) as e:
        w.approve("late", w.shots(1))
    assert code(e) == "approval_exists"
    assert w.approve("a1", w.shots(1))["approvalId"] == "a1"


def test_g7_an_approval_that_does_not_own_the_fence_can_never_create_or_authorize_a_send(w):
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i = w.ledger.create_intent(worker, item_key="item:a1:000")
    acct = w.acct()
    w.table.rows[(f"fal:{ACCOUNT}", "account")] = type(acct)({**acct, "lvFence": json.dumps(
        {"approvalId": "someone-else", "since": "x"})}, acct.metadata) if hasattr(acct, "metadata") else None
    res = w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=P(0),
                                key_id_fp=H("r"), vault_version="v1", deployment=DEPLOY)
    assert res == {"state": "aborted_unsent", "reason": "fence_not_owned"} and "authorization" not in res
    with pytest.raises(LedgerRefused) as e:
        w.ledger.create_intent(worker, item_key="item:a1:000")
    assert code(e) == "lane_fenced"


def test_no_command_can_clear_the_fence_except_release_fence():
    import ledger_writer_service as svc
    assert [n for n in svc.COMMANDS if "fence" in n] == ["release_fence"]
    assert svc.COMMANDS["release_fence"][0] == (ROLE_SETTLE,)


# ================================================================== chain (G5), bind (§8), archive (§9.2)
def test_shot_two_waits_for_shot_one_final_and_archived(w):
    w.approve("a1", w.shots(2))
    worker = w.worker()
    w.complete_shot(worker, "item:a1:000", archive=False)
    with pytest.raises(LedgerRefused) as e:
        w.ledger.create_intent(worker, item_key="item:a1:001")
    assert code(e) == "predecessor_open"                             # billed final, not archived
    w.archive("item:a1:000")
    w.complete_shot(worker, "item:a1:001")
    assert w.row("approval:a1")["state"] == "complete"
    w.collector_tick()
    assert w.ledger.release_fence(w.settle) == {"released": True}


def test_billing_before_an_adopter_failure_never_unlocks_shot_two(w):
    w.approve("a1", w.shots(2))
    worker = w.worker()
    w.complete_shot(worker, "item:a1:000", archive=False)            # adopter 403: no archive receipt
    for _ in range(3):
        with pytest.raises(LedgerRefused) as e:
            w.ledger.create_intent(worker, item_key="item:a1:001")
        assert code(e) == "predecessor_open"


@pytest.mark.parametrize("status,response", [
    ("https://queue.fal.run/wan/v2.6/requests/{rid}/status/", None),         # trailing slash
    ("https://queue.fal.run/wan/v2.6/text-to-video/requests/{rid}/status", None),   # sub-path in status
    ("https://queue.fal.run/fal-ai/other/requests/{rid}/status", None),       # wrong owner/app
    ("http://queue.fal.run/wan/v2.6/requests/{rid}/status", None),            # http
    ("https://queue.fal.run:443/wan/v2.6/requests/{rid}/status", None),       # port
    ("https://queue.fal.run/wan/v2.6/requests/{other}/status?id={rid}", None),  # ID only in the query
    (None, "https://queue.fal.run/wan/v2.6/requests/{rid}/result"),           # wrong result route
])
def test_a_non_canonical_locator_binds_without_being_adoptable_and_stops_the_chain(w, status, response):
    w.approve("a1", w.shots(2))
    worker = w.worker()
    rid, other = str(uuid.uuid4()), str(uuid.uuid4())
    i, _ = w.send(worker, "item:a1:000")
    fmt = lambda u: None if u is None else u.format(rid=rid, other=other)   # noqa: E731
    w.result(worker, i["attempt"], rid, status=fmt(status), response=fmt(response))
    assert w.ledger.bind_status(w.row(i["attempt"])) == "bound_no_locator"
    assert w.ledger.read_bind(w.adopter, item_key="item:a1:000")["statusUrl"] is None
    with pytest.raises(LedgerRefused) as e:
        w.archive("item:a1:000")
    assert code(e) == "bind_not_adoptable"
    with pytest.raises(LedgerRefused) as e:
        w.ledger.create_intent(worker, item_key="item:a1:001")
    assert code(e) == "predecessor_failed"


def test_a_request_id_bound_elsewhere_records_but_never_binds(w):
    w.approve("a1", w.shots(2))
    worker = w.worker()
    i, rid = w.complete_shot(worker, "item:a1:000")
    i2, _ = w.send(worker, "item:a1:001")
    w.result(worker, i2["attempt"], rid)                             # the same ID again
    assert w.ledger.bind_status(w.row(i2["attempt"])) == "rejected"
    with pytest.raises(LedgerRefused):
        w.ledger.read_bind(w.adopter, item_key="item:a1:001")


def test_archive_receipt_path_replay_and_conflict(w):
    w.approve("a1", w.shots(1))
    worker = w.worker()
    w.complete_shot(worker, "item:a1:000", archive=False)
    bind = w.ledger.read_bind(w.adopter, item_key="item:a1:000")
    with pytest.raises(LedgerRefused) as e:
        w.archive("item:a1:000", blob_key=archive_path("p1", "a1", 2, bind["bindId"]))
    assert code(e) == "archive_path_invalid"
    assert w.archive("item:a1:000") == {"archived": True}
    assert w.archive("item:a1:000") == {"archived": True}             # same payload: idempotent
    with pytest.raises(LedgerRefused) as e:
        w.archive("item:a1:000", sha256_hex=H("b"))
    assert code(e) == "archive_exists"
    with pytest.raises(LedgerRefused):
        w.ledger.record_archive(w.settle, bind_id=bind["bindId"], blob_key="x", blob_etag="e", size_bytes=1,
                                sha256_hex=H("a"))                     # only the adopter may write it


# ================================================================== B1: provider-terminal evidence
def test_terminal_evidence_must_match_account_endpoint_and_bound_id(w):
    w.approve("a1", w.shots(1))
    worker = w.worker()
    rid = str(uuid.uuid4())
    i, _ = w.send(worker, "item:a1:000")
    w.result(worker, i["attempt"], rid)
    for kw in ({"endpoint": "fal-ai/other"}, {"account": "acct-other"}, {"ended": ""}):
        other = str(uuid.uuid4()) if kw else rid
        ev = w.terminal(rid, **kw)
        with pytest.raises(LedgerRefused) as e:
            w.ledger.record_provider_terminal(w.settle, attempt_key=i["attempt"], request_id=rid,
                                              status="COMPLETED", evidence_key=ev)
        assert code(e) == "evidence_missing", kw
        w.table.rows.pop((f"fal:{ACCOUNT}", "ev:reqterm:" + ev), None)
        del other


def test_terminal_evidence_has_one_canonical_key_per_request(w):
    rid = str(uuid.uuid4())
    for key, req in ((f"t-x-{rid}", rid), ("t-not-a-uuid", "not-a-uuid")):
        with pytest.raises(LedgerRefused) as e:
            w.publish({"kind": "reqterm", "key": key, "request_id": req, "accountFp": ACCOUNT, "env": ENV,
                       "endpoint_id": ENDPOINT, "ended_at": "2026-12-18T20:00:00+00:00", "status_code": 200,
                       "readComplete": True})
        assert code(e) == "evidence_invalid"


def test_terminal_status_words_come_from_the_numeric_code(w):
    w.approve("a1", w.shots(2))
    worker = w.worker()
    rid = str(uuid.uuid4())
    i, _ = w.send(worker, "item:a1:000")
    w.result(worker, i["attempt"], rid)
    ev = w.terminal(rid, code=500)
    with pytest.raises(LedgerRefused) as e:
        w.ledger.record_provider_terminal(w.settle, attempt_key=i["attempt"], request_id=rid, status="COMPLETED",
                                          evidence_key=ev)
    assert code(e) == "evidence_conflict"
    w.ledger.record_provider_terminal(w.settle, attempt_key=i["attempt"], request_id=rid, status="FAILED",
                                      evidence_key=ev)
    assert w.ledger.finalize_item(w.settle, item_key="item:a1:000") == {"state": "unresolved"}
    with pytest.raises(LedgerRefused) as e:
        w.ledger.create_intent(worker, item_key="item:a1:001")
    assert code(e) == "predecessor_failed"


def test_finalize_needs_provider_terminal_and_billing(w):
    w.approve("a1", w.shots(1))
    worker = w.worker()
    rid = str(uuid.uuid4())
    i, _ = w.send(worker, "item:a1:000")
    w.result(worker, i["attempt"], rid)
    with pytest.raises(LedgerRefused) as e:
        w.ledger.finalize_item(w.settle, item_key="item:a1:000")
    assert code(e) == "evidence_missing"
    ev = w.terminal(rid)
    w.ledger.record_provider_terminal(w.settle, attempt_key=i["attempt"], request_id=rid, status="COMPLETED",
                                      evidence_key=ev)
    with pytest.raises(LedgerRefused) as e:
        w.ledger.finalize_item(w.settle, item_key="item:a1:000")
    assert code(e) == "billing_missing"
    w.bill(rid, 1.5)
    assert w.ledger.finalize_item(w.settle, item_key="item:a1:000") == {"state": "final"}


def test_ambiguous_tag_joins_keep_the_fence(w):
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i, _ = w.send(worker, "item:a1:000")
    w.ledger.record_unknown(worker, attempt_key=i["attempt"])
    r1, r2 = str(uuid.uuid4()), str(uuid.uuid4())
    w.tag(i["attempt"], r1)
    w.tag(i["attempt"], r2)                                           # two IDs for one tag
    ev = w.terminal(r1)
    with pytest.raises(LedgerRefused) as e:
        w.ledger.record_provider_terminal(w.settle, attempt_key=i["attempt"], request_id=r1, status="COMPLETED",
                                          evidence_key=ev)
    assert code(e) == "evidence_conflict"


# ================================================================== v3 build review Highs (836bdb8)
def test_h1_a_second_tagged_request_holds_the_fence_after_the_first_is_terminal(w):
    w.approve("a1", w.shots(1))
    worker = w.worker()
    a, b = str(uuid.uuid4()), str(uuid.uuid4())
    i, _ = w.send(worker, "item:a1:000")
    w.result(worker, i["attempt"], a)
    w.ledger.record_provider_terminal(w.settle, attempt_key=i["attempt"], request_id=a, status="COMPLETED",
                                      evidence_key=w.terminal(a))
    w.tag(i["attempt"], b)                                       # a second request carrying the same tag
    w.ledger.cancel(w.api, approval_id="a1")
    with pytest.raises(LedgerRefused) as e:
        w.ledger.release_fence(w.settle)
    assert code(e) == "fence_not_releasable"
    assert w.ledger.read_fence(w.api) is not None


def test_h1_terminal_evidence_from_before_the_send_is_refused(w):
    w.approve("a1", w.shots(1))
    worker = w.worker()
    rid = str(uuid.uuid4())
    i, _ = w.send(worker, "item:a1:000")
    w.result(worker, i["attempt"], rid)
    old = w.terminal(rid, ended=(w.clock() - timedelta(hours=1)).isoformat())
    with pytest.raises(LedgerRefused) as e:
        w.ledger.record_provider_terminal(w.settle, attempt_key=i["attempt"], request_id=rid, status="COMPLETED",
                                          evidence_key=old)
    assert code(e) == "evidence_missing"


def test_h3_an_epoch_roll_after_the_attestation_voids_the_activation():
    w = V3World(activate=False)
    ch = w.challenge("activate")
    w.attest(ch)
    values = w.activation_values(ch)                             # what the owner confirmed (epoch 1)
    w.new_epoch()                                                # the collector rolls ...
    w.gen = 0
    for _ in range(int(values["obsGen"])):                       # ... and republishes the same generation number
        w.observe(w.current_balance())
    w.recon()
    with pytest.raises(LedgerRefused) as e:
        w.owner("record_activation", "recordActivation", ["challenge:" + ch["challengeId"]], values,
                challenge_id=ch["challengeId"])
    assert code(e) in ("challenge_stale", "evidence_changed", "confirm_mismatch")
    assert w.ledger.read_activation(w.api) is None


def test_h5_one_clip_is_refused_by_the_writer_in_pilot_mode(w):
    with pytest.raises(LedgerRefused) as e:
        w.approve("oc1", w.shots(1), lane="one-clip")
    assert code(e) == "lane_disabled"


def test_h5_a_one_clip_attempt_created_before_the_pilot_gets_no_send_authorization():
    w = V3World()
    w.ledger.pilot = False                                       # created under v2 rules ...
    shots = w.shots(1)
    total = sum(shot_bound_nano(15, "0.10", int(1.5 * USD)) for s in shots)
    values = {"lane": "one-clip", "project": "p1", "cutoff": w.cutoff(), "maxChargeNano": str(total),
              "shots": [[s["logicalShotId"], s["digest"], s["shape"], 15, SPEC_DIGEST] for s in shots],
              "freshRender": []}                                # the v2 confirmation inputs
    w.ledger.approve(w.api, w.token("approve", ["approval:oc1"] + [s["logicalShotId"] for s in shots], values),
                     approval_id="oc1", lane="one-clip", project="p1", cutoff=w.cutoff(), shots=shots)
    worker = w.worker("one-clip", oid="oneclip-oid")
    i = w.ledger.create_intent(worker, item_key="item:oc1:000")
    w.ledger.pilot = True                                        # ... then the pilot rules are on
    with pytest.raises(LedgerRefused) as e:
        w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=P(0))
    assert code(e) == "lane_disabled"




def _pre_baseline():
    w = V3World.__new__(V3World)
    w.clock, w.table = Clock(), MemTable()
    w.ledger = Ledger(w.table, account=ACCOUNT, environment=ENV, clock=w.clock, shapes=SPEC, owner_oids=[OWNER])
    w.ledger.init_account()
    w.gen, w.epoch, w.uti, w.ops, w.balance, w.last = 0, 0, 0, 0, 20, None
    w.api, w.settle = Caller("api-oid", ROLE_API), Caller("settle-oid", ROLE_SETTLE)
    w.collector = Caller("collector-oid", ROLE_COLLECT)
    w.team_created = w.clock() - timedelta(hours=1)
    w.new_epoch()
    w.cutover(0)
    w.scope()
    w.freeze_id = w.freeze()
    w.poll(20)
    return w


@pytest.mark.parametrize("case", ["fourth_submit_key", "missing_key", "wider_permissions", "other_team", "unread",
                                  "no_row"])
def test_h4_the_baseline_verifies_the_three_read_keys_against_fals_list(case):
    w = _pre_baseline()
    listing = [{"keyIdFp": k["keyIdFp"], "mode": "custom", "permissions": k["effectivePermissions"]}
               for k in w.scope_doc()["readKeys"]]
    kw = {}
    if case == "fourth_submit_key":
        kw["listing"] = listing + [{"keyIdFp": H("rogue"), "mode": "preset",
                                    "permissions": ["models:requests:submit:*"]}]
    elif case == "missing_key":
        kw["listing"] = listing[:2]
    elif case == "wider_permissions":
        kw["listing"] = [dict(listing[0], permissions=["billing:usage:read", "keys:write"])] + listing[1:]
    elif case == "other_team":
        kw["team"] = "other-team"
    elif case == "unread":
        kw["status"] = "unread"
    if case == "no_row":
        w.publish(w.corr("exposure"), w.corr("observation"))
    else:
        w.corroborate(keys=kw)
    with pytest.raises(LedgerRefused) as e:
        w.baseline()
    assert code(e) in ("keys_unverified", "keys_mismatch", "freeze_broken")   # an extra key also breaks the freeze
    assert w.acct().get("baselineSet") is not True


def test_h4_the_exact_three_read_keys_pass():
    w = _pre_baseline()
    w.corroborate()
    w.baseline()
    assert w.acct()["baselineSet"] is True



def test_re_review_4_the_fence_waits_for_a_fully_committed_collector_tick(w):
    w.approve("a1", w.shots(1))
    worker = w.worker()
    w.complete_shot(worker, "item:a1:000")
    w.ledger.release_lane(worker, lane="long-video")
    with pytest.raises(LedgerRefused):                           # no tick since the approval closed
        w.ledger.release_fence(w.settle)
    w.collector_tick(tags_read=False)                            # the tagged feed was not read
    with pytest.raises(LedgerRefused):
        w.ledger.release_fence(w.settle)
    w.collector_tick(window_start=w.clock())                     # the tag window misses the send
    with pytest.raises(LedgerRefused):
        w.ledger.release_fence(w.settle)
    w.collector_tick()
    assert w.ledger.release_fence(w.settle) == {"released": True}



def test_re_review_5_a_buffered_tick_read_before_the_close_cannot_open_the_fence(w):
    w.approve("a1", w.shots(1))
    worker = w.worker()
    early = w.clock()                                            # the scan happened here ...
    w.complete_shot(worker, "item:a1:000")                       # ... then the close and terminal proof
    w.ledger.release_lane(worker, lane="long-video")
    w.collector_tick(window_end=early)                           # buffered: committed now, read before
    with pytest.raises(LedgerRefused):
        w.ledger.release_fence(w.settle)
    w.collector_tick()
    assert w.ledger.release_fence(w.settle) == {"released": True}


@pytest.mark.parametrize("newer", ["unread", "started_not_finished", "claimed_nothing_landed"])
def test_re_review_5_a_newer_failed_or_unfinished_tick_holds_the_fence(w, newer):
    w.approve("a1", w.shots(1))
    worker = w.worker()
    w.complete_shot(worker, "item:a1:000")
    w.ledger.release_lane(worker, lane="long-video")
    w.collector_tick()                                           # an eligible tick ...
    if newer == "unread":
        w.collector_tick(tags_read=False)                        # ... then a newer one that could not read tags
    elif newer == "started_not_finished":
        w.ledger.collector_claim(w.collector, expected=w.claim)                  # a newer run started
        w.observe(w.current_balance())                           # its first batch landed; later ones never did
    else:
        w.ledger.collector_claim(w.collector, expected=w.claim)  # a newer run took its claim; no batch landed
    with pytest.raises(LedgerRefused):
        w.ledger.release_fence(w.settle)


# ---------------------------------------------------------------- R184.ATT-WINDOW (12-23): Preview/Confirm time
def _attested_activation(w):
    ch = w.challenge("activate")
    w.attest(ch)
    return ch, w.activation_values(ch)


def _record(w, ch, values):
    return w.owner("record_activation", "recordActivation", ["challenge:" + ch["challengeId"]], values,
                   challenge_id=ch["challengeId"])


def _ticks(w, n, balance=None):
    for _ in range(n):
        w.clock.step(minutes=1)
        w.ledger.collector_claim(w.collector, expected=w.claim)
        w.observe(w.current_balance() if balance is None else balance)
        w.recon()
        w.end_tick()


def test_activation_commits_after_later_collector_ticks_with_nothing_changed():
    w = V3World(activate=False)
    ch, values = _attested_activation(w)
    _ticks(w, 4)                                       # the collector keeps running while the owner confirms
    assert _record(w, ch, values)["activationId"].startswith("activation:")


def test_activation_refused_when_the_balance_moved_after_the_attested_reading():
    w = V3World(activate=False)
    ch, values = _attested_activation(w)
    _ticks(w, 1)
    _ticks(w, 1, balance=19)
    with pytest.raises(LedgerRefused) as e:
        _record(w, ch, values)
    assert code(e) == "evidence_incomplete"


def test_activation_refused_when_the_attested_reading_is_over_ten_minutes_old():
    w = V3World(activate=False)
    ch, values = _attested_activation(w)
    _ticks(w, 11)
    with pytest.raises(LedgerRefused) as e:
        _record(w, ch, values)
    assert code(e) == "evidence_incomplete"


def test_activation_refused_when_the_latest_reading_is_stale():
    w = V3World(activate=False)
    ch, values = _attested_activation(w)
    _ticks(w, 2)
    w.clock.step(minutes=3)                            # the collector stopped: no fresh latest reading
    with pytest.raises(LedgerRefused) as e:
        _record(w, ch, values)
    assert code(e) == "evidence_incomplete"


def test_activation_refused_when_a_later_generation_shows_a_request():
    w = V3World(activate=False)
    ch, values = _attested_activation(w)
    w.clock.step(minutes=1)
    w.observe(w.current_balance())
    w.recon(request_ids=[str(uuid.uuid4())])           # an app-unknown request after the attested reading
    with pytest.raises(LedgerRefused) as e:
        _record(w, ch, values)
    assert code(e) == "evidence_incomplete"


def test_activation_refused_when_a_later_generation_failed():
    w = V3World(activate=False)
    ch, values = _attested_activation(w)
    w.clock.step(minutes=1)
    w.publish(dict(w.obs_row(str(int(w.current_balance() * USD)), "{}"), ok=False))   # a failed reading
    w.recon()
    _ticks(w, 1)
    assert int(w.acct()["lastObsGeneration"]) == w.gen
    with pytest.raises(LedgerRefused) as e:
        _record(w, ch, values)
    assert code(e) == "evidence_incomplete"


def test_resume_refuses_a_request_seen_in_any_later_generation_even_if_a_later_one_is_clean(w):
    w.stop()
    ch = w.challenge("reverify")
    w.attest(ch)
    acct = w.acct()
    values = {"stopVersion": int(acct["stopVersion"]), "activationId": w.ledger._activation(acct)["RowKey"],
              "challengeId": ch["challengeId"],
              "evidenceDigest": w.ledger.challenge_snapshot(acct, ch["challengeId"])["evidenceDigest"]}
    w.clock.step(minutes=1)
    w.observe(w.current_balance())
    w.recon(request_ids=[str(uuid.uuid4())])
    with pytest.raises(LedgerRefused) as e:
        w.owner("resume", "resume", ["account"], values, challenge_id=ch["challengeId"])
    assert code(e) == "evidence_incomplete"
    w.clock.step(minutes=1)
    w.observe(w.current_balance())
    w.recon()                                           # a later clean reading does not erase the earlier signal
    with pytest.raises(LedgerRefused) as e:
        w.owner("resume", "resume", ["account"], values, challenge_id=ch["challengeId"])
    assert code(e) == "evidence_incomplete"


def test_resume_commits_after_later_clean_ticks(w):
    w.stop()
    ch = w.challenge("reverify")
    w.attest(ch)
    acct = w.acct()
    values = {"stopVersion": int(acct["stopVersion"]), "activationId": w.ledger._activation(acct)["RowKey"],
              "challengeId": ch["challengeId"],
              "evidenceDigest": w.ledger.challenge_snapshot(acct, ch["challengeId"])["evidenceDigest"]}
    _ticks(w, 3)
    w.owner("resume", "resume", ["account"], values, challenge_id=ch["challengeId"])
    assert w.acct()["dispatchStopped"] is False


def test_activation_refused_when_the_attested_latest_reconciliation_is_stale():
    w = V3World(activate=False)
    ch = w.challenge("activate")
    w.ledger.attest_render(w.lane, challenge_id=ch["challengeId"], nonce=ch["nonce"], key_id_fp=H("r"),
                           vault_version="v1", deployment=DEPLOY)
    w.observe(20)
    w.recon(end=w.clock() - timedelta(minutes=5))      # fresh reading, reconciliation window ended 5 min ago
    w.ledger.attest_key_policy(w.collector, challenge_id=ch["challengeId"], nonce=ch["nonce"], found=True,
                               key_list_digest=H("l"), obs_gen=w.gen, team_fp=ACCOUNT, key_id_fp=H("r"),
                               effective=w.effective())
    with pytest.raises(LedgerRefused) as e:
        _record(w, ch, w.activation_values(ch))
    assert code(e) == "evidence_incomplete"


def test_activation_refused_when_a_later_generation_has_no_reconciliation():
    w = V3World(activate=False)
    ch, values = _attested_activation(w)
    w.clock.step(minutes=1)
    w.observe(w.current_balance())                     # no reconciliation row for this generation
    _ticks(w, 1)
    with pytest.raises(LedgerRefused) as e:
        _record(w, ch, values)
    assert code(e) == "evidence_incomplete"


def test_activation_refused_while_the_latest_collector_run_is_unfinished():
    w = V3World(activate=False)
    ch, values = _attested_activation(w)
    w.clock.step(minutes=1)
    w.ledger.collector_claim(w.collector, expected=w.claim)
    w.observe(w.current_balance())
    w.recon()                                          # no tick row yet: the run has not finished
    with pytest.raises(LedgerRefused) as e:
        _record(w, ch, values)
    assert code(e) == "evidence_incomplete"
    w.end_tick()
    assert _record(w, ch, values)["activationId"].startswith("activation:")


def test_a_new_attestation_does_not_erase_an_earlier_unbound_request(w):
    w.stop()
    ch = w.challenge("reverify")
    w.clock.step(minutes=1)
    w.observe(w.current_balance())
    w.recon(request_ids=[str(uuid.uuid4())])           # seen once, later gone from the feed
    w.end_tick()
    _ticks(w, 2)
    w.attest(ch, effective=json.loads(w.ledger._activation(w.acct())["effective"]))   # a fresh, clean attestation
    acct = w.acct()
    values = {"stopVersion": int(acct["stopVersion"]), "activationId": w.ledger._activation(acct)["RowKey"],
              "challengeId": ch["challengeId"],
              "evidenceDigest": w.ledger.challenge_snapshot(acct, ch["challengeId"])["evidenceDigest"]}
    with pytest.raises(LedgerRefused) as e:
        w.owner("resume", "resume", ["account"], values, challenge_id=ch["challengeId"])
    assert code(e) == "evidence_incomplete"
