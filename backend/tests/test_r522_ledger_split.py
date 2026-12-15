"""Release 5.2.2 C1: a separate long-video ledger table (offline).

With V52_LONG_VIDEO_LEDGER_TABLE set, every quote, reservation, cancel,
attempt, settlement and publication row goes to that table, and the jobs table
(history, projects, memberships) is only read for owner checks. The jobs table
here refuses every write, so a single write anywhere in the full API → worker →
settlement → assembly → export run fails the test.
"""

from contextlib import contextmanager, nullcontext
from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID

from fastapi import HTTPException
import pytest

import long_video_hosted as hosted
import long_video_routes as routes
import long_video_worker as worker
from hosted_lv_fakes import MemTable
from test_long_video_hosted import (  # noqa: F401  (world is a fixture)
    ACCOUNT, CONTAINER, NEEDS_FFMPEG, OTHER_H, OWNER, OWNER_H, PROJECT, approve, money, plan, probe, world,
)

JOBS, LEDGER = "VideoJobs", "LvLedgerF0123456789ab"
_LIVE_PARTITIONS = ("projects", f"project-members:{PROJECT}")


class ReadOnlyTable(MemTable):
    """The live jobs table: reads only. Any write fails the test immediately."""

    def _refuse(self, *_a, **_k):
        pytest.fail("a long-video path wrote to the live jobs table")

    create_entity = update_entity = upsert_entity = delete_entity = submit_transaction = _refuse


def _split_tables(seeded):
    owners, ledger = ReadOnlyTable(), MemTable()
    for key, row in seeded.rows.items():
        target = owners if key[0] in _LIVE_PARTITIONS else ledger
        target.rows[key], target.versions[key] = dict(row), seeded.versions[key]
    return owners, ledger


@pytest.fixture
def split(world, monkeypatch):
    """The shared hosted world, with project and membership rows only in the
    read-only jobs table and finance rows only in the ledger."""
    w = world
    w.owners, w.jobs = _split_tables(w.jobs)
    monkeypatch.setenv("AZURE_JOBS_TABLE", JOBS)
    monkeypatch.setenv(routes.LEDGER_TABLE_ENV, LEDGER)
    monkeypatch.setattr(routes, "JOBS_TABLE", JOBS)
    monkeypatch.setattr(routes, "_reservation_table",
                        lambda ledger_name=None: nullcontext(w.jobs if ledger_name == LEDGER else w.owners))
    monkeypatch.setattr(routes, "get_jobs_table_client", lambda: w.owners)
    return w


def run_split(w, role, **more):
    env = w.role_env(role, **{hosted.LEDGER_TABLE_ENV: LEDGER, "AZURE_JOBS_TABLE": JOBS, **more})
    ports = {"worker": (w.jobs, w.sources, w.container, None, w.owners),
             "settlement": (w.jobs, w.sources, None, None, w.owners),
             "assembly": (w.jobs, w.sources, w.container, w.container.guarded, w.owners)}[role]
    import job_timeline
    with job_timeline.worker_channel() as channel:
        return worker.run(role, env=env, ports=ports, budget_s=20, poll_s=0, sleep=lambda _s: None, sink=channel)


def restart(w):
    w.jobs = w.jobs.restore(w.jobs.snapshot())
    w.sources = w.sources.restore(w.sources.snapshot())


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["", "VideoJobs", "videojobs", "VIDEOJOBS", "1bad", "a-b", "x" * 64])
def test_api_refuses_a_ledger_that_is_missing_or_the_jobs_table(monkeypatch, value):
    monkeypatch.setenv("AZURE_JOBS_TABLE", JOBS)
    monkeypatch.setattr(routes, "JOBS_TABLE", JOBS)
    monkeypatch.setenv(routes.LEDGER_TABLE_ENV, value)
    with pytest.raises(HTTPException) as err:
        routes._ledger_table_name()
    assert (err.value.status_code, err.value.detail) == (503, {"code": "reservation_storage_unavailable"})


def test_api_without_the_setting_keeps_the_shared_5_2_1_table(monkeypatch):
    monkeypatch.delenv(routes.LEDGER_TABLE_ENV, raising=False)
    assert routes._ledger_table_name() is None


@pytest.fixture
def opened(monkeypatch):
    """Record which tables the API opens, with which account and identity."""
    calls = []
    client = str(UUID(int=0x9100))
    monkeypatch.setenv("AZURE_STORAGE_ACCOUNT", ACCOUNT)
    monkeypatch.setenv("AZURE_JOBS_TABLE", JOBS)
    monkeypatch.setenv("AZURE_CLIENT_ID", client)
    monkeypatch.setattr(routes, "STORAGE_ACCOUNT", ACCOUNT)
    monkeypatch.setattr(routes, "JOBS_TABLE", JOBS)

    class Credential:
        def __init__(self, client_id):
            assert client_id == client

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    @contextmanager
    def table(*, endpoint, table_name, credential):
        assert endpoint == f"https://{ACCOUNT}.table.core.windows.net" and isinstance(credential, Credential)
        calls.append(table_name)
        yield SimpleNamespace(name=table_name)

    monkeypatch.setattr(routes, "ManagedIdentityCredential", Credential)
    monkeypatch.setattr(routes, "guarded_table_client", table)
    return calls


def test_api_opens_the_jobs_table_for_owners_and_the_ledger_for_rows(monkeypatch, opened):
    monkeypatch.setenv(routes.LEDGER_TABLE_ENV, LEDGER)
    with routes._ledger_tables() as (owners, ledger):
        assert (owners.name, ledger.name) == (JOBS, LEDGER)
    assert opened == [JOBS, LEDGER]


def test_api_shared_mode_opens_one_table_for_both(monkeypatch, opened):
    monkeypatch.delenv(routes.LEDGER_TABLE_ENV, raising=False)
    with routes._ledger_tables() as (owners, ledger):
        assert owners is ledger and owners.name == JOBS
    assert opened == [JOBS]


@pytest.mark.parametrize("name", [JOBS, JOBS.upper(), JOBS.lower()])
def test_api_ledger_open_refuses_the_jobs_table_even_if_called_directly(opened, name):
    with pytest.raises(HTTPException) as err, routes._reservation_table(name):
        pass
    assert err.value.status_code == 503 and opened == []


def _role_env(role, **more):
    env = {"ENABLE_V50_LONG_VIDEO_QUOTES": "true", "ENABLE_V50_LONG_VIDEO_RESERVATIONS": "true",
           "V50_LONG_VIDEO_ROLE": role, hosted.ROLE_FLAGS[role]: "true", "AZURE_STORAGE_ACCOUNT": ACCOUNT,
           "AZURE_JOBS_TABLE": JOBS, "V50_LONG_VIDEO_SOURCE_TABLE": "LvSrcF0123456789ab",
           "V50_LONG_VIDEO_CONTAINER": CONTAINER, "AZURE_CLIENT_ID": str(UUID(int=0x9001)),
           "V50_LONG_VIDEO_PROJECT_ID": PROJECT, "V50_LONG_VIDEO_OWNER_ID": OWNER,
           "V50_LONG_VIDEO_QUOTE_ID": str(UUID(int=0x77)), "V50_LONG_VIDEO_QUOTE_DIGEST": "a" * 64}
    if role != "assembly":
        env["V50_LONG_VIDEO_PROVIDER"] = "synthetic"
    env.update(more)
    return env


@pytest.mark.parametrize("role", hosted.ROLES)
def test_roles_write_the_ledger_and_read_owners_from_the_jobs_table(role):
    cfg = hosted.role_config(role, _role_env(role, **{hosted.LEDGER_TABLE_ENV: LEDGER}))
    assert (cfg.jobs_table, cfg.owner_table) == (LEDGER, JOBS)
    shared = hosted.role_config(role, _role_env(role))
    assert (shared.jobs_table, shared.owner_table) == (JOBS, None)


@pytest.mark.parametrize("more", [
    {hosted.LEDGER_TABLE_ENV: ""},
    {hosted.LEDGER_TABLE_ENV: JOBS},
    {hosted.LEDGER_TABLE_ENV: JOBS.lower()},
    {hosted.LEDGER_TABLE_ENV: "LvSrcF0123456789ab"},
    {hosted.LEDGER_TABLE_ENV: "lvsrcf0123456789AB"},
    {hosted.LEDGER_TABLE_ENV: "bad-name"},
    {"V50_LONG_VIDEO_SOURCE_TABLE": JOBS.upper()},
])
def test_roles_refuse_a_ledger_that_collides_with_another_table(more):
    for role in hosted.ROLES:
        with pytest.raises(hosted.HostedHeld, match="^storage_configuration_invalid$"):
            hosted.role_config(role, _role_env(role, **more))


def test_role_storage_opens_the_jobs_table_only_for_owner_reads(monkeypatch):
    opened = []

    @contextmanager
    def table(*, endpoint, table_name, credential):
        opened.append(table_name)
        yield SimpleNamespace(name=table_name)

    import azure.identity
    import deadline_send
    monkeypatch.setattr(deadline_send, "guarded_table_client", table)
    monkeypatch.setattr(azure.identity, "ManagedIdentityCredential", lambda client_id: nullcontext("cred"))
    cfg = hosted.role_config("settlement", _role_env("settlement", **{hosted.LEDGER_TABLE_ENV: LEDGER}))
    with hosted.open_tables(cfg) as (ledger, sources, credential, owners):
        assert (ledger.name, sources.name, owners.name, credential) == (LEDGER, "LvSrcF0123456789ab", JOBS, "cred")
    shared = hosted.role_config("settlement", _role_env("settlement"))
    with hosted.open_tables(shared) as (ledger, _sources, _credential, owners):
        assert owners is ledger and ledger.name == JOBS


# --------------------------------------------------------------------------
# Full run with a read-only jobs table
# --------------------------------------------------------------------------

@NEEDS_FFMPEG
def test_full_run_writes_only_the_ledger_and_never_the_jobs_table(split):
    w = split
    live_before = (dict(w.owners.rows), dict(w.owners.versions))
    q = approve(w)
    assert money(w.jobs) == (0, 600, 0, 60)
    assert not any(k[0] in _LIVE_PARTITIONS for k in w.jobs.rows)    # The ledger holds no memberships.

    status = w.client.get(f"/projects/{PROJECT}/long-video/quotes/{q['quote_id']}", headers=OWNER_H)
    assert status.status_code == 200, status.text
    assert run_split(w, "worker")["state"] == "shots_complete" and len(w.sends()) == 6
    restart(w)
    assert run_split(w, "settlement")["state"] == "all_settled" and money(w.jobs) == (600, 0, 60, 0)
    restart(w)
    published = run_split(w, "assembly")
    assert published["state"] == "published", published

    url = f"/projects/{PROJECT}/long-video/quotes/{q['quote_id']}/export"
    full = w.client.get(url, headers=OWNER_H)
    assert full.status_code == 200 and sha256(full.content).hexdigest() == published["sha256"]
    out = w.tmp / "split.mp4"
    out.write_bytes(full.content)
    assert abs(float(probe(out)["format"]["duration"]) - 60) < 0.05
    reads = len(w.container.reads)
    for headers, code in (({}, 401), (OTHER_H, 403)):
        assert w.client.get(url, headers=headers).status_code == code
    assert len(w.container.reads) == reads
    stop = w.client.get(f"/projects/{PROJECT}/long-video/quotes/{q['quote_id']}/cancel", headers=OWNER_H)
    assert stop.status_code == 200, stop.text

    assert (dict(w.owners.rows), dict(w.owners.versions)) == live_before
    assert any(k[0].startswith("long-exports") for k in w.jobs.rows)


def test_owner_checks_come_from_the_jobs_table_not_the_ledger(split):
    w = split
    q = approve(w)
    # A membership planted in the ledger authorizes nothing ...
    member = (f"project-members:{PROJECT}", f"member:{OWNER}")
    w.jobs.rows[member], w.jobs.versions[member] = dict(w.owners.rows[member]), 1
    # ... and removing the owner from the jobs table stops admission at once.
    del w.owners.rows[member], w.owners.versions[member]
    held = run_split(w, "worker")
    assert (held["state"], held["reason"]) == ("held", "admission_refused") and w.sends() == []
    again = w.client.post(f"/projects/{PROJECT}/long-video/quotes", json=plan(), headers=OWNER_H)
    assert again.status_code == 403
    assert w.client.get(f"/projects/{PROJECT}/long-video/quotes/{q['quote_id']}",
                        headers=OWNER_H).status_code == 403


def test_owner_stop_in_split_mode_releases_from_the_ledger_only(split):
    w = split
    q = approve(w)
    stop = w.client.post(f"/projects/{PROJECT}/long-video/quotes/{q['quote_id']}/cancel", headers=OWNER_H)
    assert stop.status_code == 200, stop.text
    assert money(w.jobs) == (0, 0, 0, 0)
    assert run_split(w, "worker")["state"] == "cancelled" and w.sends() == []


def test_api_ledger_may_not_be_the_source_table(monkeypatch):
    monkeypatch.setenv("AZURE_JOBS_TABLE", JOBS)
    monkeypatch.setattr(routes, "JOBS_TABLE", JOBS)
    monkeypatch.setenv("V50_LONG_VIDEO_SOURCE_TABLE", "LvSrcF0123456789ab")
    monkeypatch.setenv(routes.LEDGER_TABLE_ENV, "lvsrcf0123456789AB")
    with pytest.raises(HTTPException):
        routes._ledger_table_name()


def test_split_roles_refuse_harness_ports_without_an_owner_table(split):
    w = split
    approve(w)
    env = w.role_env("worker", **{hosted.LEDGER_TABLE_ENV: LEDGER, "AZURE_JOBS_TABLE": JOBS})
    with pytest.raises(ValueError):
        worker.run("worker", env=env, ports=(w.jobs, w.sources, w.container, None), budget_s=1, poll_s=0,
                   sleep=lambda _s: None)
