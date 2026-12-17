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
    AUDIENCE, approve, hdr, svc,
)
from fal_capacity_ledger import ROLE_COLLECT, ROLE_DISPATCH, ROLE_SETTLE
import ledger_client as lc
import ledger_identity
from ledger_identity import LedgerConfigError, LedgerSettings, TokenSource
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


def _env(w, digest="0" * 64, **over):
    env = {"LEDGER_WRITER_URL": "https://writer.internal", "LEDGER_WRITER_AUDIENCE": AUDIENCE,
           "LEDGER_ACCOUNT_FP": w.ledger.account, "LEDGER_ENVIRONMENT": w.ledger.env,
           "LEDGER_INVENTORY_DIGEST": digest, "AZURE_CLIENT_ID": MI, "LEDGER_LANE": "long-video"}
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


def test_connect_requires_the_expected_protocol_and_inventory(svc):
    w, client = svc
    digest = client.get("/healthz").json()["inventory"]
    good = ledger_identity.connect(_env(w, digest), credential=RoleCredential(ROLE_SETTLE),
                                   transport=asgi_transport(client))
    assert good.read("account").kind == lc.COMMITTED
    with pytest.raises(LedgerConfigError):
        ledger_identity.connect(_env(w, "f" * 64), credential=RoleCredential(ROLE_SETTLE),
                                transport=asgi_transport(client))


def test_the_production_credential_is_the_programs_own_managed_identity(monkeypatch):
    import azure.identity
    seen = {}

    class Fake:
        def __init__(self, **kw):
            seen.update(kw)
    monkeypatch.setattr(azure.identity, "ManagedIdentityCredential", Fake)
    ledger_identity.managed_identity_credential(MI)
    assert seen["client_id"] == MI and seen["retry_total"] == 0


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
    assert [s["outcome"] for s in report["shots"]] == ["skipped"] and fal.calls == []
    assert report["shots"][0]["detail"] == "not_admitted"                    # sent=True since mark_sending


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
    assert ledger_worker_main.main(env=_env(w, "f" * 64), connect=connect, out=out) == 4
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


def test_table_payload_source_reads_only_its_lane():
    import base64
    from ledger_worker_main import TablePayloadSource

    class Table:
        def __init__(self):
            self.rows = {("long-video", "item:a1:000"): {"RowKey": "item:a1:000",
                                                         "payloadB64": base64.b64encode(b"x").decode(),
                                                         "digest": hashlib.sha256(b"x").hexdigest()}}

        def query_entities(self, flt, parameters, select):
            return [r for (pk, _), r in self.rows.items() if pk == parameters["lane"]]

        def get_entity(self, partition_key, row_key):
            return self.rows[(partition_key, row_key)]
    src = TablePayloadSource(Table(), "long-video")
    assert src.pending("long-video") == ["item:a1:000"]
    assert src.payload("item:a1:000") == (b"x", hashlib.sha256(b"x").hexdigest())
    with pytest.raises(ValueError):
        src.pending("one-clip")
    with pytest.raises(ledger_worker_main.PayloadUnavailable):
        src.payload("item:a1:999")


# ============================================================================ jobs
def test_settlement_job_runs_one_tick(svc):
    w, client = svc
    digest = client.get("/healthz").json()["inventory"]
    out = io.StringIO()

    def connect(env):
        return ledger_identity.connect(env, credential=RoleCredential(ROLE_SETTLE), transport=asgi_transport(client))
    assert ledger_jobs_main.settlement_main(env=_env(w, digest), connect=connect, out=out) == 0
    assert json.loads(out.getvalue())["report"] == {"expired": {}, "releases": {}}


def test_settlement_job_halts_with_exit_2(svc):
    w, client = svc
    digest = client.get("/healthz").json()["inventory"]
    out = io.StringIO()

    def connect(env):                                   # a collector identity: every Settle command is 403
        return ledger_identity.connect(env, credential=RoleCredential(ROLE_COLLECT), transport=asgi_transport(client))
    assert ledger_jobs_main.settlement_main(env=_env(w, digest), connect=connect, out=out) == 2


def test_collector_job_requires_an_evidence_source():
    out = io.StringIO()
    assert ledger_jobs_main.collector_main(env={}, out=out) == 5
    assert "evidence source not configured" in out.getvalue()


def test_collector_job_publishes_and_halts_on_a_fault(svc):
    w, client = svc
    digest = client.get("/healthz").json()["inventory"]

    def connect(env):
        return ledger_identity.connect(env, credential=RoleCredential(ROLE_COLLECT), transport=asgi_transport(client))

    class Rows(ledger_jobs_main.EvidenceSource):
        def __init__(self, rows):
            self._rows = rows

        def rows(self):
            return self._rows
    rows = [base._bill_row(f"req-J{i}", f"req-J{i}:1", 1000) for i in range(25)]
    out = io.StringIO()
    assert ledger_jobs_main.collector_main(env=_env(w, digest), connect=connect, source=Rows(rows), out=out) == 0
    assert json.loads(out.getvalue()) == {"job": "collector", "rows": 25, "recorded": 25}
    bad = [{**rows[0], "cost_estimate_nano_usd": 2000}]
    out = io.StringIO()
    assert ledger_jobs_main.collector_main(env=_env(w, digest), connect=connect, source=Rows(bad), out=out) == 2
    assert json.loads(out.getvalue())["faults"]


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
