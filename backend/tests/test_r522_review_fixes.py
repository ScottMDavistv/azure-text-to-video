"""Release 5.2.2: fixes for the ChatGPT review of ed6f317 (backend, offline).

M1 the pilot cannot fall back to the live jobs table; mismatched ledgers hold.
M2 one validator for API, hosted roles and setup; setup refuses source aliases.
M3 setup reports "provisioned" only with its own audit row for this execution.
L2 split mode refuses a missing, null or aliased owner port.
L3 setup refuses the legacy one-clip lane flags.
"""

from contextlib import ExitStack
from uuid import UUID

from fastapi import HTTPException
import pytest

import long_video_hosted as hosted
import long_video_ledger_setup as setup
import long_video_routes as routes
import long_video_worker as worker
from finance_controls import PARTITION
from hosted_lv_fakes import MemTable
from long_video_storage_names import (
    REQUIRE_SPLIT_ENV, StorageNamesInvalid, split_required, table_names,
)
from test_long_video_hosted import approve, world  # noqa: F401  (world is a fixture)
from test_r522_ledger_setup import ENV as SETUP_ENV, owners_table
from test_r522_ledger_split import JOBS, LEDGER, _role_env, split  # noqa: F401  (split is a fixture)

SOURCES = "LvSrcF0123456789ab"


def _api_env(monkeypatch, **values):
    for key in ("AZURE_JOBS_TABLE", routes.LEDGER_TABLE_ENV, "V50_LONG_VIDEO_SOURCE_TABLE", REQUIRE_SPLIT_ENV):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(routes, "JOBS_TABLE", JOBS)
    for key, value in {"AZURE_JOBS_TABLE": JOBS, **values}.items():
        monkeypatch.setenv(key, value)


# --------------------------------------------------------------------------
# M1: the pilot requirement refuses instead of falling back
# --------------------------------------------------------------------------

@pytest.mark.parametrize("values", [
    {REQUIRE_SPLIT_ENV: "true"},                                              # no ledger
    {REQUIRE_SPLIT_ENV: "true", routes.LEDGER_TABLE_ENV: LEDGER},             # no source table
    {REQUIRE_SPLIT_ENV: "yes", routes.LEDGER_TABLE_ENV: LEDGER,
     "V50_LONG_VIDEO_SOURCE_TABLE": SOURCES},                                 # malformed requirement
    {REQUIRE_SPLIT_ENV: "TRUE"},
])
def test_api_pilot_requirement_refuses_the_jobs_table_fallback(monkeypatch, values):
    _api_env(monkeypatch, **values)
    with pytest.raises(HTTPException) as caught:
        routes._ledger_table_name()
    assert caught.value.status_code == 503 and caught.value.detail == {"code": "reservation_storage_unavailable"}

    def never(*_a, **_k):
        pytest.fail("storage opened")
    monkeypatch.setattr(routes, "_reservation_table", never)
    with pytest.raises(HTTPException):
        with routes._ledger_tables():
            pass


def test_api_pilot_requirement_with_all_three_names_uses_the_ledger(monkeypatch):
    _api_env(monkeypatch, **{REQUIRE_SPLIT_ENV: "true", routes.LEDGER_TABLE_ENV: LEDGER,
                             "V50_LONG_VIDEO_SOURCE_TABLE": SOURCES})
    assert routes._ledger_table_name() == LEDGER


@pytest.mark.parametrize("requirement", [None, "", "false"])
def test_api_without_the_requirement_keeps_the_5_2_1_fallback(monkeypatch, requirement):
    _api_env(monkeypatch, **({} if requirement is None else {REQUIRE_SPLIT_ENV: requirement}))
    assert routes._ledger_table_name() is None


@pytest.mark.parametrize("more", [
    {REQUIRE_SPLIT_ENV: "true"},
    {REQUIRE_SPLIT_ENV: "1", hosted.LEDGER_TABLE_ENV: LEDGER},
])
def test_roles_pilot_requirement_refuses_the_jobs_table_fallback(more):
    for role in hosted.ROLES:
        with pytest.raises(hosted.HostedHeld, match="^storage_configuration_invalid$"):
            hosted.role_config(role, _role_env(role, **more))


def test_roles_pilot_requirement_with_the_ledger_is_accepted():
    for role in hosted.ROLES:
        cfg = hosted.role_config(role, _role_env(role, **{REQUIRE_SPLIT_ENV: "true", hosted.LEDGER_TABLE_ENV: LEDGER}))
        assert (cfg.jobs_table, cfg.owner_table) == (LEDGER, JOBS)


def test_a_job_on_a_different_ledger_than_the_api_holds_before_any_dispatch(split):
    """The API reserved in LEDGER; a job configured with another valid ledger name
    finds no approved quote there and holds, writing nothing and sending nothing."""
    w = split
    approve(w)
    other = MemTable()
    env = w.role_env("worker", **{hosted.LEDGER_TABLE_ENV: "LvLedgerOther01", "AZURE_JOBS_TABLE": JOBS,
                                  REQUIRE_SPLIT_ENV: "true"})
    import job_timeline
    with job_timeline.worker_channel() as channel:
        result = worker.run("worker", env=env, ports=(other, w.sources, w.container, None, w.owners),
                            budget_s=1, poll_s=0, sleep=lambda _s: None, sink=channel)
    assert result["state"] == "held" and result["reason"] == "parent_hold_unverified"
    assert other.rows == {} and other.batches == [] and w.container.objects == {} and w.container.uploads == 0
    assert not [k for k in w.sources.rows if k[0] == hosted.SYNTHETIC_PARTITION]  # nothing sent


# --------------------------------------------------------------------------
# M2: one validator; setup refuses aliases before opening storage
# --------------------------------------------------------------------------

_COLLISIONS = [
    {"V50_LONG_VIDEO_SOURCE_TABLE": LEDGER.lower()},
    {"V50_LONG_VIDEO_SOURCE_TABLE": LEDGER.upper()},
    {hosted.LEDGER_TABLE_ENV: SOURCES.swapcase()},
    {hosted.LEDGER_TABLE_ENV: JOBS.lower()},
    {"V50_LONG_VIDEO_SOURCE_TABLE": JOBS.swapcase()},
    {hosted.LEDGER_TABLE_ENV: "bad-name"},
    {hosted.LEDGER_TABLE_ENV: ""},
]


@pytest.mark.parametrize("more", _COLLISIONS)
def test_setup_refuses_aliases_before_opening_storage(more):
    env = {**SETUP_ENV, "AZURE_JOBS_TABLE": JOBS, hosted.LEDGER_TABLE_ENV: LEDGER,
           "V50_LONG_VIDEO_SOURCE_TABLE": SOURCES, **more}
    lines = []

    def no_storage(_cfg):
        pytest.fail("storage opened")
    assert setup.main(["--run"], env=env, open_tables=no_storage, say=lines.append) == 2
    assert lines[0]["reason"] == "storage_configuration_invalid"


@pytest.mark.parametrize("drop", ["V50_LONG_VIDEO_SOURCE_TABLE", REQUIRE_SPLIT_ENV, hosted.LEDGER_TABLE_ENV])
def test_setup_requires_all_three_names_and_the_pilot_requirement(drop):
    env = {k: v for k, v in SETUP_ENV.items() if k != drop}
    lines = []
    assert setup.main(["--check"], env=env, say=lines.append) == 2
    assert lines[0]["reason"] == "storage_configuration_invalid"


@pytest.mark.parametrize("more", _COLLISIONS)
def test_api_roles_and_setup_agree_on_every_collision(monkeypatch, more):
    base = {"AZURE_JOBS_TABLE": JOBS, hosted.LEDGER_TABLE_ENV: LEDGER, "V50_LONG_VIDEO_SOURCE_TABLE": SOURCES,
            REQUIRE_SPLIT_ENV: "true", **more}
    _api_env(monkeypatch, **base)
    with pytest.raises(HTTPException):
        routes._ledger_table_name()
    for role in hosted.ROLES:
        with pytest.raises(hosted.HostedHeld):
            hosted.role_config(role, _role_env(role, **base))
    with pytest.raises(setup.SetupHeld):
        setup.setup_config({**SETUP_ENV, **base})


def test_validator_accepts_only_distinct_valid_names():
    assert table_names({"AZURE_JOBS_TABLE": JOBS}) == (JOBS, None, None)
    assert table_names({"AZURE_JOBS_TABLE": JOBS, hosted.LEDGER_TABLE_ENV: LEDGER,
                        "V50_LONG_VIDEO_SOURCE_TABLE": SOURCES}) == (JOBS, LEDGER, SOURCES)
    for env in ({"AZURE_JOBS_TABLE": JOBS, REQUIRE_SPLIT_ENV: "true"},
                {"AZURE_JOBS_TABLE": JOBS, hosted.LEDGER_TABLE_ENV: JOBS.lower()},
                {"AZURE_JOBS_TABLE": "x"}):
        with pytest.raises(StorageNamesInvalid):
            table_names(env)
    with pytest.raises(StorageNamesInvalid):
        split_required({REQUIRE_SPLIT_ENV: "True"})


# --------------------------------------------------------------------------
# M3: only this run's own audit row proves that it created anything
# --------------------------------------------------------------------------

def _run_setup(ledger, owners, env=SETUP_ENV):
    lines = []
    code = setup.main(["--run"], env=env, open_tables=lambda cfg: (ExitStack(), ledger, owners), say=lines.append)
    return code, lines[0]


def _audits(ledger):
    return [r for (p, k), r in ledger.rows.items() if p == PARTITION and k.startswith("audit:")]


def test_racing_setups_only_the_committer_reports_provisioned():
    ledger, owners = MemTable(), owners_table()
    rival = {**SETUP_ENV, "CONTAINER_APP_JOB_EXECUTION_NAME": "job-v522-lv-setup-rival01"}
    results = {}

    def rival_commits_first(_ops):
        results["rival"] = _run_setup(ledger, owners, rival)

    ledger.before_batch = rival_commits_first
    code, line = _run_setup(ledger, owners)
    rival_code, rival_line = results["rival"]
    assert (rival_code, rival_line["state"], rival_line["execution"]) == (0, "provisioned", "job-v522-lv-setup-rival01")
    assert (code, line["state"]) == (0, "already_provisioned")
    assert line["limits"] == {"project": "existing", "global": "existing", "duration": "existing"}
    assert "operation" not in line and "execution" not in line
    audits = _audits(ledger)
    assert len(audits) == 1 and audits[0]["executionName"] == "job-v522-lv-setup-rival01"
    assert len(ledger.batches) == 1


def test_provisioned_names_this_operation_and_execution():
    ledger = MemTable()
    code, line = _run_setup(ledger, owners_table())
    (audit,) = _audits(ledger)
    assert (code, line["state"], line["execution"]) == (0, "provisioned", SETUP_ENV["CONTAINER_APP_JOB_EXECUTION_NAME"])
    assert audit["RowKey"] == "audit:" + line["operation"]
    assert audit["executionName"] == line["execution"]


def test_lost_acknowledgment_still_reports_provisioned_from_its_own_audit_row():
    ledger = MemTable()
    ledger.lose_ack_after = lambda _ops: True
    code, line = _run_setup(ledger, owners_table())
    assert (code, line["state"]) == (0, "provisioned") and len(ledger.batches) == 1 and len(_audits(ledger)) == 1


class _AuditReadFails(MemTable):
    def get_entity(self, partition_key, row_key, **kw):
        if row_key.startswith("audit:"):
            from azure.core.exceptions import ServiceResponseError
            raise ServiceResponseError("fixture audit read lost")
        return super().get_entity(partition_key=partition_key, row_key=row_key, **kw)


def test_an_unreadable_audit_row_holds_without_a_second_write():
    ledger = _AuditReadFails()
    code, line = _run_setup(ledger, owners_table())
    assert (code, line["state"], line["reason"]) == (2, "held", "setup_outcome_unverified")
    assert len(ledger.batches) == 1


class _AuditTampered(MemTable):
    def get_entity(self, partition_key, row_key, **kw):
        row = super().get_entity(partition_key=partition_key, row_key=row_key, **kw)
        if row_key.startswith("audit:"):
            row = {**row, "executionName": "job-someone-else"}
        return row


def test_an_audit_row_for_another_execution_holds():
    ledger = _AuditTampered()
    code, line = _run_setup(ledger, owners_table())
    assert (code, line["state"], line["reason"]) == (2, "held", "setup_receipt_mismatch")


# --------------------------------------------------------------------------
# L2: split mode refuses a missing, null or aliased owner port
# --------------------------------------------------------------------------

@pytest.mark.parametrize("pick", ["none", "ledger", "sources"])
def test_split_runner_refuses_null_or_aliased_owner_ports(split, pick):
    w = split
    approve(w)
    owners = {"none": None, "ledger": w.jobs, "sources": w.sources}[pick]
    env = w.role_env("worker", **{hosted.LEDGER_TABLE_ENV: LEDGER, "AZURE_JOBS_TABLE": JOBS})
    with pytest.raises(ValueError, match="ports"):
        worker.run("worker", env=env, ports=(w.jobs, w.sources, w.container, None, owners), budget_s=1,
                   poll_s=0, sleep=lambda _s: None)


@pytest.mark.parametrize("pick", ["none", "ledger", "sources"])
def test_split_helpers_refuse_null_or_aliased_owner_ports(split, pick):
    w = split
    approve(w)
    cfg = hosted.role_config("worker", w.role_env("worker", **{hosted.LEDGER_TABLE_ENV: LEDGER,
                                                               "AZURE_JOBS_TABLE": JOBS}))
    owners = {"none": None, "ledger": w.jobs, "sources": w.sources}[pick]
    with pytest.raises(hosted.HostedHeld, match="^owner_table_required$"):
        worker._owner_port(cfg, w.jobs, owners, w.sources)
    assert worker._owner_port(cfg, w.jobs, w.owners, w.sources) is w.owners


def test_shared_mode_owner_port_is_unchanged(world):  # noqa: F811
    approve(world)
    cfg = hosted.role_config("worker", world.role_env("worker"))
    assert cfg.owner_table is None
    assert worker._owner_port(cfg, world.jobs, None) is world.jobs


# --------------------------------------------------------------------------
# L3: setup refuses the legacy one-clip lanes
# --------------------------------------------------------------------------

@pytest.mark.parametrize("flag", hosted.LEGACY_LANE_FLAGS)
def test_setup_refuses_every_legacy_lane_flag(flag):
    lines = []
    assert setup.main(["--check"], env={**SETUP_ENV, flag: "true"}, say=lines.append) == 2
    assert lines[0]["reason"] == "ledger_setup_isolation_refused"
