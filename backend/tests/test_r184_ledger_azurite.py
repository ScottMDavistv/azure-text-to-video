"""R184 step 3b: the ledger on the REAL Azure Tables SDK (azure-data-tables) against Azurite.

Gate (steps 1m-2f): a failed inner batch operation must never yield a send authorization (nonce).
These tests run only when LEDGER_AZURITE_CONN is set to an Azurite Table connection string, e.g.

  npx azurite-table --tableHost 127.0.0.1 --tablePort 10002 --inMemoryPersistence
  LEDGER_AZURITE_CONN="DefaultEndpointsProtocol=http;AccountName=devstoreaccount1;AccountKey=<the
  public Azurite dev key>;TableEndpoint=http://127.0.0.1:10002/devstoreaccount1;" \\
  NO_PROXY=127.0.0.1 python -m pytest -q tests/test_r184_ledger_azurite.py

No Azure, no Entra, no Fal: Azurite is a local emulator.
"""
import base64
import os
import uuid

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("LEDGER_AZURITE_CONN"), reason="Azurite not configured")

import test_r184_capacity_ledger as base                     # noqa: E402
from fal_capacity_ledger import LedgerAmbiguous, LedgerConflict  # noqa: E402


@pytest.fixture
def unreachable_conn():
    """The configured connection string with its TableEndpoint replaced by a loopback port that is
    provably closed (bound, never listened on) for the duration of the test, whatever port Azurite
    itself uses. The reserving socket is closed when the test ends."""
    import re
    import socket
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        port = holder.getsockname()[1]
        conn = os.environ["LEDGER_AZURITE_CONN"]
        endpoint = f"TableEndpoint=http://127.0.0.1:{port}/devstoreaccount1;"
        out, n = re.subn(r"TableEndpoint=[^;]*;?", endpoint, conn)
        yield out if n else conn.rstrip(";") + ";" + endpoint


@pytest.fixture
def table():
    from azure.data.tables import TableServiceClient
    svc = TableServiceClient.from_connection_string(os.environ["LEDGER_AZURITE_CONN"])
    name = "r184" + uuid.uuid4().hex[:12]
    client = svc.create_table(name)
    yield client
    svc.delete_table(name)


class _RowsView:
    """The (partition, row) mapping view the step-1 World helpers and tests use, over the REAL
    table: every read and delete goes to Azurite."""

    def __init__(self, owner):
        self.owner = owner

    def _all(self):
        return {(e["PartitionKey"], e["RowKey"]): e for e in self.owner.real.list_entities()}

    def get(self, key, default=None):
        from azure.core.exceptions import ResourceNotFoundError
        try:
            return self.owner.real.get_entity(partition_key=key[0], row_key=key[1])
        except ResourceNotFoundError:
            return default

    def __getitem__(self, key):
        row = self.get(key)
        if row is None:
            raise KeyError(key)
        return row

    def __contains__(self, key):
        return self.get(key) is not None

    def __delitem__(self, key):
        self.owner.real.delete_entity(partition_key=key[0], row_key=key[1])

    def __setitem__(self, key, entity):
        from azure.data.tables import UpdateMode
        self.owner.real.upsert_entity({**entity, "PartitionKey": key[0], "RowKey": key[1]}, mode=UpdateMode.REPLACE)

    def items(self):
        return self._all().items()

    def values(self):
        return self._all().values()


class Injecting:
    """The real TableClient (azure-data-tables over Azurite) with the step-1 suite's hooks, given
    real semantics: ``before_batch``/``before_submit`` runs once between the ledger's reads and its
    batch (nested ledger commands commit for real); ``lose_ack_after`` lets Azurite COMMIT the batch
    and then raises the SDK's ServiceResponseError, as a lost acknowledgement; ``drop_before``
    raises without sending. ``restore`` is a restart: a new SDK client over the same persisted table."""

    def __init__(self, real):
        self.real = real
        self.before_submit = self.before_batch = self.lose_ack_after = self.drop_before = None
        self.rows = _RowsView(self)
        self.versions = {}               # MemTable bookkeeping; Azurite keeps real ETags

    def get_entity(self, *a, **k):
        return self.real.get_entity(*a, **k)

    def query_entities(self, *a, **k):
        return self.real.query_entities(*a, **k)

    def submit_transaction(self, ops, **k):
        from azure.core.exceptions import ServiceResponseError
        for name in ("before_submit", "before_batch"):
            hook = getattr(self, name)
            if hook is not None:
                setattr(self, name, None)
                hook(ops)
        if self.drop_before and self.drop_before(ops):
            self.drop_before = None
            raise ServiceResponseError("injected network loss before commit")
        result = self.real.submit_transaction(ops, **k)
        if self.lose_ack_after and self.lose_ack_after(ops):
            self.lose_ack_after = None
            raise ServiceResponseError("injected lost acknowledgment (Azurite committed)")
        return result

    def snapshot(self):
        return None

    def restore(self, _snapshot):
        """A restart: a NEW SDK client and connection over the same persisted table."""
        from azure.data.tables import TableClient
        fresh = TableClient.from_connection_string(os.environ["LEDGER_AZURITE_CONN"],
                                                   table_name=self.real.table_name)
        return Injecting(fresh)


@pytest.fixture
def world(table, monkeypatch):
    wrapped = Injecting(table)
    monkeypatch.setattr(base, "MemTable", lambda: wrapped)
    w = base.World(balance_usd=20)
    return w, wrapped


def _sending_state(w, attempt):
    att, item = w.ledger._get(attempt), w.ledger._get("item:a1:000")
    lane = w.ledger._get("lane:long-video")
    return att["state"], item.get("sent"), lane.get("inflight", ""), int(w.acct()["seq"])


def test_real_sdk_full_send_cycle(world):
    w, t = world
    w.approve("a1", w.shots(2))
    worker = w.worker()
    i, res = base.send(w, worker, "item:a1:000")
    assert res["state"] == "sending" and len(res["authorization"]["nonce"]) == 32
    w.ledger.record_send_result(worker, attempt_key=i["attempt"], request_id="req-az-1")
    att = w.ledger._get(i["attempt"])
    assert att["state"] == "submitted" and att["requestId"] == "req-az-1"
    # nano-USD above Int32 survives the real serializer as decimal strings
    acct = w.acct()
    assert isinstance(acct["exposureNano"], str) and int(acct["exposureNano"]) > 2 ** 31


@pytest.mark.parametrize("failure", ["create_conflict", "etag_conflict"])
def test_a_failed_inner_batch_operation_never_yields_a_nonce(world, failure):
    """The gate: mark_sending's commit batch fails on one inner operation (an entity the batch
    creates already exists -> 409; or a row the batch updates changed since it was read -> 412).
    Azure applies none of the batch; the ledger raises LedgerConflict; no authorization exists;
    retrying cannot produce one while the cause remains."""
    w, t = world
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i = base.intent(w, worker, "item:a1:000")
    before = _sending_state(w, i["attempt"])
    item = w.ledger._get("item:a1:000")

    def inject(ops):
        if failure == "create_conflict":                                 # the shot guard row appears
            t.real.create_entity({"PartitionKey": w.ledger.pk, "RowKey": w.ledger._shot_guard(item),
                                  "attempt": "attempt:other", "approval": "a1"})
        else:                                                            # the item changes under the batch
            row = t.real.get_entity(partition_key=w.ledger.pk, row_key="item:a1:000")
            row["touched"] = True
            t.real.update_entity(row)
    t.before_submit = inject
    with pytest.raises(LedgerConflict):
        w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=base.P(0))
    after = _sending_state(w, i["attempt"])
    assert after[:3] == before[:3] == ("created", False, "")           # nothing of the batch applied
    assert after[3] == before[3]                                         # account seq unchanged
    assert w.ledger._get("cmd:" + i["sendCommandId"]) is None            # no command row: no replay path
    if failure == "create_conflict":
        # the shot guard now exists (as if another attempt had sent this shot): the retry reads it
        # and DECLINES (a committed abort with a reason) -- still never an authorization
        retry = w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"],
                                      payload=base.P(0))
        assert "authorization" not in retry and retry == {"state": "aborted_unsent", "reason": "shot_already_sent"}
        again = w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"],
                                      payload=base.P(0))
        assert "authorization" not in again                              # state-only replay of the decline
    else:                                                                # transient: a clean retry commits once
        res = w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"],
                                    payload=base.P(0))
        assert "authorization" in res
        replay = w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"],
                                       payload=base.P(0))
        assert "authorization" not in replay                             # state-only, never a second nonce


def test_a_failed_inner_batch_through_the_http_service_returns_no_nonce(world, monkeypatch):
    """The same gate end to end: the writer answers 409 concurrent_update and never a nonce."""
    import test_r184_ledger_writer_service as svc_tests
    from fastapi.testclient import TestClient
    from datetime import datetime, timezone
    from unittest.mock import MagicMock
    from ledger_writer_service import create_app
    w, t = world
    w.clock.t = datetime.now(timezone.utc).replace(microsecond=0)
    w.observe(20)
    w.ledger.owner_oids = frozenset({svc_tests.OWNER_OID})
    jwks = MagicMock()
    jwks.get_signing_key_from_jwt.return_value = MagicMock(key=svc_tests.KEY.public_key())
    cfg = svc_tests.WC(tenant=svc_tests.TENANT, audience=svc_tests.AUDIENCE, studio_client_id=svc_tests.STUDIO,
                       owner_oids=[svc_tests.OWNER_OID],
                       role_oids={k: [v] for k, v in {
                           svc_tests.ROLE_API: svc_tests.API_OID,
                           svc_tests.ROLE_DISPATCH["long-video"]: svc_tests.LONG_OID}.items()})
    client = TestClient(create_app(w.ledger, cfg, jwks), headers=svc_tests.ledger_hdr(w))
    assert svc_tests.approve(w, client).status_code == 200
    long_role = svc_tests.ROLE_DISPATCH["long-video"]
    ex = svc_tests.lane(client)
    intent = svc_tests.cmd(client, "create_intent", svc_tests.hdr(long_role),
                           {"item_key": "item:a1:000", "execution_id": ex}).json()["result"]
    item = w.ledger._get("item:a1:000")
    t.before_submit = lambda ops: t.real.create_entity(
        {"PartitionKey": w.ledger.pk, "RowKey": w.ledger._shot_guard(item), "attempt": "x", "approval": "a1"})
    body = {"attempt_key": intent["attempt"], "command_id": intent["sendCommandId"],
            "payload_b64": base64.b64encode(base.P(0)).decode(), "execution_id": ex}
    r = svc_tests.cmd(client, "mark_sending", svc_tests.hdr(long_role), body)
    assert r.status_code == 409 and r.json() == {"code": "concurrent_update", "retry": True}
    assert "nonce" not in r.text
    r = svc_tests.cmd(client, "mark_sending", svc_tests.hdr(long_role), body)       # the retry declines
    assert r.status_code == 200 and "authorization" not in r.json()["result"] and "nonce" not in r.text
    assert r.json()["result"] == {"state": "aborted_unsent", "reason": "shot_already_sent"}


def test_real_sdk_transport_failure_is_ambiguous_not_a_conflict(world, unreachable_conn):
    """A batch whose response never arrives (connection refused here) is LedgerAmbiguous: the
    service maps it to 503 outcome_unknown, and the worker never sends on it."""
    from azure.data.tables import TableClient
    w, t = world
    w.approve("a1", w.shots(1))
    worker = w.worker()
    i = base.intent(w, worker, "item:a1:000")
    dead = TableClient.from_connection_string(unreachable_conn, table_name=t.real.table_name)

    def submit_to_nowhere(ops):
        t.real_backup = t.real
        t.real = dead
    t.before_submit = submit_to_nowhere
    try:
        with pytest.raises(LedgerAmbiguous):
            w.ledger.mark_sending(worker, attempt_key=i["attempt"], command_id=i["sendCommandId"], payload=base.P(0))
    finally:
        t.real = t.real_backup
    assert w.ledger._get(i["attempt"])["state"] == "created"


def test_collector_state_on_a_real_table_is_create_only_and_etag_guarded(table):
    """Steps 3h2-3h5: the collector's own state row (epoch kept across ticks, one owner's claim) on
    the real SDK. Claim NUMBERS are the writer's (collector_claim), not stored here."""
    from ledger_jobs_main import StateConflict, TableCollectorState
    a = TableCollectorState(table, "acct", "prod")
    assert a.load() == (None, None)
    s1 = {"epoch": 4, "nextGen": 1, "inFlight": False, "owner": "run-a", "claimUntil": 1765990000.5}
    e1 = a.save(s1, None)
    with pytest.raises(StateConflict):
        TableCollectorState(table, "acct", "prod").save({**s1, "owner": "run-b"}, None)   # claim race lost
    state, etag = a.load()
    assert state == s1 and etag == e1
    s2 = {**s1, "nextGen": 2, "inFlight": True}
    e2 = a.save(s2, etag)
    with pytest.raises(StateConflict):
        a.save({**s1, "owner": "run-b"}, e1)                                              # a replaced owner
    assert a.load() == (s2, e2)
    assert TableCollectorState(table, "acct", "other").load() == (None, None)


# ============================================================================ step 3j: payload rows on a real table
def test_payload_rows_on_a_real_table_are_create_only_and_cleanup_is_etag_conditional(table):
    """Step 3j: the Studio writer's create-only/replay/conflict rules and settlement's ETag-conditional
    delete, against the real azure-data-tables SDK (Azurite), not the in-memory fake."""
    import hashlib
    from datetime import datetime, timedelta, timezone
    import ledger_client as lc
    import ledger_payload_rows as pr
    from ledger_worker_main import TablePayloadSource

    rows = pr.PayloadRows(table)
    cutoff = "2030-01-01T00:00:00+00:00"
    data, digest = pr.canonical_payload({"prompt": "scene 0", "duration": "15", "resolution": "720p"})
    assert rows.put("long-video", "item:a1:000", data, approval_id="a1", cutoff=cutoff) == pr.CREATED
    assert rows.put("long-video", "item:a1:000", data, approval_id="a1", cutoff=cutoff) == pr.REPLAY
    with pytest.raises(pr.PayloadConflict):
        rows.put("long-video", "item:a1:000", data + b" ", approval_id="a1", cutoff=cutoff)
    assert TablePayloadSource(table, "long-video").payload("item:a1:000") == (data, digest)
    assert hashlib.sha256(data).hexdigest() == digest

    class NeverCreated:                     # the ledger says: no item, no approval
        def __init__(self, rewrite=False):
            self.rewrite = rewrite

        def read(self, kind, body=None):
            if self.rewrite and kind == "approval":     # the row changes after cleanup read it
                e = table.get_entity("long-video", "item:a1:000")
                table.update_entity(e)
            return lc.Outcome(lc.REFUSED, code="not_found", status=422)
    later = datetime(2030, 1, 2, tzinfo=timezone.utc)
    raced = pr.cleanup_payload_rows(table, NeverCreated(rewrite=True), "long-video", clock=lambda: later)
    assert raced["raced"] == 1 and table.get_entity("long-video", "item:a1:000")
    assert pr.cleanup_payload_rows(table, NeverCreated(), "long-video",
                                   clock=lambda: later - timedelta(days=1))["kept"] == 1
    done = pr.cleanup_payload_rows(table, NeverCreated(), "long-video", clock=lambda: later)
    assert done["deleted"] == 1 and list(table.query_entities("PartitionKey eq 'long-video'")) == []
