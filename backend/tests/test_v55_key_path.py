"""R205 to R212 together: a pasted key goes the whole way through the real writer over HTTP, the real client, the key
service and the three jobs' own entry points. Only Microsoft's signature, the vault and Fal are stand-ins."""
import io
import json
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
from fal_capacity_ledger import (ROLE_ADOPT_LONG, ROLE_API, ROLE_COLLECT, ROLE_DISPATCH, ROLE_SETTLE, confirm_hash)
from fal_key_service.service import KeyService, KeyVault
from ledger_client import COMMITTED, REFUSED, LedgerClient
from ledger_key_names import ENTRIES, KEY_COMMANDS, KEY_READS, ROLE_KEYS
from ledger_key_writer import switched_on
from ledger_writer_service import WriterConfig, create_app
from test_r184_protocol_v3 import H
from test_v55_key_service import KEY, FP, URL, Secrets, packet
from test_v55_key_versions import OWNER, V, World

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
        self.w = w = World()
        w.ledger.bind_sends = False                                          # only the writer's own switch turns it on
        w.clock.t = datetime.now(timezone.utc).replace(microsecond=0)        # tokens are checked against the real clock
        w.new_epoch()
        jwks = MagicMock()
        jwks.get_signing_key_from_jwt.return_value = MagicMock(key=SIGN.public_key())
        entry = {"account": base.ACCOUNT, "environment": base.ENV, "audience": "api://" + APP, "identity": str(uuid.UUID(int=30)),
                 "storageAccount": "stledger", "table": "LvLedgerS522", "synthetic": False}
        roles = {r: [str(uuid.UUID(int=n))] for r, n in WHO.items() if on or r != ROLE_KEYS}
        cfg = WriterConfig(tenant=TENANT, audience="api://" + APP, studio_client_id=STUDIO, owner_oids=[OWNER], role_oids=roles,
                           account=base.ACCOUNT, environment=base.ENV, inventory=[entry], more_roles=(ROLE_KEYS,) if on else ())
        self.http = TestClient(create_app(w.ledger, cfg, jwks, key_versions=on))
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
        sign_in = {"auth_time": int(time.time()), "amr": ["pwd", "mfa"], **claims}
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
def _as_recorded(real, client, purpose, version, fp, proof):
    o = client.command("key_use_begin", {"purpose": purpose, "version": version, "key_id_fp": fp, "proof": proof})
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
        p.monkeypatch.setattr(jobs, "begin_use", lambda client, purpose, version, key, *, proof: _as_recorded(real, client, purpose, version, held[version], proof))
    if source.ok and source.read == "read" and not said:
        source.publish = p.w.full_run

    def run(*, env, connect, out, source, state):
        used.update(env)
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
    p.discard("render", new)
    assert lane(p) == (0, {"lane": "long-video", "idle": "no key in use", "unclear": "looked"}, False)


# ---------------------------------------------------------------- the clip-saving job
def clips(p, shots, monkeypatch, key=None, work=lambda: None):
    monkeypatch.setattr(ledger_adopter_main, "validate_settings", lambda env: None)
    monkeypatch.setattr(ledger_adopter_main, "tick", lambda *a, **k: work() or (0, {"approval": "a1", "shots": shots} if shots else {"idle": True}))
    monkeypatch.setattr(jobs, "after_work", lambda client, env, listing=None: None)
    seen, out = {}, io.StringIO()

    def deps(env):
        seen.update(env)
        slot = p.w.slot("clip")
        kid = key or next(part["keyIdFp"] for part in slot.values() if part and part["version"] == env["STUDIO_FAL_ADOPTER_SECRET_VERSION"])
        return {"fal": SimpleNamespace(client=SimpleNamespace(api_key=kid)), "container": None, "load": None, "validate": None}
    monkeypatch.setattr(ledger_adopter_main, "_production", deps)
    if key is None:                                                           # the vault's key is the recorded one
        real = jobs.begin_use
        monkeypatch.setattr(jobs, "begin_use", lambda client, purpose, version, fp, *, proof: _as_recorded(real, client, purpose, version, fp, proof))
    code = ledger_adopter_main.main([], env={"LEDGER_KEY_VERSIONS": "1"}, connect=lambda e: p.client(ROLE_ADOPT_LONG), out=out)
    return code, seen.get("STUDIO_FAL_ADOPTER_SECRET_VERSION"), json.loads(out.getvalue()).get("falKeys")


def test_the_first_saved_clip_proves_the_clip_key(p, monkeypatch):
    new = p.save("clip")
    for quiet in ([], [{"state": "running", "detail": "provider_running"}], [{"state": "held", "detail": "provider_failed"}]):
        assert clips(p, quiet, monkeypatch) == (0, new, {})
    p.w.resume(vault=V["render"])                                            # clips are saved while a video is being built
    saved = [{"position": 1, "state": "archived", "detail": "recorded"}]
    assert clips(p, saved, monkeypatch) == (0, new, {"proof": "candidate"})  # said, but the ledger has no such clip
    assert clips(p, saved, monkeypatch, work=lambda: p.w.archived("item:a1:000") and None) == (0, new, {"proof": "active"})
    assert clips(p, [], monkeypatch)[1] == new                               # in use at once, also while a video is being built
    assert p.w.slot("clip")["active"]["version"] == new and p.w.k.read_switch_off(p.w.keys) == {"versions": []}


def test_two_clips_that_cannot_be_read_bring_the_old_clip_key_back(p, monkeypatch):
    p.save("clip")
    bad = [{"state": "held", "detail": "adopter_unverified"}]
    assert clips(p, bad, monkeypatch)[2] == {"proof": "candidate"} and clips(p, bad, monkeypatch)[2] == {"proof": "discarded"}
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
