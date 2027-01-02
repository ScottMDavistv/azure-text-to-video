"""The Fal keys (R210, R211) together with the lasting Fal record (R246): the real balance reader, writer and client, with both, with
each alone, and with neither. Lane 3's test of the two parts of 5.5 that change the same files. Skipped where R246 is not there yet."""
import io
import json
from datetime import datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace

import pytest

pytest.importorskip("r55_cover", reason="R246 is not in this commit")

import fal_key_jobs as jobs
import ledger_jobs_main
import test_r184_ledger_writer_service as ws
from fal_capacity_ledger import ROLE_ADOPT_LONG, ROLE_API, ROLE_COLLECT, Caller, LedgerRefused, archive_path
from fal_key_service.service import KeyService, KeyVault
from fastapi.testclient import TestClient
from ledger_client import COMMITTED, LedgerClient
from ledger_key_names import ENTRIES, ROLE_KEYS
from r55_cover import Collector, Platform
from test_r184_ledger_client import asgi_transport
from test_r184_capacity_ledger import ACCOUNT, release
from test_r184_protocol_v3 import DEPLOY, H
from test_r55_coverage import history as made
from test_v55_key_service import URL, Secrets
from test_v55_key_versions import FP, JOBS, NEW, RUN, V, World, refused

MODES = [("enforce", "only"), ("enforce", "both"), ("record", "both"), (None, None)]
HELD = {V["render"]: "r", V["billing"]: "1", V["requests"]: "2", V["clip"]: "3", NEW: "new"}      # what the vault holds: version -> the key's ID
assert all(sha256(HELD[V[p]].encode()).hexdigest() == FP[p] for p in FP)


class Both(World):
    """The keys' world, with R246's simulated Fal and the real job. ``coverage``: the writer's setting, ``mode``: the reader's."""

    def __init__(self, patch, coverage, mode, *, started=True, keys=True):
        super().__init__(started=started)
        patch.setenv("CONTAINER_APP_JOB_EXECUTION_NAME", RUN["billing"])      # Azure always names a run; without the name it gets no key
        import jwt.api_jwt
        outer = self
        patch.setenv("CONTAINER_APP_JOB_EXECUTION_NAME", RUN["billing"])          # Azure's own name of this run

        class Time(datetime):
            @classmethod
            def now(cls, tz=None):
                return outer.clock().astimezone(tz) if tz else outer.clock().replace(tzinfo=None)
        patch.setattr(jwt.api_jwt, "datetime", Time)
        jwks = SimpleNamespace(get_signing_key_from_jwt=lambda token: SimpleNamespace(key=ws.KEY.public_key()))
        self.oids = {ROLE_COLLECT: ws.COLLECT_OID, ROLE_API: ws.API_OID, ROLE_ADOPT_LONG: "00000000-0000-4000-8000-00000000ad01", ROLE_KEYS: "00000000-0000-4000-8000-00000000ce01"}
        cfg = ws.WC(tenant=ws.TENANT, audience=ws.AUDIENCE, studio_client_id=ws.STUDIO, owner_oids=[ws.OWNER_OID],
                    role_oids={r: [o] for r, o in self.oids.items() if keys or r != ROLE_KEYS}, more_roles=(ROLE_KEYS,) if keys else ())
        self.ledger.coverage, self.keys_on = coverage, keys
        self.writer = TestClient(ws.create_app(self.ledger, cfg, jwks, key_versions=JOBS if keys else False), headers=ws.ledger_hdr(self))
        self.collector = Caller(ws.COLLECT_OID, ROLE_COLLECT)
        self.platform = Platform(self.clock, self.nano, self.ledger.shapes)
        self.run = Collector(self.platform, self.client, self.clock, patch, mode=mode)
        self.env = {"LEDGER_PROTOCOL": "3", **({"LEDGER_COVERAGE": mode} if mode else {}), **({"LEDGER_KEY_VERSIONS": "1", "FAL_KEY_SERVICE_URL": "https://keys.example"} if keys else {})}
        self.asked, self.said, self.refuses = [], [], set()
        self.secrets = Secrets()
        self.service = KeyService(self.client(ROLE_KEYS), KeyVault(URL, None, client=self.secrets), log=lambda *_, **__: None) if keys else None

    def nano(self):
        return int(self.balance * 10**9) if self.balance < 10**6 else self.balance

    def client(self, role):
        import jwt as pyjwt
        now = int(self.clock().timestamp())
        token = lambda: ws.hdr(role, iat=int(self.clock().timestamp()))["Authorization"][7:] if role in (ROLE_COLLECT, ROLE_API) else pyjwt.encode(      # noqa: E731
            {**pyjwt.decode(ws.hdr(ROLE_COLLECT, iat=now)["Authorization"][7:], options={"verify_signature": False}), "roles": [role], "oid": self.oids[role], "iat": int(self.clock().timestamp()),
             "exp": int(self.clock().timestamp()) + 600, "nbf": int(self.clock().timestamp())}, ws.KEY, algorithm="RS256", headers={"kid": "k"})
        return LedgerClient("http://writer", account=self.ledger.account, environment=self.ledger.env, token=token, transport=asgi_transport(self.writer))

    def minute(self, n=1):
        """Scheduled runs of the real job, the way ``ledger_jobs_main`` starts it. The last one's report lines."""
        for _ in range(n):
            self.clock.step(minutes=1)
            out, reader = io.StringIO(), self.run.source.reader
            call = lambda run_env, connect, out, source, state: ledger_jobs_main.collector_main(                                                  # noqa: E731
                env={k: v for k, v in run_env.items() if k.startswith("LEDGER_")}, connect=connect, source=source, state=state, clock=lambda: self.clock().timestamp(), out=out)
            if not self.keys_on:
                self.code = call(self.env, lambda e: self.client(ROLE_COLLECT), out, self.run.source, self.run.state)
            else:
                plain = {k: v for k, v in vars(self.run.source).items()}, dict(vars(reader))

                def production(env):
                    used = [HELD[env["STUDIO_FAL_COLLECTOR_%s_SECRET_VERSION" % x]] for x in ("BILLING", "REQUESTS")]
                    self.asked.append(used)
                    reader.read_keys = lambda *a, **k: tuple(x + ":secret" for x in used)
                    return {"source": self.run.source, "state": self.run.state}
                try:
                    self.code = jobs.balance_reader_main(self.env, connect=lambda e: self.client(ROLE_COLLECT), production=production, out=out, listing=lambda entry: [],
                                                         run=lambda *, env, connect, out, source, state: call(env, connect, out, source, state), post=self.tidy)
                finally:                                                  # each run is a program of its own: nothing of the last one's wrapping stays
                    for obj, was in zip((self.run.source, reader), plain):
                        for k in set(vars(obj)) - set(was):
                            delattr(obj, k)
                        vars(obj).update({k: was[k] for k in was if callable(was[k])})
            self.said = [json.loads(x) for x in out.getvalue().splitlines()]
        return self.said

    def tidy(self, url):
        self.secrets.held.setdefault((ENTRIES["billing"], V["billing"]), {"enabled": True})
        return 200 if self.service.tidy({}) else 0

    def keys_said(self):
        return next((x for x in self.said if x.get("job") == "fal-keys"), {})

    def whole(self, most=60):
        """Until the record is whole, or at once without one."""
        for _ in range(most):
            if not self.ledger.coverage or self.ledger._coverage_problem(self.acct()) is None:
                return
            self.minute()
        raise AssertionError(self.ledger._coverage_problem(self.acct()))

    def sync(self):
        a = self.acct()
        self.epoch, self.gen = int(a["collectorEpoch"]), int(a["lastObsGeneration"])

    def real_resume(self):
        """ADMIN's Resume with the evidence of a real run of the balance reader."""
        ch = self.challenge("reverify")
        self.ledger.attest_render(self.lane, challenge_id=ch["challengeId"], nonce=ch["nonce"], key_id_fp=H("r"), vault_version=V["render"], deployment=DEPLOY)
        self.minute()
        self.ledger.attest_key_policy(self.collector, challenge_id=ch["challengeId"], nonce=ch["nonce"], found=True, key_list_digest=H("l"), obs_gen=int(self.acct()["lastObsGeneration"]),
                                      team_fp=ACCOUNT, key_id_fp=H("r"), effective=self.effective())
        acct = self.acct()
        values = {"stopVersion": int(acct.get("stopVersion", 0)), "activationId": self.ledger._activation(acct)["RowKey"], "challengeId": ch["challengeId"],
                  "evidenceDigest": self.ledger.challenge_snapshot(acct, ch["challengeId"])["evidenceDigest"]}
        return self.owner("resume", "resume", ["account"], values, challenge_id=ch["challengeId"])


def history(w, n, start):
    return made(SimpleNamespace(fal=w.platform, table=w.table, clock=w.clock), n, start)


@pytest.fixture(params=MODES, ids=lambda m: "-".join(map(str, m)))
def both(request, monkeypatch):
    return Both(monkeypatch, *request.param)


def test_an_ordinary_run_keeps_the_record_and_names_its_keys(both):
    w = both
    history(w, 5, w.clock() + timedelta(seconds=10))
    w.clock.step(hours=3)
    w.minute()
    w.whole()
    w.minute(2)
    assert w.code == 0 and w.asked[-1] == ["1", "2"]
    a = w.acct()
    tick = w.row(f"ev:tick:d-{a['collectorEpoch']}-g{a['lastObsGeneration']}")
    assert {p: u["version"] for p, u in json.loads(tick["keyUses"]).items()} == {"billing": V["billing"], "requests": V["requests"]}
    if w.ledger.coverage:
        assert len(w.ledger._rows("seen:req:")) == 5 and w.ledger._pieces_whole(w.acct())
        receipts = [r for r in w.ledger._rows("covgen:") if (r["epoch"], r["gen"]) == (int(a["collectorEpoch"]), int(a["lastObsGeneration"]))]
        assert len(receipts) == 1 and w.ledger._receipt_digest(receipts[0]) and receipts[0]["claim"] == tick["claim"]      # the added names change no receipt
    for p in ("billing", "requests"):
        got = w.k.read_worked(w.collector, purpose=p)
        assert got["confirmed"] is True and got["workedAt"], (p, got)
    assert w.k._open("billing") == {}


@pytest.mark.parametrize("purpose", ["billing", "requests"])
def test_a_new_read_key_is_proven_and_the_old_one_goes_also_while_history_is_read(both, purpose):
    w = both
    history(w, 30, w.clock() + timedelta(seconds=10))
    w.clock.step(hours=30)                                                       # the record is far behind: the next runs read history
    w.minute()
    w.saved(purpose)
    for _ in range(12):
        w.minute()
        assert w.asked[-1][("billing", "requests").index(purpose)] == "new" and w.acct()["keyFence"] in ("proof", "", "retire")
        if w.slot(purpose)["active"]["version"] == NEW:
            break
    assert w.slot(purpose)["active"]["version"] == NEW and w.keys_said()["proof"] == "active"
    assert w.slot(purpose)["retiring"] is None or w.minute(2) and w.slot(purpose)["retiring"] is None
    assert w.acct()["keyFence"] == ""
    w.whole()
    if w.ledger.coverage:
        assert not w.ledger._held(w.acct()) and len(w.ledger._rows("seen:req:")) == 30


def test_a_key_that_fal_refuses_is_discarded_and_leaves_the_record_incomplete_not_wrong(both):
    w = both
    w.minute(3)
    w.whole()
    w.saved("requests")
    plain = w.platform.__class__.__call__

    def answers(self, method, url, headers, body, timeout):
        if "new" in json.dumps({k: str(v) for k, v in headers.items()}):
            return 401, b"{}"
        return plain(self, method, url, headers, body, timeout)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(w.platform.__class__, "__call__", answers)
        w.minute(2)
        assert w.slot("requests")["candidate"] is None and w.keys_said().get("proof") == "discarded"
    w.minute(4)
    w.whole()
    assert w.slot("requests")["active"]["version"] == V["requests"] and w.acct()["keyFence"] == ""


def test_resume_needs_both_the_end_of_the_key_change_and_the_whole_record(both):
    w = both
    w.minute(3)
    w.whole()
    w.saved("billing")
    w.secrets.held[(ENTRIES["billing"], V["billing"])] = {"enabled": True}
    with pytest.MonkeyPatch.context() as m:                                       # the record is whole, and the key change cannot end yet
        m.setattr(w.k.__class__, "_evidence", lambda *a: "")
        refused("key_change_unfinished", w.real_resume)
    for _ in range(8):
        w.minute()
    w.whole()
    assert w.acct()["keyFence"] == ""
    if w.ledger.coverage == "enforce":                                            # now the other way round
        w.platform.broken.add("tag")
        w.minute(8)
        with pytest.raises(LedgerRefused) as no:
            w.real_resume()
        assert no.value.code != "key_change_unfinished" and w.acct()["dispatchStopped"] is True, no.value.code
        w.platform.broken.clear()
        w.minute(4)
        w.whole()
    w.real_resume()
    assert w.acct()["dispatchStopped"] is False


@pytest.mark.parametrize("coverage, mode", MODES)
def test_the_first_set_up_of_the_keys_page(monkeypatch, coverage, mode):
    w = Both(monkeypatch, coverage, mode, started=False)
    w.keys_on, saved = False, w.env
    w.env = {k: v for k, v in saved.items() if "KEY" not in k}                     # the jobs still run as in 5.4.4
    w.minute(3)
    w.whole()
    w.start()
    w.minute()
    w.keys_on, w.env = True, saved
    w.minute(4)
    w.whole()
    status = {k["purpose"]: k["state"] for k in w.k.read_status(w.api)["keys"]}
    assert w.code == 0 and set(status) == {"render", "billing", "requests", "clip"}


def test_a_paid_shot_is_sent_billed_and_saved_with_the_names_of_its_keys(both):
    w = both
    w.minute(3)
    w.whole()
    w.real_resume()
    w.minute()
    w.approve("a1", w.shots(1))
    worker, item = w.worker(), "item:a1:000"
    i, sent = w.send(worker, item, vault=V["render"])
    assert sent["state"] == "sending"
    rid = w.platform.request(w.clock(), endpoint=w.row(item)["endpoint"])
    w.result(worker, i["attempt"], rid)
    w.platform.bill(rid, w.clock() + timedelta(minutes=2), nano=1_500_000_000, tag=w.row(i["attempt"])["tagToken"])
    w.minute(6)                                                                   # the real job sees the request and its bill, and says so
    w.sync()
    w.ledger.record_provider_terminal(w.settle, attempt_key=i["attempt"], request_id=rid, status="COMPLETED", evidence_key=w.terminal(rid))
    release(w, rid)
    assert w.ledger.finalize_item(w.settle, item_key=item) == {"state": "final"}
    bind = w.ledger.read_bind(w.adopter, item_key=item)
    args = {"bind_id": bind["bindId"], "blob_key": archive_path("p1", "a1", 1, bind["bindId"]), "blob_etag": "x", "size_bytes": 9, "sha256": H("a")}
    clip = w.client(ROLE_ADOPT_LONG)
    o = clip.command("key_use_begin", {"purpose": "clip", "version": V["clip"], "key_id_fp": FP["clip"], "proof": False, "execution": RUN["clip"]})
    assert o.kind == COMMITTED, o.code
    named = jobs.clip_client(clip, o.result["useId"])
    for _ in range(2):                                                            # a lost answer, asked again
        got = named.command("record_archive", args)
        assert got.kind == COMMITTED, got.code
    saved = w.row("archive:" + item)
    assert (saved["keyUse"], saved["keyVersion"], saved["keyIdFp"]) == (o.result["useId"], V["clip"], FP["clip"])
    assert clip.command("key_use_end", {"use_ids": [o.result["useId"]]}).kind == COMMITTED
    w.minute(4)
    w.whole()
    assert w.k.read_worked(w.lane, purpose="render")["workedAt"] and w.k.read_worked(w.adopter, purpose="clip")["workedAt"]
    if w.ledger.coverage:
        assert all([r["rid"] for r in w.ledger._rows(f"seen:{f}:")] == [rid] for f in ("req", "bill", "tag"))


@pytest.mark.parametrize("coverage, mode", MODES)
def test_without_the_keys_nothing_of_them_is_written(monkeypatch, coverage, mode):
    w = Both(monkeypatch, coverage, mode, keys=False)
    w.ledger._key_stamp = None
    before = {k for k in w.table.rows if k[1].startswith("key")}
    w.minute(4)
    w.whole()
    assert {k for k in w.table.rows if k[1].startswith("key")} == before
    assert not any("keyUses" in r for r in w.ledger._rows("ev:") if r["RowKey"].startswith(("ev:tick", "ev:obs", "ev:recon")) and int(r.get("epoch", 0)) == int(w.acct()["collectorEpoch"]))
