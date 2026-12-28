"""R184 step 3h: the deployed programs - identity, the lane worker runner (including recovery under
a new execution), the settlement and collector jobs. Offline: the writer is the real ASGI app over
the in-memory ledger; Fal is a recording fake; Key Vault is a stub. No Azure, no Entra, no Fal."""

import hashlib
import io
import json
import time as _time

import pytest
from azure.core.credentials import AccessToken

import test_r184_capacity_ledger as base
from test_r184_ledger_client import FAL_KEY, Clock, FakeFal, asgi_transport, make_client
from test_r184_ledger_writer_service import (  # noqa: F401  (svc is a fixture)
    AUDIENCE, WRITER_ID_A, approve, hdr, inventory, svc,
)
from ledger_inventory import validate_inventory
from fal_capacity_ledger import ROLE_COLLECT, ROLE_DISPATCH, ROLE_SETTLE
import ledger_client as lc
import ledger_identity
from ledger_identity import LedgerConfigError, LedgerSettings, TokenSource
import ledger_collector
import ledger_jobs_main
import ledger_worker_main
from ledger_worker_main import PayloadSource, run_lane

LONG = ROLE_DISPATCH["long-video"]
MI = "00000000-0000-0000-0000-0000000000aa"


class DictSource(PayloadSource):
    def __init__(self, items):
        self.items = items                                    # item_key -> bytes

    def pending(self, lane):
        return sorted(self.items)

    def payload(self, item_key):
        data = self.items[item_key]
        return data, hashlib.sha256(data).hexdigest()


def _source(n):
    return DictSource({f"item:a1:{i:03d}": base.P(i) for i in range(n)})


DIGEST = validate_inventory(inventory())


def _env(w, digest=None, **over):
    env = {"LEDGER_WRITER_URL": "https://writer.internal", "LEDGER_WRITER_AUDIENCE": AUDIENCE,
           "LEDGER_ACCOUNT_FP": w.ledger.account, "LEDGER_ENVIRONMENT": w.ledger.env,
           "LEDGER_INVENTORY_DIGEST": digest or DIGEST, "LEDGER_INVENTORY_JSON": json.dumps(inventory()),
           "AZURE_CLIENT_ID": MI, "LEDGER_LANE": "long-video"}
    env.update(over)
    return {k: v for k, v in env.items() if v is not None}


class RoleCredential:
    """Stands in for ManagedIdentityCredential: mints the role's test token for the writer scope."""

    def __init__(self, role, expires_in=3600):
        self.role, self.expires_in, self.scopes = role, expires_in, []

    def get_token(self, *scopes, **kw):
        self.scopes.append(scopes)
        return AccessToken(hdr(self.role)["Authorization"][7:], int(_time.time()) + self.expires_in)


def _posts_for(fal, item_payload):
    return [c for c in fal.calls if c["body"] == item_payload]


# ============================================================================ identity
@pytest.mark.parametrize("over", [
    {"FAL_KEY": "x"}, {"FAL_BILLING_KEY": "x"},
    {"LEDGER_WRITER_URL": "http://writer.internal"}, {"LEDGER_WRITER_URL": "https://writer.internal/v1"},
    {"LEDGER_WRITER_URL": "https://u:p@writer.internal"}, {"LEDGER_WRITER_URL": None},
    {"LEDGER_WRITER_AUDIENCE": "https://graph.microsoft.com"}, {"LEDGER_WRITER_AUDIENCE": "api://not-a-guid"},
    {"LEDGER_INVENTORY_DIGEST": "abc"}, {"AZURE_CLIENT_ID": "not-a-guid"}, {"AZURE_CLIENT_ID": None},
    {"LEDGER_ACCOUNT_FP": ""}, {"LEDGER_ENVIRONMENT": None},
])
def test_settings_refuse_anything_unpinned(svc, over):
    w, _ = svc
    with pytest.raises(LedgerConfigError):
        LedgerSettings(_env(w, **over))


def test_tokens_come_only_from_the_programs_identity_for_its_writer_and_are_reused():
    now = [1000.0]

    class Cred:
        scopes = []

        def get_token(self, *scopes, **kw):
            self.scopes.append(scopes)
            return AccessToken("tok-%d" % len(self.scopes), int(now[0]) + 3600)
    cred = Cred()
    src = TokenSource(cred, AUDIENCE, clock=lambda: now[0])
    t1 = src()
    t2 = src()
    assert t1 == t2 and cred.scopes == [(AUDIENCE + "/.default",)]          # reused, exact scope
    now[0] += 3600 - 200                                                     # inside the refresh margin
    assert src() == "tok-2" and len(cred.scopes) == 2

    class Short(Cred):
        def get_token(self, *scopes, **kw):
            return AccessToken("short", int(now[0]) + 60)                    # expires inside the margin
    with pytest.raises(RuntimeError):
        TokenSource(Short(), AUDIENCE, clock=lambda: now[0])()


def test_a_token_failure_is_a_preflight_outcome_and_nothing_is_sent(svc):
    w, client = svc
    sent = []

    class Broken:
        def get_token(self, *a, **k):
            raise RuntimeError("IMDS down")
    c = lc.LedgerClient("https://writer.internal", account=w.ledger.account, environment=w.ledger.env,
                        token=TokenSource(Broken(), AUDIENCE),
                        transport=lambda *a: sent.append(a) or (200, b'{"result":null}'))
    o = c.command("stop")
    assert o.kind == lc.UNAVAILABLE and o.code == "token_unavailable" and sent == []


def _health(client, body):
    """A transport whose /healthz returns ``body``; everything else goes to the real writer."""
    real = asgi_transport(client)

    def send(method, url, headers, payload, timeout):
        if url.endswith("/healthz"):
            return 200, body
        return real(method, url, headers, payload, timeout)
    return send


def test_connect_requires_the_expected_protocol_and_inventory(svc):
    w, client = svc
    assert client.get("/healthz").json()["inventory"] == DIGEST
    good = ledger_identity.connect(_env(w), credential=RoleCredential(ROLE_SETTLE), transport=asgi_transport(client))
    assert good.read("account").kind == lc.COMMITTED
    for body in (b'{"ok":true,"protocol":2,"inventory":"%s"}' % ("f" * 64).encode(),      # another inventory
                 b'{"ok":true,"protocol":true,"inventory":"%s"}' % DIGEST.encode(),       # step-3h2: protocol true
                 b'{"ok":true,"protocol":2.0,"inventory":"%s"}' % DIGEST.encode(),        # not the integer 2
                 b'{"ok":true,"protocol":1,"inventory":"%s"}' % DIGEST.encode(),          # protocol v1
                 b'{"ok":true,"protocol":1,"protocol":2,"inventory":"%s"}' % DIGEST.encode(),  # duplicate field
                 b'{"ok":true,"protocol":2,"inventory":"%s","x":1}' % DIGEST.encode(),    # extra field
                 b'{"ok":1,"protocol":2,"inventory":"%s"}' % DIGEST.encode(),             # ok not true
                 b'[]', b'not json'):
        with pytest.raises(LedgerConfigError):
            ledger_identity.connect(_env(w), credential=RoleCredential(ROLE_SETTLE), transport=_health(client, body))


@pytest.mark.parametrize("over", [
    {"LEDGER_INVENTORY_JSON": None}, {"LEDGER_INVENTORY_JSON": "[]"}, {"LEDGER_INVENTORY_JSON": "not json"},
    {"LEDGER_INVENTORY_DIGEST": "f" * 64},                                     # the document is not that digest
    {"LEDGER_WRITER_AUDIENCE": "api://" + str(__import__("uuid").UUID(int=99))},   # not this entry's audience
    {"LEDGER_ACCOUNT_FP": "acct-unknown"},                                    # no entry for this account
    {"AZURE_CLIENT_ID": WRITER_ID_A},                                         # the writer's own identity
])
def test_settings_require_this_writers_own_inventory_entry(svc, over):
    w, _ = svc
    with pytest.raises(LedgerConfigError):
        LedgerSettings(_env(w, **over))


def test_settings_refuse_an_inventory_with_duplicate_keys(svc):
    w, _ = svc
    raw = json.dumps(inventory())
    dup = raw.replace('"synthetic": false', '"synthetic": false, "synthetic": false', 1)
    with pytest.raises(LedgerConfigError):
        LedgerSettings(_env(w, LEDGER_INVENTORY_JSON=dup))


MI_ENV = {"IDENTITY_ENDPOINT": "http://localhost:42356/msi/token", "IDENTITY_HEADER": "hdr"}


def _clean_identity_env(monkeypatch, **extra):
    for name in ledger_identity.WORKLOAD_IDENTITY_ENV + ledger_identity.LEGACY_MSI_ENV + (
            "IDENTITY_ENDPOINT", "IDENTITY_HEADER", "AZURE_TENANT_ID", "AZURE_CLIENT_ID"):
        monkeypatch.delenv(name, raising=False)
    for k, v in {**MI_ENV, **extra}.items():
        if v is not None:
            monkeypatch.setenv(k, v)


def test_the_production_credential_is_the_programs_own_managed_identity(monkeypatch):
    """The real SDK, constructed (no token request): the platform endpoint backend, this program's
    client ID, no retries, workload identity excluded."""
    _clean_identity_env(monkeypatch)
    cred = ledger_identity.managed_identity_credential(MI)
    assert type(cred._credential).__name__ == "AppServiceCredential"
    import azure.identity
    seen = {}

    class Fake:
        def __init__(self, **kw):
            seen.update(kw)
            self._credential = type("AppServiceCredential", (), {})()
    monkeypatch.setattr(azure.identity, "ManagedIdentityCredential", Fake)
    ledger_identity.managed_identity_credential(MI)
    assert seen["client_id"] == MI and seen["retry_total"] == 0 and seen["_exclude_workload_identity_credential"] is True


@pytest.mark.parametrize("extra", [
    {"AZURE_FEDERATED_TOKEN_FILE": "/var/run/token", "AZURE_TENANT_ID": "t"},   # workload identity
    {"AZURE_CLIENT_SECRET": "s"}, {"IDENTITY_SERVER_THUMBPRINT": "x"}, {"MSI_ENDPOINT": "http://x"},
    {"MSI_ENDPOINT": "http://x", "MSI_SECRET": "s"},                              # alias elsewhere
    {"MSI_ENDPOINT": "http://localhost:42356/msi/token"},                          # alias without its secret
    {"MSI_SECRET": "s"},                                                           # secret without the alias
    {"MSI_ENDPOINT": "http://localhost:42357/msi/token", "MSI_SECRET": "s"},      # a different local port
    {"MSI_ENDPOINT": "http://127.0.0.1:42356/msi/token", "MSI_SECRET": "s"},      # not the identical endpoint
    {"IMDS_ENDPOINT": "http://169.254.169.254"},
    {"IDENTITY_ENDPOINT": None}, {"IDENTITY_HEADER": None},
    {"IDENTITY_ENDPOINT": "http://169.254.169.254/metadata/identity"},            # not the loopback endpoint
    {"IDENTITY_ENDPOINT": "https://localhost:42356/msi/token"},
])
def test_only_the_platform_managed_identity_backend_is_accepted(monkeypatch, extra):
    _clean_identity_env(monkeypatch, **extra)
    with pytest.raises(LedgerConfigError):
        ledger_identity.managed_identity_credential(MI)


def test_the_sdks_chosen_backend_is_checked(monkeypatch):
    _clean_identity_env(monkeypatch)
    import azure.identity

    class Workload:
        def __init__(self, **kw):
            self._credential = type("WorkloadIdentityCredential", (), {})()
    monkeypatch.setattr(azure.identity, "ManagedIdentityCredential", Workload)
    with pytest.raises(LedgerConfigError):
        ledger_identity.managed_identity_credential(MI)


# ============================================================================ lane worker
def test_a_lane_run_sends_each_admitted_shot_once_and_releases_the_lane(svc):
    w, client = svc
    approve(w, client, n=2)
    worker, fal = make_client(w, client, LONG), FakeFal()
    keys = []

    def read_key():
        keys.append(1)
        return FAL_KEY
    report = run_lane(worker, "long-video", _source(2), read_fal_key=read_key, post=fal, clock=Clock())
    assert [s["outcome"] for s in report["shots"]] == ["sent", "sent"]
    assert [s["bound"] for s in report["shots"]] == ["bound", "rejected"]   # FakeFal reuses one request id
    assert report["lane_released"] is True and report["stopped_because"] is None
    assert len(fal.calls) == 2 and len(keys) == 2
    text = json.dumps(report)
    assert FAL_KEY not in text and "nonce" not in text and "executionId" not in text


def test_a_new_execution_recovers_an_unsent_attempt_left_by_a_crashed_run(svc):
    """The step-3b note: an earlier execution created an intent and crashed before sending. After its
    lease ends, the next run aborts the stale attempt (confirmed by read-back) and sends the shot
    exactly once."""
    w, client = svc
    approve(w, client)
    crashed = make_client(w, client, LONG)
    ex1 = crashed.command("acquire_lane_lock", {"lane": "long-video"}).result["executionId"]
    stale = crashed.command("create_intent", {"item_key": "item:a1:000"}, execution_id=ex1).result["attempt"]
    w.clock.step(minutes=11)                                               # ex1's lease ends
    w.observe(20)                                                          # a fresh balance reading
    fal = FakeFal()
    report = run_lane(make_client(w, client, LONG), "long-video", _source(1),
                      read_fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert [s["outcome"] for s in report["shots"]] == ["sent"]
    assert len(fal.calls) == 1
    assert w.ledger._get(stale)["state"] == "aborted_unsent"
    states = sorted(a["state"] for a in w.ledger._rows("attempt:"))
    assert states == ["aborted_unsent", "submitted"]


def test_a_shot_left_in_sending_by_a_crashed_run_is_never_resent(svc):
    """An earlier execution reached sending and crashed. The lane stays in flight until settlement
    expires the attempt; afterwards the shot is not admitted for sending. No POST, ever."""
    w, client = svc
    approve(w, client)
    crashed = make_client(w, client, LONG)
    ex1 = crashed.command("acquire_lane_lock", {"lane": "long-video"}).result["executionId"]
    i = crashed.command("create_intent", {"item_key": "item:a1:000"}, execution_id=ex1).result
    import base64
    assert crashed.command("mark_sending", {"attempt_key": i["attempt"], "command_id": i["sendCommandId"],
                                            "payload_b64": base64.b64encode(base.P(0)).decode()},
                           execution_id=ex1).committed
    w.clock.step(minutes=11)
    fal = FakeFal()
    report = run_lane(make_client(w, client, LONG), "long-video", _source(1),
                      read_fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert report["stopped_because"] == "lane_lane_inflight" and fal.calls == []
    from ledger_settlement import settlement_tick
    assert settlement_tick(make_client(w, client, ROLE_SETTLE).settlement_call())["expired"] == {i["attempt"]: "expired"}
    report = run_lane(make_client(w, client, LONG), "long-video", _source(1),
                      read_fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert report["shots"] == [] and fal.calls == []        # step 3j: sent=True, so not in the work list
    assert w.ledger._get("item:a1:000")["sent"] is True


def test_a_payload_that_does_not_match_its_digest_never_reaches_the_ledger(svc):
    w, client = svc
    approve(w, client)

    class Bad(DictSource):
        def payload(self, item_key):
            return b'{"tampered":true}', hashlib.sha256(base.P(0)).hexdigest()
    fal = FakeFal()
    report = run_lane(make_client(w, client, LONG), "long-video", Bad({"item:a1:000": b""}),
                      read_fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert report["shots"] == [{"item": "item:a1:000", "outcome": "skipped", "detail": "payload digest mismatch"}]
    assert fal.calls == [] and list(w.ledger._rows("attempt:")) == []      # no intent was created


def test_an_unreadable_fal_key_stops_the_run_before_any_intent(svc):
    w, client = svc
    approve(w, client, n=2)

    def no_key():
        raise RuntimeError("vault")
    fal = FakeFal()
    report = run_lane(make_client(w, client, LONG), "long-video", _source(2), read_fal_key=no_key,
                      post=fal, clock=Clock())
    assert report["stopped_because"] == "fal_key_unavailable" and report["shots"] == []
    assert fal.calls == [] and list(w.ledger._rows("attempt:")) == [] and report["lane_released"] is True


def test_the_key_is_read_before_the_send_window_opens(svc):
    """A slow Key Vault read costs the shot nothing: the 20 s window opens at mark_sending, after it."""
    w, client = svc
    approve(w, client)
    clock = Clock()

    def slow_key():
        clock.t += 30                                                      # longer than the whole TTL
        return FAL_KEY
    fal = FakeFal()
    report = run_lane(make_client(w, client, LONG), "long-video", _source(1), read_fal_key=slow_key,
                      post=fal, clock=clock)
    assert [s["outcome"] for s in report["shots"]] == ["sent"] and len(fal.calls) == 1


def test_a_dispatch_stop_ends_the_run_without_sending(svc):
    w, client = svc
    approve(w, client, n=2)
    w.ledger.stop(w.api)
    fal = FakeFal()
    report = run_lane(make_client(w, client, LONG), "long-video", _source(2),
                      read_fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert fal.calls == [] and report["stopped_because"] == "dispatch_stopped"
    assert report["shots"] == [{"item": "item:a1:000", "outcome": "no_intent", "recorded": None, "bound": None,
                                "detail": "stopped"}]                       # the second shot was not tried


def test_no_new_shot_starts_when_the_lease_runs_low(svc):
    w, client = svc
    approve(w, client, n=3)
    clock = Clock()

    class SlowFal(FakeFal):
        def __call__(self, url, headers, body, deadline):
            out = super().__call__(url, headers, body, deadline)
            clock.t += 250                                                 # each shot takes 250 s
            return out
    fal = SlowFal()
    report = run_lane(make_client(w, client, LONG), "long-video", _source(3),
                      read_fal_key=lambda: FAL_KEY, post=fal, clock=clock)
    assert report["stopped_because"] == "lease_low" and len(fal.calls) == 2


def test_worker_main_refuses_bad_settings_and_an_unexpected_writer(svc):
    w, client = svc
    out = io.StringIO()
    assert ledger_worker_main.main(env=_env(w, LEDGER_LANE="nope"), out=out) == 3
    assert ledger_worker_main.main(env=_env(w, FAL_KEY="x"), out=out) == 3

    def connect(env):
        return ledger_identity.connect(env, credential=RoleCredential(LONG), transport=asgi_transport(client))
    assert ledger_worker_main.main(env=_env(w, "f" * 64), connect=connect, out=out) == 3   # inventory document
    bad = b'{"ok":true,"protocol":true,"inventory":"%s"}' % DIGEST.encode()

    def bad_connect(env):
        return ledger_identity.connect(env, credential=RoleCredential(LONG), transport=_health(client, bad))
    assert ledger_worker_main.main(env=_env(w), connect=bad_connect, out=out) == 4
    assert FAL_KEY not in out.getvalue()


def test_worker_main_end_to_end(svc):
    w, client = svc
    approve(w, client)
    digest = client.get("/healthz").json()["inventory"]
    out, fal = io.StringIO(), FakeFal()

    def connect(env):
        return ledger_identity.connect(env, credential=RoleCredential(LONG), transport=asgi_transport(client))
    rc = ledger_worker_main.main(env=_env(w, digest), connect=connect, source=_source(1),
                                 read_fal_key=lambda: FAL_KEY, post=fal, out=out)
    report = json.loads(out.getvalue())
    assert rc == 0 and report["counts"] == {"sent": 1, "not_sent": 0, "unknown": 0} and len(fal.calls) == 1


def test_table_payload_source_reads_only_its_lane_by_key():
    import base64
    from ledger_worker_main import TablePayloadSource

    class Table:
        def __init__(self):
            self.rows = {("long-video", "item:a1:000"): {"RowKey": "item:a1:000",
                                                         "payloadB64": base64.b64encode(b"x").decode(),
                                                         "digest": hashlib.sha256(b"x").hexdigest()}}

        def query_entities(self, *a, **k):
            raise AssertionError("step 3j: the payload table is never scanned")

        def get_entity(self, partition_key, row_key):
            return self.rows[(partition_key, row_key)]
    src = TablePayloadSource(Table(), "long-video")
    assert not hasattr(src, "pending")
    assert src.payload("item:a1:000") == (b"x", hashlib.sha256(b"x").hexdigest())
    with pytest.raises(ledger_worker_main.PayloadUnavailable):
        src.payload("item:a1:999")
    with pytest.raises(ValueError):
        TablePayloadSource(Table(), "elsewhere")


# ============================================================================ jobs
def test_settlement_job_runs_one_tick(svc):
    w, client = svc
    digest = client.get("/healthz").json()["inventory"]
    out = io.StringIO()

    def connect(env):
        return ledger_identity.connect(env, credential=RoleCredential(ROLE_SETTLE), transport=asgi_transport(client))
    assert ledger_jobs_main.settlement_main(env=_env(w, digest), connect=connect, out=out) == 0
    assert json.loads(out.getvalue())["report"] == {"expired": {}, "releases": {},
                                                    "v3": {"terminal": {}, "finalized": {}, "recovery": {},
                                                           "fence": {"released": False}}}


def test_settlement_job_halts_with_exit_2(svc):
    w, client = svc
    digest = client.get("/healthz").json()["inventory"]
    out = io.StringIO()

    def connect(env):                                   # a collector identity: every Settle command is 403
        return ledger_identity.connect(env, credential=RoleCredential(ROLE_COLLECT), transport=asgi_transport(client))
    assert ledger_jobs_main.settlement_main(env=_env(w, digest), connect=connect, out=out) == 2


class MemState(ledger_jobs_main.CollectorState):
    """The collector's state row, in memory, with the same ETag rule as TableCollectorState. A
    shared ``store`` dict survives a "restart" (new objects over the same store)."""

    def __init__(self, store=None):
        self.store = {} if store is None else store

    def load(self):
        if "row" not in self.store:
            return None, None
        return dict(self.store["row"]), self.store["etag"]

    def save(self, state, etag):
        if self.store.get("etag") != etag:
            raise ledger_jobs_main.StateConflict("etag")
        self.store["row"], self.store["etag"] = dict(state), (etag or 0) + 1
        return self.store["etag"]


class Rows(ledger_jobs_main.EvidenceSource):
    def __init__(self, rows):
        self._rows, self.calls = rows, []

    def rows(self, epoch, next_generation):
        self.calls.append((epoch, next_generation))
        return self._rows


class ObsSource(ledger_jobs_main.EvidenceSource):
    """One balance observation per tick, built for the epoch and generation it is given."""

    def __init__(self, w, balance_usd=20):
        self.w, self.balance, self.calls = w, balance_usd, []

    def rows(self, epoch, next_generation):
        self.calls.append((epoch, next_generation))
        return [{"kind": "obs", "key": f"e{epoch:010d}-g{next_generation:012d}", "gen": next_generation,
                 "ok": True, "accountFp": base.ACCOUNT, "env": base.ENV, "currency": "USD",
                 "balanceNano": str(int(self.balance * base.USD)), "receivedAt": self.w.clock().isoformat(),
                 "prices": "{}"}]


def _collector(client, transport=None):
    def connect(env):
        return ledger_identity.connect(env, credential=RoleCredential(ROLE_COLLECT),
                                       transport=transport or asgi_transport(client))
    return connect


def _tick(w, client, source, state, transport=None):
    out = io.StringIO()
    rc = ledger_jobs_main.collector_main(env=_env(w), connect=_collector(client, transport), source=source,
                                         state=state, out=out)
    return rc, json.loads(out.getvalue())


def _core(state):
    return {k: state.store["row"][k] for k in ("epoch", "nextGen", "inFlight")}


def _ledger_epoch(w):
    return int(w.ledger.account_row()["collectorEpoch"])


def test_collector_job_requires_an_evidence_source_and_its_state():
    out = io.StringIO()
    assert ledger_jobs_main.collector_main(env={}, out=out) == 5
    assert "evidence source not configured" in out.getvalue()
    out = io.StringIO()
    assert ledger_jobs_main.collector_main(env={}, source=Rows([]), out=out) == 5
    assert "collector state not configured" in out.getvalue()


def test_collector_job_publishes_and_halts_on_a_fault(svc):
    w, client = svc
    rows = [base._bill_row(f"req-J{i}", f"req-J{i}:1", 1000) for i in range(25)]
    state = MemState()
    rc, report = _tick(w, client, Rows(rows), state)
    assert rc == 0 and report == {"job": "collector", "rows": 25, "recorded": 25, "epoch_rolled": "first_run",
                                  "claim_release": "released"}
    bad = [{**rows[0], "cost_estimate_nano_usd": 2000}]
    rc, report = _tick(w, client, Rows(bad), state)
    assert rc == 2 and report["faults"] and report["next_owner"] == "rolls_epoch"
    assert state.store["row"]["inFlight"] is True


def test_the_collector_keeps_its_epoch_across_ticks_and_the_baseline_history_builds(svc):
    """Step-3h2 Medium: one sample a minute under ONE writer-issued epoch accumulates the same-epoch
    balance history the baseline corroboration needs (a reading and an equal one >= 5 min earlier)."""
    w, client = svc
    state, source = MemState(), ObsSource(w)
    rc, report = _tick(w, client, source, state)
    assert rc == 0 and report["epoch_rolled"] == "first_run"
    epoch = state.store["row"]["epoch"]
    assert _ledger_epoch(w) == epoch
    for _ in range(6):
        w.clock.step(minutes=1)
        rc, report = _tick(w, client, source, state)
        assert rc == 0 and report["epoch_rolled"] is None and report["recorded"] == 1
    assert _ledger_epoch(w) == epoch                                     # never reset by a normal tick
    assert source.calls == [(epoch, g) for g in range(1, 8)]             # the source is given the epoch
    assert _core(state) == {"epoch": epoch, "nextGen": 8, "inFlight": False}
    assert state.store["row"]["owner"] == ""                             # every tick released its claim
    cur, _ = w.ledger._state(w.ledger.account_row())
    assert int(cur["lastObsGeneration"]) == 7 and cur.get("obsGap") is not True
    assert w.ledger._quiet_pair(cur) == str(20 * base.USD)               # corroborated under one epoch


def test_a_restarted_collector_continues_the_same_epoch(svc):
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0
    epoch = _ledger_epoch(w)
    w.clock.step(minutes=1)
    rc, report = _tick(w, client, ObsSource(w), MemState(store))       # new process, same state row
    assert rc == 0 and report["epoch_rolled"] is None and _ledger_epoch(w) == epoch
    assert store["row"]["nextGen"] == 3


def test_an_unconfirmed_publish_rolls_the_epoch_on_the_next_tick_never_reuses_the_generation(svc):
    """A publish whose outcome is unknown may already be recorded; reusing its generation with a new
    reading would be conflicting evidence (a fault that latches both stops). The next tick rolls."""
    w, client = svc
    state = MemState()
    assert _tick(w, client, ObsSource(w), state)[0] == 0
    epoch = _ledger_epoch(w)
    real = asgi_transport(client)

    def lost(method, url, headers, body, timeout):                     # committed, reply lost
        status, raw = real(method, url, headers, body, timeout)
        return (504, b"gateway") if url.endswith("/publish_evidence") else (status, raw)
    w.clock.step(minutes=1)
    rc, report = _tick(w, client, ObsSource(w, balance_usd=19), state, transport=lost)
    assert rc == 2 and report["code"] == "unconfirmed" and state.store["row"]["inFlight"] is True
    w.clock.step(minutes=1)
    rc, report = _tick(w, client, ObsSource(w, balance_usd=18), state)
    assert rc == 0 and report["epoch_rolled"] == "abandoned_publish"
    assert _ledger_epoch(w) == epoch + 1 and _core(state) == {"epoch": epoch + 1, "nextGen": 2, "inFlight": False}
    acct = w.ledger.account_row()
    assert acct.get("admissionStopped") is not True and acct.get("dispatchStopped") is not True


def test_a_writer_claim_taken_by_anyone_else_mid_tick_fences_this_run(svc):
    """Protocol v2 (step 3h5): any collector_claim commit after ours - another run, or a second
    collector that does not share this state row (a misconfiguration) - makes our claim inactive;
    our publish is refused (claim_superseded), never a silent epoch fight."""
    w, client = svc
    state = MemState()
    assert _tick(w, client, ObsSource(w), state)[0] == 0
    epoch = _ledger_epoch(w)
    other = make_client(w, client, ROLE_COLLECT)
    outer = Nested(ObsSource(w), lambda: other.command(
        "collector_claim", {"expected": other.command("collector_claim_status").result["claim"]}).kind)
    w.clock.step(minutes=1)
    rc, report = _tick(w, client, outer, state)
    assert outer.results == [lc.COMMITTED]
    assert rc == 2 and report["code"] == "claim_superseded" and _ledger_epoch(w) == epoch


@pytest.mark.parametrize("shape", ["skip", "old_epoch", "restart_at_one", "bad_key"])
def test_source_rows_must_be_this_epochs_next_generations(svc, shape):
    w, client = svc
    state = MemState()
    assert _tick(w, client, ObsSource(w), state)[0] == 0
    epoch, before = _ledger_epoch(w), dict(state.store["row"])
    row = ObsSource(w).rows(epoch, 2)[0]
    row = {"skip": {**row, "gen": 3, "key": f"e{epoch:010d}-g{3:012d}"},
           "old_epoch": {**row, "key": f"e{epoch - 1:010d}-g{2:012d}"},
           "restart_at_one": {**row, "gen": 1, "key": f"e{epoch:010d}-g{1:012d}"},
           "bad_key": {**row, "key": "x"}}[shape]
    rows_before = len(w.ledger._evidence("obs"))
    rc, report = _tick(w, client, Rows([row]), state)
    assert rc == 2 and report["halted"] == "source rows are not this epoch's next generations"
    assert _core(state) == {k: before[k] for k in ("epoch", "nextGen", "inFlight")}
    assert len(w.ledger._evidence("obs")) == rows_before                                     # nothing published


def test_a_state_conflict_publishes_nothing(svc):
    w, client = svc
    state = MemState()
    assert _tick(w, client, ObsSource(w), state)[0] == 0

    class Racing(MemState):
        def save(self, st, etag):
            raise ledger_jobs_main.StateConflict("etag")
    rows_before = len(w.ledger._evidence("obs"))
    rc, report = _tick(w, client, ObsSource(w), Racing(state.store))
    epoch = _ledger_epoch(w)
    assert rc == 0 and report == {"job": "collector", "skipped": "lost the claim race"}
    assert len(w.ledger._evidence("obs")) == rows_before and _ledger_epoch(w) == epoch


def test_an_unconfirmed_stale_abort_is_skipped_never_sent(svc):
    """The abort of an earlier run's unsent attempt must be confirmed by read-back before the shot is
    attempted; if the abort's outcome is unknown and the read-back still shows the stale attempt,
    the shot is skipped this run."""
    w, client = svc
    approve(w, client)
    crashed = make_client(w, client, LONG)
    ex1 = crashed.command("acquire_lane_lock", {"lane": "long-video"}).result["executionId"]
    crashed.command("create_intent", {"item_key": "item:a1:000"}, execution_id=ex1)
    w.clock.step(minutes=11)
    w.observe(20)

    worker = make_client(w, client, LONG)

    def send(method, url, headers, body, timeout):          # the abort never reaches the writer
        if url.endswith("/abort_stale_unsent"):
            return 504, b"<html>gateway</html>"
        return asgi_transport(client)(method, url, headers, body, timeout)
    worker.transport = send
    fal = FakeFal()
    report = run_lane(worker, "long-video", _source(1), read_fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert report["shots"] == [{"item": "item:a1:000", "outcome": "skipped",
                                "detail": "stale_abort_unconfirmed:unknown"}]
    assert fal.calls == []


def test_a_key_read_failure_stops_the_whole_run(svc):
    """Even if a later read would succeed, the run stops at the first key failure."""
    w, client = svc
    approve(w, client, n=2)
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("vault")
        return FAL_KEY
    fal = FakeFal()
    report = run_lane(make_client(w, client, LONG), "long-video", _source(2), read_fal_key=flaky,
                      post=fal, clock=Clock())
    assert report["stopped_because"] == "fal_key_unavailable" and fal.calls == [] and len(calls) == 1


# ============================================================================ step 3h2 (review)
def _attempts(w):
    rows = w.table.rows._all() if hasattr(w.table.rows, "_all") else w.table.rows   # Azurite view or memory
    return [k for (pk, k) in list(rows) if k.startswith("attempt:")]


@pytest.mark.parametrize("bad_key", ["a:b", "", "key with space", "k" * 513, None])
def test_a_malformed_key_stops_the_run_before_any_attempt_and_burns_nothing(svc, bad_key):
    """Step-3h2 Medium: the vault reader accepts 'id:secret' as short as 3 characters; the send path
    needs 8. The runner applies the send path's rule BEFORE create_intent, so nothing is burned."""
    w, client = svc
    approve(w, client, n=2)
    fal = FakeFal()
    report = run_lane(make_client(w, client, LONG), "long-video", _source(2), read_fal_key=lambda: bad_key,
                      post=fal, clock=Clock())
    assert report["stopped_because"] == "fal_key_invalid" and report["shots"] == [] and fal.calls == []
    assert _attempts(w) == [] and report["lane_released"] is True
    item = make_client(w, client, LONG).read("item", {"key": "item:a1:000"}).result
    assert item["state"] == "admitted" and item["sent"] is False


def test_the_lease_is_rechecked_after_the_key_read_right_before_the_shot(svc):
    """Step-3h2 Medium: preparation that uses up the margin (here: a key read that leaves 149 s)
    never reaches create_intent."""
    w, client = svc
    approve(w, client)
    clock, fal = Clock(), FakeFal()

    def slow_key():
        clock.t += (ledger_worker_main.LANE_LEASE_SECONDS - ledger_worker_main.LEASE_STOP_MARGIN_SECONDS) + 1
        return FAL_KEY
    report = run_lane(make_client(w, client, LONG), "long-video", _source(1), read_fal_key=slow_key,
                      post=fal, clock=clock)
    assert report["stopped_because"] == "lease_low" and report["shots"] == [] and fal.calls == []
    assert _attempts(w) == []


def test_preflight_reads_are_bounded_by_the_lease_budget(svc, monkeypatch):
    w, client = svc
    approve(w, client)
    left = 0.3                                            # seconds of budget left before the margin
    clock = Clock(1000.0)
    start = clock.t
    clock_fn = lambda: clock.t                            # noqa: E731
    fal = FakeFal()

    def hung_key():
        _time.sleep(3)
        return FAL_KEY
    clock.t = start
    monkeypatch.setattr(ledger_worker_main, "LANE_LEASE_SECONDS",
                        ledger_worker_main.LEASE_STOP_MARGIN_SECONDS + left)
    t0 = _time.monotonic()
    report = run_lane(make_client(w, client, LONG), "long-video", _source(1), read_fal_key=hung_key,
                      post=fal, clock=clock_fn)
    assert _time.monotonic() - t0 < 2.5                   # did not wait for the hung read
    assert report["stopped_because"] == "lease_low" and fal.calls == [] and _attempts(w) == []


def _release_hook(client, codes):
    """Transport: release_lane answers from ``codes`` (status, body) in turn, then reaches the writer."""
    real = asgi_transport(client)
    seen = []

    def send(method, url, headers, body, timeout):
        if url.endswith("/release_lane") and codes:
            seen.append(1)
            return codes.pop(0)
        return real(method, url, headers, body, timeout)
    return send, seen


def test_a_transient_release_conflict_is_retried_for_the_same_execution(svc):
    w, client = svc
    approve(w, client)
    worker = make_client(w, client, LONG)
    conflict = (409, b'{"code":"concurrent_update","retry":true}')
    worker.transport, seen = _release_hook(client, [conflict, conflict])
    slept = []
    report = run_lane(worker, "long-video", _source(1), read_fal_key=lambda: FAL_KEY, post=FakeFal(),
                      clock=Clock(), sleep=slept.append)
    assert report["lane_release"] == "released" and report["lane_released"] is True and len(slept) == 2
    again = make_client(w, client, LONG).command("acquire_lane_lock", {"lane": "long-video"})
    assert again.kind == lc.COMMITTED                     # not lane_busy


def test_an_unconfirmed_release_is_reported_separately(svc):
    w, client = svc
    worker = make_client(w, client, LONG)
    gateway = (504, b"<html>gateway</html>")
    worker.transport, seen = _release_hook(client, [gateway] * 10)
    report = run_lane(worker, "long-video", _source(0), read_fal_key=lambda: FAL_KEY, post=FakeFal(),
                      clock=Clock(), sleep=lambda s: None)
    assert report["lane_release"].startswith("unconfirmed:") and report["lane_released"] is False
    assert len(seen) == ledger_worker_main.RELEASE_TRIES


def test_lane_inflight_at_release_is_deferred_to_settlement_not_released(svc):
    w, client = svc
    worker = make_client(w, client, LONG)
    worker.transport, seen = _release_hook(client, [(422, b'{"code":"lane_inflight"}')])
    report = run_lane(worker, "long-video", _source(0), read_fal_key=lambda: FAL_KEY, post=FakeFal(),
                      clock=Clock(), sleep=lambda s: None)
    assert report["lane_release"] == "deferred_to_settlement" and report["lane_released"] is False
    assert len(seen) == 1                                 # not retried


def test_a_stale_abort_read_back_must_name_the_same_attempt_as_aborted(svc):
    """Step-3h2 Low: a read-back with no attempt (or another attempt) is not a confirmation."""
    w, client = svc
    approve(w, client)
    crashed = make_client(w, client, LONG)
    ex1 = crashed.command("acquire_lane_lock", {"lane": "long-video"}).result["executionId"]
    crashed.command("create_intent", {"item_key": "item:a1:000"}, execution_id=ex1)
    w.clock.step(minutes=11)
    w.observe(20)
    real, aborted = asgi_transport(client), []

    def send(method, url, headers, body, timeout):
        status, raw = real(method, url, headers, body, timeout)
        if url.endswith("/abort_stale_unsent"):
            aborted.append(1)
        elif url.endswith("/read/recovery") and aborted:
            doc = json.loads(raw)
            doc["result"].update(activeAttempt=None, attemptState=None)        # names no attempt
            raw = json.dumps(doc).encode()
        return status, raw
    worker = make_client(w, client, LONG)
    worker.transport = send
    fal = FakeFal()
    report = run_lane(worker, "long-video", _source(1), read_fal_key=lambda: FAL_KEY, post=fal, clock=Clock())
    assert report["shots"][0]["detail"].startswith("stale_abort_unconfirmed:") and fal.calls == []


def test_a_stop_reported_at_mark_sending_ends_the_run_without_another_key(svc):
    """Step-3h2 Low: Stop lands between create_intent and mark_sending: mark_sending declines with
    dispatch_stopped; the run stops there - no second key read, no second intent."""
    w, client = svc
    approve(w, client, n=2)
    real = asgi_transport(client)

    def send(method, url, headers, body, timeout):
        if url.endswith("/mark_sending"):
            w.ledger.stop(w.api)
        return real(method, url, headers, body, timeout)
    worker = make_client(w, client, LONG)
    worker.transport = send
    keys, fal = [], FakeFal()
    report = run_lane(worker, "long-video", _source(2), read_fal_key=lambda: keys.append(1) or FAL_KEY,
                      post=fal, clock=Clock())
    assert report["stopped_because"] == "dispatch_stopped" and len(keys) == 1 and fal.calls == []
    assert [s["detail"] for s in report["shots"]] == ["dispatch_stopped"] and len(_attempts(w)) == 1


# ============================================================================ step 3h3 (review)
class Nested(ledger_jobs_main.EvidenceSource):
    """Runs ``during`` (another tick) while this tick holds the claim, then returns ``inner`` rows."""

    def __init__(self, inner, during):
        self.inner, self.during, self.results = inner, during, []

    def rows(self, epoch, next_generation):
        self.results.append(self.during())
        return self.inner.rows(epoch, next_generation)


def test_a_tick_that_finds_a_live_claim_neither_rolls_nor_publishes(svc):
    """ChatGPT overlap case 1: the losing tick used to advance the writer's epoch before losing the
    state race. The claim is now taken before any writer call; a second tick sees it and does nothing."""
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0
    epoch, obs = _ledger_epoch(w), len(w.ledger._evidence("obs"))
    w.clock.step(minutes=1)
    second = ObsSource(w)
    outer = Nested(ObsSource(w), lambda: (_tick(w, client, second, MemState(store)), _ledger_epoch(w)))
    rc, report = _tick(w, client, outer, MemState(store))
    (inner_rc, inner_report), epoch_during = outer.results[0]
    assert inner_rc == 0 and inner_report == {"job": "collector", "skipped": "another run holds the claim"}
    assert second.calls == [] and epoch_during == epoch                 # never rotated, never asked for rows
    assert rc == 0 and report["recorded"] == 1 and _ledger_epoch(w) == epoch
    assert len(w.ledger._evidence("obs")) == obs + 1 and _core(MemState(store)) == {"epoch": epoch, "nextGen": 3, "inFlight": False}


def test_a_live_publish_in_flight_is_not_treated_as_abandoned(svc):
    """ChatGPT overlap case 2: a tick saw a live publish's in-flight flag and rotated the epoch; the
    live publish then got epoch_stale. In flight under a live claim is someone else's work."""
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0
    epoch = _ledger_epoch(w)
    real, during = asgi_transport(client), []

    def send(method, url, headers, body, timeout):
        if url.endswith("/publish_evidence") and not during:
            assert store["row"]["inFlight"] is True                     # the live publish is in flight
            during.append(_tick(w, client, ObsSource(w), MemState(store)))
        return real(method, url, headers, body, timeout)
    w.clock.step(minutes=1)
    rc, report = _tick(w, client, ObsSource(w), MemState(store), transport=send)
    assert during[0] == (0, {"job": "collector", "skipped": "another run holds the claim"})
    assert rc == 0 and report["recorded"] == 1 and report["epoch_rolled"] is None and _ledger_epoch(w) == epoch


def test_two_ticks_racing_for_the_claim_only_one_calls_the_writer(svc):
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0
    epoch = _ledger_epoch(w)

    class Racer(MemState):
        """Loads the free claim, then another tick takes it before this one's write lands."""
        def load(self):
            snapshot = super().load()
            self.store["etag"] += 1
            self.store["row"] = {**self.store["row"], "owner": "other", "claimUntil": _time.time() + 240}
            return snapshot
    rows_before = len(w.ledger._evidence("obs"))
    rc, report = _tick(w, client, ObsSource(w), Racer(store))
    assert rc == 0 and report == {"job": "collector", "skipped": "lost the claim race"}
    assert _ledger_epoch(w) == epoch and len(w.ledger._evidence("obs")) == rows_before
    assert store["row"]["owner"] == "other"                              # the winner's claim untouched


def test_an_expired_claim_with_work_in_flight_is_abandoned_and_the_epoch_rolls(svc):
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0
    epoch = _ledger_epoch(w)
    store["row"] = {**store["row"], "inFlight": True, "owner": "crashed", "claimUntil": _time.time() - 1}
    store["etag"] += 1
    rc, report = _tick(w, client, ObsSource(w), MemState(store))
    assert rc == 0 and report["epoch_rolled"] == "abandoned_publish" and _ledger_epoch(w) == epoch + 1
    assert _core(MemState(store)) == {"epoch": epoch + 1, "nextGen": 2, "inFlight": False}


def test_a_replaced_run_never_resumes_writer_work(svc):
    """Run A stalls in its source read past its claim; run B takes over and publishes; A wakes and
    must neither roll the epoch nor publish."""
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0
    epoch = _ledger_epoch(w)
    now = [_time.time()]
    clock = lambda: now[0]                                               # noqa: E731

    def b_takes_over():
        now[0] += ledger_jobs_main.CLAIM_SECONDS + 1                     # A's claim lapses while it stalls
        out = io.StringIO()
        rc = ledger_jobs_main.collector_main(env=_env(w), connect=_collector(client), source=ObsSource(w),
                                             state=MemState(store), out=out, clock=clock)
        return rc, json.loads(out.getvalue())
    w.clock.step(minutes=1)
    a = Nested(ObsSource(w), b_takes_over)
    out = io.StringIO()
    rc = ledger_jobs_main.collector_main(env=_env(w), connect=_collector(client), source=a,
                                         state=MemState(store), out=out, clock=clock)
    report = json.loads(out.getvalue())
    (b_rc, b_report), = a.results
    assert b_rc == 0 and b_report["recorded"] == 1
    assert rc == 2 and report["halted"].startswith("claim lost") and _ledger_epoch(w) == epoch
    assert _core(MemState(store)) == {"epoch": epoch, "nextGen": 3, "inFlight": False}   # B's progress only
    obs = [r for r in w.ledger._evidence("obs") if r["key"].startswith(f"e{epoch:010d}-")]
    assert sorted(int(r["key"].split("-g")[1]) for r in obs) == [1, 2]


def test_a_hung_source_is_bounded_by_the_claim(svc, monkeypatch):
    w, client = svc
    store = {}
    monkeypatch.setattr(ledger_jobs_main, "CLAIM_SECONDS", ledger_jobs_main.CLAIM_MARGIN_SECONDS + 0.3)

    class Hung(ledger_jobs_main.EvidenceSource):
        def rows(self, epoch, next_generation):
            _time.sleep(3)
            return []
    t0 = _time.monotonic()
    rc, report = _tick(w, client, Hung(), MemState(store))
    assert _time.monotonic() - t0 < 2.5 and rc == 2 and report["halted"] == "evidence source timed out"
    assert store["row"]["owner"] == ""                                   # the claim was released


def test_a_stalled_pending_scan_is_bounded_and_the_lane_is_released(svc, monkeypatch):
    """Step-3h3 Low: enumeration shares the lease budget; nothing is attempted; release still runs.
    Step 3j: the work list is the ledger's pending_items read, so that is what stalls here."""
    w, client = svc
    approve(w, client)
    monkeypatch.setattr(ledger_worker_main, "LANE_LEASE_SECONDS", ledger_worker_main.LEASE_STOP_MARGIN_SECONDS + 0.3)
    worker = make_client(w, client, LONG)
    real_read = worker.read

    def stalled_read(kind, body=None):
        if kind == "pending_items":
            _time.sleep(3)
        return real_read(kind, body)
    worker.read = stalled_read
    fal = FakeFal()
    t0 = _time.monotonic()
    report = run_lane(worker, "long-video", DictSource({"item:a1:000": base.P(0)}),
                      read_fal_key=lambda: FAL_KEY, post=fal, clock=_time.monotonic)
    assert _time.monotonic() - t0 < 2.5 and report["stopped_because"] == "work_source_timeout"
    assert report["shots"] == [] and fal.calls == [] and _attempts(w) == [] and report["lane_released"] is True


def test_the_ledger_work_list_stops_at_the_cap(monkeypatch):
    """Step 3j: the worker pages pending_items and never collects more than MAX_PENDING_ITEMS."""
    from ledger_worker_main import ledger_pending
    pages = []

    class Page:
        kind, code = lc.COMMITTED, None

        def __init__(self, items, nxt):
            self.result = {"items": items, "next": nxt}

    class Client:
        def read(self, kind, body):
            assert kind == "pending_items" and body["lane"] == "long-video"
            start = int(body["after"].rsplit(":", 1)[1]) + 1 if "after" in body else 0
            pages.append(start)
            items = [f"item:a1:{i:03d}" for i in range(start, start + 2)]
            return Page(items, items[-1])
    assert ledger_pending(Client(), "long-video", cap=5) == [f"item:a1:{i:03d}" for i in range(5)]
    assert pages == [0, 2, 4]


def _counting(client, calls):
    real = asgi_transport(client)

    def send(method, url, headers, body, timeout):
        calls.append(url.rsplit("/", 1)[-1])
        return real(method, url, headers, body, timeout)
    return send


def test_a_run_replaced_before_its_roll_never_starts_an_epoch(svc):
    """Abandoned work found -> this run will roll; another run takes the claim first. The ownership
    write before collector_start fails, so this run never changes the epoch."""
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0
    store["row"] = {**store["row"], "inFlight": True, "owner": "crashed", "claimUntil": _time.time() - 1}
    store["etag"] += 1
    epoch = _ledger_epoch(w)

    class Replaced(MemState):
        def save(self, state, etag):
            new = super().save(state, etag)
            if state.get("owner") == "run-a":                      # right after A takes the claim
                self.store["row"] = {**self.store["row"], "owner": "run-b", "claimUntil": _time.time() + 240}
                self.store["etag"] += 1
            return new
    calls, out = [], io.StringIO()
    rc = ledger_jobs_main.collector_main(
        env=_env(w), out=out, source=ObsSource(w), state=Replaced(store), owner="run-a",
        connect=lambda env: ledger_identity.connect(env, credential=RoleCredential(ROLE_COLLECT),
                                                    transport=_counting(client, calls)))
    assert rc == 2 and json.loads(out.getvalue())["halted"] == "claim lost: replaced by another run"
    assert "collector_start" not in calls and "publish_evidence" not in calls and _ledger_epoch(w) == epoch
    assert store["row"]["owner"] == "run-b"                          # B's claim is untouched


def test_a_replaced_run_with_different_readings_makes_no_writer_call(svc):
    """As the replaced-run test, but A's stale reading differs from B's: had A resumed, its
    observation would conflict and latch both stops."""
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0
    now = [_time.time()]
    clock = lambda: now[0]                                           # noqa: E731

    def b_takes_over():
        now[0] += ledger_jobs_main.CLAIM_SECONDS + 1
        return ledger_jobs_main.collector_main(env=_env(w), connect=_collector(client), source=ObsSource(w),
                                               state=MemState(store), out=io.StringIO(), clock=clock)
    calls, out = [], io.StringIO()
    rc = ledger_jobs_main.collector_main(
        env=_env(w), out=out, source=Nested(ObsSource(w, balance_usd=19), b_takes_over), state=MemState(store),
        clock=clock, connect=lambda env: ledger_identity.connect(env, credential=RoleCredential(ROLE_COLLECT),
                                                                 transport=_counting(client, calls)))
    assert rc == 2 and calls.count("publish_evidence") == 0 and calls.count("collector_start") == 0
    acct = w.ledger.account_row()
    assert acct.get("admissionStopped") is not True and acct.get("dispatchStopped") is not True


def test_a_run_whose_claim_lapsed_stops_even_if_nobody_took_over(svc):
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0
    now = [_time.time()]

    class Slow(ledger_jobs_main.EvidenceSource):
        def rows(self, epoch, next_generation):
            now[0] += ledger_jobs_main.CLAIM_SECONDS + 1
            return ObsSource(w).rows(epoch, next_generation)
    calls, out = [], io.StringIO()
    rc = ledger_jobs_main.collector_main(
        env=_env(w), out=out, source=Slow(), state=MemState(store), clock=lambda: now[0],
        connect=lambda env: ledger_identity.connect(env, credential=RoleCredential(ROLE_COLLECT),
                                                    transport=_counting(client, calls)))
    assert rc == 2 and json.loads(out.getvalue())["halted"] == "claim lost: claim lapsed"
    assert "publish_evidence" not in calls


# ============================================================================ step 3h4 (review)
def _abandoned(store):
    store["row"] = {**store["row"], "inFlight": True, "owner": "crashed", "claimUntil": _time.time() - 1}
    store["etag"] += 1


def _run(w, client, source, store, clock, transport=None, owner=None, calls=None):
    out = io.StringIO()
    real = transport or asgi_transport(client)

    def counted(method, url, headers, body, timeout):
        if calls is not None:
            calls.append(url.rsplit("/", 1)[-1])
        return real(method, url, headers, body, timeout)
    rc = ledger_jobs_main.collector_main(
        env=_env(w), out=out, source=source, state=MemState(store), clock=clock, owner=owner,
        connect=lambda env: ledger_identity.connect(env, credential=RoleCredential(ROLE_COLLECT), transport=counted))
    return rc, json.loads(out.getvalue())


@pytest.mark.parametrize("b_rolls", [True, False])
def test_a_delayed_collector_start_from_a_replaced_run_is_refused_by_the_writer(svc, b_rolls):
    """ChatGPT's 3h3 case: A's collector_start passes A's ownership write, then is held in transit.
    A's claim lapses; B takes over and publishes (rolling or not). A's request then arrives: the
    writer refuses it (claim_superseded) in the roll transaction; B's epoch and history survive."""
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0
    _abandoned(store)
    now = [_time.time()]
    clock = lambda: now[0]                                                  # noqa: E731
    real, held, b = asgi_transport(client), [], {}

    def a_transport(method, url, headers, body, timeout):
        if url.endswith("/collector_start") and not held:
            held.append(1)
            now[0] += ledger_jobs_main.CLAIM_SECONDS + 1                     # A's claim lapses in transit
            if not b_rolls:                                                  # B finds no abandoned work
                store["row"] = {**store["row"], "inFlight": False}
                store["etag"] += 1
            b["result"] = _run(w, client, ObsSource(w), store, clock, owner="run-b")
            b["epoch"], b["hist"] = _ledger_epoch(w), w.ledger.account_row()["balanceHistory"]
        return real(method, url, headers, body, timeout)                     # ...then A's request lands
    rc, report = _run(w, client, ObsSource(w), store, clock, transport=a_transport, owner="run-a")
    b_rc, b_report = b["result"]
    assert b_rc == 0 and b_report["recorded"] == 1
    assert rc == 2 and report["code"] == "claim_superseded"
    acct = w.ledger.account_row()
    assert _ledger_epoch(w) == b["epoch"] and acct["balanceHistory"] == b["hist"] != "[]"   # B's history intact
    assert store["row"]["owner"] == "" and _core(MemState(store))["epoch"] == b["epoch"]    # A never overwrote B


def test_a_publish_retry_rechecks_ownership_and_the_writer_refuses_a_stale_claim(svc):
    """A's first publish gets a gateway error; before retrying, A re-proves ownership and stops
    (its claim lapsed and B took over). The writer would also refuse A's claim."""
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0
    now = [_time.time()]
    clock = lambda: now[0]                                                  # noqa: E731
    real, a_calls, seen = asgi_transport(client), [], {}

    def a_transport(method, url, headers, body, timeout):
        if url.endswith("/publish_evidence") and "b" not in seen:
            seen["a_claim"] = json.loads(body)["claim"]
            now[0] += ledger_jobs_main.CLAIM_SECONDS + 1
            seen["b"] = _run(w, client, ObsSource(w), store, clock, owner="run-b")
            return 504, b"<html>gateway</html>"                               # A's first try is lost
        return real(method, url, headers, body, timeout)
    w.clock.step(minutes=1)
    rc, report = _run(w, client, ObsSource(w, balance_usd=19), store, clock, transport=a_transport,
                      owner="run-a", calls=a_calls)
    assert seen["b"][0] == 0 and rc == 2 and report["halted"].startswith("claim lost")
    assert a_calls.count("publish_evidence") == 1                            # no retry after takeover
    epoch = _ledger_epoch(w)
    row = ObsSource(w, balance_usd=19).rows(epoch, 3)[0]
    o = make_client(w, client, ROLE_COLLECT).command("publish_evidence", {"epoch": epoch, "rows": [row],
                                                                          "claim": seen["a_claim"]})
    assert o.kind == lc.REFUSED and o.code == "claim_superseded"             # and the writer would refuse it
    acct = w.ledger.account_row()
    assert acct.get("admissionStopped") is not True and acct.get("dispatchStopped") is not True


@pytest.mark.parametrize("how", ["live_claim", "lost_race"])
def test_a_skipped_tick_makes_no_writer_contact_at_all(svc, how):
    """Step-3h4 Low: the claim comes before connect(); a skip sends nothing, not even /healthz."""
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0
    if how == "live_claim":
        store["row"] = {**store["row"], "owner": "other", "claimUntil": _time.time() + 240}
        store["etag"] += 1
        state = MemState(store)
    else:
        class Racer(MemState):
            def load(self):
                snapshot = super().load()
                self.store["etag"] += 1
                return snapshot
        state = Racer(store)
    sent, connected = [], []

    def connect(env):
        connected.append(1)
        return ledger_identity.connect(env, credential=RoleCredential(ROLE_COLLECT),
                                       transport=lambda *a: sent.append(a) or asgi_transport(client)(*a))
    out = io.StringIO()
    rc = ledger_jobs_main.collector_main(env=_env(w), connect=connect, source=ObsSource(w), state=state, out=out)
    assert rc == 0 and "skipped" in json.loads(out.getvalue()) and connected == [] and sent == []


class FlakyRelease(MemState):
    """The release write fails with an outcome unknown; ``lands`` says whether it actually landed."""

    def __init__(self, store, lands):
        super().__init__(store)
        self.lands, self.release_tries = lands, 0

    def save(self, state, etag):
        if state.get("owner") == "":
            self.release_tries += 1
            if self.lands:
                super().save(state, etag)
            raise TimeoutError("storage")
        return super().save(state, etag)


def test_an_unconfirmed_claim_release_fails_the_run_and_is_reported(svc):
    w, client = svc
    store = {}
    state = FlakyRelease(store, lands=False)
    rc, report = _tick(w, client, ObsSource(w), state)
    assert rc == 2 and report["claim_release"] == "unconfirmed" and report["recorded"] == 1
    assert state.release_tries == ledger_jobs_main.RELEASE_TRIES and store["row"]["owner"] != ""


def test_a_release_that_landed_despite_an_error_is_confirmed_by_reading_back(svc):
    w, client = svc
    store = {}
    state = FlakyRelease(store, lands=True)
    rc, report = _tick(w, client, ObsSource(w), state)
    assert rc == 0 and report["claim_release"] == "released" and state.release_tries == 1


def test_a_release_never_overwrites_a_newer_owner(svc):
    w, client = svc
    store = {}

    class TakenBeforeRelease(MemState):
        def save(self, state, etag):
            if state.get("owner") == "":                                 # B took over before A released
                self.store["row"] = {**self.store["row"], "owner": "run-b", "claimUntil": _time.time() + 240}
                self.store["etag"] += 1
            return super().save(state, etag)
    rc, report = _tick(w, client, ObsSource(w), TakenBeforeRelease(store))
    assert report["claim_release"] == "not_owned" and store["row"]["owner"] == "run-b"


# ============================================================================ step 3h5 (review)
class EmptySource(ledger_jobs_main.EvidenceSource):
    def rows(self, epoch, next_generation):
        return []


class FailingSource(ledger_jobs_main.EvidenceSource):
    def rows(self, epoch, next_generation):
        raise RuntimeError("billing API down")


@pytest.mark.parametrize("b_rolls", [True, False])
@pytest.mark.parametrize("b_source", ["empty", "failing", "publishes"])
def test_a_delayed_start_landing_right_after_the_new_owners_claim_is_refused(svc, b_rolls, b_source):
    """ChatGPT's 3h4 gap: A's collector_start is in transit; B takes the state row and commits its
    writer claim; A's request lands IMMEDIATELY after that commit - before B has rolled, read its
    source or published anything (B's source may be empty or fail). The writer refuses A."""
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0
    w.clock.step(minutes=1)
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0          # history: two readings
    _abandoned(store)                                                        # so A will roll
    epoch0, hist0 = _ledger_epoch(w), w.ledger.account_row()["balanceHistory"]
    now = [_time.time()]
    clock = lambda: now[0]                                                   # noqa: E731
    real, held, seen = asgi_transport(client), [], {}
    source = {"empty": EmptySource(), "failing": FailingSource(), "publishes": ObsSource(w)}[b_source]

    def b_transport(method, url, headers, body, timeout):
        r = real(method, url, headers, body, timeout)
        if url.endswith("/collector_claim") and "a" not in seen:
            seen["a"] = real(*held[0])                                       # A's request lands NOW
            seen["epoch_after_a"] = _ledger_epoch(w)
        return r

    def a_transport(method, url, headers, body, timeout):
        if url.endswith("/collector_start") and not held:
            held.append((method, url, headers, body, timeout))
            now[0] += ledger_jobs_main.CLAIM_SECONDS + 1                      # A's claim lapses in transit
            if not b_rolls:
                store["row"] = {**store["row"], "inFlight": False}
                store["etag"] += 1
            seen["b"] = _run(w, client, source, store, clock, transport=b_transport, owner="run-b")
            return seen["a"]
        return real(method, url, headers, body, timeout)
    rc, report = _run(w, client, ObsSource(w), store, clock, transport=a_transport, owner="run-a")
    status, raw = seen["a"]
    assert status == 422 and json.loads(raw)["code"] == "claim_superseded"
    assert seen["epoch_after_a"] == epoch0                                    # A changed nothing
    assert rc == 2 and report["code"] == "claim_superseded"
    b_rc, b_report = seen["b"]
    assert b_rc == (2 if b_source == "failing" else 0)
    assert _ledger_epoch(w) == epoch0 + (1 if b_rolls else 0)                 # only B's own roll, if any
    if not b_rolls and b_source != "publishes":
        assert w.ledger.account_row()["balanceHistory"] == hist0 != "[]"     # history untouched


@pytest.mark.parametrize("clock_offset", [0, -3600])
def test_a_recreated_state_row_with_an_equal_or_regressed_clock_is_still_fenced(svc, clock_offset):
    """Claims come from the writer's durable counter, not the state row or the clock: a recreated
    row (restore) neither fences out a valid new collector nor lets an old one back in."""
    w, client = svc
    store_a = {}
    assert _tick(w, client, ObsSource(w), MemState(store_a))[0] == 0
    _abandoned(store_a)
    t = _time.time()
    real, held, seen = asgi_transport(client), [], {}

    def a_transport(method, url, headers, body, timeout):
        if url.endswith("/collector_start") and not held:
            held.append(1)
            store_b = {}                                                      # the row was recreated
            seen["b"] = _run(w, client, ObsSource(w), store_b, lambda: t + clock_offset, owner="run-b")
            seen["b_epoch"], seen["b_hist"] = _ledger_epoch(w), w.ledger.account_row()["balanceHistory"]
        return real(method, url, headers, body, timeout)
    rc, report = _run(w, client, ObsSource(w), store_a, lambda: t, transport=a_transport, owner="run-a")
    assert seen["b"][0] == 0 and seen["b"][1]["recorded"] == 1                 # B is not fenced out
    assert rc == 2 and report["code"] == "claim_superseded"                    # A is
    assert _ledger_epoch(w) == seen["b_epoch"] and w.ledger.account_row()["balanceHistory"] == seen["b_hist"]


def test_cleanup_runs_even_when_connect_raises_unexpectedly(svc):
    w, client = svc
    store = {}

    def boom(env):
        raise OSError("socket")
    out = io.StringIO()
    rc = ledger_jobs_main.collector_main(env=_env(w), connect=boom, source=ObsSource(w), state=MemState(store), out=out)
    report = json.loads(out.getvalue())
    assert rc == 2 and report["claim_release"] == "released" and store["row"]["owner"] == ""


def test_a_release_whose_read_back_fails_is_unconfirmed_with_no_further_write(svc):
    w, client = svc
    store = {}

    class Blind(FlakyRelease):
        loads_after_tick = 0

        def load(self):
            if self.release_tries:
                raise TimeoutError("storage")                                 # cannot read back
            return super().load()
    state = Blind(store, lands=False)
    rc, report = _tick(w, client, ObsSource(w), state)
    assert rc == 2 and report["claim_release"] == "unconfirmed" and state.release_tries == 1


# ============================================================================ step 3h6 (review)
def test_a_delayed_claim_request_landing_just_before_the_owners_publish_is_refused(svc):
    """ChatGPT's 3h5 case: A's collector_claim is in transit; B takes over and gets its writer
    claim; A's request lands just before B's publish. It must be refused (claim_changed) and B's
    publish must succeed - no revocation, no epoch roll on the next tick."""
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0
    epoch, hist = _ledger_epoch(w), None
    now = [_time.time()]
    clock = lambda: now[0]                                                   # noqa: E731
    real, held, seen = asgi_transport(client), [], {}

    def b_transport(method, url, headers, body, timeout):
        if url.endswith("/publish_evidence") and "a" not in seen:
            seen["a"] = real(*held[0])                                       # A lands just before B's publish
        return real(method, url, headers, body, timeout)

    def a_transport(method, url, headers, body, timeout):
        if url.endswith("/collector_claim") and not held:
            held.append((method, url, headers, body, timeout))
            now[0] += ledger_jobs_main.CLAIM_SECONDS + 1                      # A's state-row claim lapses
            seen["b"] = _run(w, client, ObsSource(w), store, clock, transport=b_transport, owner="run-b")
            return seen["a"]
        return real(method, url, headers, body, timeout)
    w.clock.step(minutes=1)
    rc, report = _run(w, client, ObsSource(w), store, clock, transport=a_transport, owner="run-a")
    status, raw = seen["a"]
    assert status == 422 and json.loads(raw)["code"] == "claim_changed"
    b_rc, b_report = seen["b"]
    assert b_rc == 0 and b_report["recorded"] == 1 and _ledger_epoch(w) == epoch
    assert rc == 2 and _core(MemState(store))["inFlight"] is False            # nothing left for a roll
    w.clock.step(minutes=1)
    rc, report = _tick(w, client, ObsSource(w), MemState(store))
    assert rc == 0 and report["epoch_rolled"] is None and _ledger_epoch(w) == epoch


def test_a_stale_claim_winning_the_race_cannot_act_and_the_owner_supersedes_it(svc):
    """A's delayed collector_claim lands BETWEEN B's status read and B's claim: A wins that claim,
    B gets claim_changed, re-proves ownership, re-reads and claims again. A (row lost) never rolls
    or publishes; B publishes."""
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0
    epoch = _ledger_epoch(w)
    now = [_time.time()]
    clock = lambda: now[0]                                                   # noqa: E731
    real, held, seen, a_calls = asgi_transport(client), [], {}, []

    def b_transport(method, url, headers, body, timeout):
        if url.endswith("/collector_claim") and "a" not in seen:
            seen["a"] = real(*held[0])                                       # A's lands first
        return real(method, url, headers, body, timeout)

    def a_transport(method, url, headers, body, timeout):
        a_calls.append(url.rsplit("/", 1)[-1])
        if url.endswith("/collector_claim") and not held:
            held.append((method, url, headers, body, timeout))
            now[0] += ledger_jobs_main.CLAIM_SECONDS + 1
            seen["b"] = _run(w, client, ObsSource(w), store, clock, transport=b_transport, owner="run-b")
            return seen["a"]
        return real(method, url, headers, body, timeout)
    w.clock.step(minutes=1)
    rc, report = _run(w, client, ObsSource(w), store, clock, transport=a_transport, owner="run-a")
    assert seen["a"][0] == 200                                               # A won a claim it cannot use
    assert seen["b"][0] == 0 and seen["b"][1]["recorded"] == 1 and _ledger_epoch(w) == epoch
    assert rc == 2 and report["claim_release"] == "not_owned"               # A halts; B's row untouched
    assert "collector_start" not in a_calls and "publish_evidence" not in a_calls


def test_an_unknown_collector_claim_halts_and_is_not_retried(svc):
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0
    real, calls = asgi_transport(client), []

    def lost(method, url, headers, body, timeout):
        calls.append(url.rsplit("/", 1)[-1])
        status, raw = real(method, url, headers, body, timeout)
        return (504, b"gateway") if url.endswith("/collector_claim") else (status, raw)
    rc, report = _tick(w, client, ObsSource(w), MemState(store), transport=lost)
    assert rc == 2 and report["halted"] == "collector_claim not confirmed"
    assert calls.count("collector_claim") == 1 and "publish_evidence" not in calls
    w.clock.step(minutes=1)
    rc, report = _tick(w, client, ObsSource(w), MemState(store))                 # next run reads and claims again
    assert rc == 0 and report["recorded"] == 1


@pytest.mark.parametrize("landed", [True, False])
def test_a_lost_acquire_acknowledgement_is_read_back_by_run_id(svc, landed):
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0

    class LostAck(MemState):
        def save(self, state, etag):
            if state.get("owner") == "run-x" and state.get("claimUntil", 0) > 0 and not getattr(self, "done", False):
                self.done = True
                if landed:
                    super().save(state, etag)
                raise TimeoutError("ack lost")
            return super().save(state, etag)
    connected = []
    out = io.StringIO()
    rc = ledger_jobs_main.collector_main(env=_env(w), source=ObsSource(w), state=LostAck(store), out=out,
                                         owner="run-x", connect=lambda env: connected.append(1))
    report = json.loads(out.getvalue())
    assert rc == 2 and report["halted"] == "state-row acquire acknowledgement lost" and connected == []
    assert report["claim_release"] == ("released" if landed else "not_held")
    assert store["row"]["owner"] == ""                                       # no four-minute stray claim


def test_an_unverifiable_acquire_is_unconfirmed_with_no_writer_call(svc):
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0

    class Dark(MemState):
        def save(self, state, etag):
            self.dark = True
            raise TimeoutError("ack lost")

        def load(self):
            if getattr(self, "dark", False):
                raise TimeoutError("storage")
            return super().load()
    connected, out = [], io.StringIO()
    rc = ledger_jobs_main.collector_main(env=_env(w), source=ObsSource(w), state=Dark(store), out=out,
                                         connect=lambda env: connected.append(1))
    report = json.loads(out.getvalue())
    assert rc == 2 and report["claim_release"] == "unconfirmed" and connected == []


def test_the_ownership_proof_comes_after_the_status_read_and_before_the_claim(svc):
    """B takes the state row and its writer claim while A's status read is in flight, and that
    read returns B's claim. A must prove ownership AFTER the read (and fail) - never send a CAS on
    a value it read after losing the row, which would revoke B."""
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0
    now = [_time.time()]
    clock = lambda: now[0]                                                   # noqa: E731
    real, calls, b = asgi_transport(client), [], {}

    def a_transport(method, url, headers, body, timeout):
        calls.append(url.rsplit("/", 1)[-1])
        if url.endswith("/collector_claim_status") and not b:
            now[0] += ledger_jobs_main.CLAIM_SECONDS + 1                      # A's row claim lapses
            store["row"] = {**store["row"], "owner": "run-b", "claimUntil": now[0] + 240}
            store["etag"] += 1                                               # B owns the row...
            other = make_client(w, client, ROLE_COLLECT)
            cur = other.command("collector_claim_status").result["claim"]
            b["claim"] = other.command("collector_claim", {"expected": cur}).result["claim"]   # ...and the writer claim
        return real(method, url, headers, body, timeout)
    rc, report = _run(w, client, ObsSource(w), store, clock, transport=a_transport, owner="run-a")
    assert rc == 2 and report["halted"].startswith("claim lost")
    assert "collector_claim" not in calls                                    # no CAS at all from A
    assert w.ledger.account_row()["collectorClaim"] == str(b["claim"])       # B's claim still active


# ============================================================================ step 3h7 (review)
@pytest.mark.parametrize("forged", ["older_claim", "current_claim", "skips_one"])
def test_a_200_claim_receipt_that_is_not_expected_plus_one_is_unknown_and_nothing_rolls(svc, forged):
    """ChatGPT's 3h6 case: a well-formed 200 carrying the old claim (the request never forwarded)
    must not authorize a roll or publish; the durable counter never moved."""
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0
    _abandoned(store)                                                         # this run would roll
    epoch, counter = _ledger_epoch(w), w.ledger.account_row()["collectorClaim"]
    real, calls = asgi_transport(client), []

    def forge(method, url, headers, body, timeout):
        calls.append(url.rsplit("/", 1)[-1])
        if url.endswith("/collector_claim"):
            exp = json.loads(body)["expected"]
            claim = {"older_claim": exp - 1, "current_claim": exp, "skips_one": exp + 2}[forged]
            assert claim > 0                                                 # each a positive, well-formed claim
            return 200, json.dumps({"result": {"claim": claim}}).encode()     # never forwarded
        return real(method, url, headers, body, timeout)
    rc, report = _tick(w, client, ObsSource(w), MemState(store), transport=forge)
    assert rc == 2 and report["halted"] == "collector_claim not confirmed" and report["code"] == "receipt_mismatch"
    assert calls.count("collector_claim") == 1                                # no refresh, no retry
    assert "collector_start" not in calls and "publish_evidence" not in calls
    assert _ledger_epoch(w) == epoch and w.ledger.account_row()["collectorClaim"] == counter


@pytest.mark.parametrize("bad", [-1, 2 ** 63, 1.0, True, "3", None])
def test_a_claim_status_outside_the_wire_range_is_not_a_receipt(svc, bad):
    w, client = svc
    real = asgi_transport(client)

    def odd(method, url, headers, body, timeout):
        if url.endswith("/collector_claim_status"):
            return 200, json.dumps({"result": {"claim": bad}}).encode()
        return real(method, url, headers, body, timeout)
    calls = []
    rc, report = _tick(w, client, ObsSource(w), MemState({}), transport=odd)
    assert rc == 2 and report["halted"] == "collector_claim_status not confirmed"


def test_a_409_on_the_claim_is_definitive_and_retried_through_the_full_sequence(svc):
    """ChatGPT's 3h6 Low: a competing claim between the writer's read and its transaction gives
    409 concurrent_update (nothing committed). The run re-reads, re-proves ownership and claims."""
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0
    real, events = asgi_transport(client), []

    class Counting(MemState):
        def save(self, state, etag):
            events.append("ownership_write")
            return super().save(state, etag)

    def conflict_once(method, url, headers, body, timeout):
        name = url.rsplit("/", 1)[-1]
        events.append(name)
        if name == "collector_claim" and events.count("collector_claim") == 1:
            return 409, b'{"code":"concurrent_update","retry":true}'
        return real(method, url, headers, body, timeout)
    w.clock.step(minutes=1)
    rc, report = _tick(w, client, ObsSource(w), Counting(store), transport=conflict_once)
    assert rc == 0 and report["recorded"] == 1
    calls = [e for e in events if e in ("collector_claim_status", "ownership_write", "collector_claim")]
    first = calls.index("collector_claim_status")
    assert calls[first:first + 6] == ["collector_claim_status", "ownership_write", "collector_claim",
                                      "collector_claim_status", "ownership_write", "collector_claim"]


def test_persistent_409s_stop_after_exactly_three_attempts_without_publishing(svc):
    w, client = svc
    store = {}
    assert _tick(w, client, ObsSource(w), MemState(store))[0] == 0
    real, events = asgi_transport(client), []

    class Counting(MemState):
        def save(self, state, etag):
            events.append("ownership_write")
            return super().save(state, etag)

    def always_409(method, url, headers, body, timeout):
        name = url.rsplit("/", 1)[-1]
        events.append(name)
        if name == "collector_claim":
            return 409, b'{"code":"concurrent_update","retry":true}'
        return real(method, url, headers, body, timeout)
    counter = w.ledger.account_row()["collectorClaim"]
    rc, report = _tick(w, client, ObsSource(w), Counting(store), transport=always_409)
    assert rc == 2 and report["halted"] == "collector claim contended"
    calls = [e for e in events if e in ("collector_claim_status", "ownership_write", "collector_claim")]
    first = calls.index("collector_claim_status")
    assert calls[first:] [:9] == ["collector_claim_status", "ownership_write", "collector_claim"] * 3
    assert events.count("collector_claim") == ledger_collector.CLAIM_TRIES == 3
    assert "publish_evidence" not in events and "collector_start" not in events
    assert w.ledger.account_row()["collectorClaim"] == counter



def test_the_container_apps_platform_settings_are_accepted(monkeypatch):
    """12-19 P7 finding, the exact set seen in a Production job container (names from the P7d probe):
    AZURE_CLIENT_ID, IDENTITY_ENDPOINT, IDENTITY_HEADER, MSI_ENDPOINT, MSI_SECRET, with
    MSI_ENDPOINT == IDENTITY_ENDPOINT == http://localhost:12356. The real SDK still picks the
    platform endpoint backend."""
    ep = "http://localhost:12356"
    _clean_identity_env(monkeypatch, IDENTITY_ENDPOINT=ep, MSI_ENDPOINT=ep, MSI_SECRET="platform-secret",
                        AZURE_CLIENT_ID=MI)
    ledger_identity.require_managed_identity_backend(dict(__import__("os").environ))
    cred = ledger_identity.managed_identity_credential(MI)
    assert type(cred._credential).__name__ == "AppServiceCredential"
