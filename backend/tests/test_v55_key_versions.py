"""R206, R209, R210, R211, R212, R244, in the ledger: one key is replaced in small steps, each of which can fail safely."""
import json
from datetime import datetime, timedelta
from hashlib import sha256

import pytest

from fal_capacity_ledger import Caller, LedgerRefused, archive_path
from ledger_key_names import ENTRIES, PURPOSES, ROLE_KEYS
import ledger_key_versions as key_versions
from ledger_key_versions import KeyVersions
from test_r184_capacity_ledger import ACCOUNT
from test_r184_protocol_v3 import H, RENDER_PERMS, V3World

V = {p: f"{i:032x}" for i, p in enumerate(PURPOSES, 1)}
NEW = "f" * 32
FP = {"render": H("r"), "billing": H("1"), "requests": H("2"), "clip": H("3")}
TENANT = "00000000-0000-4000-8000-0000000000aa"
OWNER = "00000000-0000-4000-8000-0000000000dd"


JOBS = {j: f"/subscriptions/00000000-0000-4000-8000-0000000000bb/resourceGroups/rg-test/providers/Microsoft.App/jobs/job-{j}" for j in ("render", "reader", "clip")}
RUN = {"render": "job-render-abc1234", "billing": "job-reader-abc1234", "requests": "job-reader-abc1234", "clip": "job-clip-abc1234"}


class World(V3World):
    def __init__(self, started=True, **kw):
        super().__init__(activate=False, **kw)
        self.activate(vault=V["render"])
        self.ledger.owner_oids = {*self.ledger.owner_oids, OWNER}
        self.k, self.keys = KeyVersions(self.ledger, JOBS), Caller("keys-oid", ROLE_KEYS)
        self.ledger._key_sending = self.k.sending
        self.ledger.bind_sends, self.ledger._key_may_return, self.ledger._key_stamp = True, self.k.may_return, self.k.stamp
        if started:
            self.start()
            self.adopt()
            self.hand_over()

    def effective(self, **over):
        """What Fal reports about one key does not move with the clock."""
        self.render_end = getattr(self, "render_end", None) or (self.clock() + timedelta(days=29)).isoformat()
        return {"mode": "custom", "permissions": RENDER_PERMS, "expiresAt": self.render_end, **over}

    def versions(self, **over):
        out = {p: {"version": V[p], "keyIdFp": FP[p], "expiresAt": (self.clock() + timedelta(days=25)).isoformat()} for p in PURPOSES}
        out.update(over)
        return out

    def start(self, versions=None):
        versions = versions or self.versions()
        return self.k.start(self.api, self.token("keyStart", ["keyslots"], {"versions": versions}), operation_id=self.op(), versions=versions)

    def adopt(self):
        """The first runs of every job after the set-up: each has loaded its key, and Fal's list confirms all four."""
        for p in PURPOSES:
            uid = self.use(p, version=V[p], fp=FP[p], proof=False)
            self.over(uid, who={"clip": self.adopter, "render": self.lane}.get(p))
        self.adopt_first()

    def hand_over(self, receipt=H("receipt"), **sign_in):
        values = {"receipt": receipt, "jobs": JOBS}
        return self.k.hand_over(self.api, self.token("keyHandover", ["keyhandover"], values, oid=OWNER), receipt=receipt, sign_in=self.sign_in(**sign_in))

    def bind(self, worker):
        """As the rendering job: it has loaded its key, and the holder of the lane says which use its sends belong to."""
        act = self.ledger._activation(self.acct())
        if self.row("keyslot:render") and not any(v[1] == worker.execution_id for v in self.k._open("render").values()):
            uid = self.use("render", worker, version=act["vaultVersion"], fp=act["keyIdFp"], proof=False)
            self.k.bind_lane(worker, use_id=uid)

    def send(self, worker, item, *, bound=True, **kw):
        if bound:
            self.bind(worker)
        return super().send(worker, item, **kw)

    def named(self, uid):
        """The six facts of one use, as the columns of a row of evidence."""
        run = self.row("keyrun:" + uid)
        return {"keyUse": uid, "keyVersion": run["version"], "keyIdFp": run["keyIdFp"], "keyExecution": run["execution"], "keyJob": run["job"], "keyOid": run["byOid"]}

    def adopt_first(self, *_):
        while (cid := self.k.check_first(self.collector)["checkId"]) is not None:
            p = self.row("keycheck:" + cid)["purpose"]
            self.k.record_check(self.collector, check_id=cid, found=True, key_list_digest=H("l"), team_fp=ACCOUNT, key_id_fp=FP[p],
                                effective=self.fal(p, expiresAt=json.loads(self.row("keyslot:" + p)["active"])["expiresAt"]))

    def rights(self, purpose):
        return RENDER_PERMS if purpose == "render" else next(
            k["effectivePermissions"] for k in self.scope_doc()["readKeys"] if k["role"] == {"clip": "adopter"}.get(purpose, purpose))

    def fal(self, purpose, **over):
        return {"mode": "custom", "permissions": self.rights(purpose), "expiresAt": (self.clock() + timedelta(days=29)).isoformat(), **over}

    def check(self, purpose="billing", fp=H("new"), found=True, team=ACCOUNT, effective=None, **over):
        cid = self.k.open_check(self.api, purpose=purpose, key_id_fp=fp)["checkId"]
        assert self.k.read_open_check(self.collector) == {"checkId": cid, "keyIdFp": fp}
        self.k.record_check(self.collector, check_id=cid, found=found, key_list_digest=H("l"), team_fp=team,
                            key_id_fp=fp if found else None, effective=(effective or self.fal(purpose, **over)) if found else None)
        return cid

    def sign_in(self, **over):
        self.clock.step(seconds=20)
        out = {"oid": OWNER, "tid": TENANT, "auth_time": int(self.clock().timestamp()), "amr": ["fido", "mfa"]}
        self.clock.step(seconds=5)
        return {**out, **over}

    def permit(self, cid, sign_in=None, values=None):
        values = values or self.k.permit_values(self.api, check_id=cid)
        return self.k.issue_permit(self.api, self.token("keyPermit", ["keycheck:" + cid], values, oid=OWNER), check_id=cid,
                                   sign_in=sign_in or self.sign_in())["permit"]

    def saved(self, purpose="billing", fp=H("new"), version=NEW):
        permit = self.permit(self.check(purpose, fp))
        got = self.k.use_permit(self.keys, permit=permit, key_id_fp=fp)
        assert got["state"] == "write" and got["entry"] == ENTRIES[purpose]
        self.k.record_saved(self.keys, permit=permit, version=version)
        return permit

    def use(self, purpose, who=None, *, version=NEW, fp=H("new"), proof=True, claim="own", execution=None):
        """``claim``: for the balance reader the claim that the writer gave this run; None: only a look at the key before it has one."""
        who = who or {"clip": self.adopter, "render": self.lane}.get(purpose, self.collector)
        end = json.loads(self.row("keyslot:" + purpose)["candidate" if proof else "active"] or "{}").get("expiresAt") or self.clock().isoformat()
        vault_end = (datetime.fromisoformat(end) - timedelta(days=1)).isoformat()
        if claim == "own":
            claim = self.claim if purpose in ("billing", "requests") and self.claim > 0 else None
        return self.k.begin_use(who, purpose=purpose, version=version, key_id_fp=fp, proof=proof, vault_end=vault_end, execution=execution or RUN[purpose], claim=claim)["useId"]

    def over(self, *uses, who=None):
        return self.k.end_use(who or self.collector, use_ids=list(uses))

    def take_over(self):
        """A new run of the balance reader begins: its claim, before it loads any key."""
        self.clock.step(seconds=1)
        self.ledger.collector_claim(self.collector, expected=self.claim)

    def full_run(self, proof=None, claimed=False, **over):
        """What one complete run of the balance reader publishes under its own claim. Gives the ID of its proof."""
        if not claimed:
            self.take_over()
        uid = self.use(proof) if proof else None
        with pytest.MonkeyPatch.context() as m:
            m.setattr(self.ledger, "collector_claim", lambda *a, **k: None)
            row = self.collector_tick(publish=False, **over)
        self.clock.step(seconds=1)
        self.recon()
        self.publish(row)
        return uid

    def archived(self, item="item:a1:000", uid=None):
        """A clip that was saved just now, by the run with this key use."""
        self.clock.step(seconds=1)
        key = self.named(uid) if uid else {}
        self.ledger._finish(self.acct(), [self.ledger._new("archive:" + item, item=item, committedAt=self.clock().isoformat(), **key)])
        return item

    def prove(self, purpose, worked=True):
        """One whole proof run of the job of this key."""
        if purpose == "clip":
            uid = self.use(purpose)
            done = self.k.record_proof(self.adopter, use_id=uid, worked=worked, **({"item": self.archived("item:p" + uid[:6] + ":000", uid)} if worked else {}))
            self.over(uid, who=self.adopter)
            return done
        uid = self.full_run(proof=purpose) if worked else self.use(purpose)
        done = self.k.record_proof(self.collector, use_id=uid, worked=worked)
        self.over(uid)
        return done

    def switch_off(self, purpose, version):
        assert self.k.begin_switch_off(self.keys, purpose=purpose, version=version) == {"go": True}
        return self.k.record_switched(self.keys, purpose=purpose, version=version)

    def confirmed(self, command, objects, values):
        return self.token(command, objects, values, oid=OWNER)

    def discard(self, purpose, version=NEW, **over):
        return self.k.discard(self.api, self.confirmed("keyDiscard", ["keyslot:" + purpose], {"purpose": purpose, "version": version}),
                              purpose=purpose, version=version, sign_in=self.sign_in(**over))

    def slot(self, p):
        return {n: json.loads(self.row("keyslot:" + p)[n] or "null") for n in ("active", "candidate", "retiring")}


@pytest.fixture
def w():
    return World()


def refused(code, fn, *args, **kw):
    with pytest.raises(LedgerRefused) as caught:
        fn(*args, **kw)
    assert caught.value.code == code


# ---------------------------------------------------------------- the start
def test_the_start_only_writes_down_what_is_so():
    w = World(started=False)
    assert w.k.read_status(w.api) ["started"] is False
    refused("keys_not_started", w.k.open_check, w.api, purpose="billing", key_id_fp=H("x"))
    refused("activation_mismatch", w.start, w.versions(render={**w.versions()["render"], "version": NEW}))
    refused("keys_mismatch", w.start, w.versions(clip={**w.versions()["clip"], "keyIdFp": H("zz")}))
    w.start()
    refused("keys_started", w.start)
    assert [k["purpose"] for k in w.k.read_status(w.api)["keys"]] == list(PURPOSES)


# ---------------------------------------------------------------- R209
@pytest.mark.parametrize("purpose", PURPOSES)
def test_a_right_key_passes_for_every_purpose(w, purpose):
    got = w.k.read_check(w.api, check_id=w.check(purpose))
    assert got["state"] == "passed" and got["reason"] is None and got["permissions"] == w.rights(purpose)


@pytest.mark.parametrize("reason,over", [
    ("key_not_from_account", {"found": False}), ("key_not_from_account", {"team": "another"}),
    ("key_wrong_rights", {"permissions": ["billing:usage:read", "models:requests:submit"]}), ("key_wrong_rights", {"permissions": []}),
    ("key_wrong_rights", {"mode": "legacy"}), ("key_without_end_date", {"expiresAt": None}), ("key_without_end_date", {"expiresAt": "soon"}),
    ("key_without_end_date", {"effective": {"mode": "custom"}}), ("key_already_in_use", {"fp": FP["clip"]})])
def test_any_doubt_refuses_and_saves_nothing(w, reason, over):
    cid = w.check("billing", **over)
    assert w.k.read_check(w.api, check_id=cid)["reason"] == reason
    refused("key_check_stale", w.k.permit_values, w.api, check_id=cid)


def test_end_dates(w):
    day = lambda d: (w.clock() + timedelta(days=d)).isoformat()                   # noqa: E731
    for purpose, days, reason in [("render", 30.5, "key_lasts_too_long"), ("render", 0.9, "key_ends_too_soon"), ("render", 29, None),
                                  ("billing", 6.9, "key_ends_too_soon"), ("billing", 400, None)]:
        assert w.k.read_check(w.api, check_id=w.check(purpose, expiresAt=day(days)))["reason"] == reason


def test_a_render_key_must_be_custom(w):
    assert w.k.read_check(w.api, check_id=w.check("render", mode="preset"))["reason"] == "key_wrong_rights"
    assert w.k.read_check(w.api, check_id=w.check("billing", mode="preset"))["state"] == "passed"


def test_an_answer_for_another_or_an_old_check_is_refused(w):
    old = w.k.open_check(w.api, purpose="billing", key_id_fp=H("a"))["checkId"]
    new = w.k.open_check(w.api, purpose="billing", key_id_fp=H("b"))["checkId"]
    answer = dict(found=True, key_list_digest=H("l"), team_fp=ACCOUNT, effective=w.fal("billing"))
    refused("key_check_stale", w.k.record_check, w.collector, check_id=old, key_id_fp=H("a"), **answer)
    refused("invalid_request", w.k.record_check, w.collector, check_id=new, key_id_fp=H("a"), **answer)
    w.clock.step(minutes=31)
    assert w.k.read_open_check(w.collector) is None and w.k.read_check(w.api, check_id=new)["state"] == "unanswered"
    refused("key_check_stale", w.k.record_check, w.collector, check_id=new, key_id_fp=H("b"), **answer)


# ---------------------------------------------------------------- R208 in the permit
def test_the_sign_in_must_be_new_have_a_second_factor_and_is_used_once(w):
    cid = w.check()
    before = int(w.clock().timestamp()) - 60
    refused("sign_in_not_new", w.permit, cid, w.sign_in(auth_time=before))
    refused("second_factor_missing", w.permit, cid, w.sign_in(amr=["pwd"]))
    refused("passkey_missing", w.permit, cid, w.sign_in(amr=["pwd", "mfa"]))
    refused("sign_in_time_missing", w.permit, cid, {k: v for k, v in w.sign_in().items() if k != "auth_time"})
    refused("sign_in_wrong_account", w.permit, cid, w.sign_in(oid=TENANT))
    once = w.sign_in()
    permit = w.permit(cid, once)
    w.k.use_permit(w.keys, permit=permit, key_id_fp=H("wrong"))                  # that save failed
    with pytest.raises(LedgerRefused) as e:
        w.permit(w.check(fp=H("second")), {**once, "auth_time": once["auth_time"]})
    assert e.value.code in ("sign_in_not_new", "sign_in_used")


def test_one_sign_in_cannot_give_two_permits_even_when_it_is_new_enough(w):
    sign_in = w.sign_in()
    w.ledger._finish(w.ledger._begin(), [w.ledger._new("signin:" + sha256(
        f"fresh-sign-in|{TENANT}|{OWNER}|{sign_in['auth_time'] + 60}".encode()).hexdigest(), used="x")])
    cid = w.check()
    w.clock.step(seconds=60)
    refused("sign_in_used", w.permit, cid, {**sign_in, "auth_time": sign_in["auth_time"] + 60})


def test_the_confirmation_is_for_exactly_this_key_and_an_old_check_does_not_count(w):
    cid = w.check()
    refused("confirm_mismatch", w.permit, cid, None, {**w.k.permit_values(w.api, check_id=cid), "expiresAt": "2030-01-01T00:00:00+00:00"})
    w.clock.step(minutes=11)
    refused("key_check_stale", w.permit, cid, None, {})


def test_nothing_is_replaced_while_sending_is_possible(w):
    cid = w.check()
    w2 = World()
    w2.resume(vault=V["render"])
    refused("not_idle", w2.permit, w2.check())
    permit = w.permit(cid)
    w.resume(vault=V["render"])
    assert w.k.use_permit(w.keys, permit=permit, key_id_fp=H("new"))["reason"] == "not_idle"


# ---------------------------------------------------------------- the permit works once
def test_a_permit_works_once_for_one_key_and_only_for_the_key_service(w):
    permit = w.permit(w.check())
    for other in (w.api, w.collector, w.lane, w.adopter, w.settle):
        refused("role_denied", w.k.use_permit, other, permit=permit, key_id_fp=H("new"))
    assert w.k.read_permit(w.keys, permit=permit)["purpose"] == "billing"
    got = w.k.use_permit(w.keys, permit=permit, key_id_fp=H("new"))
    assert got["state"] == "write" and set(got) == {"state", "reason", "entry", "mark", "vaultExpiresAt"}
    refused("key_permit_stale", w.k.use_permit, w.keys, permit=permit, key_id_fp=H("new"))
    refused("key_permit_stale", w.k.read_permit, w.keys, permit=permit)
    assert all(permit not in str(v) for r in w.table.rows.values() for v in r.values())     # only its digest is kept


def test_another_key_than_the_checked_one_ends_the_permit(w):
    permit = w.permit(w.check())
    assert w.k.use_permit(w.keys, permit=permit, key_id_fp=H("other"))["reason"] == "key_not_the_checked_one"
    refused("key_permit_stale", w.k.use_permit, w.keys, permit=permit, key_id_fp=H("new"))
    assert w.slot("billing")["candidate"] is None


def test_an_old_permit_is_refused_and_does_not_block_the_next(w):
    permit = w.permit(w.check())
    w.clock.step(minutes=6)
    refused("key_permit_stale", w.k.read_permit, w.keys, permit=permit)
    second = w.permit(w.check())
    refused("key_permit_stale", w.k.use_permit, w.keys, permit=permit, key_id_fp=H("new"))
    assert w.k.use_permit(w.keys, permit=second, key_id_fp=H("new"))["state"] == "write"


def test_a_new_permit_ends_an_unused_one_at_once(w):
    first = w.permit(w.check())
    second = w.permit(w.check(fp=H("other")))
    refused("key_permit_stale", w.k.read_permit, w.keys, permit=first)
    refused("key_permit_stale", w.k.use_permit, w.keys, permit=first, key_id_fp=H("new"))
    assert w.k.use_permit(w.keys, permit=second, key_id_fp=H("other"))["state"] == "write"
    refused("key_change_unfinished", w.permit, w.check(fp=H("third")))           # a used one never makes room


# ---------------------------------------------------------------- an unclear write
def unclear(w, purpose="billing", fp=H("new")):
    permit = w.permit(w.check(purpose, fp))
    mark = w.k.use_permit(w.keys, permit=permit, key_id_fp=fp)["mark"]
    assert w.k.record_unclear(w.keys, permit=permit) == {"state": "unclear"}
    return permit, mark


def test_an_unclear_write_is_settled_only_by_finding_it(w):
    _, mark = unclear(w)
    refused("key_change_unfinished", w.permit, w.check(fp=H("next")))
    assert w.k.read_unclear(w.collector) is None                                 # it may still arrive
    w.clock.step(minutes=10)
    assert w.k.read_unclear(w.adopter) is None                                   # not its entry
    asked = w.k.read_unclear(w.collector)
    assert {k: asked[k] for k in ("purpose", "entry", "mark")} == {"purpose": "billing", "entry": ENTRIES["billing"], "mark": mark}
    refused("key_save_held", w.k.settle_unclear, w.collector, mark=mark, versions=[NEW, "e" * 32])
    refused("key_permit_stale", w.k.settle_unclear, w.collector, mark="0" * 32, versions=[])
    for looks in range(1, 30):                                                   # not found proves nothing, however long it lasts
        assert w.k.settle_unclear(w.collector, mark=mark, versions=[]) == {"state": "unclear"}
        assert w.k.read_status(w.api)["unclear"]["looks"] == looks
        w.clock.step(hours=1)
    refused("key_change_unfinished", w.permit, w.check(fp=H("next2")))
    refused("key_change_unfinished", w.resume, vault=V["render"])
    assert w.k.settle_unclear(w.collector, mark=mark, versions=[NEW]) == {"state": "saved"}       # it arrived late
    assert w.slot("billing")["candidate"]["version"] == NEW and w.slot("billing")["active"]["version"] == V["billing"]


def test_only_admin_ends_an_unclear_write_and_only_after_three_looks_and_an_hour(w):
    permit, mark = unclear(w)

    def end(**over):
        row = w.row("keypermit:" + w.acct()["keyPermitId"])
        values = {"purpose": "billing", "mark": mark, "usedAt": row["usedAt"]}
        token = w.confirmed("keyClose", ["keypermit:" + mark], values)
        return w.k.close_unclear(w.api, token, sign_in=w.sign_in(**over))
    w.clock.step(hours=2)
    refused("key_save_open", end)
    for _ in range(3):
        w.k.settle_unclear(w.collector, mark=mark, versions=[])
    shown = w.k.read_status(w.api)["unclear"]
    assert shown == {"purpose": "billing", "since": shown["since"], "looks": 3, "mayEnd": True}
    refused("second_factor_missing", end, amr=["pwd"])
    assert end() == {"state": "closed"} and w.k.read_status(w.api)["unclear"] is None
    refused("key_permit_stale", w.k.record_saved, w.keys, permit=permit, version=NEW)            # a late report makes nothing the candidate
    assert w.slot("billing")["candidate"] is None
    w.permit(w.check(fp=H("next")))


def test_a_service_that_dies_after_the_write_is_found_as_well(w):
    permit = w.permit(w.check())
    mark = w.k.use_permit(w.keys, permit=permit, key_id_fp=H("new"))["mark"]
    w.clock.step(minutes=10)
    w.k.settle_unclear(w.collector, mark=mark, versions=[NEW])
    assert w.slot("billing")["candidate"]["version"] == NEW
    assert w.k.record_saved(w.keys, permit=permit, version=NEW) == {"saved": True}          # its late report changes nothing
    refused("key_version_changed", w.k.record_saved, w.keys, permit=permit, version="e" * 32)


def test_a_write_that_the_vault_refused_leaves_everything_as_it_was(w):
    permit = w.permit(w.check())
    w.k.use_permit(w.keys, permit=permit, key_id_fp=H("new"))
    assert w.k.record_unclear(w.keys, permit=permit, refused=True) == {"state": "refused"}
    assert w.slot("billing")["candidate"] is None
    w.permit(w.check())


# ---------------------------------------------------------------- R210, R211: read keys
@pytest.mark.parametrize("purpose,who", [("billing", "collector"), ("requests", "collector"), ("clip", "adopter")])
def test_a_read_key_is_used_by_the_proof_run_only_and_then_by_everything(w, purpose, who):
    who = getattr(w, who)
    w.saved(purpose)
    read = lambda use: w.k.read_version(who, purpose=purpose, use=use)["version"]           # noqa: E731
    assert (read("work"), read("proof")) == (V[purpose], NEW)
    assert w.k.read_switch_off(w.keys) == {"versions": []}                       # never before the proof
    assert w.prove(purpose) == {"state": "active"}
    assert read("work") == NEW
    refused("key_version_missing", read, "proof")
    assert w.k.read_switch_off(w.keys) == {"versions": [{"purpose": purpose, "entry": ENTRIES[purpose], "version": V[purpose]}]}
    assert next(k for k in w.k.read_status(w.api)["keys"] if k["purpose"] == purpose)["oldStillOn"] is True
    refused("key_version_changed", w.k.record_switched, w.keys, purpose=purpose, version=NEW)
    refused("key_version_changed", w.k.record_switched, w.keys, purpose=purpose, version=V[purpose])       # the vault was never asked
    w.switch_off(purpose, V[purpose])
    assert w.k.record_switched(w.keys, purpose=purpose, version=V[purpose]) == {"off": True}
    assert w.k.read_switch_off(w.keys) == {"versions": []}


def test_two_failed_runs_discard_the_new_key_and_the_old_one_was_never_touched(w):
    w.saved("requests")
    assert w.prove("requests", worked=False) == {"state": "candidate"}
    assert w.prove("requests", worked=False) == {"state": "discarded"}
    assert w.k.read_version(w.collector, purpose="requests", use="work")["version"] == V["requests"]
    assert w.k.read_switch_off(w.keys)["versions"][0]["version"] == NEW


def test_one_run_counts_once_however_often_it_is_reported(w):
    w.saved("billing")
    uid = w.use("billing")
    for _ in range(5):
        assert w.k.record_proof(w.collector, use_id=uid, worked=False) == {"state": "candidate"}
    assert w.k.record_proof(w.collector, use_id=uid, worked=True) == {"state": "candidate"}       # what was said is said
    assert next(k for k in w.k.read_status(w.api)["keys"] if k["purpose"] == "billing")["failedRuns"] == 1


def test_an_interrupted_run_says_nothing_and_cannot_speak_for_the_next_one(w):
    w.saved("billing")
    first = w.use("billing")
    second = w.full_run(proof="billing")
    refused("key_version_changed", w.k.record_proof, w.collector, use_id=first, worked=True)
    assert w.k.record_proof(w.collector, use_id=second, worked=True) == {"state": "active"}
    assert w.k.record_proof(w.collector, use_id=second, worked=True) == {"state": "active"}


@pytest.mark.parametrize("run", ["none", "before", "balance unread", "requests unread", "tags unread", "no last row"])
def test_a_proof_needs_the_ledgers_own_rows_of_that_whole_run(w, run):
    w.saved("billing")
    if run == "before":
        w.full_run()
        w.clock.step(seconds=5)
    uid = w.use("billing")
    if run == "tags unread":
        w.full_run(tags_read=False)
    elif run == "requests unread":
        row = w.collector_tick(publish=False)
        w.recon(status="unread")
        w.publish(row)
    elif run == "no last row":
        w.collector_tick(publish=False)
        w.recon()
    elif run == "balance unread":
        row = w.collector_tick(publish=False)
        w.recon()
        w.row(f"ev:obs:e{w.epoch:010d}-g{w.gen:012d}")["ok"] = False
        w.publish(row)
    assert w.k.record_proof(w.collector, use_id=uid, worked=True) == {"state": "candidate"}
    assert w.slot("billing")["active"]["version"] == V["billing"] and w.row("keyslot:billing")["failed"] == 0      # no proof, and no failure


def test_a_clip_proof_names_a_clip_that_this_run_saved(w):
    w.saved("clip")
    old = w.archived("item:old:000")
    w.clock.step(seconds=5)
    for item in (None, old, "item:never:000"):
        assert w.k.record_proof(w.adopter, use_id=w.use("clip"), worked=True, **({"item": item} if item else {})) == {"state": "candidate"}
    assert w.prove("clip") == {"state": "active"}


@pytest.mark.parametrize("purpose", ["billing", "requests", "clip"])
def test_another_key_in_the_vault_than_the_recorded_one_stops_the_job_and_is_shown(w, purpose):
    who = w.adopter if purpose == "clip" else w.collector
    status = lambda: next(k for k in w.k.read_status(w.api)["keys"] if k["purpose"] == purpose)     # noqa: E731
    right, wrong = dict(version=V[purpose], key_id_fp=FP[purpose]), dict(version=V[purpose], key_id_fp=H("other"))
    assert w.k.begin_use(who, purpose=purpose, proof=False, execution=RUN[purpose], **wrong) == {"state": "wrong_key", "useId": None}
    assert status()["state"] == "wrong_key"
    assert w.k.begin_use(who, purpose=purpose, proof=False, execution=RUN[purpose], **right)["state"] == "right_key"
    assert status()["state"] == "in_use" and status()["seenAt"] and w.k.read_version(who, purpose=purpose, use="work")["seen"] is True
    w.clock.step(hours=25)
    assert status()["state"] == "recorded" and w.k.read_version(who, purpose=purpose, use="work")["seen"] is False
    w.saved(purpose)
    assert w.k.begin_use(who, purpose=purpose, version=NEW, key_id_fp=H("other"), proof=True, execution=RUN[purpose])["state"] == "wrong_key"     # opens no proof
    refused("key_version_changed", w.k.begin_use, who, purpose=purpose, version=V[purpose], key_id_fp=FP[purpose], proof=True, execution=RUN[purpose])
    refused("role_denied", w.k.begin_use, w.lane, purpose=purpose, proof=False, execution=RUN[purpose], **right)


def test_billing_and_requests_are_never_both_new(w):
    w.saved("billing")
    refused("key_change_unfinished", w.permit, w.check("requests", H("n2")))
    refused("key_change_unfinished", w.permit, w.check("clip", H("n3")))         # one change at a time
    w.prove("billing")
    w.permit(w.check("clip", H("n3")))


# ---------------------------------------------------------------- nobody resumes into a half finished change
def test_resume_waits_for_the_whole_change(w):
    w.clock.step(seconds=30)
    permit = w.permit(w.check("billing"))
    mark = w.k.use_permit(w.keys, permit=permit, key_id_fp=H("new"))["mark"]
    assert mark and w.acct()["keyFence"] == "write"
    refused("key_change_unfinished", w.resume, vault=V["render"])
    w.k.record_saved(w.keys, permit=permit, version=NEW)
    refused("key_change_unfinished", w.resume, vault=V["render"])                 # its first run has not proven it
    w.prove("billing")
    assert w.acct()["keyFence"] == ""
    w.observe(w.current_balance())
    w.resume(vault=V["render"])
    assert w.acct()["dispatchStopped"] is False


def test_a_permit_that_waits_while_somebody_resumes_writes_nothing(w):
    permit = w.permit(w.check("billing"))
    w.resume(vault=V["render"])
    assert w.k.use_permit(w.keys, permit=permit, key_id_fp=H("new"))["reason"] == "not_idle"
    assert not w.acct().get("keyFence")


@pytest.mark.parametrize("end", ["vault", "discard", "two bad runs"])
def test_every_way_out_of_a_change_opens_the_fence(w, end):
    if end == "vault":
        permit = w.permit(w.check("billing"))
        w.k.use_permit(w.keys, permit=permit, key_id_fp=H("new"))
        w.k.record_unclear(w.keys, permit=permit, refused=True)
    else:
        w.saved("billing")
        w.discard("billing") if end == "discard" else [w.prove("billing", worked=False) for _ in range(2)]
    assert w.acct()["keyFence"] == ""


def test_a_new_render_key_holds_resume_until_exactly_it_is_activated_and_others_keep_that(w):
    w.saved("render", H("r2"))
    assert w.acct()["keyFence"] == f"activate:{NEW}:{H('r2')}"
    refused("key_change_unfinished", w.permit, w.check("clip", H("n3")))
    replace_render(w, saved=True)
    w.ledger._key_fence(w.acct())                                                 # the activated one: open
    permit = w.permit(w.check("clip", H("n3")))                                   # both may wait for the same paid shot
    w.k.use_permit(w.keys, permit=permit, key_id_fp=H("n3"))
    assert w.acct()["keyFence"] == "write"
    w.k.record_saved(w.keys, permit=permit, version="e" * 32)
    assert w.acct()["keyFence"] == f"activate:{NEW}:{H('r2')}"
    row = w.row("activation:" + w.acct()["activationId"])
    row["vaultVersion"] = V["render"]                                             # another key than the saved one
    refused("key_change_unfinished", w.ledger._key_fence, w.acct())


def test_a_proven_clip_key_is_in_use_at_once_and_the_old_one_goes_when_nothing_is_built(w):
    w.saved("clip")
    w.resume(vault=V["render"])
    assert w.prove("clip") == {"state": "active"}
    assert w.k.read_version(w.adopter, purpose="clip", use="work")["version"] == NEW                # never back to the one that ends
    assert w.k.read_switch_off(w.keys) == {"versions": []}                                          # a job may still hold the old one
    w.stop()
    assert w.k.read_switch_off(w.keys)["versions"][0]["version"] == V["clip"]


# ---------------------------------------------------------------- one lasting notice for each saved version
def test_each_saved_version_has_one_notice_also_when_it_was_found_later(w):
    w.saved("billing")
    got = w.k.read_notices(w.keys)["notices"]
    assert got == [{"notice": "billing-000001", "event": "fal-key-saved", "purpose": "billing"}]
    for _ in range(2):
        assert w.k.record_notice(w.collector, notice="billing-000001") == {"said": True}
    assert w.k.read_notices(w.collector) == {"notices": []}
    w.prove("billing")
    w.switch_off("billing", V["billing"])
    _, mark = unclear(w, "requests", H("n2"))
    w.clock.step(minutes=10)
    w.k.settle_unclear(w.collector, mark=mark, versions=["e" * 32])
    assert sorted(n["event"] for n in w.k.read_notices(w.keys)["notices"]) == ["fal-key-saved", "fal-key-unclear"]
    refused("role_denied", w.k.read_notices, w.api)


def test_a_job_gets_only_its_own_key_and_never_another_version(w):
    refused("role_denied", w.k.read_version, w.collector, purpose="render", use="work")
    refused("role_denied", w.k.read_version, w.api, purpose="billing", use="work")
    refused("role_denied", w.k.read_version, w.keys, purpose="billing", use="work")
    refused("key_version_missing", w.k.read_version, w.collector, purpose="billing", use="proof")
    fresh = World(started=False)
    refused("keys_not_started", fresh.k.read_version, fresh.collector, purpose="billing", use="work")


# ---------------------------------------------------------------- the render key
def replace_render(w, saved=False):
    if not saved:
        w.saved("render", H("r2"))
    assert w.ledger.read_activation(w.api)["state"] == "revoked"                 # nothing can send from here on
    refused("activation_missing", w.k.read_version, w.lane, purpose="render", use="work")
    assert w.k.read_version(w.lane, purpose="render", use="proof")["version"] == NEW
    old = w.ledger._activation(w.acct())["RowKey"]
    ch = w.challenge("replace")
    w.attest(ch, key=H("r2"), vault=NEW)
    w.owner("record_activation", "recordActivation", ["challenge:" + ch["challengeId"]], w.activation_values(ch, old),
            challenge_id=ch["challengeId"], replaces=old)
    assert w.k.read_version(w.lane, purpose="render", use="work")["version"] == NEW


def turn_on_again(w, key=None, vault=V["render"]):
    old = w.ledger._activation(w.acct())["RowKey"]
    ch = w.challenge("replace")
    w.attest(ch, **({"key": key} if key else {}), vault=vault)
    return w.owner("record_activation", "recordActivation", ["challenge:" + ch["challengeId"]], w.activation_values(ch, old), challenge_id=ch["challengeId"], replaces=old)


@pytest.mark.parametrize("end", ["vault refused", "discard"])
def test_the_old_render_key_may_be_turned_on_again_after_a_change_that_came_to_nothing(w, end):
    state = lambda: next(k for k in w.k.read_status(w.api)["keys"] if k["purpose"] == "render")["state"]          # noqa: E731
    if end == "discard":
        w.saved("render", H("r2"))
        refused("activation_invalid", turn_on_again, w)                          # the new key is still there
        w.discard("render")
    else:
        permit = w.permit(w.check("render", H("r2")))
        w.k.use_permit(w.keys, permit=permit, key_id_fp=H("r2"))
        refused("activation_invalid", turn_on_again, w)                          # nobody knows yet how the write ended
        w.k.record_unclear(w.keys, permit=permit, refused=True)
    assert state() == "can_return" and w.k.read_version(w.lane, purpose="render", use="proof")["version"] == V["render"]
    refused("activation_missing", w.k.read_version, w.lane, purpose="render", use="work")
    refused("activation_invalid", turn_on_again, w, vault=NEW)                   # only the recorded version
    turn_on_again(w)
    assert state() == "in_use" and w.k.read_version(w.lane, purpose="render", use="work")["version"] == V["render"]
    assert w.acct()["dispatchStopped"] is True                                   # nothing resumes by itself


def test_a_render_key_that_admin_ended_himself_does_not_come_back(w):
    act = w.ledger._activation(w.acct())["RowKey"]
    w.owner("revoke_activation", "revokeActivation", [act], w.ledger._owner_terms(w.acct(), "revoke_activation", {"activation_id": act.split(":")[1]})[2], activation_id=act.split(":")[1])
    w.saved("render", H("r2"))
    w.discard("render")
    assert next(k for k in w.k.read_status(w.api)["keys"] if k["purpose"] == "render")["state"] != "can_return"
    refused("activation_invalid", turn_on_again, w)
    refused("key_version_missing", w.k.read_version, w.lane, purpose="render", use="proof")


@pytest.mark.parametrize("days, gone", [(23, False), (24, True), (25, True)])
def test_a_billing_key_whose_date_is_over_makes_the_new_one_check_itself(w, days, gone):
    w.clock.step(days=days)
    assert next(k for k in w.k.read_status(w.api)["keys"] if k["purpose"] == "billing")["checksItself"] is gone


def test_fals_no_counts_for_an_hour_and_only_for_the_key_in_use(w):
    mine, other = (w.use(p, version=V[p], fp=FP[p], proof=False) for p in ("billing", "requests"))
    refused("key_version_changed", w.k.record_refused, w.collector, version=NEW, use_id=mine)
    for wrong in (other, "0" * 32):                                              # another key's use, or none at all
        refused("key_version_changed", w.k.record_refused, w.collector, version=V["billing"], use_id=wrong)
    assert w.k._billing_gone() is False
    assert w.k.record_refused(w.collector, version=V["billing"], use_id=mine) == {"noted": True}
    assert w.k._billing_gone() is True
    w.clock.step(minutes=61)
    assert w.k._billing_gone() is False


def test_the_render_key_is_proven_by_the_first_finished_paid_shot_only(w):
    replace_render(w)
    assert w.acct()["dispatchStopped"] is True                                   # activating never resumes
    assert w.k.prove_render(w.adopter) == {"state": "waiting"}
    status = next(k for k in w.k.read_status(w.api)["keys"] if k["purpose"] == "render")
    assert status["state"] == "activated" and status["seenAt"] is None           # turned on is not used
    w.use("render", version=NEW, fp=H("r2"), proof=False)
    assert next(k for k in w.k.read_status(w.api)["keys"] if k["purpose"] == "render")["state"] == "proving"
    refused("key_in_use", w.discard, "render")
    w.clock.step(seconds=30)
    w.resume(key=H("r2"), vault=NEW)
    w.approve("a1", w.shots(1))
    worker, item = w.worker(), "item:a1:000"
    real = w.send
    w.send = lambda wk, it: real(wk, it, key=H("r2"), vault=NEW)
    w.complete_shot(worker, item, archive=False)
    att = next(a for a in w.ledger._rows("attempt:"))
    assert (att["activationId"], att["vaultVersion"], att["keyIdFp"]) == (w.acct()["activationId"], NEW, H("r2"))
    assert w.k.prove_render(w.adopter) == {"state": "waiting"}                                   # the clip is not saved yet
    w.archive(item)
    w.row(att["RowKey"])["vaultVersion"] = V["render"]
    assert w.k.prove_render(w.adopter) == {"state": "waiting"}                                   # a shot of another version proves nothing
    w.row(att["RowKey"])["vaultVersion"] = NEW
    for row, field, other in [("bind:" + item, "attemptId", "attempt:a1:000:09"), ("bind:" + item, "requestId", "another"), ("archive:" + item, "bindId", "another"),
                              (att["RowKey"], "state", "unknown"), (att["RowKey"], "keyIdFp", H("r")), (item, "conflict", True)]:
        held = w.row(row).get(field)
        w.row(row)[field] = other                                                                 # every link of the chain counts
        assert w.k.prove_render(w.adopter) == {"state": "waiting"}, (row, field)
        w.row(row)[field] = held
    assert w.k.prove_render(w.adopter) == {"state": "active"}
    assert w.k.read_switch_off(w.keys) == {"versions": []}                                        # not while anything is built
    w.stop()
    w.collector_tick()
    w.ledger.release_fence(w.settle)
    assert w.k.read_switch_off(w.keys)["versions"] == [{"purpose": "render", "entry": ENTRIES["render"], "version": V["render"]}]
    assert w.k.prove_render(w.adopter) == {"state": "waiting"}
    assert w.k.read_version(w.lane, purpose="render", use="work")["version"] == NEW


def test_a_shot_from_before_the_new_key_proves_nothing():
    w = World()
    w.resume(vault=V["render"])
    w.approve("a0", w.shots(1))
    real = w.send
    w.send = lambda wk, it: real(wk, it, vault=V["render"])
    w.complete_shot(w.worker(), "item:a0:000")
    w.stop()
    w.send = real
    w.collector_tick()
    w.ledger.release_fence(w.settle)
    replace_render(w)
    assert w.k.prove_render(w.adopter) == {"state": "waiting"}


def test_a_saved_render_key_can_be_discarded_before_it_is_activated(w):
    w.saved("render", H("r2"))
    refused("second_factor_missing", w.discard, "render", amr=["pwd"])
    refused("passkey_missing", w.discard, "render", amr=["pwd", "mfa"])
    refused("owner_required", w.k.discard, w.api, w.token("keyDiscard", ["keyslot:render"], {"purpose": "render", "version": NEW}, oid="00000000-0000-4000-8000-0000000000ee"),
            purpose="render", version=NEW, sign_in=w.sign_in())
    assert w.slot("render")["candidate"]["version"] == NEW
    w.discard("render")
    assert w.slot("render")["active"]["version"] == V["render"]
    assert w.k.read_switch_off(w.keys)["versions"][0]["version"] == NEW
    w.switch_off("render", NEW)
    w.permit(w.check("render", H("r3")))                                         # paste another key


# ---------------------------------------------------------------- R212, R244
def test_the_warning_follows_the_key_in_use(w):
    status = lambda p: next(k for k in w.k.read_status(w.api)["keys"] if k["purpose"] == p)     # noqa: E731
    assert status("billing")["warn"] is False
    w.clock.step(days=12)
    assert status("billing")["warn"] is True and status("billing")["daysLeft"] in (11, 12, 13)
    w.saved("billing", version=NEW)
    assert status("billing")["warn"] is True                                     # still the old one that is in use
    w.prove("billing")
    assert status("billing")["warn"] is False and status("billing")["replacedAt"]
    w.clock.step(days=16)
    assert status("billing")["warn"] is True                                     # not silent after a replacement


def test_the_page_never_gets_a_fingerprint(w):
    w.saved("clip")
    shown = json.dumps([w.k.read_status(w.api), w.k.read_check(w.api, check_id=w.check("billing", H("x")))])
    assert not any(fp in shown for fp in [*FP.values(), H("new"), H("x")])


def test_a_check_on_request_of_the_key_in_use_changes_nothing(w):
    before = {k: dict(v) for k, v in w.table.rows.items() if "keyslot" in k[1]}
    cid = w.check("billing", FP["billing"])
    got = w.k.read_check(w.api, check_id=cid)
    assert got["state"] == "passed" and got["recheck"] is True
    refused("key_check_stale", w.k.permit_values, w.api, check_id=cid)           # it can never lead to a save
    assert next(k for k in w.k.read_status(w.api)["keys"] if k["purpose"] == "billing")["checkedAt"] == got["checkedAt"]
    assert before == {k: dict(v) for k, v in w.table.rows.items() if "keyslot" in k[1]}
    assert w.ledger.read_activation(w.api)["state"] == "active"


def test_the_four_old_entries_are_unknown_here():
    source = open(KeyVersions.start.__code__.co_filename).read()
    assert not {"fal-render", "fal-billing-read", "fal-requests-read", "team-fal-render"} & set(ENTRIES.values())
    assert all(f'"{name}"' not in source for name in ("fal-render", "fal-billing-read", "fal-requests-read", "team-fal-render"))


def test_after_a_replacement_the_scope_still_names_the_old_key_and_no_new_baseline_can_be_made(w):
    """For the way back and for later releases: a baseline compares Fal's key list with the key IDs in the recorded scope. Today that
    does no harm, because neither a second scope nor a second baseline exists. Whoever adds one must compare with the keys in use."""
    import json as _json
    from fal_capacity_ledger import LedgerRefused
    w.saved("billing")
    w.prove("billing")
    assert w.slot("billing")["active"]["keyIdFp"] == H("new")
    scope = w.ledger._scope()
    assert FP["billing"] in {k["keyIdFp"] for k in scope["readKeys"]} and H("new") not in _json.dumps(scope)
    listed = {"readStatus": "read", "epoch": 1, "teamFp": ACCOUNT, "accountFp": ACCOUNT,
        "env": w.ledger.env, "keys": _json.dumps([{"keyIdFp": H("new") if k["role"] == "billing" else k["keyIdFp"], "permissions": k["effectivePermissions"]} for k in scope["readKeys"]])}
    real = w.ledger._get
    w.ledger._get = lambda key: listed if key == "ev:keys:k-f-g1" else real(key)
    with pytest.raises(LedgerRefused) as e:
        w.ledger._keys_verified(scope, "f", 1, 1)
    assert str(e.value) == "keys_mismatch"
    with pytest.raises(LedgerRefused) as e:
        w.baseline("any")
    assert str(e.value) == "baseline_already_set"
    with pytest.raises(LedgerRefused) as e:
        w.scope()
    assert str(e.value) == "scope_exists"


# ------------------------------------------------------------------ from the second look of a reviewer who did not write this (Dec 31, 2026)
@pytest.mark.parametrize("other", ["write", "proof"])
def test_the_end_of_one_change_never_lifts_the_fence_of_another(w, other):
    w.saved("clip", H("n3"), "e" * 32)                                                      # waits for its first clip
    unclear(w) if other == "write" else w.saved("billing")
    assert w.acct()["keyFence"] == other
    w.discard("clip", "e" * 32)
    assert w.acct()["keyFence"] == other
    refused("key_change_unfinished", w.ledger._key_fence, w.acct())


def test_a_proven_render_key_leaves_an_open_write_fenced(w):
    replace_render(w)
    w.clock.step(seconds=30)
    w.resume(key=H("r2"), vault=NEW)
    w.approve("a1", w.shots(1))
    real = w.send
    w.send = lambda wk, it: real(wk, it, key=H("r2"), vault=NEW)
    w.complete_shot(w.worker(), "item:a1:000")
    w.stop()
    w.collector_tick()
    w.ledger.release_fence(w.settle)
    unclear(w)
    assert w.k.prove_render(w.adopter) == {"state": "active"} and w.acct()["keyFence"] == "write"


def test_a_shot_that_fal_failed_holds_no_key_change(w):
    import uuid
    w.resume(vault=V["render"])
    w.approve("a1", w.shots(1))
    wk, item, rid = w.worker(), "item:a1:000", str(uuid.uuid4())
    sent, _ = w.send(wk, item, vault=V["render"])
    w.result(wk, sent["attempt"], rid)
    w.ledger.record_provider_terminal(w.settle, attempt_key=sent["attempt"], request_id=rid, status="FAILED", evidence_key=w.terminal(rid, code=422))
    assert w.ledger._idle(w.acct()) is False                                                # still being settled
    w.ledger.finalize_item(w.settle, item_key=item)
    w.ledger.close_stalled(w.settle, approval_id="a1")
    w.stop()
    w.clock.step(minutes=1)
    w.collector_tick()
    w.ledger.release_fence(w.settle)
    w.ledger.bind_sends = False
    assert w.ledger._idle(w.acct()) is False                                                # without key versions: as in 5.4.4
    w.ledger.bind_sends = True
    assert w.ledger._idle(w.acct()) is True and w.permit(w.check("clip", H("zz")))


# ---------------------------------------------------------------- WorkSpace, V11 round 2
def test_no_key_is_replaced_before_every_job_has_taken_over_and_fal_has_confirmed_all_four():
    w = World(started=False)
    w.start()
    status = lambda p: next(k for k in w.k.read_status(w.api)["keys"] if k["purpose"] == p)           # noqa: E731
    assert {status(p)["state"] for p in PURPOSES} == {"recorded"} and status("clip")["seenAt"] is None  # written down is not in use
    cid = w.check("billing")
    for p in PURPOSES:
        refused("keys_not_adopted", w.permit, cid)
        w.use(p, version=V[p], fp=FP[p], proof=False)
    refused("keys_not_adopted", w.permit, cid)                                    # all loaded, but Fal has not been asked yet
    assert status("billing")["state"] == "recorded"
    w.adopt()
    assert {status(p)["state"] for p in PURPOSES} == {"in_use"} and w.k.check_first(w.collector) == {"checkId": None}
    w.hand_over()
    w.permit(w.check("billing"))


def test_what_the_install_wrote_down_is_replaced_by_fals_own_word():
    w = World(started=False)
    w.start()
    status = lambda p: next(k for k in w.k.read_status(w.api)["keys"] if k["purpose"] == p)           # noqa: E731
    for p in PURPOSES:
        w.use(p, version=V[p], fp=FP[p], proof=False)
    cid = w.k.check_first(w.collector)["checkId"]
    p = w.row("keycheck:" + cid)["purpose"]
    assert w.k.check_first(w.collector) == {"checkId": None}                      # one at a time
    said = dict(check_id=cid, key_list_digest=H("l"), team_fp=ACCOUNT, key_id_fp=FP[p])
    w.k.record_check(w.collector, found=True, effective=w.fal(p, permissions=["ALL"]), **said)
    assert status(p)["state"] == "not_confirmed"
    while (cid := w.k.check_first(w.collector)["checkId"]) is not None:           # the others go on; this one is not asked for ever
        q = w.row("keycheck:" + cid)["purpose"]
        assert q != p
        w.k.record_check(w.collector, found=True, effective=w.fal(q), **{**said, "check_id": cid, "key_id_fp": FP[q]})
    refused("keys_not_adopted", w.permit, w.check("billing" if p != "billing" else "requests"))
    soon = (w.clock() + timedelta(days=5)).isoformat()
    w.check(p, FP[p], effective=w.fal(p, expiresAt=soon))                         # ADMIN corrected it in Fal and asks again
    assert status(p)["state"] == "in_use" and status(p)["expiresAt"] == soon and status(p)["warn"] is True


def test_a_proof_belongs_to_the_run_that_loaded_the_key(w):
    w.saved("billing")
    w.take_over()
    uid = w.use("billing")
    w.full_run()                                                                  # a good run, but of another claim
    assert w.k.record_proof(w.collector, use_id=uid, worked=True) == {"state": "candidate"}
    assert w.prove("billing") == {"state": "active"}


def test_resume_waits_from_before_the_vault_is_asked_until_its_answer_is_written_down(w):
    w.saved("billing")
    w.prove("billing")
    assert w.acct()["keyFence"] == ""
    off = dict(purpose="billing", version=V["billing"])
    refused("role_denied", w.k.begin_switch_off, w.collector, **off)
    refused("key_version_changed", w.k.begin_switch_off, w.keys, purpose="billing", version=NEW)
    refused("key_version_changed", w.k.record_switched, w.keys, **off)            # nothing was begun, so nothing can be reported
    for _ in range(2):                                                            # the vault did not answer: asked again, still held
        w.k.begin_switch_off(w.keys, **off)
        assert w.acct()["keyFence"] == "retire"
        refused("key_change_unfinished", w.resume, vault=V["render"])
    w.check("billing", H("new"))                      # a look at the key in use lifts nothing
    assert w.acct()["keyFence"] == "retire"
    w.k.record_switched(w.keys, **off)
    assert w.acct()["keyFence"] == ""
    w.resume(vault=V["render"])
    refused("key_version_changed", w.k.begin_switch_off, w.keys, **off)           # and never while something may be sent


def test_another_change_never_lifts_the_hold_of_a_switch_off(w):
    w.saved("clip")
    w.prove("clip")
    w.saved("render", H("r2"), version="e" * 32)
    w.k.begin_switch_off(w.keys, purpose="clip", version=V["clip"])
    refused("key_change_unfinished", w.permit, w.check("billing", H("n9")))      # nor does a further change begin
    w.discard("render", "e" * 32)
    assert w.acct()["keyFence"] == "retire"
    w.switch_off("render", "e" * 32)
    assert w.acct()["keyFence"] == "retire"
    w.switch_off("clip", V["clip"])
    assert w.acct()["keyFence"] == ""


def test_an_old_version_stays_on_until_the_new_one_was_really_loaded(w):
    w.saved("billing")
    w.prove("billing")
    w.row("keyslot:billing")["seenVersion"] = V["billing"]
    refused("key_version_changed", w.k.begin_switch_off, w.keys, purpose="billing", version=V["billing"])


def test_the_earlier_end_of_fal_and_the_vault_counts_everywhere(w):
    fal_end, vault_end = ((w.clock() + timedelta(days=d)).isoformat() for d in (80, 9))
    w.row("keyslot:clip")["active"] = json.dumps({**w.slot("clip")["active"], "expiresAt": fal_end, "vaultEnd": vault_end})
    doc = w.k.read_status(w.api)
    clip = next(k for k in doc["keys"] if k["purpose"] == "clip")
    assert (clip["expiresAt"], clip["usableUntil"], clip["warn"]) == (fal_end, vault_end, True) and clip["daysLeft"] in (8, 9)
    assert doc["endsFirst"] == vault_end == w.k.read_keys_end()


# ---------------------------------------------------------------- WorkSpace, V11 round 3
def test_a_clip_proof_needs_the_very_run_that_fetched_the_clip_with_the_new_key(w):
    old = w.use("clip", version=V["clip"], fp=FP["clip"], proof=False)           # a run with the old key is still at work
    w.saved("clip")
    uid = w.use("clip")
    for item, by in (("item:o1:000", old), ("item:o2:000", None)):               # saved after the proof run began, but not by it
        assert w.k.record_proof(w.adopter, use_id=uid, worked=True, item=w.archived(item, by)) == {"state": "candidate"}
        uid = w.use("clip")
    for field, other in (("keyVersion", V["clip"]), ("keyIdFp", FP["clip"]), ("keyExecution", "job-other"), ("keyUse", "0" * 32)):
        item = w.archived(f"item:{field}:000", uid)
        w.row("archive:" + item)[field] = other
        assert w.k.record_proof(w.adopter, use_id=uid, worked=True, item=item) == {"state": "candidate"}, field
        uid = w.use("clip")
    assert w.k.record_proof(w.adopter, use_id=uid, worked=True, item=w.archived("item:mine:000", uid)) == {"state": "active"}


@pytest.mark.parametrize("row", ["tick", "obs", "recon"])
def test_a_reader_proof_needs_every_row_written_under_that_very_use(w, row):
    w.saved("billing")
    uid = w.full_run(proof="billing")
    key = next(k for k in sorted((k[1] for k in w.table.rows), reverse=True) if k.startswith(f"ev:{row}:"))
    assert json.loads(w.row(key)["keyUses"])["billing"] == {"use": uid, "version": NEW, "keyIdFp": H("new"), "execution": RUN["billing"], "job": JOBS["reader"], "byOid": w.collector.oid}
    w.row(key)["keyUses"] = w.row(key)["keyUses"].replace(uid, "0" * 32)
    assert w.k.record_proof(w.collector, use_id=uid, worked=True) == {"state": "candidate"}


def test_the_ledgers_own_record_of_a_clip_names_the_key(w):
    w.resume(vault=V["render"])
    w.approve("a1", w.shots(1))
    real = w.send
    w.send = lambda wk, it: real(wk, it, vault=V["render"])
    w.complete_shot(w.worker(), "item:a1:000", archive=False)
    uid = w.use("clip", version=V["clip"], fp=FP["clip"], proof=False)
    bind = w.ledger.read_bind(w.adopter, item_key="item:a1:000")
    args = dict(bind_id=bind["bindId"], blob_key=archive_path("p1", "a1", 1, bind["bindId"]), blob_etag="x", size_bytes=9, sha256=H("a"))
    refused("key_version_changed", w.k.record_archive, w.adopter, use_id="0" * 32, **args)
    for _ in range(2):                                                           # a lost answer, asked again
        assert w.k.record_archive(w.adopter, use_id=uid, **args) == {"archived": True}
    row = w.row("archive:item:a1:000")
    assert (row["keyUse"], row["keyVersion"], row["keyIdFp"], row["keyExecution"]) == (uid, V["clip"], FP["clip"], RUN["clip"])


def test_the_old_version_stays_on_while_any_run_still_holds_it(w):
    slow = w.use("billing", version=V["billing"], fp=FP["billing"], proof=False)
    w.saved("billing")
    w.prove("billing")
    off = dict(purpose="billing", version=V["billing"])
    assert w.k.read_switch_off(w.keys) == {"versions": []}
    refused("key_version_changed", w.k.begin_switch_off, w.keys, **off)
    refused("key_version_changed", w.use, "billing", version=V["billing"], fp=FP["billing"], proof=False)          # and no new run can take it
    w.over(slow, who=w.adopter)                                                  # only the job itself can say that it is over
    assert w.k.read_switch_off(w.keys) == {"versions": []}
    w.over(slow), w.over(slow)
    w.switch_off("billing", V["billing"])


def test_both_end_dates_are_kept_and_a_key_without_the_vaults_own_is_not_confirmed():
    w = World(started=False)
    w.start()
    status = lambda p: next(k for k in w.k.read_status(w.api)["keys"] if k["purpose"] == p)           # noqa: E731
    w.k.begin_use(w.adopter, purpose="clip", version=V["clip"], key_id_fp=FP["clip"], proof=False, execution=RUN["clip"])    # loaded, but without the vault's date
    w.adopt_first("clip")
    assert status("clip")["state"] == "recorded" and not w.row("keyslot:clip").get("adopted")
    soon = (w.clock() + timedelta(days=3)).isoformat()
    w.k.begin_use(w.adopter, purpose="clip", version=V["clip"], key_id_fp=FP["clip"], proof=False, execution=RUN["clip"], vault_end=soon)
    w.check("clip", FP["clip"])                                                  # Fal's date arrives later and does not remove the vault's
    assert status("clip")["state"] == "in_use" and status("clip")["usableUntil"] == soon and status("clip")["expiresAt"] > soon


def test_a_notice_in_the_log_is_not_called_an_email(w):
    w.saved("clip")
    notice = w.k.read_notices(w.collector)["notices"][0]["notice"]
    w.k.record_notice(w.collector, notice=notice)
    row = w.row("keynotice:" + notice)
    assert (row["state"], row["delivery"]) == ("logged", "not verified")


def test_when_a_key_last_really_worked_comes_from_the_ledgers_rows_only(w):
    worked = lambda who, p: w.k.read_worked(who, purpose=p)                       # noqa: E731
    assert worked(w.collector, "billing")["confirmed"] is True and worked(w.collector, "billing")["workedAt"] is None             # loaded, but no whole run yet
    w.take_over()
    for p in ("billing", "requests"):
        w.use(p, version=V[p], fp=FP[p], proof=False)
    w.full_run(claimed=True)
    assert all(worked(w.collector, p)["workedAt"] for p in ("billing", "requests"))
    last = worked(w.collector, "billing")["workedAt"]
    w.full_run()                                                                  # a run that did not say which keys it holds: the last good one counts
    assert worked(w.collector, "billing")["workedAt"] == last
    for _ in range(9):
        w.full_run()
    assert worked(w.collector, "billing")["workedAt"] is None                     # only the newest ten runs are looked at
    refused("role_denied", worked, w.adopter, "billing")
    assert worked(w.adopter, "clip")["workedAt"] is None
    w.archived("item:x:000", w.use("clip", version=V["clip"], fp=FP["clip"], proof=False))
    assert worked(w.adopter, "clip")["workedAt"]
    other = Caller("another-job", w.adopter.role)
    assert worked(other, "clip")["confirmed"] is False                            # another program with the same role did not load it


def test_the_render_key_worked_only_with_a_shot_that_was_saved_and_billed(w):
    replace_render(w)
    w.clock.step(seconds=30)
    w.resume(key=H("r2"), vault=NEW)
    w.approve("a1", w.shots(1))
    real = w.send
    w.send = lambda wk, it: real(wk, it, key=H("r2"), vault=NEW)
    w.complete_shot(w.worker(), "item:a1:000", archive=False)
    assert w.k.read_worked(w.lane, purpose="render")["workedAt"] is None
    w.archive("item:a1:000")
    assert w.k.read_worked(w.lane, purpose="render")["workedAt"] and w.k.read_worked(w.lane, purpose="render")["version"] == NEW


def test_the_stop_has_a_number_that_a_resume_changes(w):
    first = w.k.read_stop_state(w.collector)
    assert (first["admissionStopped"], first["dispatchStopped"], first["planOpen"], first["idle"], first["keyFence"]) == (True, True, False, True, "")
    assert w.k.read_stop_state(w.collector)["stopVersion"] == first["stopVersion"]
    w.resume(vault=V["render"])
    assert w.k.read_stop_state(w.collector)["dispatchStopped"] is False
    w.stop()
    assert w.k.read_stop_state(w.collector)["stopVersion"] > first["stopVersion"]
    refused("role_denied", w.k.read_stop_state, w.adopter)
