from datetime import datetime, timezone
from uuid import UUID

import pytest

from one_clip_fixtures import settlement_env
from studio_settlement_worker import main, scan_approved, watch_approved


@pytest.mark.parametrize("first, expected, checks", [
    ("not_ready", "not_ready", [False]),
    ("outcome_unconfirmed", "outcome_unconfirmed", [False]),
    ("admin_review", "admin_review", [False]),
    ("already_claimed", "settled", [False, True]),
    ("disabled", "settled", [False, True]),
])
def test_single_scheduler_tick_is_pinned_and_never_blindly_retries(monkeypatch, first, expected, checks):
    ids = tuple(str(UUID(int=i)) for i in range(1, 4))
    for key, value in zip(("STUDIO_ONE_CLIP_APPROVED_JOB_ID", "STUDIO_ONE_CLIP_PROJECT_ID",
                           "STUDIO_ONE_CLIP_OWNER_ID"), ids):
        monkeypatch.setenv(key, value)
    deadline = datetime(2026, 12, 5, tzinfo=timezone.utc)
    calls = []
    def run(jid, pid, oid, not_after, *, manual=False):
        assert (jid, pid, oid) == ids and not_after is deadline
        calls.append(manual)
        return "settled" if manual else first
    assert scan_approved(deadline, run=run) == expected
    assert calls == checks


def test_worker_cli_default_and_invalid_modes_do_not_request_a_receipt(monkeypatch, capsys):
    def fail():
        pytest.fail("No execution should be attempted")
    monkeypatch.setattr("one_clip_output._receipt_fd", fail)
    assert main([]) == 0
    assert main(["--scan-approved", "--not-after", "2026-12-05T12:00:00+00:00",
                 "--job-id", str(UUID(int=1))]) == 78
    assert capsys.readouterr().out.splitlines() == ['{"status": "inspection_only"}', '{"status": "not_ready"}']


@pytest.mark.parametrize("tool, argv, expected", [
    ("studio_vault_probe", ["--record-readiness", "render"], "held"),
    ("studio_settlement_worker", ["--scan-approved", "--not-after", "2026-12-05T12:00:00+00:00"], "not_ready"),
])
def test_worker_tools_use_shared_output_containment(tool, argv, expected, monkeypatch, capsys):
    from importlib import import_module
    import json

    entry = import_module(tool)
    calls = []

    def missing_receipt():
        calls.append("shared")
        return None

    def forbidden(*_args):
        pytest.fail("Legacy output helper or worker execution reached")

    monkeypatch.setattr("one_clip_output._receipt_fd", missing_receipt)
    monkeypatch.setattr("one_clip_settle_cli._receipt_fd", forbidden)
    monkeypatch.setattr(entry, "record" if tool == "studio_vault_probe" else "scan_approved", forbidden)
    assert entry.main(argv) == 78
    assert calls == ["shared"]
    out = capsys.readouterr()
    assert json.loads(out.out) == {"status": expected}
    assert out.err == ""


def test_watch_waits_for_artifact_then_exits_on_settlement(monkeypatch):
    from datetime import timedelta
    settlement_env(monkeypatch)
    monkeypatch.setenv("ENABLE_STUDIO_AUTO_SETTLEMENT", "true")
    now = datetime(2026, 12, 5, tzinfo=timezone.utc)
    deadline = now + timedelta(minutes=20)
    outcomes = iter(("not_ready", "admin_review", "settled"))
    sleeps = []
    assert watch_approved(deadline, scan=lambda _: next(outcomes), clock=lambda: now,
                          sleep=sleeps.append) == "settled"
    assert sleeps == [30, 30]


def test_watch_does_not_poll_inside_cutoff_or_continue_after_unknown_claim(monkeypatch):
    from datetime import timedelta
    settlement_env(monkeypatch)
    monkeypatch.setenv("ENABLE_STUDIO_AUTO_SETTLEMENT", "true")
    now = datetime(2026, 12, 5, tzinfo=timezone.utc)
    def forbidden(*_):
        pytest.fail("Unexpected poll or wait")
    assert watch_approved(now + timedelta(minutes=4), scan=forbidden, clock=lambda: now, sleep=forbidden) == "window_closed"
    assert watch_approved(now + timedelta(minutes=20), scan=lambda _: "claim_unconfirmed",
                          clock=lambda: now, sleep=forbidden) == "claim_unconfirmed"
