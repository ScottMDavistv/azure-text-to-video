"""Release 5.2.2 C2: token-free, create-once pilot limits in the long-video ledger (offline)."""

import json
import os
from pathlib import Path
import subprocess
import sys
from contextlib import ExitStack
from uuid import UUID

import pytest

import long_video_ledger_setup as setup
from finance_controls import PARTITION, scope_key
from hosted_lv_fakes import MemTable
from paid_admission import duration_key
from test_r522_ledger_split import ReadOnlyTable

BACKEND = Path(__file__).resolve().parents[1]
PROJECT, OWNER, OTHER = (str(UUID(int=0x5220 + i)) for i in range(3))
JOBS, LEDGER, SOURCES = "StudioLiveJobs", "LvLedgerF0123456789ab", "LvSrcF0123456789ab"
ENV = {setup.ENABLE_FLAG: "true", "AZURE_STORAGE_ACCOUNT": "stvrfixture", "AZURE_JOBS_TABLE": JOBS,
       setup.LEDGER_TABLE_ENV: LEDGER, "V50_LONG_VIDEO_SOURCE_TABLE": SOURCES,
       "V52_LONG_VIDEO_REQUIRE_LEDGER_SPLIT": "true", "AZURE_CLIENT_ID": str(UUID(int=0x9500)),
       "V50_LONG_VIDEO_PROJECT_ID": PROJECT, "V50_LONG_VIDEO_OWNER_ID": OWNER,
       "CONTAINER_APP_JOB_EXECUTION_NAME": "job-v522-lv-setup-abc1234"}


def owners_table(owner=OWNER, status="active", role="owner"):
    t = ReadOnlyTable()
    t.rows[("projects", PROJECT)] = {"PartitionKey": "projects", "RowKey": PROJECT, "name": "pilot",
                                     "ownerId": OWNER, "status": status}
    t.rows[(f"project-members:{PROJECT}", f"member:{owner}")] = {
        "PartitionKey": f"project-members:{PROJECT}", "RowKey": f"member:{owner}", "role": role}
    t.versions = {k: 1 for k in t.rows}
    return t


def run(ledger, owners, *mode, env=None):
    lines = []
    code = setup.main(list(mode or ["--run"]), env=ENV if env is None else env,
                      open_tables=lambda cfg: (ExitStack(), ledger, owners), say=lines.append)
    assert len(lines) == 1
    return code, lines[0]


def limits(ledger):
    p, g, d = (ledger.rows.get((PARTITION, k)) for k in (scope_key(PROJECT), scope_key(), duration_key(PROJECT)))
    return p, g, d


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

def test_default_configuration_refuses_without_storage():
    def no_storage(_cfg):
        pytest.fail("storage opened")
    lines = []
    assert setup.main(["--run"], env={}, open_tables=no_storage, say=lines.append) == 2
    assert lines == [{"role": "ledger-setup", "state": "refused", "reason": "ledger_setup_disabled",
                      "ceiling_cents": 1200, "ceiling_seconds": 120}]


@pytest.mark.parametrize("more,code", [
    *[({flag: "true"}, "ledger_setup_isolation_refused") for flag in setup._REFUSED_FLAGS],
    *[({key: "x"}, "ledger_setup_isolation_refused") for key in setup._REFUSED_PRESENT],
    ({setup.LEDGER_TABLE_ENV: JOBS}, "storage_configuration_invalid"),
    ({setup.LEDGER_TABLE_ENV: JOBS.lower()}, "storage_configuration_invalid"),
    ({setup.LEDGER_TABLE_ENV: ""}, "storage_configuration_invalid"),
    ({setup.LEDGER_TABLE_ENV: None}, "storage_configuration_invalid"),
    ({"AZURE_JOBS_TABLE": None}, "storage_configuration_invalid"),
    ({"AZURE_STORAGE_ACCOUNT": "Bad_Account"}, "storage_configuration_invalid"),
    ({"AZURE_CLIENT_ID": "not-a-uuid"}, "storage_configuration_invalid"),
    ({"V50_LONG_VIDEO_PROJECT_ID": "x"}, "binding_invalid"),
    ({"V50_LONG_VIDEO_OWNER_ID": str(UUID(int=0))}, "binding_invalid"),
    ({setup.ENABLE_FLAG: "TRUE"}, "ledger_setup_disabled"),
])
def test_configuration_refusals(more, code):
    env = {k: v for k, v in {**ENV, **more}.items() if v is not None}
    with pytest.raises(setup.SetupHeld, match=f"^{code}$"):
        setup.setup_config(env)


def test_check_mode_validates_without_opening_storage():
    lines = []
    code = setup.main(["--check"], env=ENV, open_tables=lambda _c: pytest.fail("storage opened"),
                      say=lines.append)
    assert code == 0 and lines[0]["state"] == "configuration_ok"


def test_cli_default_environment_is_refused():
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ENABLE_V5", "V5", "FAL_", "AZURE_"))}
    for mode in ("--check", "--run"):
        done = subprocess.run([sys.executable, "long_video_ledger_setup.py", mode], cwd=BACKEND, env=env,
                              capture_output=True, text=True, timeout=60)
        assert done.returncode == 2 and json.loads(done.stdout)["reason"] == "ledger_setup_disabled"


# --------------------------------------------------------------------------
# Provisioning
# --------------------------------------------------------------------------

def test_fresh_ledger_gets_exactly_the_three_reviewed_limits_once():
    ledger, owners = MemTable(), owners_table()
    code, line = run(ledger, owners)
    assert (code, line["state"], line["limits"]) == (0, "provisioned",
                                                      {"project": "created", "global": "created",
                                                       "duration": "created"})
    p, g, d = limits(ledger)
    for row in (p, g):
        assert {k: row[k] for k in ("ceilingCents", "reservedCents", "spentCents", "currency", "schemaVersion")} == {
            "ceilingCents": 1200, "reservedCents": 0, "spentCents": 0, "currency": "USD", "schemaVersion": 1}
    assert (d["ceilingSeconds"], d["reservedSeconds"], d["usedSeconds"]) == (120, 0, 0)
    audits = [r for k, r in ledger.rows.items() if k[1].startswith("audit:")]
    assert len(audits) == 1 and audits[0]["eventType"] == "long_video_pilot_limits_provisioned"
    assert (audits[0]["projectId"], audits[0]["ownerId"], audits[0]["executionName"]) == (
        PROJECT, OWNER, "job-v522-lv-setup-abc1234")
    assert len(ledger.batches) == 1 and len(ledger.rows) == 4

    # A second run reads back and writes nothing.
    code, line = run(ledger, owners)
    assert (code, line["state"]) == (0, "already_provisioned") and len(ledger.batches) == 1


@pytest.mark.parametrize("owners", [
    owners_table(owner=OTHER), owners_table(status="archived"), owners_table(role="editor"),
])
def test_only_the_active_projects_owner_may_be_bound(owners):
    ledger = MemTable()
    code, line = run(ledger, owners)
    assert (code, line["state"], line["reason"]) == (2, "held", "owner_required") and ledger.rows == {}


def test_an_existing_different_limit_is_never_overwritten():
    ledger = MemTable()
    key = (PARTITION, scope_key())
    ledger.rows[key] = {"PartitionKey": PARTITION, "RowKey": scope_key(), "ceilingCents": 100, "reservedCents": 0,
                        "spentCents": 0, "schemaVersion": 1, "currency": "USD"}
    ledger.versions[key] = 1
    code, line = run(ledger, owners_table())
    assert (code, line["reason"]) == (2, "existing_limit_inconsistent")
    assert ledger.batches == [] and ledger.rows[key]["ceilingCents"] == 100


def test_existing_matching_rows_are_kept_and_only_missing_rows_are_created():
    ledger = MemTable()
    code, _ = run(ledger, owners_table())
    # Simulate an earlier, partial state: keep only the global row, with spend on it.
    g = dict(ledger.rows[(PARTITION, scope_key())], spentCents=300)
    ledger.rows = {(PARTITION, scope_key()): g}
    ledger.versions = {(PARTITION, scope_key()): 3}
    ledger.batches = []
    code, line = run(ledger, owners_table())
    assert line["limits"] == {"project": "created", "global": "existing", "duration": "created"}
    assert ledger.rows[(PARTITION, scope_key())]["spentCents"] == 300 and len(ledger.batches) == 1


def test_lost_acknowledgment_is_decided_by_read_back_without_a_second_write():
    ledger = MemTable()
    ledger.lose_ack_after = lambda _ops: True
    code, line = run(ledger, owners_table())
    assert (code, line["state"]) == (0, "provisioned") and len(ledger.batches) == 1


def test_write_lost_before_commit_holds_without_retry():
    ledger = MemTable()
    ledger.drop_before = lambda _ops: True
    code, line = run(ledger, owners_table())
    assert (code, line["state"]) == (2, "held") and ledger.batches == [] and ledger.rows == {}


def test_storage_errors_hold_with_a_fixed_reason():
    class Broken(MemTable):
        def get_entity(self, *a, **k):
            raise RuntimeError("https://stvrfixture.table.core.windows.net/secret-path")
    code, line = run(Broken(), owners_table())
    assert (code, line) == (2, {"role": "ledger-setup", "state": "held", "reason": "ledger_setup_unavailable",
                                "ceiling_cents": 1200, "ceiling_seconds": 120})


def test_packaged_in_the_worker_image_only():
    api = (BACKEND / "Dockerfile").read_text()
    worker = (BACKEND / "Dockerfile.worker").read_text()
    ignored = set((BACKEND / ".dockerignore").read_text().splitlines())
    assert "long_video_ledger_setup.py" not in api
    assert "COPY [a-e]*.py " in worker and "[g-z]*.py ./" in worker and "long_video_ledger_setup.py" not in ignored


# --------------------------------------------------------------------------
# The provisioned limits admit exactly one 8 x 15 s plan and nothing more
# --------------------------------------------------------------------------

def test_provisioned_limits_admit_one_eight_by_fifteen_plan(monkeypatch):
    from datetime import datetime, timezone
    from long_video_plan import QuoteLimits, make_quote
    from long_video_reservations import AdmissionRejected, approve, persist_quote
    ledger = MemTable()
    assert run(ledger, owners_table())[0] == 0
    policy = QuoteLimits.from_env({"V50_LONG_VIDEO_MAX_TOTAL_SECONDS": "120", "V50_LONG_VIDEO_MAX_SHOTS": "12",
                                   "V50_LONG_VIDEO_MAX_CONCURRENCY": "1", "V50_LONG_VIDEO_MAX_CENTS": "1200"})
    body = {"shared_brief": "pilot", "model_id": "wan26-720p",
            "shots": [{"prompt": f"shot {i}", "duration_s": 10} for i in range(12)]}

    def quote_and_approve():
        q = make_quote(body, project_id=PROJECT, owner_id=OWNER, limits=policy, now=datetime.now(timezone.utc),
                       model_quotes=True, fixture_model=False)
        persist_quote(ledger, q)
        return q, approve(ledger, project=PROJECT, owner=OWNER, quote_id=q.quote_id, quote_digest=q.quote_digest,
                          limits=policy, reauthorize=lambda: None, quote_gate=lambda _q: None)

    q, result = quote_and_approve()
    assert q.estimated_cents == 1200 and q.total_seconds == 120 and result["state"] == "reserved"
    p, g, d = limits(ledger)
    assert (p["reservedCents"], g["reservedCents"], d["reservedSeconds"]) == (1200, 1200, 120)
    with pytest.raises(AdmissionRejected):
        quote_and_approve()   # A second plan finds no budget left.


def test_an_existing_row_over_its_ceiling_holds():
    ledger = MemTable()
    assert run(ledger, owners_table())[0] == 0
    key = (PARTITION, scope_key(PROJECT))
    ledger.rows[key] = dict(ledger.rows[key], reservedCents=700, spentCents=600)
    batches = len(ledger.batches)
    code, line = run(ledger, owners_table())
    assert (code, line["reason"]) == (2, "existing_limit_inconsistent") and len(ledger.batches) == batches


def test_run_requires_the_job_execution_name():
    for value in (None, "", "Bad_Name"):
        env = {k: v for k, v in {**ENV, "CONTAINER_APP_JOB_EXECUTION_NAME": value}.items() if v is not None}
        ledger = MemTable()
        code, line = run(ledger, owners_table(), env=env)
        assert (code, line["reason"]) == (2, "execution_name_required") and ledger.rows == {}
