"""Real signed dummy JWTs and HTTP route, local table only."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import socket
from types import SimpleNamespace

from azure.core.exceptions import ServiceResponseError
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
import jwt
import pytest

from api_access import JobApiAuthMiddleware
from finance_controls import scope_key
from hosted_lv_fakes import MemTable
import long_video_dev_enrollment as enroll
from paid_admission import duration_key
import project_oidc


APPROVER = "10000000-0000-0000-0000-000000000001"
OWNER = "10000000-0000-0000-0000-000000000002"
NONMEMBER = "10000000-0000-0000-0000-000000000003"
RUN = "0123456789ab"
PREFIX = "/dev/v501/enrollment/"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
BAD_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def no_network(*_a, **_k):
    pytest.fail("unexpected external request")


@pytest.fixture
def world(monkeypatch):
    for name in ("connect", "connect_ex"):
        monkeypatch.setattr(socket.socket, name, no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    issuer = f"https://login.microsoftonline.com/{enroll.DEV_TENANT}/v2.0"
    now = datetime.now(timezone.utc).replace(microsecond=0)
    values = {
        enroll.FLAG: "true", "CONTAINER_APP_NAME": f"ca-lv-api-{RUN}",
        "V501_DEV_ENROLLMENT_RUN": RUN, "V501_DEV_ENROLLMENT_PROVIDER": "synthetic",
        "V501_DEV_ENROLLMENT_SCOPE": f"/subscriptions/{enroll.DEV_SUBSCRIPTION}/resourceGroups/rg-fixture",
        "V501_DEV_ENROLLMENT_NOT_AFTER": (now + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "AZURE_STORAGE_ACCOUNT": f"stlv{RUN}", "AZURE_JOBS_TABLE": f"LvJobsS{RUN}",
        "PROJECT_OIDC_ISSUER": issuer, "PROJECT_OIDC_AUDIENCE": enroll.DEV_API,
        "PROJECT_OIDC_JWKS_URL": f"https://login.microsoftonline.com/{enroll.DEV_TENANT}/discovery/v2.0/keys",
        "STUDIO_INTAKE_PAUSED": "false", "ALLOW_UNAUTHENTICATED_DEV": "false",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("CONTAINER_APP_JOB_NAME", raising=False)
    monkeypatch.setattr(enroll, "clock", lambda: now)
    monkeypatch.setattr(enroll, "SCOTT", sha256(APPROVER.encode()).hexdigest())
    monkeypatch.setattr(enroll, "DEV_OWNER", sha256(OWNER.encode()).hexdigest())
    monkeypatch.setattr(project_oidc.CACHE, "get", lambda *_: KEY.public_key())

    storage = MemTable()
    opened = []
    @contextmanager
    def open_table():
        opened.append(True)
        yield storage
    monkeypatch.setattr(enroll, "_storage", open_table)

    def token(oid, key=KEY, **overrides):
        claims = {
            "iss": issuer, "aud": enroll.DEV_API, "tid": enroll.DEV_TENANT,
            "azp": enroll.DEV_BROWSER, "sub": f"fixture-{oid}", "scp": "access_as_user", "oid": oid,
            "iat": now - timedelta(minutes=1), "exp": now + timedelta(minutes=4),
        }
        return jwt.encode({**claims, **overrides}, key, algorithm="RS256", headers={"kid": "fixture"})

    app = FastAPI()
    app.include_router(enroll.router)
    app.add_middleware(JobApiAuthMiddleware)
    with TestClient(app) as client:
        def post(action, oid=OWNER, *, credential=None, origin=enroll.ORIGIN, **opts):
            return client.post(PREFIX + action, headers={"Authorization": "Bearer " + (credential or token(oid)),
                                                        "Origin": origin}, **opts)
        yield SimpleNamespace(client=client, token=token, post=post, table=storage,
                              opened=opened, now=now, values=values)


def test_sole_approver_then_real_owner_claim(world):
    w = world
    assert w.post("claim").status_code == 409
    assert not w.table.rows
    assert w.post("approve").status_code == 403
    assert w.post("claim", APPROVER).status_code == 403
    approval = w.post("approve", APPROVER)
    assert approval.status_code == 200
    project = approval.json()["project_id"]
    assert list(w.table.rows) == [(enroll.AUDIT, "approval")]
    with pytest.raises(project_oidc.ProjectScopeDenied, match="Unregistered"):
        project_oidc.verify_project_token(w.token(OWNER), w.table)
    assert w.post("claim", NONMEMBER).status_code == 403
    joined = w.post("claim")
    assert joined.status_code == 200, joined.text
    actor = project_oidc.verify_project_token(w.token(OWNER), w.table)
    assert joined.json() == {"state": "enrolled", "project_id": project, "owner_id": actor.user_id}
    assert enroll.owner_active(w.table, project, actor.user_id)
    assert w.table.finance(scope_key(project))["ceilingCents"] == 600
    assert w.table.finance(scope_key())["ceilingCents"] == 600
    assert w.table.finance(duration_key(project))["ceilingSeconds"] == 60
    for oid in (APPROVER, NONMEMBER):
        with pytest.raises(project_oidc.ProjectScopeDenied, match="Unregistered"):
            project_oidc.verify_project_token(w.token(oid), w.table)
    before = w.table.snapshot()
    assert w.post("claim").json()["state"] == "already_enrolled"
    assert w.post("approve", APPROVER).json()["state"] == "approved"
    assert w.table.snapshot() == before and len(w.table.batches) == 1
    assert not any("Bearer " in str(row) for row in w.table.rows.values())


@pytest.mark.parametrize(("name", "value"), [
    (enroll.FLAG, "false"),
    ("V501_DEV_ENROLLMENT_PROVIDER", "fal"),
    ("V501_DEV_ENROLLMENT_SCOPE", "/subscriptions/41fbffdc-1793-44f9-b70f-220ea8a9bc6c/resourceGroups/rg-other"),
    ("V501_DEV_ENROLLMENT_RUN", "foreign"),
    ("AZURE_STORAGE_ACCOUNT", "sttextvideo1794671698"),
    ("AZURE_JOBS_TABLE", f"LvJobsF{RUN}"),
    ("CONTAINER_APP_NAME", "other-app"),
    ("CONTAINER_APP_JOB_NAME", "some-job"),
    ("PROJECT_OIDC_AUDIENCE", "api://foreign"),
    ("PROJECT_OIDC_ISSUER", "https://other.example"),
    ("PROJECT_OIDC_JWKS_URL", "https://other.example/keys"),
    ("V501_DEV_ENROLLMENT_NOT_AFTER", "tomorrow"),
    ("ALLOW_UNAUTHENTICATED_DEV", "true"),
])
def test_wrong_scope_refused_before_storage(world, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    assert world.post("approve", APPROVER).status_code == 404
    assert not world.opened and not world.table.rows


def test_paused_gate_stays_in_force(world, monkeypatch):
    monkeypatch.setenv("STUDIO_INTAKE_PAUSED", "true")
    r = world.post("approve", APPROVER)
    assert (r.status_code, r.json()) == (503, {"detail": {"code": "studio_intake_paused"}})
    assert not world.opened


@pytest.mark.parametrize("delta", [timedelta(0), timedelta(seconds=-1), timedelta(minutes=20, seconds=1)])
def test_bounded_window(world, monkeypatch, delta):
    monkeypatch.setenv("V501_DEV_ENROLLMENT_NOT_AFTER", (world.now + delta).strftime("%Y-%m-%dT%H:%M:%SZ"))
    assert world.post("approve", APPROVER).status_code == 409
    assert not world.opened


@pytest.mark.parametrize(("changes", "status"), [
    ({"azp": "wrong-client"}, 403),
    ({"aud": "wrong-audience"}, 401),
    ({"tid": "wrong-tenant"}, 401),
    ({"iss": "https://other.example"}, 401),
    ({"scp": "User.Read"}, 403),
    ({"oid": None}, 403),
    ({"exp": 1}, 401),
    ({"key": BAD_KEY}, 401),
])
def test_signed_identity_binding(world, changes, status):
    # Pass the requested OID inside the signed claims.
    changes = dict(changes)
    oid = changes.pop("oid", APPROVER)
    r = world.post("approve", credential=world.token(oid, **changes))
    assert r.status_code == status
    assert not world.opened and not world.table.rows


def test_bad_origin_missing_duplicate_and_overriding_target(world):
    w = world
    assert w.post("approve", APPROVER, origin="http://localhost:5174").status_code == 403
    assert w.client.post(PREFIX+"approve", headers={"Origin": enroll.ORIGIN}).status_code == 401
    authorized = "Bearer " + w.token(APPROVER)
    assert w.client.post(PREFIX+"approve", headers=[
        ("Origin", enroll.ORIGIN), ("Authorization", authorized), ("Authorization", authorized)
    ]).status_code == 401
    assert w.post("approve?project=other", APPROVER).status_code == 400
    assert w.post("approve", APPROVER, json={"project_id": "other"}).status_code == 400
    assert not w.opened and not w.table.rows


def test_approval_cannot_authorize_a_different_window(world, monkeypatch):
    w = world
    assert w.post("approve", APPROVER).status_code == 200
    before = w.table.snapshot()
    monkeypatch.setenv("V501_DEV_ENROLLMENT_NOT_AFTER", (w.now + timedelta(minutes=12)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    assert w.post("approve", APPROVER).status_code == 409
    assert w.post("claim").status_code == 409
    assert w.table.snapshot() == before


def test_existing_project_not_adopted(world):
    w = world
    project = w.post("approve", APPROVER).json()["project_id"]
    w.table.create_entity({"PartitionKey": "projects", "RowKey": project, "ownerId": NONMEMBER})
    before = w.table.snapshot()
    assert w.post("claim").status_code == 409
    assert w.table.snapshot() == before


def test_preexisting_global_limit_without_bound_marker_blocks(world):
    w = world
    assert w.post("approve", APPROVER).status_code == 200
    from finance_controls import PARTITION
    w.table.create_entity({"PartitionKey": PARTITION, "RowKey": scope_key(), "ceilingCents": 600})
    assert w.post("claim").status_code == 409
    assert not w.table.batches
    with pytest.raises(project_oidc.ProjectScopeDenied):
        project_oidc.verify_project_token(w.token(OWNER), w.table)


def test_lost_limits_ack_readback_proves_only_one_commit(world):
    w = world
    assert w.post("approve", APPROVER).status_code == 200
    w.table.lose_ack_after = lambda _ops: True
    assert w.post("claim").json()["state"] == "enrolled"
    assert len(w.table.batches) == 1


def test_lost_limits_before_write_does_not_retry_or_enroll(world):
    w = world
    assert w.post("approve", APPROVER).status_code == 200
    w.table.drop_before = lambda _ops: True
    r = w.post("claim")
    assert r.status_code == 409 and "limits_unconfirmed" in r.text
    assert not w.table.batches
    with pytest.raises(project_oidc.ProjectScopeDenied):
        project_oidc.verify_project_token(w.token(OWNER), w.table)
    assert ("projects", enroll.configuration().project) not in w.table.rows
    after = w.table.snapshot()
    r = w.post("claim", credential=w.token(OWNER, sub="changed-subject"))
    assert r.status_code == 409 and w.table.snapshot() == after


def test_unacknowledged_approval_uses_readback_without_retry(world, monkeypatch):
    w = world
    original = w.table.create_entity
    calls = []
    def uncertain(*, entity, **kw):
        calls.append(entity["RowKey"])
        assert kw["retry_total"] == 0
        original(entity=entity, **kw)
        raise ServiceResponseError("dummy diagnostic must not appear")
    monkeypatch.setattr(w.table, "create_entity", uncertain)
    r = w.post("approve", APPROVER)
    assert r.status_code == 200 and calls == ["approval"]
    assert "dummy diagnostic" not in r.text


def test_deactivated_mapping_is_not_recreated(world):
    w = world
    assert w.post("approve", APPROVER).status_code == 200
    assert w.post("claim").status_code == 200
    mapping = next(row for key, row in w.table.rows.items() if key[0] == "project-oidc-users")
    mapping["active"] = False
    before = w.table.snapshot()
    assert w.post("claim").status_code == 403
    assert w.table.snapshot() == before


def test_tampered_approval_never_authorizes_any_owner(world):
    w = world
    assert w.post("approve", APPROVER).status_code == 200
    w.table.rows[(enroll.AUDIT, "approval")]["ownerObjectDigest"] = "f" * 64
    before = w.table.snapshot()
    assert w.post("claim").status_code == 409
    assert w.table.snapshot() == before


def test_concurrent_subject_claims_only_one_can_win(world, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    w = world
    assert w.post("approve", APPROVER).status_code == 200
    original = w.table.create_entity
    shared_gate = Barrier(2)
    def synchronize_claim(*, entity, **kw):
        if entity["PartitionKey"] == enroll.AUDIT and entity["RowKey"] == "claim":
            shared_gate.wait(timeout=10)
        return original(entity=entity, **kw)
    monkeypatch.setattr(w.table, "create_entity", synchronize_claim)

    tokens = [w.token(OWNER, sub=f"fixture-{i}") for i in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda token: w.post("claim", credential=token), tokens))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert sum(partition == "projects" for partition, _ in w.table.rows) == 1
    assert sum(partition == "project-oidc-users" for partition, _ in w.table.rows) == 1
    assert len(w.table.batches) == 1


def test_cutoff_between_durable_approval_and_claim_holds(world, monkeypatch):
    w = world
    assert w.post("approve", APPROVER).status_code == 200
    before = w.table.snapshot()
    monkeypatch.setattr(enroll, "clock", lambda: w.now + timedelta(minutes=10))
    assert w.post("claim").status_code == 409
    assert w.table.snapshot() == before
