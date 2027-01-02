"""R205 to R212 together: a pasted key goes the whole way through the real writer over HTTP, the real client, the key
service and the three jobs' own entry points. Only Microsoft's signature, the vault and Fal are stand-ins."""
from base64 import b64encode
import contextlib
import io
import json
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import MagicMock

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

import fal_key_jobs as jobs
import ledger_adopter_main
import ledger_worker_main
import test_r184_capacity_ledger as base
from fal_capacity_ledger import (ROLE_ADOPT_LONG, ROLE_API, ROLE_COLLECT, ROLE_DISPATCH, ROLE_SETTLE, Caller, confirm_hash)
from fal_key_service.service import KeyService, KeyVault
from ledger_client import COMMITTED, REFUSED, LedgerClient
from ledger_key_names import ENTRIES, KEY_COMMANDS, KEY_READS, ROLE_KEYS
from ledger_key_writer import switched_on
from ledger_writer_service import WriterConfig, create_app
from provider_errors import classify_http_status
from test_r184_protocol_v3 import DEPLOY, H
from test_v55_key_service import KEY, FP, URL, Secrets, packet
from test_v55_key_versions import JOBS, OWNER, RUN, V, World

TENANT, APP, STUDIO = (str(uuid.UUID(int=i)) for i in (1, 2, 3))
SIGN = rsa.generate_private_key(public_exponent=65537, key_size=2048)
WHO = {ROLE_API: 10, ROLE_SETTLE: 11, ROLE_COLLECT: 12, ROLE_ADOPT_LONG: 13, ROLE_DISPATCH["long-video"]: 14, ROLE_KEYS: 15}


def signed(claims):
    now = int(time.time())
    return jwt.encode({"iss": f"https://login.microsoftonline.com/{TENANT}/v2.0", "aud": APP, "tid": TENANT, "iat": now,
                       "exp": now + 600, **claims}, SIGN, algorithm="RS256", headers={"kid": "k"})


class Path:
    def __init__(self, monkeypatch, on=True):
        self.monkeypatch = monkeypatch

        class Ends(dict):                                                    # what the vault says with each key it gives
            def get(self, _):
                return (datetime.now(timezone.utc) + timedelta(days=24)).isoformat()
        monkeypatch.setattr("studio_vault_credentials.ENDS", Ends())
        named = jobs._loaded_with                                            # each job's own name of its run, as Azure gives it
        monkeypatch.setattr(jobs, "_loaded_with", lambda purpose, version: {"execution": RUN[purpose], **{k: v for k, v in named(purpose, version).items() if v}})
        self.w = w = World()
        w.ledger.bind_sends = False                                          # only the writer's own switch turns it on
        w.collector, w.adopter = Caller(str(uuid.UUID(int=WHO[ROLE_COLLECT])), ROLE_COLLECT), Caller(str(uuid.UUID(int=WHO[ROLE_ADOPT_LONG])), ROLE_ADOPT_LONG)
        w.clock.t = datetime.now(timezone.utc).replace(microsecond=0)        # tokens are checked against the real clock
        w.new_epoch()
        jwks = MagicMock()
        jwks.get_signing_key_from_jwt.return_value = MagicMock(key=SIGN.public_key())
        entry = {"account": base.ACCOUNT, "environment": base.ENV, "audience": "api://" + APP, "identity": str(uuid.UUID(int=30)),
                 "storageAccount": "stledger", "table": "LvLedgerS522", "synthetic": False}
        roles = {r: [str(uuid.UUID(int=n))] for r, n in WHO.items() if on or r != ROLE_KEYS}
        cfg = WriterConfig(tenant=TENANT, audience="api://" + APP, studio_client_id=STUDIO, owner_oids=[OWNER], role_oids=roles,
                           account=base.ACCOUNT, environment=base.ENV, inventory=[entry], more_roles=(ROLE_KEYS,) if on else ())
        self.http = TestClient(create_app(w.ledger, cfg, jwks, key_versions=JOBS if on else False))
        self.secrets, self.lines = Secrets(), []
        self.service = KeyService(self.client(ROLE_KEYS), KeyVault(URL, None, client=self.secrets),
                                  log=lambda text, flush: self.lines.append(text))

    def client(self, role):
        def transport(method, url, headers, body, timeout):
            r = self.http.request(method, url.replace("https://writer", ""), headers=headers, content=body)
            return r.status_code, r.content
        return LedgerClient("https://writer", account=base.ACCOUNT, environment=base.ENV, transport=transport,
                            token=lambda: signed({"roles": [role], "oid": str(uuid.UUID(int=WHO.get(role, 99)))}))

    def owner(self, command, objects, values, **claims):
        sign_in = {"auth_time": int(time.time()), "amr": ["fido", "mfa"], **claims}
        text = signed({"oid": OWNER, "scp": "Ledger.Owner", "azp": STUDIO, "uti": uuid.uuid4().hex[:22],
                       **{k: v for k, v in sign_in.items() if v is not None}})
        return {"X-Ledger-Owner-Token": text, "X-Ledger-Confirm": confirm_hash(command, base.ACCOUNT, base.ENV, objects, values)}

    def checked(self, purpose, fp=FP):
        api = self.client(ROLE_API)
        cid = api.command("key_check_open", {"purpose": purpose, "key_id_fp": fp}).result["checkId"]
        asked = self.client(ROLE_COLLECT).read("key_open_check").result
        self.client(ROLE_COLLECT).command("record_key_check", {
            "check_id": asked["checkId"], "found": True, "key_list_digest": H("l"), "team_fp": base.ACCOUNT, "key_id_fp": fp,
            "effective": {**self.w.fal(purpose), "expiresAt": (self.w.clock() + timedelta(days=29)).isoformat()}})
        return cid

    def permit(self, cid, **claims):
        api = self.client(ROLE_API)
        values = api.read("key_permit_values", {"check_id": cid}).result["values"]
        return api.command("key_permit_issue", {"check_id": cid}, owner_headers=self.owner("keyPermit", ["keycheck:" + cid], values, **claims))

    def discard(self, purpose, version, **claims):
        return self.client(ROLE_API).command("key_discard", {"purpose": purpose, "version": version}, owner_headers=self.owner(
            "keyDiscard", ["keyslot:" + purpose], {"purpose": purpose, "version": version}, **{"auth_time": int(time.time()) + 1, **claims}))

    def save(self, purpose):
        permit = self.permit(self.checked(purpose)).result["permit"]
        public = self.service.open({"permit": permit})["key"]
        assert self.service.save({"permit": permit, "packet": packet(public, permit)}) == {"state": "saved"}
        return next(v for (n, v) in self.secrets.held if n == ENTRIES[purpose])


@pytest.fixture
def p(monkeypatch):
    return Path(monkeypatch)


# ---------------------------------------------------------------- the switch
def test_switched_off_the_writer_knows_none_of_it(monkeypatch):
    off = Path(monkeypatch, on=False)
    for name in KEY_COMMANDS:
        r = off.http.post("/v1/commands/" + name, json={})
        assert (r.status_code, r.json()) == (404, {"code": "unknown_command"})
    for name in KEY_READS:
        r = off.http.post("/v1/read/" + name, json={})
        assert (r.status_code, r.json()) == (404, {"code": "unknown_read"})
    got = off.client(ROLE_KEYS).read("key_switch_off")
    assert got.kind != COMMITTED
    assert off.w.ledger.read_keys_end is None                                # the old warning is untouched


def test_the_writers_switch_is_on_off_or_a_stop():
    assert switched_on({}) is False and switched_on({"LEDGER_KEY_VERSIONS": "0"}) is False and switched_on({"LEDGER_KEY_VERSIONS": "1"}) is True
    for odd in ("", "true", "on"):
        with pytest.raises(RuntimeError):
            switched_on({"LEDGER_KEY_VERSIONS": odd})


def test_old_answers_are_the_same_with_the_switch_on_and_off(monkeypatch):
    on, off = Path(monkeypatch), Path(monkeypatch, on=False)
    assert on.http.get("/healthz").json() == off.http.get("/healthz").json()
    shapes = [{k: sorted(x.client(ROLE_API).read(k).result) for k in ("account", "activation", "key_policy")} for x in (on, off)]
    assert shapes[0] == shapes[1]


# ---------------------------------------------------------------- who may ask
def test_every_name_is_refused_to_every_other_role(p):
    for path, table in (("/v1/commands/", KEY_COMMANDS), ("/v1/read/", KEY_READS)):
        for name, row in table.items():
            for role, n in WHO.items():
                if role in row[0]:
                    continue
                r = p.http.post(path + name, json={}, headers={
                    "Authorization": "Bearer " + signed({"roles": [role], "oid": str(uuid.UUID(int=n))}),
                    "X-Ledger-Account": base.ACCOUNT, "X-Ledger-Environment": base.ENV})
                assert (r.status_code, r.json()) == (403, {"code": "forbidden"}), (name, role)
    assert p.http.post("/v1/commands/use_key_permit", json={}).status_code == 401
    keys = {"Authorization": "Bearer " + signed({"roles": [ROLE_KEYS], "oid": str(uuid.UUID(int=15))}),
            "X-Ledger-Account": base.ACCOUNT, "X-Ledger-Environment": base.ENV}
    assert p.http.post("/v1/commands/stop", json={}, headers=keys).status_code == 403        # and its role opens nothing else
    assert p.http.post("/v1/commands/use_key_permit", json={}, headers={**keys, "X-Ledger-Account": "other"}).status_code == 421
    for body in ({}, {"permit": "x", "key_id_fp": FP}, {"permit": "0" * 64, "key_id_fp": FP, "more": 1}):
        assert p.http.post("/v1/commands/use_key_permit", json=body, headers=keys).json() == {"code": "bad_request"}


def test_the_sign_in_comes_from_the_token_and_from_nowhere_else(p):
    cid = p.checked("billing")
    for code, claims in [("sign_in_time_missing", {"auth_time": None}), ("second_factor_not_reported", {"amr": None}),
                         ("second_factor_missing", {"amr": ["pwd"]}), ("sign_in_not_new", {"auth_time": int(time.time()) - 3600})]:
        got = p.permit(cid, **claims)
        assert (got.kind, got.code) == (REFUSED, code)
    headers = {**p.owner("keyPermit", ["keycheck:" + cid], {}, auth_time=None), "Authorization": "Bearer " + signed(
        {"roles": [ROLE_API], "oid": str(uuid.UUID(int=10))}), "X-Ledger-Account": base.ACCOUNT, "X-Ledger-Environment": base.ENV}
    r = p.http.post("/v1/commands/key_permit_issue", headers=headers, json={"check_id": cid, "sign_in": {"auth_time": int(time.time())}})
    assert r.json() == {"code": "bad_request"}
    assert p.permit(cid).kind == COMMITTED


# ---------------------------------------------------------------- the balance reader
def _as_recorded(real, client, purpose, version, fp, proof, claim=None):
    o = client.command("key_use_begin", {"purpose": purpose, "version": version, "key_id_fp": fp, "proof": proof, **({} if claim is None else {"claim": claim}), **jobs._loaded_with(purpose, version)})
    assert o.kind == COMMITTED and o.result["state"] == "right_key", o.code
    return o.result["useId"]


class Source:
    """The balance reader's evidence source: its two reads, good or bad."""
    account = base.ACCOUNT

    def __init__(self, ok=True, read="read", fail=False, no=None):
        self.ok, self.read, self.fail, self.reader = ok, read, fail, SimpleNamespace(begin=lambda: None, end=lambda: None, read_keys=lambda: self.keys)
        self.keys, self.publish, self.no = ("made-up-billing:x", "made-up-requests:x"), None, no

        def once(method, url, body=None, key="billing"):
            from ledger_evidence_source import ReadFailed
            if self.no == key:
                raise ReadFailed("http 401")
        self.reader._request_once = once

    def rows(self):
        self.reader.read_keys()
        for key in ("billing", "requests"):
            try:
                self.reader._request_once("GET", "x", None, key)
            except Exception:
                pass
        if self.fail:
            raise RuntimeError
        if self.publish:
            self.publish()                                                # the run's own rows, in the real ledger
        yield {"kind": "obs", "ok": self.ok}
        yield {"kind": "recon", "readStatus": self.read}


def reader_run(p, source, *, said=None, code=0, post=None, listing=None, keys=None):
    used = {}
    source.keys = keys or ("billing:x", "requests:x")
    if keys is None:                                                          # the vault's keys are the recorded ones
        held = {p.w.slot(x)[part]["version"]: p.w.slot(x)[part]["keyIdFp"] for x in ("billing", "requests") for part in ("active", "candidate") if p.w.slot(x)[part]}
        real = jobs.begin_use
        p.monkeypatch.setattr(jobs, "begin_use", lambda client, purpose, version, key, *, proof, claim=None: _as_recorded(real, client, purpose, version, held[version], proof, claim))
    if source.ok and source.read == "read" and not said:
        source.publish = lambda: p.w.full_run(claimed=True)

    def run(*, env, connect, out, source, state):
        used.update(env)
        p.w.take_over()                                                       # the real job takes its claim before it reads any key
        source.run_claim = p.w.claim
        try:
            list(source.rows())
        except RuntimeError:
            out.write(json.dumps({"halted": "evidence source failed"}) + "\n")
            return 2
        out.write(json.dumps(said or {"rows": 2}) + "\n")
        return code
    out = io.StringIO()
    got = jobs.balance_reader_main({"LEDGER_KEY_VERSIONS": "1", "FAL_KEY_SERVICE_URL": "https://keys.example"},
                                   connect=lambda env: p.client(ROLE_COLLECT), run=run, out=out, post=post or (lambda url: 503), listing=listing or (lambda entry: []),
                                   production=lambda env: {"source": source, "state": object()})
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    return got, used.get("STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION"), lines[-1] if lines[-1].get("job") == "fal-keys" else {}


def test_the_balance_reader_proves_a_new_key_and_the_old_one_is_switched_off(p):
    new = p.save("billing")
    assert reader_run(p, Source(), said={"skipped": "busy"})[1:] == (new, {})                 # a skipped run proves nothing
    code, used, keys = reader_run(p, Source(), post=lambda url: 200 if p.service.tidy({}) == {"off": 1} and url.endswith("/v1/tidy") else 0)
    assert (code, used) == (0, new) and keys["proof"] == "active" and keys["tidy"] == "asked"
    assert p.secrets.held[(ENTRIES["billing"], V["billing"])]["enabled"] is False
    assert reader_run(p, Source())[1:] == (new, {})                                          # from now on simply in use
    assert p.w.ledger.bind_sends is True
    shown = {k["purpose"]: k for k in p.client(ROLE_API).read("key_status").result["keys"]}
    assert shown["billing"]["state"] == "in_use" and shown["billing"]["oldStillOn"] is False


@pytest.mark.parametrize("bad", [dict(ok=False), dict(read="unread"), dict(read="key_unverified"), dict(fail=True)])
def test_a_fal_that_does_not_answer_is_no_word_against_a_new_key(p, bad):
    new = p.save("billing")
    for more in ({}, {"no": "requests"}):                                 # nor is its no to the other key
        for _ in range(3):
            assert "proof" not in reader_run(p, Source(**bad, **more))[2]
    assert p.w.slot("billing")["candidate"]["version"] == new and p.w.acct()["keyFence"] == "proof"


@pytest.mark.parametrize("bad", [dict(ok=False, no="billing"), dict(fail=True, no="billing")])
def test_two_runs_in_which_fal_refuses_the_new_key_bring_the_old_one_back(p, bad):
    new = p.save("billing")
    assert reader_run(p, Source(**bad))[2].get("proof", "candidate") == "candidate"
    assert reader_run(p, Source(**bad))[1] == new
    assert reader_run(p, Source())[1] == V["billing"]
    assert p.w.slot("billing")["active"]["version"] == V["billing"]


def test_a_run_that_stops_for_another_reason_says_nothing_about_the_key(p):
    new = p.save("billing")
    for _ in range(3):
        reader_run(p, Source(), said={"halted": "claim lost"}, code=2)
    assert p.w.slot("billing")["candidate"]["version"] == new


def test_a_key_that_is_not_the_recorded_one_is_never_used(p):
    called = []
    source = Source()
    source.publish = lambda: called.append("read from Fal")
    out = reader_run(p, source, keys=("somebody:x", "else:x"))[2]
    assert out == {"job": "fal-keys", "key": "not_the_recorded_one"} and called == []                                         # the run ended before its first read
    assert p.w.slot("billing")["active"]["version"] == V["billing"]
    shown = {k["purpose"]: k["state"] for k in p.client(ROLE_API).read("key_status").result["keys"]}
    assert shown["billing"] == "wrong_key"


def test_the_balance_reader_says_a_notice_that_the_key_service_could_not_say(p, capsys):
    p.service._tell = lambda: None                                            # it died right after the save
    p.save("billing")
    client, out = p.client(ROLE_COLLECT), io.StringIO()
    jobs.say_notices(client, out)
    jobs.say_notices(client, out)
    assert [json.loads(x) for x in out.getvalue().splitlines()] == [{"event": "fal-key-saved", "purpose": "billing", "notice": "billing-000001"}]


def test_without_the_ledgers_word_the_balance_reader_does_not_run(p):
    p.w.table.rows.pop((f"fal:{base.ACCOUNT}", "keyslot:requests"))
    code, used, _ = reader_run(p, Source(), keys=("a:x", "b:x"))
    assert (code, used) == (5, None)


# ---------------------------------------------------------------- the rendering job
def lane(p, **more):
    loaded, out = [], io.StringIO()

    class Lane(ledger_worker_main.PayloadSource):
        pass
    env = {"LEDGER_LANE": "long-video", "LEDGER_KEY_VERSIONS": "1", "LEDGER_DEPLOYMENT_IMAGE_DIGEST": "sha256:" + H("d"),
           "LEDGER_DEPLOYMENT_REVISION": "lane--r1", "AZURE_CLIENT_ID": str(uuid.UUID(int=7)), "STUDIO_FAL_VAULT_NAME": "kv-made-up"}
    code = ledger_worker_main.main([], env=env, connect=lambda e: p.client(ROLE_DISPATCH["long-video"]), source=Lane(),
                                   read_fal_key=lambda: loaded.append(1) or KEY, post=lambda *a, **k: pytest.fail("sent"), out=out, **more)
    return code, json.loads(out.getvalue()), bool(loaded)


def test_the_rendering_job_attests_the_new_key_and_cannot_send_before_it_is_activated(p, monkeypatch):
    monkeypatch.setattr(jobs, "after_work", lambda client, env, listing=None: None)
    new = p.save("render")
    assert p.w.ledger.read_activation(p.w.api)["state"] == "revoked"
    assert lane(p)[1] == {"lane": "long-video", "attest": None, "idle": "key not activated"}
    ch = p.w.challenge("replace")
    code, said, _ = lane(p)
    assert (code, said["attest"]) == (0, "attested")
    attested = json.loads(p.w.row(f"att:{ch['challengeId']}:render")["payload"])
    assert attested["vaultVersion"] == new and attested["keyIdFp"] == FP


def test_without_any_key_the_rendering_job_is_idle(p, monkeypatch):
    monkeypatch.setattr(jobs, "after_work", lambda client, env, listing=None: "looked")
    new = p.save("render")
    p.w.row("activation:" + p.w.acct()["activationId"])["endedBy"] = ""      # as if ADMIN had ended it himself before
    p.discard("render", new)
    assert lane(p) == (0, {"lane": "long-video", "idle": "no key in use", "unclear": "looked"}, False)


def test_after_a_discard_the_rendering_job_can_show_the_old_key_again_and_cannot_send(p, monkeypatch):
    new = p.save("render")
    p.discard("render", new)
    client = p.client(ROLE_DISPATCH["long-video"])
    env, may_send = jobs.lane_env(client, {"A": "b"})
    assert env["STUDIO_FAL_RENDER_SECRET_VERSION"] == V["render"] and may_send is False


# ---------------------------------------------------------------- a billing key that has ended: the new one checks itself
SELF = "made-up-new-billing-id"


def self_saved(p, reader, **said):
    """The old key is refused by Fal, and ADMIN saves a new one. ``said``: what Fal's list then says about it."""
    end = (p.w.clock() + timedelta(days=60)).replace(microsecond=0)
    fp = sha256(SELF.encode()).hexdigest()
    reader_run(p, Source(ok=False, no="billing", fail=True))
    assert next(k for k in p.client(ROLE_API).read("key_status").result["keys"] if k["purpose"] == "billing")["checksItself"] is True
    api = p.client(ROLE_API)
    assert api.command("key_check_open", {"purpose": "billing", "key_id_fp": fp}).code == "key_checks_itself"
    cid = api.command("key_check_open", {"purpose": "billing", "key_id_fp": fp, "ends_on": end.date().isoformat()}).result["checkId"]
    assert api.read("key_check", {"check_id": cid}).result["itself"] is True
    got = p.w.permit(cid)
    vault = p.w.k.use_permit(p.w.keys, permit=got, key_id_fp=fp)["vaultExpiresAt"]
    assert datetime.fromisoformat(vault) <= end - timedelta(days=1)
    p.w.k.record_saved(p.w.keys, permit=got, version="5" * 32)
    row = {"key_id": SELF, "mode": "custom", "permissions": p.w.rights("billing"), "expires_at": end.isoformat(), **said}
    reader.get = lambda path, args: {"username": "the-account"}
    reader.pages = lambda path, *a, **k: [row] if row["key_id"] else []
    return end


@pytest.mark.parametrize("said, reason", [({}, None), ({"permissions": ["models:requests:submit"]}, "key_wrong_rights"), ({"key_id": "another"}, "key_not_from_account"),
                                          ({"expires_at": None}, "key_without_end_date"), ({"expires_at": "2099-01-01T00:00:00+00:00"}, "key_other_end_date"), ({"team": "other"}, "key_not_from_account")])
def test_a_new_billing_key_checks_itself_before_the_run_reads_anything_else(p, monkeypatch, said, reason):
    import ledger_evidence_source
    monkeypatch.setattr(ledger_evidence_source, "account_fingerprint", lambda name: base.ACCOUNT if said.get("team") is None else "other-account")
    source = Source()
    plain, used = source.reader.begin, []
    source.reader.begin = lambda: source.reader.read_keys()
    end = self_saved(p, source.reader, **{k: v for k, v in said.items() if k != "team"})
    real = source.rows
    source.rows = lambda: used.append(1) or real()
    code, _, told = reader_run(p, source)
    assert plain is not None
    shown = next(k for k in p.client(ROLE_API).read("key_status").result["keys"] if k["purpose"] == "billing")
    if reason is None:
        assert told["proof"] == "active" and used and code == 0
        active = p.w.slot("billing")["active"]
        assert active["version"] == "5" * 32 and active["expiresAt"] == end.isoformat() and "itself" not in active
        assert shown["checksItself"] is False and shown["refusedWhy"] is None and p.w.acct()["keyFence"] == ""
    else:
        assert told["itself"] == "refused" and not used and code == 2                # nothing else was read with it
        assert p.w.slot("billing")["active"]["version"] == V["billing"] and shown["refusedWhy"] == reason and shown["checksItself"] is True
        assert p.w.slot("billing")["retiring"]["version"] == "5" * 32


def test_a_self_checking_key_is_not_proven_by_a_good_run_alone(p):
    source = Source()
    self_saved(p, source.reader)
    use = p.w.use("billing", version="5" * 32, fp=sha256(SELF.encode()).hexdigest())
    p.w.full_run()
    assert p.w.k.record_proof(p.w.collector, use_id=use, worked=True) == {"state": "candidate"}


def test_while_the_old_billing_key_works_no_key_checks_itself(p):
    api = p.client(ROLE_API)
    got = api.command("key_check_open", {"purpose": "billing", "key_id_fp": FP, "ends_on": "2027-12-01"})
    assert got.code == "key_check_stale"
    use = p.w.use("billing", version=V["billing"], fp=p.w.slot("billing")["active"]["keyIdFp"], proof=False)
    p.w.over(use)                                                                # that run is over: its late word opens no way
    assert p.client(ROLE_COLLECT).command("record_key_refused", {"version": V["billing"], "use_id": use}).result == {"noted": False}
    assert api.command("key_check_open", {"purpose": "billing", "key_id_fp": FP, "ends_on": "2027-12-01"}).code == "key_check_stale"
    use = p.w.use("billing", version=V["billing"], fp=p.w.slot("billing")["active"]["keyIdFp"], proof=False)
    assert p.client(ROLE_COLLECT).command("record_key_refused", {"version": V["billing"], "use_id": use}).result == {"noted": True}
    assert api.command("key_check_open", {"purpose": "requests", "key_id_fp": FP, "ends_on": "2027-12-01"}).code == "key_check_stale"
    for odd in ("2027-13-01", "soon"):
        assert api.command("key_check_open", {"purpose": "billing", "key_id_fp": FP, "ends_on": odd}).code == "invalid_request"


def test_a_conflict_in_the_ledger_is_not_called_a_wrong_key(p, monkeypatch):
    p.save("billing")
    real = jobs.COMMITTED
    client = SimpleNamespace(command=lambda *a: SimpleNamespace(kind="conflict", code="concurrent_update", result=None), read=None)
    with pytest.raises(jobs.KeyNotTold):
        jobs.begin_use(client, "billing", "5" * 32, "a:b", proof=True)
    assert real == COMMITTED
    monkeypatch.setattr(jobs, "begin_use", lambda *a, **k: (_ for _ in ()).throw(jobs.KeyNotTold("billing")))
    assert reader_run(p, Source(), keys=("a:x", "b:x"))[2]["key"] == "not_confirmed"


# ---------------------------------------------------------------- the clip-saving job
def clips(p, shots, monkeypatch, key=None, work=lambda: None, fal_says=None):
    monkeypatch.setattr(ledger_adopter_main, "validate_settings", lambda env: None)

    def fal_status(url):
        raise classify_http_status(fal_says)

    def tick(client, fal, *a, **k):
        if fal_says:
            with pytest.raises(Exception):
                fal.client.status("x")
        return work() or (0, {"approval": "a1", "shots": shots} if shots else {"idle": True})
    monkeypatch.setattr(ledger_adopter_main, "tick", tick)
    monkeypatch.setattr(jobs, "after_work", lambda client, env, listing=None: None)
    seen, out = {}, io.StringIO()

    def deps(env):
        seen.update(env)
        slot = p.w.slot("clip")
        kid = key or next(part["keyIdFp"] for part in slot.values() if part and part["version"] == env["STUDIO_FAL_ADOPTER_SECRET_VERSION"])
        return {"fal": SimpleNamespace(client=SimpleNamespace(api_key=kid, status=fal_status)), "container": None, "load": None, "validate": None}
    monkeypatch.setattr(ledger_adopter_main, "_production", deps)
    if key is None:                                                           # the vault's key is the recorded one
        real = jobs.begin_use
        monkeypatch.setattr(jobs, "begin_use", lambda client, purpose, version, fp, *, proof, claim=None: _as_recorded(real, client, purpose, version, fp, proof))
    code = ledger_adopter_main.main([], env={"LEDGER_KEY_VERSIONS": "1"}, connect=lambda e: p.client(ROLE_ADOPT_LONG), out=out)
    return code, seen.get("STUDIO_FAL_ADOPTER_SECRET_VERSION"), json.loads(out.getvalue()).get("falKeys")


def test_the_first_saved_clip_proves_the_clip_key(p, monkeypatch):
    new = p.save("clip")
    for quiet in ([], [{"state": "running", "detail": "provider_running"}], [{"state": "held", "detail": "provider_failed"}]):
        assert clips(p, quiet, monkeypatch) == (0, new, {})
    p.w.resume(vault=V["render"])                                            # clips are saved while a video is being built
    saved = [{"position": 1, "state": "archived", "detail": "recorded"}]
    assert clips(p, saved, monkeypatch) == (0, new, {"proof": "candidate"})  # said, but the ledger has no such clip
    assert clips(p, saved, monkeypatch, work=lambda: p.w.archived("item:a1:000", list(p.w.k._open("clip"))[-1]) and None) == (0, new, {"proof": "active"})
    assert clips(p, [], monkeypatch)[1] == new                               # in use at once, also while a video is being built
    assert p.w.slot("clip")["active"]["version"] == new and p.w.k.read_switch_off(p.w.keys) == {"versions": []}


def test_two_clips_that_cannot_be_read_bring_the_old_clip_key_back(p, monkeypatch):
    p.save("clip")
    bad = [{"state": "held", "detail": "adopter_unverified"}]
    for other in (None, 404, 422, 500, 504):                                  # a bad file, or a Fal that is down, is no word against the key
        assert clips(p, bad, monkeypatch, fal_says=other)[2] == {}
    assert clips(p, bad, monkeypatch, fal_says=401)[2] == {"proof": "candidate"} and clips(p, bad, monkeypatch, fal_says=403)[2] == {"proof": "discarded"}
    assert clips(p, [], monkeypatch)[1] == V["clip"]


def test_a_clip_key_that_is_not_the_recorded_one_is_never_used(p, monkeypatch):
    monkeypatch.setattr(ledger_adopter_main, "validate_settings", lambda env: None)
    code, _, keys = clips(p, [{"position": 1, "state": "archived", "detail": "recorded"}], monkeypatch, key="somebody:x")
    assert (code, keys) == (5, None)


@pytest.mark.parametrize("value", ["true", "2", ""])
def test_a_half_set_switch_stops_every_job(p, monkeypatch, value):
    monkeypatch.setattr(ledger_adopter_main, "validate_settings", lambda env: None)
    out = io.StringIO()
    assert ledger_adopter_main.main([], env={"LEDGER_KEY_VERSIONS": value}, connect=lambda e: None, out=out) == 5
    assert ledger_worker_main.main([], env={"LEDGER_LANE": "long-video", "LEDGER_KEY_VERSIONS": value}, connect=lambda e: None, out=out) == 5
    import ledger_jobs_main
    monkeypatch.setenv("LEDGER_KEY_VERSIONS", value)
    monkeypatch.setattr(ledger_jobs_main, "collector_main", lambda **k: pytest.fail("ran"))
    assert ledger_jobs_main.main(["collector"]) == 3


def test_every_key_refusal_has_its_reason_in_the_logs():
    import r184_observability as diag
    from ledger_key_names import KEY_REFUSALS
    assert set(diag._KEY_REASONS) == set(KEY_REFUSALS)


def test_the_writer_logs_every_key_command_without_what_was_sent(p, monkeypatch, capsys):
    import r184_observability as diag
    told, real = [], diag.emit
    monkeypatch.setattr(diag, "emit", lambda event, **f: (told.append((event, f)), real(event, **f)))
    p.save("billing")
    mine = [f for e, f in told if e == "writer_command" and f.get("outcome")]
    assert [(f["command"], f["outcome"]) for f in mine] == [(c, "committed") for c in (
        "key_check_open", "record_key_check", "key_permit_issue", "use_key_permit", "record_key_saved", "record_key_notice")]
    told.clear()
    assert p.discard("billing", "0" * 32).code == "key_version_changed"
    assert ("no_write", "key_version_changed") in [(f.get("outcome"), f.get("reason")) for e, f in told if e == "writer_command"]
    assert FP not in str(told) and KEY not in str(told)


# ---------------------------------------------------------------- WorkSpace, V11 round 2
def test_every_run_compares_the_loaded_key_also_right_after_a_good_one(p, monkeypatch):
    assert reader_run(p, Source())[0] == 0                                       # seen a moment ago, so nothing is written again
    assert p.client(ROLE_COLLECT).read("key_version", {"purpose": "billing", "use": "work"}).result["seen"] is True
    monkeypatch.undo()
    monkeypatch.setenv("CONTAINER_APP_JOB_EXECUTION_NAME", RUN["billing"])
    told = reader_run(p, Source(), keys=("another:x", "another:x"))[2]
    assert told["key"] == "not_the_recorded_one"
    assert next(k for k in p.client(ROLE_API).read("key_status").result["keys"] if k["purpose"] == "billing")["state"] == "wrong_key"


def test_the_balance_reader_keeps_its_time_limit(p):
    from ledger_jobs_main import _source_rows
    seen = []

    class Timed(Source):
        def rows(self, epoch, next_gen, deadline=None):
            seen.append(deadline)
            return []
    jobs.balance_reader_main({"LEDGER_KEY_VERSIONS": "1"}, connect=lambda env: p.client(ROLE_COLLECT), out=io.StringIO(), listing=lambda entry: [],
                             production=lambda env: {"source": Timed(), "state": None},
                             run=lambda *, env, connect, out, source, state: len(list(_source_rows(source, 1, 1, 7))) + 2)
    assert seen == [7]


def test_the_rendering_job_shows_its_key_to_the_ledger_before_it_sends(p):
    client = p.client(ROLE_DISPATCH["long-video"])
    env = {"STUDIO_FAL_RENDER_SECRET_VERSION": V["render"]}
    p.w.use("render", version=V["render"], fp=H("r"), proof=False)
    uses = []
    jobs.lane_loaded(client, jobs.lane_key(client, env, lambda: pytest.fail("seen today, so not loaded again"), uses))
    p.w.clock.step(hours=25)
    with pytest.raises(jobs.KeyVersionUnknown):
        jobs.lane_loaded(client, jobs.lane_key(client, env, lambda: "another:x", uses))
    assert uses == []
    assert next(k for k in p.client(ROLE_API).read("key_status").result["keys"] if k["purpose"] == "render")["state"] == "wrong_key"


# ---------------------------------------------------------------- WorkSpace, V11 round 3
def open_runs(p, purpose):
    return p.w.k._open(purpose)


def test_each_job_is_written_down_while_it_holds_a_key_and_taken_off_after(p, monkeypatch):
    seen = []
    monkeypatch.setattr(p.w, "full_run", lambda real=p.w.full_run, **kw: (seen.append([len(open_runs(p, x)) for x in ("billing", "requests")]), real(**kw)))
    assert reader_run(p, Source())[0] == 0
    assert seen == [[1, 1]] and open_runs(p, "billing") == open_runs(p, "requests") == {}
    assert clips(p, [], monkeypatch, work=lambda: seen.append(len(open_runs(p, "clip"))) and None)[0] == 0
    assert seen[-1] == 1 and open_runs(p, "clip") == {}
    with pytest.raises(ZeroDivisionError):                                       # also when the job falls over
        clips(p, [], monkeypatch, work=lambda: 1 // 0)
    assert open_runs(p, "clip") == {}


def test_a_rendering_job_that_loaded_its_key_is_written_down_and_taken_off(p, monkeypatch):
    seen = []
    monkeypatch.setattr(jobs, "begin_use", lambda client, purpose, version, key, *, proof, real=jobs.begin_use: seen.append(_as_recorded(real, client, purpose, version, H("r"), proof)) or seen[-1])
    client = p.client(ROLE_DISPATCH["long-video"])
    uses, loads = [], []
    read = jobs.lane_key(client, {"STUDIO_FAL_RENDER_SECRET_VERSION": V["render"]}, lambda: loads.append(1) or KEY, uses)
    read(), read()
    assert len(loads) == 2 and len(uses) == 1 == len(open_runs(p, "render"))     # one run, however often it loads
    jobs.end_uses(client, uses)
    assert open_runs(p, "render") == {}


def test_a_saved_clip_is_recorded_with_the_key_that_fetched_it():
    sent = []
    plain = SimpleNamespace(command=lambda name, args=None, **kw: sent.append((name, args)), read=lambda *a: "as before")
    named = jobs.clip_client(plain, "u" * 32)
    named.command("record_archive", {"bind_id": "b"})
    named.command("record_final", {"approval_id": "a"})
    assert sent == [("key_record_archive", {"bind_id": "b", "use_id": "u" * 32}), ("record_final", {"approval_id": "a"})] and named.read("x") == "as before"


def test_the_vaults_own_end_date_goes_to_the_ledger(p, monkeypatch):
    plain = jobs.begin_use
    monkeypatch.setattr("studio_vault_credentials.ENDS", {(ENTRIES["clip"], V["clip"]): "2027-02-02T00:00:00+00:00"})
    monkeypatch.setenv("CONTAINER_APP_JOB_EXECUTION_NAME", "job-clip-seven77")
    clips(p, [], monkeypatch)
    row = p.w.row("keyslot:clip")
    assert json.loads(row["active"])["vaultEnd"].startswith("2027-02-02") and row["seenExecution"] == "job-clip-seven77"
    got = p.client(ROLE_ADOPT_LONG).read("key_worked", {"purpose": "clip"}).result
    assert (got["confirmed"], got["seenExecution"], got["workedAt"], got["execution"]) == (True, "job-clip-seven77", None, None)
    monkeypatch.delenv("CONTAINER_APP_JOB_EXECUTION_NAME")                        # without Azure's name of this run no key is used
    monkeypatch.setattr(jobs, "_loaded_with", lambda *a: {"execution": ""})
    with pytest.raises(jobs.KeyNotTold):
        plain(p.client(ROLE_ADOPT_LONG), "clip", V["clip"], "3:x", proof=False)


def test_the_rendering_job_names_its_key_use_before_its_first_attempt_and_every_send_carries_it(p, monkeypatch):
    """Through the real client and writer: the use is bound to the lane that this run holds; without a clear yes no attempt is made."""
    w, lane = p.w, p.client(ROLE_DISPATCH["long-video"])
    w.resume(vault=V["render"])
    w.approve("a1", w.shots(1))
    uses = []
    monkeypatch.setattr(jobs, "begin_use", lambda client, purpose, version, key, *, proof, real=jobs.begin_use: _as_recorded(real, client, purpose, version, H("r"), proof))
    jobs.lane_key(lane, {"STUDIO_FAL_RENDER_SECRET_VERSION": V["render"]}, lambda: "r:secret", uses)()
    asked = []
    seen = SimpleNamespace(command=lambda name, *a, **kw: asked.append(name) or lane.command(name, *a, **kw), read=lane.read)
    named = jobs.lane_client(seen, uses)
    held = named.command("acquire_lane_lock", {"lane": "long-video"}).result["executionId"]
    assert named.command("create_intent", {"item_key": "item:a1:000"}, execution_id="0" * 32).code == "lane_not_held" and asked[-1] == "key_use_lane"     # somebody else's lane
    got = named.command("create_intent", {"item_key": "item:a1:000"}, execution_id=held)
    assert got.kind == COMMITTED and asked[-2:] == ["key_use_lane", "create_intent"]
    sent = named.command("mark_sending", {"attempt_key": got.result["attempt"], "command_id": got.result["sendCommandId"], "payload_b64": b64encode(base.P(0)).decode(), "key_id_fp": H("r"),
                                          "vault_version": V["render"], "deployment": DEPLOY}, execution_id=held)
    assert sent.kind == COMMITTED and sent.result["state"] == "sending", sent.code
    row = w.row(got.result["attempt"])
    assert {c: row[c] for c in w.named(uses[0])} == w.named(uses[0]) and row["keyExecution"] == RUN["render"] and asked.count("key_use_lane") == 2


# ---------------------------------------------------------------- WorkSpace, V11 round 5: the real balance reader, its claim, and work that goes on after a time limit
class Whole(Source):
    """The evidence source as the real job drives it: this epoch, this generation, and the run's own rows for the ledger."""

    def __init__(self, w, before=lambda: None):
        super().__init__()
        self.w, self.before = w, before

    def rows(self, epoch, next_generation):
        self.before()
        self.reader.read_keys()
        w, rows = self.w, []
        w.epoch, w.gen = epoch, next_generation
        w.clock.step(seconds=1)
        with pytest.MonkeyPatch.context() as m:
            m.setattr(w, "publish", lambda *r: rows.extend(r))
            w.observe(w.current_balance(), gen=next_generation)
            w.recon(gen=next_generation, start=w.acct().get("baselineAt") or w.clock().isoformat())
            w.end_tick()
        return rows


def real_reader(p, source, state=None):
    """``balance_reader_main`` with the real ``collector_main``. Only the vault's keys are the ledger's recorded ones."""
    from ledger_jobs_main import collector_main
    from test_r184_ledger_runners import MemState
    out, plain = io.StringIO(), jobs.begin_use
    with pytest.MonkeyPatch.context() as m:
        def held(client, purpose, version, key, *, proof, claim=None):
            slot = p.w.slot(purpose)
            fp = next(x["keyIdFp"] for x in (slot["active"], slot["candidate"]) if x and x["version"] == version)
            return _as_recorded(plain, client, purpose, version, fp, proof, claim)
        m.setattr(jobs, "begin_use", held)
        code = jobs.balance_reader_main({"LEDGER_KEY_VERSIONS": "1", "LEDGER_PROTOCOL": "2"}, connect=lambda env: p.client(ROLE_COLLECT), out=out,
                                        run=lambda *, env, connect, out, source, state: collector_main(env=env, connect=connect, source=source, state=state, out=out),
                                        production=lambda env: {"source": source, "state": MemState({} if state is None else state)}, post=lambda url: 503, listing=lambda entry: [])
    return code, [json.loads(x) for x in out.getvalue().splitlines()]


def test_the_real_balance_reader_loads_its_keys_under_its_own_claim_and_proves_the_new_one(p):
    new, state, asked = p.save("billing"), {}, []
    source = Whole(p.w, before=lambda: asked.append(source.run_claim))
    code, said = real_reader(p, source, state)
    assert code == 0 and said[-1].get("proof") == "active", said
    uses = [r for r in p.w.ledger._rows("keyrun:") if r["claim"] == str(asked[0])]
    assert asked == [p.w.claim] and {r["purpose"] for r in uses} == {"billing", "requests"} and {r["state"] for r in uses} == {"over"}
    assert p.w.slot("billing")["active"]["version"] == new and open_runs(p, "billing") == {}


def test_a_real_run_that_another_one_replaced_before_it_loaded_a_key_gets_none(p):
    new = p.save("billing")
    source = Whole(p.w, before=lambda: p.w.take_over())                          # the other run takes its claim while this one reads the vault
    code, said = real_reader(p, source)
    assert code == 2 and "proof" not in said[-1] and p.w.slot("billing")["candidate"]["version"] == new
    assert open_runs(p, "billing") == open_runs(p, "requests") == {}


def stuck(monkeypatch, wait=0.1):
    """Time limits of a moment in place of minutes. Gives the event that lets the work in the background end."""
    import threading
    real = ledger_worker_main._bounded
    monkeypatch.setattr(ledger_worker_main, "_bounded", lambda fn, seconds, cap=None: real(fn, min(seconds, wait), None))
    monkeypatch.setattr(jobs, "WAIT_FOR_WORK", wait)
    return threading.Event()


def finish(go):
    import threading
    go.set()
    for t in threading.enumerate():
        if t.name == jobs.WORK_THREAD:
            t.join(10)
    assert jobs.still_at_work(0) is False


@pytest.mark.parametrize("in_time", [False, True])
def test_a_balance_reader_that_ran_out_of_time_keeps_its_uses_open_while_its_work_goes_on(p, monkeypatch, in_time):
    go = stuck(monkeypatch, 0.1 if not in_time else 5.0)

    class Slow(Whole):
        def rows(self, *a):
            self.reader.read_keys()
            if not in_time:
                go.wait(30)                                                      # the read goes on, with the key in hand
            self.reader.read_keys = lambda: self.keys
            return super().rows(*a)
    try:
        code, said = real_reader(p, Slow(p.w))
        if in_time:
            assert code == 0 and open_runs(p, "billing") == open_runs(p, "requests") == {}
            return
        assert code == 2 and said[0]["halted"] == "evidence source timed out"
        held = open_runs(p, "billing")
        assert len(held) == len(open_runs(p, "requests")) == 1 and p.w.k._held_by_runs("billing", V["billing"]) == list(held)
        new = p.save("billing")                                                  # a new key proves itself, and the old version stays on all the same
        finish(go)
        assert real_reader(p, Whole(p.w))[1][-1]["proof"] == "active" and p.w.slot("billing")["active"]["version"] == new
        assert p.w.k.read_switch_off(p.w.keys) == {"versions": []}
        row = p.w.row("keyrun:" + next(iter(held)))
        assert row["state"] == "open" and row["execution"] == RUN["billing"]     # ADMIN can end it with Azure's record
    finally:
        finish(go)


@pytest.mark.parametrize("in_time", [False, True])
def test_a_rendering_job_that_ran_out_of_time_keeps_its_use_open_while_its_work_goes_on(p, monkeypatch, in_time):
    go = stuck(monkeypatch)
    monkeypatch.setattr(jobs, "after_work", lambda client, env, listing=None: None)
    monkeypatch.setattr(jobs, "begin_use", lambda client, purpose, version, key, *, proof, claim=None, real=jobs.begin_use: _as_recorded(real, client, purpose, version, H("r"), proof))

    def work(client, lane, env, may_send, source, read_fal_key, post, out):
        read_fal_key()
        with pytest.raises(ledger_worker_main.PreflightTimeout) if not in_time else __import__("contextlib").nullcontext():
            ledger_worker_main._bounded(lambda: in_time or go.wait(30), 30)
        assert len(open_runs(p, "render")) == 1
        return 0
    monkeypatch.setattr(ledger_worker_main, "_lane_main", work)
    p.w.resume(vault=V["render"])
    try:
        assert ledger_worker_main.main([], env={"LEDGER_LANE": "long-video", "LEDGER_KEY_VERSIONS": "1", "LEDGER_DEPLOYMENT_IMAGE_DIGEST": "sha256:" + H("d"), "LEDGER_DEPLOYMENT_REVISION": "lane--r1",
                                                "AZURE_CLIENT_ID": str(uuid.UUID(int=7)), "STUDIO_FAL_VAULT_NAME": "kv-made-up"}, connect=lambda e: p.client(ROLE_DISPATCH["long-video"]),
                                       source=object(), read_fal_key=lambda: KEY, out=io.StringIO()) == 0
        assert len(open_runs(p, "render")) == (0 if in_time else 1)
    finally:
        finish(go)


def test_the_clip_job_says_it_is_over_only_when_nothing_of_it_is_still_at_work(p, monkeypatch):
    go = stuck(monkeypatch)

    def slow():
        with pytest.raises(ledger_worker_main.PreflightTimeout):
            ledger_worker_main._bounded(lambda: go.wait(30), 30)
    try:
        assert clips(p, [], monkeypatch, work=slow)[0] == 0 and len(open_runs(p, "clip")) == 1
    finally:
        finish(go)
    assert clips(p, [], monkeypatch)[0] == 0 and len(open_runs(p, "clip")) == 1  # the next run closes its own use, and only its own


def test_every_time_limit_of_the_three_jobs_is_the_one_that_is_looked_for():
    """No job may hand a key to a thread that ``still_at_work`` does not know. The one other thread, a name lookup, holds no key."""
    import ast
    from pathlib import Path as File
    root = File(jobs.__file__).parent
    assert jobs.WORK_THREAD == ledger_worker_main.WORK_THREAD
    made = []
    for name in ("ledger_worker_main", "ledger_worker", "ledger_jobs_main", "ledger_collector", "ledger_evidence_source", "ledger_adopter_main", "ledger_adopter", "fal_key_jobs", "studio_vault_credentials",
                 "ledger_client"):
        for node in ast.walk(ast.parse((root / f"{name}.py").read_text())):
            if isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1] in ("Thread", "Timer", "ThreadPoolExecutor", "ProcessPoolExecutor", "start_new_thread"):
                made.append((name, ast.unparse(node)))
    assert [n for n, _ in made] == ["ledger_worker_main", "ledger_worker"] and "name=WORK_THREAD" in made[0][1] and "target=lookup" in made[1][1]


def test_a_use_that_a_late_vault_read_adds_is_closed_too_when_its_work_ends(p, monkeypatch):
    """Fresh look at V11, round 5: the read ran out of time, and its thread wrote the use down a moment later. At the first look
    there was no use yet, so nothing was closed, and the old key could never be switched off without ADMIN."""
    real, plain = ledger_worker_main._bounded, jobs.begin_use
    monkeypatch.setattr(jobs, "begin_use", lambda client, purpose, version, key, *, proof, claim=None: _as_recorded(plain, client, purpose, version, H("r"), proof))

    def work(client, lane, env, may_send, source, read_fal_key, post, out):
        with pytest.raises(ledger_worker_main.PreflightTimeout):
            real(read_fal_key, 0.1)
        return 0
    monkeypatch.setattr(ledger_worker_main, "_lane_main", work)
    p.w.resume(vault=V["render"])

    def slow():
        time.sleep(0.6)
        return KEY
    ledger_worker_main.main([], env={"LEDGER_LANE": "long-video", "LEDGER_KEY_VERSIONS": "1", "LEDGER_DEPLOYMENT_IMAGE_DIGEST": "sha256:" + H("d"), "LEDGER_DEPLOYMENT_REVISION": "lane--r1",
                                      "AZURE_CLIENT_ID": str(uuid.UUID(int=7)), "STUDIO_FAL_VAULT_NAME": "kv-made-up"},
                            connect=lambda e: p.client(ROLE_DISPATCH["long-video"]), source=object(), read_fal_key=slow, out=io.StringIO())
    rows = [r for k, r in p.w.table.rows.items() if k[1].startswith("keyrun:") and r["purpose"] == "render"]
    assert rows and {r["state"] for r in rows} == {"over"} and open_runs(p, "render") == {}


def test_work_that_begins_while_we_wait_for_other_work_is_seen():
    bounded, go = ledger_worker_main._bounded, threading.Event()

    def outer():
        time.sleep(0.3)
        with contextlib.suppress(ledger_worker_main.PreflightTimeout):
            bounded(lambda: go.wait(20), 0.2)                                    # its own work outlives it
    with pytest.raises(ledger_worker_main.PreflightTimeout):
        bounded(outer, 0.1)
    assert jobs.still_at_work(1.5) is True
    go.set()
    assert jobs.still_at_work(5) is False
