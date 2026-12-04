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

import paid_admission

PAID_ON = {name: "true" for name in policy.PAID_SWITCHES}


@pytest.fixture(autouse=True)
def open_admission_in_process(request, monkeypatch):
    """The reserve-before-dispatch tests open admission in this process only.
    Release 4 keeps it closed (verdict M3); see test_release4_admission_is_closed."""
    if "admission_is_closed" not in request.node.name:
        monkeypatch.setattr(paid_admission, "RELEASE4_ADMISSION_CLOSED", False)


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


def test_release4_admission_is_closed_even_with_every_paid_switch_on():
    project = uid()
    table = Table(ledger(project))
    assert paid_admission.RELEASE4_ADMISSION_CLOSED is True
    with pytest.raises(PaidAdmissionDenied, match="deferred"):
        admit_paid_request(table, project, uid(), policy.WAN26_PROFILE, 5, environ=PAID_ON)
    assert table.transactions == 0


def test_admission_reserves_cents_and_seconds_atomically():
    project, job = uid(), uid()
    table = Table(ledger(project, cents=100))
    result = admit_paid_request(table, project, job, policy.WAN26_PROFILE, 5, environ=PAID_ON)
    assert result["plan"]["estimated_cents"] == 50
    row = table.records["reservation:" + job]
    assert row["reservedSeconds"] == 5 and row["state"] == "reserved"
    assert table.records[duration_key(project)]["reservedSeconds"] == 5
    assert table.records[scope_key(project)]["reservedCents"] == row["reservedCents"]
    assert table.records["global:fal"]["reservedCents"] == row["reservedCents"]


@pytest.mark.parametrize("request_s", [10, 15])
def test_stitched_paid_jobs_are_refused_before_any_write(request_s):
    # Verdict H2: one receipt can never settle several segments, so a
    # multi-segment paid reservation cannot be created in the first place.
    project = uid()
    table = Table(ledger(project, cents=100, seconds=15))
    with pytest.raises(PaidAdmissionDenied, match="Stitched"):
        admit_paid_request(table, project, uid(), policy.WAN26_PROFILE, request_s, environ=PAID_ON)
    assert table.transactions == 0 and not reservations(table)


def test_multi_segment_reservation_cannot_be_settled_with_one_receipt():
    # A stitched row written by any other path still cannot settle.
    project, job = uid(), uid()
    table = Table(ledger(project, cents=100, seconds=15))
    admit_paid_request(table, project, job, policy.WAN26_PROFILE, 5, environ=PAID_ON)
    table.records["reservation:" + job]["segments"] = "5,5"
    with pytest.raises(FinanceDenied, match="receipt per segment"):
        settle_unique_receipt(table, job_id=job, actual_cents=50, provider_request_id="req-1",
                              receipt_id="rcpt-1", provider_receipt={"ok": True},
                              verify_provider_receipt=lambda *a: True,
                              submission_table=SubmissionTable(job, "req-1"))
    assert table.records["reservation:" + job]["state"] == "reserved"


def test_admission_ok_within_both_limits():
    project, job = uid(), uid()
    table = Table(ledger(project, cents=100, seconds=15))
    result = admit_paid_request(table, project, job, policy.WAN26_PROFILE, 5, environ=PAID_ON)
    assert result["plan"] == {"profile": policy.WAN26_PROFILE, "paid": True, "segments": [5],
                              "duration_s": 5, "estimated_cents": 50}


def test_stored_project_ceiling_above_one_dollar_is_capped():
    # Verdict M1: a 200-cent row still only allows 100 cents of project spend.
    project = uid()
    table = Table(ledger(project, cents=200, seconds=60))
    for _ in range(2):
        admit_paid_request(table, project, uid(), policy.WAN26_PROFILE, 5, environ=PAID_ON)
    with pytest.raises(PaidAdmissionDenied, match="spending"):
        admit_paid_request(table, project, uid(), policy.WAN26_PROFILE, 5, environ=PAID_ON)
    assert table.records[scope_key(project)]["reservedCents"] == 100


def test_prior_spend_counts_against_the_one_dollar_cap():
    project = uid()
    rows = ledger(project, cents=200, seconds=60)
    rows[scope_key(project)]["spentCents"] = 60
    table = Table(rows)
    with pytest.raises(PaidAdmissionDenied, match="spending"):
        admit_paid_request(table, project, uid(), policy.WAN26_PROFILE, 5, environ=PAID_ON)
    assert table.transactions == 0


@pytest.mark.parametrize("row,field,value", [
    ("project", "spentCents", -1), ("project", "reservedCents", "10"),
    ("project", "ceilingCents", True), ("project", "spentCents", 90.0),
    ("global", "reservedCents", None), ("project", "reservedCents", 300),
    ("seconds", "usedSeconds", 20),
])
def test_invalid_or_inconsistent_counters_fail_closed(row, field, value):
    project = uid()
    rows = ledger(project, cents=200, seconds=15)
    key = {"project": scope_key(project), "global": "global:fal",
           "seconds": duration_key(project)}[row]
    rows[key][field] = value
    table = Table(rows)
    with pytest.raises(PaidAdmissionDenied, match="Invalid|Inconsistent"):
        admit_paid_request(table, project, uid(), policy.WAN26_PROFILE, 5, environ=PAID_ON)
    assert table.transactions == 0


@pytest.mark.parametrize("cents,seconds,request_s,reason", [
    (40, 15, 5, "spending"),          # money cap smaller than one segment
    (100, 0, 5, "duration capacity"),   # project paid-duration cap
    (100, 15, 20, "limit"),            # per-job stitched cap (policy)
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
    table = Table(ledger(project, cents=100, seconds=60))
    admit_paid_request(table, project, job, policy.WAN26_PROFILE, 5, environ=PAID_ON)
    with pytest.raises(FinanceDenied, match="write rejected"):
        admit_paid_request(table, project, job, policy.WAN26_PROFILE, 5, environ=PAID_ON)
    assert reservations(table) == ["reservation:" + job]
    assert table.records[duration_key(project)]["reservedSeconds"] == 5
    assert table.records[scope_key(project)]["reservedCents"] == 50


@pytest.mark.parametrize("cents,seconds,prior_spent,expected", [
    (1000, 10, 0, 2),   # seconds bind: 10 s / 5 s each
    (1000, 60, 0, 2),   # cents bind: stored 1000 capped to 100 / 50 each
    (1000, 60, 50, 1),  # prior spend plus concurrent holds
])
def test_concurrent_admissions_never_overspend_cents_or_seconds(cents, seconds, prior_spent,
                                                                 expected):
    project = uid()
    rows = ledger(project, cents=cents, seconds=seconds)
    rows[scope_key(project)]["spentCents"] = prior_spent
    table = Table(rows)
    jobs = [uid() for _ in range(12)]

    def attempt(job):
        try:
            admit_paid_request(table, project, job, policy.WAN26_PROFILE, 5,
                               environ=PAID_ON, sleep=lambda s: None)
            return True
        except FinanceDenied:
            return False

    with ThreadPoolExecutor(max_workers=12) as pool:
        wins = sum(pool.map(attempt, jobs))
    assert wins == expected
    assert table.records[duration_key(project)]["reservedSeconds"] == 5 * wins
    assert table.records[scope_key(project)]["reservedCents"] == 50 * wins
    assert prior_spent + 50 * wins <= policy.PROJECT_PAID_LIMIT_CENTS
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


# --- B2 pre-review follow-ups: seconds close with the reservation ------------

from types import SimpleNamespace
from finance_recovery import (approve_unsubmitted_release, request_unsubmitted_release,
                              settle_unique_receipt)
from paid_admission import duration_close_actions


class SubmissionTable:
    def __init__(self, job, request_id):
        self.row = {"PartitionKey": "fal-submission-intents", "RowKey": job,
                    "state": "submitted", "providerRequestId": request_id}

    def get_entity(self, *, partition_key, row_key):
        if partition_key == self.row["PartitionKey"] and row_key == self.row["RowKey"]:
            return dict(self.row)
        raise ResourceNotFoundError("missing")


def test_settlement_moves_seconds_from_reserved_to_used():
    project, job = uid(), uid()
    table = Table(ledger(project, cents=100, seconds=15))
    admit_paid_request(table, project, job, policy.WAN26_PROFILE, 5, environ=PAID_ON)
    settle_unique_receipt(table, job_id=job, actual_cents=50, provider_request_id="req-1",
                          receipt_id="rcpt-1", provider_receipt={"ok": True},
                          verify_provider_receipt=lambda *a: True,
                          submission_table=SubmissionTable(job, "req-1"))
    seconds = table.records[duration_key(project)]
    assert (seconds["reservedSeconds"], seconds["usedSeconds"]) == (0, 5)
    assert table.records[scope_key(project)]["reservedCents"] == 0
    assert table.records[scope_key(project)]["spentCents"] == 50


def test_unsubmitted_release_returns_seconds_without_using_them():
    project, job = uid(), uid()
    table = Table(ledger(project, cents=200, seconds=15))
    admit_paid_request(table, project, job, policy.WAN26_PROFILE, 5, environ=PAID_ON)
    admins = {uid(): True, uid(): True}
    first, second = (SimpleNamespace(user_id=a, authenticated=True) for a in admins)
    release = uid()
    request_unsubmitted_release(table, job_id=job, first_admin=first,
                                admin_lookup=lambda u: u in admins, release_id=release)
    approve_unsubmitted_release(table, release_id=release, second_admin=second,
                                admin_lookup=lambda u: u in admins,
                                no_submission_evidence={"proof": True},
                                verify_never_submitted=lambda *a: True)
    seconds = table.records[duration_key(project)]
    assert (seconds["reservedSeconds"], seconds["usedSeconds"]) == (0, 0)
    # The released seconds are available again.
    admit_paid_request(table, project, uid(), policy.WAN26_PROFILE, 5, environ=PAID_ON)
    assert table.records[duration_key(project)]["reservedSeconds"] == 5


def test_legacy_reservations_close_without_duration_actions():
    assert duration_close_actions(Table({}), {"projectId": uid(), "reservedCents": 50}, consumed=True) == []


def test_inconsistent_duration_ledger_fails_closed():
    project = uid()
    table = Table(ledger(project))
    with pytest.raises(PaidAdmissionDenied, match="Inconsistent"):
        duration_close_actions(table, {"projectId": project, "reservedSeconds": 5, "segments": "5",
                                       "profile": policy.WAN26_PROFILE}, consumed=True)


def test_studio_paid_reservation_cannot_fund_a_one_clip_submission(monkeypatch):
    import fal_one_clip
    project, job = uid(), uid()
    table = Table(ledger(project, cents=200))
    admit_paid_request(table, project, job, policy.WAN26_PROFILE, 5, environ=PAID_ON)
    monkeypatch.setattr(fal_one_clip, "verify_job_reservation", lambda *a: True)
    assert fal_one_clip.reservation_covers_profile(table, job, project) is False
    assert fal_one_clip.fence_reservation_for_submit(table, job, project) is False
    assert "submissionFence" not in table.records["reservation:" + job]


# --- ChatGPT a21-a23 round 1, M4: one legacy-shape predicate for submit and settle ---
def _r3_reservation(project, job, **extra):
    row = {"PartitionKey": "render-finance-v1", "RowKey": "reservation:" + job,
           "currency": "USD", "state": "reserved", "projectId": project,
           "reservedCents": 50}
    row.update(extra)
    return row


@pytest.mark.parametrize("extra", [
    {"profile": policy.WAN26_PROFILE},                                    # profile only
    {"segments": "5"},                                                    # segments only
    {"profile": policy.WAN26_PROFILE, "segments": "5"},                   # no reservedSeconds
    {"reservedSeconds": 5},                                               # seconds only
])
def test_partial_duration_rows_are_not_legacy_for_submit_or_settle(monkeypatch, extra):
    import fal_one_clip
    from paid_admission import is_legacy_reservation
    project, job = uid(), uid()
    row = _r3_reservation(project, job, **extra)
    table = Table({row["RowKey"]: row})
    monkeypatch.setattr(fal_one_clip, "verify_job_reservation", lambda *a: True)
    assert is_legacy_reservation(row) is False
    assert fal_one_clip.reservation_covers_profile(table, job, project) is False
    assert fal_one_clip.fence_reservation_for_submit(table, job, project) is False
    assert "submissionFence" not in table.records["reservation:" + job]
    with pytest.raises(PaidAdmissionDenied):
        require_single_segment(row)  # settlement refuses the same row: they agree


def test_genuine_r3_reservation_is_legacy_for_submit_and_settle(monkeypatch):
    import fal_one_clip
    from paid_admission import is_legacy_reservation
    project, job = uid(), uid()
    row = _r3_reservation(project, job)
    table = Table({row["RowKey"]: row})
    monkeypatch.setattr(fal_one_clip, "verify_job_reservation", lambda *a: True)
    assert is_legacy_reservation(row) is True
    assert fal_one_clip.reservation_covers_profile(table, job, project) is True
    assert require_single_segment(row) is None
    assert fal_one_clip.fence_reservation_for_submit(table, job, project) is True
    assert table.records["reservation:" + job]["submissionFence"] == job


def test_paid_switch_values_must_be_exactly_true():
    assert policy.paid_requests_enabled({n: " true" for n in policy.PAID_SWITCHES}) is False
    assert policy.paid_requests_enabled({n: "TRUE" for n in policy.PAID_SWITCHES}) is False


def test_budget_rows_without_explicit_currency_are_refused():
    project = uid()
    rows = ledger(project)
    del rows["global:fal"]["currency"]
    table = Table(rows)
    with pytest.raises(PaidAdmissionDenied, match="USD"):
        admit_paid_request(table, project, uid(), policy.WAN26_PROFILE, 5, environ=PAID_ON)


# --- ChatGPT re-review R4-15: close only a well-formed single paid segment -------
from paid_admission import require_single_segment


@pytest.mark.parametrize("row", [
    {"reservedSeconds": 5},                                            # partial: no segments
    {"reservedSeconds": 5, "segments": "5"},                           # partial: no profile
    {"reservedSeconds": 5, "segments": "x", "profile": policy.WAN26_PROFILE},
    {"reservedSeconds": 5, "segments": "05", "profile": policy.WAN26_PROFILE},
    {"reservedSeconds": 5, "segments": "5,5", "profile": policy.WAN26_PROFILE},
    {"reservedSeconds": 10, "segments": "5", "profile": policy.WAN26_PROFILE},   # seconds mismatch
    {"reservedSeconds": 4, "segments": "4", "profile": policy.WAN26_PROFILE},    # not an allowed length
    {"reservedSeconds": 60, "segments": "60", "profile": "synthetic-300s"},       # not a paid profile
    {"reservedSeconds": 5, "segments": "5", "profile": "unknown-profile"},
])
def test_malformed_or_partial_duration_rows_are_refused(row):
    with pytest.raises(PaidAdmissionDenied):
        require_single_segment(row)


def test_legacy_and_valid_single_segment_rows_are_accepted():
    require_single_segment({"projectId": "p", "reservedCents": 50})        # R3 legacy shape
    require_single_segment({"reservedSeconds": 5, "segments": "5", "profile": policy.WAN26_PROFILE})


def test_closeout_validates_the_whole_duration_row():
    project, job = uid(), uid()
    table = Table(ledger(project, cents=100, seconds=15))
    admit_paid_request(table, project, job, policy.WAN26_PROFILE, 5, environ=PAID_ON)
    table.records[duration_key(project)]["usedSeconds"] = 14   # used + reserved > ceiling
    with pytest.raises(PaidAdmissionDenied, match="Inconsistent"):
        settle_unique_receipt(table, job_id=job, actual_cents=50, provider_request_id="req-1",
                              receipt_id="rcpt-1", provider_receipt={"ok": True},
                              verify_provider_receipt=lambda *a: True,
                              submission_table=SubmissionTable(job, "req-1"))


# --- ChatGPT re-review 2, R4-15: typed refusal for non-canonical segment digits --

@pytest.mark.parametrize("segments", ["²", "٣", "５", "05", "00005", "5 ", "+5", "-5", "5.0", "１０"])
def test_non_ascii_or_non_canonical_segment_gets_the_typed_refusal(segments):
    row = {"reservedSeconds": 5, "segments": segments, "profile": policy.WAN26_PROFILE}
    with pytest.raises(PaidAdmissionDenied):
        paid_admission.require_single_segment(row)


def test_canonical_segment_still_accepted():
    paid_admission.require_single_segment(
        {"reservedSeconds": 5, "segments": "5", "profile": policy.WAN26_PROFILE})


# --- L-14 (D69): drive settlement itself with the partial and genuine R3 shapes ---
import copy


def _settle_ledger_with(project, job, **extra):
    rows = ledger(project, cents=100, seconds=15)
    for key in (scope_key(project), "global:fal"):
        rows[key]["reservedCents"] = 50
    reservation = {"PartitionKey": "render-finance-v1", "RowKey": "reservation:" + job,
                   "currency": "USD", "state": "reserved", "projectId": project,
                   "reservedCents": 50}
    reservation.update(extra)
    rows["reservation:" + job] = reservation
    return Table(rows)


def _settle(table, job):
    return settle_unique_receipt(table, job_id=job, actual_cents=50, provider_request_id="req-1",
                                 receipt_id="rcpt-1", provider_receipt={"ok": True},
                                 verify_provider_receipt=lambda *a: True,
                                 submission_table=SubmissionTable(job, "req-1"))


@pytest.mark.parametrize("extra", [
    {"profile": policy.WAN26_PROFILE},
    {"segments": "5"},
    {"profile": policy.WAN26_PROFILE, "segments": "5"},
    {"reservedSeconds": 5},
])
def test_settlement_refuses_partial_duration_rows_with_zero_finance_writes(extra):
    project, job = uid(), uid()
    table = _settle_ledger_with(project, job, **extra)
    if "reservedSeconds" in extra:
        # Keep the seconds ledger consistent, so only the shape check can refuse.
        table.records[duration_key(project)]["reservedSeconds"] = extra["reservedSeconds"]
    before = copy.deepcopy(table.records)
    with pytest.raises(PaidAdmissionDenied, match="Incomplete paid-duration"):
        _settle(table, job)
    assert table.transactions == 0
    assert table.records == before


def test_genuine_r3_row_settles_without_touching_the_seconds_ledger():
    project, job = uid(), uid()
    table = _settle_ledger_with(project, job)
    seconds_before = copy.deepcopy(table.records[duration_key(project)])
    result = _settle(table, job)
    assert result["state"] == "settled"
    assert table.records["reservation:" + job]["state"] == "settled"
    assert table.records[scope_key(project)]["spentCents"] == 50
    assert table.records[duration_key(project)] == seconds_before
