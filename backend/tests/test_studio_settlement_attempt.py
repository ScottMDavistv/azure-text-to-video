from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
from threading import Barrier, Lock
from uuid import UUID

import pytest
from azure.core.exceptions import ResourceExistsError

import studio_settlement_attempt as attempt
from duration_policy import WAN26_PROFILE
from studio_one_clip import LANE, MARKER

JOB, PROJECT, OWNER, REQUEST, OP = (str(UUID(int=i)) for i in range(1, 6))
NOW = datetime(2026, 12, 5, tzinfo=timezone.utc)
PROMPT = "Offline fixture"
JOB_ROW = {
    "PartitionKey": "video", "RowKey": JOB, "projectId": PROJECT, "createdBy": OWNER,
    "studioLane": MARKER, "status": "processing", "billingStatus": "awaiting_verified_charge",
    "dispatchQueueType": LANE, "oneClipCurrency": "USD",
    "profile": WAN26_PROFILE, "durationSeconds": 5, "estimatedCents": 50,
    "prompt": PROMPT, "promptSha256": sha256(PROMPT.encode()).hexdigest(),
    "createOperationId": OP, "confirmedAt": NOW.isoformat(), "artifactProfile": WAN26_PROFILE,
    "artifactBytes": 123, "artifactSha256": "a" * 64, "blobName": f"renders/{JOB}.mp4",
}
PIN = {"request_id": REQUEST, "sha256": "a" * 64, "bytes": 123}


class ClaimTable:
    def __init__(self):
        self.lock = Lock()
        self.claim = None
        self.fail_create = False
        self.fail_read = False
        self.outcome = None
        self.fail_outcome = False

    def create_entity(self, *, entity, **kwargs):
        assert kwargs == {"retry_total": 0, "permit_redirects": False}
        with self.lock:
            if entity["PartitionKey"] == attempt.OUTCOME_PARTITION:
                if self.fail_outcome:
                    raise TimeoutError("outcome write unconfirmed")
                assert self.outcome is None
                self.outcome = dict(entity)
                return
            if self.claim is not None:
                raise ResourceExistsError("already claimed")
            self.claim = dict(entity)
        if self.fail_create:
            raise TimeoutError("lost acknowledgment")

    def get_entity(self, partition, key, **kwargs):
        assert (partition, key) == (attempt.PARTITION, JOB)
        assert kwargs == {"retry_total": 0, "permit_redirects": False}
        if self.fail_read:
            return dict(self.claim, artifactBytes=124)
        return dict(self.claim)


@pytest.fixture
def setup(monkeypatch):
    table = ClaimTable()
    checks = []
    monkeypatch.setattr(attempt, "submitted_intent", lambda *_: {"providerRequestId": REQUEST})

    def run(**kwargs):
        def check(*binding):
            checks.append(binding)
            return {"status": "completed"}
        return attempt.run_once(**{
            "enabled": True, "table": table, "job": JOB_ROW,
            "verify_artifact": lambda *_: True, "check": check, "clock": lambda: NOW,
            **kwargs,
        })
    return table, checks, run


def test_duplicate_and_changed_artifact_cannot_check_again(setup):
    table, checks, run = setup
    assert run() == "settled"
    assert run() == "already_claimed"
    assert run(job=dict(JOB_ROW, artifactSha256="b" * 64)) == "already_claimed"
    assert checks == [(JOB, PROJECT, OWNER, PIN)]
    assert table.claim["providerRequestId"] == REQUEST
    assert table.claim["artifactSha256"] == PIN["sha256"]
    assert table.claim["state"] == "claimed"
    assert table.outcome["ledger"] == "committed"
    assert set(table.claim) == {"PartitionKey", "RowKey", "projectId", "ownerId", "providerRequestId",
                                "artifactSha256", "artifactBytes", "attemptId", "claimedAt", "state"}


def test_concurrent_workers_only_one_check(setup):
    _, checks, run = setup
    barrier = Barrier(2)

    def verify(*binding):
        assert binding == (JOB, PROJECT, OWNER, PIN)
        barrier.wait(timeout=3)
        return True

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = [workers.submit(run, verify_artifact=verify) for _ in range(2)]
        assert sorted(r.result(timeout=5) for r in results) == ["already_claimed", "settled"]
    assert checks == [(JOB, PROJECT, OWNER, PIN)]


@pytest.mark.parametrize("failure", ["fail_create", "fail_read"])
def test_uncertain_claim_never_checks_and_blocks_second_attempt(setup, failure):
    table, checks, run = setup
    setattr(table, failure, True)
    assert run() == "claim_unconfirmed"
    assert run() == "already_claimed"
    assert not checks


def test_failed_check_requires_admin_and_does_not_retry(setup, capsys):
    table, checks, run = setup

    def failed(*binding):
        checks.append(binding)
        raise ValueError("internal diagnostic body")

    assert run(check=failed) == "admin_review"
    assert run() == "already_claimed"
    assert checks == [(JOB, PROJECT, OWNER, PIN)]
    assert table.outcome["ledger"] == "uncertain"
    assert capsys.readouterr() == ("", "")


def test_unconfirmed_outcome_never_reopens_the_claim(setup):
    table, checks, run = setup
    table.fail_outcome = True
    assert run() == "outcome_unconfirmed"
    assert run() == "already_claimed"
    assert len(checks) == 1


@pytest.mark.parametrize("kwargs", [
    {"enabled": False},
    {"verify_artifact": lambda *_: False},
    {"job": dict(JOB_ROW, artifactBytes=0)},
    {"job": dict(JOB_ROW, billingStatus="settled")},
    {"job": dict(JOB_ROW, dispatchQueueType="legacy")},
    {"job": dict(JOB_ROW, RowKey="not-a-job")},
])
def test_disabled_or_unverified_job_never_claims(setup, kwargs):
    table, checks, run = setup
    assert run(**kwargs) in {"disabled", "not_ready"}
    assert table.claim is None
    assert not checks
