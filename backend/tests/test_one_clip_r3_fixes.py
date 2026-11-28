"""Regression tests for the A6 review findings (A6-01 onward). Fixtures only."""
import pytest

from budgeted_worker_service import process_one_clip_job
from fal_one_clip import PROFILE_COST_CENTS, OneClipHeld
from one_clip_fixtures import context


def posts(wire):
    return sum(c[0] == 'POST' for c in wire.calls)


def reservation(args):
    from finance_controls import PARTITION
    return args['finance_table'].rows[PARTITION, 'reservation:' + args['job_id']]


# ------------------------------------------------------------------ A6-01

def test_profile_cost_matches_settlement_terms():
    from fal_settlement_evidence import PILOT_TERMS
    assert PROFILE_COST_CENTS == int(PILOT_TERMS['quantity'] * PILOT_TERMS['unit_price'] * 100) == 50


@pytest.mark.parametrize('change', ['one_cent', 'just_under', 'no_currency', 'eur', 'released', 'bool_amount'])
def test_insufficient_or_wrong_reservation_makes_zero_posts(monkeypatch, change):
    args, wire = context(monkeypatch)
    row = reservation(args)
    if change == 'one_cent':
        row['reservedCents'] = 1
    if change == 'just_under':
        row['reservedCents'] = PROFILE_COST_CENTS - 1
    if change == 'no_currency':
        row.pop('currency')
    if change == 'eur':
        row['currency'] = 'EUR'
    if change == 'released':
        row['state'] = 'released'
    if change == 'bool_amount':
        row['reservedCents'] = True
    with pytest.raises(OneClipHeld):
        process_one_clip_job(**args)
    assert posts(wire) == 0 and wire.calls == []


def test_exact_profile_cost_submits_once(monkeypatch):
    args, wire = context(monkeypatch)
    reservation(args)['reservedCents'] = PROFILE_COST_CENTS
    process_one_clip_job(**args)
    assert posts(wire) == 1


def test_reservation_shrunk_after_claim_is_rechecked_before_post(monkeypatch):
    import fal_one_clip
    args, wire = context(monkeypatch)
    original = fal_one_clip.submit_once

    def shrink_then_submit(*a, **k):
        reservation(args)['reservedCents'] = 1          # concurrent change after admission
        return original(*a, **k)
    monkeypatch.setattr(fal_one_clip, 'submit_once', shrink_then_submit)
    with pytest.raises(OneClipHeld):
        process_one_clip_job(**args)
    assert posts(wire) == 0


# ------------------------------------------------------------------ A6-06 / A6-07

class FakeTime:
    def __init__(self):
        self.now, self.sleeps = 0.0, []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def pilot_deps(monkeypatch, clip, pending_polls):
    from one_clip_fixtures import Wire
    from storage import PrivateOneClipWriter
    from test_one_clip_media import Container, Download
    args, wire = context(monkeypatch)

    class SlowWire(Wire):
        polls = 0

        def request(self, method, url, **kwargs):
            if method == 'GET' and url.endswith('/status'):
                SlowWire.polls += 1
                self.status['status'] = 'IN_PROGRESS' if SlowWire.polls <= pending_polls else 'COMPLETED'
            return super().request(method, url, **kwargs)
    slow = SlowWire()
    from fal_provider import FalQueueClient, ONE_CLIP_MODEL
    container = Container()
    d = {k: args[k] for k in ('jobs_table', 'finance_table', 'submission_table', 'authorize_job')}
    d.update(client=FalQueueClient(model_id=ONE_CLIP_MODEL, api_key='offline-fixture-not-a-key',
                                   session=slow, one_clip=True),
             artifact_writer=PrivateOneClipWriter(container), media_session=Download(clip))
    return args, slow, container, d


from test_one_clip_media import clip  # noqa: E402,F401  (fixture)


def test_pending_then_complete_polls_get_only_within_one_run(monkeypatch, clip):
    import one_clip_pilot_cli as cli
    args, wire, container, d = pilot_deps(monkeypatch, clip, pending_polls=4)
    t = FakeTime()
    out = cli.run(args['job_id'], args['project_id'], args['owner_id'], enable_paid_run=True, deps=d,
                  clock=t.clock, sleep=t.sleep)
    assert out == {'status': 'awaiting_verified_charge'}
    assert posts(wire) == 1 and container.writes == 1
    assert t.sleeps == [10] * 4
    assert [c[0] for c in wire.calls[1:]].count('POST') == 0


def test_still_pending_at_budget_exits_pending_and_resume_is_get_only(monkeypatch, clip):
    import one_clip_pilot_cli as cli
    args, wire, container, d = pilot_deps(monkeypatch, clip, pending_polls=10_000)
    t = FakeTime()
    out = cli.run(args['job_id'], args['project_id'], args['owner_id'], enable_paid_run=True, deps=d,
                  clock=t.clock, sleep=t.sleep, budget=60)
    assert out == {'status': 'provider_pending'} and t.now <= 60
    assert posts(wire) == 1 and container.writes == 0
    out = cli.run(args['job_id'], args['project_id'], args['owner_id'], enable_paid_run=True, deps=d,
                  clock=t.clock, sleep=t.sleep, budget=60)
    assert out == {'status': 'provider_pending'} and posts(wire) == 1


@pytest.mark.parametrize('interval,budget', [(0, 900), (10, 901), (100, 10), (True, 900), ('10', 900)])
def test_invalid_polling_bounds_hold_without_calls(monkeypatch, clip, interval, budget):
    import one_clip_pilot_cli as cli
    args, wire, container, d = pilot_deps(monkeypatch, clip, pending_polls=0)
    out = cli.run(args['job_id'], args['project_id'], args['owner_id'], enable_paid_run=True, deps=d,
                  interval=interval, budget=budget)
    assert out['status'] == 'held' and wire.calls == []


def test_bare_cli_defaults_to_check_and_errors_never_echo(monkeypatch, capsys):
    import json
    import one_clip_pilot_cli as cli
    monkeypatch.delenv('ENABLE_FAL_ONE_CLIP', raising=False)
    assert cli.main([]) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out)['service'] == 'one-clip-pilot'
    canary = 'CANARY-SECRET-7f3a'
    for argv in (['--bogus', canary], ['--check', '--run'], ['--job-id'], ['--help'], [canary]):
        with pytest.raises(SystemExit) as exit_:
            cli.main(argv)
        assert exit_.value.code == cli.EXIT_USAGE
        captured = capsys.readouterr()
        assert canary not in captured.out + captured.err
        assert json.loads(captured.out) == {'status': 'held', 'reason': 'invalid arguments'}
        assert captured.err == ''
