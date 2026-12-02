"""R4 A23 + focused A16: paid admission can never overspend, double-reserve or
reach a provider. Deterministic in-memory ETag simulation; no Azure, no network.

Operator action for an uncertain outcome (named by each AmbiguousCommit test):
reconcile by job ID (look for reservation:<job> and audit rows) before any retry.
"""
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from uuid import uuid4

import pytest
from azure.core.exceptions import HttpResponseError, ResourceNotFoundError, ServiceResponseError

import duration_policy as policy
from finance_controls import AmbiguousCommit, FinanceDenied, scope_key
from paid_admission import PaidAdmissionDenied, admit_paid_request, duration_key

PAID_ON = {name: "true" for name in policy.PAID_SWITCHES}


def uid():
    return str(uuid4())


class Row(dict):
    def __init__(self, data, version):
        super().__init__(data)
        self.metadata = {"etag": str(version)}


class Table:
    def __init__(self, records):
        self.records = {k: dict(v) for k, v in records.items()}
        self.versions = {k: 1 for k in records}
        self.mutex = Lock()
        self.transactions = 0
        self.fail_next = None

    def get_entity(self, *, partition_key, row_key):
        with self.mutex:
            if row_key not in self.records:
                raise ResourceNotFoundError("missing")
            return Row(self.records[row_key], self.versions[row_key])

    def submit_transaction(self, operations, *, retry_total=0):
        assert retry_total == 0
        with self.mutex:
            self.transactions += 1
            if self.fail_next == "lost_ack_after_commit":
                self._apply(operations)
                self.fail_next = None
                raise ServiceResponseError("connection reset after commit")
            if self.fail_next == "lost_before_commit":
                self.fail_next = None
                raise ServiceResponseError("connection reset before commit")
            for op in operations:
                kind, entity = op[:2]
                key = entity["RowKey"]
                if kind == "create" and key in self.records:
                    error = HttpResponseError(message="exists")
                    error.status_code = 409
                    raise error
                if kind == "update" and (key not in self.records
                                         or op[2]["etag"] != str(self.versions[key])):
                    error = HttpResponseError(message="etag")
                    error.status_code = 412
                    raise error
            self._apply(operations)

    def _apply(self, operations):
        for op in operations:
            kind, entity = op[:2]
            key = entity["RowKey"]
            self.records[key] = dict(entity)
            self.versions[key] = self.versions.get(key, 0) + 1


def ledger(project, cents=100, seconds=15, provision_seconds=True):
    rows = {
        scope_key(project): {"PartitionKey": "render-finance-v1", "RowKey": scope_key(project),
                             "ceilingCents": cents, "spentCents": 0, "reservedCents": 0,
                             "currency": "USD"},
        "global:fal": {"PartitionKey": "render-finance-v1", "RowKey": "global:fal",
                       "ceilingCents": cents, "spentCents": 0, "reservedCents": 0,
                       "currency": "USD"},
    }
    if provision_seconds:
        rows[duration_key(project)] = {"PartitionKey": "render-finance-v1",
                                       "RowKey": duration_key(project), "ceilingSeconds": seconds,
                                       "usedSeconds": 0, "reservedSeconds": 0}
    return rows


def reservations(table):
    return [k for k in table.records if k.startswith("reservation:")]


def test_default_environment_refuses_before_any_ledger_read():
    project = uid()
    table = Table(ledger(project))
    with pytest.raises(PaidAdmissionDenied, match="disabled"):
        admit_paid_request(table, project, uid(), policy.WAN26_PROFILE, 5, environ={})
    assert table.transactions == 0


def test_admission_reserves_cents_and_seconds_atomically():
    project, job = uid(), uid()
    table = Table(ledger(project, cents=200))
    result = admit_paid_request(table, project, job, policy.WAN26_PROFILE, 15, environ=PAID_ON)
    assert result["plan"]["estimated_cents"] == 150
    row = table.records["reservation:" + job]
    assert row["reservedSeconds"] == 15 and row["state"] == "reserved"
    assert table.records[duration_key(project)]["reservedSeconds"] == 15
    assert table.records[scope_key(project)]["reservedCents"] == row["reservedCents"]
    assert table.records["global:fal"]["reservedCents"] == row["reservedCents"]


def test_admission_ok_within_both_limits():
    project, job = uid(), uid()
    table = Table(ledger(project, cents=200, seconds=15))
    result = admit_paid_request(table, project, job, policy.WAN26_PROFILE, 10, environ=PAID_ON)
    assert result["plan"] == {"profile": policy.WAN26_PROFILE, "paid": True, "segments": [5, 5],
                              "duration_s": 10, "estimated_cents": 100}


@pytest.mark.parametrize("cents,seconds,request_s,reason", [
    (40, 15, 5, "spending"),          # money cap smaller than one segment
    (200, 5, 10, "duration capacity"),  # project paid-duration cap
    (200, 15, 20, "limit"),            # per-job stitched cap (policy)
])
def test_over_limit_requests_never_write(cents, seconds, request_s, reason):
    project = uid()
    table = Table(ledger(project, cents=cents, seconds=seconds))
    with pytest.raises(PaidAdmissionDenied, match=reason):
        admit_paid_request(table, project, uid(), policy.WAN26_PROFILE, request_s, environ=PAID_ON)
    assert table.transactions == 0 and not reservations(table)


def test_unprovisioned_duration_limit_denies_paid():
    project = uid()
    table = Table(ledger(project, provision_seconds=False))
    with pytest.raises(PaidAdmissionDenied, match="not provisioned"):
        admit_paid_request(table, project, uid(), policy.WAN26_PROFILE, 5, environ=PAID_ON)
    assert table.transactions == 0


def test_synthetic_profile_cannot_be_admitted_as_paid():
    project = uid()
    table = Table(ledger(project))
    with pytest.raises(PaidAdmissionDenied, match="not a paid profile"):
        admit_paid_request(table, project, uid(), policy.SYNTHETIC_PROFILE, None, environ=PAID_ON)
    assert table.transactions == 0


def test_duplicate_job_id_never_reserves_twice():
    project, job = uid(), uid()
    table = Table(ledger(project, cents=500, seconds=60))
    admit_paid_request(table, project, job, policy.WAN26_PROFILE, 5, environ=PAID_ON)
    with pytest.raises(FinanceDenied):
        admit_paid_request(table, project, job, policy.WAN26_PROFILE, 5, environ=PAID_ON)
    assert reservations(table) == ["reservation:" + job]
    assert table.records[duration_key(project)]["reservedSeconds"] == 5
    assert table.records[scope_key(project)]["reservedCents"] == 50


def test_concurrent_admissions_never_overspend_cents_or_seconds():
    project = uid()
    table = Table(ledger(project, cents=1000, seconds=20))
    jobs = [uid() for _ in range(12)]

    def attempt(job):
        try:
            admit_paid_request(table, project, job, policy.WAN26_PROFILE, 10,
                               environ=PAID_ON, sleep=lambda s: None)
            return True
        except FinanceDenied:
            return False

    with ThreadPoolExecutor(max_workers=12) as pool:
        wins = sum(pool.map(attempt, jobs))
    assert wins == 2  # 20 s project cap / 10 s each
    assert table.records[duration_key(project)]["reservedSeconds"] == 10 * wins
    assert table.records[scope_key(project)]["reservedCents"] == 100 * wins
    assert len(reservations(table)) == wins


def test_lost_ack_after_commit_is_recognised_not_double_reserved():
    project, job = uid(), uid()
    table = Table(ledger(project))
    table.fail_next = "lost_ack_after_commit"
    with pytest.raises(AmbiguousCommit):
        admit_paid_request(table, project, job, policy.WAN26_PROFILE, 5, environ=PAID_ON)
    # Uncertain outcome: the reservation may exist. A retry with the same job ID
    # can never create a second reservation (create-only row).
    assert reservations(table) == ["reservation:" + job]
    with pytest.raises(FinanceDenied):
        admit_paid_request(table, project, job, policy.WAN26_PROFILE, 5, environ=PAID_ON)
    assert table.records[duration_key(project)]["reservedSeconds"] == 5


def test_lost_request_before_commit_is_uncertain_and_writes_nothing():
    project, job = uid(), uid()
    table = Table(ledger(project))
    table.fail_next = "lost_before_commit"
    with pytest.raises(AmbiguousCommit) as error:
        admit_paid_request(table, project, job, policy.WAN26_PROFILE, 5, environ=PAID_ON)
    assert error.value.op_id
    assert not reservations(table)
