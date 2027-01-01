"""R206, R209, R210, R211, R212, R244, in the ledger: one key is replaced in small steps, each of which can fail safely."""
import json
from datetime import timedelta
from hashlib import sha256

import pytest

from fal_capacity_ledger import Caller, LedgerRefused
from ledger_key_names import ENTRIES, PURPOSES, ROLE_KEYS
from ledger_key_versions import KeyVersions
from test_r184_capacity_ledger import ACCOUNT
from test_r184_protocol_v3 import H, RENDER_PERMS, V3World

V = {p: f"{i:032x}" for i, p in enumerate(PURPOSES, 1)}
NEW = "f" * 32
FP = {"render": H("r"), "billing": H("1"), "requests": H("2"), "clip": H("3")}
TENANT = "00000000-0000-4000-8000-0000000000aa"
OWNER = "00000000-0000-4000-8000-0000000000dd"


class World(V3World):
    def __init__(self, started=True, **kw):
        super().__init__(activate=False, **kw)
        self.activate(vault=V["render"])
        self.ledger.owner_oids = {*self.ledger.owner_oids, OWNER}
        self.k, self.keys = KeyVersions(self.ledger), Caller("keys-oid", ROLE_KEYS)
        if started:
            self.start()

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
        out = {"oid": OWNER, "tid": TENANT, "auth_time": int(self.clock().timestamp()), "amr": ["pwd", "mfa"]}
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
def test_an_unclear_write_is_settled_by_looking_never_by_writing_again(w):
    for found, state in (([NEW], "saved"), ([], "not_saved")):
        w = World()
        permit = w.permit(w.check())
        mark = w.k.use_permit(w.keys, permit=permit, key_id_fp=H("new"))["mark"]
        assert w.k.record_unclear(w.keys, permit=permit) == {"state": "unclear"}
        refused("key_change_unfinished", w.permit, w.check(fp=H("next")))
        assert w.k.read_unclear(w.collector) is None                             # it may still arrive
        w.clock.step(minutes=10)
        assert w.k.read_unclear(w.adopter) is None                               # not its entry
        assert w.k.read_unclear(w.collector) == {"purpose": "billing", "entry": ENTRIES["billing"], "mark": mark}
        refused("key_save_held", w.k.settle_unclear, w.collector, mark=mark, versions=[NEW, "e" * 32])
        refused("key_permit_stale", w.k.settle_unclear, w.collector, mark="0" * 32, versions=[])
        assert w.k.settle_unclear(w.collector, mark=mark, versions=found) == {"state": state}
        assert bool(w.slot("billing")["candidate"]) is bool(found)
        assert w.slot("billing")["active"]["version"] == V["billing"]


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
    assert w.k.record_proof(who, purpose=purpose, version=NEW, worked=True) == {"state": "active"}
    assert w.k.record_proof(who, purpose=purpose, version=NEW, worked=True) == {"state": "active"}
    assert read("work") == NEW
    refused("key_version_missing", read, "proof")
    assert w.k.read_switch_off(w.keys) == {"versions": [{"purpose": purpose, "entry": ENTRIES[purpose], "version": V[purpose]}]}
    assert next(k for k in w.k.read_status(w.api)["keys"] if k["purpose"] == purpose)["oldStillOn"] is True
    refused("key_version_changed", w.k.record_switched, w.keys, purpose=purpose, version=NEW)
    w.k.record_switched(w.keys, purpose=purpose, version=V[purpose])
    assert w.k.record_switched(w.keys, purpose=purpose, version=V[purpose]) == {"off": True}
    assert w.k.read_switch_off(w.keys) == {"versions": []}


def test_two_failed_runs_discard_the_new_key_and_the_old_one_was_never_touched(w):
    w.saved("requests")
    assert w.k.record_proof(w.collector, purpose="requests", version=NEW, worked=False) == {"state": "candidate"}
    assert w.k.record_proof(w.collector, purpose="requests", version=NEW, worked=False) == {"state": "discarded"}
    assert w.k.read_version(w.collector, purpose="requests", use="work")["version"] == V["requests"]
    assert w.k.read_switch_off(w.keys)["versions"][0]["version"] == NEW


def test_billing_and_requests_are_never_both_new(w):
    w.saved("billing")
    refused("key_change_unfinished", w.permit, w.check("requests", H("n2")))
    w.permit(w.check("clip", H("n3")))


def test_a_proof_is_taken_in_only_while_nothing_is_built(w):
    w.saved("clip")
    w.resume(vault=V["render"])
    assert w.k.record_proof(w.adopter, purpose="clip", version=NEW, worked=True) == {"state": "proven"}
    assert w.k.record_proof(w.adopter, purpose="clip", version=NEW, worked=False) == {"state": "proven"}     # a later fault is not the key's
    assert w.k.read_version(w.adopter, purpose="clip", use="work")["version"] == V["clip"]
    assert w.k.read_version(w.adopter, purpose="clip", use="proof")["proven"] is True
    assert w.k.read_switch_off(w.keys) == {"versions": []}
    w.stop()
    assert w.k.record_proof(w.adopter, purpose="clip", version=NEW, worked=True) == {"state": "active"}


def test_a_job_gets_only_its_own_key_and_never_another_version(w):
    refused("role_denied", w.k.read_version, w.collector, purpose="render", use="work")
    refused("role_denied", w.k.read_version, w.api, purpose="billing", use="work")
    refused("role_denied", w.k.read_version, w.keys, purpose="billing", use="work")
    refused("key_version_missing", w.k.read_version, w.collector, purpose="billing", use="proof")
    fresh = World(started=False)
    refused("keys_not_started", fresh.k.read_version, fresh.collector, purpose="billing", use="work")


# ---------------------------------------------------------------- the render key
def replace_render(w):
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


def test_the_render_key_is_proven_by_the_first_finished_paid_shot_only(w):
    replace_render(w)
    assert w.acct()["dispatchStopped"] is True                                   # activating never resumes
    assert w.k.prove_render(w.adopter) == {"state": "waiting"}
    status = next(k for k in w.k.read_status(w.api)["keys"] if k["purpose"] == "render")
    assert status["state"] == "proving"
    refused("key_in_use", w.k.discard, w.api, purpose="render", version=NEW)
    w.clock.step(seconds=30)
    w.resume(key=H("r2"), vault=NEW)
    w.approve("a1", w.shots(1))
    worker, item = w.worker(), "item:a1:000"
    real = w.send
    w.send = lambda wk, it: real(wk, it, key=H("r2"), vault=NEW)
    w.complete_shot(worker, item, archive=False)
    assert w.k.prove_render(w.adopter) == {"state": "waiting"}                                   # the clip is not saved yet
    w.archive(item)
    assert w.k.prove_render(w.adopter) == {"state": "active"}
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
    w.k.discard(w.api, purpose="render", version=NEW)
    assert w.slot("render")["active"]["version"] == V["render"]
    assert w.k.read_switch_off(w.keys)["versions"][0]["version"] == NEW
    w.k.record_switched(w.keys, purpose="render", version=NEW)
    w.permit(w.check("render", H("r3")))                                         # paste another key


# ---------------------------------------------------------------- R212, R244
def test_the_warning_follows_the_key_in_use(w):
    status = lambda p: next(k for k in w.k.read_status(w.api)["keys"] if k["purpose"] == p)     # noqa: E731
    assert status("billing")["warn"] is False
    w.clock.step(days=12)
    assert status("billing")["warn"] is True and status("billing")["daysLeft"] in (12, 13)
    w.saved("billing", version=NEW)
    assert status("billing")["warn"] is True                                     # still the old one that is in use
    w.k.record_proof(w.collector, purpose="billing", version=NEW, worked=True)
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
    w.k.record_proof(w.collector, purpose="billing", version=NEW, worked=True)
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
