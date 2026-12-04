"""Regression tests for the A6 review findings (A6-01 onward). Fixtures only."""
import pytest
from uuid import uuid4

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


# ------------------------------------------------------------------ A6-05: capture and owner settlement

class FakePlatform:
    """Answers only the canonical URLs it was given; records every call."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def request(self, method, url, **kwargs):
        import json as _json
        self.calls.append((method, url, kwargs))

        class R:
            status_code = 200 if url in self.routes else 404
            body = _json.dumps(self.routes.get(url, {})).encode()

            def iter_content(self, chunk_size):
                yield self.body

            def close(self):
                pass
        return R()


def platform_for(args, rid, events, status=200, split=False):
    from datetime import datetime, timedelta, timezone
    from fal_capture_envelope import page_url, utc
    from fal_provider import ONE_CLIP_MODEL
    from fal_settlement_evidence import canonical_queries
    from provider_submission_ledger import read_intent
    created = utc(read_intent(args['submission_table'], args['job_id'])['createdAt'])
    req_url, bill_url = canonical_queries(rid, created)
    now = datetime.now(timezone.utc)
    ts = lambda s: (now + timedelta(seconds=s)).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
    record = {'request_id': rid, 'endpoint_id': ONE_CLIP_MODEL, 'started_at': ts(-60), 'sent_at': ts(-60),
              'ended_at': ts(-30), 'status_code': status}
    routes = {req_url: {'items': [record], 'next_cursor': None, 'has_more': False}}
    if split:
        routes[bill_url] = {'billing_events': [], 'next_cursor': 'Q1', 'has_more': True}
        routes[page_url(bill_url, 'Q1')] = {'billing_events': events, 'next_cursor': None, 'has_more': False}
    else:
        routes[bill_url] = {'billing_events': events, 'next_cursor': None, 'has_more': False}
    return FakePlatform(routes)


def billing_event(rid):
    from datetime import datetime, timedelta, timezone
    from fal_provider import ONE_CLIP_MODEL
    ts = (datetime.now(timezone.utc) - timedelta(seconds=45)).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
    return {'request_id': rid, 'endpoint_id': ONE_CLIP_MODEL, 'timestamp': ts, 'quantity': 5,
            'output_units': 5, 'unit': 'seconds', 'unit_price': 0.10, 'percent_discount': None,
            'cost_subtotal': 0.5, 'cost_discount': 0, 'cost_total': 0.5, 'cost_estimate_nano_usd': 500000000}


def settle_deps(args, bill, platform):
    return {'jobs_table': args['jobs_table'], 'finance_table': args['finance_table'],
            'submission_table': args['submission_table'], 'authorize_job': args['authorize_job'],
            'artifact_writer': bill['artifact_writer'], 'session': platform,
            'billing_key': 'offline-billing-fixture-not-a-key',
            'requests_key': 'offline-requests-fixture-not-a-key'}


@pytest.mark.parametrize('split', [False, True])
def test_owner_settlement_captures_canonical_pages_and_settles_once(monkeypatch, clip, split):
    import one_clip_settle_cli as settle_cli
    from finance_controls import load
    from test_one_clip_receipts import prepared
    args, wire, bill, _ = prepared(monkeypatch, clip)
    platform = platform_for(args, wire.rid, [billing_event(wire.rid)], split=split)
    d = settle_deps(args, bill, platform)
    ids = (args['job_id'], args['project_id'], args['owner_id'])
    assert settle_cli.settle(*ids, enable_settlement=True, deps=d) == {'status': 'completed', 'replayed': False}
    assert settle_cli.settle(*ids, enable_settlement=True, deps=d) == {'status': 'completed', 'replayed': True}
    assert load(args['finance_table'], 'reservation:' + args['job_id'])['actualCents'] == 50
    assert all(c[0] == 'GET' and c[2]['allow_redirects'] is False for c in platform.calls)
    # Each read uses its own key: request records the Requests-READ key, billing events the Billing key.
    for method, url, kw in platform.calls:
        want = 'offline-requests-fixture-not-a-key' if '/requests/by-endpoint' in url else 'offline-billing-fixture-not-a-key'
        assert '/requests/by-endpoint' in url or '/billing-events' in url
        assert kw['headers'] == {'Authorization': 'Key ' + want}
    assert {('/requests/by-endpoint' in c[1]) for c in platform.calls} == {True, False}
    assert sum(c[0] == 'POST' for c in wire.calls) == 1


def test_owner_settlement_pending_disabled_or_unreachable_keeps_reservation(monkeypatch, clip):
    import one_clip_settle_cli as settle_cli
    from finance_controls import load
    from test_one_clip_receipts import prepared
    args, wire, bill, _ = prepared(monkeypatch, clip)
    ids = (args['job_id'], args['project_id'], args['owner_id'])
    for platform, enable in ((platform_for(args, wire.rid, []), True),
                             (platform_for(args, wire.rid, [billing_event(wire.rid)]), False),
                             (FakePlatform({}), True)):
        out = settle_cli.settle(*ids, enable_settlement=enable, deps=settle_deps(args, bill, platform))
        assert out['status'] == 'held'
        assert load(args['finance_table'], 'reservation:' + args['job_id'])['state'] == 'reserved'


def test_worker_never_reads_billing_key_and_settlement_is_single_path():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    worker = (root / 'one_clip_pilot_cli.py').read_text()
    assert 'FAL_BILLING_KEY' not in worker and 'FAL_REQUESTS_KEY' not in worker and 'settle' not in worker.lower()
    callers = [p.name for p in root.glob('*.py') if 'settle_one_clip(' in p.read_text()]
    assert sorted(callers) == ['one_clip_receipts.py', 'one_clip_settle_cli.py']
    assert not any('settle_unique_receipt(' in p.read_text() and p.name.startswith(('one_clip', 'fal_settlement'))
                   for p in root.glob('*.py'))



# ------------------------------------------------------------------ re-review: A6-01, A6-05, A6-06

@pytest.mark.parametrize('change', ['released', 'reduced', 'other_project', 'concurrent_release'])
def test_reservation_change_during_claim_sends_zero_posts(monkeypatch, change):
    import fal_safe_submission
    from budgeted_worker_service import process_one_clip_job
    from fal_one_clip import OneClipHeld
    from finance_controls import PARTITION, load
    from one_clip_fixtures import context
    from provider_submission_ledger import read_intent
    args, wire = context(monkeypatch)
    fin, jid = args['finance_table'], args['job_id']
    real_claim = fal_safe_submission.claim_intent

    def mutate():
        key = (PARTITION, 'reservation:' + jid)
        row = dict(fin.rows[key])
        row.update({'released': {'state': 'released_unsubmitted'}, 'reduced': {'reservedCents': 49},
                    'other_project': {'projectId': str(uuid4())}}.get(change, {}))
        fin.rows[key] = row
        fin.tags[key] += 1

    def claim_then_change(table, job_id):
        out = real_claim(table, job_id)
        if change != 'concurrent_release':
            mutate()
        return out
    monkeypatch.setattr(fal_safe_submission, 'claim_intent', claim_then_change)
    if change == 'concurrent_release':
        import fal_one_clip
        real_commit = fal_one_clip.commit

        def release_first(table, actions, op_id=None, send_guard=None):
            mutate()  # another writer changes the row after the fence read
            return real_commit(table, actions, op_id=op_id)
        monkeypatch.setattr(fal_one_clip, 'commit', release_first)
    with pytest.raises((OneClipHeld, Exception)):
        process_one_clip_job(**args)
    assert sum(c[0] == 'POST' for c in wire.calls) == 0
    assert read_intent(args['submission_table'], jid)['state'] == 'abandoned_unsent'
    assert not load(fin, 'reservation:' + jid).get('submissionFence')


def test_fenced_reservation_cannot_be_released(monkeypatch, clip):
    from finance_controls import FinanceDenied, load
    from finance_recovery import request_unsubmitted_release
    from project_access import Actor
    from test_one_clip_receipts import prepared
    args, wire, _, _ = prepared(monkeypatch, clip)
    row = load(args['finance_table'], 'reservation:' + args['job_id'])
    assert row['submissionFence'] == args['job_id'] and sum(c[0] == 'POST' for c in wire.calls) == 1
    with pytest.raises(FinanceDenied):
        request_unsubmitted_release(args['finance_table'], job_id=args['job_id'],
                                    first_admin=Actor(user_id=str(uuid4()), authenticated=True),
                                    admin_lookup=lambda uid: True, release_id=str(uuid4()))
    assert load(args['finance_table'], 'reservation:' + args['job_id'])['state'] == 'reserved'


def test_capture_rejects_repeated_cursor():
    import json as _json
    from fal_billing_capture import CaptureFailed, capture
    from fal_capture_envelope import canonical_url, page_url
    base = canonical_url('billing-events', [('endpoint_id', 'wan/v2.6/text-to-video'), ('request_id', str(uuid4())),
                                            ('start', '2026-12-01')])
    loop = {'billing_events': [], 'next_cursor': 'Q1', 'has_more': True}
    platform = FakePlatform({base: loop, page_url(base, 'Q1'): loop})
    with pytest.raises(CaptureFailed):
        capture(kind='fal_billing_events', base_url=base, items_key='billing_events', session=platform,
                read_key='offline-billing-fixture-not-a-key')
    assert len(platform.calls) == 2


def test_sleep_overrun_starts_no_further_pass(monkeypatch):
    import one_clip_pilot_cli as cli
    t = {'now': 0.0}
    passes = []

    def fake_process(**kw):
        passes.append(t['now'])
        return {'status': 'provider_pending'}
    monkeypatch.setattr('budgeted_worker_service.process_one_clip_job', fake_process)

    def oversleep(s):
        t['now'] += s + 1000  # the platform paused us far past the deadline
    out = cli.run(str(uuid4()), str(uuid4()), str(uuid4()), enable_paid_run=True, deps={k: None for k in (
        'jobs_table', 'finance_table', 'submission_table', 'client', 'authorize_job', 'artifact_writer')},
        clock=lambda: t['now'], sleep=oversleep, interval=10, budget=900)
    assert passes == [0.0] and out['status'] == 'provider_pending'


def test_sleep_is_bounded_by_remaining_budget(monkeypatch):
    import one_clip_pilot_cli as cli
    t = {'now': 0.0}
    sleeps, passes = [], []
    monkeypatch.setattr('budgeted_worker_service.process_one_clip_job',
                        lambda **kw: passes.append(t['now']) or {'status': 'provider_pending'})

    def sleep(s):
        sleeps.append(s)
        t['now'] += s
    cli.run(str(uuid4()), str(uuid4()), str(uuid4()), enable_paid_run=True, deps={k: None for k in (
        'jobs_table', 'finance_table', 'submission_table', 'client', 'authorize_job', 'artifact_writer')},
        clock=lambda: t['now'], sleep=sleep, interval=10, budget=25)
    assert all(p <= 25 for p in passes) and sum(sleeps) <= 25 and len(passes) == 3


# ------------------------------------------------------------------ second re-review: A6-05, A6-06

@pytest.mark.parametrize('terminal', [{'next_cursor': 'Q9', 'has_more': False},
                                      {'next_cursor': 'Q1', 'has_more': False},
                                      {'next_cursor': None},
                                      {'has_more': False}])           # next_cursor key omitted
def test_capture_rejects_inconsistent_terminal_page(terminal):
    from fal_billing_capture import CaptureFailed, capture
    from fal_capture_envelope import canonical_url, page_url
    base = canonical_url('billing-events', [('endpoint_id', 'wan/v2.6/text-to-video'), ('request_id', str(uuid4())),
                                            ('start', '2026-12-01')])
    last = {'billing_events': []}
    last.update(terminal)
    platform = FakePlatform({base: {'billing_events': [], 'next_cursor': 'Q1', 'has_more': True},
                             page_url(base, 'Q1'): last})
    with pytest.raises(CaptureFailed):
        capture(kind='fal_billing_events', base_url=base, items_key='billing_events', session=platform,
                read_key='offline-billing-fixture-not-a-key')


def _submitted(monkeypatch):
    args, wire = context(monkeypatch)
    wire.status = {'request_id': wire.rid, 'status': 'IN_PROGRESS'}
    process_one_clip_job(**args)                     # POST, then one status GET
    assert [c[0] for c in wire.calls] == ['POST', 'GET']
    return args, wire


def test_no_status_get_when_budget_spent_and_timeout_capped(monkeypatch):
    args, wire = _submitted(monkeypatch)
    for spent in (0, -3, float('nan')):
        assert process_one_clip_job(**args, remaining=lambda s=spent: s)['status'] == 'provider_pending'
    assert len(wire.calls) == 2
    process_one_clip_job(**args, remaining=lambda: 4.5)
    assert len(wire.calls) == 3 and wire.calls[-1][2]['timeout'] == 4.5
    process_one_clip_job(**args, remaining=lambda: 500)
    assert wire.calls[-1][2]['timeout'] == 30                # never above the client bound


def test_ledger_stall_after_pass_start_issues_no_get_past_deadline(monkeypatch):
    """Reviewer reproduction: pass starts in time, a ledger read stalls past the budget."""
    import one_clip_pilot_cli as cli
    args, wire = _submitted(monkeypatch)
    t = {'now': 0.0}
    table = args['submission_table']
    real_get = table.get_entity

    def stalled_get(partition_key, row_key):
        t['now'] += 30                                       # 30 s stall against a 15 s budget
        return real_get(partition_key=partition_key, row_key=row_key)
    monkeypatch.setattr(table, 'get_entity', stalled_get)
    deps = {k: args[k] for k in ('jobs_table', 'finance_table', 'submission_table', 'client',
                                 'authorize_job')}
    deps['artifact_writer'] = None
    out = cli.run(args['job_id'], args['project_id'], args['owner_id'], enable_paid_run=True, deps=deps,
                  clock=lambda: t['now'], sleep=lambda s: None, interval=5, budget=15)
    assert out['status'] == 'provider_pending'
    assert len(wire.calls) == 2 and sum(c[0] == 'POST' for c in wire.calls) == 1   # no GET after expiry


def test_capture_accepts_explicit_null_terminal_cursor():
    from fal_billing_capture import capture
    from fal_capture_envelope import canonical_url, page_url
    base = canonical_url('billing-events', [('endpoint_id', 'wan/v2.6/text-to-video'), ('request_id', str(uuid4())),
                                            ('start', '2026-12-01')])
    platform = FakePlatform({base: {'billing_events': [], 'next_cursor': 'Q1', 'has_more': True},
                             page_url(base, 'Q1'): {'billing_events': [], 'next_cursor': None, 'has_more': False}})
    env = capture(kind='fal_billing_events', base_url=base, items_key='billing_events', session=platform,
                  read_key='offline-billing-fixture-not-a-key')
    assert len(env['pages']) == 2 and env['pages'][-1]['response']['next_cursor'] is None
